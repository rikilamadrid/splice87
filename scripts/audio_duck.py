#!/usr/bin/env python3
"""Dialogue-driven ducking automation: find the voice, shape the gain, apply it, measure the depth. Standard library + ffmpeg.

  audio_duck.py regions DIALOGUE [--threshold-db N] [--margin-db 14] [--min-speech 0.25] [--min-gap 0.35] [--json]
      voice activity of a dialogue stem as regions (seconds), from short-time RMS with hysteresis. The floor is the
      stem's own noise floor (10th percentile of the frame levels), so camera audio with a bed still reads as speech
      only where it rises --margin-db above that bed; --threshold-db is the absolute minimum (default -50 dBFS).
  audio_duck.py envelope DIALOGUE --out ENV.wav [--depth-db 12] [--attack 0.18] [--release 0.6] [--hold 0.25]
                         [--lead 0.0] [--duration S] [--json OUT.json] [VAD options as above]
      the gain curve that keeps a bed under the voice: down by --depth-db a full --attack before each region starts
      (so the music is already low when the first syllable lands), held through the region and --hold after it, then
      back up over --release. Regions closer than attack + hold + release merge into one dip. Written as a mono 16-bit
      48 kHz WAV whose sample value is the linear gain (32767 = 0 dB), sample-smooth (raised-cosine ramps).
  audio_duck.py apply STEM --envelope ENV.wav --out OUT.wav
      multiply a stem by the envelope (ffmpeg amultiply); the stem and the result keep their sample rate and layout.
  audio_duck.py measure --dialogue D.wav --before STEM --after DUCKED [--regions R.json] [--json OUT.json]
      the ducking depth actually achieved: the stem's RMS inside each voice region (ramps excluded) before and after,
      their difference in dB, and the same outside every dip (should be 0 dB). Exit 0, 1 when a region is not ducked
      to within 1.5 dB of the largest depth in the file or the bed outside the dips changed by more than 0.5 dB.

  audio_duck.py levels FILE [--from S] [--to S] [--step 0.25] [--json]
      the RMS level (dBFS) of any audio file in consecutive windows: the evidence for a sound bridge (one stem fading
      out while the next comes up) or a duck, per stem or on the finished export.

DECISIONS. The envelope is a deterministic function of the dialogue stem and four numbers; nothing is learned or
sidechain-compressed, so the dip can be inspected, edited (`regions` is plain JSON) and reproduced. A duck is a mix
decision, not a technical verdict: these tools measure that it happened, not whether it sounds right. Listening
review of the result belongs to the director.
"""
import argparse
import array
import json
import math
import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

SR = 48000
VAD_RATE = 16000
HOP_S = 0.01          # frame hop (10 ms), window 20 ms
DEFAULTS = {"threshold_db": -50.0, "margin_db": 14.0, "min_speech_s": 0.25, "min_gap_s": 0.35, "hangover_s": 0.12}


class DuckError(Exception):
    pass


def _ffmpeg(args, input_bytes=None):
    p = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", *args], input=input_bytes, capture_output=True)
    if p.returncode:
        raise DuckError(f"ffmpeg failed: {p.stderr.decode(errors='replace').strip()[-300:]}")
    return p.stdout


