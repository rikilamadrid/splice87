#!/usr/bin/env python3
"""Final audio master for a rendered film (independent route). Standard library + ffmpeg/ffprobe.

  audio_master.py measure FILE [--json]
      integrated loudness, short-term maximum, LRA, true peak (EBU R128), sample peak and clipped samples, channel
      layout, and the audio/video durations and start offset. Measured only.
  audio_master.py master IN --out OUT [--destination youtube|reel|square|none] [--target LUFS] [--tp dBTP]
                         [--short-term-max LUFS]
                         [--tol 0.5] [--bitrate 192k] [--limiter [--lra-tol 1.0]] [--require-stereo]
                         [--tp-margin 0.2] [--rounds 5] [--record PATH] [--no-advice]
      one static gain to the target (the mix's dynamics and balance are untouched), video stream copied bit-exact,
      audio encoded once from IN (AAC, 48 kHz, stereo). If the gain would push true peak above the ceiling, the
      gain is reduced and the shortfall reported: there is no hidden limiting. --limiter opts in to a 4x-oversampled
      true-peak limiter for the full gain; it is reported, and refused when the loudness range moves by more than
      --lra-tol LU. The optional 3-second short-term ceiling reduces static gain and is verified on the encoded
      master. An unmeasurable or unsatisfied requested ceiling prevents delivery. The record carries measured numbers.

Destinations reuse the delivery targets (references/delivery-qa.md): youtube -16.5 LUFS (accepted -17 to -16),
reel and square -16 (accepted -17 to -15), none -16; true peak at or below -2 dBTP. --target alone accepts
target +-1 LU.

Refused before anything is encoded (exit 3): no audio stream, more than two channels (or mono with
--require-stereo; mono is otherwise flagged and delivered as dual-mono stereo), a failed measurement, digital
silence, an existing OUT. Rejected after encoding (exit 1, the file kept as OUT.rejected<ext>): video not bit-exact,
a duration change beyond one AAC frame (1024 samples), a failed re-measurement, a limiter that moved the loudness
range beyond --lra-tol. Delivered but outside the accepted loudness range or above the true-peak ceiling: exit 6.

The record (default OUT with .master.json) has the input and output sha256, the measurement before, the parameters,
every ffmpeg command, the measurement after, the video check and the tool versions. Balance problems found by
audio_qa.py on the input are reported as advice (fix them in the production with clip/music/SFX gain_db and rebuild);
this step never fixes them. Measured by automated analysis: nobody has listened.
"""
import argparse
import hashlib
import json
import math
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from audio_qa import (KIND_INFO, PLATFORM_RANGE, PLATFORM_TARGET, audio_measurement_error,  # noqa: E402
                      parse_ebur128_summary)

SCHEMA = "splice87.audio-master/1"
DESTINATIONS = {k: (PLATFORM_TARGET[k], *PLATFORM_RANGE[k]) for k in PLATFORM_TARGET}   # target, low, high
DESTINATIONS["square"] = DESTINATIONS["reel"]                                         # as verify_export.py
TP_CEILING = -2.0
SR = 48000
AAC_FRAME_S = 1024 / SR
NOTE = "Measured by automated analysis (ffmpeg ebur128/astats). Nobody has listened: the heard verdict is the director's."


class Refused(Exception):
    """Nothing was encoded: the input is not fit for a gain-only master."""


class Rejected(Exception):
    """An encode was made but fails a check; it is never delivered."""


