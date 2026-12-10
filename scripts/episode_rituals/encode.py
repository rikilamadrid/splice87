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


def verify(path):
    """ffprobe summary plus a full decode; returns a dict with ok, errors and stream facts."""
    info = probe(path)
    dec = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "null", "-"], capture_output=True,
                         text=True)
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
    return {"path": str(path), "ok": dec.returncode == 0 and not dec.stderr.strip(),
            "decode_errors": dec.stderr.strip()[:500], "codec": v.get("codec_name"), "pix_fmt": v.get("pix_fmt"),
            "size": f"{v.get('width')}x{v.get('height')}", "fps": v.get("r_frame_rate"),
            "frames": v.get("nb_frames"), "duration": float(info.get("format", {}).get("duration", 0) or 0),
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
