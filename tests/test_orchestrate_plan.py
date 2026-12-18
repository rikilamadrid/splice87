#!/usr/bin/env python3
"""Orchestration planning: specialists, model tier, effort, order, concurrency, deduplication. Pure planning on
synthetic tasks and workstations; nothing is spawned.

    python3 tests/test_orchestrate_plan.py
"""
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import orchestrate_plan as op  # noqa: E402
import session  # noqa: E402

CALM = dict(pressure=1, swap_gb=0.0, cpus=10, observed=True)


def task(id_, **kw):
    return dict(id=id_, title=id_, **kw)


ROUTING = {"harness": "codex", "models": {"observed-a": ["low", "medium", "high"], "observed-b": ["medium"]},
           "default_model": "observed-a"}


def routed(tmp):
    f = Path(tmp) / "routing.json"
    f.write_text(json.dumps(ROUTING))
    return op.make_route(str(f), "codex")


class Routing(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.route = routed(d.name)

    def a(self, t, ws=CALM, route="routed"):
        return op.plan([t], ws, route=self.route if route == "routed" else None)["assignments"][t["id"]]

    def test_model_and_effort_come_from_session_routing_never_from_a_built_in_name(self):
        x = self.a(task("t", kind="implement", files=2))
        self.assertEqual((x["tier"], x["model"], x["effort"], x["strategy"]), ("routine", "observed-a", "medium", "subagent"))
        self.assertEqual(self.a(task("t", kind="implement", files=5, novel=True))["effort"], "high", "session's complex profile")

    def test_without_discovered_options_model_and_effort_are_unknown(self):
        x = self.a(task("t", kind="implement", files=2), route=None)
        self.assertEqual((x["model"], x["effort"]), ("unknown", "unknown"))
        src = (HERE.parent / "scripts" / "orchestrate_plan.py").read_text()
        self.assertNotIn('"sonnet"', src)
        self.assertNotIn('"opus"', src)

    def test_an_effort_the_model_does_not_offer_is_unknown_not_invented(self):
        f = Path(tempfile.mkdtemp()) / "r.json"
        f.write_text(json.dumps(dict(ROUTING, default_model="observed-b")))
        route = op.make_route(str(f), "codex")
        self.assertEqual(route("mechanical"), ("observed-b", "unknown"))
        with self.assertRaises(op.PlanError):
            op.make_route(str(f), "codex", model="absent-model")("standard")

    def test_only_genuinely_complex_work_gets_the_complex_tier(self):
        self.assertEqual(self.a(task("t", kind="implement", files=5, novel=True))["tier"], "complex")
        self.assertEqual(self.a(task("t", kind="implement", files=1, novel=True))["tier"], "routine")
        self.assertEqual(self.a(task("t", kind="review", files=6))["tier"], "routine", "size alone is not complexity")
        self.assertEqual(self.a(task("t", kind="implement", deep_reasoning=True))["tier"], "complex")

    def test_mechanical_work_is_low_effort(self):
        x = self.a(task("t", kind="mechanical"))
        self.assertEqual((x["tier"], x["effort"]), ("mechanical", "low"))

    def test_premiere_work_is_inline_for_the_orchestrator_and_never_delegated(self):
        for t in (task("p", kind="premiere"), task("q", kind="implement", needs_premiere=True)):
            x = self.a(t)
            self.assertEqual((x["strategy"], x["model"]), ("inline", "orchestrator"))

    def test_small_tasks_run_in_place(self):
        self.assertEqual(self.a(task("t", kind="docs", tokens=800))["strategy"], "inline")
        self.assertEqual(self.a(task("t", kind="docs", tokens=60000))["strategy"], "subagent")

    def test_delegated_workers_get_a_bounded_context(self):
        c = self.a(task("t", kind="research"))["context"]
        self.assertEqual((c["files_max"], c["paste_logs"]), (8, False))


class Concurrency(unittest.TestCase):
    def n(self, **ws):
        return op.concurrency(dict(CALM, **ws), op.policy_with())

    def test_three_workers_on_a_calm_workstation(self):
        self.assertEqual(self.n()[0], 3)

    def test_the_workstation_shrinks_it(self):
        self.assertEqual(self.n(pressure=2)[0], 2)
        self.assertEqual(self.n(pressure=4)[0], 0)
        self.assertEqual(self.n(swap_gb=12.0)[0], 3)            # residual swap alone is not pressure
        self.assertEqual(self.n(swapout_mb_s=200.0)[0], 0)
        self.assertEqual(self.n(swapout_mb_s=30.0)[0], 2)
        self.assertEqual(self.n(cpus=4)[0], 2)
        self.assertEqual(self.n(observed=False, pressure=None)[0], 1)

    def test_no_workers_means_everything_runs_in_place_and_says_why(self):
        got = op.plan([task("a", kind="research")], dict(CALM, pressure=4))
        self.assertEqual(got["assignments"]["a"]["strategy"], "inline")
        self.assertIn("cannot carry a worker", got["assignments"]["a"]["why"])

    def test_batches_never_exceed_the_limit(self):
        tasks = [task(f"t{i}", kind="research") for i in range(7)]
        got = op.plan(tasks, CALM)
        self.assertTrue(all(len(b) <= 3 for w in got["waves"] for b in w["delegated_batches"]))
        self.assertEqual(sum(len(b) for w in got["waves"] for b in w["delegated_batches"]), 7)


class Order(unittest.TestCase):
    def test_dependencies_make_waves_and_cycles_are_refused(self):
        got = op.plan([task("a", kind="research"), task("b", kind="implement", depends_on=["a"]),
                       task("c", kind="test", depends_on=["b"])], CALM)
        flat = [[i for b in w["delegated_batches"] for i in b] + w["inline_first"] for w in got["waves"]]
        self.assertEqual(flat, [["a"], ["b"], ["c"]])
        with self.assertRaisesRegex(op.PlanError, "cycle"):
            op.plan([task("a", depends_on=["b"]), task("b", depends_on=["a"])], CALM)
        with self.assertRaisesRegex(op.PlanError, "not in the plan"):
            op.plan([task("a", depends_on=["zzz"])], CALM)


class NoDuplicatedWork(unittest.TestCase):
    def test_same_key_is_one_task_and_current_outputs_are_skipped(self):
        got = op.plan([task("a", key="survey"), task("b", key="survey"),
                       task("c", output="x.json", inputs_hash="h1", output_hash="h1"),
                       task("d", output="y.json", inputs_hash="h2", output_hash="old", depends_on=["c"])], CALM)
        self.assertEqual(sorted(s["id"] for s in got["skipped"]), ["b", "c"])
        self.assertEqual(sorted(got["assignments"]), ["a", "d"], "a skipped dependency is satisfied, not missing")

    def test_duplicate_dependency_still_waits_for_the_original_task(self):
        st = op.dispatch([task("original", key="assets"), task("alias", key="assets"),
                          task("edit", kind="premiere", depends_on=["alias"])], host="codex", ws=CALM)
        self.assertEqual(st["items"]["edit"]["depends_on"], ["original"])
        self.assertEqual(op.runnable(st), ["original"])

    def test_waiting_never_polls(self):
        w = op.plan([task("a")], CALM)["waiting"]
        self.assertFalse(w["poll"])
        self.assertGreaterEqual(w["heartbeat_seconds"], 1200)


class Cli(unittest.TestCase):
    def test_plan_and_limits_and_errors(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "t.json"
            f.write_text(json.dumps([task("a", kind="research")]))
            run = lambda *a: subprocess.run([sys.executable, str(HERE.parent / "scripts/orchestrate_plan.py"), *a], capture_output=True, text=True)  # noqa: E731
            r = run("plan", str(f), "--json")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("a", json.loads(r.stdout)["assignments"])
            self.assertEqual(run("limits").returncode, 0)
            f.write_text(json.dumps([task("a", depends_on=["a"])]))
            self.assertEqual(run("plan", str(f)).returncode, 2)


class Dispatch(unittest.TestCase):
    """Pure planning: nothing is recorded here."""
    TASKS = [task("r1", kind="research", tokens=9000), task("r2", kind="research", tokens=9000),
             task("impl", kind="implement", depends_on=["r1", "r2"], tokens=9000),
             task("pp", kind="premiere", needs_premiere=True, depends_on=["impl"])]

    def make(self, host):
        return op.dispatch([dict(t) for t in self.TASKS], host=host, ws=None)

    def test_a_claude_code_host_delegates_through_the_agent_tool_with_bounded_prompts(self):
        st = self.make("claude-code")
        self.assertEqual(st["host_call"]["mechanism"], "Agent tool")
        r1 = st["items"]["r1"]
        if r1["mode"] == "delegate":
            self.assertIn("Do not touch Premiere", r1["prompt"])
        self.assertEqual(st["items"]["pp"]["mode"], "inline", "Premiere work is never delegated")

    def test_no_host_means_everything_sequential_in_dependency_order_one_at_a_time(self):
        st = self.make("none")
        self.assertEqual(st["max_concurrent"], 1)
        self.assertTrue(st["fallback"])
        self.assertTrue(all(i["mode"] == "inline" for i in st["items"].values()))
        order = []
        while True:
            nxt = op.runnable(st)
            if not nxt:
                break
            self.assertEqual(len(nxt), 1)
            order.append(nxt[0])
            st["items"][nxt[0]]["status"] = "done"
        self.assertEqual(order[-2:], ["impl", "pp"])
        self.assertTrue(op.status(st)["complete"])

    def test_a_failed_dependency_blocks_its_dependants_and_nothing_else_starts_them(self):
        st = self.make("none")
        st["items"]["r1"]["status"] = "failed"
        self.assertNotIn("impl", op.runnable(st))
        self.assertIn("impl", op.status(st)["blocked"])

    def test_host_detection_from_the_environment(self):
        self.assertEqual(op.detect_host({"CLAUDECODE": "1"}), "claude-code")
        self.assertEqual(op.detect_host({"CODEX_HOME": "/x"}), "codex")
        self.assertEqual(op.detect_host({}), "none")


class Recorded(unittest.TestCase):
    """Run through session.py's task ledger with synthetic lease and harness identities (nothing real is touched)."""
    TASKS = [task("a", kind="research", tokens=9000), task("b", kind="research", tokens=9000),
             task("c", kind="implement", depends_on=["a", "b"], tokens=9000)]

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.project = Path(scratch.name).resolve()
        (self.project / "CLAUDE.md").write_text("Synthetic project\n")
        self.env = {"harness": "codex", "config_dir": "synthetic", "pid": 10, "pid_started": "today"}
        self.lease = {"project": str(self.project), "generation": 1}
        for patcher in (mock.patch.object(session, "environment", return_value=self.env),
                        mock.patch.object(session, "require_authorised", return_value=True),
                        mock.patch.object(session, "lease_state", return_value=("mine", self.lease)),
                        mock.patch.object(session, "DATA", self.project / "private"),
                        mock.patch.object(session, "PREMIERE_LEASE", self.project / "private/premiere.json")):
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(op, "workstation", return_value=dict(CALM))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.routing = self.project / "routing.json"
        self.routing.write_text(json.dumps(ROUTING))
        self.tasks = self.project / "tasks.json"
        self.state = self.project / "plan.json"

    def cli(self, *args, ok=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = op.main(list(args))
        self.assertEqual(code, ok, out.getvalue() + err.getvalue())
        return err.getvalue() if ok else json.loads(out.getvalue())

    def dispatch(self, tasks=None, *extra, ok=0):
        self.tasks.write_text(json.dumps(tasks or self.TASKS))
        return self.cli("dispatch", str(self.tasks), "--project", str(self.project), "--state", str(self.state),
                        "--host", "codex", "--phase", "run1", *extra, ok=ok)

    def runs(self):
        return json.loads(session.tasks_path(self.project).read_text())["tasks"]["run1"]["phase"]["runs"]

    def work(self, tid, text="result of the worker\n"):
        """What a worker does: write its own declared output."""
        out = self.project / "orchestration/run1" / f"{tid}.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text)

    def st(self, cmd, *args, ok=0):
        return self.cli(cmd, "--state", str(self.state), *args, ok=ok)

    def test_dispatch_creates_a_session_phase_and_the_cap_is_session_s(self):
        out = self.dispatch(None, "--routing", str(self.routing), "--max-workers", "2")
        phase = json.loads(session.tasks_path(self.project).read_text())["tasks"]["run1"]["phase"]
        self.assertEqual(phase["max_workers"], min(2, out["max_concurrent"]))
        self.assertEqual(out["schema"], "orchestration/1")

    def test_a_worker_beyond_the_phase_cap_is_refused_through_orchestrate_plan(self):
        self.dispatch(None, "--max-workers", "1")
        self.st("start", "a")
        err = self.st("start", "b", ok=2)
        self.assertIn("concurrent worker limit", err)
        self.assertEqual(list(self.runs()), ["run1.a"])
        self.assertEqual(self.st("status")["counts"], {"running": 1, "pending": 2})
        self.assertEqual(self.st("next", ok=0), [], "nothing else may start while the cap is reached")

    def test_workers_are_recorded_only_through_session_dispatch_and_complete_worker(self):
        self.dispatch(None, "--routing", str(self.routing))
        self.st("start", "a", "--worker-id", "agent-a")
        run = self.runs()["run1.a"]
        self.assertEqual((run["worker_id"], run["mechanism"], run["outputs"]), ("agent-a", "Codex sub-agent", ["orchestration/run1/a.md"]))
        self.assertEqual((run["requested_model"], run["requested_effort"]), ("observed-a", "medium"))
        self.assertEqual(run["budget_tokens"], 9000)
        self.work("a")
        self.st("done", "a", "--summary", "found it")
        self.assertEqual(self.runs()["run1.a"]["status"], "done")
        self.assertEqual(self.st("status")["counts"]["done"], 1)

    def test_progress_is_read_from_session_records_never_from_the_plan_file(self):
        self.dispatch()
        self.st("start", "a")
        self.assertNotIn("status", json.dumps(json.loads(self.state.read_text())["items"]))
        session_task = json.loads(session.tasks_path(self.project).read_text())
        session_task["tasks"]["run1"]["phase"]["runs"]["run1.a"]["status"] = "failed"
        session.tasks_path(self.project).write_text(json.dumps(session_task))
        self.assertEqual(self.st("status")["counts"], {"failed": 1, "pending": 2})

    def test_output_ownership_conflicts_are_refused_by_session(self):
        both = [task("a", kind="research", output="shared.md"), task("b", kind="research", output="SHARED.md")]
        self.dispatch(both, "--max-workers", "2")
        self.st("start", "a")
        err = self.st("start", "b", ok=2)
        self.assertIn("owns a declared output", err)

    def test_model_and_effort_are_unknown_when_no_options_were_discovered(self):
        self.dispatch()
        self.st("start", "a")
        run = self.runs()["run1.a"]
        self.assertEqual((run["requested_model"], run["requested_effort"]), ("unknown", "unknown"))
        self.dispatch_items = json.loads(self.state.read_text())["items"]
        self.assertEqual(self.dispatch_items["a"]["model"], "unknown")

    def test_a_changed_saved_catalog_cannot_silently_change_the_planned_default(self):
        self.dispatch(None, "--routing", str(self.routing))
        self.routing.write_text(json.dumps(dict(ROUTING, default_model="observed-b")))
        self.assertEqual(self.st("next")[0]["model"], "observed-a")
        self.assertIn("saved routing snapshot changed", self.st("start", "a", "--reserve", ok=2))
        self.assertFalse(self.runs())
        report = self.st("start", "a", "--reserve", "--routing", str(self.routing))
        self.assertEqual(report["running"][0]["requested_model"], "observed-b")

    def test_a_legacy_plan_reuses_the_recorded_route_when_its_catalog_default_changes(self):
        self.dispatch(None, "--routing", str(self.routing))
        old = json.loads(self.state.read_text())
        old.pop("routing_sha256")
        self.state.write_text(json.dumps(old))
        self.routing.write_text(json.dumps(dict(ROUTING, default_model="observed-b")))
        default = self.st("start", "a", "--reserve")["running"][0]
        explicit = self.st("start", "b", "--reserve", "--routing", str(self.routing))["running"][1]
        self.assertEqual((default["requested_model"], default["requested_effort"]), ("observed-a", "medium"))
        self.assertEqual(explicit["requested_model"], "observed-b")

    def test_a_model_the_harness_did_not_discover_is_refused_not_invented(self):
        self.dispatch(None, "--model", "made-up", ok=2)
        self.dispatch(None, "--routing", str(self.routing), "--model", "made-up", ok=2)
        self.assertFalse(session.tasks_path(self.project).exists())

    def test_sequential_fallback_runs_one_inline_task_at_a_time_in_order(self):
        self.tasks.write_text(json.dumps(self.TASKS))
        out = self.cli("dispatch", str(self.tasks), "--project", str(self.project), "--state", str(self.state),
                       "--host", "none", "--phase", "run1")
        self.assertTrue(out["fallback"])
        self.assertEqual(out["max_concurrent"], 1)
        order = []
        while True:
            nxt = self.st("next")
            if not nxt:
                break
            self.assertEqual(len(nxt), 1)
            self.assertEqual(nxt[0]["mode"], "inline")
            order.append(nxt[0]["id"])
            self.st("start", nxt[0]["id"])
            self.assertEqual(self.runs()[f"run1.{nxt[0]['id']}"]["mechanism"], "inline")
            self.work(nxt[0]["id"])
            self.st("done", nxt[0]["id"], "--summary", "ok")
        self.assertEqual(order[-1], "c")
        self.assertTrue(self.st("status")["complete"])
        self.assertTrue((self.project / "orchestration/run1/c.md").is_file())

    def test_illegal_transitions_and_unmet_dependencies_are_refused(self):
        self.dispatch()
        self.st("start", "c", ok=2)
        self.st("done", "a", ok=2)
        self.st("start", "a")
        self.st("start", "a", ok=2)
        self.work("a")
        self.st("done", "a")
        self.st("done", "a", ok=2)

    def test_a_failed_worker_is_recorded_failed_and_blocks_its_dependants(self):
        self.dispatch(None, "--max-workers", "2")
        self.st("start", "a")
        self.st("fail", "a", "--summary", "could not read the source")
        self.assertEqual(self.runs()["run1.a"]["status"], "failed")
        self.st("start", "b")
        self.work("b")
        self.st("done", "b")
        s = self.st("status")
        self.assertEqual(s["blocked"], ["c"])
        self.assertFalse(s["complete"])

    def test_done_never_synthesises_evidence_a_missing_or_empty_output_is_refused(self):
        self.dispatch()
        self.st("start", "a")
        out = self.project / "orchestration/run1/a.md"
        err = self.st("done", "a", "--summary", "I did it", ok=2)
        self.assertIn("missing or empty", err)
        self.assertFalse(out.exists(), "no file was written on the worker's behalf")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("")
        self.assertIn("missing or empty", self.st("done", "a", "--summary", "I did it", ok=2))
        self.assertEqual(self.runs()["run1.a"]["status"], "running", "nothing was recorded")
        self.work("a")
        self.st("done", "a", "--summary", "I did it")
        self.assertEqual(self.runs()["run1.a"]["status"], "done")

    def test_inline_native_edit_runs_while_a_delegated_render_uses_the_only_slot(self):
        render = task("render", kind="research")
        edit = task("edit", kind="premiere")
        another = task("another-edit", kind="premiere", depends_on=["edit"])
        integrate = task("integrate", kind="premiere", depends_on=["render"])
        self.dispatch([render, edit, another, integrate], "--max-workers", "1")
        self.st("start", "render", "--reserve")
        self.st("attach", "render", "--worker-id", "actual-render-agent")
        self.assertTrue(self.st("status")["premiere_blocked"])
        self.st("start", "edit", ok=2)
        session.save(session.PREMIERE_LEASE, {**self.lease, "holder": self.env})
        with mock.patch.object(session, "alive", return_value=True):
            info = self.st("status")
            self.assertEqual(info["productive_inline"], "edit")
            self.assertIsNone(info["wait_seconds"])
            self.st("start", "edit")
            self.st("start", "integrate", ok=2)
            self.assertEqual(self.st("status")["wait_seconds"], 60)
            self.work("edit")
            self.st("done", "edit")
            self.assertEqual(self.st("status")["productive_inline"], "another-edit")
            self.work("render")
            self.st("done", "render")
            self.assertEqual(self.st("start", "integrate")["counts"]["running"], 1)
            self.assertIn("already has an active inline task", self.st("start", "another-edit", ok=2))

    def test_reservation_and_inspection_keep_ownership_until_process_exit(self):
        self.dispatch()
        reserved = self.st("start", "a", "--reserve")
        self.assertIn("no attached worker identity", reserved["inspect"][0]["reason"])
        self.st("start", "a", "--reserve", ok=2)
        self.work("a")
        self.assertIn("attach the actual worker identity", self.st("done", "a", ok=2))
        with mock.patch.object(session, "proc_status", return_value={"state": "alive", "started": "today"}), \
                mock.patch.object(session, "sh", return_value="00:00:01.00"):
            info = self.st("attach", "a", "--worker-id", "host-actual-a", "--pid", "123")
            self.assertEqual(info["running"][0]["activity"]["cpu"], "00:00:01.00")
            self.assertIn("still live", self.st("fail", "a", ok=2))
            self.assertIn("already recorded", self.st("inspect", "a", "--pid", "456", ok=2))
            with mock.patch.object(op, "elapsed", return_value=200):
                self.assertIn("no recent observed progress", self.st("inspect", "a")["inspect"][0]["reason"])
        with mock.patch.object(session, "proc_status", return_value={"state": "zombie"}):
            self.assertIn("subprocess exited", self.st("inspect", "a")["inspect"][0]["reason"])
            self.st("fail", "a", "--summary", "render process exited without usable evidence")
        self.st("start", "a", "--retry", "--inline")
        self.work("a", "retry output")
        self.st("done", "a")
        self.assertEqual(self.runs()["run1.a"]["status"], "failed")
        self.assertEqual(self.runs()["run1.a:2"]["mechanism"], "inline")
        self.assertEqual(self.runs()["run1.a:2"]["status"], "done")

    def test_failed_task_cannot_allocate_a_third_retry(self):
        self.dispatch()
        self.st("start", "a", "--inline")
        for _ in range(2):
            self.st("fail", "a", "--summary", "attempt exited without an output")
            self.st("start", "a", "--retry", "--inline")
        self.st("fail", "a", "--summary", "attempt exited without an output")
        self.assertIn("exhausted its 2 retries", self.st("start", "a", "--retry", "--inline", ok=2))
        runs = self.runs()
        self.assertEqual(list(runs), ["run1.a", "run1.a:2", "run1.a:3"])
        self.assertTrue(all(run["status"] == "failed" for run in runs.values()))

    def test_thresholds_disable_new_workers_and_handoff_keeps_existing_evidence(self):
        from session_checkpoint import allowance, snapshot, location
        self.dispatch()
        def save_usage(percent):
            snapshot(location(project=self.project), self.env, identity="test", initiative="test", boundary="progress",
                     next_operation="verify", usage=allowance(percent, "Observed account display"))
        self.st("start", "a")
        save_usage(15)
        self.assertIn("finish the active worker", self.st("start", "b", ok=2))
        save_usage(9)
        self.assertEqual(self.st("status")["inline_fallback"], "b")
        self.st("start", "b", ok=2)
        save_usage(4)
        self.assertIn("account allowance", self.st("start", "b", "--inline", ok=2))
        self.work("a")
        self.st("done", "a")
        self.assertEqual(self.st("status")["action"], "checkpoint and hand off")

    def test_reclaimed_plan_routes_only_new_runs_through_the_replacement_host(self):
        self.dispatch(None, "--routing", str(self.routing))
        self.st("start", "a", "--worker-id", "old-worker")
        self.work("a")
        self.st("done", "a")
        replacement = {**self.env, "harness": "claude-code", "pid": 11, "pid_started": "later"}
        with mock.patch.object(session, "environment", return_value=replacement), \
                mock.patch.object(session, "gone", return_value="old process exited"):
            rc, out = op.session_task(self.project, "reclaim", "--id", "run1")
            self.assertEqual(rc, 0, out)
            ready = next(i for i in self.st("next") if i["id"] == "b")
            self.assertEqual(ready["model"], "unknown")
            self.assertNotIn("observed-a", ready["prompt"])
            state = self.st("start", "b", "--reserve")
            self.assertEqual(state["host"], "claude-code")
        self.assertEqual(self.runs()["run1.a"]["mechanism"], "Codex sub-agent")
        self.assertEqual(self.runs()["run1.b"]["mechanism"], "Agent tool")

    def test_codex_substitution_preserves_the_claude_preference_and_actual_settings(self):
        claude = {**self.env, "harness": "claude-code", "workstation": "fixture-workstation"}
        codex = {**self.env, "pid": 11, "pid_started": "later", "workstation": claude["workstation"]}
        discovery = self.project / "claude-routing.json"
        discovery.write_text(json.dumps({"harness": "claude-code", "default_model": "observed-claude",
                                         "models": {"observed-claude": ["medium"]}}))
        self.tasks.write_text(json.dumps(self.TASKS))
        with mock.patch.object(session, "environment", return_value=claude):
            self.cli("dispatch", str(self.tasks), "--project", str(self.project), "--state", str(self.state),
                     "--phase", "run1", "--host", "claude-code", "--routing", str(discovery))
            self.st("start", "a", "--worker-id", "claude-original")
            self.work("a")
            self.st("done", "a")
        original, plan_bytes = self.runs()["run1.a"], self.state.read_bytes()
        with mock.patch.object(session, "environment", return_value=codex), \
                mock.patch.object(session, "gone", return_value="old process exited"):
            rc, output = op.session_task(self.project, "reclaim", "--id", "run1")
            self.assertEqual(rc, 0, output)
            flags = ("--fallback-model", "observed-b", "--routing-reason", "quota")
            ready = next(i for i in self.st("next") if i["id"] == "b")
            self.assertNotIn("observed-claude", ready["prompt"])
            self.assertIn("needs --routing", self.st("start", "b", *flags, ok=2))
            self.assertIn("for this harness", self.st("start", "b", "--reserve", "--routing", str(discovery), *flags, ok=2))
            self.assertEqual(list(self.runs()), ["run1.a"])
            reserved = self.st("start", "b", "--reserve", "--routing", str(self.routing), *flags)["running"][0]
            self.assertEqual((reserved["harness"], reserved["mechanism"], reserved["requested_model"]),
                             ("codex", "Codex sub-agent", "observed-b"))
            self.assertIn("Model observed-b, effort medium.", reserved["prompt"])
            self.assertNotIn("observed-claude", reserved["prompt"])
            route = reserved["routing_substitution"]
            self.assertEqual(route["preferred"], {"harness": "claude-code", "model": "observed-claude", "effort": "medium"})
            self.assertEqual(route["reason"], "quota")
            self.assertIn("is running", self.st("start", "b", "--retry", "--routing", str(self.routing), *flags, ok=2))
            self.st("attach", "b", "--worker-id", "codex-worker")
            self.work("b")
            self.st("done", "b", "--actual-model", "observed-runtime-model")
        runs = self.runs()
        self.assertEqual(runs["run1.a"], original)
        self.assertEqual(self.state.read_bytes(), plan_bytes)
        self.assertEqual((runs["run1.b"]["actual_model"], runs["run1.b"]["actual_effort"]),
                         ("observed-runtime-model", "unknown"))

    def test_substitution_keeps_the_lease_workstation_and_effort_constraints(self):
        self.env["workstation"] = "fixture-workstation"
        self.dispatch([task("work", kind="implement", deep_reasoning=True, tokens=9000),
                       task("alongside", kind="research"), task("after", kind="research", depends_on=["work"]),
                       task("edit", kind="premiere")],
                      "--routing", str(self.routing), "--max-workers", "1")
        flags = ("--routing", str(self.routing), "--fallback-model", "observed-b", "--routing-reason", "unavailable")
        self.assertIn("preferred effort", self.st("start", "work", "--reserve", *flags, ok=2))
        self.assertIn("dependencies", self.st("start", "after", *flags, ok=2))
        self.assertIn("delegated worker runs", self.st("start", "work", "--inline", *flags, ok=2))
        self.assertIn("Premiere lease", self.st("start", "edit", *flags, ok=2))
        foreign = self.project / "foreign.json"
        foreign.write_text(json.dumps(dict(ROUTING, workstation="elsewhere")))
        self.assertIn("different workstation", self.st("start", "work", "--reserve", *flags, "--routing", str(foreign),
                                                       "--fallback-effort", "medium", ok=2))
        with mock.patch.object(session, "environment", return_value={**self.env, "workstation": "elsewhere"}):
            self.assertIn("recorded workstation", self.st("start", "work", "--reserve", *flags, "--fallback-effort", "medium", ok=2))
            self.assertEqual(self.st("next")[0]["model"], "unknown")
        with mock.patch("session_checkpoint.current_allowance", return_value={"mode": "handoff"}):
            self.assertIn("account allowance", self.st("start", "work", "--reserve", *flags, "--fallback-effort", "medium", ok=2))
        self.assertFalse(self.runs())
        self.st("start", "work", "--reserve", *flags, "--fallback-effort", "medium")
        self.assertIn("concurrent worker limit", self.st("start", "alongside", "--reserve", *flags, ok=2))
        with mock.patch.object(session, "environment", return_value={**self.env, "workstation": "elsewhere"}):
            self.assertIn("recorded workstation", self.st("fail", "work", "--reconciled", "--summary", "exited", ok=2))
        self.assertIn("reconcile", self.st("fail", "work", "--summary", "exited", ok=2))
        self.st("fail", "work", "--reconciled", "--summary", "host confirmed no worker launched")
        before = self.runs()["run1.work"]
        self.st("start", "work", "--retry", "--reserve", *flags, "--fallback-effort", "medium")
        self.assertEqual(self.runs()["run1.work"], before)
        self.assertEqual(self.runs()["run1.work:2"]["routing_substitution"]["preferred"]["effort"], "high")

    def test_a_replacement_harness_cannot_attach_or_observe_an_existing_reservation(self):
        claude = {**self.env, "harness": "claude-code", "workstation": "fixture-workstation"}
        codex = {**self.env, "pid": 11, "pid_started": "later", "workstation": claude["workstation"]}
        with mock.patch.object(session, "environment", return_value=claude):
            self.dispatch(None, "--host", "claude-code")
            self.st("start", "a", "--reserve")
            self.st("start", "b", "--worker-id", "claude-attached")
        original = self.runs()["run1.a"]
        ledger = session.tasks_path(self.project)
        old = json.loads(ledger.read_text())
        legacy = old["tasks"]["run1"]["phase"]["runs"]["run1.b"]
        legacy.pop("workstation")
        legacy["process"] = {"pid": 1234, "pid_started": "origin-process"}
        ledger.write_text(json.dumps(old))
        with mock.patch.object(session, "environment", return_value=codex), \
                mock.patch.object(session, "gone", return_value="old process exited"), \
                mock.patch.object(session, "proc_status", side_effect=AssertionError("foreign process probe")):
            rc, output = op.session_task(self.project, "reclaim", "--id", "run1")
            self.assertEqual(rc, 0, output)
            self.assertIsNone(self.st("status")["running"][0]["prompt"])
            self.assertIn("originating harness", self.st("attach", "a", "--worker-id", "codex-worker", "--pid", "1234", ok=2))
            self.assertIn("originating harness", self.st("inspect", "a", "--pid", "1234", ok=2))
            self.work("a")
            self.assertIn("originating harness", self.st("done", "a", ok=2))
            self.assertIn("reconciled failure", self.st("fail", "a", "--summary", "exited", ok=2))
            self.assertIn("process provenance is unknown", self.st("fail", "b", "--reconciled", "--summary", "exited", ok=2))
            self.assertEqual((self.runs()["run1.a"], self.runs()["run1.b"]), (original, legacy))
            self.st("fail", "a", "--reconciled", "--summary", "originating harness confirms no worker was launched")
            self.assertTrue(session.unresolved_workers(self.project, codex))
            self.st("start", "a", "--retry", "--reserve", "--routing", str(self.routing),
                    "--fallback-model", "observed-b", "--routing-reason", "quota")
        old_run, new_run = self.runs()["run1.a"], self.runs()["run1.a:2"]
        for key in ("worker_id", "reserved", "harness", "mechanism", "requested_model", "requested_effort"):
            self.assertEqual(old_run[key], original[key])
        self.assertEqual((old_run["status"], old_run["actual_model"], old_run["reconciled_by"]["harness"]),
                         ("failed", "unknown", "codex"))
        self.assertEqual(new_run["harness"], "codex")

    def test_unattached_reservation_requires_reconciliation_before_retry(self):
        self.dispatch()
        self.st("start", "a", "--reserve")
        self.assertIn("reconcile the unattached", self.st("fail", "a", ok=2))
        self.st("start", "a", "--retry", "--reserve", ok=2)
        self.st("fail", "a", "--reconciled", "--summary", "The originating host confirms no worker was launched")
        self.st("start", "a", "--retry", "--reserve")
        self.assertTrue(self.runs()["run1.a:2"]["reserved"])

    def test_a_dependent_cannot_start_after_its_prerequisite_evidence_changes(self):
        self.dispatch([task("prepare"), task("integrate", depends_on=["prepare"])])
        self.st("start", "prepare")
        self.work("prepare")
        self.st("done", "prepare")
        self.work("prepare", "a different output")
        self.assertIn("evidence changed", self.st("start", "integrate", ok=2))
        self.assertNotIn("run1.integrate", self.runs())

    def test_usage_gates_direct_session_dispatch_and_applies_across_phases(self):
        from session_checkpoint import allowance, snapshot, location
        self.dispatch()
        snapshot(location(project=self.project), self.env, identity="test", initiative="test", boundary="progress",
                 next_operation="verify", usage=allowance(15, "Observed account display"))
        self.st("start", "a", "--reserve")
        rc, out = op.session_task(self.project, "start", "--id", "sibling", "--criteria", "other.md")
        self.assertEqual(rc, 0, out)
        args = ("--id", "sibling", "--run-id", "sibling.a", "--worker-id", "new-worker", "--files", "other.md")
        rc, out = op.session_task(self.project, "dispatch", *args, "--mechanism", "native")
        self.assertEqual(rc, 2, out)
        self.assertIn("finish the active worker", out)
        snapshot(location(project=self.project), self.env, identity="test", initiative="test", boundary="handoff",
                 next_operation="verify", usage=allowance(4, "Observed account display"))
        rc, out = op.session_task(self.project, "dispatch", *args, "--mechanism", "inline")
        self.assertEqual(rc, 2, out)
        self.assertIn("account allowance", out)

    def test_without_the_project_lease_nothing_is_recorded(self):
        with mock.patch.object(session, "lease_state", return_value=("other", {})):
            self.dispatch(ok=2)
        self.assertFalse(session.tasks_path(self.project).exists())


class Cli2(unittest.TestCase):
    def test_dispatch_needs_a_project(self):
        r = subprocess.run([sys.executable, str(HERE.parent / "scripts/orchestrate_plan.py"), "dispatch", "x.json",
                            "--state", "s.json"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
