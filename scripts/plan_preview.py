#!/usr/bin/env python3
"""FFmpeg render of a resolved edit_build plan, for when Premiere is unavailable (SPLICE87 skill).

Standard library + ffmpeg/ffprobe. Reads OUT/<name>.plan.json (written by edit_build.py) and writes an H.264/AAC MP4.
It is a labelled SKETCH of the plan, never the edit and never a Premiere export: the label is burned in by default,
and with --no-label the file's metadata comment still says so.

Usage:
  plan_preview.py PLAN.json OUT.mp4 [--range START END] [--size WxH] [--no-label] [--replace]
                  [--max-inputs N] [--storage-override]

Picture (bottom to top at the plan's size and fps): black; the paper ground over paper_ranges; every shot and card
ordered by track, then time. Shots are scaled by the plan's `scale` (percent of the displayed size, rotation
metadata honoured), cropped by `crop` [top, bottom] and `crop_lr` [left, right] (percent of the scaled clip),
centred on (`x`, `y`) in plan pixels and clipped to the frame: fill = cover, fit = contain on black, paper = the
shot at its paper scale over the ground. `v_delay` starts the picture late (source in shifts with it). Cards are
alpha movies (ProRes 4444) laid at native size, centred, with straight-alpha compositing. Any source size, VFR or
odd fps is conformed to the plan fps.

Sound (48 kHz stereo): each audible shot is placed at rec_in - a_lead (the J-cut) from src_in - a_lead to rec_out
with gain_db and the fades edit_build's XML carries (0.12 s sync / 0.3 s bed, longer for a lead; a shot's own
`fade_in` / `fade_out` fields override). Music lanes start at rec_in from src_in with the plan's absolute dB level
keys (ducking under sync, fade in/out). An optional top-level plan key `sfx` ([{path, rec_in, rec_out, src_in, gain_db, note}], e.g. sfx_cues.py stems)
is mixed like music but never ducked and never ducking. Silent or muted sources are skipped. Mixed without normalisation, then a
safety limiter at about -1.5 dBFS (never loudness); integrated loudness is measured and reported at the end.

Long plans render segment by segment (video to libx264 -crf 14 intermediates, sound to PCM), then concatenate.
Never overwrites without --replace; never writes next to source media; honours the storage gate.
"""
import argparse, json, os, re, struct, subprocess, sys, zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import edit_build as EB          # probe, music_keys (import-safe: main is guarded)

SR = 48000
COMMENT = "FFmpeg render of an edit_build plan (not a Premiere export)"
LABEL = "PLAN PREVIEW: NOT A PREMIERE EXPORT"
LIMIT = 0.84                     # about -1.5 dBFS: leaves room for inter-sample peaks under -1 dBTP

FONT = {   # 5x7 bitmap capitals, only what the label needs
    "P": "XXXX.|X...X|X...X|XXXX.|X....|X....|X....", "L": "X....|X....|X....|X....|X....|X....|XXXXX",
    "A": ".XXX.|X...X|X...X|XXXXX|X...X|X...X|X...X", "N": "X...X|XX..X|X.X.X|X..XX|X...X|X...X|X...X",
    "R": "XXXX.|X...X|X...X|XXXX.|X.X..|X..X.|X...X", "E": "XXXXX|X....|X....|XXXX.|X....|X....|XXXXX",
    "V": "X...X|X...X|X...X|X...X|X...X|.X.X.|..X..", "I": "XXXXX|..X..|..X..|..X..|..X..|..X..|XXXXX",
    "W": "X...X|X...X|X...X|X.X.X|X.X.X|XX.XX|X...X", "O": ".XXX.|X...X|X...X|X...X|X...X|X...X|.XXX.",
    "T": "XXXXX|..X..|..X..|..X..|..X..|..X..|..X..", "M": "X...X|XX.XX|X.X.X|X.X.X|X...X|X...X|X...X",
    "X": "X...X|X...X|.X.X.|..X..|.X.X.|X...X|X...X", ":": ".....|..X..|..X..|.....|..X..|..X..|.....",
    " ": ".....|.....|.....|.....|.....|.....|.....",
}


