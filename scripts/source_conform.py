#!/usr/bin/env python3
"""Source conform: exact frame boundaries for a planned source range, from the decoded stream itself (SPLICE87).

A backend that trims by nominal frame arithmetic (frame number / frame rate) can select the wrong picture when a
source has a non-zero stream start, an audio stream that starts apart from the picture, a variable cadence or a rate that
differs from the timeline. This module derives the boundary from decoded presentation timestamps, refuses what it
cannot decide, renders a constant-rate segment that holds exactly the intended pictures and audio samples when the
source needs it, and then reads the real export back.

  source_conform.py range FILE --in S --frames N --rate R [--between-frames refuse|display] [--confirmed-shot A B]
                    [--allow-cross-shot --reason TEXT]
      evidence for one planned range (no file written). Exit 0 ok, 2 refused or unreadable.
  source_conform.py prepare-pcm-carrier --plan PLAN.json --audio-id ID --folder NEW_DIR
      prepare a separate verified 30 fps movie and lineage receipt for a declared native audio row.
  source_conform.py analyze --production P.json --sources DIR [--variant V] [--spec SPEC.json]
      per-clip evidence for a production: which clips need a conformed segment, which are refused and why.
  source_conform.py verify --evidence EVIDENCE.json --production P.json --sources DIR --export FILE
                    [--variant V] [--audio-tolerance-ms N]
      read the export back: first and last intended picture of every clip and the audio offset. Exit 0 ok, 1 not.

Time definition (the same as `analyze_footage.py source-window`): source time 0 is the first presented video picture,
whatever the stream or container start_time. Audio is placed against the same origin, so an audio stream that starts later
or earlier than the picture is measured, not assumed. The unit of selection is the picture DISPLAYED at an instant: the
last picture whose presentation time is at or before it (half-open [start, end)).

Rules, in the order they decide:
  * Timebase rounding: a trim within one tick of the video timebase of a picture is that picture's time. Anything else is
    between pictures.
  * A trim between pictures is ambiguous. It is refused with both neighbours as evidence, unless the caller records the
    explicit choice --between-frames display (the picture displayed at that instant is kept and the record says so).
  * A range whose first or last picture lies outside a confirmed shot is refused unless an intentional cross-shot excerpt is
    recorded with its reason (the v1.21.0 mechanism in analyze_footage.window_report).
  * Retimed ranges (speed, reverse, freeze, remap) are refused, never approximated.
  * Mixed-rate and variable-rate sources are mapped slot by slot: timeline slot k shows the source picture displayed at
    in + k / rate. Repeated and skipped source pictures are counted in the evidence.
Standard library, ffmpeg and ffprobe only. Labels: synthetic-tested / render-validated on generated media; nothing here is a
native or production claim."""
import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from bisect import bisect_right
from fractions import Fraction
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import analyze_footage as af  # noqa: E402
import intent  # noqa: E402

SCHEMA = "splice87.source-conform/1"
SPEC_SCHEMA = "splice87.conform-spec/1"
RETIME_KEYS = ("speed", "speed_percent", "rate_stretch", "time_remap", "retime", "reverse", "freeze", "ramp",
               "hold_frames", "hold")
SIGNATURE = (32, 18)                     # decoded picture reduced to a 32x18 RGB grid (area average)
MATCH_TOLERANCE = 12.0                   # mean absolute byte difference still counted as the same picture
AUDIO_RATE = 8000                        # analysis rate; the envelope resolution is 1 ms
TIE_MARGIN = 0.25                        # a neighbour this close to the intended picture cannot be told from it
# pixel formats the conformed segment keeps as they are (libx264 encodes them without changing bit depth or chroma)
STREAM_OK_PIXFMT = ("yuv420p", "yuv422p", "yuv444p", "yuvj420p", "yuvj422p", "yuvj444p",
                    "yuv420p10le", "yuv422p10le", "yuv444p10le")
TRANSFORM_KEYS = ("effects", "filters", "grade", "color_grade", "lut", "blend", "opacity", "mask", "crop", "scale",
                  "position", "offset", "rotation", "keyframes", "transform", "pip")
UNITY_KEYS = ("scale", "opacity")        # neutral at 1 (or 100 %), not at 0: a zero scale or opacity is a real change
TABLES = {}                              # decoded timestamp tables by file identity, shared by every phase of a build


class ConformRefused(Exception):
    """The range cannot be conformed without a guess. `evidence` holds what was measured."""

    def __init__(self, reason, evidence=None, alternatives=()):
        super().__init__(reason)
        self.reason, self.evidence, self.alternatives = reason, evidence or {}, tuple(alternatives)


def sec(value):
    """Seconds as a fixed-point decimal ffmpeg filters accept (never scientific notation)."""
    return format(float(value), ".9f")


def ms(value):
    return round(float(value) * 1000, 3)


def tool(cmd, binary=False, timeout=600):
    p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    if p.returncode:
        raise ConformRefused(f"{cmd[0]} failed ({p.returncode}): {p.stderr.decode(errors='replace')[-300:]}")
    return p.stdout if binary else p.stdout.decode(errors="replace")


# ---------------------------------------------------------------------------------------------- stream origins

def probe_streams(source, timeout=120):
    """Video and audio stream facts that decide origins: start times in exact seconds, codec and pixel format."""
    doc = json.loads(tool(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(source)],
                          timeout=timeout))
    result = {"video": None, "audio": None, "format_start": Fraction(str(doc.get("format", {}).get("start_time") or 0))}
    for stream in doc.get("streams", []):
        kind = stream.get("codec_type")
        if kind == "video" and not stream.get("disposition", {}).get("attached_pic") and not result["video"]:
            result["video"] = stream
        elif kind == "audio" and not result["audio"]:
            result["audio"] = stream
    for key in ("video", "audio"):
        stream = result[key]
        if stream:
            base = Fraction(stream["time_base"])
            start = Fraction(int(stream["start_pts"]), 1) * base if stream.get("start_pts") is not None \
                else Fraction(str(stream.get("start_time") or 0))
            stream["_start"], stream["_base"] = start, base
    return result


def file_key(source):
    path = Path(source).resolve(strict=True)
    stat = path.stat()
    return (str(path), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)


def load_source(source, timeout=None, use_cache=True):
    """The picture table plus both stream origins. Packet timestamps are used when they are valid (no decode, so long
    4K or HEVC files cost seconds), otherwise the decoder's own. Cached by (path, device, inode, size, mtime) so a build
    hashes and probes each file once. Raises ConformRefused when the picture timeline is unusable."""
    key = file_key(source)
    if use_cache and key in TABLES:
        return TABLES[key]
    table = None
    try:
        table = af.picture_table(source, timeout, method="packets")
    except (ValueError, KeyError, subprocess.TimeoutExpired):
        pass                                                  # fall back to the decoder's timestamps below
    try:
        table = table or af.picture_table(source, timeout, method="frames")
    except (ValueError, OSError, KeyError, subprocess.TimeoutExpired) as error:
        raise ConformRefused(f"decoded picture timeline unusable: {error}") from error
    streams = probe_streams(source)
    if not streams["video"]:
        raise ConformRefused("no video stream")
    table["streams"] = streams
    table["video_origin"] = table["origin"] * table["time_base"]        # first presented picture, absolute seconds
    if use_cache:
        TABLES[key] = table
    return table


