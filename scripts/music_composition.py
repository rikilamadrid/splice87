#!/usr/bin/env python3
"""Render a beat-indexed independent edit from aligned camera views and a music master."""

import argparse
from array import array
import json
import math
from pathlib import Path
import subprocess
import sys

import exclusive_publish
import lifecycle
import scratch
import storage


def invoke(*args, capture=False, timeout=180):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE if capture else None,
                          timeout=timeout).stdout


def ffmpeg(*args):
    invoke("ffmpeg", "-hide_banner", "-loglevel", "error", "-filter_complex_threads", "2", "-nostdin", *args)


def probe(path):
    data = invoke("ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json",
                  str(path), capture=True, timeout=30)
    return json.loads(data)


def envelope(path, start, duration):
    rate = 8000
    data = invoke("ffmpeg", "-v", "error", "-ss", str(start), "-i", str(path),
                  "-t", str(duration), "-vn", "-ac", "1", "-ar", str(rate),
                  "-f", "s16le", "-", capture=True, timeout=45)
    samples = array("h", data)
    if sys.byteorder != "little":
        samples.byteswap()
    step = rate // 100
    levels = [math.log1p(math.sqrt(sum(x * x for x in samples[i:i+step]) / step))
              for i in range(0, len(samples) - step + 1, step)]
    return [b - a for a, b in zip(levels, levels[1:])]


def align(reference, camera, start, span, limit):
    """Return seconds to add to the reference time when seeking into the camera."""
    margin = round(limit * 100)
    needle = envelope(reference, start, span)
    haystack = envelope(camera, start - limit, span + 2 * limit)
    if len(needle) < span * 90 or len(haystack) < len(needle) + 2 * margin - 2:
        raise ValueError("sync needs a longer audible window away from the source boundaries")
    scale = math.sqrt(sum(x * x for x in needle))
    if scale < 0.1:
        raise ValueError("reference has too little onset variation for reliable sync")
    scores = []
    for index in range(min(2 * margin + 1, len(haystack) - len(needle) + 1)):
        window = haystack[index:index+len(needle)]
        power = math.sqrt(sum(x * x for x in window))
        score = sum(a * b for a, b in zip(needle, window)) / (scale * power) if power else 0
        scores.append((score, index))
    peak, index = max(scores)
    other = max((value for value, pos in scores if abs(pos-index) > 10), default=0)
    if peak < 0.35 or peak - other < 0.08 or index in {0, 2 * margin}:
        raise ValueError(f"ambiguous sync (peak {peak:.2f}, alternate {other:.2f}); choose a distinct shared cue")
    return {"offset_seconds": (index-margin) / 100, "correlation": round(peak, 3),
            "alternate": round(other, 3), "resolution_seconds": 0.01}


def source(path, base):
    result = (base / path).resolve()
    if not result.is_file():
        raise ValueError(f"source is missing: {result}")
    return result


def read_plan(plan):
    data = json.loads(plan.read_text())
    width, height = data.get("size", [1280, 720])
    fps = data.get("fps", 30)
    if not (64 <= width <= 3840 and 64 <= height <= 3840 and width % 2 == height % 2 == 0 and 1 <= fps <= 60):
        raise ValueError("use an even canvas up to 3840 pixels per side, at up to 60 fps")
    data["size"], data["fps"] = (width, height), fps
    beats = data["beats"]
    if len(beats) < 2 or beats[0] != 0 or any(not math.isfinite(t) for t in beats) or any(
            b <= a for a, b in zip(beats, beats[1:])):
        raise ValueError("beats must be finite, increasing, and start at zero")
    beats = [round(beat * fps) / fps for beat in beats]
    if any(b <= a for a, b in zip(beats, beats[1:])):
        raise ValueError("two beat markers resolve to the same output frame")
    data["beats"] = beats
    cuts = data["cuts"]
    if not 1 <= len(cuts) <= 120 or len(cuts) != len({cut["beat"] for cut in cuts}):
        raise ValueError("use 1–120 cuts with distinct starting beats")
    indexes = [cut["beat"] for cut in cuts]
    if indexes != sorted(indexes) or indexes[0] != 0 or indexes[-1] >= len(beats)-1:
        raise ValueError("cuts must be chronologically ordered and start at beat zero")
    data["music"] = source(data["music"], plan.parent)
    for view in data["views"].values():
        view["file"] = source(view["file"], plan.parent)
        x, y = view.get("center", [0.5, 0.5])
        if not (0 <= x <= 1 and 0 <= y <= 1 and 1 <= view.get("zoom", 1) <= 6):
            raise ValueError("view centers use normalized source coordinates and zoom must be between 1 and 6")
    data["cuts"] = [(cut, beats[index], beats[end])
                    for cut, index, end in zip(cuts, indexes, (*indexes[1:], len(beats)-1))]
    return data


