#!/usr/bin/env python3
"""Scratch tests for scripts/session.py. Standard library only.

Run from inside a Claude Code or Codex session (the script identifies the caller by
its harness process, so a plain terminal cannot take leases):

    python3 tests/test_session.py [--scratch DIR] [--keep] [--script PATH] [--real-log FILE]

--script tests another copy of session.py (a candidate, before it replaces the
installed one). --real-log FILE runs r2h, which replays the first three lines of a real project's
.film-editor/handoffs.jsonl (claim, handoff with agents, release); it is skipped
otherwise. r1c reads FILM_EDITOR_HOME's real environments.json if there is one.

Every case uses its own FILM_EDITOR_HOME and project folder under the scratch
directory. Nothing outside it is written: not ~/.film-editor, not any real project.
Other sessions are simulated with a live `sleep` process (alive, start time
recorded), a pid that does not exist (dead), or a live pid with a wrong start time
(pid reused).
"""
import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

# Nothing below runs at import: discovery imports every test module before running any, so argv
# parsing, the scratch home and the session.py import happen in configure(), called by main() or
# by setUpModule() under `python3 -m unittest discover -s tests`.
REAL_HOME = ARGS = SCRIPT = SCRATCH = S = ME = REAL_BEFORE = None
_SAVED_HOME = None


def parser():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scratch")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("-k", help="run only cases whose name contains this")
    ap.add_argument("--script", help="session.py to test (default: the skill's own)")
    ap.add_argument("--real-log", help="a real project's .film-editor/handoffs.jsonl for r2h (read only); r2h is skipped without it")
    return ap


def configure(argv=None):
    """Parse options, make the scratch home, import session.py. Returns False when no harness process is found."""
    global REAL_HOME, ARGS, SCRIPT, SCRATCH, S, ME, REAL_BEFORE, _SAVED_HOME
    REAL_HOME = Path(os.environ.get("FILM_EDITOR_HOME") or os.environ.get("SPLICE87_HOME") or
                     (Path.home() / ".splice87" if (Path.home() / ".splice87").exists() else Path.home() / ".film-editor"))
    ARGS = parser().parse_args(argv)
    SCRIPT = Path(ARGS.script).resolve() if ARGS.script else Path(__file__).resolve().parents[1] / "scripts" / "session.py"
    SCRATCH = Path(ARGS.scratch or tempfile.mkdtemp(prefix="film-editor-session-tests-")).resolve()
    SCRATCH.mkdir(parents=True, exist_ok=True)
    assert not str(SCRATCH).startswith(str(REAL_HOME)), "scratch must not be inside the real data home"
    _SAVED_HOME = os.environ.get("FILM_EDITOR_HOME")
    os.environ["FILM_EDITOR_HOME"] = str(SCRATCH / "_import-home")
    spec = importlib.util.spec_from_file_location("session", SCRIPT)
    S = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(S)
    ME = S.environment()
    REAL_BEFORE = real_snapshot()
    return bool(ME["pid"])


def unconfigure():
    """Stop simulated sessions and put FILM_EDITOR_HOME back. Returns True when the real shared files are untouched."""
    for p in SLEEPERS:
        p.kill()
    SLEEPERS.clear()
    untouched = real_snapshot() == REAL_BEFORE
    if _SAVED_HOME is None:
        os.environ.pop("FILM_EDITOR_HOME", None)
    else:
        os.environ["FILM_EDITOR_HOME"] = _SAVED_HOME
    return untouched


def real_snapshot():
    """The real shared files: the suite must leave them exactly as found.

    A live Premiere holder in another session legitimately refreshes `heartbeat_at` and `claimed_at` and rewrites the
    unchanged generation counter while the suite runs. So the real lease is compared by everything except those two
    timestamps (any change of holder, generation, project or note still fails), the generation counter by its bytes,
    and every other file by size and mtime."""
    out = {}
    for n in ("environments.json", "premiere-lease.json", "premiere-lease.json.generation", "outstanding.json"):
        path = REAL_HOME / n
        try:
            if n == "premiere-lease.json":
                raw = path.read_bytes()
                try:
                    data = json.loads(raw)
                except ValueError:
                    out[n] = ("unparseable", raw)
                    continue
                if isinstance(data, dict):
                    data.pop("heartbeat_at", None)
                    data.pop("claimed_at", None)
                out[n] = ("lease", json.dumps(data, sort_keys=True))
            elif n == "premiere-lease.json.generation":
                out[n] = ("bytes", path.read_bytes())
            else:
                st = path.stat()
                out[n] = (st.st_size, st.st_mtime_ns)
        except OSError:
            out[n] = None
    return out


SLEEPERS = []
COUNTER = [0]


def sleeper():
    p = subprocess.Popen(["sleep", "900"])
    SLEEPERS.append(p)
    for _ in range(50):
        info = S.proc(p.pid)
        if info:
            break
        time.sleep(0.05)
    return {"harness": "claude-code", "config_dir": "~/.claude-other", "account": "0ther0account",
            "pid": p.pid, "pid_started": info[1], "harness_overridden": False}


def dead():
    pid = 99990
    while S.exists(pid):
        pid -= 1
    return {"harness": "claude-code", "config_dir": "~/.claude-other", "account": "0123456789ab",
            "pid": pid, "pid_started": "Thu Nov 26 09:44:43 2026", "harness_overridden": False}


def reused():
    h = sleeper()
    h["pid_started"] = "Mon Jan  1 00:00:00 2001"
    return h


def fresh(authorise=True, name="proj"):
    COUNTER[0] += 1
    base = SCRATCH / f"case{COUNTER[0]:02d}"
    home, proj = base / "home", base / name
    proj.mkdir(parents=True)
    (proj / "CLAUDE.md").write_text("# scratch project\n")
    home.mkdir(parents=True)
    if authorise:
        rc, out = run(home, "authorise", "--label", "test env", "--basis", "scratch test, not the director")
        assert rc == 0, out
    return home, proj


def run(home, *args, env=None, harness=None):
    e = {**os.environ, "FILM_EDITOR_HOME": str(home),
         # link renders the connector adapters from these; the files need not exist for the lease cases
         "FILM_EDITOR_CONNECTOR_NODE": "/opt/test/bin/node", "FILM_EDITOR_CONNECTOR_SERVER": "/opt/test/prmcp/dist/server.js",
         **(env or {})}
    cmd = [sys.executable, str(SCRIPT)] + (["--harness", harness] if harness else []) + list(args)
    p = subprocess.run(cmd, capture_output=True, text=True, env=e, timeout=120)
    return p.returncode, p.stdout + p.stderr


