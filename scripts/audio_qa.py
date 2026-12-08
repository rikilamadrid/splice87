#!/usr/bin/env python3
"""Audio QA for a mix or an export (SPLICE87 skill). Python standard library + ffmpeg only.

Measures one audio or video file and writes a timestamped problem list (Markdown + JSON):
integrated loudness, LRA, true peak, short-term and momentary series (EBU R128), crest factor per
window, clipped or near-full-scale samples, band energy over time (low <150 Hz, low-mid 150-500 Hz,
presence 2-5 kHz, air >8 kHz), signs of over-compression, abrupt loudness jumps, near-digital silence
and mono fold-down loss. With --compare B it gain-matches both files to the same integrated loudness
(arithmetically: every measured level shifts by the gain) and reports differences per section.

These are MEASUREMENTS, not a listening review. Every flag is a candidate for a human ear: a
designed hit or silence can be right. Audio never leaves this machine.

Usage:
  audio_qa.py FILE [--compare B] [--out DIR] [--platform youtube|reel|none] [--target LUFS]
              [--tp-limit -2] [--window 1.0] [--sections FILE.json] [--section-len 15]
              [--b-offset SECONDS] [--label NAME] [--strict]
  audio_qa.py --self-test

Writes DIR/<stem>.audio-qa.{md,json}; with --compare also DIR/<stemA>__vs__<stemB>.audio-compare.{md,json}.
--sections: JSON list of [start, end, label] or {"start","end","label"} (seconds on FILE's timeline).
--b-offset: B time = A time + offset (for a B that starts later). Exit 0, or 1 with --strict and
any high-severity problem. Thresholds are the constants below; they are heuristics, documented in
references/delivery-qa.md.

Audio-aware editing additions (2026-11-27, references/audio-aware-editing.md):
  - local-context loudness: momentary and short-term rises against the median of the preceding
    seconds ("notice" >= 3 LU, "investigate" >= 6 LU), labelled with a likely cause from the bands;
  - gate checks: digital silence, abrupt cut-offs and hard entries at clip edges (fade
    discontinuities), transient peaks against their context, noise-floor steps, negative phase
    correlation; every finding carries a likely cause, a correction and a class (technical or
    judgement);
  - --start/--end [--context 8]: a passage plus context, for fast local checks while editing;
  - --stems DIR: voice-band masking of DIA/LOC stems by the other stems (stem-*.wav);
  - feedback FILE --start S --end E --note "...": measure a passage the director commented on against
    its surroundings and append the record to ~/.splice87/listening-feedback.jsonl.

  audio_qa.py FILE --start 61 --end 66 [--context 8] [--stems DIR] [--out DIR]
  audio_qa.py feedback FILE --start 61 --end 66 --note "their words" [--context 8] [--log PATH]
  audio_qa.py continuity BEFORE AFTER

Streamed mix measurement (2026-12-03, references/sound-mixing.md): a loudness / true-peak simulation of a mix never
renders stems. One ffmpeg pass (volume, alimiter, adelay per source -> amix -> master gain/limiter ->
ebur128=peak=true -> null) measures it and writes nothing; --keep-stems DIR opts in to 16-bit FLAC.

  audio_qa.py mix --source DIA.wav --gain -2 --source MUS.wav --gain -9 --offset 1.5 --limit -6 [--master-limit -2]
  audio_qa.py mix --spec variants.json [--json] [--keep-stems DIR]
"""
import argparse, datetime, hashlib, json, math, os, re, shutil, statistics, subprocess, sys, tempfile
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from splice_home import data_home  # noqa: E402

SR = 48000
# The director's approved reference mix (loudness, LRA, true peak, limiter or not) belongs in ~/.splice87/sonic-profile.md.
PLATFORM_TARGET = {"youtube": -16.5, "reel": -16.0, "none": -16.0}
PLATFORM_RANGE = {"youtube": (-17.0, -16.0), "reel": (-17.0, -15.0), "none": (-17.0, -15.0)}
BANDS = {  # name: (filter chain, description). Cascaded 2nd-order filters, about 24 dB/octave.
    "low": ("highpass=f=20,lowpass=f=150,lowpass=f=150", "<150 Hz (rumble, wind, bass build-up)"),
    "lowmid": ("highpass=f=150,highpass=f=150,lowpass=f=500,lowpass=f=500", "150-500 Hz (mud, boxiness)"),
    "presence": ("highpass=f=2000,highpass=f=2000,lowpass=f=5000,lowpass=f=5000", "2-5 kHz (harshness)"),
    "air": ("highpass=f=8000,highpass=f=8000", ">8 kHz (brightness, sibilance, hiss)"),
}
# Band share = band RMS minus full-band RMS, in dB. Pink noise gives about low -5, lowmid -8,
# presence -9, air -9. Typical music/ambience mixes sit well below these for presence and air.
SHARE_ABS = {"low": -1.0, "lowmid": -4.0, "presence": -9.0, "air": -12.0}   # flag at or above
SHARE_HIGH = {"presence": -6.0, "air": -8.0}                             # high severity at or above
SHARE_REL = {"low": 6.0, "lowmid": 5.0, "presence": 5.0, "air": 6.0}       # dB above the file's median
CREST_DENSE = 8.0       # dB peak-to-RMS per window at or below = dense / over-compressed when loud
SPIKE_LU = 9.0          # momentary max above integrated
JUMP_S_LU = 6.0         # short-term rise within 1 s
JUMP_M_LU = 10.0        # momentary rise within 0.4 s
DROP_S_LU = 9.0         # short-term fall within 1 s
SILENCE_LUFS = -60.0    # momentary max per second below this inside the programme
MONO_DROP_DB = 6.0      # mono fold-down RMS loss vs stereo
CLIP_DBFS, NEAR_FS_DBFS = -0.1, -0.5
# local-context loudness (diagnostic, never automatic compression)
LOCAL_NOTICE_LU, LOCAL_INVESTIGATE_LU = 3.0, 6.0
LOCAL_M_CONTEXT = (4.0, 0.5)    # momentary vs median momentary of [t-4.0, t-0.5)
LOCAL_S_CONTEXT = (6.0, 3.0)    # short-term (3 s window) vs median short-term of [t-6, t-3): the 3 s before
LOCAL_HOLD = 3                  # momentary rise must hold for 3 frames (0.3 s)
FINE_S = 0.02                   # fine RMS/peak frames for edges and transients
DIGITAL_SILENCE_DB = -100.0     # 20 ms RMS at or below = digital zero
DIGITAL_SILENCE_MIN_S = 0.2
CUTOFF_FROM_DB, CUTOFF_DROP_DB, ENTRY_FROM_DB, ENTRY_TO_DB = -50.0, 24.0, -60.0, -30.0
TRANSIENT_DB = (24.0, 30.0)     # 100 ms peak above median 100 ms RMS of the previous 3 s: low, medium
TRANSIENT_MIN_PEAK = -20.0
FLOOR_STEP_DB = (10.0, 15.0)    # 10th-percentile 100 ms RMS, 2 s before vs 2 s after
PHASE_NEG = (-0.1, -0.5)        # mean phase correlation per window: medium, high
MASK_ACTIVE_DB = -50.0         # --stems: foreground voice-band RMS (0.5 s) above this counts as active
MASK_MARGIN_LU = 6.0            # --stems: foreground voice band must lead the rest by this much
VOICE_BAND = "highpass=f=300,highpass=f=300,lowpass=f=3400,lowpass=f=3400"
# likely cause, recommended correction, class (technical = straightforward defect, fix it; judgement = listen/decide)
KIND_INFO = {
    "true peak over limit": ("a hit, a loud music passage or the final gain step", "lower that clip or event; final gain last; safety limiter only for isolated ~1 dB overs", "technical"),
    "clipping": ("distorted source or gain staging", "lower gain before the clip point; adeclip at the source, or another take", "technical"),
    "near full scale": ("hot event or source", "lower the event's clip gain", "technical"),
    "loudness spike": ("a loud event against the programme", "clip-gain the event to its context", "judgement"),
    "dense / over-compressed": ("limited music master or bus processing", "lower or reprocess the layer; no extra compression", "judgement"),
    "low-end build-up": ("rumble, wind, handling or stacked bass", "high-pass the source (ambience 40-70 Hz, voice 80-100 Hz); thin out stacked layers", "judgement"),
    "low-mid build-up": ("stacked layers or a boomy source", "cut 200-400 Hz on the source that adds least; remove a layer", "judgement"),
    "presence build-up (harshness?)": ("bright source, cymbals, SFX or voice", "per-source 2-5 kHz cut or dynamic EQ, -2 to -4 dB", "judgement"),
    "top-end build-up (sibilance/hiss?)": ("sibilance, hiss or bright cymbals", "de-ess voices; gentle shelf or afftdn on the source", "judgement"),
    "mono fold-down loss": ("out-of-phase stereo source or wide synth", "fill left with right on the source, or narrow it", "technical"),
    "negative phase correlation": ("polarity-inverted or phasey source", "check the source's channels; fill left with right or flip polarity", "technical"),
    "near-digital silence": ("a gap or a designed silence", "keep room tone under a designed silence; fill an accidental gap", "judgement"),
    "digital silence": ("an accidental gap between clips or a missing bed", "fill with the place's room tone or extend the bed; mark designed if intended", "technical"),
    "abrupt rise (short-term)": ("a cut, a music entry or a gain step", "design the transition: J-cut, ramp or phrase entry", "judgement"),
    "abrupt rise (momentary)": ("a hit or a hard cut", "check the event and the transition", "judgement"),
    "abrupt drop (short-term)": ("a hard cut or a designed break", "confirm intended; otherwise L-cut or fade", "judgement"),
    "abrupt cut-off (no fade-out?)": ("clip end without fade or transition", "add a 10-40 ms fade (or a designed crossfade) at the clip edge", "technical"),
    "hard entry (no fade-in?)": ("clip start without fade, or a designed hit", "add a short fade-in unless the hit is designed", "judgement"),
    "transient spike vs context": ("a click, impact, clap or SFX louder than its surroundings", "clip-gain the event or shorten its attack; check the SFX level against the bed", "judgement"),
    "noise-floor step": ("ambience or room-tone change at a cut", "continuous bed, room tone or a J/L overlap; mark designed if the place changes", "judgement"),
    "local loudness rise": ("see detail", "check the passage in context; design the entry (ramp, phrase, J-cut) or lower the layer", "judgement"),
    "masking (voice band)": ("music, ambience or SFX competing with a voice or personal moment", "recede the competing layer 0.3-0.6 s before; re-enter on a phrase", "judgement"),
}


