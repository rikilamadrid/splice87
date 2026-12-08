#!/usr/bin/env python3
"""Import poster-triage notes into the catalogue and compute a fetch priority (SPLICE87).

  triage_merge.py CATALOG NOTES_DIR [--config PRODUCTION.json | --subject-key KEY]
                  [--fetch-list OUT.txt] [--threshold 4.0]

NOTES_DIR holds one JSON list per triage sheet, named after it (sheet_001.json, photo_sheet_001.json).
Each note (format in references/media-intelligence.md):
  {"code": "V0012", "<subject key>": "yes|likely|unclear|no", "others": ["..."], "potential": 0-5,
   "categories": ["..."], "fetch": "must|should|maybe|no", "sensitive": false, "description": "..."}
The subject key comes from --subject-key, else the config's subject.key, else "subject".

- each note is stored in `visual` (reviewer='poster-triage') and in assets.triage; re-importing replaces it
- sensitive=true sets a manual privacy hold (privacy='manual'): never drawn on a sheet or viewed again
- priority = fetch weight (must 4, should 2.5, maybe 1) + potential x 0.6 + subject presence (yes 1.5,
  likely 1, unclear 0.3) + audio signal (speech 0.8, laughter 0.8, cheering 0.3, from Photos sound labels)
  + 0.5 for clips of 8 s or more + 0.7 for favourites. `boundaries.py apply` later adds the role weight.
--fetch-list writes the ids at or above the threshold with privacy='ok', highest first, for
`media_catalog.py fetch --ids-file`.
"""
import argparse, datetime as dt, json, sqlite3, sys
from pathlib import Path

FETCH_W = {"must": 4.0, "should": 2.5, "maybe": 1.0, "no": 0.0}
SUBJ_W = {"yes": 1.5, "likely": 1.0, "unclear": 0.3, "no": 0.0}


def priority(note, meta, favorite, subject_key):
    m = meta or {}
    sounds = set(m.get("search", {}).get("sounds") or []); dur = m.get("duration") or 0
    audio = (0.8 if "Speech" in sounds else 0) + (0.8 if "Laughter" in sounds else 0) + (0.3 if "Cheering" in sounds else 0)
    length = 0.5 if dur >= 8 else 0.0
    return round(FETCH_W.get(note.get("fetch"), 0) + float(note.get("potential") or 0) * 0.6 +
                 SUBJ_W.get(note.get(subject_key), 0) + audio + length + (0.7 if favorite else 0), 2)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("catalog"); ap.add_argument("notes")
    ap.add_argument("--config"); ap.add_argument("--subject-key")
    ap.add_argument("--fetch-list"); ap.add_argument("--threshold", type=float, default=4.0)
    a = ap.parse_args()
    key = a.subject_key
    if not key and a.config:
        key = json.loads(Path(a.config).read_text()).get("subject", {}).get("key")
    key = key or "subject"
    con = sqlite3.connect(a.catalog, timeout=60)
    have = {r[1] for r in con.execute("PRAGMA table_info(assets)")}
    if "code" not in have:
        sys.exit("the catalogue has no codes yet: run triage_sheets.py first")
    for c, t in (("triage", "TEXT"), ("priority", "REAL"), ("meta", "TEXT")):
        if c not in have:
            con.execute(f"ALTER TABLE assets ADD COLUMN {c} {t}")
    codes = {c: (i, m, fav) for c, i, m, fav in con.execute("SELECT code, id, meta, favorite FROM assets WHERE code IS NOT NULL")}
    n = held = unknown = 0; t = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    for f in sorted(Path(a.notes).glob("*sheet_*.json")):
        for note in json.loads(f.read_text()):
            c = note.get("code")
            if c not in codes:
                unknown += 1; continue
            aid, meta, fav = codes[c]
            pr = priority(note, json.loads(meta or "{}"), fav, key)
            con.execute("DELETE FROM visual WHERE asset_id=? AND reviewer='poster-triage'", (aid,))
            con.execute("INSERT INTO visual(asset_id,t0,t1,note,people,tags,scores,reviewer,sheet,created) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (aid, None, None, note.get("description"),
                         json.dumps([note.get(key)] + (note.get("others") or []), ensure_ascii=False),
                         json.dumps(note.get("categories") or []), json.dumps(dict(potential=note.get("potential"), fetch=note.get("fetch"))),
                         "poster-triage", f.stem, t))
            con.execute("UPDATE assets SET triage=?, priority=? WHERE id=?", (json.dumps(note, ensure_ascii=False), pr, aid))
            if note.get("sensitive"):
                con.execute("UPDATE assets SET privacy='manual', privacy_reason='triage: sensitive' WHERE id=?", (aid,)); held += 1
            n += 1
    con.commit()
    rows = con.execute("SELECT id, code, priority, filesize FROM assets WHERE priority>=? AND privacy='ok' ORDER BY priority DESC",
                       (a.threshold,)).fetchall()
    gb = sum(r[3] or 0 for r in rows) / 1e9
    if a.fetch_list:
        Path(a.fetch_list).write_text("\n".join(r[0] for r in rows) + ("\n" if rows else ""))
    print(json.dumps(dict(notes=n, unknown_codes=unknown, sensitive_held=held, candidates=len(rows),
                          candidates_gb=round(gb, 2), threshold=a.threshold, subject_key=key)))


if __name__ == "__main__":
    main()
