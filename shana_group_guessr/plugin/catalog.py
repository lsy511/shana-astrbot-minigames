"""Read-only Bangumi character index used by the group game."""
from contextlib import closing
from dataclasses import dataclass
import json
from pathlib import Path
import random
import sqlite3
import unicodedata


def normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


@dataclass(frozen=True)
class Character:
    id: int
    name: str
    original: str
    gender: str
    heat: int | None
    works: int
    rating: int | None
    latest: int | None
    earliest: int | None
    tags: tuple[str, ...]


class Catalog:
    def __init__(self, path: Path):
        self.path = path.resolve()

    def connect(self):
        db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=1)
        db.row_factory = sqlite3.Row
        return closing(db)

    @staticmethod
    def card(row):
        return Character(
            row["id"], row["name"], row["original"], row["gender"], row["heat"],
            row["works"], row["rating"], row["latest"], row["earliest"], tuple(json.loads(row["tags"])),
        )

    def get(self, character_id: int) -> Character | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM characters WHERE id=?", (character_id,)).fetchone()
            return self.card(row) if row else None

    def draw(self, previous_id: int | None) -> Character | None:
        with self.connect() as db:
            ids = [row[0] for row in db.execute(
                "SELECT id FROM answer_pool WHERE id IS NOT ? ORDER BY id", (previous_id,)
            )]
            if not ids:
                ids = [row[0] for row in db.execute("SELECT id FROM answer_pool ORDER BY id")]
        return self.get(random.choice(ids)) if ids else None

    def find(self, text: str) -> tuple[list[Character], bool]:
        term = normalize(text)
        if not term or len(term) > 80:
            return [], False
        with self.connect() as db:
            rows = db.execute("""
                SELECT c.* FROM names n JOIN characters c ON c.id=n.id
                WHERE n.key=? ORDER BY c.heat DESC,c.id LIMIT 7
            """, (term,)).fetchall()
            if rows:
                return [self.card(row) for row in rows], True
            prefix = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            alternatives = db.execute("""
                SELECT c.* FROM characters c JOIN (
                    SELECT DISTINCT id FROM names WHERE key LIKE ? ESCAPE '\\' LIMIT 60
                ) n ON c.id=n.id ORDER BY c.heat DESC,c.id LIMIT 7
            """, (prefix,)).fetchall()
        return [self.card(row) for row in alternatives], False
