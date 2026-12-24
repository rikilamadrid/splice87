"""Adobe scheduler: priorities, bounded cycles, budgets, cooperative preemption at saved checkpoints, safe automatic
release (idle, compacting, offline) and automatic handover. Offline: leases are files, holders are real `sleep`
processes, Premiere is never contacted. Regression for the 2026-12-20 Annecy incident."""
import importlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="s87-sched-")
        self.root = Path(self.tmp.name)
        self.saved = os.environ.get("FILM_EDITOR_HOME")
        os.environ["FILM_EDITOR_HOME"] = str(self.root / "home")
        import session
        import adobe_scheduler
        self.S = importlib.reload(session)
        self.A = importlib.reload(adobe_scheduler)
        self.procs = []
        self.annecy = self.production("Eurotrip 2016")
        self.ns = self.production("NS001")

    def tearDown(self):
        for p in self.procs:
            p.kill()
            p.wait()
        if self.saved is None:
            os.environ.pop("FILM_EDITOR_HOME", None)
        else:
            os.environ["FILM_EDITOR_HOME"] = self.saved
        self.tmp.cleanup()

    def production(self, name):
        d = self.root / name
        (d / ".film-editor").mkdir(parents=True)
        (d / f"{name}.prproj").write_text("x")
        return d

    def holder(self, harness="codex", thread=None):
        p = subprocess.Popen(["sleep", "600"])
        self.procs.append(p)
        for _ in range(50):
            info = self.S.proc(p.pid)
            if info:
                break
            time.sleep(0.05)
        return {"harness": harness, "config_dir": str(self.root / "cfg"), "account": "x", "pid": p.pid,
                "pid_started": info[1], "harness_overridden": False, "server_pid": None, "thread_id": thread,
                "workstation": os.uname().nodename}

    def hold_premiere(self, env, project, claimed_ago_s=0, generation=7):
        claimed = self.S.dt.datetime.fromtimestamp(time.time() - claimed_ago_s).astimezone().isoformat(timespec="seconds")
        self.S.save(self.S.PREMIERE_LEASE, {"holder": env, "project": str(project), "claimed_at": claimed,
                                            "heartbeat_at": claimed, "note": "", "generation": generation})
        self.A.claimed(env, project, generation)

    def mutate(self, env, project, ago_s=0):
        self.A.note_activity("premiere", project, "add_clip", env)
        doc = self.S.load(self.A.activity_path())
        doc["epoch"] = time.time() - ago_s
        self.S.save(self.A.activity_path(), doc)

    def save_project(self, project, ago_s=0):
        p = project / f"{project.name}.prproj"
        t = time.time() - ago_s
        os.utime(p, (t, t))

    def run_as(self, env, *argv):
        out = io.StringIO()
        with mock.patch.object(self.S, "environment", lambda override=None: env), redirect_stdout(out):
            rc = self.A.main(list(map(str, argv)))
        return rc, out.getvalue()

    def request(self, env, project, priority=None):
        args = ["request", "--project", project] + (["--priority", priority] if priority else [])
        rc, out = self.run_as(env, *args)
        self.assertEqual(rc, 0, out)
        return json.loads(out.strip().splitlines()[-1])["id"]

    def queue(self):
        return self.A.load_queue()


class EmptyQueue(Base):
    def test_no_queue_never_refuses_a_claim(self):
        env = self.holder()
        self.assertIsNone(self.A.claim_refusal(env, self.annecy))


