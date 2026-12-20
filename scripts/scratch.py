#!/usr/bin/env python3
"""SPLICE87 job scratch: budgeted, self-deleting temp folders for intermediates. Standard library only.

Any job that writes intermediates (a mix simulation, test renders, frame dumps, filter scripts) writes them into
a job folder that has a size budget and is removed when the job ends, also when it fails:

    from scratch import job_dir
    with job_dir("sim", budget_gib=2) as d:     # storage gate first; refuses at a refused tier
        work(d / "variant-01.flac")
        d.check()                               # between steps: raises BudgetExceeded past the budget
    # d.path is gone here (keep=True keeps it); d.peak_bytes is the largest size it reached

  scratch.py run --name sim [--budget-gib 2] [--keep] -- COMMAND ...   the same for a shell command: the folder is
                 in $SPLICE87_JOB_DIR, its size is polled every second, the command is stopped past the budget
                 (exit 3), and the folder is removed afterwards; prints the peak size.
                 The command first reserves CPU and memory in the host resource broker (resource_broker.py), as a
                 `heavy` job by default: [--class heavy|light|interactive] [--cores 2] [--mem-gb 2]
                 [--job-key scratch:NAME] [--wait-max 900] [--checkpoint PATH] and, for a worker pool,
                 [--workers-max N --per-worker-mem-gb G [--per-worker-cores 1] [--min-workers 1]]: the granted count
                 replaces {workers} in COMMAND and is in $RESOURCE_BROKER_WORKERS. A busy host waits (bounded) then
                 exits 75; the same job key already running exits 76; a request larger than the host exits 77.
  scratch.py report [--top 10] [--json]   the largest job folders under the scratch root and the largest harness
                 scratch folders (/private/tmp/claude-*/**/scratchpad). Report only: it never deletes anything,
                 least of all another session's scratch (`storage.py hygiene` handles stale folders)
  scratch.py root                          print the scratch root

Scratch root: $SPLICE87_SCRATCH_ROOT, else the first `scratch` role root in storage-roots.json (production_roots.py),
else the storage policy's `job_scratch_root`, else $TMPDIR/splice87-jobs (the internal disk: `splice.py doctor` warns).
A configured scratch root that is unavailable (its drive is not mounted, swapped, or the folder is missing) refuses
the job (exit 2); job scratch never falls back to the internal disk in its place. A drive that is only slow to answer
`diskutil` (busy with a render) is not unavailable: the UUID check retries with backoff, then confirms the volume by
its recorded mount fingerprint, or for job scratch by its mount with the UUID unverified (production_roots.verified_identity). `root` also says where it comes from.
An owner-authorised storage override (storage.py authorise-override) applies to a job of that production: give
--project ROOT (or run with $SPLICE87_PRODUCTION set); the OS floor still refuses.
Exit codes: 0 ok, 2 refused by the storage gate, 3 budget exceeded, 1 usage or internal error, 75/76/77 deferred,
duplicate or too large for the host (resource broker; nothing was started), 70 broker state unreadable. See
references/storage.md ("Job scratch") and references/orchestration.md.
"""
import argparse
import contextlib
import datetime as dt
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import storage  # noqa: E402

GIB = 1024 ** 3
DEFAULT_BUDGET_GIB = 2.0
HARNESS_SCRATCH_GLOB = "/private/tmp/claude-*/*/*/scratchpad"   # claude-<uid>/<project>/<session>/scratchpad; never recursive
MARKER = ".splice87-job.json"


class BudgetExceeded(Exception):
    pass


def scratch_choice(policy=None, roots_file=None):
    """Where job scratch goes and why: {'path', 'source', 'root'}. source is env | storage-roots | storage-policy |
    default; root is the configured scratch root (storage-roots) whose availability `scratch_problems` checks."""
    import production_roots as PR
    env = os.environ.get("SPLICE87_SCRATCH_ROOT")
    if env:
        return {"path": Path(env).expanduser(), "source": "env", "root": None}
    try:
        roots = PR.scratch_roots(roots_file)
    except PR.RootsError as e:
        raise storage.StorageRefused(f"scratch: REFUSED — {e}")
    if roots:
        return {"path": Path(roots[0]["path"]), "source": "storage-roots", "root": roots[0]}
    if policy is None:
        try:
            policy = storage.load_policy()
        except SystemExit:
            policy = {}
    configured = (policy or {}).get("job_scratch_root")
    if configured:
        return {"path": Path(configured).expanduser(), "source": "storage-policy", "root": None}
    return {"path": Path(tempfile.gettempdir()) / "splice87-jobs", "source": "default", "root": None}


