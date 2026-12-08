"""Decode the Blender pilot fixture and verify its alpha-plate handoff."""
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile

WIDTH, HEIGHT, COUNT = 960, 540, 48
FRAME_BYTES = WIDTH * HEIGHT * 4
ANCHORS = {"background": (40, 40), "stroke": (480, 125), "first": (240, 270), "last": (720, 270)}
BOUNDARIES = {
    12: ("clear", "clear"),
    13: ("solid", "clear"),
    24: ("solid", "clear"),
    25: ("partial", "clear"),
    32: ("partial", "clear"),
    33: ("clear", "clear"),
    40: ("clear", "clear"),
    41: ("clear", "solid"),
    48: ("clear", "solid"),
}
ALPHA = {"clear": range(0, 16), "partial": range(85, 171), "solid": range(240, 256)}


def run(args, timeout=30):
    try:
        process = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"{args[0]} timed out") from error
    if process.returncode:
        reason = process.stderr.decode("utf-8", errors="replace").strip()[-600:]
        raise ValueError(f"{args[0]} exited {process.returncode}: {reason}")
    return process.stdout


def frame_path(directory, frame):
    return Path(directory) / f"frame-{frame:04d}.png"


def decode_png(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{path.name}: expected a regular PNG file")
    with path.open("rb") as file:
        header = file.read(26)
        if file.seek(0, os.SEEK_END) < 38:
            raise ValueError(f"{path.name}: incomplete PNG")
        file.seek(-12, os.SEEK_END)
        if file.read() != b"\x00\x00\x00\x00IEND\xaeB\x60\x82":
            raise ValueError(f"{path.name}: missing PNG end marker")
    if (len(header) != 26 or header[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            or struct.unpack(">IIBB", header[16:]) != (WIDTH, HEIGHT, 8, 6)):
        raise ValueError(f"{path.name}: expected {WIDTH}×{HEIGHT} 8-bit RGBA PNG")
    decoded = run(["ffmpeg", "-v", "error", "-xerror", "-err_detect", "explode", "-threads", "1",
                   "-i", str(path.resolve()), "-frames:v", "1", "-threads", "1", "-pix_fmt", "rgba",
                   "-f", "rawvideo", "-"])
    if len(decoded) != FRAME_BYTES:
        raise ValueError(f"{path.name}: incomplete decoded frame")
    return decoded


def digest_frame(path):
    return hashlib.sha256(decode_png(path)).hexdigest()


def pixel_offset(name):
    x, y = ANCHORS[name]
    return (y * WIDTH + x) * 4


def check_anchors(frame, rgba):
    first, last = BOUNDARIES[frame]
    expected = {"background": "clear", "stroke": "solid", "first": first, "last": last}
    observed = {}
    for name in ANCHORS:
        alpha = rgba[pixel_offset(name) + 3]
        if alpha not in ALPHA[expected[name]]:
            raise ValueError(f"frame {frame}: {name} alpha {alpha}, expected {expected[name]}")
        observed[name] = alpha
    return observed


def check_fill_rgb(frame, rgba, solid_rgb):
    fill = pixel_offset("first")
    current = rgba[fill:fill + 3]
    if frame in (25, 32) and any(abs(a - b) > 12 for a, b in zip(solid_rgb, current, strict=True)):
        raise ValueError(f"frame {frame}: partial fill RGB does not match the straight-alpha source color")
    return current if frame == 13 else solid_rgb


def verify_anchors(directory):
    evidence = {}
    solid_rgb = None
    for frame in BOUNDARIES:
        rgba = decode_png(frame_path(directory, frame))
        evidence[str(frame)] = check_anchors(frame, rgba)
        solid_rgb = check_fill_rgb(frame, rgba, solid_rgb)
    return evidence


def verify_plate(path, rate, source_directory=None):
    rate = Fraction(rate)
    manifest = json.loads(run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_streams", "-show_frames",
                               "-show_entries", "stream=codec_name,codec_tag_string,pix_fmt,width,height,time_base,"
                               "avg_frame_rate,duration_ts,color_range,color_space,color_transfer,color_primaries:"
                               "frame=pts", "-of", "json", str(path)]))
    streams = manifest.get("streams", [])
    if len(streams) != 1:
        raise ValueError("the plate must contain one video stream")
    stream = streams[0]
    if ((stream.get("width"), stream.get("height")) != (WIDTH, HEIGHT)
            or stream.get("codec_name") != "prores" or stream.get("codec_tag_string") != "ap4h"
            or not stream.get("pix_fmt", "").startswith("yuva444p")):
        raise ValueError("expected an alpha ProRes 4444 plate at fixture dimensions")
    try:
        time_base = Fraction(stream["time_base"])
        pts = [int(frame["pts"]) * time_base for frame in manifest["frames"]]
        duration = int(stream["duration_ts"]) * time_base
        observed_rate = Fraction(stream["avg_frame_rate"])
    except (KeyError, TypeError, ValueError, ZeroDivisionError) as error:
        raise ValueError("the plate lacks usable frame timestamps") from error
    if pts != [Fraction(frame) / rate for frame in range(COUNT)] or duration != COUNT / rate or observed_rate != rate:
        raise ValueError(f"the plate does not have {COUNT} frames at exact {rate} timestamps")

    select = "+".join(f"eq(n\\,{frame - 1})" for frame in BOUNDARIES)
    decoded = run(["ffmpeg", "-v", "error", "-xerror", "-threads", "1", "-i", str(path),
                   "-vf", f"select={select}", "-fps_mode", "passthrough", "-threads", "1",
                   "-pix_fmt", "rgba", "-f", "rawvideo", "-"])
    if len(decoded) != len(BOUNDARIES) * FRAME_BYTES:
        raise ValueError("plate anchor frames could not all be decoded")
    anchors = {}
    solid_rgb = None
    composite_max_delta = None if source_directory is None else 0
    for index, frame in enumerate(BOUNDARIES):
        rgba = decoded[index * FRAME_BYTES:(index + 1) * FRAME_BYTES]
        anchors[str(frame)] = check_anchors(frame, rgba)
        solid_rgb = check_fill_rgb(frame, rgba, solid_rgb)
        if source_directory is None:
            continue
        source = decode_png(frame_path(source_directory, frame))
        for name in ANCHORS:
            pixel = pixel_offset(name)
            a, b = source[pixel:pixel + 4], rgba[pixel:pixel + 4]
            for background in (0, 128, 255):
                for left, right in zip(a[:3], b[:3], strict=True):
                    source_over = (left * a[3] + background * (255 - a[3])) / 255
                    plate_over = (right * b[3] + background * (255 - b[3])) / 255
                    composite_max_delta = max(composite_max_delta, abs(source_over - plate_over))
    if composite_max_delta is not None and composite_max_delta > 16:
        raise ValueError(f"plate composite differs from the PNG by {composite_max_delta:.1f} RGB levels")
    return {"frames": COUNT, "rate": str(rate), "time_base": str(time_base), "width": WIDTH, "height": HEIGHT,
            "pixel_format": stream["pix_fmt"], "alpha": "straight", "anchors": anchors,
            "composite_sample_max_rgb_delta": composite_max_delta,
            "color": {key: stream.get(key) for key in ("color_range", "color_space", "color_transfer", "color_primaries")}}


