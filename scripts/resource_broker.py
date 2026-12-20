#!/usr/bin/env python3
"""Host resource broker: shared CPU and memory reservations for heavy work, across every cooperating agent on one
machine (any agent config home, any Codex session, any repository, any production), with no daemon and no reliance on
agents messaging each other. The only coordination channel is a ledger file under one host-level home, guarded by
flock. Standard library only; runs on Python 3.9+, so a standalone copy can live outside the skill.

Why: two agent sessions once started heavy jobs at the same moment (an 8-worker render and audio analysis) while
Premiere held a large footprint. Each job had budgeted disk only. Premiere was paged out and its scripting bridge
timed out. Every heavy job now reserves cores and memory here first, and every session sees every reservation.

Classes
  interactive  Adobe work: native Premiere builds, After Effects / Photoshop operations, aerender, exports. Priority:
               while one is reserved or waiting, heavy jobs wait for it and run one at a time.
  heavy        renders, encodes, ffmpeg batches, model inference (whisper, mlx), analysis, scratch.py jobs.
  light        short probes and QC; recorded and counted, never gated on concurrency.

Admission (all under one flock; state is a JSON ledger in the broker home)
  * duplicate: a live reservation with the same --job-key refuses the request at once (exit 76) and names its holder.
  * budget: memory and cores of every live job (the larger of declared and measured) plus the request must fit the
    host budget: physical memory minus an OS headroom, minus a protected headroom for Adobe applications while any
    runs (the larger of their measured resident size and adobe_protect_gb, capped); cores minus system cores, minus
    Adobe cores while Adobe runs. Heavy processes that run WITHOUT a reservation are measured too and count against
    the budget, so an agent that skipped the broker still causes backpressure instead of silent contention.
    A request larger than the whole host budget is refused (exit 77).
  * live signals (heavy): memory pressure must be normal, the active swap-out rate (vm_stat delta) below its limit
    and free memory above its floor. Interactive and light jobs wait only on critical pressure or heavy paging.
  * concurrency: at most max_heavy_jobs heavy jobs, max_heavy_jobs_while_adobe while Adobe runs or an interactive
    job is reserved or waiting. Heavy jobs queue FIFO behind each other and behind waiting interactive jobs.
  * workers: a job may ask for up to N workers of a declared size (--workers-max, --per-worker-mem-gb,
    --per-worker-cores). It is granted the largest count that fits; a reduction is logged, never silent. Fewer
    workers produce the same output more slowly. The broker never changes quality settings.

Bounded waits: a request that cannot be admitted waits with backoff (5 s doubling to 60 s, jittered) for at most
--wait-max seconds (default 900, cap 4 h), then exits 75 naming who holds the resources. A job key deferred
max_deferrals times within deferral_window_s is refused at once (exit 75): stop retrying and escalate.

Liveness: a reservation records the reserving pid and its start time (and, for `run`, the child's). It is reclaimed
when every recorded process is gone, a zombie, or a pid reused by another process. A reclaimed or failed job that
declared --checkpoint is kept as recoverable: `status` lists it and the next run of the same key gets
RESOURCE_BROKER_CHECKPOINT. The broker never signals a process it did not start.

Usage
  resource_broker.py run --class heavy --cores 2 --mem-gb 3 --job-key K [--owner O] [--wait-max S] [--checkpoint P]
                         [--expected-s S] [--workers-max N --per-worker-mem-gb G [--per-worker-cores C]
                         [--min-workers M]] -- COMMAND ...        ({workers} in COMMAND becomes the granted count;
                                                                   also exported as RESOURCE_BROKER_WORKERS)
  resource_broker.py reserve ... (--pid PID | --ttl S)  -> prints {"id": ..., "workers": ...}
  resource_broker.py heartbeat --id ID | release --id ID [--exit N]
  resource_broker.py workers --per-worker-mem-gb G [--per-worker-cores C] [--max N] [--min M] [--class heavy]
  resource_broker.py status [--json]     reservations, waiting requests, recoverable jobs, and UNRESERVED heavy
                                         processes (owner pid, agent session and config home, cwd)
  resource_broker.py policy
  resource_broker.py install --dest FILE --home DIR [--policy FILE]   (a standalone copy with that home baked in)

Exit codes: 0 ok (run: the command's own status); 64 usage; 70 broker error (unreadable state: fails closed);
75 deferred (busy past --wait-max, or retry budget exhausted); 76 duplicate job key; 77 larger than the host budget.

Home: --home, else $RESOURCE_BROKER_HOME, else the home baked in by `install`, else (inside SPLICE87) the `home` in
<SPLICE87 data home>/resource-broker.json, else <SPLICE87 data home>/state/resources, else
~/.local/state/resource-broker. Policy: $RESOURCE_BROKER_POLICY, else the baked or pointed policy, else
<home>/policy.json; missing keys take host-sized defaults.
"""
import argparse
import contextlib
import fcntl
import json
import os
import random
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

SCHEMA = 1
VERSION = "1.0.0"
DEFAULT_HOME = None          # an installed copy has its home baked in here (see `install`)
DEFAULT_POLICY = None

EXIT_USAGE, EXIT_INTERNAL, EXIT_DEFERRED, EXIT_DUPLICATE, EXIT_TOO_LARGE = 64, 70, 75, 76, 77
CLASSES = ("interactive", "heavy", "light")
PRIORITY = {"interactive": 0, "heavy": 1, "light": 2}
ADOBE_APPS = ("Adobe Premiere Pro", "Adobe After Effects", "Adobe Photoshop", "Adobe Illustrator", "Adobe Media Encoder")
HARNESSES = ("claude", "codex")
# executables that do heavy work when they are large or busy; others (browsers, the OS, Adobe) are never "jobs"
HEAVY_EXE = re.compile(r"^(ffmpeg|ffprobe|whisper[\w.-]*|python[\d.]*|Python|uv|aerender|blender|Blender|sox|"
                       r"mlx[\w.-]*|x264|x265|HandBrakeCLI|demucs|melt|kdenlive_render|swift-frontend)$")
ENV_RESERVATION, ENV_WORKERS, ENV_JOB_KEY, ENV_CHECKPOINT = (
    "RESOURCE_BROKER_RESERVATION", "RESOURCE_BROKER_WORKERS", "RESOURCE_BROKER_JOB_KEY", "RESOURCE_BROKER_CHECKPOINT")
TEST_MARKER = "TEST-HOME"    # only a home holding this file honours RESOURCE_BROKER_FAKE_HOST
GB = 1024 ** 3


class BrokerError(Exception):
    code = EXIT_INTERNAL


class Deferred(BrokerError):
    code = EXIT_DEFERRED


class Duplicate(BrokerError):
    code = EXIT_DUPLICATE


class TooLarge(BrokerError):
    code = EXIT_TOO_LARGE


REFUSALS = (Deferred, Duplicate, TooLarge)   # verdicts; any other failure means the broker itself is unavailable


