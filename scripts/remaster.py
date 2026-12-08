#!/usr/bin/env python3
"""Assessment, remaster plans, FFmpeg previews and Premiere build packages for a published film (SPLICE87 skill).

Standard library + ffmpeg/ffprobe. Reuses analyze_footage.py (probe, per-frame metrics, motion, audio),
reference_fingerprint.py (cut detection, black segments) and edit_build.py (FCP XML for Premiere).

Commands:
  assess SOURCE OUT_DIR [--quick] [--heatmap FILE|--archive DIR --video-id ID] [--ocr] [--frames 12]
      Measures the actual media: shots and pacing, exposure, contrast, white balance and shot-to-shot colour
      consistency, saturation, sharpness, noise, compression blocking, interlacing, camera shake, black/fades,
      loudness, true peak, clipping, noise floor, voice-band share, the energy curve, strong and repetitive
      moments, and a 9:16 / 1:1 reframing estimate per shot. Writes assessment.json, assessment.md and
      representative frames (local files; viewing them follows the project's consent rules).
  plan ASSESSMENT --mode faithful|creative|directors-cut OUT_DIR [--deliverable yt|reel|short|square|trailer]
       [--target-height H] [--upscale] [--from PLAN]
      A versioned remaster plan (<id>_<mode>_vNN.plan.json). Faithful plans hold corrections only; creative
      plans keep the story order; director's-cut plans may restructure. --from starts a new lineage from an
      existing plan: a mode never changes inside one file.
  validate PLAN                 enforce the mode rules (exit 1 on a violation)
  preview PLAN OUT_DIR [--start S --duration D] [--compare split|none] [--height 720]
      FFmpeg fallback render, labelled as a preview: never a Premiere sequence. Versioned, never overwritten.
  build PLAN OUT_DIR --proj CODE [--premiere-project PATH]
      Premiere package: edit_build intents and FCP XML for the reference, restoration and creative sequences,
      plus premiere-apply.json, an ordered list of premiere-connector operations (bins, import, sequence names,
      Lumetri and audio effects, markers, verification, export) for the lease-holding session to apply.
      Nothing here touches Premiere.
  mezzanine SOURCE OUT_DIR      a Premiere-importable derived copy only when needed: video stream-copied when
                                it is H.264/HEVC, otherwise ProRes 422 HQ; audio to PCM. The source is untouched.

Every output says what kind of evidence it is: measured, proposed (needs the director) or planned (not executed).
"""
import argparse
import json
import math
import os
import re
import shutil
import statistics as st
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import yt_common as C  # noqa: E402
import storage  # noqa: E402

MODES = ("faithful", "creative", "directors-cut")
STRUCTURAL = {"remove", "trim", "reorder", "retime", "reframe", "music", "title", "transition", "insert"}
DELIVERABLES = {"yt": (1920, 1080), "reel": (1080, 1920), "short": (1080, 1920), "square": (1080, 1080),
                "trailer": (1920, 1080)}
DELIV_CODE = {"yt": "YT", "reel": "REEL", "short": "SHORT", "square": "SQ", "trailer": "TRAILER"}
LOUD_TARGET = {"yt": -16.5, "trailer": -16.5, "reel": -16.0, "short": -16.0, "square": -16.0}


def need_ff():
    for t in ("ffmpeg", "ffprobe"):
        if not shutil.which(t):
            sys.exit(f"missing dependency: {t} (install ffmpeg, e.g. `brew install ffmpeg`)")


def ff_lib():
    import analyze_footage as AF  # noqa: E402  (imported lazily: --help must work without ffmpeg)
    import reference_fingerprint as RF  # noqa: E402
    return AF, RF


def med(v, default=None):
    v = [x for x in v if x is not None]
    return st.median(v) if v else default


def pct(v, q):
    v = sorted(x for x in v if x is not None)
    return v[min(len(v) - 1, int(q * (len(v) - 1)))] if v else None


def r(x, n=2):
    return None if x is None else round(x, n)


# ---------------------------------------------------------------- measurement passes

def quality_pass(path, fps, tmp):
    """Native-resolution quality indicators on sampled frames: blocking, noise, chroma balance, interlacing."""
    AF, _ = ff_lib()
    mfile = Path(tmp) / "q.txt"
    vf = f"fps={fps},blockdetect,bitplanenoise,signalstats,idet,metadata=mode=print:file='{mfile}'"
    AF.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-an", "-vf", vf, "-f", "null", "-"])
    rows = AF.parse_metadata_print(mfile.read_text()) if mfile.exists() else []
    out = []
    for x in rows:
        out.append({"t": r(x["t"], 3), "block": x.get("lavfi.block"), "noise": x.get("lavfi.bitplanenoise.0.1"),
                    "u": x.get("lavfi.signalstats.UAVG"), "v": x.get("lavfi.signalstats.VAVG"),
                    "tff": x.get("lavfi.idet.multiple.tff"), "bff": x.get("lavfi.idet.multiple.bff"),
                    "prog": x.get("lavfi.idet.multiple.progressive")})
    return out


def edge_columns(path, tmp, w=96, h=54, fps=1.0):
    """Per-second horizontal and vertical distribution of edge energy on tiny frames: where the picture's detail
    is, for reframing to other aspect ratios. -> [(t, cols[w], rows[h])]"""
    AF, _ = ff_lib()
    raw = AF.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-an", "-vf",
                  f"fps={fps},scale={w}:{h}:flags=area,format=gray", "-f", "rawvideo", "-"], binary=True)
    out = []
    for i in range(len(raw) // (w * h)):
        f = raw[i * w * h:(i + 1) * w * h]
        cols, rows = [0.0] * w, [0.0] * h
        for y in range(h - 1):
            for x in range(w - 1):
                g = abs(f[y * w + x + 1] - f[y * w + x]) + abs(f[(y + 1) * w + x] - f[y * w + x])
                cols[x] += g
                rows[y] += g
        out.append((i / fps, cols, rows))
    return out


def best_window(profile, frac):
    """Best window of width frac (0..1) over an energy profile -> (centre 0..1, share of energy inside)."""
    n = len(profile)
    k = max(1, int(round(frac * n)))
    tot = sum(profile) or 1e-9
    best, at = -1, 0
    s = sum(profile[:k])
    for i in range(0, n - k + 1):
        if i:
            s += profile[i + k - 1] - profile[i - 1]
        if s > best:
            best, at = s, i
    return (at + k / 2) / n, best / tot


def audio_extra(path):
    """Clipping, noise floor, DC and voice-band share. Measurements only; intelligibility is a listening judgement."""
    AF, _ = ff_lib()
    _, err = AF.run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-v", "info", "-i", str(path), "-vn",
                     "-af", "astats=measure_perchannel=none:measure_overall=Peak_level+Peak_count+Noise_floor+DC_offset+Flat_factor",
                     "-f", "null", "-"])
    def last(k):
        m = re.findall(rf"{k}:\s*(-?[\d.]+|-?inf)", err)
        try:
            return float(m[-1]) if m else None
        except ValueError:
            return None
    _, err2 = AF.run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-v", "info", "-i", str(path), "-vn",
                      "-af", "highpass=f=300,lowpass=f=3400,ebur128", "-f", "null", "-"])
    m = re.findall(r"I:\s+(-?[\d.]+) LUFS", err2)
    return {"peak_level_db": last("Peak level dB"), "peak_count": last("Peak count"),
            "noise_floor_db": last("Noise floor dB"), "dc_offset": last("DC offset"),
            "flat_factor": last("Flat factor"), "voice_band_lufs": float(m[-1]) if m else None}


def has_audio(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0",
                        str(path)], capture_output=True, text=True)
    return bool(p.stdout.strip())


# ---------------------------------------------------------------- assessment

def shot_table(cuts, duration, min_len=0.25):
    b = [0.0] + [c["t"] for c in cuts if min_len < c["t"] < duration - min_len] + [duration]
    shots = []
    for i in range(len(b) - 1):
        if b[i + 1] - b[i] >= min_len or not shots:
            shots.append({"i": len(shots), "start": round(b[i], 3), "end": round(b[i + 1], 3)})
        else:
            shots[-1]["end"] = round(b[i + 1], 3)
    return shots


def within(rows, a, b, key):
    return [x[key] for x in rows if a <= x["t"] < b and x.get(key) is not None]


