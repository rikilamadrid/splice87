#!/usr/bin/env python3
"""Bounded, pressure-aware, resumable queue for heavy jobs (renders, encodes, model inference, long verifications).

Every agent of every production that starts a heavy job goes through this queue, so collaboration never turns into
unlimited simultaneous execution:

- Slots: at most `--slots` heavy jobs run on this machine at once (default 1), across sessions and agents. A slot is an
  exclusive lock file under the SPLICE87 home (`state/heavy-slots/`), released by the OS if the holder dies.
- Pressure gate: before a job starts, the macOS memory-pressure free percentage must be at least `--min-free` and
  free swap at least `--min-swap-mb`; otherwise the job waits (no polling faster than `--poll` seconds).
- Measured: each job runs under /usr/bin/time -l; its wall time and peak resident memory are recorded.
- Storage admission: a job that declares "project" (its production), "need_gb" (what it will write) or "target" (where)
  is admitted only through the storage gate (storage.py gate on its target, default its project, as a "render" or the
  job's "storage_job"), and only while the internal volume keeps the OS floor (storage policy `os_floor_gb`, default
  30 GiB) plus its need. An owner-authorised override for the production (storage.py authorise-override) is applied
  automatically and logged as OVERRIDE (authorised by ...); the job runs with $SPLICE87_PRODUCTION set so the tools
  it starts apply it too. A refusal is final for that run (recorded as failed with exit 2 and the reason), never a
  wait for storage recovery. Jobs that declare none of these are admitted exactly as before.
- Resumable: finished jobs are checkpointed in the state file and skipped when the queue is run again, so an
  interrupted queue resumes where it stopped instead of starting over. A failed job stays failed until rerun.
- Disk I/O classes: a job with "class": "background" (a long verification, a bulk copy, an index build) runs under
  macOS background I/O and CPU policy (taskpolicy -b) in its own slot pool, beside the foreground slot. The kernel
  then gives it the whole drive when nothing else needs it and delays its I/O when a foreground job (a render, an
  export) reads or writes. Measured on two USB drives during a 214 GB archive verification: at default priority the
  verification halved a render-shaped reader on the same drive (41 -> 18 MB/s); in background the reader got
  38-39 MB/s back while the verification kept about 95 % of its own rate. `background --pid PID` demotes a job
  that is already running, without restarting it or losing its checkpoints.

- Host-wide: each job also reserves its cores and memory in the host resource broker (resource_broker.py) as a
  `heavy` job, keyed by its name and queue state (job fields "cores" and "mem_gb", default 2 and 2; "key" overrides
  the key), so queues of different sessions and every other brokered job share one budget, and Adobe work goes first.
- Bounded: no wait is unbounded. A job that cannot get its slot, pass the pressure gate or get its reservation
  within --wait-max seconds (default 3600) stops the queue with exit 75; finished jobs stay checkpointed, so running
  the queue again resumes it.

Usage:
  heavy_queue.py run --queue jobs.json --state state.json [--slots 1] [--min-free 35] [--min-swap-mb 512] [--wait-max 3600]
  heavy_queue.py status --state state.json
  heavy_queue.py background --pid PID [--undo]

jobs.json: {"jobs": [{"name": "O1", "cmd": ["python3", "exp.py", "O1"], "cwd": "/path", "env": {"K": "V"},
                       "class": "foreground" | "background",
                       "project": "/path/to/production", "need_gb": 12.0, "target": "/path/written",
                       "storage_job": "render"}]}
"""
import argparse
import contextlib
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from splice_home import data_home  # noqa: E402


def memory_free_pct():
    """macOS memory_pressure 'free percentage'; None where the tool does not exist."""
    try:
        out = subprocess.run(["memory_pressure"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"free percentage:\s*(\d+)%", out)
    return int(m.group(1)) if m else None


def swap_free_mb():
    try:
        out = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"free = ([\d.]+)M", out)
    return float(m.group(1)) if m else None


