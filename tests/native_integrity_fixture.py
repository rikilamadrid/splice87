#!/usr/bin/env python3
"""Prepare #53 fixtures or compare saved connector readback offline."""

import argparse
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time


TESTS = Path(__file__).resolve().parent
BUILD = TESTS.parent / "scripts" / "native_build.py"
FAKE = TESTS / "fake_premiere_mcp.py"
READBACK_FIELDS = ("clipId", "projectItemId", "trackType", "trackIndex", "name",
                   "start", "end", "sourceIn", "sourceOut")
TIME_FIELDS = ("start", "end", "sourceIn", "sourceOut")
BRACKET = ("get_project_info", "get_active_sequence", "get_timeline_clips")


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


def read_responses(raw):
    rows = json.loads(raw)
    if not isinstance(rows, list) or not rows:
        raise ValueError("expected the nonempty list from premiere_client.py --json call")
    responses = []
    for row in rows:
        if not isinstance(row, dict) or row.get("is_error") is not False or not isinstance(row.get("text"), str):
            raise ValueError("a connector response is malformed or reports an error")
        result = json.loads(row["text"], parse_float=Decimal)
        if not isinstance(result, dict):
            raise ValueError(f"{row.get('tool')} did not return a JSON object")
        responses.append((row.get("tool"), result))
    return responses


def clip_index(records):
    if not isinstance(records, list) or not records:
        raise ValueError("expected a nonempty clip inventory")
    indexed = {}
    for clip in records:
        key = clip.get("clipId") if isinstance(clip, dict) else None
        if type(key) not in (str, int) or key == "" or key in indexed:
            raise ValueError(f"missing, invalid or repeated clip ID {key!r}")
        indexed[key] = clip
    return indexed


def readback_command(seed, project, log):
    rows = read_responses(seed.read_bytes())
    if [tool for tool, _ in rows] != ["get_timeline_clips"]:
        raise ValueError("expected a single get_timeline_clips seed response")
    ids = clip_index(rows[0][1].get("clips"))
    timeline = json.dumps({"trackType": "all"})
    cmd = ["python3", str(BUILD.with_name("run_status.py")), "run", "--log", str(log), "--",
           "python3", str(BUILD.with_name("premiere_client.py")), "--project", str(project), "--json", "call",
           *BRACKET, timeline]
    for cid in ids:
        cmd += ["get_clip_info", json.dumps({"clipId": cid})]
    cmd += ["get_timeline_clips", timeline, "get_active_sequence", "get_project_info"]
    return shlex.join(cmd)


def compare_readback(raw, project_file, sequence_name, sequence_id):
    rows = read_responses(raw)
    tools = tuple(tool for tool, _ in rows)
    if tools[:3] != BRACKET or tools[-3:] != BRACKET[::-1] or set(tools[3:-3]) != {"get_clip_info"}:
        raise ValueError("capture must bracket individual clip reads with project, active sequence and timeline reads")
    problems = []
    for label, bracket in (("before", rows[:3]), ("after", rows[-3:][::-1])):
        project, active, timeline = (value for _, value in bracket)
        reported = project.get("activeSequence")
        reported_id = reported.get("id") if isinstance(reported, dict) else None
        reported_name = reported.get("name") if isinstance(reported, dict) else reported
        if project.get("path") != project_file:
            problems.append(f"{label}: get_project_info project path disagrees with the expected project")
        if reported_name != sequence_name or (reported_id is not None and str(reported_id) != sequence_id):
            problems.append(f"{label}: get_project_info.activeSequence disagrees with the expected sequence")
        if active.get("name") != sequence_name or str(active.get("id", "")) != sequence_id:
            problems.append(f"{label}: get_active_sequence name or ID disagrees with the expected sequence")
        if timeline.get("sequence") != sequence_name:
            problems.append(f"{label}: get_timeline_clips sequence name disagrees with the expected sequence")
    full = clip_index(rows[2][1].get("clips"))
    detail = clip_index([value for _, value in rows[3:-3]])
    after = clip_index(rows[-3][1].get("clips"))
    max_delta = dict.fromkeys(TIME_FIELDS, Decimal(0))
    for label, other in (("individual readback", detail), ("closing inventory", after)):
        for cid in sorted(full.keys() - other.keys(), key=str):
            problems.append(f"{label}: missing clip ID {cid!r}")
        for cid in sorted(other.keys() - full.keys(), key=str):
            problems.append(f"{label}: unexpected clip ID {cid!r}")
        for cid in sorted(full.keys() & other.keys(), key=str):
            for field in READBACK_FIELDS:
                a, b = full[cid].get(field), other[cid].get(field)
                if field in TIME_FIELDS:
                    if all(type(v) in (int, Decimal) and Decimal(v).is_finite() for v in (a, b)):
                        delta = abs(Decimal(a) - Decimal(b))
                        if label == "individual readback":
                            max_delta[field] = max(max_delta[field], delta)
                        if not delta:
                            continue
                elif a is not None and type(a) is type(b) and a == b:
                    continue
                problems.append(f"{label}: clip {cid!r} {field} expected {a!s}, got {b!s}")
    return dict(capture_sha256=hashlib.sha256(raw).hexdigest(),
                project=project_file, sequence=sequence_name, sequence_id=sequence_id,
                matched=not problems, clips=len(full), compared_fields=list(READBACK_FIELDS),
                max_absolute_delta_seconds={key: str(value) for key, value in max_delta.items()},
                observed_fields={label: sorted(set().union(*(row.keys() for row in clips.values())))
                                 for label, clips in (("inventory", full), ("individual", detail))},
                problems=problems)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    for mode in ("prepare", "compare-fake"):
        command = commands.add_parser(mode, help="prepare media and plans or compare the fake build modes")
        command.add_argument("root", type=Path, help="new fixture directory")
        command.add_argument("--sizes", nargs="+", type=int, default=[100, 200, 400, 612])
    capture = commands.add_parser("readback-command", help="print a read-only command from a saved seed inventory")
    capture.add_argument("seed", type=Path)
    capture.add_argument("--project", required=True, type=Path, help="disposable production root")
    capture.add_argument("--log", required=True, type=Path, help="path for the native operator's raw evidence")
    compare = commands.add_parser("compare-readback", help="compare a bracketed saved capture offline")
    compare.add_argument("capture", type=Path)
    compare.add_argument("--expect-project", required=True, help="exact open .prproj path")
    compare.add_argument("--expect-sequence", required=True)
    compare.add_argument("--expect-sequence-id", required=True)
    args = parser.parse_args()
    try:
        if args.mode == "readback-command":
            print(readback_command(args.seed, args.project, args.log))
            return 0
        if args.mode == "compare-readback":
            result = compare_readback(args.capture.read_bytes(), args.expect_project, args.expect_sequence,
                                      args.expect_sequence_id)
            print(json.dumps(result, indent=2))
            return int(not result["matched"])
    except (OSError, ValueError) as error:
        parser.error(str(error))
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