def lease(proj, holder, generation=None, name="lease.json", project=None):
    body = {"holder": holder, "project": str(project or proj), "claimed_at": "2026-11-26T12:00:00+01:00", "note": "sim"}
    if generation is not None:
        body["generation"] = generation
    path = (proj / ".film-editor" / name) if name == "lease.json" else name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body))


def log(proj, **ev):
    path = proj / ".film-editor" / "handoffs.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps({"at": "2026-11-26T11:59:27+01:00", **ev}) + "\n")


def logged(proj):
    path = proj / ".film-editor" / "handoffs.jsonl"
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()] if path.exists() else []


def has(out, *texts):
    for t in texts:
        assert t in out, f"expected {t!r} in:\n{out}"


def lacks(out, *texts):
    for t in texts:
        assert t not in out, f"did not expect {t!r} in:\n{out}"


CASES = []


class Skip(Exception):
    pass


def case(fn):
    CASES.append(fn)
    return fn


# ---------------------------------------------------------------- the original 18 (review S1-S5, B1, M9)

@case
def t01_unregistered_status_blocks():
    home, proj = fresh(authorise=False)
    rc, out = run(home, "status", "--project", str(proj))
    assert rc == 2
    has(out, "not-registered", "not in the register")


@case
def t02_authorise_needs_basis():
    home, _ = fresh(authorise=False)
    rc, out = run(home, "authorise", "--label", "x", "--basis", "yes")
    assert rc == 1
    has(out, "--basis must quote")


@case
def t03_authorise_records_who_not_ricardo():
    home, proj = fresh()
    e = json.loads((home / "environments.json").read_text())["environments"][0]
    assert "authorised_by" not in e and e["recorded_by"].endswith(f"(pid {ME['pid']})"), e
    rc, out = run(home, "status", "--project", str(proj))
    has(out, "authorised  : authorised")


@case
def t04_claim_unauthorised_blocked():
    home, proj = fresh(authorise=False)
    rc, out = run(home, "claim", "--project", str(proj))
    assert rc == 2 and not (proj / ".film-editor" / "lease.json").exists()
    has(out, "BLOCKED: environment is not-registered")


@case
def t05_claim_free():
    home, proj = fresh()
    rc, out = run(home, "claim", "--project", str(proj))
    assert rc == 0, out
    l = json.loads((proj / ".film-editor" / "lease.json").read_text())
    assert l["holder"]["pid"] == ME["pid"] and l["generation"] == 1
    rc, out = run(home, "status", "--project", str(proj))
    has(out, "project lease: mine")


@case
def t06_lease_held_by_live_other():
    home, proj = fresh()
    lease(proj, sleeper())
    rc, out = run(home, "status", "--project", str(proj))
    assert rc == 2
    has(out, "project lease: held", "held by a live session")
    rc, out = run(home, "claim", "--project", str(proj))
    assert rc == 2
    has(out, "BLOCKED: lease.json is held")


@case
def t07_stale_dead_pid_takeover_logged():
    home, proj = fresh()
    lease(proj, dead())
    rc, out = run(home, "status", "--project", str(proj))
    has(out, "project lease: stale")
    rc, out = run(home, "claim", "--project", str(proj))
    assert rc == 0, out
    has(out, "took over a stale lease.json", "no longer exists")
    assert any(e["event"] == "takeover-stale" for e in logged(proj))


@case
def t08_stale_reused_pid():
    home, proj = fresh()
    lease(proj, reused())
    rc, out = run(home, "status", "--project", str(proj))
    has(out, "project lease: stale")


@case
def t09_locale_and_timezone_do_not_make_live_lease_stale():
    home, proj = fresh()
    lease(proj, sleeper())
    rc, out = run(home, "status", "--project", str(proj), env={"LC_ALL": "es_ES.UTF-8", "LC_TIME": "es_ES.UTF-8", "TZ": "Asia/Tokyo"})
    has(out, "project lease: held")


@case
def t10_release_refuses_other_live_lease():
    home, proj = fresh()
    lease(proj, sleeper())
    rc, out = run(home, "release", "--project", str(proj))
    assert rc == 2 and (proj / ".film-editor" / "lease.json").exists()
    has(out, "BLOCKED: held by another live session")


@case
def t11_release_leaves_stale_lease():
    home, proj = fresh()
    lease(proj, dead())
    rc, out = run(home, "release", "--project", str(proj))
    assert (proj / ".film-editor" / "lease.json").exists()
    has(out, "left in place")


@case
def t12_account_changed_blocks():
    home, proj = fresh(authorise=False)
    cfg = home.parent / "cfg"
    cfg.mkdir()
    (cfg / ".claude.json").write_text(json.dumps({"oauthAccount": {"accountUuid": "account-A"}}))
    env = {"CLAUDE_CONFIG_DIR": str(cfg)}
    rc, out = run(home, "authorise", "--label", "cfg", "--basis", "scratch test basis", env=env, harness="claude-code")
    assert rc == 0, out
    rc, out = run(home, "status", "--project", str(proj), env=env, harness="claude-code")
    has(out, "authorised  : authorised")
    (cfg / ".claude.json").write_text(json.dumps({"oauthAccount": {"accountUuid": "account-B"}}))
    rc, out = run(home, "status", "--project", str(proj), env=env, harness="claude-code")
    assert rc == 2
    has(out, "account-changed")
    rc, out = run(home, "claim", "--project", str(proj), env=env, harness="claude-code")
    assert rc == 2


@case
def t13_account_unreadable_after_known_blocks():
    home, proj = fresh(authorise=False)
    cfg = home.parent / "cfg"
    cfg.mkdir()
    (cfg / ".claude.json").write_text(json.dumps({"oauthAccount": {"accountUuid": "account-A"}}))
    env = {"CLAUDE_CONFIG_DIR": str(cfg)}
    run(home, "authorise", "--label", "cfg", "--basis", "scratch test basis", env=env, harness="claude-code")
    (cfg / ".claude.json").unlink()
    rc, out = run(home, "status", "--project", str(proj), env=env, harness="claude-code")
    has(out, "account-changed")