def issues_from(m, size):
    """Turn measurements into issues with severity, evidence and the mode-appropriate fix."""
    W, H = size
    out = []
    def add(kind, sev, evidence, fix):
        out.append({"kind": kind, "severity": sev, "evidence": evidence, "fix": fix})
    y, ylow, yhigh = m["luma_median"], m["luma_low_p10"], m["luma_high_p90"]
    if y is not None and y < 70:
        add("underexposure", "high" if y < 50 else "medium", f"median luma {y:.0f}/255", "lift exposure and midtones gently; protect highlights")
    if y is not None and y > 175:
        add("overexposure", "medium", f"median luma {y:.0f}/255", "lower exposure; recover highlights where data remains")
    if ylow is not None and yhigh is not None and yhigh - ylow < 130:
        add("low contrast", "medium" if yhigh - ylow < 100 else "low", f"luma 10–90 % spread {yhigh - ylow:.0f}",
            "restore black and white points; S-curve only within taste")
    if ylow is not None and ylow > 40:
        add("lifted blacks", "low", f"10th-percentile luma {ylow:.0f}", "set the black point")
    cast = m.get("colour_cast")
    if cast and cast["magnitude"] > 5:
        add("white balance", "medium" if cast["magnitude"] > 9 else "low",
            f"average chroma offset {cast['magnitude']:.1f} toward {cast['direction']}", "neutralise temperature/tint on neutral references")
    if m.get("shot_colour_spread") and m["shot_colour_spread"] > 6:
        add("shot-to-shot colour inconsistency", "medium", f"spread of per-shot colour balance {m['shot_colour_spread']:.1f}",
            "balance shots to each other before any look")
    s = m.get("saturation_median")
    if s is not None and s < 25:
        add("low saturation", "low", f"median saturation {s:.0f}", "modest saturation/vibrance; keep skin natural")
    if s is not None and s > 95:
        add("oversaturation", "low", f"median saturation {s:.0f}", "reduce saturation; check skin")
    if m.get("blur_median") and m["blur_median"] > 8:
        add("softness", "medium" if m["blur_median"] > 11 else "low", f"blurdetect median {m['blur_median']:.1f}",
            "light sharpening only; never invent detail")
    # bit-plane noise: clean synthetic 0.07, heavy grain 1.0, but a clean dithered animation measured 0.58
    if m.get("noise_median") is not None and m["noise_median"] > 0.75:
        add("noise", "high" if m["noise_median"] > 0.9 else "medium", f"bit-plane noise {m['noise_median']:.2f}",
            "temporal denoise, mild; keep grain character")
    if m.get("block_median") is not None and m["block_median"] > 25:
        add("compression artefacts", "high" if m["block_median"] > 45 else "medium", f"blockdetect median {m['block_median']:.1f}",
            "deblock lightly before any sharpening")
    if m.get("interlaced_share", 0) > 0.3:
        add("interlacing", "high", f"{100 * m['interlaced_share']:.0f} % of sampled frames interlaced", "deinterlace (bwdif)")
    if m.get("shake_rms_pct") and m["shake_rms_pct"] > 0.5:
        add("camera shake", "medium" if m["shake_rms_pct"] > 1.0 else "low", f"shake {m['shake_rms_pct']:.2f} % of frame",
            "stabilise selected shots only (Warp Stabilizer in Premiere; deshake in previews)")
    if H < 720:
        add("low resolution", "medium", f"{W}x{H}", "evaluate upscaling on a test passage; never by default")
    a = m.get("audio") or {}
    I, tp = a.get("integrated_lufs"), a.get("true_peak_dbfs")
    if I is not None and (I < -23 or I > -13):
        add("loudness", "medium", f"integrated {I:.1f} LUFS", "gain to the platform target as the last step")
    if tp is not None and tp > -1.0:
        add("true peak", "medium", f"true peak {tp:.1f} dBTP", "gain down or safety limiter at -2 dBTP")
    if a.get("peak_level_db") is not None and a["peak_level_db"] > -0.1 and (a.get("peak_count") or 0) > 50:
        add("clipping", "high", f"{a['peak_count']:.0f} samples at full scale", "declip where possible; otherwise mask in the mix")
    if a.get("noise_floor_db") is not None and a["noise_floor_db"] > -50:
        add("audio noise floor", "medium" if a["noise_floor_db"] > -40 else "low", f"noise floor {a['noise_floor_db']:.0f} dB",
            "mild broadband noise reduction on dialogue passages; listen for artefacts")
    if a.get("lra_lu") is not None and a["lra_lu"] < 3:
        add("over-compressed sound", "low", f"LRA {a['lra_lu']:.1f} LU", "no further compression; let sound breathe")
    if a.get("absent"):
        add("no audio track", "medium", "the file has no audio stream", "sound design and music decisions needed")
    return out


