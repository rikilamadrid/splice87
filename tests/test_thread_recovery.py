"""Disposable tests for ending production ownership without stopping a shared host."""
import argparse
import contextlib
import io
import hashlib
import json
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import premiere_client as client
import session
import splice

OLD = "00000000-0000-0000-0000-000000000001"
NEW = "00000000-0000-0000-0000-000000000002"


class PortOwnership(unittest.TestCase):
    def test_denial_is_not_an_empty_connector_port(self):
        for output, error, code, expected in (
                ("", "", 1, "none"), ("", "denied", 1, "unknown"),
                ("p21\n", "partial process access", 0, "unknown")):
            with self.subTest(output=output, error=error), patch.object(
                session.subprocess, "run", return_value=CompletedProcess([], code, output, error)
            ):
                self.assertEqual(session.port_owner({"pid": 42})["state"], expected)

    def test_macos_socket_census_finds_a_listener_lsof_might_hide(self):
        header = "Proto Recv-Q Send-Q Local Address Foreign Address (state)\n"
        for suffix, expected in (("", True), (f"tcp4 0 0 *. {session.PORT} LISTEN\n", False),
                                 (f"tcp4 0 0 *.{session.PORT} *.* LISTEN\n", False)):
            with self.subTest(suffix=suffix), patch.object(session.sys, "platform", "darwin"), patch.object(
                session.subprocess, "run", return_value=CompletedProcess([], 0, header + suffix, "")
            ):
                self.assertEqual(session.connector_port_verified_free(), expected)

    def test_linux_socket_census_checks_both_address_families(self):
        header = "sl local_address rem_address st\n"
        listener = f"0: 00000000000000000000000000000000:{session.PORT:04X} 0:0000 0A\n"
        for ipv6, expected in ((header, True), (header + listener, False)):
            with patch.object(session.sys, "platform", "linux"), patch.object(
                Path, "read_text", side_effect=[header, ipv6]
            ):
                self.assertEqual(session.connector_port_verified_free(), expected)

    def test_another_listener_blocks_even_when_this_session_also_listens(self):
        with patch.object(session.subprocess, "run", return_value=CompletedProcess([], 0, "p20\np21\n", "")), \
                patch.object(session, "harness_ancestor", side_effect=[(19, "start", "claude-code"), (42, "start", "codex")]):
            owner = session.port_owner({"pid": 42})
        self.assertEqual(owner["state"], "other")
        self.assertEqual(owner["pid"], 20)


