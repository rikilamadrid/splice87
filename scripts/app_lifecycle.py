#!/usr/bin/env python3
"""Adobe application lifecycle for SPLICE87: discover, launch, wait for real readiness, connect the Premiere
Connector, create or open the production's own project, verify identity, and quit only what this session owns.

Standard library only. Reuses premiere_client.py (connector, deny list) and session.py (leases). It never sends
keystrokes, never signals an Adobe process and never closes, switches or quits a project it cannot prove is its
own: an unknown state is refused and escalated (regression: 2026-12-02, a quit sent while an unrelated personal
project was open). See references/app-lifecycle.md.

  app_lifecycle.py discover                       installed Adobe apps, versions, executables, running state
  app_lifecycle.py status   --project ROOT        Premiere running? connector? open projects? agent installed?
  app_lifecycle.py ensure   --project ROOT --expect-project "Film.prproj" [--no-create] [--wait 180]
  app_lifecycle.py agent    status | install --zxp PATH      the connector's auto-start agent (Premiere closed)
  app_lifecycle.py yield-disposable --project ROOT --expect-project "Fixture.prproj"
      Back up, save and close an idle, owned fixture and release its Premiere lease.
  app_lifecycle.py quit     --project ROOT        quit Premiere only when every open project is this session's own
  app_lifecycle.py quit     --project ROOT --saved-project FILE --saved-sha256 SHA256
      After verifying a fresh native save, quit with the existing leases and verify that the saved bytes survive.
      Premiere's own save prompt still applies. Use this immediately after save and readback.

Exit codes: 0 ok · 2 refused (unrelated or unknown state, lease) · 3 connector not configured · 4 timeout ·
5 connector/agent failure (escalate) · 6 identity mismatch after open/create.
"""
import argparse, json, os, plistlib, re, shutil, subprocess, sys, tempfile, time, unicodedata
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import premiere_client as pc  # noqa: E402
import production_roots as production_storage  # noqa: E402

APPS = {"premiere": "Adobe Premiere Pro", "after-effects": "Adobe After Effects",
        "photoshop": "Adobe Photoshop", "illustrator": "Adobe Illustrator", "media-encoder": "Adobe Media Encoder"}
APPLICATIONS = Path(os.environ.get("SPLICE87_APPLICATIONS", "/Applications"))
CEP_EXT = Path.home() / "Library/Application Support/Adobe/CEP/extensions/com.premiereconnector"
AGENT_ID = "com.premiereconnector.agent"
OWN_LOG = "app-lifecycle.json"          # projects this production created or opened, in <root>/.film-editor/


def fake_boundary():
    """True in unit tests (SPLICE87_APP_BOUNDARY=fake, set by the test kit) or when the configured connector is a fake
    server: nothing may launch, quit or drive a real application. Native tests live in tests/native/ (SPLICE87_NATIVE=1)."""
    return pc.simulated_connector()


class Refused(Exception):
    def __init__(self, msg, code=2):
        super().__init__(msg)
        self.code = code


# ---------------------------------------------------------------- discovery and process state

def discover(apps_dir=APPLICATIONS):
    """{key: {name, version, bundle, executable}} for the newest install of each Adobe app."""
    found = {}
    for key, prefix in APPS.items():
        best = None
        for d in sorted(apps_dir.glob(f"{prefix}*")):
            for app in [d] if d.suffix == ".app" else d.glob(f"{prefix}*.app"):
                if "Render Engine" in app.stem or "Uninstall" in app.stem:
                    continue
                info = app / "Contents" / "Info.plist"
                if not info.is_file():
                    continue
                try:
                    pl = plistlib.loads(info.read_bytes())
                except Exception:
                    continue
                exe = app / "Contents" / "MacOS" / pl.get("CFBundleExecutable", app.stem)
                rec = {"name": app.stem, "app": str(app), "version": pl.get("CFBundleShortVersionString", "?"),
                       "bundle": pl.get("CFBundleIdentifier", ""), "executable": str(exe)}
                if best is None or _ver(rec["version"]) > _ver(best["version"]):
                    best = rec
        if best:
            found[key] = best
    return found