def scratch_root(policy=None):
    return scratch_choice(policy)["path"]


def scratch_problems(choice, probe=None):
    """Why a configured scratch root cannot be used now ([] when it can, or when nothing is configured)."""
    import production_roots as PR
    if choice["root"] is not None:
        problems = PR.check(choice["root"], probe)["problems"]
        if problems:
            return problems
    if choice["source"] in {"storage-policy", "env", "explicit", "storage-roots"}:
        path = Path(os.path.abspath(choice["path"]))
        entry = PR._volume_entry(path, PR.volumes_dir())
        if entry is not None:
            if entry.is_symlink() or not os.path.ismount(entry):
                return [f"the volume {entry} is not mounted at its expected path"]
            ancestor = path
            try:
                while not ancestor.exists():
                    ancestor = ancestor.parent
                if not path.resolve().is_relative_to(entry.resolve()) or ancestor.stat().st_dev != entry.stat().st_dev:
                    return [f"the scratch path leaves its mounted volume {entry}"]
            except OSError as exc:
                return [f"cannot verify the scratch path on {entry}: {exc}"]
    return []


def require_available(choice, probe=None):
    """Refuse (StorageRefused, not overridable) when the configured scratch root is unavailable."""
    problems = scratch_problems(choice, probe)
    if problems:
        where = {"storage-roots": "storage-roots.json (role scratch)", "env": "SPLICE87_SCRATCH_ROOT",
                 "explicit": "the caller", "storage-policy": "the storage policy's job_scratch_root"}[choice["source"]]
        raise storage.StorageRefused(
            f"scratch: REFUSED — the configured scratch root {choice['path']} (from {where}) is unavailable: "
            + "; ".join(problems) + ". Reconnect the drive or change the scratch root; job scratch never falls "
            "back to the internal disk (not overridable)")


def tree_bytes(path):
    """Apparent bytes of every regular file under `path` (symlinks are not followed or counted)."""
    total = 0
    stack = [str(path)]
    while stack:
        try:
            it = os.scandir(stack.pop())
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    if e.is_symlink():
                        continue
                    if e.is_dir():
                        stack.append(e.path)
                    elif e.is_file():
                        total += e.stat().st_size
                except OSError:
                    pass
    return total


def gib(n):
    return n / GIB


