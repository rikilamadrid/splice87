#!/usr/bin/env python3
"""Run the optional, fixed synthetic Grease Pencil Phase 1 fixture."""
import argparse
from contextlib import contextmanager
import fcntl
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

import blender_frames
import build_receipt
import host_memory
import production_roots
import resource_ledger
import scratch
import storage
from backends import safety


ADAPTER = Path(__file__).resolve().parents[1] / "assets" / "blender" / "phase1.py"
SCHEMA = "splice87.blender-phase1/1"
VERSION = "5.2.5"
RATES = {"24": Fraction(24), "30000/1001": Fraction(30000, 1001)}
FRAME_COUNT = 48
CHUNK = 12
PREFIX = "SPLICE87_BLENDER_RESULT "
LIMIT_SECONDS = 180
LIMIT_BYTES = 1024 ** 3
LIMIT_RSS_MB = 6 * 1024
LIMIT_SWAP_MB = 512
JOB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
SHA256 = re.compile(r"[0-9a-f]{64}")
FIXTURE = {"camera": "SPLICE87 Fixture Camera", "frames": [1, FRAME_COUNT],
           "layers": {"Stroke": [1], "Fill": [13, 25, 33, 41]}, "dependencies": []}
LEASE = {
    "id": "blender-phase1", "role": "engine", "validation": {"overall": "implemented"},
    "safety": {
        "lease": {"project": True, "application": None, "recovery": "zombie-aware",
                  "status": "implemented", "evidence": ["scripts/backends/safety.py"]},
        "checkpoint": {"kind": "project-file", "mechanism": "native fixture and frame hashes",
                       "status": "implemented", "evidence": ["scripts/blender_pilot.py"]},
        "readback": {"mechanism": "fresh native reopen and independent decoded frames",
                     "status": "implemented", "evidence": ["scripts/blender_pilot.py"]},
        "retention": {"keeps": ["project-file", "editable-sources", "receipts"],
                      "status": "implemented", "evidence": ["scripts/blender_pilot.py"]},
    },
}


class Refused(ValueError):
    """The fixed pilot cannot safely continue."""


def executable(raw):
    path = Path(raw).expanduser()
    if path.suffix.casefold() == ".app":
        path /= "Contents/MacOS/Blender"
    path = path.resolve(strict=True)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or not os.access(path, os.X_OK):
        raise Refused("Blender must be an executable file or application bundle")
    return path, {"path": str(path), "size": info.st_size, "mtime_ns": info.st_mtime_ns}


def runtime_version(path, env=None):
    result = subprocess.run([str(path), "--version"], env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=10, start_new_session=True)
    if result.returncode:
        raise Refused(f"Blender --version failed with exit {result.returncode}")
    lines = result.stdout.splitlines()
    match = next((re.fullmatch(r"Blender (\d+\.\d+\.\d+)(?:\s.*)?", line.strip())
                  for line in lines if line.startswith("Blender ")), None)
    if not match:
        raise Refused("Blender did not report a recognizable runtime version")
    return {"version": match[1], "version_output": "\n".join(lines)[:4096],
            "supported": match[1] == VERSION}