@case
def t14_handoff_requires_acknowledge():
    home, proj = fresh()
    run(home, "claim", "--project", str(proj))
    rc, out = run(home, "handoff", "--project", str(proj), "--to", "x", "--continuations", "a cron job", "--agents", "none")
    assert rc == 2 and (proj / ".film-editor" / "lease.json").exists()
    has(out, "pass --acknowledge", "--continuations is for anything that can outlive it")


@case
def t15_continuations_block_claim_until_cleared():
    home, proj = fresh()
    run(home, "claim", "--project", str(proj))
    rc, out = run(home, "handoff", "--project", str(proj), "--to", "x", "--continuations", "wake-up at 15:00",
                  "--agents", "none", "--acknowledge")
    assert rc == 0, out
    rc, out = run(home, "status", "--project", str(proj))
    assert rc == 2
    has(out, "continuations: wake-up at 15:00")
    rc, out = run(home, "claim", "--project", str(proj), "--premiere")
    assert rc == 2
    has(out, "BLOCKED: handoffs left work running")
    rc, out = run(home, "claim", "--project", str(proj), "--outstanding-cleared")
    assert rc == 0, out
    assert logged(proj)[-1]["event"] == "outstanding-cleared"
    rc, out = run(home, "status", "--project", str(proj))
    lacks(out, "a handoff left this running")


@case
def t16_project_dir_refuses_footage_and_plain_folders():
    home, proj = fresh()
    foot = proj / "01 - Footage"
    foot.mkdir()
    (foot / "CLAUDE.md").write_text("x")
    rc, out = run(home, "status", "--project", str(foot))
    assert rc == 1 and "footage folder" in out
    plain = proj.parent / "plain"
    plain.mkdir()
    rc, out = run(home, "claim", "--project", str(plain))
    assert rc == 1 and not (plain / ".film-editor").exists()
    started = proj.parent / "started"                        # what `splice.py start` writes: no .prproj, no CLAUDE.md
    (started / "editing").mkdir(parents=True)
    (started / "editing" / "brief.json").write_text("{}")
    rc, out = run(home, "status", "--project", str(started))
    assert "not a film project root" not in out, out


@case
def t17_release_premiere_of_other_project():
    home, proj = fresh()
    lease(proj, sleeper(), name=home / "premiere-lease.json", project="/elsewhere/Other Film")
    rc, out = run(home, "release", "--project", str(proj), "--premiere")
    assert rc == 2 and (home / "premiere-lease.json").exists()
    has(out, "belongs to another project")


@case
def t18_premiere_claim_needs_deny_list_then_works():
    home, proj = fresh(authorise=False)
    cfg = home.parent / "cfg"          # a profile with no settings.json, so no user-level deny list
    cfg.mkdir()
    (cfg / ".claude.json").write_text(json.dumps({"oauthAccount": {"accountUuid": "account-A"}}))
    env = {"CLAUDE_CONFIG_DIR": str(cfg)}
    run(home, "authorise", "--label", "cfg", "--basis", "scratch test basis", env=env, harness="claude-code")
    rc, out = run(home, "claim", "--project", str(proj), "--premiere", env=env, harness="claude-code")
    assert rc == 2 and not (home / "premiere-lease.json").exists()
    has(out, "denied connector tools are not configured")
    rc, out = run(home, "link", "--project", str(proj))
    assert rc == 0, out
    if S.port_owner(ME)["state"] not in ("none", "mine"):
        print("    (port 8095 belongs to another session here: Premiere success path skipped)")
        return
    rc, out = run(home, "claim", "--project", str(proj), "--premiere", env=env, harness="claude-code")
    assert rc == 0, out
    has(out, "+ premiere (generation 1)")
    rc, out = run(home, "check", "--project", str(proj), "--premiere", env=env, harness="claude-code")
    assert rc == 0, out
    run(home, "release", "--project", str(proj), "--premiere", env=env, harness="claude-code")
    rc, out = run(home, "check", "--project", str(proj), "--premiere", env=env, harness="claude-code")
    assert rc == 2
    has(out, "ok: you hold the project lease", "NOT HELD: the premiere lease is free")


# ---------------------------------------------------------------- requirement 1: standing authorisation

@case
def r1a_standing_authorisation_not_reasked():
    home, proj = fresh()
    before = (home / "environments.json").read_bytes()
    for _ in range(2):
        rc, out = run(home, "status", "--project", str(proj))
        expected = ("authorised-unverifiable" if ME["account"] == "unknown" else
                    "standing authorisation, do not ask again")
        has(out, expected)
        lacks(out, "ask the director, then record")
    rc, out = run(home, "authorise", "--label", "again", "--basis", "asked again by mistake")
    assert rc == 0
    has(out, "already authorised")
    assert (home / "environments.json").read_bytes() == before


@case
def r1b_new_scope_replaces_and_keeps_previous():
    home, proj = fresh()
    rc, out = run(home, "authorise", "--label", "wider", "--basis", "scratch test, wider", "--scope", "all film work")
    assert rc == 0 and "recorded" in out
    e = json.loads((home / "environments.json").read_text())["environments"]
    assert len(e) == 1 and e[0]["scope"] == "all film work" and e[0]["replaces"]["label"] == "test env"


@case
def r1c_real_register_format_still_authorises():
    if not (REAL_HOME / "environments.json").exists():
        raise Skip("no real environments.json in this FILM_EDITOR_HOME")
    home, proj = fresh(authorise=False)
    shutil.copy(REAL_HOME / "environments.json", home / "environments.json")
    entry = next((e for e in json.loads((home / "environments.json").read_text())["environments"]
                  if (e["harness"], e["config_dir"]) == (ME["harness"], ME["config_dir"])), None)
    rc, out = run(home, "status", "--project", str(proj))
    if not entry:
        has(out, "not-registered")
        print("    (this environment is not in the real register: checked that the file loads)")
        return
    expected = ("authorised  : authorised-unverifiable" if entry.get("account", "unknown") == "unknown" else
                "authorised  : authorised — standing")
    has(out, expected, entry["label"])
    rc, out = run(home, "authorise", "--label", "dup", "--basis", "scratch duplicate", "--scope", entry["scope"])
    has(out, "already authorised")
    assert (home / "environments.json").read_bytes() == (REAL_HOME / "environments.json").read_bytes()