def export_tables(folder):
    """Persist the cached tables so a subprocess of the same build does not probe and hash the sources again."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for key, table in TABLES.items():
        streams = {k: ({n: v for n, v in table["streams"][k].items() if not n.startswith("_")}
                       if table["streams"][k] else None) for k in ("video", "audio")}
        document = {"key": list(key), "source_sha256": table["source_sha256"], "time_base": str(table["time_base"]),
                    "origin": table["origin"], "ticks": table["ticks"],
                    "video_end": None if table["video_end"] is None else str(table["video_end"]),
                    "stream_start_pts": table["stream_start_pts"], "method": table["method"],
                    "streams": streams, "format_start": str(table["streams"]["format_start"])}
        (folder / (hashlib.sha256(json.dumps(key).encode()).hexdigest() + ".json")).write_text(json.dumps(document))


def import_tables(folder):
    for path in Path(folder).glob("*.json"):
        document = json.loads(path.read_text())
        key = tuple(document["key"])
        try:
            if file_key(key[0]) != key:
                continue                                      # the file changed since: probe it again
        except OSError:
            continue
        base = Fraction(document["time_base"])
        streams = {"format_start": Fraction(document["format_start"])}
        for kind in ("video", "audio"):
            stream = document["streams"][kind]
            if stream:
                stream["_base"] = Fraction(stream["time_base"])
                stream["_start"] = (Fraction(int(stream["start_pts"])) * stream["_base"] if stream.get("start_pts")
                                    is not None else Fraction(str(stream.get("start_time") or 0)))
            streams[kind] = stream
        ticks = document["ticks"]
        TABLES[key] = {"source_sha256": document["source_sha256"], "time_base": base, "origin": document["origin"],
                       "ticks": ticks, "times": [(t - document["origin"]) * base for t in ticks],
                       "video_end": None if document["video_end"] is None else Fraction(document["video_end"]),
                       "stream_start_pts": document["stream_start_pts"], "method": document["method"],
                       "streams": streams, "video_origin": document["origin"] * base}


def cadence(table):
    times, base = table["times"], table["time_base"]
    deltas = [b - a for a, b in zip(times, times[1:])]
    if not deltas:
        return {"kind": "single", "nominal_rate": None}
    low, high = min(deltas), max(deltas)
    kind = "cfr" if high - low <= 2 * base else "vfr"
    # the whole span, not one delta: at 1 ms resolution (Matroska, WebM) a single delta of 33 ms reads as 30.3 fps
    nominal = Fraction(len(deltas)) / (times[-1] - times[0])
    return {"kind": kind, "nominal_rate": nominal, "shortest_ms": ms(low), "longest_ms": ms(high),
            "frames": len(times)}


def tolerance(table, slot):
    """The timestamp tolerance: one timebase tick, never more than a quarter of the shortest picture interval or of a
    timeline slot. A timebase that cannot represent half a picture interval cannot tell one picture from the next, so
    such a source is refused instead of guessed at."""
    times, base = table["times"], table["time_base"]
    deltas = [b - a for a, b in zip(times, times[1:])]
    shortest = min(deltas) if deltas else slot
    if base > shortest / 2:
        raise ConformRefused(
            f"the video timebase 1/{base.denominator} ({ms(base)} ms per tick) cannot represent half of the shortest "
            f"picture interval ({ms(shortest)} ms): picture times are too coarse to tell one picture from the next",
            {"time_base": str(base), "shortest_interval_ms": ms(shortest)},
            ("remux the source with a finer video timescale (for example -video_track_timescale 90000)",
             "or transcode it to a constant-rate intermediate first"))
    return min(base, shortest / 4, slot / 4)


# ---------------------------------------------------------------------------------------------- the decision

def check_speed(speed=1, **keys):
    if Fraction(str(speed)) != 1:
        raise ConformRefused(f"retimed range (speed {speed}): the conform maps pictures one for one in time; a speed "
                             "change would repeat, skip or blend pictures, so it is refused instead of approximated",
                             alternatives=("render the retime as its own clip", "apply the speed change in the editor "
                                           "and conform the retimed export"))


def refuse_retime(element):
    """Refuse a clip row that carries any retiming setting; a neutral value (1, off) is not a retime."""
    for name in RETIME_KEYS:
        value = element.get(name)
        if value not in (None, False, 0, 1, 1.0, "1", "1x", "100%"):
            raise ConformRefused(f"retimed range ({name}={value!r}): the conform maps pictures one for one in time; a "
                                 "retime would repeat, skip or blend pictures, so it is refused instead of approximated",
                                 alternatives=("render the retime as its own clip",
                                               "apply the retime in the editor and conform that export"))


def plan_range(table, *, start, frames, rate, between_frames="refuse", shot=None, allow_cross_shot=False,
               reason=None, speed=1, uses_audio=True):
    """Evidence for `frames` timeline slots at `rate` starting at source time `start` (exact seconds from the first
    presented picture). Raises ConformRefused with measured evidence when a guess would be needed."""
    check_speed(speed)
    if between_frames not in ("refuse", "display"):
        raise ValueError("between_frames is refuse or display")
    start, rate = Fraction(start), Fraction(rate)
    times, ticks, base = table["times"], table["ticks"], table["time_base"]
    slot = 1 / rate
    tol = tolerance(table, slot)
    frames = int(frames)
    if frames <= 0 or rate <= 0:
        raise ValueError("frames and rate must be positive")
    first = bisect_right(times, start + tol) - 1

    def picture(index):
        if 0 <= index < len(times):
            return {"index": index, "pts": ticks[index], "time": str(times[index]), "time_s": float(times[index])}
        return None

    if first < 0 or start < -tol:
        raise ConformRefused("the range starts before the first presented picture",
                             {"in": str(start), "first_picture": picture(0)})
    end = start + frames * slot
    video_end = table["video_end"]
    if not (end <= times[-1] + tol or (video_end is not None and end <= video_end + tol)):
        raise ConformRefused("the range ends beyond the verified picture duration",
                             {"in": str(start), "out": str(end), "last_picture": picture(len(times) - 1),
                              "video_end": None if video_end is None else str(video_end)})
    early = start - times[first]
    between = early > tol
    trim = {"in": str(start), "between_frames": between, "policy": between_frames}
    if between:
        following = picture(first + 1)
        trim.update(displayed=picture(first), next=picture(first + 1), early_ms=ms(early),
                    late_ms=None if following is None else ms(times[first + 1] - start))
        if between_frames == "refuse":
            raise ConformRefused(
                f"the trim at {float(start):.6f} s lands {trim['early_ms']} ms after picture {first} and "
                f"{trim['late_ms']} ms before the next one: which picture is intended is ambiguous",
                {"trim": trim}, ("trim to a picture boundary",
                                 "or record the explicit choice --between-frames display (keeps the picture "
                                 "displayed at that instant)"))
    anchor = start if between else times[first]
    indices = [bisect_right(times, anchor + k * slot + tol) - 1 for k in range(frames)]
    shown = list(dict.fromkeys(indices))
    repeated = frames - len(shown)
    skipped = (indices[-1] - indices[0] + 1) - len(shown)
    one_to_one = indices == list(range(indices[0], indices[0] + frames))
    shape = cadence(table)
    nominal = shape["nominal_rate"]
    rate_mismatch = nominal is not None and abs(nominal - rate) > rate / 1000
    streams = table["streams"]
    audio = streams["audio"]
    audio_offset = (audio["_start"] - table["video_origin"]) if audio else None
    needs = []
    if table["video_origin"] != 0:
        needs.append(f"video stream starts at {float(table['video_origin']):.6f} s")
    if audio is not None and uses_audio and abs(audio_offset) > Fraction(1, int(audio.get("sample_rate") or 48000)):
        needs.append(f"audio stream starts {ms(audio_offset)} ms from the first picture")
    if shape["kind"] == "vfr":
        needs.append("variable picture cadence")
    if rate_mismatch:
        needs.append(f"source cadence {float(nominal):.3f} fps differs from the {float(rate):.3f} fps timeline")
    if not one_to_one:
        needs.append(f"{repeated} repeated and {skipped} skipped source pictures at the timeline rate")
    if between:
        needs.append("trim between pictures (explicit display choice)")
    if needs:
        pixel = table["streams"]["video"].get("pix_fmt")
        if pixel not in STREAM_OK_PIXFMT:
            raise ConformRefused(
                f"the source pixel format {pixel} cannot be kept in a conformed segment (supported: "
                f"{', '.join(STREAM_OK_PIXFMT)}); converting it would change bit depth or chroma without a record",
                {"pix_fmt": pixel, "needs_conform": needs},
                ("transcode the source to a supported pixel format first",))
    crosses = False
    window = None
    if shot is not None:
        try:
            window = af.window_report(table, Fraction(anchor), Fraction(end), shot, allow_cross_shot)
        except ValueError as error:
            raise ConformRefused(str(error), {"confirmed_shot": [str(t) for t in shot]}) from error
        lower, upper = shot
        crosses = times[indices[0]] < lower or times[indices[-1]] >= upper
    evidence = {
        "schema": SCHEMA, "source_sha256": table["source_sha256"], "time_base": str(base),
        "basis": "decoded presentation timestamps, relative to the first presented picture",
        "origins": {
            "video_start_s": str(table["video_origin"]), "video_start_pts": table["origin"],
            "container_start_s": str(streams["format_start"]),
            "audio_start_s": None if not audio else str(audio["_start"]),
            "audio_offset_from_picture_ms": None if audio is None else ms(audio_offset),
            "audio_sample_rate": audio and int(audio.get("sample_rate") or 0) or None},
        "cadence": {**{k: v for k, v in shape.items() if k != "nominal_rate"},
                    "nominal_fps": None if nominal is None else round(float(nominal), 4)},
        "range": {"in": str(start), "frames": frames, "rate": f"{rate.numerator}/{rate.denominator}",
                  "out": str(end), "slot_anchor": str(anchor), "tolerance": str(tol)},
        "timestamps": table.get("method", "frames"),
        "trim": trim,
        "first": picture(indices[0]), "last": picture(indices[-1]),
        "before": picture(indices[0] - 1), "after": picture(indices[-1] + 1),
        "mapping": {"one_to_one": one_to_one, "repeated": repeated, "skipped": skipped, "distinct": len(shown),
                    "indices": ({"start": indices[0], "count": frames} if one_to_one else indices)},
        "cross_shot": {"confirmed_shot": None if shot is None else [str(t) for t in shot], "crosses": crosses,
                       "intentional": bool(allow_cross_shot and crosses), "reason": reason if crosses else None,
                       "window": window},
        "needs_conform": bool(needs), "reasons": needs, "ok": True}
    if crosses and not allow_cross_shot:
        evidence["ok"] = False
        raise ConformRefused("the range reaches a picture outside the confirmed shot: adjacent material would be "
                             "selected", evidence, ("narrow the range to the shot",
                                                    "or record an intentional cross-shot excerpt with its reason"))
    if crosses and allow_cross_shot and not (reason or "").strip():
        raise ConformRefused("an intentional cross-shot excerpt needs a recorded reason", evidence)
    return evidence


def expand(mapping):
    value = mapping["indices"]
    return list(range(value["start"], value["start"] + value["count"])) if isinstance(value, dict) else list(value)


# ---------------------------------------------------------------------------------------------- the conformed segment

def render_segment(source, table, evidence, out, *, with_audio=True, timeout=900):
    """One constant-rate segment holding exactly the evidence's pictures and its audio samples, origins at zero."""
    indices = expand(evidence["mapping"])
    frames = evidence["range"]["frames"]
    rate = Fraction(evidence["range"]["rate"])
    base = table["time_base"]
    anchor_abs = table["video_origin"] + Fraction(evidence["range"]["slot_anchor"])
    tol_slots = float(Fraction(evidence["range"]["tolerance"]) * rate)
    runs, begin = [], indices[0]
    previous = begin
    for index in sorted(set(indices))[1:]:
        if index != previous + 1:
            runs.append((begin, previous))
            begin = index
        previous = index
    runs.append((begin, previous))
    select = "+".join(f"between(n\\,{a}\\,{b})" for a, b in runs)
    stream = table["streams"]["video"]
    pix = stream.get("pix_fmt")
    if pix not in STREAM_OK_PIXFMT:
        raise ConformRefused(f"the source pixel format {pix} is not supported in a conformed segment")
    rate_expr = f"({rate.numerator}/{rate.denominator})"
    in_expr = f"({anchor_abs.numerator}/{anchor_abs.denominator})"
    graph = [f"[0:v:0]select='{select}',setpts='(max(0,ceil((PTS*TB-{in_expr})*{rate_expr}-{tol_slots!r}))"
             f"/{rate_expr})/TB',fps=fps={rate.numerator}/{rate.denominator}:round=near,"
             f"tpad=stop={frames}:stop_mode=clone,trim=end_frame={frames},setpts=PTS-STARTPTS,format={pix}[v]"]
    audio = table["streams"]["audio"] if with_audio else None
    command = ["ffmpeg", "-v", "error", "-y", "-copyts", "-i", str(source)]
    samples = None
    head = 0
    if audio is not None:
        sr = int(audio["sample_rate"])
        samples = round(Fraction(frames) * sr / rate)
        window_start = anchor_abs
        head = max(0, round((audio["_start"] - window_start) * sr))
        graph.append(f"[0:a:0]atrim=start={sec(window_start)}:end={sec(window_start + Fraction(frames) / rate)},"
                     f"asetpts=PTS-STARTPTS,adelay=delays={head}S:all=1,apad=whole_len={samples},"
                     f"atrim=end_sample={samples}[a]")
    text = ";\n".join(graph)
    scratch = None
    if len(text) < 60000:                                   # one argument; Linux caps a single argument near 128 KB
        command += ["-filter_complex", text, "-map", "[v]"]
    else:                                                   # a long VFR run list goes through a file (ffmpeg 7 and later)
        scratch = Path(tempfile.mkdtemp(prefix="conform-graph-"))
        (scratch / "graph.txt").write_text(text + "\n")
        command += ["-/filter_complex", str(scratch / "graph.txt"), "-map", "[v]"]
    if audio is not None:
        command += ["-map", "[a]"]
    command += ["-c:v", "libx264", "-crf", "8", "-preset", "veryfast", "-g", "1", "-pix_fmt", pix]
    for flag, key in (("-color_range", "color_range"), ("-colorspace", "color_space"),
                      ("-color_primaries", "color_primaries"), ("-color_trc", "color_transfer")):
        if stream.get(key) and stream[key] not in ("unknown", "unspecified"):
            command += [flag, stream[key]]
    if audio is not None:
        command += ["-c:a", "pcm_s16le"]
    command += ["-fps_mode", "passthrough", "-video_track_timescale", "90000", str(out)]
    try:
        tool(command, timeout=timeout)
    finally:
        if scratch:
            shutil.rmtree(scratch, ignore_errors=True)
    return {"file": str(out), "pix_fmt": pix, "audio": None if audio is None else {
        "sample_rate": int(audio["sample_rate"]), "samples": samples, "head_silence_samples": head}}


