#!/usr/bin/env python3
"""SPLICE87 technique search: print only the cards a film needs (progressive disclosure).

Standard library only. Reads references/techniques/INDEX.md (ID, card, family file, tags) and the family files'
cards (`## ID · Name` headings). See references/techniques/INDEX.md.

  technique_search.py --list                       ID, name and tags table
  technique_search.py --tags map,travel [--any]    cards with all (or --any) of the tags
  technique_search.py --query "phrase"             case-insensitive search over the card text
  technique_search.py --ids ST1,MP5                those cards
  --brief                                          one line per card instead of the full text

Filters combine (all must hold). Exit 0 with output, 1 when nothing matches, 2 on a usage error.
"""
import argparse
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
TECH_DIR = ROOT / "references" / "techniques"
ID_RE = re.compile(r"^[A-Z]{2}\d+$")
HEAD_RE = re.compile(r"^## ([A-Z]{2}\d+) · (.+?)\s*$")


def load_index(tech_dir=None):
    """INDEX.md rows as {id: {id, name, file, tags}} in file order."""
    path = Path(tech_dir or TECH_DIR) / "INDEX.md"
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 4 and ID_RE.match(cells[0]):
            out[cells[0]] = {"id": cells[0], "name": cells[1], "file": cells[2],
                             "tags": [t.strip().lower() for t in cells[3].split(",") if t.strip()]}
    return out


def load_cards(tech_dir=None):
    """Index rows plus the card text: {id: {..., 'text': '## ID · Name ...'}}. Cards missing from the index are
    kept with no tags; index rows with no card get empty text."""
    tech_dir = Path(tech_dir or TECH_DIR)
    cards = load_index(tech_dir)
    for fam in sorted(tech_dir.glob("*.md")):
        if fam.name == "INDEX.md":
            continue
        cur, buf = None, []

        def flush():
            if cur:
                text = "\n".join(buf).rstrip() + "\n"
                cards.setdefault(cur[0], {"id": cur[0], "name": cur[1], "file": fam.name, "tags": []})["text"] = text

        for line in fam.read_text(encoding="utf-8").splitlines():
            m = HEAD_RE.match(line)
            if m:
                flush()
                cur, buf = (m.group(1), m.group(2)), [line]
            elif line.startswith("## "):
                flush()
                cur, buf = None, []
            elif cur:
                buf.append(line)
        flush()
    for c in cards.values():
        c.setdefault("text", "")
    return cards


def search(cards, tags=None, any_tags=False, query=None, ids=None):
    res = list(cards.values())
    if ids:
        want = [i.strip().upper() for i in ids if i.strip()]
        res = [cards[i] for i in want if i in cards]
    if tags:
        want = {t.strip().lower() for t in tags if t.strip()}
        pred = any if any_tags else all
        res = [c for c in res if pred(t in c["tags"] for t in want)]
    if query:
        q = query.lower()
        res = [c for c in res if q in (c["text"] + " " + c["name"]).lower()]
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tags", help="comma-separated tags (all must match; see --any)")
    ap.add_argument("--any", action="store_true", help="any of the tags instead of all")
    ap.add_argument("--query", help="case-insensitive phrase in the card text")
    ap.add_argument("--ids", help="comma-separated card IDs")
    ap.add_argument("--list", action="store_true", help="ID, name and tags table")
    ap.add_argument("--brief", action="store_true", help="one line per card")
    a = ap.parse_args(argv)
    if not (a.list or a.tags or a.query or a.ids):
        ap.error("give --list, --tags, --query or --ids")
    cards = load_cards()
    res = search(cards, a.tags.split(",") if a.tags else None, a.any, a.query, a.ids.split(",") if a.ids else None)
    if not res:
        print("no matching cards", file=sys.stderr)
        return 1
    if a.list or a.brief:
        for c in res:
            print(f"{c['id']:<5}{c['name']}  [{', '.join(c['tags'])}]")
    else:
        print("\n".join(c["text"] for c in res).rstrip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