@case
def r1d_config_dir_trailing_slash_is_same_environment():
    home, proj = fresh(authorise=False)
    cfg = home.parent / "cfg"
    cfg.mkdir()
    (cfg / ".claude.json").write_text(json.dumps({"oauthAccount": {"accountUuid": "account-A"}}))
    run(home, "authorise", "--label", "cfg", "--basis", "scratch test basis", env={"CLAUDE_CONFIG_DIR": str(cfg)}, harness="claude-code")
    rc, out = run(home, "status", "--project", str(proj), env={"CLAUDE_CONFIG_DIR": str(cfg) + "/"}, harness="claude-code")
    has(out, "authorised  : authorised — standing")


@case
def r1e_half_written_state_file_is_retried_not_account_changed():
    home, proj = fresh(authorise=False)
    cfg = home.parent / "cfg"
    cfg.mkdir()
    good = json.dumps({"oauthAccount": {"accountUuid": "account-A"}})
    (cfg / ".claude.json").write_text(good)
    env = {"CLAUDE_CONFIG_DIR": str(cfg)}
    run(home, "authorise", "--label", "cfg", "--basis", "scratch test basis", env=env, harness="claude-code")
    (cfg / ".claude.json").write_text(good[:20])
    threading.Timer(0.3, lambda: (cfg / ".claude.json").write_text(good)).start()
    rc, out = run(home, "status", "--project", str(proj), env=env, harness="claude-code")
    has(out, "authorised  : authorised — standing")


# ---------------------------------------------------------------- requirement 2: in-process agents vs continuations

@case
def r2a_agents_cleared_when_outgoing_pid_dead():
    home, proj = fresh()
    d = dead()
    log(proj, event="handoff", format=2, **{"from": d}, to="any", continuations="none", agents="two research sub-agents", note="")
    rc, out = run(home, "status", "--project", str(proj))
    lacks(out, "a handoff left this running")
    has(out, "treated as stopped", "no longer exists")
    lacks(out, "older handoff record")
    rc, out = run(home, "claim", "--project", str(proj))
    assert rc == 0, out
    ev = [e for e in logged(proj) if e["event"] == "agents-cleared"]
    assert ev and "no longer exists" in ev[0]["reason"] and ev[0]["by"]["pid"] == ME["pid"]
    rc, out = run(home, "status", "--project", str(proj))
    lacks(out, "treated as stopped")


@case
def r2b_old_format_record_read_as_in_process():
    home, proj = fresh()
    d = dead()
    log(proj, event="claim", lease="lease.json", by=d, note="prep")
    log(proj, event="handoff", **{"from": d}, to="next session, any authorised environment", continuations="none",
        agents="three research agents may still be running or were cut off at the usage limit", note="usage limit")
    log(proj, event="release", lease="lease.json", by=d)
    rc, out = run(home, "status", "--project", str(proj))
    lacks(out, "BLOCKED: a handoff")
    has(out, "older handoff record with a single agents field")
    rc, out = run(home, "claim", "--project", str(proj))
    assert rc == 0, out
    assert logged(proj)[-1]["event"] == "agents-cleared" and logged(proj)[-1]["old_format"] is True


@case
def r2c_agents_block_while_outgoing_alive():
    home, proj = fresh()
    log(proj, event="handoff", format=2, **{"from": sleeper()}, to="any", continuations="none", agents="one sub-agent", note="")
    rc, out = run(home, "status", "--project", str(proj))
    assert rc == 2
    has(out, "agents: one sub-agent", "still running")
    rc, out = run(home, "claim", "--project", str(proj))
    assert rc == 2


@case
def r2d_agents_cleared_when_pid_reused():
    home, proj = fresh()
    log(proj, event="handoff", format=2, **{"from": reused()}, to="any", continuations="none", agents="one sub-agent", note="")
    rc, out = run(home, "status", "--project", str(proj))
    has(out, "treated as stopped", "now belongs to another process")
    rc, out = run(home, "claim", "--project", str(proj))
    assert rc == 0, out


@case
def r2e_continuations_still_block_when_pid_dead():
    home, proj = fresh()
    log(proj, event="handoff", format=2, **{"from": dead()}, to="any", continuations="cloud task nightly-recap",
        agents="one sub-agent", note="")
    rc, out = run(home, "status", "--project", str(proj))
    assert rc == 2
    has(out, "continuations: cloud task nightly-recap", "treated as stopped")
    rc, out = run(home, "claim", "--project", str(proj))
    assert rc == 2
    rc, out = run(home, "claim", "--project", str(proj), "--outstanding-cleared")
    assert rc == 0, out
    ev = logged(proj)[-1]
    assert ev["event"] == "outstanding-cleared" and len(ev["items"]) == 2, ev


@case
def r2f_handoff_by_live_session_records_current_format():
    home, proj = fresh()
    run(home, "claim", "--project", str(proj))
    rc, out = run(home, "handoff", "--project", str(proj), "--to", "codex", "--continuations", "none",
                  "--agents", "a research sub-agent", "--acknowledge")
    assert rc == 0, out
    has(out, "they end when this session exits")
    h = [e for e in logged(proj) if e["event"] == "handoff"][-1]
    assert h["format"] == S.HANDOFF_FORMAT == 3 and h["agents"] == "a research sub-agent"
    rc, out = run(home, "status", "--project", str(proj))       # the outgoing process (us) is still alive
    has(out, "agents: a research sub-agent")


@case
def r2g_no_pid_recorded_fails_closed():
    home, proj = fresh()
    log(proj, event="handoff", format=2, **{"from": {"harness": "codex", "pid": None, "pid_started": None}},
        to="any", continuations="none", agents="one sub-agent", note="")
    rc, out = run(home, "claim", "--project", str(proj))
    assert rc == 2


@case
def r2h_real_handoff_log_replayed():
    if not ARGS.real_log:
        raise Skip("no --real-log: this case replays a real project's handoff log")
    real = Path(ARGS.real_log).expanduser()
    lines = real.read_text().splitlines()[:3]          # claim, handoff with agents, release by another session
    home, proj = fresh()
    (proj / ".film-editor").mkdir()
    (proj / ".film-editor" / "handoffs.jsonl").write_text("\n".join(lines) + "\n")
    frm = json.loads(lines[1])["from"]
    rc, out = run(home, "status", "--project", str(proj))
    if S.gone(frm):
        lacks(out, "BLOCKED: a handoff")
        has(out, "treated as stopped", "older handoff record")
    else:
        has(out, "BLOCKED: a handoff")