def _ver(v):
    out = []
    for part in str(v).split("."):
        try:
            out.append(int("".join(ch for ch in part if ch.isdigit()) or 0))
        except ValueError:
            out.append(0)
    return out


def running(rec):
    r = subprocess.run(["pgrep", "-x", Path(rec["executable"]).name], capture_output=True, text=True)  # exact name: -f matched shells quoting the path
    return [int(p) for p in r.stdout.split()]


def launch(rec, document=None):
    """Launch through LaunchServices (the supported route). A .prproj document opens straight into it."""
    if fake_boundary():
        raise Refused("test boundary: refusing to launch a real application", 2)
    cmd = ["open", "-a", rec["app"]] + ([str(document)] if document else [])
    subprocess.run(cmd, check=True, capture_output=True)


def wait_until(pred, timeout, first=0.5, cap=5.0):
    """Poll pred() with backoff until truthy or timeout; returns the last value. No fixed sleeps elsewhere."""
    deadline, delay, val = time.monotonic() + timeout, first, None
    while True:
        val = pred()
        if val or time.monotonic() >= deadline:
            return val
        time.sleep(min(delay, max(0.0, deadline - time.monotonic())))
        delay = min(cap, delay * 1.6)


# ---------------------------------------------------------------- connector and agent

def agent_installed(ext=CEP_EXT):
    m = ext / "CSXS" / "manifest.xml"
    return m.is_file() and AGENT_ID in m.read_text(errors="replace")


def norm(p):
    """Canonical comparable path: realpath + Unicode NFC (Premiere and HFS may report NFD)."""
    return unicodedata.normalize("NFC", os.path.realpath(str(p)))


class Connector:
    """Thin wrapper over premiere_client for lifecycle calls (tests replace it with a fake)."""

    def __init__(self, project=None, timeout=60.0, connect_wait=45.0):
        self.project, self.timeout, self.connect_wait = project, timeout, connect_wait

    def state(self, wait=0.0):
        """(connected, info). info is the project block of get_status; at the Home screen the connector says
        {"noProject": true, "openProjects": []}. Any other read failure is UNKNOWN and refuses (never 'empty')."""
        with pc.open_client(self.project, timeout=self.timeout) as c:
            connected, text = c.status(wait=wait)
            if not connected:
                return False, None
            try:
                proj = json.loads(text).get("project")
            except (ValueError, AttributeError):
                proj = None
            return True, project_block(proj)

    def call(self, tool, **args):
        with pc.open_client(self.project, timeout=self.timeout) as c:
            if tool == "quit_app":                 # agents are denied quit_app; only this module's guarded path uses it
                c.denied = {d for d in c.denied if not d.endswith("quit_app")}
            connected, text = c.status(wait=self.connect_wait)   # each server is new: let the agent find it
            if not connected:
                raise Refused(f"connector not connected for {tool}: {text.strip()[:160]}", 5)
            return c.call_json(tool, **args)


def project_block(proj):
    if isinstance(proj, dict) and proj.get("noProject"):
        return {"openProjects": []}
    if isinstance(proj, dict) and "error" not in proj and isinstance(proj.get("openProjects"), list):
        return proj
    raise Refused("open projects unknown (connector could not read them: "
                  f"{(proj or {}).get('error', 'no project block') if isinstance(proj, dict) else 'no project block'}); refusing")


def open_paths(info):
    projs = (info or {}).get("openProjects") or []
    return [norm(p.get("path", "")) for p in projs if p.get("path")]


def reported_paths(info):
    return {norm(p.get("path", "")): p.get("path") for p in (info or {}).get("openProjects") or [] if p.get("path")}


# ---------------------------------------------------------------- leases (session.py owns them)

def lease_gate(state_fn=None):
    """Refuse when another live harness holds the machine's Premiere lease. free/stale/mine pass."""
    if state_fn is None:
        import session
        state_fn = lambda: session.lease_state(session.PREMIERE_LEASE, session.environment(None))
    state, lease = state_fn()
    if state == "held":
        h = (lease or {}).get("holder", {})
        raise Refused(f"another harness holds Premiere (pid {h.get('pid')}, {h.get('harness', '?')}): "
                      "wait for its release in the coordination log; never take it over")
    return state


