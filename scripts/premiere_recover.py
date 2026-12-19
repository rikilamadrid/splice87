#!/usr/bin/env python3
"""Bounded Premiere connector recovery: diagnose, wait boundedly, and say exactly what a human must press.

  premiere_recover.py [--project ROOT] [--attempts 5] [--step 60] [--json]
  premiere_recover.py --project ROOT --after-restart     verify a relaunched Premiere and its production project

Never sends the request that timed out, never sends a mutation, never kills or signals a process, never
quits Premiere (a quit with unsaved work must be the director's click). Every probe is capped at 60 s.

Steps
 1. Process: is Premiere running; CPU over 5 s (processing vs idle) and resident size.
 2. Outstanding request: the busy marker premiere_client leaves after a timeout (tool, age).
 3. Panel: get_status (answered by the panel/agent, not the engine).
 4. Engine: get_project_info, read-only (≈3 s when healthy).
 5. If the engine does not answer: re-probe only the engine, `--attempts` times, `--step` s apart.
    CPU busy -> "processing" (a long call such as refresh_media is still running: waiting is right);
    CPU idle -> "stuck".
 6. Still stuck: exit 4 with the exact manual steps. Exit 0 = healthy (marker cleared), 3 = Premiere not running,
    5 = panel not connected.
Root cause and history: references/premiere.md "Busy scripting engine".
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import premiere_client as prc  # noqa: E402

CAP = 60.0
MANUAL = (
    "MANUAL STEP (Premiere is idle but its scripting engine does not answer):\n"
    "  1. In Premiere, find the 'Premiere Connector' panel (top-left panel group, tab 'Premiere Connector'; if hidden:\n"
    "     Window > Extensions > Premiere Connector). Press its 'Reconnect' button (top-right of that panel, beside the\n"
    "     title). Then run: premiere_recover.py --project ROOT\n"
    "  2. Only if that does not help: Premiere Pro > Quit Premiere Pro (Cmd-Q in Premiere). If it asks to save changes\n"
    "     to the project, press 'Save' (keeps every change; the engine being stuck does not affect the UI's save).\n"
    "     Do not press 'Locate' in any Link Media dialog. Then relaunch Premiere and run:\n"
    "     premiere_recover.py --project ROOT --after-restart")


def premiere_pid():
    out = subprocess.run(["/bin/ps", "-axo", "pid=,comm="], capture_output=True, text=True).stdout
    for line in out.splitlines():
        pid, _, comm = line.strip().partition(" ")
        if "/Contents/MacOS/Adobe Premiere Pro" in comm:
            return int(pid)
    return None


def cpu_rss(pid, seconds=5.0):
    samples = []
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        o = subprocess.run(["/bin/ps", "-o", "%cpu=,rss=", "-p", str(pid)], capture_output=True, text=True).stdout.split()
        if len(o) == 2:
            samples.append((float(o[0]), int(o[1])))
        time.sleep(1.0)
    if not samples:
        return None, None
    return round(sum(c for c, _ in samples) / len(samples), 1), round(samples[-1][1] / 1048576, 2)


def call_once(project, tool, args=None, secs=CAP):
    """One bounded call in its own client session; (ok, text|error)."""
    try:
        with prc.open_client(project, timeout=min(secs, CAP)) as c:
            c._probing = True            # a diagnosis probe never gates on, or marks, the busy state
            r = c.call(tool, args or {}, timeout=min(secs, CAP))
            return (not r["is_error"]), r["text"]
    except prc.ClientError as e:
        return False, f"[{e.code}] {e}"


def diagnose(project, attempts, step):
    rep = {"premiere_pid": premiere_pid(), "steps": []}
    simulated = prc.simulated_connector()
    if not rep["premiere_pid"] and not simulated:
        rep["verdict"] = "not-running"
        return rep, 3
    rep["cpu_pct"], rep["rss_gb"] = cpu_rss(rep["premiere_pid"]) if rep["premiere_pid"] else (None, None)
    m = prc.busy_marker()
    rep["outstanding"] = ({"tool": m["tool"], "age_s": int(time.time() - m["since"])} if m else None)
    ok, text = call_once(project, "get_status", secs=CAP)
    rep["panel_connected"] = ok and prc.is_connected(text)
    rep["steps"].append({"probe": "get_status", "ok": rep["panel_connected"]})
    if not rep["panel_connected"]:
        rep["verdict"] = "panel-not-connected"
        rep["manual"] = MANUAL
        return rep, 5
    for i in range(max(1, attempts)):
        t0 = time.monotonic()
        ok, text = call_once(project, prc.ENGINE_PROBE, secs=CAP)
        rep["steps"].append({"probe": prc.ENGINE_PROBE, "ok": ok, "s": round(time.monotonic() - t0, 1)})
        if ok:
            prc.clear_busy()
            try:
                rep["project"] = json.loads(text).get("name")
            except (ValueError, AttributeError):
                rep["project"] = None
            rep["verdict"] = "healthy"
            return rep, 0
        cpu, _ = cpu_rss(rep["premiere_pid"], 3.0) if rep["premiere_pid"] else (None, None)
        rep["steps"][-1]["cpu_pct"] = cpu
        if i + 1 < attempts:
            time.sleep(min(step, CAP))
    cpu = rep["steps"][-1].get("cpu_pct") or 0
    rep["verdict"] = "processing" if cpu >= 50 else "stuck"
    rep["manual"] = MANUAL
    return rep, 4


def after_restart(project):
    rep = {"premiere_pid": premiere_pid(), "steps": []}
    if not rep["premiere_pid"]:
        return {"verdict": "not-running", "hint": "open -a 'Adobe Premiere Pro 2026' first"}, 3
    for i in range(3):                    # the panel needs a few seconds (once about a minute) after launch
        ok, text = call_once(project, "get_status", secs=CAP)
        if ok and prc.is_connected(text):
            break
        time.sleep(20)
    else:
        return {**rep, "verdict": "panel-not-connected", "manual": MANUAL}, 5
    ok, text = call_once(project, prc.ENGINE_PROBE, secs=CAP)
    rep["steps"].append({"probe": prc.ENGINE_PROBE, "ok": ok})
    if not ok:
        return {**rep, "verdict": "stuck", "manual": MANUAL}, 4
    prc.clear_busy()
    name = None
    try:
        name = json.loads(text).get("name")
    except (ValueError, AttributeError):
        pass
    want = None
    if project:
        prj = sorted(Path(project).glob("*.prproj"))
        want = prj[0] if len(prj) == 1 else None
    rep["project"] = name
    if want and name != want.name:
        rep["verdict"] = "healthy-project-not-open"
        rep["next"] = f"open the production project: premiere_client.py call open_project '{{\"path\": \"{want}\"}}'"
        return rep, 0
    rep["verdict"] = "healthy"
    return rep, 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--project")
    p.add_argument("--attempts", type=int, default=5)
    p.add_argument("--step", type=float, default=60.0)
    p.add_argument("--after-restart", action="store_true")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    rep, code = after_restart(a.project) if a.after_restart else diagnose(a.project, a.attempts, a.step)
    if a.json:
        print(json.dumps(rep, indent=1))
    else:
        manual = rep.pop("manual", None)
        print(json.dumps(rep, indent=1))
        if manual:
            print(manual.replace("ROOT", a.project or "ROOT"))
    return code


if __name__ == "__main__":
    sys.exit(main())
