"""Generated, frame-numbered synthetic media for the source-conform tests. Not a test module.

Every picture carries its own number as an 8-bit barcode (eight 16 px columns in the top half of a 128x72 frame) and a
shot colour (frames 0-29 shot A, 30-59 shot B, 60+ shot C), so a decoded export can be read back to the exact source
picture, independent of the code under test. Audio is a 440 Hz tone gated into an irregular burst pattern, so a
correlation has one clear peak. Nothing here touches real media, the real film-editor home or any Adobe application."""
import subprocess
from fractions import Fraction
from pathlib import Path

WIDTH, HEIGHT = 128, 72
BURSTS = "between(mod(t,2),0.2,0.3)+between(mod(t,2),0.65,0.8)+between(mod(t,2),1.3,1.35)+between(mod(t,2),1.7,1.72)"


def run(cmd):
    p = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError(f"{cmd[0]} failed: {p.stderr[-400:]}")
    return p.stdout


def make_source(path, *, rate="30", frames=90, video_offset=0.0, audio=False, audio_offset=0.0, drop_every=None,
                drop_phase=3, sample_rate=48000, pix_fmt="yuv420p", size=None):
    """H.264 (all intra) + optional AAC, in the container the extension names.

    video_offset / audio_offset shift the stream starts (ffmpeg -itsoffset). drop_every=7, drop_phase=3 removes
    every 7th picture starting at number 3 but keeps the survivors' original times: a variable-rate stream whose
    picture numbers still say which picture is which."""
    path = Path(path)
    tmp = path.with_suffix(".tmp.mp4")
    rate_expr = rate if "/" in rate else f"{rate}/1"
    graph = (f"color=c=gray:s={WIDTH}x{HEIGHT}:r={rate_expr},format=yuv420p,"
             f"geq=lum='if(lt(Y,36),255*mod(floor(N/pow(2,floor(X/16))),2),110)':"
             f"cb='if(lt(N,30),60,if(lt(N,60),128,200))':cr='if(lt(N,30),200,if(lt(N,60),128,60))'")
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", graph, "-frames:v", str(frames)]
    chain = ([f"scale={size[0]}:{size[1]}"] if size else []) + \
            ([f"select='not(eq(mod(n,{drop_every}),{drop_phase}))'"] if drop_every else [])
    if chain:
        cmd += ["-vf", ",".join(chain), "-fps_mode", "passthrough"]
    run(cmd + ["-c:v", "libx264", "-crf", "10", "-g", "1", "-pix_fmt", pix_fmt, str(tmp)])
    if not audio and not video_offset:
        if path.suffix == ".mp4":
            tmp.rename(path)
        else:
            run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(tmp), "-c", "copy", str(path)])
            tmp.unlink()
        return path
    duration = float(Fraction(frames) / Fraction(rate_expr))
    mux = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-itsoffset", str(video_offset), "-i", str(tmp)]
    if audio:
        mux += ["-itsoffset", str(audio_offset), "-f", "lavfi", "-i",
                f"sine=f=440:r={sample_rate}:d={duration},volume='{BURSTS}':eval=frame"]
    mux += ["-map", "0:v"] + (["-map", "1:a", "-c:a", "aac", "-b:a", "128k"] if audio else []) + ["-c:v", "copy", str(path)]
    run(mux)
    tmp.unlink()
    return path


def make_open_gop_cut(path, *, cut_at=1.6, frames=150):
    """HEVC with open GOPs and B pictures, stream-copied from a keyframe-aligned cut into MPEG-TS: the cut starts at a
    CRA keyframe, so the leading (RASL) pictures that need the earlier GOP stay in the packets but the decoder drops
    them. Packets then list more pictures than are decoded (122 against 120 with these settings)."""
    path = Path(path)
    whole = path.with_suffix(".whole.mp4")
    graph = (f"color=c=gray:s={WIDTH}x{HEIGHT}:r=30,format=yuv420p,"
             "geq=lum='if(lt(Y,36),255*mod(floor(N/pow(2,floor(X/16))),2),110)':cb=128:cr=128")
    run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", graph, "-frames:v", str(frames), "-c:v",
         "libx265", "-x265-params", "open-gop=1:keyint=30:bframes=4:log-level=0", "-tag:v", "hvc1", str(whole)])
    run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", str(cut_at), "-i", str(whole), "-c", "copy", "-f", "mpegts",
         str(path)])
    whole.unlink()
    return path


def picture_numbers(path, *, start=None, frames=None):
    """The barcode number of every decoded picture of `path`, in presentation order (no frame duplication)."""
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:v:0", "-fps_mode", "passthrough"]
    cmd += ["-vf", f"scale={WIDTH}:{HEIGHT}:flags=neighbor,format=gray", "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True).stdout
    size = WIDTH * HEIGHT
    numbers = []
    for i in range(0, len(raw) - size + 1, size):
        frame = raw[i:i + size]
        numbers.append(sum(1 << bit for bit in range(8) if frame[18 * WIDTH + 16 * bit + 8] > 128))
    return numbers


def shown_at(kept, rate, time):
    """The picture number a viewer sees at `time` seconds, from the set of picture numbers a source kept."""
    return max(n for n in kept if Fraction(n) / Fraction(rate) <= time)


def kept_numbers(frames, drop_every=None, drop_phase=3):
    return [n for n in range(frames) if not (drop_every and n % drop_every == drop_phase)]


def make_static(path, frames=60):
    """Every picture identical: a look-alike neighbour case the signature cannot resolve."""
    run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=gray:s={WIDTH}x{HEIGHT}:r=30",
         "-frames:v", str(frames), "-c:v", "libx264", "-crf", "10", "-g", "1", "-pix_fmt", "yuv420p", str(path)])
    return Path(path)


def onset_ms(path, threshold=2000):
    """When the first loud sample of the audio plays, in ms from the start of the picture, measured with ffprobe and
    ffmpeg alone (independent of source_conform)."""
    probe = run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,start_time", "-of", "csv=p=0", str(path)])
    starts = {line.split(",")[0]: float(line.split(",")[1]) for line in probe.split() if "," in line}
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:a:0", "-ac", "1", "-ar", "8000",
                          "-f", "s16le", "-"], capture_output=True).stdout
    for i in range(0, len(raw) - 1, 2):
        if abs(int.from_bytes(raw[i:i + 2], "little", signed=True)) > threshold:
            return round((starts["audio"] - starts["video"] + i / 2 / 8000) * 1000, 1)
    return None