# ---------------------------------------------------------------------------------------------- decoded signatures

def geometry_filter(geometry):
    """ffmpeg filters that put a source picture through the same fit the build gave it: contain (letterbox or
    pillarbox on black) or cover (scale up, centre crop), to the export's size."""
    if not geometry:
        return ""
    mode, width, height = geometry
    if mode == "cover":
        return f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=area,crop={width}:{height},"
    return (f"scale={width}:{height}:force_original_aspect_ratio=decrease:flags=area,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,")


def signatures(path, table, first, last, geometry=None):
    """Reduced RGB signatures of decoded pictures first..last (table indices), via ffmpeg, in presentation order.
    `geometry` = (fit, width, height) first applies the fit the build gave the clip."""
    if first > last:
        return []
    base, ticks = table["time_base"], table["ticks"]
    start, stop = ticks[first] * base, ticks[last] * base       # absolute seconds of the first and last picture wanted
    seek = max(Fraction(0), start - table["streams"]["format_start"] - 3)
    width, height = SIGNATURE
    graph = (f"select='between(pts*TB,{sec(start - base / 2)},{sec(stop + base / 2)})',"
             f"{geometry_filter(geometry)}scale={width}:{height}:flags=area,format=rgb24")
    raw = tool(["ffmpeg", "-v", "error", "-ss", sec(seek), "-copyts", "-i", str(path), "-map", "0:v:0", "-an",
                "-vf", graph, "-fps_mode", "passthrough", "-f", "rawvideo", "-"], binary=True)
    size = width * height * 3
    got = [raw[i:i + size] for i in range(0, len(raw) - size + 1, size)]
    if len(got) != last - first + 1:
        raise ConformRefused(f"decoder returned {len(got)} pictures where the timestamp table lists "
                             f"{last - first + 1} ({path})")
    return got