class JobDir:
    """A budgeted temp folder. Use through job_dir(); `d / "name"` and os.fspath(d) give paths inside it."""

    def __init__(self, name, budget_gib=DEFAULT_BUDGET_GIB, root=None, keep=False, override=False, quiet=False,
                 io_limit=None, project=None):
        if budget_gib is None or budget_gib <= 0:
            raise ValueError("budget_gib must be positive")
        self.name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.") or "job"
        self.budget_bytes = int(budget_gib * GIB)
        self.choice = ({"path": Path(root).expanduser(), "source": "explicit", "root": None}
                       if root else scratch_choice())
        self.root = self.choice["path"]
        self.keep, self.override, self.quiet = keep, override, quiet
        self.path = None
        self.peak_bytes = 0
        self.gate = None
        self.claim = None
        self.io_limit = io_limit
        self.project = project
        self.directory = None
        self.owner = uuid.uuid4().hex

    def __fspath__(self):
        return str(self.path)

    def __truediv__(self, other):
        return self.path / other

    def __str__(self):
        return str(self.path)

    def size(self):
        n = tree_bytes(self.path) if self.path and self.path.exists() else 0
        self.peak_bytes = max(self.peak_bytes, n)
        return n

    def check(self, next_bytes=0):
        """Between steps: the folder's size (plus `next_bytes` about to be written) must stay within the budget."""
        if not self.owns_directory():
            raise storage.StorageRefused(f"scratch: job folder {self.path} is unavailable or has changed identity")
        n = self.size()
        if n + next_bytes > self.budget_bytes:
            raise BudgetExceeded(f"scratch: job {self.name} would hold {gib(n + next_bytes):.2f} GiB, over its "
                                 f"{gib(self.budget_bytes):.2f} GiB budget ({self.path}). Stream instead of storing "
                                 "intermediates, or ask for a larger budget.")
        return n

    def owns_directory(self):
        try:
            return (self.directory is not None and os.path.samestat(self.path.lstat(), self.directory)
                    and json.loads((self.path / MARKER).read_text()).get("owner") == self.owner)
        except (OSError, ValueError, AttributeError):
            return False

    def open(self):
        require_available(self.choice)
        base = self.root.resolve()
        while not base.exists():
            base = base.parent
        expected = base.stat()
        # the storage gate first: refused at a refused tier, or when the budget would leave the volume below critical
        self.gate = storage.gate(self.root, "scratch", need_gb=gib(self.budget_bytes), override=self.override,
                                 quiet=self.quiet, project=self.project)
        if not base.exists() or not os.path.samestat(base.stat(), expected):
            raise storage.StorageRefused(f"scratch: volume changed before creating a job under {self.root}")
        self.root.mkdir(parents=True, exist_ok=True)
        import resource_ledger  # the budget is claimed in the shared ledger so concurrent jobs cannot all pass the gate
        try:
            self.claim = resource_ledger.reserve('job', self.name, self.budget_bytes, str(self.root), self.io_limit,
                                                 space_override=self.override, expected_device=expected.st_dev,
                                                 floor_gib=self.gate["floor_gib"])
        except ValueError as exc:
            if not self.override or self.io_limit is not None:
                raise storage.StorageRefused(str(exc))
            self.claim = None
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        try:
            root = self.root.stat()
            if root.st_dev != expected.st_dev:
                raise storage.StorageRefused(f"scratch: volume changed before creating a job under {self.root}")
            self.path = Path(tempfile.mkdtemp(prefix=f"{self.name}-{stamp}-", dir=self.root))
            self.directory = self.path.lstat()
            if self.directory.st_dev != expected.st_dev or not os.path.samestat(root, self.root.stat()):
                raise storage.StorageRefused(f"scratch: job created on a changed volume under {self.root}")
            (self.path / MARKER).write_text(json.dumps({
                "name": self.name, "pid": os.getpid(), "created": dt.datetime.now().astimezone().isoformat(),
                "budget_gib": round(gib(self.budget_bytes), 3), "keep": self.keep, "owner": self.owner}))
        except (OSError, storage.StorageRefused):
            self.close()
            raise
        return self

    def close(self):
        owned = self.owns_directory()
        if owned:
            self.size()
        if self.claim:
            import resource_ledger
            resource_ledger.release(self.claim)
            self.claim = None
        kept = self.keep and owned
        if owned and not kept:
            shutil.rmtree(self.path, ignore_errors=True)
        if not self.quiet:
            status = f"kept at {self.path}" if kept else "removed" if owned else "job folder unavailable"
            print(f"scratch: job {self.name} peak {gib(self.peak_bytes):.3f} GiB of {gib(self.budget_bytes):.2f} GiB; "
                  + status, file=sys.stderr)


@contextlib.contextmanager
def job_dir(name, budget_gib=DEFAULT_BUDGET_GIB, root=None, keep=False, override=False, quiet=False, io_limit=None,
            project=None):
    """with job_dir("sim", budget_gib=2) as d: ... — gated, budgeted, removed on exit (also on exceptions)."""
    job = JobDir(name, budget_gib, root, keep, override, quiet, io_limit, project).open()
    try:
        yield job
    finally:
        job.close()


# ------------------------------------------------------------------ report
def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError, TypeError):
        return False
    return True


def job_dirs(root=None):
    root = Path(root) if root else scratch_root()
    out = []
    if not root.is_dir():
        return out
    for p in sorted(root.iterdir()):
        if not p.is_dir() or p.is_symlink():
            continue
        try:
            meta = json.loads((p / MARKER).read_text())
        except (OSError, ValueError):
            meta = {}
        out.append({"path": str(p), "bytes": tree_bytes(p), "name": meta.get("name"), "keep": meta.get("keep"),
                    "orphan": bool(meta.get("pid")) and not meta.get("keep") and not pid_alive(meta.get("pid"))})
    return sorted(out, key=lambda r: -r["bytes"])