def decode_mono(path, rate=VAD_RATE, highpass=80):
    """Samples (floats in -1..1) of any audio file as mono at `rate`, with a high-pass to ignore rumble."""
    if not Path(path).is_file():
        raise DuckError(f"no such file: {path}")
    af = f"highpass=f={highpass}" if highpass else "anull"
    raw = _ffmpeg(["-i", str(path), "-vn", "-ac", "1", "-ar", str(rate), "-af", af, "-f", "s16le", "-"])
    a = array.array("h")
    a.frombytes(raw[: len(raw) // 2 * 2])
    if sys.byteorder == "big":
        a.byteswap()
    return [v / 32768.0 for v in a]


def frame_levels(samples, rate=VAD_RATE, hop_s=HOP_S, win_s=0.02):
    """Short-time RMS in dBFS per hop. -120 for digital silence."""
    hop, win = int(rate * hop_s), int(rate * win_s)
    out = []
    for i in range(0, max(1, len(samples) - win + 1), hop):
        seg = samples[i:i + win]
        ms = sum(v * v for v in seg) / max(1, len(seg))
        out.append(10 * math.log10(ms) if ms > 1e-12 else -120.0)
    return out


def _percentile(values, q):
    s = sorted(values)
    return s[min(len(s) - 1, max(0, int(q * (len(s) - 1))))]


DIGITAL_SILENCE_DB = -100.0


def regions_from_levels(levels, hop_s=HOP_S, threshold_db=None, margin_db=None, min_speech_s=None, min_gap_s=None,
                        hangover_s=None):
    """-> (regions [[t0, t1], ...], info). Speech is on above floor + margin (never below the absolute threshold), held
    through short dips (hangover), joined across gaps shorter than min_gap_s and dropped when shorter than min_speech_s."""
    d = DEFAULTS
    threshold_db = d["threshold_db"] if threshold_db is None else threshold_db
    margin_db = d["margin_db"] if margin_db is None else margin_db
    min_speech_s = d["min_speech_s"] if min_speech_s is None else min_speech_s
    min_gap_s = d["min_gap_s"] if min_gap_s is None else min_gap_s
    hangover_s = d["hangover_s"] if hangover_s is None else hangover_s
    if not levels:
        return [], {"floor_db": None, "on_db": None}
    # Padding is not a noise floor: a stem placed on a timeline is mostly zeros. Measure the floor on the live frames when
    # they hold both a floor and speech (a spread of at least the margin); if everything live is speech, there is no floor.
    live = [v for v in levels if v > DIGITAL_SILENCE_DB]
    has_floor = bool(live) and _percentile(live, 0.90) - _percentile(live, 0.10) >= margin_db
    floor = _percentile(live if has_floor else levels, 0.10)
    on_db = max(threshold_db, floor + margin_db)
    off_db = on_db - 4.0                                    # hysteresis: stays on slightly below the on level
    hang = int(round(hangover_s / hop_s))
    raw, active, start, quiet = [], False, 0, 0
    for i, lv in enumerate(levels):
        if not active and lv >= on_db:
            active, start, quiet = True, i, 0
        elif active:
            quiet = 0 if lv >= off_db else quiet + 1
            if quiet > hang:
                raw.append([start * hop_s, (i - quiet + 1) * hop_s])
                active = False
    if active:
        raw.append([start * hop_s, len(levels) * hop_s])
    joined = []
    for r in raw:
        if joined and r[0] - joined[-1][1] < min_gap_s:
            joined[-1][1] = r[1]
        else:
            joined.append(list(r))
    kept = [[round(a, 3), round(b, 3)] for a, b in joined if b - a >= min_speech_s]
    return kept, {"floor_db": round(floor, 1), "on_db": round(on_db, 1), "off_db": round(off_db, 1)}


def find_regions(path, **kw):
    levels = frame_levels(decode_mono(path))
    regions, info = regions_from_levels(levels, **kw)
    info["duration_s"] = round(len(levels) * HOP_S, 3)
    return regions, info


def smoothstep(u):
    u = min(1.0, max(0.0, u))
    return u * u * (3 - 2 * u)


def dip_regions(regions, attack_s, release_s, hold_s, lead_s=0.0):
    """Regions widened to what the duck needs: the dip is fully down at region start - lead and holds to end + hold."""
    out = []
    for a, b in regions:
        a2, b2 = max(0.0, a - lead_s), b + hold_s
        if out and a2 - attack_s < out[-1][1] + release_s:      # the gain would not be back up: one dip
            out[-1][1] = max(out[-1][1], b2)
        else:
            out.append([a2, b2])
    return out


def gain_at(t, dips, depth_db, attack_s, release_s):
    """Gain in dB at time t: 0 when no dip reaches it, -depth_db inside, raised-cosine ramps between."""
    lin = 0.0
    for a, b in dips:
        if t < a - attack_s or t > b + release_s:
            continue
        if t < a:
            w = smoothstep((t - (a - attack_s)) / attack_s)
        elif t <= b:
            w = 1.0
        else:
            w = 1.0 - smoothstep((t - b) / release_s)
        lin = max(lin, w)
    return -depth_db * lin


def build_envelope(regions, duration_s, depth_db=12.0, attack_s=0.18, release_s=0.6, hold_s=0.25, lead_s=0.0, sr=SR):
    """-> (samples as array of int16 linear gains, dips). Pure arithmetic; deterministic."""
    if depth_db < 0 or attack_s <= 0 or release_s <= 0 or hold_s < 0:
        raise DuckError("depth_db >= 0, attack > 0, release > 0, hold >= 0")
    dips = dip_regions(regions, attack_s, release_s, hold_s, lead_s)
    n = int(round(duration_s * sr))
    env = array.array("h", [32767]) * n
    for a, b in dips:
        i0, i1 = max(0, int((a - attack_s) * sr)), min(n, int((b + release_s) * sr) + 1)
        for i in range(i0, i1):
            g = gain_at(i / sr, dips, depth_db, attack_s, release_s)
            v = int(round(32767 * 10 ** (g / 20)))
            if v < env[i]:
                env[i] = v
    return env, dips


def write_envelope_wav(path, env, sr=SR):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        data = array.array("h", env)
        if sys.byteorder == "big":
            data.byteswap()
        w.writeframes(data.tobytes())


def probe_duration(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True)
    try:
        return float(p.stdout.strip())
    except ValueError:
        raise DuckError(f"cannot read the duration of {path}")


def apply_envelope(stem, envelope, out):
    """stem * envelope. The stem keeps its rate; the envelope is converted to match (mono gain applied to every channel)."""
    info = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=sample_rate,channels",
                           "-of", "csv=p=0", str(stem)], capture_output=True, text=True).stdout.strip().split(",")
    if len(info) < 2 or not info[0].isdigit():
        raise DuckError(f"{stem} has no audio stream")
    rate, ch = int(info[0]), int(info[1])
    layout = {1: "mono", 2: "stereo"}.get(ch)
    if layout is None:
        raise DuckError(f"{stem}: {ch} channels (mono or stereo only)")
    pan = "pan=stereo|c0=c0|c1=c0" if ch == 2 else "anull"
    graph = (f"[0:a]aformat=sample_fmts=fltp:channel_layouts={layout}[s];"
             f"[1:a]aresample={rate},aformat=sample_fmts=fltp:channel_layouts=mono,{pan}[e];[s][e]amultiply[o]")
    _ffmpeg(["-i", str(stem), "-i", str(envelope), "-filter_complex", graph, "-map", "[o]", "-ar", str(rate),
             "-c:a", "pcm_s16le" if str(out).lower().endswith(".wav") else "flac", "-y", str(out)])
    return str(out)


