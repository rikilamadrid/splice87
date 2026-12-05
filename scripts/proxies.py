#!/usr/bin/env python3
"""Editing proxies for the FableCut path (stdlib + ffmpeg/ffprobe).

A proxy is a constant-frame-rate, at-most-1080p, short-GOP H.264/AAC copy of a camera source. It exists so a
browser-composited editor can scrub and export a draft quickly. It is never a master: final renders read the
ORIGINAL media (the canonical production still names the originals, with their sha256).

  proxies.py build --production P.json --sources DIR --proxies DIR [--variant V] [--height 1080] [--gop 15]
                   [--crf 20] [--out MAP.json]

Layout: DIR/<source sha256>/<sha12>-<H>p-<num>_<den>fps-g<GOP>.mp4 plus a sidecar .json. The key is the source
digest and the settings, so a proxy is reused by every production that names the same bytes and never copied twice.

Mapping of source frames to proxy frames (the timing contract):
  * the proxy keeps the source clock: proxy time t is source time t; there is no offset, trim or retime. The
    production's `in` seconds / `in_frame` therefore address the same picture in the original and the proxy.
  * a variable-frame-rate source becomes constant rate with ffmpeg's `fps` filter (nearest-timestamp rounding):
    proxy frame n shows the source picture current at time n / rate (frames are duplicated or dropped where the
    source cadence differs). A source at another constant rate (24, 25, 29.97 into 30) is resampled the same way.
  * verification compares first and last video timestamps and the duration of proxy and source; any difference of
    one frame or more fails the proxy (nothing is recorded as usable).
Images and audio files are passed through unchanged (small, no GOP cost); they appear under `passthrough`."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from fractions import Fraction
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import production_model as pm  # noqa: E402

SCHEMA = "splice87.proxies/1"
DEFAULTS = {"height": 1080, "gop": 15, "crf": 20, "preset": "veryfast", "audio_bitrate": "160k"}


class ProxyError(RuntimeError):
    pass


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _run(cmd, timeout=None):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ProxyError(f"{cmd[0]} failed: {e}") from e
    if out.returncode:
        raise ProxyError(f"{cmd[0]} exited {out.returncode}: {out.stderr.strip()[-600:]}")
    return out.stdout


def probe(path):
    """Video geometry and clock: width, height, has_audio, first/last video pts, packet count, duration."""
    doc = json.loads(_run(["ffprobe", "-v", "error", "-show_entries", "stream=index,codec_type,width,height",
                           "-of", "json", str(path)], 120))
    video = next((s for s in doc.get("streams", []) if s.get("codec_type") == "video"), None)
    if video is None:
        raise ProxyError(f"{path}: no video stream")
    has_audio = any(s.get("codec_type") == "audio" for s in doc["streams"])
    raw = _run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time",
                "-of", "csv=p=0", str(path)], 600)
    pts = sorted(float(x) for x in (line.split(",")[0].strip() for line in raw.splitlines()) if x not in ("", "N/A"))
    if not pts:
        raise ProxyError(f"{path}: no video packets")
    return {"width": video["width"], "height": video["height"], "has_audio": has_audio,
            "first_pts": pts[0], "last_pts": pts[-1], "frames": len(pts)}


def target_size(width, height, max_height):
    """Fit inside (long edge 16/9 * max_height, short edge max_height), never upscale, even dimensions."""
    long_cap = int(round(max_height * 16 / 9 / 2) * 2)
    box_w, box_h = (long_cap, max_height) if width >= height else (max_height, long_cap)
    scale = min(1.0, box_w / width, box_h / height)
    even = lambda v: max(2, int(round(v * scale / 2) * 2))  # noqa: E731
    return (width, height) if scale == 1.0 and width % 2 == 0 and height % 2 == 0 else (even(width), even(height))


def settings_key(rate, s):
    """Every encode setting is in the name, so a different --crf never reuses an old proxy. Defaults keep the
    short name, which leaves proxies made with the defaults reusable."""
    key = f"{s['height']}p-{rate.numerator}_{rate.denominator}fps-g{s['gop']}"
    extra = [f"{k}{s[k]}" for k in ("crf", "preset", "audio_bitrate") if s[k] != DEFAULTS[k]]
    return "-".join([key, *extra])


def ffmpeg_command(source, dest, rate, size, has_audio, s):
    vf = f"fps={rate.numerator}/{rate.denominator},scale={size[0]}:{size[1]}:flags=bicubic,format=yuv420p"
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source), "-map", "0:v:0"]
    if has_audio:
        cmd += ["-map", "0:a:0"]
    cmd += ["-vf", vf, "-fps_mode", "cfr", "-c:v", "libx264", "-preset", s["preset"], "-crf", str(s["crf"]),
            "-g", str(s["gop"]), "-keyint_min", str(s["gop"]), "-sc_threshold", "0", "-pix_fmt", "yuv420p"]
    cmd += ["-c:a", "aac", "-b:a", s["audio_bitrate"], "-af", "aresample=async=1:first_pts=0"] if has_audio else ["-an"]
    return cmd + ["-movflags", "+faststart", "-f", "mp4", str(dest)]


def timing_check(src, prx, rate):
    """Offset and end drift between source and proxy video clocks, judged against one frame."""
    frame = float(1 / rate)
    offset = prx["first_pts"] - src["first_pts"]
    src_end = src["last_pts"] + frame
    prx_end = prx["last_pts"] + frame
    end_delta = prx_end - src_end
    problems = []
    if abs(offset) >= frame:
        problems.append(f"first frame offset {offset:+.4f}s")
    if abs(end_delta) >= frame:
        problems.append(f"end differs by {end_delta:+.4f}s")
    if abs((prx["last_pts"] - prx["first_pts"]) - (src["last_pts"] - src["first_pts"])) >= frame:
        problems.append("duration differs by one frame or more")
    return {"source_first_pts": round(src["first_pts"], 6), "proxy_first_pts": round(prx["first_pts"], 6),
            "offset_s": round(offset, 6), "end_delta_s": round(end_delta, 6), "frame_s": round(frame, 6),
            "ok": not problems, "problems": problems}


def make_proxy(source, folder, sha, rate, settings):
    """Write (or reuse) one proxy; return its mapping record. Failure leaves no usable file behind."""
    s = {**DEFAULTS, **settings}
    key = settings_key(rate, s)
    dest = Path(folder) / sha / f"{sha[:12]}-{key}.mp4"
    sidecar = dest.with_suffix(".json")
    if dest.is_file() and sidecar.is_file():
        record = json.loads(sidecar.read_text())
        if record.get("source_sha256") == sha and record.get("timing", {}).get("ok") \
                and record.get("proxy_sha256") == digest(dest):
            return {**record, "reused": True, "generation_s": 0.0}
    src = probe(source)
    size = target_size(src["width"], src["height"], s["height"])
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(f"{dest.stem}.{os.getpid()}.part.mp4")     # concurrent builds never share a part file
    started = time.monotonic()
    try:
        _run(ffmpeg_command(source, part, rate, size, src["has_audio"], s))
        prx = probe(part)
        timing = timing_check(src, prx, rate)
        if not timing["ok"]:
            raise ProxyError(f"{source}: proxy timing check failed: {'; '.join(timing['problems'])}")
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)
    record = {"source_sha256": sha, "proxy_sha256": digest(dest), "proxy": str(dest),
              "rate": {"numerator": rate.numerator, "denominator": rate.denominator},
              "frames": prx["frames"], "width": prx["width"], "height": prx["height"],
              "source_frames": src["frames"], "source_size": [src["width"], src["height"]],
              "audio": src["has_audio"], "bytes": dest.stat().st_size, "timing": timing, "settings": s}
    sidecar.write_text(json.dumps(record, indent=2) + "\n")
    return {**record, "reused": False, "generation_s": round(time.monotonic() - started, 2)}


def build_map(production, sources, folder, variant="default", **settings):
    """Proxy every video the plan uses; the mapping names each source by relative file, id and digest."""
    scope = production if variant == "default" else production["variants"][variant]
    rate = pm.scope_rate(scope, production)
    rate = Fraction(rate)
    root = Path(sources).resolve()
    entries, passthrough = {}, []
    for media in production.get("media", []):
        if media.get("kind") != "video":
            passthrough.append(media["id"])
            continue
        path = (root / media["file"]).resolve()
        sha = digest(path)
        if media.get("sha256") and media["sha256"].lower() != sha:
            raise ProxyError(f"{media['id']}: source digest does not match the canonical asset")
        record = make_proxy(path, folder, sha, rate, settings)
        record.update(source=media["file"], staged=f"proxy/{sha[:12]}-{Path(media['file']).stem}.mp4")
        entries[media["id"]] = record
    return {"schema": SCHEMA, "media": "proxy", "master": "never (finals render from the original media)",
            "rate": {"numerator": rate.numerator, "denominator": rate.denominator},
            "settings": {**DEFAULTS, **settings}, "entries": entries, "passthrough": passthrough,
            "bytes": sum(e["bytes"] for e in entries.values())}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--production", required=True)
    b.add_argument("--sources", required=True)
    b.add_argument("--proxies", required=True)
    b.add_argument("--variant", default="default")
    b.add_argument("--height", type=int, default=DEFAULTS["height"])
    b.add_argument("--gop", type=int, default=DEFAULTS["gop"])
    b.add_argument("--crf", type=int, default=DEFAULTS["crf"])
    b.add_argument("--out")
    a = ap.parse_args(argv)
    try:
        mapping = build_map(json.loads(Path(a.production).read_text()), a.sources, a.proxies, a.variant,
                            height=a.height, gop=a.gop, crf=a.crf)
    except (ProxyError, pm.ProductionError, OSError, ValueError) as e:
        print(e, file=sys.stderr)
        return 1
    text = json.dumps(mapping, indent=2) + "\n"
    if a.out:
        Path(a.out).write_text(text)
    print(text if not a.out else f"{len(mapping['entries'])} proxies, {mapping['bytes']} bytes -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