def sh(cmd):
    p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True)
    return p.returncode, p.stdout.decode(errors="replace"), p.stderr.decode(errors="replace")


def audio_continuity_evidence(path):
    """Hash decoded samples and timestamps and record each stream's playback default."""
    from storage import sha256_file

    path = Path(path).resolve(strict=True)
    if not path.is_file():
        raise ValueError(f"{path.name}: expected a regular file")
    before = path.stat()
    digest = sha256_file(path)
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a",
                            "-show_entries", "stream_disposition=default", "-of", "json", str(path)],
                           capture_output=True, check=True, timeout=60)
    defaults = [stream.get("disposition", {}).get("default") for stream in json.loads(probe.stdout).get("streams", [])]
    if any(flag not in (0, 1) for flag in defaults):
        raise ValueError(f"{path.name}: missing audio playback default disposition")
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-threads", "1",
           "-copyts", "-i", str(path), "-map", "0:a", "-c:a", "pcm_f64le",
           "-bitexact", "-f", "framehash", "-"]
    result = subprocess.run(cmd, capture_output=True, timeout=600)
    if result.returncode:
        detail = result.stderr.decode(errors="replace").strip().splitlines()
        raise ValueError(f"{path.name}: audio decode failed ({detail[0] if detail else result.returncode})")
    after = path.stat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
        after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns
    ):
        raise ValueError(f"{path.name}: input changed during comparison")

    # Muxing can interleave independent streams differently. Keep each stream's
    # frame order, while preserving the original PTS, duration and channel layout.
    streams = {}
    headers = []
    for line in result.stdout.splitlines():
        if line.startswith(b"#"):
            headers.append(line)
            if line.startswith(b"#tb "):
                index = int(line.split()[1].rstrip(b":"))
                streams[index] = (hashlib.sha256(), 0)
        elif line:
            index = int(line.split(b",", 1)[0])
            if index not in streams:
                raise ValueError(f"{path.name}: missing audio time base")
            hasher, count = streams[index]
            hasher.update(line + b"\n")
            streams[index] = hasher, count + 1
    if not streams or any(count == 0 for _, count in streams.values()):
        raise ValueError(f"{path.name}: at least one audio stream has no decoded samples")
    if sorted(streams) != list(range(len(defaults))):
        raise ValueError(f"{path.name}: playback default evidence does not match the decoded streams")
    return {
        "file": path.name,
        "sha256": digest,
        "format_sha256": hashlib.sha256(b"\n".join(headers)).hexdigest(),
        "streams": [{"audio_stream": index, "default": bool(defaults[index]),
                     "decoded_frames": count, "sha256": hasher.hexdigest()}
                    for index, (hasher, count) in sorted(streams.items())],
    }


def continuity_cli(argv):
    parser = argparse.ArgumentParser(description="Compare decoded audio and timestamps after a picture-only edit")
    parser.add_argument("before", metavar="BEFORE")
    parser.add_argument("after", metavar="AFTER")
    args = parser.parse_args(argv)
    try:
        before, after = audio_continuity_evidence(args.before), audio_continuity_evidence(args.after)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"audio continuity check could not complete: {exc}\n")
    matched = all(before[key] == after[key] for key in ("format_sha256", "streams"))
    print(json.dumps({"schema": 1, "matched": matched, "before": before, "after": after,
                      "scope": "exact decoded audio frames, timestamps and playback default disposition"}, indent=2))
    return 0 if matched else 1


def num(s):
    if isinstance(s, str) and s.strip() == "-inf":
        return -120.0
    try:
        v = float(s)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def parse_meta(path):
    """ametadata print file -> list of (pts_time, {key: value})."""
    out, cur = [], None
    if not Path(path).exists():
        return out
    for line in Path(path).read_text().splitlines():
        m = re.search(r"pts_time:(\S+)", line)
        if m:
            cur = (float(m.group(1)), {})
            out.append(cur)
        elif "=" in line and cur is not None:
            k, _, v = line.partition("=")
            cur[1][k.strip()] = v.strip()
    return out


def db_mean(vals):
    """energy mean of dB values"""
    vals = [v for v in vals if v is not None]
    if not vals:
        return None
    return 10 * math.log10(sum(10 ** (v / 10) for v in vals) / len(vals))


def r1(v):
    return None if v is None else round(v, 1)


# ---------------------------------------------------------------- measurement
def pct(vals, q):
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    return vals[min(len(vals) - 1, int(q * len(vals)))]


def measure(path, window=1.0, ss=None, t=None):
    """Measure a file, or with ss/t a passage (times stay on the file's timeline)."""
    path = Path(path)
    rc, o, e = sh(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                   "stream=channels,sample_rate,codec_name:format=duration", "-of", "json", str(path)])
    if rc:
        raise SystemExit(f"ffprobe failed on {path}: {e.strip()[-200:]}")
    pj = json.loads(o)
    if not pj.get("streams"):
        raise SystemExit(f"no audio stream in {path}")
    st = pj["streams"][0]
    fdur = num(pj.get("format", {}).get("duration")) or 0.0
    off = max(0.0, float(ss or 0.0))
    dur = max(0.0, min(fdur - off, t if t is not None else fdur))
    seek = ["-ss", f"{off:.3f}", "-t", f"{dur:.3f}"] if (ss is not None or t is not None) else []
    n = int(round(window * SR))
    nf = int(round(FINE_S * SR))
    td = Path(tempfile.mkdtemp(prefix="audioqa_"))
    try:
        stats = "astats=metadata=1:reset=1:measure_perchannel=none:measure_overall={}"
        branches = {
            "ebu": "ebur128=peak=true:metadata=1",
            "full": f"asetnsamples=n={n}:p=0," + stats.format("Peak_level+RMS_level+Flat_factor+Peak_count"),
            "tp": f"aresample={4 * SR},asetnsamples=n={4 * n}:p=0," + stats.format("Peak_level"),
            "mono": f"pan=mono|c0=0.5*c0+0.5*c1,asetnsamples=n={n}:p=0," + stats.format("RMS_level"),
            "fine": f"asetnsamples=n={nf}:p=0," + stats.format("Peak_level+RMS_level"),
            "phase": "asetnsamples=n=4800:p=0,aphasemeter=video=0",
        }
        for b, (chain, _) in BANDS.items():
            branches[b] = f"{chain},asetnsamples=n={n}:p=0," + stats.format("RMS_level")
        names = list(branches)
        # mono is measured as dual-mono (duplicated, not -3 dB upmixed); >2 channels are downmixed
        to2 = "pan=stereo|c0=c0|c1=c0," if int(st.get("channels") or 2) == 1 else ""
        fc = [f"[0:a:0]aresample={SR},{to2}aformat=sample_fmts=flt:channel_layouts=stereo,asplit={len(names)}" +
              "".join(f"[i{k}]" for k in range(len(names)))]
        cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-v", "info"] + seek + ["-i", str(path), "-filter_complex"]
        maps = []
        for k, b in enumerate(names):
            fc.append(f"[i{k}]{branches[b]},ametadata=mode=print:file={td / (b + '.txt')}[o{k}]")
            maps += ["-map", f"[o{k}]", "-f", "null", "-"]
        rc, _, err = sh(cmd + [";".join(fc)] + maps)
        if rc:
            raise SystemExit(f"ffmpeg failed on {path}: {err.strip()[-400:]}")
        meta = {b: parse_meta(td / (b + ".txt")) for b in names}
    finally:
        shutil.rmtree(td, ignore_errors=True)

    I = re.findall(r"I:\s+(-?[\d.]+) LUFS", err)
    lra = re.findall(r"LRA:\s+(-?[\d.]+) LU", err)
    tp = re.findall(r"True peak:\s*\n\s*Peak:\s+(-?[\d.]+|-inf) dBFS", err)
    summary = {"file": str(path), "duration": round(dur, 3), "codec": st.get("codec_name"),
               "channels": st.get("channels"), "sample_rate": int(st.get("sample_rate") or 0),
               "integrated_lufs": num(I[-1]) if I else None, "lra_lu": num(lra[-1]) if lra else None,
               "true_peak_dbtp": num(tp[-1]) if tp else None, "window_s": window, "t0": round(off, 3)}
    if seek:
        summary["file_duration"] = round(fdur, 3)

    # EBU series (0.1 s frames)
    ebu = [(round(tt + off, 3), max(-70.0, num(d.get("lavfi.r128.M")) or -70.0), max(-70.0, num(d.get("lavfi.r128.S")) or -70.0))
           for tt, d in meta["ebu"]]
    # fine 20 ms frames (t, peak, rms) and their 100 ms aggregates; phase correlation per 100 ms
    fine = [(round(off + k * FINE_S, 3), num(d.get("lavfi.astats.Overall.Peak_level")), num(d.get("lavfi.astats.Overall.RMS_level")))
            for k, (_, d) in enumerate(meta["fine"])]
    deci = []
    for k in range(0, len(fine), 5):
        g = [x for x in fine[k:k + 5] if x[1] is not None and x[2] is not None]
        if g:
            e = sum(10 ** (x[2] / 10) for x in g) / len(g)
            deci.append((fine[k][0], max(x[1] for x in g), 10 * math.log10(e) if e > 1e-12 else -120.0))
    phase = [(round(off + k * 0.1, 3), num(d.get("lavfi.aphasemeter.phase"))) for k, (_, d) in enumerate(meta["phase"])]
    # per-window series
    W = int(math.ceil(dur / window - 1e-6)) if dur else len(meta["full"])
    def at(b, i, key):
        rows = meta[b]
        return num(rows[i][1].get(key)) if i < len(rows) else None
    win = []
    for i in range(W):
        t0 = round(off + i * window, 3)
        t1 = min(round(off + (i + 1) * window, 3), off + dur) if dur else t0 + window
        if t1 - t0 < 0.25 * window:
            continue
        pk, rms = at("full", i, "lavfi.astats.Overall.Peak_level"), at("full", i, "lavfi.astats.Overall.RMS_level")
        row = {"t": t0, "t_end": round(t1, 3), "peak": r1(pk), "rms": r1(rms),
               "crest": r1(pk - rms) if pk is not None and rms is not None and rms > -90 else None,
               "flat": num(meta["full"][i][1].get("lavfi.astats.Overall.Flat_factor")) if i < len(meta["full"]) else None,
               "peak_count": at("full", i, "lavfi.astats.Overall.Peak_count"),
               "tp": r1(at("tp", i, "lavfi.astats.Overall.Peak_level")),
               "mono_rms": r1(at("mono", i, "lavfi.astats.Overall.RMS_level"))}
        for b in BANDS:
            br = at(b, i, "lavfi.astats.Overall.RMS_level")
            row[b] = r1(br - rms) if br is not None and rms is not None and rms > -50 else None
        seg = [x for x in ebu if t0 <= x[0] < t1]
        row["M_max"] = r1(max(x[1] for x in seg)) if seg else None
        row["S"] = r1(seg[-1][2]) if seg else None
        row["floor"] = r1(pct([x[2] for x in deci if t0 <= x[0] < t1], 0.1))
        ph = [x[1] for x in phase if t0 <= x[0] < t1 and x[1] is not None]
        row["phase"] = round(sum(ph) / len(ph), 2) if ph else None
        win.append(row)
    return {"summary": summary, "windows": win, "ebu": ebu, "fine": fine, "deci": deci}