def _rms_db(samples):
    if not samples:
        return None
    ms = sum(v * v for v in samples) / len(samples)
    return round(10 * math.log10(ms), 2) if ms > 1e-14 else -120.0


def measure_depth(dialogue_regions, before, after, ramps=None, rate=VAD_RATE, pad_s=0.05):
    """Per region: the stem's RMS inside the region (shrunk by pad_s at both ends) before and after the duck, the depth
    (before - after), and the outside check over spans farther than `clear_s` from every dip."""
    b, a = decode_mono(before, rate, highpass=0), decode_mono(after, rate, highpass=0)
    n = min(len(a), len(b))
    ramps = ramps or {"attack_s": 0.18, "release_s": 0.6, "hold_s": 0.25}
    rows = []
    for r0, r1 in dialogue_regions:
        i0, i1 = int((r0 + pad_s) * rate), int((r1 - pad_s) * rate)
        if i1 <= i0 or i0 >= n:
            continue
        i1 = min(i1, n)
        bb, aa = _rms_db(b[i0:i1]), _rms_db(a[i0:i1])
        rows.append({"t0": r0, "t1": r1, "before_db": bb, "after_db": aa,
                     "depth_db": round(bb - aa, 2) if bb is not None and aa is not None else None})
    clear = ramps["attack_s"] + ramps["release_s"] + ramps["hold_s"] + 0.1
    outside, spans = [], []
    cursor = 0.0
    for r0, r1 in dialogue_regions + [[n / rate + clear, n / rate + clear]]:
        lo, hi = cursor, r0 - clear
        if hi - lo > 0.3:
            spans.append((lo, min(hi, n / rate)))
        cursor = r1 + clear
    for lo, hi in spans:
        i0, i1 = int(lo * rate), min(n, int(hi * rate))
        if i1 - i0 < rate * 0.2:
            continue
        bb, aa = _rms_db(b[i0:i1]), _rms_db(a[i0:i1])
        outside.append({"t0": round(lo, 3), "t1": round(hi, 3), "before_db": bb, "after_db": aa,
                        "change_db": round(aa - bb, 2) if bb is not None and aa is not None else None})
    depths = [r["depth_db"] for r in rows if r["depth_db"] is not None]
    return {"regions": rows, "outside": outside,
            "depth_db": {"min": min(depths), "max": max(depths), "mean": round(sum(depths) / len(depths), 2)} if depths else None}


