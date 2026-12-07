"""Verify the group game without QQ or a real model."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import importlib
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from build_catalog import build, SCHEMA
from plugin.catalog import Catalog
from plugin.game import Game, IDLE_SECONDS, command


def fixture(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        for index in range(1, 13):
            name = "同名" if index in (2, 3) else f"角色{index}"
            db.execute("INSERT INTO characters VALUES (?,?,?,?,?,?,?,?,?,?)", (
                index, name, f"原名{index}", "女", 100 + index, index, 80, 2020 + index,
                2000 + index, json.dumps(["TV", "战斗"]),
            ))
            db.execute("INSERT INTO names VALUES (?,?)", (name, index))
            db.execute("INSERT INTO names VALUES (?,?)", (f"原名{index}", index))
        db.execute("INSERT INTO answer_pool VALUES (1)")


class GameTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.catalog = self.root / "catalog.sqlite3"
        fixture(self.catalog)
        self.now = 100000
        self.game = Game(self.root / "rounds.sqlite3", Catalog(self.catalog), lambda: self.now)
        self.move(1, "来局猜角色")

    def move(self, message, text, actor="a", room="x", admin=False):
        return self.game.handle(room, str(message), actor, f"玩家{actor}", admin, command(text))

    def test_ambiguity_missing_and_repeat_do_not_use_turn(self):
        self.assertIn("#2", self.move(2, "猜 同名").text)
        self.assertIn("没查到", self.move(3, "猜 不存在").text)
        self.assertIn("先发", self.move(4, "猜 #2", actor="b").text)
        self.assertIn("还剩 10 次", self.move(5, "猜角色 状态").text)
        self.assertIn("第 1 猜", self.move(6, "猜 #2").text)
        self.assertIn("已经猜过", self.move(7, "猜 原名2").text)

    def test_group_isolation_and_restart(self):
        self.assertIsNone(self.move(2, "猜 角色4", room="y"))
        self.move(3, "猜 角色4")
        self.game = Game(self.root / "rounds.sqlite3", Catalog(self.catalog), lambda: self.now)
        self.assertIn("还剩 9 次", self.move(4, "猜角色 状态").text)
        self.assertIn("第 2 猜", self.move(5, "猜 角色5").text)
        self.assertIsNone(self.move(6, "猜 角色6", room="y"))

    def test_two_users_submit_same_character_concurrently(self):
        with ThreadPoolExecutor(4) as executor:
            outputs = list(executor.map(lambda item: self.move(*item), [
                (2, "猜 角色4", "a"), (3, "猜 角色4", "b"),
                (4, "猜 角色5", "c"), (4, "猜 角色5", "c"),
            ]))
        self.assertEqual(sum("第 " in item.text for item in outputs), 2)
        self.assertIn("还剩 8 次", self.move(5, "猜角色 状态").text)

    def test_tenth_guess_can_win_and_review_is_claimed_once(self):
        for index in range(4, 13):
            turn = self.move(index, f"猜 角色{index}")
            self.assertIsNone(turn.review)
        result = self.move(15, "猜 角色1", actor="b")
        self.assertIn("第 10 猜", result.text)
        self.assertIn("玩家b 猜中了", result.text)
        self.assertEqual(result.review["attempts"], 10)
        self.assertEqual(result.review["players"][0]["name"], "玩家a")
        self.assertEqual(self.move(15, "猜 角色1", actor="b").text, "")
        self.assertIsNone(self.move(16, "猜角色 状态").review)

    def test_exhaustion_and_cancel(self):
        self.assertIn("开局人", self.move(2, "猜角色 结束", actor="b").text)
        for index in range(4, 13):
            self.move(index, f"猜 角色{index}")
        self.move(14, "猜 同名")
        last = self.move(15, "猜 #2")
        self.assertIn("十次机会已用完", last.text)
        self.assertFalse(last.review["won"])
        self.move(16, "来局猜角色")
        self.assertIsNone(self.move(17, "猜角色 结束", actor="b", admin=True).review)
        self.now += IDLE_SECONDS + 1
        self.move(18, "来局猜角色")
        self.now += IDLE_SECONDS + 1
        self.assertIsNone(self.move(19, "猜 角色4"))

    def test_importer_produces_real_lookup_and_metadata(self):
        archive = self.root / "fixture.zip"
        with ZipFile(archive, "w") as dump:
            dump.writestr("subject.jsonlines", json.dumps({
                "id": 14, "type": 2, "score": 7.7, "date": "2019-01-01", "tags": [{"name": "冒险"}],
            }))
            dump.writestr("character.jsonlines", json.dumps({
                "id": 7, "name": "別名", "infobox": "{{Infobox\n|简体中文名=小七\n|性别=女\n}}",
                "collects": 14, "comments": 5,
            }, ensure_ascii=False))
            dump.writestr("subject-characters.jsonlines", json.dumps({"character_id": 7, "subject_id": 14}))
        output = self.root / "new.sqlite3"
        build(archive, output, "fixture")
        found, exact = Catalog(output).find("小七")
        self.assertTrue(exact)
        self.assertEqual((found[0].rating, found[0].gender, found[0].heat, found[0].tags), (77, "女", 19, ("冒险",)))


class PluginTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        fixture(self.root / "catalog.sqlite3")

        class Star:
            def __init__(self, context):
                self.context = context

        class Plain:
            def __init__(self, text):
                self.text = text

        class At:
            def __init__(self, target):
                self.qq = target

        self.Plain, self.At = Plain, At

        def stub(pkg, **fields):
            module = ModuleType(pkg)
            module.__dict__.update(fields)
            return module

        stubs = {
            "astrbot": stub("astrbot"),
            "astrbot.api": stub("astrbot.api", logger=SimpleNamespace(info=lambda *_: None, warning=lambda *_: None)),
            "astrbot.api.star": stub("astrbot.api.star", Context=object, Star=Star,
                StarTools=SimpleNamespace(get_data_dir=lambda _: self.root), register=lambda *_: lambda obj: obj),
            "astrbot.api.event": stub("astrbot.api.event", filter=SimpleNamespace(
                event_message_type=lambda *_, **__: lambda obj: obj, EventMessageType=SimpleNamespace(GROUP_MESSAGE=1))),
            "astrbot.api.message_components": stub("astrbot.api.message_components", At=At, Plain=Plain),
        }
        with patch.dict(sys.modules, stubs):
            sys.modules.pop("plugin.main", None)
            self.module = importlib.import_module("plugin.main")
        self.calls = []
        self.sleeping = False
        zhixin = SimpleNamespace(config={"enabled": True}, _asleep=lambda: self.sleeping)
        context = SimpleNamespace(get_provider_by_id=lambda _: self,
                                  get_registered_star=lambda _: SimpleNamespace(star_cls=zhixin))
        self.plugin = self.module.ShanaGroupGuessr(context, {
            "enabled": True, "allowed_groups": ["101"], "review_provider_id": "test-provider",
        })
        await self.plugin.initialize()

    async def text_chat(self, **payload):
        self.calls.append(payload)
        return SimpleNamespace(completion_text="P1 这下收尾漂亮。")

    def event(self, ident, message, *, group="101", parts=None):
        event = SimpleNamespace(
            message_obj=SimpleNamespace(message_id=ident), sent=[], stopped=False,
            get_group_id=lambda: group, get_platform_id=lambda: "qq-one", get_platform_name=lambda: "aiocqhttp",
            is_private_chat=lambda: False, get_sender_id=lambda: "55", get_self_id=lambda: "66",
            get_sender_name=lambda: "阿乙", is_admin=lambda: False,
            get_messages=lambda: parts if parts is not None else [self.Plain(message)],
        )

        async def send(text):
            event.sent.append(text)

        event.send = send
        event.plain_result = lambda text: text
        event.stop_event = lambda: setattr(event, "stopped", True)
        return event

    async def test_group_scope_and_zero_model_until_finish(self):
        unrelated = self.event(1, "来局猜角色", group="102")
        await self.plugin.on_group_game(unrelated)
        self.assertFalse(unrelated.stopped)
        mention_other = self.event(2, "", parts=[self.At("20"), self.Plain("来局猜角色")])
        await self.plugin.on_group_game(mention_other)
        self.assertFalse(mention_other.stopped)
        start = self.event(3, "", parts=[self.At("66"), self.Plain(" 来局猜角色")])
        await self.plugin.on_group_game(start)
        first = self.event(4, "猜 角色4")
        await self.plugin.on_group_game(first)
        self.assertEqual(self.calls, [])
        self.assertEqual(len(first.sent), 1)
        win = self.event(5, "/猜 角色1")
        await self.plugin.on_group_game(win)
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn("阿乙", self.calls[0]["prompt"])
        self.assertIn("阿乙", win.sent[1])
        replay = self.event(5, "/猜 角色1")
        await self.plugin.on_group_game(replay)
        self.assertEqual(replay.sent, [])
        self.assertTrue(replay.stopped)
        self.assertEqual(len(self.calls), 1)

    async def test_opening_receipt_reflects_committed_round_and_recovers_via_status(self):
        start = self.event(1, "", parts=[self.At("66"), self.Plain(" 来局猜角色吧")])
        persisted = Game(self.root / "rounds.sqlite3", Catalog(self.root / "catalog.sqlite3"))
        room = json.dumps(("qq-one", "66", "101"))

        async def verify_before_sending(text):
            with closing(persisted.connect()) as db:
                state = persisted.load(db, room)
            self.assertTrue(state["active"])
            self.assertIn(f"已开局 #{state['id'][:6].upper()}｜还剩 10 次", text)
            raise OSError("simulated adapter failure")

        start.send = verify_before_sending
        with self.assertRaises(OSError):
            await self.plugin.on_group_game(start)
        again = self.event(2, "来局猜角色")
        await self.plugin.on_group_game(again)
        status = self.event(3, "猜角色 状态")
        await self.plugin.on_group_game(status)
        self.assertEqual(again.sent, status.sent)
        self.assertRegex(status.sent[0], r"进行中 #[0-9A-F]{6}｜还剩 10 次")
        self.assertTrue(status.stopped)
        self.assertEqual(self.calls, [])

    async def test_review_timeout_keeps_first_settlement(self):
        await self.plugin.on_group_game(self.event(1, "来局猜角色"))

        async def too_slow(**payload):
            self.calls.append(payload)
            await asyncio.sleep(1)

        terminal = self.event(2, "猜 角色1")
        with patch.object(self, "text_chat", too_slow), patch.object(self.module, "REVIEW_TIMEOUT", 0.01):
            await self.plugin.on_group_game(terminal)
        self.assertEqual(len(terminal.sent), 1)
        self.assertIn("答案：角色1", terminal.sent[0])
        self.assertEqual(len(self.calls), 1)

    async def test_sleep_blocks_slash_without_mutating_state(self):
        await self.plugin.on_group_game(self.event(1, "来局猜角色"))
        self.sleeping = True
        asleep = self.event(2, "/猜 角色1")
        await self.plugin.on_group_game(asleep)
        self.assertTrue(asleep.stopped)
        self.assertEqual(asleep.sent, [])
        self.assertEqual(self.calls, [])
        self.sleeping = False
        status = self.event(3, "猜角色 状态")
        await self.plugin.on_group_game(status)
        self.assertIn("还剩 10 次", status.sent[0])

    async def test_sleep_at_reply_boundary_suppresses_opening_message(self):
        handle = self.plugin.game.handle

        def open_as_sleep_begins(*args):
            notice = handle(*args)
            self.sleeping = True
            return notice

        start = self.event(1, "来局猜角色")
        with patch.object(self.plugin.game, "handle", open_as_sleep_begins):
            await self.plugin.on_group_game(start)
        self.assertTrue(start.stopped)
        self.assertEqual(start.sent, [])
        self.assertEqual(self.calls, [])
        self.sleeping = False
        status = self.event(2, "猜角色 状态")
        await self.plugin.on_group_game(status)
        self.assertRegex(status.sent[0], r"进行中 #[0-9A-F]{6}｜还剩 10 次")

    async def test_sleep_during_latest_round_check_suppresses_review(self):
        await self.plugin.on_group_game(self.event(1, "来局猜角色"))
        is_latest = self.plugin.game.is_latest

        def latest_as_sleep_begins(*args):
            latest = is_latest(*args)
            self.sleeping = True
            return latest

        terminal = self.event(2, "猜 角色1")
        with patch.object(self.plugin.game, "is_latest", latest_as_sleep_begins):
            await self.plugin.on_group_game(terminal)
        self.assertEqual(len(terminal.sent), 1)
        self.assertIn("答案：角色1", terminal.sent[0])
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