# ---------------------------------------------------------------- requirement 3: generations and fencing

@case
def r3a_check_and_generation():
    home, proj = fresh()
    rc, out = run(home, "check", "--project", str(proj))
    assert rc == 2 and "free" in out
    rc, out = run(home, "claim", "--project", str(proj))
    has(out, "generation 1", "check --project")
    assert run(home, "check", "--project", str(proj))[0] == 0
    assert run(home, "check", "--project", str(proj), "--generation", "1")[0] == 0
    rc, out = run(home, "check", "--project", str(proj), "--generation", "7")
    assert rc == 2 and "not 7" in out
    rc, out = run(home, "claim", "--project", str(proj))         # renewal by the holder keeps the generation
    has(out, "generation 1")


@case
def r3b_lost_lease_by_pid_after_takeover():
    home, proj = fresh()
    run(home, "claim", "--project", str(proj))
    other = sleeper()
    lease(proj, other, generation=2)
    log(proj, event="takeover-stale", lease="lease.json", to=other, generation=2)
    log(proj, event="claim", lease="lease.json", by=other, generation=2)
    rc, out = run(home, "status", "--project", str(proj))
    assert rc == 2
    has(out, f"LOST LEASE  : you have lost the lease.json to claude-code · ~/.claude-other · pid {other['pid']} (generation 2",
        "you held generation 1")
    rc, out = run(home, "check", "--project", str(proj))
    assert rc == 2
    has(out, "NOT HELD: you have lost", f"pid {other['pid']}")
    rc, out = run(home, "task", "start", "--project", str(proj), "--id", "x")
    assert rc == 2                                               # a fenced-off session cannot write tasks either


@case
def r3c_resumed_session_in_new_process_uses_generation():
    home, proj = fresh()
    other = sleeper()
    log(proj, event="claim", lease="lease.json", by=dead(), generation=1)
    lease(proj, other, generation=2)
    rc, out = run(home, "status", "--project", str(proj))
    lacks(out, "LOST LEASE")
    rc, out = run(home, "status", "--project", str(proj), "--generation", "1")
    has(out, "LOST LEASE  : you have lost the lease.json to", "you held generation 1")
    rc, out = run(home, "check", "--project", str(proj), "--generation", "1")
    assert rc == 2


@case
def r3d_lost_then_released_still_reported():
    home, proj = fresh()
    run(home, "claim", "--project", str(proj))
    (proj / ".film-editor" / "lease.json").unlink()             # someone else took it and released it
    rc, out = run(home, "check", "--project", str(proj))
    assert rc == 2
    has(out, "has since been taken and released")


@case
def r3e_generation_survives_release_and_takeover():
    home, proj = fresh()
    run(home, "claim", "--project", str(proj))
    run(home, "release", "--project", str(proj))
    rc, out = run(home, "claim", "--project", str(proj))
    has(out, "generation 2")
    lacks(run(home, "status", "--project", str(proj))[1], "LOST LEASE")
    lease(proj, dead(), generation=2)
    rc, out = run(home, "claim", "--project", str(proj))
    has(out, "generation 3")
    (proj / ".film-editor" / "lease.json.generation").unlink()   # counter lost: the log still knows
    run(home, "release", "--project", str(proj))
    rc, out = run(home, "claim", "--project", str(proj))
    has(out, "generation 4")


@case
def r3f_old_lease_without_generation():
    home, proj = fresh()
    other = sleeper()
    lease(proj, other)                                           # a lease written by an older version has no generation field
    rc, out = run(home, "status", "--project", str(proj))
    has(out, "project lease: held", "generation unrecorded")
    lacks(out, "LOST LEASE")
    lease(proj, dead())
    rc, out = run(home, "claim", "--project", str(proj))
    assert rc == 0
    has(out, "generation 1")
    tk = [e for e in logged(proj) if e["event"] == "takeover-stale"][0]
    assert tk["from_generation"] is None and tk["generation"] == 1


@case
def r3g_premiere_lease_other_project_is_not_held():
    home, proj = fresh()
    run(home, "claim", "--project", str(proj))
    lease(proj, ME, generation=4, name=home / "premiere-lease.json", project="/elsewhere/Other Film")
    rc, out = run(home, "check", "--project", str(proj), "--premiere")
    assert rc == 2
    has(out, "for another project")


@case
def r3h_simultaneous_claims_one_winner():
    home, proj = fresh()
    procs = [subprocess.Popen([sys.executable, str(SCRIPT), "claim", "--project", str(proj)], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, env={**os.environ, "FILM_EDITOR_HOME": str(home)})
             for _ in range(6)]
    outs = [p.communicate(timeout=120)[0] for p in procs]
    gens = {json.loads((proj / ".film-editor" / "lease.json").read_text())["generation"]}
    claims = [e for e in logged(proj) if e["event"] == "claim"]
    assert gens == {1} and all(e["generation"] == 1 for e in claims), (claims, outs)
    assert not list((proj / ".film-editor").glob("*.lock"))


# ---------------------------------------------------------------- requirement 4: task ledger

def tasks(proj):
    return json.loads((proj / ".film-editor" / "tasks.json").read_text())["tasks"]


def put_task(proj, tid, owner, status="running", files=("editing/a.md",)):
    path = proj / ".film-editor" / "tasks.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(path.read_text()) if path.exists() else {"tasks": {}}
    data["tasks"][tid] = {"id": tid, "status": status, "owner": owner, "files": list(files), "note": "sim",
                          "started_at": "2026-11-26T12:00:00+01:00", "updated_at": "2026-11-26T12:00:00+01:00", "history": []}
    path.write_text(json.dumps(data))


@case
def r4a_task_needs_lease_and_valid_id():
    home, proj = fresh()
    rc, out = run(home, "task", "start", "--project", str(proj), "--id", "shots")
    assert rc == 2 and "do not hold the project lease" in out
    run(home, "claim", "--project", str(proj))
    rc, out = run(home, "task", "start", "--project", str(proj), "--id", "Bad Id!")
    assert rc == 1


