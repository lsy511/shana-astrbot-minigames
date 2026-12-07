"""Durable, group-scoped 10-attempt rounds with deterministic feedback."""
from contextlib import closing
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4

from .catalog import Catalog, Character, normalize

ATTEMPTS = 10
IDLE_SECONDS = 30 * 60
RECEIPT_SECONDS = 24 * 60 * 60
START = {"猜角色", "来局猜角色", "来一局猜角色", "想玩猜角色", "玩猜角色", "开始猜角色"}


@dataclass(frozen=True)
class Notice:
    text: str
    review: dict | None = None


def command(text):
    parsed = " ".join(text.strip().split())
    explicit = parsed.startswith(("/", "／"))
    if explicit:
        parsed = parsed[1:].strip()
    if parsed.rstrip("！!。？?呀吧吗").removeprefix("我") in START:
        return "start", "", explicit
    if parsed in {"猜角色 状态", "查看猜角色"}:
        return "status", "", explicit
    if parsed in {"猜角色 结束", "结束猜角色"}:
        return "stop", "", explicit
    if parsed.startswith("猜 "):
        return "guess", parsed[2:], explicit
    return None


def label(text, fallback="群友"):
    cleaned = "".join(char for char in text if char.isprintable()).strip()
    return (cleaned or fallback).replace("@", "＠")[:24]


def feedback(guess: Character, answer: Character):
    found = []
    if guess.gender and answer.gender:
        gender_mark = "🟩 " if guess.gender == answer.gender else "🟥 "
        if guess.gender == answer.gender:
            found.append("性别")
    else:
        gender_mark = ""
    gender = gender_mark + (guess.gender or "未知")

    def metric(name, value, target, scale=1):
        if value is None or target is None:
            return f"{value if value is not None and scale == 1 else '—'}"
        shown = str(value) if scale == 1 else f"{value / scale:.1f}"
        if value == target:
            found.append(name)
            return "🟩 " + shown
        return shown + (" ↑" if value < target else " ↓")

    numbers = [
        f"热度 {metric('热度', guess.heat, answer.heat)}",
        f"作品数 {metric('作品数', guess.works, answer.works)}",
        f"最高分 {metric('最高分', guess.rating, answer.rating, 10)}",
        f"最晚登场 {metric('最晚登场', guess.latest, answer.latest)}",
        f"最早登场 {metric('最早登场', guess.earliest, answer.earliest)}",
    ]
    shared = [tag for tag in guess.tags if tag in answer.tags][:6]
    if set(map(normalize, shared)) - {"tv", "ova", "剧场版", "动画", "日本"}:
        found.append("共同标签")
    lines = [f"性别 {gender}｜" + "｜".join(numbers[:2]),
             "｜".join(numbers[2:]),
             "共同标签：" + ("、".join(shared) if shared else "暂无")]
    return "\n".join(lines), found


def standings(state):
    players = {}
    for index, entry in enumerate(state["guesses"], 1):
        actor = entry["actor"]
        if actor not in players:
            players[actor] = {"player": f"P{len(players) + 1}", "name": entry["name"],
                              "points": 0, "locked": [], "won": False}
        score = players[actor]
        score["points"] += len(entry["locked"]) + (3 if entry["won"] else 0)
        score["locked"].extend(entry["locked"])
        if entry["won"]:
            score["won"] = True
            score["winning_round"] = index
    return sorted(players.values(), key=lambda player: -player["points"])


