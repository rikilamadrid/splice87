#!/usr/bin/env python3
"""Keep the display and the user session awake for the length of one Adobe operation, and read the display state.

Display sleep once turned an After Effects readiness probe that normally answers in seconds into a 61 s reply: the
probe timed out at 30 s and left an operation lease that could not be released. Every Adobe operation (readiness
probe included) and every live native build now holds a macOS power assertion:

    caffeinate -d -i -u -w <pid>     display awake (-d), no idle sleep (-i), user active (-u: also wakes a display
                                     that has already slept), released when <pid> exits (-w), so an operation that
                                     crashes can never leave the assertion behind.

Read only otherwise: it never changes power settings (pmset) and never touches an application.

    python3 scripts/power_assertion.py            # print the display state: awake | asleep | unknown
"""
import contextlib
import os
import re
import subprocess
import sys
import time
from pathlib import Path

CAFFEINATE = "/usr/bin/caffeinate"
FLAGS = ("-d", "-i", "-u")


def _read(cmd, timeout=5):
    """stdout of a read-only command through Popen (never subprocess.run, which transports may be watching)."""
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    except OSError:
        return ""
    try:
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        p.communicate()
        return ""
    return out or ""


def parse_display(framebuffers, wrangler=""):
    """awake | asleep | unknown from `ioreg -r -c IOMobileFramebuffer -d 1` (Apple silicon: CurrentPowerState 0 is
    off) and, failing that, `ioreg -n IODisplayWrangler -r -d 1` (Intel: 4 is on)."""
    states = [int(s) for s in re.findall(r'"CurrentPowerState"\s*=\s*(\d+)', framebuffers or "")]
    if states:
        return "awake" if any(s > 0 for s in states) else "asleep"
    states = [int(s) for s in re.findall(r'"CurrentPowerState"\s*=\s*(\d+)', wrangler or "")]
    if states:
        return "awake" if max(states) >= 4 else "asleep"
    return "unknown"


def display_state(read=_read):
    if sys.platform != "darwin":
        return "unknown"
    fb = read(["ioreg", "-r", "-c", "IOMobileFramebuffer", "-d", "1"])
    return parse_display(fb, "" if fb.strip() else read(["ioreg", "-n", "IODisplayWrangler", "-r", "-d", "1"]))


def wait_awake(limit_s=10.0, state=display_state, sleep=time.sleep, clock=time.monotonic):
    """After the assertion is taken, wait (bounded) for a sleeping display to report awake. Returns
    {'before', 'after', 'waited_s'}; never raises: an unknown or still-asleep display is reported, not hidden."""
    before = state()
    after, t0 = before, clock()
    while after == "asleep" and clock() - t0 < limit_s:
        sleep(0.5)
        after = state()
    return {"before": before, "after": after, "waited_s": round(clock() - t0, 1)}


def _enabled():
    """No assertion in unit tests (they never touch the real machine) or where caffeinate does not exist."""
    if sys.platform != "darwin" or not Path(CAFFEINATE).exists():
        return False
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import splice_home
    return not splice_home.under_test()


@contextlib.contextmanager
def held(pid=None, enabled=None):
    """Hold `caffeinate -d -i -u -w pid` (default: this process) for a with-block. Yields a record for the lease:
    {'assertion': 'caffeinate -d -i -u', 'pid': <caffeinate pid>, 'for_pid': pid} or {'assertion': None, 'why': ...}.
    The caffeinate process is this process's own child; it is stopped at the end, and exits by itself if this
    process dies first."""
    pid = int(pid or os.getpid())
    if enabled is None:
        enabled = _enabled()
    if not enabled:
        yield {"assertion": None, "why": "not available here (not macOS, no caffeinate, or a unit test)"}
        return
    try:
        proc = subprocess.Popen([CAFFEINATE, *FLAGS, "-w", str(pid)], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        yield {"assertion": None, "why": "caffeinate could not start: %s" % exc}
        return
    try:
        yield {"assertion": "caffeinate " + " ".join(FLAGS), "pid": proc.pid, "for_pid": pid}
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


if __name__ == "__main__":
    print(display_state())