# ---------------------------------------------------------------- problem detection
def cause_at(win, t, momentary_only=False):
    """Likely cause of a level rise at t from band shares, crest and phase: window at t vs the 3 s before."""
    cur = [w for w in win if w["t"] <= t + 0.5 and w["t_end"] > t]
    prev = [w for w in win if t - 4.0 <= w["t"] < t - 0.5]
    if not cur or not prev:
        return "broadband level change"
    def d(k):
        a = [w[k] for w in cur if w[k] is not None]
        b = [w[k] for w in prev if w[k] is not None]
        return (max(a) - statistics.median(b)) if a and b else 0.0
    out = []
    if momentary_only and d("crest") >= 4:
        out.append("transient event (SFX, impact, clap?)")
    if d("low") >= 3:
        out.append("low-end entry (bass or kick, wind, rumble, handling?)")
    if d("presence") >= 3:
        out.append("2-5 kHz content (voice, bright SFX, cymbals: harshness?)")
    if d("air") >= 3:
        out.append("top-end entry (sibilance, hiss, cymbals?)")
    if d("lowmid") >= 3:
        out.append("low-mid build-up (stacked layers, boomy source?)")
    if not out:
        out.append("broadband level step (music entry, clip gain or an added layer?)")
    return "; ".join(out[:2])


def detect_context(m, I, lo, hi):
    """Local-context loudness and the edge/transient/floor/phase gate checks. Returns raw tuples."""
    win, ebu, fine, deci = m["windows"], m["ebu"], m.get("fine", []), m.get("deci", [])
    raw = []
    add = lambda *a: raw.append(a)
    # 1. local-context loudness: momentary (held 0.3 s) and short-term against the preceding seconds
    T = [x[0] for x in ebu]
    import bisect
    def base(i, series, span):
        a, b = bisect.bisect_left(T, T[i] - span[0]), bisect.bisect_left(T, T[i] - span[1])
        v = [series[j] for j in range(a, b)]
        return statistics.median(v) if len(v) >= 5 else None
    Mv, Sv = [x[1] for x in ebu], [x[2] for x in ebu]
    for i in range(len(ebu)):
        t = T[i]
        if t < lo + LOCAL_M_CONTEXT[0] + 0.4 or t > hi - 0.3:   # meters restart at a passage start: skip warm-up
            continue
        for name, series, span, hold in (("momentary", Mv, LOCAL_M_CONTEXT, LOCAL_HOLD), ("short-term", Sv, LOCAL_S_CONTEXT, 1)):
            if name == "short-term" and t < lo + LOCAL_S_CONTEXT[0] + 3.0:
                continue
            bl = base(i, series, span)
            if bl is None or bl < -60 or series[i] < -45:
                continue   # entries from near-silence are reported as hard entries / abrupt rises
            rise = min(series[j] for j in range(i, min(i + hold, len(series)))) - bl
            if rise >= LOCAL_NOTICE_LU:
                lvl = "investigate" if rise >= LOCAL_INVESTIGATE_LU else "notice"
                c = cause_at(win, t, momentary_only=(name == "momentary"))
                add("local loudness rise", "medium" if lvl == "investigate" else "low", round(t, 1), round(t + 0.1, 1), r1(rise),
                    f"{lvl}: {name} {series[i]:.1f} LUFS, {rise:+.1f} LU over the preceding median {bl:.1f}" +
                    (f" ({series[i] - I:+.1f} LU vs integrated)" if I is not None else "") + f"; likely: {c}")
    # 2. digital silence, abrupt cut-offs and hard entries (20 ms frames)
    r = [x[2] if x[2] is not None else -120.0 for x in fine]
    run = None
    for k in range(len(fine) + 1):
        z = k < len(fine) and lo + 0.5 <= fine[k][0] <= hi - 0.5 and r[k] <= DIGITAL_SILENCE_DB
        if z and run is None:
            run = k
        elif not z and run is not None:
            if (k - run) * FINE_S >= DIGITAL_SILENCE_MIN_S:
                add("digital silence", "medium", fine[run][0], round(fine[k - 1][0] + FINE_S, 2), round((k - run) * FINE_S, 2),
                    f"digital zero for {(k - run) * FINE_S:.2f} s (no room tone): accidental gap?")
            run = None
    for k in range(2, len(fine) - 6):
        t = fine[k][0]
        if not lo + 0.2 <= t <= hi - 0.2:
            continue
        drop = r[k - 1] - min(r[k], r[k + 1])
        if r[k - 1] >= CUTOFF_FROM_DB and drop >= CUTOFF_DROP_DB and max(r[k + 1:k + 6]) <= r[k - 1] - 20:
            to_zero = min(r[k], r[k + 1]) <= DIGITAL_SILENCE_DB
            add("abrupt cut-off (no fade-out?)", "medium" if to_zero else "low", t, round(t + 0.1, 2), r1(-drop),
                f"level falls {drop:.0f} dB within 40 ms (from {r[k - 1]:.0f} dBFS{' to digital zero' if to_zero else ''})")
        if max(r[k - 2], r[k - 1]) <= ENTRY_FROM_DB and max(r[k], r[k + 1]) >= ENTRY_TO_DB:
            add("hard entry (no fade-in?)", "low", t, round(t + 0.1, 2), r1(max(r[k], r[k + 1]) - r[k - 1]),
                f"from {r[k - 1]:.0f} to {max(r[k], r[k + 1]):.0f} dBFS within 40 ms")
    # 3. transient peaks against their context (100 ms peak vs median 100 ms RMS of the previous 3 s)
    DT = [x[0] for x in deci]
    for k, (t, pk, _) in enumerate(deci):
        if t < lo + 1.0 or t > hi - 0.2 or pk is None or pk < TRANSIENT_MIN_PEAK:
            continue
        a = bisect.bisect_left(DT, t - 3.0)
        ctx = [x[2] for x in deci[a:max(a, k - 1)]]
        if len(ctx) < 10:
            continue
        c = statistics.median(ctx)
        if c <= -70:
            continue
        d = pk - c
        if d >= TRANSIENT_DB[0]:
            add("transient spike vs context", "medium" if d >= TRANSIENT_DB[1] else "low", t, round(t + 0.1, 1), r1(d),
                f"peak {pk:.1f} dBFS, {d:.0f} dB above the surrounding RMS ({c:.0f} dBFS)")
    # 4. noise-floor steps (2 s before vs 2 s after), steady or with a loudness change
    for w in win:
        t = w["t"]
        if t < lo + 2.0 or t > hi - 2.0:
            continue
        fa = pct([x[2] for x in deci if t - 2.0 <= x[0] < t], 0.1)
        fb = pct([x[2] for x in deci if t <= x[0] < t + 2.0], 0.1)
        if fa is None or fb is None or min(fa, fb) <= -80 or max(fa, fb) <= -60:
            continue
        d = fb - fa
        if abs(d) >= FLOOR_STEP_DB[0]:
            sa = [x[1] for x in ebu if t - 2.0 <= x[0] < t]          # momentary: the short-term meter lags 3 s
            sb = [x[1] for x in ebu if t + 0.4 <= x[0] < t + 2.0]
            moved = sa and sb and abs(statistics.median(sb) - statistics.median(sa)) >= 4
            sev = "low" if moved or abs(d) < FLOOR_STEP_DB[1] else "medium"
            add("noise-floor step", sev, round(t - 0.5, 1), round(t + 0.5, 1), r1(d),
                f"floor {fa:.0f} -> {fb:.0f} dBFS ({d:+.0f} dB)" + (" with a loudness change: scene change, confirm intended" if moved
                                                                    else " under steady loudness: bed or room-tone discontinuity?"))
    # 5. negative phase correlation
    for w in win:
        if w["phase"] is not None and w["rms"] is not None and w["rms"] > -50 and w["phase"] < PHASE_NEG[0]:
            add("negative phase correlation", "high" if w["phase"] < PHASE_NEG[1] else "medium", w["t"], w["t_end"], w["phase"],
                f"mean L/R correlation {w['phase']:+.2f} (mono listeners lose this)")
    return raw