def distance(a, b):
    """Mean absolute difference of two signatures after removing each one's per-channel mean, so a brightness or
    colour-balance change does not read as a different picture."""
    total = 0
    for channel in range(3):
        x, y = a[channel::3], b[channel::3]
        mx, my = sum(x) / len(x), sum(y) / len(y)
        total += sum(abs((p - mx) - (q - my)) for p, q in zip(x, y))
    return total / len(a)


def identify(signature, candidates):
    """(nearest key, its distance, every distance)."""
    scored = {key: distance(signature, sample) for key, sample in candidates.items()}
    nearest = min(scored, key=lambda key: (scored[key], key))
    return nearest, scored[nearest], scored


def check_picture(signature, source_path, source_table, index, *, window=2, geometry=None, modelled=True):
    """Is `signature` the source picture `index`, and not one of its neighbours? Three outcomes, never a silent pass:
    verified (the intended picture is clearly the nearest), failed (another picture matches within tolerance, or,
    when the picture is fully modelled, nothing in the source resembles it: the wrong material, black or a
    different shot) and unverified (a look-alike neighbour cannot be told apart, or `modelled` is False because
    the clip carries a transform, blend or effect the signature does not model, so a poor match proves nothing)."""
    low, high = max(0, index - window), min(len(source_table["ticks"]) - 1, index + window)
    pool = dict(zip(range(low, high + 1), signatures(source_path, source_table, low, high, geometry)))
    nearest, best, scored = identify(signature, pool)
    intended = scored[index]
    close = [key for key, value in scored.items() if key != nearest and value - best <= TIE_MARGIN]
    reason = None
    if best > MATCH_TOLERANCE and modelled:
        status = "failed"
        reason = (f"the export picture resembles no candidate source picture (nearest distance {best:.1f} against "
                  f"a tolerance of {MATCH_TOLERANCE:g}) although the clip's picture is fully modelled: wrong "
                  "material, a black frame or a different shot")
    elif best > MATCH_TOLERANCE:
        status, reason = "unverified", ("the export picture resembles no candidate source picture within tolerance "
                                        "(grade, blend, overlay or reframing beyond the fit model)")
    elif nearest == index and not close:
        status = "verified"
    elif nearest == index or index in close:
        status, reason = "unverified", (f"neighbouring pictures {sorted(close)} look the same to the signature: "
                                        "a one-picture slip cannot be excluded")
    else:
        status = "failed"
    return {"intended_index": index, "nearest_index": nearest, "intended_distance": round(intended, 3),
            "nearest_distance": round(best, 3), "neighbour_distances": {str(k): round(v, 3) for k, v in scored.items()
                                                                        if k != index},
            "indistinguishable_neighbours": close, "status": status, "ok": status != "failed",
            "verified": status == "verified", "reason": reason}


def check_segment(segment, source, table, evidence):
    """Every picture of the conformed segment against the source picture the evidence says it must be, with the
    pictures just outside the range in the pool so a one-picture slip at either end is caught."""
    indices = expand(evidence["mapping"])
    seg = load_source(segment)
    problems = []
    if len(seg["ticks"]) != len(indices):
        problems.append(f"segment holds {len(seg['ticks'])} pictures, expected {len(indices)}")
    elif seg["times"] != [Fraction(k) / Fraction(evidence["range"]["rate"]) for k in range(len(indices))]:
        problems.append("segment picture times are not on the constant timeline grid starting at zero")
    if seg["video_origin"] != 0:
        problems.append(f"segment video starts at {float(seg['video_origin'])} s")
    if not problems:
        got = signatures(segment, seg, 0, len(indices) - 1)
        pool = sorted(set(indices) | {n for n in (min(indices) - 1, max(indices) + 1) if 0 <= n < len(table["ticks"])})
        wanted = dict(zip(pool, signatures_for(source, table, pool)))
        for k, (picture, index) in enumerate(zip(got, indices)):
            nearest, best, scored = identify(picture, wanted)
            if scored[index] > MATCH_TOLERANCE or (nearest != index and scored[nearest] + TIE_MARGIN < scored[index]):
                problems.append(f"slot {k}: segment picture matches source picture {nearest}, expected {index}")
                break
    audio = seg["streams"]["audio"]
    want = evidence.get("segment", {}).get("audio")
    if want and audio:
        measured = int(audio.get("duration_ts") or 0)
        if measured != want["samples"]:
            problems.append(f"segment audio holds {measured} samples, expected {want['samples']}")
        if audio["_start"] != 0:
            problems.append(f"segment audio starts at {float(audio['_start'])} s")
    return {"ok": not problems, "problems": problems, "pictures": len(seg["ticks"])}


def signatures_for(path, table, wanted):
    """Signatures for a sorted list of table indices, decoded in contiguous runs."""
    out, run = [], []
    for index in wanted + [None]:
        if run and (index is None or index != run[-1] + 1):
            out += signatures(path, table, run[0], run[-1])
            run = []
        if index is not None:
            run.append(index)
    return out


# ---------------------------------------------------------------------------------------------- production integration

