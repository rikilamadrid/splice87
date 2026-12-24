#!/usr/bin/env python3
"""SPLICE87 session guard: environment identity, leases, handoff, project adapters.

Standard library only. Behaves the same from Claude Code and Codex, under any
account. It never switches accounts or credentials and never kills a process.

  session.py status    --project ROOT [--generation N]   who am I, who holds what, is anything else live
  session.py authorise --label TEXT --basis "The director's words" [--scope TEXT]
  session.py claim     --project ROOT [--premiere] [--note TEXT] [--outstanding-cleared]
  session.py check     --project ROOT [--premiere] [--generation N]   exit 0 only if this session holds the lease
  session.py release   --project ROOT [--premiere]
  session.py handoff   --project ROOT --to TEXT --continuations none --agents none [--acknowledge] [--note TEXT]
  session.py task      start|update|done|list|reclaim --project ROOT [--id SLUG] [--files F ...] [--note TEXT]
                       A phase adds --criteria FILE ... . Record worker runs with dispatch and complete-worker.
  session.py link      --project ROOT [--check]
  session.py recover   --project ROOT [--premiere] [--claim [--acknowledge-inflight]] [--idle-hours H] [--json]
  session.py recover   --app after-effects|photoshop|illustrator|blender [--project ROOT] [--claim [--acknowledge-inflight]]
                       why a lease cannot be claimed and whether it is safely recoverable: process state (zombie,
                       reused pid, absent), start time, heartbeat age and unconfirmed native operations. Never stops
                       or signals any process, and never needs a parent daemon terminated. A live holder whose last
                       heartbeat is older than --idle-hours (default SPLICE87_IDLE_LEASE_HOURS or 4) is reported as an
                       IDLE HOLDER with the command to run once the director confirms that session has stopped; an
                       idle holder is never taken over. --app clears an application lease only when its holder is
                       provably gone; an operation it left running or uncertain needs --acknowledge-inflight.
  session.py recover   --app after-effects|photoshop|illustrator --release-own --generation TOKEN [--note TEXT] [--json]
                       release this session's own uncertain Adobe operation lease. Allowed only on an exact holder
                       and generation match, a free operation lock, a recorded cause showing osascript returned
                       (never after a timeout or an unknown return), and an application that is not running or
                       idle by a read-only probe. Refuses with the reason otherwise; a foreign lease is never released.
  session.py checkpoint save|show|recover [--id SLUG | --project ROOT]  private harness continuity
  session.py connector [--node PATH --server PATH] [--check]   where this machine's premiere-connector lives
  session.py preflight --project ROOT [--wait S] [--timeout S]  live get_status probe and denied-tool refusal check
  session.py startup   --project ROOT [--expect-project NAME] [--wait S] [--timeout S] [--note TEXT]
                       [--accept-outdated "REASON"] [--acknowledge-inflight]
                       the mandatory production start of the Premiere operator: install currency (an install older
                       than the latest approved release needs --accept-outdated, logged), connector live with the
                       panel connected and an active project named, a denied tool refused, then the exclusive
                       Premiere lease claimed and verified. Exit 0 only when all of them hold.

Handoff leftovers come in two kinds. --agents: sub-agents inside the outgoing
harness process; they end when it ends, so once that process is confirmed gone
(pid absent, or reused by a process with another start time) the next claim
clears them by itself and logs it. --continuations: cron, loops, scheduled
wake-ups, cloud tasks, other processes; they can outlive it and block claims
until the director confirms they have stopped (claim --outstanding-cleared).
Leftovers accumulate: a later handoff, by anyone (holder or not), never clears an
earlier one's. The Premiere lease is machine-wide, so `claim --premiere` in any project
is also blocked while another project has outstanding continuations; the projects to
look at are kept in a machine index (FILM_EDITOR_HOME/outstanding.json).

Every claim or takeover of a lease gets a new generation number (a renewal by
the same holder keeps it). A session that resumes after a pause runs `check`
before writing; it fails if the lease has passed to someone else.

Exit codes: 0 clear, 2 blocked or conflict, 3 connector not configured (connector, link, preflight, startup),
4 Premiere did not answer in time (preflight, startup: often a modal dialog), 5 server failed or panel not
connected (preflight, startup), 1 usage or internal error.

What this is and is not. The register and the leases are a shared record that
cooperating sessions read before acting. They are not a security boundary: an
agent that ignores them, or that sets environment variables to look like another
environment, is not stopped by this script. Sub-agents share their parent's
harness process, so a lease cannot tell them apart from the parent; the rule that
sub-agents never edit Premiere is the parent's to enforce. Nothing in this skill
enforces the Premiere lease against a session that ignores it.
"""
import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
import time
import tomllib
import unicodedata
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from splice_home import data_home, default_home, refuse_real_state  # noqa: E402

HOME = Path.home()
DATA = data_home()
SKILL = Path(__file__).resolve().parents[1]
REGISTER = DATA / "environments.json"
PREMIERE_LEASE = DATA / "premiere-lease.json"
OUTSTANDING = DATA / "outstanding.json"    # machine index: known projects and handoff continuations
HANDOFF_FORMAT = 3                         # handoff records from this format on accumulate (see leftovers)
PORT = int(os.environ.get("FILM_EDITOR_CONNECTOR_PORT", "8095"))   # prmcp's panel port; overridable for tests only
HARNESS_NAMES = {"claude": "claude-code", "codex": "codex"}
STABLE_ENV = {**os.environ, "LC_ALL": "C", "TZ": "UTC"}  # ps prints start times by locale and time zone
SERVER = "premiere-connector"
IDLE_LEASE_HOURS = 4.0                     # a live holder silent this long is reported idle (never taken over)
OPERATION_APPS = ("after-effects", "photoshop", "illustrator")    # per-operation leases written by adobe_common.application_operation
RECOVERABLE_APPS = OPERATION_APPS + ("blender",)   # media-encoder: persistent by design, never reclaimed here


