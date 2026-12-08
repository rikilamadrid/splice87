#!/usr/bin/env python3
"""Build receipts: the one measurement contract for comparing editing backends (FableCut, Kdenlive/MLT, Premiere).

Standard library only. The command starts in its own process group. Interrupts are forwarded only to
that group, and surviving members are reported where the host process table is available. The caller
owns backend teardown. Version probes are bounded. Schema splice87.build-receipt/2; /1 receipts remain readable.

  build_receipt.py run --backend ID --out RECEIPT.json [--label TEXT] [--watch DIR ...] [--app NAME ...]
        [--journal FILE.jsonl ...] [--output FILE ...] [--interval S]
        [--gate [--gate-timeout S] [--gate-free-pct N] [--gate-process NAME ...] [--gate-poll S]]
        [--backend-version V] [--dep NAME=VERSION ...] [--probe CMD ...] [--probe-timeout S]
        [--render-passes N] [--manual-interventions N] [--intervention TEXT ...] [--failed-ops N]
        [--recovery-ops N] [--tool-calls N] [--save-reopen pass|fail|untested] [--events FILE.json]
        -- COMMAND [ARGS ...]
  build_receipt.py compare RECEIPT.json [RECEIPT.json ...] [--json]

Measured by the tool:
  wall_s, exit_code     monotonic wall clock; the command's own status (also ours: signal N -> 128+N; null = never ran)
  cpu                   {user_s, system_s, total_s} of the command and every descendant it waited for (wait4 rusage)
  max_rss_mb            rusage peak resident size (macOS reports bytes, Linux kilobytes; normalised to MB)
  peak_rss_mb, tree_procs_at_peak   sampled `ps` peak of the whole process tree and its process count (lower bound)
  apps_peak_rss_mb      per --app peak resident size;  pressure_max (1/2/4);  swap_mb {start, peak, end, growth}
  host                  free memory percent (memory_pressure) at start and end
  disk                  per --watch folder bytes before/after/growth, volume free bytes;  outputs  size of each --output
  journal               per --journal file, records appended during the run by "ev" (journal-derived, kept apart)
  gate                  {requested, outcome passed|timeout|interrupted|sweep_unavailable|not_requested, wait_s, ...};
                        timeout exits 75; sweep_unavailable (no readable process list on two polls: nothing is launched)
                        exits 69 at once with its reason
  process_group         {id, survivors, limits}; detached sessions and pre-existing servers need separate evidence
  interrupted           {signal} when build_receipt was interrupted (forwarded to the job group), else null
Reported by explicit input (never inferred) under "benchmark", with "benchmark_sources" saying cli or events:
  render_passes, manual_interventions, interventions[], failed_ops, recovery_ops, tool_calls, save_reopen
Identity: "backend_identity" {backend, version, deps{}, probes[{cmd, ok, first_line, stream, error}]}.
Status: every receipt carries "status", one word of the single vocabulary (backends.TECHNICAL_STATUS), and
"status_basis". A caller states what its evidence supports (--status); without one the receipt says "researched"
(nothing asserted), and a command that did not run or exited non-zero is capped at "implemented". Receipts written
before this field load through backends.status_of at the lowest status, never upgraded.
Provenance: a caller may pass "provenance" (licences.build_provenance): the engines used with their licences and
every media asset the build used with its source, licence and provenance class, recorded verbatim, `unverified`
where the production did not say.

The default gate watches renderer jobs and the owned FableCut export wrapper. Idle editors and application
connectors do not establish renderer activity. Conflict entries contain PID, UID, group, start time and role.

Every metric is a measured value (0 allowed) or null with a reason in "not_measured". A zero is never "unknown".
Exit: the command's status; 75 when the gate times out; 69 when the gate fails closed because the process list is
unreadable (sweep_unavailable; sysexits EX_UNAVAILABLE, distinct from 127); 127 when the command cannot start; 1 on a
usage error.
"""
import argparse
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_memory  # noqa: E402
import backends  # noqa: E402

