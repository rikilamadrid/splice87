#!/usr/bin/env python3
"""Local, cached technical analysis of a footage folder (SPLICE 87 skill).

Reads source media only through ffprobe/ffmpeg. Writes nothing next to the footage.
Standard library only. Everything stays on this machine.

Usage:
  analyze_footage.py FOOTAGE_DIR CACHE_DIR [--force] [--no-frames] [--min-free-gb 2]
                     [--only NAME_SUBSTRING]
  analyze_footage.py source-window FILE START END [--confirmed-shot START END] [--allow-cross-shot]
                     [--timeout SECONDS]   (default: scales with the duration)

Outputs in CACHE_DIR:
  clips/<key>.json      per-clip measurements (reused while path/size/mtime are unchanged)
  frames/*.jpg          downscaled representative frames (480 px long side)
  sheets/sheet_NN.jpg   unlabelled contact sheets + sheets/index.md mapping cell -> clip
  catalogue.json        every clip, plus project-relative ranks and near-duplicate groups
  catalogue.md          objective table; subjective columns left blank for visual review
"""
import argparse, hashlib, json, math, os, re, shutil, subprocess, sys, tempfile, time
from bisect import bisect_left, bisect_right
from fractions import Fraction
from pathlib import Path

SCHEMA = 3
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mts", ".m2ts", ".mxf", ".avi", ".mkv", ".mpg", ".3gp"}
STD_FPS = [23.976, 24, 25, 29.97, 30, 47.952, 48, 50, 59.94, 60, 100, 119.88, 120, 240]


def run(cmd, binary=False):
    p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed ({p.returncode}): {p.stderr.decode(errors='replace')[-400:]}")
    return p.stdout if binary else (p.stdout.decode(errors="replace"), p.stderr.decode(errors="replace"))


def probe_timeout(source, timeout):
    """An explicit timeout wins. Otherwise scale with the source duration: a full decode of a long 4K or HEVC file
    takes longer than any fixed bound, and a refusal for slowness would say nothing about the picture timeline."""
    if timeout:
        return timeout
    try:
        probed = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json",
                                 str(source)], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        duration = float((json.loads(probed.stdout).get("format") or {}).get("duration") or 0)
    except (ValueError, TypeError, OSError, subprocess.TimeoutExpired):
        duration = 0
    return max(120, int(120 + 4 * duration))