def clip_inputs(row, media, grid):
    """(start seconds as a Fraction, frames, clip id) for one clip row: exact from frame counts when the model has them."""
    element, frames = row["element"], row["frames"]
    source_rate = Fraction(grid)
    if isinstance(media.get("rate"), (int, float, str, dict)):
        import production_model as pm
        source_rate = pm.rate(media["rate"])
    if frames.get("in_frame") is not None:
        start = Fraction(frames["in_frame"]) / source_rate
    else:
        start = Fraction(str(element.get("in") or 0))
    count = frames.get("duration_frames")
    if count is None:
        count = round(Fraction(str(element["duration"])) * grid)
    return start, int(count)


def clip_spec(spec, clip_id):
    spec = spec or {}
    merged = dict(spec.get("default") or {})
    merged.update((spec.get("clips") or {}).get(clip_id) or {})
    return merged


def analyze_production(production, sources, variant="default", spec=None):
    """Per video clip: conform evidence, or a refusal with its reason. Runs ffprobe only; writes nothing."""
    import production_model as pm
    root = Path(sources).resolve()
    scope = production if variant == "default" else production["variants"][variant]
    grid = pm.scope_rate(scope, production)
    media = {m["id"]: m for m in production.get("media", [])}
    tables, clips, refused = {}, {}, []
    for row in pm.elements(production, variant):
        if row["section"] != "clips":
            continue
        element = row["element"]
        asset = media.get(element.get("media")) or {}
        if asset.get("kind") != "video":
            continue
        key = row["key"]
        setting = clip_spec(spec, row["id"])
        try:
            refuse_retime(element)
            path = (root / asset["file"]).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                raise ConformRefused(f"{asset['id']}: expected a source file inside the media root")
            if path not in tables:
                tables[path] = load_source(path)
            table = tables[path]
            start, count = clip_inputs(row, asset, grid)
            shot = setting.get("confirmed_shot")
            evidence = plan_range(
                table, start=start, frames=count, rate=grid, between_frames=setting.get("between_frames", "refuse"),
                shot=None if shot is None else (Fraction(str(shot[0])), Fraction(str(shot[1]))),
                allow_cross_shot=bool(setting.get("allow_cross_shot")), reason=setting.get("reason"),
                uses_audio=pm.clip_sound(element, "video"))
            evidence["clip"], evidence["media"] = row["id"], asset["id"]
            evidence["timeline"] = {"start_frame": row["frames"].get("start_frame"), "duration_frames": count,
                                    "rate": f"{grid.numerator}/{grid.denominator}"}
            evidence["uses_audio"] = bool(pm.clip_sound(element, "video"))
            clips[row["id"]] = evidence
        except ConformRefused as error:
            refused.append({"key": key, "reason": error.reason, "alternatives": list(error.alternatives),
                            "evidence": error.evidence})
    return {"clips": clips, "refused": refused, "tables": tables}