@case
def r4b_task_lifecycle():
    home, proj = fresh()
    run(home, "claim", "--project", str(proj))
    rc, out = run(home, "task", "start", "--project", str(proj), "--id", "shot-catalogue", "--files", "editing/shots.md", "--note", "pass 1")
    assert rc == 0, out
    run(home, "task", "update", "--project", str(proj), "--id", "shot-catalogue", "--files", "editing/shots.md", "editing/b.md", "--note", "pass 2")
    t = tasks(proj)["shot-catalogue"]
    assert t["files"] == ["editing/shots.md", "editing/b.md"] and t["note"] == "pass 2" and t["owner"]["pid"] == ME["pid"]
    rc, out = run(home, "task", "list", "--project", str(proj))
    has(out, "shot-catalogue: running (yours)")
    run(home, "task", "done", "--project", str(proj), "--id", "shot-catalogue")
    assert tasks(proj)["shot-catalogue"]["status"] == "done"
    rc, out = run(home, "status", "--project", str(proj))
    has(out, "tasks       : 1 done")


@case
def r4c_dead_owner_abandoned_reclaimable_then_reclaim():
    home, proj = fresh()
    run(home, "claim", "--project", str(proj))
    put_task(proj, "music-map", dead(), files=("editing/music.md", "analysis/beats.json"))
    rc, out = run(home, "status", "--project", str(proj))
    has(out, "music-map: abandoned — reclaimable", "editing/music.md, analysis/beats.json", "task reclaim --id")
    rc, out = run(home, "task", "update", "--project", str(proj), "--id", "music-map", "--note", "x")
    assert rc == 2
    rc, out = run(home, "task", "start", "--project", str(proj), "--id", "music-map")
    assert rc == 2 and "task reclaim" in out
    rc, out = run(home, "task", "reclaim", "--project", str(proj), "--id", "music-map")
    assert rc == 0, out
    t = tasks(proj)["music-map"]
    assert t["owner"]["pid"] == ME["pid"] and t["status"] == "running" and t["history"][-1]["event"] == "reclaim"
    ev = logged(proj)[-1]
    assert ev["event"] == "task-reclaim" and ev["task"] == "music-map" and ev["files"] == ["editing/music.md", "analysis/beats.json"]


@case
def r4d_reclaim_refused_for_live_owner():
    home, proj = fresh()
    run(home, "claim", "--project", str(proj))
    put_task(proj, "grade", sleeper())
    rc, out = run(home, "task", "reclaim", "--project", str(proj), "--id", "grade")
    assert rc == 2 and "still running" in out
    rc, out = run(home, "task", "update", "--project", str(proj), "--id", "grade", "--note", "mine now")
    assert rc == 2
    put_task(proj, "grade2", sleeper(), status="abandoned")
    rc, out = run(home, "status", "--project", str(proj))
    has(out, "grade: running", "grade2: abandoned (owner still running)")
    assert run(home, "task", "reclaim", "--project", str(proj), "--id", "grade2")[0] == 2


@case
def r4e_reclaim_allowed_for_reused_pid():
    home, proj = fresh()
    run(home, "claim", "--project", str(proj))
    put_task(proj, "titles", reused())
    rc, out = run(home, "task", "reclaim", "--project", str(proj), "--id", "titles")
    assert rc == 0, out


@case
def r4f_handoff_marks_own_tasks_abandoned():
    home, proj = fresh()
    run(home, "claim", "--project", str(proj))
    run(home, "task", "start", "--project", str(proj), "--id", "paper-edit", "--files", "editing/paper.md")
    run(home, "task", "start", "--project", str(proj), "--id", "finished")
    run(home, "task", "done", "--project", str(proj), "--id", "finished")
    rc, out = run(home, "handoff", "--project", str(proj), "--to", "codex", "--continuations", "none", "--agents", "none")
    assert rc == 0, out
    has(out, "Tasks marked abandoned", "paper-edit")
    t = tasks(proj)
    assert t["paper-edit"]["status"] == "abandoned" and t["finished"]["status"] == "done"


