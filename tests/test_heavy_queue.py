#!/usr/bin/env python3
"""The heavy-job queue: one slot, a memory-pressure gate, measured jobs and resume after an interruption."""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
spec = importlib.util.spec_from_file_location("heavy_queue", ROOT / "scripts/heavy_queue.py")
Q = importlib.util.module_from_spec(spec)
spec.loader.exec_module(Q)


def job(n):
    return {"name": n, "cmd": ["true"]}


class HeavyQueue(unittest.TestCase):
    def test_jobs_run_one_at_a_time_and_a_resumed_queue_skips_finished_jobs(self):
        ran = []
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / "state.json"
            def runner(j):
                ran.append(j["name"])
                return {"exit": 1 if j["name"] == "b" else 0, "seconds": 0, "peak_rss_mb": 10, "tail": ""}
            q = {"jobs": [job("a"), job("b"), job("c")]}
            st = Q.run(q, state, home=d, runner=runner, gate=lambda *a: (True, ""), sleep=lambda s: None, log=lambda m: None)
            self.assertEqual(sorted(st["done"]), ["a", "c"])
            self.assertEqual(list(st["failed"]), ["b"])
            ran.clear()
            st = Q.run(q, state, home=d, runner=lambda j: (ran.append(j["name"]) or
                       {"exit": 0, "seconds": 0, "peak_rss_mb": 1, "tail": ""}),
                       gate=lambda *a: (True, ""), sleep=lambda s: None, log=lambda m: None)
            self.assertEqual(ran, ["b"])                       # only the unfinished job runs again
            self.assertEqual(st["failed"], {})
            self.assertEqual(json.loads(state.read_text())["done"]["b"]["exit"], 0)

    def test_a_job_waits_while_memory_pressure_is_high(self):
        answers = iter([(False, "memory free 12% < 35%"), (False, "x"), (True, "")])
        slept = []
        with tempfile.TemporaryDirectory() as d:
            st = Q.run({"jobs": [job("a")]}, Path(d) / "s.json", home=d, poll=30,
                       runner=lambda j: {"exit": 0, "seconds": 0, "peak_rss_mb": 1, "tail": ""},
                       gate=lambda *a: next(answers), sleep=slept.append, log=lambda m: None)
        self.assertEqual(slept, [30, 30])
        self.assertEqual(st["done"]["a"]["waited_s"], 60)

    def test_waits_are_bounded_and_a_deferred_queue_resumes_from_its_checkpoint(self):
        import contextlib
        import resource_broker as RB
        ran = []
        runner = lambda j: (ran.append(j["name"]) or {"exit": 0, "seconds": 0, "peak_rss_mb": 1, "tail": ""})
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / "s.json"
            q = {"jobs": [job("a"), job("b")]}
            # the memory gate never opens: the queue stops after --wait-max instead of waiting forever
            st = Q.run(q, state, home=d, runner=runner, gate=lambda *a: (False, "memory free 5%"), poll=30,
                       wait_max=90, sleep=lambda s: None, log=lambda m: None)
            self.assertEqual((ran, st["deferred"]["job"]), ([], "a"))
            # the host broker defers job b (another session holds the resources): a is checkpointed, b is not run
            @contextlib.contextmanager
            def busy(j, state_path, wait):
                if j["name"] == "b":
                    raise RB.Deferred("deferred: b could not start within 0 s: 1 heavy job(s) already run")
                yield RB.Grant("r", None, None)
            st = Q.run(q, state, home=d, runner=runner, gate=lambda *a: (True, ""), sleep=lambda s: None,
                       log=lambda m: None, reserve=busy)
            self.assertEqual((ran, sorted(st["done"]), st["deferred"]["job"]), (["a"], ["a"], "b"))
            st = Q.run(q, state, home=d, runner=runner, gate=lambda *a: (True, ""), sleep=lambda s: None,
                       log=lambda m: None)                          # resumed: only b runs, through the real broker
            self.assertEqual((ran, sorted(st["done"]), st.get("deferred")), (["a", "b"], ["a", "b"], None))

    def test_the_gate_reads_free_memory_and_swap_and_never_blocks_on_unknowns(self):
        self.assertEqual(Q.gate_ok(35, 512, free=lambda: 20, swap=lambda: 4000)[0], False)
        self.assertEqual(Q.gate_ok(35, 512, free=lambda: 80, swap=lambda: 100)[0], False)
        self.assertEqual(Q.gate_ok(35, 512, free=lambda: 80, swap=lambda: 4000)[0], True)
        self.assertEqual(Q.gate_ok(35, 512, free=lambda: None, swap=lambda: None)[0], True)

    def test_a_second_holder_cannot_take_the_only_slot(self):
        import fcntl
        with tempfile.TemporaryDirectory() as d:
            with Q.slot(1, home=d):
                fh = open(Path(d) / "state" / "heavy-slots" / "slot-0.lock", "a+")
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fh.close()

    def test_background_jobs_run_under_background_io_in_their_own_slot_pool(self):
        self.assertEqual(Q.io_prefix("background", "darwin"), ["taskpolicy", "-b"])
        self.assertEqual(Q.io_prefix("background", "linux"), ["ionice", "-c", "3", "nice", "-n", "19"])
        self.assertEqual(Q.io_prefix("foreground", "darwin"), [])
        self.assertEqual(Q.io_prefix(None, "darwin"), [])
        with tempfile.TemporaryDirectory() as d:
            with Q.slot(1, home=d):                                # a render holds the foreground slot ...
                with Q.slot(1, home=d, pool="heavy-bg") as i:      # ... a verification still gets a background slot
                    self.assertEqual(i, 0)
            self.assertTrue((Path(d) / "state" / "heavy-bg-slots" / "slot-0.lock").exists())

    def test_duplicate_job_names_are_refused(self):
        with tempfile.TemporaryDirectory() as d, self.assertRaises(ValueError):
            Q.run({"jobs": [job("a"), job("a")]}, Path(d) / "s.json", home=d, runner=None, gate=None, log=lambda m: None)


