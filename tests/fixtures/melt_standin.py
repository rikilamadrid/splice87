#!/usr/bin/env python3
"""A stand-in for `melt`, for tests only. It is NOT MLT: it reads the project's profile (size, frame rate) and the clip
ranges of its longest timeline playlist (each entry's producer file and in/out frames, and the blanks between), then renders
exactly those ranges with ffmpeg (trim, scale to the profile, concatenate; the source's own sound, or silence), so a
build's render step, its size and duration check, the source-conform readback (first and last picture of every clip
against the decoded source), mastering and the export checks run on a real file with the right pictures. MLT's own
compositing, transitions and effects are not exercised: only plain cuts on one track. Results that use it are labelled
synthetic-tested with this stand-in named.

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
    num, den = int(profile.get("frame_rate_num")), int(profile.get("frame_rate_den"))
    rate = num / den
    resources = {}
    for node in list(root.iter("producer")) + list(root.iter("chain")):
        res = next((p.text for p in node.findall("property") if p.get("name") == "resource"), None)
        if node.get("id") and res:
            resources[node.get("id")] = res
    best = []
    for playlist in root.iter("playlist"):
        if not (playlist.get("id") or "").startswith("playlist"):
            continue                                  # main_bin lists the clips of the bin, not the timeline
        parts = []
        for node in playlist:
            if node.tag == "entry":
                path = resources.get(node.get("producer"))
                if not path or not os.path.isfile(path):
                    print(f"melt stand-in: no readable file for producer {node.get('producer')}", file=sys.stderr)
                    return 1
                parts.append(("clip", path, int(node.get("in")), int(node.get("out"))))
            elif node.tag == "blank":
                parts.append(("blank", int(re.sub(r"\D", "", node.get("length", "0")) or 0)))
        total = sum(p[3] - p[2] + 1 if p[0] == "clip" else p[1] for p in parts)
        if total > sum(p[3] - p[2] + 1 if p[0] == "clip" else p[1] for p in best):
            best = parts
    if not best:
        print("melt stand-in: the project has no timeline", file=sys.stderr)
        return 1
    inputs, chains, labels, count = [], [], [], [0]

    def add(*args):
        inputs.extend(args)
        count[0] += 1
        return count[0] - 1

    for i, part in enumerate(best):
        if part[0] == "blank":
            seconds = part[1] / rate
            v = add("-f", "lavfi", "-t", f"{seconds:.6f}", "-i", f"color=c=black:size={width}x{height}:rate={num}/{den}")
            a = add("-f", "lavfi", "-t", f"{seconds:.6f}", "-i", "anullsrc=r=48000:cl=stereo")
            chains.append(f"[{v}:v]setsar=1,format=yuv420p[v{i}];[{a}:a]aresample=48000[a{i}]")
        else:
            _, path, first, last = part
            t0, t1 = first / rate, (last + 1) / rate
            idx = add("-i", path)
            has_audio = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                                        "-of", "csv=p=0", path], capture_output=True, text=True).stdout.strip()
            chains.append(f"[{idx}:v]trim=start={t0:.6f}:end={t1:.6f},setpts=PTS-STARTPTS,fps={num}/{den},"
                          f"scale={width}:{height},setsar=1,format=yuv420p[v{i}]")
            if has_audio:
                chains.append(f"[{idx}:a]atrim=start={t0:.6f}:end={t1:.6f},asetpts=PTS-STARTPTS,aresample=48000,"
                              f"aformat=channel_layouts=stereo[a{i}]")
            else:
                sil = add("-f", "lavfi", "-t", f"{t1 - t0:.6f}", "-i", "anullsrc=r=48000:cl=stereo")
                chains.append(f"[{sil}:a]aresample=48000[a{i}]")
        labels.append(f"[v{i}][a{i}]")
    graph = ";".join(chains) + ";" + "".join(labels) + f"concat=n={len(best)}:v=1:a=1[v][a]"
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", *inputs, "-filter_complex", graph, "-map", "[v]", "-map", "[a]",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", out]
    return subprocess.run(cmd).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