def inspect_plate(directory, rate, output):
    """Build and independently verify a new plate under the caller's job lease."""
    rate = Fraction(rate)
    directory = Path(directory).resolve(strict=True)
    output = Path(output)
    if rate not in {Fraction(24), Fraction(30000, 1001)} or output.suffix != ".mov":
        raise ValueError("expected a 24 or 30000/1001 fps MOV plate")
    if os.path.lexists(output):
        raise FileExistsError(output)
    for frame in range(1, COUNT + 1):
        file = frame_path(directory, frame)
        if file.is_symlink() or not file.is_file():
            raise ValueError(f"{file.name}: missing regular PNG frame")
    with tempfile.TemporaryDirectory(prefix=".plate-", dir=output.parent) as temp:
        staging = Path(temp) / "plate.mov"
        run(["ffmpeg", "-v", "error", "-xerror", "-threads", "1", "-framerate", str(rate),
             "-start_number", "1", "-i", str(directory / "frame-%04d.png"), "-frames:v", str(COUNT),
             "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-c:v", "prores_ks", "-profile:v", "4",
             "-pix_fmt", "yuva444p10le", "-threads", "2", "-color_range", "tv", "-colorspace", "bt709",
             "-color_primaries", "bt709", "-color_trc", "iec61966-2-1",
             "-video_track_timescale", "120000", str(staging)], timeout=150)
        verified = verify_plate(staging, rate, directory)
        if os.path.lexists(output):
            raise FileExistsError(output)
        os.replace(staging, output)
    return verified


def production_handoff(scene, plate, rate):
    """Describe the verified plate and its native source in the neutral edit format."""
    import production_model

    scene, plate = Path(scene), Path(plate)
    rate = Fraction(rate)
    if scene.parent != plate.parent or any(p.is_symlink() or not p.is_file() for p in (scene, plate)):
        raise ValueError("the editable scene and plate must be regular files in the same job directory")
    hashes = {}
    for artifact in (scene, plate):
        with artifact.open("rb") as file:
            hashes[artifact.name] = hashlib.file_digest(file, "sha256").hexdigest()
    grid = {"numerator": rate.numerator, "denominator": rate.denominator}
    document = {
        "version": 1,
        "schema": "splice87.production/1",
        "name": "Grease Pencil pilot",
        "width": WIDTH,
        "height": HEIGHT,
        "rate": grid,
        "duration_frames": COUNT,
        "tracks": [{"id": "V3", "kind": "video"}],
        "media": [{
            "id": "pilot-plate", "file": plate.name, "kind": "video", "rate": grid, "sha256": hashes[plate.name],
            "provenance": {"class": "original", "source": "SPLICE87 generated Blender diagnostic fixture",
                           "licence": "Original procedural material for project validation"},
        }],
        "clips": [{
            "id": "pilot-shot", "track": "V3", "media": "pilot-plate", "start_frame": 0, "duration_frames": COUNT,
            "in_frame": 0, "out_frame": COUNT, "audio": False, "editability": "rendered-overlay",
            "editable_source": {"path": scene.name, "engine": "blender", "sha256": hashes[scene.name]},
        }],
    }
    problems = production_model.validate(document)
    if problems:
        raise ValueError("invalid Blender plate handoff: " + ", ".join(problems))
    return document