class RunJob(unittest.TestCase):
    def test_a_timeout_stops_the_whole_job_not_only_its_wrapper(self):
        # the real job runs under /usr/bin/time (a grandchild): it must not outlive its slot
        r = Q.run_job({"cmd": ["/bin/sh", "-c", "/bin/sleep 31.731; true"], "timeout_s": 1})
        self.assertEqual(r["exit"], 124)
        self.assertIn("timed out", r["tail"])
        left = subprocess.run(["/usr/bin/pgrep", "-f", "sleep 31.731"], capture_output=True, text=True).stdout
        self.assertEqual(left.split(), [])

    def test_a_job_that_ignores_sigterm_is_killed(self):
        r = Q.run_job({"cmd": ["/bin/sh", "-c", "trap '' TERM; /bin/sleep 41.917; true"], "timeout_s": 1})
        self.assertEqual(r["exit"], 124)
        import time
        time.sleep(0.3)
        left = subprocess.run(["/usr/bin/pgrep", "-f", "sleep 41.917"], capture_output=True, text=True).stdout
        self.assertEqual(left.split(), [])

    def test_eperm_from_a_dying_group_means_wait_not_error(self):
        # macOS answers EPERM, not ESRCH, while the group's last members are exiting (orphans launchd has not
        # reaped yet): the stop must keep waiting, then see the group gone, never raise
        import os
        from unittest import mock
        answers = iter([None, PermissionError(1, "dying"), PermissionError(1, "dying"), ProcessLookupError()])
        calls = []

        def fake_killpg(pgid, sig):
            calls.append(sig)
            a = next(answers)
            if a is not None:
                raise a

        class P:
            pid = 999999
            def poll(self): return None
            def wait(self, timeout=None): return 0
        with mock.patch.object(os, "killpg", fake_killpg):
            Q._stop_group(P(), grace=5.0)
        self.assertEqual(calls[1:], [0, 0, 0])      # SIGTERM, then probes through the EPERM window; no SIGKILL

    def test_a_tail_cut_inside_a_multibyte_character_is_read(self):
        for extra in range(6):
            r = Q.run_job({"cmd": [sys.executable, "-c", f"print('\\u2014' * 40000 + 'x' * {extra})"]})
            self.assertEqual(r["exit"], 0, r["tail"][-300:])
            self.assertIn("\u2014", r["tail"])


if __name__ == "__main__":
    unittest.main()