def detect(m, target, tp_limit, rng=None):
    s, win, ebu = m["summary"], m["windows"], m["ebu"]
    I, dur = s["integrated_lufs"], s["duration"]
    lo, hi = s.get("t0", 0.0), s.get("t0", 0.0) + dur      # programme (or measured passage) bounds
    passage = "file_duration" in s
    raw = []  # (kind, severity, t0, t1, value, detail)
    add = lambda *a: raw.append(a)
    med = {b: statistics.median([w[b] for w in win if w[b] is not None]) if any(w[b] is not None for w in win) else None
           for b in BANDS}
    for w in win:
        t0, t1 = w["t"], w["t_end"]
        if w["tp"] is not None and w["tp"] > tp_limit:
            add("true peak over limit", "high", t0, t1, w["tp"], f"about {w['tp']:+.1f} dBTP (limit {tp_limit:g})")
        if w["peak"] is not None and w["peak"] >= CLIP_DBFS and ((w["peak_count"] or 0) >= 2 or (w["flat"] or 0) > 0):
            add("clipping", "high", t0, t1, w["peak"], f"sample peak {w['peak']:+.2f} dBFS, {int(w['peak_count'] or 0)} samples at peak")
        elif w["peak"] is not None and w["peak"] >= NEAR_FS_DBFS:
            add("near full scale", "medium", t0, t1, w["peak"], f"sample peak {w['peak']:+.2f} dBFS")
        if I is not None and w["M_max"] is not None and w["M_max"] >= I + SPIKE_LU:
            add("loudness spike", "medium", t0, t1, w["M_max"], f"momentary {w['M_max']:.1f} LUFS, {w['M_max'] - I:+.1f} LU above integrated")
        loud = I is not None and w["S"] is not None and w["S"] >= I - 2
        if loud and w["crest"] is not None and w["crest"] <= CREST_DENSE:
            add("dense / over-compressed", "medium", t0, t1, w["crest"], f"crest {w['crest']:.1f} dB while short-term {w['S']:.1f} LUFS")
        audible = I is not None and w["S"] is not None and w["S"] >= I - 6
        for b in BANDS:
            v = w[b]
            if v is None or not audible:
                continue
            hit_abs, hit_rel = v >= SHARE_ABS[b], med[b] is not None and v >= med[b] + SHARE_REL[b]
            if hit_abs or hit_rel:
                if b in SHARE_HIGH and v >= SHARE_HIGH[b]:
                    sev = "high"
                elif (hit_abs and hit_rel) or (hit_abs and b in ("presence", "air")):
                    sev = "medium"
                else:
                    sev = "low"
                kind = {"low": "low-end build-up", "lowmid": "low-mid build-up", "presence": "presence build-up (harshness?)",
                        "air": "top-end build-up (sibilance/hiss?)"}[b]
                add(kind, sev, t0, t1, v, f"{BANDS[b][1]} at {v:+.1f} dB of the full band (file median {med[b]:+.1f})")
        if w["mono_rms"] is not None and w["rms"] is not None and w["rms"] > -50 and w["rms"] - w["mono_rms"] >= MONO_DROP_DB:
            add("mono fold-down loss", "high" if w["rms"] - w["mono_rms"] >= 10 else "medium", t0, t1, r1(w["rms"] - w["mono_rms"]),
                f"mono sum {w['rms'] - w['mono_rms']:.1f} dB quieter than stereo (phase cancellation)")
    # abrupt jumps from the 0.1 s EBU series
    S = {round(t, 1): sv for t, _, sv in ebu}
    M = {round(t, 1): mv for t, mv, _ in ebu}
    run = None  # near-digital silence: momentary below SILENCE_LUFS for >= 0.5 s inside the programme
    for t in sorted(M) + [None]:
        quiet = t is not None and lo + 1.0 <= t <= hi - 1.0 and M[t] < SILENCE_LUFS
        if quiet and run is None:
            run = [t, t]
        elif quiet:
            run[1] = t
        elif run is not None:
            if run[1] - run[0] >= 0.5:
                add("near-digital silence", "medium", run[0], round(run[1] + 0.1, 1), SILENCE_LUFS,
                    f"momentary below {SILENCE_LUFS:g} LUFS for {run[1] - run[0] + 0.1:.1f} s: dropout or unnatural silence? (room tone keeps a place alive)")
            run = None
    for t in sorted(S):
        if t >= lo + 3.0 and t <= hi - 0.5 and round(t - 1.0, 1) in S:
            d = S[t] - S[round(t - 1.0, 1)]
            if d >= JUMP_S_LU and S[t] > -40 and S[round(t - 1.0, 1)] > -60:
                add("abrupt rise (short-term)", "medium", round(t - 1.0, 1), t, r1(d), f"short-term {d:+.1f} LU within 1 s, to {S[t]:.1f} LUFS")
            elif -d >= DROP_S_LU and S[round(t - 1.0, 1)] > -40:
                add("abrupt drop (short-term)", "low", round(t - 1.0, 1), t, r1(d), f"short-term {d:+.1f} LU within 1 s (hard cut or designed break?)")
        if t >= lo + 0.8 and t <= hi - 0.3 and round(t - 0.4, 1) in M and I is not None:
            d = M[t] - M[round(t - 0.4, 1)]
            if d >= JUMP_M_LU and M[t] > I - 10:
                add("abrupt rise (momentary)", "medium", round(t - 0.4, 1), t, r1(d), f"momentary {d:+.1f} LU within 0.4 s, to {M[t]:.1f} LUFS")
    raw += detect_context(m, I, lo, hi)
    # whole-file notes
    whole = []
    if passage:   # a passage: whole-file loudness rules do not apply
        return merge(raw), whole, med
    if s["true_peak_dbtp"] is not None and s["true_peak_dbtp"] > tp_limit:
        after = s["true_peak_dbtp"] + (target - I) if I is not None else None
        hint = (f"; the gain change to {target:g} LUFS alone would bring it to {after:+.1f} dBTP"
                if after is not None and I > target else "")
        whole.append(("true peak over limit", "high", f"{s['true_peak_dbtp']:+.1f} dBTP, limit {tp_limit:g}{hint}"))
    if I is not None:
        d = I - target
        lo_r, hi_r = rng if rng else (target - 1.0, target + 1.0)
        if not lo_r - 0.05 <= I <= hi_r + 0.05:
            whole.append(("integrated loudness off target", "low",
                          f"{I:.1f} LUFS, {d:+.1f} LU from {target:g} (accepted {lo_r:g} to {hi_r:g}): apply a gain change last, not a limiter push"))
        if s["true_peak_dbtp"] is not None and s["true_peak_dbtp"] - I < 9:
            whole.append(("low peak-to-loudness ratio", "medium",
                          f"PLR {s['true_peak_dbtp'] - I:.1f} dB (< 9): heavily limited overall?"))
    if s["lra_lu"] is not None and dur >= 60 and s["lra_lu"] < 4:
        whole.append(("narrow loudness range", "medium", f"LRA {s['lra_lu']:.1f} LU over {dur:.0f} s: little dynamic contrast"))
    elif s["lra_lu"] is not None and s["lra_lu"] > 15:
        whole.append(("very wide loudness range", "low", f"LRA {s['lra_lu']:.1f} LU: quiet passages may be lost on a phone"))
    return merge(raw), whole, med


def merge(raw, gap=2.0, event_gap=0.15):
    """join flags of the same kind into ranges (window flags within `gap` s, abrupt events only when
    touching); keep the worst value"""
    order = {"high": 0, "medium": 1, "low": 2}
    out = []
    for kind, sev, t0, t1, val, det in sorted(raw, key=lambda r: (r[0], r[2])):
        last = out[-1] if out else None
        g = event_gap if kind.startswith(("abrupt", "hard entry")) else 1.0 if kind.startswith(("local", "transient")) else gap
        if last and last["kind"] == kind and t0 <= last["t_end"] + g:
            last["t_end"] = max(last["t_end"], t1)
            if order[sev] < order[last["severity"]]:
                last["severity"] = sev
            worse = False
            if val is not None and last["value"] is not None:
                if kind.startswith(("abrupt", "noise-floor")):
                    worse = abs(val) > abs(last["value"])
                elif kind.startswith(("dense", "negative phase", "masking")):   # lower is worse
                    worse = val < last["value"]
                else:
                    worse = val > last["value"]
            if worse:
                last["value"], last["detail"] = val, det
        else:
            out.append({"t": round(t0, 1), "t_end": round(t1, 1), "kind": kind, "severity": sev, "value": val, "detail": det})
    for p in out:
        c, f, k = KIND_INFO.get(p["kind"], ("", "", "judgement"))
        p["cause"] = p["detail"].split("likely: ", 1)[1] if "likely: " in p["detail"] else c
        p["fix"], p["class"] = f, k
    return sorted(out, key=lambda p: (p["t"], order[p["severity"]]))


def mmss(t):
    return f"{int(t // 60)}:{t % 60:04.1f}"


# ---------------------------------------------------------------- reports
def series(m, step=1.0):
    return {"t": [w["t"] for w in m["windows"]],
            "S": [w["S"] for w in m["windows"]], "M_max": [w["M_max"] for w in m["windows"]],
            "crest_db": [w["crest"] for w in m["windows"]], "true_peak": [w["tp"] for w in m["windows"]],
            **{f"band_{b}": [w[b] for w in m["windows"]] for b in BANDS}}


def report(m, problems, whole, med, target, tp_limit, out, label, extra=None):
    s = m["summary"]
    stem = label or Path(s["file"]).stem
    cap = 30
    by_kind = {}
    for p in problems:
        by_kind.setdefault(p["kind"], []).append(p)
    shown = [p for k, ps in by_kind.items() for p in ps[:cap]]
    shown.sort(key=lambda p: p["t"])
    hidden = {k: len(ps) - cap for k, ps in by_kind.items() if len(ps) > cap}
    crest = [w["crest"] for w in m["windows"] if w["crest"] is not None]
    js = {"tool": "audio_qa.py", "summary": s, "target_lufs": target, "tp_limit_dbtp": tp_limit,
          "band_medians_db": {b: r1(v) for b, v in med.items()},
          "crest_median_db": r1(statistics.median(crest)) if crest else None,
          "whole_file": [{"kind": k, "severity": v, "detail": d} for k, v, d in whole],
          "problems": problems, "series_1s": series(m),
          "note": "Measurements, not listening. Every flag needs a human ear; designed hits and silences can be right."}
    if extra:
        js.update(extra)
    out.mkdir(parents=True, exist_ok=True)
    jp, mp = out / f"{stem}.audio-qa.json", out / f"{stem}.audio-qa.md"
    jp.write_text(json.dumps(js, separators=(",", ":")))
    I, tp, lra = s["integrated_lufs"], s["true_peak_dbtp"], s["lra_lu"]
    nh = sum(p["severity"] == "high" for p in problems) + sum(w[1] == "high" for w in whole)
    L = [f"# Audio QA: {Path(s['file']).name}", "",
         "Measurements only. Nobody listened; every item below is a candidate for a human ear.", "",
         (f"- Passage plus context {mmss(s['t0'])}–{mmss(s['t0'] + s['duration'])}: integrated {I} LUFS, LRA {lra} LU, true peak **{tp} dBTP** "
          f"(limit {tp_limit:g}); whole-file loudness targets do not apply to a passage" if "file_duration" in s else
          f"- Integrated **{I} LUFS** (target {target:g}), LRA **{lra} LU**, true peak **{tp} dBTP** (limit {tp_limit:g})"),
         f"- Duration {s['duration']} s, {s['channels']} ch, {s['sample_rate']} Hz; window {s['window_s']} s; times ±0.5 s",
         f"- Crest median {js['crest_median_db']} dB; band medians (dB of full band): " +
         ", ".join(f"{b} {r1(v)}" for b, v in med.items()),
         f"- Problems: {len(problems)} ranges ({nh} high; "
         f"{sum(p.get('class') == 'technical' for p in problems)} technical, the rest need judgement)", ""]
    if extra and extra.get("passage"):
        ps = extra["passage"]
        L += [f"## Passage {mmss(ps['start'])}–{mmss(ps['end'])} in context", "",
              "| | Loudness (M energy mean) | M max | S max | True peak | Floor | Crest | Presence | Low |", "|---|---|---|---|---|---|---|---|---|"]
        for k in ("before", "passage", "after"):
            v = ps.get(k)
            if v:
                L.append(f"| {k} | {v['loud']} | {v['M_max']} | {v['S_max']} | {v['tp']} | {v['floor']} | {v['crest']} | {v['presence']} | {v['low']} |")
        L += ["", "Passage minus before: " + ", ".join(f"{k} {v:+.1f}" for k, v in (ps.get("delta_vs_before") or {}).items() if v is not None), ""]
    if whole:
        L += ["## Whole file", ""] + [f"- **{v}** {k}: {d}" for k, v, d in whole] + [""]
    L += ["## Timestamped problems", "", "| Time | Severity | Problem | Detail | Likely cause → correction | Class |", "|---|---|---|---|---|---|"]
    L += [f"| {mmss(p['t'])}–{mmss(p['t_end'])} | {p['severity']} | {p['kind']} | {p['detail']} | {p.get('cause', '')} → {p.get('fix', '')} | {p.get('class', '')} |"
          for p in shown]
    if not shown:
        L.append("| — | — | none flagged | — | — | — |")
    if hidden:
        L += ["", "Not shown (see JSON): " + ", ".join(f"{k} +{n}" for k, n in hidden.items())]
    L += ["", "Fix each item at its source (clip gain, EQ, de-ess, automation, fades) before any master gain; "
          "mark an item `designed` with its reason if it is intended."]
    mp.write_text("\n".join(L) + "\n")
    return js, mp, jp, nh


