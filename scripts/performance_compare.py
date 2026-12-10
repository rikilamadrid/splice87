"""Measure controls for an existing picture-only acting comparison.

This read-only checkpoint never opens a native editor or rates a performance.
"""
import argparse
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import re
import subprocess


def run_media(command):
    return subprocess.run(
        command, stdin=subprocess.DEVNULL, capture_output=True, text=True,
        check=True, timeout=20,
    ).stdout


def required(stream, key, convert):
    try:
        return convert(stream[key])
    except (KeyError, ValueError, TypeError, ZeroDivisionError) as error:
        raise ValueError(f"Missing or invalid media field: {key}") from error


def inspect_clip(path):
    if path.suffix.lower() not in {".mp4", ".mov"} or not path.is_file():
        raise ValueError("Expected an existing local MP4 or MOV checkpoint")
    path = path.resolve()
    result = json.loads(run_media([
        "ffprobe", "-v", "error", "-protocol_whitelist", "file",
        "-format_whitelist", "mov", "-show_entries",
        "stream=codec_type,width,height,avg_frame_rate,r_frame_rate,nb_frames,"
        "start_time,duration,sample_rate,channels,channel_layout", "-of", "json", str(path),
    ]))
    streams = result["streams"]
    picture = [stream for stream in streams if stream["codec_type"] == "video"]
    sound = [stream for stream in streams if stream["codec_type"] == "audio"]
    if len(picture) != 1 or len(sound) != 1:
        raise ValueError("Expected exactly one video and one audio stream")
    video, audio = picture[0], sound[0]
    fps = required(video, "avg_frame_rate", Fraction)
    frames = required(video, "nb_frames", int)
    vduration = required(video, "duration", Fraction)
    aduration = required(audio, "duration", Fraction)
    if fps <= 0 or frames <= 0 or not 0 < vduration <= 60 or not 0 < aduration <= 60:
        raise ValueError("Use a nonempty comparison no longer than 60 seconds")
    rate = required(audio, "sample_rate", int)
    channels = required(audio, "channels", int)
    if not 0 < rate <= 192000 or not 0 < channels <= 8:
        raise ValueError("Unsupported channel count or sample rate")
    video_clock = {
        "width": required(video, "width", int),
        "height": required(video, "height", int),
        "fps": str(fps),
        "nominal_fps": str(required(video, "r_frame_rate", Fraction)),
        "frames": frames,
        "start": str(required(video, "start_time", Fraction)),
        "duration": str(vduration),
    }
    audio_clock = {
        "sample_rate": rate, "channels": channels,
        "channel_layout": audio.get("channel_layout"),
        "start": str(required(audio, "start_time", Fraction)),
        "duration": str(aduration),
    }
    with path.open("rb") as source:
        artifact_digest = hashlib.file_digest(source, "sha256").hexdigest()
    output = run_media([
        "ffmpeg", "-v", "error", "-nostdin", "-xerror", "-abort_on", "empty_output",
        "-threads", "1", "-protocol_whitelist", "file,pipe", "-format_whitelist", "mov",
        "-i", str(path), "-map", "0:a:0", "-vn",
        "-c:a", "pcm_s16le", "-f", "hash", "-hash", "sha256", "-",
    ])
    digest = re.fullmatch(r"SHA256=([0-9a-f]{64})\s*", output)
    if digest is None:
        raise ValueError("Decoded audio digest is missing")
    return {"file_sha256": artifact_digest, "video": video_clock, "audio": audio_clock,
            "audio_pcm_s16le_sha256": digest[1]}


def compare(baseline, candidate):
    checks = {
        "distinct_export_bytes": baseline["file_sha256"] != candidate["file_sha256"],
        "video_metadata_matches": baseline["video"] == candidate["video"],
        "audio_metadata_matches": baseline["audio"] == candidate["audio"],
        "decoded_pcm_s16le_matches": (
            baseline["audio_pcm_s16le_sha256"] == candidate["audio_pcm_s16le_sha256"]
        ),
    }
    return {"schema": "splice87.performance-comparison/1", "baseline": baseline,
            "candidate": candidate, "checks": checks, "technical_match": all(checks.values()),
            "creative_review": "required"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    try:
        report = compare(inspect_clip(args.baseline), inspect_clip(args.candidate))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        parser.exit(2, f"Comparison unavailable: {error}\n")
    print(json.dumps(report, indent=2))
    return 0 if report["technical_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