def file_sha(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def build_sha(inputs, scene_sha):
    data = json.dumps({"inputs": inputs, "scene_sha256": scene_sha}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def plain_file(path):
    """A missing file is allowed. Existing paths must never be links or special files."""
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(mode):
        raise Refused(f"expected a regular file at {path.name}")
    return True


def directory(path, device):
    path.mkdir(exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_dev != device:
        raise Refused(f"{path.name} must be a directory on the pinned production device")
    return info


def write_json(path, data):
    plain_file(path)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump(data, handle, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


@contextmanager
def job_lock(path):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise Refused("the pilot lock must be a regular file")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Refused("another invocation is working on this pilot job") from exc
        yield


def external_project(raw):
    project = Path(raw).expanduser().resolve(strict=True)
    roots = production_roots.configured()
    selected = production_roots.root_of(project, roots)
    if (not project.is_dir() or selected is None or selected["kind"] != "external"
            or selected["role"] != "active-productions"):
        raise Refused("use a project directory on a registered external active production root")
    state = production_roots.check(selected)
    if not state["available"] or not state["floor_ok"]:
        raise Refused("the registered production volume is unavailable or below its free-space floor")
    target = Path(selected["path"]).resolve(strict=True)
    if not project.is_relative_to(target) or project.stat().st_dev != target.stat().st_dev:
        raise Refused("the project must resolve inside its registered production volume")
    return project, roots


def read_checkpoint(path, inputs, job):
    if not plain_file(path):
        if any(p.name != ".lock" for p in job.iterdir()):
            raise Refused("the job directory contains artifacts without a pilot checkpoint")
        return {"schema": SCHEMA, "inputs": inputs, "scene_sha256": None, "build_sha256": None, "frames": {}}
    if path.stat().st_size > 1024 * 1024:
        raise Refused("the pilot checkpoint exceeds 1 MiB")
    state = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(state, dict) or state.get("schema") != SCHEMA or state.get("inputs") != inputs:
        raise Refused("checkpoint inputs changed or the checkpoint is unrecognized; use a different job ID")
    scene = state.get("scene_sha256")
    if scene is not None and (not isinstance(scene, str) or not SHA256.fullmatch(scene)
                              or state.get("build_sha256") != build_sha(inputs, scene)):
        raise Refused("the checkpoint scene and build identities disagree")
    frames = state.get("frames")
    if not isinstance(frames, dict) or (scene is None and (frames or state.get("build_sha256") or state.get("plate"))):
        raise Refused("the checkpoint contains inconsistent frame evidence")
    known_keys = {str(n) for n in range(1, FRAME_COUNT + 1)}
    if any(key not in known_keys
           or not isinstance(digest, str) or not SHA256.fullmatch(digest) for key, digest in frames.items()):
        raise Refused("the checkpoint contains unrecognized frame evidence")
    plate = state.get("plate")
    if plate is not None and (not isinstance(plate, dict) or not isinstance(plate.get("sha256"), str)
                              or not SHA256.fullmatch(plate["sha256"]) or not isinstance(plate.get("checks"), dict)):
        raise Refused("the checkpoint contains unrecognized plate evidence")
    return state


def adapter_result(text, expected):
    lines = [line[len(PREFIX):] for line in text.splitlines() if line.startswith(PREFIX)]
    if len(lines) != 1 or json.loads(lines[0]) != expected:
        raise Refused(f"Blender adapter returned unexpected {expected['operation']} readback")
    return expected


def frame_path(folder, frame):
    return folder / f"frame-{frame:04d}.png"


def batches(frames):
    batch = []
    for frame in frames:
        if batch and (frame != batch[-1] + 1 or len(batch) == CHUNK):
            yield batch[0], batch[-1]
            batch = []
        batch.append(frame)
    if batch:
        yield batch[0], batch[-1]


def stop_group(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(timeout=5)


@contextmanager
def interruptible():
    """Use the same cleanup path for Ctrl-C and external cancellation."""
    def stop(signum, _frame):
        raise KeyboardInterrupt(f"signal {signum}")

    old = signal.signal(signal.SIGTERM, stop)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, old)


class Pilot:
    def __init__(self, path, job, mount, directory_identity, work, frames):
        self.path, self.job, self.mount, self.job_identity, self.work = path, job, mount, directory_identity, work
        self.start = time.monotonic()
        self.start_host = host_memory.sample_host(())
        self.peak_rss = None
        self.peak_scratch = 0
        self.peak_swap = self.start_host.get("swap_used_mb")
        self.peak_pressure = self.start_host.get("pressure")
        self.first_frame_s = None
        self.first_batch_s = None
        self.dirs = {work: work.lstat(), frames: frames.lstat()}
        self.tools = {path: path.stat(), ADAPTER: ADAPTER.stat()}
        self.durations = []
        self.env = dict(os.environ, BLENDER_USER_RESOURCES=str(work / "blender"), TMPDIR=str(work),
                        TMP=str(work), TEMP=str(work), XDG_CACHE_HOME=str(work / "cache"),
                        XDG_CONFIG_HOME=str(work / "config"), XDG_DATA_HOME=str(work / "data"))
        for key in ("BLENDER_USER_CONFIG", "BLENDER_USER_SCRIPTS", "BLENDER_USER_DATAFILES", "BLENDER_USER_EXTENSIONS"):
            self.env.pop(key, None)

    def verify_storage(self, level="send"):
        self.mount.check(level)
        if not os.path.samestat(self.job.lstat(), self.job_identity):
            raise Refused("the pilot directory changed identity")
        if any(not os.path.samestat(path.lstat(), identity) for path, identity in self.dirs.items()):
            raise Refused("an artifact directory changed identity")

    def verify_inputs(self):
        for path, old in self.tools.items():
            new = path.stat()
            if not os.path.samestat(old, new) or (old.st_size, old.st_mtime_ns) != (new.st_size, new.st_mtime_ns):
                raise Refused(f"the pilot input {path.name} changed during this invocation")

    def budget(self, process=None):
        self.verify_storage()
        if time.monotonic() - self.start >= LIMIT_SECONDS:
            raise Refused("the Phase 1 time budget expired")
        size = scratch.tree_bytes(self.job)
        self.peak_scratch = max(self.peak_scratch, size)
        if size > LIMIT_BYTES:
            raise Refused("the Phase 1 scratch budget exceeded 1 GiB")
        sample = host_memory.sample_host(())
        pressure, swap = sample.get("pressure"), sample.get("swap_used_mb")
        if pressure is not None:
            self.peak_pressure = max(self.peak_pressure or pressure, pressure)
        if swap is not None:
            self.peak_swap = max(self.peak_swap or swap, swap)
        if sys.platform == "darwin" and (pressure is None or swap is None
                                         or self.start_host.get("swap_used_mb") is None):
            raise Refused("host memory pressure or swap is unavailable")
        if pressure is not None and pressure != 1:
            raise Refused("host memory pressure is no longer normal")
        if swap is not None and self.start_host.get("swap_used_mb") is not None \
                and swap - self.start_host["swap_used_mb"] >= LIMIT_SWAP_MB:
            raise Refused("host swap grew by at least 512 MiB")
        if process is not None:
            rss = build_receipt.tree_rss_mb(process.pid)
            if rss is not None:
                self.peak_rss = max(self.peak_rss or rss, rss)
                if rss > LIMIT_RSS_MB:
                    raise Refused("Blender's sampled process tree exceeded 6 GiB RSS")

    def run_process(self, command, operation, first_output=None):
        self.budget()
        self.verify_inputs()
        began = time.monotonic()
        with tempfile.TemporaryFile(dir=self.work) as log:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                       cwd=self.work, env=self.env, start_new_session=True)
            try:
                while process.poll() is None:
                    if os.fstat(log.fileno()).st_size > 4 * 1024 * 1024:
                        raise Refused(f"{operation} produced more than 4 MiB of logs")
                    if first_output is not None and self.first_frame_s is None and first_output.is_file():
                        self.first_frame_s = round(time.monotonic() - self.start, 3)
                    self.budget(process)
                    time.sleep(0.35)
                if build_receipt.process_group(process.pid) != []:
                    raise Refused(f"the {operation} job group still has processes or cannot be verified")
                self.budget()
                self.verify_inputs()
            except BaseException:
                stop_group(process)
                raise
            log.seek(0, os.SEEK_END)
            end = log.tell()
            log.seek(max(0, end - 1024 * 1024))
            output = log.read().decode("utf-8", errors="replace")
        if process.returncode:
            raise Refused(f"{operation} failed with exit {process.returncode}: {output[-800:].strip()}")
        self.durations.append({"operation": operation, "seconds": round(time.monotonic() - began, 3)})
        return output

    def execute(self, operation, scene, expected, *args):
        command = [str(self.path), "--background", "--factory-startup", "--disable-autoexec",
                   "--python-exit-code", "17", "--threads", "4", "--python", str(ADAPTER), "--",
                   operation, str(scene), *(str(arg) for arg in args)]
        first_output = frame_path(args[2], args[0]) if operation == "render" else None
        output = self.run_process(command, operation, first_output)
        return adapter_result(output, expected)

    def encode_plate(self, frames, rate, staged):
        script = ("import json, sys; sys.path.insert(0, sys.argv[1]); import blender_frames; "
                  "print(json.dumps(blender_frames.inspect_plate(*sys.argv[2:])))")
        command = [sys.executable, "-I", "-c", script, str(Path(blender_frames.__file__).resolve().parent),
                   str(frames), str(rate), str(staged)]
        result = json.loads(self.run_process(command, "encode"))
        if not isinstance(result, dict):
            raise Refused("the plate verifier did not return verification evidence")
        return result

    def publish(self, temporary, permanent):
        self.verify_storage("save")
        if not plain_file(temporary):
            raise Refused(f"the pilot did not create {temporary.name}")
        plain_file(permanent)
        os.replace(temporary, permanent)

    def measurements(self):
        swap = self.start_host.get("swap_used_mb")
        return {"wall_seconds": round(time.monotonic() - self.start, 3),
                "first_frame_file_seconds": self.first_frame_s,
                "first_render_batch_seconds": self.first_batch_s,
                "peak_process_tree_rss_mib": self.peak_rss,
                "peak_scratch_bytes": self.peak_scratch,
                "max_host_pressure": self.peak_pressure,
                "peak_swap_growth_mib": None if swap is None else round(self.peak_swap - swap, 2),
                "operations": self.durations}


def native_scene(pilot, checkpoint, state):
    scene, pending = pilot.job / "fixture.blend", pilot.job / ".fixture-part.blend"
    if state["scene_sha256"] is None:
        if plain_file(scene):
            raise Refused("an unrecorded native scene is present; use a different job ID")
        if plain_file(pending):
            pilot.verify_storage("save")
            pending.unlink()
        pilot.execute("author", pending, dict(operation="author", **FIXTURE))
        if not plain_file(pending):
            raise Refused("Blender did not save its native fixture")
        observed = pilot.execute("inspect", pending, dict(operation="inspect", **FIXTURE))
        state["scene_sha256"] = file_sha(pending)
        state["build_sha256"] = build_sha(state["inputs"], state["scene_sha256"])
        pilot.verify_storage("save")
        write_json(checkpoint, state)
        pilot.publish(pending, scene)
    else:
        ready = plain_file(scene)
        source = scene if ready else pending
        if not plain_file(source) or file_sha(source) != state["scene_sha256"]:
            raise Refused("the saved Blender scene is missing or changed; use a different job ID")
        observed = pilot.execute("inspect", source, dict(operation="inspect", **FIXTURE))
        if not ready:
            pilot.publish(source, scene)
    return scene, observed


def render_frames(pilot, scene, folder, checkpoint, state):
    missing = []
    expected_paths = {frame_path(folder, frame) for frame in range(1, FRAME_COUNT + 1)}
    if set(folder.iterdir()) - expected_paths:
        raise Refused("the checkpoint directory contains unexpected frames")
    for frame in range(1, FRAME_COUNT + 1):
        pilot.verify_storage()
        output = frame_path(folder, frame)
        if plain_file(output) and str(frame) in state["frames"]:
            try:
                if blender_frames.digest_frame(output) == state["frames"][str(frame)]:
                    continue
            except (OSError, ValueError):
                pass
        missing.append(frame)
    reused = FRAME_COUNT - len(missing)
    for start, end in batches(missing):
        stage = pilot.work / f"frames-{start:04d}-{end:04d}"
        directory(stage, pilot.job_identity.st_dev)
        pilot.execute("render", scene, {"operation": "render", "frames": [start, end]}, start, end, stage)
        if pilot.first_batch_s is None:
            pilot.first_batch_s = round(time.monotonic() - pilot.start, 3)
        paths = {frame: frame_path(stage, frame) for frame in range(start, end + 1)}
        if set(stage.iterdir()) != set(paths.values()) or not all(plain_file(path) for path in paths.values()):
            raise Refused("the Blender chunk did not write the exact requested frames")
        hashes = {str(frame): blender_frames.digest_frame(path) for frame, path in paths.items()}
        for frame, path in paths.items():
            pilot.publish(path, frame_path(folder, frame))
        state["frames"].update(hashes)
        state.pop("plate", None)
        pilot.verify_storage("save")
        write_json(checkpoint, state)
    return reused


def run_pilot(path, metadata, project, job_id, rate):
    if not JOB_ID.fullmatch(job_id):
        raise Refused("job ID must contain 1–64 letters, digits, underscores or hyphens and start with a letter or digit")
    project, roots = external_project(project)
    device = project.stat().st_dev
    mount = production_roots.MountedStorage(project, rs=roots)
    mount.check("save")
    storage.gate(project, "render", need_gb=1.0, quiet=True)
    if production_roots.storage_pauses(project):
        raise Refused("the project has an unresolved storage pause")
    with safety.hold(LEASE, project, note="synthetic Blender Phase 1") as lease:
        token = resource_ledger.reserve("blender-phase1", str(project), LIMIT_BYTES, volume=project,
                                        io_limit=1, expected_device=device)
        try:
            job = project
            for name in (".film-editor", "independent", "blender-phase1", job_id):
                mount.check("save")
                job = job / name
                identity = directory(job, device)
            with job_lock(job / ".lock"), interruptible():
                return run_locked(path, metadata, job, mount, identity, lease, rate)
        finally:
            resource_ledger.release(token)


def run_locked(path, metadata, job, mount, identity, lease, rate):
    mount.check("save")
    if not os.path.samestat(job.lstat(), identity):
        raise Refused("the pilot directory changed identity before launch")
    runtime = runtime_version(path)
    if not runtime["supported"]:
        raise Refused(f"this Phase 1 fixture is pinned to Blender {VERSION}; found {runtime['version']}")
    inputs = {"blender_sha256": file_sha(path), "adapter_sha256": file_sha(ADAPTER),
              "version": runtime["version"], "rate": str(rate), "native_rate": "24", "frame_count": FRAME_COUNT}
    checkpoint = job / "checkpoint.json"
    state = read_checkpoint(checkpoint, inputs, job)
    mount.check("save")
    if not os.path.samestat(job.lstat(), identity):
        raise Refused("the pilot directory changed identity before checkpointing")
    write_json(checkpoint, state)
    frames = job / "frames"
    directory(frames, identity.st_dev)
    work = Path(tempfile.mkdtemp(prefix=".work-", dir=job))
    work_identity = work.lstat()
    pilot = Pilot(path, job, mount, identity, work, frames)
    try:
        scene, observed = native_scene(pilot, checkpoint, state)
        reused = render_frames(pilot, scene, frames, checkpoint, state)
        pilot.budget()
        anchors = blender_frames.verify_anchors(frames)
        plate = job / "plate.mov"
        recorded = state.get("plate")
        if not (recorded and plain_file(plate) and file_sha(plate) == recorded["sha256"]):
            staged = work / "plate.mov"
            checks = pilot.encode_plate(frames, rate, staged)
            pilot.budget()
            recorded = {"sha256": file_sha(staged), "checks": checks}
            pilot.publish(staged, plate)
            state["plate"] = recorded
            pilot.verify_storage("save")
            write_json(checkpoint, state)
        pilot.budget()
        if file_sha(scene) != state["scene_sha256"]:
            raise Refused("the native scene changed after readback")
        handoff = job / "handoff.json"
        handoff_data = blender_frames.production_handoff(scene, plate, rate)
        pilot.verify_storage("save")
        write_json(handoff, handoff_data)
        receipt = {"schema": SCHEMA, "status": "implemented", "outcome": "fixture-run",
                   "scope": "caller-supplied executable, no external attestation", "inputs": inputs,
                   "blender": {**metadata, **runtime}, "lease": lease, "identity": state["build_sha256"],
                   "scene": str(scene), "scene_sha256": state["scene_sha256"], "native_readback": observed,
                   "editorial_rate": str(rate), "anchors": anchors, "plate": str(plate), "plate_evidence": recorded,
                   "handoff": str(handoff), "handoff_sha256": file_sha(handoff), "frame_hashes": state["frames"],
                   "frames_reused": reused, "frames_rendered": FRAME_COUNT - reused, "metrics": pilot.measurements()}
        pilot.verify_storage("save")
        write_json(job / "receipt.json", receipt)
        return receipt
    finally:
        try:
            pilot.verify_storage("save")
            if os.path.samestat(work.lstat(), work_identity):
                shutil.rmtree(work)
        except (OSError, production_roots.Unavailable, Refused):
            pass  # do not clean a path on a replaced or disconnected volume


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action", required=True)
    for name in ("check", "probe", "run"):
        command = modes.add_parser(name)
        command.add_argument("--blender", required=True, help="explicit Blender executable or macOS app path")
        if name == "run":
            command.add_argument("--project", required=True)
            command.add_argument("--job", required=True)
            command.add_argument("--rate", choices=RATES, default="24")
    args = parser.parse_args(argv)
    try:
        path, report = executable(args.blender)
        if args.action == "probe":
            report.update(runtime_version(path))
        elif args.action == "run":
            report = run_pilot(path, report, args.project, args.job, RATES[args.rate])
        print(json.dumps(report, indent=2, sort_keys=True))
    except (OSError, ValueError, subprocess.SubprocessError, production_roots.Unavailable,
            storage.StorageRefused, safety.LeaseRefused, safety.ContractMissing) as exc:
        print(f"blender_pilot: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("blender_pilot: interrupted", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