def prepare(segment, settings, base):
    cut, begin, end = segment
    width, height = settings["size"]
    fps = settings["fps"]
    duration = end - begin
    names = cut["views"]
    if len(names) not in (1, 2, 3):
        raise ValueError("each cut needs one, two or three camera views")
    panel_width = width // len(names) // 2 * 2
    inputs, filters, panels = [], [], []
    for index, name in enumerate(names):
        view = settings["views"][name]
        seek = begin + view.get("offset", 0)
        if not 0 <= seek <= view["duration"] - duration + 0.025:
            raise ValueError(f"{name} cannot supply cut {begin:g}–{end:g} at offset {view.get('offset', 0):g}")
        x, y = view.get("center", [0.5, 0.5])
        zoom = view.get("zoom", 1)
        ratio = panel_width / height
        inputs += ["-ss", str(seek), "-t", str(duration), "-i", str(view["file"])]
        chain = (f"[{index}:v]fps={fps},setsar=1,crop=min(iw\\,ih*{ratio})/{zoom}:"
                 f"min(ih\\,iw/{ratio})/{zoom}:max(0\\,min(iw-ow\\,iw*{x}-ow/2)):"
                 f"max(0\\,min(ih-oh\\,ih*{y}-oh/2)),scale={panel_width}:{height},format=yuv444p")
        label = f"panel{index}"
        filters.append(f"{chain}[{label}]")
        panels.append(f"[{label}]")
    filters.append(f"{''.join(panels)}{'hstack=inputs=' + str(len(names)) if len(names) > 1 else 'null'},"
                   f"pad={width}:{height}:(ow-iw)/2:0:black[assembled]")
    label = "assembled"
    if "color_beats" in cut:
        first, last = (settings["beats"][index] - begin for index in cut["color_beats"])
        if not 0 <= first < last <= duration:
            raise ValueError("color transition must span two beats inside the cut")
        filters.append(f"[{label}]hue=s=clip((t-{first})/{last-first}\\,0\\,1)[graded]")
        label = "graded"
    if "point" in cut:
        x, y = cut["point"]
        if not (0.03 <= x <= 0.97 and 0.03 <= y <= 0.97):
            raise ValueError("annotation must fit inside the canvas")
        side = max(10, height // 17)
        filters.append(f"[{label}]drawbox=x={int(x*width)-side//2}:y={int(y*height)-side//2}:"
                       f"w={side}:h={side}:t=3:color=0xffd034[annotated]")
        label = "annotated"
    if cut.get("waveform"):
        index = inputs.count("-i")
        inputs += ["-ss", str(settings.get("music_start", 0) + begin), "-t", str(duration),
                   "-i", str(settings["music"])]
        strip_height = max(16, height // (3 if "type_mask" in cut else 10))
        strip_width = width * 3 // 4
        wave_y = "(H-h)/2" if "type_mask" in cut else "H-h-H/16"
        filters += [f"[{index}:a]showwaves=s={strip_width}x{strip_height}:mode=cline:r={fps}:"
                    "colors=0xffd034,format=rgba,colorkey=0x000000:0.09:0.04[wave]",
                    f"[{label}][wave]overlay=x=(W-w)/2:y={wave_y}[waveform]"]
        label = "waveform"
    if "type_mask" in cut:
        mask = source(cut["type_mask"], base)
        index = inputs.count("-i")
        inputs += ["-loop", "1", "-framerate", str(fps), "-i", str(mask)]
        filters += [f"[{index}:v]scale={width}:{height},format=gray[mask]",
                    f"[{label}]format=rgba[fill]",
                    "[fill][mask]alphamerge[glyphs]",
                    f"color=0x101018:s={width}x{height}:r={fps}[background]",
                    "[background][glyphs]overlay=shortest=1[typography]"]
        label = "typography"
    filters.append(f"[{label}]format=yuv420p[out]")
    return inputs, ";".join(filters)


def render(plan, output):
    if output.exists() or not output.parent.is_dir():
        raise ValueError("output must be a new file in an existing directory")
    policy = storage.load_policy()
    if lifecycle.is_protected(output.parent, policy):
        raise ValueError("the destination is inside a protected production")
    data = read_plan(plan)
    duration = data["beats"][-1]
    audio = probe(data["music"])
    if (str(output.suffix).lower() != ".mp4" or not 0 < duration <= 600
            or not any(s["codec_type"] == "audio" for s in audio["streams"])
            or not 0 <= data.get("music_start", 0) <= float(audio["format"]["duration"]) - duration + 0.025):
        raise ValueError("provide a supported audio source covering the full edit and an MP4 output (max 10 minutes)")
    for view in data["views"].values():
        view["duration"] = float(probe(view["file"])["format"]["duration"])
    storage.gate(output.parent, "render", need_gb=1, policy=policy)
    with scratch.job_dir("music-composition", budget_gib=1) as job:
        work = Path(job)
        for index, segment in enumerate(data["cuts"]):
            inputs, graph = prepare(segment, data, plan.parent)
            ffmpeg(*inputs, "-filter_complex", graph, "-map", "[out]", "-an", "-threads", "2",
                   "-c:v", "libx264", "-preset", "fast", "-crf", "19", "-t",
                   str(segment[2]-segment[1]), str(work / f"{index:03d}.mp4"))
            job.check()
        listing = work / "cuts.txt"
        listing.write_text("".join(f"file '{index:03d}.mp4'\n" for index in range(len(data["cuts"]))))
        temporary = work / "composed.mp4"
        ffmpeg("-f", "concat", "-safe", "1", "-i", str(listing), "-ss", str(data.get("music_start", 0)),
               "-i", str(data["music"]), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac",
               "-t", str(duration), "-movflags", "+faststart", str(temporary))
        observed = probe(temporary)
        if abs(float(observed["format"]["duration"]) - duration) > 2 / data["fps"]:
            raise ValueError("rendered duration differs from the cut plan by more than two frames")
        job.check()
        exclusive_publish.publish_copy(temporary, output)
    return {"output": str(output), "duration": float(observed["format"]["duration"]), "cuts": len(data["cuts"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    syncing = commands.add_parser("sync", help="measure audio alignment from one shared passage")
    syncing.add_argument("reference", type=Path)
    syncing.add_argument("camera", type=Path)
    syncing.add_argument("--at", type=float, required=True)
    syncing.add_argument("--span", type=float, default=6)
    syncing.add_argument("--limit", type=float, default=2)
    rendering = commands.add_parser("render")
    rendering.add_argument("plan", type=Path)
    rendering.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "sync":
            if not (0.2 <= args.limit <= 5 and 2 <= args.span <= 30 and args.limit <= args.at):
                raise ValueError("sync needs a 2–30 second passage and a 0.2–5 second search radius")
            result = align(args.reference, args.camera, args.at, args.span, args.limit)
        else:
            result = render(args.plan.resolve(), args.output.absolute())
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError, storage.StorageRefused) as exc:
        parser.exit(2, f"{exc}\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
