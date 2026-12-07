"""Feihualing game state machine and SQLite persistence."""
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import random
import re
import sqlite3
import time

from .corpus import Corpus, PoemLine, is_cjk_char, normalize, split_clauses

MAX_HINTS = 3
MIN_LINES_FOR_KEYWORD = 6
MIN_CASUAL_LEN = 4
MAX_CASUAL_LEN = 16

MODE_LABELS = {
    "strict": "严格",
    "casual": "休闲",
}

START_TRIGGERS = ("飞花令", "来局飞花令", "玩飞花令", "feihualing")
SURRENDER_WORDS = {"认输", "结束", "退出", "不玩了", "结束飞花令", "飞花令结束"}
CASUAL_SWITCH_WORDS = {"切换休闲", "休闲模式", "切休闲"}
STRICT_SWITCH_WORDS = {"切换严格", "严格模式", "切严格"}
STATUS_WORDS = {"状态", "飞花令状态"}
HINT_WORDS = {"提示", "飞花令提示"}
STATS_WORDS = {"战绩", "飞花令战绩"}
HELP_WORDS = {"帮助", "规则", "飞花令帮助", "飞花令规则"}


@dataclass(frozen=True)
class Notice:
    text: str
    review: dict | None = None
    turn_context: dict | None = None


def _clean_cmd(text: str) -> str:
    stripped = (text or "").strip()
    if stripped.startswith("/"):
        stripped = stripped[1:].strip()
    return stripped


def _compact_cmd(text: str) -> str:
    return re.sub(r"\s+", "", _clean_cmd(text))


def _parse_mode_token(token: str) -> str | None:
    if token in ("严格", "strict", "严格模式"):
        return "strict"
    if token in ("休闲", "casual", "休闲模式"):
        return "casual"
    return None


def _mask_hint(line: PoemLine, keyword: str) -> str:
    chars = list(line.text)
    cjk_positions = [i for i, ch in enumerate(chars) if is_cjk_char(ch)]
    reveal = set()
    if cjk_positions:
        reveal.add(cjk_positions[0])
    for idx in cjk_positions:
        if chars[idx] == keyword:
            reveal.add(idx)
    masked = []
    for idx, ch in enumerate(chars):
        if is_cjk_char(ch) and idx not in reveal:
            masked.append("□")
        else:
            masked.append(ch)
    return f"{''.join(masked)}（{line.format_source()}）"


