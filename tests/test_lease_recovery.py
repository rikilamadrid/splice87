#!/usr/bin/env python3
"""Zombie-aware lease ownership and safe stale-lease recovery: process state, identity, start time, heartbeat and
unconfirmed native operations, never a pid's existence alone. Real processes (a real zombie), no Adobe application.

    python3 tests/test_lease_recovery.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import session as S  # noqa: E402

PARENT = ("import os, sys, time\n"
          "pid = os.fork()\n"
          "if pid == 0:\n    os._exit(0)\n"
          "print(pid, flush=True)\n"
          "time.sleep(900)\n")


class Zombie:
    """A child that has exited and whose parent (a long-lived unrelated process) never reaps it."""

    def __enter__(self):
        self.parent = subprocess.Popen([sys.executable, "-c", PARENT], stdout=subprocess.PIPE, text=True)
        self.pid = int(self.parent.stdout.readline())
        for _ in range(100):
            if (S.sh("ps", "-o", "stat=", "-p", str(self.pid)) or "").strip().startswith("Z"):
                break
            time.sleep(0.05)
        else:
            self.parent.kill()
            raise unittest.SkipTest("could not create a zombie process here")
        return self

    def __exit__(self, *a):
        self.parent.kill()
        self.parent.wait()


def started(pid):
    return " ".join((S.sh("ps", "-o", "lstart=", "-p", str(pid)) or "").split())


class ProcessState(unittest.TestCase):
    def test_a_zombie_is_gone_though_its_pid_exists(self):
        with Zombie() as z:
            self.assertTrue(S.exists(z.pid), "kill(pid, 0) alone says it is there")
            st = S.proc_status(z.pid)
            self.assertEqual(st["state"], "zombie")
            self.assertEqual(st["ppid"], z.parent.pid)
            holder = {"pid": z.pid, "pid_started": started(z.pid)}
            self.assertFalse(S.alive(holder))
            self.assertIn("zombie", S.gone(holder))
            self.assertIn("parent", S.gone(holder))

    def test_a_zombie_is_gone_even_without_a_recorded_start_time(self):
        with Zombie() as z:
            self.assertFalse(S.alive({"pid": z.pid}))
            self.assertIn("zombie", S.gone({"pid": z.pid}))

    def test_a_running_process_is_alive_a_reused_pid_is_not_and_the_recorded_start_decides(self):
        p = subprocess.Popen(["sleep", "60"])
        try:
            time.sleep(0.2)
            real = started(p.pid)
            self.assertTrue(S.alive({"pid": p.pid, "pid_started": real}))
            self.assertIsNone(S.gone({"pid": p.pid, "pid_started": real}))
            other = {"pid": p.pid, "pid_started": "Mon Jan  1 00:00:00 2001"}
            self.assertFalse(S.alive(other))
            self.assertEqual(S.proc_status(p.pid, other["pid_started"])["state"], "reused")
            self.assertIsNone(S.gone({"pid": p.pid}), "no recorded start time and not a zombie: cannot tell, fail closed")
        finally:
            p.kill()
            p.wait()

    def test_an_absent_pid_is_gone_and_unreadable_means_alive(self):
        pid = 99990
        while S.exists(pid):
            pid -= 1
        self.assertEqual(S.proc_status(pid)["state"], "absent")
        self.assertIn("no longer exists", S.gone({"pid": pid, "pid_started": "x"}))

    def test_a_zombie_session_is_not_another_open_session(self):
        with Zombie() as z:
            listing = (S.sh("ps", "-axo", "pid=,stat=,command=") or "")
            self.assertIn(str(z.pid), listing)
            # the listing parser skips Z states: nothing reports this pid as a session
            env = {"pid": os.getpid(), "server_pid": None}
            self.assertNotIn(z.pid, [o["pid"] for o in (S.other_sessions(tempfile.gettempdir(), env) or [])])


class Recovery(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-rec-"))
        self.proj = self.tmp / "proj"
        (self.proj / ".film-editor" / "builds").mkdir(parents=True)
        (self.proj / "CLAUDE.md").write_text("x")
        self.lease = self.proj / ".film-editor" / "lease.json"
        self.me = {"pid": 1, "pid_started": "x", "harness": "claude-code", "config_dir": "c", "account": "a"}

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, holder, **extra):
        self.lease.write_text(json.dumps(dict(holder=holder, project=str(self.proj), claimed_at="2026-12-01T10:00:00+01:00",
                                              generation=3, **extra)))

    def test_a_zombie_holder_is_recoverable_and_nothing_is_signalled(self):
        with Zombie() as z:
            self.write({"pid": z.pid, "pid_started": started(z.pid), "harness": "codex", "config_dir": "~/.codex"})
            row = S.diagnose("project lease", self.lease, self.me, self.proj)
            self.assertEqual((row["verdict"], row["process"]), ("recoverable", "zombie"))
            self.assertIn("without stopping anything", row["detail"])
            self.assertTrue(S.sh("ps", "-o", "pid=", "-p", str(z.parent.pid)), "the zombie's parent was left running")

    def test_a_live_holder_is_blocked_and_never_overridden_for_a_stale_heartbeat(self):
        p = subprocess.Popen(["sleep", "60"])
        try:
            time.sleep(0.2)
            self.write({"pid": p.pid, "pid_started": started(p.pid)}, heartbeat_at="2020-01-01T00:00:00+00:00")
            row = S.diagnose("project lease", self.lease, self.me, self.proj)
            self.assertEqual(row["verdict"], "blocked")
            self.assertGreater(row["heartbeat_age_s"], 3600)
        finally:
            p.kill()
            p.wait()

    def test_unconfirmed_native_operations_are_listed_for_a_gone_holder_only(self):
        (self.proj / ".film-editor" / "builds" / "Film v01.jsonl").write_text(
            json.dumps({"ev": "intent", "key": "p:a", "t": "2026-12-01T10:01:00"}) + "\n"
            + json.dumps({"ev": "done", "key": "p:a"}) + "\n"
            + json.dumps({"ev": "intent", "key": "p:b", "t": "2026-12-01T10:02:00"}) + "\n")
        self.assertEqual([o["key"] for o in S.inflight_operations(self.proj)], ["p:b"])
        pid = 99990
        while S.exists(pid):
            pid -= 1
        self.write({"pid": pid, "pid_started": "x"})
        row = S.diagnose("project lease", self.lease, self.me, self.proj)
        self.assertEqual((row["verdict"], [o["key"] for o in row["inflight"]]), ("recoverable", ["p:b"]))

    def test_a_free_lease_and_my_own_lease(self):
        self.assertEqual(S.diagnose("project lease", self.lease, self.me, self.proj)["verdict"], "free")
        p = subprocess.Popen(["sleep", "60"])
        try:
            time.sleep(0.2)
            me = dict(self.me, pid=p.pid, pid_started=started(p.pid), thread_id=None)
            self.write(me)
            self.assertEqual(S.diagnose("project lease", self.lease, me, self.proj)["verdict"], "mine")
            S.beat(self.lease, me)
            self.assertIn("heartbeat_at", json.loads(self.lease.read_text()))
        finally:
            p.kill()
            p.wait()

    def test_the_heartbeat_is_only_ever_written_by_the_holder(self):
        p = subprocess.Popen(["sleep", "60"])
        try:
            time.sleep(0.2)
            self.write({"pid": p.pid, "pid_started": started(p.pid)})
            S.beat(self.lease, self.me)
            self.assertNotIn("heartbeat_at", json.loads(self.lease.read_text()))
        finally:
            p.kill()
            p.wait()


def gone_pid():
    pid = 99990
    while S.exists(pid):
        pid -= 1
    return pid


class GateFixture(unittest.TestCase):
    """The in-flight gate in claim_one, recover --claim, the logged records and the Premiere journal source.
    Identity is a real `sleep` process (never pid 1); the holder that vanished is a pid that does not exist."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-gate-"))
        self.proj = self.tmp / "A"
        self.other = self.tmp / "B"
        for d in (self.proj, self.other):
            (d / ".film-editor" / "builds").mkdir(parents=True)
            (d / "CLAUDE.md").write_text("x")
        self.lease = self.proj / ".film-editor" / "lease.json"
        self.me_proc = subprocess.Popen(["sleep", "120"])
        time.sleep(0.2)
        self.me = {"pid": self.me_proc.pid, "pid_started": started(self.me_proc.pid), "harness": "claude-code",
                   "config_dir": "c", "account": "a", "thread_id": None, "server_pid": None}
        self.premiere = self.tmp / "premiere-lease.json"
        # Every machine-wide file session.py writes (register, index, Premiere lease) is pointed into this temp dir,
        # whatever data home the process was started with; restored in tearDown.
        self._saved = (S.PREMIERE_LEASE, S.environment, S.require_authorised, S.other_sessions,
                       S.DATA, S.REGISTER, S.OUTSTANDING)
        S.DATA, S.REGISTER, S.OUTSTANDING = self.tmp, self.tmp / "environments.json", self.tmp / "outstanding.json"
        S.PREMIERE_LEASE = self.premiere
        S.environment = lambda override=None: self.me
        S.require_authorised = lambda env: True
        S.other_sessions = lambda project, env: []

    def tearDown(self):
        (S.PREMIERE_LEASE, S.environment, S.require_authorised, S.other_sessions,
         S.DATA, S.REGISTER, S.OUTSTANDING) = self._saved
        self.me_proc.kill()
        self.me_proc.wait()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def stale(self, path, project, gen=3):
        path.write_text(json.dumps(dict(holder={"pid": gone_pid(), "pid_started": "x", "harness": "codex"},
                                        project=str(project), claimed_at="2026-12-01T10:00:00+01:00", generation=gen)))

    def journal(self, project, key="p:b"):
        (Path(project) / ".film-editor" / "builds" / "Film v01.jsonl").write_text(
            json.dumps({"ev": "intent", "key": key, "t": "2026-12-01T10:02:00"}) + "\n")

    def log(self, project):
        f = Path(project) / ".film-editor" / "handoffs.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def run_recover(self, project, **kw):
        import argparse, contextlib, io
        ns = argparse.Namespace(harness=None, project=str(project), premiere=False, claim=True, acknowledge_inflight=False,
                                note="", json=False, **kw)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = S.cmd_recover(ns)
        return rc, buf.getvalue()

    def premiere_ready(self):
        """Only the environment probes before the gate are stubbed (connector deny rules, port 8095, other projects'
        continuations), so a refusal can only come from the in-flight gate."""
        saved = (S.deny_rules, S.port_owner, S.outstanding_elsewhere)
        S.deny_rules = lambda env, project: True
        S.port_owner = lambda env: {"state": "free"}
        S.outstanding_elsewhere = lambda project, prune=True: []
        self.addCleanup(lambda: setattr(S, "deny_rules", saved[0]) or setattr(S, "port_owner", saved[1])
                        or setattr(S, "outstanding_elsewhere", saved[2]))

    def premiere_claim(self, ack):
        import argparse, contextlib, io
        ns = argparse.Namespace(harness=None, project=str(self.proj), premiere=True, note="", outstanding_cleared=False,
                                acknowledge_inflight=ack)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = S.cmd_claim(ns)
        return rc, buf.getvalue()

