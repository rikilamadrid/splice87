#!/usr/bin/env python3
"""Labelled poster contact sheets for every catalogued asset, before any original is downloaded (SPLICE87).

Draws each asset's poster: the media source's own local preview (an Apple Photos derivative JPEG, read in
place) or a frame from `media_catalog.py posters`. Never the original. Needs Swift on macOS (the
CoreGraphics renderer `contact_sheet.swift`, compiled once by swift_tools.py and cached under <data home>/cache/bin).
The other sheet makers (analyze_footage.py, photo_ingest.py) tile with ffmpeg and cannot label cells without
drawtext; this one always labels each cell with its code and a sub-line.

Only assets with privacy='ok' are drawn: automatic holds ('hold') and manual or triage holds ('manual')
are left out, because a sheet exists to be viewed. Viewing a sheet in an agent session still needs this
project's and this environment's approval in editing/state.md (references/media-intelligence.md).
Assets outside the recording window or excluded by `boundaries.py` are left out too.

Each asset gets a stable short code (V0001... for videos, P0001... for photos) stored in the catalogue,
assigned in capture order and never reused.

  triage_sheets.py CATALOG [OUTDIR] [--per 30] [--cols 6] [--cell 300] [--kind video|photo] [--where SQL]
OUTDIR defaults to <project>/.film-editor/analysis/triage (next to the catalogue). Writes OUTDIR/sheet_NNN.jpg (photo_sheet_NNN.jpg for photos) and OUTDIR/index.json
  {sheet: {digest, items: [{code, id, created, duration, sounds, actions}]}}
Re-runs only redraw sheets whose contents changed. Sub-line sound letters come from Apple Photos'
sound labels when present: S speech, b babble, L laughter, C cheering, A applause, Sg singing, M music.
"""
import argparse, hashlib, json, os, sqlite3, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import swift_tools  # noqa: E402
from media_catalog import default_dir, private_out  # noqa: E402
ABBR = {"Speech": "S", "Babble": "b", "Laughter": "L", "Cheering": "C", "Applause": "A", "Singing": "Sg",
        "Music": "M", "Crying": "Cr", "Dog": "D"}
COLS = (("code", "TEXT"), ("meta", "TEXT"), ("poster", "TEXT"), ("in_window", "INTEGER"), ("excluded", "TEXT"),
        ("subject_role", "TEXT"), ("role_basis", "TEXT"), ("triage", "TEXT"), ("priority", "REAL"))


def sheet_binary():
    """The cached contact_sheet binary (compiled once per source version by swift_tools.py)."""
    return swift_tools.compiled("contact_sheet", "labelled contact sheets (CoreGraphics)")


def ensure_columns(con):
    have = {r[1] for r in con.execute("PRAGMA table_info(assets)")}
    if not have:
        sys.exit("no `assets` table: create the catalogue with media_catalog.py first")
    for c, t in COLS:
        if c not in have:
            con.execute(f"ALTER TABLE assets ADD COLUMN {c} {t}")


def assign_codes(con, kind):
    prefix = "V" if kind == "video" else "P"
    n = con.execute("SELECT count(*) FROM assets WHERE code LIKE ?", (prefix + "%",)).fetchone()[0]
    for (aid,) in con.execute("SELECT id FROM assets WHERE kind=? AND code IS NULL ORDER BY created, id", (kind,)).fetchall():
        n += 1; con.execute("UPDATE assets SET code=? WHERE id=?", (f"{prefix}{n:04d}", aid))
    con.commit()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("catalog"); ap.add_argument("outdir", nargs="?")
    ap.add_argument("--per", type=int, default=30); ap.add_argument("--cols", type=int, default=6)
    ap.add_argument("--cell", type=int, default=300); ap.add_argument("--kind", default="video", choices=["video", "photo"])
    ap.add_argument("--where", default="1=1", help="extra SQL filter on assets (trusted input)")
    a = ap.parse_args()
    con = sqlite3.connect(a.catalog)
    ensure_columns(con)
    assign_codes(con, a.kind)
    rows = con.execute("SELECT code, id, created, meta, poster FROM assets WHERE kind=? AND privacy='ok' "
                       "AND poster IS NOT NULL AND coalesce(in_window,1)=1 AND excluded IS NULL AND (" + a.where + ") "
                       "ORDER BY created, id", (a.kind,)).fetchall()
    out = private_out(a.outdir or default_dir(a.catalog, "analysis/triage")); out.mkdir(parents=True, exist_ok=True)
    binary = None
    index = {}
    for s in range(0, len(rows), a.per):
        chunk = rows[s:s + a.per]
        name = f"{a.kind}_sheet_{s // a.per + 1:03d}.jpg" if a.kind != "video" else f"sheet_{s // a.per + 1:03d}.jpg"
        items, entries = [], []
        for code, aid, created, meta, poster in chunk:
            m = json.loads(meta or "{}"); d = m.get("duration") or 0; created = created or ""
            snd = "".join(ABBR.get(x, "") for x in (m.get("search", {}).get("sounds") or []))
            sub = f"{created[5:10]} {int(d // 60)}:{int(d % 60):02d} {snd}".strip()
            items.append(dict(image=poster, label=code, sub=sub))
            entries.append(dict(code=code, id=aid, created=created, duration=d,
                                sounds=m.get("search", {}).get("sounds"), actions=m.get("search", {}).get("human_actions")))
        title = (f"{name}  ·  {(chunk[0][2] or '')[:10]} → {(chunk[-1][2] or '')[:10]}  ·  "
                 "S speech  b babble  L laughter  C cheering  A applause")
        spec = dict(columns=a.cols, cell=a.cell, title=title, items=items)
        digest = hashlib.sha1(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:12]
        index[name] = dict(digest=digest, items=entries)
        stamp = out / (name + ".sha")
        if (out / name).exists() and stamp.exists() and stamp.read_text() == digest:
            continue
        binary = binary or sheet_binary()
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(spec, f); sp = f.name
        try:
            subprocess.run([str(binary), sp, str(out / name)], check=True)
        finally:
            os.unlink(sp)
        stamp.write_text(digest)
    (out / "index.json").write_text(json.dumps(index, indent=1, ensure_ascii=False))
    print(json.dumps(dict(sheets=len(index), assets=len(rows))))


if __name__ == "__main__":
    main()