class Game:
    def __init__(self, path: Path, catalog: Catalog, clock=time.time):
        self.path = path
        self.catalog = catalog
        self.clock = clock
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS rounds (room TEXT PRIMARY KEY, state TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS receipts (
                  room TEXT NOT NULL, message TEXT NOT NULL, at INTEGER NOT NULL,
                  PRIMARY KEY(room, message));
                CREATE INDEX IF NOT EXISTS receipt_age ON receipts(at);
            """)

    def connect(self):
        return sqlite3.connect(self.path, isolation_level=None, timeout=4)

    @staticmethod
    def load(db, room):
        row = db.execute("SELECT state FROM rounds WHERE room=?", (room,)).fetchone()
        return json.loads(row[0]) if row else None

    def is_latest(self, room, round_id):
        with closing(self.connect()) as db:
            state = self.load(db, room)
            return bool(state and state["id"] == round_id)

    def handle(self, room, msg_id, actor, display, admin, move):
        action, query, explicit = move
        now = int(self.clock())
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM receipts WHERE room=? AND message=?", (room, msg_id)).fetchone():
                return Notice("")
            state = self.load(db, room)
            if state and state["active"] and now - state["updated"] >= IDLE_SECONDS:
                state["active"] = False
                state["closed"] = "expired"
            state, notice = self.apply(state, action, query, explicit, actor, label(display), admin, now)
            if state is not None:
                db.execute("INSERT INTO rounds VALUES (?,?) ON CONFLICT(room) DO UPDATE SET state=excluded.state",
                           (room, json.dumps(state, ensure_ascii=False)))
            if notice is not None:
                db.execute("DELETE FROM receipts WHERE at<?", (now - RECEIPT_SECONDS,))
                db.execute("INSERT INTO receipts VALUES (?,?,?)", (room, msg_id, now))
            db.commit()
            return notice

    def apply(self, state, action, query, explicit, actor, name, admin, now):
        active = state is not None and state["active"]
        if action == "start":
            if active:
                return state, self.status(state)
            answer = self.catalog.draw(state["answer"] if state else None)
            if answer is None:
                return state, Notice("这次没抽到题，稍后再试。")
            round_id = uuid4().hex
            return {"id": round_id, "active": True, "host": actor, "updated": now,
                    "answer": answer.id, "guesses": [], "choices": {}}, Notice(
                f"【猜角色】已开局 #{round_id[:6].upper()}｜还剩 {ATTEMPTS} 次\n"
                "全群共用机会。发「猜 角色名」参与，发「猜角色 状态」查看本局。"
            )
        if not active:
            if action == "status" and state and state.get("result"):
                return state, Notice(state["result"])
            if action != "guess" or explicit:
                return state, Notice("现在没有进行中的猜角色。发「来局猜角色」开一局。")
            return state, None
        if action == "status":
            return state, self.status(state)
        if action == "stop":
            if actor != state["host"] and not admin:
                return state, Notice("这局由开局人或管理员结束。")
            state["active"] = False
            state["closed"] = "stopped"
            state["choices"].clear()
            return state, Notice("这局先结束，随时可以再开一局。")
        return state, self.guess(state, query, actor, name, now)

    @staticmethod
    def status(state):
        history = state["guesses"]
        last = f"\n上一猜 · {history[-1]['name']}：{history[-1]['character']}\n{history[-1]['feedback']}" if history else ""
        return Notice(
            f"【猜角色】进行中 #{state['id'][:6].upper()}｜还剩 {ATTEMPTS - len(history)} 次" + last
        )

    def guess(self, state, query, actor, name, now):
        if match := re.fullmatch(r"[#＃]([0-9]{1,10})", query):
            choice_id = int(match[1])
            choices = state["choices"].get(actor, [])
            chosen = self.catalog.get(choice_id) if choice_id in choices else None
            if chosen is None:
                return Notice("请先发「猜 角色名」，再选这局列给你的编号。")
        else:
            options, exact = self.catalog.find(query)
            if not options:
                return Notice("这个名字没查到。试试中文名、原名或简称，次数照旧。")
            if len(options) != 1 or not exact:
                choices = state["choices"]
                if len(choices) >= 40 and actor not in choices:
                    choices.pop(next(iter(choices)))
                choices[actor] = [item.id for item in options]
                names = "\n".join(
                    f"#{item.id} {label(item.name)}" +
                    (f"（{label(item.original)}）" if item.original and item.original != item.name else "") +
                    (f" · {item.earliest} 年起" if item.earliest else "")
                    for item in options
                )
                return Notice("找到这些候选，发「猜 #编号」确认。这一步不扣次数。\n" + names)
            chosen = options[0]
        if any(guess["id"] == chosen.id for guess in state["guesses"]):
            return Notice(f"{label(chosen.name)} 已经猜过了，次数照旧。")
        answer = self.catalog.get(state["answer"])
        if answer is None:
            state["active"] = False
            state["closed"] = "unavailable"
            return Notice("这一局的题目资料暂时不可用，请重新开局。")
        won = chosen.id == answer.id
        clue_text, matches = feedback(chosen, answer)
        locked_before = {key for entry in state["guesses"] for key in entry["locked"]}
        locked = [key for key in matches if key not in locked_before] if not won else []
        state["guesses"].append({
            "id": chosen.id, "actor": actor, "name": name, "character": label(chosen.name),
            "feedback": clue_text, "locked": locked, "won": won,
        })
        state["choices"].pop(actor, None)
        state["updated"] = now
        used = len(state["guesses"])
        line = f"第 {used} 猜 · {name}：{label(chosen.name)}｜还剩 {ATTEMPTS - used} 次"
        if not won and used < ATTEMPTS:
            return Notice(f"{line}\n{clue_text}")
        return self.finish(state, answer, won, line, clue_text)

    @staticmethod
    def finish(state, answer, won, line, clue_text):
        state["active"] = False
        state["closed"] = "won" if won else "exhausted"
        state["choices"].clear()
        players = standings(state)
        best = players[0]["points"]
        best_names = "、".join(p["name"] for p in players if p["points"] == best) if best else ""
        outcome = f"{state['guesses'][-1]['name']} 猜中了" if won else "十次机会已用完"
        rows = "；".join(
            f"{p['name']} {p['points']} 分" +
            ("（" + "、".join((["猜中"] if p["won"] else []) + p["locked"]) + "）" if p["points"] else "")
            for p in players
        )
        result = (f"{outcome}｜答案：{label(answer.name)}\n" +
                  (f"立功最多：{best_names}（{best} 分）\n" if best_names else "本局暂无锁定的计分线索。\n") +
                  rows)
        state["result"] = result
        return Notice(f"{line}\n{clue_text}\n\n{result}",
                      {"id": state["id"], "answer": label(answer.name), "won": won,
                       "attempts": len(state["guesses"]), "players": players})