def claim_premiere(root, acknowledge_inflight=False):
    """Take the project + Premiere leases BEFORE launching or opening (closes the gate/claim race)."""
    import argparse as _a, contextlib, io, session
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = session.cmd_claim(_a.Namespace(project=str(root), premiere=True, note="app_lifecycle",
                                            outstanding_cleared=False, harness=None,
                                            acknowledge_inflight=acknowledge_inflight))
    if rc:
        raise Refused("could not take the Premiere lease: " + buf.getvalue().strip()[-200:])


# ---------------------------------------------------------------- ownership

def own_file(root):
    return Path(root) / ".film-editor" / OWN_LOG


def inside(root, path):
    return norm(path).startswith(norm(root) + os.sep)


def own_projects(root):
    """Recorded own projects that still exist and lie inside ROOT (anything else is ignored, never trusted)."""
    try:
        raw = json.loads(own_file(root).read_text()).get("own", [])
    except (OSError, ValueError):
        return set()
    return {norm(p) for p in raw if isinstance(p, str) and Path(p).is_file() and inside(root, p)}


def record_own(root, path):
    if not inside(root, path):
        raise Refused("refusing to record a project outside the production root as owned")
    f = own_file(root)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"own": sorted(own_projects(root) | {norm(path)})}, indent=1))


def resolve_project(root, expect):
    """The production's .prproj named `expect` (a bare file name): an existing one under ROOT (3 levels, symlinks
    leaving ROOT ignored), else ROOT/expect."""
    if not expect or Path(expect).name != expect or not expect.lower().endswith(".prproj"):
        raise Refused(f"--expect-project must be a bare .prproj file name, not {expect!r}")
    root = Path(root)
    for depth in ("", "*/", "*/*/"):
        hits = [p for p in root.glob(depth + expect)
                if "Auto-Save" not in str(p) and "backups" not in str(p) and inside(root, p)]
        if hits:
            return hits[0]
    return root / expect


# ---------------------------------------------------------------- the operations

def ensure_project(root, expect, conn, rec, create=True, wait=180.0, is_running=None, do_launch=None):
    """Bring Premiere up with the production's own project active, never disturbing anything else.

    Launch if needed (with the project document when it exists, so Premiere never reopens some other last project
    first); wait for the connector by polling; when the expected project is already active, nothing else happens;
    when NO project is open (Home screen, reported explicitly), open it, or create it inside ROOT; when ANY other
    project is open, or the open projects cannot be read, refuse. Identity is re-read after every open/create."""
    is_running = is_running or (lambda: bool(running(rec)))
    do_launch = do_launch or (lambda doc: launch(rec, doc))
    target = resolve_project(root, expect)
    real = norm(target)
    if not inside(root, target):
        raise Refused("the production project must be inside the production root")
    if not is_running():
        do_launch(target if target.exists() else None)
        if not wait_until(is_running, 60):
            raise Refused("Premiere did not start (licence or first-run dialog?): ask the director", 4)
    st = conn.state(wait=wait)            # one server held open while the agent's reconnect loop finds it
    if not st[0]:
        hint = ("the connector's auto-start agent is not installed: run `app_lifecycle.py agent status`"
                if not agent_installed() else "a modal dialog, licence prompt or crash report is likely open in Premiere")
        raise Refused(f"connector not connected after {wait:.0f} s: {hint}", 5)
    _, info = st
    opened = open_paths(info)
    active = norm(info["path"]) if info.get("path") else None
    if active == real:
        record_own(root, real)
        return {"action": "already-active", "project": real}
    others = [p for p in opened if p != real]
    if others:
        raise Refused("another project is open in Premiere (" + ", ".join(Path(p).name for p in others) +
                      "): it is never closed, switched or saved by an agent. Ask the director to close it.")
    if real in opened:
        raise Refused("the production project is open but not active: make it active in Premiere (no switch tool)")
    if target.exists():
        conn.call("open_project", path=str(target))
        action = "opened"
    else:
        if not create:
            raise Refused(f"{target} does not exist and --no-create was given")
        target.parent.mkdir(parents=True, exist_ok=True)
        conn.call("new_project", path=str(target))
        action = "created"

    def active_is_target():
        ok, inf = conn.state(wait=10.0)
        return (ok, inf) if ok and inf.get("path") and norm(inf["path"]) == real else None
    if not wait_until(active_is_target, 60):
        raise Refused(f"after {action}, the active project is not {target.name}: stop before any mutation", 6)
    record_own(root, real)
    return {"action": action, "project": real}