def harness_scratch(pattern=HARNESS_SCRATCH_GLOB):
    """Harness scratch folders and their sizes, largest first. Read only."""
    out = []
    for d in sorted(set(glob.glob(pattern, recursive=True))):
        p = Path(d)
        if p.is_dir() and not p.is_symlink():
            out.append({"path": str(p), "bytes": tree_bytes(p)})
    return sorted(out, key=lambda r: -r["bytes"])


def report(root=None, pattern=HARNESS_SCRATCH_GLOB):
    jobs, harness = job_dirs(root), harness_scratch(pattern)
    return {"root": str(Path(root) if root else scratch_root()), "jobs": jobs, "harness": harness,
            "jobs_bytes": sum(j["bytes"] for j in jobs), "harness_bytes": sum(h["bytes"] for h in harness)}


def summary_line(root=None, pattern=HARNESS_SCRATCH_GLOB):
    """One informational line for session status: the largest harness scratch folder and the totals."""
    r = report(root, pattern)
    if r["harness"]:
        top = r["harness"][0]
        head = (f"largest harness scratch {gib(top['bytes']):.2f} GiB ({top['path']}); "
                f"{gib(r['harness_bytes']):.2f} GiB in {len(r['harness'])} folders")
    else:
        head = "no harness scratch folders"
    orphans = sum(1 for j in r["jobs"] if j["orphan"])
    return (f"{head}; job dirs {gib(r['jobs_bytes']):.2f} GiB in {len(r['jobs'])}"
            + (f" ({orphans} orphaned: `scratch.py report`)" if orphans else ""))


def cmd_report(a):
    r = report(a.root, a.glob)
    if a.json:
        print(json.dumps(r, indent=2))
        return 0
    print(f"job scratch root: {r['root']} — {gib(r['jobs_bytes']):.2f} GiB in {len(r['jobs'])} job folders")
    for j in r["jobs"][:a.top]:
        tag = " [orphaned: its process is gone]" if j["orphan"] else " [kept]" if j["keep"] else ""
        print(f"  {gib(j['bytes']):8.3f} GiB  {j['path']}{tag}")
    print(f"harness scratch ({a.glob}): {gib(r['harness_bytes']):.2f} GiB in {len(r['harness'])} folders")
    for h in r["harness"][:a.top]:
        print(f"  {gib(h['bytes']):8.3f} GiB  {h['path']}")
    print("report only: nothing was removed. Your own finished job folders: delete them; another session's scratch "
          "is its own (stale ones: `storage.py hygiene`).")
    return 0


class _Terminated(BaseException):
    """SIGTERM or SIGHUP to scratch.py itself: unwind through the cleanup instead of dying with the folder in place."""


def _stop_group(proc):
    """Stop the command and everything it started (ffmpeg under a wrapper script, background jobs)."""
    try:
        pgid = os.getpgid(proc.pid)
    except OSError:
        return
    for sig, wait in ((signal.SIGTERM, 10), (signal.SIGKILL, 5)):
        try:
            os.killpg(pgid, sig)
        except OSError:
            return
        try:
            proc.wait(timeout=wait)
            break
        except subprocess.TimeoutExpired:
            continue
    try:
        os.killpg(pgid, signal.SIGKILL)       # stragglers that outlived the leader
    except OSError:
        pass