def run(cmd, timeout=None):
    p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                       timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fnum(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def probe(path):
    """Streams and durations: the first video stream and the first audio stream."""
    rc, out, err = run(["ffprobe", "-v", "error", "-show_entries",
                        "stream=index,codec_type,codec_name,channels,channel_layout,sample_rate,duration,start_time,"
                        "width,height:format=duration", "-of", "json", str(path)], timeout=60)
    if rc:
        raise Refused(f"ffprobe could not read {path}: {err.strip()[-200:]}")
    doc = json.loads(out or "{}")
    streams = doc.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    info = {"duration": fnum(doc.get("format", {}).get("duration")),
            "audio_streams": sum(s.get("codec_type") == "audio" for s in streams),
            "video": None, "audio": None}
    if v:
        info["video"] = {"codec": v.get("codec_name"), "width": v.get("width"), "height": v.get("height"),
                         "duration": fnum(v.get("duration")), "start": fnum(v.get("start_time"))}
    if a:
        info["audio"] = {"codec": a.get("codec_name"), "channels": a.get("channels"),
                         "layout": a.get("channel_layout"), "sample_rate": int(a.get("sample_rate") or 0),
                         "duration": fnum(a.get("duration")), "start": fnum(a.get("start_time"))}
    if v and a:
        info["av"] = {"start_offset_s": round((info["audio"]["start"] or 0) - (info["video"]["start"] or 0), 4),
                      "duration_gap_s": (round(info["audio"]["duration"] - info["video"]["duration"], 4)
                                         if info["audio"]["duration"] is not None
                                         and info["video"]["duration"] is not None else None)}
    return info


def loudness(path, prefilter=""):
    """One decode of the first audio stream: EBU R128 summary, short-term maximum, sample peak, clipped samples."""
    with tempfile.TemporaryDirectory(prefix="master_") as td:
        series = Path(td) / "s.txt"
        chain = (f"{prefilter}," if prefilter else "") + \
            f"ebur128=peak=true:metadata=1,ametadata=mode=print:key=lavfi.r128.S:file={series}," \
            "astats=measure_perchannel=none:measure_overall=Peak_level+Peak_count+Number_of_samples"
        rc, _, err = run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-loglevel", "level+info", "-xerror",
                          "-abort_on", "empty_output", "-i", str(path), "-map", "0:a:0", "-vn", "-sn", "-dn",
                          "-af", chain, "-f", "null", "-"])
        error = audio_measurement_error(rc, err)
        if error:
            raise Refused(f"could not measure {path}: {error}")
        summary = parse_ebur128_summary(err)
        if summary is None:
            raise Refused(f"could not measure {path}: incomplete EBU R128 summary")
        short = [fnum(v) for v in re.findall(r"lavfi\.r128\.S=(\S+)", series.read_text())] if series.is_file() else []
    short = [v for v in short if v is not None and v > -70]
    peak = re.findall(r"Peak level dB: (-?[\d.]+|-inf)", err)
    count = re.findall(r"Peak count: ([\d.]+)", err)
    sample_peak = float(peak[-1]) if peak and peak[-1] != "-inf" else -math.inf
    m = {"integrated_lufs": summary["I"], "lra_lu": summary["LRA"], "true_peak_dbtp": summary["TP"],
         "short_term_max_lufs": max(short) if short else None,
         "sample_peak_dbfs": round(sample_peak, 2) if math.isfinite(sample_peak) else None,
         "clipped_samples": int(float(count[-1])) if count and sample_peak >= -0.1 else 0}
    m["silent"] = summary["TP"] == -math.inf
    if m["silent"]:
        m.update(integrated_lufs=None, true_peak_dbtp=None)
    elif not (math.isfinite(summary["I"]) and math.isfinite(summary["TP"])):
        raise Refused(f"could not measure {path}: incomplete EBU R128 summary")
    return m


def measure(path, prefilter=""):
    info = probe(path)
    out = {"file": str(path), "probe": info, "loudness": None, "problems": []}
    a = info["audio"]
    if not a:
        out["problems"].append("no audio stream")
        return out
    if info["audio_streams"] > 1:
        out["problems"].append(f"{info['audio_streams']} audio streams: only the first is measured and mastered")
    if (a["channels"] or 0) > 2:
        out["problems"].append(f"{a['channels']} channels ({a['layout']}): expected stereo or mono")
    out["loudness"] = loudness(path, prefilter)
    if out["loudness"]["silent"]:
        out["problems"].append("digital silence (true peak -inf)")
    if out["loudness"]["clipped_samples"]:
        out["problems"].append(f"{out['loudness']['clipped_samples']} samples at full scale (clipping in the mix)")
    return out


def video_md5(path):
    rc, out, err = run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:v", "-c", "copy",
                        "-f", "md5", "-"])
    if rc or not out.strip().startswith("MD5="):
        return None
    return out.strip()[4:]