def gate_ok(min_free, min_swap_mb, free=memory_free_pct, swap=swap_free_mb):
    """(ok, reason). Unknown measurements (non-macOS) do not block."""
    f, s = free(), swap()
    if f is not None and f < min_free:
        return False, f"memory free {f}% < {min_free}%"
    if s is not None and s < min_swap_mb:
        return False, f"swap free {s:.0f} MB < {min_swap_mb} MB"
    return True, f"memory free {f}%, swap free {s} MB"


def io_prefix(job_class, platform=sys.platform):
    """The command prefix that applies a job's disk I/O class: background I/O and CPU on macOS, idle I/O class and
    low CPU priority on Linux, nothing for foreground jobs."""
    if job_class != "background":
        return []
    if platform == "darwin":
        return ["taskpolicy", "-b"]
    if platform.startswith("linux"):
        return ["ionice", "-c", "3", "nice", "-n", "19"]
    return []


def demote(pid, undo=False, platform=sys.platform):
    """Move a running job (and the children it starts afterwards) to background I/O and CPU, or back."""
    if platform != "darwin":
        raise SystemExit("background --pid needs macOS taskpolicy")
    subprocess.run(["taskpolicy", "-B" if undo else "-b", "-p", str(int(pid))], check=True)


class Deferred(Exception):
    """A job could not start within its wait limit; the queue stops (exit 75) and resumes when run again."""


@contextlib.contextmanager
def slot(slots, home=None, poll=5.0, sleep=time.sleep, pool="heavy", wait_max=None):
    """Hold one of `slots` machine-wide slots of a pool (heavy = foreground, heavy-bg = background I/O). Waits at most
    `wait_max` seconds (None: no limit, for callers that bound the wait themselves), then raises Deferred."""
    d = Path(home or data_home()) / "state" / f"{pool}-slots"
    d.mkdir(parents=True, exist_ok=True)
    waited = 0.0
    while True:
        for i in range(max(1, slots)):
            fh = open(d / f"slot-{i}.lock", "a+")
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fh.close()
                continue
            try:
                fh.seek(0)
                fh.truncate()
                fh.write(json.dumps({"pid": os.getpid(), "since": time.time()}))
                fh.flush()
                yield i
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
                fh.close()
            return
        if wait_max is not None and waited >= wait_max:
            raise Deferred(f"no free {pool} slot within {wait_max:.0f} s")
        sleep(poll)
        waited += poll


def declares_storage(job):
    return any(job.get(k) not in (None, "") for k in ("project", "need_gb", "target"))


def storage_admission(job):
    """(ok, reason, info) for a job that declares its storage (declares_storage). The storage gate on the job's
    target (its production's owner override applies automatically), then the OS floor on the internal volume, which
    nothing overrides. Jobs that declare nothing are admitted without a disk check, as before."""
    if not declares_storage(job):
        return True, "no storage declared", {}
    import storage
    try:
        pol = storage.load_policy()
        need = float(job.get("need_gb") or 0)
        target = job.get("target") or job.get("project") or job.get("cwd") or os.getcwd()
        kind = job.get("storage_job") or "render"
        res = storage.gate(target, kind, need, policy=pol, quiet=True, project=job.get("project"))
        floor = storage.os_floor_gb(pol)
        free = storage.disk(storage.internal_volume())["free_gb"]
        hard = storage.floor_problem(free, need if res["internal"] else 0, floor)
        if hard:
            return False, f"storage: REFUSED — {hard} (OS floor, not overridable)", res
    except storage.StorageRefused as e:
        return False, str(e), {}
    except (OSError, ValueError, SystemExit) as e:
        return False, f"storage: REFUSED — the storage check could not run ({e})", {}
    if res.get("label"):
        return True, f"storage: {res['label']} — {res['why']}; OS floor {floor:g} GiB kept ({free:.1f} GiB free)", res
    if res.get("override"):
        return True, f"storage: OVERRIDE — {res['why']}", res
    return True, f"storage: OK ({res['free_gb']:.1f} GB free on the target; internal {free:.1f} GiB, floor {floor:g} GiB)", res