def media_in_use(document):
    """Every media id any element of the production (any scope) still reads."""
    used = set()

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("media"), str):
                used.add(node["media"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk({key: value for key, value in document.items() if key != "media"})
    return used


def link_or_copy(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def conform_production(production, sources, folder, variant="default", spec=None):
    """Conform every clip that needs it. Returns the derived production, its media root and the evidence record.

    The derived production only swaps the media a conformed clip reads (its in point becomes 0); the canonical
    production is untouched. Clips that need nothing keep their original media."""
    import production_model as pm
    folder = Path(folder)
    analysis = analyze_production(production, sources, variant, spec)
    record = {"schema": SCHEMA, "variant": variant, "clips": analysis["clips"], "refused": analysis["refused"],
              "spec_sha256": None if spec is None else hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest(),
              "applied": False}
    if analysis["refused"]:
        record["ok"] = False
        return None, None, record
    pending = {cid: ev for cid, ev in analysis["clips"].items() if ev["needs_conform"]}
    derived = json.loads(json.dumps(production))
    scope = derived if variant == "default" else derived["variants"][variant]
    root = Path(sources).resolve()
    if pending:
        out_root = folder / "conformed"
        out_root.mkdir(parents=True, exist_ok=True)
        by_id = {c["id"]: c for c in scope.get("clips", [])}
        for cid, evidence in pending.items():
            media = next(m for m in derived["media"] if m["id"] == evidence["media"])
            table = analysis["tables"][(root / media["file"]).resolve()]
            name = f"{evidence['media']}.{cid}.conform.mov"
            made = render_segment(root / media["file"], table, evidence, out_root / name,
                                  with_audio=bool(evidence["uses_audio"]))
            evidence["segment"] = {"file": name, **{k: v for k, v in made.items() if k != "file"}}
            checked = check_segment(out_root / name, root / media["file"], table, evidence)
            evidence["segment"]["check"] = checked
            if not checked["ok"]:
                record["ok"] = False
                record["refused"].append({"key": f"clips:{cid}", "reason": "conformed segment failed its own check: "
                                          + "; ".join(checked["problems"]), "alternatives": [], "evidence": {}})
                return None, None, record
            segment_id = f"{evidence['media']}.{cid}.conform"
            digest = hashlib.sha256((out_root / name).read_bytes()).hexdigest()
            derived["media"].append({"id": segment_id, "file": name, "kind": "video", "sha256": digest})
            clip = by_id[cid]
            clip["media"] = segment_id
            for key in ("in", "out", "in_frame", "out_frame"):
                clip.pop(key, None)
            evidence["segment"]["media_id"] = segment_id
            evidence["segment"]["sha256"] = digest
        used = media_in_use(derived)                    # only what the build still reads is linked (copied across devices)
        derived["media"] = [m for m in derived["media"] if m["id"] in used]
        for item in derived["media"]:
            if not (out_root / item["file"]).exists():
                link_or_copy(root / item["file"], out_root / item["file"])
        record["applied"] = True
        record["media_root"] = str(out_root)
    record["ok"] = True
    record.pop("tables", None)
    return derived, (str(out_root) if pending else str(root)), record


# ---------------------------------------------------------------------------------------------- read the export back

def audio_samples(path, origin, start, duration, streams):
    """Mono analysis-rate samples of the audio over [start, start+duration) seconds from `origin`, silence-padded."""
    audio = streams["audio"]
    if audio is None:
        return None
    window = origin + start
    raw = tool(["ffmpeg", "-v", "error", "-copyts", "-i", str(path), "-map", "0:a:0", "-vn", "-af",
                f"atrim=start={sec(window)}:end={sec(window + duration)},aresample={AUDIO_RATE}", "-ac", "1",
                "-f", "s16le", "-"], binary=True)
    data = [int.from_bytes(raw[i:i + 2], "little", signed=True) for i in range(0, len(raw) - 1, 2)]
    lead = round(max(Fraction(0), audio["_start"] - window) * AUDIO_RATE)
    total = round(duration * AUDIO_RATE)
    return ([0] * lead + data + [0] * total)[:total]


def envelope(samples):
    block = AUDIO_RATE // 1000
    out = [sum(abs(x) for x in samples[i:i + block]) / block for i in range(0, len(samples) - block + 1, block)]
    mean = sum(out) / len(out) if out else 0
    return [x - mean for x in out]


def audio_lag(export_samples, source_samples, reach_ms=120):
    """Lag of the export's sound against the source's, in ms (positive: the export is later), and its correlation."""
    x, y = envelope(export_samples), envelope(source_samples)
    energy = sum(v * v for v in y)
    if len(y) < 50 or energy < 1e-6:
        return None, 0.0
    norm = (sum(v * v for v in x) * energy) ** 0.5 or 1.0
    best, best_lag = -2.0, 0
    for lag in range(-reach_ms, reach_ms + 1):
        low, high = max(0, -lag), min(len(y), len(x) - lag)
        value = sum(x[i + lag] * y[i] for i in range(low, high)) / norm
        if value > best:
            best, best_lag = value, lag
    return best_lag, round(best, 3)


def blocked_slots(production, variant, row, grid):
    """Timeline slots of a clip where a title, overlay clip or transition covers or blends the picture."""
    import production_model as pm
    start, count = row["frames"]["start_frame"], row["frames"]["duration_frames"]
    covered = set()
    for other in pm.elements(production, variant):
        frames = other["frames"]
        if other["key"] == row["key"] or frames.get("start_frame") is None or frames.get("duration_frames") is None:
            continue
        element = other["element"]
        if other["section"] == "titles" or (other["section"] == "clips" and element.get("track") != "V1") \
                or other["section"] in ("shapes", "maps"):
            covered.update(range(frames["start_frame"], frames["start_frame"] + frames["duration_frames"]))
    for other in pm.elements(production, variant):
        if other["section"] == "transitions" and other["frames"].get("duration_frames"):
            element = other["element"]
            length = other["frames"]["duration_frames"]
            if element.get("to") == row["id"]:
                covered.update(range(start, start + length))
            if element.get("from") == row["id"]:
                covered.update(range(start + count - length, start + count))
    return {slot - start for slot in covered if start <= slot < start + count}


def neutral(key, value):
    """True when `value` of the clip key `key` changes nothing: absent, or the identity of that transform (scale 1 or
    100 %, offset, position and rotation 0, opacity 100 %, crop 0), however it is written (a number, "100%", a list or
    an {x, y} / {left, top, ...} mapping whose every part is neutral). Zero is the identity for offset, position,
    rotation and crop, but not for scale or opacity, where it means nothing visible."""
    if isinstance(value, dict):
        return all(neutral(name if name in TRANSFORM_KEYS else key, part) for name, part in value.items())
    if isinstance(value, (list, tuple)):
        return all(neutral(key, part) for part in value)
    if value is None or value is False or value == "":     # (not `value in (...)`: 0 == False)
        return True
    if isinstance(value, str):
        text = value.strip().rstrip("%").strip()
        percent = value.strip().endswith("%")
        try:
            value = float(text)
        except ValueError:
            return False
        if percent and key in UNITY_KEYS:
            value /= 100
    elif isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    elif key in UNITY_KEYS and value == 100:
        value = 1                         # a percentage written without its sign
    return value == 1 if key in UNITY_KEYS else value == 0


def declared_transform(element):
    """The first key of a clip element that declares a real transform, blend or effect, else None."""
    return next((key for key in TRANSFORM_KEYS if not neutral(key, element.get(key))), None)


def verify_export(record, production, sources, export, variant="default", audio_tolerance_ms=None):
    """Read the export back. Per conformed or passthrough clip: the first and last intended picture (decoded
    signature, discriminated against the pictures just outside the range) and the audio offset against the source."""
    import production_model as pm
    root = Path(sources).resolve()
    scope = production if variant == "default" else production["variants"][variant]
    grid = pm.scope_rate(scope, production)
    export_table = load_source(export)
    problems, clips, unverified = [], [], []
    expected_slot = 1 / grid
    for a, b, k in zip(export_table["times"], export_table["times"][1:], range(len(export_table["times"]))):
        if abs((b - a) - expected_slot) > 2 * export_table["time_base"]:
            problems.append(f"export is not constant {float(grid):.3f} fps near picture {k}")
            break
    tolerance = Fraction(audio_tolerance_ms, 1000) if audio_tolerance_ms is not None else expected_slot
    media = {m["id"]: m for m in production.get("media", [])}
    rows = {r["id"]: r for r in pm.elements(production, variant) if r["section"] == "clips"}
    music_or_sfx = [r for r in pm.elements(production, variant) if r["section"] in ("sfx", "music")]
    loaded = {}
    for cid, evidence in record["clips"].items():
        row = rows[cid]
        asset = media[evidence["media"]]
        source_path = (root / asset["file"]).resolve()
        source_table = loaded.get(source_path) or loaded.setdefault(source_path, load_source(source_path))
        if source_table["source_sha256"] != evidence["source_sha256"]:
            problems.append(f"{cid}: the source file is not the one the conform evidence was made from")
            continue
        indices = expand(evidence["mapping"])
        start, count = row["frames"]["start_frame"], row["frames"]["duration_frames"]
        blocked = blocked_slots(production, variant, row, grid)
        item = {"clip": cid, "timeline_start_frame": start, "frames": count, "checks": []}
        element = row["element"]
        transform = declared_transform(element)
        fit = element.get("fit") or "contain"
        if fit not in ("contain", "cover"):
            transform = transform or f"fit={fit}"
        geometry = None
        sv, ev_ = source_table["streams"]["video"], export_table["streams"]["video"]
        if (sv.get("width"), sv.get("height")) != (ev_.get("width"), ev_.get("height")):
            geometry = (fit if fit in ("contain", "cover") else "contain", int(ev_["width"]), int(ev_["height"]))
        for label, order in (("first", range(count)), ("last", range(count - 1, -1, -1))):
            slot = next((n for n in order if n not in blocked), None)
            if transform:
                note = f"the clip carries {transform}: its picture is transformed beyond what the signature models"
            elif slot is None:
                note = "every picture of the clip is covered or blended"
            else:
                note = None
            if note:
                item["checks"].append({"which": label, "ok": True, "verified": False, "status": "unverified",
                                       "reason": note})
                unverified.append({"clip": cid, "what": f"{label} picture", "reason": note})
                continue
            frame_no = start + slot
            if frame_no >= len(export_table["ticks"]):
                item["checks"].append({"which": label, "ok": False, "status": "failed",
                                       "reason": f"export has no picture {frame_no}"})
                problems.append(f"{cid}: export is missing timeline picture {frame_no}")
                continue
            picture = signatures(export, export_table, frame_no, frame_no)[0]
            found = check_picture(picture, source_path, source_table, indices[slot], geometry=geometry)
            found.update(which=label, timeline_frame=frame_no, slot=slot,
                         inward_offset=slot if label == "first" else count - 1 - slot)
            item["checks"].append(found)
            if found["status"] == "failed":
                if found["nearest_distance"] > MATCH_TOLERANCE:
                    problems.append(f"{cid}: export {label} picture (timeline frame {frame_no}) resembles no source "
                                    f"picture (nearest {found['nearest_index']} at distance "
                                    f"{found['nearest_distance']}), intended {indices[slot]}")
                else:
                    problems.append(f"{cid}: export {label} picture (timeline frame {frame_no}) matches source "
                                    f"picture {found['nearest_index']}, intended {indices[slot]}")
            elif found["status"] == "unverified":
                unverified.append({"clip": cid, "what": f"{label} picture", "reason": found["reason"]})
        item["audio"] = audio_check(record["clips"][cid], row, source_table, export_table, export, source_path,
                                    grid, tolerance, music_or_sfx, problems)
        if item["audio"]["status"] == "unverified":
            unverified.append({"clip": cid, "what": "audio offset", "reason": item["audio"]["reason"]})
        clips.append(item)
    report = {"schema": "splice87.conform-verify/1", "export_pictures": len(export_table["ticks"]),
              "audio_tolerance_ms": ms(tolerance), "audio_resolution_ms": 1, "clips": clips,
              "problems": problems, "ok": not problems, "unverified": unverified,
              "fully_verified": not problems and not unverified,
              "evidence_level": "decoded export pictures against decoded source pictures (reduced RGB signature, "
                                "through the clip's fit) and audio envelope correlation; not a listening or visual review"}
    return report


def audio_check(evidence, row, source_table, export_table, export, source_path, grid, tolerance, others, problems):
    if not evidence.get("uses_audio") or source_table["streams"]["audio"] is None:
        return {"status": "not applicable", "reason": "the clip plays no camera sound"}
    export_streams = export_table["streams"]
    if export_streams["audio"] is None:
        problems.append(f"{evidence['clip']}: export has no audio stream but the clip plays camera sound")
        return {"status": "failed", "reason": "no audio stream in the export"}
    start, count = row["frames"]["start_frame"], row["frames"]["duration_frames"]
    window_end = start + count
    for other in others:
        frames = other["frames"]
        if frames.get("start_frame") is not None and frames.get("duration_frames") is not None \
                and frames["start_frame"] < window_end and frames["start_frame"] + frames["duration_frames"] > start:
            return {"status": "unverified", "reason": f"{other['section']} {other['id']} plays over this clip"}
    length = Fraction(count) / grid
    span = min(length, Fraction(3))
    anchor = Fraction(evidence["range"]["slot_anchor"])
    lags = []
    for label, shift in (("head", Fraction(0)), ("tail", length - span)):
        if label == "tail" and length <= 2 * span:
            continue
        mine = audio_samples(export, export_table["video_origin"], Fraction(start) / grid + shift, span, export_streams)
        theirs = audio_samples(source_path, source_table["video_origin"], anchor + shift, span, source_table["streams"])
        lag, strength = audio_lag(mine, theirs)
        lags.append({"window": label, "lag_ms": lag, "correlation": strength})
    verified = [x for x in lags if x["lag_ms"] is not None and x["correlation"] >= 0.5]
    if not verified:
        return {"status": "unverified", "reason": "no sound energy to correlate, or it is too weak against the "
                "source (mixed or processed audio)", "windows": lags}
    worst = max(abs(x["lag_ms"]) for x in verified)
    tail = None
    if export_streams["audio"].get("duration_ts") and export_streams["video"]:
        a = export_streams["audio"]
        tail = ms(a["_start"] + Fraction(int(a["duration_ts"])) * a["_base"] - export_table["video_origin"]
                  - Fraction(len(export_table["ticks"])) * (1 / grid))
    ok = worst <= tolerance * 1000
    if not ok:
        problems.append(f"{evidence['clip']}: export audio is {worst} ms from the source (tolerance {ms(tolerance)} ms)")
    return {"status": "ok" if ok else "failed", "max_abs_lag_ms": worst, "tolerance_ms": ms(tolerance),
            "windows": lags, "export_audio_beyond_picture_ms": tail}


# ---------------------------------------------------------------------------------------------- command line

def carrier_wav_pcm(source):
    """Read the entire RIFF container, including chunks after data that ffprobe may omit."""
    pcm = hashlib.sha256()
    samples = None
    fmt_seen = encoder_seen = False
    expected_fmt = struct.pack("<HHIIHH", 1, 2, 48000, 192000, 4, 16)
    with source.open("rb") as stream:
        limit = os.fstat(stream.fileno()).st_size
        header = stream.read(12)
        if (len(header) != 12 or header[:4] != b"RIFF" or header[8:] != b"WAVE"
                or int.from_bytes(header[4:8], "little") + 8 != limit):
            raise ConformRefused("expected one complete RIFF/WAVE container")
        while stream.tell() < limit:
            header = stream.read(8)
            if len(header) != 8:
                raise ConformRefused("truncated RIFF chunk header")
            kind, size = struct.unpack("<4sI", header)
            if stream.tell() + size + size % 2 > limit:
                raise ConformRefused("RIFF chunk exceeds container length")
            if kind == b"fmt ":
                if fmt_seen or size not in (16, 18) or stream.read(size) != expected_fmt + bytes(size - 16):
                    raise ConformRefused("expected one stereo, 48 kHz, 16-bit integer PCM format chunk")
                fmt_seen = True
            elif kind in (b"data", b"JUNK", b"PAD "):
                if kind == b"data":
                    if not fmt_seen or samples is not None or not size or size % 4:
                        raise ConformRefused("expected one aligned PCM data chunk following fmt")
                    samples = size // 4
                remaining = size
                while remaining:
                    block = stream.read(min(remaining, 65536))
                    if not block:
                        raise ConformRefused("truncated RIFF chunk payload")
                    if kind == b"data":
                        pcm.update(block)
                    elif block.count(0) != len(block):
                        raise ConformRefused("only zero-filled RIFF padding is supported")
                    remaining -= len(block)
            elif kind == b"LIST":
                # Only a single INFO/ISFT encoder string is permitted inside the LIST.
                if encoder_seen or not 14 <= size <= 268:
                    raise ConformRefused("unsupported RIFF LIST metadata")
                payload = stream.read(size)
                length = int.from_bytes(payload[8:12], "little")
                terminator = 12 + length - 1
                if (payload[:8] != b"INFOISFT" or length < 2 or 12 + length + length % 2 != len(payload)
                        or payload[terminator:] != bytes(1 + length % 2)
                        or any(c < 32 or c > 126 for c in payload[12:terminator])):
                    raise ConformRefused("only a printable INFO/ISFT encoder entry is supported")
                encoder_seen = True
            else:
                raise ConformRefused(f"unsupported RIFF chunk {kind!r}; source timing metadata cannot be ruled out")
            if size % 2 and stream.read(1) != b"\0":
                raise ConformRefused("invalid RIFF word alignment")
    if samples is None or samples % 1600:
        raise ConformRefused("complete source PCM must fill a whole number of 30 fps frames")
    return samples, pcm.hexdigest()


def prepare_pcm_carrier(plan_path, audio_id, folder):
    """Prepare a separate 30 fps movie for one declared audio row. Publish the lineage receipt last."""
    plan_path = Path(plan_path).resolve(strict=True)
    raw_plan = plan_path.read_bytes()
    plan = json.loads(raw_plan)
    if not isinstance(plan, dict) or Fraction(str(plan.get("fps"))) != 30:
        raise ConformRefused("PCM carriers require an exact 30 fps native plan")
    audio_rows = plan.get("audio")
    if not isinstance(audio_rows, list) or not all(isinstance(r, dict) for r in audio_rows):
        raise ConformRefused("the native plan requires an explicit audio list")
    rows = [r for r in audio_rows if r.get("id") == audio_id]
    if len(rows) != 1:
        raise ConformRefused("identify exactly one explicit native audio row")
    row = rows[0]
    sound = intent._audio_use(row.get("source_audio", "included"))
    if (row.get("audio") is False or row.get("muted") or row.get("enabled") is False or row.get("disabled")
            or sound not in ("included", "ducked")):
        raise ConformRefused("the audio row does not authorize audible playback")
    if any(key in row for key in RETIME_KEYS):
        raise ConformRefused("PCM carrier preparation requires a normal-speed audio row")
    source_path = row.get("path")
    if not isinstance(source_path, str):
        raise ConformRefused("the audio row needs an absolute source path")
    source = Path(source_path)
    if not source.is_absolute() or source.suffix.lower() != ".wav" or row.get("src") != source.name:
        raise ConformRefused("the audio row must identify a WAV by exact basename and absolute path")
    source = source.resolve(strict=True)

    def file_digest(path):
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    source_sha = file_digest(source)
    declared = row.get("source_sha256")
    if not isinstance(declared, str) or source_sha != declared.lower():
        raise ConformRefused("the native audio row must declare the matching source SHA-256")

    def probe(path):
        return json.loads(tool(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)]))

    samples, pcm_sha = carrier_wav_pcm(source)
    original = probe(source)
    metadata = original["format"]
    streams = original["streams"]
    if (metadata["format_name"] != "wav" or set(metadata.get("tags", {})) - {"encoder"} or len(streams) != 1
            or streams[0].get("codec_name") != "pcm_s16le" or streams[0].get("channels") != 2
            or streams[0].get("sample_rate") != "48000" or streams[0].get("start_pts", 0) != 0
            or streams[0].get("channel_layout", "stereo") != "stereo"):
        raise ConformRefused("expected one zero-origin, stereo 48 kHz PCM16 WAV stream with no timing metadata")
    def frame(value):
        # JSON numbers use the nearest float for repeating frame times such as 1/30.
        if type(value) not in (float, int):
            raise ConformRefused("native marks must be numeric seconds")
        index = round(Fraction(str(value)) * 30)
        if value != index / 30:
            raise ConformRefused("source and timeline marks must be on the 30 fps frame grid")
        return index

    start, end = frame(row["t0"]), frame(row["t1"])
    low = frame(row.get("sourceIn", 0))
    high = low + end - start if row.get("sourceOut") is None else frame(row["sourceOut"])
    if start < 0 or end <= start or low < 0 or high - low != end - start or high * 1600 > samples:
        raise ConformRefused("timeline and source must specify matching in-bounds 30 fps frame intervals")

    folder = Path(folder).absolute()
    folder.mkdir()                         # exclusive ownership; a retry cannot overwrite previous evidence
    renders = folder / "renders"              # existing intent checks recognize derivatives here before lineage registration
    movie = renders / f"{source.stem}-{source_sha[:12]}-30fps.mov"
    receipt = folder / "lineage.json"
    pending_path = folder / ".lineage.tmp"
    try:
        renders.mkdir()
        frames = samples // 1600
        tool(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-n", "-f", "lavfi", "-i",
              f"color=c=black:s=320x180:r=30,trim=end_frame={frames}", "-i", str(source),
              "-map", "0:v:0", "-map", "1:a:0", "-map_metadata", "-1", "-c:v", "libx264",
              "-pix_fmt", "yuv420p", "-c:a", "copy", "-movie_timescale", "48000", str(movie)])
        video, audio = probe(movie)["streams"]
        if (video["codec_type"] != "video" or audio["codec_name"] != "pcm_s16le" or audio["channels"] != 2
                or audio["sample_rate"] != "48000" or audio.get("channel_layout") != "stereo" or video["start_pts"] != 0 or audio["start_pts"] != 0
                or Fraction(video["avg_frame_rate"]) != 30 or int(video["nb_frames"]) != frames
                or Fraction(video["time_base"]) * video["duration_ts"] * 30 != frames
                or Fraction(audio["time_base"]) * audio["duration_ts"] * 48000 != samples):
            raise ConformRefused("carrier stream origins, rates or lengths differ")
        digest = tool(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(movie), "-map", "0:a:0",
                       "-c:a", "pcm_s16le", "-f", "hash", "-hash", "sha256", "-"]).strip()
        if digest != "SHA256=" + pcm_sha or file_digest(source) != source_sha or plan_path.read_bytes() != raw_plan:
            raise ConformRefused("full stereo PCM, source or input plan changed during preparation")
        result = dict(schema="splice87.pcm-carrier/1", plan=str(plan_path), plan_sha256=hashlib.sha256(raw_plan).hexdigest(),
                      audio_id=audio_id, source=dict(path=str(source), sha256=source_sha),
                      carrier=dict(path=str(movie), sha256=file_digest(movie), video_rate="30/1"),
                      pcm=dict(sha256=pcm_sha, format="s16le", channels=2, layout="stereo", rate=48000, samples=samples,
                               source_range_samples=[low * 1600, high * 1600]))
        with pending_path.open("x") as pending:
            json.dump(result, pending, indent=2)
            pending.write("\n")
        os.replace(pending_path, receipt)
        return result
    except BaseException:
        movie.unlink(missing_ok=True)
        pending_path.unlink(missing_ok=True)
        if renders.is_dir():
            renders.rmdir()
        folder.rmdir()
        raise


