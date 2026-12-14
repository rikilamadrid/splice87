#!/usr/bin/env python3
"""Tests for scripts/app_lifecycle.py with fakes (no Adobe app is touched). Standard library only.

    python3 tests/test_app_lifecycle.py

Regressions encoded here:
- 2026-12-02: an agent sent `quit` to Premiere it had launched while the director had since opened an unrelated
  personal project. Quit must be refused unless every open project is provably this production's own, and refused
  when the open documents are unknown.
- 2026-12-02: a Cmd-Q keystroke reached the frontmost app (not Premiere) after `activate` timed out. The module must
  never send keystrokes or signals to applications.
"""
import hashlib, json, os, re, shutil, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import app_lifecycle as al  # noqa: E402
import session  # noqa: E402

REC = {"name": "Adobe Premiere Pro 2026", "app": "/Applications/X.app", "version": "26.5.3", "executable": "/x"}


class FakeConn:
    def __init__(self, open_paths=(), active=None, connected=True, after=None, on_quit=None, quit_error=None):
        self.open, self.active, self.connected, self.after, self.calls = list(open_paths), active, connected, after, []
        self.on_quit, self.quit_error = on_quit, quit_error

    def _info(self):
        return {"path": self.active, "openProjects": [{"path": p, "name": Path(p).name} for p in self.open]}

    def state(self, wait=0.0):
        return (self.connected, self._info() if self.connected else None)

    def call(self, tool, **args):
        self.calls.append((tool, args))
        if tool == "quit_app":
            if self.quit_error:
                return {"error": self.quit_error}
            if self.on_quit:
                self.on_quit()
        if tool in ("open_project", "new_project"):
            p = self.after if self.after is not None else os.path.realpath(args["path"])
            if tool == "new_project":
                Path(args["path"]).write_text("prproj")
            self.open.append(p)
            self.active = p
        return {"success": True}