def cmd_run(a):
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        print("scratch.py run: give a command after --", file=sys.stderr)
        return 1
    import resource_broker as RB
    workers = None
    if a.workers_max is not None:
        if a.per_worker_mem_gb is None:
            print("scratch.py run: --workers-max needs --per-worker-mem-gb", file=sys.stderr)
            return 1
        workers = {"max": a.workers_max, "min": a.min_workers, "per_mem_gb": a.per_worker_mem_gb,
                   "per_cores": a.per_worker_cores}
    elif any("{workers}" in part for part in cmd):
        print("scratch.py run: {workers} in the command needs --workers-max and --per-worker-mem-gb", file=sys.stderr)
        return 1

    def on_signal(signum, _frame):
        raise _Terminated(signum)

    old = {sig: signal.signal(sig, on_signal) for sig in (signal.SIGTERM, signal.SIGHUP)}
    try:
        with RB.reservation(a.job_key or "scratch:" + a.name, a.klass, a.cores, a.mem_gb, wait_max=a.wait_max,
                            checkpoint=a.checkpoint, workers=workers,
                            command=" ".join(cmd)[:400]) as grant, \
                job_dir(a.name, a.budget_gib, a.root, a.keep, a.storage_override, project=a.project) as d:
            if grant.workers is not None:
                cmd = [part.replace("{workers}", str(grant.workers)) for part in cmd]
            temp = str(d.path.absolute())
            env = dict(os.environ, SPLICE87_JOB_DIR=temp, TMPDIR=temp, TMP=temp, TEMP=temp)
            proc = subprocess.Popen(cmd, env=env, start_new_session=True)
            try:
                while True:
                    try:
                        rc = proc.wait(timeout=a.poll)
                        d.check()        # the last write counts too
                        # the command's own status passes through; a signal death follows the shell's 128+n
                        grant.exit_code = 128 - rc if rc < 0 else rc
                        return grant.exit_code
                    except subprocess.TimeoutExpired:
                        d.check()
            except BaseException:
                if proc.poll() is None:
                    _stop_group(proc)
                else:                      # the leader is gone: stop anything it left running
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        pass
                raise
    except RB.BrokerError as e:
        print("scratch: not started: %s" % e, file=sys.stderr)
        return e.code
    except BudgetExceeded as e:
        print(str(e), file=sys.stderr)
        return 3
    except storage.StorageRefused as e:
        print(str(e), file=sys.stderr)
        return 2
    except _Terminated as t:
        print("scratch: stopped by signal %s; the job folder was removed" % t.args[0], file=sys.stderr)
        return 128 + int(t.args[0])
    except KeyboardInterrupt:
        return 130
    finally:
        for sig, h in old.items():
            signal.signal(sig, h)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("report", help="largest job folders and harness scratch folders (read only)")
    s.add_argument("--root"); s.add_argument("--top", type=int, default=10); s.add_argument("--json", action="store_true")
    s.add_argument("--glob", default=HARNESS_SCRATCH_GLOB)
    s = sub.add_parser("run", help="run a command with a budgeted job folder in $SPLICE87_JOB_DIR")
    s.add_argument("--name", required=True); s.add_argument("--budget-gib", type=float, default=DEFAULT_BUDGET_GIB)
    s.add_argument("--root"); s.add_argument("--keep", action="store_true"); s.add_argument("--poll", type=float, default=1.0)
    storage.add_override(s)
    s.add_argument("--project", help="the production the job works for (its owner storage override applies)")
    s.add_argument("--class", dest="klass", choices=("heavy", "light", "interactive"), default="heavy",
                   help="resource-broker class (default heavy)")
    s.add_argument("--cores", type=float, default=2.0, help="cores the command uses besides its workers (default 2)")
    s.add_argument("--mem-gb", type=float, default=2.0, help="memory the command uses besides its workers (default 2)")
    s.add_argument("--job-key", help="resource-broker job key (default scratch:NAME); a running duplicate is refused")
    s.add_argument("--wait-max", type=float, default=900.0, help="seconds to wait for host resources (default 900)")
    s.add_argument("--checkpoint", help="the job's checkpoint, reported for resume if it dies")
    s.add_argument("--workers-max", type=int); s.add_argument("--min-workers", type=int, default=1)
    s.add_argument("--per-worker-mem-gb", type=float); s.add_argument("--per-worker-cores", type=float, default=1.0)
    s.add_argument("command", nargs=argparse.REMAINDER)
    sub.add_parser("root", help="print the scratch root")
    a = p.parse_args(argv)
    if a.cmd == "root":
        try:
            c = scratch_choice()
        except storage.StorageRefused as e:
            print(str(e), file=sys.stderr)
            return 2
        problems = scratch_problems(c)
        print(c["path"])
        print(f"source: {c['source']}" + ("; UNAVAILABLE: " + "; ".join(problems) if problems else ""), file=sys.stderr)
        return 2 if problems else 0
    return {"report": cmd_report, "run": cmd_run}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