@case
def r4g_concurrent_writers():
    home, proj = fresh()
    run(home, "claim", "--project", str(proj))
    run(home, "task", "start", "--project", str(proj), "--id", "shared")
    env = {**os.environ, "FILM_EDITOR_HOME": str(home)}
    cmds = [["task", "start", "--project", str(proj), "--id", f"t-{i}", "--files", f"f{i}"] for i in range(12)]
    cmds += [["task", "update", "--project", str(proj), "--id", "shared", "--files", f"s{i}"] for i in range(12)]
    procs = [subprocess.Popen([sys.executable, str(SCRIPT)] + c, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
             for c in cmds]
    outs = [p.communicate(timeout=180)[0] for p in procs]
    assert all(p.returncode == 0 for p in procs), outs
    t = tasks(proj)
    assert all(f"t-{i}" in t for i in range(12)), sorted(t)
    assert sorted(t["shared"]["files"]) == sorted(f"s{i}" for i in range(12)), t["shared"]["files"]
    leftovers = list((proj / ".film-editor").glob("*.tmp")) + list((proj / ".film-editor").glob("*.lock"))
    assert not leftovers, leftovers


@case
def r4h_lock_left_by_killed_process_is_broken():
    home, proj = fresh()
    run(home, "claim", "--project", str(proj))
    lock = proj / ".film-editor" / "tasks.json.lock"
    lock.write_text("12345\n")
    old = time.time() - 120
    os.utime(lock, (old, old))
    rc, out = run(home, "task", "start", "--project", str(proj), "--id", "after-crash")
    assert rc == 0, out



# ---------------------------------------------------------------- verification 2026-11-26: N1 and N2

def second_project(proj, name="proj2"):
    p2 = proj.parent / name
    p2.mkdir()
    (p2 / "CLAUDE.md").write_text("# scratch project 2\n")
    return p2


@case
def n1a_non_holder_handoff_keeps_earlier_continuations():
    """Verifier case a05: A hands off with a continuation and exits; B (blocked, not holding the lease)
    runs handoff none/none as CLAUDE.md tells it to; C must still be blocked."""
    home, proj = fresh()
    log(proj, event="claim", lease="lease.json", by=dead(), generation=1)
    log(proj, event="handoff", format=3, **{"from": dead()}, to="B", continuations="cron job editing at 03:00",
        agents="none", note="", lease_state="mine")
    log(proj, event="release", lease="lease.json", by=dead(), generation=1)
    rc, out = run(home, "claim", "--project", str(proj))
    assert rc == 2 and "cron job editing at 03:00" in out, out                    # B is blocked
    rc, out = run(home, "handoff", "--project", str(proj), "--to", "C", "--continuations", "none", "--agents", "none")
    assert rc == 0, out                                                           # B may still record its own handoff
    has(out, "you do not hold the project lease", "never replaces", "Still outstanding from earlier handoffs",
        "cron job editing at 03:00")
    assert logged(proj)[-1]["event"] == "handoff" and logged(proj)[-1]["format"] == 3
    rc, out = run(home, "status", "--project", str(proj))                         # C
    assert rc == 2
    has(out, "a handoff left this running: continuations: cron job editing at 03:00")
    rc, out = run(home, "claim", "--project", str(proj))
    assert rc == 2 and not (proj / ".film-editor" / "lease.json").exists(), out
    rc, out = run(home, "claim", "--project", str(proj), "--outstanding-cleared")
    assert rc == 0, out
    assert [e["event"] for e in logged(proj)][-2:] == ["claim", "outstanding-cleared"], logged(proj)[-2:]
    assert any(e["event"] == "outstanding-cleared" and "continuations: cron job editing at 03:00" in e["items"]
               for e in logged(proj))


@case
def n1b_same_bypass_through_the_cli_and_by_repeated_handoffs():
    home, proj = fresh()
    run(home, "claim", "--project", str(proj))
    rc, out = run(home, "handoff", "--project", str(proj), "--to", "x", "--continuations", "wake-up at 15:00",
                  "--agents", "none", "--acknowledge")
    assert rc == 0, out
    for _ in range(2):                                                            # non-holder handoffs, twice
        rc, out = run(home, "handoff", "--project", str(proj), "--to", "y", "--continuations", "none", "--agents", "none")
        assert rc == 0, out
    rc, out = run(home, "handoff", "--project", str(proj), "--to", "z", "--continuations", "a background shell",
                  "--agents", "none", "--acknowledge")
    assert rc == 0, out
    rc, out = run(home, "status", "--project", str(proj))
    has(out, "continuations: wake-up at 15:00", "continuations: a background shell")
    rc, out = run(home, "claim", "--project", str(proj))
    assert rc == 2
    has(out, "wake-up at 15:00", "a background shell")
    rc, out = run(home, "claim", "--project", str(proj), "--outstanding-cleared")
    assert rc == 0, out
    rc, out = run(home, "status", "--project", str(proj))
    lacks(out, "a handoff left this running")


@case
def n1c_handoff_refused_while_another_live_session_holds_the_lease():
    home, proj = fresh()
    log(proj, event="handoff", format=3, **{"from": dead()}, to="x", continuations="loop editing titles",
        agents="none", note="")
    lease(proj, sleeper())
    before = logged(proj)
    rc, out = run(home, "handoff", "--project", str(proj), "--to", "y", "--continuations", "none", "--agents", "none")
    assert rc == 2 and logged(proj) == before, out
    has(out, "not yours to hand off")


@case
def n1d_records_before_format_3_keep_their_old_meaning():
    """Existing logs must read as before the fix: among pre-format-3 records the latest replaces the
    earlier ones. A new (format 3) handoff never replaces them."""
    home, proj = fresh()
    log(proj, event="handoff", format=2, **{"from": dead()}, to="x", continuations="old cron", agents="none", note="")
    log(proj, event="handoff", format=2, **{"from": dead()}, to="y", continuations="none", agents="none", note="")
    rc, out = run(home, "status", "--project", str(proj))
    lacks(out, "old cron", "a handoff left this running")
    log(proj, event="handoff", format=2, **{"from": dead()}, to="x", continuations="old loop", agents="none", note="")
    rc, out = run(home, "handoff", "--project", str(proj), "--to", "y", "--continuations", "none", "--agents", "none")
    assert rc == 0, out
    rc, out = run(home, "claim", "--project", str(proj))
    assert rc == 2 and "old loop" in out, out


@case
def n2a_premiere_claim_blocked_by_continuation_in_other_project():
    """Verification N2: a continuation recorded at handoff in project A blocks `claim --premiere` in B."""
    home, pa = fresh(name="projA")
    pb = second_project(pa, "projB")
    assert run(home, "link", "--project", str(pb))[0] == 0                       # deny list present in B
    run(home, "claim", "--project", str(pa))
    rc, out = run(home, "handoff", "--project", str(pa), "--to", "x", "--continuations",
                  "loop that re-exports the Premiere sequence every 10 min", "--agents", "none", "--acknowledge")
    assert rc == 0, out
    idx = json.loads((home / "outstanding.json").read_text())
    assert str(pa.resolve()) in idx["projects"] and str(pa.resolve()) in idx["known"], idx
    rc, out = run(home, "claim", "--project", str(pb), "--premiere")
    assert rc == 2, out
    has(out, "in another project may still drive Premiere", str(pa.resolve()), "re-exports the Premiere sequence")
    assert not (home / "premiere-lease.json").exists() and not (pb / ".film-editor" / "lease.json").exists()
    rc, out = run(home, "status", "--project", str(pb))
    has(out, "`claim --premiere` is blocked here too", "re-exports the Premiere sequence")
    rc, out = run(home, "claim", "--project", str(pb))                            # project-only work in B is not blocked
    assert rc == 0, out
    run(home, "release", "--project", str(pb))
    rc, out = run(home, "claim", "--project", str(pa), "--outstanding-cleared")   # the director confirmed; A is cleared
    assert rc == 0, out
    assert str(pa.resolve()) not in json.loads((home / "outstanding.json").read_text())["projects"]
    run(home, "release", "--project", str(pa))
    rc, out = run(home, "claim", "--project", str(pb), "--premiere")
    lacks(out, "in another project")
    if rc == 0:
        run(home, "release", "--project", str(pb), "--premiere")
        run(home, "release", "--project", str(pb))
    else:
        has(out, "port 8095")                                                     # the orchestrator's live server
        print("    (port 8095 belongs to another session here: the cleared case was blocked by the port, not by A)")


@case
def n2b_known_project_with_handoff_written_by_an_older_script():
    home, pa = fresh(name="projA")
    pb = second_project(pa, "projB")
    run(home, "link", "--project", str(pb))
    run(home, "claim", "--project", str(pa))                                      # A becomes known to the machine index
    run(home, "release", "--project", str(pa))
    log(pa, event="handoff", format=2, **{"from": dead()}, to="x", continuations="scheduled wake-up that edits titles",
        agents="none", note="")                                                   # not through this script: no index entry
    rc, out = run(home, "claim", "--project", str(pb), "--premiere")
    assert rc == 2, out
    has(out, "in another project", "scheduled wake-up that edits titles")


@case
def n2c_project_named_in_the_premiere_lease_is_checked():
    home, pa = fresh(name="projA")
    pb = second_project(pa, "projB")
    run(home, "link", "--project", str(pb))
    log(pa, event="handoff", format=3, **{"from": dead()}, to="x", continuations="cloud task", agents="none", note="")
    lease(pa, dead(), generation=3, name=home / "premiere-lease.json", project=str(pa.resolve()))
    assert not (home / "outstanding.json").exists()
    rc, out = run(home, "claim", "--project", str(pb), "--premiere")
    assert rc == 2, out
    has(out, "in another project", "cloud task")


@case
def n2d_unreadable_machine_index_fails_closed_and_is_not_overwritten():
    home, pa = fresh(name="projA")
    pb = second_project(pa, "projB")
    run(home, "link", "--project", str(pb))
    (home / "outstanding.json").write_text('{"projects": {"/x": [')
    rc, out = run(home, "claim", "--project", str(pb), "--premiere")
    assert rc == 2, out
    has(out, "cannot be read")
    run(home, "claim", "--project", str(pa))
    rc, out = run(home, "handoff", "--project", str(pa), "--to", "x", "--continuations", "a loop", "--agents", "none",
                  "--acknowledge")
    has(out, "cannot be read; not updated")
    assert (home / "outstanding.json").read_text() == '{"projects": {"/x": ['


@case
def n2f_real_state_guard_ignores_only_a_live_heartbeat():
    global REAL_HOME
    saved, REAL_HOME = REAL_HOME, Path(tempfile.mkdtemp(dir=SCRATCH))
    try:
        lease_file = REAL_HOME / "premiere-lease.json"
        base = {"holder": {"pid": 4242, "start": "x"}, "project": "/p", "claimed_at": "t0",
                "heartbeat_at": "t0", "generation": 7}
        lease_file.write_text(json.dumps(base))
        (REAL_HOME / "outstanding.json").write_text("{}")
        before = real_snapshot()
        lease_file.write_text(json.dumps(dict(base, heartbeat_at="t1")))
        (REAL_HOME / "premiere-lease.json.generation").write_text("7")
        before = real_snapshot()
        lease_file.write_text(json.dumps(dict(base, heartbeat_at="t1", claimed_at="t1")))
        (REAL_HOME / "premiere-lease.json.generation").write_text("7")
        assert real_snapshot() == before, "a live holder's refresh alone must not trip the guard"
        (REAL_HOME / "premiere-lease.json.generation").write_text("8")
        assert real_snapshot() != before, "guard missed a generation counter change"
        (REAL_HOME / "premiere-lease.json.generation").write_text("7")
        for change in ({"generation": 8}, {"holder": {"pid": 1, "start": "y"}}, {"project": "/q"}, {"note": "other"}):
            lease_file.write_text(json.dumps(dict(base, **change)))
            assert real_snapshot() != before, f"guard missed a lease change: {change}"
        lease_file.write_text("{not json")
        assert real_snapshot() != before
        lease_file.write_text(json.dumps(base))
        time.sleep(0.01)
        (REAL_HOME / "outstanding.json").write_text('{"x": 1}')
        assert real_snapshot() != before, "guard missed a change to another shared file"
    finally:
        shutil.rmtree(REAL_HOME, ignore_errors=True)
        REAL_HOME = saved


@case
def n2e_index_entry_for_deleted_project_blocks_until_removed():
    home, pa = fresh(name="projA")
    pb = second_project(pa, "projB")
    run(home, "link", "--project", str(pb))
    (home / "outstanding.json").write_text(json.dumps({"projects": {str(pa.parent / "gone"): [
        {"at": "2026-11-26T12:00:00+01:00", "continuations": "a cron job", "from": "x"}]}, "known": []}))
    rc, out = run(home, "claim", "--project", str(pb), "--premiere")
    assert rc == 2, out
    has(out, "a cron job", "its log cannot be read")


# ---------------------------------------------------------------- run

def main():
    if not configure(sys.argv[1:]):
        sys.exit("run this from inside a Claude Code or Codex session: no harness process found")
    print(f"session.py tests · script {SCRIPT} · scratch {SCRATCH} · caller {ME['harness']} {ME['config_dir']} pid {ME['pid']}")
    passed, failed, skipped = 0, [], []
    for fn in CASES:
        if ARGS.k and ARGS.k not in fn.__name__:
            continue
        try:
            fn()
            passed += 1
            print(f"PASS {fn.__name__}")
        except Skip as why:
            skipped.append(fn.__name__)
            print(f"SKIP {fn.__name__} ({why})")
        except Exception:
            failed.append(fn.__name__)
            print(f"FAIL {fn.__name__}\n{traceback.format_exc()}")
    real_untouched = unconfigure()
    if not real_untouched:
        print(f"REAL FILES CHANGED during the run (by this suite or by a live session): {REAL_BEFORE} -> {real_snapshot()}")
    print(f"\n{passed} passed, {len(failed)} failed, {len(skipped)} skipped" + (f": {', '.join(failed)}" if failed else ""))
    if not ARGS.keep and not failed:
        shutil.rmtree(SCRATCH, ignore_errors=True)
    return 1 if failed or not real_untouched else 0



# ---------------------------------------------------------------- unittest discovery

def setUpModule():
    import unittest
    if not configure([]):
        unconfigure()
        shutil.rmtree(SCRATCH, ignore_errors=True)
        raise unittest.SkipTest("session.py tests need a Claude Code or Codex session: no harness process found")


def tearDownModule():
    untouched = unconfigure()
    assert untouched, f"REAL FILES CHANGED during the run (by this suite or by a live session): {REAL_BEFORE} -> {real_snapshot()}"
    shutil.rmtree(SCRATCH, ignore_errors=True)


sys.path.insert(0, str(Path(__file__).resolve().parent))
from fe_testkit import cases_testcase  # noqa: E402
Cases = cases_testcase(__name__, CASES, Skip)


if __name__ == "__main__":
    sys.exit(main())
