#!/usr/bin/env python3
"""Build receipts: measured from a real child process (memory, disk, journal, exit status), never canned numbers,
except where the host figure itself must be controlled (pressure, swap). No application is touched.

    python3 tests/test_build_receipt.py
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import unittest.mock
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
import build_receipt as br  # noqa: E402

CHILD = textwrap.dedent("""
    import json, sys, time
    out, journal, code = sys.argv[1], sys.argv[2], int(sys.argv[3])
    block = bytearray(80 * 1024 * 1024)            # 80 MB resident
    for i in range(0, len(block), 4096):
        block[i] = 1
    with open(out, "wb") as fh:
        fh.write(b"x" * 300000)
    with open(journal, "a") as fh:
        for ev in ("intent", "done", "intent", "done", "save"):
            fh.write(json.dumps({"ev": ev}) + "\\n")
    time.sleep(1.2)
    sys.exit(code)
""")


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        (self.d / "watch").mkdir()
        self.child = self.d / "child.py"
        self.child.write_text(CHILD)
        self.journal = self.d / "build.jsonl"
        self.journal.write_text(json.dumps({"ev": "earlier"}) + "\n")     # before the run: not counted

    def tearDown(self):
        self.tmp.cleanup()

    def cmd(self, code=0):
        return [sys.executable, str(self.child), str(self.d / "watch" / "out.bin"), str(self.journal), str(code)]

    def test_reports_only_surviving_members_of_the_owned_group(self):
        command = [sys.executable, "-c",
                   "import subprocess,sys;"
                   "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(2)'], "
                   "stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);"
                   "open(sys.argv[1],'w').write(str(p.pid))", str(self.d / "survivor")]
        receipt = br.run(command, "synthetic", interval=0.1, sample=lambda: {},
                         free_pct=lambda: None)
        pid = int((self.d / "survivor").read_text())
        self.assertEqual(receipt["exit_code"], 0)
        self.assertEqual(receipt["process_group"]["survivors"], [pid])
        self.assertNotEqual(receipt["process_group"]["id"], os.getpgrp())

    def test_measures_a_real_child(self):
        r = br.run(self.cmd(3), "synthetic", watch=[str(self.d / "watch")], journals=[str(self.journal)],
                   interval=0.2)
        self.assertEqual(r["exit_code"], 3)
        self.assertGreaterEqual(r["wall_s"], 1.2)
        self.assertIsNotNone(r["peak_rss_mb"])
        self.assertGreater(r["peak_rss_mb"], 60)                  # the 80 MB block, sampled
        self.assertEqual(r["disk"][str(self.d / "watch")]["growth"], 300000)
        j = r["journal"][str(self.journal)]
        self.assertEqual(j["records"], 5)
        self.assertEqual(j["by_ev"], {"done": 2, "intent": 2, "save": 1})
        self.assertIn("tokens", r["not_measured"])
        self.assertGreater(r["max_rss_mb"], 70)                   # rusage, MB (bytes on macOS, KB on Linux)
        self.assertGreaterEqual(r["tree_procs_at_peak"], 1)

    def test_unreadable_host_figures_are_null_not_guessed(self):
        r = br.run([sys.executable, "-c", "pass"], "synthetic", interval=0.2,
                   sample=lambda: {"pressure": None, "swap_used_mb": None, "apps": {}}, tree=lambda pid: None)
        self.assertIsNone(r["pressure_max"])
        self.assertIsNone(r["swap_mb"])
        self.assertIsNone(r["peak_rss_mb"])
        self.assertIn("peak_rss_mb", r["not_measured"])

    def test_swap_and_pressure_from_samples(self):
        samples = iter([{"pressure": 1, "swap_used_mb": 100.0, "apps": {"Editor": 10.0}},
                        {"pressure": 2, "swap_used_mb": 400.0, "apps": {"Editor": 900.0}}]
                       + [{"pressure": 1, "swap_used_mb": 250.0, "apps": {"Editor": 20.0}}] * 100)
        r = br.run([sys.executable, "-c", "import time; time.sleep(0.5)"], "synthetic", apps=["Editor"],
                   interval=0.1, sample=lambda: next(samples))
        self.assertEqual(r["pressure_max"], 2)
        self.assertEqual(r["swap_mb"], {"start": 100.0, "peak": 400.0, "end": 250.0, "growth": 150.0})
        self.assertEqual(r["apps_peak_rss_mb"], {"Editor": 900.0})


class Cli(unittest.TestCase):
    def test_exit_status_passes_through_and_compare(self):
        with tempfile.TemporaryDirectory() as d:
            script = str(SKILL / "scripts" / "build_receipt.py")
            out_a, out_b = Path(d, "a.json"), Path(d, "b.json")
            p = subprocess.run([sys.executable, script, "run", "--backend", "a", "--out", str(out_a), "--",
                                sys.executable, "-c", "import sys; sys.exit(5)"], capture_output=True, text=True)
            self.assertEqual(p.returncode, 5)
            p = subprocess.run([sys.executable, script, "run", "--backend", "b", "--out", str(out_b), "--",
                                sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 128 + 15)
            rows = json.loads(subprocess.run([sys.executable, script, "compare", str(out_a), str(out_b), "--json"],
                                             capture_output=True, text=True, check=True).stdout)
            self.assertEqual([(r["backend"], r["exit"]) for r in rows], [("a", 5), ("b", -15)])

    def test_usage_errors(self):
        script = str(SKILL / "scripts" / "build_receipt.py")
        p = subprocess.run([sys.executable, script, "run", "--backend", "a", "--out", "x.json"],
                           capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("command after --", p.stderr)


QUICK = [sys.executable, "-c", "pass"]
NOSAMPLE = dict(interval=0.2, sample=lambda: {"pressure": None, "swap_used_mb": None, "apps": {}},
                free_pct=lambda: None)
SCRIPT = str(SKILL / "scripts" / "build_receipt.py")


class Rusage(unittest.TestCase):
    def test_cpu_from_a_busy_child(self):
        r = br.run([sys.executable, "-c", "t=__import__('time').time()\nwhile __import__('time').time()-t<0.4: pass"],
                   "synthetic", **NOSAMPLE)
        self.assertGreater(r["cpu"]["user_s"], 0.1)
        self.assertAlmostEqual(r["cpu"]["total_s"], r["cpu"]["user_s"] + r["cpu"]["system_s"], places=2)
        self.assertNotIn("cpu", r["not_measured"])

    def test_cpu_includes_waited_grandchild(self):
        code = ("import subprocess,sys;subprocess.run([sys.executable,'-c',"
                "\"t=__import__('time').time()\\nwhile __import__('time').time()-t<0.4: pass\"])")
        r = br.run([sys.executable, "-c", code], "synthetic", **NOSAMPLE)
        self.assertGreater(r["cpu"]["user_s"], 0.1)

    def test_max_rss_from_rusage_for_an_80mb_child(self):
        r = br.run([sys.executable, "-c", "b=bytearray(80*1024*1024)\nfor i in range(0,len(b),4096): b[i]=1"],
                   "synthetic", **NOSAMPLE)
        self.assertGreater(r["max_rss_mb"], 75)
        self.assertLess(r["max_rss_mb"], 400)

    def test_rss_unit_normalisation(self):
        class RU:
            ru_maxrss = 80 * 1024 * 1024
        self.assertEqual(br.rusage_maxrss_mb(RU, "darwin"), 80.0)
        RU.ru_maxrss = 80 * 1024
        self.assertEqual(br.rusage_maxrss_mb(RU, "linux"), 80.0)


class Gate(unittest.TestCase):
    CFG = {"min_free_pct": 50, "timeout_s": 5.0, "poll_s": 0.01, "processes": ["melt"]}

    def test_gate_passes_after_waiting(self):
        seq = iter([{"free_pct": 30, "processes": []}, {"free_pct": 60, "processes": ["99 melt x"]},
                    {"free_pct": 62, "processes": []}])
        r = br.run(QUICK, "synthetic", gate=self.CFG, gate_sampler=lambda: next(seq), sleep=lambda s: None, **NOSAMPLE)
        self.assertTrue(r["ran"])
        self.assertEqual(r["gate"]["outcome"], "passed")
        self.assertEqual(r["gate"]["polls"], 3)
        self.assertIsNotNone(r["gate"]["wait_s"])

    def test_gate_timeout_refuses_and_still_has_a_receipt(self):
        clock = iter(range(0, 1000, 2))
        marker = Path(tempfile.gettempdir(), f"br-gate-{os.getpid()}.marker")
        marker.unlink(missing_ok=True)
        # wait_gate with an injected clock, then run() with a sampler that never passes and a tiny real timeout
        g = br.wait_gate(50, 10, 1, ["melt"], lambda: {"free_pct": 20, "processes": ["1 ffmpeg"]},
                         sleep=lambda s: None, clock=lambda: next(clock))
        self.assertEqual(g["outcome"], "timeout")
        self.assertIn("free memory 20% < 50%", g["reason"])
        r = br.run([sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"], "synthetic",
                   gate=dict(self.CFG, timeout_s=0.05), gate_sampler=lambda: {"free_pct": 20, "processes": []},
                   sleep=time.sleep, **NOSAMPLE)
        self.assertFalse(r["ran"])
        self.assertIsNone(r["exit_code"])
        self.assertEqual(r["gate"]["outcome"], "timeout")
        self.assertIn("wall_s", r["not_measured"])
        self.assertFalse(marker.exists())             # the command never started

    def test_unreadable_free_memory_is_not_a_pass(self):
        g = br.wait_gate(50, 0, 1, ["melt"], lambda: {"free_pct": None, "processes": []}, sleep=lambda s: None)
        self.assertEqual(g["outcome"], "timeout")
        self.assertIn("unreadable", g["reason"])

    @staticmethod
    def process(pid, command, state="S"):
        return f"{pid} {pid} 501 {state} Sat Dec 5 21:00:00 2026 {command}\n"

    def test_process_matching(self):
        ps = "".join(self.process(pid, command, state) for pid, command, state in (
            (10, "/usr/bin/melt -verbose", "S"), (11, "ffmpeg -i source -f null -", "R"),
            (12, "node /var/tmp/prmcp/dist/server.js", "S"), (13, "python build_receipt.py ffmpeg", "S"),
            (14, "node /var/tmp/fablecut/server.js", "S"), (15, "ffmpeg -version", "R"),
            (16, "ffmpeg -i src", "Z"), (17, "ffmpeg -i src", "S"), (18, "kdenlive session.kdenlive", "S"),
            (19, "aerender -project fixture.aep", "R")))
        got = br.conflicting_processes(br.DEFAULT_GATE_PROCESSES, run=lambda c: ps, own_pid=17)
        self.assertEqual([x.split()[:2] for x in got], [["10", "melt"], ["11", "ffmpeg"], ["19", "aerender"]])
        self.assertIn("uid 501, group 10, started Sat Dec 5 21:00:00 2026", got[0])

    def test_premiere_connector_no_longer_blocks_a_ready_gate(self):
        ps = self.process(42, "node /var/tmp/prmcp/dist/server.js")
        for names in (br.DEFAULT_GATE_PROCESSES, ("node server.js",)):
            def sampled():
                return {"free_pct": 55, "processes": br.conflicting_processes(names, run=lambda _cmd: ps)}
            self.assertEqual(br.wait_gate(50, 0, 1, names, sampler=sampled)["outcome"], "passed")

    def test_verified_fablecut_export_wrapper_blocks_before_an_encoder_appears(self):
        with tempfile.TemporaryDirectory(prefix="gate path with spaces ") as tmp:
            entry = Path(tmp) / "independent_build.py"
            entry.write_text("import build_receipt\ndef step_fablecut_render(a): driver.export_job(base, options)\n")
            ps = self.process(22, f"/usr/bin/python3 {entry} _fablecut-render --project-id sample")
            ps += self.process(23, "python3 /tmp/unverified/independent_build.py _fablecut-render")
            ps += self.process(24, f"/usr/bin/python3 {entry} _stage --project-id sample")
            for names in (br.DEFAULT_GATE_PROCESSES, ("node server.js",)):
                got = br.conflicting_processes(names, run=lambda c: ps)
                self.assertEqual([row.split()[:2] for row in got], [["22", "fablecut-render"]])

    def test_a_missing_process_sweep_blocks_the_gate(self):
        self.assertIsNone(br.conflicting_processes(["melt"], run=lambda _cmd: ""))
        g = br.wait_gate(50, 0, 1, ["melt"], lambda: {"free_pct": 90, "processes": None})
        self.assertEqual(g["outcome"], "timeout")
        self.assertIn("process sweep unavailable", g["reason"])
        self.assertIsNone(g["conflicts"])

    def test_an_unavailable_process_sweep_fails_fast_instead_of_waiting_out_the_timeout(self):
        naps = []
        now = [0.0]
        g = br.wait_gate(50, 600, 5, ["melt"], lambda: {"free_pct": 90, "processes": None},
                         sleep=lambda s: (naps.append(s), now.__setitem__(0, now[0] + s)), clock=lambda: now[0])
        self.assertEqual(g["outcome"], "sweep_unavailable")
        self.assertEqual(g["polls"], br.SWEEP_UNAVAILABLE_POLLS)
        self.assertEqual(naps, [5])                   # one nap between two polls, not 600 s of them
        self.assertLess(g["wait_s"], 600)
        self.assertIn("process sweep unavailable", g["reason"])
        self.assertIn("nothing is launched", g["reason"])
        self.assertIsNone(g["conflicts"])
        # a sweep that comes back after one failed poll is not a failure of the gate
        seq = iter([{"free_pct": 90, "processes": None}, {"free_pct": 90, "processes": []}])
        again = br.wait_gate(50, 600, 5, ["melt"], lambda: next(seq), sleep=lambda s: None)
        self.assertEqual((again["outcome"], again["polls"]), ("passed", 2))
        # and a non-consecutive failure does not accumulate
        seq = iter([{"free_pct": 90, "processes": None}, {"free_pct": 90, "processes": ["1 melt"]},
                    {"free_pct": 90, "processes": None}, {"free_pct": 90, "processes": []}])
        self.assertEqual(br.wait_gate(50, 600, 5, ["melt"], lambda: next(seq), sleep=lambda s: None)["outcome"], "passed")

    def test_run_launches_nothing_when_the_sweep_is_unavailable_and_says_why(self):
        marker = Path(tempfile.gettempdir(), f"br-sweep-{os.getpid()}.marker")
        marker.unlink(missing_ok=True)
        r = br.run([sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"], "synthetic",
                   gate=dict(self.CFG, timeout_s=600), gate_sampler=lambda: {"free_pct": 90, "processes": None},
                   sleep=lambda s: None, **NOSAMPLE)
        self.assertFalse(r["ran"])
        self.assertEqual(r["gate"]["outcome"], "sweep_unavailable")
        self.assertIn("gate sweep_unavailable: process sweep unavailable", r["error"])
        self.assertFalse(marker.exists())

    def cli_gate(self, sweep, *extra):
        """The gate CLI in-process with the process sweep stubbed, so the outcome does not depend on `ps` being readable
        in the environment running the tests."""
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as d:
            out = Path(d, "g.json")
            argv = ["run", "--backend", "a", "--out", str(out), "--gate", "--gate-poll", "0.05", *extra, "--"] + QUICK
            with unittest.mock.patch.object(br, "conflicting_processes", return_value=sweep), \
                    contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                code = br.main(argv)
            return code, json.loads(out.read_text())

    def test_cli_gate_timeout_exits_75_and_writes_receipt(self):
        code, rec = self.cli_gate([], "--gate-timeout", "0.2", "--gate-free-pct", "101")
        self.assertEqual(code, 75)
        self.assertEqual(rec["gate"]["outcome"], "timeout")
        self.assertFalse(rec["ran"])

    def test_cli_gate_with_no_process_sweep_exits_with_its_own_code_at_once(self):
        started = time.monotonic()
        code, rec = self.cli_gate(None, "--gate-timeout", "600", "--gate-free-pct", "0")
        self.assertEqual(code, br.EXIT_GATE_SWEEP_UNAVAILABLE)
        self.assertEqual(code, 69)
        self.assertNotIn(code, (127, br.EXIT_GATE_TIMEOUT))        # not "command not found", not a gate timeout
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual(rec["gate"]["outcome"], "sweep_unavailable")
        self.assertIn("process sweep unavailable", rec["gate"]["reason"])
        self.assertFalse(rec["ran"])


class Benchmark(unittest.TestCase):
    def test_events_file_merge_and_cli_precedence(self):
        with tempfile.TemporaryDirectory() as d:
            ev = Path(d, "events.json")
            ev.write_text(json.dumps({"failed_ops": 2, "render_passes": 9, "tool_calls": 0, "save_reopen": "pass",
                                      "interventions": ["clicked OK"], "bogus": 1, "recovery_ops": -3}))
            r = br.run(QUICK, "synthetic", reported={"render_passes": 1, "interventions": ["moved clip"]},
                       events_file=str(ev), **NOSAMPLE)
        b = r["benchmark"]
        self.assertEqual((b["render_passes"], b["failed_ops"], b["tool_calls"], b["save_reopen"]), (1, 2, 0, "pass"))
        self.assertEqual(b["interventions"], ["moved clip", "clicked OK"])
        self.assertEqual(r["benchmark_sources"]["render_passes"], "cli")
        self.assertEqual(r["benchmark_sources"]["failed_ops"], "events")
        self.assertEqual(sorted(r["events"]["ignored"]), ["bogus", "recovery_ops"])
        self.assertIsNone(b["recovery_ops"])

    def test_events_file_missing_or_invalid_is_recorded(self):
        r = br.run(QUICK, "synthetic", events_file="/nonexistent/e.json", **NOSAMPLE)
        self.assertEqual(r["events"]["status"], "unreadable")
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d, "e.json")
            bad.write_text("{not json")
            r = br.run(QUICK, "synthetic", events_file=str(bad), **NOSAMPLE)
        self.assertEqual(r["events"]["status"], "invalid")

    def test_measured_zero_is_not_null(self):
        r = br.run(QUICK, "synthetic", reported={"failed_ops": 0, "manual_interventions": 0}, **NOSAMPLE)
        self.assertEqual(r["benchmark"]["failed_ops"], 0)
        self.assertNotIn("failed_ops", r["not_measured"])
        self.assertNotIn("manual_interventions", r["not_measured"])
        self.assertIsNone(r["benchmark"]["render_passes"])
        self.assertIn("render_passes", r["not_measured"])
        self.assertIn("never inferred", r["not_measured"]["render_passes"])
        row = br.compare([r])[0]
        self.assertEqual(row["failed_ops"], 0)
        self.assertIsNone(row["render_passes"])
        self.assertIsNone(r["interrupted"])

    def test_every_metric_is_a_value_or_has_a_reason(self):
        r = br.run(QUICK, "synthetic", **NOSAMPLE)
        for k in ("render_passes", "manual_interventions", "failed_ops", "recovery_ops", "tool_calls",
                  "save_reopen", "interventions"):
            self.assertIsNone(r["benchmark"][k])
            self.assertIn(k, r["not_measured"])
        self.assertIsNone(r["swap_mb"])
        self.assertIn("swap_mb", r["not_measured"])
        self.assertIsNotNone(r["cpu"])                           # measured, even if tiny

    def test_identity_and_probe_failure_recorded(self):
        r = br.run(QUICK, "synthetic", version="1.2", deps={"melt": "7.0"},
                   probes=[f"{sys.executable} -c \"print('tool 3.4')\"", "/nonexistent/tool --version",
                           f"{sys.executable} -c \"import sys; sys.exit(3)\""], **NOSAMPLE)
        idn = r["backend_identity"]
        self.assertEqual((idn["version"], idn["deps"]), ("1.2", {"melt": "7.0"}))
        ok, missing, failed = idn["probes"]
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["first_line"], "tool 3.4")
        self.assertFalse(missing["ok"])
        self.assertIn("FileNotFoundError", missing["error"])
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["error"], "exit 3")
        self.assertTrue(r["ran"])                                 # probe failures are not fatal

    def test_probe_timeout_is_bounded(self):
        t = time.monotonic()
        rec = br.run_probe(f"{sys.executable} -c \"import time; time.sleep(30)\"", timeout=0.3)
        self.assertLess(time.monotonic() - t, 5)
        self.assertFalse(rec["ok"])
        self.assertIn("timed out", rec["error"])

    def test_command_that_cannot_start(self):
        r = br.run(["/nonexistent/binary"], "synthetic", **NOSAMPLE)
        self.assertFalse(r["ran"])
        self.assertIn("cannot start", r["error"])


class Compare(unittest.TestCase):
    V1 = {"schema": "splice87.build-receipt/1", "backend": "old", "label": None, "exit_code": 0, "wall_s": 3.0,
          "peak_rss_mb": 100.0, "swap_mb": {"growth": 1.5}, "pressure_max": 1, "disk": {"w": {"growth": 10}},
          "journal": {}}

    def test_reads_v1_and_v2_receipts_with_rubric_columns(self):
        v2 = br.run(QUICK, "new", reported={"render_passes": 1, "failed_ops": 0, "manual_interventions": 0,
                                           "save_reopen": "untested"}, **NOSAMPLE)
        rows = br.compare([self.V1, v2])
        self.assertEqual(rows[0]["backend"], "old")
        self.assertEqual(rows[0]["wall_s"], 3.0)
        self.assertEqual(rows[0]["swap_growth_mb"], 1.5)
        self.assertEqual(rows[0]["disk_growth_bytes"], 10)
        self.assertIsNone(rows[0]["cpu_s"])
        self.assertIsNone(rows[0]["render_passes"])
        self.assertEqual((rows[1]["render_passes"], rows[1]["failed_ops"], rows[1]["manual_interventions"],
                          rows[1]["save_reopen"]), (1, 0, 0, "untested"))
        for col in ("wall_s", "cpu_s", "peak_rss_mb", "swap_growth_mb", "disk_growth_bytes", "render_passes",
                    "manual_interventions", "failed_ops", "save_reopen"):
            self.assertIn(col, rows[1])

    def test_cli_compare_table_and_unknown_schema(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d, "a.json"), Path(d, "b.json")
            a.write_text(json.dumps(self.V1))
            b.write_text(json.dumps(dict(self.V1, schema="other/9")))
            p = subprocess.run([sys.executable, SCRIPT, "compare", str(a)], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0)
            self.assertIn("cpu_s", p.stdout.splitlines()[0])
            self.assertIn("old", p.stdout)
            p = subprocess.run([sys.executable, SCRIPT, "compare", str(b)], capture_output=True, text=True)
            self.assertEqual(p.returncode, 1)


class Interrupt(unittest.TestCase):
    def test_signal_forwarded_to_child_only_and_receipt_written(self):
        child = textwrap.dedent("""
            import signal, sys, time
            ready, got = sys.argv[1], sys.argv[2]
            def h(n, f):
                open(got, "w").write(str(n)); sys.exit(7)
            signal.signal(signal.SIGTERM, h)
            open(ready, "w").write("1")
            time.sleep(30)
        """)
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "c.py").write_text(child)
            ready, got, out = d / "ready", d / "got", d / "r.json"
            p = subprocess.Popen([sys.executable, SCRIPT, "run", "--backend", "a", "--out", str(out), "--",
                                  sys.executable, str(d / "c.py"), str(ready), str(got)],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            deadline = time.time() + 15
            while not ready.exists() and time.time() < deadline:
                time.sleep(0.05)
            self.assertTrue(ready.exists())
            p.send_signal(signal.SIGTERM)
            p.communicate(timeout=20)
            self.assertEqual(p.returncode, 7)                      # the child's own status passes through
            self.assertEqual(got.read_text(), str(int(signal.SIGTERM)))
            rec = json.loads(out.read_text())
            self.assertEqual(rec["interrupted"], {"signal": int(signal.SIGTERM)})
            self.assertEqual(rec["exit_code"], 7)
            self.assertEqual(br.compare([rec])[0]["interrupted"], True)
            self.assertFalse(list(d.glob("*.tmp")))


if __name__ == "__main__":
    unittest.main()