class Gate(GateFixture):
    def test_cmd_claim_premiere_precheck_refuses_before_writing_anything(self):
        self.premiere_ready()
        self.stale(self.premiere, self.other)          # Premiere was held for project B, which has an unconfirmed op
        self.journal(self.other)
        rc, out = self.premiere_claim(False)
        self.assertEqual(rc, 2)
        self.assertIn("HELD BACK", out)
        self.assertFalse(self.lease.exists(), "no half claim: the project lease must not be taken")
        self.assertEqual(self.log(self.proj), [])
        rc, out = self.premiere_claim(True)
        self.assertEqual(rc, 0, out)
        self.assertTrue(self.lease.exists())

    def test_startup_lifecycle_path_passes_the_acknowledgement(self):
        """startup --expect-project takes Premiere through app_lifecycle.claim_premiere: the flag must reach it."""
        import app_lifecycle as al
        self.premiere_ready()
        self.stale(self.premiere, self.other)
        self.journal(self.other)
        with self.assertRaisesRegex(al.Refused, "acknowledge-inflight"):
            al.claim_premiere(self.proj)
        al.claim_premiere(self.proj, acknowledge_inflight=True)
        self.assertEqual(json.loads(self.premiere.read_text())["holder"]["pid"], self.me["pid"])

    def test_recover_logs_recovery_only_when_the_claim_happened(self):
        import argparse, contextlib, io
        self.stale(self.lease, self.proj)
        self.journal(self.proj)
        saved = S.cmd_claim
        S.cmd_claim = lambda ns: 1                     # the claim is refused for another reason (e.g. a live session)
        try:
            ns = argparse.Namespace(harness=None, project=str(self.proj), premiere=False, claim=True,
                                    acknowledge_inflight=True, note="", json=False)
            with contextlib.redirect_stdout(io.StringIO()):
                rc = S.cmd_recover(ns)
        finally:
            S.cmd_claim = saved
        self.assertEqual(rc, 1)
        self.assertNotIn("recovery", [e.get("event") for e in self.log(self.proj)])

    def test_plain_claim_one_over_a_stale_lease_with_inflight_is_refused(self):
        self.stale(self.lease, self.proj)
        self.journal(self.proj)
        import contextlib, io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertIsNone(S.claim_one(self.lease, self.me, self.proj, "t"))
        self.assertIn("HELD BACK", buf.getvalue())
        self.assertEqual(json.loads(self.lease.read_text())["generation"], 3, "the lease was not touched")
        self.assertFalse([e for e in self.log(self.proj) if e["event"] == "takeover-stale"])

    def test_claim_one_with_acknowledgement_takes_over_and_logs_takeover_stale(self):
        self.stale(self.lease, self.proj)
        self.journal(self.proj)
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):
            gen = S.claim_one(self.lease, self.me, self.proj, "t", acknowledge_inflight=True)
        self.assertEqual(gen, 4)
        ev = [e for e in self.log(self.proj) if e["event"] == "takeover-stale"]
        self.assertEqual(len(ev), 1)
        self.assertEqual([o["key"] for o in ev[0]["inflight"]], ["p:b"])
        self.assertEqual(ev[0]["from_generation"], 3)

    def test_a_stale_lease_without_inflight_is_taken_over_directly(self):
        self.stale(self.lease, self.proj)
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(S.claim_one(self.lease, self.me, self.proj, "t"), 4)

    def test_cmd_claim_is_gated_and_the_flag_lifts_it(self):
        import argparse, contextlib, io
        self.stale(self.lease, self.proj)
        self.journal(self.proj)
        ns = lambda **k: argparse.Namespace(harness=None, project=str(self.proj), premiere=False, note="", outstanding_cleared=False, **k)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(S.cmd_claim(ns()), 2)
            self.assertEqual(S.cmd_claim(ns(acknowledge_inflight=True)), 0)

    def test_recover_claim_is_held_back_then_proceeds_with_acknowledgement_and_logs_recovery(self):
        self.stale(self.lease, self.proj)
        self.journal(self.proj)
        rc, out = self.run_recover(self.proj)
        self.assertEqual(rc, 2)
        self.assertIn("HELD BACK", out)
        self.assertFalse(S.same_process(json.loads(self.lease.read_text())["holder"], self.me))
        import argparse, contextlib, io
        ns = argparse.Namespace(harness=None, project=str(self.proj), premiere=False, claim=True, acknowledge_inflight=True,
                                note="", json=False)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(S.cmd_recover(ns), 0)
        kinds = [e["event"] for e in self.log(self.proj)]
        self.assertIn("recovery", kinds)
        self.assertIn("takeover-stale", kinds)
        self.assertIn("claim", kinds)
        self.assertTrue(S.same_process(json.loads(self.lease.read_text())["holder"], self.me))

    def test_recover_claim_without_inflight_needs_no_acknowledgement(self):
        self.stale(self.lease, self.proj)
        rc, out = self.run_recover(self.proj)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("recovery", [e["event"] for e in self.log(self.proj)])

    def test_premiere_lease_reads_the_journals_of_the_project_recorded_in_it(self):
        self.stale(self.premiere, self.other)              # Codex died mid-build in project B
        self.journal(self.other)                           # nothing in flight in A, the cwd project
        row = S.diagnose("premiere lease", self.premiere, self.me, self.proj)
        self.assertEqual([o["key"] for o in row["inflight"]], ["p:b"])
        self.assertEqual(row["inflight"][0]["project"], str(self.other.resolve()))
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            self.assertIsNone(S.claim_one(self.premiere, self.me, self.proj, "t"))
        import argparse
        ns = argparse.Namespace(harness=None, project=str(self.proj), premiere=True, claim=True, acknowledge_inflight=False,
                                note="", json=False)
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(S.cmd_recover(ns), 2)
        self.assertIn("HELD BACK", buf.getvalue())
        self.assertFalse(self.lease.exists(), "nothing was half-claimed")

    def test_with_premiere_the_same_project_is_not_counted_twice(self):
        self.stale(self.lease, self.proj)
        self.stale(self.premiere, self.proj)
        self.journal(self.proj)
        import argparse, contextlib, io
        ns = argparse.Namespace(harness=None, project=str(self.proj), premiere=True, claim=True, acknowledge_inflight=False,
                                note="", json=False)
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            S.cmd_recover(ns)
        self.assertIn("HELD BACK: 1 native", buf.getvalue())

    def test_mine_is_a_real_process_identity_not_pid_1(self):
        self.lease.write_text(json.dumps(dict(holder=self.me, project=str(self.proj), claimed_at="2026-12-01T10:00:00+01:00",
                                              generation=5)))
        self.assertNotEqual(self.me["pid"], 1)
        self.assertEqual(S.lease_state(self.lease, self.me)[0], "mine")
        self.assertEqual(S.diagnose("project lease", self.lease, self.me, self.proj)["verdict"], "mine")
        other = dict(self.me, pid=os.getpid(), pid_started=started(os.getpid()))
        self.assertEqual(S.lease_state(self.lease, other)[0], "held", "another live process is never mine")
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(S.claim_one(self.lease, self.me, self.proj, "t"), 5, "renewal keeps the generation")

    def test_a_beat_skips_when_the_lock_is_busy_and_never_raises(self):
        self.lease.write_text(json.dumps(dict(holder=self.me, project=str(self.proj), claimed_at="x", generation=5)))
        with S.locked(self.lease):
            t = time.monotonic()
            S.beat(self.lease, self.me)                    # would sit 10 s then SystemExit before
            self.assertLess(time.monotonic() - t, 2)
        self.assertNotIn("heartbeat_at", json.loads(self.lease.read_text()))
        S.beat(self.lease, self.me)
        self.assertIn("heartbeat_at", json.loads(self.lease.read_text()))

    def test_zl_is_alive_and_plain_z_is_gone(self):
        self.assertTrue(S.is_zombie("Z"))
        self.assertTrue(S.is_zombie("Z+"))
        self.assertFalse(S.is_zombie("Zl"))
        self.assertFalse(S.is_zombie("S"))


