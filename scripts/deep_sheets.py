#!/usr/bin/env python3
"""Adaptive temporal sampling and timestamped contact sheets for deep clip review (SPLICE87).

  deep_sheets.py CATALOG [OUTDIR] [--ids-file F] [--analysis DIR] [--cell 240] [--cols 6] [--max-frames 24] [--force]

Per materialised video with privacy='ok', inside the recording window and not excluded:
  timestamps = union of shot boundaries (analyze_footage.py clips/*.json under --analysis), dialogue
  segment starts (the catalogue's `segments`, from transcribe.py) and a duration-adaptive grid (every
  1.5 s up to 15 s, 2.5 s up to 60 s, 5 s beyond), thinned to --max-frames with boundary and dialogue
  frames kept first (they take at most 60 % of the frames).
Frames are extracted with fast seek and downscaled into a temporary folder, then deleted.
One sheet per clip; short clips are packed several to a sheet. Cells are labelled "CODE @ m:ss.s" and
carry the nearest transcript line.
OUTDIR defaults to <project>/.film-editor/analysis/deep. Writes OUTDIR/<pack>.jpg and OUTDIR/<pack>.json (codes, timestamps, transcript lines with confidence
flags). A pack is rebuilt only when its inputs change. Needs ffmpeg and Swift on macOS (contact_sheet.swift).
Viewing the sheets in an agent session needs the per-environment approval in editing/state.md.
"""
import argparse, hashlib, json, os, re, shutil, sqlite3, subprocess, sys, tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from media_catalog import default_dir, private_out  # noqa: E402
from triage_sheets import ensure_columns, sheet_binary  # noqa: E402


def grid(d):
    step = 1.5 if d <= 15 else 2.5 if d <= 60 else 5.0
    t, out = min(0.3, d / 4), []
    while t < d - 0.2: out.append(round(t, 2)); t += step
    return out or [round(d / 2, 2)]


def shots_for(analysis, local_path):
    """Shot starts (+0.4 s) from analyze_footage.py's per-clip cache, matched by file name."""
    if not analysis or not local_path: return []
    name = os.path.basename(local_path)
    for f in Path(analysis, "clips").glob("*.json"):
        try: j = json.loads(f.read_text())
        except (OSError, ValueError): continue
        if os.path.basename(j.get("file") or "") == name:
            return [round(float(s.get("start", 0)) + 0.4, 2) for s in j.get("shots", [])]
    return []


def choose(d, shots, dialogue, mx):
    keep = sorted({t for t in shots + dialogue if 0 <= t < d})
    if len(keep) > mx * 0.6:                        # thin evenly
        step = len(keep) / (mx * 0.6); keep = [keep[int(i * step)] for i in range(int(mx * 0.6))]
    rest = [t for t in grid(d) if all(abs(t - k) > 0.7 for k in keep)]
    room = mx - len(keep)
    if len(rest) > room > 0:
        step = len(rest) / room; rest = [rest[int(i * step)] for i in range(room)]
    elif room <= 0: rest = []
    return sorted(keep + rest)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("catalog"); ap.add_argument("outdir", nargs="?")
    ap.add_argument("--ids-file"); ap.add_argument("--analysis"); ap.add_argument("--cell", type=int, default=240)
    ap.add_argument("--max-frames", type=int, default=24); ap.add_argument("--force", action="store_true")
    ap.add_argument("--cols", type=int, default=6)
    a = ap.parse_args()
    if not shutil.which("ffmpeg"):
        sys.exit("missing dependency: ffmpeg not found on PATH. Install ffmpeg (macOS: brew install ffmpeg) and retry.")
    con = sqlite3.connect(a.catalog)
    ensure_columns(con)
    rows = con.execute("""SELECT id, code, local_path, duration, created, subject_role FROM assets WHERE kind='video'
        AND fetch_state='done' AND privacy='ok' AND coalesce(in_window,1)=1 AND excluded IS NULL ORDER BY created""").fetchall()
    if a.ids_file:
        want = set(Path(a.ids_file).read_text().split()); rows = [r for r in rows if r[0] in want or r[1] in want]
    out = private_out(a.outdir or default_dir(a.catalog, "analysis/deep")); out.mkdir(parents=True, exist_ok=True)
    # pack: long clips alone, short clips grouped up to max-frames cells
    packs, cur, n = [], [], 0
    for r in rows:
        d = r[3] or 0
        segs = con.execute("SELECT t0,t1,text,conf,src,lang FROM segments WHERE asset_id=? AND kind='speech' ORDER BY t0", (r[0],)).fetchall()
        ts = choose(d, shots_for(a.analysis, r[2]), [round(s[0] + 0.3, 2) for s in segs], a.max_frames)
        code = r[1] or re.sub(r"[^A-Za-z0-9_-]", "_", r[0].split(":")[-1])[:8]
        item = dict(id=r[0], code=code, path=r[2], duration=d, created=r[4] or "", role=r[5], ts=ts,
                    transcript=[dict(t0=s[0], t1=s[1], text=s[2], conf=s[3], flags=json.loads(s[4] or "{}").get("flags", []),
                                     lang=s[5]) for s in segs])
        if n + len(ts) > a.max_frames and cur: packs.append(cur); cur, n = [], 0
        cur.append(item); n += len(ts)
    if cur: packs.append(cur)
    built = 0; binary = None
    for pack in packs:
        name = f"deep_{pack[0]['code']}" + (f"-{pack[-1]['code']}" if len(pack) > 1 else "")
        digest = hashlib.sha1(json.dumps([(p["id"], p["ts"], len(p["transcript"])) for p in pack]).encode()).hexdigest()[:12]
        meta = out / f"{name}.json"
        if not a.force and meta.exists() and json.loads(meta.read_text()).get("digest") == digest and (out / f"{name}.jpg").exists():
            continue
        binary = binary or sheet_binary()
        with tempfile.TemporaryDirectory(prefix="fe-deep-") as tmp:
            items = []
            for p in pack:
                for t in p["ts"]:
                    f = Path(tmp) / f"{p['code']}_{t:07.2f}.jpg"
                    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-ss", str(t), "-i", p["path"], "-frames:v", "1",
                                    "-vf", f"scale='if(gt(iw,ih),{a.cell * 2},-2)':'if(gt(iw,ih),-2,{a.cell * 2})'", "-q:v", "5", str(f)],
                                   capture_output=True)
                    lab = f"{p['code']} @ {int(t // 60)}:{t % 60:04.1f}"
                    near = [s for s in p["transcript"] if s["t0"] - 0.5 <= t <= s["t1"] + 0.5]
                    items.append(dict(image=str(f), label=lab, sub=("“" + near[0]["text"][:40] + "”") if near else None))
            spec = Path(tmp) / "spec.json"
            spec.write_text(json.dumps(dict(columns=a.cols, cell=a.cell, title=f"{name} · {pack[0]['created'][:10]}", items=items)))
            subprocess.run([str(binary), str(spec), str(out / f"{name}.jpg")], check=True)
        meta.write_text(json.dumps(dict(digest=digest, clips=[{k: v for k, v in p.items() if k != "path"} for p in pack]),
                                   ensure_ascii=False, indent=1))
        built += 1
    print(json.dumps(dict(clips=len(rows), packs=len(packs), built=built)))


if __name__ == "__main__":
    main()
