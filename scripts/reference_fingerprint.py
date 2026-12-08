#!/usr/bin/env python3
"""Creative fingerprint of a reference video or an export (SPLICE87 skill). Standard library + ffmpeg.

Measures what can be measured in a film so its editing language can be discussed and adapted:
shots and their lengths, pacing over time, camera-movement direction, colour and tone, texture,
loudness, quiet moments, and how cuts sit against the music's beat grid. It writes the
measurements as JSON plus a Markdown report that keeps three things apart: what was measured,
what must be interpreted by a person or an agent looking at frames, and what is not available.

It does not judge quality and does not understand content. Cut detection is approximate: see the
report's own limits. Local files only: it will not open a URL.

Usage:
  reference_fingerprint.py FILE OUT_DIR [--label NAME] [--scene-threshold 10] [--cuts-file FILE]
                           [--frames] [--ocr] [--review] [--blueprint SECONDS] [--music-json FILE]

  --cuts-file   cut times in seconds, one per line or a JSON list, from a timeline read-out. They are
                added to the detected cuts. Use it whenever the real cut list is known (an export).
  --frames      also save downscaled JPEGs (one per shot, three for long shots, one per black
                segment) and a contact sheet, with an INDEX.md that maps each tile to its time
  --ocr         read on-screen text from those frames with macOS Vision, locally (implies --frames)
  --review      the file is your own export under review, not a reference: adjusts the wording
  --blueprint   scale the pacing structure to a film of SECONDS; with --music-json (output of
                music_analysis.py for YOUR track) section boundaries snap to phrases or bars
"""
import argparse, json, math, re, statistics, subprocess, sys, tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze_footage import probe, run, parse_metadata_print, pass_metrics, pass_audio  # noqa: E402
from music_analysis import short_term_loudness  # noqa: E402

HERE = Path(__file__).resolve().parent
SCHEMA = 2
BUCKETS = [(0, 0.5), (0.5, 1), (1, 2), (2, 4), (4, 8), (8, 1e9)]


def tc(t):
    """Times are printed as decimal seconds everywhere."""
    return f"{t:.2f} s"


def pct(x):
    return f"{round(x * 100)}%"


def detect_cuts(path, threshold, fps, tmp):
    """Hard cuts at the native frame rate, from ffmpeg's scdet score for every frame.

    "strong": the score reaches the threshold. "probable": the score is at least 2 and at least
    three times the average of its neighbours, which finds cuts between similar or dark pictures
    that a fixed threshold misses (the rolling-ratio idea is PySceneDetect's AdaptiveDetector,
    BSD-3-Clause; this is an independent implementation). Probable cuts include false alarms in
    fast action. Dissolves are not found by either rule.
    """
    mfile = Path(tmp) / "scd.txt"
    run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-an", "-vf",
         f"scale=320:-2,scdet=threshold=0.1,metadata=mode=print:file='{mfile}'", "-f", "null", "-"])
    rows = parse_metadata_print(mfile.read_text()) if mfile.exists() else []
    sc = [(r["t"], r.get("lavfi.scd.score", 0.0)) for r in rows]
    cuts, last, k = [], -1.0, 8
    for i, (t, s) in enumerate(sc):
        if t - last < 3.0 / fps:
            continue
        near = [x for j, (_, x) in enumerate(sc[max(0, i - k):i + k + 1], max(0, i - k)) if abs(j - i) > 1]
        local = statistics.fmean(near) if near else 0.0
        kind = "strong" if s >= threshold else ("probable" if s >= 2.0 and s >= 3.0 * max(local, 0.3) else None)
        if kind:
            cuts.append({"t": round(t, 3), "score": round(s, 1), "confidence": kind})
            last = t
    return cuts


def read_cuts_file(path):
    text = Path(path).read_text().strip()
    try:
        values = json.loads(text)
    except ValueError:
        values = [x for x in re.split(r"[\s,;]+", text) if x]
    return sorted(float(v) for v in values)


def detect_black(path):
    _, err = run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", str(path), "-an",
                  "-vf", "blackdetect=d=0.2:pix_th=0.10", "-f", "null", "-"])
    return [{"start": round(float(a), 3), "end": round(float(b), 3)}
            for a, b in re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", err)]


def detect_quiet(path, integrated):
    """Stretches at least 20 dB below the programme's own level (never above -35 dB) for 0.3 s or more."""
    level = -40.0 if integrated is None else max(-70.0, min(-35.0, integrated - 20.0))
    _, err = run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", str(path), "-vn",
                  "-af", f"silencedetect=n={level:.1f}dB:d=0.3", "-f", "null", "-"])
    starts = [float(x) for x in re.findall(r"silence_start:\s*(-?[\d.]+)", err)]
    ends = [float(x) for x in re.findall(r"silence_end:\s*([\d.]+)", err)]
    return round(level, 1), [{"start": round(max(0.0, s), 3), "end": round(e, 3)} for s, e in zip(starts, ends)]


