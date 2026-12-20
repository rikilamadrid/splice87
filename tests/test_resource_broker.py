#!/usr/bin/env python3
"""The host resource broker (scripts/resource_broker.py): admission, backpressure, duplicates, bounded waits,
reclaim and recovery, worker allocation, unreserved-process detection, the `run` wrapper and the installed copy.
Synthetic only: tiny `sleep` jobs, a mocked host sample, temporary broker homes. Nothing touches the real ledger.

    python3 tests/test_resource_broker.py
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parents[1]
SCRIPT = SKILL / "scripts" / "resource_broker.py"
sys.path.insert(0, str(SKILL / "scripts"))
import resource_broker as RB  # noqa: E402

IDLE = {"physical_gb": 24, "ncpu": 10, "pressure": 1, "free_pct": 60, "swapout_mb_s": 0.0, "adobe_gb": {}}


def sleeper(seconds=30):
    p = subprocess.Popen(["sleep", str(seconds)])
    for _ in range(50):                      # ps must see it before a reservation can bind to it
        if p.pid in RB.process_table():
            break
        time.sleep(0.05)
    return p


class Home(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="rb-test-"))
        self.home = self.dir / "home"
        self.home.mkdir()
        (self.home / RB.TEST_MARKER).touch()
        self.host = dict(IDLE)
        self.procs = []
        self.slept = []
        self.env = mock.patch.dict(os.environ, {"RESOURCE_BROKER_HOME": str(self.home)})
        self.env.start()
        for k in (RB.ENV_RESERVATION, RB.ENV_WORKERS, RB.ENV_JOB_KEY, RB.ENV_CHECKPOINT, "RESOURCE_BROKER_POLICY",
                  "RESOURCE_BROKER_FAKE_HOST"):
            os.environ.pop(k, None)

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait()
        self.env.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def sample(self):
        s = dict(self.host)
        s["procs"] = RB.process_table()
        for pid, row in (self.host.get("procs") or {}).items():
            s["procs"][int(pid)] = dict(row, synthetic=True)
        s["synthetic_only"] = True
        return s

    def broker(self, **kw):
        return RB.Broker(self.home, sampler=self.sample, sleep=self.slept.append, log=lambda m: None, **kw)

    def job(self, seconds=30):
        p = sleeper(seconds)
        self.procs.append(p)
        return p


class Admission(Home):
    def test_a_second_request_for_the_same_job_key_is_refused_and_names_the_holder(self):
        b = self.broker()
        p = self.job()
        b.reserve("film-render", "heavy", 1, 1, owner="session A", pid=p.pid)
        with self.assertRaises(RB.Duplicate) as cm:
            b.reserve("film-render", "heavy", 1, 1, owner="session B", pid=self.job().pid)
        self.assertIn("session A", str(cm.exception))
        self.assertEqual(cm.exception.code, 76)

    def test_a_busy_host_waits_with_backoff_then_defers_with_exit_75_naming_the_reason(self):
        self.host["pressure"] = 2
        clock = [1000.0]

        def tick(s):
            self.slept.append(s)
            clock[0] += s
        b = RB.Broker(self.home, sampler=self.sample, sleep=tick, log=lambda m: None, clock=lambda: clock[0])
        with self.assertRaises(RB.Deferred) as cm:
            b.reserve("audio-library", "heavy", 1, 1, wait_max=120, pid=self.job().pid)
        self.assertEqual(cm.exception.code, 75)
        self.assertIn("memory pressure is warning", str(cm.exception))
        self.assertTrue(4 <= self.slept[0] <= 6 and max(self.slept) <= 72)       # 5 s doubling, jittered, capped
        self.assertLessEqual(sum(self.slept), 120.001)                               # bounded by --wait-max
        self.assertEqual(b.status(self.sample())["pending"], [])                 # the waiting ticket is gone

    def test_repeated_deferrals_exhaust_the_retry_budget(self):
        self.host["swapout_mb_s"] = 220.0
        b = self.broker()
        for _ in range(3):
            with self.assertRaises(RB.Deferred):
                b.reserve("retry-me", "heavy", 1, 1, wait_max=0, pid=self.job().pid)
        with self.assertRaises(RB.Deferred) as cm:
            b.reserve("retry-me", "heavy", 1, 1, wait_max=0, pid=self.job().pid)
        self.assertIn("retry budget exhausted", str(cm.exception))

    def test_a_request_larger_than_the_host_is_refused_at_once(self):
        with self.assertRaises(RB.TooLarge) as cm:
            self.broker().reserve("huge", "heavy", 1, 40, pid=self.job().pid)
        self.assertEqual(cm.exception.code, 77)
        self.assertEqual(self.slept, [])

    def test_adobe_running_protects_its_memory_and_cores_and_reduces_workers_visibly(self):
        notes = []
        b = RB.Broker(self.home, sampler=self.sample, sleep=self.slept.append, log=notes.append)
        w = {"max": 8, "per_mem_gb": 0.9, "per_cores": 1}
        g = b.reserve("pool-render", "heavy", 0, 0.5, workers=w, pid=self.job().pid)
        self.assertEqual(g.workers, 8)                       # idle host: 8 cores, 20 GB
        b.release(g.id, 0)
        self.host["adobe_gb"] = {"Adobe Premiere Pro": 12.0}
        g = b.reserve("pool-render", "heavy", 0, 0.5, workers=w, pid=self.job().pid)
        self.assertEqual(g.workers, 6)                       # 10 - 2 system - 2 for Adobe
        self.assertTrue(any("workers reduced 8 -> 6" in n for n in notes))
        st = b.status(self.sample())
        self.assertEqual(st["budget"]["protected_gb"], 12.0)
        self.assertEqual(st["budget"]["mem_gb"], 8.0)        # 24 - 4 OS - 12 Adobe

    def test_while_adobe_runs_only_one_heavy_job_runs(self):
        self.host["adobe_gb"] = {"Adobe After Effects": 2.0}
        b = self.broker()
        b.reserve("first", "heavy", 1, 1, pid=self.job().pid)
        with self.assertRaises(RB.Deferred) as cm:
            b.reserve("second", "heavy", 1, 1, wait_max=0, pid=self.job().pid)
        self.assertIn("limit 1 while Adobe work is active", str(cm.exception))
        self.assertIn("first [heavy]", str(cm.exception))   # names the holder

    def test_waiting_interactive_work_goes_before_heavy_work(self):
        b = self.broker()
        me = RB.process_table()[os.getpid()]
        with b.ledger.locked(RB.process_table(), b.policy(self.sample())) as data:
            data["pending"].append({"id": "x", "job_key": "adobe-after-effects", "class": "interactive",
                                    "owner": "film session", "pid": os.getpid(), "pid_started": me["started"],
                                    "since": time.time(), "until": time.time() + 300})
        with self.assertRaises(RB.Deferred) as cm:
            b.reserve("render", "heavy", 1, 1, wait_max=0, pid=self.job().pid)
        self.assertIn("interactive Adobe work is waiting", str(cm.exception))
        g = b.reserve("adobe-premiere", "interactive", 1, 1, pid=self.job().pid)   # interactive is not held back
        self.assertTrue(g.id)

    def test_the_memory_budget_counts_measured_use_when_larger_than_declared(self):
        b = self.broker()
        p = self.job()
        g = b.reserve("underdeclared", "light", 1, 0.5, pid=p.pid)
        b.update(g.id, observed={"mem_gb": 19.0, "cores": 1.0})
        with self.assertRaises(RB.Deferred) as cm:
            b.reserve("next", "light", 1, 2, wait_max=0, pid=self.job().pid)
        self.assertIn("needs 2.0 GB", str(cm.exception))


class Liveness(Home):
    def test_a_dead_holder_is_reclaimed_and_its_checkpoint_offered_to_the_next_run(self):
        b = self.broker()
        p = self.job()
        b.reserve("music-render", "heavy", 1, 1, pid=p.pid, checkpoint="/tmp/ck.json")
        p.kill()
        p.wait()
        st = b.status(self.sample())
        self.assertEqual(st["reservations"], [])
        self.assertEqual(st["recoverable"][0]["checkpoint"], "/tmp/ck.json")
        self.assertIn("recoverable (1)", RB.render_status(st))
        g = b.reserve("music-render", "heavy", 1, 1, pid=self.job().pid)
        self.assertEqual(g.recovered, "/tmp/ck.json")
        b.release(g.id, 0)
        self.assertEqual(b.status(self.sample())["recoverable"], [])      # a clean finish clears it

    def test_a_reused_pid_is_not_trusted(self):
        b = self.broker()
        p = self.job()
        g = b.reserve("k", "heavy", 1, 1, pid=p.pid)
        b.update(g.id, pid_started="Thu Jan  1 00:00:00 1970")         # same pid, another process's start time
        self.assertEqual(b.status(self.sample())["reservations"], [])

    def test_a_ttl_reservation_lives_on_heartbeats_and_lapses_without(self):
        b = self.broker()
        g = b.reserve("lease", "light", 0.5, 0.5, ttl=60)
        self.assertEqual(len(b.status(self.sample())["reservations"]), 1)
        with b.ledger.locked(RB.process_table(), b.policy()) as data:
            data["reservations"][0]["heartbeat_at"] = time.time() - 120
        self.assertEqual(b.status(self.sample())["reservations"], [])
        self.assertTrue(g.id)


class Workers(Home):
    def test_allowed_workers_fits_the_free_budget_and_honours_a_granted_count(self):
        b = self.broker()
        self.assertEqual(b.allowed_workers(0.9, 1, 8)[0], 8)
        self.host["adobe_gb"] = {"Adobe Premiere Pro": 14.0}
        n, why = b.allowed_workers(2.5, 1, 8)
        self.assertEqual(n, 2)                                # 24 - 4 - 14 = 6 GB -> 2 workers of 2.5 GB
        self.assertTrue(why)
        with mock.patch.dict(os.environ, {RB.ENV_RESERVATION: "r1", RB.ENV_WORKERS: "3"}):
            self.assertEqual(b.allowed_workers(0.1, 1, 8)[0], 3)

    def test_nested_reservations_reuse_the_outer_one(self):
        with RB.reservation("outer", "heavy", 1, 1, workers={"max": 4, "per_mem_gb": 0.5},
                            broker=self.broker(), heartbeat=False) as g:
            with RB.reservation("inner", "heavy", 1, 1, workers={"max": 8, "per_mem_gb": 0.5}) as inner:
                self.assertTrue(inner.nested)
                self.assertEqual((inner.id, inner.workers), (g.id, 4))
        self.assertNotIn(RB.ENV_RESERVATION, os.environ)
        self.assertEqual(self.broker().status(self.sample())["reservations"], [])


class Unreserved(Home):
    def test_unreserved_heavy_processes_are_listed_and_count_against_the_budget(self):
        p = self.job()
        self.host["procs"] = {p.pid: {"ppid": 1, "rss_gb": 16.0, "pcpu": 700.0, "stat": "R",
                                      "started": RB.process_table()[p.pid]["started"],
                                      "comm": "/opt/homebrew/bin/ffmpeg"}}
        b = self.broker()
        st = b.status(self.sample())
        self.assertEqual([u["root_pid"] for u in st["unreserved"]], [p.pid])
        self.assertIn("UNRESERVED pid %d" % p.pid, RB.render_status(st))
        with self.assertRaises(RB.Deferred) as cm:
            b.reserve("render", "heavy", 1, 5, wait_max=0, pid=self.job().pid)    # 20 GB - 16 GB unreserved
        self.assertIn("unreserved", str(cm.exception))

    def test_a_reserved_job_is_not_reported_as_unreserved(self):
        b = self.broker()
        p = self.job()
        self.host["procs"] = {p.pid: {"ppid": os.getpid(), "rss_gb": 3.0, "pcpu": 100.0, "stat": "R",
                                      "started": RB.process_table()[p.pid]["started"], "comm": "python3.12"}}
        b.reserve("mine", "heavy", 1, 3, pid=p.pid)
        self.assertEqual(b.status(self.sample())["unreserved"], [])


class CommandLine(Home):
    def cli(self, *args, env=None, **kw):
        e = dict(os.environ, RESOURCE_BROKER_HOME=str(self.home), **(env or {}))
        return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=e,
                              timeout=60, **kw)

    def test_run_wraps_a_command_substitutes_workers_and_passes_its_exit_status(self):
        r = self.cli("run", "--job-key", "t1", "--cores", "0", "--mem-gb", "0.1", "--workers-max", "8", "--per-worker-mem-gb",
                     "0.1", "--", "sh", "-c", 'echo "{workers} $RESOURCE_BROKER_WORKERS"; exit 3')
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(r.stdout.split(), ["8", "8"])
        self.assertEqual(json.loads(self.cli("status", "--json").stdout)["reservations"], [])

    def test_a_running_job_shows_in_status_and_refuses_its_duplicate(self):
        e = dict(os.environ, RESOURCE_BROKER_HOME=str(self.home))
        first = subprocess.Popen([sys.executable, str(SCRIPT), "run", "--job-key", "dup", "--checkpoint", "/ck",
                                  "--", "sleep", "20"], env=e, stderr=subprocess.PIPE, text=True)
        self.procs.append(first)
        for _ in range(100):
            st = json.loads(self.cli("status", "--json").stdout)
            if st["reservations"] and st["reservations"][0].get("child_pid"):
                break
            time.sleep(0.1)
        self.assertEqual(st["reservations"][0]["job_key"], "dup")
        second = self.cli("run", "--job-key", "dup", "--", "true")
        self.assertEqual(second.returncode, 76, second.stderr)
        self.assertIn("already held", second.stderr)
        first.send_signal(signal.SIGTERM)                       # the wrapper stops its own child and releases
        self.assertEqual(first.wait(timeout=30), 128 + signal.SIGTERM)
        st = json.loads(self.cli("status", "--json").stdout)
        self.assertEqual(st["reservations"], [])
        self.assertEqual(st["recoverable"][0]["checkpoint"], "/ck")   # ended by a signal: offered for resume

    def test_exit_codes_for_busy_and_too_large(self):
        fake = self.dir / "busy.json"
        fake.write_text(json.dumps({"pressure": 4}))
        r = self.cli("run", "--job-key", "b", "--wait-max", "0", "--", "true", env={"RESOURCE_BROKER_FAKE_HOST": str(fake)})
        self.assertEqual(r.returncode, 75, r.stderr)
        self.assertIn("deferred", r.stderr)
        r = self.cli("run", "--job-key", "big", "--mem-gb", "500", "--", "true")
        self.assertEqual(r.returncode, 77, r.stderr)
        r = self.cli("workers", "--per-worker-mem-gb", "1", "--max", "4")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "4"))

    def test_a_production_home_never_reads_a_fake_host(self):
        prod = self.dir / "prod"
        prod.mkdir()
        with mock.patch.dict(os.environ, {"RESOURCE_BROKER_FAKE_HOST": "/nonexistent.json"}):
            self.assertIs(RB.default_sampler(prod), RB.sample_host)

    def test_an_unreadable_policy_or_ledger_fails_closed(self):
        (self.home / "ledger.json").write_text("{half")
        r = self.cli("run", "--job-key", "x", "--", "true")
        self.assertEqual(r.returncode, 70)
        self.assertIn("unreadable", r.stderr)

    def test_adobe_and_native_builds_proceed_when_the_broker_itself_is_unavailable(self):
        import io
        import adobe_common
        import native_build
        (self.home / "ledger.json").write_text("{garbage")
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err):
            with native_build.live_build_hold("/tmp/x.prproj", "t"):
                ran = True
        self.assertTrue(ran)
        self.assertIn("resource broker unavailable", err.getvalue())
        src = Path(adobe_common.__file__).read_text()
        self.assertIn("except resource_broker.REFUSALS", src)
        self.assertIn("grant = None", src)
        # verdicts still keep Adobe work out: a duplicate operation on the same application is refused
        (self.home / "ledger.json").unlink()
        b = self.broker()
        b.reserve("premiere-build:%s:t" % Path("/tmp/x.prproj").resolve(), "interactive", 1, 1, pid=self.job().pid)
        with self.assertRaises(native_build.BuildError):
            with native_build.live_build_hold("/tmp/x.prproj", "t"):
                pass

    def test_a_failed_release_never_fails_the_finished_job(self):
        with mock.patch.object(RB.Broker, "release", side_effect=RB.BrokerError("ledger unreadable")):
            with RB.reservation("k-release", "light", 0.1, 0.1, broker=self.broker(), heartbeat=False):
                pass

    def test_install_writes_a_standalone_copy_with_its_home_baked_in(self):
        dest = self.dir / "bin" / "resource-broker"
        dest.parent.mkdir()
        home = self.dir / "host-home"
        r = self.cli("install", "--dest", str(dest), "--home", str(home))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.access(dest, os.X_OK))
        self.assertTrue(dest.read_text().startswith("#!/usr/bin/python3 -I\n"))
        env = {k: v for k, v in os.environ.items() if not k.startswith("RESOURCE_BROKER")}
        py = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable     # Python 3.9 on macOS
        st = subprocess.run([py, str(dest), "status", "--json"], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(st.returncode, 0, st.stderr)
        self.assertEqual(json.loads(st.stdout)["home"], str(home))
        again = subprocess.run([py, str(dest), "install", "--dest", str(dest) + "2", "--home", str(home)],
                               capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(again.returncode, 70)                 # an installed copy never re-bakes itself


class Parsers(unittest.TestCase):
    def test_policy_overrides_are_validated(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "policy.json"
            p.write_text(json.dumps({"os_headroom_gb": 5}))
            self.assertEqual(RB.load_policy(24, 10, p)["os_headroom_gb"], 5)
            p.write_text(json.dumps({"os_headroom": 5}))
            with self.assertRaises(RB.BrokerError):
                RB.load_policy(24, 10, p)
            p.write_text(json.dumps({"os_headroom_gb": -1}))
            with self.assertRaises(RB.BrokerError):
                RB.load_policy(24, 10, p)

    def test_default_budgets_for_a_24_gb_10_core_host(self):
        pol = RB.default_policy(24, 10)
        cap = RB.capacity(dict(IDLE, adobe_gb={"Adobe Premiere Pro": 19.0}), pol)
        self.assertEqual((pol["os_headroom_gb"], pol["adobe_protect_gb"], pol["adobe_protect_max_gb"]), (4.0, 10.0, 14.0))
        self.assertEqual((cap["mem_gb"], cap["cores"]), (6.0, 6))      # protection capped at 14 GB
        self.assertEqual(RB.capacity(IDLE, pol)["mem_gb"], 20.0)

    def test_ps_parsing(self):
        rows = RB.parse_ps(" 42 1 2097152 150.0 R Sat Dec 19 10:50:01 2026 /opt/homebrew/bin/ffmpeg\n")
        self.assertEqual(rows[42]["rss_gb"], 2.0)
        self.assertEqual(rows[42]["started"], "Sat Dec 19 10:50:01 2026")
        self.assertFalse(RB.proc_alive(42, None, {42: dict(rows[42], stat="Z")}))


if __name__ == "__main__":
    unittest.main()