def label_png(path, width_px):
    """White capitals on a translucent black plate, as RGBA PNG (no font library needed)."""
    k = max(1, round(width_px / (len(LABEL) * 6 + 6)))
    cols, rows = len(LABEL) * 6 + 5, 7 + 6
    px = [[(0, 0, 0, 170)] * cols for _ in range(rows)]
    for i, ch in enumerate(LABEL):
        for y, line in enumerate(FONT[ch].split("|")):
            for x, c in enumerate(line):
                if c == "X":
                    px[y + 3][3 + i * 6 + x] = (255, 255, 255, 255)
    raw = b"".join(b"\x00" + b"".join(bytes(p) * k for p in row) for row in px for _ in range(k))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", cols * k, rows * k, 8, 6, 0, 0, 0)) +
           chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    Path(path).write_bytes(png)


def fps_str(fps):
    for nominal, frac in ((23.976, "24000/1001"), (29.97, "30000/1001"), (47.952, "48000/1001"),
                          (59.94, "60000/1001")):
        if abs(fps - nominal) < 0.01:
            return frac
    return repr(int(fps)) if float(fps).is_integer() else repr(fps)


def ff(*args):
    return ["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)]


def run(cmd, what):
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        sys.exit(f"ffmpeg failed ({what}):\n{p.stderr.strip()[-1500:]}")
    return p


def num(x):
    return f"{x:.6f}".rstrip("0").rstrip(".") or "0"


# ---- reading the plan -----------------------------------------------------------------------------------------

def video_items(plan, fps, fx, W, H, warn):
    """Every picture layer, bottom to top: frame range [fa, fb), source start (s), size and visible box."""
    items = []
    fr = lambda t: int(round(t * fps))
    for a, b, g in plan.get("paper_ranges", []):
        if g and os.path.exists(g):
            items.append({"kind": "paper", "path": g, "fa": fr(a), "fb": fr(b), "src": 0.0, "z": (0, a)})
    for s in plan["shots"]:
        pr = EB.probe(s["path"])
        if not pr["video"]:
            warn.append(f"{os.path.basename(s['path'])}: no picture stream, skipped")
            continue
        w, h = max(2, round(pr["dw"] * s["scale"] / 100 * fx)), max(2, round(pr["dh"] * s["scale"] / 100 * fx))
        ct, cb = (s.get("crop") or [0, 0])[:2]
        cl, cr = (s.get("crop_lr") or [0, 0])[:2]
        l, r, t, b = (round(w * cl / 100), round(w * cr / 100), round(h * ct / 100), round(h * cb / 100))
        vd = s.get("v_delay", 0.0)
        items.append({"kind": "shot", "path": s["path"], "fa": fr(s["rec_in"] + vd), "fb": fr(s["rec_out"]),
                      "src": s["src_in"] + vd, "z": (s["track"], s["rec_in"]), "w": w, "h": h,
                      "box": (s["x"] * fx - w / 2 + l, s["y"] * fx - h / 2 + t, w - l - r, h - t - b, l, t)})
    CT = plan.get("card_track", 3)
    for c in plan.get("cards", []):
        pr = EB.probe(c["path"])
        w, h = max(2, round(pr["dw"] * fx)), max(2, round(pr["dh"] * fx))
        items.append({"kind": "card", "path": c["path"], "fa": fr(c["rec_in"]), "fb": fr(c["rec_out"]),
                      "src": c.get("src_in", 0.0), "z": (c.get("track") or CT, c["rec_in"]), "w": w, "h": h,
                      "box": ((W - w) / 2, (H - h) / 2, w, h, 0, 0)})
    items.sort(key=lambda i: i["z"])
    return items


def audio_items(plan):
    """Every sound layer: timeline seconds [a, b), source start, gain (dB, or absolute dB keys) and fades."""
    out = []
    for s in plan["shots"]:
        if s.get("audio") == "mute" or s.get("gain_db", 0) <= -96:
            continue
        if not EB.probe(s["path"])["ach"]:
            continue                                   # silent source: nothing to place
        lead = s.get("a_lead", 0.0)
        fi = 0.12 if s.get("audio") == "sync" else 0.3
        out.append({"path": s["path"], "a": s["rec_in"] - lead, "b": s["rec_out"], "src": s["src_in"] - lead,
                    "gain": s["gain_db"], "keys": None,
                    "fade_in": s.get("fade_in", max(fi, lead * 0.8)), "fade_out": s.get("fade_out", fi)})
    for m in plan.get("music", []):
        if not EB.probe(m["path"])["ach"]:
            continue
        keys = m.get("keys") or EB.music_keys(m, plan["shots"])
        out.append({"path": m["path"], "a": m["rec_in"], "b": m["rec_out"], "src": m["src_in"],
                    "gain": m["gain_db"], "keys": [tuple(k) for k in keys], "fade_in": 0, "fade_out": 0})
    for x in plan.get("sfx") or []:                   # SFX stems: placed like music, never ducked, never ducking
        if not os.path.exists(x["path"]) or not EB.probe(x["path"])["ach"]:
            continue
        out.append({"path": x["path"], "a": x["rec_in"], "b": x["rec_out"], "src": x.get("src_in", 0.0),
                    "gain": x.get("gain_db", 0.0), "keys": None, "fade_in": 0.005, "fade_out": 0.005})
    return out


# ---- segmentation ---------------------------------------------------------------------------------------------

def cut_points(vitems, aitems, fps, S, E, max_inputs):
    vr = [(i["fa"], i["fb"]) for i in vitems]
    ar = [(round(i["a"] * fps), round(i["b"] * fps)) for i in aitems]
    bounds = sorted({b for r in vr + ar for b in r if S < b < E} | {E})
    count = lambda rs, a, b: sum(1 for x, y in rs if x < b and y > a)
    cuts, cur = [S], S
    while cur < E:
        best = None
        for b in bounds:
            if b <= cur:
                continue
            if best is not None and (count(vr, cur, b) > max_inputs or count(ar, cur, b) > max_inputs):
                break
            best = b
        cuts.append(best)
        cur = best
    return cuts


# ---- one video segment ----------------------------------------------------------------------------------------

def render_video(items, S, E, fps, W, H, out, work):
    fs, n = fps_str(fps), E - S
    cmd = []
    lines = [f"color=c=black:s={W}x{H}:r={fs}:d={num(n / fps)},format=yuv444p[b0]"]
    cur, k = "b0", 0
    for it in items:
        if not (it["fa"] < E and it["fb"] > S):
            continue
        e0, e1 = max(it["fa"], S), min(it["fb"], E)
        off = it["src"] + (e0 - it["fa"]) / fps
        chain = ["setpts=PTS-STARTPTS", f"fps={fs}:round=near"]
        if it["kind"] == "paper":
            d = EB.probe(it["path"])["dur"]
            pre = ["-stream_loop", "-1", "-ss", num(off % d if d > 0 else 0)]
            chain += [f"scale={W}:{H}:force_original_aspect_ratio=increase", f"crop={W}:{H}"]
            x = y = 0
        else:
            pre = ["-ss", num(off)]
            x0, y0, vw, vh, cl, ct = it["box"]
            ix0, iy0, ix1, iy1 = max(x0, 0), max(y0, 0), min(x0 + vw, W), min(y0 + vh, H)    # clip to the frame
            if ix1 - ix0 < 1 or iy1 - iy0 < 1:
                continue
            pr = EB.probe(it["path"])
            if (it["w"], it["h"]) != (pr["dw"], pr["dh"]):
                chain.append(f"scale={it['w']}:{it['h']}:flags=bicubic")
            cw, chh = max(1, round(ix1 - ix0)), max(1, round(iy1 - iy0))
            sx, sy = round(cl + (ix0 - x0)), round(ct + (iy0 - y0))
            if (cw, chh, sx, sy) != (it["w"], it["h"], 0, 0):
                chain.append(f"crop={cw}:{chh}:{sx}:{sy}")
            x, y = round(ix0), round(iy0)
        k += 1
        cmd += pre + ["-t", num((e1 - e0) / fps + 0.25), "-i", it["path"]]
        chain += [f"format={'yuva444p' if it['kind'] == 'card' else 'yuv444p'}", f"trim=end_frame={e1 - e0}",
                  f"setpts=PTS-STARTPTS+{num((e0 - S) / fps)}/TB"]
        lines.append(f"[{k - 1}:v]" + ",".join(chain) + f"[v{k}]")
        lines.append(f"[{cur}][v{k}]overlay=x={x}:y={y}:eof_action=pass:format=yuv444[b{k}]")
        cur = f"b{k}"
    script = work / f"{out.stem}.graph"
    script.write_text(";\n".join(lines) + "\n")
    run(ff(*cmd, "-filter_complex_script", script, "-map", f"[{cur}]", "-an", "-c:v", "libx264", "-crf", 14,
           "-preset", "veryfast", "-pix_fmt", "yuv420p", "-r", fs, "-frames:v", n, out), f"picture {S}-{E}")


# ---- one sound segment ----------------------------------------------------------------------------------------

def db_expr(keys):
    keys = sorted(keys)
    e = num(keys[-1][1])
    for (t0, v0), (t1, v1) in reversed(list(zip(keys, keys[1:]))):
        if t1 - t0 < 1e-6:
            continue
        e = f"if(lt(t,{num(t1)}),{num(v0)}+({num(v1 - v0)})*(t-{num(t0)})/{num(t1 - t0)},{e})"
    return f"pow(10,(if(lt(t,{num(keys[0][0])}),{num(keys[0][1])},{e}))/20)"


def render_audio(items, S, E, fps, out, work):
    ss, se = round(S / fps * SR), round(E / fps * SR)
    n = se - ss
    cmd, labels = [], ["[z]"]
    lines = [f"anullsrc=r={SR}:cl=stereo,atrim=end_sample={n}[z]"]
    for it in items:
        a, b = round(it["a"] * SR), round(it["b"] * SR)
        if not (a < se and b > ss):
            continue
        e0, e1 = max(a, ss), min(b, se)
        off = it["src"] + (e0 - a) / SR
        if off < 0:                      # source before its start: begin later by the missing part
            e0 += round(-off * SR)
            off = 0.0
        ln = e1 - e0
        if ln <= 0:
            continue
        k = len(labels)
        cmd += ["-ss", num(off), "-t", num(ln / SR + 0.2), "-i", it["path"]]
        ch = [f"[{k - 1}:a]aformat=sample_rates={SR}:channel_layouts=stereo", f"atrim=end_sample={ln}",
              "asetpts=PTS-STARTPTS"]
        if it["keys"]:
            ch += ["asetnsamples=n=512:p=0",
                   f"volume=volume='{db_expr([(t - e0 / SR, v) for t, v in it['keys']])}':eval=frame:precision=float"]
        else:
            ch.append(f"volume={it['gain']}dB")
            if a >= ss and it["fade_in"] > 0:
                ch.append(f"afade=t=in:d={num(min(it['fade_in'], ln / SR / 2))}")
            if b <= se and it["fade_out"] > 0:
                d = min(it["fade_out"], ln / SR / 2)
                ch.append(f"afade=t=out:st={num(ln / SR - d)}:d={num(d)}")
        ch.append(f"adelay={e0 - ss}S|{e0 - ss}S")
        lines.append(",".join(ch) + f"[a{k}]")
        labels.append(f"[a{k}]")
    lines.append("".join(labels) + f"amix=inputs={len(labels)}:duration=first:normalize=0,apad=whole_len={n},"
                 f"atrim=end_sample={n}[aout]")
    script = work / f"{out.stem}.graph"
    script.write_text(";\n".join(lines) + "\n")
    run(ff(*cmd, "-filter_complex_script", script, "-map", "[aout]", "-c:a", "pcm_f32le", "-ar", SR, out),
        f"sound {S}-{E}")


# ---- main -----------------------------------------------------------------------------------------------------

def concat(parts, out, work, kind):
    lst = work / f"{kind}.concat.txt"
    lst.write_text("".join(f"file '{p}'\n" for p in parts))
    run(ff("-f", "concat", "-safe", 0, "-i", lst, "-c", "copy", out), f"concat {kind}")


def measure(path):
    p = subprocess.run(["ffmpeg", "-nostdin", "-nostats", "-i", str(path), "-vn", "-af", "ebur128=peak=true",
                        "-f", "null", "-"], capture_output=True, text=True)
    tail = p.stderr[p.stderr.rfind("Summary:"):]
    g = lambda pat: (re.search(pat, tail) or [None, None])[1]
    return g(r"I:\s+(-?[\d.]+|-inf) LUFS"), g(r"LRA:\s+([\d.]+) LU"), g(r"Peak:\s+(-?[\d.]+|-inf) dBFS")


def main(argv=None):
    import scratch
    import storage
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("plan"); ap.add_argument("out")
    ap.add_argument("--range", nargs=2, type=float, metavar=("START", "END"), help="render only this section (seconds)")
    ap.add_argument("--size", metavar="WxH", help="quick proxy size, same aspect as the plan")
    ap.add_argument("--no-label", action="store_true", help="omit the burned label (the metadata comment stays)")
    ap.add_argument("--replace", action="store_true", help="allow overwriting an existing output")
    ap.add_argument("--max-inputs", type=int, default=12, help="inputs per segment before the render is split")
    ap.add_argument("--scratch-gib", type=float, help="override the estimated preview scratch budget")
    storage.add_override(ap)
    a = ap.parse_args(argv)
    for t in ("ffmpeg", "ffprobe"):
        EB.need(t)
    plan = json.load(open(a.plan))
    out = Path(a.out).expanduser().resolve()
    if out.suffix.lower() != ".mp4":
        sys.exit("error: the output must be an .mp4 file")
    if out.exists() and not a.replace:
        sys.exit(f"error: {out} exists; choose another name or pass --replace")
    srcs = {Path(p).resolve() for p in
            [s["path"] for s in plan["shots"]] + [c["path"] for c in plan.get("cards", [])] +
            [m["path"] for m in plan.get("music", [])] + [s["path"] for s in plan.get("sfx", [])] +
            [g for _, _, g in plan.get("paper_ranges", []) if g]}
    if out in srcs or out.parent in {s.parent for s in srcs}:
        sys.exit(f"error: {out.parent} holds source media; render to a different folder")

    W, H = plan["size"]
    fps = plan["fps"]
    total = round(plan["duration"] * fps)
    S, E = 0, total
    if a.range:
        S, E = max(0, round(a.range[0] * fps)), min(total, round(a.range[1] * fps))
        if E <= S:
            sys.exit(f"error: --range {a.range[0]}..{a.range[1]} is empty (plan runs 0..{plan['duration']:.2f} s)")
    Wp, Hp = W, H
    if a.size:
        m = re.fullmatch(r"(\d+)x(\d+)", a.size)
        if not m:
            sys.exit("error: --size is WxH, e.g. 640x360")
        Wp, Hp = int(m[1]) // 2 * 2, int(m[2]) // 2 * 2
        if abs(Wp / Hp - W / H) > 0.01:
            sys.exit(f"error: --size {a.size} changes the aspect of the {W}x{H} plan")
    fx = Wp / W
    # Video/audio segments and both concatenates can coexist with the final encode.
    rate = 6.0e6 * (Wp * Hp * fps / (1920 * 1080 * 30)) + SR * 2 * 4
    gib = a.scratch_gib if a.scratch_gib is not None else max(0.125, 3 * rate * (E - S) / fps / scratch.GIB)
    storage.gate_or_exit(out.parent, "render", need_gb=gib * scratch.GIB / storage.GB, override=a.storage_override)

    warn = []
    vitems = video_items(plan, fps, fx, Wp, Hp, warn)
    aitems = audio_items(plan)
    cuts = cut_points(vitems, aitems, fps, S, E, a.max_inputs)
    try:
        with scratch.job_dir("plan-preview", budget_gib=gib, root=out.parent,
                             override=a.storage_override, io_limit=storage.load_policy()["per_device_io_jobs"]) as job:
            render_preview(job, out, a, vitems, aitems, cuts, Wp, Hp, fps, S, E)
    except (ValueError, OSError, storage.StorageRefused, scratch.BudgetExceeded) as e:
        print(f"plan preview: {e}", file=sys.stderr)
        return 2
    for w in warn:
        print("WARN ", w)
    i, lra, pk = measure(out)
    print(f"{out}: {(E - S) / fps:.2f} s, {Wp}x{Hp} @ {fps:g}, {len(cuts) - 1} segment(s); "
          f"integrated loudness {i} LUFS, LRA {lra} LU, peak {pk} dBFS (this preview's own mix)")
    print("REMINDER: this is an FFmpeg preview of the plan, a labelled sketch: not a Premiere export and never "
          "the edit." + (" The label is omitted; the metadata comment says so." if a.no_label else ""))
    return 0


def render_preview(job, out, args, vitems, aitems, cuts, Wp, Hp, fps, S, E):
    from storage_plan import publish_output

    work = job.path
    vparts, aparts = [], []
    for i, (c0, c1) in enumerate(zip(cuts, cuts[1:])):
        job.check()
        v, au = work / f"v{i:04d}.mp4", work / f"a{i:04d}.wav"
        render_video(vitems, c0, c1, fps, Wp, Hp, v, work)
        job.check()
        render_audio(aitems, c0, c1, fps, au, work)
        vparts.append(v); aparts.append(au)
        print(f"segment {i + 1}/{len(cuts) - 1}: {c0 / fps:.2f}-{c1 / fps:.2f} s", flush=True)
    vall, aall = work / "video.mp4", work / "sound.wav"
    job.check()
    concat(vparts, vall, work, "video")
    job.check()
    concat(aparts, aall, work, "sound")
    job.check()
    fc = [f"[1:a]alimiter=limit={LIMIT}:attack=5:release=60:level=0,aresample={SR}[a]"]
    extra, vmap = [], "0:v"
    if not args.no_label:
        png = work / "label.png"
        label_png(png, Wp * 0.34)
        extra = ["-i", png]
        fc.insert(0, f"[0:v][2:v]overlay=x={max(4, Wp // 64)}:y={max(4, Hp // 36)}[v]")
        vmap = "[v]"
    tmp = work / "final.mp4"
    run(ff("-i", vall, "-i", aall, *extra, "-filter_complex", ";".join(fc), "-map", vmap, "-map", "[a]",
           "-c:v", "libx264", "-crf", 18, "-preset", "medium", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "256k",
           "-ar", SR, "-ac", 2, "-t", num((E - S) / fps), "-metadata", f"comment={COMMENT}",
           "-movflags", "+faststart", tmp), "final encode")
    job.check()
    if args.replace:
        os.replace(tmp, out)
    else:
        publish_output(tmp, out)


if __name__ == "__main__":
    sys.exit(main())
