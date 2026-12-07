"""Read-only local poetry corpus lookup for Feihualing."""
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import random
import re
import sqlite3

CJK_RE = re.compile(r"^[\u4e00-\u9fff]$")
NON_CJK_RE = re.compile(r"[^\u4e00-\u9fff]+")
SPLIT_RE = re.compile(r"[，。！？；：、,.!?;:\s「」『』“”\"'（）()《》〈〉·—…]+")

HOT_CHARS = tuple(
    "花月春风雪山水云酒梦夜秋雨江日心人归红白青绿柳梅竹松烟霜露星天海楼桥舟马灯寒暖长明清"
)


@dataclass(frozen=True)
class PoemLine:
    id: int
    text: str
    norm: str
    title: str
    author: str
    tier: int

    def format_source(self) -> str:
        author = self.author.strip() or "佚名"
        title = self.title.strip() or "无题"
        return f"{author}《{title}》"


def is_cjk_char(ch: str) -> bool:
    return bool(ch and CJK_RE.match(ch))


def normalize(text: str) -> str:
    return NON_CJK_RE.sub("", text or "")


def split_clauses(text: str) -> list[str]:
    clauses: list[str] = []
    for raw in SPLIT_RE.split(text or ""):
        norm = normalize(raw)
        if norm:
            clauses.append(norm)
    return clauses


class Corpus:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        if not self.path.is_file():
            raise FileNotFoundError(f"Missing poetry corpus: {self.path}")

    def _connect(self) -> sqlite3.Connection:
        uri = f"file:{self.path.resolve()}?mode=ro"
        return sqlite3.connect(uri, uri=True)

    def count_for_char(self, ch: str) -> int:
        if not is_cjk_char(ch):
            return 0
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT COUNT(*) FROM char_index WHERE ch = ?",
                (ch,),
            ).fetchone()
            return int(row[0]) if row else 0

    def pick_random_char(self, min_lines: int = 12, rng=None) -> str:
        rng = rng or random
        with closing(self._connect()) as db:
            placeholders = ",".join("?" for _ in HOT_CHARS)
            rows = db.execute(
                f"SELECT ch, COUNT(*) AS cnt FROM char_index WHERE ch IN ({placeholders}) "
                "GROUP BY ch HAVING cnt >= ?",
                (*HOT_CHARS, min_lines),
            ).fetchall()
            if rows:
                return rng.choice([row[0] for row in rows])
            rows = db.execute(
                "SELECT ch FROM char_index GROUP BY ch HAVING COUNT(*) >= ? LIMIT 100",
                (min_lines,),
            ).fetchall()
            if rows:
                return rng.choice([row[0] for row in rows])
            rows = db.execute("SELECT ch FROM char_index LIMIT 100").fetchall()
            if not rows:
                raise ValueError("Poetry corpus is empty")
            return rng.choice([row[0] for row in rows])

    def lookup_clause(self, text: str, keyword: str) -> PoemLine | None:
        clauses = split_clauses(text)
        candidates = [c for c in clauses if keyword in c]
        whole = normalize(text)
        if keyword in whole and whole not in candidates:
            candidates.append(whole)
        if not candidates:
            return None
        with closing(self._connect()) as db:
            for norm in candidates:
                row = db.execute(
                    "SELECT id, text, norm, title, author, tier FROM lines WHERE norm = ? LIMIT 1",
                    (norm,),
                ).fetchone()
                if row:
                    return PoemLine(*row)
        return None

    def pick_reply(self, keyword: str, used_norms: set[str], rng=None) -> PoemLine | None:
        rng = rng or random
        with closing(self._connect()) as db:
            for tier in (1, 2):
                rows = db.execute(
                    "SELECT l.id, l.text, l.norm, l.title, l.author, l.tier "
                    "FROM char_index c JOIN lines l ON l.id = c.line_id "
                    "WHERE c.ch = ? AND c.tier = ? "
                    "LIMIT 400",
                    (keyword, tier),
                ).fetchall()
                pool = [PoemLine(*row) for row in rows if row[2] not in used_norms]
                if pool:
                    return rng.choice(pool)
            rows = db.execute(
                "SELECT l.id, l.text, l.norm, l.title, l.author, l.tier "
                "FROM char_index c JOIN lines l ON l.id = c.line_id "
                "WHERE c.ch = ?",
                (keyword,),
            ).fetchall()
            pool = [PoemLine(*row) for row in rows if row[2] not in used_norms]
            return rng.choice(pool) if pool else None

    def pick_hint(self, keyword: str, used_norms: set[str], rng=None) -> PoemLine | None:
        return self.pick_reply(keyword, used_norms, rng=rng)