def tool_versions():
    def first(cmd):
        try:
            rc, out, err = run(cmd, timeout=20)
        except OSError:
            return None
        return next((ln.strip() for ln in (out + err).splitlines() if ln.strip()), None)
    return {"ffmpeg": first(["ffmpeg", "-version"]), "ffprobe": first(["ffprobe", "-version"]),
            "python": platform.python_version(), "audio_master_sha256": sha256(Path(__file__).resolve())}


def resolve_target(destination=None, target=None, tp=None):
    """(target, accepted low, accepted high, tp ceiling, source) from a destination preset and overrides."""
    if destination and destination not in DESTINATIONS:
        raise ValueError(f"unknown destination {destination!r} ({', '.join(DESTINATIONS)})")
    if target is not None:
        t, lo, hi = target, target - 1.0, target + 1.0
        source = "--target" + (f" (over {destination})" if destination else "")
    else:
        t, lo, hi = DESTINATIONS[destination or "none"]
        source = f"destination {destination or 'none'}"
    return t, lo, hi, (TP_CEILING if tp is None else tp), source


def plan_gain(before, target, tp, margin):
    """Static gain toward the target, capped by the true-peak ceiling. Returns (gain, wanted, limited_by)."""
    wanted = target - before["integrated_lufs"]
    room = (tp - margin) - before["true_peak_dbtp"]
    if wanted > room:
        return round(room, 2), round(wanted, 2), "true peak"
    return round(wanted, 2), round(wanted, 2), None


def filters(gain, upmix, limiter=None):
    pre = "pan=stereo|c0=c0|c1=c0," if upmix else ""
    if limiter is None:
        return f"{pre}aresample={SR},volume={gain:.2f}dB"
    lin = max(0.0625, min(1.0, 10 ** (limiter / 20)))
    return (f"{pre}aresample={4 * SR},volume={gain:.2f}dB,"
            f"alimiter=limit={lin:.5f}:attack=1:release=60:level=disabled:latency=1,aresample={SR}")


def encode(src, dst, chain, bitrate):
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-n", "-i", str(src), "-map", "0:v?",
           "-map", "0:a:0", "-c:v", "copy", "-af", chain, "-c:a", "aac", "-b:a", bitrate, "-ar", str(SR), "-ac", "2",
           "-map_metadata", "0", "-movflags", "+faststart", str(dst)]
    rc, _, err = run(cmd)
    if rc or not Path(dst).is_file():
        raise Rejected(f"ffmpeg encode failed (exit {rc}): {err.strip()[-300:]}")
    return cmd


def advice(path, target, tp, lo, hi, wanted_gain):
    """audio_qa.py's problem list on the unmastered mix, as advice for the production. Never applied here."""
    import audio_qa
    try:
        m = audio_qa.measure(path)
        problems, whole, _ = audio_qa.detect(m, target, tp, (lo, hi))
    except (SystemExit, Exception) as e:     # audio_qa exits on tool failure; advice is optional, the master is not
        return {"ok": False, "error": str(e)[:300]}
    items = []
    for p in problems:
        if p["severity"] in ("high", "medium") and p["kind"] != "true peak over limit":
            items.append({"t": p["t"], "t_end": p["t_end"], "kind": p["kind"], "severity": p["severity"],
                          "detail": p["detail"], "fix": p.get("fix") or KIND_INFO.get(p["kind"], ("", ""))[1],
                          "class": p.get("class")})
    blockers = [{"t": w["t"], "t_end": w["t_end"], "true_peak_dbtp": w["tp"],
                 "after_full_gain_dbtp": round(w["tp"] + wanted_gain, 1)}
                for w in m["windows"] if w["tp"] is not None and w["tp"] + wanted_gain > tp]
    lines = []
    if blockers:
        spans = ", ".join(f"{b['t']:g}-{b['t_end']:g} s" for b in blockers[:8])
        lines.append(f"peaks at {spans} keep the full gain from fitting under {tp:g} dBTP: lower that event "
                     "(sfx/music gain_db, or a quieter clip) in the production and rebuild; the rest of the mix then "
                     "takes the gain")
    for it in items[:12]:
        lines.append(f"{it['t']:g}-{it['t_end']:g} s {it['kind']}: {it['detail']} -> {it['fix']}")
    return {"ok": True, "source": "audio_qa.py detect (automated analysis)", "problems": items[:24],
            "whole_file": [{"kind": k, "severity": s, "detail": d} for k, s, d in whole],
            "true_peak_blockers": blockers[:24], "advice": lines,
            "not_measured": "voice masking by music/SFX needs stems (audio_qa.py --stems DIR)",
            "how_to_fix": "balance problems are fixed in the canonical production (music/sfx gain_db, fades, ducks) "
                          "and rebuilt; mastering applies one static gain and leaves them as they are"}