def cmd_assess(a):
    need_ff()
    AF, RF = ff_lib()
    src = Path(a.source).expanduser().resolve()
    out = Path(a.out).expanduser().resolve()
    if a.video_id:
        C.valid_video_id(a.video_id)
    if not src.is_file():
        sys.exit(f"not a file: {src}")
    if writes_next_to_source(src, out):
        sys.exit(f"REFUSING to write analysis next to the source media ({out}); use <project>/.film-editor/remaster/<id>/")
    out.mkdir(parents=True, exist_ok=True)
    pr = AF.probe(src)
    if not pr:
        sys.exit(f"no video stream in {src}")
    dur, fps = pr["duration"], pr["fps"] or 30
    W, H = pr["display_size"]
    sample = 0.5 if a.quick else 2.0
    print(f"assessing {src.name}: {dur:.1f} s, {W}x{H}, {fps} fps ({'quick' if a.quick else 'full'} pass)")
    with tempfile.TemporaryDirectory() as tmp:
        cuts = RF.detect_cuts(src, 10.0, fps, tmp)
        metrics = AF.pass_metrics(src, tmp)                      # 4 fps: blur, luma, saturation
        qual = quality_pass(src, sample, tmp)
        motion = None if a.quick else AF.pass_motion(src, (W, H))
        black = RF.detect_black(src)
        edges = edge_columns(src, tmp, fps=0.5 if a.quick else 1.0)
        aud = None
        if has_audio(src):
            aud = AF.pass_audio(src)
            aud.update(audio_extra(src))
            try:
                import music_analysis as MA
                stl = MA.short_term_loudness(src)[0]
            except Exception:                                    # noqa: BLE001 - optional detail
                stl = []
        else:
            aud, stl = {"absent": True}, []
    shots = shot_table(cuts, dur)
    heat = load_heatmap(a)
    # per-shot measurements
    vfrac, sfrac = (H * 9 / 16) / W if W > H else 1.0, (H / W) if W > H else 1.0
    dh = {round(x["t"]): int(x["h"], 16) for x in (motion or {}).get("dhash_1fps", [])}
    for s in shots:
        a0, b0 = s["start"], s["end"]
        mid = (a0 + b0) / 2
        s["len"] = round(b0 - a0, 3)
        s["luma"] = r(med(within(metrics, a0, b0, "yavg")), 1)
        s["sat"] = r(med(within(metrics, a0, b0, "sat")), 1)
        s["blur"] = r(med(within(metrics, a0, b0, "blur")), 2)
        s["contrast"] = r((med(within(metrics, a0, b0, "yhigh")) or 0) - (med(within(metrics, a0, b0, "ylow")) or 0), 1)
        u, v = med(within(qual, a0, b0, "u")), med(within(qual, a0, b0, "v"))
        s["chroma"] = [r(u - 128 if u is not None else None, 1), r(v - 128 if v is not None else None, 1)]
        cols = [e for e in edges if a0 <= e[0] < b0] or [min(edges, key=lambda e: abs(e[0] - mid))] if edges else []
        if cols:
            colsum = [sum(c[1][i] for c in cols) for i in range(len(cols[0][1]))]
            x9, share9 = best_window(colsum, vfrac)
            x1, share1 = best_window(colsum, sfrac)
            s["vertical"] = {"x": r(x9, 3), "share": r(share9, 3), "verdict": "crop" if share9 >= 0.45 else "recompose"}
            s["square"] = {"x": r(x1, 3), "share": r(share1, 3)}
        if stl:
            vals = [l for t, l in stl if a0 <= t < b0 and l > -70]
            s["loudness"] = r(med(vals), 1)
        if heat:
            s["replay"] = r(max((h["value"] for h in heat if h["start"] < b0 and h["end"] > a0), default=0), 3)
        sh = [x for t, x in dh.items() if a0 <= t < b0]
        s["hash"] = sh[len(sh) // 2] if sh else None
    # film-level measurements
    ys = [x["yavg"] for x in metrics if x.get("yavg") is not None]
    us, vs = [x["u"] for x in qual if x.get("u") is not None], [x["v"] for x in qual if x.get("v") is not None]
    cu, cv = (med(us, 128) - 128, med(vs, 128) - 128)
    mag = math.hypot(cu, cv)
    direction = ("red/magenta" if cv > 0 else "green") if abs(cv) >= abs(cu) else ("blue" if cu > 0 else "yellow")
    bal = [(s["chroma"][1] or 0) - (s["chroma"][0] or 0) for s in shots if s.get("chroma") and s["len"] >= 1]
    inter = [x for x in qual if x.get("prog") is not None]
    inter_share = (sum(1 for x in inter if (x["tff"] or 0) + (x["bff"] or 0) > (x["prog"] or 0)) / len(inter)) if inter else 0
    m = {"luma_median": r(med(ys), 1), "luma_low_p10": r(pct([x["ylow"] for x in metrics if x.get("ylow") is not None], 0.1), 1),
         "luma_high_p90": r(pct([x["yhigh"] for x in metrics if x.get("yhigh") is not None], 0.9), 1),
         "saturation_median": r(med([x["sat"] for x in metrics]), 1), "blur_median": r(med([x["blur"] for x in metrics]), 2),
         "noise_median": r(med([x["noise"] for x in qual]), 3), "block_median": r(med([x["block"] for x in qual]), 2),
         "colour_cast": {"u": r(cu, 1), "v": r(cv, 1), "magnitude": r(mag, 1), "direction": direction},
         "shot_colour_spread": r(st.pstdev(bal), 2) if len(bal) > 2 else None, "interlaced_share": r(inter_share, 3),
         "shake_rms_pct": (motion or {}).get("shake_rms_pct"), "movement": (motion or {}).get("movement"),
         "audio": aud}
    lens = [s["len"] for s in shots]
    deciles = []
    for k in range(10):
        t0, t1 = dur * k / 10, dur * (k + 1) / 10
        n = sum(1 for c in cuts if t0 <= c["t"] < t1)
        lv = [l for t, l in stl if t0 <= t < t1 and l > -70]
        deciles.append({"from": r(t0, 1), "cuts_per_min": r(n / max(1e-9, (t1 - t0) / 60), 1), "loudness": r(med(lv), 1)})
    pacing = {"shots": len(shots), "mean": r(st.fmean(lens)), "median": r(med(lens)), "p10": r(pct(lens, 0.1)),
              "p90": r(pct(lens, 0.9)), "deciles": deciles,
              "first_cut_s": shots[1]["start"] if len(shots) > 1 else None,
              "black": black, "opens_black": bool(black and black[0]["start"] < 0.3),
              "ends_black": bool(black and black[-1]["end"] > dur - 0.5)}
    # moments
    def vis(s):
        return ((s["contrast"] or 0) / 200 + (1 - min(1, (s["blur"] or 8) / 16)) + min(1, (s["sat"] or 0) / 90) * 0.5
                + (s.get("replay") or 0) * 1.5 + (0.3 if (s.get("loudness") or -40) > ((m["audio"] or {}).get("integrated_lufs") or -23) else 0))
    usable = [s for s in shots if s["len"] >= 0.8]
    strong = sorted(usable, key=lambda s: -vis(s))[:8]
    repetitive = []
    for i in range(1, len(shots)):
        p, q = shots[i - 1], shots[i]
        if p.get("hash") is not None and q.get("hash") is not None and bin(p["hash"] ^ q["hash"]).count("1") <= 6:
            repetitive.append({"shots": [p["i"], q["i"]], "at": q["start"], "why": "adjacent shots look alike (dHash)"})
    medlen = med(lens, 3)
    holds = [{"shot": s["i"], "at": s["start"], "len": s["len"], "why": f"{s['len'] / medlen:.1f}x the median shot"}
             for s in shots if s["len"] > 3 * medlen and s["len"] > 6]
    vshare = [s["vertical"]["share"] for s in shots if s.get("vertical")]
    vertical_ready = r(sum(1 for x in vshare if x >= 0.45) / len(vshare), 3) if vshare else None
    frames = save_frames(src, strong, shots, out, a.frames)
    ocr = run_ocr(frames) if a.ocr else None
    peak_decile = max(range(10), key=lambda k: (deciles[k]["cuts_per_min"] or 0) + ((deciles[k]["loudness"] or -40) + 40) / 10)
    issues = issues_from(m, (W, H))
    feasibility = restoration_feasibility(issues, pr)
    rec = recommend_mode(issues, pacing, dur)
    for s in shots:
        s.pop("hash", None)
    doc = {"kind": "film-editor/remaster-assessment", "schema": 1, "created": C.now(), "source": str(src),
           "level": "preview" if a.quick or H <= 480 and "proxy" in str(src) else "deep",
           "video_id": a.video_id, "probe": {k: pr[k] for k in ("duration", "codec", "pix_fmt", "display_size", "fps",
                                                             "variable_frame_rate_suspected", "color", "hdr_suspected", "bit_rate", "audio")},
           "measurements": m, "pacing": pacing, "shots": shots, "issues": issues,
           "moments": {"strong": [{"shot": s["i"], "start": s["start"], "end": s["end"], "replay": s.get("replay")} for s in strong],
                       "repetitive": repetitive, "long_holds": holds,
                       "energy_peak": {"decile": peak_decile, "from": deciles[peak_decile]["from"]}},
           "reframing": {"vertical_ready": vertical_ready, "method": "edge-energy window per shot (subject-agnostic); "
                         "use frame_track.py on macOS for subject-aware tracking"},
           "on_screen_text": ocr, "frames": frames, "feasibility": feasibility, "recommendation": rec,
           "not_measured": ["story, emotional value and meaning (needs the director, and frames only with consent)",
                            "whether titles and graphics are good (OCR only finds text)", "how it sounds (no agent can hear)"]}
    C.write_json(out / "assessment.json", doc)
    C.write_text(out / "assessment.md", assessment_md(doc))
    if a.archive and a.video_id:
        attach(a.archive, a.video_id, doc, out / "assessment.json")
    print(f"{len(shots)} shots (median {pacing['median']} s), {len(issues)} issue(s): "
          f"{', '.join(i['kind'] for i in issues) or 'none'}; recommended: {rec['mode']} -> {out / 'assessment.md'}")
    return 0


def writes_next_to_source(src, out):
    """True when OUT is inside a source folder (NN - Source/Footage/…) or beside the media itself. A
    `.film-editor` folder under the media's parent (a project root holding an in-place master) is allowed."""
    for i, part in enumerate(src.parts[:-1]):
        if C.SOURCE_DIR_RE.match(part) and C.inside(out, Path(*src.parts[:i + 1])):
            return True
    if C.inside(out, src.parent):
        rel = Path(os.path.relpath(out, src.parent)).parts
        return ".film-editor" not in rel
    return False


def load_heatmap(a):
    if getattr(a, "heatmap", None):
        return C.read_json(a.heatmap, [])
    if a.archive and a.video_id:
        try:
            folder = C.find_archive(a.archive)
            det = C.read_json(C.details_path(folder, a.video_id), {}) or {}
            return [h for h in det.get("heatmap") or [] if h.get("start") is not None]
        except SystemExit:
            return []
    return []


def attach(archive, vid, doc, path):
    folder = C.find_archive(archive)
    with C.locked(folder):
        man = C.load_archive(folder)
        if vid in man["videos"]:
            man["videos"][vid]["analysis"] = {"level": doc["level"], "file": str(path), "issues": [
                {"kind": i["kind"], "severity": i["severity"]} for i in doc["issues"]], "shots": doc["pacing"]["shots"],
                "vertical_ready": doc["reframing"]["vertical_ready"], "assessed": doc["created"]}
            C.save_archive(folder, man)


def save_frames(src, strong, shots, out, n):
    fdir = out / "frames"
    fdir.mkdir(exist_ok=True)
    picks = list(strong)
    if len(picks) < n:
        step = max(1, len(shots) // max(1, n - len(picks)))
        picks += [s for s in shots[::step] if s not in picks][:n - len(picks)]
    saved = []
    for s in sorted(picks[:n], key=lambda s: s["start"]):
        t = (s["start"] + s["end"]) / 2
        f = fdir / f"shot{s['i']:04d}_{t:08.2f}.jpg"
        if not f.exists():
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{t:.3f}", "-i", str(src), "-frames:v", "1",
                            "-vf", "scale=480:-2", "-q:v", "4", str(f)], capture_output=True)
        if f.exists():
            saved.append({"shot": s["i"], "t": r(t, 2), "path": str(f), "strong": s in strong})
    return saved


def run_ocr(frames):
    if sys.platform != "darwin" or not shutil.which("swift") or not frames:
        return {"skipped": "on-screen text needs macOS with Swift (ocr_frames.swift)"}
    p = subprocess.run(["swift", str(HERE / "ocr_frames.swift"), *[f["path"] for f in frames]], capture_output=True, text=True)
    try:
        return json.loads(p.stdout)
    except json.JSONDecodeError:
        return {"skipped": "OCR failed: " + p.stderr[-200:]}


def restoration_feasibility(issues, pr):
    hi = [i for i in issues if i["severity"] == "high"]
    limits = []
    if pr["display_size"][1] < 720:
        limits.append("detail lost to low resolution cannot be recovered; upscaling only interpolates")
    if any(i["kind"] == "compression artefacts" for i in issues):
        limits.append("heavy compression: deblocking softens; the original master would be far better")
    if any(i["kind"] == "clipping" for i in issues):
        limits.append("clipped audio can be softened, not restored")
    if pr.get("hdr_suspected"):
        limits.append("HDR source: tone-map deliberately for Rec.709 delivery")
    level = "good" if not hi and len(issues) <= 3 else "fair" if len(hi) <= 1 else "limited"
    return {"level": level, "limits": limits}


def recommend_mode(issues, pacing, dur):
    tech = sum({"high": 2, "medium": 1, "low": 0.5}[i["severity"]] for i in issues)
    slow = pacing["median"] and pacing["median"] > 6 and dur > 120
    long_ = dur > 600
    if tech >= 3 and not slow:
        mode, why = "faithful", "the main gains are technical; the structure shows no measured pacing problem"
    elif slow or long_:
        mode, why = "creative", "long holds or length suggest tightening the edit while keeping the story"
    else:
        mode, why = "faithful", "few measured problems: restore gently first, then decide on creative work"
    return {"mode": mode, "why": why, "status": "proposal: the director chooses",
            "director_cut_note": "a director's cut is worth proposing only when the director wants a new interpretation"}


