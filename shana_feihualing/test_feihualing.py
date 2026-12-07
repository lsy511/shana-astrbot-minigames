"""Offline unit tests for astrbot_plugin_shana_feihualing."""
from pathlib import Path
import random
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from build_corpus import build_sqlite  # noqa: E402
from plugin.corpus import Corpus  # noqa: E402
from plugin.game import Game  # noqa: E402


SAMPLE_LINES = [
    ("床前明月光", "静夜思", "李白", 1),
    ("举头望明月", "静夜思", "李白", 1),
    ("海上生明月", "望月怀远", "张九龄", 1),
    ("明月松间照", "山居秋暝", "王维", 1),
    ("春风又绿江南岸", "泊船瓜洲", "王安石", 1),
    ("明月何时照我还", "泊船瓜洲", "王安石", 1),
    ("月落乌啼霜满天", "枫桥夜泊", "张继", 1),
    ("秦时明月汉时关", "出塞", "王昌龄", 2),
    ("春花秋月何时了", "虞美人", "李煜", 1),
    ("今夜鄜州月", "月夜", "杜甫", 2),
    ("花间一壶酒", "月下独酌", "李白", 1),
    ("花落知多少", "春晓", "孟浩然", 1),
    ("夜来风雨声", "春晓", "孟浩然", 1),
    ("人面不知何处去", "题都城南庄", "崔护", 1),
    ("桃花依旧笑春风", "题都城南庄", "崔护", 1),
    ("霜叶红于二月花", "山行", "杜牧", 1),
]


def _build_test_corpus(path: Path) -> Corpus:
    records = {text: (text, text, title, author, tier) for text, title, author, tier in SAMPLE_LINES}
    build_sqlite(records, path)
    return Corpus(path)


class FeihualingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.corpus = _build_test_corpus(self.tmp_path / "poetry.sqlite3")
        self.game = Game(self.tmp_path / "rounds.sqlite3", self.corpus, rng=random.Random(42))
        self.room = '["aiocqhttp", "10000", "20001"]'

    def tearDown(self):
        self.tmp.cleanup()

    def test_idle_ignores_normal_chat(self):
        self.assertIsNone(self.game.handle(self.room, "m1", "今天晚饭吃什么？", now=100))
        self.assertIsNone(self.game.handle(self.room, "m2", "明月几时有", now=101))

    def test_start_with_rare_char_rejected(self):
        notice = self.game.handle(self.room, "m1", "飞花令 霜", now=100)
        self.assertIsNotNone(notice)
        self.assertIn("较少", notice.text)
        self.assertIsNone(self.game.handle(self.room, "m2", "继续聊天", now=102))

    def test_strict_play_duplicate_and_surrender_with_review(self):
        start = self.game.handle(self.room, "m1", "飞花令 月", now=100)
        self.assertIsNotNone(start)
        self.assertIn("「月」", start.text)

        no_kw = self.game.handle(self.room, "m2", "春眠不觉晓", now=110)
        self.assertIn("没有「月」字", no_kw.text)

        unknown = self.game.handle(self.room, "m3", "我自横刀向月笑", now=115)
        self.assertIn("没查到", unknown.text)
        self.assertIn("切换休闲", unknown.text)

        ok = self.game.handle(self.room, "m4", "床前明月光，疑是地上霜", now=120)
        self.assertIn("李白《静夜思》", ok.text)
        self.assertIn("夏娜：", ok.text)
        self.assertIn("第 1 回合完成", ok.text)
        self.assertIsNone(ok.review)
        self.assertIsNotNone(ok.turn_context)
        self.assertEqual(ok.turn_context["keyword"], "月")
        self.assertEqual(ok.turn_context["turns"], 1)
        self.assertIn("月", ok.turn_context["bot_line"])
        self.assertIn("《", ok.turn_context["bot_source"])

        dup = self.game.handle(self.room, "m5", "床前明月光", now=125)
        self.assertIn("已经用过", dup.text)

        end = self.game.handle(self.room, "m6", "认输", now=130)
        self.assertIn("已恢复正常私聊", end.text)
        self.assertIn("1 回合", end.text)
        self.assertIsNotNone(end.review)
        self.assertEqual(end.review["keyword"], "月")
        self.assertEqual(end.review["turns"], 1)
        self.assertTrue(len(end.review["recent_lines"]) >= 2)
        self.assertTrue(self.game.is_latest(self.room, end.review["id"]))

        self.game.save_review(end.review["id"], "这局月字令接得不错。")
        recent = self.game.recent_context(self.room, now=200)
        self.assertEqual(len(recent), 1)
        self.assertEqual(recent[0]["夏娜点评"], "这局月字令接得不错。")
        self.assertEqual(self.game.recent_context(self.room, now=10000), [])

        self.assertIsNone(self.game.handle(self.room, "m7", "好累呀", now=135))

    def test_zero_turn_surrender_skips_review(self):
        self.game.handle(self.room, "m1", "飞花令 月", now=100)
        end = self.game.handle(self.room, "m2", "认输", now=110)
        self.assertIsNone(end.review)

    def test_is_latest_becomes_false_on_new_round(self):
        self.game.handle(self.room, "m1", "飞花令 月", now=100)
        self.game.handle(self.room, "m2", "床前明月光", now=110)
        end = self.game.handle(self.room, "m3", "认输", now=120)
        first_id = end.review["id"]
        self.game.handle(self.room, "m4", "飞花令 月", now=130)
        self.assertFalse(self.game.is_latest(self.room, first_id))

    def test_switch_casual_and_hints(self):
        self.game.handle(self.room, "m1", "飞花令 月", now=100)
        sw = self.game.handle(self.room, "m2", "切换休闲", now=105)
        self.assertIn("休闲模式", sw.text)

        short_msg = self.game.handle(self.room, "m3", "明月", now=108)
        self.assertIn("4–16 字", short_msg.text)

        custom_ok = self.game.handle(self.room, "m4", "今宵明月照归途", now=110)
        self.assertIn("休闲模式通过", custom_ok.text)
        self.assertIn("第 1 回合完成", custom_ok.text)

        for idx in range(3):
            hint = self.game.handle(self.room, f"h{idx}", "提示", now=120 + idx)
            self.assertIn("提示（剩", hint.text)
        exhausted = self.game.handle(self.room, "h3", "提示", now=125)
        self.assertIn("用完", exhausted.text)

    def test_timeout_releases_chat(self):
        self.game.handle(self.room, "m1", "飞花令 月", timeout_seconds=300, now=100)
        passed = self.game.handle(self.room, "m2", "睡了吗", timeout_seconds=300, now=401)
        self.assertIsNone(passed)
        stats = self.game.handle(self.room, "m3", "飞花令 战绩", timeout_seconds=300, now=405)
        self.assertIn("超时 1", stats.text)

    def test_message_id_deduplication(self):
        first = self.game.handle(self.room, "dup-1", "飞花令 月", now=100)
        second = self.game.handle(self.room, "dup-1", "飞花令 月", now=100)
        self.assertIsNotNone(first)
        self.assertIsNone(second)


if __name__ == "__main__":
    unittest.main()