def texture(path, tmp):
    """Spatial detail (SI) and frame-to-frame change (TI), ITU-T P.910, sampled at 4 fps."""
    mfile = Path(tmp) / "siti.txt"
    run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-an", "-vf",
         f"fps=4,scale=480:-2,format=yuv420p,siti,metadata=mode=print:file='{mfile}'", "-f", "null", "-"])
    rows = parse_metadata_print(mfile.read_text()) if mfile.exists() else []
    si = [r["lavfi.siti.si"] for r in rows if "lavfi.siti.si" in r]
    ti = [r["lavfi.siti.ti"] for r in rows if "lavfi.siti.ti" in r]
    return {"spatial_detail_si_mean": round(statistics.fmean(si), 1) if si else None,
            "temporal_change_ti_mean": round(statistics.fmean(ti), 1) if ti else None}


def palette(path, start=None, end=None, n=6):
    """Dominant colours by ffmpeg palettegen, darkest to lightest, as hex."""
    cmd = ["ffmpeg", "-nostdin", "-v", "error"]
    if start is not None:
        cmd += ["-ss", f"{start:.3f}", "-t", f"{max(0.5, end - start):.3f}"]
    cmd += ["-i", str(path), "-an", "-vf",
            f"fps=2,scale=160:-2,palettegen=max_colors={n}:reserve_transparent=0:stats_mode=full",
            "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    try:
        raw = run(cmd, binary=True)
    except RuntimeError:
        return []
    out = []
    for i in range(0, min(len(raw), 3 * n), 3):
        h = f"#{raw[i]:02x}{raw[i + 1]:02x}{raw[i + 2]:02x}"
        if h not in out:
            out.append(h)
    return out


def motion_series(path, dsize):
    """Signed global motion per 1/6 s by integral projections: +x means the picture content moves
    right (camera pans left), +y means content moves down. Push-ins, pull-outs and rotation are
    not measured."""
    W, H = dsize
    w = 96
    h = max(2, int(round(96 * H / W / 2)) * 2)
    raw = run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-an",
               "-vf", f"fps=6,scale={w}:{h}:flags=area,format=gray", "-f", "rawvideo", "-"], binary=True)
    n = len(raw) // (w * h)
    prof, sigs = [], []
    bw, bh = w // 8, h // 6
    for i in range(n):
        f = raw[i * w * h:(i + 1) * w * h]
        prof.append(([sum(f[x::w]) / h for x in range(w)], [sum(f[y * w:(y + 1) * w]) / w for y in range(h)]))
        sigs.append([sum(f[(gy * bh + y) * w + gx * bw + x] for y in range(0, bh, 2) for x in range(0, bw, 2)) / ((bh + 1) // 2 * ((bw + 1) // 2))
                     for gy in range(6) for gx in range(8)])

    def shift(a, b, maxs):
        best, bs, zero = None, 0, 0.0
        for s in range(-maxs, maxs + 1):
            lo, hi = max(0, s), min(len(a), len(a) + s)
            if hi - lo < len(a) // 2:
                continue
            e = sum(abs(a[k] - b[k - s]) for k in range(lo, hi)) / (hi - lo)
            if s == 0:
                zero = e
            if best is None or e < best:
                best, bs = e, s
        # Flat or dark pictures match at any shift: only report a shift that clearly beats standing still.
        return bs if best < 0.85 * zero else 0

    series = [(0.0, 0.0)]
    for i in range(1, n):
        series.append((100 * shift(prof[i][0], prof[i - 1][0], 12) / w, 100 * shift(prof[i][1], prof[i - 1][1], 8) / h))
    return series, sigs  # motion in % of frame width / height per 1/6 s; 8x6 block means per sample


def soft_changes(sigs, start, end, fade_in=False, fade_out=False, threshold=30.0):
    """Moments inside a shot where the whole picture changes over half a second without a detected
    cut: a dissolve, a whip pan or an undetected cut. Returned as times to look at, not as facts."""
    # A fade from or to black changes the whole picture too; leave a second clear at those ends.
    a = int((start + (1.0 if fade_in else 0.3)) * 6)
    b = min(int((end - (1.0 if fade_out else 0.2)) * 6) - 3, len(sigs) - 3)   # the sound can outlast the picture
    peaks, last = [], -9
    for i in range(max(0, a), b):
        d = sum(abs(x - y) for x, y in zip(sigs[i + 3], sigs[i])) / len(sigs[i])
        if d >= threshold and i - last > 6:
            peaks.append({"t": round((i + 1.5) / 6, 2), "change": round(d, 1)})
            last = i
        elif d >= threshold and peaks and d > peaks[-1]["change"]:
            peaks[-1] = {"t": round((i + 1.5) / 6, 2), "change": round(d, 1)}
            last = i
    return peaks


def edge_fades(metrics, start, end, enters, exits):
    """A brightness ramp cut off by a hard cut: a fade inherited from the source and interrupted.
    Sampled at 4 fps, so only ramps of about half a second or more are seen."""
    ys = [m["yavg"] for m in metrics if start <= m["t"] < end and m.get("yavg") is not None]
    out = []
    if len(ys) >= 6:
        body = statistics.median(ys)
        if exits == "cut" and ys[-1] < 0.8 * body and ys[-3] > ys[-2] > ys[-1]:
            out.append("darkens into the cut at its end")
        if enters == "cut" and ys[0] < 0.8 * body and ys[0] < ys[1] < ys[2]:
            out.append("still brightening after the cut at its start")
    return out


def shot_motion(series, start, end):
    seg = series[int(start * 6) + 1:int(end * 6)]  # skip the sample that spans the cut
    if not seg:
        return {"direction": "unknown", "speed_pct_s": None}
    mx, my = 6 * statistics.fmean(s[0] for s in seg), 6 * statistics.fmean(s[1] for s in seg)
    speed = math.hypot(mx, my)
    if speed < 2.0:
        d = "static or subtle"
    elif abs(mx) >= abs(my):
        d = "content moves right (camera left)" if mx > 0 else "content moves left (camera right)"
    else:
        d = "content moves down (camera up)" if my > 0 else "content moves up (camera down)"
    return {"direction": d, "speed_pct_s": round(speed, 1)}


def norm(values):
    v = [x for x in values if x is not None]
    if len(v) < 2:
        return [0.0 for _ in values]
    s = sorted(v)
    lo, hi = s[int(0.05 * (len(s) - 1))], s[int(0.95 * (len(s) - 1))]
    return [0.0 if x is None or hi <= lo else round(min(1.0, max(0.0, (x - lo) / (hi - lo))), 2) for x in values]


def beat_alignment(times, music, fps):
    """How often picture changes (cuts and entries from black) land on the estimated beat grid,
    against what chance alone would give."""
    period, beats = music["beat_period_s"], music["beats"]
    if not beats or not times:
        return None
    tol = max(1.5 / fps, 0.045)
    bars, phrases = set(music["bars"]), set(music["phrases"])
    on_beat = on_bar = on_phrase = off_beat = 0
    for t in times:
        nearest = min(beats, key=lambda b: abs(b - t))
        d = abs(nearest - t)
        if d <= tol:
            on_beat += 1
            on_bar += nearest in bars
            on_phrase += nearest in phrases
        elif abs(d - period / 2) <= tol:
            off_beat += 1
    n = len(times)
    return {"tolerance_s": round(tol, 3), "picture_changes": n,
            "on_beat_share": round(on_beat / n, 2), "expected_by_chance": round(min(1.0, 2 * tol / period), 2),
            "on_bar_start_share": round(on_bar / n, 2), "on_phrase_start_share": round(on_phrase / n, 2),
            "on_half_beat_share": round(off_beat / n, 2),
            "caveat": "The beat grid is an estimate and bar and phrase positions are assumed (4/4, "
                      f"{music['bars_per_phrase_assumed']}-bar phrases), so the bar and phrase shares mean little until the map is "
                      f"confirmed by ear. Tempo confidence {music['tempo_confidence']} (best tempo score over the average score: "
                      "near 1 means no clear pulse; a short exact loop scores high without having real bars or phrases)."}


def save_frames(path, shots, black, out, label, ocr):
    """One frame per shot, three for shots of 4 s or more, and one per black segment of 0.4 s or more
    (titles often sit on black). INDEX.md maps each contact-sheet tile to its time."""
    fdir = out / f"{label}.frames"
    fdir.mkdir(parents=True, exist_ok=True)
    for old in list(fdir.glob("shot*.jpg")) + list(fdir.glob("black*.jpg")):
        old.unlink()
    wanted = []
    for s in shots:
        points = [("", 0.5)] if s["duration"] < 4 else [("a", 0.2), ("b", 0.5), ("c", 0.8)]
        wanted += [(s["start"] + q * s["duration"], f"shot{s['n']:03d}{suffix}.jpg", f"shot {s['n']}") for suffix, q in points]
    wanted += [((b["start"] + b["end"]) / 2, f"black{i:03d}.jpg", "black segment")
               for i, b in enumerate(black, 1) if b["end"] - b["start"] >= 0.4]
    files = {}
    for t, name, what in sorted(wanted):
        f = fdir / name
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1",
                        "-vf", "scale=640:-2", "-q:v", "5", str(f)], stdin=subprocess.DEVNULL)
        if f.exists():
            files[name] = (what, round(t, 2))
    order = sorted(files, key=lambda n: files[n][1])
    if order:
        cols = min(6, len(order))
        rows = math.ceil(len(order) / cols)
        listing = fdir / "tiles.txt"
        listing.write_text("".join(f"file '{(fdir / n).as_posix()}'\nduration 1\n" for n in order))
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
                        "-vf", f"scale=320:-2,tile={cols}x{rows}", "-frames:v", "1", "-q:v", "5",
                        str(out / f"{label}.contact-sheet.jpg")], stdin=subprocess.DEVNULL)
        listing.unlink(missing_ok=True)
        (fdir / "INDEX.md").write_text(
            f"# Frames of {label}\n\nContact sheet tiles run left to right, top to bottom, {cols} per row, in this order.\n\n"
            "| Tile | File | What | Time |\n|---|---|---|---|\n"
            + "".join(f"| {i} | {n} | {files[n][0]} | {tc(files[n][1])} |\n" for i, n in enumerate(order, 1)))
    text = None
    if ocr and order:
        p = subprocess.run(["swift", str(HERE / "ocr_frames.swift")] + [str(fdir / n) for n in order], capture_output=True, text=True)
        if p.returncode == 0:
            try:
                text = [{"what": files[r["file"]][0], "t": files[r["file"]][1], "file": r["file"], "text": r["text"]}
                        for r in json.loads(p.stdout)]
            except (ValueError, KeyError):
                text = None
        if text is None:
            print(f"OCR not available: {p.stderr.strip()[-200:]}", file=sys.stderr)
    return str(fdir), text