def verdict(res, spread_db=1.5, outside_db=0.5):
    problems = []
    d = res.get("depth_db")
    if not d:
        problems.append("no region was measured")
    else:
        for r in res["regions"]:
            if r["depth_db"] is not None and d["max"] - r["depth_db"] > spread_db:
                problems.append(f"region {r['t0']:.2f}-{r['t1']:.2f} s ducked {r['depth_db']} dB, {d['max'] - r['depth_db']:.1f} dB shallower than the deepest")
    for o in res.get("outside", []):
        if o["change_db"] is not None and abs(o["change_db"]) > outside_db:
            problems.append(f"outside the dips {o['t0']:.2f}-{o['t1']:.2f} s the bed changed by {o['change_db']} dB")
    return problems


def window_levels(path, t0=0.0, t1=None, step_s=0.25, rate=VAD_RATE):
    """[(window start s, RMS dBFS)] of `path` in consecutive `step_s` windows between t0 and t1 (no high-pass)."""
    x = decode_mono(path, rate, highpass=0)
    n = int(step_s * rate)
    lo = int(max(0.0, t0) * rate)
    hi = len(x) if t1 is None else min(len(x), int(t1 * rate))
    out = []
    for i in range(lo, hi - n + 1, n):
        out.append((round(i / rate, 3), _rms_db(x[i:i + n])))
    return out


def _vad_kwargs(a):
    return {"threshold_db": a.threshold_db, "margin_db": a.margin_db, "min_speech_s": a.min_speech, "min_gap_s": a.min_gap}