def require_saved_quit_leases(root):
    import session

    project = Path(root).resolve()
    env = session.environment()
    path = session.lease_path(project)
    state, lease = session.lease_state(path, env)
    if state != "mine" or (lease or {}).get("project") != str(project) or session.lost(path, env, project):
        raise Refused("quitting with a verified save requires this session's existing project lease")
    problems = session.exclusive_premiere(env, project)
    if problems:
        raise Refused("quitting with a verified save requires exclusive Premiere access. " + ". ".join(problems))


def verify_quit_save(path, expected):
    from session import file_identity
    from storage import sha256_file

    try:
        before = file_identity(path)
        actual = sha256_file(path)
        after = file_identity(path)
    except OSError as exc:
        raise Refused(f"could not verify the saved Premiere project: {exc}") from exc
    if before != after or actual != expected:
        raise Refused("the saved Premiere project changed or its SHA-256 does not match")
    return after



def yield_disposable(root, expect, conn, rec, is_running=None):
    """Checkpoint a settled disposable build, close its exact document and release Adobe."""
    import lifecycle
    import session
    from storage import load_policy, sha256_file

    root = Path(root).resolve()
    marker = root / ".film-editor" / "DISPOSABLE"
    if fake_boundary() or marker.is_symlink() or not marker.is_file():
        raise Refused("disposable handoff requires the real app and an explicit fixture marker")
    if lifecycle.is_protected(root, load_policy()):
        raise Refused("a protected production cannot yield as a disposable fixture")
    if production_storage.storage_pauses(root):
        raise Refused("fixture storage requires reconciliation before a verified save")
    volumes = production_storage.MountedStorage(root, [marker])
    volumes.check()
    require_saved_quit_leases(root)
    env = session.environment()
    state, lease = session.lease_state(session.PREMIERE_LEASE, env)
    generation = (lease or {}).get("generation")
    if state != "mine" or not isinstance(generation, int):
        raise Refused("disposable handoff requires a current, generation-checked Premiere lease")
    if session.inflight_operations(root, strict=True):
        raise Refused("native operations remain unconfirmed; preserve the lease for reconciliation")
    project = resolve_project(root, expect)
    expected = norm(project)
    if expected not in own_projects(root):
        raise Refused("the expected disposable project has no verified lifecycle ownership")

    def verify_active():
        connected, info = conn.state(wait=10)
        documents = (info or {}).get("openProjects")
        if (not connected or not isinstance(documents, list) or len(documents) != 1
                or open_paths(info) != [expected] or not info.get("path") or norm(info["path"]) != expected):
            raise Refused("the expected disposable project must be the sole, active Premiere document")

    verify_active()
    evidence = Path(tempfile.mkdtemp(prefix="disposable-handoff-", dir=marker.parent))
    backup = evidence / project.name
    before = sha256_file(project)
    shutil.copy2(project, backup)
    if sha256_file(backup) != before or sha256_file(project) != before:
        raise Refused("pre-save backup differs from the disposable project")
    require_saved_quit_leases(root)
    if session.inflight_operations(root, strict=True):
        raise Refused("native operations remain unconfirmed; preserve the lease for reconciliation")
    verify_active()
    volumes.check("save")
    saved = conn.call("save_project")
    if not isinstance(saved, dict) or saved.get("success") is not True:
        raise Refused("Premiere did not confirm the disposable save")
    verify_active()
    if not project.stat().st_size:
        raise Refused("the saved disposable project is empty")
    digest = sha256_file(project)
    verify_quit_save(project, digest)
    receipt = {"project": str(project), "backup": str(backup), "backup_sha256": before,
               "saved_sha256": digest, "state": "saved"}
    receipt_file = evidence / "handoff.json"
    receipt_file.write_text(json.dumps(receipt, indent=2) + "\n")
    volumes.check()
    quit_premiere(root, conn, rec, is_running, saved_project=project, saved_sha256=digest)
    outcome = session.release_one(session.PREMIERE_LEASE, env, root, expected_generation=generation)
    if outcome not in ("mine", "free"):
        raise Refused(f"Premiere closed but the lease could not be released ({outcome})")
    receipt["state"] = "released"
    receipt_file.write_text(json.dumps(receipt, indent=2) + "\n")
    return receipt_file


