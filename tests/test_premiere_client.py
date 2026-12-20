#!/usr/bin/env python3
"""Tests for scripts/premiere_client.py and `session.py preflight`, against a fake MCP server. No Premiere.

    python3 tests/test_premiere_client.py

Every case uses its own FILM_EDITOR_HOME and project under a temporary directory.
"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
CLIENT = SKILL / "scripts" / "premiere_client.py"
SESSION = SKILL / "scripts" / "session.py"
FAKE = SKILL / "tests" / "fake_premiere_mcp.py"
CANONICAL = json.loads((SKILL / "assets" / "harness" / "claude-settings.json").read_text())["permissions"]["deny"]
DENIED = sorted(r.split("__")[-1] for r in CANONICAL)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ConnectorIdentity(unittest.TestCase):
    def test_simulation_detected_from_config_symlink_and_server_identity(self):
        with mock.patch.object(sys, "path", [str(SKILL / "scripts"), *sys.path]):
            import premiere_client
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {}, clear=True):
            alias = Path(tmp) / "connector"
            alias.symlink_to(FAKE)
            with mock.patch.object(premiere_client, "connector_paths", return_value=(sys.executable, str(alias))):
                self.assertTrue(premiere_client.simulated_connector())
            regular = str(Path(tmp) / "connector.js")
            with mock.patch.object(premiere_client, "connector_paths", return_value=("node", regular)):
                self.assertFalse(premiere_client.simulated_connector())
                client = argparse.Namespace(server_info={"version": "0-fake"})
                self.assertTrue(premiere_client.simulated_connector(client))


class ExportProgress(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(SKILL / "scripts"))
        import premiere_client
        self.client = premiere_client

    def test_activity_is_sampled_without_calling_the_panel_or_claiming_completion(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(self.client.time, "monotonic", return_value=0) as clock:
            out = Path(tmp) / "render.mov"
            out.write_bytes(b"old")
            observation = self.client.ExportObservation("export_sequence", str(out))
            with contextlib.redirect_stderr(io.StringIO()) as log:
                clock.return_value = self.client.EXPORT_OBSERVE_INTERVAL
                observation.sample()
                self.assertIn("output change unobserved", log.getvalue())
                out.write_bytes(b"new output")
                clock.return_value += self.client.EXPORT_OBSERVE_INTERVAL
                observation.sample()
            self.assertIn("output 10 bytes", log.getvalue())
            error = observation.unconfirmed("no reply", 4)
            self.assertIn("export outcome unconfirmed", str(error))
            self.assertIn("may still be encoding", str(error))

    def test_fake_export_transport_errors_keep_bytes_and_send_the_export_once(self):
        for reply, code in (
            ("Premiere Pro did not answer within 60s (exportSequence).", 4),
            ("The Premiere Pro panel disconnected", 5),
            ("eof", 5),
            ("The export preset is invalid", 2),
        ):
            with self.subTest(reply=reply), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                out = root / "render.mov"
                log = root / "mcp.jsonl"
                env = {"FAKE_EXPORT_REPLY": reply, "FAKE_LOG": str(log), "FILM_EDITOR_HOME": str(root)}
                with mock.patch.dict(os.environ, env, clear=True):
                    with self.client.Client(sys.executable, FAKE, denied=set(), project=root) as connector:
                        with self.assertRaises(self.client.ClientError) as caught:
                            connector.call_json("export_sequence", outputPath=str(out))
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(out.read_bytes(), b"synthetic encode bytes")
                calls = [json.loads(row) for row in log.read_text().splitlines()]
                self.assertEqual([x["params"]["name"] for x in calls if x["method"] == "tools/call"], ["export_sequence"])
                if code == 2:
                    self.assertIn(reply, str(caught.exception))
                    self.assertNotIn("unconfirmed", str(caught.exception))
                else:
                    self.assertIn("export outcome unconfirmed", str(caught.exception))
                    self.assertIn("output 22 bytes", str(caught.exception))

    def test_local_deadline_without_output_does_not_diagnose_an_export_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            connector = self.client.Client(sys.executable, FAKE, denied=set(), project=root)
            with (mock.patch.dict(os.environ, {"FILM_EDITOR_HOME": str(root)}, clear=True),
                  mock.patch.object(connector, "_send"), mock.patch.object(connector, "_storage")):
                with self.assertRaises(self.client.ClientError) as caught:
                    connector.call_json("export_sequence", _timeout=0.01, outputPath=str(root / "render.mov"))
            self.assertEqual(caught.exception.code, 4)
            self.assertIn("export outcome unconfirmed", str(caught.exception))
            self.assertIn("output change unobserved", str(caught.exception))
            self.assertNotIn("modal dialog", str(caught.exception))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-prc-"))
        self.home = self.tmp / "home"
        self.home.mkdir()
        (self.home / "connector.json").write_text(json.dumps({"node": sys.executable, "server": str(FAKE)}))
        self.project = self.tmp / "Film"
        (self.project / ".claude").mkdir(parents=True)
        (self.project / "CLAUDE.md").write_text("# test film\n")
        shutil.copy(SKILL / "assets" / "harness" / "claude-settings.json", self.project / ".claude" / "settings.json")
        (self.project / ".codex").mkdir()
        shutil.copy(SKILL / "assets" / "harness" / "codex-config.toml", self.project / ".codex" / "config.toml")
        self.log = self.tmp / "requests.jsonl"
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("FAKE_", "FILM_EDITOR_CONNECTOR_", "FILM_EDITOR_PRC_"))}
        self.busy = self.tmp / "premiere-busy.json"
        self.env.update(FILM_EDITOR_HOME=str(self.home), FAKE_LOG=str(self.log),
                        FILM_EDITOR_CONNECTOR_PORT=str(free_port()), SPLICE87_PREMIERE_BUSY=str(self.busy))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_script(self, script, *args, timeout=60, **env):
        e = {**self.env, **env}
        p = subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True, env=e, timeout=timeout)
        return p.returncode, p.stdout, p.stderr

    def client(self, *args, **env):
        return self.run_script(CLIENT, *args, **env)

    def sent_tools(self):
        if not self.log.exists():
            return []
        return [m["params"]["name"] for m in map(json.loads, self.log.read_text().splitlines())
                if m.get("method") == "tools/call"]


class BusyEngine(Base):
    """2026-12-19: refresh_media held Premiere's engine for minutes; repeated 60 s timeouts piled requests behind it."""
    RECOVER = SKILL / "scripts" / "premiere_recover.py"

    def count(self, tool):
        return self.sent_tools().count(tool)

    def test_timeout_marks_busy_and_the_same_request_is_never_resent(self):
        q = '{"query": "a.jpg"}'
        rc, _, err = self.client("call", "find_project_items", q, "--timeout", "2", FAKE_HANG="find_project_items")
        self.assertEqual(rc, 4, err)
        self.assertIn("premiere_recover.py", err)
        self.assertEqual(json.loads(self.busy.read_text())["tool"], "find_project_items")
        rc, _, err = self.client("call", "find_project_items", q, "--timeout", "2")
        self.assertEqual(rc, 4)
        self.assertIn("not resent", err)
        self.assertEqual(self.count("find_project_items"), 1)

    def test_other_work_is_not_queued_behind_a_busy_engine(self):
        self.client("call", "find_project_items", '{"query": "a.jpg"}', "--timeout", "2", FAKE_HANG="find_project_items")
        rc, _, err = self.client("call", "get_sequences", "{}", "--timeout", "30", FAKE_HANG="get_project_info")
        self.assertEqual(rc, 4)
        self.assertIn("still busy", err)
        self.assertEqual(self.count("get_sequences"), 0)

    def test_a_free_engine_clears_the_marker_and_work_proceeds(self):
        self.client("call", "find_project_items", '{"query": "a.jpg"}', "--timeout", "2", FAKE_HANG="find_project_items")
        rc, out, err = self.client("call", "get_sequences", "{}")
        self.assertEqual(rc, 0, err)
        self.assertFalse(self.busy.exists())
        self.assertEqual(self.count("get_project_info"), 1)

    def test_get_status_is_never_gated(self):
        self.busy.write_text(json.dumps({"tool": "refresh_media", "key": "x", "since": __import__("time").time()}))
        rc, _, err = self.client("call", "get_status", "{}", FAKE_HANG="get_project_info")
        self.assertEqual(rc, 0, err)

    def test_recover_reports_healthy_and_clears(self):
        self.busy.write_text(json.dumps({"tool": "refresh_media", "key": "x", "since": __import__("time").time()}))
        rc, out, err = self.run_script(self.RECOVER, "--json", "--attempts", "1")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(json.loads(out)["verdict"], "healthy")
        self.assertFalse(self.busy.exists())

    def test_recover_is_bounded_and_names_the_button(self):
        rc, out, err = self.run_script(self.RECOVER, "--attempts", "2", "--step", "1", timeout=200,
                                       FAKE_HANG="get_project_info")
        self.assertEqual(rc, 4, out + err)
        self.assertIn("'Reconnect'", out)
        self.assertEqual(self.count("get_project_info"), 2)
        self.assertNotIn("refresh_media", self.sent_tools())