SCHEMA = "splice87.build-receipt/2"
READABLE_SCHEMAS = ("splice87.build-receipt/1", SCHEMA)
EXIT_GATE_TIMEOUT = 75
EXIT_GATE_SWEEP_UNAVAILABLE = 69      # was folded into 127 (command cannot start) before this code existed
DEFAULT_GATE_PROCESSES = ("melt", "ffmpeg", "kdenlive_render", "aerender", "fablecut-render")
FFMPEG_INFORMATION = {"-version", "-buildconf", "-formats", "-encoders", "-decoders", "-filters", "-muxers",
                      "-demuxers", "-protocols", "-codecs", "-devices", "-pix_fmts", "-sample_fmts",
                      "-layouts", "-dispositions", "-colors", "-h", "-help", "--help"}
FABLECUT_EXPORT = re.compile(r"^(?P<python>.*?\bpython(?:\d+(?:\.\d+)*)?) +(?P<script>.+) +_fablecut-render(?: |$)")
COUNT_KEYS = ("render_passes", "manual_interventions", "failed_ops", "recovery_ops", "tool_calls")
SAVE_REOPEN = ("pass", "fail", "untested")
BENCH_KEYS = COUNT_KEYS + ("interventions", "save_reopen")


def tree_stats(root_pid, run=host_memory._run):
    """(resident MB, process count) of root_pid and all its descendants from one `ps` snapshot; None if unreadable."""
    text = run(["ps", "-axo", "pid=,ppid=,rss="])
    if not text.strip():
        return None
    children, rss = {}, {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 3 or not all(p.isdigit() for p in parts):
            continue
        pid, ppid, kb = map(int, parts)
        children.setdefault(ppid, []).append(pid)
        rss[pid] = kb
    if root_pid not in rss:
        return None
    total, stack, seen = 0, [root_pid], set()
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        total += rss.get(pid, 0)
        stack.extend(children.get(pid, []))
    return total / 1024.0, len(seen)


def process_group(group_id, run=host_memory._run):
    """Report surviving members of a group created for this invocation."""
    table = run(["ps", "-axo", "pid=,pgid=,stat="])
    if not table.strip():
        return None
    members = []
    for line in table.splitlines():
        fields = line.split()
        if len(fields) == 3 and fields[0].isdigit() and fields[1] == str(group_id) and not fields[2].startswith("Z"):
            members.append(int(fields[0]))
    return sorted(members)


def tree_rss_mb(root_pid, run=host_memory._run):
    got = tree_stats(root_pid, run)
    return None if got is None else got[0]


def rusage_maxrss_mb(ru, platform=None):
    """ru_maxrss is bytes on macOS and kilobytes on Linux; both become MB."""
    platform = platform or sys.platform
    return ru.ru_maxrss / (1024.0 * 1024.0) if platform == "darwin" else ru.ru_maxrss / 1024.0


def host_free_pct(run=host_memory._run):
    """System-wide free memory percent from `memory_pressure` (macOS); None where unreadable."""
    m = re.search(r"free percentage:\s*(\d+)\s*%", run(["memory_pressure"], 20) or "")
    return int(m.group(1)) if m else None


def _render_role(command, names):
    # The owned export wrapper exists throughout an independent FableCut export, including its headless
    # Chrome phase. A Node server may be a connector or an idle editor and does not establish a render.
    if "fablecut-render" in names or "node server.js" in names:
        match = FABLECUT_EXPORT.match(command)
        if match and not any(ch.isspace() for ch in match["python"].lstrip()) and _fablecut_export_script(match["script"]):
            return "fablecut-render"
    try:
        argv = shlex.split(command)
    except ValueError:
        argv = command.split()
    if not argv:
        return None
    executable = os.path.basename(argv[0])
    for name in names:
        if name in {"fablecut-render", "node server.js"}:
            continue
        binary, _, argument = name.partition(" ")
        if not (argv[0] == binary or executable == binary):
            continue
        if argument and argument not in argv[1:]:
            continue
        if executable == "ffmpeg" and (len(argv) == 1 or FFMPEG_INFORMATION.intersection(argv[1:])):
            continue
        return binary
    return None


def _fablecut_export_script(raw):
    # Check the on-disk entrypoint, including checkouts whose directory names contain spaces.
    path = Path(raw.strip("\"'"))
    if not path.is_absolute() or path.name != "independent_build.py":
        return False
    try:
        with path.open(encoding="utf-8") as source:
            text = source.read(64 * 1024)
    except (OSError, UnicodeError):
        return False
    return all(token in text for token in ('def step_fablecut_render(', 'driver.export_job(', 'import build_receipt'))


def conflicting_processes(names, run=host_memory._run, own_pid=None):
    """Report active renderer identities without logging their arguments. An unreadable sweep fails closed."""
    own_pid = os.getpid() if own_pid is None else own_pid
    found, readable = [], False
    fields = "pid=,pgid=,uid=,stat=,lstart=,command="
    for line in (run(["ps", "-axww", "-o", fields]) or "").splitlines():
        parts = line.split(None, 9)
        if len(parts) != 10 or not all(p.isdigit() for p in parts[:3]):
            continue
        readable = True
        pid, group, uid, state = parts[:4]
        if int(pid) == own_pid or state.startswith("Z"):
            continue
        role = _render_role(parts[-1], names)
        if role:
            started = " ".join(parts[4:9])
            found.append(f"{pid} {role} (uid {uid}, group {group}, started {started})")
    return found if readable else None


def default_gate_sampler(names):
    return lambda: {"free_pct": host_free_pct(), "processes": conflicting_processes(names)}


SWEEP_UNAVAILABLE_POLLS = 2        # consecutive polls without a readable process list before the gate gives up


def wait_gate(min_free_pct, timeout_s, poll_s, names, sampler=None, sleep=time.sleep, clock=time.monotonic,
              interrupted=lambda: False):
    """Wait until free memory >= min_free_pct and no conflicting render process runs. Returns the gate record;
    outcome is passed, timeout, interrupted or sweep_unavailable. Unreadable free memory or an unreadable process list
    never counts as a pass: after SWEEP_UNAVAILABLE_POLLS consecutive polls with no process list (`ps` refused or
    empty, as in a sandbox) the gate fails closed at once instead of waiting out the whole timeout for a sweep
    that is not going to come back."""
    sampler = sampler or default_gate_sampler(names)
    t0, last, polls, blind = clock(), {}, 0, 0
    while True:
        last = sampler()
        polls += 1
        free, procs = last.get("free_pct"), last.get("processes")
        blind = blind + 1 if procs is None else 0
        if interrupted():
            outcome = "interrupted"
        elif free is not None and free >= min_free_pct and isinstance(procs, (list, tuple)) and not procs:
            outcome = "passed"
        elif clock() - t0 >= timeout_s:
            outcome = "timeout"
        elif blind >= SWEEP_UNAVAILABLE_POLLS:
            outcome = "sweep_unavailable"
        else:
            sleep(poll_s)
            continue
        reason = None
        if outcome != "passed":
            reason = ("free memory unreadable" if free is None else
                      f"free memory {free}% < {min_free_pct}%" if free < min_free_pct else None)
            if procs is None:
                reason = (reason + "; " if reason else "") + "process sweep unavailable"
                if outcome == "sweep_unavailable":
                    reason += f" on {blind} consecutive polls (no conflict check is possible, so nothing is launched)"
            elif procs:
                reason = (reason + "; " if reason else "") + "conflicting process running"
        return {"requested": True, "outcome": outcome, "wait_s": round(clock() - t0, 3), "polls": polls,
                "timeout_s": timeout_s, "min_free_pct": min_free_pct, "watched_processes": list(names),
                "free_pct_seen": free, "conflicts": procs[:10] if procs is not None else None, "reason": reason}


def folder_bytes(path):
    total = 0
    for root, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                st = os.lstat(os.path.join(root, name))
            except OSError:
                continue
            total += st.st_size
    return total


def free_bytes(path):
    try:
        st = os.statvfs(path)
    except OSError:
        return None
    return st.f_bavail * st.f_frsize


def journal_size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def journal_delta(path, offset):
    counts, n = {}, 0
    try:
        with open(path, "rb") as fh:
            fh.seek(offset)
            for raw in fh:
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                n += 1
                ev = rec.get("ev", "?") if isinstance(rec, dict) else "?"
                counts[ev] = counts.get(ev, 0) + 1
    except OSError:
        return {"records": None, "by_ev": {}, "note": "journal unreadable"}
    return {"records": n, "by_ev": dict(sorted(counts.items()))}


def run_probe(cmd, timeout=10.0):
    """Run one version command (no shell), bounded in time. Failure is recorded, never raised."""
    rec = {"cmd": cmd, "ok": False, "first_line": None, "stream": None, "error": None}
    try:
        p = subprocess.run(shlex.split(cmd), capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        rec["error"] = f"timed out after {timeout}s"
        return rec
    except (OSError, ValueError) as exc:
        rec["error"] = f"{type(exc).__name__}: {exc}"
        return rec
    for stream, text in (("stdout", p.stdout), ("stderr", p.stderr)):
        line = next((ln.strip() for ln in (text or "").splitlines() if ln.strip()), None)
        if line:
            rec.update(first_line=line[:200], stream=stream)
            break
    rec["ok"] = p.returncode == 0 and rec["first_line"] is not None
    if not rec["ok"]:
        rec["error"] = f"exit {p.returncode}" if p.returncode else "no output"
    return rec


def read_events(path):
    """Merge-ready dict from a harness events file plus a status record. Bad values are ignored and named."""
    info = {"file": str(path), "status": "ok", "ignored": []}
    try:
        data = json.loads(Path(path).read_text())
    except OSError as exc:
        return {}, {**info, "status": "unreadable", "error": str(exc)}
    except ValueError as exc:
        return {}, {**info, "status": "invalid", "error": str(exc)}
    if not isinstance(data, dict):
        return {}, {**info, "status": "invalid", "error": "not a JSON object"}
    out = {}
    for k, v in data.items():
        if k in COUNT_KEYS and isinstance(v, int) and not isinstance(v, bool) and v >= 0:
            out[k] = v
        elif k == "save_reopen" and v in SAVE_REOPEN:
            out[k] = v
        elif k == "interventions" and isinstance(v, list) and all(isinstance(x, str) for x in v):
            out[k] = list(v)
        else:
            info["ignored"].append(k)
    return out, info


def build_benchmark(reported, events):
    """Explicit inputs only. CLI wins over events for the same key; intervention texts are concatenated."""
    bench, sources = {k: None for k in BENCH_KEYS}, {}
    for k in BENCH_KEYS:
        mine, theirs = reported.get(k), events.get(k)
        if k == "interventions":
            texts = list(mine or []) + list(theirs or [])
            if mine is not None or theirs is not None:
                bench[k] = texts
                sources[k] = "cli+events" if mine and theirs else "cli" if mine is not None else "events"
        elif mine is not None:
            bench[k], sources[k] = mine, "cli"
        elif theirs is not None:
            bench[k], sources[k] = theirs, "events"
    return bench, sources


def decode_status(status):
    if os.WIFSIGNALED(status):
        return -os.WTERMSIG(status)
    return os.WEXITSTATUS(status)


class _Signals:
    """Collects SIGINT/SIGTERM so they can be forwarded to the child only. Handlers exist only in the main thread."""

    def __init__(self):
        self.received, self._old = [], {}

    def __enter__(self):
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                self._old[sig] = signal.signal(sig, lambda n, _f: self.received.append(n))
        return self

    def __exit__(self, *exc):
        for sig, old in self._old.items():
            signal.signal(sig, old)


def manifest_status(backend):
    """The overall status the backend's manifest supports: the ceiling of any status a caller asserts for a run.
    A backend with no manifest (or one that cannot be read) supports nothing: the lowest status, in doubt."""
    try:
        import backend_plan
        manifest = backend_plan.load_manifests().get(backend)
        return backend_plan._overall(manifest) if manifest else backends.LOWEST
    except Exception:                                   # noqa: BLE001 - doubt downgrades, it never raises a status
        return backends.LOWEST


def run(cmd, backend, label=None, watch=(), apps=(), journals=(), interval=0.5, sample=None, tree=tree_stats,
        gate=None, gate_sampler=None, sleep=time.sleep, version=None, deps=None, probes=(), probe_timeout=10.0,
        reported=None, events_file=None, outputs=(), free_pct=host_free_pct, poll=0.05, group=process_group,
        status=None, provenance=None):
    """Run cmd and return the receipt. gate: None or {min_free_pct, timeout_s, poll_s, processes}.
    status: the status word the caller's evidence supports (backends.TECHNICAL_STATUS); None asserts nothing. It is
    capped at the backend's manifest status, so `--status production-proven` cannot upgrade a backend's receipt.
    provenance: the licence and provenance block of the build (licences.build_provenance), kept as given."""
    if status is not None:
        backends.check_status(status)
    sample = sample or (lambda: host_memory.sample_host(tuple(apps) or host_memory.DEFAULT_APPS))
    reported = dict(reported or {})
    started = time.time()
    with _Signals() as sigs:
        gate_rec = {"requested": False, "outcome": "not_requested"}
        if gate:
            gate_rec = wait_gate(gate["min_free_pct"], gate["timeout_s"], gate.get("poll_s", 5.0),
                                 gate.get("processes") or DEFAULT_GATE_PROCESSES, gate_sampler, sleep,
                                 interrupted=lambda: bool(sigs.received))
        identity = {"backend": backend, "version": version, "deps": dict(deps or {}),
                    "probes": [run_probe(c, probe_timeout) for c in probes]}
        ev, ev_info = ({}, None)
        launched = gate_rec["outcome"] in ("passed", "not_requested")
        if launched:
            rec = _measure(cmd, watch, apps, journals, interval, sample, tree, sigs, outputs, free_pct, poll, group)
        else:
            rec = {"ran": False, "exit_code": None, "wall_s": None,
                   "error": f"gate {gate_rec['outcome']}: {gate_rec.get('reason')}"}
        if events_file:
            ev, ev_info = read_events(events_file)
        sig = sigs.received[0] if sigs.received else None
    bench, sources = build_benchmark(reported, ev)
    rec.update(schema=SCHEMA, backend=backend, label=label, command=cmd, gate=gate_rec, backend_identity=identity,
               benchmark=bench, benchmark_sources=sources, events=ev_info,
               interrupted={"signal": sig} if sig else None,
               started_at=time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(started)))
    rec["not_measured"] = _not_measured(rec, bench, interval)
    word, basis = (status, "caller-asserted") if status is not None else (backends.LOWEST, "default-not-asserted")
    if status is not None:       # a caller's word never outranks the backend's own capability record
        ceiling = manifest_status(backend)
        if backends.RANK[ceiling] < backends.RANK[word]:
            word, basis = ceiling, f"caller-asserted; capped: the {backend} capability record supports {ceiling}"
    if not rec.get("ran") or rec.get("exit_code") != 0:
        word, basis = backends.cap(word, backends.FAILED_CEILING), basis + "; capped: the command did not succeed"
    backends.stamp(rec, word, basis)
    if provenance is not None:
        rec["provenance"] = provenance
    return rec


def _measure(cmd, watch, apps, journals, interval, sample, tree, sigs, outputs, free_pct, poll, group):
    before_disk = {w: (folder_bytes(w), free_bytes(w)) for w in watch}
    offsets = {j: journal_size(j) for j in journals}
    free_start = free_pct()
    first = sample()
    pressures, swaps = [first.get("pressure")], [first.get("swap_used_mb")]
    app_peak = {a: (first.get("apps") or {}).get(a) for a in apps}
    peak_tree, peak_procs = None, None
    t0 = time.monotonic()
    try:
        proc = subprocess.Popen(cmd, start_new_session=True)
    except OSError as exc:
        return {"ran": False, "exit_code": None, "wall_s": None, "error": f"cannot start command: {exc}"}
    forwarded, status, ru, next_sample = 0, None, None, t0 + interval
    while True:
        while forwarded < len(sigs.received):          # signal only the job's isolated process group
            try:
                os.killpg(proc.pid, sigs.received[forwarded])
            except OSError:
                pass
            forwarded += 1
        try:
            pid, st, ru_ = os.wait4(proc.pid, os.WNOHANG)
        except ChildProcessError:
            pid, st, ru_ = proc.pid, None, None
        if pid:
            status, ru = st, ru_
            break
        if time.monotonic() >= next_sample:
            next_sample += interval
            got = tree(proc.pid)
            mb, count = got if isinstance(got, tuple) else (got, None)
            if mb is not None and (peak_tree is None or mb > peak_tree):
                peak_tree, peak_procs = mb, count
            s = sample()
            pressures.append(s.get("pressure"))
            swaps.append(s.get("swap_used_mb"))
            for a in apps:
                rss = (s.get("apps") or {}).get(a)
                if rss is not None:
                    app_peak[a] = rss if app_peak[a] is None else max(app_peak[a], rss)
        time.sleep(poll)
    wall = time.monotonic() - t0
    code = decode_status(status) if status is not None else None
    proc.returncode = code if code is not None else 125                                  # reaped here, not by Popen
    last = sample()
    pressures.append(last.get("pressure"))
    swaps.append(last.get("swap_used_mb"))
    free_end = free_pct()
    known_p = [p for p in pressures if p is not None]
    known_s = [s for s in swaps if s is not None]
    swap = None
    if known_s and swaps[0] is not None and swaps[-1] is not None:
        swap = {"start": swaps[0], "peak": max(known_s), "end": swaps[-1], "growth": round(swaps[-1] - swaps[0], 2)}
    disk = {}
    for w, (b0, f0) in before_disk.items():
        b1, f1 = folder_bytes(w), free_bytes(w)
        disk[w] = {"bytes_before": b0, "bytes_after": b1, "growth": b1 - b0, "free_before": f0, "free_after": f1}
    cpu = max_rss = None
    if ru is not None:
        cpu = {"user_s": round(ru.ru_utime, 3), "system_s": round(ru.ru_stime, 3),
               "total_s": round(ru.ru_utime + ru.ru_stime, 3)}
        max_rss = round(rusage_maxrss_mb(ru), 1)
    outs = {}
    for o in outputs:
        try:
            outs[o] = os.stat(o).st_size
        except OSError:
            outs[o] = None
    for a in apps:
        rss = (last.get("apps") or {}).get(a)
        if rss is not None:
            app_peak[a] = rss if app_peak[a] is None else max(app_peak[a], rss)
    survivors = group(proc.pid)
    return {"ran": True, "wall_s": round(wall, 3), "exit_code": code, "cpu": cpu, "max_rss_mb": max_rss,
            "peak_rss_mb": round(peak_tree, 1) if peak_tree is not None else None, "tree_procs_at_peak": peak_procs,
            "apps_peak_rss_mb": {a: round(v, 1) if v is not None else None for a, v in app_peak.items()},
            "process_group": {"id": proc.pid, "survivors": survivors,
                              "limits": "children that create another session or process group can escape measurement"},
            "pressure_max": max(known_p) if known_p else None, "swap_mb": swap,
            "host": {"free_pct_start": free_start, "free_pct_end": free_end},
            "disk": disk, "outputs": outs,
            "journal": {j: journal_delta(j, off) for j, off in offsets.items()},
            "samples": len(pressures), "interval_s": interval}


def _not_measured(rec, bench, interval):
    nm = {"tokens": "not visible to a subprocess"}
    if not rec.get("ran"):
        why = rec.get("error") or "the command did not run"
        for k in ("wall_s", "cpu", "max_rss_mb", "peak_rss_mb", "swap_mb", "pressure_max"):
            nm[k] = why
    else:
        if rec.get("exit_code") is None:
            nm["exit_code"] = "the child status was unavailable to wait4"
        if (rec.get("process_group") or {}).get("survivors") is None:
            nm["process_group.survivors"] = "the process table was unavailable"
        for app, peak in rec.get("apps_peak_rss_mb", {}).items():
            if peak is None:
                nm[f"apps_peak_rss_mb.{app}"] = "the application was not observed in the process samples"
        if rec.get("cpu") is None:
            nm["cpu"] = "no rusage returned for the child"
        if rec.get("max_rss_mb") is None:
            nm["max_rss_mb"] = "no rusage returned for the child"
        if rec.get("peak_rss_mb") is None:
            nm["peak_rss_mb"] = f"the command ended before the first sample ({interval}s) or ps was unreadable"
        if rec.get("swap_mb") is None:
            nm["swap_mb"] = "vm.swapusage unreadable"
        if rec.get("pressure_max") is None:
            nm["pressure_max"] = "memory pressure level unreadable"
        if (rec.get("host") or {}).get("free_pct_start") is None:
            nm["free_pct"] = "memory_pressure unreadable"
    for k in BENCH_KEYS:
        if bench[k] is None:
            nm[k] = ("not reported: pass --" + k.replace("_", "-") + " or an --events file; never inferred"
                     if k != "tool_calls" else "not reported by the host or harness; never inferred")
    return nm


def compare(receipts):
    rows = []
    for r in receipts:
        schema = r.get("schema", "")
        if schema not in READABLE_SCHEMAS:
            raise KeyError(f"unsupported schema {schema!r}")
        ops = sum((j.get("records") or 0) for j in r.get("journal", {}).values()) if r.get("journal") else None
        growth = sum(d["growth"] for d in r.get("disk", {}).values()) if r.get("disk") else None
        b = r.get("benchmark") or {}
        cpu = r.get("cpu") or {}
        rows.append({"backend": r["backend"], "label": r.get("label"), "exit": r.get("exit_code"),
                     "wall_s": r.get("wall_s"), "cpu_s": cpu.get("total_s"),
                     "peak_rss_mb": r.get("peak_rss_mb"), "max_rss_mb": r.get("max_rss_mb"),
                     "swap_growth_mb": (r.get("swap_mb") or {}).get("growth"), "disk_growth_bytes": growth,
                     "render_passes": b.get("render_passes"), "manual_interventions": b.get("manual_interventions"),
                     "failed_ops": b.get("failed_ops"), "recovery_ops": b.get("recovery_ops"),
                     "tool_calls": b.get("tool_calls"), "save_reopen": b.get("save_reopen"),
                     "journal_records": ops, "pressure_max": r.get("pressure_max"),
                     "gate": (r.get("gate") or {}).get("outcome"),
                     "interrupted": bool(r.get("interrupted")) if "interrupted" in r else None})
    return rows


def write_atomic(path, receipt):
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f"{out.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(receipt, indent=2))
    os.replace(tmp, out)
    return out


def _nonneg(text):
    n = int(text)
    if n < 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return n


def _dep(text):
    name, sep, ver = text.partition("=")
    if not sep or not name or not ver:
        raise argparse.ArgumentTypeError("expected NAME=VERSION")
    return name, ver


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = []
    if "--" in argv:
        i = argv.index("--")
        argv, cmd = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="sub", required=True)
    r = sub.add_parser("run")
    r.add_argument("--backend", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--label")
    r.add_argument("--watch", action="append", default=[])
    r.add_argument("--app", action="append", default=[])
    r.add_argument("--journal", action="append", default=[])
    r.add_argument("--output", action="append", default=[])
    r.add_argument("--interval", type=float, default=0.5)
    r.add_argument("--gate", action="store_true")
    r.add_argument("--gate-timeout", type=float, default=900.0)
    r.add_argument("--gate-free-pct", type=int, default=50)
    r.add_argument("--gate-process", action="append", default=[],
                   help="override watched render roles; use an executable name or executable plus exact argument")
    r.add_argument("--gate-poll", type=float, default=5.0)
    r.add_argument("--backend-version")
    r.add_argument("--dep", action="append", type=_dep, default=[])
    r.add_argument("--probe", action="append", default=[])
    r.add_argument("--probe-timeout", type=float, default=10.0)
    r.add_argument("--status", choices=backends.TECHNICAL_STATUS,
                   help="what the evidence behind this run supports (default: nothing asserted)")
    for k in COUNT_KEYS:
        r.add_argument("--" + k.replace("_", "-"), type=_nonneg, dest=k)
    r.add_argument("--intervention", action="append")
    r.add_argument("--save-reopen", choices=SAVE_REOPEN, dest="save_reopen")
    r.add_argument("--events")
    c = sub.add_parser("compare")
    c.add_argument("receipts", nargs="+")
    c.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.sub == "compare":
        try:
            rows = compare([json.loads(Path(p).read_text()) for p in a.receipts])
        except (OSError, ValueError, KeyError) as exc:
            print(f"build_receipt: cannot read receipts: {exc}", file=sys.stderr)
            return 1
        if a.json:
            print(json.dumps(rows, indent=2))
        else:
            keys = list(rows[0]) if rows else []
            table = [keys] + [["-" if row[k] is None else str(row[k]) for k in keys] for row in rows]
            widths = [max(len(t[i]) for t in table) for i in range(len(keys))]
            for t in table:
                print("  ".join(v.ljust(w) for v, w in zip(t, widths)).rstrip())
        return 0
    if not cmd:
        ap.error("run needs a command after --")
    for w in a.watch:
        if not Path(w).is_dir():
            ap.error(f"--watch {w}: not a folder")
    if a.interval <= 0 or a.gate_poll <= 0:
        ap.error("--interval and --gate-poll must be positive")
    reported = {k: getattr(a, k) for k in COUNT_KEYS + ("save_reopen", "intervention") if getattr(a, k) is not None}
    if "intervention" in reported:
        reported["interventions"] = reported.pop("intervention")
    gate = None
    if a.gate:
        gate = {"min_free_pct": a.gate_free_pct, "timeout_s": a.gate_timeout, "poll_s": a.gate_poll,
                "processes": a.gate_process or list(DEFAULT_GATE_PROCESSES)}
    receipt = run(cmd, a.backend, a.label, a.watch, a.app, a.journal, a.interval, gate=gate, version=a.backend_version,
                  deps=dict(a.dep), probes=a.probe, probe_timeout=a.probe_timeout, reported=reported,
                  events_file=a.events, outputs=a.output, status=a.status)
    out = write_atomic(a.out, receipt)
    code = receipt.get("exit_code")
    if not receipt.get("ran"):
        print(f"{a.backend}: did not run ({receipt.get('error')}) -> {out}", file=sys.stderr)
        g = receipt["gate"]["outcome"]
        if g == "timeout":
            return EXIT_GATE_TIMEOUT
        if g == "sweep_unavailable":
            return EXIT_GATE_SWEEP_UNAVAILABLE
        if g == "interrupted":
            return 128 + (receipt["interrupted"] or {}).get("signal", signal.SIGTERM)
        return 127
    if code is None:
        print(f"{a.backend}: exit status unavailable -> {out}", file=sys.stderr)
        return 125
    print(f"{a.backend}: exit {code}, {receipt['wall_s']} s, peak {receipt['peak_rss_mb']} MB, "
          f"cpu {(receipt['cpu'] or {}).get('total_s')} s -> {out}")
    return 128 - code if code < 0 else code         # killed by signal N -> 128+N, as a shell reports it


if __name__ == "__main__":
    sys.exit(main())