def blueprint(fp, target, music):
    """Scale the reference's proportions and relative cutting rate, in five equal parts, not its shots."""
    dur = fp["source"]["duration_s"]
    scale = target / dur
    phrases = [x for x in ((music or {}).get("phrases") or []) if 0 < x < target]
    bars = [x for x in ((music or {}).get("bars") or []) if 0 < x < target]
    fifths = fp["pacing"]["fifths"]
    rows, prev_end = [], 0.0
    for k, sec in enumerate(fifths):
        end, snapped = sec["end_s"] * scale, None
        if k == len(fifths) - 1:
            end = target
        else:
            # A phrase start if one is close to the proportional boundary, otherwise the nearest bar line.
            near = [x for x in phrases if abs(x - end) <= 0.1 * target and x > prev_end + 0.5]
            grid = [x for x in bars if x > prev_end + 0.5]
            if near:
                end, snapped = min(near, key=lambda x: abs(x - end)), "phrase"
            elif grid:
                end, snapped = min(grid, key=lambda x: abs(x - end)), "bar"
        length = max(0.0, end - prev_end)
        asl = sec["mean_shot_s"]
        rows.append({"start_s": round(prev_end, 2), "end_s": round(end, 2), "snapped_to": snapped,
                     "reference_mean_shot_s": asl, "suggested_shots": max(1, round(length / asl)) if asl else 1,
                     "one_shot_spans_section": asl is not None and asl >= sec["end_s"] - sec["start_s"],
                     "relative_intensity": sec["intensity"], "reference_black_share": sec["black_share"]})
        prev_end = end
    return {"target_duration_s": target, "time_scale": round(scale, 3), "uses_your_music_phrases": bool(phrases or bars),
            "sections": rows,
            "note": "A starting structure only, in five equal parts of the reference; no structure is detected. Shot lengths keep "
                    "the reference's values, because a pace reads the same at any film length; the number of shots changes. It "
                    "inherits every error of the shot list above. Choose shots, order and cut points for your own story. Do not "
                    "reproduce the reference's shot sequence, graphics or music."}