# ---------------------------------------------------------------- passage, stems, feedback
def span_stats(m, t0, t1):
    """Level, peaks, floor, crest and band shares of [t0, t1) from a measurement."""
    if t1 - t0 < 0.3:
        return None
    ebu = [x for x in m["ebu"] if t0 <= x[0] < t1]
    ws = [w for w in m["windows"] if w["t_end"] > t0 and w["t"] < t1]
    deci = [x for x in m.get("deci", []) if t0 <= x[0] < t1]
    if not ebu or not ws:
        return None
    med = lambda k: r1(statistics.median([w[k] for w in ws if w[k] is not None])) if any(w[k] is not None for w in ws) else None
    rms_med = statistics.median([x[2] for x in deci]) if deci else None
    d = {"t": round(t0, 2), "t_end": round(t1, 2), "loud": r1(db_mean([x[1] for x in ebu if x[1] > -70])),
         "M_max": r1(max(x[1] for x in ebu)), "S_max": r1(max(x[2] for x in ebu)),
         "tp": r1(max((w["tp"] for w in ws if w["tp"] is not None), default=None) if any(w["tp"] is not None for w in ws) else None),
         "floor": r1(pct([x[2] for x in deci], 0.1)), "crest": med("crest"),
         "transient_db": r1(max(x[1] for x in deci) - rms_med) if deci and rms_med is not None and rms_med > -90 else None,
         "phase_min": min((w["phase"] for w in ws if w["phase"] is not None), default=None)}
    for b in BANDS:
        d[b] = med(b)
    return d


def passage_relation(m, start, end, ctx):
    lo, hi = m["summary"]["t0"], m["summary"]["t0"] + m["summary"]["duration"]
    rel = {"start": start, "end": end, "context_s": ctx,
           "before": span_stats(m, max(lo, start - ctx), start), "passage": span_stats(m, start, end),
           "after": span_stats(m, end, min(hi, end + ctx))}
    for side in ("before", "after"):
        a, b = rel["passage"], rel[side]
        rel[f"delta_vs_{side}"] = ({k: r1(a[k] - b[k]) for k in ("loud", "M_max", "S_max", "tp", "floor", "crest", "transient_db", *BANDS)
                                    if a.get(k) is not None and b.get(k) is not None} if a and b else None)
    return rel


def stems_masking(stem_dir, ss=None, t=None, step=0.5):
    """Voice-band (300-3400 Hz) energy of DIA/LOC stems against the sum of the other stems, per 0.5 s."""
    stems = sorted([*Path(stem_dir).glob("*.wav"), *Path(stem_dir).glob("*.flac")])
    fg = [p for p in stems if re.search(r"DIA|LOC", p.stem.upper())]
    bg = [p for p in stems if p not in fg]
    if not fg or not bg:
        return [], {"note": f"--stems needs DIA/LOC stems and others in {stem_dir}; found {[p.name for p in stems]}"}
    off = float(ss or 0.0)
    def band_series(p):
        seek = ["-ss", f"{off:.3f}"] + (["-t", f"{t:.3f}"] if t is not None else []) if (ss is not None or t is not None) else []
        rc, o, e = sh(["ffmpeg", "-nostdin", "-v", "error"] + seek + ["-i", str(p), "-af",
                      f"aresample={SR},{VOICE_BAND},asetnsamples=n={int(step * SR)}:p=0,astats=metadata=1:reset=1:"
                      "measure_perchannel=none:measure_overall=RMS_level,ametadata=mode=print:file=-", "-f", "null", "-"])
        return [num(d.get("lavfi.astats.Overall.RMS_level")) or -120.0 for _, d in parse_meta_text(o)]
    def psum(seriess):
        n = max(len(x) for x in seriess)
        return [10 * math.log10(sum(10 ** ((x[i] if i < len(x) else -120) / 10) for x in seriess) + 1e-15) for i in range(n)]
    F, B = psum([band_series(p) for p in fg]), psum([band_series(p) for p in bg])
    raw = []
    for i in range(min(len(F), len(B))):
        if F[i] > MASK_ACTIVE_DB:
            margin = F[i] - B[i]
            if margin < MASK_MARGIN_LU:
                sev = "high" if margin < 0 else "medium" if margin < 3 else "low"
                raw.append(("masking (voice band)", sev, round(off + i * step, 2), round(off + (i + 1) * step, 2), r1(margin),
                            f"voice band of {'+'.join(p.stem for p in fg)} leads the others by only {margin:+.1f} dB (want >= {MASK_MARGIN_LU:g})"))
    # keep runs of at least 1 s
    keep, run = [], []
    for x in raw + [None]:
        if x and run and abs(x[2] - run[-1][3]) < 1e-6:
            run.append(x); continue
        if len(run) * step >= 1.0:
            keep += run
        run = [x] if x else []
    return keep, {"foreground": [p.name for p in fg], "others": [p.name for p in bg], "step_s": step}


def parse_meta_text(txt):
    out, cur = [], None
    for line in txt.splitlines():
        mm = re.search(r"pts_time:(\S+)", line)
        if mm:
            cur = (float(mm.group(1)), {}); out.append(cur)
        elif "=" in line and cur is not None:
            k, _, v = line.partition("="); cur[1][k.strip()] = v.strip()
    return out


FEEDBACK_WORDS = {"painful": "too loud/painful", "hurt": "too loud/painful", "too loud": "too loud/painful", "loud": "too loud/painful",
                  "harsh": "harsh", "piercing": "harsh", "bright": "harsh", "distract": "distracting", "too quiet": "too quiet",
                  "quiet": "too quiet", "can't hear": "too quiet", "choppy": "choppy", "abrupt": "choppy", "jump": "choppy",
                  "unnatural": "unnatural", "fake": "unnatural", "muddy": "muddy", "boomy": "muddy", "busy": "busy",
                  "love": "positive", "perfect": "positive", "beautiful": "positive", "good": "positive"}


def feedback_home():
    return data_home()


def feedback(argv):
    ap = argparse.ArgumentParser(prog="audio_qa.py feedback", description="Measure a passage the director commented on, "
                                 "against its surroundings, and append the record to listening-feedback.jsonl.")
    ap.add_argument("file"); ap.add_argument("--start", type=float, required=True); ap.add_argument("--end", type=float, required=True)
    ap.add_argument("--note", required=True, help="The director's words, verbatim")
    ap.add_argument("--context", type=float, default=8.0); ap.add_argument("--project", default=None)
    ap.add_argument("--version", default=None, help="film/version label, e.g. 'Trip YT v03'")
    ap.add_argument("--log", default=None, help="default ~/.splice87/listening-feedback.jsonl (FILM_EDITOR_HOME overrides)")
    a = ap.parse_args(argv)
    f = Path(a.file)
    if not f.is_file() or a.end <= a.start:
        sys.exit("feedback needs an existing local FILE and --end > --start")
    ss = max(0.0, a.start - a.context)
    m = measure(f, 1.0, ss=ss, t=(a.end + a.context) - ss)
    probs, _, _ = detect(m, -16.0, -2.0)
    rel = passage_relation(m, a.start, a.end, a.context)
    low = a.note.lower()
    cats = sorted({v for k, v in FEEDBACK_WORDS.items() if k in low})
    st = f.stat()
    rec = {"recorded": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "note": a.note, "categories": cats,
           "file": str(f.resolve()), "size": st.st_size, "mtime": int(st.st_mtime), "version": a.version,
           "project": str(Path(a.project).resolve()) if a.project else None, "start": a.start, "end": a.end,
           "integrated_context_lufs": m["summary"]["integrated_lufs"], **{k: rel[k] for k in rel if k not in ("start", "end")},
           "flags_in_passage": [{k: p[k] for k in ("t", "t_end", "kind", "severity", "detail")} for p in probs
                                if p["t"] < a.end and p["t_end"] > a.start],
           "evidence": "measured with audio_qa.py; nobody but the director listened",
           "interpretation": None}
    log = Path(a.log) if a.log else feedback_home() / "listening-feedback.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
    p, d = rel["passage"] or {}, rel.get("delta_vs_before") or {}
    print(f"feedback appended to {log}: {a.start:g}-{a.end:g} s '{a.note}' {cats}")
    print(f"  passage loud {p.get('loud')} LUFS (M max {p.get('M_max')}, TP {p.get('tp')}); vs before: " +
          ", ".join(f"{k} {v:+.1f}" for k, v in d.items()))
    print(f"  {len(rec['flags_in_passage'])} flags in the passage. Write the interpretation into the record's "
          "'interpretation' field or sonic-profile.md only once a pattern repeats (references/audio-aware-editing.md).")
    return rec