def quit_premiere(root, conn, rec, is_running=None, *, saved_project=None, saved_sha256=None):
    """Quit only when Premiere provably holds nothing but this production's own projects, through the connector's
    quit_app (ExtendScript app.quit() behind an allow-list of the paths Premiere itself reported). Unknown state,
    a refusal or a missing quit_app all refuse. No Apple-event fallback, no keystrokes, no signals."""
    if fake_boundary():
        raise Refused("test boundary: refusing to quit a real application", 2)
    preserve_save = saved_project is not None or saved_sha256 is not None
    if preserve_save:
        if not saved_project or not re.fullmatch(r"[a-fA-F0-9]{64}", saved_sha256 or ""):
            raise Refused("provide both --saved-project and its verified --saved-sha256")
        saved = Path(norm(saved_project))
        if saved.suffix.lower() != ".prproj" or not saved.is_file() or not inside(root, saved):
            raise Refused("the verified save must be a Premiere project inside the production")
        saved_sha256 = saved_sha256.lower()
        require_saved_quit_leases(root)
    is_running = is_running or (lambda: bool(running(rec)))
    if not is_running():
        if preserve_save:
            raise Refused("Premiere is not running, so the active saved project cannot be verified")
        return {"action": "not-running"}
    try:
        connected, info = conn.state(wait=15.0)
    except pc.ClientError as e:
        raise Refused(f"open documents unknown (connector error: {e}); refusing to quit")
    if not connected:
        raise Refused("open documents unknown (connector not connected); refusing to quit — ask the director")
    if preserve_save:
        projects = info.get("openProjects") if isinstance(info, dict) else None
        active = info.get("path") if isinstance(info, dict) else None
        if (not isinstance(projects, list) or len(projects) != 1
                or not isinstance(projects[0], dict) or not isinstance(projects[0].get("path"), str)
                or not isinstance(active, str) or not active
                or norm(active) != str(saved) or norm(projects[0]["path"]) != str(saved)):
            raise Refused("the verified save must be the one active open Premiere project")
    mine = own_projects(root)
    reported = reported_paths(info)
    foreign = [p for p in reported if p not in mine]
    if foreign:
        raise Refused("refusing to quit: unrelated project(s) open: " + ", ".join(Path(p).name for p in foreign))
    if preserve_save:
        from session import file_identity

        stamp = verify_quit_save(saved, saved_sha256)
        require_saved_quit_leases(root)
        if file_identity(saved) != stamp:
            raise Refused("the verified save changed before quit")
    elif reported:
        conn.call("save_project")
    try:
        r = conn.call("quit_app", allowedPaths=sorted(reported.values()))
    except pc.ClientError as e:
        msg = str(e)
        if "disconnected" not in msg.lower():   # only the expected drop as Premiere exits is tolerated
            raise Refused(f"quit_app refused or unavailable: {msg[:200]}")
        r = None
    if isinstance(r, dict) and r.get("error"):
        raise Refused(f"quit_app refused: {r['error']}")
    if not wait_until(lambda: not is_running(), 60):
        raise Refused("Premiere did not exit after quit_app (a save prompt may be open): ask the director", 4)
    if preserve_save:
        try:
            verify_quit_save(saved, saved_sha256)
        except Refused as exc:
            raise Refused(f"Premiere quit, but saved-project verification failed: {exc}") from exc
        return {"action": "quit", "saved_project": str(saved), "saved_sha256": saved_sha256}
    return {"action": "quit"}