def report(fp, path, review):
    s, p, c = fp["source"], fp["pacing"], fp["colour"]
    L = [f"# {'Measurements of an export' if review else 'Creative fingerprint'}: {fp['label']}", "",
         f"File: `{s['file']}`. {s['duration_s']} s, {s['display_size'][0]}×{s['display_size'][1]}, {s['fps']} fps. Times are decimal seconds."]
    if not review:
        L += ["Record the source URL, creator and licence next to this file before saving it to the library."]
    L += ["", "## Measured", "",
          f"- **Shots:** {p['shot_count']} found. Mean {p['shot_length_s']['mean']} s, median {p['shot_length_s']['median']} s, "
          f"shortest {p['shot_length_s']['min']} s, longest {p['shot_length_s']['max']} s. {p['shot_changes_per_minute']} shot changes per minute.",
          f"- **How the shots were found:** {p['cuts']['strong']} strong cuts, {p['cuts']['probable']} probable cuts (weaker evidence, some are false "
          f"alarms in fast action), {p['cuts']['given']} from the supplied cut list, {p['black_boundaries']} boundaries at black. "
          + ("A cut list was supplied, so the count is as good as that list." if p["cuts"]["given"] else
             "No cut list was supplied: treat the count as approximate, in both directions, and check it against the frames."),
          "- **Shot-length spread:** " + ", ".join(f"{k}: {v}" for k, v in p["histogram"].items()) + "."]
    soft = [(x["n"], ch) for x in fp["shots"] for ch in x["soft_changes"]]
    if soft:
        L += ["- **Possible soft transitions inside shots** (dissolve, whip pan or missed cut; look at these): "
              + ", ".join(f"shot {n} at {tc(ch['t'])}" for n, ch in soft) + "."]
    ramps = [(x["n"], x["start"], f) for x in fp["shots"] for f in x["edge_fades"]]
    if ramps:
        L += ["- **Possible interrupted fades** (a brightness ramp cut off by a hard cut): "
              + ", ".join(f"shot {n} (from {tc(st)}) {f}" for n, st, f in ramps) + "."]
    L += ["- **Pacing by fifth of the film** (mean length of the shots overlapping each fifth, weighted by overlap; "
          "intensity 0–1 blends cut rate, movement and loudness and is a convenience, not a standard measure):"]
    for f in p["fifths"]:
        L.append(f"  - {tc(f['start_s'])} to {tc(f['end_s'])}: {f['shots']} shots overlap, mean {f['mean_shot_s']} s, intensity {f['intensity']}"
                 + (f", {pct(f['black_share'])} black" if f["black_share"] >= 0.1 else ""))
    o = fp["opening"]
    L += [f"- **Opening:** first picture at {o['first_picture_s']} s; first picture-to-picture cut at {o['first_cut_s']} s; "
          f"{o['cuts_in_first_5s']} such cuts in the first 5 s; first sound at {o['first_sound_s']} s."]
    L += [f"- **Black (fades, gaps or title cards on black):** {len(fp['black_segments'])} segments, {fp['black_total_s']} s in total.",
          "- **Movement by shot:** " + ", ".join(f"{k}: {v}" for k, v in fp["movement"]["direction_counts"].items()) + ".",
          f"- **Colour:** dominant palette {' '.join(c['palette'])}. Mean brightness {c['luma_mean']} (0–255), "
          f"tonal range {c['contrast_range']}, saturation {c['saturation_mean']}.",
          "- **Palette by fifth:** " + " | ".join(" ".join(x) for x in c["palette_by_fifth"]) + ".",
          f"- **Texture:** spatial detail {fp['texture']['spatial_detail_si_mean']}, frame-to-frame change {fp['texture']['temporal_change_ti_mean']} (ITU-T P.910 SI/TI)."]
    a = fp.get("audio")
    if a:
        L += [f"- **Loudness:** {a['integrated_lufs']} LUFS integrated, range {a['lra_lu']} LU, true peak {a['true_peak_dbfs']} dBFS.",
              f"- **Quiet moments** (below {a['quiet_threshold_db']} dB, which is 20 dB under this programme's level, for 0.3 s or more; "
              f"quiet is not silent, and the floor level is not measured): {len(a['quiet_moments'])}"
              + (": " + ", ".join(f"{tc(q['start'])} to {tc(q['end'])}" for q in a["quiet_moments"][:8]) if a["quiet_moments"] else "") + "."]
        m = a.get("music")
        if m:
            L += [f"- **Tempo estimate:** {m['bpm']} BPM; {len(m['sections'])} loudness sections."]
        b = a.get("cut_to_beat")
        if b:
            L += [f"- **Picture changes against the beat grid** ({b['picture_changes']} cuts and entries from black): {pct(b['on_beat_share'])} within "
                  f"{b['tolerance_s']} s of a beat (chance alone would give about {pct(b['expected_by_chance'])}); {pct(b['on_bar_start_share'])} on an "
                  f"assumed bar start; {pct(b['on_half_beat_share'])} on the half-beat. {b['caveat']}"]
    else:
        L += ["- **Audio:** none in this file."]
    t = fp.get("on_screen_text")
    if t is not None:
        hits = [x for x in t if x["text"]]
        L += [f"- **On-screen text (macOS Vision, local, on the sampled frames only):** found in {len(hits)} of {len(t)} sampled frames."]
        for x in hits[:12]:
            L.append(f"  - {x['what']} at {tc(x['t'])}: " + "; ".join(f"\"{i['string']}\" ({i['zone']}, height {i['height_pct']}% of frame)" for i in x["text"][:4]))
    if review:
        L += ["", "## For the reviewer", "",
              "These are measurements, not a review. Reconcile the shot list with the timeline read-out and the frames before using any "
              "number here; write your review in its own file."]
    else:
        L += ["", "## Interpretation", "",
              f"Not in this file, which is rewritten on every run. Write it in `{fp['label']}.interpretation.md` next to it, after reading the "
              "measurements and, where permitted, looking at the contact sheet. Mark every statement with its basis: "
              "[measured], [seen in frames], [heard], [from the page text], [inferred]. Cover: structure and emotional progression; "
              "cut motivation and continuity; composition and shot scale; sound; typography and graphics; what makes it distinctive; "
              "which principles to carry over and what would be imitation. The director corrects it."]
    L += ["", "## Not available from this analysis", "",
          "- Cut detection is approximate. On a 24 s test export with a known cut list it found 9 of 10 picture cuts and added 4 false ones in "
          "fast action; cuts between similar or dark pictures are the ones missed. Slow dissolves are not detected at all. Check the count "
          "against the frames, and pass `--cuts-file` when the real list is known.",
          "- A fade through black counts as a shot change at the black; fade lengths are not measured. Cuts and fades already inside a "
          "source clip are not told apart from the editor's own.",
          "- Push-ins, pull-outs, rotation and handheld character are not measured. Movement direction is global picture motion only.",
          "- Shot scale, composition, subject, match cuts and cut motivation need eyes on the frames.",
          "- Bar lines, downbeats and phrases are assumed, not detected. Sound effects, ambience and bridges need ears.",
          "- Text is read on a few sampled frames, in English-biased recognition, so short titles, animation and timing are missed; "
          "fonts are not identified.", ""]
    if fp.get("blueprint"):
        b = fp["blueprint"]
        L += [f"## Pacing blueprint for a {b['target_duration_s']} s film", "",
              ("Section boundaries are snapped to your music: a phrase start where one is near, otherwise a bar line. "
               "Bars and phrases are assumed until confirmed by ear (`click_track.py`)." if b["uses_your_music_phrases"] else
               "No music given: boundaries are proportional. Re-run with `--music-json` once a track is chosen."), "",
              "| Section | Boundary | Reference pace (mean shot) | Suggested shots | Relative intensity | Black in the reference |", "|---|---|---|---|---|---|"]
        for r in b["sections"]:
            L.append(f"| {r['start_s']}–{r['end_s']} s | {r['snapped_to'] or 'proportional'} | {r['reference_mean_shot_s']} s"
                     f"{' (one shot spans this part)' if r['one_shot_spans_section'] else ''} | {r['suggested_shots']} | "
                     f"{r['relative_intensity']} | {pct(r['reference_black_share'])} |")
        L += ["", b["note"], ""]
    Path(path).write_text("\n".join(L))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("reference"); ap.add_argument("out")
    ap.add_argument("--label"); ap.add_argument("--scene-threshold", type=float, default=10.0)
    ap.add_argument("--cuts-file")
    ap.add_argument("--frames", action="store_true"); ap.add_argument("--ocr", action="store_true")
    ap.add_argument("--review", action="store_true")
    ap.add_argument("--blueprint", type=float); ap.add_argument("--music-json")
    a = ap.parse_args()
    ref, out = Path(a.reference), Path(a.out)
    if not ref.is_file():  # local files only: never let ffmpeg open a URL
        sys.exit(f"not a local file: {ref}. Download the reference yourself where its terms allow, then pass the file.")
    ref = ref.resolve()   # an absolute path cannot be mistaken by ffmpeg for a protocol or an option
    label = re.sub(r"[^A-Za-z0-9._ -]+", "_", a.label or ref.stem).strip(". ") or "reference"
    out.mkdir(parents=True, exist_ok=True)
    out = out.resolve()
    info = probe(ref)
    if not info:
        sys.exit("no video stream found")
    fps = info["fps"] or 30.0

    with tempfile.TemporaryDirectory() as tmp:
        cuts = detect_cuts(ref, a.scene_threshold, fps, tmp)
        metrics = pass_metrics(ref, tmp)
        tex = texture(ref, tmp)
        black = detect_black(ref)
        series, sigs = motion_series(ref, info["display_size"])
        if not sigs:
            sys.exit("no picture could be decoded")
        # The container can be longer than the picture (an audio tail); the picture's length is what counts here.
        dur = round(min(info["duration"], len(sigs) / 6.0 + 0.2), 3)

        music = None
        if info["audio"]:
            p = subprocess.run([sys.executable, str(HERE / "music_analysis.py"), str(ref), tmp], capture_output=True, text=True)
            mj = Path(tmp) / f"{ref.stem}.music.json"
            if p.returncode == 0 and mj.exists():
                music = json.loads(mj.read_text())

    cuts = [c for c in cuts if 0.1 < c["t"] < dur - 0.1]
    if a.cuts_file:
        for t in read_cuts_file(a.cuts_file):
            if 0.1 < t < dur - 0.1 and not any(abs(c["t"] - t) <= 1.5 / fps for c in cuts):
                cuts.append({"t": round(t, 3), "score": None, "confidence": "given"})
            else:
                for c in cuts:
                    if abs(c["t"] - t) <= 1.5 / fps:
                        c["confidence"] = "given"
        cuts.sort(key=lambda c: c["t"])
    black = [b for b in black if b["start"] < dur]
    edges = []
    for t in sorted({0.0, dur} | {c["t"] for c in cuts} | {b["start"] for b in black} | {min(b["end"], dur) for b in black}):
        if not edges or t - edges[-1] >= 2.0 / fps:
            edges.append(t)
    edges[-1] = dur

    def in_black(s, e):
        return any(b["start"] <= s + 0.05 and b["end"] >= e - 0.05 for b in black)

    def at_black(t):
        return any(abs(t - b["start"]) < 0.05 or abs(t - b["end"]) < 0.05 for b in black)

    def edge_kind(t, entering):
        if t in (0.0, dur):
            return "start" if entering else "end"
        if any(abs(t - (b["end"] if entering else b["start"])) < 0.05 for b in black):
            return "from black" if entering else "to black"
        return "cut"

    shots = []
    for i in range(len(edges) - 1):
        s, e = edges[i], edges[i + 1]
        if in_black(s, e):
            continue
        sm = [m for m in metrics if s <= m["t"] < e and m.get("yavg") is not None]
        enters, exits = edge_kind(s, True), edge_kind(e, False)
        shots.append({"n": len(shots) + 1, "start": round(s, 3), "end": round(e, 3), "duration": round(e - s, 3),
                      "enters": enters, "exits": exits,
                      "luma": round(statistics.fmean(m["yavg"] for m in sm), 1) if sm else None,
                      "soft_changes": soft_changes(sigs, s, e, enters == "from black", exits == "to black"),
                      "edge_fades": edge_fades(metrics, s, e, enters, exits), **shot_motion(series, s, e)})
    if not shots:
        sys.exit("no picture found: the file is black throughout, or too short to analyse")
    lengths = [s["duration"] for s in shots]
    picture_cuts = [c for c in cuts if not at_black(c["t"])]          # picture to picture
    changes = sorted({c["t"] for c in picture_cuts} | {x["start"] for x in shots[1:] if x["enters"] == "from black"})

    # per-second curves
    secs = max(1, int(math.ceil(dur)))
    cut_rate = [sum(1 for t in changes if abs(t - (i + 0.5)) <= 2.5) / 5.0 for i in range(secs)]
    move = []
    for i in range(secs):
        seg = series[i * 6:(i + 1) * 6]
        move.append(statistics.fmean(math.hypot(x, y) for x, y in seg) * 6 if seg else None)
    loud = [None] * secs
    audio = None
    if info["audio"]:
        st, _ = short_term_loudness(ref)
        for i in range(secs):
            v = [x for (t, x) in st if i <= t < i + 1 and x > -70]
            loud[i] = statistics.fmean(v) if v else None
        levels = pass_audio(ref)
        threshold, quiet = detect_quiet(ref, levels.get("integrated_lufs"))
        audio = {**levels, "quiet_threshold_db": threshold, "quiet_moments": quiet,
                 "music": None if not music else {k: music[k] for k in ("bpm", "beat_period_s", "tempo_confidence", "first_beat_s",
                                                                          "beats_per_bar_assumed", "bars_per_phrase_assumed", "sections", "phrases")},
                 "cut_to_beat": beat_alignment(changes, music, fps) if music else None}
    n_cut, n_move, n_loud = norm(cut_rate), norm(move), norm(loud)
    parts = 3 if info["audio"] else 2
    intensity = [round((n_cut[i] + n_move[i] + (n_loud[i] if info["audio"] else 0)) / parts, 2) for i in range(secs)]

    fifths = []
    for k in range(5):
        s, e = dur * k / 5, dur * (k + 1) / 5
        over = [(x, min(e, x["end"]) - max(s, x["start"])) for x in shots]
        over = [(x, w) for x, w in over if w > 0]
        seg = intensity[int(s):max(int(s) + 1, int(e))]
        blk = sum(max(0.0, min(e, b["end"]) - max(s, b["start"])) for b in black)
        fifths.append({"start_s": round(s, 2), "end_s": round(e, 2), "shots": len(over), "black_share": round(blk / (e - s), 2),
                       "mean_shot_s": round(sum(x["duration"] * w for x, w in over) / sum(w for _, w in over), 2) if over else None,
                       "intensity": round(statistics.fmean(seg), 2) if seg else 0.0})

    dirs = {}
    for s in shots:
        dirs[s["direction"]] = dirs.get(s["direction"], 0) + 1
    ya = [m["yavg"] for m in metrics if m.get("yavg") is not None]
    rng = [m["yhigh"] - m["ylow"] for m in metrics if m.get("yhigh") is not None and m.get("ylow") is not None]
    sat = [m["sat"] for m in metrics if m.get("sat") is not None]
    first_sound = None
    if audio:
        q0 = next((q for q in audio["quiet_moments"] if q["start"] <= 0.05), None)
        first_sound = q0["end"] if q0 else 0.0

    fp = {
        "schema": SCHEMA, "label": label,
        "source": {"file": str(ref), "duration_s": dur, "fps": fps, "display_size": info["display_size"],
                   "orientation": info["orientation"], "has_audio": bool(info["audio"])},
        "evidence": "measured by ffmpeg filters and simple signal analysis; no content understanding; cut detection is approximate",
        "pacing": {"shot_count": len(shots),
                   "cuts": {k: sum(1 for c in cuts if c["confidence"] == k) for k in ("strong", "probable", "given")},
                   "picture_to_picture_cuts": len(picture_cuts),
                   "black_boundaries": sum(1 for x in shots if x["enters"] == "from black") + sum(1 for x in shots if x["exits"] == "to black"),
                   "possible_soft_transitions": sum(len(x["soft_changes"]) for x in shots),
                   "shot_changes_per_minute": round(60 * max(0, len(shots) - 1) / dur, 1),
                   "shot_length_s": {"mean": round(statistics.fmean(lengths), 2), "median": round(statistics.median(lengths), 2),
                                     "min": round(min(lengths), 2), "max": round(max(lengths), 2)},
                   "histogram": {(f"{lo}–{hi} s" if hi < 1e9 else f"over {lo} s"): sum(1 for x in lengths if lo <= x < hi) for lo, hi in BUCKETS},
                   "fifths": fifths,
                   "curves_per_second": {"cut_rate_per_s": [round(x, 2) for x in cut_rate], "movement": n_move,
                                         "loudness": n_loud if info["audio"] else None, "intensity": intensity}},
        "opening": {"first_cut_s": picture_cuts[0]["t"] if picture_cuts else None,
                    "cuts_in_first_5s": sum(1 for c in picture_cuts if c["t"] <= 5),
                    "first_picture_s": shots[0]["start"],
                    "starts_on_black": bool(black) and black[0]["start"] <= 0.05, "first_sound_s": first_sound},
        "black_segments": black, "black_total_s": round(sum(min(b["end"], dur) - b["start"] for b in black), 2),
        "movement": {"direction_counts": dirs, "method": "global integral-projection motion at 6 fps"},
        "colour": {"palette": palette(ref), "palette_by_fifth": [palette(ref, f["start_s"], f["end_s"], 4) for f in fifths],
                   "luma_mean": round(statistics.fmean(ya), 1) if ya else None,
                   "contrast_range": round(statistics.fmean(rng), 1) if rng else None,
                   "saturation_mean": round(statistics.fmean(sat), 1) if sat else None},
        "texture": tex, "audio": audio, "shots": shots, "cuts": cuts,
    }
    if a.frames or a.ocr:
        fdir, text = save_frames(ref, shots, black, out, label, a.ocr)
        fp["frames_dir"] = fdir
        if text is not None:
            fp["on_screen_text"] = text
    if a.blueprint:
        own = json.loads(Path(a.music_json).read_text()) if a.music_json else None
        fp["blueprint"] = blueprint(fp, a.blueprint, own)

    (out / f"{label}.fingerprint.json").write_text(json.dumps(fp, indent=1))
    report(fp, out / f"{label}.fingerprint.md", a.review)
    print(f"{label}: {len(shots)} shots ({fp['pacing']['cuts']['strong']} strong, {fp['pacing']['cuts']['probable']} probable, "
          f"{fp['pacing']['cuts']['given']} given cuts), mean {fp['pacing']['shot_length_s']['mean']} s -> {out / (label + '.fingerprint.md')}")


if __name__ == "__main__":
    import shutil as _shutil
    _missing = [t for t in ("ffmpeg", "ffprobe") if not _shutil.which(t)]
    if _missing and not {"-h", "--help"} & set(sys.argv[1:]):
        sys.exit(f"missing dependency: {', '.join(_missing)} not found on PATH. Install ffmpeg (macOS: brew install ffmpeg) and retry.")
    main()
