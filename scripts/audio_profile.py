#!/usr/bin/env python3
"""Cached, timestamped audio profiles of sources and music (SPLICE87 skill). Standard library + ffmpeg.

One JSON per file under <project>/.film-editor/audio-profiles/, keyed by absolute path, size and mtime:
unchanged material is never re-analysed (--force re-measures). Built on audio_qa.measure/detect (per-window
bands, peaks and phase) and, for music,
music_analysis.py.

Each profile holds, with times in seconds on the file's own timeline:
  - integrated loudness, LRA, true peak; per-second short-term, momentary max, sample and true peak,
    crest, noise floor (10th percentile of 100 ms RMS), L/R phase correlation and band shares
    (low <150 Hz, low-mid 150-500, presence 2-5 kHz, air >8 kHz, in dB of the full band);
  - ranges: quiet and energetic passages, wind? and rumble? indicators, clipping, harsh bands,
    timbre or instrumentation changes (band balance shifts between 4 s blocks), and the audio_qa
    problem list;
  - music (automatic for audio-only files of 20 s or more, or --music): tempo, beat grid, bars,
    phrases and loudness sections from music_analysis.py (meter and downbeat assumed: confirm by ear).
Measurements, not listening. Audio never leaves this machine; originals are only read.

Usage:
  audio_profile.py FILE_OR_DIR... [--project ROOT] [--music | --no-music] [--force] [--jobs 4] [--quiet]
  audio_profile.py --show FILE [--project ROOT]          # print the cached profile summary
Writes <ROOT>/.film-editor/audio-profiles/<name>-<hash>.json and _index.json. ROOT defaults to the
nearest folder above the first file (or the current folder) holding CLAUDE.md or a .prproj.
"""
import argparse, datetime, hashlib, json, statistics, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audio_qa as q  # noqa: E402

VERSION = 1
MEDIA = {".mov", ".mp4", ".m4v", ".wav", ".aif", ".aiff", ".mp3", ".m4a", ".aac", ".flac", ".caf"}
AUDIO_ONLY = {".wav", ".aif", ".aiff", ".mp3", ".m4a", ".aac", ".flac", ".caf"}


def project_root(start):
    p = Path(start).resolve()
    for d in [p] + list(p.parents):
        if d.is_dir() and ((d / "CLAUDE.md").exists() or any(d.glob("*.prproj"))):
            return d
    return Path.cwd()


def cache_file(root, f):
    h = hashlib.sha1(str(f.resolve()).encode()).hexdigest()[:10]
    return root / ".film-editor" / "audio-profiles" / f"{f.stem[:60]}-{h}.json"


def cache_key(f):
    st = f.stat()
    return {"path": str(f.resolve()), "size": st.st_size, "mtime_ns": st.st_mtime_ns, "profile_version": VERSION}


def ranges(win, pred, min_len=1.0, merge_gap=1.0):
    out = []
    for w in win:
        if pred(w):
            if out and w["t"] - out[-1][1] <= merge_gap:
                out[-1][1] = w["t_end"]
            else:
                out.append([w["t"], w["t_end"]])
    return [[round(a, 1), round(b, 1)] for a, b in out if b - a >= min_len]