class Client(Base):
    def test_probe_live_and_refuses_every_denied_tool_without_sending_it(self):
        rc, out, err = self.client("probe", "--project", str(self.project), "--json", "--wait", "2")
        self.assertEqual(rc, 0, err)
        r = json.loads(out)
        self.assertTrue(r["connected"])
        self.assertEqual(r["refused"], DENIED)
        self.assertEqual(r["denied"], DENIED)
        self.assertEqual(r["server_exposes_denied"],
                         sorted({"save_project_as", "close_project", "create_proxy", "relink_media",
                                 "set_scratch_disks", "set_xmp_metadata"}))
        self.assertEqual(set(self.sent_tools()), {"get_status"}, "no denied tool may reach the server")

    def test_legacy_deletion_deny_also_refuses_direct_guarded_call(self):
        (self.project / ".claude" / "settings.json").write_text(json.dumps(
            {"permissions": {"deny": ["mcp__premiere-connector__delete_sequence"]}}))
        rc, output, error = self.client("call", "delete_inactive_sequence", "--project", str(self.project))
        self.assertEqual(rc, 2, output + error)
        self.assertNotIn("delete_inactive_sequence", self.sent_tools())

    def test_project_can_add_denied_tools_but_not_remove_any(self):
        (self.project / ".claude" / "settings.json").write_text(json.dumps(
            {"permissions": {"deny": ["mcp__premiere-connector__get_timeline_clips", "Bash(rm:*)"]}}))
        rc, out, err = self.client("probe", "--project", str(self.project), "--json", "--wait", "1")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["denied"], sorted(DENIED + ["get_timeline_clips"]))
        rc, out, err = self.client("call", "get_timeline_clips", "--project", str(self.project))
        self.assertEqual(rc, 2)
        self.assertIn("REFUSED", out)
        self.assertNotIn("get_timeline_clips", self.sent_tools())

    def test_a_sequence_with_a_denied_tool_is_refused_whole(self):
        rc, out, err = self.client("call", "get_project_info", "save_project_as", '{"path": "/tmp/x.prproj"}',
                                   "get_status", "--wait", "1")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("== save_project_as REFUSED", out)
        self.assertNotIn("== get_project_info", out)
        self.assertEqual(self.sent_tools(), [], "nothing in a refused sequence reaches the server")

    def test_call_runs_tools_in_order(self):
        rc, out, err = self.client("call", "get_project_info", "get_status", "--wait", "1")
        self.assertEqual(rc, 0, out + err)
        self.assertLess(out.index("== get_project_info"), out.index("== get_status\n"))

    def test_wildcard_and_server_wide_deny_rules(self):
        for rule in ("mcp__premiere-connector__*", "mcp__premiere-connector", "mcp__premiere-connector__save_*"):
            (self.project / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"deny": [rule]}}))
            rc, out, err = self.client("call", "save_project", "--project", str(self.project))
            self.assertEqual(rc, 2, rule)
            self.assertIn("REFUSED", out, rule)
        self.assertNotIn("save_project", self.sent_tools())

    def test_settings_local_rules_count(self):
        (self.project / ".claude" / "settings.local.json").write_text(json.dumps(
            {"permissions": {"deny": ["mcp__premiere-connector__get_project_info"]}}))
        rc, out, err = self.client("call", "get_project_info", "--project", str(self.project))
        self.assertEqual(rc, 2)
        self.assertEqual(self.sent_tools(), [])

    def test_list_marks_denied_tools(self):
        rc, out, err = self.client("list")
        self.assertEqual(rc, 0, err)
        self.assertIn("save_project_as  [DENIED]", out)
        self.assertIn("get_status\n", out)

    def test_timeout_is_diagnosed_as_a_probable_modal_dialog(self):
        rc, out, err = self.client("call", "get_project_info", "--timeout", "2", "--wait", "1",
                                   FAKE_HANG="get_project_info")
        self.assertEqual(rc, 4)
        self.assertIn("modal dialog", err)
        self.assertIn("Do not repeat a mutation blindly", err)

    def test_panel_not_connected(self):
        rc, out, err = self.client("probe", "--wait", "1", FAKE_PANEL="disconnected")
        self.assertEqual(rc, 5)
        self.assertIn("panel is not connected", err)

    def test_waits_for_a_late_panel(self):
        rc, out, err = self.client("probe", "--wait", "10", FAKE_PANEL="late:3")
        self.assertEqual(rc, 0, err)

    def test_save_and_export_refuse_a_pause_even_through_a_project_alias(self):
        sys.path.insert(0, str(SKILL / "scripts"))
        from production_roots import storage_pause_files
        alias = self.tmp / "alias"
        alias.symlink_to(self.project, target_is_directory=True)
        with mock.patch.dict(os.environ, self.env):
            _, marker = storage_pause_files(self.project)
        marker.parent.mkdir()
        marker.write_text("{}")
        for tool in ("save_project", "export_sequence"):
            rc, out, err = self.client("call", tool, "--project", str(alias))
            self.assertEqual(rc, 2, out + err)
            self.assertIn("recorded storage pause", out + err)
            self.assertNotIn(tool, self.sent_tools())

    def test_storage_sensitive_call_requires_the_open_project_to_match(self):
        for tool in ("save_project", "export_sequence"):
            rc, out, err = self.client("call", tool, "--project", str(self.project),
                                       FAKE_PROJECT_PATH=str(self.tmp / "Other" / "Other.prproj"))
            self.assertEqual(rc, 2, out + err)
            self.assertIn("outside --project", err)
            self.assertNotIn(tool, self.sent_tools())

    def test_parent_root_cannot_bypass_actual_projects_storage_pause(self):
        marker = self.project / ".film-editor" / "storage-pause.json"
        marker.parent.mkdir()
        marker.write_text("{}")
        rc, out, err = self.client("call", "save_project", "--project", str(self.project.parent),
                                   FAKE_PROJECT_PATH=str(self.project / "Sandbox.prproj"))
        self.assertEqual(rc, 2, out + err)
        self.assertIn("recorded storage pause", out + err)
        self.assertNotIn("save_project", self.sent_tools())

    def test_not_configured(self):
        (self.home / "connector.json").unlink()
        rc, out, err = self.client("probe")
        self.assertEqual(rc, 3)
        self.assertIn("not configured", err)

    def test_server_crash_reports_its_stderr(self):
        rc, out, err = self.client("probe", FAKE_CRASH="init")
        self.assertEqual(rc, 5)
        self.assertIn("Cannot find module", err)


