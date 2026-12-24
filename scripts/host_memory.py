#!/usr/bin/env python3
"""Host memory gate for native Adobe work: a separate gate from storage.py.

It reads three things and never touches an Adobe application:
  * system memory pressure (macOS kern.memorystatus_vm_pressure_level: 1 normal, 2 warning, 4 critical),
  * ACTIVE paging: the swap-out rate between two observations (vm_stat Swapouts), and swap growth across the run,
  * the resident size of the named application processes, from the process table (`ps`, read only).

Residual swap is NOT a stop (director, 2026-12-18). macOS keeps pages in swap long after the pressure that put them
there has gone: a host up for days can carry 10+ GB of swap at normal pressure with half its memory free. What hurts
a native build is the host paging NOW (critical pressure, a high swap-out rate) or the run itself pushing memory out
(swap growth during the run). An absolute swap ceiling stays available as an explicit opt-in (`swap_stop_mb`).

Resident size is a LOWER bound of what Activity Monitor reports: compressed memory is not resident. A run can show
a modest resident size while the host is already swapping, so the pressure and swap checks are the ones that stop a
run; the footprint checks add a trend and a ceiling on top of them.

The gate answers one question between mutations: may the next bounded batch start?  ok / warn / stop, with reasons.
A stop is never retried blindly: the builder checkpoints, journals the pause and exits so the director or the
production harness can decide (wait, recycle with authorization, or give up).

    python3 scripts/host_memory.py                  # one sample of the host (never starts or signals an app)
    python3 scripts/host_memory.py --json
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

GB = 1024.0
PRESSURE_NAMES = {1: "normal", 2: "warning", 4: "critical"}
DEFAULT_APPS = ("Adobe Premiere Pro", "Adobe Photoshop", "Adobe Illustrator", "Adobe After Effects")
SAMPLER_ENV = "FILM_EDITOR_MEMORY_SAMPLES"      # tests: a JSON-lines file of samples, one consumed per observation

EXIT_PAUSED = 8


class Policy:
    """Limits, in MB. `None` disables one check. Ceilings default to fractions of physical memory so the same
    policy is sane on a 16 GB laptop and a 128 GB workstation."""

    def __init__(self, physical_mb=None, warn_fraction=0.35, stop_fraction=0.55, swap_stop_mb=None,
                 swap_growth_stop_mb=2 * GB, growth_mb_per_op=None, window=6, pressure_stop=4,
                 pressure_warn=2, app_stop_mb=None, app_warn_mb=None, swapout_warn_mb_s=16.0,
                 swapout_stop_mb_s=96.0, free_warn_pct=10):
        self.warn_fraction, self.stop_fraction = warn_fraction, stop_fraction
        self.physical_mb = None
        self.app_warn_mb, self.app_stop_mb = app_warn_mb, app_stop_mb
        self._explicit = (app_warn_mb is not None, app_stop_mb is not None)
        self.fill_physical(physical_mb)
        self.swap_stop_mb = swap_stop_mb
        self.swap_growth_stop_mb = swap_growth_stop_mb
        self.swapout_warn_mb_s, self.swapout_stop_mb_s = swapout_warn_mb_s, swapout_stop_mb_s
        self.free_warn_pct = free_warn_pct
        self.growth_mb_per_op = growth_mb_per_op      # sustained footprint growth per mutation that stops a run
        self.window = max(2, int(window))
        self.pressure_stop = pressure_stop
        self.pressure_warn = pressure_warn

    def fill_physical(self, physical_mb):
        """Derive the footprint ceilings the first time the host's physical memory is known."""
        if not physical_mb or self.physical_mb:
            return
        self.physical_mb = physical_mb
        if not self._explicit[0]:
            self.app_warn_mb = physical_mb * self.warn_fraction
        if not self._explicit[1]:
            self.app_stop_mb = physical_mb * self.stop_fraction

    def as_dict(self):
        return dict(vars(self))


class Verdict:
    def __init__(self, level, reasons, sample, trend=None):
        self.level, self.reasons, self.sample, self.trend = level, reasons, sample, trend or {}

    @property
    def ok(self):
        return self.level != "stop"

    def as_dict(self):
        return dict(level=self.level, reasons=self.reasons, sample=self.sample, trend=self.trend)

    def __str__(self):
        return f"{self.level}: " + ("; ".join(self.reasons) or "within limits")


# ---- reading the host (pure parsers, so tests need no machine) ----
def parse_swapusage(text):
    """'total = 4096.00M  used = 1500.25M  free = 2595.75M  (encrypted)' -> (total_mb, used_mb) or (None, None)."""
    out = {}
    for key, num, unit in re.findall(r"(total|used)\s*=\s*([\d.]+)([MGK]?)", text or ""):
        out[key] = float(num) * {"K": 1 / 1024, "M": 1.0, "G": 1024.0, "": 1.0}[unit]
    return out.get("total"), out.get("used")