def profile(f, music=None):
    try:
        m = q.measure(f, 1.0)
    except SystemExit as e:
        return {"error": str(e)}
    probs, whole, med = q.detect(m, -16.0, -2.0)
    s, win = m["summary"], m["windows"]
    s["file"] = str(Path(f).resolve())
    if music is None:
        music = Path(f).suffix.lower() in AUDIO_ONLY and (s["duration"] or 0) >= 20
    r = lambda v, n=1: None if v is None else round(v, n)
    S = [w["S"] for w in win if w["S"] is not None and w["S"] > -69]
    s_med = statistics.median(S) if S else None
    audible = lambda w: w["rms"] is not None and w["rms"] > -50
    # wind (gusty, decorrelated low end) vs rumble (steady low end): indicators only
    def low_var(i):
        v = [x["low"] for x in win[max(0, i - 1):i + 2] if x["low"] is not None]
        return statistics.pstdev(v) if len(v) >= 2 else 0.0
    for i, w in enumerate(win):
        lowdom = not music and audible(w) and w["low"] is not None and w["low"] >= -3.0   # bass is not wind in music
        w["_wind"] = lowdom and ((w["phase"] is not None and w["phase"] < 0.3) or low_var(i) >= 3.0)
        w["_rumble"] = lowdom and not w["_wind"]
    # timbre / instrumentation changes: band balance between consecutive 4 s blocks
    changes = []
    blocks = [win[i:i + 4] for i in range(0, len(win), 4)]
    def bal(b):
        return {k: statistics.median([w[k] for w in b if w[k] is not None]) for k in q.BANDS
                if any(w[k] is not None for w in b)}
    for a, b in zip(blocks, blocks[1:]):
        ba, bb = bal(a), bal(b)
        d = {k: round(bb[k] - ba[k], 1) for k in ba if k in bb}
        big = {k: v for k, v in d.items() if abs(v) >= 4.0}
        if big and b and all(audible(w) for w in b[:1]):
            changes.append({"t": b[0]["t"], "band_shift_db": big})
    kinds = lambda *ks: [{k: p[k] for k in ("t", "t_end", "severity", "detail")} for p in probs if p["kind"] in ks]
    prof = {
        "tool": "audio_profile.py", "profile_version": VERSION,
        "generated": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "summary": {k: s[k] for k in ("file", "duration", "codec", "channels", "sample_rate", "integrated_lufs", "lra_lu", "true_peak_dbtp")},
        "noise_floor_dbfs": r(q.pct([x[2] for x in m["deci"]], 0.1)),
        "short_term_median_lufs": r(s_med),
        "crest_median_db": r(statistics.median([w["crest"] for w in win if w["crest"] is not None])) if any(w["crest"] is not None for w in win) else None,
        "band_medians_db": {b: r(v) for b, v in med.items()},
        "stereo": {"phase_median": r(statistics.median([w["phase"] for w in win if w["phase"] is not None]), 2) if any(w["phase"] is not None for w in win) else None,
                   "phase_min": min((w["phase"] for w in win if w["phase"] is not None), default=None)},
        "quiet": ranges(win, lambda w: s_med is not None and w["S"] is not None and -69 < w["S"] <= s_med - 6, 2.0),
        "energetic": ranges(win, lambda w: s_med is not None and w["S"] is not None and w["S"] >= s_med + 3, 2.0),
        "wind_indicator": ranges(win, lambda w: w["_wind"], 1.0),
        "rumble_indicator": ranges(win, lambda w: w["_rumble"], 2.0),
        "clipping": kinds("clipping", "near full scale", "true peak over limit"),
        "harsh": kinds("presence build-up (harshness?)", "top-end build-up (sibilance/hiss?)"),
        "timbre_changes": changes,
        "problems": [{k: p[k] for k in ("t", "t_end", "kind", "severity", "detail", "class")} for p in probs][:80],
        "series_1s": {"t": [w["t"] for w in win], "S": [w["S"] for w in win], "M_max": [w["M_max"] for w in win],
                      "peak": [w["peak"] for w in win], "tp": [w["tp"] for w in win], "crest": [w["crest"] for w in win],
                      "floor": [w["floor"] for w in win], "phase": [w["phase"] for w in win],
                      **{b: [w[b] for w in win] for b in q.BANDS}},
        "notes": ["Measurements, not listening. wind/rumble/harsh/timbre labels are indicators to check by ear.",
                  "Band shares are dB relative to the full-band RMS; pink noise is about low -5, low-mid -8, presence -9, air -9."],
    }
    if music:
        with tempfile.TemporaryDirectory() as td:
            p = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve().parent / "music_analysis.py"), str(f), td],
                               capture_output=True, text=True, stdin=subprocess.DEVNULL)
            mj = next(Path(td).glob("*.music.json"), None)
            if p.returncode == 0 and mj:
                ma = json.loads(mj.read_text())
                prof["music"] = {k: ma.get(k) for k in ("bpm", "beat_period_s", "tempo_confidence", "first_beat_s", "beats_per_bar_assumed",
                                                         "bars_per_phrase_assumed", "bars", "phrases", "sections", "notes")}
                prof["music"]["beats"] = ma["beats"] if len(ma.get("beats", [])) <= 1500 else None
            else:
                prof["music"] = {"error": (p.stderr or p.stdout)[-300:]}
    return prof


def get(f, root, force=False, music=None):
    """Return (profile, cached?) for one file, measuring only when the key changed."""
    f = Path(f)
    cf = cache_file(root, f)
    key = cache_key(f)
    if cf.exists() and not force:
        try:
            old = json.loads(cf.read_text())
            if old.get("key") == key and (music is not True or "music" in old):
                return old, True
        except (ValueError, OSError):
            pass
    prof = profile(f, music)
    prof["key"] = key
    cf.parent.mkdir(parents=True, exist_ok=True)
    cf.write_text(json.dumps(prof, separators=(",", ":")))
    return prof, False