# ---------------------------------------------------------------- streamed mix measurement
def db_to_lin(db):
    """A limiter ceiling in dBFS as alimiter's linear limit (its range is 0.0625..1, about -24..0 dBFS)."""
    return min(1.0, max(0.0625, 10 ** (float(db) / 20)))


def mix_filtergraph(sources, master=None, keep=False):
    """One filtergraph: per source aresample/stereo, volume, optional sample-peak limiter, adelay; amix with no
    normalisation (placing every source at 0 dB sums them as a console would); master gain and limiter; ebur128
    with true peak. With keep, each processed source and the mix are split off for 16-bit FLAC outputs.
    Returns (graph, [output labels to keep])."""
    master = master or {}
    parts, mixin, kept = [], [], []
    for i, s in enumerate(sources):
        # a mono source is upmixed with ffmpeg's -3 dB centre law; mono_dup puts it at full level in both channels
        upmix = "pan=stereo|c0=c0|c1=c0" if s.get("mono_dup") else "aformat=channel_layouts=stereo"
        chain = [f"aresample={SR}", upmix, "aformat=sample_fmts=fltp:channel_layouts=stereo",
                 f"volume={float(s.get('gain_db', 0.0)):.3f}dB"]
        if s.get("limit_db") is not None:
            chain.append(f"alimiter=limit={db_to_lin(s['limit_db']):.5f}:level=disabled")
        off = float(s.get("offset_s", 0.0))
        if off < 0:
            raise ValueError(f"source {i}: offset_s must be >= 0 (trim the source with start_s instead)")
        if off > 0:
            chain.append(f"adelay=delays={round(off * 1000)}:all=1")
        if keep:
            parts.append(f"[{i}:a:0]{','.join(chain)},asplit=2[s{i}][k{i}]")
            kept.append(f"k{i}")
        else:
            parts.append(f"[{i}:a:0]{','.join(chain)}[s{i}]")
        mixin.append(f"[s{i}]")
    n = len(sources)
    mix = f"amix=inputs={n}:normalize=0:duration=longest:dropout_transition=0" if n > 1 else "anull"
    tail = [mix]
    if master.get("gain_db"):
        tail.append(f"volume={float(master['gain_db']):.3f}dB")
    if master.get("limit_db") is not None:
        tail.append(f"alimiter=limit={db_to_lin(master['limit_db']):.5f}:level=disabled")
    if keep:
        parts.append(f"{''.join(mixin)}{','.join(tail)},asplit=2[m][kmix]")
        kept.append("kmix")
        parts.append("[m]ebur128=peak=true[out]")
    else:
        parts.append(f"{''.join(mixin)}{','.join(tail)},ebur128=peak=true[out]")
    return ";".join(parts), kept


def parse_ebur128_summary(err):
    """Parse the final integrated loudness and true peak, retaining -inf for digital silence."""
    _, marker, summary = err.rpartition("Summary:")
    if not marker:
        return None
    level = r"(-?\d+(?:\.\d+)?|-inf)"
    i = re.search(rf"^[ \t]*I:[ \t]+{level} LUFS[ \t]*$", summary, re.MULTILINE)
    lra = re.search(r"^[ \t]*LRA:[ \t]+(-?\d+(?:\.\d+)?) LU[ \t]*$", summary, re.MULTILINE)
    tp = re.search(rf"^[ \t]*True peak:[ \t]*\n[ \t]*Peak:[ \t]+{level} dBFS[ \t]*$", summary, re.MULTILINE)
    if not i or not tp:
        return None
    return {"I": float(i[1]), "LRA": float(lra[1]) if lra else None, "TP": float(tp[1])}


def audio_measurement_error(returncode, stderr):
    """Find failures in a whole-stream FFmpeg measurement run with -loglevel level+info."""
    # Some demuxers log errors (for example, premature Matroska EOF) and still exit 0.
    diagnostic = re.search(r"^(?:\[[^\]\r\n]+ @ [^\]\r\n]+\] )?\[(?:error|fatal|panic)\] ([^\r\n]+)",
                           stderr, re.MULTILINE)
    if diagnostic:
        return f"FFmpeg audio analysis failed (exit {returncode}). {diagnostic[1].strip()[:200]}"
    if returncode:
        return f"FFmpeg exited {returncode} during audio analysis"
    summaries = re.findall(r"^(?:\[Parsed_ebur128_[^\]\r\n]+\] )?(?:\[info\] )?Summary:[ \t]*$",
                           stderr, re.MULTILINE)
    if len(summaries) > 1:
        return "FFmpeg produced multiple EBU R128 summaries. No single measurement covers the full audio stream."
    return None


def measure_mix(sources, master=None, duration=None, keep_stems=None):
    """Integrated loudness (LUFS), loudness range (LU) and true peak (dBTP) of a MIX of several sources, in one
    streaming ffmpeg pass that writes nothing (... amix ... ebur128=peak=true -f null -). No stems, no intermediate
    WAVs.

    sources: [{"path", "gain_db": 0, "offset_s": 0 (position on the mix timeline), "start_s": 0 (trim into the
    source), "duration_s": None, "limit_db": None (per-source sample-peak limiter ceiling, dBFS), "label",
    "mono_dup": False (a mono source at full level in both channels instead of ffmpeg's -3 dB upmix)}].
    master: {"gain_db": 0, "limit_db": None}. duration: cut the mix at this many seconds.
    keep_stems: a folder; then the same pass also writes each processed source and the mix as 16-bit FLAC
    (stem-NN-<label>.flac, mix.flac): opt-in, for listening or audio_qa.py --stems."""
    if not sources:
        raise ValueError("measure_mix needs at least one source")
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-nostats"]
    for i, s in enumerate(sources):
        if not Path(s["path"]).is_file():
            raise FileNotFoundError(f"source {i}: no such file: {s['path']}")
        if s.get("start_s"):
            cmd += ["-ss", f"{float(s['start_s']):.3f}"]
        if s.get("duration_s"):
            cmd += ["-t", f"{float(s['duration_s']):.3f}"]
        cmd += ["-i", str(s["path"])]
    graph, kept = mix_filtergraph(sources, master, keep=bool(keep_stems))
    cmd += ["-filter_complex", graph]
    limit = ["-t", f"{float(duration):.3f}"] if duration else []
    stems = []
    if keep_stems:
        out = Path(keep_stems)
        out.mkdir(parents=True, exist_ok=True)
        for lab in kept:
            if lab == "kmix":
                path = out / "mix.flac"
            else:
                i = int(lab[1:])
                name = re.sub(r"[^A-Za-z0-9._-]+", "-", str(sources[i].get("label") or Path(sources[i]["path"]).stem))
                path = out / f"stem-{i + 1:02d}-{name}.flac"
            cmd += ["-map", f"[{lab}]", *limit, "-c:a", "flac", "-sample_fmt", "s16", "-y", str(path)]
            stems.append(str(path))
    cmd += ["-map", "[out]", *limit, "-f", "null", "-"]
    rc, _, err = sh(cmd)
    res = parse_ebur128_summary(err)
    if rc != 0 or res is None or res["LRA"] is None:
        raise RuntimeError(f"mix measurement failed (ffmpeg exit {rc}): {err.strip()[-400:]}")
    for metric in ("I", "TP"):
        if res[metric] == -math.inf:
            res[metric] = -120.0
    res.update(sources=len(sources), stems=stems)
    return res


class _SourceArg(argparse.Action):
    """--source PATH starts a source; --gain/--offset/--start/--dur/--limit/--label after it set that source's."""
    KEY = {"--gain": "gain_db", "--offset": "offset_s", "--start": "start_s", "--dur": "duration_s",
           "--limit": "limit_db", "--label": "label"}

    def __call__(self, parser, ns, value, option):
        srcs = getattr(ns, "sources", None) or []
        if option == "--source":
            srcs.append({"path": value})
        elif not srcs:
            parser.error(f"{option} must follow a --source")
        else:
            try:
                srcs[-1][self.KEY[option]] = value if option == "--label" else float(value)
            except ValueError:
                parser.error(f"{option} needs a number, not {value!r}")
        ns.sources = srcs


def mix_cli(argv):
    ap = argparse.ArgumentParser(prog="audio_qa.py mix", description="Measure integrated LUFS, LRA and true peak of a "
                                 "mix of several sources in one streaming pass, without writing stems or intermediates.")
    for opt in ("--source", "--gain", "--offset", "--start", "--dur", "--limit", "--label"):
        ap.add_argument(opt, action=_SourceArg, dest="sources", metavar="PATH" if opt == "--source" else "V")
    ap.add_argument("--spec", help='JSON: {"sources": [...], "master": {...}} or {"variants": [{"name", "sources", '
                    '"master"}, ...]}; source keys path, gain_db, offset_s, start_s, duration_s, limit_db, label, mono_dup')
    ap.add_argument("--master-gain", type=float)
    ap.add_argument("--master-limit", type=float, help="master limiter ceiling, dBFS")
    ap.add_argument("--duration", type=float)
    ap.add_argument("--keep-stems", metavar="DIR", help="also write 16-bit FLAC stems and the mix (opt-in; one "
                    "subfolder per variant). Put DIR in a scratch.py job folder unless the stems are deliverables")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    master = {k: v for k, v in (("gain_db", a.master_gain), ("limit_db", a.master_limit)) if v is not None}
    if a.spec:
        spec = json.loads(Path(a.spec).read_text())
        base = Path(a.spec).resolve().parent
        variants = spec.get("variants") or [{"name": spec.get("name", "mix"), "sources": spec.get("sources"),
                                             "master": spec.get("master")}]
        for v in variants:
            for s in v.get("sources") or []:
                s["path"] = str(base / Path(s["path"]).expanduser())
    elif getattr(a, "sources", None):
        variants = [{"name": "mix", "sources": a.sources}]
    else:
        ap.error("give --source PATH ... or --spec FILE")
    if a.keep_stems:
        import storage
        storage.gate_or_exit(a.keep_stems, "render")
    results = []
    for k, v in enumerate(variants):
        name = str(v.get("name") or f"variant-{k + 1}")
        keep = None
        if a.keep_stems:
            keep = Path(a.keep_stems) / re.sub(r"[^A-Za-z0-9._-]+", "-", name) if len(variants) > 1 else Path(a.keep_stems)
        try:
            r = measure_mix(v["sources"], dict(v.get("master") or {}, **master), a.duration, keep)
        except (ValueError, FileNotFoundError, RuntimeError) as e:
            sys.exit(f"{name}: {e}")
        results.append(dict(r, name=name))
        if not a.json:
            print(f"{name}: I {r['I']} LUFS, LRA {r['LRA']} LU, TP {r['TP']} dBTP ({r['sources']} sources; "
                  + (f"{len(r['stems'])} FLAC files in {keep})" if r["stems"] else "nothing written)"))
    if a.json:
        print(json.dumps(results, indent=2))
    return results