class PriorityAndPreemption(Base):
    def test_urgent_waiter_preempts_and_checkpoint_yields_and_hands_over(self):
        annecy, ns = self.holder(thread="01a29308-a79a-70e2-930e-59a73c6ae3b7"), self.holder(thread="01a29306-fb75-7011-a94e-55c55eebab32")
        self.hold_premiere(annecy, self.annecy)
        self.mutate(annecy, self.annecy, ago_s=30)
        rid = self.request(ns, self.ns, "urgent")
        o = self.queue()["occupancy"]["7"]
        self.assertIn("better priority", o["preempt"]["reason"])
        self.assertTrue(self.A.notice_path(annecy).is_file())
        self.save_project(self.annecy)                      # saved after the last mutation
        rc, out = self.run_as(annecy, "checkpoint", "--project", self.annecy, "--note", "IG v2 fixed")
        self.assertEqual(rc, self.A.YIELDED, out)
        self.assertFalse(self.S.PREMIERE_LEASE.exists())
        row = next(r for r in self.queue()["requests"] if r["id"] == rid)
        self.assertEqual(row["state"], "granted")
        requeued = [r for r in self.queue()["requests"] if self.S.same_process(r["holder"], annecy)]
        self.assertEqual(requeued[-1]["state"], "waiting")
        self.assertTrue((self.annecy / ".film-editor/scheduler/checkpoint.json").is_file())
        rc, out = self.run_as(ns, "wait", "--id", rid, "--wait-max", 1)
        self.assertEqual(rc, 0, out)
        self.assertIn("GRANTED", out)

    def test_unsaved_changes_are_not_a_safe_point(self):
        annecy, ns = self.holder(), self.holder(thread="t2")
        self.hold_premiere(annecy, self.annecy)
        self.save_project(self.annecy, ago_s=60)
        self.mutate(annecy, self.annecy, ago_s=5)           # changed after the save
        self.request(ns, self.ns, "urgent")
        rc, out = self.run_as(annecy, "checkpoint", "--project", self.annecy)
        self.assertEqual(rc, self.A.UNSAFE, out)
        self.assertTrue(self.S.PREMIERE_LEASE.exists())

    def test_grant_blocks_other_claimants_and_lower_priority_is_overtaken(self):
        a, b, c = self.holder(thread="a"), self.holder(thread="b"), self.holder(thread="c")
        rid = self.request(b, self.ns, "urgent")
        self.assertEqual(next(r for r in self.queue()["requests"] if r["id"] == rid)["state"], "granted")
        self.assertIn("granted premiere to NS001", self.A.claim_refusal(a, self.annecy))
        self.assertIsNone(self.A.claim_refusal(b, self.ns))
        self.request(c, self.annecy, "background")
        self.A.claimed(b, self.ns, 9)                       # b claims; c still waits behind nobody better
        self.assertIsNone(self.A.claim_refusal(c, self.annecy))

    def test_holder_renewal_is_not_refused_mid_work(self):
        annecy, ns = self.holder(thread="a"), self.holder(thread="b")
        self.hold_premiere(annecy, self.annecy)
        self.mutate(annecy, self.annecy, ago_s=5)
        self.request(ns, self.ns, "urgent")
        self.assertIsNone(self.A.claim_refusal(annecy, self.annecy))
        self.assertIsNotNone(self.queue()["occupancy"]["7"]["preempt"])

    def test_unclaimed_grant_passes_on(self):
        a, b = self.holder(thread="a"), self.holder(thread="b")
        r1 = self.request(a, self.annecy, "urgent")
        r2 = self.request(b, self.ns, "normal")
        q = self.queue()
        g = next(r for r in q["requests"] if r["id"] == r1)
        g["granted_at"] = "2000-01-01T00:00:00+00:00"
        self.S.save(self.A.queue_path(), q)
        self.A.run_tick()
        states = {r["id"]: r["state"] for r in self.queue()["requests"]}
        self.assertEqual(states[r2], "granted")
        self.assertEqual(states[r1], "waiting")

    def test_dead_requester_is_abandoned(self):
        a = self.holder(thread="a")
        rid = self.request(a, self.ns)
        self.procs[0].kill(); self.procs[0].wait()
        self.A.run_tick()
        self.assertEqual(next(r for r in self.queue()["requests"] if r["id"] == rid)["state"], "abandoned")

    def test_occupancy_budget_preempts_an_equal_priority_holder(self):
        annecy, ns = self.holder(thread="a"), self.holder(thread="b")
        self.hold_premiere(annecy, self.annecy, claimed_ago_s=2 * 3600)
        q = self.queue(); q["occupancy"]["7"]["since"] = self.S.load(self.S.PREMIERE_LEASE)["claimed_at"]
        self.S.save(self.A.queue_path(), q)
        self.mutate(annecy, self.annecy, ago_s=10)
        self.request(ns, self.ns)
        self.assertIn("while NS001 waits", self.queue()["occupancy"]["7"]["preempt"]["reason"])