class Preflight(Base):
    def test_ready(self):
        rc, out, err = self.run_script(SESSION, "preflight", "--project", str(self.project), "--wait", "2")
        self.assertEqual(rc, 0, out + err)
        self.assertIn(f"{len(DENIED)}/{len(DENIED)} denied tools refused", out)
        self.assertIn("result      : ready", out)

    def test_timeout(self):
        rc, out, err = self.run_script(SESSION, "preflight", "--project", str(self.project), "--timeout", "2",
                                       "--wait", "1", FAKE_HANG="get_status")
        self.assertEqual(rc, 4, out + err)
        self.assertIn("modal dialog", out)
        self.assertIn("result      : timeout", out)

    def test_not_connected(self):
        rc, out, err = self.run_script(SESSION, "preflight", "--project", str(self.project), "--wait", "1",
                                       FAKE_PANEL="disconnected")
        self.assertEqual(rc, 5, out + err)
        self.assertIn("result      : not connected", out)

    def test_unconfigured(self):
        (self.home / "connector.json").unlink()
        rc, out, err = self.run_script(SESSION, "preflight", "--project", str(self.project))
        self.assertEqual(rc, 3, out + err)


class Startup(Base):
    """`session.py startup`: connector + active project, deny-list refusal, exclusive Premiere lease."""

    def startup(self, *args, **env):
        return self.run_script(SESSION, "startup", "--project", str(self.project), "--wait", "1", *args, **env)

    def test_unconfigured_connector_stops_first(self):
        (self.home / "connector.json").unlink()
        rc, out, err = self.startup()
        self.assertEqual(rc, 3, out + err)
        self.assertIn("NOT READY", out)
        self.assertFalse((self.home / "premiere-lease.json").exists())

    def test_get_status_must_name_an_active_project(self):
        rc, out, err = self.startup(FAKE_NO_PROJECT="yes")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("names no active project", out)
        self.assertFalse((self.home / "premiere-lease.json").exists())

    def test_the_expected_project_must_be_active(self):
        rc, out, err = self.startup("--expect-project", "Other.prproj")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("not 'Other.prproj'", out)
        self.assertFalse((self.home / "premiere-lease.json").exists())

    def test_deny_list_refusal_is_proven_before_the_lease(self):
        rc, out, err = self.startup("--expect-project", "Sandbox.prproj")
        self.assertIn(f"{len(DENIED)}/{len(DENIED)} denied tools refused", out)
        self.assertIn("project     : Sandbox.prproj", out)
        self.assertTrue(set(DENIED).isdisjoint(self.sent_tools()))
        # the refusal line comes before the lease step, and without an authorised harness no lease is taken
        self.assertLess(out.index("denied tools refused"), out.index("-- 3. exclusive Premiere lease"))
        self.assertEqual(rc, 2, out + err)
        self.assertIn("NOT READY", out)
        self.assertFalse((self.home / "premiere-lease.json").exists())

    def test_a_denied_tool_the_server_offers_is_still_refused(self):
        rc, out, err = self.startup(FAKE_EXPOSE="save_project_as")
        self.assertIn(f"{len(DENIED)}/{len(DENIED)} denied tools refused", out)
        self.assertNotIn("save_project_as", self.sent_tools())
        self.assertNotEqual(rc, 0, out + err)