# ---------------------------------------------------------------- compare
def load_sections(path, dur, length):
    if path:
        raw = json.loads(Path(path).read_text())
        out = []
        for x in raw:
            if isinstance(x, dict):
                out.append((float(x["start"]), float(x["end"]), str(x.get("label", ""))))
            else:
                out.append((float(x[0]), float(x[1]), str(x[2]) if len(x) > 2 else ""))
        return out
    secs, t = [], 0.0
    while t < dur - 0.5:
        secs.append((t, min(t + length, dur), ""))
        t += length
    return secs


def section_stats(m, gain, t0, t1, offset=0.0):
    ws = [w for w in m["windows"] if t0 + offset <= w["t"] < t1 + offset]
    if not ws:
        return None
    S = [w["S"] + gain for w in ws if w["S"] is not None and w["S"] > -69]
    Mx = [w["M_max"] + gain for w in ws if w["M_max"] is not None and w["M_max"] > -69]
    cr = [w["crest"] for w in ws if w["crest"] is not None]
    d = {"loudness": r1(db_mean(S)), "M_max": r1(max(Mx)) if Mx else None,
         "crest": r1(statistics.median(cr)) if cr else None,
         "tp": r1(max(w["tp"] for w in ws if w["tp"] is not None) + gain) if any(w["tp"] is not None for w in ws) else None}
    for b in BANDS:
        v = [w[b] for w in ws if w[b] is not None]
        d[b] = r1(statistics.median(v)) if v else None
    return d


BAND_KEYS = ("low", "lowmid", "presence", "air")
BAND_FLOOR_BELOW = 40.0   # dB: compare() ignores a band more than this far below the section's loudness in both files


def compare(ma, mb, pa, pb, ref, sections_file, section_len, offset, out):
    Ia, Ib = ma["summary"]["integrated_lufs"], mb["summary"]["integrated_lufs"]
    if Ia is None or Ib is None:
        raise SystemExit("cannot gain-match: integrated loudness not measured")
    ga, gb = ref - Ia, ref - Ib
    dur = min(ma["summary"]["duration"], mb["summary"]["duration"] - offset)
    rows, diffs = [], []
    TH = {"loudness": 2.0, "M_max": 3.0, "crest": 2.0, "low": 3.0, "lowmid": 3.0, "presence": 2.0, "air": 3.0}
    for t0, t1, lab in load_sections(sections_file, dur, section_len):
        a, b = section_stats(ma, ga, t0, t1), section_stats(mb, gb, t0, t1, offset)
        if not a or not b:
            continue
        d = {k: r1(b[k] - a[k]) if a[k] is not None and b[k] is not None else None for k in a}
        notes = []
        for k, th in TH.items():
            if k in BAND_KEYS and a.get("loudness") is not None and b.get("loudness") is not None and \
                    max(a[k] if a[k] is not None else -200, b[k] if b[k] is not None else -200) \
                    < min(a["loudness"], b["loudness"]) - BAND_FLOOR_BELOW:
                continue    # a band this far under the programme is floor noise in both files: no audible difference
            if d.get(k) is not None and abs(d[k]) >= th:
                word = {"loudness": "louder" if d[k] > 0 else "quieter", "M_max": "peakier" if d[k] > 0 else "softer peaks",
                        "crest": "more dynamic" if d[k] > 0 else "more compressed", "low": "more low end" if d[k] > 0 else "less low end",
                        "lowmid": "more low-mid" if d[k] > 0 else "less low-mid", "presence": "brighter 2-5 kHz" if d[k] > 0 else "softer 2-5 kHz",
                        "air": "more top end" if d[k] > 0 else "less top end"}[k]
                notes.append(f"B {word} ({d[k]:+.1f})")
        row = {"t": round(t0, 1), "t_end": round(t1, 1), "label": lab, "A": a, "B": b, "delta_B_minus_A": d, "notes": notes}
        rows.append(row)
        if notes:
            diffs.append(row)
    pa_s, pb_s = ma["summary"], mb["summary"]
    js = {"tool": "audio_qa.py --compare", "reference_lufs": ref, "gain_A_db": r1(ga), "gain_B_db": r1(gb),
          "A": pa_s, "B": pb_s, "b_offset_s": offset, "thresholds": TH, "sections": rows,
          "note": "Gain-matched arithmetically: each level is shifted by the file's gain; crest and band shares are gain-independent. Measurements, not listening."}
    stem = f"{Path(pa).stem}__vs__{Path(pb).stem}"
    jp, mp = out / f"{stem}.audio-compare.json", out / f"{stem}.audio-compare.md"
    jp.write_text(json.dumps(js, separators=(",", ":")))
    L = [f"# Matched-loudness comparison", "", f"A: `{Path(pa).name}`  ", f"B: `{Path(pb).name}`", "",
         "Measurements only; both files are compared as if gain-matched. A listening A/B must also be level-matched.", "",
         "| | Integrated | LRA | True peak | Gain to match |", "|---|---|---|---|---|",
         f"| A | {pa_s['integrated_lufs']} LUFS | {pa_s['lra_lu']} LU | {pa_s['true_peak_dbtp']} dBTP | {ga:+.1f} dB |",
         f"| B | {pb_s['integrated_lufs']} LUFS | {pb_s['lra_lu']} LU | {pb_s['true_peak_dbtp']} dBTP | {gb:+.1f} dB |", "",
         f"Matched to {ref:g} LUFS. Durations A {pa_s['duration']} s, B {pb_s['duration']} s" +
         (f"; B offset {offset:+g} s" if offset else "") +
         (" (**durations differ**: sections compare clock time, so a retimed edit misaligns)" if abs(pa_s['duration'] - pb_s['duration']) > 0.5 else ""), "",
         "## Sections with differences", "", "| Section | Label | Differences (B − A, matched) |", "|---|---|---|"]
    L += [f"| {mmss(r['t'])}–{mmss(r['t_end'])} | {r['label']} | {'; '.join(r['notes'])} |" for r in diffs]
    if not diffs:
        L.append("| — | — | none above thresholds |")
    L += ["", "## All sections (matched loudness LUFS, crest dB, presence share dB)", "",
          "| Section | A loud | B loud | A crest | B crest | A pres | B pres |", "|---|---|---|---|---|---|---|"]
    L += [f"| {mmss(r['t'])}–{mmss(r['t_end'])} | {r['A']['loudness']} | {r['B']['loudness']} | {r['A']['crest']} | {r['B']['crest']} | {r['A']['presence']} | {r['B']['presence']} |" for r in rows]
    mp.write_text("\n".join(L) + "\n")
    return js, mp