class SafeAutomaticRelease(Base):
    def test_idle_saved_lease_is_released_when_someone_waits(self):
        annecy, ns = self.holder(thread="a"), self.holder(thread="b")
        self.hold_premiere(annecy, self.annecy)
        self.mutate(annecy, self.annecy, ago_s=900)
        self.save_project(self.annecy, ago_s=800)
        rid = self.request(ns, self.ns)
        self.assertFalse(self.S.PREMIERE_LEASE.exists())
        self.assertEqual(next(r for r in self.queue()["requests"] if r["id"] == rid)["state"], "granted")
        rec = (self.S.DATA / "leases" / "recoveries.jsonl").read_text()
        self.assertIn("scheduler-release", rec)
        self.assertEqual(json.loads(self.A.notice_path(annecy).read_text())["kind"], "released")

    def test_unconfirmed_native_operation_keeps_the_lease(self):
        annecy, ns = self.holder(thread="a"), self.holder(thread="b")
        self.hold_premiere(annecy, self.annecy)
        self.mutate(annecy, self.annecy, ago_s=900)
        self.save_project(self.annecy, ago_s=800)
        builds = self.annecy / ".film-editor" / "builds"
        builds.mkdir()
        (builds / "b.jsonl").write_text(json.dumps({"ev": "intent", "key": "k1", "t": "x"}) + "\n")
        self.request(ns, self.ns)
        self.assertTrue(self.S.PREMIERE_LEASE.exists())

    def test_nobody_waiting_means_no_release(self):
        annecy = self.holder(thread="a")
        self.hold_premiere(annecy, self.annecy)
        self.mutate(annecy, self.annecy, ago_s=900)
        self.save_project(self.annecy, ago_s=800)
        self.A.run_tick()
        self.assertTrue(self.S.PREMIERE_LEASE.exists())

    def test_precompact_keeps_the_lease_while_nobody_waits(self):
        """2026-12-24: a compaction between two saves of a running build released Premiere and the next step died."""
        annecy, ns = self.holder(thread="a"), self.holder(thread="b")
        self.hold_premiere(annecy, self.annecy)
        self.mutate(annecy, self.annecy, ago_s=20)
        self.save_project(self.annecy, ago_s=10)
        with mock.patch("sys.stdin", io.StringIO("")):
            rc, out = self.run_as(annecy, "precompact")
        self.assertEqual(rc, 0)
        self.assertIn("nobody else waits", out)
        self.assertEqual(self.S.load(self.S.PREMIERE_LEASE)["generation"], 7)
        self.request(ns, self.ns)                           # someone queues while the build is between two saves
        self.assertTrue(self.S.PREMIERE_LEASE.exists())

    def test_a_compaction_before_the_save_does_not_cost_the_lease_either(self):
        annecy, ns = self.holder(thread="a"), self.holder(thread="b")
        self.hold_premiere(annecy, self.annecy)
        self.save_project(self.annecy, ago_s=60)
        self.mutate(annecy, self.annecy, ago_s=5)
        with mock.patch("sys.stdin", io.StringIO("")):
            self.run_as(annecy, "precompact")
        self.mutate(annecy, self.annecy, ago_s=2)
        self.save_project(self.annecy, ago_s=1)
        self.request(ns, self.ns)
        self.assertTrue(self.S.PREMIERE_LEASE.exists())

    def test_a_lease_kept_at_compaction_goes_to_the_next_waiter_once_idle(self):
        annecy, ns = self.holder(thread="a"), self.holder(thread="b")
        self.hold_premiere(annecy, self.annecy)
        self.mutate(annecy, self.annecy, ago_s=900)
        self.save_project(self.annecy, ago_s=800)
        with mock.patch("sys.stdin", io.StringIO("")):
            self.run_as(annecy, "precompact")
        self.request(ns, self.ns)
        self.assertFalse(self.S.PREMIERE_LEASE.exists())

    def test_precompact_checkpoints_and_releases_when_safe(self):
        annecy, ns = self.holder(thread="a"), self.holder(thread="b")
        self.hold_premiere(annecy, self.annecy)
        self.mutate(annecy, self.annecy, ago_s=20)
        self.request(ns, self.ns)                           # not yet saved: the waiter waits
        self.save_project(self.annecy, ago_s=10)
        with mock.patch("sys.stdin", io.StringIO('{"trigger": "auto"}')):
            rc, out = self.run_as(annecy, "precompact")
        self.assertEqual(rc, 0, out)
        self.assertFalse(self.S.PREMIERE_LEASE.exists())
        ck = json.loads((self.annecy / ".film-editor/scheduler/checkpoint.json").read_text())
        self.assertEqual(ck["kind"], "compacting")
        self.assertIn("auto", ck["note"])

    def test_precompact_unsafe_keeps_lease_then_reaper_releases_once_saved(self):
        annecy, ns = self.holder(thread="a"), self.holder(thread="b")
        self.hold_premiere(annecy, self.annecy)
        self.save_project(self.annecy, ago_s=60)
        self.mutate(annecy, self.annecy, ago_s=5)
        self.request(ns, self.ns)
        with mock.patch("sys.stdin", io.StringIO("")):
            rc, out = self.run_as(annecy, "precompact")
        self.assertEqual(rc, 0)
        self.assertIn("Premiere kept", out)
        self.assertEqual(self.queue()["occupancy"]["7"]["state"], "compacting")
        self.request(ns, self.ns)
        self.assertTrue(self.S.PREMIERE_LEASE.exists())     # still unsaved
        self.save_project(self.annecy)                       # the auto-save lands
        self.A.run_tick()
        self.assertFalse(self.S.PREMIERE_LEASE.exists())    # compacting holder: no idle wait needed

    def test_precompact_never_fails(self):
        env = self.holder(thread="a")
        with mock.patch.object(self.A, "release_if_safe", side_effect=RuntimeError("boom")), \
                mock.patch("sys.stdin", io.StringIO("")):
            rc, out = self.run_as(env, "precompact")
        self.assertEqual(rc, 0)
        self.assertIn("boom", out)

    def test_offline_releases_when_safe(self):
        annecy = self.holder(thread="a")
        self.hold_premiere(annecy, self.annecy)
        self.mutate(annecy, self.annecy, ago_s=20)
        self.save_project(self.annecy, ago_s=10)
        rc, out = self.run_as(annecy, "offline", "--project", self.annecy, "--note", "lesson analysis")
        self.assertEqual(rc, self.A.YIELDED, out)
        self.assertFalse(self.S.PREMIERE_LEASE.exists())