def master(src, out, destination=None, target=None, tp=None, tol=0.5, bitrate="192k", limiter=False, lra_tol=1.0,
           require_stereo=False, tp_margin=0.2, rounds=5, record=None, with_advice=True, short_term_max=None):
    """Master SRC into OUT. Returns (exit code, record). The record is written beside OUT in every case."""
    src, out = Path(src).resolve(), Path(out).resolve()
    record_path = Path(record) if record else out.with_suffix(".master.json")
    t, lo, hi, ceiling, source = resolve_target(destination, target, tp)
    rec = {"schema": SCHEMA, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "status": None, "ok": False,
           "input": {"path": str(src)}, "output": {"path": str(out)}, "record": str(record_path),
           "parameters": {"target_lufs": t, "accepted": [lo, hi], "tp_ceiling_dbtp": ceiling, "source": source,
                          "destination": destination, "tol_lu": tol, "codec": "aac", "bitrate": bitrate,
                          "short_term_ceiling_lufs": short_term_max if fnum(short_term_max) is not None else None,
                          "sample_rate": SR, "channels": 2, "limiter": bool(limiter), "lra_tol_lu": lra_tol,
                          "tp_margin_db": tp_margin, "max_rounds": rounds, "method": None},
           "before": None, "rounds": [], "after": None, "notes": [], "problems": [], "note": NOTE}

    def finish(code):
        rec["exit_code"] = code
        rec["tools"] = tool_versions()
        record_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = record_path.with_name(record_path.name + ".tmp")
        tmp.write_text(json.dumps(rec, indent=2, default=str) + "\n")
        os.replace(tmp, record_path)
        return code, rec

    work = out.with_name(f"{out.stem}.part{out.suffix}")
    try:
        if short_term_max is not None and not math.isfinite(short_term_max):
            raise Refused("the short-term loudness ceiling must be finite")
        if not src.is_file():
            raise Refused(f"no such file: {src}")
        if src == out:
            raise Refused("--out must be a new file: the unmastered render is kept")
        for p in (out, work):
            if p.exists():
                raise Refused(f"{p} exists: masters are never overwritten")
        rec["input"]["sha256"] = sha256(src)
        before = measure(src)
        rec["before"] = before
        a = before["probe"]["audio"]
        if not a:
            raise Refused("no audio stream to master")
        if (a["channels"] or 0) > 2:
            raise Refused(f"channel layout {a['layout']} ({a['channels']} channels): expected stereo or mono")
        upmix = a["channels"] == 1
        if upmix and require_stereo:
            raise Refused("the render's audio is mono and --require-stereo was given")
        if before["loudness"]["silent"]:
            raise Refused("the audio is digitally silent: there is no mix to master")
        if upmix:
            rec["notes"].append("mono input: delivered as dual-mono stereo (both channels identical); the gain is "
                                "computed on the stereo result (+3 LU in EBU R128 over the mono measure)")
            basis = loudness(src, "pan=stereo|c0=c0|c1=c0")
            rec["basis"] = basis
        else:
            basis = before["loudness"]
        if before["loudness"]["clipped_samples"]:
            rec["notes"].append(f"{before['loudness']['clipped_samples']} full-scale samples in the input: clipping "
                                "is in the mix itself; a gain change cannot repair it (fix the source and rebuild)")
        gain, wanted, limited_by = plan_gain(basis, t, ceiling, tp_margin)
        short_room = math.inf
        short_limited = False
        if short_term_max is not None:
            measured_short = basis["short_term_max_lufs"]
            if measured_short is None:
                raise Refused("the input has no measurable three-second short-term loudness")
            short_room = round(short_term_max - measured_short, 2)
            if gain > short_room:
                gain, limited_by = short_room, "short-term loudness"
                short_limited = True
        rec["parameters"]["wanted_gain_db"] = wanted
        if with_advice:
            rec["advice"] = advice(src, t, ceiling, lo, hi, wanted)
        lim_at = None
        if limited_by == "true peak" and limiter:
            gain, lim_at = min(wanted, short_room), ceiling - tp_margin
            short_limited = wanted > short_room
            rec["parameters"]["method"] = "static gain + opt-in true-peak limiter (4x oversampled alimiter)"
        else:
            rec["parameters"]["method"] = "static gain only (no limiter, no compression)"
        if limited_by == "true peak" and lim_at is None:
            rec["notes"].append(f"true peak limits the gain to {gain:+.2f} dB of the {wanted:+.2f} dB needed "
                                f"(input true peak {basis['true_peak_dbtp']:+.1f} dBTP, ceiling {ceiling:g})")
        video_before = video_md5(src) if before["probe"]["video"] else None
        after = None
        for n in range(1, max(1, rounds) + 1):
            chain = filters(gain, upmix, lim_at)
            if work.exists():
                work.unlink()
            cmd = encode(src, work, chain, bitrate)
            after = measure(work)
            la = after["loudness"]
            if not la or la["silent"]:
                raise Rejected("the encoded file measures silent or unmeasured")
            rec["rounds"].append({"round": n, "gain_db": gain, "limiter_at_dbtp": lim_at, "filter": chain,
                                  "command": cmd, "measured": {k: la[k] for k in
                                                               ("integrated_lufs", "lra_lu", "true_peak_dbtp",
                                                                "short_term_max_lufs")}})
            if short_term_max is not None:
                measured_short = la["short_term_max_lufs"]
                if measured_short is None:
                    raise Rejected("the encoded file has no measurable three-second short-term loudness")
                over_short = measured_short - short_term_max
                if over_short > 0:
                    gain = round(gain - over_short - 0.1, 2)
                    short_room = min(short_room, gain)
                    short_limited = True
                    continue
            over = la["true_peak_dbtp"] - ceiling
            if over > 0:                     # the codec overshot: reduce level and encode again from the input
                if lim_at is not None:
                    lim_at = round(lim_at - over - max(tp_margin, 0.1), 2)
                    if la["integrated_lufs"] < lo + 0.3 and not short_limited:
                        gain = min(short_room, round(gain + min(0.7, t - la["integrated_lufs"]), 2))
                else:
                    gain = round(gain - over - 0.1, 2)
                    limited_by = "true peak"
                continue
            if lim_at is not None and la["integrated_lufs"] < lo and n < rounds and not short_limited:
                gain = min(short_room, round(gain + min(0.7, t - la["integrated_lufs"]), 2))
                short_limited = gain == short_room
                continue
            spare = round((ceiling - tp_margin) - la["true_peak_dbtp"], 2)
            if limited_by == "true peak" and lim_at is None and spare > 0.1 and n < rounds and not short_limited:
                gain = min(short_room, round(gain + spare, 2))
                short_limited = gain == short_room
                continue
            miss = t - la["integrated_lufs"]
            if abs(miss) > tol and not limited_by and lim_at is None and not short_limited and n < rounds:
                gain = round(gain + miss, 2)
                peak_room = (ceiling - tp_margin) - basis["true_peak_dbtp"]
                room = min(peak_room, short_room)
                if gain > room:
                    gain = round(room, 2)
                    short_limited = room == short_room
                    limited_by = "short-term loudness" if short_limited else "true peak"
                continue
            break
        la = after["loudness"]
        rec["parameters"]["gain_db"] = rec["rounds"][-1]["gain_db"]
        lim_at = rec["rounds"][-1]["limiter_at_dbtp"]
        gain_limit = "short-term loudness" if short_limited else (limited_by if lim_at is None else None)
        rec["parameters"]["limited_by"] = gain_limit
        # checks on the delivered candidate: video bit-exact, duration, layout, dynamics
        checks = {}
        if video_before:
            video_after = video_md5(work)
            checks["video_md5_before"], checks["video_md5_after"] = video_before, video_after
            checks["video_bit_exact"] = video_after == video_before
        else:
            checks["video_bit_exact"] = None
        pa, pb = after["probe"], before["probe"]
        d_audio = (pa["audio"]["duration"] or 0) - (pb["audio"]["duration"] or 0)
        d_format = (pa["duration"] or 0) - (pb["duration"] or 0)
        checks["audio_duration_change_s"] = round(d_audio, 4)
        checks["format_duration_change_s"] = round(d_format, 4)
        checks["duration_tolerance_s"] = round(AAC_FRAME_S, 4)
        checks["channels"] = pa["audio"]["channels"]
        checks["lra_change_lu"] = round(la["lra_lu"] - basis["lra_lu"], 1) \
            if la["lra_lu"] is not None and basis["lra_lu"] is not None else None
        rec["checks"] = checks
        rec["after"] = after
        if short_term_max is not None and la["short_term_max_lufs"] > short_term_max:
            raise Rejected(f"measured short-term loudness {la['short_term_max_lufs']:g} LUFS exceeds "
                           f"the {short_term_max:g} LUFS ceiling after {len(rec['rounds'])} encode round(s)")
        if checks["video_bit_exact"] is False:
            raise Rejected("the video stream changed: it must be copied bit-exact")
        if max(abs(d_audio), abs(d_format)) > AAC_FRAME_S + 1e-3:
            raise Rejected(f"duration changed by {d_audio:+.4f} s (audio) / {d_format:+.4f} s (file), more than one "
                           f"audio frame ({AAC_FRAME_S:.4f} s)")
        if checks["channels"] != 2:
            raise Rejected(f"the encoded audio has {checks['channels']} channels, expected 2")
        if lim_at is not None and checks["lra_change_lu"] is not None and abs(checks["lra_change_lu"]) > lra_tol:
            raise Rejected(f"the limiter moved the loudness range by {checks['lra_change_lu']:+.1f} LU (tolerance "
                           f"{lra_tol:g}): go back to the mix")
        if lim_at is not None:
            moved = round(la["integrated_lufs"] - (basis["integrated_lufs"] + rec["parameters"]["gain_db"]), 2)
            rec["limiter"] = {"limit_dbtp": lim_at, "integrated_vs_gain_only_lu": moved,
                              "lra_change_lu": checks["lra_change_lu"],
                              "note": "comparison uses the measured input plus the actual encode gain, without a separate gain-only encode"}
        if lim_at is None and checks["lra_change_lu"] is not None and abs(checks["lra_change_lu"]) > lra_tol:
            rec["notes"].append(f"loudness range moved by {checks['lra_change_lu']:+.1f} LU under a static gain: "
                                "check the measurement")
        os.replace(work, out)
        rec["output"]["sha256"] = sha256(out)
        rec["after"]["file"] = str(out)
        I, TP = la["integrated_lufs"], la["true_peak_dbtp"]
        loud_ok = lo - 0.05 <= I <= hi + 0.05
        tp_ok = TP <= ceiling
        rec["result"] = {"integrated_lufs": I, "lra_lu": la["lra_lu"], "true_peak_dbtp": TP,
                         "short_term_max_lufs": la["short_term_max_lufs"], "loudness_ok": loud_ok,
                         "true_peak_ok": tp_ok, "shortfall_lu": round(t - I, 1) if t - I > tol else 0.0,
                         "measured": True}
        if not loud_ok:
            rec["problems"].append(f"measured {I:.1f} LUFS is outside the accepted {lo:g} to {hi:g}"
                                   + (f" (short by {t - I:.1f} LU: {gain_limit} limited the gain)" if gain_limit else ""))
        if not tp_ok:
            rec["problems"].append(f"measured true peak {TP:+.1f} dBTP is above {ceiling:g}")
        rec["ok"] = loud_ok and tp_ok
        rec["status"] = "mastered" if rec["ok"] else "mastered-outside-target"
        return finish(0 if rec["ok"] else 6)
    except Refused as e:
        rec["status"], rec["problems"] = "refused", rec["problems"] + [str(e)]
        if work.exists():
            work.unlink()
        return finish(3)
    except Rejected as e:
        rec["status"], rec["problems"] = "rejected", rec["problems"] + [str(e)]
        if work.exists():
            kept = out.with_name(f"{out.stem}.rejected{out.suffix}")
            os.replace(work, kept)
            rec["rejected_file"] = str(kept)
        return finish(1)