DEFAULT_JOB_TIMEOUT_S = 6 * 3600     # a hung job must not hold a machine-wide slot forever (CONTRIBUTING)


def _stop_group(proc, grace=10.0):
    """Stop the job's whole process group (the real job runs under /usr/bin/time or taskpolicy, as a grandchild, and
    may ignore SIGTERM): SIGTERM, wait until the group is gone or the grace ends, then SIGKILL the group."""
    import signal
    pgid = proc.pid                                 # start_new_session: the child leads its own group
    # macOS answers EPERM (not ESRCH) for a group whose remaining members are all exiting: orphans re-parented to
    # launchd that it has not reaped yet (about 10 ms). That group is still present, so EPERM means "keep waiting",
    # never "gone" and never an error; only ESRCH ends the wait early.
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        proc.wait()
        return
    except PermissionError:
        pass
    deadline = time.monotonic() + grace
    while True:
        proc.poll()                                 # reap the direct child, so a zombie does not keep the group alive
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            break
        except PermissionError:
            pass
        if time.monotonic() >= deadline:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(pgid, signal.SIGKILL)
            break
        time.sleep(0.05)
    proc.wait()


def run_job(job):
    """Run one job with a timeout (job "timeout_s", default 6 h): on expiry its whole process group is stopped, so
    the slot is never released while the job still runs. Output streams to the job's "log" file (or a temporary
    file), never into memory; the report keeps its last 2,000 characters."""
    import tempfile
    cmd = list(job["cmd"])
    timed = Path("/usr/bin/time").exists() and sys.platform == "darwin"
    env = dict(os.environ, **{k: str(v) for k, v in (job.get("env") or {}).items()})
    if job.get("project") and "SPLICE87_PRODUCTION" not in (job.get("env") or {}):
        env["SPLICE87_PRODUCTION"] = str(job["project"])   # the job's own production, never an inherited one
    timeout = float(job.get("timeout_s") or DEFAULT_JOB_TIMEOUT_S)
    log_path = Path(job["log"]) if job.get("log") else None
    t0 = time.time()
    with (open(log_path, "wb+") if log_path else tempfile.TemporaryFile("wb+")) as out:
        proc = subprocess.Popen((["/usr/bin/time", "-l"] if timed else []) + io_prefix(job.get("class")) + cmd,
                                cwd=job.get("cwd"), env=env, stdout=out, stderr=subprocess.STDOUT,
                                start_new_session=True)
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _stop_group(proc)
            code = 124
            out.write(f"\nheavy_queue: timed out after {timeout:.0f} s; process group stopped\n".encode())
        except BaseException:
            _stop_group(proc, grace=2.0)
            raise
        out.flush()
        size = out.seek(0, os.SEEK_END)
        out.seek(max(0, size - 64 * 1024))
        tail = out.read().decode("utf-8", "replace")
    m = re.search(r"(\d+)\s+maximum resident set size", tail)
    return {"exit": code, "seconds": round(time.time() - t0, 1),
            "peak_rss_mb": round(int(m.group(1)) / 1048576) if m else None,
            "tail": tail[-2000:], **({"log": str(log_path)} if log_path else {})}


def broker_reservation(job, state_path, wait_max):
    """The job's host-wide reservation (resource_broker), released when the job ends."""
    import resource_broker
    return resource_broker.reservation(
        job.get("key") or f"heavy-queue:{Path(state_path).resolve()}:{job['name']}", "heavy",
        float(job.get("cores", 2)), float(job.get("mem_gb", 2)), wait_max=wait_max, checkpoint=str(state_path),
        command=" ".join(map(str, job["cmd"]))[:400])