class BoundedCyclesAndBudgets(Base):
    def test_third_qc_cycle_is_bounded_until_new_director_feedback(self):
        env = self.holder(thread="a")
        for _ in range(2):
            rc, out = self.run_as(env, "phase", "--project", self.annecy, "--phase", "qc", "--deliverable", "IG")
            self.assertEqual(rc, 0, out)
        rc, out = self.run_as(env, "phase", "--project", self.annecy, "--phase", "qc", "--deliverable", "IG")
        self.assertEqual(rc, self.A.OVER)
        self.assertIn("BOUNDED", out)
        rc, _ = self.run_as(env, "phase", "--project", self.annecy, "--phase", "qc", "--deliverable", "YouTube")
        self.assertEqual(rc, 0)                              # bounds are per deliverable
        with self.assertRaises(SystemExit):
            self.run_as(env, "cycles", "--project", self.annecy, "new-round")
        self.run_as(env, "cycles", "--project", self.annecy, "new-round", "--feedback", "director: fix the radio caption")
        rc, _ = self.run_as(env, "phase", "--project", self.annecy, "--phase", "qc", "--deliverable", "IG")
        self.assertEqual(rc, 0)

    def test_phase_over_time_budget_reports_and_preempts_when_others_wait(self):
        annecy, ns = self.holder(thread="a"), self.holder(thread="b")
        self.hold_premiere(annecy, self.annecy)
        self.mutate(annecy, self.annecy, ago_s=5)
        self.run_as(annecy, "phase", "--project", self.annecy, "--phase", "qc", "--tokens", 1000)
        q = self.queue()
        q["occupancy"]["7"]["phase"]["started"] = "2000-01-01T00:00:00+00:00"
        self.S.save(self.A.queue_path(), q)
        self.request(ns, self.ns)
        rc, out = self.run_as(annecy, "budget", "--project", self.annecy, "--tokens", 500_000)
        self.assertEqual(rc, self.A.OVER, out)
        self.assertIn("OVER", out)
        self.assertIn("tokens", out)
        self.assertIn("PREEMPTED", out)

    def test_codex_tokens_are_read_from_the_thread_rollout(self):
        thread = "01a29308-a79a-70e2-930e-59a73c6ae3b7"
        env = self.holder(thread=thread)
        d = Path(env["config_dir"]) / "sessions" / "2026" / "12" / "20"
        d.mkdir(parents=True)
        use = {"input_tokens": 1_000_000, "cached_input_tokens": 200_000, "output_tokens": 50_000}
        (d / f"rollout-2026-12-20T11-39-07-{thread}.jsonl").write_text(
            json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": use}}}) + "\n")
        self.assertEqual(self.A.codex_tokens(env), 850_000)


class Hook(Base):
    def test_install_hook_is_idempotent(self):
        settings = self.root / "settings.json"
        settings.write_text("{}")
        for _ in range(2):
            self.run_as(self.holder(), "install-hook", "--settings", settings)
        doc = json.loads(settings.read_text())
        self.assertEqual(len(doc["hooks"]["PreCompact"]), 1)
        self.assertEqual(len(doc["hooks"]["PreToolUse"]), 1)
        self.assertEqual(doc["hooks"]["PreToolUse"][0]["matcher"], "mcp__premiere-connector__.*")
        self.assertIn('"$f" precompact', doc["hooks"]["PreCompact"][0]["hooks"][0]["command"])

    def test_install_hook_preserves_existing_hooks_and_settings(self):
        settings = self.root / "settings.json"
        existing = {"model": "opus", "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": "/x/agent-pretool-guard"}]}], "Stop": [{"hooks": [{"type": "command", "command": "s"}]}]}}
        settings.write_text(json.dumps(existing))
        self.run_as(self.holder(), "install-hook", "--settings", settings)
        doc = json.loads(settings.read_text())
        self.assertEqual(doc["model"], "opus")
        self.assertEqual(doc["hooks"]["Stop"], existing["hooks"]["Stop"])
        self.assertEqual(doc["hooks"]["PreToolUse"][0], existing["hooks"]["PreToolUse"][0])
        self.assertEqual(len(doc["hooks"]["PreToolUse"]), 2)
        self.assertEqual(json.loads((self.root / "settings.json.bak-adobe-scheduler").read_text()), existing)

    def test_codex_hooks_file_gets_precompact_only(self):
        hooks = self.root / "hooks.json"
        hooks.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "s"}]}]}}))
        self.run_as(self.holder(), "install-hook", "--settings", hooks, "--codex")
        doc = json.loads(hooks.read_text())
        self.assertIn("PreCompact", doc["hooks"])
        self.assertNotIn("PreToolUse", doc["hooks"])

    def test_hook_command_runs_from_a_shell_and_is_silent_without_the_link(self):
        cmd = self.A.hook_command("precompact")
        r = subprocess.run(["/bin/sh", "-c", cmd], input="{}", capture_output=True, text=True,
                           env={**os.environ, "HOME": str(self.root)})
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")


