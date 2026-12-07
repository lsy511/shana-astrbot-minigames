"""Offline SQLite poetry corpus builder for astrbot_plugin_shana_feihualing.

Usage:
    python build_corpus.py --download --output plugin/poetry.sqlite3
    python build_corpus.py --source ./chinese-poetry-dir --output plugin/poetry.sqlite3
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import sys
import urllib.error
import urllib.request

_BUILD_DEPS = Path(__file__).resolve().parent / "_build_deps"
if _BUILD_DEPS.is_dir() and str(_BUILD_DEPS) not in sys.path:
    sys.path.insert(0, str(_BUILD_DEPS))

HOT_CHARS = tuple(
    "花月春风雪山水云酒梦夜秋雨江日心人归红白青绿柳梅竹松烟霜露星天海楼桥舟马灯寒暖长明清"
)
CLAUSE_SPLIT_RE = re.compile(r"[。！？；，、\n\r]+")
BRACKET_NOTE_RE = re.compile(r"[（(【\[《〈].*?[）)】\]》〉]")
PURE_CJK_RE = re.compile(r"^[\u4e00-\u9fff]{4,16}$")

# Open-source classic chinese-poetry JSON endpoints (Tier 1 & Tier 2)
DEFAULT_SOURCES = [
    (
        "tangshisanbaishou",
        1,
        "https://raw.githubusercontent.com/chinese-poetry/chinese-poetry/master/%E8%92%99%E5%AD%A6/tangshisanbaishou.json",
    ),
    (
        "songcisanbaishou",
        1,
        "https://raw.githubusercontent.com/chinese-poetry/chinese-poetry/master/%E5%AE%8B%E8%AF%8D/%E5%AE%8B%E8%AF%8D%E4%B8%89%E7%99%BE%E9%A6%96.json",
    ),
    (
        "qianjiashi",
        1,
        "https://raw.githubusercontent.com/chinese-poetry/chinese-poetry/master/%E8%92%99%E5%AD%A6/qianjiashi.json",
    ),
    (
        "tang_0",
        2,
        "https://raw.githubusercontent.com/chinese-poetry/chinese-poetry/master/%E5%85%A8%E5%94%90%E8%AF%97/poet.tang.0.json",
    ),
    (
        "tang_1000",
        2,
        "https://raw.githubusercontent.com/chinese-poetry/chinese-poetry/master/%E5%85%A8%E5%94%90%E8%AF%97/poet.tang.1000.json",
    ),
    (
        "tang_2000",
        2,
        "https://raw.githubusercontent.com/chinese-poetry/chinese-poetry/master/%E5%85%A8%E5%94%90%E8%AF%97/poet.tang.2000.json",
    ),
    (
        "tang_3000",
        2,
        "https://raw.githubusercontent.com/chinese-poetry/chinese-poetry/master/%E5%85%A8%E5%94%90%E8%AF%97/poet.tang.3000.json",
    ),
    (
        "tang_4000",
        2,
        "https://raw.githubusercontent.com/chinese-poetry/chinese-poetry/master/%E5%85%A8%E5%94%90%E8%AF%97/poet.tang.4000.json",
    ),
    (
        "songci_0",
        2,
        "https://raw.githubusercontent.com/chinese-poetry/chinese-poetry/master/%E5%AE%8B%E8%AF%8D/ci.song.0.json",
    ),
    (
        "songci_1000",
        2,
        "https://raw.githubusercontent.com/chinese-poetry/chinese-poetry/master/%E5%AE%8B%E8%AF%8D/ci.song.1000.json",
    ),
    (
        "songci_2000",
        2,
        "https://raw.githubusercontent.com/chinese-poetry/chinese-poetry/master/%E5%AE%8B%E8%AF%8D/ci.song.2000.json",
    ),
]


def _get_converter():
    try:
        import opencc  # type: ignore

        cc = opencc.OpenCC("t2s")
        return cc.convert
    except Exception:
        pass
    try:
        import zhconv  # type: ignore

        return lambda s: zhconv.convert(s, "zh-cn")
    except Exception:
        pass
    return lambda s: s


def _fetch_json(url: str, timeout: int = 25):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "shana-feihualing-corpus-builder/0.1"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _iter_items_from_payload(payload):
    if isinstance(payload, list):
        for item in payload:
            yield from _iter_items_from_payload(item)
        return
    if isinstance(payload, dict):
        if "paragraphs" in payload:
            yield payload
            return
        content = payload.get("content")
        if isinstance(content, list):
            if content and all(isinstance(x, str) for x in content):
                yield payload
            else:
                for sub in content:
                    yield from _iter_items_from_payload(sub)


def _extract_lines(item: dict, tier: int, to_simplified) -> list[tuple[str, str, str, str, int]]:
    title = to_simplified(
        str(item.get("title") or item.get("rhythmic") or item.get("chapter") or "无题").strip()
    )
    author = to_simplified(str(item.get("author") or "佚名").strip())
    raw_parts = item.get("paragraphs") or item.get("content") or []
    if isinstance(raw_parts, str):
        raw_parts = [raw_parts]
    if not isinstance(raw_parts, list):
        return []

    results = []
    for part in raw_parts:
        if not isinstance(part, str):
            continue
        cleaned_part = BRACKET_NOTE_RE.sub("", to_simplified(part)).strip()
        for clause in CLAUSE_SPLIT_RE.split(cleaned_part):
            clause = clause.strip()
            if not clause or not PURE_CJK_RE.match(clause):
                continue
            results.append((clause, clause, title, author, tier))
    return results


def build_sqlite(records: dict[str, tuple[str, str, str, str, int]], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(".sqlite3.tmp")
    if tmp_path.exists():
        tmp_path.unlink()

    with closing(sqlite3.connect(tmp_path)) as db:
        db.execute(
            """
            CREATE TABLE lines(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT NOT NULL,
                norm TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                author TEXT NOT NULL,
                tier INTEGER NOT NULL DEFAULT 2
            )
            """
        )
        db.execute(
            """
            CREATE TABLE char_index(
                ch TEXT NOT NULL,
                line_id INTEGER NOT NULL,
                tier INTEGER NOT NULL DEFAULT 2,
                PRIMARY KEY(ch, line_id)
            )
            """
        )
        line_rows = list(records.values())
        db.executemany(
            "INSERT INTO lines(text, norm, title, author, tier) VALUES(?, ?, ?, ?, ?)",
            line_rows,
        )
        inserted = db.execute("SELECT id, norm, tier FROM lines").fetchall()
        index_rows = []
        for line_id, norm, tier in inserted:
            for ch in set(norm):
                index_rows.append((ch, line_id, tier))
        db.executemany(
            "INSERT INTO char_index(ch, line_id, tier) VALUES(?, ?, ?)",
            index_rows,
        )
        db.execute("CREATE INDEX idx_lines_norm ON lines(norm)")
        db.execute("CREATE INDEX idx_char_tier ON char_index(ch, tier, line_id)")
        db.commit()
        db.execute("VACUUM")

    if output_path.exists():
        output_path.unlink()
    tmp_path.replace(output_path)


def print_stats(output_path: Path) -> None:
    with closing(sqlite3.connect(output_path)) as db:
        total = db.execute("SELECT COUNT(*) FROM lines").fetchone()[0]
        tier1 = db.execute("SELECT COUNT(*) FROM lines WHERE tier = 1").fetchone()[0]
        hot_summary = []
        for ch in HOT_CHARS[:12]:
            cnt = db.execute("SELECT COUNT(*) FROM char_index WHERE ch = ?", (ch,)).fetchone()[0]
            hot_summary.append(f"{ch}:{cnt}")
    size_kb = output_path.stat().st_size / 1024
    print(f"Built {output_path} ({size_kb:.1f} KB)")
    print(f"Total lines: {total} (Tier 1: {tier1})")
    print("Hot char coverage:", ", ".join(hot_summary))


def main() -> int:
    parser = argparse.ArgumentParser(description="Build poetry.sqlite3 for Feihualing.")
    parser.add_argument("--download", action="store_true", help="Download open-source chinese-poetry JSONs.")
    parser.add_argument("--source", type=Path, help="Local JSON file or directory containing JSON files.")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parent / "plugin" / "poetry.sqlite3",
        help="Output SQLite path.",
    )
    args = parser.parse_args()

    if not args.download and not args.source:
        parser.error("Specify either --download or --source <path>")

    to_simplified = _get_converter()
    records: dict[str, tuple[str, str, str, str, int]] = {}

    def merge_payload(payload, tier: int):
        for item in _iter_items_from_payload(payload):
            for text, norm, title, author, line_tier in _extract_lines(item, tier, to_simplified):
                existing = records.get(norm)
                if existing is None or line_tier < existing[4]:
                    records[norm] = (text, norm, title, author, line_tier)

    if args.source:
        src = args.source
        files = [src] if src.is_file() else sorted(src.rglob("*.json"))
        for file_path in files:
            tier = 1 if any(k in file_path.name.lower() for k in ("sanbaishou", "qianjiashi")) else 2
            payload = json.loads(file_path.read_text(encoding="utf-8"))
            merge_payload(payload, tier)

    if args.download:
        for name, tier, url in DEFAULT_SOURCES:
            try:
                print(f"Fetching {name} ...")
                payload = _fetch_json(url)
                merge_payload(payload, tier)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                print(f"Warning: failed to fetch {name}: {exc}")

    if not records:
        print("Error: no poetry lines collected.")
        return 1

    build_sqlite(records, args.output)
    print_stats(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