def assessment_md(d):
    m, p = d["measurements"], d["pacing"]
    a = m.get("audio") or {}
    pr = d["probe"]
    L = [f"# Remaster assessment: {Path(d['source']).name}", "",
         f"Evidence level: **{d['level']}** (measured from the media file). Story and feeling are not measured; see the last section.", "",
         "## Source quality", "",
         f"- {pr['display_size'][0]}x{pr['display_size'][1]} {pr['codec']} {pr['fps']} fps, {pr['duration']:.1f} s, "
         f"{(pr['bit_rate'] or 0) / 1e6:.1f} Mb/s, colour {pr['color'].get('color_primaries') or 'untagged'}"
         f"{', HDR suspected' if pr['hdr_suspected'] else ''}{', VFR suspected' if pr['variable_frame_rate_suspected'] else ''}",
         f"- Luma median {m['luma_median']}, 10–90 % {m['luma_low_p10']}–{m['luma_high_p90']}; saturation {m['saturation_median']}; "
         f"blur {m['blur_median']}; noise {m['noise_median']}; blocking {m['block_median']}; colour offset "
         f"{m['colour_cast']['magnitude']} toward {m['colour_cast']['direction']}",
         f"- Sound: {'no audio' if a.get('absent') else f'''{a.get('integrated_lufs')} LUFS, LRA {a.get('lra_lu')} LU, true peak {a.get('true_peak_dbfs')} dBTP, noise floor {a.get('noise_floor_db')} dB, voice band {a.get('voice_band_lufs')} LUFS'''}",
         "", "## Technical problems", ""]
    L += [f"- **{i['kind']}** ({i['severity']}): {i['evidence']}. Fix: {i['fix']}." for i in d["issues"]] or ["- None measured."]
    L += ["", "## Editing rhythm and structure", "",
          f"- {p['shots']} shots; length median {p['median']} s (10–90 % {p['p10']}–{p['p90']} s); first cut at {p['first_cut_s']} s"
          f"{'; opens on black' if p['opens_black'] else ''}{'; ends on black' if p['ends_black'] else ''}.",
          "- Cuts per minute by tenth of the film: " + ", ".join(str(x["cuts_per_min"]) for x in p["deciles"]),
          f"- Energy peak (cuts and loudness) in tenth {d['moments']['energy_peak']['decile'] + 1} (from {d['moments']['energy_peak']['from']} s).",
          "", "## Creative opportunities", ""]
    L += [f"- Strong visual moment: shot {s['shot']} at {s['start']:.1f}–{s['end']:.1f} s" + (f" (replay {s['replay']})" if s.get("replay") else "")
          for s in d["moments"]["strong"]]
    L += [f"- Possibly repetitive: shots {x['shots']} at {x['at']:.1f} s ({x['why']})" for x in d["moments"]["repetitive"][:8]]
    L += [f"- Long hold: shot {x['shot']} at {x['at']:.1f} s, {x['len']:.1f} s ({x['why']})" for x in d["moments"]["long_holds"][:8]]
    vr = d["reframing"]["vertical_ready"]
    L += [f"- Vertical reframing: {'n/a' if vr is None else f'{100 * vr:.0f} % of shots keep most detail in a 9:16 window'}; "
          "the rest need recomposition (fit on a ground, split, or a different shot), never a blind centre crop."]
    f = d["feasibility"]
    L += ["", "## Restoration feasibility", "", f"- {f['level']}"] + [f"- Limit: {x}" for x in f["limits"]]
    rc = d["recommendation"]
    L += ["", "## Recommended approach", "", f"- **{rc['mode']}**: {rc['why']} ({rc['status']}).", f"- {rc['director_cut_note']}.",
          "", "## Risks and limitations", "",
          "- Thresholds are indicators calibrated on synthetic degradations; content (grain, fast action, flat graphics) moves them.",
          "- Cut detection misses dissolves; repetitive-shot detection uses tiny-frame hashes.",
          "- Reframing uses edge energy, not people: confirm subjects with frame_track.py (macOS) or by eye.",
          "", "## Not measured (needs the director or a permitted viewing)", ""] + [f"- {x}" for x in d["not_measured"]]
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------- plans

def corrections(asm, mode, upscale=False, target_height=None, deliverable="yt"):
    """Conservative corrective operations derived from measurements. Strength is lower in faithful mode."""
    m = asm["measurements"]
    k = 0.6 if mode == "faithful" else 0.8
    ops = []
    kinds = {i["kind"]: i for i in asm["issues"]}
    if "interlacing" in kinds:
        ops.append({"op": "deinterlace", "params": {"mode": "bwdif"}, "reason": kinds["interlacing"]["evidence"]})
    if "compression artefacts" in kinds:
        ops.append({"op": "deblock", "params": {"strength": "weak" if mode == "faithful" else "strong"},
                    "reason": kinds["compression artefacts"]["evidence"]})
    if "noise" in kinds:
        s = min(4.0, 1.5 + 3 * (m["noise_median"] or 0)) * k
        ops.append({"op": "denoise", "params": {"luma_spatial": r(s, 2), "luma_temporal": r(s * 1.5, 2)},
                    "reason": kinds["noise"]["evidence"]})
    y = m["luma_median"] or 110
    exp = 0.0
    if "underexposure" in kinds:
        exp = min(0.12, (100 - y) / 400) * k
    elif "overexposure" in kinds:
        exp = -min(0.1, (y - 160) / 500) * k
    con = 0.0
    if "low contrast" in kinds or "lifted blacks" in kinds:
        spread = (m["luma_high_p90"] or 200) - (m["luma_low_p10"] or 30)
        con = min(0.25, (170 - spread) / 300) * k if spread < 170 else 0.05
    if exp or con:
        ops.append({"op": "exposure", "params": {"brightness": r(exp, 3), "contrast": r(1 + con, 3)},
                    "reason": "; ".join(kinds[x]["evidence"] for x in ("underexposure", "overexposure", "low contrast", "lifted blacks") if x in kinds)})
    if "white balance" in kinds:
        c = m["colour_cast"]
        ops.append({"op": "white_balance", "params": {"u_offset": r(-c["u"] * k, 2), "v_offset": r(-c["v"] * k, 2)},
                    "reason": kinds["white balance"]["evidence"]})
    if "low saturation" in kinds:
        ops.append({"op": "saturation", "params": {"factor": r(1 + 0.15 * k, 3)}, "reason": kinds["low saturation"]["evidence"]})
    if "oversaturation" in kinds:
        ops.append({"op": "saturation", "params": {"factor": r(1 - 0.12 * k, 3)}, "reason": kinds["oversaturation"]["evidence"]})
    if "camera shake" in kinds:
        ops.append({"op": "stabilise", "params": {"scope": "selected shots", "max_crop_pct": 5},
                    "reason": kinds["camera shake"]["evidence"]})
    if "softness" in kinds and mode != "faithful" or ("softness" in kinds and (m["blur_median"] or 0) > 10):
        ops.append({"op": "sharpen", "params": {"amount": r(0.25 * k, 2)}, "reason": kinds["softness"]["evidence"]})
    H = asm["probe"]["display_size"][1]
    if upscale and target_height and target_height > H:
        ops.append({"op": "upscale", "params": {"height": target_height, "filter": "lanczos"},
                    "reason": f"requested; evaluate on a test passage against the {H}p source"})
    a = m.get("audio") or {}
    if not a.get("absent"):
        if a.get("noise_floor_db") is not None and a["noise_floor_db"] > -50:
            ops.append({"op": "audio_denoise", "params": {"reduction_db": 6 if mode == "faithful" else 10,
                                                          "floor_db": r(a["noise_floor_db"], 1)}, "reason": f"noise floor {a['noise_floor_db']:.0f} dB"})
        ops.append({"op": "audio_highpass", "params": {"hz": 60}, "reason": "remove rumble below speech and music fundamentals"})
        target = LOUD_TARGET.get(deliverable, -16.5)
        if a.get("integrated_lufs") is not None:
            ops.append({"op": "loudness", "params": {"target_lufs": target, "gain_db": r(target - a["integrated_lufs"], 2),
                                                     "peak_ceiling_db": -2.0},
                        "reason": f"measured {a['integrated_lufs']} LUFS; gain applied last, safety (sample-peak) limiter "
                                  "only; check true peak with audio_qa.py"})
    return ops


def segments_original(asm):
    return [{"src_in": s["start"], "src_out": s["end"], "shot": s["i"]} for s in asm["shots"]]


def drop_black(asm, segs, min_keep=0.4):
    """Split segments around interior black (dips and gaps inside the film) and drop the black: a proposal for
    creative and director's-cut plans only. Black at the very start and end of the film is left alone."""
    dur = asm["probe"]["duration"]
    black = [b for b in asm["pacing"].get("black") or [] if b["start"] > 0.5 and b["end"] < dur - 0.5]
    out = []
    for sg in segs:
        parts = [(sg["src_in"], sg["src_out"])]
        for b in black:
            nxt = []
            for a0, a1 in parts:
                if b["end"] <= a0 or b["start"] >= a1:
                    nxt.append((a0, a1))
                    continue
                nxt += [x for x in ((a0, b["start"]), (b["end"], a1)) if x[1] - x[0] >= min_keep]
            parts = nxt
        for a0, a1 in parts:
            piece = dict(sg, src_in=r(a0, 3), src_out=r(a1, 3))
            if (a0, a1) != (sg["src_in"], sg["src_out"]):
                piece["note"] = (sg.get("note", "") + "; interior black removed (proposal)").lstrip("; ")
            out.append(piece)
    return out


