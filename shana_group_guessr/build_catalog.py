"""Build the group's offline character cards from a Bangumi Archive zip."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import html
import json
from pathlib import Path
import re
import sqlite3
from uuid import uuid4
from zipfile import ZipFile

from plugin.catalog import normalize

SCHEMA = """
CREATE TABLE characters(
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, original TEXT NOT NULL,
 gender TEXT NOT NULL, heat INTEGER, works INTEGER NOT NULL,
 rating INTEGER, latest INTEGER, earliest INTEGER, tags TEXT NOT NULL
);
CREATE TABLE names(key TEXT COLLATE NOCASE NOT NULL,id INTEGER NOT NULL,PRIMARY KEY(key,id)) WITHOUT ROWID;
CREATE TABLE answer_pool(id INTEGER PRIMARY KEY);
CREATE TABLE metadata(source TEXT NOT NULL);
"""
FIELDS = re.compile(r"(?m)^\s*\|\s*([^=\n\r]+?)\s*=\s*([^\n\r]+)")
ALIAS_BLOCK = re.compile(r"(?ms)^\s*\|\s*别名\s*=\s*\{(.*?)^\s*\}")
TAGS_TO_SKIP = {"日本", "动画", "anime", "bangumi", "已完结"}


def read_rows(archive, stem):
    streams = [item for item in archive.namelist()
               if Path(item).name in {stem + ".jsonlines", stem + ".jsonl"}]
    if len(streams) != 1:
        raise ValueError(f"Expected one {stem} table, found {len(streams)}")
    with archive.open(streams[0]) as handle:
        for row in handle:
            if row.strip():
                yield json.loads(row)


def clean(value, limit=80):
    return "".join(char for char in html.unescape(value or "") if char.isprintable()).strip()[:limit]


def anime_subjects(archive):
    output = {}
    for row in read_rows(archive, "subject"):
        if row.get("type") != 2 or row.get("nsfw"):
            continue
        date = row.get("date") or ""
        year = int(date[:4]) if re.match(r"^(19|20)\d\d", date) else None
        score = row.get("score")
        rating = round(score * 10) if isinstance(score, (float, int)) and 0 < score <= 10 else None
        tags = []
        for entry in (row.get("meta_tags") or []) + (row.get("tags") or []):
            tag = entry.get("name") if isinstance(entry, dict) else entry
            if not isinstance(tag, str):
                continue
            tag = clean(tag, 20)
            if tag and normalize(tag) not in TAGS_TO_SKIP and not tag.isdecimal() and tag not in tags:
                tags.append(tag)
        output[row["id"]] = (year, rating, tags[:20])
    return output


def character_row(row, subjects, appearances):
    original = clean(row.get("name"))
    if not original or not appearances:
        return None
    wiki = row.get("infobox") or ""
    fields = dict(FIELDS.findall(wiki))
    name = clean(fields.get("简体中文名") or fields.get("中文名")) or original
    aliases = [name, original, clean(fields.get("英文名")), clean(fields.get("罗马字"))]
    if block := ALIAS_BLOCK.search(wiki):
        aliases.extend(clean(part.split("=", 1)[-1]) for part in re.findall(r"\[([^\]\r\n]+)\]", block[1]))
    elif fields.get("别名") and fields["别名"] != "{":
        aliases.append(clean(fields["别名"]))
    raw_gender = normalize(clean(fields.get("性别")))
    gender = {"男": "男", "男性": "男", "♂": "男", "女": "女", "女性": "女", "♀": "女"}.get(raw_gender, "")
    tags = Counter()
    years, ratings = [], []
    for subject_id in sorted(appearances):
        year, rating, subject_tags = subjects[subject_id]
        tags.update(subject_tags)
        if year:
            years.append(year)
        if rating:
            ratings.append(rating)
    top_tags = [tag for tag, _ in sorted(tags.items(), key=lambda item: (-item[1], item[0]))[:16]]
    heat = sum(row.get(k) or 0 for k in ("collects", "comments"))
    data = (row["id"], name, original, gender, heat, len(appearances),
            max(ratings, default=None), max(years, default=None), min(years, default=None),
            json.dumps(top_tags, ensure_ascii=False, separators=(",", ":")))
    return data, sorted({normalize(alias) for alias in aliases if alias})


def build(source, destination, label):
    destination.parent.mkdir(parents=True, exist_ok=True)
    pending = destination.with_name(destination.name + "." + uuid4().hex + ".tmp")
    try:
        with ZipFile(source) as archive, closing(sqlite3.connect(pending)) as db:
            db.executescript(SCHEMA)
            subjects = anime_subjects(archive)
            appearances = defaultdict(set)
            for row in read_rows(archive, "subject-characters"):
                if row["subject_id"] in subjects:
                    appearances[row["character_id"]].add(row["subject_id"])
            for row in read_rows(archive, "character"):
                if info := character_row(row, subjects, appearances.get(row["id"])):
                    data, aliases = info
                    db.execute("INSERT INTO characters VALUES (?,?,?,?,?,?,?,?,?,?)", data)
                    db.executemany("INSERT INTO names VALUES (?,?)", ((alias, row["id"]) for alias in aliases))
            db.execute("""
                INSERT INTO answer_pool
                SELECT id FROM characters WHERE earliest IS NOT NULL AND rating IS NOT NULL
                ORDER BY heat DESC,id LIMIT 2000
            """)
            db.execute("INSERT INTO metadata VALUES (?)", (label,))
            db.commit()
            print(json.dumps({
                "characters": db.execute("SELECT count(*) FROM characters").fetchone()[0],
                "answers": db.execute("SELECT count(*) FROM answer_pool").fetchone()[0],
                "source": label,
            }, ensure_ascii=False))
        pending.replace(destination)
    finally:
        pending.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--label", default="")
    args = parser.parse_args()
    build(args.archive, args.output, args.label or args.archive.name)