def picture_table(source, timeout=None, method="frames"):
    """Picture timestamps of the first video stream, in presentation order.

    method "frames" (default) reads the decoder's own PTS with ffprobe -show_frames and refuses on any decoder
    message. method "packets" reads the demuxer's packet PTS (no decode, so a long 4K file needs seconds); it is
    refused with ValueError whenever the packets do not give one valid, distinct PTS per picture or the earliest packet
    in presentation order is not a keyframe (open-GOP leading pictures), and callers fall back to "frames". The table is the single timestamp truth shared by `source-window`
    and the source conform (source_conform.py). Times are exact Fractions of seconds; `origin` is the first presented picture."""
    source = Path(source).resolve(strict=True)
    if not source.is_file():
        raise ValueError("source-window requires a local video file")
    timeout = probe_timeout(source, timeout)
    if method == "packets":
        command = ["ffprobe", "-v", "error", "-select_streams", "V:0", "-show_packets", "-show_streams",
                   "-show_entries", "stream=time_base,start_pts,duration_ts:packet=pts,duration,flags",
                   "-of", "json", str(source)]
    else:
        command = ["ffprobe", "-v", "error", "-select_streams", "V:0", "-show_frames", "-show_streams",
                   "-show_entries", "stream=time_base,start_pts,duration_ts:frame=pts,duration,pkt_duration",
                   "-of", "json", str(source)]
    before = source.stat()
    probed = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    if probed.returncode or probed.stderr.strip():
        raise ValueError(f"source frame probe reported an error (exit {probed.returncode}): {probed.stderr.strip()[-300:]}")
    data = json.loads(probed.stdout)
    frames = data.get("packets" if method == "packets" else "frames", [])
    if method == "packets":
        frames = sorted((f for f in frames if "D" not in str(f.get("flags", ""))),
                        key=lambda f: int(f["pts"]) if "pts" in f else -1)
        if frames and "K" not in str(frames[0].get("flags", "")):
            # the earliest packet in presentation order is not a keyframe: an open-GOP stream cut at a keyframe
            # (stream copy to .ts, for one) still carries leading pictures the decoder drops or conceals, so the
            # packets list more pictures than are decoded and the origin would be one of those. Decode instead.
            raise ValueError("the earliest packet in presentation order is not a keyframe; "
                             "packet times do not name the decoded pictures")
    streams = data.get("streams", [])
    if not frames or len(streams) != 1:
        raise ValueError("no uniquely decoded video stream")
    time_base = Fraction(streams[0]["time_base"])
    if any("pts" not in f for f in frames):
        raise ValueError("the decoder did not provide an actual PTS for every picture")
    ticks = [int(f["pts"]) for f in frames]
    if time_base <= 0 or any(b <= a for a, b in zip(ticks, ticks[1:])):
        raise ValueError("picture timestamps are absent, repeated or out of presentation order")
    origin = ticks[0]
    times = [(tick - origin) * time_base for tick in ticks]
    frame_duration = next((int(frames[-1][key]) for key in ("duration", "pkt_duration")
                           if str(frames[-1].get(key, "")).isdigit() and int(frames[-1][key]) > 0), None)
    video_end = times[-1] + frame_duration * time_base if frame_duration else None
    if video_end is None and streams[0].get("duration_ts") and streams[0].get("start_pts") is not None:
        video_end = (int(streams[0]["start_pts"]) + int(streams[0]["duration_ts"]) - origin) * time_base
    with source.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    after = source.stat()
    stamp = lambda stat: (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    if stamp(before) != stamp(after):
        raise ValueError("source changed during the picture probe")
    return {"source_sha256": digest, "time_base": time_base, "origin": origin, "ticks": ticks, "times": times,
            "video_end": video_end, "stream_start_pts": streams[0].get("start_pts"),
            "method": "packets" if method == "packets" else "frames"}


def window_report(table, start, end, shot=None, allow_cross_shot=False):
    """Exact half-open displayed-frame window [start, end) over a picture_table, with its neighbours."""
    times, ticks, video_end = table["times"], table["ticks"], table["video_end"]
    if not 0 <= start < end or (end > times[-1] and (video_end is None or end > video_end)):
        raise ValueError("requested source range is outside the verified picture duration")

    first, last = bisect_right(times, start) - 1, bisect_left(times, end) - 1

    def frame(index):
        if 0 <= index < len(times):
            return {"index": index, "pts": ticks[index], "time": str(times[index])}
        return None

    crosses = False
    if shot is not None:
        lower, upper = shot
        if not (lower in times and (upper in times or upper == video_end) and lower < upper):
            raise ValueError("confirmed shot bounds must be exact decoded frame boundaries")
        crosses = times[first] < lower or times[last] >= upper
    return {"source_sha256": table["source_sha256"], "time_base": str(table["time_base"]),
            "origin_pts": table["origin"],
            "range": [str(start), str(end)], "frame_count": last - first + 1,
            "before": frame(first - 1), "first": frame(first), "last": frame(last), "after": frame(last + 1),
            "confirmed_shot": [str(t) for t in shot] if shot else None,
            "crosses_confirmed_shot": crosses, "intentional_cross_shot": allow_cross_shot,
            "ok": not crosses or allow_cross_shot,
            "basis": "decoded source video, relative to its first presented frame",
            "limit": "verify backend trims and sampled render frames separately"}


def inspect_source_window(source, start, end, shot=None, allow_cross_shot=False, timeout=None):
    """Report the exact displayed frame interval relative to the first decoded picture."""
    return window_report(picture_table(source, timeout), start, end, shot, allow_cross_shot)


def source_window_command(argv):
    def time_arg(value):
        try:
            return Fraction(value)
        except (ValueError, ZeroDivisionError) as exc:
            raise argparse.ArgumentTypeError("expected exact seconds as a decimal or fraction") from exc

    ap = argparse.ArgumentParser(prog="analyze_footage.py source-window")
    ap.add_argument("file")
    ap.add_argument("start", type=time_arg)
    ap.add_argument("end", type=time_arg)
    ap.add_argument("--confirmed-shot", type=time_arg, nargs=2)
    ap.add_argument("--allow-cross-shot", action="store_true")
    ap.add_argument("--timeout", type=int, help="seconds; default scales with the source duration")
    a = ap.parse_args(argv)
    if a.timeout is not None and a.timeout <= 0:
        ap.error("--timeout must be positive")
    try:
        evidence = inspect_source_window(a.file, a.start, a.end, a.confirmed_shot, a.allow_cross_shot, a.timeout)
    except (OSError, ValueError, ArithmeticError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        print(f"source-window: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(evidence, indent=2))
    return 0 if evidence["ok"] else 2



def frac(s):
    try:
        n, d = s.split("/")
        return float(n) / float(d) if float(d) else 0.0
    except Exception:
        return 0.0


def probe(path):
    out, _ = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
    j = json.loads(out)
    v = next((s for s in j["streams"] if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    a = next((s for s in j["streams"] if s.get("codec_type") == "audio"), None)
    fmt = j.get("format", {})
    if not v:
        return None
    rot = 0
    for sd in v.get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = int(round(float(sd["rotation"])))
    if not rot and "rotate" in (v.get("tags") or {}):
        rot = -int(v["tags"]["rotate"])
    w, h = int(v["width"]), int(v["height"])
    dw, dh = (h, w) if abs(rot) % 180 == 90 else (w, h)
    r, avg = frac(v.get("r_frame_rate", "0/1")), frac(v.get("avg_frame_rate", "0/1"))
    fps = avg or r
    std = min(STD_FPS, key=lambda x: abs(x - fps)) if fps else 0
    tags = {**(fmt.get("tags") or {}), **(v.get("tags") or {})}
    return {
        "duration": round(float(fmt.get("duration") or v.get("duration") or 0), 3),
        "codec": v.get("codec_name"), "profile": v.get("profile"), "pix_fmt": v.get("pix_fmt"),
        "coded_size": [w, h], "display_size": [dw, dh], "rotation": rot,
        "orientation": "portrait" if dh > dw else ("square" if dh == dw else "landscape"),
        "fps": round(fps, 3), "r_frame_rate": v.get("r_frame_rate"), "avg_frame_rate": v.get("avg_frame_rate"),
        "fps_nonstandard": bool(fps) and abs(std - fps) > 0.02, "fps_nearest_standard": std,
        "variable_frame_rate_suspected": bool(r and avg) and abs(r - avg) > 0.05,
        "color": {k: v.get(k) for k in ("color_range", "color_space", "color_transfer", "color_primaries")},
        "hdr_suspected": v.get("color_transfer") in ("smpte2084", "arib-std-b67") or v.get("color_primaries") == "bt2020",
        "bit_rate": int(fmt.get("bit_rate") or 0),
        "audio": None if not a else {"codec": a.get("codec_name"), "channels": a.get("channels"), "sample_rate": int(a.get("sample_rate") or 0)},
        "creation_time": tags.get("creation_time") or tags.get("com.apple.quicktime.creationdate"),
        "device": tags.get("com.apple.quicktime.model") or tags.get("model"),
        "has_location_tag": any("location" in k.lower() for k in tags),
    }


def parse_metadata_print(text):
    """Parse ffmpeg metadata=print output into [{t:..., key: value}]."""
    frames, cur = [], None
    for line in text.splitlines():
        m = re.match(r"frame:\s*\d+\s+pts:\s*\S+\s+pts_time:\s*(\S+)", line)
        if m:
            cur = {"t": float(m.group(1))}
            frames.append(cur)
        elif cur is not None and "=" in line:
            k, _, val = line.partition("=")
            try:
                cur[k.strip()] = float(val)
            except ValueError:
                pass
    return frames


def pass_metrics(path, tmpdir):
    """Sharpness, exposure, saturation and scene-change scores at 4 fps."""
    mfile = Path(tmpdir) / "meta.txt"
    vf = (f"fps=4,scale=480:480:force_original_aspect_ratio=decrease,"
          f"blurdetect=block_width=32:block_height=32,signalstats,scdet=threshold=12,"
          f"metadata=mode=print:file='{mfile}'")
    run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-an", "-vf", vf, "-f", "null", "-"])
    rows = parse_metadata_print(mfile.read_text()) if mfile.exists() else []
    out = []
    for r in rows:
        out.append({
            "t": round(r["t"], 3),
            "blur": r.get("lavfi.blur"),
            "yavg": r.get("lavfi.signalstats.YAVG"), "ylow": r.get("lavfi.signalstats.YLOW"),
            "yhigh": r.get("lavfi.signalstats.YHIGH"), "sat": r.get("lavfi.signalstats.SATAVG"),
            "scd": r.get("lavfi.scd.score"), "cut": "lavfi.scd.time" in r,
        })
    return out


def pass_motion(path, dsize):
    """Global motion by integral projections on tiny grayscale frames at 6 fps; dHash at ~1 fps;
    centre-band detail ratio for cropping to the other orientation."""
    W, H = dsize
    if W >= H:
        w, h = 160, max(2, int(round(160 * H / W / 2)) * 2)
    else:
        h, w = 160, max(2, int(round(160 * W / H / 2)) * 2)
    raw = run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-an",
               "-vf", f"fps=6,scale={w}:{h}:flags=area,format=gray", "-f", "rawvideo", "-"], binary=True)
    n = len(raw) // (w * h)
    frames = [raw[i * w * h:(i + 1) * w * h] for i in range(n)]

    def profiles(f):
        cols = [sum(f[y * w + x] for y in range(h)) / h for x in range(w)]
        rows = [sum(f[y * w:(y + 1) * w]) / w for y in range(h)]
        return cols, rows

    def best_shift(a, b, maxs):
        best, bs = None, 0
        L = len(a)
        for s in range(-maxs, maxs + 1):
            lo, hi = max(0, s), min(L, L + s)
            if hi - lo < L // 2:
                continue
            d = sum(abs(a[i] - b[i - s]) for i in range(lo, hi)) / (hi - lo)
            if best is None or d < best:
                best, bs = d, s
        return bs

    prof = [profiles(f) for f in frames]
    dx, dy = [], []
    for i in range(1, n):
        dx.append(best_shift(prof[i][0], prof[i - 1][0], 8))
        dy.append(best_shift(prof[i][1], prof[i - 1][1], 8))

    def smooth(v, k=3):
        return [sum(v[max(0, i - k):i + k + 1]) / len(v[max(0, i - k):i + k + 1]) for i in range(len(v))]

    long_side = max(w, h)
    shake_series = []
    if dx:
        sx, sy = smooth(dx), smooth(dy)
        hf = [math.hypot(dx[i] - sx[i], dy[i] - sy[i]) for i in range(len(dx))]
        pan = [math.hypot(sx[i], sy[i]) for i in range(len(dx))]
        shake_series = [round(100 * x / long_side, 3) for x in hf]  # % of frame per 1/6 s
        shake = 100 * math.sqrt(sum(x * x for x in hf) / len(hf)) / long_side
        pan_speed = 100 * (sum(pan) / len(pan)) * 6 / long_side   # % of frame per second
        movement = "static" if pan_speed < 1.5 else ("slow move" if pan_speed < 6 else "fast move")
    else:
        shake, pan_speed, movement = 0.0, 0.0, "unknown"

    def dhash(f):
        bw, bh = w / 9, h / 8
        cells = []
        for gy in range(8):
            for gx in range(9):
                x0, x1, y0, y1 = int(gx * bw), max(int((gx + 1) * bw), int(gx * bw) + 1), int(gy * bh), max(int((gy + 1) * bh), int(gy * bh) + 1)
                s = c = 0
                for y in range(y0, y1, 2):
                    for x in range(x0, x1, 2):
                        s += f[y * w + x]; c += 1
                cells.append(s / max(c, 1))
        bits = 0
        for gy in range(8):
            for gx in range(8):
                bits = (bits << 1) | (cells[gy * 9 + gx] > cells[gy * 9 + gx + 1])
        return f"{bits:016x}"

    hashes = [{"t": round(i / 6, 2), "h": dhash(frames[i])} for i in range(0, n, 6)]

    # Detail (gradient energy) inside the centred band that a crop to the other orientation keeps.
    def band_ratio(f):
        tot = band = 0.0
        if W >= H:  # landscape -> portrait crop keeps a centred vertical band of width h*9/16
            bwid = h * 9 / 16; x0, x1 = (w - bwid) / 2, (w + bwid) / 2
            inband = lambda x, y: x0 <= x < x1
            frac_area = bwid / w
        else:       # portrait -> landscape crop keeps a centred horizontal band of height w*9/16
            bhei = w * 9 / 16; y0, y1 = (h - bhei) / 2, (h + bhei) / 2
            inband = lambda x, y: y0 <= y < y1
            frac_area = bhei / h
        for y in range(0, h - 1):
            for x in range(0, w - 1):
                g = abs(f[y * w + x + 1] - f[y * w + x]) + abs(f[(y + 1) * w + x] - f[y * w + x])
                tot += g
                if inband(x, y):
                    band += g
        return (band / tot if tot else frac_area), frac_area

    picks = [frames[int(n * q)] for q in (0.2, 0.5, 0.8)] if n else []
    br = [band_ratio(f) for f in picks]
    ratio = sum(b[0] for b in br) / len(br) if br else None
    area = br[0][1] if br else None
    return {"shake_rms_pct": round(shake, 3), "pan_speed_pct_s": round(pan_speed, 2), "movement": movement,
            "shake_series_6fps": shake_series, "dhash_1fps": hashes,
            "crop_band_detail_ratio": None if ratio is None else round(ratio, 3),
            "crop_band_area_fraction": None if area is None else round(area, 3)}


def pass_audio(path):
    _, err = run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-v", "info", "-i", str(path), "-vn",
                  "-af", "ebur128=peak=true,silencedetect=n=-50dB:d=1", "-f", "null", "-"])
    def last(rx):
        m = re.findall(rx, err)
        return float(m[-1]) if m else None
    silences = [float(x) for x in re.findall(r"silence_duration:\s*([\d.]+)", err)]
    return {"integrated_lufs": last(r"I:\s+(-?[\d.]+) LUFS"), "lra_lu": last(r"LRA:\s+([\d.]+) LU"),
            "true_peak_dbfs": last(r"Peak:\s+(-?[\d.]+|-inf) dBFS"), "silence_total_s": round(sum(silences), 2)}


def scenes_and_candidates(metrics, motion, duration, fps):
    cuts = [m["t"] for m in metrics if m.get("cut")]
    bounds = [0.0] + [c for c in cuts if 0.5 < c < duration - 0.5] + [duration]
    shots = [{"start": round(bounds[i], 2), "end": round(bounds[i + 1], 2)} for i in range(len(bounds) - 1)]
    blur = [m["blur"] for m in metrics if m.get("blur") is not None]
    if not blur:
        return shots, []
    bmin, bmax = min(blur), max(blur)
    sh = motion.get("shake_series_6fps") or []

    def penalty(m):
        b = 0 if bmax == bmin else (m["blur"] - bmin) / (bmax - bmin)            # 0 sharpest .. 1 softest in clip
        y = m.get("yavg") or 128
        e = max(0, (40 - y) / 40) + max(0, (y - 200) / 55)                      # very dark / very bright
        k = min(int(m["t"] * 6), len(sh) - 1) if sh else -1
        s = min(1.0, (sh[k] / 1.5)) if k >= 0 else 0                             # local jitter
        return b + e + 0.8 * s

    pts = [(m["t"], penalty(m)) for m in metrics if m.get("blur") is not None]
    cands = []
    for L in (4.0, 3.0, 2.0):
        for shot in shots:
            a, b = shot["start"] + 0.25, shot["end"] - 0.25
            t = a
            while t + L <= b + 1e-6:
                win = [p for (tt, p) in pts if t <= tt < t + L]
                if win:
                    cands.append((sum(win) / len(win) - 0.05 * L, round(t, 2), round(t + L, 2)))
                t += 0.5
        if cands:
            break
    cands.sort()
    chosen = []
    for score, s, e in cands:
        if all(e <= c["in"] or s >= c["out"] for c in chosen):
            snap = lambda x: round(round(x * fps) / fps, 3) if fps else x
            chosen.append({"in": snap(s), "out": snap(e), "penalty": round(score, 3)})
        if len(chosen) == 3:
            break
    return shots, chosen


def rep_times(duration, shots):
    ts = [(s["start"] + s["end"]) / 2 for s in shots]
    if duration > 10:
        ts += [duration * q for q in (0.15, 0.85)]
    ts = sorted(set(round(t, 2) for t in ts if 0 <= t < duration))
    if len(ts) > 6:
        ts = [ts[int(i * (len(ts) - 1) / 5)] for i in range(6)]
    return ts or [round(duration / 2, 2)]


def extract_frames(path, times, outdir, stem):
    files = []
    for t in times:
        f = outdir / f"{stem}_t{int(t * 100):06d}.jpg"
        if not f.exists():
            run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1",
                 "-vf", "scale=480:480:force_original_aspect_ratio=decrease", "-q:v", "5", "-y", str(f)])
        files.append(f.name)
    return files