if __name__ == "__main__":
    unittest.main()


class WriteBoundary(Base):
    def test_a_writer_without_the_lease_is_refused(self):
        annecy, other = self.holder(thread="a"), self.holder(thread="b")
        self.hold_premiere(annecy, self.annecy)
        self.assertIn("held by", self.A.write_gate(other, "add_clip", self.ns))
        self.assertIsNone(self.A.write_gate(annecy, "add_clip", self.annecy))

    def test_no_lease_no_queue_never_refuses(self):
        self.assertIsNone(self.A.write_gate(self.holder(), "add_clip", self.annecy))

    def test_grant_holds_the_boundary_for_the_grantee(self):
        a, b = self.holder(thread="a"), self.holder(thread="b")
        self.request(b, self.ns, "urgent")
        self.assertIn("granted to NS001", self.A.write_gate(a, "add_clip", self.annecy))

    def test_preempted_holder_past_grace_may_only_save(self):
        annecy, ns = self.holder(thread="a"), self.holder(thread="b")
        self.hold_premiere(annecy, self.annecy)
        self.mutate(annecy, self.annecy, ago_s=5)
        self.request(ns, self.ns, "urgent")
        q = self.queue(); q["occupancy"]["7"]["preempt"]["at"] = "2000-01-01T00:00:00+00:00"
        self.S.save(self.A.queue_path(), q)
        self.assertIn("past the grace", self.A.write_gate(annecy, "add_clip", self.annecy))
        self.assertIsNone(self.A.write_gate(annecy, "save_project", self.annecy))

    def test_pretool_hook_denies_a_foreign_mutation_and_ignores_reads(self):
        annecy, other = self.holder(thread="a"), self.holder(thread="b")
        self.hold_premiere(annecy, self.annecy)
        for tool, denied in (("mcp__premiere-connector__add_clip", True), ("mcp__premiere-connector__get_status", False),
                             ("Bash", False)):
            with mock.patch("sys.stdin", io.StringIO(json.dumps({"tool_name": tool}))):
                rc, out = self.run_as(other, "pretool")
            self.assertEqual(rc, 0)
            self.assertEqual('"deny"' in out, denied, (tool, out))

    def test_pretool_records_the_transcript_for_measured_tokens(self):
        env = self.holder(harness="claude-code")
        tr = self.root / "t.jsonl"
        rows = [{"message": {"id": "m1", "usage": {"input_tokens": 100, "cache_creation_input_tokens": 50,
                                                    "cache_read_input_tokens": 9999, "output_tokens": 10}}},
                {"message": {"id": "m1", "usage": {"input_tokens": 100, "output_tokens": 10}}},
                {"message": {"id": "m2", "usage": {"input_tokens": 5, "output_tokens": 5}}}]
        tr.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        with mock.patch("sys.stdin", io.StringIO(json.dumps({"tool_name": "mcp__premiere-connector__add_clip",
                                                             "transcript_path": str(tr)}))):
            self.run_as(env, "pretool")
        self.assertEqual(self.A.tokens_of(env), 170)
        self.assertEqual(self.A.tokens_of(env, reported=1), 170)      # measured beats reported