# ---------------------------------------------------------------- policy
def default_policy(physical_gb, ncpu):
    """Budgets sized to the host. On a 24 GB, 10-core machine: 4 GB OS headroom, 10-14 GB protected for Adobe while
    it runs (heavy work then shares 6-10 GB; 20 GB otherwise), 8 cores for brokered work (6 while Adobe runs)."""
    return {
        "os_headroom_gb": round(min(8.0, max(4.0, 0.15 * physical_gb)), 1),
        "adobe_protect_gb": float(max(6, round(0.4 * physical_gb))),
        "adobe_protect_max_gb": float(max(8, round(0.6 * physical_gb))),
        "system_cores": 2,
        "adobe_protect_cores": 2,
        "max_heavy_jobs": 2,
        "max_heavy_jobs_while_adobe": 1,
        "max_interactive_jobs": 2,
        "heavy_min_free_pct": 10,
        "heavy_min_free_pct_while_adobe": 20,
        "heavy_max_pressure": 1,          # kern.memorystatus_vm_pressure_level: 1 normal, 2 warning, 4 critical
        "heavy_max_swapout_mb_s": 16.0,   # host_memory's warn level: active paging blocks new heavy work
        "interactive_max_pressure": 2,
        "interactive_max_swapout_mb_s": 96.0,   # host_memory's stop level
        "unreserved_min_gb": 0.75,        # a process this large (or this busy) counts as unreserved heavy work
        "unreserved_min_cpu_pct": 80.0,
        "wait_max_default_s": 900,
        "wait_max_cap_s": 4 * 3600,
        "backoff_initial_s": 5.0,
        "backoff_max_s": 60.0,
        "max_deferrals": 3,
        "deferral_window_s": 7200,
        "heartbeat_s": 30,
        "ttl_max_s": 12 * 3600,
        "recoverable_keep_s": 7 * 86400,
        "under_declared_ratio": 1.5,
    }


def load_policy(physical_gb, ncpu, path=None):
    pol = default_policy(physical_gb, ncpu)
    if path and Path(path).is_file():
        try:
            over = json.loads(Path(path).read_text())
        except (OSError, ValueError) as exc:
            raise BrokerError("resource policy %s is unreadable (%s): fix it; nothing was admitted" % (path, exc))
        unknown = sorted(set(over) - set(pol) - {"comment", "_comment", "notes"})
        if unknown:
            raise BrokerError("resource policy %s has unknown keys %s: fix it; nothing was admitted" % (path, unknown))
        for k, v in over.items():
            if k in pol:
                if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
                    raise BrokerError("resource policy %s: %s must be a non-negative number" % (path, k))
                pol[k] = v
    return pol


# ---------------------------------------------------------------- home
def _splice_pointer():
    """(data_home, pointer dict) when this copy runs inside SPLICE87, else (None, {})."""
    here = Path(__file__).resolve().parent
    if not (here / "splice_home.py").is_file():
        return None, {}
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    import splice_home
    data = Path(splice_home.data_home())
    pointer = data / "resource-broker.json"
    if not pointer.is_file():
        return data, {}
    try:
        return data, json.loads(pointer.read_text())
    except (OSError, ValueError) as exc:
        raise BrokerError("%s is unreadable (%s): fix it; nothing was admitted" % (pointer, exc))


def resolve_home(home=None):
    if home:
        return Path(home).expanduser()
    if os.environ.get("RESOURCE_BROKER_HOME"):
        return Path(os.environ["RESOURCE_BROKER_HOME"]).expanduser()
    if DEFAULT_HOME:
        return Path(DEFAULT_HOME).expanduser()
    data, cfg = _splice_pointer()
    if data is not None:
        if cfg.get("home"):
            return Path(cfg["home"]).expanduser()
        home = data / "state" / "resources"
        import splice_home
        if splice_home.under_test():                  # a throwaway test home: never the real host ledger
            home.mkdir(parents=True, exist_ok=True)
            (home / TEST_MARKER).touch()
        return home
    return Path("~/.local/state/resource-broker").expanduser()


def resolve_policy_path(home):
    if os.environ.get("RESOURCE_BROKER_POLICY"):
        return Path(os.environ["RESOURCE_BROKER_POLICY"]).expanduser()
    if DEFAULT_POLICY:
        return Path(DEFAULT_POLICY).expanduser()
    if not DEFAULT_HOME and not os.environ.get("RESOURCE_BROKER_HOME"):
        _, cfg = _splice_pointer()
        if cfg.get("policy"):
            return Path(cfg["policy"]).expanduser()
    return Path(home) / "policy.json"


# ---------------------------------------------------------------- reading the host (read only)
def _run(cmd, timeout=10):
    """stdout of a read-only command, or "" (Popen directly: callers' tests may stub subprocess.run)."""
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                             text=True, env=dict(os.environ, LC_ALL="C", TZ="UTC"))   # the same start-time format as session.proc
    except OSError:
        return ""
    try:
        return p.communicate(timeout=timeout)[0] or ""
    except subprocess.TimeoutExpired:
        p.kill()
        p.communicate()
        return ""


def parse_ps(text):
    """`ps -axo pid=,ppid=,rss=,pcpu=,stat=,lstart=,comm=` -> {pid: {...}}."""
    procs = {}
    for line in (text or "").splitlines():
        parts = line.split(None, 10)
        if len(parts) < 11 or not parts[0].isdigit():
            continue
        try:
            procs[int(parts[0])] = {"ppid": int(parts[1]), "rss_gb": int(parts[2]) / 1048576.0,
                                    "pcpu": float(parts[3]), "stat": parts[4], "started": " ".join(parts[5:10]),
                                    "comm": parts[10]}
        except ValueError:
            continue
    return procs


def process_table(run=_run):
    return parse_ps(run(["ps", "-axo", "pid=,ppid=,rss=,pcpu=,stat=,lstart=,comm="]))


def adobe_resident(procs):
    out = {}
    for p in procs.values():
        for app in ADOBE_APPS:
            if app in p["comm"]:
                out[app] = round(out.get(app, 0.0) + p["rss_gb"], 2)
    return out


def _swapouts(run):
    text = run(["vm_stat"])
    size = re.search(r"page size of (\d+) bytes", text or "")
    outs = re.search(r"Swapouts:\s+(\d+)", text or "")
    return (int(size.group(1)), int(outs.group(1))) if size and outs else (None, None)