class NoBoundary:
    """Quit tests use a fake connector and an injected process probe; lift the boundary only inside them."""
    def __enter__(self):
        self.saved = os.environ.pop("SPLICE87_APP_BOUNDARY", None)
    def __exit__(self, *a):
        if self.saved is not None:
            os.environ["SPLICE87_APP_BOUNDARY"] = self.saved


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="s87-lifecycle-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)   # leftover .prproj/.film-editor in /tmp poisons production detection
        self.root = self.tmp / "Film"
        self.root.mkdir()
        self.target = os.path.realpath(self.root / "Film.prproj")
        al.wait_until.__defaults__  # noqa: B018  (keep import side-effect free)

    def ensure(self, conn, running=True, launched=None, create=True):
        return al.ensure_project(self.root, "Film.prproj", conn, REC, create=create, wait=0.1,
                                 is_running=lambda: running, do_launch=lambda d: launched.append(d) if launched is not None else None)

    def test_disposable_pause_releases_after_proven_save_and_quit(self):
        marker = self.root / ".film-editor" / "DISPOSABLE"
        marker.parent.mkdir()
        marker.touch()
        Path(self.target).write_bytes(b"fixture")
        al.record_own(self.root, self.target)
        state = {"running": True}
        c = FakeConn([self.target], active=self.target, on_quit=lambda: state.update(running=False))
        with NoBoundary(), patch.object(al, "require_saved_quit_leases"), \
                patch.object(al.production_storage, "MountedStorage"), \
                patch.object(session, "lease_state", return_value=("mine", {"generation": 111})), \
                patch.object(session, "release_one", return_value="mine") as release:
            receipt = al.yield_disposable(self.root, "Film.prproj", c, REC, lambda: state["running"])
        self.assertEqual([name for name, _ in c.calls], ["save_project", "quit_app"])
        self.assertFalse(state["running"])
        self.assertEqual(json.loads(receipt.read_text())["state"], "released")
        self.assertEqual(Path(json.loads(receipt.read_text())["backup"]).read_bytes(), b"fixture")
        self.assertEqual(release.call_args.kwargs["expected_generation"], 111)

    def test_fixture_handoff_preserves_lease_with_unknown_operations_or_foreign_document(self):
        marker = self.root / ".film-editor" / "DISPOSABLE"
        marker.parent.mkdir()
        marker.touch()
        Path(self.target).write_bytes(b"fixture")
        al.record_own(self.root, self.target)
        c = FakeConn([self.target, "/other/Production.prproj"], active=self.target)
        with NoBoundary(), patch.object(al, "require_saved_quit_leases"), \
                patch.object(al.production_storage, "MountedStorage"), \
                patch.object(session, "lease_state", return_value=("mine", {"generation": 111})), \
                patch.object(session, "release_one") as release:
            with patch.object(session, "inflight_operations", return_value=[{"key": "save"}]):
                with self.assertRaisesRegex(al.Refused, "unconfirmed"):
                    al.yield_disposable(self.root, "Film.prproj", c, REC)
            with self.assertRaisesRegex(al.Refused, "sole"):
                al.yield_disposable(self.root, "Film.prproj", c, REC)
        self.assertEqual(c.calls, [])
        release.assert_not_called()

    def test_scoped_release_preserves_a_replaced_lease(self):
        path = self.root / "test-lease.json"
        path.write_text("{}")
        newer = {"project": str(self.root), "generation": 112}
        with patch.object(session, "lease_state", return_value=("mine", newer)):
            self.assertEqual(session.release_one(path, {}, self.root, expected_generation=111), "changed")
        self.assertTrue(path.is_file())

    # --- ensure ---------------------------------------------------------------------------------------------
    def test_creates_from_home_screen_and_records_ownership(self):
        c = FakeConn()
        r = self.ensure(c)
        self.assertEqual(r["action"], "created")
        self.assertEqual(c.calls[0][0], "new_project")
        self.assertIn(self.target, al.own_projects(self.root))

    def test_opens_existing_project_from_home(self):
        Path(self.target).write_text("x")
        c = FakeConn()
        self.assertEqual(self.ensure(c)["action"], "opened")
        self.assertEqual(c.calls[0][0], "open_project")

    def test_already_active_does_nothing(self):
        c = FakeConn(open_paths=[self.target], active=self.target)
        self.assertEqual(self.ensure(c)["action"], "already-active")
        self.assertEqual(c.calls, [])

    def test_refuses_when_unrelated_project_is_open(self):
        other = "/Users/x/Movies/Other Films/Unrelated/Unrelated.prproj"
        c = FakeConn(open_paths=[other], active=other)
        with self.assertRaises(al.Refused) as e:
            self.ensure(c)
        self.assertIn("never closed, switched or saved", str(e.exception))
        self.assertEqual(c.calls, [], "nothing may be sent while an unrelated project is open")

    def test_identity_mismatch_after_open_stops(self):
        Path(self.target).write_text("x")
        c = FakeConn(after="/somewhere/else.prproj")
        orig = al.wait_until
        al.wait_until = lambda pred, timeout, **k: pred()
        try:
            with self.assertRaises(al.Refused) as e:
                self.ensure(c)
        finally:
            al.wait_until = orig
        self.assertEqual(e.exception.code, 6)

    def test_launches_with_document_when_closed(self):
        Path(self.target).write_text("x")
        launched, state = [], {"up": False}
        c = FakeConn(open_paths=[self.target], active=self.target)
        r = al.ensure_project(self.root, "Film.prproj", c, REC, wait=0.1,
                              is_running=lambda: state["up"], do_launch=lambda d: (launched.append(d), state.update(up=True)))
        self.assertEqual(r["action"], "already-active")
        self.assertEqual(os.path.realpath(launched[0]), self.target)

    def test_not_connected_escalates(self):
        with self.assertRaises(al.Refused) as e:
            self.ensure(FakeConn(connected=False))
        self.assertEqual(e.exception.code, 5)

    def test_refuses_to_create_outside_root(self):
        c = FakeConn()
        with self.assertRaises(al.Refused):
            al.ensure_project(self.root, "../Escape.prproj", c, REC, wait=0.1, is_running=lambda: True, do_launch=lambda d: None)

    # --- quit: the 2026-12-02 regression ---------------------------------------------------------------------
    def test_quit_refused_with_unrelated_project_open(self):
        al.record_own(self.root, self.target)
        other = "/Users/x/Movies/Other Films/Unrelated/Unrelated.prproj"
        Path(self.target).write_text("x")
        c = FakeConn(open_paths=[self.target, other], active=other)
        with NoBoundary(), self.assertRaises(al.Refused):
            al.quit_premiere(self.root, c, REC, is_running=lambda: True)
        self.assertEqual(c.calls, [], "nothing (no save, no quit) may be sent while an unrelated project is open")

    def test_quit_refused_when_documents_unknown(self):
        c = FakeConn(connected=False)
        with NoBoundary(), self.assertRaises(al.Refused):
            al.quit_premiere(self.root, c, REC, is_running=lambda: True)
        self.assertEqual(c.calls, [])

    def test_quit_own_project_saves_then_quits(self):
        Path(self.target).write_text("x")
        al.record_own(self.root, self.target)
        state = {"up": True}
        c = FakeConn(open_paths=[self.target], active=self.target, on_quit=lambda: state.update(up=False))
        with NoBoundary():
            r = al.quit_premiere(self.root, c, REC, is_running=lambda: state["up"])
        self.assertEqual(r["action"], "quit")
        self.assertEqual([t for t, _ in c.calls], ["save_project", "quit_app"])
        self.assertEqual(c.calls[1][1]["allowedPaths"], [self.target], "allow-list carries Premiere's reported paths")

    def saved_quit_fixture(self):
        project = Path(self.target)
        project.write_bytes(b"fresh native save")
        al.record_own(self.root, self.target)
        state = {"up": True}
        connector = FakeConn(open_paths=[self.target], active=self.target, on_quit=lambda: state.update(up=False))
        arguments = {
            "saved_project": project,
            "saved_sha256": hashlib.sha256(project.read_bytes()).hexdigest(),
            "is_running": lambda: state["up"],
        }
        return project, connector, arguments

    def test_verified_quit_preserves_the_saved_bytes_and_native_guard(self):
        project, connector, arguments = self.saved_quit_fixture()
        with NoBoundary(), patch.object(al, "require_saved_quit_leases") as require:
            result = al.quit_premiere(self.root, connector, REC, **arguments)
        self.assertEqual(require.call_count, 2)
        self.assertEqual(connector.calls, [("quit_app", {"allowedPaths": [self.target]})])
        self.assertEqual(result["saved_sha256"], arguments["saved_sha256"])
        self.assertEqual(project.read_bytes(), b"fresh native save")

    def test_verified_quit_refuses_without_existing_lease(self):
        import session

        _, connector, arguments = self.saved_quit_fixture()
        with NoBoundary(), patch.object(session, "lease_state", return_value=("free", None)):
            with self.assertRaisesRegex(al.Refused, "existing project lease"):
                al.quit_premiere(self.root, connector, REC, **arguments)
        self.assertEqual(connector.calls, [])

    def test_verified_quit_refuses_when_lease_is_lost_before_quit(self):
        _, connector, arguments = self.saved_quit_fixture()
        with NoBoundary(), patch.object(al, "require_saved_quit_leases",
                                        side_effect=[None, al.Refused("lease lost")]):
            with self.assertRaisesRegex(al.Refused, "lease lost"):
                al.quit_premiere(self.root, connector, REC, **arguments)
        self.assertEqual(connector.calls, [])

    def test_verified_quit_refuses_a_save_changed_during_the_lease_recheck(self):
        project, connector, arguments = self.saved_quit_fixture()
        lease_checks = []

        def verify_lease(root):
            lease_checks.append(root)
            if len(lease_checks) == 2:
                project.write_bytes(b"later different save")

        with NoBoundary(), patch.object(al, "require_saved_quit_leases", side_effect=verify_lease):
            with self.assertRaisesRegex(al.Refused, "verified save changed before quit"):
                al.quit_premiere(self.root, connector, REC, **arguments)
        self.assertEqual(connector.calls, [])

    def test_verified_quit_refuses_stale_hash_and_other_active_project(self):
        project, connector, arguments = self.saved_quit_fixture()
        project.write_bytes(b"later different save")
        with NoBoundary(), patch.object(al, "require_saved_quit_leases"):
            with self.assertRaisesRegex(al.Refused, "SHA-256 does not match"):
                al.quit_premiere(self.root, connector, REC, **arguments)
            connector.active = str(self.root / "Unknown.prproj")
            with self.assertRaisesRegex(al.Refused, "one active open Premiere project"):
                al.quit_premiere(self.root, connector, REC, **arguments)
        self.assertEqual(connector.calls, [])

    def test_verified_quit_refuses_multiple_owned_projects(self):
        _, connector, arguments = self.saved_quit_fixture()
        other = self.root / "Other.prproj"
        other.write_text("another project")
        al.record_own(self.root, other)
        connector.open.append(str(other))
        with NoBoundary(), patch.object(al, "require_saved_quit_leases"):
            with self.assertRaisesRegex(al.Refused, "one active open Premiere project"):
                al.quit_premiere(self.root, connector, REC, **arguments)
        self.assertEqual(connector.calls, [])

    def test_verified_quit_reports_unexpected_native_resave(self):
        project, connector, arguments = self.saved_quit_fixture()
        exit_app = connector.on_quit

        def resave_and_exit():
            project.write_bytes(b"unexpected native write")
            exit_app()

        connector.on_quit = resave_and_exit
        with NoBoundary(), patch.object(al, "require_saved_quit_leases"):
            with self.assertRaisesRegex(al.Refused, "Premiere quit, but saved-project verification failed"):
                al.quit_premiere(self.root, connector, REC, **arguments)
        self.assertEqual(connector.calls, [("quit_app", {"allowedPaths": [self.target]})])

    def test_quit_app_refusal_is_never_swallowed(self):
        Path(self.target).write_text("x")
        al.record_own(self.root, self.target)
        c = FakeConn(open_paths=[self.target], active=self.target, quit_error="Refusing to quit: unrelated project(s) open: X")
        with NoBoundary(), self.assertRaises(al.Refused):
            al.quit_premiere(self.root, c, REC, is_running=lambda: True)

    def test_unreadable_project_state_is_unknown_not_empty(self):
        with self.assertRaises(al.Refused):
            al.project_block({"error": "null is not an object (line 9)"})
        with self.assertRaises(al.Refused):
            al.project_block(None)
        self.assertEqual(al.project_block({"noProject": True, "openProjects": []}), {"openProjects": []})

    def test_expect_project_must_be_bare_name(self):
        for bad in ("../Escape.prproj", "/abs/Film.prproj", "sub/Film.prproj", "Film.txt"):
            with self.assertRaises(al.Refused):
                al.resolve_project(self.root, bad)

    def test_ownership_ignores_outside_or_missing(self):
        outside = self.tmp / "Elsewhere.prproj"; outside.write_text("x")
        al.own_file(self.root).parent.mkdir(parents=True, exist_ok=True)
        al.own_file(self.root).write_text(json.dumps({"own": [str(outside), str(self.root / "gone.prproj")]}))
        self.assertEqual(al.own_projects(self.root), set())
        with self.assertRaises(al.Refused):
            al.record_own(self.root, outside)

    def test_boundary_blocks_quit_and_agent_install(self):
        with self.assertRaises(al.Refused):
            al.quit_premiere(self.root, FakeConn(), REC, is_running=lambda: True)
        with self.assertRaises(al.Refused):
            al.agent_install(self.tmp / "x.zxp")

    def test_never_keystrokes_or_signals(self):
        src = (ROOT / "scripts" / "app_lifecycle.py").read_text()
        code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
        code = re.sub(r'"""[\s\S]*?"""', "", code)
        for bad in ("keystroke", "key code", "os.kill", "signal.", "pkill", "killall", '"kill"', "SIGTERM", "SIGKILL"):
            self.assertNotIn(bad, code, f"app_lifecycle must not use {bad}")

    # --- leases -----------------------------------------------------------------------------------------------
    def test_lease_held_by_other_harness_refuses(self):
        with self.assertRaises(al.Refused):
            al.lease_gate(lambda: ("held", {"holder": {"pid": 42, "harness": "codex"}}))
        for ok in ("free", "mine", "stale"):
            self.assertEqual(al.lease_gate(lambda ok=ok: (ok, None)), ok)

    def test_an_idle_live_premiere_holder_still_refuses_and_a_reused_pid_does_not(self):
        """Nine hours without a heartbeat is reported, never a reason to take Premiere from a live holder; a pid now
        used by another process (other start time) is no holder at all."""
        import subprocess, time, session
        p = subprocess.Popen(["sleep", "60"])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        time.sleep(0.2)
        began = " ".join((session.sh("ps", "-o", "lstart=", "-p", str(p.pid)) or "").split())
        lease = self.tmp / "premiere-lease.json"
        old = "2026-01-01T00:00:00+00:00"
        holder = {"pid": p.pid, "pid_started": began, "harness": "codex", "config_dir": "~/.codex"}
        lease.write_text(json.dumps({"holder": holder, "project": str(self.root), "claimed_at": old,
                                     "heartbeat_at": old, "generation": 95}))
        me = {"pid": os.getpid(), "pid_started": "x", "harness": "claude-code", "config_dir": "c", "account": "a"}
        with self.assertRaises(al.Refused):
            al.lease_gate(lambda: session.lease_state(lease, me))
        self.assertIn("idle", session.diagnose("premiere lease", lease, me, self.root))
        self.assertIsNone(p.poll(), "the idle holder was not signalled")
        holder["pid_started"] = "Mon Jan  1 00:00:00 2001"
        lease.write_text(json.dumps({"holder": holder, "project": str(self.root), "claimed_at": old, "generation": 95}))
        self.assertEqual(al.lease_gate(lambda: session.lease_state(lease, me)), "stale")

    # --- test boundary (2026-12-02: the suite launched the real Premiere) -----------------------------------
    def test_boundary_refuses_real_launch(self):
        self.assertTrue(al.fake_boundary())
        with self.assertRaises(al.Refused):
            al.launch(REC)

    def test_fake_connector_server_is_a_boundary(self):
        saved = os.environ.pop("SPLICE87_APP_BOUNDARY")
        try:
            os.environ["FILM_EDITOR_CONNECTOR_SERVER"] = "/x/tests/fake_premiere_mcp.py"
            self.assertTrue(al.fake_boundary())
        finally:
            os.environ["SPLICE87_APP_BOUNDARY"] = saved
            os.environ.pop("FILM_EDITOR_CONNECTOR_SERVER", None)

    # --- discovery --------------------------------------------------------------------------------------------
    def test_discover_newest_and_skips_render_engine(self):
        import plistlib
        apps = self.tmp / "Applications"
        for folder, app, ver in [("Adobe Premiere Pro 2025", "Adobe Premiere Pro 2025", "25.1"),
                                 ("Adobe Premiere Pro 2026", "Adobe Premiere Pro 2026", "26.5.3"),
                                 ("Adobe After Effects 2027", "Adobe After Effects Render Engine 2027", "27.0"),
                                 ("Adobe After Effects 2027", "Adobe After Effects 2027", "27.0")]:
            c = apps / folder / f"{app}.app" / "Contents"
            c.mkdir(parents=True, exist_ok=True)
            (c / "Info.plist").write_bytes(plistlib.dumps({"CFBundleShortVersionString": ver, "CFBundleExecutable": app}))
        found = al.discover(apps)
        self.assertEqual(found["premiere"]["version"], "26.5.3")
        self.assertEqual(found["after-effects"]["name"], "Adobe After Effects 2027")

    def test_agent_detection(self):
        ext = self.tmp / "ext" / "CSXS"
        ext.mkdir(parents=True)
        (ext / "manifest.xml").write_text("<Extension Id=\"com.premiereconnector.panel\"/>")
        self.assertFalse(al.agent_installed(ext.parent))
        (ext / "manifest.xml").write_text("<Extension Id=\"com.premiereconnector.agent\"/>")
        self.assertTrue(al.agent_installed(ext.parent))



_BOUNDARY_SAVED = None


def setUpModule():
    """Unit tests never launch or drive real applications (SPLICE87_APP_BOUNDARY=fake, inherited by subprocesses)."""
    global _BOUNDARY_SAVED
    _BOUNDARY_SAVED = os.environ.get("SPLICE87_APP_BOUNDARY")
    os.environ["SPLICE87_APP_BOUNDARY"] = "fake"


def tearDownModule():
    if _BOUNDARY_SAVED is None:
        os.environ.pop("SPLICE87_APP_BOUNDARY", None)
    else:
        os.environ["SPLICE87_APP_BOUNDARY"] = _BOUNDARY_SAVED

if __name__ == "__main__":
    unittest.main(verbosity=1)