def creative_segments(asm, deliverable):
    """Original order kept. Proposes removal of the second of each look-alike pair and trims long holds to 2/3."""
    rep = {x["shots"][1] for x in asm["moments"]["repetitive"]}
    holds = {x["shot"] for x in asm["moments"]["long_holds"]}
    segs = []
    for s in asm["shots"]:
        if s["i"] in rep:
            continue
        seg = {"src_in": s["start"], "src_out": s["end"], "shot": s["i"]}
        if s["i"] in holds:
            keep = s["len"] * 2 / 3
            seg["src_out"] = r(s["start"] + keep, 3)
            seg["note"] = "long hold trimmed to two thirds (proposal)"
        segs.append(seg)
    return drop_black(asm, segs)


def vertical_x(asm, shot):
    s = asm["shots"][shot]
    v = s.get("vertical") or {}
    return v.get("x", 0.5), v.get("verdict", "crop")


def directors_cut_treatments(asm):
    """Three structurally different starting points, built from measured material, for the director to choose from."""
    shots = asm["shots"]
    strong = [x["shot"] for x in asm["moments"]["strong"]]
    peak = max(asm["moments"]["strong"], key=lambda x: x.get("replay") or 0, default=None)
    cold = ([peak["shot"]] if peak else strong[:1])
    order_a = cold + [s["i"] for s in shots if s["i"] not in cold]
    by_loud = sorted(shots, key=lambda s: s.get("loudness") or -60)
    third = max(1, len(by_loud) // 3)
    movements = [sorted(x["i"] for x in by_loud[:third]), sorted(x["i"] for x in by_loud[third:2 * third]),
                 sorted(x["i"] for x in by_loud[2 * third:])]
    order_b = [i for mv in movements for i in mv]
    order_c = sorted(strong, key=lambda i: shots[i]["start"])[:8]
    def segs(order, cap=None):
        out = []
        for i in order:
            s = shots[i]
            out.append({"src_in": s["start"], "src_out": r(min(s["end"], s["start"] + cap), 3) if cap else s["end"], "shot": i})
        return drop_black(asm, out)
    return [
        {"name": "A — cold open", "idea": "open on the strongest (most replayed) moment, then return to the beginning; "
                                         "the opening makes a promise the film keeps", "segments": segs(order_a)},
        {"name": "B — three movements", "idea": "regroup the film by energy into quiet, rising and full movements; "
                                               "a structure for a new musical approach", "segments": segs(order_b)},
        {"name": "C — short-form reinterpretation", "idea": "the strongest moments in story order, each held about "
                                                           "three seconds: a 30–60 s piece that can loop", "segments": segs(order_c, 3.2)},
    ]


def cmd_plan(a):
    asm = C.read_json(a.assessment)
    if not asm or asm.get("kind") != "film-editor/remaster-assessment":
        sys.exit(f"not an assessment: {a.assessment}")
    lineage = None
    if a.from_:
        base = C.read_json(a.from_)
        lineage = {"from": str(Path(a.from_).resolve()), "from_mode": base.get("mode")}
        if base.get("mode") != a.mode:
            print(f"NOTE  new lineage: {base.get('mode')} -> {a.mode}. The {base.get('mode')} plan is unchanged.")
    vid = asm.get("video_id") or C.slug(Path(asm["source"]).stem, 30)
    size = DELIVERABLES[a.deliverable]
    plan = {"kind": "film-editor/remaster-plan", "schema": 1, "mode": a.mode, "deliverable": a.deliverable,
            "size": list(size), "created": C.now(), "source": asm["source"], "assessment": str(Path(a.assessment).resolve()),
            "video_id": asm.get("video_id"), "fps": asm["probe"]["fps"], "lineage": lineage,
            "corrections": corrections(asm, a.mode, a.upscale, a.target_height, a.deliverable),
            "status": "planned: corrections derived from measurements; review on a preview before applying"}
    if a.mode == "faithful":
        if a.deliverable not in ("yt",):
            sys.exit("a faithful restoration keeps the original frame; make vertical/square editions from a creative plan")
        plan["segments"] = segments_original(asm)
        plan["structure"] = "original, untouched"
    elif a.mode == "creative":
        segs = creative_segments(asm, a.deliverable)
        if size[0] < size[1] or size[0] == size[1]:
            for sg in segs:
                x, verdict = vertical_x(asm, sg["shot"])
                if size[0] == size[1]:
                    x = (asm["shots"][sg["shot"]].get("square") or {}).get("x", 0.5)
                sg["frame"] = "fill" if verdict == "crop" or size[0] == size[1] else "fit"
                sg["x"] = x
                if verdict != "crop" and size[0] != size[1]:
                    sg["note"] = (sg.get("note", "") + "; recompose: detail spread too wide for 9:16 (fit on a ground)").lstrip("; ")
        plan["segments"] = segs
        plan["structure"] = "original order; proposed trims and removals need the director's approval"
        plan["proposals"] = {"opening": "consider a sound-led opening or the first strong moment "
                                        f"(shots {[x['shot'] for x in asm['moments']['strong'][:3]]}) before the title",
                             "ending": "end on an earned image; hold the last shot and let sound finish",
                             "titles": "chapter cards from the published chapters, rendered with motion_render.swift",
                             "music": "authorised music only; record licences in editing/decisions.md"}
    else:
        tr = directors_cut_treatments(asm)
        plan["treatments"] = tr
        plan["selected"] = a.treatment
        plan["segments"] = tr[a.treatment]["segments"]
        plan["structure"] = "restructured: an experiment for review, never a replacement of the original"
        if size[0] <= size[1]:
            for sg in plan["segments"]:
                x, verdict = vertical_x(asm, sg["shot"])
                sg["frame"], sg["x"] = ("fill" if verdict == "crop" else "fit"), x
    probs = validate(plan)
    if probs:
        sys.exit("plan violates its mode:\n  " + "\n  ".join(probs))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    path = C.next_version(out, f"{vid}_{a.mode}_{a.deliverable}", ".plan.json")
    C.write_json(path, plan)
    dur = sum(s["src_out"] - s["src_in"] for s in plan["segments"])
    print(f"{a.mode} plan ({a.deliverable}): {len(plan['corrections'])} correction(s), {len(plan['segments'])} segments, "
          f"{dur:.1f} s -> {path}")
    return 0


PARAM_RANGES = {
    "brightness": (-0.5, 0.5), "contrast": (0.5, 2.0), "factor": (0.5, 2.0), "amount": (0.0, 1.0),
    "luma_spatial": (0.0, 10.0), "luma_temporal": (0.0, 15.0), "height": (144, 4320), "u_offset": (-64, 64),
    "v_offset": (-64, 64), "hz": (10, 200), "reduction_db": (0, 40), "floor_db": (-120, 0), "gain_db": (-40, 40),
    "target_lufs": (-30, -5), "peak_ceiling_db": (-10, 0), "max_crop_pct": (0, 20)}
PARAM_WORDS = {"mode": {"bwdif"}, "strength": {"weak", "strong"}, "scope": {"selected shots"}, "filter": {"lanczos"}}
KNOWN_OPS = {"deinterlace", "deblock", "denoise", "exposure", "white_balance", "saturation", "stabilise", "sharpen",
             "upscale", "audio_denoise", "audio_highpass", "loudness"}
MODE_KEYS = {"faithful": {"treatments", "selected", "proposals"}, "creative": {"treatments", "selected"},
             "directors-cut": set()}


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def validate(plan):
    """Mode rules plus input safety: everything that later reaches ffmpeg or a file name is checked here."""
    probs = []
    if not isinstance(plan, dict):
        return ["not a plan"]
    mode = plan.get("mode")
    if mode not in MODES:
        return [f"unknown mode {mode!r}"]
    if plan.get("kind") != "film-editor/remaster-plan":
        probs.append("not a SPLICE87 remaster plan")
    src = plan.get("source")
    if not isinstance(src, str) or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", src) or not Path(src).is_file():
        probs.append("source must be an existing local file (no URLs or protocols)")
    if plan.get("video_id") is not None and not C.VIDEO_ID_RE.match(str(plan["video_id"])):
        probs.append("video_id is not a YouTube video ID")
    size = plan.get("size")
    if not (isinstance(size, list) and len(size) == 2 and all(isinstance(x, int) and 144 <= x <= 8192 for x in size)):
        probs.append("size must be two integers between 144 and 8192")
    if plan.get("fps") is not None and not (_num(plan["fps"]) and 1 <= plan["fps"] <= 240):
        probs.append("fps out of range")
    if plan.get("deliverable") not in DELIVERABLES:
        probs.append("unknown deliverable")
    for k in sorted(MODE_KEYS[mode] & set(plan)):
        probs.append(f"a {mode} plan cannot carry '{k}'")
    for c in plan.get("corrections") or []:
        if c.get("op") not in KNOWN_OPS and c.get("op") not in STRUCTURAL:
            probs.append(f"unknown correction {c.get('op')!r}")
        for k, v in (c.get("params") or {}).items():
            if k in PARAM_RANGES:
                lo, hi = PARAM_RANGES[k]
                if not (_num(v) and lo <= v <= hi):
                    probs.append(f"{c.get('op')}.{k} must be a number in [{lo}, {hi}]")
            elif k in PARAM_WORDS:
                if v not in PARAM_WORDS[k]:
                    probs.append(f"{c.get('op')}.{k} must be one of {sorted(PARAM_WORDS[k])}")
            else:
                probs.append(f"{c.get('op')}: unexpected parameter {k!r}")
    segs = plan.get("segments") or []
    if not segs:
        probs.append("a plan needs at least one segment")
    for i, s in enumerate(segs):
        if not (_num(s.get("src_in")) and _num(s.get("src_out")) and s["src_in"] >= 0):
            return probs + [f"segment {i}: in/out must be non-negative numbers"]
        if s["src_out"] <= s["src_in"]:
            probs.append(f"segment {i}: out-point not after in-point")
        if s.get("frame") not in (None, "fill", "fit"):
            probs.append(f"segment {i}: frame must be fill or fit")
        if s.get("x") is not None and not (_num(s["x"]) and 0 <= s["x"] <= 1):
            probs.append(f"segment {i}: x must be in [0, 1]")
    if mode == "faithful":
        bad = [c["op"] for c in plan.get("corrections", []) if c["op"] in STRUCTURAL]
        if bad:
            probs.append(f"faithful restoration cannot contain structural operations: {bad}")
        if plan.get("treatments") or plan.get("proposals"):
            probs.append("faithful restoration cannot carry creative treatments or proposals")
        try:
            asm = C.read_json(plan.get("assessment") or "", None)
        except (OSError, ValueError):
            asm = None
        if not asm or "shots" not in asm:
            probs.append("faithful restoration: its assessment cannot be read, so shot integrity cannot be checked")
        elif segs != segments_original(asm):
            probs.append("faithful restoration must keep every original shot, in order and untrimmed")
        if any(s.get("frame") not in (None, "fill") or s.get("x") not in (None, 0.5) for s in segs):
            probs.append("faithful restoration cannot reframe")
        if plan.get("size") and plan["size"][0] < plan["size"][1]:
            probs.append("faithful restoration keeps the original aspect ratio")
    if mode == "creative":
        ins = [s["src_in"] for s in segs]
        if ins != sorted(ins):
            probs.append("a creative remaster keeps the story order (reordering is a director's cut)")
    return probs


def cmd_validate(a):
    plan = C.read_json(a.plan)
    probs = validate(plan)
    for p in probs:
        print("FAIL ", p)
    print(f"{plan.get('mode')}: {'ok' if not probs else str(len(probs)) + ' violation(s)'}")
    return 1 if probs else 0


# ---------------------------------------------------------------- FFmpeg preview (fallback)

def video_filters(ops, src_size, fps):
    vf = []
    for o in ops:
        p = o["params"]
        if o["op"] == "deinterlace":
            vf.append("bwdif=mode=send_frame")
        elif o["op"] == "deblock":
            vf.append(f"deblock=filter={'weak' if p['strength'] == 'weak' else 'strong'}:block=8")
        elif o["op"] == "denoise":
            vf.append(f"hqdn3d={p['luma_spatial']}:{p['luma_spatial'] * 0.75:.2f}:{p['luma_temporal']}:{p['luma_temporal'] * 0.75:.2f}")
        elif o["op"] == "stabilise":
            vf.append("deshake=rx=32:ry=32")
        elif o["op"] == "exposure":
            vf.append(f"eq=brightness={p['brightness']}:contrast={p['contrast']}")
        elif o["op"] == "white_balance":
            # chroma offsets in 8-bit units -> colorbalance midtones (approximate, preview only)
            rm = max(-0.3, min(0.3, p["v_offset"] / 128))
            bm = max(-0.3, min(0.3, p["u_offset"] / 128))
            vf.append(f"colorbalance=rm={rm:.3f}:bm={bm:.3f}:gm={-(rm + bm) / 2:.3f}")
        elif o["op"] == "saturation":
            vf.append(f"eq=saturation={p['factor']}")
        elif o["op"] == "sharpen":
            vf.append(f"cas=strength={p['amount']}")
        elif o["op"] == "upscale":
            vf.append(f"scale=-2:{p['height']}:flags=lanczos")
    return vf


def audio_filters(ops):
    af, gain, tp = [], 0.0, None
    for o in ops:
        p = o["params"]
        if o["op"] == "audio_highpass":
            af.append(f"highpass=f={p['hz']}")
        elif o["op"] == "audio_denoise":
            af.append(f"afftdn=nr={p['reduction_db']}:nf={max(-80, min(-20, p['floor_db']))}")
        elif o["op"] == "loudness":
            gain, tp = p["gain_db"], p["peak_ceiling_db"]
    if gain:
        af.append(f"volume={gain}dB")
    if tp is not None:
        # alimiter works on sample peaks: keep 1 dB below the ceiling for inter-sample (true) peaks
        af.append(f"alimiter=limit={10 ** ((tp - 1.0) / 20):.4f}:level=disabled")
    return af


def cmd_preview(a):
    need_ff()
    plan = C.read_json(a.plan)
    probs = validate(plan)
    if probs:
        sys.exit("refusing to preview a plan that violates its mode:\n  " + "\n  ".join(probs))
    src = plan["source"]
    W, H = plan["size"]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    vid = plan.get("video_id") or C.slug(Path(src).stem, 30)
    target_h = min(a.height, H) if W >= H else min(a.height, W) * H // W
    target_w = int(round(target_h * W / H / 2)) * 2
    target_h = int(round(target_h / 2)) * 2
    vf_fix = video_filters(plan["corrections"], None, plan.get("fps"))
    af_fix = audio_filters(plan["corrections"])
    segs = plan["segments"]
    if a.start is not None or a.duration is not None:            # a short reviewable experiment
        t0 = a.start or 0.0
        t1 = t0 + (a.duration or 20.0)
        rec, cut = 0.0, []
        for s in segs:
            L = s["src_out"] - s["src_in"]
            lo, hi = max(rec, t0), min(rec + L, t1)
            if hi > lo:
                cut.append({**s, "src_in": s["src_in"] + lo - rec, "src_out": s["src_in"] + hi - rec})
            rec += L
        segs = cut
    if not segs:
        sys.exit("no material in the requested range")
    with_audio = has_audio(src)
    sw, sh = (C.read_json(plan["assessment"]) or {}).get("probe", {}).get("display_size", [W, H])
    src_aspect = sw / sh
    fc, labels = [], []
    compare = a.compare == "split" and plan["mode"] == "faithful"
    # Seek instead of decoding the whole source: one fast-seeking input per segment for short lists, otherwise
    # one input limited to the span the segments cover.
    per_seg = len(segs) <= 40
    inputs = []
    if per_seg:
        for s in segs:
            inputs += ["-ss", f"{s['src_in']:.3f}", "-t", f"{s['src_out'] - s['src_in']:.3f}", "-i", src]
    else:
        lo, hi = min(s["src_in"] for s in segs), max(s["src_out"] for s in segs)
        inputs += ["-ss", f"{lo:.3f}", "-t", f"{hi - lo:.3f}", "-i", src]
    def vin(i, s):
        if per_seg:
            return f"[{i}:v]", f"[{i}:a]", ""
        off = lo
        return ("[0:v]", "[0:a]", f"trim=start={s['src_in'] - off:.3f}:end={s['src_out'] - off:.3f},")
    def ain(i, s):
        v, aud, trim = vin(i, s)
        return aud, trim.replace("trim=", "atrim=")
    for i, s in enumerate(segs):
        v, _, trim = vin(i, s)
        head = f"{v}{trim}setpts=PTS-STARTPTS"
        if compare:
            fc.append(f"{head},split[r{i}][o{i}]")
            fc.append(f"[o{i}]scale={target_w}:{target_h},setsar=1,format=yuv420p[os{i}]")
            head = f"[r{i}]null"
        # work at preview size (never upscaled here): corrections such as deshake cost far less on small frames
        chain = [head, f"scale=-2:'min(ih,{max(target_h, target_w)})':flags=bicubic"] + vf_fix
        x = s.get("x", 0.5)
        frame = s.get("frame") or ("fit" if abs(W / H - src_aspect) > 0.02 else "fill")
        if plan.get("mode") != "faithful" and abs(W / H - src_aspect) > 0.02:
            if frame == "fit":
                chain += [f"split[f{i}a][f{i}b];[f{i}a]scale={target_w}:{target_h}:force_original_aspect_ratio=increase,"
                          f"crop={target_w}:{target_h},gblur=sigma=30,eq=brightness=-0.15[bg{i}];"
                          f"[f{i}b]scale={target_w}:{target_h}:force_original_aspect_ratio=decrease[fg{i}];"
                          f"[bg{i}][fg{i}]overlay=(W-w)/2:(H-h)/2"]
            else:
                chain += [f"scale={target_w}:{target_h}:force_original_aspect_ratio=increase",
                          f"crop={target_w}:{target_h}:'max(0,min(iw-{target_w},{x:.4f}*iw-{target_w}/2))':'(ih-{target_h})/2'"]
        else:
            chain.append(f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
                         f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2")
        chain += ["setsar=1", "format=yuv420p"]
        fc.append(f"{','.join(chain)}[v{i}]")
        labels.append(f"[v{i}]")
        if with_audio:
            aud, atrim = ain(i, s)
            fc.append(f"{aud}{atrim}asetpts=PTS-STARTPTS,aformat=sample_rates=48000:channel_layouts=stereo[a{i}]")
            labels.append(f"[a{i}]")
    fc.append(f"{''.join(labels)}concat=n={len(segs)}:v=1:a={1 if with_audio else 0}[vc]" + ("[ac]" if with_audio else ""))
    vlast = "[vc]"
    if compare:
        fc.append("[vc]null[vcc]")
        # left half original, right half remastered, same frames: a before/after for review
        fc += [f"{''.join(f'[os{i}]' for i in range(len(segs)))}concat=n={len(segs)}:v=1:a=0[oc]",
               "[oc]crop=iw/2:ih:0:0[ol]", "[vcc]crop=iw/2:ih:iw/2:0[vr]",
               "[ol][vr]hstack=inputs=2,drawbox=x=iw/2-1:y=0:w=2:h=ih:color=white@0.8:t=fill[vs]"]
        vlast = "[vs]"
    fc.append(f"{vlast}setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv[vt]")
    vlast = "[vt]"
    alast = None
    if with_audio:
        fc.append(f"[ac]{','.join(af_fix) if af_fix else 'anull'}[af]")
        alast = "[af]"
    tag = f"{vid}_{plan['mode']}_{plan['deliverable']}_preview" + ("_compare" if compare else "")
    dest = C.next_version(out, tag, ".mp4")
    script = out / f".{dest.stem}.filter.txt"
    script.write_text(";\n".join(fc))
    cmd = ["ffmpeg", "-nostdin", "-v", "error", *inputs, "-filter_complex_script", str(script), "-map", vlast]
    if alast:
        cmd += ["-map", alast, "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    cmd += ["-c:v", "libx264", "-preset", a.preset, "-crf", "18", "-pix_fmt", "yuv420p", "-r", str(a.fps or plan.get("fps") or 30),
            "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-movflags", "+faststart", str(dest)]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        dest.unlink(missing_ok=True)
        script.unlink(missing_ok=True)
        sys.exit(f"ffmpeg preview failed: {p.stderr[-600:]}")
    label = {"kind": "ffmpeg-preview", "premiere_sequence": False, "mode": plan["mode"], "deliverable": plan["deliverable"],
             "plan": str(Path(a.plan).resolve()), "file": dest.name, "segments": len(segs), "created": C.now(),
             "note": "FFmpeg fallback preview for review. It is NOT an editable Premiere sequence. Effects are "
                     "approximations of the planned Lumetri and audio settings; titles and music are not rendered."}
    C.write_json(dest.with_suffix(".preview.json"), label)
    script.unlink(missing_ok=True)
    print(f"preview (FFmpeg, not a Premiere sequence): {dest}")
    return 0


# ---------------------------------------------------------------- Premiere package

LUMETRI_INDEX = {"temperature": 14, "tint": 15, "saturation": 16, "exposure": 19, "contrast": 20,
                 "highlights": 21, "shadows": 22, "whites": 23, "blacks": 24}
ALLOWED_TOOLS = {"get_status", "get_project_info", "create_checkpoint", "create_bin", "import_media", "move_project_item",
                 "get_sequences", "set_active_sequence", "get_active_sequence", "rename_sequence", "clone_sequence",
                 "get_timeline_clips", "apply_effect", "get_clip_effects", "set_effect_property", "get_effect_property",
                 "rename_track", "set_track_locked", "add_markers", "add_project_item_marker", "get_markers", "export_frame", "get_export_presets",
                 "export_sequence", "set_clip_transform", "get_clip_transform", "set_keyframe_interpolation"}


def lumetri_values(ops):
    v = {}
    for o in ops:
        p = o["params"]
        if o["op"] == "exposure":
            if p["brightness"]:
                v["exposure"] = r(p["brightness"] * 4, 2)            # eq brightness ~ +-0.1 -> about +-0.4 stops
            if p["contrast"] != 1:
                v["contrast"] = r((p["contrast"] - 1) * 100, 1)
        elif o["op"] == "white_balance":
            # a blue cast (u_offset < 0) wants warmer, a red cast (v_offset < 0) cooler; green (both > 0) wants magenta.
            # The scale is approximate: verify by measurement on exported frames (references/premiere.md, Colour).
            v["temperature"] = r(max(-30, min(30, (p["v_offset"] - p["u_offset"]) * 1.5)), 1)
            v["tint"] = r(max(-30, min(30, (p["u_offset"] + p["v_offset"]) * 1.0)), 1)
        elif o["op"] == "saturation":
            v["saturation"] = r(p["factor"] * 100, 1)
    return v


def cmd_build(a):
    plan = C.read_json(a.plan)
    probs = validate(plan)
    if probs:
        sys.exit("plan violates its mode:\n  " + "\n  ".join(probs))
    code = re.sub(r"[^A-Za-z0-9]", "", a.proj).upper()[:8] or "PROJ"
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    W, H = plan["size"]
    fps = round(plan.get("fps") or 30)
    deliv = DELIV_CODE[plan["deliverable"]]
    src = plan["source"]
    vid = plan.get("video_id") or C.slug(Path(src).stem, 30)
    def ver(stage):
        n = 1
        while (out / f"{code}_{deliv}_{stage}_{vid}_v{n:02d}.intent.json").exists():
            n += 1
        return n
    asm = C.read_json(plan["assessment"])
    sw, sh = asm["probe"]["display_size"]
    src_aspect = sw / sh
    last_frame = round(asm["probe"]["duration"] - 1.5 / (plan.get("fps") or 30), 3)   # edit_build rejects out-points past the last frame
    stage = {"faithful": "restoration", "creative": "remaster", "directors-cut": "dcut"}[plan["mode"]]
    v = ver(stage)
    seqs, built = [], []
    ref_stem = f"{code}_YT_original-reference_{vid}_v01"
    ref_intent = C.read_json(out / f"{ref_stem}.intent.json")
    if ref_intent:                                  # one reference per film, built once and never rewritten
        if ref_intent.get("media", {}).get("S") != src:
            sys.exit(f"{ref_stem} already exists for another source; use another output folder")
        xmlp = out / (re.sub(r"[^A-Za-z0-9_.-]+", "_", ref_intent["name"]) + ".xml")
        built.append({"kind": "original-reference", "sequence": ref_intent["name"], "intent": str(out / f"{ref_stem}.intent.json"),
                      "xml": str(xmlp) if xmlp.exists() else None, "build_log": "existing reference reused"})
    else:
        ref = {"name": f"{code} YT original-reference v01 {vid}", "size": [1920, 1080] if W >= H else [W, H], "fps": fps,
               "media": {"S": src}, "chapters": [{"name": "Original", "items": [
                   {"clip": "S", "len": last_frame,
                    "at": 0, "audio": "sync", "frame": "fit", "note": "untouched original, for comparison"}]}]}
        seqs.append(("original-reference", ref, ref_stem))
    items = []
    for s in plan["segments"]:
        s = dict(s, src_out=min(s["src_out"], last_frame))
        it = {"clip": "S", "len": round(s["src_out"] - s["src_in"], 3), "at": s["src_in"], "audio": "sync",
              "frame": s.get("frame") or ("fill" if abs(W / H - src_aspect) <= 0.02 else "fit"), "note": s.get("note", f"shot {s.get('shot')}")}
        if "x" in s and s.get("frame", "fill") == "fill":
            it["x"] = s["x"]
        items.append(it)
    main = {"name": f"{code} {deliv} {stage} v{v:02d} {vid}", "size": [W, H], "fps": fps, "media": {"S": src},
            "chapters": [{"name": plan["mode"], "items": items}]}
    seqs.append((stage, main, f"{code}_{deliv}_{stage}_{vid}_v{v:02d}"))
    for kind, intent, stem in seqs:
        ip = out / f"{stem}.intent.json"
        C.write_json(ip, intent)
        p = subprocess.run([sys.executable, str(HERE / "edit_build.py"), str(ip), str(out)], capture_output=True, text=True)
        xmlp = out / (re.sub(r"[^A-Za-z0-9_.-]+", "_", intent["name"]) + ".xml")
        built.append({"kind": kind, "sequence": intent["name"], "intent": str(ip),
                      "xml": str(xmlp) if p.returncode == 0 and xmlp.exists() else None,
                      "build_log": (p.stdout + p.stderr).strip()[-400:]})
    lv = lumetri_values(plan["corrections"])
    bin_root = f"Remaster/{plan.get('video_id') or Path(src).stem}"
    steps = [
        {"tool": "get_status", "check": "connected: true"},
        {"tool": "get_project_info", "check": "the open project path equals the intended .prproj; no other project open",
         "args": {"expected_path": a.premiere_project or "<project>.prproj"}},
        {"tool": "create_checkpoint", "args": {"name": f"before {stage} v{v:02d}"}},
    ]
    for b in ("Sources", "Sequences", "Experiments", "Graphics", "Audio", "Exports"):
        steps.append({"tool": "create_bin", "args": {"name": f"{bin_root}/{b}"}})
    steps.append({"tool": "import_media", "args": {"paths": [src], "bin": f"{bin_root}/Sources"},
                  "check": "compare get_project_item_info video size and frame rate with ffprobe (rotation, VFR)"})
    for b in built:
        if b["xml"]:
            steps.append({"tool": "import_media", "args": {"paths": [b["xml"]], "bin": f"{bin_root}/Sequences"},
                          "check": f"sequence '{b['sequence']}' exists; get_timeline_clips matches the edl.md; rename tracks after import"})
    steps.append({"tool": "set_active_sequence", "args": {"name": main["name"]}, "check": "re-read get_active_sequence"})
    steps.append({"tool": "rename_track", "args": {"sequence": main["name"], "trackType": "audio", "trackIndex": 0,
                                                   "name": "DIA/LOC original"}})
    if lv:
        steps.append({"tool": "apply_effect", "args": {"effectName": "Lumetri Color", "target": "every clip on V1 of " + main["name"]},
                      "editable": True})
        steps.append({"tool": "get_clip_effects", "purpose": "resolve Lumetri property indices on this Premiere version "
                                                              "(names repeat; indices below were seen on 26.3 in another "
                                                              "workflow; unverified for this path)"})
        for k, val in lv.items():
            steps.append({"tool": "set_effect_property", "args": {"effectName": "Lumetri Color", "propertyIndex": LUMETRI_INDEX[k],
                                                                  "property": k, "value": val},
                          "verify": "get_effect_property reads back the value"})
    for o in plan["corrections"]:
        if o["op"] == "denoise":
            steps.append({"tool": "apply_effect", "args": {"effectName": "Median", "note": "or a third-party temporal denoiser "
                          "if installed; check get_effects_list first"}, "editable": True, "status": "unverified"})
        if o["op"] == "stabilise":
            steps.append({"tool": "apply_effect", "args": {"effectName": "Warp Stabilizer", "scope": "the shaky shots only"},
                          "editable": True, "status": "unverified (analysis runs in Premiere)"})
        if o["op"] == "audio_denoise":
            steps.append({"tool": "apply_effect", "args": {"effectName": "DeNoise", "kind": "audio", "track": "A1"},
                          "editable": True, "status": "unverified"})
        if o["op"] == "loudness":
            steps.append({"step": "loudness", "how": f"export audio, measure with audio_qa.py, then apply {o['params']['gain_db']} dB "
                          "as clip/track gain last (references/sound-mixing.md); safety limiter only"})
    marks = [{"time": x["start"], "name": "strong moment", "comment": f"shot {x['shot']}"} for x in asm["moments"]["strong"]]
    if plan["mode"] != "faithful":
        marks += [{"time": x["at"], "name": "long hold", "comment": x["why"]} for x in asm["moments"]["long_holds"]]
        marks += [{"time": x["at"], "name": "look-alike shots", "comment": x["why"]} for x in asm["moments"]["repetitive"]]
    steps.append({"tool": "add_project_item_marker", "args": {"item": Path(src).name, "markers": sorted(marks, key=lambda m: m["time"])},
                  "note": "markers in source time on the source clip (never on the original-reference sequence)"})
    steps += [
        {"tool": "export_frame", "args": {"returnImage": False, "outputPath": "<project>/.film-editor/frames/<seq>_<t>.png",
                                          "times": [s["start"] + 0.5 for s in asm["moments"]["strong"][:4]]},
         "verify": "compare each frame with the FFmpeg preview and the original (render_match.py / mean RGB), frame-level"},
        {"tool": "get_export_presets", "purpose": "choose the H.264 preset for the deliverable"},
        {"tool": "export_sequence", "args": {"output": f"exports/{code}_{deliv}_{stage}_v{v:02d}_<YYYYMMDD>.mp4"},
         "verify": f"verify_export.py --platform {'youtube' if W > H else 'reel' if W < H else 'square'}; audio_qa.py; never overwrite"},
    ]
    bad = [s["tool"] for s in steps if s.get("tool") and s["tool"] not in ALLOWED_TOOLS]
    if bad:
        sys.exit(f"internal error: apply list uses tools outside the allow-list: {bad}")
    apply = {"kind": "film-editor/premiere-apply", "schema": 1, "status": "planned: NOT executed. Only the session holding "
             "the project lease and the Premiere lease applies it, step by step, verifying each.",
             "preconditions": ["session.py check --project <root> --generation <N> (this project's lease)",
                               "session.py claim --premiere (exclusive Premiere lease) before the first mutation",
                               "dated .prproj backup in editing/backups/", "the director agreed to import"],
             "mode": plan["mode"], "plan": str(Path(a.plan).resolve()), "sequences": built, "lumetri": lv, "steps": steps,
             "rules": ["never edit the original-reference sequence; clone for every new version",
                       "Lumetri and audio effects stay editable; nothing is baked into media",
                       "a mode never changes inside a sequence: a director's cut is its own sequence and plan"]}
    ap_path = C.next_version(out, f"{code}_{deliv}_{stage}_premiere-apply", ".json")
    C.write_json(ap_path, apply)
    ok = sum(1 for b in built if b["xml"])
    print(f"Premiere package (planned, not applied): {ok}/{len(built)} sequence XML(s), {len(steps)} steps -> {ap_path}")
    for b in built:
        if not b["xml"]:
            print(f"WARN  {b['sequence']}: edit_build failed: {b['build_log'][-200:]}")
    return 0 if ok == len(built) else 1


# ---------------------------------------------------------------- mezzanine

def cmd_mezzanine(a):
    need_ff()
    AF, _ = ff_lib()
    src = Path(a.source).resolve()
    pr = AF.probe(src)
    if not pr:
        sys.exit(f"no video stream in {src}")
    out = Path(a.out)
    if writes_next_to_source(src, out.resolve()):
        sys.exit(f"REFUSING to write next to the source media ({out})")
    copy_ok = pr["codec"] in ("h264", "hevc")
    if copy_ok and src.suffix.lower() in (".mov", ".mp4", ".m4v") and (pr.get("audio") or {}).get("codec") in ("aac", "pcm_s16le", None):
        print(f"not needed: {src.name} is {pr['codec']} in {src.suffix}; import it directly")
        return 0
    out.mkdir(parents=True, exist_ok=True)
    dest = C.next_version(out, f"{src.stem}_mezzanine", ".mov")
    vargs = (["-c:v", "copy"] + (["-tag:v", "hvc1"] if pr["codec"] == "hevc" else [])) if copy_ok else ["-c:v", "prores_ks", "-profile:v", "3", "-pix_fmt", "yuv422p10le"]
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", *vargs,
           "-c:a", "pcm_s16le", "-ar", "48000", str(dest)]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        sys.exit(f"mezzanine failed: {p.stderr[-400:]}")
    C.write_json(dest.with_suffix(".provenance.json"), {"kind": "film-editor/provenance", "source_type": "derived-mezzanine",
                 "derived_from": str(src), "derived_sha256": C.sha256(src), "video": "stream copy" if copy_ok else "ProRes 422 HQ",
                 "audio": "PCM 48 kHz", "created": C.now()})
    print(f"mezzanine ({'video stream copied' if copy_ok else 'ProRes 422 HQ'}): {dest}; the source is untouched")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("assess"); s.add_argument("source"); s.add_argument("out")
    s.add_argument("--quick", action="store_true"); s.add_argument("--heatmap"); s.add_argument("--archive")
    s.add_argument("--video-id"); s.add_argument("--ocr", action="store_true"); s.add_argument("--frames", type=int, default=12)
    s = sub.add_parser("plan"); s.add_argument("assessment"); s.add_argument("out")
    s.add_argument("--mode", required=True, choices=MODES); s.add_argument("--deliverable", default="yt", choices=list(DELIVERABLES))
    s.add_argument("--target-height", type=int); s.add_argument("--upscale", action="store_true")
    s.add_argument("--from", dest="from_"); s.add_argument("--treatment", type=int, default=0, choices=[0, 1, 2])
    s = sub.add_parser("validate"); s.add_argument("plan")
    s = sub.add_parser("preview"); s.add_argument("plan"); s.add_argument("out")
    s.add_argument("--start", type=float); s.add_argument("--duration", type=float)
    s.add_argument("--compare", default="none", choices=["split", "none"]); s.add_argument("--height", type=int, default=720)
    s.add_argument("--fps", type=float); s.add_argument("--preset", default="veryfast")
    s = sub.add_parser("build"); s.add_argument("plan"); s.add_argument("out"); s.add_argument("--proj", required=True)
    s.add_argument("--premiere-project")
    s = sub.add_parser("mezzanine"); s.add_argument("source"); s.add_argument("out")
    for name in ("preview", "build", "mezzanine"):
        storage.add_override(sub.choices[name])
    a = ap.parse_args(argv)
    if a.cmd in ("preview", "build", "mezzanine"):
        storage.gate_or_exit(Path(a.out).expanduser().parent, "render", override=a.storage_override)
    try:
        return {"assess": cmd_assess, "plan": cmd_plan, "validate": cmd_validate, "preview": cmd_preview,
                "build": cmd_build, "mezzanine": cmd_mezzanine}[a.cmd](a)
    except C.InputError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