def line(m):
    if not m.get("loudness"):
        return f"{m['file']}: {'; '.join(m['problems']) or 'no measurement'}"
    lo = m["loudness"]
    a = m["probe"]["audio"]
    return (f"I {lo['integrated_lufs']} LUFS · short-term max {lo['short_term_max_lufs']} · LRA {lo['lra_lu']} LU · "
            f"TP {lo['true_peak_dbtp']} dBTP · sample peak {lo['sample_peak_dbfs']} dBFS · "
            f"{a['channels']} ch {a['layout']} {a['sample_rate']} Hz" +
            (f" · A/V offset {m['probe']['av']['start_offset_s']} s, gap {m['probe']['av']['duration_gap_s']} s"
             if m["probe"].get("av") else "") + ("".join(f"\n  {p}" for p in m["problems"])))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    me = sub.add_parser("measure")
    me.add_argument("file")
    me.add_argument("--json", action="store_true")
    ma = sub.add_parser("master")
    ma.add_argument("input")
    ma.add_argument("--out", required=True)
    ma.add_argument("--destination", choices=list(DESTINATIONS))
    ma.add_argument("--target", type=float, help="integrated LUFS (overrides the destination; accepted +-1 LU)")
    ma.add_argument("--tp", type=float, help=f"true-peak ceiling, dBTP (default {TP_CEILING:g})")
    ma.add_argument("--short-term-max", type=float, help="maximum three-second loudness, in LUFS")
    ma.add_argument("--tol", type=float, default=0.5, help="LU from the target before another round")
    ma.add_argument("--bitrate", default="192k")
    ma.add_argument("--limiter", action="store_true", help="opt in to a reported true-peak limiter for the full gain")
    ma.add_argument("--lra-tol", type=float, default=1.0, help="LU the limiter may move the loudness range")
    ma.add_argument("--require-stereo", action="store_true")
    ma.add_argument("--tp-margin", type=float, default=0.2, help="dB kept under the ceiling for the codec")
    ma.add_argument("--rounds", type=int, default=5)
    ma.add_argument("--record", help="record path (default OUT with .master.json)")
    ma.add_argument("--no-advice", action="store_true", help="skip the audio_qa balance analysis of the input")
    a = ap.parse_args(argv)
    if a.cmd == "measure":
        try:
            m = measure(a.file)
        except Refused as e:
            print(e, file=sys.stderr)
            return 3
        print(json.dumps(m, indent=2) if a.json else line(m))
        return 0
    code, rec = master(a.input, a.out, a.destination, a.target, a.tp, a.tol, a.bitrate, a.limiter, a.lra_tol,
                       a.require_stereo, a.tp_margin, a.rounds, a.record, not a.no_advice,
                       short_term_max=a.short_term_max)
    b = (rec.get("before") or {}).get("loudness") or {}
    r = rec.get("result") or {}
    print(f"{rec['status']}: before I {b.get('integrated_lufs')} LUFS, LRA {b.get('lra_lu')} LU, TP "
          f"{b.get('true_peak_dbtp')} dBTP" + (f"; after (measured) I {r['integrated_lufs']} LUFS, LRA {r['lra_lu']} "
                                              f"LU, TP {r['true_peak_dbtp']} dBTP; gain "
                                              f"{rec['parameters'].get('gain_db'):+.2f} dB" if r else "")
          + (f"\n  limiter (opt-in): limit {rec['limiter']['limit_dbtp']:g} dBTP, integrated "
             f"{rec['limiter']['integrated_vs_gain_only_lu']:+.2f} LU vs gain only, LRA "
             f"{rec['limiter']['lra_change_lu']:+.1f} LU" if rec.get("limiter") else "")
          + "".join(f"\n  note: {n}" for n in rec["notes"]) + "".join(f"\n  problem: {p}" for p in rec["problems"])
          + "".join(f"\n  advice: {x}" for x in (rec.get("advice") or {}).get("advice", []))
          + f"\n  record: {rec['record']}")
    return code


if __name__ == "__main__":
    sys.exit(main())