def sample_host(run=_run, interval=1.0, sleep=time.sleep):
    """One read-only sample: physical memory, cores, pressure level, free %, active swap-out rate (two vm_stat reads
    `interval` seconds apart), the resident size of each running Adobe application, and the process table."""
    mem = run(["sysctl", "-n", "hw.memsize"]).strip()
    ncpu = run(["sysctl", "-n", "hw.ncpu"]).strip()
    pressure = run(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"]).strip()
    free = re.search(r"free percentage:\s*(\d+)%", run(["memory_pressure", "-Q"]) or "")
    page, s0 = _swapouts(run)
    t0 = time.monotonic()
    rate = None
    if s0 is not None and interval > 0:
        sleep(interval)
        _, s1 = _swapouts(run)
        dt = time.monotonic() - t0
        if s1 is not None and s1 >= s0 and dt > 0:
            rate = round((s1 - s0) * page / 1048576.0 / dt, 1)
    procs = process_table(run)
    return {"physical_gb": int(mem) / GB if mem.isdigit() else None,
            "ncpu": int(ncpu) if ncpu.isdigit() else (os.cpu_count() or 2),
            "pressure": int(pressure) if pressure.isdigit() else None,
            "free_pct": int(free.group(1)) if free else None,
            "swapout_mb_s": rate,
            "adobe_gb": adobe_resident(procs),
            "procs": procs}


IDLE_FAKE = {"physical_gb": 24, "ncpu": 10, "pressure": 1, "free_pct": 60, "swapout_mb_s": 0.0, "adobe_gb": {}}


def default_sampler(home):
    """The real host, or, in a test home only, the JSON sample in $RESOURCE_BROKER_FAKE_HOST (an idle host when
    unset). A production home never reads a fake sample, even if the variable leaks into its environment.
    A fake sample may carry "procs" (pid -> row) that are merged over the real process table."""
    if (Path(home) / TEST_MARKER).exists():
        path = os.environ.get("RESOURCE_BROKER_FAKE_HOST")

        def fake():
            extra = json.loads(Path(path).read_text()) if path else {}
            s = dict(IDLE_FAKE, **{k: v for k, v in extra.items() if k != "procs"})
            s["procs"] = process_table()       # liveness is always real
            for pid, row in (extra.get("procs") or {}).items():
                s["procs"][int(pid)] = dict(row, synthetic=True)
            s["synthetic_only"] = True         # unreserved detection looks at the synthetic rows only
            return s
        return fake
    return sample_host


# ---------------------------------------------------------------- process identity
def proc_alive(pid, started, procs):
    """Live only when the pid exists, is not an exited zombie, and (when recorded) started at the recorded time:
    a pid reused by another process is dead to the broker."""
    if not pid:
        return False
    p = procs.get(int(pid))
    if p is None or (p["stat"].startswith("Z") and "l" not in p["stat"]):
        return False
    return not started or p["started"] == started


def descendants(root, procs):
    kids = {}
    for pid, p in procs.items():
        kids.setdefault(p["ppid"], []).append(pid)
    out, stack = [], [root]
    while stack:
        pid = stack.pop()
        if pid in procs and pid not in out:
            out.append(pid)
            stack.extend(kids.get(pid, []))
    return out


def reservation_pids(rec, procs):
    pids = set()
    for key, started in (("child_pid", "child_started"), ("pid", "pid_started")):
        if rec.get(key) and proc_alive(rec[key], rec.get(started), procs):
            pids.update(descendants(int(rec[key]), procs))
    return pids


def measure(rec, procs):
    """Resident memory (GB) and CPU (cores) of a reservation's process tree, from the process table."""
    pids = reservation_pids(rec, procs)
    if not pids:
        return None
    return {"mem_gb": round(sum(procs[p]["rss_gb"] for p in pids), 2),
            "cores": round(sum(procs[p]["pcpu"] for p in pids) / 100.0, 1), "procs": len(pids)}


def _exe(p):
    return Path(p["comm"]).name


def _config_of(pid, harness, run=_run):
    """The agent config home of a harness process, read from its environment (same user only), or None."""
    env = run(["ps", "-E", "-ww", "-o", "command=", "-p", str(pid)])
    key = "CLAUDE_CONFIG_DIR" if harness == "claude" else "CODEX_HOME"
    m = re.search(r"(?:^|\s)%s=(\S+)" % key, env or "")
    if m:
        return m.group(1).replace(str(Path.home()), "~")
    return "~/.claude" if harness == "claude" else "~/.codex"


def harness_of(pid, procs, run=_run):
    """The nearest Claude Code or Codex ancestor of a process: {harness, pid, pid_started, config_dir} or None."""
    seen = 0
    while pid and pid > 1 and seen < 40:
        p = procs.get(pid)
        if not p:
            return None
        if _exe(p) in HARNESSES:
            return {"harness": _exe(p), "pid": pid, "pid_started": p["started"],
                    "config_dir": _config_of(pid, _exe(p), run)}
        pid, seen = p["ppid"], seen + 1
    return None


def harness_session(procs=None):
    procs = procs if procs is not None else process_table()
    return harness_of(os.getppid(), procs)


def default_owner(session):
    if os.environ.get("RESOURCE_BROKER_OWNER"):
        return os.environ["RESOURCE_BROKER_OWNER"]
    if session:
        return "%s %s pid %s" % (session["harness"], session["config_dir"], session["pid"])
    return "user %s pid %s" % (os.environ.get("USER", "?"), os.getppid())


def _cwd(pid, run=_run):
    out = run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"])
    m = re.search(r"^n(.+)$", out or "", re.M)
    return m.group(1) if m else None


def _command(pid, run=_run):
    return (run(["ps", "-ww", "-o", "command=", "-p", str(pid)]) or "").strip()[:300] or None


def unreserved_heavy(procs, reservations, policy, run=_run, details=True, synthetic_only=False):
    """Heavy work running WITHOUT a reservation, grouped by job: the topmost ancestor below the agent harness (or
    launchd) of every large or busy ffmpeg / python / whisper / mlx / aerender ... process. Read only: it reports
    who runs it (pid, agent session and config home, cwd) and never touches it."""
    covered = set()
    for rec in reservations:
        covered |= reservation_pids(rec, procs)
    hits = [pid for pid, p in procs.items()
            if pid not in covered and HEAVY_EXE.match(_exe(p)) and (p.get("synthetic") or not synthetic_only)
            and (p["rss_gb"] >= policy["unreserved_min_gb"] or p["pcpu"] >= policy["unreserved_min_cpu_pct"])]
    jobs = {}
    for pid in hits:
        root, cur, seen = pid, pid, 0
        while seen < 40:
            parent = procs.get(procs[cur]["ppid"]) if cur in procs else None
            ppid = procs[cur]["ppid"] if cur in procs else 1
            if not parent or ppid <= 1 or _exe(parent) in HARNESSES or ppid in covered:
                break
            cur, seen = ppid, seen + 1
            root = cur
        jobs.setdefault(root, set()).add(pid)
    out = []
    for root, members in jobs.items():
        tree = [p for p in descendants(root, procs) if p not in covered]
        mem = sum(procs[p]["rss_gb"] for p in tree)
        cpu = sum(procs[p]["pcpu"] for p in tree) / 100.0
        row = {"root_pid": root, "root_started": procs[root]["started"], "mem_gb": round(mem, 2),
               "cores": round(cpu, 1), "heavy": sorted(
                   ({"pid": p, "exe": _exe(procs[p]), "mem_gb": round(procs[p]["rss_gb"], 2),
                     "cpu_pct": procs[p]["pcpu"]} for p in members), key=lambda r: -r["mem_gb"])}
        if details:
            row["command"] = _command(root, run)
            row["cwd"] = _cwd(root, run)
            row["session"] = harness_of(root, procs, run)
        out.append(row)
    return sorted(out, key=lambda r: -r["mem_gb"])


# ---------------------------------------------------------------- ledger
def _empty():
    return {"schema": SCHEMA, "reservations": [], "pending": [], "recoverable": [], "deferrals": {}}


def _rec_alive(rec, procs, now):
    if rec.get("pid") or rec.get("child_pid"):
        return (proc_alive(rec.get("pid"), rec.get("pid_started"), procs)
                or proc_alive(rec.get("child_pid"), rec.get("child_started"), procs))
    return now < rec.get("heartbeat_at", 0) + (rec.get("ttl_s") or 0)


class Ledger:
    def __init__(self, home):
        self.home = Path(home)
        self.path = self.home / "ledger.json"
        self.events = self.home / "events.jsonl"

    @contextlib.contextmanager
    def locked(self, procs, policy):
        self.home.mkdir(parents=True, exist_ok=True)
        with open(self.home / "ledger.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                data = json.loads(self.path.read_text()) if self.path.exists() else _empty()
            except (OSError, ValueError) as exc:
                raise BrokerError("the broker ledger %s is unreadable (%s): nothing was admitted. Inspect it; do not "
                                  "delete it while jobs run" % (self.path, exc))
            if data.get("schema") != SCHEMA:
                raise BrokerError("the broker ledger %s has schema %s, this broker speaks %s: nothing was admitted"
                                  % (self.path, data.get("schema"), SCHEMA))
            for k, v in _empty().items():
                data.setdefault(k, v)
            self._reclaim(data, procs, policy)
            try:
                yield data
            finally:      # refusals (deferred, duplicate) change the ledger too: their counts must persist
                tmp = self.path.with_name("ledger.%s.tmp" % uuid.uuid4().hex)
                tmp.write_text(json.dumps(data, indent=1) + "\n")
                os.replace(tmp, self.path)

    def _reclaim(self, data, procs, policy):
        now = time.time()
        keep = []
        for rec in data["reservations"]:
            if _rec_alive(rec, procs, now):
                keep.append(rec)
                continue
            self.log("reclaimed", rec, why="every recorded process is gone (crash, kill or reused pid)"
                     if rec.get("pid") or rec.get("child_pid") else "its ttl lapsed without a heartbeat")
            data["recoverable"] = [r for r in data["recoverable"] if r["job_key"] != rec["job_key"]]
            data["recoverable"].append({"job_key": rec["job_key"], "owner": rec.get("owner"), "class": rec["class"],
                                        "checkpoint": rec.get("checkpoint"), "ended": "reclaimed",
                                        "detected_at": now, "last_heartbeat": rec.get("heartbeat_at"),
                                        "command": rec.get("command")})
        data["reservations"] = keep
        data["pending"] = [p for p in data["pending"]
                           if now < p["until"] + 60 and proc_alive(p["pid"], p.get("pid_started"), procs)]
        data["recoverable"] = [r for r in data["recoverable"]
                               if now - r["detected_at"] < policy["recoverable_keep_s"]]
        window = policy["deferral_window_s"]
        data["deferrals"] = {k: [t for t in v if now - t < window] for k, v in data["deferrals"].items()}
        data["deferrals"] = {k: v for k, v in data["deferrals"].items() if v}

    def log(self, event, rec=None, **extra):
        row = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": event}
        if rec:
            row.update({k: rec.get(k) for k in ("id", "job_key", "class", "owner", "cores", "mem_gb", "pid")})
        row.update(extra)
        try:
            self.home.mkdir(parents=True, exist_ok=True)
            if self.events.exists() and self.events.stat().st_size > 2 * 1024 * 1024:
                os.replace(self.events, self.events.with_suffix(".jsonl.1"))
            with open(self.events, "a") as fh:
                fh.write(json.dumps(row, default=str) + "\n")
        except OSError:
            pass


# ---------------------------------------------------------------- admission
def capacity(sample, policy):
    phys = sample.get("physical_gb") or 8.0
    ncpu = sample.get("ncpu") or 2
    adobe = sample.get("adobe_gb") or {}
    running = bool(adobe)
    protected = 0.0
    if running:
        protected = min(policy["adobe_protect_max_gb"], max(policy["adobe_protect_gb"], sum(adobe.values())))
    return {"adobe_running": running, "adobe_gb": adobe, "protected_gb": round(protected, 2),
            "mem_gb": round(max(0.0, phys - policy["os_headroom_gb"] - protected), 2),
            "mem_gb_without_adobe": round(max(0.0, phys - policy["os_headroom_gb"]), 2),
            "cores": max(0, ncpu - policy["system_cores"] - (policy["adobe_protect_cores"] if running else 0)),
            "cores_without_adobe": max(0, ncpu - policy["system_cores"])}


def _used(rec):
    obs = rec.get("observed") or {}
    return max(rec["mem_gb"], obs.get("mem_gb") or 0.0), max(rec["cores"], obs.get("cores") or 0.0)


def describe(rec, now=None):
    now = now or time.time()
    obs = rec.get("observed") or {}
    seen = (", measured %.1f GB / %.1f cores" % (obs["mem_gb"], obs["cores"])) if obs.get("mem_gb") is not None else ""
    return ("%s [%s] owner %s, pid %s, %s cores / %.1f GB%s, running %d min" %
            (rec["job_key"], rec["class"], rec.get("owner"), rec.get("child_pid") or rec.get("pid") or "ttl",
             rec["cores"], rec["mem_gb"], seen, (now - rec["started_at"]) // 60))


def describe_unreserved(u):
    s = u.get("session") or {}
    who = ("%s %s pid %s" % (s["harness"], s["config_dir"], s["pid"])) if s else "no agent session"
    return "UNRESERVED pid %s (%s), %.1f GB / %.1f cores, %s, cwd %s" % (
        u["root_pid"], (u.get("command") or "?")[:120], u["mem_gb"], u["cores"], who, u.get("cwd") or "?")


def decide(data, req, sample, policy, unreserved=()):
    """('admit', workers, notes) | ('wait', reasons) | ('duplicate', holder) | ('too_large', reason). Pure."""
    cap = capacity(sample, policy)
    for rec in data["reservations"]:
        if rec["job_key"] == req["job_key"]:
            return ("duplicate", rec)
    for p in data["pending"]:
        if p["job_key"] == req["job_key"] and p["id"] != req.get("ticket"):
            return ("duplicate", p)
    # A coordinated drawing rehearsal must yield even to an interactive job on a different application.
    if req["job_key"] == "adobe-illustrator" and (
            any(r["class"] == "interactive" for r in data["reservations"])
            or any(r["class"] == "interactive" and r["id"] != req.get("ticket") for r in data["pending"])):
        return ("wait", ["another interactive Adobe operation has priority"])
    klass = req["class"]
    w = req.get("workers")
    lo = (w["min"] if w else 0)
    need_mem = req["mem_gb"] + (lo * w["per_mem_gb"] if w else 0)
    need_cores = req["cores"] + (lo * w["per_cores"] if w else 0)
    if need_mem > cap["mem_gb_without_adobe"] or need_cores > cap["cores_without_adobe"]:
        return ("too_large", "needs %.1f GB / %s cores at its minimum; this host's whole budget is %.1f GB / %s cores "
                "(physical memory minus %.1f GB OS headroom, cores minus %s system cores). Lower the declared size "
                "or the worker count, or ask the director to change the resource policy"
                % (need_mem, need_cores, cap["mem_gb_without_adobe"], cap["cores_without_adobe"],
                   policy["os_headroom_gb"], policy["system_cores"]))
    reasons = []
    pressure, free, swap = sample.get("pressure"), sample.get("free_pct"), sample.get("swapout_mb_s")
    if klass == "heavy":
        floor = policy["heavy_min_free_pct_while_adobe"] if cap["adobe_running"] else policy["heavy_min_free_pct"]
        if pressure is not None and pressure > policy["heavy_max_pressure"]:
            reasons.append("memory pressure is %s (heavy work needs normal)"
                           % {2: "warning", 4: "critical"}.get(pressure, pressure))
        if swap is not None and swap >= policy["heavy_max_swapout_mb_s"]:
            reasons.append("the host is swapping out %.0f MB/s" % swap)
        if free is not None and free < floor:
            reasons.append("only %s%% memory free (heavy work needs %s%%%s)" % (free, floor,
                           " while Adobe runs" if cap["adobe_running"] else ""))
    else:
        if pressure is not None and pressure > policy["interactive_max_pressure"]:
            reasons.append("memory pressure is critical")
        if swap is not None and swap >= policy["interactive_max_swapout_mb_s"]:
            reasons.append("the host is swapping out %.0f MB/s" % swap)
    live = data["reservations"]
    if klass == "heavy":
        interactive = [r for r in live if r["class"] == "interactive"]
        waiting_i = [p for p in data["pending"] if p["class"] == "interactive"]
        strict = cap["adobe_running"] or interactive or waiting_i
        limit = policy["max_heavy_jobs_while_adobe"] if strict else policy["max_heavy_jobs"]
        heavy = len([r for r in live if r["class"] == "heavy"]) + len(unreserved)
        if heavy >= limit:
            reasons.append("%d heavy job(s) already run%s (limit %d%s)" % (
                heavy, ", %d of them unreserved" % len(unreserved) if unreserved else "", limit,
                " while Adobe work is active" if strict else ""))
        if waiting_i:
            reasons.append("interactive Adobe work is waiting and goes first: %s" % waiting_i[0]["job_key"])
        older = [p for p in data["pending"] if p["class"] == "heavy" and p["since"] < req.get("since", time.time())
                 and p["id"] != req.get("ticket")]
        if older:
            reasons.append("an earlier heavy request is queued first: %s" % older[0]["job_key"])
    elif klass == "interactive":
        n = len([r for r in live if r["class"] == "interactive"])
        if n >= policy["max_interactive_jobs"]:
            reasons.append("%d interactive job(s) already run (limit %d)" % (n, policy["max_interactive_jobs"]))
    used_mem = sum(_used(r)[0] for r in live) + sum(u["mem_gb"] for u in unreserved)
    used_cores = sum(_used(r)[1] for r in live) + sum(u["cores"] for u in unreserved)
    free_mem, free_cores = cap["mem_gb"] - used_mem, cap["cores"] - used_cores
    prot = " (%.1f GB protected for Adobe)" % cap["protected_gb"] if cap["adobe_running"] else ""
    unres = (" (%.1f GB used by unreserved heavy processes)" % sum(u["mem_gb"] for u in unreserved)
             if unreserved else "")
    granted, notes = None, []
    if w:
        n = w["max"]
        while n >= w["min"]:
            if (req["mem_gb"] + n * w["per_mem_gb"] <= free_mem + 1e-9
                    and req["cores"] + n * w["per_cores"] <= free_cores + 1e-9):
                break
            n -= 1
        if n >= max(1, w["min"]):
            granted = n
            if n < w["max"]:
                notes.append("workers reduced %d -> %d to fit %.1f GB / %.1f cores free (same output, slower)"
                             % (w["max"], n, free_mem, free_cores))
        else:
            reasons.append("needs %.1f GB / %s cores for %d worker(s); %.1f GB / %.1f cores free of %.1f GB / %s%s%s"
                           % (req["mem_gb"] + w["min"] * w["per_mem_gb"], req["cores"] + w["min"] * w["per_cores"],
                              w["min"], free_mem, free_cores, cap["mem_gb"], cap["cores"], prot, unres))
    elif req["mem_gb"] > free_mem + 1e-9 or req["cores"] > free_cores + 1e-9:
        reasons.append("needs %.1f GB / %s cores; %.1f GB / %.1f cores free of %.1f GB / %s%s%s"
                       % (req["mem_gb"], req["cores"], free_mem, free_cores, cap["mem_gb"], cap["cores"], prot, unres))
    if reasons:
        return ("wait", reasons)
    return ("admit", granted, notes)


# ---------------------------------------------------------------- the broker
class Grant:
    def __init__(self, rid, workers, recovered, nested=False, notes=()):
        self.id, self.workers, self.recovered, self.nested, self.notes = rid, workers, recovered, nested, list(notes)

    def as_dict(self):
        return {"id": self.id, "workers": self.workers, "recovered_checkpoint": self.recovered,
                "nested": self.nested, "notes": self.notes}


class Broker:
    def __init__(self, home=None, sampler=None, sleep=time.sleep, log=None, clock=time.time):
        self.home = resolve_home(home)
        self.ledger = Ledger(self.home)
        self.sampler = sampler or default_sampler(self.home)
        self.sleep, self.clock = sleep, clock
        self.say = log or (lambda m: print("resource-broker: " + m, file=sys.stderr, flush=True))
        self._policy = None

    def policy(self, sample=None):
        if self._policy is None:
            sample = sample or {}
            self._policy = load_policy(sample.get("physical_gb") or 8.0, sample.get("ncpu") or 2,
                                       resolve_policy_path(self.home))
        return self._policy

    def _unreserved(self, data, sample, pol, exclude=()):
        rows = unreserved_heavy(sample["procs"], data["reservations"], pol, details=False,
                                synthetic_only=sample.get("synthetic_only", False))
        return [u for u in rows if u["root_pid"] not in exclude]

    # -- admission
    def reserve(self, job_key, klass="heavy", cores=1.0, mem_gb=1.0, owner=None, wait_max=None, checkpoint=None,
                expected_s=None, workers=None, pid=None, ttl=None, command=None):
        """Admit or raise Deferred / Duplicate / TooLarge. `workers`: {"max", "min", "per_mem_gb", "per_cores"}."""
        if klass not in CLASSES:
            raise BrokerError("class must be one of %s" % ", ".join(CLASSES))
        if not job_key or len(job_key) > 300:
            raise BrokerError("a --job-key (at most 300 characters) is required: it is how duplicates are refused")
        if cores < 0 or mem_gb < 0:
            raise BrokerError("cores and memory must not be negative")
        if workers:
            workers = {"max": int(workers["max"]), "min": int(workers.get("min") or 1),
                       "per_mem_gb": float(workers["per_mem_gb"]), "per_cores": float(workers.get("per_cores") or 1)}
            if not 1 <= workers["min"] <= workers["max"]:
                raise BrokerError("workers: need 1 <= min <= max")
        sample = self.sampler()
        pol = self.policy(sample)
        wait_max = pol["wait_max_default_s"] if wait_max is None else wait_max
        wait_max = max(0.0, min(float(wait_max), pol["wait_max_cap_s"]))
        if pid is None and ttl is None:
            pid = os.getpid()
        if ttl is not None:
            ttl = max(1.0, min(float(ttl), pol["ttl_max_s"]))
        procs = sample["procs"]
        session = harness_session(procs)
        owner = owner or default_owner(session)
        me = procs.get(os.getpid())
        holder = procs.get(int(pid)) if pid else None
        if pid and holder is None:
            raise BrokerError("pid %s does not exist: nothing to bind the reservation to" % pid)
        # my own ancestors are not "unreserved" competition (a scratch.py wrapper calling the broker, for example)
        mine, cur = set(), os.getpid()
        while cur and cur in procs and cur not in mine:
            mine.add(cur)
            cur = procs[cur]["ppid"]
        ticket = uuid.uuid4().hex
        since = self.clock()
        deadline = since + wait_max
        req = {"job_key": job_key, "class": klass, "cores": float(cores), "mem_gb": float(mem_gb),
               "workers": workers, "ticket": ticket, "since": since}
        delay = pol["backoff_initial_s"]
        while True:
            with self.ledger.locked(procs, pol) as data:
                if len(data["deferrals"].get(job_key, [])) >= pol["max_deferrals"]:
                    data["pending"] = [p for p in data["pending"] if p["id"] != ticket]
                    raise Deferred("%s was deferred %d times in the last %d min: retry budget exhausted. Stop retrying; "
                                   "wait for a quiet point or escalate to the director (`resource-broker status`)"
                                   % (job_key, len(data["deferrals"][job_key]), pol["deferral_window_s"] // 60))
                unreserved = self._unreserved(data, sample, pol, exclude=mine)
                verdict = decide(data, req, sample, pol, unreserved)
                if verdict[0] == "duplicate":
                    data["pending"] = [p for p in data["pending"] if p["id"] != ticket]
                    h = verdict[1]
                    who = describe(h, self.clock()) if "started_at" in h else "%s (waiting, owner %s, pid %s)" % (
                        h["job_key"], h.get("owner"), h.get("pid"))
                    self.ledger.log("duplicate-refused", req, holder=h.get("owner"))
                    raise Duplicate("refused: job key %s is already held: %s. The same job never runs twice; wait "
                                    "for it or use its result" % (job_key, who))
                if verdict[0] == "too_large":
                    data["pending"] = [p for p in data["pending"] if p["id"] != ticket]
                    self.ledger.log("too-large", req, why=verdict[1])
                    raise TooLarge("refused: %s %s" % (job_key, verdict[1]))
                now = self.clock()
                if verdict[0] == "admit":
                    data["pending"] = [p for p in data["pending"] if p["id"] != ticket]
                    granted, notes = verdict[1], verdict[2]
                    rec = {"id": ticket, "job_key": job_key, "class": klass,
                           "cores": float(cores) + (granted * workers["per_cores"] if workers else 0),
                           "mem_gb": round(float(mem_gb) + (granted * workers["per_mem_gb"] if workers else 0), 2),
                           "owner": owner, "session": session, "host": os.uname().nodename,
                           "pid": int(pid) if pid else None, "pid_started": holder["started"] if holder else None,
                           "child_pid": None, "child_started": None, "ttl_s": ttl,
                           "cwd": os.getcwd(), "command": (command or "")[:400],
                           "started_at": now, "heartbeat_at": now,
                           "expected_end": now + expected_s if expected_s else None,
                           "checkpoint": str(checkpoint) if checkpoint else None, "waited_s": round(now - since, 1),
                           "workers": dict(workers, granted=granted) if workers else None, "observed": None}
                    recovered = next((r for r in data["recoverable"] if r["job_key"] == job_key), None)
                    data["reservations"].append(rec)
                    data["deferrals"].pop(job_key, None)
                    self.ledger.log("admitted", rec, waited_s=rec["waited_s"], workers=granted, notes=notes)
                    for n in notes:
                        self.say("%s: %s" % (job_key, n))
                    return Grant(ticket, granted, recovered and recovered.get("checkpoint"), notes=notes)
                reasons = verdict[1]
                if now >= deadline:
                    data["pending"] = [p for p in data["pending"] if p["id"] != ticket]
                    data["deferrals"].setdefault(job_key, []).append(now)
                    holders = [describe(r, now) for r in data["reservations"]]
                    holders += [describe_unreserved(dict(u, session=harness_of(u["root_pid"], procs),
                                                         command=_command(u["root_pid"]), cwd=_cwd(u["root_pid"])))
                                for u in unreserved]
                    self.ledger.log("deferred", req, why=reasons, waited_s=round(now - since, 1))
                    raise Deferred("deferred: %s could not start within %d s: %s.%s Nothing was started; run it again "
                                   "later (attempt %d of %d in this window)" % (
                                       job_key, wait_max, "; ".join(reasons),
                                       (" Holders: " + " | ".join(holders) + ".") if holders else "",
                                       len(data["deferrals"][job_key]), pol["max_deferrals"]))
                if not any(p["id"] == ticket for p in data["pending"]):
                    data["pending"].append({"id": ticket, "job_key": job_key, "class": klass, "owner": owner,
                                            "pid": os.getpid(), "pid_started": me["started"] if me else None,
                                            "since": since, "until": deadline})
                    self.say("%s waits (at most %d s): %s" % (job_key, wait_max, "; ".join(reasons)))
                    self.ledger.log("waiting", req, why=reasons)
            nap = min(delay * random.uniform(0.8, 1.2), max(0.0, deadline - self.clock()))   # never past the deadline
            self.sleep(nap)
            delay = min(delay * 2, pol["backoff_max_s"])
            sample = self.sampler()
            procs = sample["procs"]

    def _locked_now(self):
        procs = process_table()
        return procs, self.ledger.locked(procs, self.policy())

    def update(self, rid, **fields):
        procs, ctx = self._locked_now()
        with ctx as data:
            for rec in data["reservations"]:
                if rec["id"] == rid:
                    rec.update(fields)
                    return rec
        return None

    def heartbeat(self, rid, warn=None):
        procs, ctx = self._locked_now()
        pol = self.policy()
        with ctx as data:
            for rec in data["reservations"]:
                if rec["id"] == rid:
                    rec["heartbeat_at"] = self.clock()
                    obs = measure(rec, procs)
                    if obs:
                        obs["at"] = self.clock()
                        rec["observed"] = obs
                        if (obs["mem_gb"] > rec["mem_gb"] * pol["under_declared_ratio"]
                                and obs["mem_gb"] > rec["mem_gb"] + 0.5 and not rec.get("under_declared")):
                            rec["under_declared"] = True
                            self.ledger.log("under-declared", rec, observed=obs)
                            (warn or self.say)(
                                "%s uses %.1f GB but reserved %.1f GB: the measured size now counts for admission; "
                                "declare --mem-gb (or --per-worker-mem-gb) correctly next time"
                                % (rec["job_key"], obs["mem_gb"], rec["mem_gb"]))
                    return rec
        return None

    def release(self, rid, exit_code=None):
        _procs, ctx = self._locked_now()
        with ctx as data:
            rec = next((r for r in data["reservations"] if r["id"] == rid), None)
            if rec is None:
                return None
            data["reservations"] = [r for r in data["reservations"] if r["id"] != rid]
            data["recoverable"] = [r for r in data["recoverable"] if r["job_key"] != rec["job_key"]]
            if exit_code not in (None, 0) and rec.get("checkpoint"):
                data["recoverable"].append({"job_key": rec["job_key"], "owner": rec.get("owner"),
                                            "class": rec["class"], "checkpoint": rec["checkpoint"],
                                            "ended": "exit %s" % exit_code, "detected_at": self.clock(),
                                            "last_heartbeat": rec.get("heartbeat_at"), "command": rec.get("command")})
            self.ledger.log("released", rec, exit=exit_code, seconds=round(self.clock() - rec["started_at"], 1),
                            observed=rec.get("observed"))
            return rec

    # -- reporting
    def status(self, sample=None, details=True):
        sample = sample or self.sampler()
        pol = self.policy(sample)
        with self.ledger.locked(sample["procs"], pol) as data:
            snap = json.loads(json.dumps(data))
        unreserved = unreserved_heavy(sample["procs"], snap["reservations"], pol, details=details,
                                      synthetic_only=sample.get("synthetic_only", False))
        cap = capacity(sample, pol)
        used_mem = sum(_used(r)[0] for r in snap["reservations"]) + sum(u["mem_gb"] for u in unreserved)
        used_cores = sum(_used(r)[1] for r in snap["reservations"]) + sum(u["cores"] for u in unreserved)
        now = self.clock()
        for r in snap["reservations"]:
            r["overdue"] = bool(r.get("expected_end") and now > r["expected_end"])
            r["heartbeat_age_s"] = round(now - r["heartbeat_at"])
        return {"home": str(self.home), "version": VERSION,
                "host": {k: sample.get(k) for k in ("physical_gb", "ncpu", "pressure", "free_pct", "swapout_mb_s",
                                                    "adobe_gb")},
                "budget": dict(cap, used_mem_gb=round(used_mem, 2), used_cores=round(used_cores, 1),
                               free_mem_gb=round(cap["mem_gb"] - used_mem, 2),
                               free_cores=round(cap["cores"] - used_cores, 1)),
                "policy": pol, "unreserved": unreserved,
                **{k: snap[k] for k in ("reservations", "pending", "recoverable", "deferrals")}}

    def allowed_workers(self, per_worker_mem_gb, per_worker_cores=1.0, max_workers=8, min_workers=1, klass="heavy",
                        base_mem_gb=0.0, base_cores=0.0):
        """(n, reasons): how many workers of this size fit now, without reserving anything. Inside a reservation
        (a `run` wrapper or reservation()), the granted count ($RESOURCE_BROKER_WORKERS) caps it instead."""
        env = os.environ.get(ENV_WORKERS)
        if env and env.isdigit() and os.environ.get(ENV_RESERVATION):
            return min(max_workers, int(env)), ["granted by reservation %s" % os.environ[ENV_RESERVATION]]
        sample = self.sampler()
        pol = self.policy(sample)
        with self.ledger.locked(sample["procs"], pol) as data:
            req = {"job_key": "\0probe", "class": klass, "cores": base_cores, "mem_gb": base_mem_gb,
                   "workers": {"max": max_workers, "min": 1, "per_mem_gb": per_worker_mem_gb,
                               "per_cores": per_worker_cores}, "since": self.clock()}
            verdict = decide(data, req, sample, pol, self._unreserved(data, sample, pol))
        if verdict[0] == "admit" and verdict[1] >= min_workers:
            return verdict[1], verdict[2]
        return 0, (verdict[1] if verdict[0] == "wait" else [str(verdict[1])])


# ---------------------------------------------------------------- Python API
@contextlib.contextmanager
def reservation(job_key, klass="heavy", cores=1.0, mem_gb=1.0, owner=None, wait_max=None, checkpoint=None,
                expected_s=None, workers=None, home=None, broker=None, heartbeat=True, command=None):
    """with reservation("film-render", "heavy", cores=1, mem_gb=1, workers={"max": 8, "per_mem_gb": 0.9}) as g:
           run(workers=g.workers)
    Released on exit, also on exceptions. Inside a reservation already held by this process tree (a `run` wrapper
    or an outer reservation), it reuses that one instead of reserving twice."""
    parent = os.environ.get(ENV_RESERVATION)
    if parent:
        w = os.environ.get(ENV_WORKERS)
        granted = int(w) if w and w.isdigit() else None
        if workers:
            granted = min(granted, int(workers["max"])) if granted is not None else int(workers["max"])
        yield Grant(parent, granted, os.environ.get(ENV_CHECKPOINT), nested=True)
        return
    b = broker or Broker(home)
    g = b.reserve(job_key, klass, cores, mem_gb, owner, wait_max, checkpoint, expected_s, workers, command=command)
    saved = {k: os.environ.get(k) for k in (ENV_RESERVATION, ENV_WORKERS, ENV_JOB_KEY)}
    os.environ[ENV_RESERVATION], os.environ[ENV_JOB_KEY] = g.id, job_key
    if g.workers is not None:
        os.environ[ENV_WORKERS] = str(g.workers)
    stop = threading.Event()
    beat = None
    if heartbeat:
        def loop():
            while not stop.wait(b.policy()["heartbeat_s"]):
                try:
                    b.heartbeat(g.id)
                except Exception:          # a missed heartbeat never stops the job; liveness is by pid
                    pass
        beat = threading.Thread(target=loop, daemon=True)
        beat.start()
    code = 1
    try:
        yield g
        code = 0
    finally:
        stop.set()
        if beat:
            beat.join(timeout=5)
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        try:
            b.release(g.id, code if code else getattr(g, "exit_code", 0))   # a caller may set g.exit_code
        except Exception as exc:   # never turn a finished job into a failure; the pid-bound record is reclaimed later
            print("resource-broker: release of %s failed (%s); it is reclaimed when this process exits"
                  % (g.id, exc), file=sys.stderr, flush=True)


def allowed_workers(per_worker_mem_gb, per_worker_cores=1.0, max_workers=8, min_workers=1, klass="heavy", home=None,
                    log=None):
    """The number of workers to start now, never below min_workers. A reduction is logged, never silent."""
    b = Broker(home)
    n, why = b.allowed_workers(per_worker_mem_gb, per_worker_cores, max_workers, min_workers, klass)
    say = log or (lambda m: print("resource-broker: " + m, file=sys.stderr, flush=True))
    if n < max_workers:
        say("workers %d -> %d (%s)" % (max_workers, max(n, min_workers), "; ".join(why) or "budget"))
    return max(n, min_workers)


# ---------------------------------------------------------------- run (CLI wrapper)
class _Signalled(BaseException):
    pass


def _stop_own_group(proc, grace=20.0):
    """Stop the command this wrapper started, and its process group: SIGTERM, then SIGKILL after the grace."""
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 5.0)):
        try:
            os.killpg(proc.pid, sig)
        except OSError:
            return
        try:
            proc.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def cmd_run(a, broker):
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        print("resource-broker run: give a command after --", file=sys.stderr)
        return EXIT_USAGE
    workers = _workers_arg(a)
    g = broker.reserve(a.job_key, a.klass, a.cores, a.mem_gb, a.owner, a.wait_max, a.checkpoint, a.expected_s,
                       workers, command=" ".join(shlex.quote(c) for c in cmd))
    if g.workers is not None:
        cmd = [part.replace("{workers}", str(g.workers)) for part in cmd]
    env = dict(os.environ, **{ENV_RESERVATION: g.id, ENV_JOB_KEY: a.job_key})
    if g.workers is not None:
        env[ENV_WORKERS] = str(g.workers)
    if g.recovered:
        env[ENV_CHECKPOINT] = g.recovered
        broker.say("%s: the previous run ended abnormally; its checkpoint is %s (exported as %s)"
                   % (a.job_key, g.recovered, ENV_CHECKPOINT))
    elif a.checkpoint:
        env[ENV_CHECKPOINT] = a.checkpoint

    def on_signal(signum, _frame):
        raise _Signalled(signum)

    old = {s: signal.signal(s, on_signal) for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
    proc, code = None, 1
    stop = threading.Event()
    try:
        proc = subprocess.Popen(cmd, env=env, start_new_session=True)
        child = process_table().get(proc.pid)
        broker.update(g.id, child_pid=proc.pid, child_started=child["started"] if child else None, pgid=proc.pid)

        def loop():
            while not stop.wait(broker.policy()["heartbeat_s"]):
                try:
                    broker.heartbeat(g.id)
                except Exception:
                    pass
        threading.Thread(target=loop, daemon=True).start()
        rc = proc.wait()
        code = 128 - rc if rc < 0 else rc
        return code
    except _Signalled as s:
        code = 128 + int(s.args[0])
        broker.say("%s: stopped by signal %s; stopping the command it started" % (a.job_key, s.args[0]))
        if proc is not None and proc.poll() is None:
            _stop_own_group(proc)
        return code
    finally:
        stop.set()
        for s, h in old.items():
            signal.signal(s, h)
        broker.release(g.id, code)


def _workers_arg(a):
    if getattr(a, "workers_max", None) is None:
        return None
    if a.per_worker_mem_gb is None:
        raise BrokerError("--workers-max needs --per-worker-mem-gb")
    return {"max": a.workers_max, "min": a.min_workers, "per_mem_gb": a.per_worker_mem_gb,
            "per_cores": a.per_worker_cores}


# ---------------------------------------------------------------- status text
def render_status(st):
    h, b = st["host"], st["budget"]
    lines = ["resource broker %s  home %s" % (st["version"], st["home"]),
             "host: %s GB, %s cores, pressure %s, %s%% free, swap-out %s MB/s" % (
                 round(h["physical_gb"] or 0, 1), h["ncpu"], {1: "normal", 2: "warning", 4: "critical"}.get(
                     h["pressure"], h["pressure"]), h["free_pct"], h["swapout_mb_s"])]
    if b["adobe_running"]:
        lines.append("adobe: %s; %.1f GB protected, %s cores kept for it" % (
            ", ".join("%s %.1f GB" % kv for kv in sorted(b["adobe_gb"].items())), b["protected_gb"],
            st["policy"]["adobe_protect_cores"]))
    lines.append("budget: %.1f GB / %s cores; in use %.1f GB / %.1f cores; free %.1f GB / %.1f cores" % (
        b["mem_gb"], b["cores"], b["used_mem_gb"], b["used_cores"], b["free_mem_gb"], b["free_cores"]))
    lines.append("reservations (%d):" % len(st["reservations"]))
    now = time.time()
    for r in st["reservations"]:
        extra = []
        if r.get("workers"):
            extra.append("workers %s/%s" % (r["workers"]["granted"], r["workers"]["max"]))
        if r.get("checkpoint"):
            extra.append("checkpoint %s" % r["checkpoint"])
        if r.get("overdue"):
            extra.append("OVERDUE")
        if r.get("under_declared"):
            extra.append("UNDER-DECLARED")
        lines.append("  " + describe(r, now) + ("  [" + "; ".join(extra) + "]" if extra else ""))
    if st["unreserved"]:
        lines.append("unreserved heavy work (%d): counted against the budget; route it through `run`" %
                     len(st["unreserved"]))
        for u in st["unreserved"]:
            lines.append("  " + describe_unreserved(u))
    if st["pending"]:
        lines.append("waiting (%d):" % len(st["pending"]))
        for p in sorted(st["pending"], key=lambda p: (PRIORITY[p["class"]], p["since"])):
            lines.append("  %s [%s] owner %s, pid %s, waiting %d s, gives up in %d s" % (
                p["job_key"], p["class"], p["owner"], p["pid"], now - p["since"], max(0, p["until"] - now)))
    if st["recoverable"]:
        lines.append("recoverable (%d): resume these from their checkpoints" % len(st["recoverable"]))
        for r in st["recoverable"]:
            lines.append("  %s [%s] owner %s ended %s at %s; checkpoint %s" % (
                r["job_key"], r["class"], r["owner"], r["ended"],
                time.strftime("%Y-%m-%d %H:%M", time.localtime(r["detected_at"])), r.get("checkpoint") or "none"))
    for k, v in st["deferrals"].items():
        lines.append("deferred recently: %s x%d" % (k, len(v)))
    return "\n".join(lines)


# ---------------------------------------------------------------- install
def install(dest, home, policy=None):
    """Write a standalone copy of this file with its home (and policy) baked in. A different previous copy is kept
    beside it as <dest>.prev."""
    src = Path(__file__).read_text()
    marker_home, marker_policy = "\nDEFAULT_HOME = None ", "\nDEFAULT_POLICY = None\n"
    if marker_home not in src or marker_policy not in src:
        raise BrokerError("this copy is already installed (its home is baked in); install from the skill's copy")
    src = src.replace(marker_home, "\nDEFAULT_HOME = %r " % str(Path(home).expanduser()), 1)
    src = src.replace(marker_policy, "\nDEFAULT_POLICY = %r\n" % (str(Path(policy).expanduser()) if policy else None), 1)
    src = src.replace("#!/usr/bin/env python3\n", "#!/usr/bin/python3 -I\n", 1)
    dest = Path(dest).expanduser()
    if dest.exists() and dest.read_text() != src:
        os.replace(dest, str(dest) + ".prev")
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_text(src)
    tmp.chmod(0o755)
    os.replace(tmp, dest)
    Path(home).expanduser().mkdir(parents=True, exist_ok=True)
    return str(dest)


# ---------------------------------------------------------------- CLI
def _add_request(p):
    p.add_argument("--class", dest="klass", choices=CLASSES, default="heavy")
    p.add_argument("--cores", type=float, default=1.0, help="cores the job uses besides its workers")
    p.add_argument("--mem-gb", type=float, default=1.0, help="memory the job uses besides its workers")
    p.add_argument("--job-key", required=True, help="stable name of the job; a second request with it is refused")
    p.add_argument("--owner", help="who asks (default: the agent session found among this process's ancestors)")
    p.add_argument("--wait-max", type=float, help="seconds to wait for resources (default 900, cap 4 h)")
    p.add_argument("--checkpoint", help="the job's checkpoint path, reported for resume if it dies")
    p.add_argument("--expected-s", type=float, help="expected duration; status flags the job overdue after it")
    p.add_argument("--workers-max", type=int)
    p.add_argument("--min-workers", type=int, default=1)
    p.add_argument("--per-worker-mem-gb", type=float)
    p.add_argument("--per-worker-cores", type=float, default=1.0)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="resource-broker", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--home", help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("run", help="reserve, run a command, heartbeat, release (also on signals)")
    _add_request(r)
    r.add_argument("command", nargs=argparse.REMAINDER)
    r = sub.add_parser("reserve", help="reserve for a process (--pid) or a lease (--ttl); prints the id")
    _add_request(r)
    g = r.add_mutually_exclusive_group(required=True)
    g.add_argument("--pid", type=int, help="the reservation lives while this process lives")
    g.add_argument("--ttl", type=float, help="seconds the reservation lives without a heartbeat")
    r = sub.add_parser("heartbeat")
    r.add_argument("--id", required=True)
    r = sub.add_parser("release")
    r.add_argument("--id", required=True)
    r.add_argument("--exit", type=int, help="the job's exit status (non-zero keeps its checkpoint recoverable)")
    r = sub.add_parser("workers", help="how many workers of a given size may start now (prints the number)")
    r.add_argument("--per-worker-mem-gb", type=float, required=True)
    r.add_argument("--per-worker-cores", type=float, default=1.0)
    r.add_argument("--max", type=int, default=8)
    r.add_argument("--min", type=int, default=1)
    r.add_argument("--class", dest="klass", choices=CLASSES, default="heavy")
    r = sub.add_parser("status")
    r.add_argument("--json", action="store_true")
    sub.add_parser("policy", help="print the effective policy")
    r = sub.add_parser("install", help="write a standalone copy with its home baked in")
    r.add_argument("--dest", required=True)
    r.add_argument("--home", dest="install_home", required=True)
    r.add_argument("--policy")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_usage(sys.stderr)
        return EXIT_USAGE
    try:
        if a.cmd == "install":
            print(install(a.dest, a.install_home, a.policy))
            return 0
        broker = Broker(a.home)
        if a.cmd == "run":
            return cmd_run(a, broker)
        if a.cmd == "reserve":
            g = broker.reserve(a.job_key, a.klass, a.cores, a.mem_gb, a.owner, a.wait_max, a.checkpoint, a.expected_s,
                               _workers_arg(a), pid=a.pid, ttl=a.ttl)
            print(json.dumps(g.as_dict()))
            return 0
        if a.cmd == "heartbeat":
            if broker.heartbeat(a.id) is None:
                print("resource-broker: no live reservation %s (released or reclaimed)" % a.id, file=sys.stderr)
                return 1
            return 0
        if a.cmd == "release":
            if broker.release(a.id, a.exit) is None:
                print("resource-broker: no live reservation %s (already released or reclaimed)" % a.id,
                      file=sys.stderr)
            return 0
        if a.cmd == "workers":
            n, why = broker.allowed_workers(a.per_worker_mem_gb, a.per_worker_cores, a.max, a.min, a.klass)
            if why:
                print("resource-broker: " + "; ".join(why), file=sys.stderr)
            print(n)
            return 0 if n >= a.min else EXIT_DEFERRED
        if a.cmd == "status":
            st = broker.status()
            print(json.dumps(st, indent=1, default=str) if a.json else render_status(st))
            return 0
        if a.cmd == "policy":
            print(json.dumps(broker.policy(broker.sampler()), indent=1))
            return 0
    except BrokerError as e:
        print("resource-broker: %s" % e, file=sys.stderr)
        return e.code
    return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
