#!/usr/bin/env python3
"""Lightweight local music analysis for cutting (SPLICE87 skill). Standard library + ffmpeg.

Estimates tempo and a beat grid from an onset envelope, groups beats into bars and phrases
(assumes 4/4 and 8-bar phrases unless told otherwise), and maps loudness sections so edits can
follow musical structure. It is an aid for the ear, not a replacement: confirm the downbeat and
section boundaries by listening.

Usage:
  music_analysis.py TRACK OUT_DIR [--beats-per-bar 4] [--bars-per-phrase 8] [--bpm-range 60 180]

Writes OUT_DIR/<track>.music.json and OUT_DIR/<track>.markers.json (ready for the
premiere-connector add_markers tool: phrase and section markers; beats are omitted to keep the
timeline readable).
"""
import argparse, array, json, math, re, subprocess, sys
from pathlib import Path

SR, HOP = 11025, 256  # ~23 ms hop


def decode(path, extra_af=None):
    af = "aresample=11025,pan=mono|c0=0.5*c0+0.5*c1" if extra_af is None else f"aresample=11025,pan=mono|c0=0.5*c0+0.5*c1,{extra_af}"
    p = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-vn", "-af", af, "-f", "s16le", "-ac", "1", "-"],
                       capture_output=True)
    if p.returncode:
        # mono sources have no c1
        af2 = "aresample=11025" + (f",{extra_af}" if extra_af else "")
        p = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-vn", "-af", af2, "-f", "s16le", "-ac", "1", "-"],
                           capture_output=True)
        if p.returncode:
            sys.exit(p.stderr.decode()[-300:])
    a = array.array("h"); a.frombytes(p.stdout[: len(p.stdout) // 2 * 2])
    return a


def envelope(samples):
    env = []
    for i in range(0, len(samples) - HOP, HOP):
        s = 0
        for x in samples[i:i + HOP:2]:
            s += x * x
        env.append(math.log1p(s / (HOP / 2)))
    return env


def onset(env_full, env_high):
    o = []
    for i in range(1, len(env_full)):
        o.append(max(0.0, env_full[i] - env_full[i - 1]) + 1.5 * max(0.0, env_high[i] - env_high[i - 1]))
    # remove slow trend
    k, out = 20, []
    for i in range(len(o)):
        w = o[max(0, i - k):i + k + 1]
        out.append(max(0.0, o[i] - sum(w) / len(w)))
    return out


def tempo(o, lo, hi):
    fps = SR / HOP
    best, scores = None, {}
    n = len(o)
    for lag in range(int(fps * 60 / hi), int(fps * 60 / lo) + 1):
        s = sum(o[i] * o[i - lag] for i in range(lag, n)) / (n - lag)
        bpm = 60 * fps / lag
        w = math.exp(-0.5 * (math.log2(bpm / 110) / 0.9) ** 2)  # mild prior around 110 BPM
        scores[lag] = s * w
    lag = max(scores, key=scores.get)
    # parabolic refinement
    a, b, c = scores.get(lag - 1, 0), scores[lag], scores.get(lag + 1, 0)
    d = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) else 0
    period = (lag + d) / fps
    # confidence: peak vs median of scores
    mean = sum(scores.values()) / len(scores)
    conf = min(99.0, b / (mean + 1e-6 * (b or 1)))
    return 60 / period, period, conf


def refine_grid(o, period):
    """Joint fine search of period (+-3 %) and phase that maximises onset energy on the grid.
    The autocorrelation lag is quantised to one hop, which over a few minutes drifts by beats."""
    fps = SR / HOP
    n = len(o)
    def comb(p, off):
        s, t = 0.0, off
        while t * fps < n - 1:
            i = int(t * fps + 0.5)
            s += max(o[max(0, i - 1):i + 2])
            t += p
        return s
    best = (-1, period, 0.0)
    for k in range(-60, 61):
        p = period * (1 + k * 0.0005)
        for j in range(32):
            off = p * j / 32
            s = comb(p, off)
            if s > best[0]:
                best = (s, p, off)
    _, p, off = best
    for j in range(-8, 9):  # final phase polish at hop resolution
        o2 = off + j / fps / 4
        if o2 >= 0 and comb(p, o2) > best[0]:
            best = (comb(p, o2), p, o2)
    p, off = best[1], best[2]
    # Least-squares fit of the grid to the strongest local onset peaks (sub-hop precision, no drift).
    for _ in range(2):
        pts, k, t = [], 0, off
        while t * fps < n - 2:
            c, r = int(t * fps + 0.5), max(1, int(p * fps / 4))
            lo, hi = max(1, c - r), min(n - 2, c + r)
            if hi > lo:
                i = max(range(lo, hi + 1), key=lambda q: o[q])
                a_, b_, c_ = o[i - 1], o[i], o[i + 1]
                d = 0.5 * (a_ - c_) / (a_ - 2 * b_ + c_) if (a_ - 2 * b_ + c_) else 0
                pts.append((k, (i + max(-0.5, min(0.5, d))) / fps, b_))
            k += 1; t += p
        if len(pts) < 8:
            break
        med = sorted(w for _, _, w in pts)[len(pts) // 2]
        pts = [(k, tt) for k, tt, w in pts if w >= med * 0.5]
        mk = sum(k for k, _ in pts) / len(pts); mt = sum(tt for _, tt in pts) / len(pts)
        den = sum((k - mk) ** 2 for k, _ in pts)
        if not den:
            break
        p = sum((k - mk) * (tt - mt) for k, tt in pts) / den
        off = mt - p * mk
        while off - p >= 0:
            off -= p
        while off < 0:
            off += p
    return p, off


def short_term_loudness(path):
    p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-v", "info", "-i", str(path), "-vn",
                        "-af", "ebur128=metadata=1,ametadata=print:key=lavfi.r128.S:file=-", "-f", "null", "-"], capture_output=True)
    txt = p.stdout.decode(errors="replace")
    pts, out = None, []
    for line in txt.splitlines():
        m = re.search(r"pts_time:(\S+)", line)
        if m:
            pts = float(m.group(1))
        m = re.search(r"lavfi\.r128\.S=(\S+)", line)
        if m and pts is not None:
            try:
                out.append((pts, float(m.group(1))))
            except ValueError:
                pass
    err = p.stderr.decode(errors="replace")
    I = re.findall(r"I:\s+(-?[\d.]+) LUFS", err)
    return out, (float(I[-1]) if I else None)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("track"); ap.add_argument("out")
    ap.add_argument("--beats-per-bar", type=int, default=4); ap.add_argument("--bars-per-phrase", type=int, default=8)
    ap.add_argument("--bpm-range", type=float, nargs=2, default=[60, 180])
    a = ap.parse_args()
    track, out = Path(a.track), Path(a.out)
    if not track.is_file():  # local files only: never let ffmpeg open a URL
        sys.exit(f"not a local file: {track}")
    out.mkdir(parents=True, exist_ok=True)
    full = decode(track); high = decode(track, "highpass=f=1500")
    dur = len(full) / SR
    ef = envelope(full)
    o = onset(ef, envelope(high))
    o_low = onset(ef, [0.0] * len(ef))  # full-band only: kick/bass, used to settle beat vs off-beat
    bpm, period, conf = tempo(o, *a.bpm_range)
    period, off = refine_grid(o, period)
    # Bright off-beat hats can capture the grid half a beat late or early: keep the half-beat phase
    # whose grid carries more full-band (kick/bass) onset energy.
    fps_ = SR / HOP
    def low_comb(of):
        s, t = 0.0, of
        while t * fps_ < len(o_low) - 1:
            i = int(t * fps_ + 0.5); s += max(o_low[max(0, i - 1):i + 2]); t += period
        return s
    alt = off + period / 2 if off + period / 2 < period else off - period / 2
    if low_comb(alt) > 1.15 * low_comb(off):
        off = alt
    off += HOP / SR  # o[i] is the rise into envelope frame i+1: shift the grid one hop later
    if off - period > -0.03:  # a beat at ~0 s was pushed past the start: keep it as beat 1
        off = max(0.0, off - period)
    bpm = 60 / period
    beats = []
    t = off
    while t < dur:
        beats.append(round(t, 3)); t += period
    bar = a.beats_per_bar
    bars = beats[::bar]; phrases = beats[::bar * a.bars_per_phrase]

    st, integrated = short_term_loudness(track)
    # sections: 2 s means of short-term loudness; boundary where the level shifts by >= 4 LU
    sections, cur_start, prev = [], 0.0, None
    buckets = {}
    for (tt, v) in st:
        if v > -70:
            buckets.setdefault(int(tt // 2), []).append(v)
    levels = [(k * 2.0, sum(v) / len(v)) for k, v in sorted(buckets.items())]
    for tt, v in levels:
        if prev is not None and abs(v - prev) >= 4 and tt - cur_start >= 6:
            # snap boundary to nearest bar
            snap = min(bars, key=lambda b: abs(b - tt)) if bars else tt
            sections.append({"start": round(cur_start, 3), "end": round(snap, 3)})
            cur_start = snap
        prev = v if prev is None else 0.6 * prev + 0.4 * v
    sections.append({"start": round(cur_start, 3), "end": round(dur, 3)})
    for s in sections:
        vals = [v for (tt, v) in levels if s["start"] <= tt < s["end"]]
        s["loudness_lufs_st"] = round(sum(vals) / len(vals), 1) if vals else None

    res = {"track": str(track), "duration_s": round(dur, 3), "bpm": round(bpm, 2), "beat_period_s": round(period, 4),
           "tempo_confidence": round(conf, 2), "first_beat_s": round(off, 3), "beats_per_bar_assumed": bar,
           "bars_per_phrase_assumed": a.bars_per_phrase, "integrated_lufs": integrated,
           "beats": beats, "bars": bars, "phrases": phrases, "sections": sections,
           "notes": ["Downbeat and meter are assumed, not detected: confirm by ear and shift first_beat_s by whole beats if needed.",
                     "tempo_confidence below ~1.5 means the grid is unreliable (rubato, ambient or beatless music)."]}
    stem = track.stem
    (out / f"{stem}.music.json").write_text(json.dumps(res, indent=1))
    markers = [{"time": p, "name": f"Phrase {i + 1}", "color": "yellow", "type": "comment"} for i, p in enumerate(phrases)]
    markers += [{"time": s["start"], "name": f"Section {i + 1} ({s['loudness_lufs_st']} LUFS)", "color": "orange", "type": "comment"}
                for i, s in enumerate(sections)]
    (out / f"{stem}.markers.json").write_text(json.dumps(sorted(markers, key=lambda m: m["time"]), indent=1))
    print(f"{stem}: {bpm:.1f} BPM (confidence {conf:.2f}), first beat {off:.3f}s, {len(beats)} beats, "
          f"{len(phrases)} phrases, {len(sections)} sections, {integrated} LUFS -> {out}")


if __name__ == "__main__":
    import shutil as _shutil
    _missing = [t for t in ("ffmpeg", "ffprobe") if not _shutil.which(t)]
    if _missing and not {"-h", "--help"} & set(sys.argv[1:]):
        sys.exit(f"missing dependency: {', '.join(_missing)} not found on PATH. Install ffmpeg (macOS: brew install ffmpeg) and retry.")
    main()