def add_vad(p):
    p.add_argument("--threshold-db", type=float, default=None)
    p.add_argument("--margin-db", type=float, default=None)
    p.add_argument("--min-speech", type=float, default=None)
    p.add_argument("--min-gap", type=float, default=None)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Dialogue-driven ducking: regions, envelope, apply, measure.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("regions")
    r.add_argument("dialogue")
    add_vad(r)
    r.add_argument("--json", action="store_true")
    e = sub.add_parser("envelope")
    e.add_argument("dialogue")
    e.add_argument("--out", required=True)
    e.add_argument("--depth-db", type=float, default=12.0)
    e.add_argument("--attack", type=float, default=0.18)
    e.add_argument("--release", type=float, default=0.6)
    e.add_argument("--hold", type=float, default=0.25)
    e.add_argument("--lead", type=float, default=0.0)
    e.add_argument("--duration", type=float, default=None)
    e.add_argument("--json", dest="json_out", default=None)
    add_vad(e)
    ap_ = sub.add_parser("apply")
    ap_.add_argument("stem")
    ap_.add_argument("--envelope", required=True)
    ap_.add_argument("--out", required=True)
    m = sub.add_parser("measure")
    m.add_argument("--dialogue", required=True)
    m.add_argument("--before", required=True)
    m.add_argument("--after", required=True)
    m.add_argument("--regions", default=None, help="a regions JSON from `envelope --json` (default: found in --dialogue)")
    m.add_argument("--json", dest="json_out", default=None)
    add_vad(m)
    lv = sub.add_parser("levels")
    lv.add_argument("file")
    lv.add_argument("--from", dest="t0", type=float, default=0.0)
    lv.add_argument("--to", dest="t1", type=float, default=None)
    lv.add_argument("--step", type=float, default=0.25)
    lv.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "levels":
            rows = window_levels(a.file, a.t0, a.t1, a.step)
            if a.json:
                print(json.dumps({"file": str(a.file), "step_s": a.step, "levels": rows}))
            else:
                for t, db in rows:
                    print(f"{t:7.3f}  {db:7.2f} dBFS")
            return 0
        if a.cmd == "regions":
            regions, info = find_regions(a.dialogue, **_vad_kwargs(a))
            if a.json:
                print(json.dumps({"regions": regions, **info}, indent=1))
            else:
                print(f"floor {info['floor_db']} dBFS, speech above {info['on_db']} dBFS")
                for t0, t1 in regions:
                    print(f"  {t0:7.3f} - {t1:7.3f}  ({t1 - t0:.2f} s)")
            return 0
        if a.cmd == "envelope":
            regions, info = find_regions(a.dialogue, **_vad_kwargs(a))
            dur = a.duration or probe_duration(a.dialogue)
            env, dips = build_envelope(regions, dur, a.depth_db, a.attack, a.release, a.hold, a.lead)
            write_envelope_wav(a.out, env)
            rec = {"dialogue": str(a.dialogue), "duration_s": round(dur, 3), "depth_db": a.depth_db, "attack_s": a.attack,
                   "release_s": a.release, "hold_s": a.hold, "lead_s": a.lead, "regions": regions, "dips": [[round(x, 3), round(y, 3)] for x, y in dips],
                   "vad": info, "envelope": str(a.out)}
            if a.json_out:
                Path(a.json_out).write_text(json.dumps(rec, indent=1))
            print(f"{len(regions)} voice region(s), {len(dips)} dip(s) of {a.depth_db:g} dB -> {a.out}")
            return 0
        if a.cmd == "apply":
            print(apply_envelope(a.stem, a.envelope, a.out))
            return 0
        if a.cmd == "measure":
            if a.regions:
                rec = json.loads(Path(a.regions).read_text())
                regions = rec["regions"]
                ramps = {"attack_s": rec.get("attack_s", 0.18), "release_s": rec.get("release_s", 0.6), "hold_s": rec.get("hold_s", 0.25)}
            else:
                regions, _ = find_regions(a.dialogue, **_vad_kwargs(a))
                ramps = None
            res = measure_depth(regions, a.before, a.after, ramps)
            problems = verdict(res)
            res["problems"] = problems
            if a.json_out:
                Path(a.json_out).write_text(json.dumps(res, indent=1))
            for row in res["regions"]:
                print(f"  {row['t0']:7.3f}-{row['t1']:7.3f}  before {row['before_db']} dBFS  after {row['after_db']} dBFS  depth {row['depth_db']} dB")
            for row in res["outside"]:
                print(f"  outside {row['t0']:7.3f}-{row['t1']:7.3f}  change {row['change_db']} dB")
            for p in problems:
                print("PROBLEM " + p)
            return 1 if problems else 0
    except DuckError as e:
        print(f"audio_duck: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