def run(queue, state_path, slots=1, min_free=35, min_swap_mb=512, poll=30.0, home=None,
        runner=run_job, gate=gate_ok, sleep=time.sleep, log=print, bg_slots=1, admit=storage_admission,
        wait_max=3600.0, reserve=broker_reservation):
    jobs = queue["jobs"]
    names = [j["name"] for j in jobs]
    if len(set(names)) != len(names):
        raise ValueError("job names must be unique (they key the checkpoint)")
    state_path = Path(state_path)
    st = json.loads(state_path.read_text()) if state_path.exists() else {"done": {}, "failed": {}}
    st.pop("deferred", None)

    def save():
        tmp = state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, indent=1))
        os.replace(tmp, state_path)

    for job in jobs:
        n = job["name"]
        if n in st["done"]:
            log(f"skip {n}: done")
            continue
        bg = job.get("class") == "background"
        try:
            with slot(bg_slots if bg else slots, home, sleep=sleep, pool="heavy-bg" if bg else "heavy",
                      wait_max=wait_max):
                waited = 0.0
                while True:
                    ok, why = gate(min_free, min_swap_mb)
                    if ok:
                        break
                    if waited >= wait_max:
                        raise Deferred(f"the memory gate stayed closed for {waited:.0f} s: {why}")
                    if waited == 0 or waited % 300 < poll:
                        log(f"wait {n}: {why}")
                    sleep(poll)
                    waited += poll
                ok, why, _info = admit(job)          # after the memory wait: free space is measured when the job starts
                if not ok:
                    rec = {"exit": 2, "seconds": 0.0, "peak_rss_mb": None, "refused": why, "tail": why}
                else:
                    if declares_storage(job):
                        log(f"admit {n}: {why}")
                    try:
                        with reserve(job, state_path, max(0.0, wait_max - waited)) as grant:
                            rec = runner(job)
                            grant.exit_code = rec["exit"]
                    except Exception as exc:
                        import resource_broker
                        if isinstance(exc, resource_broker.BrokerError):    # busy, duplicate or too large: not started
                            raise Deferred(str(exc)) from exc
                        raise
        except Deferred as exc:
            st["deferred"] = {"job": n, "why": str(exc), "at": time.time()}
            save()
            log(f"deferred {n}: {exc}. Finished jobs are checkpointed; run the queue again to resume.")
            return st
        rec["waited_s"] = waited
        if rec["exit"] == 0:
            st["done"][n] = rec
            st["failed"].pop(n, None)
        else:
            st["failed"][n] = rec
        save()
        if rec.get("refused"):
            log(f"{n}: REFUSED by storage admission — {rec['refused']}")
        else:
            log(f"{n}: exit {rec['exit']}, {rec['seconds']} s, peak {rec['peak_rss_mb']} MB")
    return st


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--queue", required=True)
    r.add_argument("--state", required=True)
    r.add_argument("--slots", type=int, default=1)
    r.add_argument("--min-free", type=int, default=35)
    r.add_argument("--min-swap-mb", type=int, default=512)
    r.add_argument("--poll", type=float, default=30.0)
    s = sub.add_parser("status")
    s.add_argument("--state", required=True)
    b = sub.add_parser("background")
    b.add_argument("--pid", required=True, type=int)
    b.add_argument("--undo", action="store_true")
    r.add_argument("--bg-slots", type=int, default=1)
    r.add_argument("--wait-max", type=float, default=3600.0,
                   help="seconds a job may wait for its slot, the memory gate and its reservation (default 3600)")
    a = ap.parse_args(argv)
    if a.cmd == "background":
        demote(a.pid, a.undo)
        print(f"{a.pid}: {'default' if a.undo else 'background'} I/O and CPU policy")
        return 0
    if a.cmd == "status":
        st = json.loads(Path(a.state).read_text())
        for n, rec in st["done"].items():
            print(f"done   {n}: {rec['seconds']} s, peak {rec['peak_rss_mb']} MB")
        for n, rec in st["failed"].items():
            print(f"FAILED {n}: exit {rec['exit']}" + (f" ({rec['refused']})" if rec.get("refused") else ""))
        return 0
    st = run(json.loads(Path(a.queue).read_text()), a.state, a.slots, a.min_free, a.min_swap_mb, a.poll,
             log=lambda m: print(m, flush=True), bg_slots=a.bg_slots, wait_max=a.wait_max)
    if st.get("deferred"):
        return 75
    return 0 if not st["failed"] else 1


if __name__ == "__main__":
    sys.exit(main())