def _fraction(value):
    try:
        return Fraction(value)
    except (ValueError, ZeroDivisionError) as exc:
        raise argparse.ArgumentTypeError("expected exact seconds as a decimal or fraction") from exc


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    pcm = sub.add_parser("prepare-pcm-carrier", help="prepare a verified 30 fps MOV for an explicit native audio row")
    pcm.add_argument("--plan", required=True)
    pcm.add_argument("--audio-id", required=True)
    pcm.add_argument("--folder", required=True, help="a new folder for the MOV and its lineage receipt")
    r = sub.add_parser("range")
    r.add_argument("file")
    r.add_argument("--in", dest="start", type=_fraction, required=True)
    r.add_argument("--frames", type=int, required=True)
    r.add_argument("--rate", type=_fraction, required=True)
    r.add_argument("--between-frames", choices=("refuse", "display"), default="refuse")
    r.add_argument("--confirmed-shot", type=_fraction, nargs=2)
    r.add_argument("--allow-cross-shot", action="store_true")
    r.add_argument("--reason")
    r.add_argument("--speed", default="1")
    an = sub.add_parser("analyze")
    an.add_argument("--production", required=True)
    an.add_argument("--sources", required=True)
    an.add_argument("--variant", default="default")
    an.add_argument("--spec")
    v = sub.add_parser("verify")
    v.add_argument("--evidence", required=True)
    v.add_argument("--production", required=True)
    v.add_argument("--sources", required=True)
    v.add_argument("--export", required=True)
    v.add_argument("--variant", default="default")
    v.add_argument("--audio-tolerance-ms", type=int)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "prepare-pcm-carrier":
            print(json.dumps(prepare_pcm_carrier(a.plan, a.audio_id, a.folder), indent=2))
            return 0
        if a.cmd == "range":
            check_speed(a.speed)
            table = load_source(a.file)
            evidence = plan_range(table, start=a.start, frames=a.frames, rate=a.rate, between_frames=a.between_frames,
                                  shot=tuple(a.confirmed_shot) if a.confirmed_shot else None,
                                  allow_cross_shot=a.allow_cross_shot, reason=a.reason)
            print(json.dumps(evidence, indent=2))
            return 0
        production = json.loads(Path(a.production).read_text())
        if a.cmd == "analyze":
            spec = json.loads(Path(a.spec).read_text()) if a.spec else None
            result = analyze_production(production, a.sources, a.variant, spec)
            result.pop("tables")
            print(json.dumps(result, indent=2))
            return 0 if not result["refused"] else 2
        record = json.loads(Path(a.evidence).read_text())
        report = verify_export(record, production, a.sources, a.export, a.variant, a.audio_tolerance_ms)
        print(json.dumps(report, indent=2))
        return 0 if report["ok"] else 1
    except ConformRefused as error:
        print(json.dumps({"ok": False, "refused": error.reason, "alternatives": list(error.alternatives),
                          "evidence": error.evidence}, indent=2))
        return 2
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        print(f"source_conform: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