class MeasuredHoldBudget(Base):
    def test_hold_token_budget_preempts_without_any_report(self):
        thread = "01a29308-a79a-70e2-930e-59a73c6ae3b7"
        annecy, ns = self.holder(thread=thread), self.holder(thread="b")
        d = Path(annecy["config_dir"]) / "sessions" / "2026" / "12" / "20"
        d.mkdir(parents=True)
        roll = d / f"rollout-x-{thread}.jsonl"
        def usage(n):
            roll.write_text(json.dumps({"type": "event_msg", "payload": {"type": "task_started"}}) + "\n" +
                            json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {
                                "total_token_usage": {"input_tokens": n, "cached_input_tokens": 0, "output_tokens": 0}}}}) + "\n")
        usage(10_000)
        self.hold_premiere(annecy, self.annecy)
        self.mutate(annecy, self.annecy, ago_s=5)
        usage(10_000 + 979_292)
        self.request(ns, self.ns)
        self.assertIn("hold budget", self.queue()["occupancy"]["7"]["preempt"]["reason"])


class SessionOwnership(Base):
    def rollout(self, env, events, age_s):
        d = Path(env["config_dir"]) / "sessions" / "2026" / "12" / "20"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"rollout-x-{env['thread_id']}.jsonl"
        p.write_text("".join(json.dumps({"type": "event_msg", "payload": {"type": e}}) + "\n" for e in events))
        t = time.time() - age_s
        os.utime(p, (t, t))

    def test_a_finished_long_silent_codex_thread_does_not_own_its_lease_although_the_pid_lives(self):
        env = self.holder(thread="01a29308-a79a-70e2-930e-59a73c6ae3b7")
        self.rollout(env, ["task_started", "task_complete"], age_s=3 * 3600)
        self.assertFalse(self.S.alive(env))
        self.assertIn("shared app-server pid", self.S.gone(env))
        self.hold_premiere(env, self.annecy)
        self.assertEqual(self.S.lease_state(self.S.PREMIERE_LEASE, self.holder(thread="01a29306-fb75-7011-a94e-55c55eebab32"))[0], "stale")

    def test_an_open_turn_owns_its_lease_however_quiet(self):
        env = self.holder(thread="01a29308-a79a-70e2-930e-59a73c6ae3b7")
        self.rollout(env, ["task_started"], age_s=5 * 3600)
        self.assertTrue(self.S.alive(env))

    def test_idle_codex_turn_with_saved_project_is_released_for_a_waiter(self):
        env, ns = self.holder(thread="01a29308-a79a-70e2-930e-59a73c6ae3b7"), self.holder(thread="b")
        self.rollout(env, ["task_started", "task_complete"], age_s=400)
        self.hold_premiere(env, self.annecy)
        self.mutate(env, self.annecy, ago_s=60)            # recent Premiere change, but the turn has ended
        self.save_project(self.annecy, ago_s=30)
        self.request(ns, self.ns)
        self.assertFalse(self.S.PREMIERE_LEASE.exists())