class ThreadRecovery(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        home = Path(directory.name).resolve()
        self.root = home / "production"
        self.root.mkdir()
        self.saved = self.root / "disposable.prproj"
        self.saved.write_bytes(b"saved fixture")
        self.lease = session.lease_path(self.root)
        self.app = home / "premiere-lease.json"
        self.old = {"pid": 42, "pid_started": "started", "thread_id": OLD, "harness": "codex",
                    "account": "unknown", "config_dir": str(home / "old-config"), "workstation": "fixture"}
        self.new = dict(self.old, thread_id=NEW, config_dir=str(home / "new-config"))
        self.app_body = self.make_lease(self.app, 14)
        self.make_lease(self.lease, 5)
        self.transcript = Path(self.old["config_dir"]) / "sessions/2026/12/06" / f"rollout-{OLD}.jsonl"
        self.transcript.parent.mkdir(parents=True)
        self.write_turn()
        self.args = argparse.Namespace(transfer_thread=OLD, claim=True, confirm_quiescent=True,
                                       note="Verified fixture save and no surviving workers", premiere=True,
                                       acknowledge_inflight=False, from_generation=5, from_premiere_generation=14,
                                       saved_project=str(self.saved),
                                       saved_sha256=hashlib.sha256(self.saved.read_bytes()).hexdigest())
        stack = ExitStack()
        self.addCleanup(stack.close)
        for key, value in {"PREMIERE_LEASE": self.app, "OUTSTANDING": home / "outstanding.json"}.items():
            stack.enter_context(patch.object(session, key, value))
        for key, value in {"proc_status": {"state": "alive", "why": "shared server running"}, "other_sessions": [],
                           "require_authorised": True, "port_owner": {"state": "none"}, "connector_port_verified_free": True,
                           "scheduled_jobs": [],
                           "deny_rules": "fixture rules"}.items():
            stack.enter_context(patch.object(session, key, return_value=value))

    def make_lease(self, path, generation):
        body = {"holder": self.old, "generation": generation, "project": str(self.root),
                "claimed_at": "2026-12-06T00:00:00+00:00"}
        session.save(path, body)
        return body

    def write_turn(self, extra=()):
        records = [{"type": "session_meta", "payload": {"id": OLD}},
                   {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "turn-1"}},
                   {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "turn-1",
                                                      "completed_at": int(time.time()) - 1}}]
        self.transcript.write_text("".join(json.dumps(row) + "\n" for row in [*records, *extra]))

    def retire(self):
        session.retire_codex_thread(self.args, self.new, self.root)

    def test_normal_diagnostics_show_transfer_inputs(self):
        out = io.StringIO()
        with patch.object(session, "environment", return_value=self.new), patch.object(
            session, "project_dir", return_value=self.root
        ), contextlib.redirect_stdout(out):
            rc = splice.main(["recover", "--project", str(self.root), "--premiere"])
        self.assertEqual(rc, 2)
        self.assertIn(f"generation 5; Codex thread {OLD}", out.getvalue())
        self.assertIn(f"generation 14; Codex thread {OLD}", out.getvalue())

    def test_shared_pid_does_not_make_another_thread_owner(self):
        self.assertEqual(session.lease_state(self.lease, self.new)[0], "held")
        self.assertEqual(session.lease_state(self.lease, self.old)[0], "mine")
        self.assertEqual(session.lease_state(self.lease, dict(self.old, pid_started="reused"))[0], "held")

    def test_interruption_after_retirement_fences_both_leases_on_restart(self):
        self.retire()
        self.assertEqual(session.load(self.app), self.app_body)
        self.assertEqual(session.lease_state(self.app, self.old)[0], "stale")
        self.assertEqual(session.lease_state(self.lease, self.old)[0], "stale")
        self.assertIsNone(session.claim_one(self.lease, self.old, self.root, "old resumption"))
        self.assertEqual(session.claim_one(self.lease, self.new, self.root, "resume"), 6)
        self.assertEqual(session.claim_one(self.app, self.new, self.root, "resume"), 15)
        self.assertEqual(session.lease_state(self.app, self.old)[0], "held")

    def test_concurrent_receivers_cannot_both_retire_the_same_generation(self):
        barrier = threading.Barrier(2)
        results = []
        def run():
            barrier.wait(timeout=5)
            try:
                self.retire()
                results.append(True)
            except ValueError:
                results.append(False)
        workers = [threading.Thread(target=run) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=10)
        self.assertCountEqual(results, [True, False])

    def test_active_or_unreadable_thread_does_not_retire(self):
        self.write_turn([{"type": "event_msg", "payload": {"type": "task_started", "turn_id": "turn-2"}}])
        with self.assertRaisesRegex(ValueError, "terminal"):
            self.retire()
        self.transcript.unlink()
        with self.assertRaisesRegex(ValueError, "rollout"):
            self.retire()
        self.assertFalse(session.retirement_path(self.root).exists())

    def test_transfer_refuses_a_shared_listener_or_unverified_socket_census(self):
        with patch.object(session, "port_owner", return_value={"state": "mine"}):
            with self.assertRaisesRegex(ValueError, "port must be verified free"):
                self.retire()
        with patch.object(session, "connector_port_verified_free", return_value=False):
            with self.assertRaisesRegex(ValueError, "port must be verified free"):
                self.retire()
        self.assertFalse(session.retirement_path(self.root).exists())

    def test_wrong_generation_save_and_ambiguous_workers_refuse(self):
        self.args.from_premiere_generation = 13
        with self.assertRaisesRegex(ValueError, "Premiere lease"):
            self.retire()
        self.args.from_premiere_generation = 14
        with patch.object(session, "other_sessions", return_value=None):
            with self.assertRaisesRegex(ValueError, "surviving work"):
                self.retire()
        self.saved.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.retire()
        self.assertFalse(session.retirement_path(self.root).exists())

    def test_third_thread_cannot_claim_either_half_of_a_reserved_transfer(self):
        self.retire()
        third = dict(self.new, thread_id="00000000-0000-0000-0000-000000000003")
        for path in (self.lease, self.app):
            self.assertIsNone(session.claim_one(path, third, self.root, "competing claim"))
        receiving = dict(self.new, pid=43, pid_started="new server")
        self.assertEqual(session.claim_one(self.lease, receiving, self.root, "resume"), 6)
        self.assertIsNone(session.claim_one(self.app, third, self.root, "between interrupted writes"))
        self.assertEqual(session.claim_one(self.app, receiving, self.root, "resume"), 15)

    def test_cleanup_cannot_remove_a_pending_recovery_or_its_fence(self):
        self.retire()
        with patch.object(session, "environment", return_value=self.new), patch.object(
            session, "data_home", return_value=self.app.parent
        ):
            with self.assertRaisesRegex(session.CleanupBlocked, "reserved recovery"):
                session.release_before_cleanup(self.root)
            self.assertTrue(self.lease.exists())
            self.assertTrue(self.app.exists())
            self.assertEqual(session.claim_one(self.lease, self.new, self.root, "resume"), 6)
            with self.assertRaisesRegex(session.CleanupBlocked, "reserved recovery"):
                session.release_before_cleanup(self.root)
            self.assertTrue(self.lease.exists())
            self.assertTrue(self.app.exists())

    def test_future_terminal_and_activity_after_terminal_refuse(self):
        future = {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "turn-1",
                                                   "completed_at": time.time() + 100}}
        self.write_turn([future])
        with self.assertRaisesRegex(ValueError, "terminal"):
            self.retire()
        self.write_turn()
        body = dict(self.app_body, heartbeat_at=session.now())
        session.save(self.app, body)
        with self.assertRaisesRegex(ValueError, "predates activity"):
            self.retire()

    def test_unconfirmed_worker_and_invalid_journal_refuse(self):
        task = {"phase": {"runs": {"run": {"status": "running", "mechanism": "subagent"}}}}
        session.save(session.tasks_path(self.root), {"tasks": {"phase": task}})
        with self.assertRaisesRegex(ValueError, "worker"):
            self.retire()
        session.tasks_path(self.root).unlink()
        journal = self.root / ".film-editor/builds/journal.jsonl"
        journal.parent.mkdir()
        journal.write_text("invalid")
        with self.assertRaisesRegex(ValueError, "operation journal"):
            self.retire()
        journal.unlink()
        (journal.parent / "._journal.jsonl").write_bytes(bytes.fromhex("00051607") + b"sidecar")
        self.retire()

    def test_connector_refuses_retired_identity_before_sending(self):
        self.retire()
        with patch.dict("os.environ", {"CODEX_THREAD_ID": OLD}):
            for root in (self.root, self.root.parent, None):
                conn = client.Client("node", "server", [], project=root)
                with patch.object(conn, "_send") as send:
                    with self.assertRaisesRegex(client.ClientError, "retired"):
                        conn.request("tools/call", {"name": "overwrite_clip"})
                    send.assert_not_called()

    def test_connector_holds_application_lock_through_mutation(self):
        conn = client.Client("node", "server", [], project=self.root)
        def request(*args):
            with self.assertRaises(session.LockBusy):
                with session.locked(self.app, nowait=True):
                    self.fail("transfer could interleave with a mutation")
            return "reply"
        with patch.dict("os.environ", {"CODEX_THREAD_ID": OLD}), patch.object(conn, "_request", side_effect=request):
            self.assertEqual(conn.request("tools/call", {"name": "overwrite_clip"}), "reply")

    def test_studio_recovery_claims_both_leases_for_a_claude_receiver(self):
        receiver = dict(self.new, harness="claude-code", thread_id=None, pid=43, config_dir="~/.claude")
        with patch.object(session, "environment", return_value=receiver):
            rc = splice.main(["recover", "--project", str(self.root), "--premiere", "--claim",
                              "--transfer-thread", OLD, "--from-generation", "5",
                              "--from-premiere-generation", "14", "--confirm-quiescent",
                              "--saved-project", str(self.saved), "--saved-sha256", self.args.saved_sha256,
                              "--note", self.args.note])
        self.assertEqual(rc, 0)
        self.assertEqual(session.load(self.lease)["generation"], 6)
        self.assertEqual(session.load(self.app)["generation"], 15)
        self.assertEqual(session.lease_state(self.app, receiver)[0], "mine")

    def test_unknown_liveness_and_different_workstation_are_held(self):
        with patch.object(session, "proc_status", return_value={"state": "unknown", "why": "restricted"}):
            self.assertEqual(session.lease_state(self.lease, self.old)[0], "held")
        with patch.object(session, "proc_status", return_value={"state": "absent", "why": "remote"}):
            self.assertEqual(session.lease_state(self.lease, dict(self.new, workstation="other"))[0], "held")

    def test_studio_routes_recovery_to_the_same_command(self):
        with patch.object(session, "main", return_value=4) as recover:
            self.assertEqual(splice.main(["recover", "--project", str(self.root)]), 4)
            recover.assert_called_once_with(["recover", "--project", str(self.root)])


if __name__ == "__main__":
    unittest.main()