# ---------------------------------------------------------------- self-test
def self_test():
    td = Path(tempfile.mkdtemp(prefix="audioqa_test_"))
    try:
        def gen(name, src, d, af=None):
            cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", src, "-t", str(d)]
            if af:
                cmd += ["-af", af]
            cmd += ["-ar", str(SR), "-c:a", "pcm_f32le", str(td / name)]
            rc, _, e = sh(cmd)
            assert rc == 0, e
            return td / name
        dup = "pan=stereo|c0=c0|c1=c0"
        clip = "clip(1.6*sin(2*PI*440*t)\\,-1\\,1)"
        dense = "0.7*sin(2*PI*1000*t)+0.25*sin(2*PI*3000*t)"
        segs = [  # expected problems noted per segment
            gen("a.wav", "anoisesrc=c=pink:a=0.05:r=48000:s=11", 4, dup),
            gen("b.wav", "anullsrc=r=48000:cl=stereo", 1.5),                         # 4.0-5.5 silence
            gen("c.wav", "anoisesrc=c=pink:a=0.05:r=48000:s=12", 1.5, dup),
            gen("d.wav", f"aevalsrc={clip}|{clip}:s=48000", 3),                      # 7-10 clipping, jump, spike
            gen("e.wav", "anoisesrc=c=white:a=0.5:r=48000:s=13", 6,
                "highpass=f=2200,highpass=f=2200,lowpass=f=4500,lowpass=f=4500,volume=4," + dup),  # 10-16 presence
            gen("f.wav", f"aevalsrc={dense}|{dense}:s=48000", 6),                    # 16-22 dense
            gen("g.wav", "anoisesrc=c=pink:a=0.1:r=48000:s=14", 3, "pan=stereo|c0=c0|c1=-1*c0"),  # 22-25 anti-phase
            gen("h.wav", "anoisesrc=c=pink:a=0.05:r=48000:s=15", 2, dup),
        ]
        lst = td / "list.txt"
        lst.write_text("".join(f"file '{p}'\n" for p in segs))
        A = td / "synthetic.wav"
        rc, _, e = sh(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(A)])
        assert rc == 0, e
        m = measure(A)
        probs, whole, med = detect(m, -16.0, -2.0)
        def found(kind, lo, hi):
            return any(kind in p["kind"] and p["t"] < hi and p["t_end"] > lo for p in probs)
        checks = {
            "near-digital silence 4-5.5": found("silence", 4.0, 5.5),
            "clipping 7-10": found("clipping", 7.0, 10.0),
            "true peak over limit 7-10": found("true peak", 7.0, 10.0),
            "abrupt rise near 7": found("abrupt rise", 6.0, 8.0),
            "presence build-up 10-16": found("presence", 10.0, 16.0),
            "dense / over-compressed 16-22": found("over-compressed", 16.0, 22.0),
            "mono fold-down loss 22-25": found("mono", 22.0, 25.0),
            "whole-file true peak": any(w[0] == "true peak over limit" for w in whole),
            "no clipping in quiet pink 0-4": not found("clipping", 0.0, 3.9),
        }
        # compare: identical content at -6 dB must match after gain matching; a 2-5 kHz boost must show
        B = td / "quieter.wav"
        C = td / "brighter.wav"
        for out, af in ((B, "volume=-6dB"), (C, "equalizer=f=3200:t=o:w=1.2:g=8,volume=-3dB")):
            rc, _, e = sh(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(A), "-af", af, "-c:a", "pcm_f32le", str(out)])
            assert rc == 0, e
        mb, mc = measure(B), measure(C)
        jb, _ = compare(m, mb, A, B, -16.0, None, 5.0, 0.0, td)
        jc, _ = compare(m, mc, A, C, -16.0, None, 5.0, 0.0, td)
        maxd = max(abs(r["delta_B_minus_A"]["loudness"] or 0) for r in jb["sections"])
        checks["gain-matched copy within 0.5 LU per section"] = maxd <= 0.5
        checks["gain-matched copy: no differences flagged"] = not any(r["notes"] for r in jb["sections"])
        for r in jb["sections"]:
            if r["notes"]:
                print(f"  note  gain-matched copy, {r['t']}-{r['t_end']} s: {'; '.join(r['notes'])} "
                      f"(A {r['A']}, B {r['B']})")
        checks["brighter copy flagged in presence"] = any("2-5 kHz" in n for r in jc["sections"] for n in r["notes"])
        js, mp, jp, _ = report(m, probs, whole, med, -16.0, -2.0, td, "selftest")
        checks["json under 64 KB"] = jp.stat().st_size < 65536
        # gate checks on the first file
        checks["digital silence 4-5.5"] = found("digital silence", 4.0, 5.5)
        checks["abrupt cut-off near 4"] = any("cut-off" in p["kind"] and 3.8 <= p["t"] <= 4.3 for p in probs)
        checks["negative phase correlation 22-25"] = found("negative phase", 22.0, 25.0)
        checks["every problem has cause, fix and class"] = all(p.get("cause") and p.get("fix") and p.get("class") for p in probs)
        # local-context loudness, transients and floor steps
        pink = lambda a: f"anoisesrc=c=pink:a={a}:r=48000:s=7"
        parts = [gen("c1.wav", pink(0.03), 7, dup), gen("c2.wav", pink(0.06), 3, dup),      # 7: +6 dB  -> investigate
                 gen("c3.wav", pink(0.03), 6, dup), gen("c4.wav", pink(0.045), 3, dup),     # 16: +3.5 dB -> notice
                 gen("c5.wav", pink(0.03), 3, dup), gen("c6.wav", "anullsrc=r=48000:cl=stereo", 1),  # 22: cut to zero
                 gen("c7.wav", pink(0.03), 3, dup), gen("c8.wav", pink(0.003), 2, dup),     # 26: floor step down
                 gen("c9.wav", "anoisesrc=c=white:a=0.9:r=48000:s=16", 0.02, dup),              # 28: transient
                 gen("c10.wav", pink(0.003), 1, dup), gen("c11.wav", pink(0.03), 2, dup)]
        lst.write_text("".join(f"file '{p}'\n" for p in parts))
        X = td / "context.wav"
        rc, _, e = sh(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(X)])
        assert rc == 0, e
        mx = measure(X)
        px, _, _ = detect(mx, -16.0, -2.0)
        loc = lambda lo, hi, lvl: any(p["kind"] == "local loudness rise" and p["t"] < hi and p["t_end"] > lo and p["detail"].startswith(lvl) for p in px)
        checks["local rise +6 dB at 7 -> investigate"] = loc(6.5, 8.0, "investigate")
        checks["local rise +3.5 dB at 16 -> notice only"] = loc(15.5, 17.0, "notice") and not loc(15.5, 19.0, "investigate")
        checks["no local rise in steady pink 0-6.5"] = not loc(0.0, 6.5, "")
        checks["transient spike at 28"] = any(p["kind"].startswith("transient") and 27.8 <= p["t"] <= 28.3 for p in px)
        checks["noise-floor step near 26"] = any(p["kind"] == "noise-floor step" and p["t"] < 27.0 and p["t_end"] > 25.0 for p in px)
        # passage mode keeps the file's timeline
        mp_ = measure(X, ss=4.0, t=24.0)
        pp, _, _ = detect(mp_, -16.0, -2.0)
        checks["passage mode: rise at 16 on the file timeline"] = any(p["kind"] == "local loudness rise" and 15.5 <= p["t"] <= 17.0 for p in pp)
        rel = passage_relation(mx, 7.0, 10.0, 5.0)
        checks["passage relation: +6 dB vs before"] = 4.5 <= (rel["delta_vs_before"] or {}).get("loud", 0) <= 7.5
        # stems: music competing with a voice stem in 3-6 s only
        sd = td / "stems"; sd.mkdir()
        gen("stems/stem-DIA.wav", pink(0.2), 6, dup)
        m1, m2 = gen("m1.wav", pink(0.02), 3, dup), gen("m2.wav", pink(0.2), 3, dup)
        lst.write_text(f"file '{m1}'\nfile '{m2}'\n")
        rc, _, e = sh(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(sd / "stem-MUS.wav")])
        sp, _ = stems_masking(sd)
        checks["stems: masking 3-6 s, none 0-2.5 s"] = any(x[2] >= 3.0 for x in sp) and not any(x[2] < 2.5 for x in sp)
        # feedback record
        fb = td / "fb.jsonl"
        rec = feedback([str(X), "--start", "7", "--end", "10", "--note", "too loud here", "--context", "5", "--log", str(fb)])
        line = json.loads(fb.read_text().splitlines()[-1])
        checks["feedback appended with category and context"] = ("too loud/painful" in line["categories"] and
                                                                  (line["delta_vs_before"] or {}).get("loud", 0) >= 4.0)
        width = max(len(k) for k in checks)
        for k, v in checks.items():
            print(f"{'PASS' if v else 'FAIL'}  {k.ljust(width)}")
        ok = all(checks.values())
        if not ok:
            for p in probs + px:
                print("   ", p["t"], p["t_end"], p["kind"], p["detail"])
        print("self-test", "PASSED" if ok else "FAILED")
        return ok
    finally:
        shutil.rmtree(td, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", nargs="?")
    ap.add_argument("--compare", metavar="B")
    ap.add_argument("--out", default="audio-qa")
    ap.add_argument("--platform", choices=list(PLATFORM_TARGET), default="none")
    ap.add_argument("--target", type=float, help="integrated LUFS target (default by platform: youtube -16.5 [-17..-16], reel -16 [-17..-15])")
    ap.add_argument("--tp-limit", type=float, default=-2.0)
    ap.add_argument("--window", type=float, default=1.0)
    ap.add_argument("--sections")
    ap.add_argument("--section-len", type=float, default=15.0)
    ap.add_argument("--b-offset", type=float, default=0.0)
    ap.add_argument("--label")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--start", type=float, help="passage start (s): measure the passage plus --context and report only it")
    ap.add_argument("--end", type=float, help="passage end (s)")
    ap.add_argument("--context", type=float, default=8.0, help="seconds of context each side of --start/--end (default 8; "
                    "local short-term checks need 9 s before a moment, momentary 4.4 s)")
    ap.add_argument("--stems", metavar="DIR", help="stem-*.wav/.flac folder: voice-band masking of DIA/LOC by the others")
    if len(sys.argv) > 1 and sys.argv[1] == "feedback":
        feedback(sys.argv[2:]); sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == "mix":
        mix_cli(sys.argv[2:]); sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == "continuity":
        sys.exit(continuity_cli(sys.argv[2:]))
    a = ap.parse_args()
    if a.self_test:
        sys.exit(0 if self_test() else 1)
    if not a.file:
        ap.error("FILE is required (or --self-test)")
    if not Path(a.file).is_file():
        sys.exit(f"no such file: {a.file}")
    target = a.target if a.target is not None else PLATFORM_TARGET[a.platform]
    rng = None if a.target is not None else PLATFORM_RANGE[a.platform]
    out = Path(a.out)
    ss = t = None
    extra = {}
    if a.start is not None or a.end is not None:
        if a.start is None or a.end is None or a.end <= a.start:
            ap.error("--start and --end go together, with --end > --start")
        if a.compare:
            ap.error("--compare works on whole files; use --sections for passages")
        ss = max(0.0, a.start - a.context)
        t = a.end + a.context - ss
    m = measure(a.file, a.window, ss=ss, t=t)
    probs, whole, med = detect(m, target, a.tp_limit, rng)
    if a.stems:
        sp, info = stems_masking(a.stems, ss, t)
        probs = merge([(p[0], p[1], p[2], p[3], p[4], p[5]) for p in sp] +
                      [(p["kind"], p["severity"], p["t"], p["t_end"], p["value"], p["detail"]) for p in probs])
        extra["stems"] = info
    if ss is not None:
        probs = [p for p in probs if p["t"] < a.end and p["t_end"] > a.start]
        extra["passage"] = passage_relation(m, a.start, a.end, a.context)
        if not a.label:
            a.label = f"{Path(a.file).stem}.{a.start:g}-{a.end:g}"
    js, mp, jp, nh = report(m, probs, whole, med, target, a.tp_limit, out, a.label, extra)
    s = js["summary"]
    print(f"{Path(a.file).name}: I {s['integrated_lufs']} LUFS, LRA {s['lra_lu']} LU, TP {s['true_peak_dbtp']} dBTP; "
          f"{len(probs)} problem ranges ({nh} high) -> {mp}")
    if a.compare:
        if not Path(a.compare).is_file():
            sys.exit(f"no such file: {a.compare}")
        mb = measure(a.compare, a.window)
        pb, wb, medb = detect(mb, target, a.tp_limit)
        report(mb, pb, wb, medb, target, a.tp_limit, out, None)
        cj, cm = compare(m, mb, a.file, a.compare, target, a.sections, a.section_len, a.b_offset, out)
        print(f"compare (matched to {target:g} LUFS): {sum(bool(r['notes']) for r in cj['sections'])} of "
              f"{len(cj['sections'])} sections differ -> {cm}")
    sys.exit(1 if a.strict and nh else 0)


if __name__ == "__main__":
    import shutil as _shutil
    _missing = [t for t in ("ffmpeg", "ffprobe") if not _shutil.which(t)]
    if _missing and not {"-h", "--help"} & set(sys.argv[1:]):
        sys.exit(f"missing dependency: {', '.join(_missing)} not found on PATH. Install ffmpeg (macOS: brew install ffmpeg) and retry.")
    main()