class OperationApps(Base):
    def op_lease(self, env, app="after-effects", state="running"):
        self.S.save(self.S.application_lease_path(app), {"holder": env, "project": str(self.ns), "generation": "g",
                                                         "claimed_at": self.S.now(), "state": state, "app": app})

    def test_no_new_operation_while_a_better_priority_production_waits(self):
        a, b = self.holder(thread="a"), self.holder(thread="b")
        self.op_lease(a)
        rc, out = self.run_as(b, "request", "--project", self.annecy, "--apps", "after-effects", "--priority", "urgent")
        self.assertIsNotNone(self.A.op_gate("after-effects", a, self.ns))   # a cannot start its next operation
        self.S.application_lease_path("after-effects").unlink()           # its running operation finishes
        self.A.run_tick()
        row = [r for r in self.queue()["requests"] if self.S.same_process(r["holder"], b)][0]
        self.assertEqual(row["state"], "granted")
        self.assertIsNone(self.A.op_gate("after-effects", b, self.annecy))
        self.assertEqual([r for r in self.queue()["requests"] if r["id"] == row["id"]][0]["state"], "claimed")

    def test_equal_priority_waiter_is_not_starved_past_the_hold_budget(self):
        a, b = self.holder(thread="a"), self.holder(thread="b")
        self.run_as(b, "request", "--project", self.annecy, "--apps", "photoshop")
        q = self.queue(); q["requests"][0]["requested_at"] = "2000-01-01T00:00:00+00:00"; q["requests"][0]["state"] = "waiting"
        self.op_lease(a, "photoshop")              # keep it from being granted for this check
        self.S.save(self.A.queue_path(), q)
        self.assertIn("has waited", self.A.op_gate("photoshop", a, self.ns))

    def test_empty_queue_never_refuses_an_operation(self):
        self.assertIsNone(self.A.op_gate("after-effects", self.holder(), self.ns))

    def test_application_operation_enforces_the_gate(self):
        import adobe_common
        a, b = self.holder(thread="a"), self.holder(thread="b")
        self.run_as(b, "request", "--project", self.annecy, "--apps", "after-effects", "--priority", "urgent")
        with mock.patch.object(self.S, "environment", lambda override=None: a), \
                mock.patch.object(self.S, "require_authorised", lambda env: True), \
                mock.patch.object(adobe_common, "storage_check", lambda *x, **k: None):
            with self.assertRaises(adobe_common.AdobeError) as e:
                with adobe_common.application_operation("after-effects", self.root / "out"):
                    pass
        self.assertIn("Adobe scheduler", str(e.exception))


class SaveCheckpoint(Base):
    def test_premiere_client_checkpoints_after_a_save_without_the_agent(self):
        import premiere_client as client
        env = self.holder(thread="a")
        self.hold_premiere(env, self.annecy)
        conn = client.Client("node", "server", [], project=self.annecy)
        with mock.patch.object(client, "session_environment", lambda: env), \
                mock.patch.object(conn, "_request", lambda *a, **k: (time.sleep(0.05), self.save_project(self.annecy), "ok")[2]):
            self.assertEqual(conn.request("tools/call", {"name": "save_project"}), "ok")
        ck = json.loads((self.annecy / ".film-editor/scheduler/checkpoint.json").read_text())
        self.assertEqual(ck["kind"], "save")
        self.assertTrue(ck["safe"], ck)                      # the save came after the recorded mutation