class ApplicationLeases(GateFixture):
    """After Effects, Photoshop and Blender leases: pid and start-time identity, recovered through `recover --app`
    by the same rules as the Premiere lease. Nothing is signalled; a live owner's lease is never cleared."""

    def setUp(self):
        super().setUp()
        self.other_proc = subprocess.Popen(["sleep", "120"])
        time.sleep(0.2)
        self.other_holder = {"pid": self.other_proc.pid, "pid_started": started(self.other_proc.pid),
                             "harness": "codex", "config_dir": "~/.codex", "account": "b", "thread_id": None}

    def tearDown(self):
        self.other_proc.kill()
        self.other_proc.wait()
        super().tearDown()

    def app_lease(self, app, holder, state="running", **extra):
        path = S.application_lease_path(app)
        path.parent.mkdir(parents=True, exist_ok=True)
        body = dict(holder=holder, project=str(self.proj), claimed_at="2026-12-01T10:00:00+01:00", **extra)
        if app in S.OPERATION_APPS:
            body.update(generation="token", state=state, app=app)
        else:
            body.setdefault("generation", 3)
        path.write_text(json.dumps(body))
        return path

    def recover_app(self, app, claim=True, ack=False, project=None):
        import argparse, contextlib, io
        ns = argparse.Namespace(harness=None, project=project, premiere=False, claim=claim, acknowledge_inflight=ack,
                                note="", json=False, app=app)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = S.cmd_recover(ns)
        return rc, buf.getvalue()

    def test_blender_has_a_lease_key_beside_the_adobe_apps(self):
        self.assertEqual(S.application_lease_path("blender"), self.tmp / "leases" / "blender.json")
        import backends
        self.assertIn("blender", backends.APPLICATION_LEASES)

    def test_a_stale_after_effects_operation_is_held_back_then_cleared_with_acknowledgement(self):
        path = self.app_lease("after-effects", {"pid": gone_pid(), "pid_started": "x", "harness": "codex"})
        row = S.diagnose_app("after-effects", self.me)
        self.assertEqual((row["verdict"], row["process"]), ("recoverable", "absent"))
        self.assertEqual([o["key"] for o in row["inflight"]], ["after-effects operation running"])
        rc, out = self.recover_app("after-effects")
        self.assertEqual(rc, 2)
        self.assertIn("HELD BACK", out)
        self.assertTrue(path.exists(), "nothing was cleared without acknowledgement")
        rc, out = self.recover_app("after-effects", ack=True, project=str(self.proj))
        self.assertEqual(rc, 0, out)
        self.assertFalse(path.exists())
        ev = [json.loads(l) for l in (self.tmp / "leases" / "recoveries.jsonl").read_text().splitlines()]
        self.assertEqual((ev[0]["event"], ev[0]["state"]), ("recover-app-lease", "running"))
        self.assertIn("recover-app-lease", [e["event"] for e in self.log(self.proj)])

    def test_an_uncertain_photoshop_lease_whose_pid_was_reused_is_recoverable(self):
        # The recorded pid is alive but belongs to another process (other start time): the holder is gone.
        holder = dict(self.other_holder, pid_started="Mon Jan  1 00:00:00 2001")
        path = self.app_lease("photoshop", holder, state="uncertain")
        row = S.diagnose_app("photoshop", self.me)
        self.assertEqual((row["verdict"], row["process"]), ("recoverable", "reused"))
        rc, _ = self.recover_app("photoshop", ack=True)
        self.assertEqual(rc, 0)
        self.assertFalse(path.exists())
        self.assertIsNone(self.other_proc.poll(), "the process now using that pid was not touched")

    def test_a_live_owners_application_lease_is_never_cleared(self):
        for app in ("after-effects", "photoshop", "blender"):
            path = self.app_lease(app, self.other_holder)
            before = path.read_text()
            self.assertEqual(S.diagnose_app(app, self.me)["verdict"], "blocked")
            rc, _ = self.recover_app(app, ack=True)
            self.assertEqual(rc, 2, app)
            self.assertEqual(path.read_text(), before, app)
        self.assertIsNone(self.other_proc.poll(), "the live owner was not signalled")

    def test_a_legacy_lease_without_start_time_fails_closed_while_its_pid_lives(self):
        path = self.app_lease("after-effects", {"pid": self.other_proc.pid, "harness": "codex"})
        self.assertEqual(S.diagnose_app("after-effects", self.me)["verdict"], "blocked")
        self.assertEqual(self.recover_app("after-effects", ack=True)[0], 2)
        self.assertTrue(path.exists())

    def test_a_running_operation_lock_refuses_recovery(self):
        import fcntl
        path = self.app_lease("after-effects", {"pid": gone_pid(), "pid_started": "x", "harness": "codex"})
        with (self.tmp / "leases" / "after-effects.operation.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            rc, out = self.recover_app("after-effects", ack=True)
        self.assertEqual(rc, 2)
        self.assertIn("operation is running", out)
        self.assertTrue(path.exists())

    def test_a_stale_blender_lease_is_recovered_without_acknowledgement_and_never_reads_premiere_journals(self):
        self.journal(self.proj)                       # a Premiere build journal is not Blender's in-flight work
        path = self.app_lease("blender", {"pid": gone_pid(), "pid_started": "x", "harness": "codex"})
        row = S.diagnose_app("blender", self.me, self.proj)
        self.assertEqual((row["verdict"], row["inflight"]), ("recoverable", []))
        rc, out = self.recover_app("blender", project=str(self.proj))
        self.assertEqual(rc, 0, out)
        self.assertFalse(path.exists())

    def test_the_blender_lease_is_held_for_a_run_and_a_stale_one_is_taken_over(self):
        path = self.app_lease("blender", {"pid": gone_pid(), "pid_started": "x", "harness": "codex"})
        with S.application_lease("blender", self.me, self.proj, "pilot") as gen:
            self.assertEqual(gen, 4)
            holder = json.loads(path.read_text())["holder"]
            self.assertEqual((holder["pid"], holder["pid_started"]), (os.getpid(), started(os.getpid())),
                             "the lease identifies the running pilot process")
            self.assertEqual(holder["harness_pid"], self.me["pid"], "its harness is recorded beside it")
            S.release_one(path, self.me, self.proj)      # the harness alone is not the holder: nothing is released
            self.assertTrue(path.exists())
        self.assertFalse(path.exists(), "released after the run, by the process that took it")
        self.assertIn("takeover-stale", [e["event"] for e in self.log(self.proj)])

    def test_a_second_blender_run_from_the_same_harness_is_refused_while_the_first_lives(self):
        """Two real pilot processes of one harness (the same session identity): the second is refused while the first
        holds the lease, cannot release it, and may take it over only once the first is gone."""
        path = S.application_lease_path("blender")
        first = subprocess.Popen(
            [sys.executable, "-c",
             "import json, sys, time; sys.path.insert(0, sys.argv[1]); import session as S\n"
             "with S.application_lease('blender', json.loads(sys.argv[2]), sys.argv[3], 'first run'):\n"
             "    print('holding', flush=True); time.sleep(60)\n",
             str(HERE.parent / "scripts"), json.dumps(self.me), str(self.proj)],
            stdout=subprocess.PIPE, text=True, env=dict(os.environ, FILM_EDITOR_HOME=str(self.tmp)))
        try:
            self.assertEqual(first.stdout.readline().strip(), "holding")
            before = path.read_text()
            self.assertEqual(json.loads(before)["holder"]["pid"], first.pid)
            with self.assertRaises(S.LockBusy):
                with S.application_lease("blender", self.me, self.proj, "second run"):
                    self.fail("two Blender runs held the machine lease at once")
            self.assertEqual(path.read_text(), before, "the first run's lease was neither taken nor released")
        finally:
            first.kill()                                  # our own child, ended like a crash
            first.wait()
            first.stdout.close()
        with S.application_lease("blender", self.me, self.proj, "after the first run died"):
            self.assertEqual(json.loads(path.read_text())["holder"]["pid"], os.getpid())

    def test_a_live_blender_holder_refuses_a_run(self):
        path = self.app_lease("blender", self.other_holder)
        with self.assertRaises(S.LockBusy):
            with S.application_lease("blender", self.me, self.proj, "pilot"):
                self.fail("ran under another session's Blender lease")
        self.assertEqual(json.loads(path.read_text())["holder"]["pid"], self.other_proc.pid)


class IdleHolder(GateFixture):
    """A live holder that has not beaten for hours is reported idle with the recovery command; never taken over."""

    def setUp(self):
        super().setUp()
        self.other_proc = subprocess.Popen(["sleep", "120"])
        time.sleep(0.2)
        self.holder = {"pid": self.other_proc.pid, "pid_started": started(self.other_proc.pid), "harness": "claude-code",
                       "config_dir": "~/.claude", "account": "b", "thread_id": None}
        nine_hours_ago = (S.dt.datetime.now().astimezone() - S.dt.timedelta(hours=9)).isoformat(timespec="seconds")
        for path, project in ((self.lease, self.proj), (self.premiere, self.other)):
            path.write_text(json.dumps(dict(holder=self.holder, project=str(project), claimed_at=nine_hours_ago,
                                            heartbeat_at=nine_hours_ago, generation=95)))

    def tearDown(self):
        self.other_proc.kill()
        self.other_proc.wait()
        super().tearDown()

    def test_a_nine_hour_silent_live_holder_is_reported_idle_and_still_blocks(self):
        row = S.diagnose("project lease", self.lease, self.me, self.proj)
        self.assertEqual(row["verdict"], "blocked")
        idle = row["idle"]
        self.assertTrue(idle["alive"])
        self.assertEqual((idle["pid"], idle["pid_started"]), (self.holder["pid"], self.holder["pid_started"]))
        self.assertGreaterEqual(idle["heartbeat_age_s"], 9 * 3600 - 5)
        self.assertIn(f"recover --project {self.proj} --claim", idle["command"])
        rc, out = self.run_recover(self.proj)
        self.assertEqual(rc, 2)
        self.assertIn("IDLE HOLDER", out)
        self.assertEqual(json.loads(self.lease.read_text())["holder"]["pid"], self.holder["pid"], "never taken over")
        self.assertIsNone(self.other_proc.poll(), "the idle holder was not signalled")

    def test_the_premiere_command_names_the_project_recorded_in_its_lease(self):
        idle = S.diagnose("premiere lease", self.premiere, self.me, self.proj)["idle"]
        self.assertIn(f"--project {self.other} --premiere --claim", idle["command"])

    def test_the_threshold_is_configurable(self):
        self.assertNotIn("idle", S.diagnose("project lease", self.lease, self.me, self.proj, S.idle_after(10)))
        from unittest import mock
        with mock.patch.dict(os.environ, {"SPLICE87_IDLE_LEASE_HOURS": "12"}):
            self.assertEqual(S.idle_after(), 12 * 3600)
            self.assertNotIn("idle", S.diagnose("project lease", self.lease, self.me, self.proj))
        with mock.patch.dict(os.environ, {"SPLICE87_IDLE_LEASE_HOURS": "nonsense"}):
            self.assertEqual(S.idle_after(), int(S.IDLE_LEASE_HOURS * 3600))

    def test_a_gone_holder_is_recoverable_not_idle(self):
        body = json.loads(self.lease.read_text())
        body["holder"] = dict(self.holder, pid=gone_pid())
        self.lease.write_text(json.dumps(body))
        row = S.diagnose("project lease", self.lease, self.me, self.proj)
        self.assertEqual(row["verdict"], "recoverable")
        self.assertNotIn("idle", row)

    def test_status_advice_carries_the_idle_holder_and_its_command(self):
        import splice
        row = S.diagnose("project lease", self.lease, self.me, self.proj)
        blockers, notes, _ = splice.lease_advice([row], self.proj)
        self.assertEqual(len(blockers), 1)
        self.assertTrue(any("idle holder" in n and "--claim" in n for n in notes), notes)


class OwnRelease(GateFixture):
    """`recover --app APP --release-own`: this session gives up its own uncertain Adobe operation lease only on an
    exact holder and generation match, a free operation lock, a recorded cause showing osascript returned and an
    application that is not running or idle by an injected read-only probe. No Adobe application is touched."""

    IDLE = {"running": True, "idle": True, "detail": "fake: answered at once"}

    def setUp(self):
        super().setUp()
        self.me["workstation"] = "ws-1"
        self.out = self.tmp / "out"
        self.out.mkdir()
        (self.out / "layout-error.txt").write_text("stage=place smart object 1")
        self.probes = []

    def own(self, app="photoshop", state="uncertain", osascript="returned", holder=None, cause=True, generation="tok"):
        path = S.application_lease_path(app)
        path.parent.mkdir(parents=True, exist_ok=True)
        body = dict(holder=dict(holder or self.me), project=str(self.out), generation=generation,
                    claimed_at="2026-12-11T10:00:00+01:00", state=state, app=app)
        if cause:
            body["cause"] = {"error": "AdobeError: Adobe refused/failed", "osascript": osascript,
                             "calls": [{"stage": "script", "state": osascript, "returncode": 1}]}
        path.write_text(json.dumps(body))
        return path

    def probe(self, result=None):
        def fake(app):
            self.probes.append(app)
            return dict(result or self.IDLE)
        return fake

    def release(self, app="photoshop", generation="tok", probe=None):
        import contextlib, io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = S.release_own_app_lease(app, self.me, generation, probe=probe or self.probe(), note="test")
        return rc, buf.getvalue()

    def receipts(self):
        f = self.tmp / "leases" / "recoveries.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def assert_refused(self, path, before, rc, out, words):
        self.assertEqual(rc, 2, out)
        self.assertIn("REFUSED", out)
        self.assertIn(words, out)
        self.assertEqual(path.read_text(), before, "a refusal changes nothing")
        self.assertEqual(self.receipts(), [], "a refusal writes no receipt")

    def test_success_releases_under_the_lock_and_appends_a_receipt(self):
        path = self.own()
        rc, out = self.release()
        self.assertEqual(rc, 0, out)
        self.assertFalse(path.exists())
        self.assertEqual(self.probes, ["photoshop"])
        [r] = self.receipts()
        self.assertEqual((r["event"], r["generation"], r["cause"]["osascript"]), ("release-own-app-lease", "tok", "returned"))
        self.assertEqual(r["probe"]["idle"], True)
        self.assertEqual(r["outputs"]["files"], [{"name": "layout-error.txt", "bytes": 26}])
        self.assertEqual(r["holder"]["pid"], self.me["pid"])
        # the ledger is append-only: a second release adds a line and keeps the first
        self.own(generation="tok2")
        self.assertEqual(self.release(generation="tok2")[0], 0)
        self.assertEqual([x["generation"] for x in self.receipts()], ["tok", "tok2"])

    def test_a_stopped_application_needs_no_idle_answer(self):
        path = self.own(app="after-effects")
        rc, out = self.release("after-effects", probe=self.probe({"running": False, "idle": True, "detail": "not running"}))
        self.assertEqual(rc, 0, out)
        self.assertFalse(path.exists())

    def test_condition_1_each_holder_field_must_match_exactly(self):
        for key, value in (("pid", self.me["pid"] + 1), ("pid_started", "Mon Jan  1 00:00:00 2001"), ("account", "z"),
                           ("config_dir", "~/.other"), ("workstation", "ws-2")):
            with self.subTest(key=key):
                path = self.own(holder=dict(self.me, **{key: value}))
                before = path.read_text()
                rc, out = self.release()
                self.assert_refused(path, before, rc, out, key)
                self.assertEqual(self.probes, [], "the application is not probed for a mismatched holder")

    def test_condition_1_a_missing_holder_field_is_refused(self):
        holder = dict(self.me)
        del holder["workstation"]
        path = self.own(holder=holder)
        rc, out = self.release()
        self.assert_refused(path, path.read_text(), rc, out, "workstation")

    def test_condition_1_the_generation_token_must_match(self):
        path = self.own()
        before = path.read_text()
        for token in ("other", None, ""):
            rc, out = self.release(generation=token)
            self.assert_refused(path, before, rc, out, "generation")

    def test_a_foreign_live_holder_is_never_released(self):
        other = subprocess.Popen(["sleep", "60"])
        try:
            time.sleep(0.2)
            foreign = {"pid": other.pid, "pid_started": started(other.pid), "harness": "codex", "config_dir": "~/.codex",
                       "account": "b", "thread_id": None, "workstation": "ws-1"}
            path = self.own(holder=foreign)
            rc, out = self.release()
            self.assert_refused(path, path.read_text(), rc, out, "never released")
            self.assertIsNone(other.poll(), "the foreign holder was not signalled")
        finally:
            other.kill()
            other.wait()

    def test_condition_2_a_held_operation_lock_refuses(self):
        import fcntl
        path = self.own()
        before = path.read_text()
        with (self.tmp / "leases" / "photoshop.operation.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            rc, out = self.release()
        self.assert_refused(path, before, rc, out, "operation is running")
        self.assertEqual(self.probes, [])

    def test_condition_3_a_timeout_cause_is_refused(self):
        path = self.own(osascript="timeout")
        rc, out = self.release()
        self.assert_refused(path, path.read_text(), rc, out, "timed out")
        self.assertEqual(self.probes, [])

    def test_condition_3_an_unknown_return_is_refused(self):
        path = self.own(osascript="unknown")
        rc, out = self.release()
        self.assert_refused(path, path.read_text(), rc, out, "does not show osascript returned")

    def test_condition_3_a_lease_without_a_recorded_cause_is_refused(self):
        path = self.own(cause=False)
        rc, out = self.release()
        self.assert_refused(path, path.read_text(), rc, out, "no cause")

    def test_only_an_uncertain_lease_is_released(self):
        path = self.own(state="running")
        rc, out = self.release()
        self.assert_refused(path, path.read_text(), rc, out, "not 'uncertain'")

    def test_condition_4_a_busy_or_unreadable_application_refuses(self):
        path = self.own()
        before = path.read_text()
        for result in ({"running": True, "idle": False, "detail": "busy (-1712)"},
                       {"running": True, "idle": None, "detail": "probe failed"},
                       {"running": None, "idle": None, "detail": "running-state check timed out"}):
            with self.subTest(result=result):
                rc, out = self.release(probe=self.probe(result))
                self.assert_refused(path, before, rc, out, "did not find it idle")

        def broken(app):
            raise RuntimeError("osascript missing")
        rc, out = self.release(probe=broken)
        self.assert_refused(path, before, rc, out, "idle probe failed")

    def test_condition_5_a_lease_changed_during_the_probe_is_not_deleted(self):
        path = self.own()

        def rewrite(app):
            path.write_text(json.dumps(dict(json.loads(path.read_text()), generation="newer")))
            return dict(self.IDLE)
        rc, out = self.release(probe=rewrite)
        self.assertEqual(rc, 2, out)
        self.assertIn("changed", out)
        self.assertEqual(json.loads(path.read_text())["generation"], "newer", "the newer lease is kept")
        self.assertEqual(self.receipts(), [])

    def test_the_command_line_uses_the_probe_and_refuses_claim_together(self):
        import adobe_common, contextlib, io
        path = self.own()
        with unittest.mock.patch.object(adobe_common, "idle_probe", self.probe()), \
                contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = S.main(["recover", "--app", "photoshop", "--release-own", "--generation", "tok"])
        self.assertEqual(rc, 0, buf.getvalue())
        self.assertFalse(path.exists())
        self.assertEqual(self.probes, ["photoshop"])
        with self.assertRaises(SystemExit):
            S.main(["recover", "--app", "photoshop", "--release-own", "--claim", "--generation", "tok"])

    def test_recover_points_my_uncertain_lease_to_the_release_command(self):
        import argparse, contextlib, io
        self.own()
        ns = argparse.Namespace(harness=None, project=None, premiere=False, claim=False, acknowledge_inflight=False,
                                note="", json=False, app="photoshop", release_own=False)
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            S.cmd_recover(ns)
        self.assertIn("mine", buf.getvalue())
        self.assertIn("--release-own --generation tok", buf.getvalue())

    def test_blender_is_not_an_operation_lease(self):
        rc, out = self.release("blender")
        self.assertEqual(rc, 2)
        self.assertIn("only to Adobe operation leases", out)


if __name__ == "__main__":
    unittest.main()