def agent_install(zxp, kit=Path.home() / "Developer/prmcp-install", ext=CEP_EXT, is_running=None):
    """Install a signed connector bundle that contains the auto-start agent. Premiere must be closed. The current
    install is kept as a dated backup; the signature is verified with the install kit's ZXPSignCmd (offline)."""
    if fake_boundary():
        raise Refused("test boundary: refusing to touch the real CEP extensions folder", 2)
    rec = discover().get("premiere")
    is_running = is_running or (lambda: bool(rec and running(rec)))
    if is_running():
        raise Refused("Premiere is running: the extension can only be replaced while it is closed")
    sign = next(iter(sorted((kit / "zxpsign").glob("ZXPSignCmd-*"))), None)
    sandbox = kit / "zxpsign" / "no-network.sb"
    if not sign:
        raise Refused(f"no ZXPSignCmd in {kit}/zxpsign: cannot verify the bundle", 5)
    tmp = Path(tempfile.mkdtemp(prefix="pc-agent-"))
    subprocess.run(["unzip", "-q", str(zxp), "-d", str(tmp)], check=True)
    if not agent_installed(tmp):
        raise Refused("this bundle has no auto-start agent", 5)
    verify = (["sandbox-exec", "-f", str(sandbox)] if sandbox.is_file() else []) + [str(sign), "-verify", str(tmp)]
    if subprocess.run(verify, capture_output=True).returncode:
        raise Refused("bundle signature does not verify", 5)
    if ext.exists():
        backup = kit / "backups" / f"extension-{time.strftime('%Y%m%d-%H%M%S')}"
        shutil.copytree(ext, backup, symlinks=True)
        shutil.rmtree(ext)
    shutil.copytree(tmp, ext, symlinks=True)
    shutil.rmtree(tmp)
    return {"action": "installed", "extension": str(ext), "agent": agent_installed(ext)}


# ---------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("discover")
    s = sub.add_parser("status"); s.add_argument("--project", required=True)
    e = sub.add_parser("ensure"); e.add_argument("--project", required=True); e.add_argument("--expect-project", required=True)
    e.add_argument("--no-create", action="store_true"); e.add_argument("--wait", type=float, default=180.0)
    g = sub.add_parser("agent"); g.add_argument("action", choices=["status", "install"]); g.add_argument("--zxp")
    y = sub.add_parser("yield-disposable")
    y.add_argument("--project", required=True)
    y.add_argument("--expect-project", required=True)
    q = sub.add_parser("quit"); q.add_argument("--project", required=True)
    q.add_argument("--saved-project", help="exact active .prproj after a verified save")
    q.add_argument("--saved-sha256", help="expected SHA-256 of that saved project")
    a = ap.parse_args(argv)
    apps = discover()
    try:
        if a.cmd == "discover":
            out = {k: dict(v, running=bool(running(v))) for k, v in apps.items()}
        elif a.cmd == "agent":
            out = agent_install(Path(a.zxp)) if a.action == "install" else {"agent_installed": agent_installed()}
        else:
            rec = apps.get("premiere")
            if not rec:
                raise Refused("Premiere Pro is not installed", 5)
            conn = Connector(a.project)
            if a.cmd == "ensure" or (a.cmd == "quit" and a.saved_project is None and a.saved_sha256 is None):
                lease_gate()
                claim_premiere(a.project)
            if a.cmd == "status":
                up = bool(running(rec))
                connected, info = conn.state(wait=15.0) if up else (False, None)
                out = {"premiere": rec["version"], "running": up, "connected": connected, "agent": agent_installed(),
                       "active": (info or {}).get("path"), "open": open_paths(info)}
            elif a.cmd == "ensure":
                out = ensure_project(a.project, a.expect_project, conn, rec, create=not a.no_create, wait=a.wait)
            elif a.cmd == "yield-disposable":
                out = {"action": "released", "receipt": str(yield_disposable(a.project, a.expect_project, conn, rec))}
            else:
                out = quit_premiere(a.project, conn, rec, saved_project=a.saved_project, saved_sha256=a.saved_sha256)
    except Refused as r:
        print(json.dumps({"refused": str(r)}))
        return r.code
    except pc.ClientError as c:
        print(json.dumps({"refused": str(c)}))
        return 5 if c.code == 2 else c.code       # a server-side error is a connector failure, not a refusal
    except (subprocess.SubprocessError, OSError, ValueError, production_storage.Unavailable) as e:
        print(json.dumps({"refused": f"launch or tool failure: {e}"}))
        return 5
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