class StartupLease(unittest.TestCase):
    """The lease step in-process, with this test process standing in for the harness (no harness in CI).
    Port and process scans are stubbed: they need lsof and a harness process."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-startup-"))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.project = self.tmp / "Film"
        (self.project / ".claude").mkdir(parents=True)
        (self.project / "CLAUDE.md").write_text("# test film\n")
        shutil.copy(SKILL / "assets" / "harness" / "claude-settings.json", self.project / ".claude" / "settings.json")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("FAKE_", "FILM_EDITOR_"))}
        env.update(FILM_EDITOR_HOME=str(self.home), FILM_EDITOR_CONNECTOR_NODE=sys.executable,
                   FILM_EDITOR_CONNECTOR_SERVER=str(FAKE), FILM_EDITOR_CONNECTOR_PORT=str(free_port()))
        self.patch = mock.patch.dict(os.environ, env, clear=True)
        self.patch.start()
        spec = importlib.util.spec_from_file_location(f"session_{id(self)}", SESSION)
        self.S = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.S)
        started = self.S.proc(os.getpid())[1]
        self.me = {"harness": "claude-code", "config_dir": "~/.claude-film-test", "account": "unknown",
                   "pid": os.getpid(), "pid_started": started, "harness_overridden": False, "server_pid": None,
                   "thread_id": None}
        self.S.environment = lambda override=None: dict(self.me)
        self.S.port_owner = lambda env: {"state": "none"}
        self.S.other_sessions = lambda project, env: []
        self.quiet(self.S.cmd_authorise, argparse.Namespace(label="test", basis="scratch test, not the director",
                                                            scope="film-editor work only", harness=None))

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def quiet(self, fn, a):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fn(a)
        return rc, buf.getvalue()

    def startup(self, **kw):
        a = argparse.Namespace(project=str(self.project), expect_project=kw.get("expect"), wait=1.0, timeout=20.0,
                               note="", harness=None)
        return self.quiet(self.S.cmd_startup, a)

    def test_ready_takes_and_verifies_the_exclusive_lease(self):
        rc, out = self.startup(expect="Sandbox.prproj")
        self.assertEqual(rc, 0, out)
        self.assertIn("startup     : READY", out)
        lease = json.loads((self.home / "premiere-lease.json").read_text())
        self.assertEqual(lease["project"], str(self.project.resolve()))
        self.assertEqual(lease["holder"]["pid"], os.getpid())
        rc, out = self.startup()
        self.assertEqual(rc, 0, out)
        self.assertIn("already held", out)

    def test_a_lease_held_by_another_live_session_blocks(self):
        other = subprocess.Popen(["sleep", "60"])
        try:
            started = None
            for _ in range(50):
                info = self.S.proc(other.pid)
                if info:
                    started = info[1]
                    break
            holder = dict(self.me, pid=other.pid, pid_started=started, config_dir="~/.claude-other")
            self.S.save(self.S.PREMIERE_LEASE, {"holder": holder, "project": "/elsewhere", "claimed_at": "now",
                                                "generation": 3})
            rc, out = self.startup()
            self.assertEqual(rc, 2, out)
            self.assertIn("NOT READY", out)
            self.assertEqual(json.loads((self.home / "premiere-lease.json").read_text())["holder"]["pid"], other.pid)
        finally:
            other.kill()
            other.wait()

    def test_another_operator_on_the_connector_port_fails_verification(self):
        rc, out = self.startup()
        self.assertEqual(rc, 0, out)
        self.S.port_owner = lambda env: {"state": "other", "pid": 4242, "harness": "codex"}
        problems = self.S.exclusive_premiere(self.me, self.project.resolve())
        self.assertTrue(any("port" in p for p in problems), problems)
        self.S.port_owner = lambda env: {"state": "unknown"}
        self.assertTrue(self.S.exclusive_premiere(self.me, self.project.resolve()))

    def test_another_session_in_the_project_fails_verification(self):
        rc, out = self.startup()
        self.assertEqual(rc, 0, out)
        self.S.other_sessions = lambda project, env: [{"pid": 4243, "harness": "claude-code", "cwd": str(project)}]
        self.assertTrue(self.S.exclusive_premiere(self.me, self.project.resolve()))
        self.S.other_sessions = lambda project, env: None
        self.assertTrue(self.S.exclusive_premiere(self.me, self.project.resolve()))

    def test_outdated_install_refuses_ready_before_anything_else(self):
        with mock.patch.dict(os.environ, {"SPLICE87_LATEST_RELEASE": "v999.0.0"}):
            rc, out = self.startup(expect="Sandbox.prproj")
        self.assertEqual(rc, 2, out)
        self.assertIn("WARNING: outdated install", out)
        self.assertIn("pull --ff-only", out)
        self.assertIn("startup     : NOT READY — outdated install", out)
        self.assertNotIn("-- 1-2.", out)                       # no connector, no lease, no lifecycle
        self.assertFalse((self.home / "premiere-lease.json").exists())

    def test_outdated_install_accepted_with_a_reason_is_logged_and_ready(self):
        a = argparse.Namespace(project=str(self.project), expect_project="Sandbox.prproj", wait=1.0, timeout=20.0,
                               note="", harness=None, accept_outdated="director: finish tonight's export first")
        with mock.patch.dict(os.environ, {"SPLICE87_LATEST_RELEASE": "v999.0.0"}):
            rc, out = self.quiet(self.S.cmd_startup, a)
        self.assertEqual(rc, 0, out)
        self.assertIn("startup     : READY", out)
        self.assertIn("install OUTDATED (accepted: director: finish tonight's export first)", out)
        log = [json.loads(l) for l in (self.project / ".film-editor" / "handoffs.jsonl").read_text().splitlines()]
        ev = [e for e in log if e.get("event") == "accept-outdated"]
        self.assertEqual(ev[0]["latest"], "v999.0.0")
        self.assertEqual(ev[0]["reason"], "director: finish tonight's export first")

    def test_newer_than_release_is_only_a_note(self):
        with mock.patch.dict(os.environ, {"SPLICE87_LATEST_RELEASE": "v0.0.1"}):
            rc, out = self.startup(expect="Sandbox.prproj")
        self.assertEqual(rc, 0, out)
        self.assertIn("note: newer than the latest release", out)
        self.assertIn("install ahead", out)

    def test_premiere_lease_for_another_project_is_not_exclusive_here(self):
        rc, out = self.startup()
        self.assertEqual(rc, 0, out)
        lease = json.loads((self.home / "premiere-lease.json").read_text())
        lease["project"] = "/elsewhere"
        (self.home / "premiere-lease.json").write_text(json.dumps(lease))
        problems = self.S.exclusive_premiere(self.me, self.project.resolve())
        self.assertTrue(any("another project" in p for p in problems), problems)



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
    unittest.main(verbosity=2)
