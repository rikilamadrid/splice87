"""Episode rituals · ffmpeg encode, verification and contact sheets (standard library + ffmpeg/ffprobe)."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path


def _ffmpeg():
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("ffmpeg not found")
    return exe


def h264_cmd(out, w, h, fps, audio=None, crf=16, pix_in="rgb24"):
    cmd = [_ffmpeg(), "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", pix_in, "-s", f"{w}x{h}",
           "-r", str(fps), "-i", "-"]
    if audio:
        cmd += ["-i", str(audio)]
    cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-pix_fmt", "yuv420p",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-movflags", "+faststart"]
    if audio:
        cmd += ["-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-shortest"]
    return cmd + [str(out)]


def prores4444_cmd(out, w, h, fps):
    return [_ffmpeg(), "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{w}x{h}",
            "-r", str(fps), "-i", "-", "-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le",
            "-alpha_bits", "16", "-vendor", "apl0", str(out)]


class Writer:
    """Feeds frames to one or two ffmpeg processes: an opaque H.264 master and an optional ProRes 4444 alpha."""

    def __init__(self, out_mp4, w, h, fps, out_alpha=None, audio=None, crf=16):
        self.w, self.h = w, h
        self.p = subprocess.Popen(h264_cmd(out_mp4, w, h, fps, audio, crf), stdin=subprocess.PIPE)
        self.pa = subprocess.Popen(prores4444_cmd(out_alpha, w, h, fps), stdin=subprocess.PIPE) if out_alpha else None

    def write(self, rgb, rgba=None):
        self.p.stdin.write(rgb.tobytes())
        if self.pa is not None and rgba is not None:
            self.pa.stdin.write(rgba.tobytes())

    def close(self):
        rc = 0
        for proc in (self.p, self.pa):
            if proc is None:
                continue
            proc.stdin.close()
            rc |= proc.wait()
        if rc:
            raise RuntimeError("ffmpeg failed")


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "stream=codec_name,pix_fmt,width,height,r_frame_rate,nb_frames,codec_type:format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


ALPHA_PIX_PREFIXES = ("yuva", "rgba", "bgra", "argb", "abgr", "gbrap", "ya")


def has_alpha(pix_fmt):
    return bool(pix_fmt) and pix_fmt.startswith(ALPHA_PIX_PREFIXES)


def _rate(r):
    try:
        n, d = (str(r).split("/") + ["1"])[:2]
        return float(n) / float(d)
    except (ValueError, ZeroDivisionError):
        return None


def _decoded_frames(path):
    """Frames actually decoded (ffprobe -count_frames decodes the whole stream)."""
    out = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                          "stream=nb_read_frames", "-of", "json", str(path)], capture_output=True, text=True)
    try:
        return int(json.loads(out.stdout)["streams"][0]["nb_read_frames"])
    except (ValueError, KeyError, IndexError, TypeError):
        return None


def verify(path, expect=None):
    """ffprobe facts plus a full decode; returns a dict with ok, errors and stream facts.

    `expect` (optional) is compared with what was decoded: `frames`, `width`, `height`, `fps`, `alpha` (True: the
    pixel format must carry an alpha channel), `codec`. Any difference is listed in `mismatches` and makes ok False.
    """
    expect = expect or {}
    path = Path(path)
    if not path.is_file() or path.stat().st_size == 0:
        return {"path": str(path), "ok": False, "decode_errors": "file missing or empty", "mismatches": ["missing"]}
    try:
        info = probe(path)
    except subprocess.CalledProcessError as e:
        return {"path": str(path), "ok": False, "decode_errors": (e.stderr or "ffprobe failed").strip()[:500],
                "mismatches": ["unreadable"]}
    dec = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "null", "-"], capture_output=True,
                         text=True)
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
    frames = _decoded_frames(path) if v else None
    fps = _rate(v.get("r_frame_rate"))
    facts = {"codec": v.get("codec_name"), "pix_fmt": v.get("pix_fmt"), "width": v.get("width"),
             "height": v.get("height"), "fps": fps, "frames": frames}
    mismatches = []
    if not v:
        mismatches.append("no video stream")
    for k in ("frames", "width", "height", "codec"):
        if k in expect and expect[k] is not None and facts[k] != expect[k]:
            mismatches.append(f"{k}: expected {expect[k]}, decoded {facts[k]}")
    if expect.get("fps") is not None and (fps is None or abs(fps - float(expect["fps"])) > 1e-3):
        mismatches.append(f"fps: expected {expect['fps']}, decoded {fps}")
    if "alpha" in expect and expect["alpha"] is not None and has_alpha(facts["pix_fmt"]) != bool(expect["alpha"]):
        mismatches.append(f"alpha: expected {'an' if expect['alpha'] else 'no'} alpha channel, "
                          f"pix_fmt {facts['pix_fmt']}")
    decoded = dec.returncode == 0 and not dec.stderr.strip()
    return {"path": str(path), "ok": decoded and not mismatches, "decode_errors": dec.stderr.strip()[:500],
            "mismatches": mismatches, "codec": facts["codec"], "pix_fmt": facts["pix_fmt"],
            "size": f"{v.get('width')}x{v.get('height')}", "fps": v.get("r_frame_rate"), "frames": frames,
            "duration": float(info.get("format", {}).get("duration", 0) or 0),
            "audio": any(s.get("codec_type") == "audio" for s in info.get("streams", []))}


def contact_sheet(path, out, cols=4, rows=3, width=480):
    """Evenly spaced frames tiled into one PNG."""
    info = probe(path)
    dur = float(info["format"]["duration"])
    n = cols * rows
    fps = n / max(dur, 1e-3)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(path), "-vf",
                    f"fps={fps:.5f},scale={width}:-2,tile={cols}x{rows}:padding=4:color=0x222222",
                    "-frames:v", "1", str(out)], check=True)
    return Path(out)
