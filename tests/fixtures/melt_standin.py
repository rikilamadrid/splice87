#!/usr/bin/env python3
"""A stand-in for `melt`, for tests only. It is NOT MLT: it reads the project's profile (size, frame rate) and the
total length of its playlists, then draws a tiny synthetic picture with a tone of that size and length with ffmpeg
(testsrc2 + sine), so a build's render step, its size and duration check, mastering and the export checks run on a real
file of the right shape. Nothing in the project's clips is decoded, so MLT's own rendering is not exercised; results
that use it are labelled synthetic-tested with this stand-in named.

    melt_standin.py --version
    melt_standin.py -quiet PROJECT.kdenlive -consumer avformat:OUT.mp4 [key=value ...]

Test hooks: MELT_STANDIN_MARK=FILE writes the process id there when the render starts, and MELT_STANDIN_SLEEP=SECONDS
then waits, so a test can interrupt a build that is really in progress.
"""
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET


def main(argv):
    if "--version" in argv:
        print("melt 7.30.0 (test stand-in)")
        return 0
    project = next((a for a in argv if a.endswith(".kdenlive")), None)
    consumer = next((a for a in argv if a.startswith("avformat:")), None)
    if not project or not consumer:
        print("melt stand-in: needs a .kdenlive project and an avformat: consumer", file=sys.stderr)
        return 2
    out = consumer.split(":", 1)[1]
    if os.environ.get("MELT_STANDIN_MARK"):               # tests: say "rendering has started", then (optionally) linger
        with open(os.environ["MELT_STANDIN_MARK"], "w") as mark:
            mark.write(str(os.getpid()))
        time.sleep(float(os.environ.get("MELT_STANDIN_SLEEP", "0")))
    root = ET.parse(project).getroot()
    profile = root.find("profile")
    width, height = int(profile.get("width")), int(profile.get("height"))
    rate = int(profile.get("frame_rate_num")) / int(profile.get("frame_rate_den"))
    longest = 0
    for playlist in root.iter("playlist"):
        if not (playlist.get("id") or "").startswith("playlist"):
            continue                                  # main_bin lists the clips of the bin, not the timeline
        total = 0
        for node in playlist:
            if node.tag == "entry":
                total += int(node.get("out")) - int(node.get("in")) + 1
            elif node.tag == "blank":
                total += int(re.sub(r"\D", "", node.get("length", "0")) or 0)
        longest = max(longest, total)
    if not longest:
        print("melt stand-in: the project has no timeline", file=sys.stderr)
        return 1
    seconds = longest / rate
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate={rate}",
           "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000", "-t", f"{seconds:.6f}", "-c:v", "libx264",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", out]
    return subprocess.run(cmd).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