def sh(*cmd):
    """stdout of a command, or None if it could not be run (sandboxed, missing, timed out)."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=15, env=STABLE_ENV)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def exists(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True
    return True


def proc(pid):
    """(ppid, start time, command) of a pid, or None if ps gives nothing for it."""
    out = (sh("ps", "-o", "ppid=,lstart=,command=", "-p", str(pid)) or "").strip()
    parts = out.split(None, 6)
    if len(parts) < 7:
        return None
    return int(parts[0]), " ".join(parts[1:6]), parts[6]


def is_zombie(stat):
    """ps state of an exited, unreaped process. On Linux a `Zl` is a live multi-threaded process, so a Z counts
    as gone only without the `l` flag."""
    return stat.startswith("Z") and "l" not in stat


def proc_status(pid, started=None):
    """What a recorded pid is now, from the process table, never from its existence alone:
    absent (no such process), zombie (exited, not yet reaped by its parent: it owns nothing and can do nothing),
    reused (alive, but started at another time than the recorded one: a different process), alive (same process),
    unknown (the process exists but ps will not describe it: treated as alive by callers, fail closed)."""
    if not pid or not exists(pid):
        return {"state": "absent", "why": f"pid {pid} no longer exists"}
    out = (sh("ps", "-o", "stat=,ppid=,lstart=,command=", "-p", str(pid)) or "").strip()
    parts = out.split(None, 7)
    if len(parts) < 7:
        return {"state": "unknown", "why": f"pid {pid} exists but ps does not describe it"}
    stat, ppid, began = parts[0], parts[1], " ".join(parts[2:7])
    if is_zombie(stat):
        return {"state": "zombie", "ppid": int(ppid) if ppid.isdigit() else None, "started": began,
                "why": f"pid {pid} has exited and is a zombie (state {stat}), waiting for its parent {ppid} to reap it; "
                       "it holds nothing and the parent need not be stopped"}
    if started and began != started:
        return {"state": "reused", "started": began,
                "why": f"pid {pid} now belongs to another process (started {began}, recorded {started})"}
    return {"state": "alive", "started": began, "stat": stat, "why": f"pid {pid} is running"}


def harness_of(command):
    exe = Path(command.split(" ")[0]).name
    return HARNESS_NAMES.get(exe)


def harness_ancestor(pid):
    """Nearest ancestor that is a Claude Code or Codex process: (pid, started, harness)."""
    seen = 0
    while pid and pid > 1 and seen < 20:
        info = proc(pid)
        if not info:
            return None
        ppid, started, command = info
        h = harness_of(command)
        if h:
            return pid, started, h
        pid, seen = ppid, seen + 1
    return None


def tilde(path):
    s, h = str(path), str(HOME)
    return "~" + s[len(h):] if s == h or s.startswith(h + "/") else s


def account_id(state):
    """The account id in a Claude Code state file. That file is rewritten often by the
    running harness, so a half-written read is retried instead of being taken for a
    changed account."""
    for attempt in range(5):
        try:
            return json.loads(state.read_text()).get("oauthAccount", {}).get("accountUuid", "")
        except ValueError:
            time.sleep(0.2)
        except OSError:
            return ""
    return ""


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()[:12] if value else "unknown"


def verified_codex_client(ancestor, thread_id):
    """Resolve an audited TUI attachment; fail closed on PID reuse or disconnect.

    Remote Codex tools descend from a shared app-server, not their terminal UI.
    A binding is recorded only after the UI is observed displaying this thread.
    It never exempts another UI or a different thread from other_sessions.
    """
    if not ancestor or ancestor[2] != "codex" or not thread_id:
        return None
    bindings = load(REGISTER, {}).get("codex_client_bindings", [])
    for b in bindings:
        if b.get("thread_id") != thread_id or b.get("server_pid") != ancestor[0] or b.get("server_started") != ancestor[1]:
            continue
        client = proc(b["client_pid"])
        if not client or client[1] != b["client_started"] or harness_of(client[2]) != "codex":
            continue
        # A live Unix socket peer must still join this exact client and server.
        a = sh("lsof", "-nP", "-a", "-p", str(b["client_pid"]), "-U") or ""
        z = sh("lsof", "-nP", "-a", "-p", str(ancestor[0]), "-U") or ""
        peers = set(re.findall(r"->(0x[0-9a-f]+)", a))
        devices = set(re.findall(r"\bunix\s+(0x[0-9a-f]+)", z))
        if peers & devices:
            return b["client_pid"], client[1], "codex"
    return None


def environment(override=None):
    """Identify the current harness, its config directory and an account fingerprint.

    The fingerprint is a truncated hash of the signed-in account id, so the
    register can tell when a different account is signed in under the same
    directory. The account id and email are never stored or printed.
    """
    anc = harness_ancestor(os.getppid())
    server_anc = anc
    anc = verified_codex_client(anc, os.environ.get("CODEX_THREAD_ID")) or anc
    detected = anc[2] if anc else ("claude-code" if os.environ.get("CLAUDECODE") else
                                   "codex" if any(k.startswith("CODEX_") for k in os.environ) else "unknown")
    harness = override or detected
    account = ""
    if harness == "claude-code":
        cfg = os.environ.get("CLAUDE_CONFIG_DIR")
        config_dir = Path(cfg).expanduser() if cfg else HOME / ".claude"
        state = (config_dir / ".claude.json") if cfg else HOME / ".claude.json"
        account = account_id(state)
    elif harness == "codex":
        # Codex keeps its account id only inside its credentials file, which this
        # script does not read; the fingerprint stays "unknown" for Codex.
        config_dir = Path(os.environ.get("CODEX_HOME", HOME / ".codex")).expanduser()
    else:
        config_dir = Path("unknown")
    return {
        "harness": harness,
        "config_dir": tilde(config_dir),
        "account": fingerprint(account),
        "pid": anc[0] if anc else None,
        "pid_started": anc[1] if anc else None,
        "harness_overridden": bool(override and override != detected),
        "server_pid": server_anc[0] if server_anc and server_anc != anc else None,
        "thread_id": os.environ.get("CODEX_THREAD_ID") if harness == "codex" else None,
        "workstation": os.uname().nodename,
    }


def load(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def save(path, data):
    path = Path(path)
    refuse_real_state(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f"{path.suffix}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)


class LockBusy(Exception):
    """The lock is held and the caller asked not to wait."""


@contextlib.contextmanager
def locked(path, wait=10.0, nowait=False, *, create=True):
    """Serialise read-modify-write of a shared file between processes (sessions and their
    sub-agents each run this script as their own process). The lock is a file created
    exclusively next to the target; one left by a killed process is broken after 30 s."""
    lock = Path(f"{path}.lock")
    refuse_real_state(lock)
    if create:
        lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            os.write(fd, f"{os.getpid()}\n".encode())
            os.close(fd)
            break
        except FileExistsError:
            try:
                before = lock.stat()
                if time.time() - before.st_mtime > 30:
                    owner = lock.read_text().strip()
                    gone_owner = owner.isdecimal() and int(owner) > 0 and proc_status(int(owner))["state"] in ("absent", "zombie")
                    if gone_owner and lock.stat() == before:
                        lock.unlink(missing_ok=True)
                        continue
            except FileNotFoundError:
                continue
            except OSError:
                pass
            if nowait:
                raise LockBusy(str(lock))
            if time.monotonic() > deadline:
                sys.exit(f"busy: {lock} is held by another process; try again")
            time.sleep(0.05)
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def same_process(a, b):
    """Two identity records describe the same process: pid and start time both match."""
    a, b = a or {}, b or {}
    return bool(a.get("pid")) and a.get("pid") == b.get("pid") and a.get("pid_started") == b.get("pid_started") and a.get("thread_id") == b.get("thread_id")


def owner_of(env):
    return {k: env.get(k) for k in ("harness", "config_dir", "account", "pid", "pid_started", "thread_id")}


def register_entry(env):
    for e in load(REGISTER, {"environments": []})["environments"]:
        if (e["harness"], e["config_dir"]) == (env["harness"], env["config_dir"]):
            return e
    return None


def authorisation(env):
    """authorised | authorised-unverifiable | account-changed | not-registered."""
    e = register_entry(env)
    if not e:
        return "not-registered", None
    known_then, known_now = e.get("account", "unknown") != "unknown", env["account"] != "unknown"
    if known_then and known_now:
        return ("authorised" if e["account"] == env["account"] else "account-changed"), e
    if known_then and not known_now:
        return "account-changed", e          # it was verifiable when recorded and is not now: ask again
    return "authorised-unverifiable", e      # recorded without an account id (always the case for Codex)


def project_dir(path, strict=True):
    """A film project root: an existing folder holding a .prproj, a CLAUDE.md, or the editing/brief.json (or the
    independent route's editing/production.json) that `splice.py start` writes. Never a footage folder.

    strict=False is for giving leases up (release, handoff): a cleanup may already have removed the project's
    markers or the folder itself, and the leases must still be releasable, so the resolved path is returned as is."""
    p = Path(path).resolve()
    if not strict:
        if "footage" in p.name.lower():
            sys.exit(f"not a film project root (a footage folder): {p}")
        return p
    if not p.is_dir():
        sys.exit(f"not a folder: {p}")
    markers = (list(p.glob("*.prproj")) or (p / "CLAUDE.md").exists()
               or (p / "editing" / "brief.json").exists()         # a production made by `splice.py start`
               or (p / "editing" / "production.json").exists())   # an independent-route production
    if "footage" in p.name.lower() or not markers:
        sys.exit(f"not a film project root (no .prproj, CLAUDE.md or editing/brief.json, or a footage folder): {p}")
    return p


CODEX_THREAD_GONE_S = 2 * 3600            # a Codex thread whose last turn ended this long ago no longer owns a lease


def codex_rollout(holder):
    """The local rollout of a Codex holder's thread, or None (not Codex, no thread, not exactly one file)."""
    thread, cfg = (holder or {}).get("thread_id"), (holder or {}).get("config_dir")
    if (holder or {}).get("harness") != "codex" or not thread or not cfg or not THREAD_ID.fullmatch(thread):
        return None
    found = list((Path(cfg).expanduser() / "sessions").glob(f"*/*/*/*-{thread}.jsonl"))
    return found[0] if len(found) == 1 else None


def codex_thread_state(holder, tail_bytes=262144):
    """Session-level state of a Codex holder, which shares its app-server pid with every other thread:
    ("active" | "idle" | "unknown", seconds since the rollout last changed). Idle means the latest turn has a
    terminal event; a turn that started and never ended is active, however quiet."""
    path = codex_rollout(holder)
    if path is None:
        return "unknown", None
    try:
        st = path.stat()
        with path.open("rb") as f:
            f.seek(max(0, st.st_size - tail_bytes))
            lines = f.read().splitlines()
    except OSError:
        return "unknown", None
    state = "unknown"
    for raw in lines:
        if b'"task_started"' in raw:
            state = "active"
        elif b'"task_complete"' in raw or b'"turn_aborted"' in raw:
            state = "idle"
    return state, max(0.0, time.time() - st.st_mtime)


def codex_thread_gone(holder):
    """A Codex thread that ended its last turn more than CODEX_THREAD_GONE_S ago no longer owns its leases, even
    though the shared app-server pid lives on (2026-12-20: every Codex lease otherwise looks alive forever).
    SPLICE87_CODEX_THREAD_GONE_S overrides the threshold. It returns a reason, or None."""
    state, quiet = codex_thread_state(holder)
    try:
        limit = float(os.environ.get("SPLICE87_CODEX_THREAD_GONE_S", CODEX_THREAD_GONE_S))
    except ValueError:
        limit = CODEX_THREAD_GONE_S
    if state == "idle" and quiet is not None and quiet >= limit:
        return (f"Codex thread {holder.get('thread_id')} ended its last turn and has been silent {quiet / 3600:.1f} h; "
                "the shared app-server pid is not its owner")
    return None


def alive(holder):
    """True unless the holder is positively gone: absent, an exited zombie, a pid reused by another process, or a
    Codex thread that ended its last turn long ago (its app-server pid is shared). Anything unreadable counts as
    alive (fail closed)."""
    pid = (holder or {}).get("pid")
    if not pid:
        return False
    if proc_status(pid, holder.get("pid_started"))["state"] not in ("alive", "unknown"):
        return False
    return codex_thread_gone(holder) is None


def gone(holder):
    """Why a recorded process is confirmed gone, or None if it is alive or that cannot be told.
    Only a positive answer counts: no pid recorded or ps refused means 'cannot tell'. A zombie is gone even when
    no start time was recorded: it has exited."""
    pid, started = (holder or {}).get("pid"), (holder or {}).get("pid_started")
    if not pid:
        return None
    st = proc_status(pid, started)
    if st["state"] in ("absent", "zombie"):
        return st["why"]
    if st["state"] == "reused" and started:
        return st["why"]
    return codex_thread_gone(holder)


def describe(holder):
    h = holder or {}
    return f"{h.get('harness')} · {h.get('config_dir')} · pid {h.get('pid')}"


def application_lease_path(app):
    """Application lease path (Adobe apps and Blender). Premiere retains its established machine-wide path."""
    if app == "premiere":
        return PREMIERE_LEASE
    if app not in RECOVERABLE_APPS + ("media-encoder",):
        raise ValueError("unsupported application")
    return DATA / "leases" / (app + ".json")


def lease_path(project):
    return Path(project) / ".film-editor" / "lease.json"


THREAD_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def retirement_path(project):
    return Path(project) / ".film-editor" / "retired-threads.json"


def load_lease(path):
    try:
        lease = json.loads(Path(path).read_text())
    except FileNotFoundError:
        return None
    if not isinstance(lease, dict) or not isinstance(lease.get("holder"), dict) or not lease["holder"]:
        raise ValueError(f"{Path(path).name} has no readable owner")
    return lease


def retired_threads(project):
    try:
        records = json.loads(retirement_path(project).read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(records, dict) or any(
        not isinstance(row, dict) or not isinstance(row.get("from"), dict) or not isinstance(row.get("to"), dict)
        or row["from"].get("thread_id") != thread
        for thread, row in records.items()
    ):
        raise ValueError("the production thread retirement record is invalid")
    return records


def retired_thread(project, thread_id):
    return bool(project and thread_id and thread_id in retired_threads(project))


def lease_state(path, env):
    """(state, lease) where state is free | mine | held | stale."""
    lease = load_lease(path)
    if not lease:
        return "free", None
    holder = lease["holder"]
    if retired_thread(lease.get("project"), holder.get("thread_id")):
        return "stale", lease
    if holder.get("workstation") and holder.get("workstation") != env.get("workstation"):
        return "held", lease
    if not holder.get("pid"):
        return "held", lease
    process = proc_status(holder["pid"], holder.get("pid_started"))["state"]
    if process == "unknown":
        return "held", lease
    if process == "alive" and codex_thread_gone(holder):
        return "stale", lease
    if process == "alive":
        same_account = (holder.get("account") or "unknown") == (env.get("account") or "unknown")
        identified = same_account and same_process(holder, env) and all(
            holder.get(key) == env.get(key) for key in ("harness", "config_dir")
        )
        return ("mine" if identified else "held"), lease
    return "stale", lease


def log_event(project, event):
    if not Path(project).is_dir():
        return                      # a project already cleaned up is never recreated just to log into it
    path = Path(project) / ".film-editor" / "handoffs.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps({"at": now(), **event}) + "\n")


def events(project):
    path = Path(project) / ".film-editor" / "handoffs.jsonl"
    out = []
    try:
        for line in path.read_text().splitlines():
            if line.strip():
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def given(value):
    """A handoff field that names something, or None for 'none' / empty."""
    v = (value or "").strip()
    return None if v.lower() in ("", "none") else v


def leftovers(project):
    """Everything handoffs have left running since the last outstanding-cleared, or None:
    {"continuations": [{text, at, from}], "agents": [{text, at, from, old_format}]}.

    Handoff records of format 3 and later accumulate. A later handoff, whoever makes it and
    whatever it says, never replaces an earlier one's items (verification N1, 2026-11-26). Only
    two events remove them: outstanding-cleared (claim --outstanding-cleared, after the director
    confirms) removes everything; agents-cleared (written by a claim that found every outgoing
    process gone) removes the agents.
    Records written before format 3 are read as they always were, so existing logs keep their
    meaning: the latest of them replaces the earlier ones (format 3 records never replace them).
    The oldest records (before 2026-11-26 afternoon) have no "format" field; their single agents
    string is read the same way: in-process, cleared once the outgoing pid is gone."""
    conts, agents = [], []          # from format 3 handoffs: they accumulate
    legacy = None                   # from the latest handoff written before format 3
    for ev in events(project):
        kind = ev.get("event")
        if kind == "handoff":
            frm = ev.get("from") or {}
            c, g = given(ev.get("continuations")), given(ev.get("agents"))
            cs = [{"text": c, "at": ev.get("at"), "from": frm}] if c else []
            gs = [{"text": g, "at": ev.get("at"), "from": frm, "old_format": "format" not in ev}] if g else []
            fmt = ev.get("format")
            if isinstance(fmt, int) and fmt >= HANDOFF_FORMAT:
                conts += cs
                agents += gs
            else:
                legacy = {"continuations": cs, "agents": gs}
        elif kind == "outstanding-cleared":
            conts, agents, legacy = [], [], None
        elif kind == "agents-cleared":
            agents = []
            if legacy:
                legacy["agents"] = []
    if legacy:
        conts, agents = legacy["continuations"] + conts, legacy["agents"] + agents
    return {"continuations": conts, "agents": agents} if conts or agents else None


def assess_leftovers(left):
    """(blocking items, auto-clear reason or None, explanation of the auto-clear or None).
    The agents auto-clear only when every recorded outgoing process is confirmed gone."""
    if not left:
        return [], None, None
    blocking, reasons, texts = [], [], []
    for c in left["continuations"]:
        blocking.append(f"continuations: {c['text']}")
    for g in left["agents"]:
        why = gone(g["from"])
        if why:
            reasons.append(why)
            texts.append(f"in-process agents left by the handoff of {g['at']} ({g['text']}) are treated as stopped: "
                         f"the outgoing session's process is gone ({why}), and sub-agents end with it"
                         + (". This is an older handoff record with a single agents field, read as in-process" if g["old_format"] else ""))
        else:
            blocking.append(f"agents: {g['text']} (inside {describe(g['from'])}, which is still running "
                            "or cannot be checked; they end when it exits)")
    return blocking, ("; ".join(reasons) or None), ("; ".join(texts) or None)


def read_index():
    """The machine index OUTSTANDING as (index, None), or (None, reason) if the file exists but
    cannot be read. It holds "projects" (project -> continuations recorded at handoff) and
    "known" (every project claimed or handed off on this machine by this script)."""
    if not OUTSTANDING.exists():
        return {"projects": {}, "known": []}, None
    idx = load(OUTSTANDING)
    if not (isinstance(idx, dict) and isinstance(idx.get("projects", {}), dict)
            and isinstance(idx.get("known", []), list)):
        return None, f"the machine index {OUTSTANDING} cannot be read"
    idx.setdefault("projects", {})
    idx.setdefault("known", [])
    return idx, None


def outstanding_elsewhere(project, prune=False):
    """Continuations still outstanding in other projects on this machine: [(project, text)].

    The Premiere lease is machine-wide, so a continuation left in any project may touch Premiere
    (verification N2). The script cannot tell from the text whether it does, so every one counts.
    Candidates: the projects in the machine index OUTSTANDING (with continuations recorded at
    handoff, or known from an earlier claim or handoff) and the project named in the current
    Premiere lease. Each project's own log is the truth: an entry whose log shows it cleared is
    dropped from the index when prune is set. Fail closed: an unreadable index, or a project with
    recorded continuations whose log cannot be read, blocks."""
    idx, err = read_index()
    if err:
        return [("machine index", f"{err}; check every project's .film-editor/handoffs.jsonl, then repair or remove the file")]
    candidates = {p: list(items or []) for p, items in idx["projects"].items()}
    for p in idx["known"]:
        candidates.setdefault(p, [])
    pl = load(PREMIERE_LEASE)
    if isinstance(pl, dict) and pl.get("project"):
        candidates.setdefault(pl["project"], [])
    found, stale = [], []
    for p, items in candidates.items():
        if p == str(project):
            continue
        if (Path(p) / ".film-editor").is_dir():
            conts = (leftovers(p) or {}).get("continuations") or []
            found += [(p, c["text"]) for c in conts]
            if not conts and p in idx["projects"]:
                stale.append(p)
        elif items:
            found += [(p, f"{i.get('continuations')} (recorded {i.get('at')}; its log cannot be read, "
                          "so remove the entry from outstanding.json once the director confirms)") for i in items]
    if prune and stale:
        with locked(OUTSTANDING):
            idx, err = read_index()
            if not err:
                for p in stale:
                    idx["projects"].pop(p, None)
                save(OUTSTANDING, idx)
    return found


def index_outstanding(project, record=None, clear=False):
    """Record a project in the machine index: as known, plus a handoff's continuations (record),
    or with its continuations cleared (clear). An unreadable index is left as it is (it blocks
    Premiere claims until repaired) rather than overwritten."""
    with locked(OUTSTANDING):
        idx, err = read_index()
        if err:
            print(f"warning: {err}; not updated. Premiere claims stay blocked until it is repaired.")
            return
        key, changed = str(project), False
        if key not in idx["known"]:
            idx["known"].append(key)
            changed = True
        if clear and key in idx["projects"]:
            idx["projects"].pop(key)
            changed = True
        if record:
            idx["projects"].setdefault(key, []).append(record)
            changed = True
        if changed:
            save(OUTSTANDING, idx)


def gen_file(path):
    return Path(f"{path}.generation")


def next_generation(path, lease, project):
    """One more than any generation recorded for this lease: its counter file, the lease
    itself, and the project's log (the counter file survives releases; the log covers a
    deleted counter)."""
    try:
        g = int(gen_file(path).read_text().strip() or 0)
    except (OSError, ValueError):
        g = 0
    g = max(g, int((lease or {}).get("generation") or 0))
    for ev in events(project):
        if ev.get("lease") == path.name and isinstance(ev.get("generation"), int):
            g = max(g, ev["generation"])
    return g + 1


def my_last_claim(project, env, name):
    """The claim event this very process last made for the lease `name`, unless it gave the lease
    up since (release or handoff). None if it holds no claim on record."""
    last = None
    for ev in events(project):
        who = ev.get("by") or ev.get("from")
        if not same_process(who, env):
            continue
        if ev.get("event") == "claim" and ev.get("lease") == name:
            last = ev
        elif ev.get("event") == "handoff" or (ev.get("event") == "release" and ev.get("lease") == name):
            last = None
    return last


def lost(path, env, project, generation=None):
    """A sentence saying this session has lost the lease, or None. The session counts as a
    former holder if the log shows this process claimed it and never gave it up, or if it
    says which generation it last held (--generation, for a resumed session in a new process)."""
    state, lease = lease_state(path, env)
    current = (lease or {}).get("generation")
    if state == "mine":
        if generation is not None and current is not None and current != generation:
            return f"you hold the {path.name} at generation {current}, not {generation}: re-read the project state before writing"
        return None
    mine = my_last_claim(project, env, path.name) if env.get("pid") else None
    held = generation if generation is not None else (mine.get("generation", "unrecorded") if mine else None)
    if held is None:
        return None
    if state in ("held", "stale"):
        h = lease["holder"]
        to = f"{describe(h)} (generation {current if current is not None else 'unrecorded'}, claimed {lease.get('claimed_at')})"
        return f"you have lost the {path.name} to {to}; you held generation {held}"
    return f"you have lost the {path.name}: you held generation {held}, and it has since been taken and released (now free)"


def other_sessions(project, env, strict=False):
    """Live Claude Code or Codex processes whose working directory is inside the project.
    None means processes could not be inspected (for example inside a command sandbox)."""
    root = str(Path(project).resolve())
    listing = sh("ps", "-axo", "pid=,stat=,command=")
    if not listing:
        return None
    found = []
    for line in listing.splitlines():
        pid, _, rest = line.strip().partition(" ")
        stat, _, command = rest.strip().partition(" ")
        if is_zombie(stat):
            continue                               # an exited zombie is not a session
        h = harness_of(command.strip())
        if not h or not pid.isdigit() or int(pid) in (env["pid"], env.get("server_pid")):
            continue
        cwd = ""
        paths = sh("lsof", "-a", "-p", pid, "-d", "cwd", "-Fn") or ""
        if strict and not paths and proc_status(int(pid))["state"] in ("alive", "unknown"):
            return None
        for l in paths.splitlines():
            if l.startswith("n"):
                cwd = l[1:]
        if cwd == root or cwd.startswith(root + "/"):
            found.append({"pid": int(pid), "harness": h, "cwd": cwd})
    return found


def port_owner(env):
    """Who listens on the connector port: none | mine | other | unknown."""
    try:
        result = subprocess.run(["lsof", "-nP", f"-iTCP:{PORT}", "-sTCP:LISTEN", "-Fp"],
                                capture_output=True, text=True, timeout=15, env=STABLE_ENV)
    except (OSError, subprocess.SubprocessError):
        return {"state": "unknown"}
    # lsof exits 1 with empty output when there is no matching listener. Diagnostics or partial
    # output cannot establish exclusive ownership, even if a PID was printed.
    if result.returncode == 1 and not (result.stdout.strip() or result.stderr.strip()):
        return {"state": "none"}
    if result.returncode or result.stderr.strip():
        return {"state": "unknown"}
    rows = result.stdout.splitlines()
    if not rows or any(not row.startswith("p") or not row[1:].isdecimal() for row in rows):
        return {"state": "unknown"}
    owners = []
    for pid in dict.fromkeys(int(row[1:]) for row in rows):
        anc = harness_ancestor(pid)
        owners.append({"pid": pid, "harness_pid": anc[0] if anc else None,
                       "harness": anc[2] if anc else "none (runner or orphan)",
                       "state": "mine" if anc and anc[0] in (env["pid"], env.get("server_pid")) else "other"})
    return next((owner for owner in owners if owner["state"] == "other"), owners[0])


def connector_port_verified_free():
    """Independently verify that lsof's empty scan did not omit a listener."""
    if sys.platform == "darwin":
        try:
            probe = subprocess.run(["netstat", "-an", "-p", "tcp"], capture_output=True, text=True,
                                   timeout=15, env=STABLE_ENV)
        except (OSError, subprocess.SubprocessError):
            return False
        rows = [line.split() for line in probe.stdout.splitlines()]
        if probe.returncode or probe.stderr.strip() or not any(row[:2] == ["Proto", "Recv-Q"] for row in rows):
            return False
        listeners = [row for row in rows if row and row[0] in ("tcp", "tcp4", "tcp6") and row[-1] == "LISTEN"]
        return all(len(row) >= 6 and row[3].rpartition(".")[2].isdecimal()
                   and int(row[3].rpartition(".")[2]) != PORT for row in listeners)
    if sys.platform.startswith("linux"):
        try:
            for table in (Path("/proc/net/tcp"), Path("/proc/net/tcp6")):
                rows = [line.split() for line in table.read_text().splitlines()]
                if not rows or rows[0][:2] != ["sl", "local_address"]:
                    return False
                if any(len(row) < 4 or (row[3] == "0A" and int(row[1].rpartition(":")[2], 16) == PORT)
                       for row in rows[1:]):
                    return False
        except (OSError, ValueError):
            return False
        return True
    return False


def scheduled_jobs(project):
    """Cron lines and LaunchAgents that mention the project or the skill."""
    needles = [str(Path(project).resolve()), "film-editor"]
    hits = [f"crontab: {l.strip()}" for l in (sh("crontab", "-l") or "").splitlines()
            if not l.strip().startswith("#") and any(n in l for n in needles)]
    agents = HOME / "Library" / "LaunchAgents"
    if agents.is_dir():
        for p in sorted(agents.glob("*.plist")):
            try:
                if any(n in p.read_text(errors="ignore") for n in needles):
                    hits.append(f"LaunchAgent: {p.name}")
            except OSError:
                pass
    return hits


def denied_tools():
    """The canonical list: the ten connector tools no session may call."""
    rules = json.loads((SKILL / "assets" / "harness" / "claude-settings.json").read_text())["permissions"]["deny"]
    return sorted(r.split("__")[-1] for r in rules)


# Denied to agents by premiere_client (canonical list) but not yet required in every harness's own config, so an
# environment configured before they were added keeps working; `status` notes them.
RECOMMENDED_DENY = {"quit_app"}


def deny_rules(env, project):
    """Where the deny list is configured for this environment: a description, or None if it is missing.
    This checks configuration files only; it cannot prove the harness has loaded them."""
    want = set(denied_tools()) - RECOMMENDED_DENY
    try:
        if env["harness"] == "claude-code":
            for where, f in (("project .claude/settings.json", Path(project) / ".claude" / "settings.json"),
                             ("user settings.json", Path(env["config_dir"].replace("~", str(HOME))) / "settings.json")):
                rules = (load(f, {}) or {}).get("permissions", {}).get("deny", [])
                if want <= {r.split("__")[-1] for r in rules if r.startswith(f"mcp__{SERVER}__")}:
                    return where
        elif env["harness"] == "codex":
            for where, f in (("project .codex/config.toml", Path(project) / ".codex" / "config.toml"),
                             ("user config.toml", Path(env["config_dir"].replace("~", str(HOME))) / "config.toml")):
                if f.exists():
                    cfg = tomllib.loads(f.read_text())
                    if want <= set(cfg.get("mcp_servers", {}).get(SERVER, {}).get("disabled_tools", [])):
                        return where
    except (OSError, ValueError):
        pass
    return None


def install_currency():
    """install_currency.check() or None; never raises (the currency report must not break a session)."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import install_currency as ic
        r = ic.check()
        return r, ic.summary_lines(r)
    except Exception as e:                         # noqa: BLE001
        return None, [f"unavailable ({e.__class__.__name__}: {e})"]


def print_install(lines):
    for i, line in enumerate(lines):
        print(("install     : " if i == 0 else "              ") + line if not line.startswith("WARNING") else line)


def cmd_status(a):
    env = environment(a.harness)
    auth, entry = authorisation(env)
    project = project_dir(a.project)
    blockers, notes = [], []
    cur, lines = install_currency()
    print_install(lines)
    if cur and cur["verdict"] == "outdated":
        notes.append("outdated install: `startup` will not report READY without --accept-outdated \"REASON\" "
                     f"(update: {cur['update_command']})")

    print(f"environment : {env['harness']} · {env['config_dir']} · account {env['account']}"
          + (" · HARNESS OVERRIDDEN ON THE COMMAND LINE" if env["harness_overridden"] else ""))
    if REGISTER != default_home(HOME) / "environments.json":
        print(f"register    : {REGISTER} (not the default)")
    standing = " — standing authorisation, do not ask again" if auth == "authorised" else ""
    print(f"authorised  : {auth}{standing}" + (f" ({entry['label']}, {entry['authorised_on']}; scope: {entry.get('scope', 'not recorded')}; "
                                               f"basis: {entry.get('basis', 'not recorded')})" if entry else ""))
    if auth == "not-registered":
        blockers.append("this environment is not in the register: ask the director, then record their answer with `authorise`")
    elif auth == "account-changed":
        blockers.append("the account signed in here is not the one recorded, or can no longer be read: ask the director")
    elif auth == "authorised-unverifiable":
        notes.append("the account behind this environment cannot be checked (no account id was readable); "
                     "if the director has changed the login here, ask them again")
    if not env["pid"]:
        blockers.append("the harness process that owns this shell was not found, so leases cannot be taken or checked")

    for name, path in (("project lease", lease_path(project)), ("premiere lease", PREMIERE_LEASE)):
        state, lease = lease_state(path, env)
        h = (lease or {}).get("holder", {})
        who = (f"{h.get('harness')} · {h.get('config_dir')} · pid {h.get('pid')} since {lease.get('claimed_at')}"
               f" · generation {lease.get('generation', 'unrecorded')}") if lease else ""
        extra = f" for {lease.get('project')}" if lease and name == "premiere lease" else ""
        print(f"{name:<12}: {state}" + (f" — {who}{extra}" if who else ""))
        loss = lost(path, env, project, a.generation if name == "project lease" else None)
        if loss:
            print(f"LOST LEASE  : {loss}")
            blockers.append(f"{loss}. Stop writing; re-read the project state, tell the director, and claim again only if they agree")
            continue
        if state == "held":
            blockers.append(f"{name} is held by a live session ({who}); work read-only or have the director close it")
            idle = diagnose(name, path, env, project, idle_after(getattr(a, "idle_hours", None))).get("idle")
            if idle:
                print(f"IDLE HOLDER : {idle['holder']} started {idle['pid_started']}, {idle['process']}, "
                      f"last heartbeat {idle['heartbeat_age_s']} s ago")
                notes.append(f"{name}: {idle['advice']}: {idle['command']}")
        if state == "stale":
            notes.append(f"{name} was left by a session that is gone without a handoff (unclean stop, e.g. a usage limit). "
                         "`claim` takes it over and logs that; check that environment for scheduled continuations first")

    for app in RECOVERABLE_APPS + ("media-encoder",):   # application leases: reported, never a blocker for this project's work
        if not application_lease_path(app).exists():
            continue
        row = diagnose_app(app, env, None, idle_after(getattr(a, "idle_hours", None)))
        print(f"{row['lease']:<12}: {row['verdict']}" + (f" — {row['holder']}" if row.get("holder") else ""))
        if row.get("idle"):
            notes.append(f"{row['lease']}: {row['idle']['advice']}: {row['idle']['command']}")
        elif row["verdict"] == "recoverable" and app in RECOVERABLE_APPS:
            notes.append(f"{row['lease']} was left by a session that is gone ({row['why']}): "
                         f"{recover_command(row['lease'], None, app)}")

    port = port_owner(env)
    print(f"port {PORT}   : {port['state']}" + (f" — pid {port['pid']}, {port['harness']}" if port["state"] in ("mine", "other") else ""))
    if port["state"] == "other":
        blockers.append(f"connector port {PORT} belongs to another session (pid {port['pid']}); do not start a second server and do not kill it")

    others = other_sessions(project, env)
    if others is None or port["state"] == "unknown":
        print("other live sessions in this project: cannot be inspected from here")
        blockers.append("processes cannot be inspected (a command sandbox?), so other live sessions cannot be ruled out: "
                        "ask the director before editing Premiere")
        others = []
    else:
        print(f"other live sessions in this project: {len(others)} (found by working directory only)")
    for o in others:
        print(f"  pid {o['pid']} {o['harness']} in {o['cwd']}")
        blockers.append(f"another {o['harness']} session (pid {o['pid']}) is open in this project; it may continue on its own")

    jobs = scheduled_jobs(project)
    print(f"scheduled jobs mentioning this project or the skill: {len(jobs)}")
    for j in jobs:
        print(f"  {j}")
        blockers.append(f"scheduled job could resume work unattended: {j}")

    blocking, _, auto_text = assess_leftovers(leftovers(project))
    for item in blocking:
        blockers.append(f"a handoff left this running: {item}. Ask the director; when it is stopped, claim with --outstanding-cleared")
    if auto_text:
        notes.append(f"{auto_text}. `claim` clears them without --outstanding-cleared and logs it")
    for p, text in outstanding_elsewhere(project):
        notes.append(f"`claim --premiere` is blocked here too: a handoff in {p} left continuations running ({text}). "
                     "Once the director confirms they stopped, claim that project with --outstanding-cleared")

    tasks = task_views(project, env)
    if tasks:
        counts = {}
        for t, view, _ in tasks:
            counts[view] = counts.get(view, 0) + 1
        print("tasks       : " + ", ".join(f"{n} {v}" for v, n in counts.items()))
        for t, view, why in tasks:
            if view != "done":
                print(f"  {t['id']}: {view}" + (f" ({why})" if why else "") + f" — owner {describe(t.get('owner'))}"
                      + (f"; files: {', '.join(t.get('files') or []) or 'none listed'}") + (f"; note: {t['note']}" if t.get("note") else ""))
        reclaimable = [t["id"] for t, view, _ in tasks if view == "abandoned — reclaimable"]
        if reclaimable:
            notes.append("abandoned tasks can be taken over with `task reclaim --id <id>` after checking their files: " + ", ".join(reclaimable))

    deny = deny_rules(env, project)
    print(f"deny list   : {'configured in ' + deny if deny else 'NOT CONFIGURED for this environment'}"
          " (the server itself removes 4 of the 10 tools)")
    if not deny:
        blockers.append("the six client-side denied connector tools are not configured here: run `link` in the project "
                        "(or have the director add them to this profile) before any Premiere work")
    links = check_links(project)
    print("adapters    : " + ("all present" if all(ok for _, ok, _ in links) else
                              "missing or different: " + ", ".join(n for n, ok, _ in links if not ok) + " (run `link`)"))
    try:  # storage tier (informational; references/storage.md). Never blocks the lease result.
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import storage as _st
        _d = _st.disk(project)
        _t = _st.tiers(_d["total_gb"])
        _tier = _st.tier_of(_d["free_gb"], _t)
        print(f"storage     : {_tier} — {_d['free_gb']:.1f} GB free of {_d['total_gb']:.0f} GB ({_st.ACTIONS[_tier]})")
        _ov = _st.override_state(project) if _tier in ("restricted", "critical") else None
        if _ov and _ov["active"] and _ov["above_floor"]:
            notes.append(f"storage tier {_tier}: {_ov['label']} — continue this production below the reserve; the "
                         f"OS floor ({_ov['floor_gb']:g} GiB) is still enforced")
        elif _tier in ("restricted", "critical"):
            notes.append(f"storage tier {_tier}: disk-intensive jobs are refused; run `storage.py preflight` and "
                         "`storage.py relocate-plan --project <root>` (references/storage.md)")
    except Exception as _e:
        print(f"storage     : unavailable ({_e.__class__.__name__})")
    try:  # scratch sizes (informational; references/storage.md "Job scratch"): runaway intermediates show early
        import scratch as _sc
        print(f"scratch     : {_sc.summary_line()}")
    except Exception as _e:
        print(f"scratch     : unavailable ({_e.__class__.__name__})")
    for n in notes:
        print(f"NOTE: {n}")
    for b in blockers:
        print(f"BLOCKED: {b}")
    print("result      : " + ("blocked" if blockers else "clear"))
    return 2 if blockers else 0


def cmd_authorise(a):
    env = environment(a.harness)
    if env["harness"] == "unknown":
        print("cannot identify the harness; pass --harness claude-code or --harness codex")
        return 1
    if len(a.basis.strip()) < 8:
        print("--basis must quote what the director said, in their words")
        return 1
    reg = load(REGISTER, {"environments": []})
    auth, old = authorisation(env)
    if auth in ("authorised", "authorised-unverifiable") and old.get("scope") == a.scope:
        print(f"already authorised: {old['label']} since {old['authorised_on']} (scope: {old['scope']}). "
              "Standing authorisation; nothing changed.")
        return 0
    reg["environments"] = [e for e in reg["environments"]
                           if (e["harness"], e["config_dir"]) != (env["harness"], env["config_dir"])]
    replaced = {k: old.get(k) for k in ("label", "account", "authorised_on", "basis", "scope")} if old else None
    reg["environments"].append({
        "label": a.label, "harness": env["harness"], "config_dir": env["config_dir"],
        "account": env["account"], "authorised_on": dt.date.today().isoformat(),
        "basis": a.basis.strip(), "scope": a.scope,
        "recorded_by": f"{env['harness']} session (pid {env['pid']})" if env["pid"] else "a terminal, outside any agent session",
        "harness_overridden": env["harness_overridden"],
        **({"replaces": replaced} if replaced else {}),
    })
    save(REGISTER, reg)
    print(f"recorded: {a.label} ({env['harness']} · {env['config_dir']} · account {env['account']}), scope: {a.scope}")
    print("This is a record for the director to audit, not proof. He can make the entry himself from a terminal.")
    return 0


def authorisation_problem(env):
    """Why this environment may not take a lease, or None."""
    auth, _ = authorisation(env)
    if auth not in ("authorised", "authorised-unverifiable"):
        return f"environment is {auth}. Ask the director; record their answer with `session.py authorise --label ... --basis ...`."
    if not env["pid"]:
        return "could not find the harness process that owns this shell; leases need it."
    return None


def require_authorised(env):
    problem = authorisation_problem(env)
    if problem:
        print(f"BLOCKED: {problem}")
        return False
    return True


def claim_gates(env, project, outstanding_cleared=False):
    """The checks every claim of a project lease passes before any lease is touched: the environment is authorised,
    no other session is open in the project, and no handoff left work running that nobody cleared. Shared by
    `claim` and by anything that takes the project lease for a build (backends.safety.hold), so none of them can
    skip one. -> ({"others", "left", "blocking", "auto", "auto_text"}, None) or (None, the refusal text)."""
    said = io.StringIO()
    with contextlib.redirect_stdout(said):         # require_authorised speaks for itself; hand its words back
        authorised = require_authorised(env)
    if not authorised:
        return None, said.getvalue().strip()
    others = other_sessions(project, env)
    if others:
        return None, "BLOCKED: another session is open in this project: " + ", ".join(
            f"pid {o['pid']} ({o['harness']})" for o in others)
    left = leftovers(project)
    blocking, auto, auto_text = assess_leftovers(left)
    if blocking and not outstanding_cleared:
        return None, ("BLOCKED: handoffs left work running: " + "; ".join(blocking)
                      + ". Ask the director; once it is stopped, claim again with --outstanding-cleared.")
    return {"others": others, "left": left, "blocking": blocking, "auto": auto, "auto_text": auto_text}, None


def claim_aftermath(project, env, gates):
    """What a successful claim records: the handoff leftovers it cleared, and the machine index. -> a note or None."""
    left, blocking, auto = gates["left"], gates["blocking"], gates["auto"]
    note = None
    if blocking:
        log_event(project, {"event": "outstanding-cleared", "by": env, "items": blocking
                            + [f"agents: {g['text']}" for g in left["agents"] if gone(g["from"])]})
    elif auto:
        ats = [g["at"] for g in left["agents"]]
        log_event(project, {"event": "agents-cleared", "by": env, "items": [f"agents: {g['text']}" for g in left["agents"]],
                            "reason": f"outgoing process gone: {auto}", "handoff_at": ats[0] if len(ats) == 1 else ats,
                            "old_format": any(g["old_format"] for g in left["agents"])})
        note = f"note: {gates['auto_text']}. Logged as agents-cleared."
    index_outstanding(project, clear=bool(blocking))       # known to the machine index; its continuations cleared
    return note


def lease_flight_project(path, lease, project):
    """The project whose journals show what a lease holder left in flight: the machine-wide Premiere lease belongs
    to the project recorded in it, which may not be the one this command runs from. Other application leases have no
    native build journal (an Adobe operation lease carries its own state): None."""
    if path == PREMIERE_LEASE:
        return (lease or {}).get("project") or project
    return None if Path(path).parent == DATA / "leases" else project


def retirement_record(lease):
    lease = lease or {}
    root = lease.get("project")
    old_thread = lease.get("holder", {}).get("thread_id")
    return retired_threads(root).get(old_thread) if root and old_thread else None


def recovery_reserved(path, lease, env, project):
    record = retirement_record(lease)
    if not record:
        return False
    generation = "premiere_generation" if path == PREMIERE_LEASE else "project_generation"
    if record.get(generation) != lease.get("generation"):
        return True
    receiver = record["to"]
    same_account = all(receiver.get(key) == env.get(key) for key in ("harness", "config_dir", "account", "workstation"))
    same_session = (receiver.get("thread_id") == env.get("thread_id") if receiver.get("thread_id")
                    else same_process(receiver, env))
    return lease["project"] != str(project) or not (same_account and same_session)


def claim_one(path, env, project, note, acknowledge_inflight=False, *, already_locked=False):
    """Take a lease and return its generation, or None if blocked. The check and the write happen
    under one lock, so two simultaneous claims cannot both win. A renewal by the holder keeps
    the generation; a fresh claim or a takeover gets the next one. A stale lease whose vanished holder left native
    operations unconfirmed is refused unless acknowledge_inflight is set (the one gate: claim, startup and recover)."""
    with contextlib.nullcontext() if already_locked else locked(path):
        state, lease = lease_state(path, env)
        app = load_lease(PREMIERE_LEASE) if path == lease_path(project) else None
        paired_reservation = (app and app.get("project") == str(project)
                              and recovery_reserved(PREMIERE_LEASE, app, env, project))
        if paired_reservation or recovery_reserved(path, lease, env, project):
            print("BLOCKED: recovery is reserved for the verified receiving session.")
            return None
        if retired_thread(project, env.get("thread_id")):
            print("BLOCKED: this thread was retired from the production. Continue in the receiving session.")
            return None
        if state == "held":
            h = lease["holder"]
            print(f"BLOCKED: {path.name} is held by {h.get('harness')} · {h.get('config_dir')} (pid {h.get('pid')}), "
                  "a live process with the recorded start time. `session.py recover` shows its state; nothing is killed.")
            return None
        flight = []
        if state == "stale":
            fp = lease_flight_project(path, lease, project)
            flight = inflight_operations(fp) if fp else []
            if flight and not acknowledge_inflight:
                print(f"HELD BACK: {path.name} is stale and its holder left {len(flight)} native operation(s) started and "
                      "never confirmed; it may have left Premiere mid-operation. Nothing was taken. Claim again with "
                      "--acknowledge-inflight once you will run the build with --resume (it reads Premiere's real "
                      "state before sending anything). `session.py recover` lists them.")
                return None
        if state == "mine" and lease.get("generation"):
            gen = lease["generation"]
        else:
            gen = next_generation(path, lease, project)
        body = {"holder": env, "project": str(project), "claimed_at": now(), "heartbeat_at": now(), "note": note,
                "generation": gen}
        if state == "stale":
            why = ("production thread retired after verified transfer" if
                   retired_thread(lease.get("project"), lease.get("holder", {}).get("thread_id"))
                   else gone(lease.get("holder")) or "holder not alive")
            log_event(project, {"event": "takeover-stale", "lease": path.name, "from": lease.get("holder"), "to": env,
                                "reason": why, "from_generation": lease.get("generation"), "generation": gen,
                                "heartbeat_age_s": heartbeat_age(lease), "inflight": flight})
            print(f"note: took over a stale {path.name} (previous holder gone without a handoff: {why}).")
            if flight:
                print(f"note: {len(flight)} native operation(s) were left unconfirmed; run the build with --resume "
                      "(it reads Premiere's real state first). `session.py recover` shows them.")
        save(gen_file(path), gen)
        save(path, body)
        log_event(project, {"event": "claim", "lease": path.name, "by": env, "note": note, "generation": gen})
        clear_hold_marker(path)
    return gen


def holds_dir(path):
    """Where backends.safety registers the builds that hold a project lease (beside the lease file)."""
    return path.parent / (path.stem + ".holds")


def clear_hold_marker(path):
    """A claim is a new owner: the `took` marker of an earlier build (one that may have died without releasing) no
    longer says that a build took this lease, so a later build must not release it. Best effort, never raises."""
    try:
        (holds_dir(path) / "took").unlink(missing_ok=True)
    except OSError:
        pass


def live_holds(path):
    """The builds still running under a project lease (registrations in lease.holds/ whose process is alive).
    Read only: nothing is pruned."""
    live = []
    try:
        files = sorted(holds_dir(path).glob("*.hold"))
    except OSError:
        return live
    for f in files:
        try:
            pid = json.loads(f.read_text()).get("pid")
        except (OSError, ValueError):
            continue
        if not isinstance(pid, int):
            continue
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            continue
        except OSError:
            pass                              # alive, but not ours to signal
        live.append(f.stem)
    return live


def cmd_claim(a):
    env = environment(a.harness)
    project = project_dir(a.project)
    gates, refusal = claim_gates(env, project, a.outstanding_cleared)
    if refusal:
        print(refusal)
        return 2
    others, blocking = gates["others"], gates["blocking"]
    if a.premiere:
        # Premiere first: if it is busy or unsafe, nothing has been claimed yet.
        elsewhere = outstanding_elsewhere(project, prune=True)
        if elsewhere:
            print("BLOCKED: continuations left by a handoff in another project may still drive Premiere: "
                  + "; ".join(f"{p}: {t}" for p, t in elsewhere)
                  + ". Ask the director; once they are stopped, claim that project with --outstanding-cleared.")
            return 2
        if others is None:
            print("BLOCKED: processes cannot be inspected from here, so another editor cannot be ruled out. Ask the director.")
            return 2
        if not deny_rules(env, project):
            print("BLOCKED: the denied connector tools are not configured for this environment. Run `link` in the project first.")
            return 2
        state, _ = lease_state(PREMIERE_LEASE, env)
        if state == "held" or port_owner(env)["state"] in ("other", "unknown"):
            print("BLOCKED: Premiere is in use by another session (lease or port 8095), or the port cannot be checked. Only one session may edit. Queue with `adobe_scheduler.py request`: an idle, saved lease is handed over.")
            return 2
        import adobe_scheduler           # priority queue and automatic handover; silent while nobody queues
        refusal = adobe_scheduler.claim_refusal(env, project)
        if refusal:
            print(refusal)
            return 2
    ack = bool(getattr(a, "acknowledge_inflight", False))
    if a.premiere and not ack:
        pstate, please = lease_state(PREMIERE_LEASE, env)
        pflight = inflight_operations(lease_flight_project(PREMIERE_LEASE, please, project)) if pstate == "stale" else []
        if pflight:       # refuse before the project lease is taken, so nothing is half-claimed
            print(f"HELD BACK: the premiere lease is stale and its holder left {len(pflight)} native operation(s) "
                  "unconfirmed (journals of " + str(lease_flight_project(PREMIERE_LEASE, please, project)) + "). Nothing was taken. "
                  "Claim again with --acknowledge-inflight once you will run the build with --resume.")
            return 2
    pgen = None
    project_lease = lease_path(project)
    if a.premiere:
        with locked(project_lease), locked(PREMIERE_LEASE):
            state, current = lease_state(PREMIERE_LEASE, env)
            if state == "held" or recovery_reserved(PREMIERE_LEASE, current, env, project):
                print("BLOCKED: Premiere is held or reserved. The project lease was not changed.")
                return 2
            if state == "stale" and not ack and inflight_operations(lease_flight_project(PREMIERE_LEASE, current, project)):
                print("HELD BACK: Premiere has unconfirmed operations. Inspect them before claiming.")
                return 2
            gen = claim_one(project_lease, env, project, a.note, ack, already_locked=True)
            if gen is None:
                return 2
            pgen = claim_one(PREMIERE_LEASE, env, project, a.note, ack, already_locked=True)
            if pgen is None:
                return 2
        import adobe_scheduler
        adobe_scheduler.claimed(env, project, pgen)
    else:
        gen = claim_one(project_lease, env, project, a.note, ack)
        if gen is None:
            return 2
    note = claim_aftermath(project, env, gates)
    if note:
        print(note)
    print(f"claimed: project (generation {gen})" + (f" + premiere (generation {pgen})" if pgen else "")
          + f" for {env['harness']} · {env['config_dir']}")
    print(f"After any pause (usage limit, wake-up, resumed conversation) run "
          f"`session.py check --project \"{project}\"{' --premiere' if pgen else ''} --generation {gen}` before writing.")
    return 0


def release_one(path, env, project, *, expected_generation=None):
    """Release our lease, optionally pinned to the checked project and generation."""
    refuse_real_state(path)
    with locked(path):
        state, lease = lease_state(path, env)
        if state == "mine":
            if expected_generation is not None and (lease.get("project") != str(project)
                                                    or lease.get("generation") != expected_generation):
                return "changed"
            path.unlink(missing_ok=True)
            log_event(project, {"event": "release", "lease": path.name, "by": env, "generation": lease.get("generation")})
    return state


class CleanupBlocked(Exception):
    """A lease of this project is held by another live session: nothing may be cleaned up."""


def release_before_cleanup(project, harness=None):
    """Cleanup order: leases FIRST, metadata after. Every cleanup path (archive, reclaim, lifecycle) calls this
    before it removes anything of the project: `release` and `check` need the project folder, its markers and
    `.film-editor/`, so a lease left behind by a cleanup could no longer be released (a machine-wide Premiere
    lease stuck on a live session). Releases the Premiere lease naming this project and the project lease when
    this session holds them, removes ones whose holder is gone, and raises CleanupBlocked for one held by another
    live session. Returns [(name, outcome)]."""
    project = Path(project).resolve()
    env = environment(harness)
    app = data_home() / "premiere-lease.json"  # at call time, not import
    path = lease_path(project)
    out = []
    with contextlib.ExitStack() as locks:
        try:
            locks.enter_context(locked(path, create=False))
            project_locked = True
        except FileNotFoundError:
            project_locked = False
        locks.enter_context(locked(app))
        if retired_thread(project, env.get("thread_id")):
            raise CleanupBlocked("this thread was retired from the production")
        releasable = []
        for name, candidate in (("premiere lease", app), ("project lease", path)):
            state, lease = lease_state(candidate, env)
            if candidate == path and lease and not project_locked:
                raise CleanupBlocked("the project lease appeared during cleanup. Read ownership again")
            if not lease or (candidate == app and lease.get("project") != str(project)):
                continue
            if retirement_record(lease):
                raise CleanupBlocked(f"the {name} has a reserved recovery. Complete the transfer before cleanup")
            if state == "held":
                raise CleanupBlocked(f"the {name} of {project} is held by another live session "
                                     f"({describe(lease.get('holder'))}): nothing of the project is removed")
            if state in ("mine", "stale"):
                releasable.append((name, candidate, state, lease))
        for name, candidate, state, lease in releasable:
            candidate.unlink(missing_ok=True)
            log_event(project, {"event": "release", "lease": candidate.name, "by": env,
                                "generation": lease.get("generation"),
                                "reason": "before cleanup" + (" (holder gone)" if state == "stale" else "")})
            out.append((name, "released" if state == "mine" else "stale lease removed"))
    return out


def cmd_release(a):
    env = environment(a.harness)
    project = project_dir(a.project, strict=False)
    results = []
    pl = load(PREMIERE_LEASE)
    if pl and pl.get("project") != str(project):
        if a.premiere:
            print(f"the Premiere lease belongs to another project ({pl.get('project')}); nothing released")
            return 2
    elif pl:
        results.append(("premiere lease", release_one(PREMIERE_LEASE, env, project)))
    if not a.premiere:
        results.append(("project lease", release_one(lease_path(project), env, project)))
    for name, state in results:
        print(f"{name}: " + {"mine": "released", "free": "was not held", "held": "BLOCKED: held by another live session",
                             "stale": "left in place: it belongs to a session that is gone; `claim` takes it over"}[state])
    return 2 if any(s == "held" for _, s in results) else 0


def cmd_handoff(a):
    env = environment(a.harness)
    project = project_dir(a.project, strict=False)
    left = [f"{k}: {v}" for k, v in (("continuations", a.continuations), ("agents", a.agents)) if given(v)]
    if left and not a.acknowledge:
        print("BLOCKED: stop these before handing off, or pass --acknowledge to record them as left running:")
        for o in left:
            print(f"  {o}")
        print("(--agents is for sub-agents inside this session's process: they end when it exits. "
              "--continuations is for anything that can outlive it: cron, loops, scheduled wake-ups, cloud tasks, other processes.)")
        return 2
    state, _ = lease_state(lease_path(project), env)
    if state == "held":
        print("BLOCKED: the project lease belongs to another live session; it is not yours to hand off.")
        return 2
    earlier = assess_leftovers(leftovers(project))[0]
    log_event(project, {"event": "handoff", "format": HANDOFF_FORMAT, "from": env, "to": a.to, "continuations": a.continuations,
                        "agents": a.agents, "note": a.note, "lease_state": state})
    index_outstanding(project, {"at": now(), "continuations": given(a.continuations), "from": describe(env)}
                      if given(a.continuations) else None)
    if state != "mine":
        print(f"note: you do not hold the project lease (it is {state}); this handoff is recorded as yours only. "
              "It adds to, and never replaces, what earlier handoffs left running.")
    if earlier:
        print("Still outstanding from earlier handoffs (only `claim --outstanding-cleared` clears these): " + "; ".join(earlier))
    left_tasks = abandon_tasks(project, env, f"left by the handoff to {a.to}")
    release_one(lease_path(project), env, project)
    pl = load(PREMIERE_LEASE)
    if pl and pl.get("project") == str(project):
        release_one(PREMIERE_LEASE, env, project)
    print(f"handoff recorded to: {a.to}. Your leases are released. Resume point: editing/state.md (or HANDOFF.md) in the project.")
    if left_tasks:
        print("Tasks marked abandoned (the next session can `task reclaim` them once this process has exited): " + ", ".join(left_tasks))
    if given(a.agents):
        print("In-process agents: they end when this session exits; the next claim clears them by itself once this process is gone.")
    if given(a.continuations):
        print("Continuations: the next session is blocked from claiming until the director confirms they have stopped.")
    return 0


def beat(path, env):
    """The holder's proof of life: `check` (run before every write and by the build's lease checks) stamps the lease.
    Evidence for recovery, never a reason on its own to take a lease from a process that is still the same process."""
    try:
        with locked(path, nowait=True):        # never wait: a busy lock just skips this beat
            lease = load(path)
            if lease and same_process(lease.get("holder"), env):
                lease["heartbeat_at"] = now()
                save(path, lease)
    except (LockBusy, Exception):
        pass


def cmd_check(a):
    """Cheap fencing check for a session about to write: exit 0 only if it holds the lease(s)."""
    env = environment(a.harness)
    project = project_dir(a.project)
    if not env["pid"]:
        print("NOT HELD: the harness process that owns this shell was not found, so lease ownership cannot be shown.")
        return 2
    rc = 0
    wanted = [("project lease", lease_path(project), a.generation)]
    if a.premiere:
        wanted.append(("premiere lease", PREMIERE_LEASE, None))
    for name, path, gen in wanted:
        state, lease = lease_state(path, env)
        loss = lost(path, env, project, gen)
        if state == "mine" and not loss and not (name == "premiere lease" and lease.get("project") != str(project)):
            beat(path, env)
            print(f"ok: you hold the {name} (generation {lease.get('generation', 'unrecorded')})")
            continue
        rc = 2
        if loss:
            print(f"NOT HELD: {loss}. Do not write.")
        elif state == "mine":
            print(f"NOT HELD: the premiere lease is yours but for another project ({lease.get('project')}).")
        elif lease:
            print(f"NOT HELD: the {name} is {state}, holder {describe(lease['holder'])}, generation "
                  f"{lease.get('generation', 'unrecorded')}, since {lease.get('claimed_at')}.")
        else:
            print(f"NOT HELD: the {name} is free; claim it before writing.")
    return rc


def inflight_operations(project, strict=False):
    """Native steps whose intent was journaled and never confirmed: [{journal, key, at}]. A holder that vanished with
    one of these may have left Premiere mid-operation, so the next operator reads Premiere's real state (--resume)
    before anything else."""
    out = []
    directory = Path(project) / ".film-editor" / "builds"
    try:
        journals = sorted(p for p in directory.iterdir() if p.suffix == ".jsonl")
    except FileNotFoundError:
        return out
    for f in journals:
        state = {}
        try:
            if f.name.startswith("._"):
                with f.open("rb") as stream:
                    if stream.read(4) == bytes.fromhex("00051607"):
                        continue
            for line in f.read_text().splitlines():
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                    if not isinstance(r, dict):
                        raise ValueError("journal entry is not an object")
                except ValueError:
                    if strict:
                        raise ValueError(f"cannot verify operation journal {f.name}") from None
                    continue
                if r.get("ev") == "intent":
                    state[r.get("key")] = r
                elif r.get("ev") == "done":
                    state.pop(r.get("key"), None)
        except (OSError, UnicodeError):
            if strict:
                raise
            continue
        out += [dict(journal=f.name, key=k, at=r.get("t")) for k, r in state.items()]
    return out


def heartbeat_age(lease):
    t = (lease or {}).get("heartbeat_at") or (lease or {}).get("claimed_at")
    try:
        return max(0, int((dt.datetime.now().astimezone() - dt.datetime.fromisoformat(t)).total_seconds()))
    except (TypeError, ValueError):
        return None


def idle_after(hours=None):
    """Seconds without a heartbeat after which a live holder is reported idle: --idle-hours, else
    SPLICE87_IDLE_LEASE_HOURS, else IDLE_LEASE_HOURS. Reporting only: an idle holder is never taken over."""
    if hours is None:
        try:
            hours = float(os.environ.get("SPLICE87_IDLE_LEASE_HOURS", IDLE_LEASE_HOURS))
        except ValueError:
            hours = IDLE_LEASE_HOURS
    return max(0, int(float(hours) * 3600))


def recover_command(name, project=None, app=None):
    """The exact command a director runs to recover a lease once they have confirmed its holder stopped."""
    if app and app not in RECOVERABLE_APPS:
        return f"none here: the {app} lease is persistent by design; its operator reconciles it (adobe_ame.py)"
    cmd = ["python3", str(SKILL / "scripts" / "session.py"), "recover"]
    if project:
        cmd += ["--project", str(project)]
    if app:
        cmd += ["--app", app]
    elif name == "premiere lease":
        cmd.append("--premiere")
    return shlex.join(cmd + ["--claim"])


def diagnose(name, path, env, project, idle_after_s=None, app=None):
    """One lease's recovery verdict, from process state, identity, start time, heartbeat and in-flight operations.
    A live holder silent for idle_after_s (default idle_after()) also gets `idle`: who it is, how long since its last
    heartbeat and the command to run once the director confirms that session has stopped. The verdict is unchanged."""
    state, lease = lease_state(path, env)
    if not lease:
        return dict(lease=name, verdict="free", detail="no lease is held")
    h = lease.get("holder") or {}
    st = proc_status(h.get("pid"), h.get("pid_started"))
    fp = lease_flight_project(path, lease, project)
    retired = retired_thread(lease.get("project"), h.get("thread_id"))
    if retired:
        st["why"] = "the production thread was retired after verified transfer"
    pending = retired or st["state"] != "alive"
    flight = [dict(o, project=str(Path(fp).resolve())) for o in inflight_operations(fp)] if pending and fp else []
    if pending and app in OPERATION_APPS and lease.get("state") in ("running", "uncertain"):
        flight.append(dict(journal=Path(path).name, key=f"{app} operation {lease['state']}", at=lease.get("claimed_at"),
                           project=lease.get("project")))
    row = dict(lease=name, holder=describe(h), generation=lease.get("generation"),
               thread_id=h.get("thread_id"), process=st["state"], why=st["why"],
               heartbeat_age_s=heartbeat_age(lease), inflight=flight)
    age, limit = row["heartbeat_age_s"], idle_after() if idle_after_s is None else idle_after_s
    same_station = not h.get("workstation") or h["workstation"] == env.get("workstation")
    if state == "held" and same_station and st["state"] in ("alive", "unknown") and age is not None and age >= limit:
        target = lease.get("project") if name == "premiere lease" else project
        row["idle"] = dict(holder=describe(h), pid=h.get("pid"), pid_started=h.get("pid_started"),
                           harness=h.get("harness"), process=st["state"], alive=True, heartbeat_age_s=age,
                           threshold_s=limit, command=recover_command(name, target, app),
                           advice=(f"the holder is still running but has not written for {age // 3600} h {age % 3600 // 60} min. "
                                   "Nothing is taken from it. Ask the director whether that session is still working; "
                                   f"once they have ended it (pid {h.get('pid')}), run the command"))
    if h.get("workstation") and h["workstation"] != env.get("workstation") and not retired:
        row.update(verdict="blocked", detail="the lease was recorded on a different workstation")
    elif state == "mine":
        row.update(verdict="mine", detail="this session holds it")
    elif state == "held":
        row.update(verdict="blocked", detail=f"the recorded process is {st['state']}. A shared server can outlive its "
                   "thread. Use verified thread transfer if it has ended. Heartbeat age does not establish that.")
    else:
        row.update(verdict="recoverable", detail=st["why"] + "; the lease is stale and can be taken over without stopping anything")
    return row


def diagnose_app(app, env, project=None, idle_after_s=None):
    """diagnose() for an application lease. Premiere keeps its project-paired rules; an unreadable lease is blocked."""
    path = application_lease_path(app)
    name = "premiere lease" if app == "premiere" else f"{app} lease"
    try:
        return diagnose(name, path, env, project, idle_after_s, None if app == "premiere" else app)
    except ValueError as exc:
        return dict(lease=name, verdict="blocked", detail=f"unreadable: {exc}; inspect {path.name} by hand", inflight=[])


@contextlib.contextmanager
def operation_lock(app):
    """The non-blocking lock adobe_common.application_operation holds for the length of an Adobe operation."""
    if app not in OPERATION_APPS:
        yield
        return
    root = DATA / "leases"
    refuse_real_state(root)
    root.mkdir(parents=True, exist_ok=True)
    with (root / (app + ".operation.lock")).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LockBusy(f"an {app} operation is running now") from None
        yield


def recover_app_lease(app, env, project=None, claim=False, acknowledge_inflight=False, note="", as_json=False):
    """Diagnose an application lease and, with claim, clear it when its holder is provably gone. A live, unknown or
    other-workstation holder is never touched; an operation the vanished holder left running or uncertain (Adobe may
    still be executing it) is held back until acknowledged. Nothing is stopped or signalled."""
    path = application_lease_path(app)
    refuse_real_state(path)
    row = diagnose_app(app, env, project)
    if as_json:
        print(json.dumps([row], indent=1))
    else:
        print(f"{row['lease']}: {row['verdict']}: {row['detail']}")
        if row.get("heartbeat_age_s") is not None:
            print(f"  last heartbeat {row['heartbeat_age_s']} s ago; holder {row.get('holder')}")
        for o in row.get("inflight", []):
            print(f"  in flight: {o['key']} ({o['journal']}, {o['at']})")
        if row.get("idle"):
            print(f"IDLE HOLDER: {row['idle']['advice']}: {row['idle']['command']}")
        if row["verdict"] == "mine" and app in OPERATION_APPS:
            mine = load_lease(path) or {}
            if mine.get("state") == "uncertain":
                cause = mine.get("cause") if isinstance(mine.get("cause"), dict) else {}
                print(f"  your operation ended uncertain (osascript: {cause.get('osascript', 'not recorded')}). "
                      "If osascript returned, release it with: " + shlex.join(
                          ["python3", str(SKILL / "scripts" / "session.py"), "recover", "--app", app, "--release-own",
                           "--generation", str(mine.get("generation"))]))
    if row["verdict"] == "blocked":
        return 2
    if not claim or row["verdict"] != "recoverable":
        return 4 if row["verdict"] == "recoverable" else 0
    try:
        with operation_lock(app), locked(path):
            row = diagnose_app(app, env, project)          # decided again under both locks
            if row["verdict"] != "recoverable":
                print(f"BLOCKED: the {app} lease changed while it was inspected ({row['verdict']}); nothing was cleared.")
                return 2
            if row["inflight"] and not acknowledge_inflight:
                print(f"HELD BACK: the vanished holder left its {app} operation {row['inflight'][-1]['key'].split()[-1]}; "
                      "the application may still be executing it. Inspect the application, then recover again with "
                      "--acknowledge-inflight. Nothing was cleared.")
                return 2
            lease = load_lease(path)
            path.unlink()
            event = {"event": "recover-app-lease", "at": now(), "lease": path.name, "from": lease.get("holder"),
                     "by": owner_of(env), "reason": row["why"], "generation": lease.get("generation"),
                     "state": lease.get("state"), "inflight": row["inflight"], "note": note}
            with (DATA / "leases" / "recoveries.jsonl").open("a") as f:
                f.write(json.dumps(event) + "\n")
            if project:
                log_event(project, event)
    except LockBusy as exc:
        print(f"BLOCKED: {exc}; its lease is in use. Nothing was cleared.")
        return 2
    print(f"recovered: the stale {path.name} was cleared (holder gone: {row['why']}). Nothing was stopped.")
    return 0


OWN_HOLDER_KEYS = ("pid", "pid_started", "account", "config_dir", "workstation")


def own_release_refusal(lease, env, generation):
    """Why this session may not release this Adobe operation lease, or None. Checks the exact holder match and the
    generation token, the uncertain state, and that the recorded cause shows osascript returned."""
    if not lease:
        return "no lease is held"
    h = lease.get("holder") or {}
    for key in OWN_HOLDER_KEYS:
        if h.get(key) in (None, "") or env.get(key) in (None, ""):
            return f"the holder's {key} is not recorded or not known for this session; an exact match is impossible"
        if h[key] != env[key]:
            return f"the lease belongs to another holder ({key} differs: {describe(h)}); a foreign lease is never released"
    if (h.get("harness"), h.get("thread_id")) != (env.get("harness"), env.get("thread_id")):
        return f"the lease belongs to another holder (harness or thread differs: {describe(h)})"
    if not generation or lease.get("generation") != generation:
        return "the generation token does not match the lease (pass --generation with the exact token it records)"
    import adobe_common
    cause = lease.get("cause")
    if lease.get("state") == "running":
        # An operation process that died without recording its failure (killed, crashed). Releasable only on the
        # same proof as an uncertain lease, read from the calls it wrote to disk as it dispatched them.
        op = lease.get("operation") or {}
        if not op.get("pid") or not op.get("pid_started"):
            return ("the lease is 'running', not 'uncertain', and records no operation process, so it cannot be "
                    "shown to have ended; it may be in flight")
        gone = proc_status(op["pid"], op["pid_started"])
        if gone["state"] not in ("absent", "zombie", "reused"):
            return (f"the lease is 'running', not 'uncertain', and its operation process is {gone['state']} "
                    f"({gone['why']}): the operation is in flight")
        cause = adobe_common.failure_cause(lease, RuntimeError("the operation process is gone"))
    elif lease.get("state") != "uncertain":
        return (f"the lease is {lease.get('state')!r}, not 'uncertain'; only an operation that ended with an error "
                "is released here")
    if not isinstance(cause, dict):
        return "the lease records no cause, so it cannot show that osascript returned"
    if cause.get("osascript") == "timeout":
        if adobe_common.late_readiness_evidence(dict(lease, cause=cause)):
            return None          # only readiness probes timed out, and each one's marker proves it completed
        return "osascript timed out: the application may still be executing the script"
    if cause.get("osascript") != "returned":
        return f"the recorded cause does not show osascript returned ({cause.get('osascript')!r})"
    return None


def own_release_basis(lease):
    """What proves the release, for its receipt."""
    import adobe_common
    basis = {"state": lease.get("state"), "operation": lease.get("operation")}
    calls = (lease.get("cause") or {}).get("calls") or lease.get("osascript") or []
    evidence = [c.get("evidence") for c in calls if c.get("evidence")]
    if any(c.get("state") == "timeout" for c in calls):
        evidence += adobe_common.late_readiness_evidence(dict(lease, cause={"calls": calls})) or []
    if evidence:
        basis["readiness_evidence"] = evidence
    return basis


def output_listing(folder, limit=50):
    """Names and sizes of the failed operation's output folder, for the release receipt (never their contents)."""
    try:
        entries = sorted(Path(folder).iterdir())
    except (OSError, TypeError):
        return None
    return [{"name": e.name, "bytes": e.stat().st_size if e.is_file() and not e.is_symlink() else None}
            for e in entries[:limit]]


def release_own_app_lease(app, env, generation, probe=None, note="", as_json=False):
    """Release this session's own Adobe operation lease after an operation that failed but whose osascript returned.

    Allowed only when all of these hold: an exact holder match (pid, pid_started, account, config_dir, workstation)
    plus the lease's generation token; the operation lock is free (a non-blocking grab succeeds, so no operation is
    live); the recorded cause shows osascript returned (never after a timeout or an unknown return); and the
    application is not running, or the read-only `probe` (default adobe_common.idle_probe) says it is idle. The lease
    is then compared and deleted under both locks, after an append-only receipt is written to
    leases/recoveries.jsonl. Every other case refuses with its reason and changes nothing. Nothing is stopped."""
    def refuse(reason):
        if as_json:
            print(json.dumps({"released": False, "app": app, "reason": reason}))
        else:
            print(f"REFUSED: {reason}. The {app} lease was not released.")
        return 2
    if app not in OPERATION_APPS:
        return refuse(f"--release-own applies only to Adobe operation leases ({', '.join(OPERATION_APPS)})")
    path = application_lease_path(app)
    refuse_real_state(path)
    try:
        seen = load_lease(path)
    except ValueError as exc:
        return refuse(f"the lease is unreadable ({exc})")
    why = own_release_refusal(seen, env, generation)
    if why:
        return refuse(why)
    if probe is None:
        import adobe_common
        probe = adobe_common.idle_probe
    try:
        with operation_lock(app), locked(path):
            try:
                lease = load_lease(path)
            except ValueError as exc:
                return refuse(f"the lease became unreadable ({exc})")
            if lease != seen:
                return refuse("the lease changed while it was inspected")
            why = own_release_refusal(lease, env, generation)
            if why:
                return refuse(why)
            try:
                result = probe(app)
            except Exception as exc:
                return refuse(f"the idle probe failed ({type(exc).__name__}: {exc})")
            if not isinstance(result, dict) or not (result.get("running") is False or result.get("idle") is True):
                detail = result.get("detail") if isinstance(result, dict) else result
                return refuse(f"the application is running and the idle probe did not find it idle ({detail})")
            if load_lease(path) != seen:              # compare again just before the delete
                return refuse("the lease changed while the application was probed")
            receipt = {"event": "release-own-app-lease", "at": now(), "app": app, "lease": path.name,
                       "generation": lease.get("generation"), "holder": lease.get("holder"), "by": owner_of(env),
                       "claimed_at": lease.get("claimed_at"), "cause": lease.get("cause"), "probe": result,
                       "basis": own_release_basis(lease),
                       "outputs": {"folder": lease.get("project"), "files": output_listing(lease.get("project"))},
                       "note": note}
            ledger = DATA / "leases" / "recoveries.jsonl"
            refuse_real_state(ledger)
            with ledger.open("a") as f:
                f.write(json.dumps(receipt) + "\n")
                f.flush()
                os.fsync(f.fileno())
            path.unlink()
    except LockBusy as exc:
        return refuse(f"{exc}; an operation may be live")
    if as_json:
        print(json.dumps({"released": True, "app": app, "generation": seen.get("generation"), "probe": result}))
    else:
        print(f"released: this session's {seen.get('state')} {path.name} (generation {seen.get('generation')}); "
              f"osascript had returned (or a readiness marker proved it), the operation lock was free, "
              f"probe: {result.get('detail', result)}. "
              "Receipt in leases/recoveries.jsonl. Nothing was stopped.")
    return 0


@contextlib.contextmanager
def application_lease(app, env, project, note):
    """Hold an application lease (claim_one: a live holder refuses, a provably gone one is taken over and logged) for
    a with-block and give it up afterwards. Used by single-entry engines such as the Blender pilot.

    The holder is the running process itself (pid and start time), with its harness recorded beside it: a second run
    from the same harness is another process, so it is refused while the first lives, and only the process that took
    the lease releases it. One that dies leaves a stale lease the next run (or `recover --app`) takes over."""
    path = application_lease_path(app)
    me = proc(os.getpid())
    if not me:
        raise LockBusy(f"this process cannot be identified (ps refused), so it cannot hold the {app} lease")
    env = dict(env, pid=os.getpid(), pid_started=me[1], harness_pid=env.get("pid"),
               harness_pid_started=env.get("pid_started"))
    with contextlib.redirect_stdout(sys.stderr):
        gen = claim_one(path, env, project, note)
    if gen is None:
        raise LockBusy(f"the {app} lease is held by another live session; `session.py recover --app {app}` explains it")
    try:
        yield gen
    finally:
        release_one(path, env, project)


def file_identity(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def completed_codex_turn(holder):
    """Read the exact local rollout. A terminal event proves a turn ended, not that it cannot resume."""
    thread = holder["thread_id"]
    cfg = Path(holder["config_dir"]).expanduser()
    candidates = list((cfg / "sessions").glob(f"*/*/*/*-{thread}.jsonl"))
    if len(candidates) != 1:
        raise ValueError("the exact local Codex rollout could not be identified")
    path = candidates[0]
    stamp = file_identity(path)
    thread_seen, turn, completed = False, None, None
    with path.open() as stream:
        for line in stream:
            record = json.loads(line)
            payload = record.get("payload") or {}
            if record.get("type") == "session_meta":
                if payload.get("id") != thread:
                    raise ValueError("the rollout identity does not match the lease")
                thread_seen = True
            if record.get("type") != "event_msg":
                continue
            if payload.get("type") == "task_started":
                turn, completed = payload.get("turn_id"), None
            if payload.get("type") == "task_complete" and turn and payload.get("turn_id") == turn:
                completed = payload.get("completed_at")
    if not thread_seen or type(completed) not in (int, float) or not 0 < completed <= time.time():
        raise ValueError("the latest recorded turn has no verified terminal event")
    if file_identity(path) != stamp:
        raise ValueError("the outgoing rollout changed while it was inspected")
    return path, stamp, completed


def retire_codex_thread(a, env, project):
    """Fence both old leases with one durable write before normal recovery takes new generations."""
    thread = a.transfer_thread
    if not THREAD_ID.fullmatch(thread) or not a.confirm_quiescent or not a.note:
        raise ValueError("transfer requires a thread ID, --confirm-quiescent and a recovery note")
    if not a.claim or not env.get("pid") or not env.get("pid_started") or env.get("thread_id") == thread:
        raise ValueError("run transfer with --claim from the authorised receiving session")
    if env.get("harness") == "codex" and not env.get("thread_id"):
        raise ValueError("the receiving Codex thread could not be identified")
    if not require_authorised(env):
        raise ValueError("the receiving session is not authorised")
    if other_sessions(project, env, strict=True) != [] or scheduled_jobs(project) or assess_leftovers(leftovers(project))[0]:
        raise ValueError("other sessions or surviving work could not be ruled out")
    if a.premiere and (outstanding_elsewhere(project) or not deny_rules(env, project)):
        raise ValueError("exclusive Premiere access or its safety configuration could not be established")
    if not a.saved_project or not re.fullmatch(r"[a-f0-9]{64}", a.saved_sha256 or ""):
        raise ValueError("transfer requires --saved-project and its independently verified --saved-sha256")
    saved = Path(a.saved_project).resolve(strict=True)
    native_save = saved.parent == project and saved.suffix.lower() == ".prproj"
    independent_save = not a.premiere and saved == project / "editing" / "production.json"
    if not saved.is_file() or not (native_save or independent_save):
        raise ValueError("verify the root Premiere project or editing/production.json for an independent project")
    save_stamp = file_identity(saved)
    with saved.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != a.saved_sha256:
            raise ValueError("the verified save no longer matches its SHA-256")

    project_lease = lease_path(project)
    with locked(project_lease), locked(PREMIERE_LEASE):
        lease = load_lease(project_lease) or {}
        holder = lease.get("holder") or {}
        if (lease.get("project") != str(project) or holder.get("harness") != "codex"
                or holder.get("thread_id") != thread or type(lease.get("generation")) is not int
                or lease["generation"] != a.from_generation):
            raise ValueError("the expected outgoing thread and generation do not match the production lease")
        if holder.get("workstation") and holder["workstation"] != env.get("workstation"):
            raise ValueError("verify the outgoing session on its workstation before transferring")
        app = load_lease(PREMIERE_LEASE) or {}
        same_project = app.get("project") == str(project)
        if a.premiere:
            if port_owner(env)["state"] != "none" or not connector_port_verified_free():
                raise ValueError("the Premiere connector port must be verified free before transferring; "
                                 "a listener on a shared server does not establish thread ownership")
            if (not same_project or not same_process(app.get("holder"), holder)
                    or type(app.get("generation")) is not int or app["generation"] != a.from_premiere_generation):
                raise ValueError("the expected outgoing thread and generation do not match the Premiere lease")
        elif same_project or a.from_premiere_generation is not None:
            raise ValueError("this production has a Premiere lease. Recover both leases together")
        if unresolved_workers(project, env):
            raise ValueError("the task ledger has unconfirmed worker runs. Reconcile them before transferring")
        if inflight_operations(project, strict=True) and not a.acknowledge_inflight:
            raise ValueError("unconfirmed operations need explicit acknowledgement and live reconciliation before replay")
        records = retired_threads(project)
        if thread in records:
            raise ValueError("thread already retired. Run recover --claim without --transfer-thread to resume")
        path, stamp, completed = completed_codex_turn(holder)
        captures = [lease, app] if a.premiere else [lease]
        for record in captures:
            for stamp_value in (record["claimed_at"], record.get("heartbeat_at") or record["claimed_at"]):
                activity = dt.datetime.fromisoformat(stamp_value)
                if activity.tzinfo is None or completed < activity.timestamp():
                    raise ValueError("the terminal event predates activity recorded for the lease")
        if file_identity(path) != stamp or file_identity(saved) != save_stamp:
            raise ValueError("the rollout or verified save changed before transfer")
        audit = {"at": now(), "from": owner_of(holder), "to": owner_of(env), "terminal_at": completed,
                 "project_generation": lease["generation"], "premiere_generation": app.get("generation") if a.premiere else None,
                 "saved_sha256": a.saved_sha256, "note": a.note}
        audit["to"]["workstation"] = env.get("workstation")
        records[thread] = audit
        save(retirement_path(project), records)
        log_event(project, {"event": "retired-production-thread", **audit})


def cmd_recover(a):
    """Diagnose the project (and Premiere) lease and, with --claim, take over a stale one safely."""
    env = environment(a.harness)
    if getattr(a, "release_own", False):
        if not getattr(a, "app", None) or a.claim:
            sys.exit("--release-own needs --app after-effects|photoshop|illustrator and --generation TOKEN, without --claim")
        return release_own_app_lease(a.app, env, getattr(a, "generation", None), note=a.note, as_json=a.json)
    if getattr(a, "app", None):
        return recover_app_lease(a.app, env, project_dir(a.project) if a.project else None, a.claim,
                                 a.acknowledge_inflight, a.note, a.json)
    if not a.project:
        sys.exit("recover needs --project (or --app for an application lease)")
    project = project_dir(a.project)
    idle_s = idle_after(getattr(a, "idle_hours", None))
    if getattr(a, "transfer_thread", None):
        try:
            retire_codex_thread(a, env, project)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            print(f"BLOCKED: {exc}")
            return 2
    rows = [diagnose("project lease", lease_path(project), env, project, idle_s)]
    if a.premiere:
        rows.append(diagnose("premiere lease", PREMIERE_LEASE, env, project, idle_s))
    if a.json:
        print(json.dumps(rows, indent=1))
    else:
        for r in rows:
            print(f"{r['lease']}: {r['verdict']}: {r['detail']}")
            if r.get("generation") is not None:
                print(f"  generation {r['generation']}" + (f"; Codex thread {r['thread_id']}" if r.get("thread_id") else ""))
            if r.get("heartbeat_age_s") is not None and r["verdict"] != "free":
                print(f"  last heartbeat {r['heartbeat_age_s']} s ago; holder {r.get('holder')}")
            for o in r.get("inflight", []):
                print(f"  in flight: {o['key']} ({o['journal']}, {o['at']})")
            if r.get("idle"):
                print(f"IDLE HOLDER: {r['idle']['advice']}: {r['idle']['command']}")
    flight, seen = [], set()
    for r in rows:
        for o in r.get("inflight", []):
            k = (o.get("project"), o["journal"], o["key"])
            if r["verdict"] == "recoverable" and k not in seen:
                seen.add(k)
                flight.append(o)
    blocked = [r for r in rows if r["verdict"] == "blocked"]
    if blocked:
        return 2
    if not a.claim:
        return 0 if all(r["verdict"] in ("free", "mine") for r in rows) else (0 if not any(r["verdict"] == "recoverable" for r in rows) else 4)
    if flight and not a.acknowledge_inflight:
        print(f"HELD BACK: {len(flight)} native operation(s) were started and never confirmed; the vanished holder may have "
              "left Premiere mid-operation. Claim again with --acknowledge-inflight once you will run the build with "
              "--resume (it reads Premiere's real state before sending anything).")
        return 2
    ns = argparse.Namespace(harness=a.harness, project=a.project, note=a.note or "recovered stale lease",
                            outstanding_cleared=False, premiere=a.premiere,
                            acknowledge_inflight=a.acknowledge_inflight)
    rc = cmd_claim(ns)
    if rc == 0 and flight:              # logged only once the claim really happened
        log_event(project, {"event": "recovery", "by": env, "inflight": flight,
                            "next": "native_build.py --resume reads the real state first"})
        print("next: native_build.py --resume (add --redo-unverified only after reading what Premiere holds).")
    return rc


TASK_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


def tasks_path(project):
    return Path(project) / ".film-editor" / "tasks.json"


def unresolved_workers(project, env):
    try:
        tasks = json.loads(tasks_path(project).read_text())["tasks"]
    except FileNotFoundError:
        return False
    for task in tasks.values():
        for run in (task.get("phase") or {}).get("runs", {}).values():
            if run.get("status") != "running":
                continue
            process = run.get("process")
            if process:
                workstation = run.get("workstation")
                if run.get("harness") != env["harness"] or (workstation and workstation != env.get("workstation")):
                    return True  # another harness or workstation must reconcile its own worker identity
                if not gone(process):
                    return True
            if not process and run.get("mechanism") != "inline":
                return True
    return False


def task_view(t, env, project=None):
    """(label, reason) for a task: done | running | running (yours) | abandoned — reclaimable |
    abandoned (owner still running) | running (owner cannot be checked)."""
    status, owner = t.get("status"), t.get("owner") or {}
    if status == "done":
        return "done", None
    if same_process(owner, env):
        return ("abandoned (yours)" if status == "abandoned" else "running (yours)"), None
    why = ("production thread retired after verified transfer" if retired_thread(project, owner.get("thread_id"))
           else gone(owner))
    if why:
        return "abandoned — reclaimable", why
    if status == "abandoned":
        return "abandoned (owner still running)", "reclaimable once that process exits"
    return ("running", None) if alive(owner) else ("running (owner cannot be checked)", None)


def task_views(project, env=None):
    env = env or environment()
    data = load(tasks_path(project), {"tasks": {}}) or {"tasks": {}}
    return [(t, *task_view(t, env, project)) for t in data.get("tasks", {}).values()]


def abandon_tasks(project, env, note):
    """At handoff: mark this process's running tasks as abandoned. Returns their ids."""
    path = tasks_path(project)
    if not path.exists():
        return []
    with locked(path):
        data = load(path, {"tasks": {}}) or {"tasks": {}}
        ids = []
        for t in data.get("tasks", {}).values():
            if t.get("status") == "running" and same_process(t.get("owner"), env):
                t.update(status="abandoned", updated_at=now())
                t.setdefault("history", []).append({"at": now(), "event": "abandoned", "note": note})
                ids.append(t["id"])
        if ids:
            save(path, data)
    return ids


def phase_paths(project, files):
    paths = []
    for raw in dict.fromkeys(files or []):
        path = (project / raw).resolve()
        if not path.is_relative_to(project) or path == project:
            raise ValueError(f"evidence must be a file inside the project: {raw}")
        paths.append(path.relative_to(project).as_posix())
    return paths


def phase_evidence(project, files, missing_ok=False):
    result = {}
    for rel in phase_paths(project, files):
        path = project / rel
        if not path.is_file() or path.stat().st_size == 0:
            if missing_ok and (not path.exists() or path.is_file()):
                result[rel] = None
                continue
            raise ValueError(f"missing or empty project evidence: {rel}")
        before = path.stat()
        with path.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        after = path.stat()
        if (not os.path.samestat(before, after) or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns or before.st_ctime_ns != after.st_ctime_ns):
            raise ValueError(f"project evidence changed while it was read: {rel}")
        result[rel] = digest
    return result


def phase_lease(project, env, phase, rebind=False):
    app = phase.get("application")
    if not app:
        return
    state, lease = lease_state(application_lease_path(app), env)
    generation = (lease or {}).get("generation")
    if state != "mine" or lease.get("project") != str(project) or type(generation) is not int:
        raise ValueError(f"this phase requires the current {app} lease for the project")
    if not rebind and phase.get("app_generation") != generation:
        raise ValueError(f"the {app} lease generation changed; reclaim the phase under the current lease")
    phase["app_generation"] = generation


def phase_route(a, harness, workstation=None):
    fallback = getattr(a, "fallback_model", None)
    alternative_effort = getattr(a, "fallback_effort", None)
    reason = getattr(a, "routing_reason", None)
    preferred_harness = getattr(a, "preferred_harness", None)
    expected_digest = getattr(a, "routing_sha256", None)
    if any((fallback, alternative_effort, reason, preferred_harness)) and not (fallback and reason and a.routing):
        raise ValueError("a model substitution needs a discovered routing snapshot, fallback model and reason")
    if not a.routing:
        if a.model or a.effort or expected_digest:
            raise ValueError("a requested model or effort needs the harness's discovered options")
        return {"requested_model": "unknown", "requested_effort": "unknown"}
    snapshot = Path(a.routing).read_bytes()
    digest = hashlib.sha256(snapshot).hexdigest()
    if expected_digest and digest != expected_digest:
        raise ValueError("the saved routing snapshot changed; supply a fresh --routing snapshot explicitly")
    routing = json.loads(snapshot)
    if not isinstance(routing, dict) or routing.get("harness") != harness or not isinstance(routing.get("models"), dict):
        raise ValueError("routing must list model IDs and available efforts for this harness")
    if workstation and routing.get("workstation", workstation) != workstation:
        raise ValueError("the routing snapshot belongs to a different workstation")
    model = fallback or a.model or routing.get("default_model")
    efforts = routing["models"].get(model) if isinstance(model, str) else None
    if not isinstance(efforts, list) or not all(isinstance(effort, str) and effort for effort in efforts):
        raise ValueError("requested, fallback or default model is absent from the discovered options")
    desired = {"mechanical": "low", "standard": "medium", "complex": "high"}[a.profile]
    if fallback:
        wanted = a.effort if a.effort not in {None, "unknown"} else desired
        if alternative_effort and alternative_effort not in efforts:
            raise ValueError("fallback effort is absent from the discovered options")
        if a.effort not in {None, "unknown"} and wanted not in efforts and not alternative_effort:
            raise ValueError("the fallback cannot preserve the preferred effort; select an available fallback effort explicitly")
        selected = alternative_effort or (wanted if wanted in efforts else "unknown")
        preferred = {"harness": preferred_harness or harness, "model": a.model or "unknown", "effort": a.effort or "unknown"}
        if preferred == {"harness": harness, "model": model, "effort": selected}:
            raise ValueError("the selected fallback is the preferred route; choose a different model or effort")
        return {"requested_model": model, "requested_effort": selected,
                "routing_substitution": {"preferred": preferred, "reason": reason, "reason_source": "operator-reported",
                                         "discovery_sha256": digest}}
    if a.effort and a.effort not in efforts:
        raise ValueError("requested effort is absent from the discovered options")
    return {"requested_model": model, "requested_effort": a.effort or (desired if desired in efforts else "unknown")}


def phase_start(project, a, env, tasks):
    if not a.criteria:
        if a.max_workers is not None or a.application:
            raise ValueError("phase worker and application settings require --criteria")
        return None
    criteria = phase_paths(project, a.criteria)
    if a.max_workers is not None and a.max_workers < 1:
        raise ValueError("--max-workers must be positive")
    if a.application:
        if any(t.get("status") != "done" and (t.get("phase") or {}).get("application") == a.application
               for t in tasks.values()):
            raise ValueError(f"another phase still records work on {a.application}")
    phase = {"criteria": criteria, "baseline": phase_evidence(project, criteria, missing_ok=True),
             "max_workers": a.max_workers or 1, "peak_workers": 0, "application": a.application, "runs": {}}
    phase_lease(project, env, phase, rebind=True)
    return phase


def worker_activity(project, run):
    """One observation of declared files and an explicitly attributed PID, without inspecting its argv."""
    from session_checkpoint import file_state

    process = run.get("process")
    state, cpu = None, None
    if process:
        pid, started = process["pid"], process["pid_started"]
        state = proc_status(pid, started)["state"]
        if state == "alive":
            cpu = (sh("ps", "-o", "time=", "-p", str(pid)) or "").strip() or None
            if proc_status(pid, started)["state"] != "alive":
                cpu = None
    samples = {rel: file_state(project / rel) for rel in phase_paths(project, run.get("watch") or run["outputs"])}
    previous = run.get("activity") or {}
    changed = samples != previous.get("files") or (cpu is not None and cpu != previous.get("cpu"))
    stamp = now()
    return dict(observed_at=stamp, last_change=stamp if changed else previous.get("last_change", stamp),
                files=samples, process_state=state, cpu=cpu)


def phase_worker(project, a, env, task, tasks):
    phase = task.get("phase")
    if not phase or task["status"] != "running":
        raise ValueError("worker runs require a running phase")
    if not a.run_id or not a.worker_id:
        raise ValueError("give the actual worker and owned run IDs")
    runs = phase["runs"]
    if a.action == "dispatch":
        all_runs = [row for t in tasks.values() for row in (t.get("phase") or {}).get("runs", {}).items()]
        if any(run_id == a.run_id or (r["worker_id"] == a.worker_id and r["status"] == "running")
               for run_id, r in all_runs):
            raise ValueError("the run ID or a running worker with that ID is already recorded")
        from session_checkpoint import current_allowance

        inline = a.mechanism == "inline"
        if inline and any((a.fallback_model, a.fallback_effort, a.routing_reason, a.preferred_harness)):
            raise ValueError("model substitution is only for delegated worker runs")
        mode = current_allowance(project, env)["mode"]
        if mode == "handoff" or (not inline and mode == "no-new-workers"):
            raise ValueError("account allowance requires checkpointing and finishing or handing off current work")
        if not inline and mode == "finish-current" and any(r["status"] == "running" and r["mechanism"] != "inline"
                                                           for _, r in all_runs):
            raise ValueError("finish the active worker before launching another at this account allowance")
        active = sum(r["status"] == "running" and r["mechanism"] != "inline" for r in runs.values())
        if inline and any(r["mechanism"] == "inline" and r["status"] == "running" for _, r in all_runs):
            raise ValueError("the orchestrator already has an active inline task for this project")
        if not inline and active >= phase["max_workers"]:
            raise ValueError("the phase's concurrent worker limit is already reached")
        for dependency in a.prerequisite_runs or []:
            prior = runs.get(dependency) or {}
            if prior.get("status") != "done" or not prior.get("evidence"):
                raise ValueError(f"dependency {dependency} has no verified completion")
            try:
                current = phase_evidence(project, prior["outputs"])
            except (OSError, ValueError) as err:
                raise ValueError(f"dependency {dependency} lost its evidence: {err}") from err
            if any(prior["evidence"].get(name) != digest for name, digest in current.items()):
                raise ValueError(f"dependency {dependency} evidence changed after completion")
        if a.needs_premiere:
            lease = load(PREMIERE_LEASE) or {}
            if not (inline and lease.get("project") == str(project) and same_process(lease.get("holder"), env)
                    and alive(lease["holder"])):
                raise ValueError("this task requires the orchestrator's current Premiere lease for this project")
        if not (a.mechanism and a.files) or (a.budget_tokens is not None and a.budget_tokens < 1):
            raise ValueError("give the worker mechanism and owned outputs, with a positive token budget when available")
        outputs = phase_paths(project, a.files)
        occupied = {unicodedata.normalize("NFC", p).casefold() for _, r in all_runs if r["status"] == "running"
                    for p in r["outputs"]}
        if any(unicodedata.normalize("NFC", p).casefold() in occupied for p in outputs):
            raise ValueError("another active worker owns a declared output")
        runs[a.run_id] = {"worker_id": a.worker_id, "harness": env["harness"], "mechanism": a.mechanism,
                         "workstation": env.get("workstation"),
                         "profile": a.profile, "status": "running", "started_at": now(),
                         "dependencies": a.dependencies or [], "outputs": outputs,
                         "reserved": a.reserve, "watch": phase_paths(project, a.watch or outputs),
                         "baseline": phase_evidence(project, list(dict.fromkeys(outputs + phase["criteria"])), missing_ok=True),
                         "budget_tokens": a.budget_tokens if a.budget_tokens is not None else "unknown",
                         **phase_route(a, env["harness"], env.get("workstation"))}
        phase["peak_workers"] = max(active + (not inline), phase.get("peak_workers", 0))
    else:
        run = runs.get(a.run_id)
        if not run or run["status"] != "running":
            raise ValueError("no active worker matches the supplied worker and run IDs")
        if run.get("workstation") and run["workstation"] != env.get("workstation"):
            raise ValueError("reconcile the run on its recorded workstation before changing its record")
        foreign_harness = run.get("harness") != env["harness"]
        if foreign_harness:
            if not (run.get("harness") and run.get("workstation")):
                raise ValueError("the originating harness must reconcile this run; its local process provenance is unknown")
            if not (a.action == "complete-worker" and a.outcome in {"failed", "cancelled"}
                    and a.reconciled and (a.note or "").strip()):
                raise ValueError("only the originating harness can attach, observe or complete this run successfully; "
                                 "confirm it stopped or never started, then record a reconciled failure or cancellation")
            if a.pid is not None or a.evidence or a.reuse_evidence or a.actual_model or a.actual_effort or a.observed_tokens is not None:
                raise ValueError("cross-harness reconciliation records a stopped attempt and reason only")
        if a.action == "attach-worker":
            if not run.get("reserved") or any(r["worker_id"] == a.worker_id and r["status"] == "running"
                                               for other in tasks.values() for r in (other.get("phase") or {}).get("runs", {}).values()):
                raise ValueError("attach needs an unattached reservation and a unique actual worker ID")
            run.update(worker_id=a.worker_id, reserved=False, attached_at=now())
        elif run["worker_id"] != a.worker_id:
            raise ValueError("no active worker matches the supplied worker and run IDs")
        if a.action in ("attach-worker", "observe-worker"):
            if a.pid is not None:
                if a.pid < 1:
                    raise ValueError("process ID must be positive")
                previous = run.get("process")
                if previous and previous["pid"] != a.pid and proc_status(previous["pid"], previous["pid_started"])[
                        "state"] in {"alive", "unknown"}:
                    raise ValueError("a live or unverified subprocess is already recorded for this worker")
                info = proc_status(a.pid, previous["pid_started"] if previous and previous["pid"] == a.pid else None)
                if info["state"] != "alive" or not info.get("started"):
                    raise ValueError("process identity could not be verified")
                run["process"] = {"pid": a.pid, "pid_started": info["started"]}
            run["activity"] = worker_activity(project, run)
            if a.note:
                run["progress_note"] = a.note
            return
        if run.get("reserved"):
            if a.outcome == "done":
                raise ValueError("attach the actual worker identity before accepting its output")
            if not (a.reconciled and (a.note or "").strip()):
                raise ValueError("reconcile the unattached reservation with the host and record the reason before releasing it")
        if (process := run.get("process")) and proc_status(
                process["pid"], process["pid_started"])["state"] in {"alive", "unknown"}:
            raise ValueError("the recorded subprocess is still live or unverified; reconcile it before releasing ownership")
        if a.observed_tokens is not None and a.observed_tokens < 0:
            raise ValueError("an observed token count must be nonnegative")
        if (a.outcome == "done" and not a.evidence) or (a.outcome != "done" and not (a.note or "").strip()):
            raise ValueError("record completion evidence or describe why the run stopped")
        evidence = phase_evidence(project, a.evidence)
        if a.outcome == "done" and not set(run["outputs"]).issubset(evidence):
            raise ValueError("completion evidence must include the worker's declared outputs")
        if a.outcome == "done" and not a.reuse_evidence and any(run["baseline"].get(p) == digest for p, digest in evidence.items()):
            raise ValueError("worker evidence predates dispatch; record intentional reuse explicitly")
        over_budget = run["budget_tokens"] != "unknown" and a.observed_tokens is not None and a.observed_tokens > run["budget_tokens"]
        run.update(status=a.outcome, finished_at=now(), evidence=evidence, reuse_evidence=a.reuse_evidence, note=a.note or "")
        if foreign_harness:
            run["reconciled_by"] = {**owner_of(env), "workstation": env["workstation"]}
            for key, default in (("actual_model", "unknown"), ("actual_effort", "unknown"),
                                 ("observed_tokens", "unknown"), ("over_budget", False)):
                run.setdefault(key, default)
        else:
            run.update(over_budget=over_budget, actual_model=a.actual_model or "unknown", actual_effort=a.actual_effort or "unknown",
                       observed_tokens=a.observed_tokens if a.observed_tokens is not None else "unknown")
    task["updated_at"] = now()


def cmd_task(a):
    env = environment(a.harness)
    project = project_dir(a.project)
    path = tasks_path(project)
    if a.action == "list":
        views = task_views(project, env)
        if not views:
            print("no tasks recorded")
        for t, view, why in views:
            print(f"{t['id']}: {view}" + (f" ({why})" if why else "") + f" — owner {describe(t.get('owner'))}; "
                  f"files: {', '.join(t.get('files') or []) or 'none listed'}; updated {t.get('updated_at')}"
                  + (f"; note: {t['note']}" if t.get("note") else ""))
            if t.get("phase"):
                print(json.dumps(t["phase"], indent=1))
        return 0
    if not a.id or not TASK_ID.fullmatch(a.id):
        print("--id must be a slug: lower-case letters, digits, '.', '_' or '-', at most 64 characters")
        return 1
    if not require_authorised(env):
        return 2
    state, initial_lease = lease_state(lease_path(project), env)
    if state != "mine":
        print(f"BLOCKED: you do not hold the project lease (it is {state}). Claim it first, or run `check` to see who has it.")
        return 2
    me = owner_of(env)
    with locked(path):
        data = load(path, {"tasks": {}}) or {"tasks": {}}
        tasks = data.setdefault("tasks", {})
        t = tasks.get(a.id)
        stamp = now()
        if a.action == "start":
            if t and t.get("phase"):
                print(f"BLOCKED: phase {a.id} already exists. Resume its recorded work or use a new phase ID.")
                return 2
            if t and t.get("status") != "done" and not same_process(t.get("owner"), env):
                view, why = task_view(t, env)
                print(f"BLOCKED: task {a.id} is {view}, owner {describe(t.get('owner'))}"
                      + (". Use `task reclaim` to take it over." if view == "abandoned — reclaimable" else "."))
                return 2
            history = (t or {}).get("history", []) + [{"at": stamp, "event": "start", "by": me}]
            tasks[a.id] = {"id": a.id, "status": "running", "owner": me, "files": list(dict.fromkeys(a.files or [])),
                           "note": a.note or "", "started_at": stamp, "updated_at": stamp, "history": history}
            phase = phase_start(project, a, env, tasks)
            if phase:
                tasks[a.id]["phase"] = phase
        else:
            if not t:
                print(f"no task {a.id}; start it first")
                return 1
            if a.action == "done" and t.get("status") == "done" and (phase := t.get("phase")):
                if phase_evidence(project, phase["criteria"]) != phase.get("evidence"):
                    raise ValueError("completed phase evidence changed; start a new phase to record the revision")
                print(f"phase {a.id} is already complete")
                return 0
            if a.action == "reclaim":
                if same_process(t.get("owner"), env):
                    if phase := t.get("phase"):
                        if t.get("status") == "done":
                            raise ValueError("the phase is already complete")
                        phase_lease(project, env, phase, rebind=True)
                        t.update(status="running", updated_at=stamp)
                        t.setdefault("history", []).append({"at": stamp, "event": "reclaim", "by": me})
                        save(path, data)
                    print(f"task {a.id} is already yours")
                    return 0
                if t.get("status") == "done":
                    print(f"task {a.id} is done; start it again instead")
                    return 1
                owner = t.get("owner") or {}
                retired = retired_thread(project, owner.get("thread_id"))
                why = "production thread retired after verified transfer" if retired and not unresolved_workers(project, env) else gone(owner)
                if not why:
                    print(f"BLOCKED: the owner of {a.id} ({describe(t.get('owner'))}) is still running or cannot be checked.")
                    return 2
                if phase := t.get("phase"):
                    phase_lease(project, env, phase, rebind=True)
                t.setdefault("history", []).append({"at": stamp, "event": "reclaim", "from": t.get("owner"), "by": me, "reason": why})
                t.update(owner=me, status="running", updated_at=stamp)
                log_event(project, {"event": "task-reclaim", "task": a.id, "from": t["history"][-1]["from"], "by": env,
                                    "reason": why, "files": t.get("files", [])})
            elif not same_process(t.get("owner"), env):
                view, _ = task_view(t, env)
                print(f"BLOCKED: task {a.id} belongs to {describe(t.get('owner'))} ({view}).")
                return 2
            elif phase := t.get("phase"):
                phase_lease(project, env, phase)
            if a.files:
                t["files"] = list(dict.fromkeys((t.get("files") or []) + a.files))
            if a.note is not None:
                t["note"] = a.note
            if a.action == "done":
                if phase := t.get("phase"):
                    if any(r["status"] == "running" for r in phase["runs"].values()):
                        raise ValueError("phase still has active worker runs")
                    evidence = phase_evidence(project, phase["criteria"])
                    if not a.reuse_evidence and any(phase["baseline"].get(p) == digest for p, digest in evidence.items()):
                        raise ValueError("phase evidence predates the phase; record intentional reuse explicitly")
                    incidental, owned = {}, {}
                    for run in sorted(phase["runs"].values(), key=lambda r: r.get("finished_at", "")):
                        if run["status"] == "done":
                            for name, digest in run["evidence"].items():
                                (owned if name in run["outputs"] else incidental)[name] = digest
                    verified = incidental | owned
                    if verified and phase_evidence(project, verified) != verified:
                        raise ValueError("worker evidence changed after completion")
                    phase.update(evidence=evidence, reuse_evidence=a.reuse_evidence)
                t["status"] = "done"
            elif a.action in ("dispatch", "complete-worker", "attach-worker", "observe-worker"):
                state, current = lease_state(lease_path(project), env)
                if (state != "mine" or not current or current.get("project") != str(project)
                        or current.get("generation") != (initial_lease or {}).get("generation")):
                    raise ValueError("the project lease changed while waiting for the task ledger")
                phase_worker(project, a, env, t, tasks)
            elif a.action == "update" and t.get("status") == "abandoned":
                t["status"] = "running"
            t["updated_at"] = stamp
            if a.action != "reclaim":
                t.setdefault("history", []).append({"at": stamp, "event": a.action})
        save(path, data)
    t = tasks[a.id]
    print(f"task {a.id}: {t['status']} — files: {', '.join(t['files']) or 'none listed'}")
    return 0


CONNECTOR = DATA / "connector.json"     # per machine: {"node": ..., "server": ...} for the premiere-connector MCP server
TEMPLATES = {"mcp.json", "codex-config.toml"}


def connector_paths():
    """(node, server) for the premiere-connector MCP server on this machine, or None if not configured.
    Environment variables win over FILM_EDITOR_HOME/connector.json."""
    cfg = load(CONNECTOR, {}) or {}
    node = os.environ.get("FILM_EDITOR_CONNECTOR_NODE") or cfg.get("node")
    server = os.environ.get("FILM_EDITOR_CONNECTOR_SERVER") or cfg.get("server")
    return (str(Path(node).expanduser()), str(Path(server).expanduser())) if node and server else None


def rendered(source):
    """Bytes an adapter should contain: templates get this machine's connector paths filled in.
    None when a template needs a connector that is not configured."""
    text = source.read_text()
    if source.name not in TEMPLATES:
        return text.encode()
    paths = connector_paths()
    if not paths:
        return None
    for key, value in zip(("NODE", "SERVER"), paths):
        text = text.replace('"{{%s}}"' % key, json.dumps(value))   # a JSON string is also a valid TOML basic string
    return text.encode()


def adapters(project):
    """(name, path in the project, source, kind). Config files are copied (templates rendered first), so a
    harness that writes project settings cannot change the canonical files; the skill and AGENTS.md are links."""
    h = SKILL / "assets" / "harness"
    items = [
        ("claude skill", project / ".claude" / "skills" / "splice87", SKILL, "link"),
        ("claude deny rules", project / ".claude" / "settings.json", h / "claude-settings.json", "copy"),
        ("claude connector", project / ".mcp.json", h / "mcp.json", "copy"),
        ("codex connector", project / ".codex" / "config.toml", h / "codex-config.toml", "copy"),
    ]
    if (project / "CLAUDE.md").exists():
        items.append(("codex instructions", project / "AGENTS.md", Path("CLAUDE.md"), "link"))
    return items


def adapter_ok(path, source, kind):
    if kind == "link":
        if not path.is_symlink():
            return False
        target = Path(os.readlink(path))
        # the skill may be reached through an install symlink (~/.agents/skills/film-editor -> repo): compare real paths
        return target == source or (source.is_absolute() and path.resolve() == source.resolve())
    try:
        want = rendered(source)
        return want is not None and path.is_file() and not path.is_symlink() and path.read_bytes() == want
    except OSError:
        return False


def check_links(project):
    return [(name, adapter_ok(path, source, kind), path) for name, path, source, kind in adapters(Path(project))]


def cmd_link(a):
    project = project_dir(a.project)
    rc = 0
    for name, path, source, kind in adapters(project):
        rel = path.relative_to(project)
        if kind == "copy" and rendered(source) is None:
            print(f"NOT SET  {name}: {rel} needs the premiere-connector paths; run "
                  "`session.py connector --node PATH --server PATH` (or set FILM_EDITOR_CONNECTOR_NODE/_SERVER)")
            rc = 3 if rc in (0, 3) else rc
        elif adapter_ok(path, source, kind):
            print(f"ok       {name}: {rel}")
        elif a.check:
            print(f"missing  {name}: {rel}" if not (path.exists() or path.is_symlink()) else f"differs  {name}: {rel}")
            rc = 2
        elif kind == "copy" and path.is_symlink() and Path(os.readlink(path)) == source:
            path.unlink()                    # an adapter made by an earlier version of this script
            path.write_bytes(rendered(source))
            print(f"copied   {name}: {rel} (was a link to the shared file)")
        elif path.exists() or path.is_symlink():
            print(f"SKIPPED  {name}: {rel} exists and differs from the adapter; merge it by hand, keeping the deny list")
            rc = 2
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            if kind == "link":
                path.symlink_to(source)
            else:
                path.write_bytes(rendered(source))
            print(f"{'linked' if kind == 'link' else 'copied':<8} {name}: {rel}")
    return rc


def cmd_connector(a):
    """Record (or check) where this machine's premiere-connector MCP server lives. Writes only FILM_EDITOR_HOME."""
    if a.check or not (a.node or a.server):
        paths = connector_paths()
        if not paths:
            print(f"premiere-connector: not configured ({CONNECTOR} missing or incomplete). "
                  "Premiere work is unavailable until it is; analysis, music and QA scripts still work.")
            return 3
        missing = [p for p in paths if not Path(p).is_file()]
        print(f"premiere-connector: node {paths[0]} · server {paths[1]}"
              + (f" · MISSING: {', '.join(missing)}" if missing else " · files present (configuration only: "
                 "`preflight --project <root>` proves it live)"))
        return 3 if missing else 0
    if not (a.node and a.server):
        print("pass both --node and --server")
        return 2
    node, server = (Path(p).expanduser().resolve() for p in (a.node, a.server))
    missing = [str(p) for p in (node, server) if not p.is_file()]
    if missing:
        print(f"not recorded: {', '.join(missing)} not found")
        return 2
    save(CONNECTOR, {"node": str(node), "server": str(server)})
    print(f"recorded {CONNECTOR}: node {node} · server {server}. Run `link --project <root>` to (re)write project adapters.")
    return 0


def cmd_preflight(a):
    """Production-startup check before any Premiere work, run by the single operator (the session that will
    hold the Premiere lease). Starts the connector through scripts/premiere_client.py, so it proves the server,
    the panel and the client-side deny list live, not only that configuration files exist."""
    return preflight(a, project_dir(a.project))[0]


def preflight(a, project):
    """(exit code, probe report or None). Prints the preflight lines."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import premiere_client as prc
    blockers, notes = [], []
    paths = connector_paths()
    if not paths or any(not Path(x).is_file() for x in paths):
        print("connector   : NOT CONFIGURED or files missing; run `session.py connector --check`")
        print("result      : unavailable — Premiere work is unavailable; analysis, music and QA still work")
        return 3, None
    print(f"connector   : node {paths[0]} · server {paths[1]}")
    env = environment(a.harness)
    port = port_owner(env)
    print(f"port {PORT}   : {port['state']}" + (f" — pid {port['pid']}, {port['harness']}" if port["state"] in ("mine", "other") else ""))
    if port["state"] == "other":
        print(f"BLOCKED: connector port {PORT} belongs to another session (pid {port['pid']}). That session is the "
              "Premiere operator; this one is not. Do not start a second server, do not kill it, do not probe through it.")
        print("result      : blocked")
        return 2, None
    if port["state"] == "unknown":
        notes.append("listeners on the connector port cannot be inspected here; make sure no other session operates Premiere")
    if env["harness"] in ("claude-code", "codex"):
        deny = deny_rules(env, project)
        print(f"deny list   : {'harness rules in ' + deny if deny else 'NOT CONFIGURED for this harness'}")
        if not deny:
            blockers.append("the harness deny rules are not configured: run `link` in the project before any Premiere "
                            "work (the client below enforces them, the harness's own connector tools would not)")
    else:
        notes.append(f"harness not identified ({env['harness']}): only the client-side deny list was checked")
    try:
        r = prc.probe(project, wait=a.wait, timeout=a.timeout)
    except prc.ClientError as e:
        label = {3: "unavailable", 4: "timeout", 5: "not connected"}.get(e.code, "blocked")
        print(f"live probe  : FAILED — {e}")
        for n in notes:
            print(f"NOTE: {n}")
        print(f"result      : {label}")
        return (e.code if e.code in (3, 4, 5) else 2), None
    print(f"live probe  : get_status connected · {len(r['refused'])}/{len(r['checked'])} denied tools refused by "
          "the client without reaching the server")
    print(f"project     : {r.get('project') or 'NONE — get_status names no active project'}")
    first = r["status"].strip().splitlines()
    if first:
        print("get_status  : " + " ".join(l.strip() for l in first)[:240])
    if r["server_exposes_denied"]:
        notes.append("the server still offers " + ", ".join(r["server_exposes_denied"]) + "; the client refuses them, "
                     "and the harness deny rules must too")
    for n in notes:
        print(f"NOTE: {n}")
    for b in blockers:
        print(f"BLOCKED: {b}")
    print("result      : " + ("blocked" if blockers else "ready — this session may operate Premiere once it holds the Premiere lease"))
    return (2 if blockers else 0), r


def exclusive_premiere(env, project):
    """Problems that stop this session from being the one Premiere operator (empty when it is): it must hold the
    machine-wide Premiere lease, for this project, at an unchanged generation; no other session may own the
    connector port; and no other harness session may be open in the project."""
    problems = []
    state, lease = lease_state(PREMIERE_LEASE, env)
    if state != "mine":
        problems.append(f"the Premiere lease is {state}" + (f" (holder {describe(lease['holder'])})" if lease else ""))
    elif lease.get("project") != str(project):
        problems.append(f"the Premiere lease is yours but for another project ({lease.get('project')})")
    loss = lost(PREMIERE_LEASE, env, project)
    if loss:
        problems.append(loss)
    port = port_owner(env)
    if port["state"] == "other":
        problems.append(f"connector port {PORT} belongs to another session (pid {port['pid']})")
    elif port["state"] == "unknown":
        problems.append(f"listeners on connector port {PORT} cannot be inspected, so another operator cannot be ruled out")
    others = other_sessions(project, env)
    if others is None:
        problems.append("processes cannot be inspected, so another session in this project cannot be ruled out")
    elif others:
        problems.append("another session is open in this project: "
                        + ", ".join(f"pid {o['pid']} ({o['harness']})" for o in others))
    return problems


def lifecycle_ensure(project, expect, wait=45.0, timeout=None, acknowledge_inflight=False):
    """Launch Premiere if needed, connect (auto-start agent), and open or create the production's own project —
    refusing whenever another project is open or another harness holds Premiere (app_lifecycle.py)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import app_lifecycle as al
    if al.fake_boundary():
        print("lifecycle   : skipped (test boundary: no real application is launched)")
        return 0
    rec = al.discover().get("premiere")
    if not rec:
        print("lifecycle   : Premiere Pro is not installed")
        return 5
    try:
        al.lease_gate()
        al.claim_premiere(project, acknowledge_inflight=acknowledge_inflight)   # lease first: no other harness can launch or open meanwhile
        conn = al.Connector(str(project), timeout=timeout or 60.0, connect_wait=max(wait, 45.0))
        r = al.ensure_project(project, expect, conn, rec, wait=max(wait, 60.0) * 4)
    except al.Refused as e:
        print(f"BLOCKED: {e}")
        return e.code
    except Exception as e:                      # connector configuration and transport errors
        print(f"BLOCKED: lifecycle error: {e}")
        return getattr(e, "code", 5)
    print(f"lifecycle   : {r['action']} — {r['project']}")
    return 0


def cmd_startup(a):
    """The mandatory production start of the single Premiere operator. Three checks, in order, each stopping
    the start: (1) the connector answers live and get_status reports the panel connected and names the active
    project (the expected one, with --expect-project); (2) every denied tool is refused before it reaches the
    server; (3) this session takes the exclusive Premiere lease (`claim --premiere`) and is verified to hold it
    alone. With --expect-project, step 0 (app_lifecycle.py) first launches Premiere if needed and opens or creates the
    production's own project when nothing else is open; the checks themselves mutate nothing."""
    try:                                   # drive-disconnection protection: a production on an unusable root is refused
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import production_roots as _pr
        root_problems = _pr.guard(a.project)
    except Exception as e:                 # noqa: BLE001 - an unreadable check refuses, it never passes silently
        root_problems = [f"the production root could not be checked ({e.__class__.__name__}: {e})"]
    if root_problems:
        for pr in root_problems:
            print(f"BLOCKED: production root: {pr}")
        print("startup     : NOT READY — the production's storage root is not usable (drive disconnected, swapped "
              "or ambiguous); reconnect it, never work from a stand-in folder (production_roots.py list)")
        return 2
    project = project_dir(a.project)
    print("-- install currency (install_currency.py; never updates anything)")
    cur, lines = install_currency()
    print_install(lines)
    accepted = (getattr(a, "accept_outdated", None) or "").strip()
    install_note = f"install {cur['verdict']}" if cur else "install currency unchecked"
    if cur and cur["verdict"] == "outdated":
        if len(accepted) < 8:
            print("BLOCKED: WARNING: outdated install. Update first (the command above; never automatic), or, on "
                  "the director's word, run startup again with --accept-outdated \"REASON\" (recorded).")
            print("startup     : NOT READY — outdated install")
            return 2
        log_event(project, {"event": "accept-outdated", "by": environment(a.harness), "reason": accepted,
                            "installed": cur["version"], "commit": cur.get("commit"),
                            "latest": cur["release"].get("latest"), "skill_dir": cur["skill_dir"]})
        print(f"WARNING: outdated install accepted for this start: {accepted!r} (logged in .film-editor/handoffs.jsonl)")
        install_note = f"install OUTDATED (accepted: {accepted})"
    if a.expect_project and not getattr(a, "no_lifecycle", False):
        print("-- 0. application lifecycle (app_lifecycle.py ensure)")
        rc = lifecycle_ensure(project, a.expect_project, wait=a.wait, timeout=a.timeout,
                              acknowledge_inflight=getattr(a, "acknowledge_inflight", False))
        if rc:
            print("startup     : NOT READY — the lifecycle step refused (reason above); no Premiere work")
            return rc
    print("-- 1-2. connector live, active project, deny list")
    rc, report = preflight(a, project)
    if rc:
        print("startup     : NOT READY — no Premiere work (fix the connector result above first)")
        return rc
    name = report.get("project")
    if not name:
        print("BLOCKED: get_status names no active project. Run startup with --expect-project so the lifecycle "
              "step opens or creates the production's own project; never switch away from another project.")
        print("startup     : NOT READY")
        return 2
    if a.expect_project and name != a.expect_project:
        print(f"BLOCKED: the active project is {name!r}, not {a.expect_project!r}. Stop; never switch projects.")
        print("startup     : NOT READY")
        return 2
    print("-- 3. exclusive Premiere lease")
    env = environment(a.harness)
    state, lease = lease_state(PREMIERE_LEASE, env)
    if state == "mine" and lease.get("project") == str(project) and lease_state(lease_path(project), env)[0] == "mine":
        print(f"lease       : already held (generation {lease.get('generation', 'unrecorded')})")
    else:
        rc = cmd_claim(argparse.Namespace(project=str(project), premiere=True, note=a.note or "startup",
                                          outstanding_cleared=False, harness=a.harness,
                                          acknowledge_inflight=getattr(a, "acknowledge_inflight", False)))
        if rc:
            print("startup     : NOT READY — the Premiere lease was not taken; work read-only")
            return 2
    problems = exclusive_premiere(environment(a.harness), project)
    for pr in problems:
        print(f"BLOCKED: {pr}")
    if problems:
        print("startup     : NOT READY — this session is not the only Premiere operator; mutate nothing")
        return 2
    print("-- 4. storage (storage.py preflight)")
    storage_line = "storage unchecked"
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import storage as st
        # Duplicates are informational and hash every same-size large file of every production (10 min on
        # 2026-12-24): `storage.py preflight` and `storage.py duplicates` report them, startup never waits for them.
        r = st.preflight(project, st.load_policy(), scan_duplicates=False)
        i, v = r["internal"], r["vault"]
        print(f"internal    : {i['free_gb']:.1f} GB free — {i['tier'].upper()}")
        print(f"vault       : {v['state']}" + (f" — {v['why']}" if v.get("why") else ""))
        for b in r["blockers"]:
            print(f"STORAGE: {b}")
        for w in r.get("lifecycle") or []:      # finished productions still on local storage (lifecycle.py)
            print(f"LIFECYCLE: {w}")
        if r.get("override") and r["ready"]:
            print(f"storage     : {r['override']['label']} — internal {r['override']['internal_free_gb']:.1f} GiB, "
                  f"floor {r['override']['floor_gb']:g} GiB")
        storage_line = (f"storage {r['override']['label']}" if r.get("override") and r["ready"] else
                        "storage READY" if r["ready"] else
                        "storage RESTRICTED: renders, exports, packages, imports and extraction are refused")
    except (Exception, SystemExit) as e:          # storage never blocks editing; it gates disk-intensive jobs itself
        print(f"storage     : unavailable ({e})")
    print(f"startup     : READY — sole Premiere operator for {project.name} ({name}); {storage_line}; {install_note}; "
          "run `check --premiere` before each batch of mutations")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--harness", choices=["claude-code", "codex"], help="say which harness this is when detection fails; recorded as an override")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("status", "claim", "check", "release", "handoff", "link", "recover"):
        s = sub.add_parser(name)
        s.add_argument("--project", required=name != "recover", help="project root (holds a .prproj or CLAUDE.md)")
        if name in ("status", "recover"):
            s.add_argument("--idle-hours", type=float, help="report a live holder silent this long as idle "
                           f"(default SPLICE87_IDLE_LEASE_HOURS or {IDLE_LEASE_HOURS:g}); it is never taken over")
        if name == "recover":
            s.add_argument("--app", choices=RECOVERABLE_APPS,
                           help="diagnose (and with --claim clear, if its holder is provably gone) an application lease")
            s.add_argument("--premiere", action="store_true", help="also diagnose the machine-wide Premiere lease")
            s.add_argument("--claim", action="store_true", help="take over a stale lease (nothing is stopped or killed)")
            s.add_argument("--release-own", action="store_true",
                           help="release this session's own uncertain Adobe operation lease, when osascript returned, "
                                "the operation lock is free and the application is not running or idle")
            s.add_argument("--generation", help="with --release-own: the exact generation token the lease records")
            s.add_argument("--acknowledge-inflight", action="store_true",
                           help="proceed although the vanished holder left native operations unconfirmed (resume reads Premiere first)")
            s.add_argument("--transfer-thread", help="retire an ended Codex thread before claiming its production")
            s.add_argument("--from-generation", type=int, help="exact outgoing project lease generation")
            s.add_argument("--from-premiere-generation", type=int, help="exact outgoing Premiere lease generation")
            s.add_argument("--confirm-quiescent", action="store_true", help="confirm outgoing jobs and continuations have stopped")
            s.add_argument("--saved-project", help="the verified saved production file inside the project")
            s.add_argument("--saved-sha256", help="independently verified SHA-256 of that save")
            s.add_argument("--note", default="")
            s.add_argument("--json", action="store_true")
        if name in ("claim", "release", "check"):
            s.add_argument("--premiere", action="store_true", help="also take, or only give up, the single Premiere editing lease")
        if name in ("status", "check"):
            s.add_argument("--generation", type=int, help="the project-lease generation this session last held (printed by claim)")
        if name == "claim":
            s.add_argument("--acknowledge-inflight", action="store_true",
                           help="take over a stale lease although its vanished holder left native operations unconfirmed")
            s.add_argument("--note", default="")
            s.add_argument("--outstanding-cleared", action="store_true",
                           help="The director has confirmed that what earlier handoffs left running has stopped")
        if name == "handoff":
            s.add_argument("--to", required=True, help="where work continues, e.g. 'codex' or 'claude-code personal'")
            s.add_argument("--continuations", required=True,
                           help="'none', or what can outlive this process: cron, loops, scheduled wake-ups, cloud tasks, other processes")
            s.add_argument("--agents", required=True,
                           help="'none', or sub-agents inside this session's process (they end when it exits)")
            s.add_argument("--acknowledge", action="store_true")
            s.add_argument("--note", default="")
        if name == "link":
            s.add_argument("--check", action="store_true")
    s = sub.add_parser("task", help="lightweight ledger of work in progress, so abandoned work can be found and reclaimed")
    s.add_argument("action", choices=["start", "update", "done", "list", "reclaim", "dispatch", "complete-worker", "attach-worker", "observe-worker"])
    s.add_argument("--project", required=True)
    s.add_argument("--id", help="short slug, e.g. shot-catalogue")
    s.add_argument("--files", nargs="+", help="files this task writes (added to the list)")
    s.add_argument("--note", help="what it is doing or where it stopped")
    s.add_argument("--criteria", nargs="+", help="required project evidence files for a phase")
    s.add_argument("--max-workers", type=int, help="maximum active worker runs for a phase (default 1)")
    s.add_argument("--application", choices=["premiere"])
    s.add_argument("--worker-id")
    s.add_argument("--reserve", action="store_true", help="reserve ownership before spawning a delegated worker")
    s.add_argument("--needs-premiere", action="store_true")
    s.add_argument("--watch", nargs="+", help="paths within the project to observe as incremental progress")
    s.add_argument("--pid", type=int, help="PID explicitly attributed to this worker by the coordinator")
    s.add_argument("--run-id")
    s.add_argument("--mechanism")
    s.add_argument("--profile", choices=["mechanical", "standard", "complex"], default="standard")
    s.add_argument("--routing", help="JSON from harness discovery with harness, models, and default_model")
    s.add_argument("--routing-sha256", help="require the exact saved discovery snapshot digest")
    s.add_argument("--model")
    s.add_argument("--effort")
    s.add_argument("--fallback-model", help="explicit discovered substitute model for a new delegated run")
    s.add_argument("--fallback-effort", help="explicit discovered substitute effort if the preference is unavailable")
    s.add_argument("--preferred-harness", choices=["claude-code", "codex"], help="harness of the prior preference")
    s.add_argument("--routing-reason", choices=["unavailable", "quota"], help="observed reason for the substitution")
    s.add_argument("--actual-model")
    s.add_argument("--actual-effort")
    s.add_argument("--dependencies", nargs="+")
    s.add_argument("--prerequisite-runs", nargs="+", help="completed run IDs whose owned evidence must still match")
    s.add_argument("--reconciled", action="store_true", help="the coordinator verified the unattached reservation with the host")
    s.add_argument("--budget-tokens", type=int)
    s.add_argument("--observed-tokens", type=int)
    s.add_argument("--evidence", nargs="+")
    s.add_argument("--outcome", choices=["done", "failed", "cancelled"], default="done")
    s.add_argument("--reuse-evidence", action="store_true", help="explicitly accept existing evidence for this completion")
    import session_checkpoint
    session_checkpoint.add_parser(sub.add_parser("checkpoint", help="private usage-aware harness continuity"))
    s = sub.add_parser("connector", help="record or check where this machine's premiere-connector MCP server lives")
    s.add_argument("--node", help="path to the node binary that runs the server")
    s.add_argument("--server", help="path to the server entry point (prmcp: dist/server.js)")
    s.add_argument("--check", action="store_true")
    s = sub.add_parser("preflight", help="mandatory before Premiere work: live get_status probe and denied-tool refusal check")
    s.add_argument("--project", required=True, help="project root (holds a .prproj or CLAUDE.md)")
    s.add_argument("--wait", type=float, default=15.0, help="seconds to wait for the Premiere panel to connect")
    s.add_argument("--timeout", type=float, help="seconds per connector call (default 90)")
    s = sub.add_parser("startup", help="mandatory production start: connector + active project, deny-list refusal, "
                                       "exclusive Premiere lease")
    s.add_argument("--project", required=True, help="project root (holds a .prproj or CLAUDE.md)")
    s.add_argument("--expect-project", help="the Premiere project that must be active, e.g. 'My Film.prproj'")
    s.add_argument("--wait", type=float, default=15.0, help="seconds to wait for the Premiere panel to connect")
    s.add_argument("--timeout", type=float, help="seconds per connector call (default 90)")
    s.add_argument("--note", default="", help="recorded with the lease claim")
    s.add_argument("--no-lifecycle", action="store_true", help="skip the automatic launch/connect/open-or-create step")
    s.add_argument("--acknowledge-inflight", action="store_true",
                   help="take over a stale Premiere lease although its vanished holder left native operations unconfirmed")
    s.add_argument("--accept-outdated", metavar="REASON",
                   help="report READY although the install is older than the latest approved release (the "
                        "director's word; the reason is logged)")
    s = sub.add_parser("authorise")
    s.add_argument("--label", required=True)
    s.add_argument("--basis", required=True, help="what the director said, quoted, and when")
    s.add_argument("--scope", default="film-editor work only")
    a = p.parse_args(argv)
    if a.cmd == "checkpoint":
        return session_checkpoint.command(a)
    if a.cmd == "task":
        try:
            return cmd_task(a)
        except (ValueError, OSError) as e:
            print(f"BLOCKED: {e}")
            return 2
    return {"status": cmd_status, "authorise": cmd_authorise, "claim": cmd_claim, "check": cmd_check,
            "release": cmd_release, "handoff": cmd_handoff, "link": cmd_link, "connector": cmd_connector,
            "preflight": cmd_preflight, "startup": cmd_startup, "recover": cmd_recover}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
