"""Render a scene to H.264 through an ffmpeg pipe, write stills and contact sheets.

Frames stream as raw RGBA into ffmpeg, so no frame dump is needed. The encode is H.264 yuv420p at the
scene's frame rate with AAC 48 kHz from a supplied dialogue mix and ``+faststart``.
"""
import json
import os
import subprocess
import time

from . import backends as B

# Every ffmpeg call gets -nostdin (it never reads the terminal; frame input still arrives through "-i -") and a
# timeout, so a stuck ffmpeg or ffprobe cannot hang a render. subprocess.run kills the child on a timeout.
STILL_TIMEOUT = 120         # one PNG, or one ffprobe query
LONG_TIMEOUT = 3600         # a contact sheet, a full decode, or the encoder finishing after its last frame


def encode(scene, out_path, audio=None, audio_offset=0.0, start=0, end=None, crf=17, preset="medium",
           stills=None, still_dir=None, log=None, progress_every=48, threads=None):
    B.require_raster()                      # refuse before ffmpeg starts when an extra is missing
    end = scene.n if end is None else min(end, scene.n)
    R = B.SkiaRenderer(scene.w, scene.h)
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", "%dx%d" % (scene.w, scene.h),
           "-r", str(scene.fps), "-i", "-"]
    if audio:
        cmd += ["-ss", "%.3f" % (audio_offset + start / float(scene.fps)), "-i", audio]
    cmd += ["-map", "0:v"] + (["-map", "1:a"] if audio else [])
    cmd += ["-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p", "-r", str(scene.fps)]
    if threads:
        cmd += ["-threads", str(threads)]
    if audio:
        cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-t", "%.3f" % ((end - start) / float(scene.fps))]
    cmd += ["-movflags", "+faststart", out_path]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    t0 = time.time()
    stills = set(stills or [])
    try:
        for f in range(start, end):
            buf = R.render(scene.frame(f))
            proc.stdin.write(buf.tobytes())
            if f in stills and still_dir:
                save_png(buf, os.path.join(still_dir, "f%05d.png" % f))
            if log and progress_every and (f - start) % progress_every == 0:
                el = time.time() - t0
                log("frame %d/%d  %.1f s elapsed  %.3f s/frame" % (f, end, el, el / max(1, f - start + 1)))
    finally:
        proc.stdin.close()
        try:
            rc = proc.wait(timeout=LONG_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise RuntimeError("ffmpeg did not finish within %d s after the last frame; it was stopped" % LONG_TIMEOUT)
    if rc != 0:
        raise RuntimeError("ffmpeg failed with code %d" % rc)
    return {"frames": end - start, "seconds": round(time.time() - t0, 2)}


def save_png(buf, path):
    h, w = buf.shape[:2]
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", "%dx%d" % (w, h),
                    "-i", "-", "-frames:v", "1", path], input=buf.tobytes(), check=True, timeout=STILL_TIMEOUT)
    return path


def still(scene, f, path):
    R = B.SkiaRenderer(scene.w, scene.h)
    return save_png(R.render(scene.frame(f)), path)


def contact_sheet(video, out_png, every=None, cols=6, width=320, count=24, label=True):
    """A grid of evenly spaced frames from an encoded video, each labelled with its frame number."""
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video],
                               capture_output=True, text=True, timeout=STILL_TIMEOUT).stdout.strip() or 0)
    fps_s = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate",
                            "-of", "csv=p=0", video], capture_output=True, text=True, timeout=STILL_TIMEOUT).stdout.strip()
    num, _, den = fps_s.partition("/")
    fps = float(num) / float(den or 1)
    total = int(dur * fps)
    every = every or max(1, total // count)
    rows = (total // every + cols - 1) // cols
    draw = ",drawtext=text='%{frame_num}':start_number=0:x=8:y=8:fontsize=20:fontcolor=white:box=1:boxcolor=black@0.5" if label else ""
    vf = "select='not(mod(n\\,%d))'%s,scale=%d:-1,tile=%dx%d" % (every, draw, width, cols, rows)
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", video, "-vf", vf, "-frames:v", "1", out_png],
                       capture_output=True, text=True, timeout=LONG_TIMEOUT)
    if r.returncode != 0 and label:
        return contact_sheet(video, out_png, every, cols, width, count, label=False)
    return out_png


def verify(video):
    """ffprobe facts and one full decode: duration, fps, size, streams, audio presence, decode errors."""
    pr = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                         "format=duration:stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,pix_fmt,nb_frames",
                         "-of", "json", video], capture_output=True, text=True, timeout=STILL_TIMEOUT)
    info = json.loads(pr.stdout or "{}")
    dec = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", video, "-f", "null", "-"], capture_output=True, text=True,
                         timeout=LONG_TIMEOUT)
    info["decode_errors"] = dec.stderr.strip()
    info["has_audio"] = any(s.get("codec_type") == "audio" for s in info.get("streams", []))
    return info