class Game:
    def __init__(self, db_path: str | Path, corpus: Corpus, rng=None):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.corpus = corpus
        self.rng = rng or random
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def _init_db(self) -> None:
        with closing(self._connect()) as db, db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS rounds(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    room TEXT NOT NULL,
                    keyword TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    status TEXT NOT NULL,
                    turns INTEGER NOT NULL DEFAULT 0,
                    hints_used INTEGER NOT NULL DEFAULT 0,
                    started_at REAL NOT NULL,
                    last_active_at REAL NOT NULL,
                    ended_at REAL,
                    end_reason TEXT,
                    review_text TEXT
                )
                """
            )
            cols = {row[1] for row in db.execute("PRAGMA table_info(rounds)").fetchall()}
            if "review_text" not in cols:
                db.execute("ALTER TABLE rounds ADD COLUMN review_text TEXT")
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_rounds_room_status ON rounds(room, status)"
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS used_lines(
                    round_id INTEGER NOT NULL,
                    norm TEXT NOT NULL,
                    raw_text TEXT NOT NULL,
                    side TEXT NOT NULL,
                    PRIMARY KEY(round_id, norm)
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS processed_messages(
                    room TEXT NOT NULL,
                    message_id TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY(room, message_id)
                )
                """
            )

    def _mark_message(self, db: sqlite3.Connection, room: str, message_id: str, now: float) -> bool:
        cur = db.execute(
            "INSERT OR IGNORE INTO processed_messages(room, message_id, created_at) VALUES(?, ?, ?)",
            (room, message_id, now),
        )
        return cur.rowcount == 1

    def _get_active_round(self, db: sqlite3.Connection, room: str, timeout_seconds: int, now: float):
        row = db.execute(
            """
            SELECT id, keyword, mode, turns, hints_used, started_at, last_active_at
            FROM rounds
            WHERE room = ? AND status = 'active'
            ORDER BY id DESC LIMIT 1
            """,
            (room,),
        ).fetchone()
        if not row:
            return None
        round_id, keyword, mode, turns, hints_used, started_at, last_active_at = row
        if timeout_seconds > 0 and (now - last_active_at) > timeout_seconds:
            db.execute(
                """
                UPDATE rounds
                SET status = 'expired', ended_at = ?, end_reason = 'timeout'
                WHERE id = ?
                """,
                (now, round_id),
            )
            return None
        return {
            "id": round_id,
            "keyword": keyword,
            "mode": mode,
            "turns": turns,
            "hints_used": hints_used,
            "started_at": started_at,
            "last_active_at": last_active_at,
        }

    def _get_used_norms(self, db: sqlite3.Connection, round_id: int) -> set[str]:
        rows = db.execute(
            "SELECT norm FROM used_lines WHERE round_id = ?",
            (round_id,),
        ).fetchall()
        return {row[0] for row in rows}

    def _count_sides(self, db: sqlite3.Connection, round_id: int) -> tuple[int, int]:
        user_cnt = db.execute(
            "SELECT COUNT(*) FROM used_lines WHERE round_id = ? AND side = 'user'",
            (round_id,),
        ).fetchone()[0]
        bot_cnt = db.execute(
            "SELECT COUNT(*) FROM used_lines WHERE round_id = ? AND side = 'bot'",
            (round_id,),
        ).fetchone()[0]
        return int(user_cnt), int(bot_cnt)

    def _recent_lines(self, db: sqlite3.Connection, round_id: int, limit: int = 4) -> list[dict]:
        rows = db.execute(
            "SELECT side, raw_text FROM used_lines WHERE round_id = ? ORDER BY rowid DESC LIMIT ?",
            (round_id, limit),
        ).fetchall()
        rows.reverse()
        return [
            {"side": "玩家" if side == "user" else "夏娜", "text": raw_text[:60]}
            for side, raw_text in rows
        ]

    def _build_review_payload(
        self,
        db: sqlite3.Connection,
        round_id: int,
        keyword: str,
        mode: str,
        turns: int,
        hints_used: int,
        end_reason: str,
    ) -> dict | None:
        if turns <= 0:
            return None
        user_cnt, bot_cnt = self._count_sides(db, round_id)
        return {
            "id": round_id,
            "keyword": keyword,
            "mode": MODE_LABELS.get(mode, mode),
            "turns": turns,
            "user_lines": user_cnt,
            "bot_lines": bot_cnt,
            "hints_used": hints_used,
            "result": "玩家把词库接光获胜" if end_reason == "player_win" else "玩家主动结束/认输",
            "recent_lines": self._recent_lines(db, round_id, limit=4),
        }

    def is_latest(self, room: str, round_id: int) -> bool:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT id FROM rounds WHERE room = ? ORDER BY id DESC LIMIT 1",
                (room,),
            ).fetchone()
            return bool(row and int(row[0]) == int(round_id))

    def save_review(self, round_id: int, review_text: str) -> None:
        with closing(self._connect()) as db, db:
            db.execute(
                "UPDATE rounds SET review_text = ? WHERE id = ?",
                (review_text, round_id),
            )

    def recent_context(
        self,
        room: str,
        limit: int = 2,
        max_age_seconds: int = 7200,
        now: float | None = None,
    ) -> list[dict]:
        now_ts = float(time.time() if now is None else now)
        cutoff = now_ts - max_age_seconds
        with closing(self._connect()) as db:
            rows = db.execute(
                """
                SELECT id, keyword, mode, turns, end_reason, review_text
                FROM rounds
                WHERE room = ? AND status != 'active' AND turns > 0
                  AND COALESCE(ended_at, last_active_at) >= ?
                ORDER BY id DESC LIMIT ?
                """,
                (room, cutoff, limit),
            ).fetchall()
            items = []
            for round_id, keyword, mode, turns, end_reason, review_text in rows:
                result_label = {
                    "player_win": "玩家获胜",
                    "surrender": "主动结束/认输",
                    "timeout": "超时自动结束",
                }.get(end_reason or "", "已结束")
                entry = {
                    "令字": keyword,
                    "模式": MODE_LABELS.get(mode, mode),
                    "回合": turns,
                    "结果": result_label,
                    "示例诗句": [
                        f"{x['side']}：{x['text']}" for x in self._recent_lines(db, round_id, limit=4)
                    ],
                }
                if review_text:
                    entry["夏娜点评"] = review_text
                items.append(entry)
            return items

    def _format_help(self) -> str:
        return (
            "【私聊飞花令】\n"
            "• 开局：发「飞花令」随机抽字，或「飞花令 月」「飞花令 花 休闲」指定令字与模式\n"
            "• 对局：开局后直接发诗句即可（不走主聊上下文）\n"
            "• 局内控制：发「提示」（每局3次）、「切换休闲」/「切换严格」、「状态」、「认输」/「结束」\n"
            "• 战绩：非对局时发「飞花令 战绩」查看记录"
        )

    def _format_stats(self, db: sqlite3.Connection, room: str) -> str:
        row = db.execute(
            """
            SELECT
                COUNT(*),
                COALESCE(MAX(turns), 0),
                COALESCE(SUM(turns), 0),
                COALESCE(SUM(CASE WHEN end_reason = 'player_win' THEN 1 ELSE 0 END), 0),
                COALESCE(SUM(CASE WHEN end_reason = 'surrender' THEN 1 ELSE 0 END), 0),
                COALESCE(SUM(CASE WHEN end_reason = 'timeout' THEN 1 ELSE 0 END), 0)
            FROM rounds
            WHERE room = ? AND status != 'active'
            """,
            (room,),
        ).fetchone()
        total, max_turns, sum_turns, wins, surrenders, timeouts = (int(x or 0) for x in row)
        if total == 0:
            return "你在这个私聊还没有完成过飞花令对局，发「飞花令」就能开一局。"
        return (
            f"【飞花令战绩】\n"
            f"已结束局数：{total} 局（胜 {wins} / 认输 {surrenders} / 超时 {timeouts}）\n"
            f"累计对诗：{sum_turns} 回合｜单局最高：{max_turns} 回合"
        )

    def _parse_start_command(self, text: str, default_mode: str) -> tuple[str | None, str, str | None] | None:
        cleaned = _clean_cmd(text)
        if not cleaned:
            return None
        matched_prefix = None
        for prefix in START_TRIGGERS:
            if cleaned == prefix:
                matched_prefix = prefix
                rest = ""
                break
            if cleaned.startswith(prefix) and (
                len(cleaned) == len(prefix) or cleaned[len(prefix)].isspace()
            ):
                matched_prefix = prefix
                rest = cleaned[len(prefix):].strip()
                break
        if matched_prefix is None:
            return None

        mode = default_mode if default_mode in MODE_LABELS else "strict"
        keyword = None
        if not rest:
            return (None, mode, None)

        tokens = rest.split()
        if len(tokens) > 2:
            return (None, mode, "开局格式：发「飞花令」、「飞花令 月」或「飞花令 花 休闲」。")

        for tok in tokens:
            parsed_mode = _parse_mode_token(tok)
            if parsed_mode is not None:
                mode = parsed_mode
                continue
            if is_cjk_char(tok):
                if keyword is not None:
                    return (None, mode, "一次只能指定一个令字哦。")
                keyword = tok
                continue
            return (None, mode, f"无法识别的开局参数「{tok}」，令字请用单个汉字（如「飞花令 月」）。")

        return (keyword, mode, None)

    def _handle_idle(
        self, db: sqlite3.Connection, room: str, text: str, default_mode: str, now: float
    ) -> Notice | None:
        compact = _compact_cmd(text)
        if compact in STATS_WORDS:
            return Notice(self._format_stats(db, room))
        if compact in HELP_WORDS:
            return Notice(self._format_help())

        parsed = self._parse_start_command(text, default_mode)
        if parsed is None:
            return None

        keyword, mode, err = parsed
        if err:
            return Notice(err)

        if keyword is None:
            keyword = self.corpus.pick_random_char(min_lines=MIN_LINES_FOR_KEYWORD, rng=self.rng)
        else:
            count = self.corpus.count_for_char(keyword)
            if count < MIN_LINES_FOR_KEYWORD:
                return Notice(
                    f"词库中含「{keyword}」字的诗句较少（仅 {count} 句），换一个常见字或直接发「飞花令」随机抽字吧。"
                )

        cur = db.execute(
            """
            INSERT INTO rounds(room, keyword, mode, status, turns, hints_used, started_at, last_active_at)
            VALUES(?, ?, ?, 'active', 0, 0, ?, ?)
            """,
            (room, keyword, mode, now, now),
        )
        round_id = cur.lastrowid
        mode_name = MODE_LABELS[mode]
        return Notice(
            f"【飞花令开局 #{round_id}】\n"
            f"本局令字：「{keyword}」｜模式：{mode_name}\n"
            f"你先请，直接发一句含「{keyword}」字的诗句即可。\n"
            f"对局中可发「提示」「切换休闲」「状态」，或发「认输」「结束」退出。"
        )

    def _handle_active(
        self, db: sqlite3.Connection, active: dict, text: str, now: float
    ) -> Notice:
        round_id = active["id"]
        keyword = active["keyword"]
        mode = active["mode"]
        turns = active["turns"]
        hints_used = active["hints_used"]
        compact = _compact_cmd(text)

        if compact in SURRENDER_WORDS:
            user_cnt, bot_cnt = self._count_sides(db, round_id)
            db.execute(
                """
                UPDATE rounds
                SET status = 'ended', ended_at = ?, end_reason = 'surrender', last_active_at = ?
                WHERE id = ?
                """,
                (now, now, round_id),
            )
            review = self._build_review_payload(
                db, round_id, keyword, mode, turns, hints_used, "surrender"
            )
            return Notice(
                f"【飞花令已结束 #{round_id}】\n"
                f"令字：「{keyword}」｜模式：{MODE_LABELS[mode]}\n"
                f"本局共坚持 {turns} 回合（你出 {user_cnt} 句，夏娜接 {bot_cnt} 句）。已恢复正常私聊。",
                review=review,
            )

        if compact in CASUAL_SWITCH_WORDS:
            db.execute(
                "UPDATE rounds SET mode = 'casual', last_active_at = ? WHERE id = ?",
                (now, round_id),
            )
            return Notice(f"已切换为【休闲模式】：只要含「{keyword}」字、未重复且为 4–16 字中文诗句即可通过。")

        if compact in STRICT_SWITCH_WORDS:
            db.execute(
                "UPDATE rounds SET mode = 'strict', last_active_at = ? WHERE id = ?",
                (now, round_id),
            )
            return Notice(f"已切换为【严格模式】：需命中本地古诗词库（令字「{keyword}」）。")

        if compact in STATUS_WORDS:
            used_norms = self._get_used_norms(db, round_id)
            return Notice(
                f"【飞花令进行中 #{round_id}】\n"
                f"令字：「{keyword}」｜模式：{MODE_LABELS[mode]}\n"
                f"当前回合：{turns}｜已用诗句：{len(used_norms)} 句｜剩余提示：{max(0, MAX_HINTS - hints_used)} 次"
            )

        if compact in HINT_WORDS:
            if hints_used >= MAX_HINTS:
                return Notice(f"本局 {MAX_HINTS} 次提示已经用完啦，再想想看或发「认输」结束。")
            used_norms = self._get_used_norms(db, round_id)
            hint_line = self.corpus.pick_hint(keyword, used_norms, rng=self.rng)
            if hint_line is None:
                return Notice("词库里已经没有多余的备用提示句了，你可以发「认输」结束本局。")
            db.execute(
                "UPDATE rounds SET hints_used = hints_used + 1, last_active_at = ? WHERE id = ?",
                (now, round_id),
            )
            remaining = MAX_HINTS - hints_used - 1
            return Notice(f"提示（剩 {remaining} 次）：{_mask_hint(hint_line, keyword)}")

        if compact in HELP_WORDS:
            return Notice(
                f"当前正在进行飞花令（令字「{keyword}」，{MODE_LABELS[mode]}模式）。\n"
                f"直接发含「{keyword}」字的诗句即可；发「提示」「切换休闲」「状态」「认输」「结束」可控制对局。"
            )

        if self._parse_start_command(text, mode) is not None:
            return Notice(
                f"当前已有进行中的飞花令（#{round_id} 令字「{keyword}」，第 {turns} 回合）。\n"
                f"请直接发含「{keyword}」字的诗句，或先发「结束」再开新局。"
            )

        clauses = [c for c in split_clauses(text) if keyword in c]
        whole_norm = normalize(text)
        if not clauses and keyword not in whole_norm:
            db.execute("UPDATE rounds SET last_active_at = ? WHERE id = ?", (now, round_id))
            return Notice(f"这句里没有「{keyword}」字哦，请再想一句（发「认输」或「结束」可退出）。")

        used_norms = self._get_used_norms(db, round_id)
        matched = self.corpus.lookup_clause(text, keyword)

        if matched is not None:
            if matched.norm in used_norms:
                db.execute("UPDATE rounds SET last_active_at = ? WHERE id = ?", (now, round_id))
                return Notice(f"「{matched.text}」本局已经用过啦，换一句含「{keyword}」的诗吧。")
            user_norm = matched.norm
            user_display = f"{matched.text}（{matched.format_source()}）"
        else:
            candidate_norm = clauses[0] if clauses else whole_norm
            if candidate_norm in used_norms:
                db.execute("UPDATE rounds SET last_active_at = ? WHERE id = ?", (now, round_id))
                return Notice("这句本局已经用过啦，换一句试试吧。")

            if mode == "strict":
                db.execute("UPDATE rounds SET last_active_at = ? WHERE id = ?", (now, round_id))
                return Notice(
                    f"本地诗库里没查到这句，请检查字词或换一句含「{keyword}」的诗。\n"
                    f"（如果是冷门好诗，可发「切换休闲」放宽校验）"
                )

            valid_clauses = [c for c in clauses if MIN_CASUAL_LEN <= len(c) <= MAX_CASUAL_LEN]
            if not valid_clauses:
                if MIN_CASUAL_LEN <= len(whole_norm) <= MAX_CASUAL_LEN and keyword in whole_norm:
                    candidate_norm = whole_norm
                else:
                    db.execute("UPDATE rounds SET last_active_at = ? WHERE id = ?", (now, round_id))
                    return Notice(
                        f"休闲模式请发一句 {MIN_CASUAL_LEN}–{MAX_CASUAL_LEN} 字、含「{keyword}」的中文诗句。"
                    )
            else:
                candidate_norm = valid_clauses[0]

            if candidate_norm in used_norms:
                db.execute("UPDATE rounds SET last_active_at = ? WHERE id = ?", (now, round_id))
                return Notice("这句本局已经用过啦，换一句试试吧。")

            user_norm = candidate_norm
            user_display = f"{text.strip()}（休闲模式通过）"

        new_turns = turns + 1
        db.execute(
            "INSERT INTO used_lines(round_id, norm, raw_text, side) VALUES(?, ?, ?, 'user')",
            (round_id, user_norm, text.strip()),
        )
        used_norms.add(user_norm)

        bot_line = self.corpus.pick_reply(keyword, used_norms, rng=self.rng)
        if bot_line is None:
            db.execute(
                """
                UPDATE rounds
                SET turns = ?, status = 'ended', ended_at = ?, end_reason = 'player_win', last_active_at = ?
                WHERE id = ?
                """,
                (new_turns, now, now, round_id),
            )
            review = self._build_review_payload(
                db, round_id, keyword, mode, new_turns, hints_used, "player_win"
            )
            return Notice(
                f"你：{user_display}\n"
                f"词库里含「{keyword}」字的句子都被接光啦！恭喜你赢下这局（共 {new_turns} 回合）！已恢复正常私聊。",
                review=review,
            )

        db.execute(
            "INSERT INTO used_lines(round_id, norm, raw_text, side) VALUES(?, ?, ?, 'bot')",
            (round_id, bot_line.norm, bot_line.text),
        )
        db.execute(
            "UPDATE rounds SET turns = ?, last_active_at = ? WHERE id = ?",
            (new_turns, now, round_id),
        )
        bot_source = bot_line.format_source()
        return Notice(
            f"你：{user_display}\n"
            f"夏娜：{bot_line.text}（{bot_source}）\n"
            f"第 {new_turns} 回合完成，请继续出含「{keyword}」字的诗句。",
            turn_context={
                "keyword": keyword,
                "turns": new_turns,
                "user_line": user_display,
                "bot_line": bot_line.text,
                "bot_source": bot_source,
            },
        )

    def handle(
        self,
        room: str,
        message_id: str,
        text: str,
        default_mode: str = "strict",
        timeout_seconds: int = 300,
        now: float | None = None,
    ) -> Notice | None:
        now_ts = float(time.time() if now is None else now)
        with closing(self._connect()) as db, db:
            if not self._mark_message(db, room, message_id, now_ts):
                return None
            active = self._get_active_round(db, room, timeout_seconds, now_ts)
            if active is None:
                return self._handle_idle(db, room, text, default_mode, now_ts)
            return self._handle_active(db, active, text, now_ts)
