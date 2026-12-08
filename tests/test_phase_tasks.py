"""Phase and worker records with synthetic lease and harness identities."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import session


class PhaseTasks(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.project = Path(scratch.name).resolve()
        (self.project / "CLAUDE.md").write_text("Synthetic project\n")
        self.env = {"harness": "codex", "config_dir": "synthetic", "pid": 10, "pid_started": "today"}
        self.lease = {"project": str(self.project), "generation": 1}

    def invoke(self, action, *args, phase="picture-lock", ok=0, lease_check=None):
        argv = ["session.py", "task", action, "--project", str(self.project), "--id", phase, *args]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(session, "environment", return_value=self.env), \
                mock.patch.object(session, "require_authorised", return_value=True), \
                mock.patch.object(session, "lease_state", return_value=("mine", self.lease), side_effect=lease_check), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            code = session.main()
        self.assertEqual(code, ok, out.getvalue())
        return out.getvalue()

    def test_completion_uses_owned_run_id_and_declared_evidence(self):
        self.invoke("start", "--criteria", "final.txt")
        self.invoke("done", ok=2)
        routing = self.project / "routing.json"
        routing.write_text(json.dumps({"harness": "codex", "models": {"observed-sol": ["low", "medium"]},
                                       "default_model": "observed-sol"}))
        self.invoke("dispatch", "--run-id", "dispatch-1", "--worker-id", "worker-a", "--mechanism", "native",
                    "--files", "final.txt", "--budget-tokens", "1000", "--routing", str(routing), "--profile", "mechanical")
        self.invoke("dispatch", "--run-id", "dispatch-2", "--worker-id", "worker-b", "--mechanism", "native", ok=2)
        self.invoke("start", "--criteria", "final.txt", ok=2)
        (self.project / "final.txt").write_text("verified picture lock\n")
        self.invoke("done", ok=2)
        self.invoke("complete-worker", "--run-id", "dispatch-1", "--worker-id", "worker-b", "--evidence", "final.txt", ok=2)
        self.invoke("complete-worker", "--run-id", "dispatch-1", "--worker-id", "worker-a", "--evidence", "final.txt",
                    "--observed-tokens", "1200")
        self.invoke("done")
        phase = json.loads(session.tasks_path(self.project).read_text())["tasks"]["picture-lock"]["phase"]
        record = phase["runs"]["dispatch-1"]
        self.assertEqual((record["requested_effort"], record["actual_effort"]), ("low", "unknown"))
        self.assertTrue(record["over_budget"])
        self.assertEqual(set(phase["evidence"]), {"final.txt"})
        self.invoke("complete-worker", "--run-id", "dispatch-1", "--worker-id", "worker-a", "--evidence", "final.txt", ok=2)

    def test_app_phase_uses_project_lease_identity_and_serializes_changes(self):
        self.lease["project"] = "/another-project"
        self.invoke("start", "--criteria", "first.txt", "--application", "premiere", ok=2)
        self.lease["project"] = str(self.project)
        self.invoke("start", "--criteria", "first.txt", "--application", "premiere")
        self.invoke("start", "--criteria", "next.txt", "--application", "premiere", phase="next", ok=2)
        (self.project / "first.txt").write_text("checked render")
        self.lease["generation"] = 2
        self.invoke("done", ok=2)
        self.invoke("reclaim")
        self.invoke("done")
        self.invoke("start", "--criteria", "next.txt", "--application", "premiere", phase="next")

    def test_worker_rechecks_project_lease_under_the_task_ledger_lock(self):
        self.invoke("start", "--criteria", "final.txt")
        ledger = session.tasks_path(self.project)
        lock = ledger.with_name(ledger.name + ".lock")
        original = ledger.read_bytes()
        for changed in (("held", self.lease), ("mine", {**self.lease, "generation": 2})):
            with self.subTest(changed=changed):
                def lease_check(*_):
                    return changed if lock.exists() else ("mine", self.lease)

                output = self.invoke("dispatch", "--run-id", "one", "--worker-id", "agent-1", "--mechanism", "native",
                                     "--files", "final.txt", lease_check=lease_check, ok=2)
                self.assertIn("lease changed", output)
                self.assertEqual(ledger.read_bytes(), original)

    def test_existing_or_replaced_artifacts_do_not_satisfy_new_work_automatically(self):
        evidence = self.project / "final.txt"
        evidence.write_text("old")
        self.invoke("start", "--criteria", "final.txt", "--max-workers", "2")
        self.invoke("dispatch", "--run-id", "one", "--worker-id", "agent-1", "--mechanism", "native", "--files", "final.txt")
        self.invoke("dispatch", "--run-id", "two", "--worker-id", "agent-2", "--mechanism", "native",
                    "--files", "FINAL.TXT", ok=2)
        self.invoke("start", "--criteria", "other.txt", phase="other")
        self.invoke("dispatch", "--run-id", "one", "--worker-id", "agent-2", "--mechanism", "native",
                    "--files", "other.txt", phase="other", ok=2)
        self.invoke("complete-worker", "--run-id", "one", "--worker-id", "agent-1", "--evidence", "final.txt", ok=2)
        evidence.write_text("verified")
        self.invoke("complete-worker", "--run-id", "one", "--worker-id", "agent-1", "--evidence", "final.txt")
        self.invoke("dispatch", "--run-id", "two", "--worker-id", "agent-2", "--mechanism", "native",
                    "--files", "extra.txt")
        evidence.write_text("replaced")
        (self.project / "extra.txt").write_text("verified supporting evidence")
        self.invoke("complete-worker", "--run-id", "two", "--worker-id", "agent-2", "--evidence", "extra.txt", "final.txt")
        self.invoke("done", ok=2)
        evidence.write_text("verified")
        self.invoke("done")

    def test_completed_phase_evidence_is_immutable(self):
        evidence = self.project / "final.txt"
        self.invoke("start", "--criteria", "final.txt")
        evidence.write_text("verified")
        self.invoke("done")
        before = session.tasks_path(self.project).read_bytes()
        self.invoke("done")
        evidence.write_text("replacement")
        self.invoke("done", "--reuse-evidence", ok=2)
        self.assertEqual(session.tasks_path(self.project).read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