def parse_vm_stat(text):
    """`vm_stat` -> (page_size_bytes, swapins, swapouts) as cumulative counters, or Nones."""
    size = re.search(r"page size of (\d+) bytes", text or "")
    ins = re.search(r"Swapins:\s+(\d+)", text or "")
    outs = re.search(r"Swapouts:\s+(\d+)", text or "")
    return (int(size.group(1)) if size else None, int(ins.group(1)) if ins else None,
            int(outs.group(1)) if outs else None)


def parse_free_pct(text):
    """`memory_pressure -Q` -> the system-wide free memory percentage, or None."""
    m = re.search(r"free percentage:\s*(\d+)%", text or "")
    return int(m.group(1)) if m else None


def parse_ps(text, apps=DEFAULT_APPS):
    """`ps -axo rss=,comm=` lines -> {app: resident_mb summed across its processes}. Helper processes count
    toward the application they belong to (their executable path contains the application name)."""
    found = {}
    for line in (text or "").splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        for app in apps:
            if app in parts[1]:
                found[app] = found.get(app, 0.0) + int(parts[0]) / 1024.0
    return found


def _run(cmd, timeout=5):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def sample_host(apps=DEFAULT_APPS, run=_run):
    """One read-only sample. Anything that cannot be read is None, never guessed; an unreadable pressure level or
    swap figure is reported as unknown so the gate can say so instead of passing silently."""
    pressure = run(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"]).strip()
    total, used = parse_swapusage(run(["sysctl", "-n", "vm.swapusage"]))
    mem = run(["sysctl", "-n", "hw.memsize"]).strip()
    page, swapins, swapouts = parse_vm_stat(run(["vm_stat"]))
    return dict(t=time.time(),
                pressure=int(pressure) if pressure.isdigit() else None,
                swap_used_mb=used, swap_total_mb=total, page_size=page, swapins=swapins, swapouts=swapouts,
                free_pct=parse_free_pct(run(["memory_pressure", "-Q"])),
                physical_mb=int(mem) / 1024 / 1024 if mem.isdigit() else None,
                apps=parse_ps(run(["ps", "-axo", "rss=,comm="]), apps))


class FileSampler:
    """Test sampler: each call returns the next JSON line of the file (the last one repeats)."""

    def __init__(self, path):
        self.rows = [json.loads(line) for line in open(path).read().splitlines() if line.strip()]
        self.i = 0

    def __call__(self):
        row = self.rows[min(self.i, len(self.rows) - 1)]
        self.i += 1
        return dict(row, t=row.get("t", time.time() + self.i))


def default_sampler(apps=DEFAULT_APPS):
    path = os.environ.get(SAMPLER_ENV)
    # canned samples exist for tests only: a production run never reads them, even if the variable leaks in
    return FileSampler(path) if path and os.environ.get("SPLICE87_APP_BOUNDARY") == "fake" else (lambda: sample_host(apps))


class MemoryGate:
    """Observe the host between mutations. `ops` is the running count of native mutations, so a footprint trend can
    be expressed per operation (what a bounded batch cares about), not only per second."""

    def __init__(self, policy=None, sampler=None, apps=DEFAULT_APPS, focus=("Adobe Premiere Pro",)):
        self.sampler = sampler or default_sampler(apps)
        self.policy = policy
        self.focus = focus
        self.history = []                     # (ops, app_mb, swap_mb)
        self.baseline_swap = None
        self.previous = None                  # last sample with paging counters, for the swap-out rate

    def _footprint(self, sample):
        apps = sample.get("apps") or {}
        return max((apps.get(a, 0.0) for a in self.focus), default=0.0) if apps else None

    def observe(self, ops=0):
        s = self.sampler()
        if self.policy is None:
            self.policy = Policy()
        pol = self.policy
        pol.fill_physical(s.get("physical_mb"))
        reasons, level = [], "ok"

        def raise_to(new, why):
            nonlocal level
            reasons.append(why)
            if new == "stop" or level == "ok":
                level = new

        p = s.get("pressure")
        if p is None and s.get("swap_used_mb") is None:
            raise_to("stop", "neither memory pressure nor swap use can be read: the host cannot be observed")
        elif p is None:
            raise_to("warn", "memory pressure could not be read")
        elif p >= pol.pressure_stop:
            raise_to("stop", f"system memory pressure is {PRESSURE_NAMES.get(p, p)}")
        elif p >= pol.pressure_warn:
            raise_to("warn", f"system memory pressure is {PRESSURE_NAMES.get(p, p)}")

        swap = s.get("swap_used_mb")
        if swap is None:
            raise_to("warn", "swap use could not be read")
        else:
            if self.baseline_swap is None:
                self.baseline_swap = swap
            if pol.swap_stop_mb is not None and swap >= pol.swap_stop_mb:
                raise_to("stop", f"swap use {swap / GB:.1f} GB is at or above {pol.swap_stop_mb / GB:.1f} GB")
            grew = swap - self.baseline_swap
            if pol.swap_growth_stop_mb is not None and grew >= pol.swap_growth_stop_mb:
                raise_to("stop", f"swap grew {grew / GB:.1f} GB during this run")

        rate = self.paging_rate(s)
        if rate is not None:
            s = dict(s, swapout_mb_s=round(rate, 2))
            if pol.swapout_stop_mb_s is not None and rate >= pol.swapout_stop_mb_s:
                raise_to("stop", f"the host is actively swapping out {rate:.0f} MB/s")
            elif pol.swapout_warn_mb_s is not None and rate >= pol.swapout_warn_mb_s:
                raise_to("warn", f"the host is swapping out {rate:.0f} MB/s")
        free = s.get("free_pct")
        if free is not None and pol.free_warn_pct is not None and free < pol.free_warn_pct:
            raise_to("warn", f"only {free}% of memory is free")

        app = self._footprint(s)
        if app is not None:
            self.history.append((ops, app, swap))
            if pol.app_stop_mb is not None and app >= pol.app_stop_mb:
                raise_to("stop", f"application resident size {app / GB:.1f} GB is at or above {pol.app_stop_mb / GB:.1f} GB")
            elif pol.app_warn_mb is not None and app >= pol.app_warn_mb:
                raise_to("warn", f"application resident size {app / GB:.1f} GB is above {pol.app_warn_mb / GB:.1f} GB")
        trend = self.trend()
        if (pol.growth_mb_per_op is not None and trend.get("mb_per_op") is not None
                and trend["mb_per_op"] >= pol.growth_mb_per_op):
            raise_to("stop", f"application memory grows {trend['mb_per_op']:.1f} MB per operation "
                             f"(limit {pol.growth_mb_per_op:.1f})")
        if (trend.get("mb_per_op") and pol.app_stop_mb is not None and app is not None
                and trend["mb_per_op"] > 0 and level == "ok"):
            left = (pol.app_stop_mb - app) / trend["mb_per_op"]
            trend["ops_to_ceiling"] = int(left)
        return Verdict(level, reasons, {k: v for k, v in s.items() if k != "t"}, trend)

    def paging_rate(self, s):
        """MB/s swapped out since the previous observation that had paging counters (None without two of them)."""
        if s.get("swapouts") is None or not s.get("page_size") or s.get("t") is None:
            return None
        prev, self.previous = self.previous, s
        if prev is None or s["t"] <= prev["t"] or s["swapouts"] < prev["swapouts"]:
            return None
        return (s["swapouts"] - prev["swapouts"]) * s["page_size"] / 1048576.0 / (s["t"] - prev["t"])

    def trend(self):
        """Footprint growth per operation over the last `window` observations that saw operations advance."""
        rows = self.history[-self.policy.window:] if self.policy else self.history[-6:]
        if len(rows) < 2 or rows[-1][0] == rows[0][0]:
            return {}
        d_ops, d_mb = rows[-1][0] - rows[0][0], rows[-1][1] - rows[0][1]
        return dict(mb_per_op=d_mb / d_ops, window_ops=d_ops, window_mb=d_mb)


# ---- the recycle protocol: a verifier, never an actuator ----
def recycle_blockers(authorized, lease_held, project_matches, checkpoint):
    """Why a controlled application recycle may NOT happen yet (empty list: every precondition holds). This module
    never quits or launches an application: the production harness that owns the app does that, and only when
    this list is empty. `checkpoint` is the journal's last checkpoint record."""
    blockers = []
    if not authorized:
        blockers.append("the director has not authorized a recycle")
    if not lease_held:
        blockers.append("the project lease is not held by this session")
    if not project_matches:
        blockers.append("the open project is not the one this build owns")
    if not checkpoint:
        blockers.append("no verified checkpoint was recorded")
    elif not checkpoint.get("verified"):
        blockers.append("the last checkpoint was not verified against a timeline readback")
    elif not checkpoint.get("saved"):
        blockers.append("the last verified checkpoint was not saved to disk")
    return blockers


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--interval", type=float, default=2.0,
                    help="seconds between the two samples that measure active paging (0: one sample, no rate)")
    a = ap.parse_args(argv)
    gate = MemoryGate()
    if a.interval > 0:
        gate.observe()
        time.sleep(a.interval)
    v = gate.observe()
    print(json.dumps(v.as_dict(), indent=1) if a.json else str(v))
    return 0 if v.ok else EXIT_PAUSED


if __name__ == "__main__":
    sys.exit(main())