def hamming(a, b):
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def near_duplicates(clips, thresh=10, share=0.5):
    groups, parent = [], {}
    def find(x):
        while parent.get(x, x) != x:
            x = parent[x]
        return x
    hs = {c["file"]: [h["h"] for h in c["motion"]["dhash_1fps"]] for c in clips if c.get("motion")}
    names = list(hs)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            ha, hb = hs[a], hs[b]
            if not ha or not hb:
                continue
            short, other = (ha, hb) if len(ha) <= len(hb) else (hb, ha)
            hit = sum(1 for x in short if min(hamming(x, y) for y in other) <= thresh)
            if hit / len(short) >= share:
                parent[find(b)] = find(a)
    clusters = {}
    for n in names:
        clusters.setdefault(find(n), []).append(n)
    return [sorted(v) for v in clusters.values() if len(v) > 1]


def pct_rank(values, v, higher_is_better=True):
    vals = sorted(x for x in values if x is not None)
    if v is None or not vals:
        return None
    below = sum(1 for x in vals if x < v)
    r = below / max(len(vals) - 1, 1)
    return round(100 * (r if higher_is_better else 1 - r))


def main():
    if sys.argv[1:2] == ["source-window"]:
        return source_window_command(sys.argv[2:])
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("footage"); ap.add_argument("cache")
    ap.add_argument("--force", action="store_true"); ap.add_argument("--no-frames", action="store_true")
    ap.add_argument("--min-free-gb", type=float, default=2.0); ap.add_argument("--only", default="")
    a = ap.parse_args()
    footage, cache = Path(a.footage).resolve(), Path(a.cache).resolve()
    if not footage.is_dir():
        sys.exit(f"not a directory: {footage}")
    if cache == footage or footage in cache.parents:
        sys.exit("REFUSING: the cache must be outside the footage folder")
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            sys.exit(f"{tool} not found")
    cache.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(cache).free / 1e9
    if free < a.min_free_gb:
        sys.exit(f"REFUSING: only {free:.1f} GB free at {cache} (minimum {a.min_free_gb} GB)")
    (cache / "clips").mkdir(exist_ok=True)
    fdir = cache / "frames"; fdir.mkdir(exist_ok=True)

    files = sorted(p for p in footage.rglob("*") if p.is_file() and p.suffix.lower() in VIDEO_EXT and not p.name.startswith("._"))
    all_files = files
    if a.only:
        files = [p for p in files if a.only in p.name]
    print(f"{len(files)} video files under {footage}  (free space {free:.1f} GB)")
    clips, t0 = [], time.time()
    for i, p in enumerate(files, 1):
        st = p.stat()
        rel = str(p.relative_to(footage))
        key = hashlib.sha1(f"{rel}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:16]
        cf = cache / "clips" / f"{key}.json"
        if cf.exists() and not a.force:
            c = json.loads(cf.read_text())
            if c.get("schema") == SCHEMA and (a.no_frames or c.get("frames")):
                clips.append(c); print(f"[{i}/{len(files)}] cached  {rel}"); continue
        print(f"[{i}/{len(files)}] analyse {rel}", flush=True)
        c = {"schema": SCHEMA, "file": rel, "key": key, "size": st.st_size, "mtime_ns": st.st_mtime_ns}
        try:
            c["probe"] = pr = probe(p)
            if not pr:
                c["error"] = "no video stream"
            else:
                with tempfile.TemporaryDirectory() as td:
                    met = pass_metrics(p, td)
                c["motion"] = mo = pass_motion(p, pr["display_size"])
                c["audio"] = pass_audio(p) if pr["audio"] else None
                bl = [m["blur"] for m in met if m.get("blur") is not None]
                ya = [m["yavg"] for m in met if m.get("yavg") is not None]
                yl = [m["ylow"] for m in met if m.get("ylow") is not None]
                yh = [m["yhigh"] for m in met if m.get("yhigh") is not None]
                med = lambda v: sorted(v)[len(v) // 2] if v else None
                c["image"] = {"blur_median": med(bl), "blur_p90": sorted(bl)[int(len(bl) * 0.9)] if bl else None,
                              "luma_avg": med(ya), "luma_p10": med(yl), "luma_p90": med(yh),
                              "sat_avg": med([m["sat"] for m in met if m.get("sat") is not None])}
                ex = []
                if c["image"]["luma_avg"] is not None:
                    if c["image"]["luma_avg"] < 45: ex.append("dark")
                    if c["image"]["luma_avg"] > 190: ex.append("bright")
                    if (c["image"]["luma_p90"] or 0) >= 233: ex.append("highlights near clip")
                    if (c["image"]["luma_p10"] or 255) <= 17: ex.append("shadows near clip")
                c["image"]["exposure_flags"] = ex
                c["shots"], c["candidates"] = scenes_and_candidates(met, mo, pr["duration"], pr["fps"])
                c["frames"] = [] if a.no_frames else extract_frames(p, rep_times(pr["duration"], c["shots"]), fdir, f"{p.stem}_{key[:6]}")
        except Exception as e:  # keep going; record the failure
            c["error"] = str(e)[:500]
        cf.write_text(json.dumps(c, indent=1))
        clips.append(c)
    print(f"analysis done in {time.time() - t0:.0f}s")

    if a.only:  # keep the catalogue whole: add every other clip that is already cached
        done = {c["file"] for c in clips}
        for q in all_files:
            rel = str(q.relative_to(footage))
            if rel in done:
                continue
            st = q.stat()
            key = hashlib.sha1(f"{rel}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:16]
            cf = cache / "clips" / f"{key}.json"
            if cf.exists():
                c = json.loads(cf.read_text())
                if c.get("schema") == SCHEMA:
                    clips.append(c)
        clips.sort(key=lambda c: c["file"])
    ok = [c for c in clips if not c.get("error")]
    blurs = [c["image"]["blur_median"] for c in ok]
    shakes = [c["motion"]["shake_rms_pct"] for c in ok]
    for c in ok:
        c["rank"] = {"sharpness_pct": pct_rank(blurs, c["image"]["blur_median"], higher_is_better=False),
                     "steadiness_pct": pct_rank(shakes, c["motion"]["shake_rms_pct"], higher_is_better=False)}
    dups = near_duplicates(ok)
    for gi, g in enumerate(dups, 1):
        for c in ok:
            if c["file"] in g:
                c["dup_group"] = gi

    # Contact sheets: middle representative frame of each clip, 6 x 5 grid, plus an index.
    sheets = cache / "sheets"; sheets.mkdir(exist_ok=True)
    for old in sheets.glob("sheet_*.jpg"):
        old.unlink()
    idx_lines = ["# Contact sheets", "", "Cells are numbered left to right, top to bottom. Sheets are unlabelled.", ""]
    withf = [c for c in ok if c.get("frames")]
    for s in range(0, len(withf), 30):
        chunk = withf[s:s + 30]
        with tempfile.TemporaryDirectory() as td:
            for j, c in enumerate(chunk, 1):
                src = fdir / c["frames"][len(c["frames"]) // 2]
                # Normalise every cell to 320x180 first: mixed portrait and landscape inputs make
                # ffmpeg reinitialise the filter graph mid-stream, which flushed a one-cell sheet.
                run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(src), "-vf",
                     "scale=320:180:force_original_aspect_ratio=decrease,pad=320:180:(ow-iw)/2:(oh-ih)/2:color=0x202020",
                     "-q:v", "3", str(Path(td) / f"{j:04d}.jpg")])
            sheet = sheets / f"sheet_{s // 30 + 1:02d}.jpg"
            run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-framerate", "1", "-i", str(Path(td) / "%04d.jpg"),
                 "-vf", "tile=6x5:padding=4:margin=4:color=0x101010",
                 "-frames:v", "1", "-q:v", "4", str(sheet)])
        idx_lines.append(f"## {sheet.name}")
        idx_lines += [f"{j}. {c['file']}" for j, c in enumerate(chunk, 1)]
        idx_lines.append("")
    (sheets / "index.md").write_text("\n".join(idx_lines))

    summary = {"generated": time.strftime("%Y-%m-%d %H:%M"), "footage": str(footage), "schema": SCHEMA,
               "clips": len(clips), "errors": [c["file"] for c in clips if c.get("error")],
               "landscape": sum(1 for c in ok if c["probe"]["orientation"] == "landscape"),
               "portrait": sum(1 for c in ok if c["probe"]["orientation"] == "portrait"),
               "square": sum(1 for c in ok if c["probe"]["orientation"] == "square"),
               "total_minutes": round(sum(c["probe"]["duration"] for c in ok) / 60, 2),
               "fps_counts": {}, "nonstandard_fps": [c["file"] for c in ok if c["probe"]["fps_nonstandard"]],
               "hdr_suspected": [c["file"] for c in ok if c["probe"]["hdr_suspected"]],
               "near_duplicate_groups": dups}
    for c in ok:
        k = str(c["probe"]["fps"]); summary["fps_counts"][k] = summary["fps_counts"].get(k, 0) + 1
    slim = []
    for c in clips:
        d = {k: v for k, v in c.items() if k != "motion"}
        if c.get("motion"):
            d["motion"] = {k: v for k, v in c["motion"].items() if k not in ("shake_series_6fps", "dhash_1fps")}
        slim.append(d)
    (cache / "catalogue.json").write_text(json.dumps({"summary": summary, "clips": slim}, indent=1))

    L = ["# Footage catalogue: objective measurements", "",
         f"Generated {summary['generated']} by analyze_footage.py from `{footage}`. Measurements only; content,",
         "shot size, narrative use and rating are subjective and filled in during visual review.", "",
         f"{summary['clips']} clips, {summary['total_minutes']} min: {summary['landscape']} landscape, {summary['portrait']} portrait, {summary['square']} square.",
         f"Frame rates: {summary['fps_counts']}. Non-standard: {summary['nonstandard_fps'] or 'none'}. HDR suspected: {summary['hdr_suspected'] or 'none'}.",
         f"Near-duplicate groups: {len(dups)}. Errors: {summary['errors'] or 'none'}.", "",
         "Sharp% and Steady% rank each clip against this project (100 = best). Shake is RMS jitter in % of frame.", "",
         "| # | File | Dur s | Display | fps | Rot | Sharp% | Steady% | Movement | Exposure | Audio LUFS | Dup | Best segments (in–out s) | Crop band | Content | Shot | Use | Rating |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for n, c in enumerate(clips, 1):
        if c.get("error"):
            L.append(f"| {n} | {c['file']} | ERROR: {c['error'][:60].replace('|', '/')} |" + " |" * 15); continue
        p_, im, mo = c["probe"], c["image"], c["motion"]
        segs = ", ".join(f"{s['in']}–{s['out']}" for s in c["candidates"])
        crop = "" if mo["crop_band_detail_ratio"] is None else f"{mo['crop_band_detail_ratio']:.2f}/{mo['crop_band_area_fraction']:.2f}"
        lufs = "" if not c.get("audio") or c["audio"]["integrated_lufs"] is None else f"{c['audio']['integrated_lufs']:.0f}"
        L.append(f"| {n} | {c['file']} | {p_['duration']:.1f} | {p_['display_size'][0]}×{p_['display_size'][1]} | {p_['fps']:g}{' ⚠' if p_['fps_nonstandard'] else ''} | {p_['rotation']} | {c['rank']['sharpness_pct']} | {c['rank']['steadiness_pct']} | {mo['movement']} | {', '.join(im['exposure_flags']) or 'ok'} | {lufs} | {c.get('dup_group', '')} | {segs} | {crop} |  |  |  |  |")
    L += ["", "Crop band = share of image detail inside the centred band kept when cropping to the other orientation /",
          "that band's share of the frame area. Detail share well above area share suggests the subject is central and the crop is safer."]
    (cache / "catalogue.md").write_text("\n".join(L) + "\n")
    print(f"wrote {cache/'catalogue.md'}, catalogue.json, {len(list(sheets.glob('sheet_*.jpg')))} contact sheet(s)")


if __name__ == "__main__":
    sys.exit(main())