def line(f, p, cached):
    if "error" in p:
        return f"{f.name}: {p['error']}"
    s = p["summary"]
    extra = []
    for k, lab in (("quiet", "quiet"), ("energetic", "energetic"), ("wind_indicator", "wind?"), ("rumble_indicator", "rumble?"),
                   ("clipping", "clip/TP"), ("harsh", "harsh"), ("timbre_changes", "timbre shifts")):
        if p.get(k):
            extra.append(f"{lab} {len(p[k])}")
    mu = p.get("music") or {}
    if mu.get("bpm"):
        extra.append(f"{mu['bpm']} BPM (conf {mu['tempo_confidence']}), {len(mu.get('phrases') or [])} phrases")
    return (f"{'cached ' if cached else 'measured'} {f.name}: I {s['integrated_lufs']} LUFS, LRA {s['lra_lu']}, TP {s['true_peak_dbtp']}, "
            f"floor {p['noise_floor_dbfs']} dBFS, phase {p['stereo']['phase_median']}" + (f"; {', '.join(extra)}" if extra else ""))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--project"); ap.add_argument("--force", action="store_true")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--music", dest="music", action="store_true", default=None)
    g.add_argument("--no-music", dest="music", action="store_false")
    ap.add_argument("--jobs", type=int, default=4); ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--show", metavar="FILE")
    a = ap.parse_args()
    if a.show:
        f = Path(a.show)
        root = Path(a.project) if a.project else project_root(f.parent)
        cf = cache_file(root, f)
        if not cf.exists():
            sys.exit(f"no cached profile for {f} in {cf.parent}")
        p = json.loads(cf.read_text())
        print(line(f, p, p.get("key") == cache_key(f)))
        print(json.dumps({k: v for k, v in p.items() if k not in ("series_1s", "problems")}, indent=1)[:6000])
        return
    files = []
    for x in a.paths:
        x = Path(x)
        if x.is_dir():
            files += sorted(p for p in x.rglob("*") if p.suffix.lower() in MEDIA and not p.name.startswith("."))
        elif x.is_file():
            files.append(x)
        else:
            sys.exit(f"not a local file or folder: {x}")
    if not files:
        ap.error("give at least one file or folder")
    root = Path(a.project).resolve() if a.project else project_root(files[0].parent)
    with ThreadPoolExecutor(max(1, a.jobs)) as ex:
        res = list(ex.map(lambda f: (f, *get(f, root, a.force, a.music)), files))
    idx_p = root / ".film-editor" / "audio-profiles" / "_index.json"
    try:
        idx = json.loads(idx_p.read_text())
    except (OSError, ValueError):
        idx = {}
    for f, p, cached in res:
        if "error" in p:
            idx[str(f.resolve())] = {"error": p["error"]}
            continue
        s = p["summary"]
        idx[str(f.resolve())] = {"profile": cache_file(root, f).name, "generated": p["generated"], "duration": s["duration"],
                                 "integrated_lufs": s["integrated_lufs"], "true_peak_dbtp": s["true_peak_dbtp"],
                                 "noise_floor_dbfs": p["noise_floor_dbfs"], "wind": len(p["wind_indicator"]),
                                 "rumble": len(p["rumble_indicator"]), "clipping": len(p["clipping"]), "harsh": len(p["harsh"]),
                                 "bpm": (p.get("music") or {}).get("bpm")}
        if not a.quiet:
            print(line(f, p, cached))
    idx_p.parent.mkdir(parents=True, exist_ok=True)
    idx_p.write_text(json.dumps(idx, indent=0))
    n_c = sum(c for _, _, c in res)
    print(f"{len(res)} profiles ({n_c} cached, {len(res) - n_c} measured) -> {idx_p.parent}")


if __name__ == "__main__":
    import shutil as _shutil
    _missing = [t for t in ("ffmpeg", "ffprobe") if not _shutil.which(t)]
    if _missing and not {"-h", "--help"} & set(sys.argv[1:]):
        sys.exit(f"missing dependency: {', '.join(_missing)} not found on PATH. Install ffmpeg (macOS: brew install ffmpeg) and retry.")
    main()
