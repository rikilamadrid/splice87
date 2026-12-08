#!/usr/bin/env python3
"""Prepare generated #53 media/plans or compare current build modes with the fake server."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time


TESTS = Path(__file__).resolve().parent
BUILD = TESTS.parent / "scripts" / "native_build.py"
FAKE = TESTS / "fake_premiere_mcp.py"


def write_json(path, record):
    path.write_text(json.dumps(record, indent=2) + "\n")


def prepare(root, sizes):
    root.mkdir()
    for name in ("A001.mov", "silent.mov"):
        audio = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-c:a", "pcm_s16le"] if name == "A001.mov" else []
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-n", "-f", "lavfi", "-i",
                        "testsrc2=size=320x180:rate=30", *audio, "-t", "8", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", str(root / name)], check=True)
    for n in sizes:
        video = []
        for i in range(n):
            name = "A001.mov" if i % 5 < 2 else "silent.mov"
            mark = i % 7
            video.append(dict(id=f"clip-{i:04d}", kind="clip", src=name, path=str(root / name),
                              t0=i, t1=i + 1, sourceIn=mark, sourceOut=mark + 1))
        write_json(root / f"plan-{n}.json", dict(fps=30, size=[1920, 1080], video=video, audio=[]))


def fake_build(plan, mode):
    project = plan.parent / f"{plan.stem}-{mode}"
    flags = project / ".film-editor"
    flags.mkdir(parents=True)
    (flags / "DISPOSABLE").touch()
    home = project / "home"
    home.mkdir()
    state = project / "fake-state.json"
    write_json(state, dict(items={}, locked=[], bins=[], volumes={}, media={}))
    project_plan = project / plan.name
    project_plan.write_bytes(plan.read_bytes())
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FAKE_", "FILM_EDITOR_")) and k != "CODEX_THREAD_ID"}
    env.update(SPLICE87_APP_BOUNDARY="fake", FILM_EDITOR_HOME=str(home),
               FILM_EDITOR_CONNECTOR_NODE=sys.executable, FILM_EDITOR_CONNECTOR_SERVER=str(FAKE),
               FILM_EDITOR_MEMORY_SAMPLES=str(TESTS / "fixtures" / "memory-healthy.jsonl"),
               FILM_EDITOR_STORAGE_POLICY=str(TESTS / "fixtures" / "storage-policy-tests.json"),
               FAKE_STATE=str(state), FAKE_PROJECT="Fixture.prproj", FAKE_PROJECT_PATH=str(project / "Fixture.prproj"))
    report_path = project / "report.json"
    argv = [sys.executable, str(BUILD), "--project", str(project), "--expect-project", "Fixture.prproj",
            "--plan", str(project_plan), "--name", "Integrity v01", "--report", str(report_path),
            "--disposable", "--assume-lease", "--retention", "off", "--save", "--checkpoint-every", "25"]
    if mode == "full":
        argv.append("--full-reads")
    started = time.monotonic()
    with (project / "stdout.log").open("w") as stdout, (project / "stderr.log").open("w") as stderr:
        status = subprocess.run(argv, env=env, stdout=stdout, stderr=stderr).returncode
    receipt = dict(argv=argv, status=status, wall_seconds=round(time.monotonic() - started, 3))
    write_json(project / "command.json", receipt)
    if status:
        raise SystemExit(f"Build exited {status}. See {project / 'stderr.log'} and {project / 'stdout.log'}.")
    report = json.loads(report_path.read_text())
    if report["readback_problems"] or report["cue_audit"]["differences"] or not report["saved"]:
        raise SystemExit(f"Build did not cleanly save. See {report_path}.")
    clips = json.loads(state.read_text())["sequences"][0]["clips"]
    return dict(receipt, native_cost=report["native_cost"], report=str(report_path)), clips


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prepare", "compare-fake"))
    parser.add_argument("root", type=Path, help="new fixture directory")
    parser.add_argument("--sizes", nargs="+", type=int, default=[100, 200, 400, 612])
    args = parser.parse_args()
    if len(set(args.sizes)) != len(args.sizes) or any(not 1 <= size <= 612 for size in args.sizes):
        parser.error("sizes must be distinct and between 1 and 612")
    root = args.root.resolve()
    prepare(root, args.sizes)
    if args.mode == "compare-fake":
        rows = []
        for n in args.sizes:
            plan = root / f"plan-{n}.json"
            lean, lean_clips = fake_build(plan, "lean")
            full, full_clips = fake_build(plan, "full")
            parity = len(lean_clips) == n and lean_clips == full_clips
            rows.append(dict(items=n, plan_sha256=hashlib.sha256(plan.read_bytes()).hexdigest(),
                             clip_records_identical=parity, lean=lean, full=full))
            write_json(root / "comparison.json", dict(evidence="fake-connector-tested", rows=rows))
            if not parity:
                raise SystemExit(f"Timeline parity failed. See {root / 'comparison.json'}.")
    print(root)


if __name__ == "__main__":
    main()
