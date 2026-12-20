#!/usr/bin/env python3
"""Budgeted job scratch folders (scripts/scratch.py) and the streamed mix measurement (audio_qa.measure_mix).
Synthetic files and signals only; nothing outside temporary folders.

    python3 tests/test_scratch.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(SKILL / "tests"))
from fe_testkit import ModuleEnv  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="s87-scratch-test-"))
HOME = TMP / "home"
HOME.mkdir()
ROOT = TMP / "jobs"
ENV = ModuleEnv(FILM_EDITOR_HOME=HOME, FILM_EDITOR_STORAGE_POLICY=None, SPLICE87_SCRATCH_ROOT=ROOT)
ENV.install(globals())
import scratch as SC  # noqa: E402
import storage as S  # noqa: E402
import audio_qa as Q  # noqa: E402

MB = 1024 * 1024


def healthy(path):
    return {"total_gb": 460.0, "free_gb": 200.0, "used_gb": 260.0, "device": 1}


def tight(path):       # below the reserve (restricted < 40), above the OS floor (30) with a 2 GiB budget
    return {"total_gb": 460.0, "free_gb": 36.0, "used_gb": 424.0, "device": 1}


def write(path, n):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes(b"\0" * n)


class JobDirs(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(S, "disk", healthy)
        p.start()
        self.addCleanup(p.stop)
        shutil.rmtree(ROOT, ignore_errors=True)

    def test_root_from_env_policy_and_default(self):
        self.assertEqual(SC.scratch_root(), ROOT)
        with mock.patch.dict(os.environ, {"SPLICE87_SCRATCH_ROOT": ""}):
            self.assertEqual(SC.scratch_root({"job_scratch_root": str(TMP / "pol")}), TMP / "pol")
            self.assertEqual(SC.scratch_root({}), Path(tempfile.gettempdir()) / "splice87-jobs")
            (HOME / "storage-policy.json").write_text(json.dumps({"job_scratch_root": str(TMP / "cfg")}))
            try:
                self.assertEqual(SC.scratch_root(), TMP / "cfg")
            finally:
                (HOME / "storage-policy.json").unlink()

    def test_removed_on_exit_and_peak_reported(self):
        with SC.job_dir("sim", budget_gib=0.01, quiet=True) as d:
            self.assertTrue(Path(d.path).is_dir())
            self.assertEqual(Path(d.path).parent, ROOT)
            write(d / "a.bin", 3 * MB)
            d.check()
            os.remove(d / "a.bin")
            write(d / "b.bin", 1 * MB)
        self.assertFalse(Path(d.path).exists())
        self.assertGreaterEqual(d.peak_bytes, 3 * MB)

    def test_removed_on_exception(self):
        with self.assertRaises(RuntimeError):
            with SC.job_dir("boom", quiet=True) as d:
                write(d / "x.bin", 1000)
                raise RuntimeError("step failed")
        self.assertFalse(Path(d.path).exists())

    def test_disconnect_and_replacement_does_not_remove_another_job_folder(self):
        with SC.job_dir("disconnect", quiet=True) as d:
            original = d.path.with_name("detached-job")
            d.path.rename(original)
            with self.assertRaises(S.StorageRefused):
                d.check()
            original.rename(d.path)
            self.assertGreaterEqual(d.check(), 0)
            d.path.rename(original)
            write(d.path / "unrelated", 8)
            with self.assertRaises(S.StorageRefused):
                d.check()
        self.assertTrue((d.path / "unrelated").is_file())

    def test_drive_path_replacement_during_gate_does_not_create_a_standin(self):
        media = ROOT / "drive"
        media.mkdir(parents=True)
        detached = ROOT / "detached"

        def detach(*_args, **_kwargs):
            media.rename(detached)
            media.mkdir()
            return {"tier": "external"}

        with mock.patch.object(S, "gate", side_effect=detach):
            with self.assertRaises(S.StorageRefused):
                with SC.job_dir("disconnect-before-create", root=media / "previews", quiet=True):
                    self.fail("job accepted the replacement path")
        self.assertFalse((media / "previews").exists())

    def test_io_limit_is_shared_by_scratch_jobs_on_the_same_device(self):
        with SC.job_dir("first", quiet=True, io_limit=1):
            with self.assertRaisesRegex(S.StorageRefused, "already has"):
                with SC.job_dir("second", root=ROOT / "another", quiet=True, io_limit=1):
                    self.fail("same device accepted another I/O job")
        with SC.job_dir("after-release", quiet=True, io_limit=1) as d:
            self.assertTrue(d.path.is_dir())

    def test_budget_refuses_past_the_limit(self):
        with self.assertRaises(SC.BudgetExceeded):
            with SC.job_dir("sim", budget_gib=2 * MB / SC.GIB, quiet=True) as d:
                write(d / "a.bin", 1 * MB)
                d.check()
                self.assertRaises(SC.BudgetExceeded, d.check, 2 * MB)      # the next write would not fit
                write(d / "b.bin", 2 * MB)
                d.check()
        self.assertFalse(Path(d.path).exists())

    def test_keep(self):
        with SC.job_dir("kept", keep=True, quiet=True) as d:
            write(d / "a.bin", 10)
        self.assertTrue((Path(d.path) / "a.bin").exists())
        shutil.rmtree(d.path)

    def test_storage_gate_runs_first(self):
        with mock.patch.object(S, "disk", tight):
            with self.assertRaises(S.StorageRefused):
                with SC.job_dir("sim", quiet=True):
                    self.fail("must not run")
            self.assertFalse(ROOT.exists() and any(ROOT.iterdir()))
            with SC.job_dir("sim", override=True, quiet=True) as d:     # the director's explicit word
                self.assertTrue(Path(d.path).is_dir())

    def test_report_is_read_only(self):
        harness = TMP / "harness"
        write(harness / "claude-501" / "proj" / "sess1" / "scratchpad" / "big.wav", 3 * MB)
        write(harness / "claude-501" / "proj" / "sess2" / "scratchpad" / "small.wav", 1 * MB)
        pattern = str(harness / "claude-*" / "**" / "scratchpad")
        with SC.job_dir("live", quiet=True, keep=True) as d:
            write(d / "a.bin", 2 * MB)
        orphan = ROOT / "dead-1"
        write(orphan / "x.bin", 1 * MB)
        (orphan / SC.MARKER).write_text(json.dumps({"name": "dead", "pid": 999999999, "keep": False}))
        r = SC.report(pattern=pattern)
        self.assertEqual([Path(h["path"]).parent.name for h in r["harness"]], ["sess1", "sess2"])
        self.assertEqual(r["harness_bytes"], 4 * MB)
        self.assertEqual({j["orphan"] for j in r["jobs"] if j["name"] == "dead"}, {True})
        self.assertEqual({j["orphan"] for j in r["jobs"] if j["name"] == "live"}, {False})
        line = SC.summary_line(pattern=pattern)
        self.assertIn("largest harness scratch 0.00 GiB", line)
        self.assertIn("sess1", line)
        self.assertIn("1 orphaned", line)
        self.assertTrue((harness / "claude-501" / "proj" / "sess1" / "scratchpad" / "big.wav").exists())
        self.assertTrue(orphan.exists())
        self.assertIn("no harness scratch folders", SC.summary_line(pattern=str(TMP / "none" / "*")))

    def test_run_cli(self):
        env = dict(os.environ, SPLICE87_SCRATCH_ROOT=str(ROOT))
        py = ("import os, tempfile; "
              "assert tempfile.gettempdir() == os.environ['SPLICE87_JOB_DIR']; "
              "open(os.path.join(tempfile.gettempdir(), 'f'), 'wb').write(b'0' * %d)")
        ok = subprocess.run([sys.executable, str(SKILL / "scripts" / "scratch.py"), "run", "--name", "ok",
                             "--budget-gib", "0.01", "--storage-override", "--", sys.executable, "-c", py % 1000],
                            capture_output=True, text=True, env=env)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("peak", ok.stderr)
        over = subprocess.run([sys.executable, str(SKILL / "scripts" / "scratch.py"), "run", "--name", "over",
                               "--budget-gib", str(1 * MB / SC.GIB), "--poll", "0.2", "--storage-override", "--",
                               sys.executable, "-c", py % (3 * MB)], capture_output=True, text=True, env=env)
        self.assertEqual(over.returncode, 3, over.stderr)
        self.assertIn("over its", over.stderr)
        self.assertEqual([p for p in ROOT.iterdir()] if ROOT.exists() else [], [])


class ScratchThroughTheBroker(unittest.TestCase):
    """`scratch.py run` reserves CPU and memory host-wide first (resource_broker.py): a running job with the same
    key is refused, a busy host defers it (bounded), workers are granted and substituted."""

    def run_cli(self, *args, env=None):
        e = dict(os.environ, SPLICE87_SCRATCH_ROOT=str(ROOT), **(env or {}))
        return subprocess.run([sys.executable, str(SKILL / "scripts" / "scratch.py"), "run", *args],
                              capture_output=True, text=True, env=e, timeout=120)

    def test_duplicate_busy_and_workers(self):
        import resource_broker as RB
        holder = subprocess.Popen(["sleep", "30"])
        self.addCleanup(lambda: (holder.kill(), holder.wait()))
        for _ in range(50):
            if holder.pid in RB.process_table():
                break
            time.sleep(0.05)
        g = RB.Broker().reserve("scratch:film-render", "heavy", 1, 1, owner="the other session", pid=holder.pid)
        self.addCleanup(lambda: RB.Broker().release(g.id))
        dup = self.run_cli("--name", "film-render", "--budget-gib", "0.01", "--storage-override", "--", "true")
        self.assertEqual(dup.returncode, 76, dup.stderr)
        self.assertIn("the other session", dup.stderr)
        fake = TMP / "busy-host.json"
        fake.write_text(json.dumps({"pressure": 2}))
        busy = self.run_cli("--name", "other", "--wait-max", "0", "--budget-gib", "0.01", "--storage-override",
                            "--", "true", env={"RESOURCE_BROKER_FAKE_HOST": str(fake)})
        self.assertEqual(busy.returncode, 75, busy.stderr)
        ok = self.run_cli("--name", "pool", "--cores", "0", "--workers-max", "8", "--per-worker-mem-gb", "0.5",
                          "--budget-gib", "0.01", "--storage-override", "--", "sh", "-c",
                          'test "{workers}" = "$RESOURCE_BROKER_WORKERS" && test "{workers}" -ge 1')
        self.assertEqual(ok.returncode, 0, ok.stderr)


class ConfiguredScratchRoot(unittest.TestCase):
    """A scratch root configured in storage-roots.json (role scratch) or the policy's job_scratch_root is used, and
    when its drive is missing the job is refused: never a silent fall back to $TMPDIR on the internal disk."""

    def setUp(self):
        p = mock.patch.object(S, "disk", healthy)
        p.start()
        self.addCleanup(p.stop)
        self.base = Path(tempfile.mkdtemp(prefix="cfg-", dir=TMP))
        self.vols = self.base / "Volumes"
        self.vols.mkdir()
        self.roots_file = HOME / "storage-roots.json"
        env = mock.patch.dict(os.environ, {"SPLICE87_SCRATCH_ROOT": "", "SPLICE87_VOLUMES_DIR": str(self.vols)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("SPLICE87_STORAGE_ROOTS", None)
        self.addCleanup(lambda: self.roots_file.unlink(missing_ok=True))
        self.addCleanup(lambda: (HOME / "storage-policy.json").unlink(missing_ok=True))

    def configure(self, path, kind="internal", role="scratch"):
        self.roots_file.write_text(json.dumps({"roots": [{"name": "scratch", "path": str(path), "kind": kind,
                                                          "role": role}]}))

    def test_the_scratch_role_root_is_used(self):
        root = self.base / "drive" / "Scratch"
        root.mkdir(parents=True)
        self.configure(root)
        c = SC.scratch_choice()
        self.assertEqual((c["path"], c["source"]), (root, "storage-roots"))
        with SC.job_dir("sim", quiet=True) as d:
            self.assertEqual(Path(d.path).parent, root)

    def test_an_active_root_alone_does_not_become_scratch(self):
        root = self.base / "Productions"
        root.mkdir()
        self.configure(root, role="active-productions")
        self.assertEqual(SC.scratch_choice()["source"], "default")

    def test_an_explicit_unmounted_volume_refuses(self):
        standin = self.vols / "Detached" / "Jobs"
        standin.mkdir(parents=True)
        with self.assertRaisesRegex(S.StorageRefused, "not mounted"):
            with SC.job_dir("stand-in", root=standin, override=True):
                self.fail("job used an internal stand-in")
        self.assertEqual(list(standin.iterdir()), [])

    def test_a_child_symlink_cannot_escape_the_mounted_volume(self):
        mount = self.vols / "Drive"
        mount.mkdir()
        link = mount / "Jobs"
        link.symlink_to(self.base)
        with mock.patch.object(os.path, "ismount", return_value=True):
            self.assertIn("leaves its mounted volume", SC.scratch_problems({
                "path": link, "source": "explicit", "root": None})[0])

    def test_a_missing_scratch_drive_refuses_instead_of_falling_back(self):
        root = self.base / "Gone Drive" / "Scratch"
        self.configure(root, kind="external")
        before = sorted(Path(tempfile.gettempdir()).glob("splice87-jobs/gone-*"))
        with self.assertRaisesRegex(S.StorageRefused, r"(?s)scratch root .*unavailable.*never falls back"):
            with SC.job_dir("gone", quiet=True):
                self.fail("job ran without its scratch drive")
        self.assertFalse(root.exists())
        self.assertEqual(sorted(Path(tempfile.gettempdir()).glob("splice87-jobs/gone-*")), before)
        rc = subprocess.run([sys.executable, str(SKILL / "scripts" / "scratch.py"), "root"], capture_output=True,
                            text=True, env=dict(os.environ))
        self.assertEqual(rc.returncode, 2, rc.stderr)
        self.assertIn("UNAVAILABLE", rc.stderr)

    def test_a_policy_scratch_root_on_an_unmounted_volume_is_refused(self):
        stray = self.vols / "Scratch Disk"
        stray.mkdir()                                   # a plain folder where the drive used to mount
        (HOME / "storage-policy.json").write_text(json.dumps({"job_scratch_root": str(stray / "jobs")}))
        c = SC.scratch_choice()
        self.assertEqual(c["source"], "storage-policy")
        with self.assertRaisesRegex(S.StorageRefused, "not mounted"):
            with SC.job_dir("stray", quiet=True):
                self.fail("job wrote to a stand-in folder")
        self.assertFalse((stray / "jobs").exists())

    def test_without_configuration_the_tmpdir_default_stays(self):
        c = SC.scratch_choice({})
        self.assertEqual((c["path"], c["source"]), (Path(tempfile.gettempdir()) / "splice87-jobs", "default"))
        self.assertEqual(SC.scratch_problems(c), [])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class StreamedMix(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = Path(tempfile.mkdtemp(prefix="s87-mix-", dir=TMP))
        def gen(name, src, dur):
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", src, "-t", str(dur),
                            "-c:a", "pcm_s16le", str(cls.d / name)], check=True)
            return str(cls.d / name)
        cls.voice = gen("voice.wav", "anoisesrc=c=pink:a=0.2:r=48000:s=5,pan=stereo|c0=c0|c1=c0", 8)
        cls.music = gen("music.wav", "sine=f=220:r=48000,volume=0.5,pan=stereo|c0=c0|c1=c0", 6)

    def listing(self):
        return sorted(p.name for p in self.d.rglob("*"))

    def test_matches_a_rendered_mix_and_writes_nothing(self):
        src = [{"path": self.voice, "gain_db": -3}, {"path": self.music, "gain_db": -10, "offset_s": 1.5}]
        before = self.listing()
        r = Q.measure_mix(src)
        self.assertEqual(self.listing(), before)
        self.assertEqual(r["stems"], [])
        # reference: render the same graph to a file, then measure it the usual way
        graph = Q.mix_filtergraph(src)[0].replace(",ebur128=peak=true[out]", "[out]")
        ref = self.d / "ref.wav"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", self.voice, "-i", self.music,
                        "-filter_complex", graph, "-map", "[out]", "-c:a", "pcm_f32le", str(ref)], check=True)
        e = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", str(ref), "-af", "ebur128=peak=true",
                            "-f", "null", "-"], capture_output=True, text=True).stderr
        want = Q.parse_ebur128_summary(e)
        ref.unlink()
        self.assertAlmostEqual(r["I"], want["I"], delta=0.11)
        self.assertAlmostEqual(r["TP"], want["TP"], delta=0.11)
        self.assertAlmostEqual(r["LRA"], want["LRA"], delta=0.11)

    def test_gain_offset_and_limiter(self):
        base = Q.measure_mix([{"path": self.voice}])
        up = Q.measure_mix([{"path": self.voice, "gain_db": 6}])
        self.assertAlmostEqual(up["I"] - base["I"], 6.0, delta=0.15)
        lim = Q.measure_mix([{"path": self.voice, "gain_db": 6}], master={"limit_db": -18})
        self.assertLess(lim["TP"], up["TP"] - 1.0)
        # the voice and the delayed music: offset changes the overlap, so the loudness changes
        a = Q.measure_mix([{"path": self.voice}, {"path": self.music, "offset_s": 0}])
        b = Q.measure_mix([{"path": self.voice}, {"path": self.music, "offset_s": 4}])
        self.assertNotAlmostEqual(a["I"], b["I"], delta=0.05)
        self.assertRaises(ValueError, Q.measure_mix, [{"path": self.voice, "offset_s": -1}])
        self.assertRaises(FileNotFoundError, Q.measure_mix, [{"path": str(self.d / "missing.wav")}])

    def test_keep_stems_writes_16_bit_flac(self):
        out = self.d / "kept"
        r = Q.measure_mix([{"path": self.voice, "label": "DIA"}, {"path": self.music, "label": "MUS"}], keep_stems=out)
        self.assertEqual(sorted(Path(p).name for p in r["stems"]), ["mix.flac", "stem-01-DIA.flac", "stem-02-MUS.flac"])
        for p in r["stems"]:
            info = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,sample_fmt,channels",
                                   "-of", "csv=p=0", p], capture_output=True, text=True).stdout.strip()
            self.assertEqual(info, "flac,s16,2")
        plain = Q.measure_mix([{"path": self.voice}, {"path": self.music}])
        self.assertAlmostEqual(r["I"], plain["I"], delta=0.05)
        shutil.rmtree(out)

    def test_cli_variants(self):
        spec = self.d / "variants.json"
        spec.write_text(json.dumps({"variants": [
            {"name": "quiet", "sources": [{"path": "voice.wav", "gain_db": -6}]},
            {"name": "loud", "sources": [{"path": "voice.wav"}, {"path": "music.wav", "offset_s": 1}],
             "master": {"limit_db": -2}}]}))
        before = self.listing()
        p = subprocess.run([sys.executable, str(SKILL / "scripts" / "audio_qa.py"), "mix", "--spec", str(spec), "--json"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        res = json.loads(p.stdout)
        self.assertEqual([r["name"] for r in res], ["quiet", "loud"])
        self.assertLess(res[0]["I"], res[1]["I"])
        self.assertEqual(self.listing(), before)
        p = subprocess.run([sys.executable, str(SKILL / "scripts" / "audio_qa.py"), "mix", "--source", self.voice,
                            "--gain", "-3", "--source", self.music, "--offset", "2", "--limit", "-12"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertRegex(p.stdout, r"mix: I -?[\d.]+ LUFS, LRA [\d.]+ LU, TP -?[\d.]+ dBTP \(2 sources; nothing written\)")
        p = subprocess.run([sys.executable, str(SKILL / "scripts" / "audio_qa.py"), "mix", "--gain", "-3"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)
        self.assertIn("must follow a --source", p.stderr)


def tearDownModule():
    ENV.restore()
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    ENV.apply()
    unittest.main(verbosity=1)


class RunProcessHandling(unittest.TestCase):
    """Review regressions: the whole process tree stops, signals still clean up, exit codes stay distinguishable."""

    def run_scratch(self, root, *args, signal_after=None):
        import subprocess as sp, signal as sg, time as tm
        cmd = [sys.executable, str(Path(__file__).resolve().parents[1] / 'scripts' / 'scratch.py'), 'run', '--root', str(root),
               '--poll', '0.2'] + list(args)
        env = dict(os.environ, SPLICE87_STORAGE_POLICY='', FILM_EDITOR_STORAGE_POLICY='')
        p = sp.Popen(cmd, env=env, stdout=sp.PIPE, stderr=sp.PIPE, text=True)
        if signal_after:
            tm.sleep(signal_after)
            p.send_signal(sg.SIGTERM)
        out, err = p.communicate(timeout=60)
        return p.returncode, err

    def test_budget_overflow_stops_grandchildren(self):
        import tempfile, subprocess as sp, time as tm
        with tempfile.TemporaryDirectory() as d:
            marker = 'sleep 313'
            rc, _ = self.run_scratch(d, '--name', 't', '--budget-gib', '0.0001', '--storage-override', '--',
                                     'sh', '-c', 'sleep 313 & head -c 400000 /dev/zero > "$SPLICE87_JOB_DIR/f"; sleep 20')
            self.assertEqual(rc, 3)
            tm.sleep(0.5)
            alive = sp.run(['pgrep', '-f', marker], capture_output=True, text=True).stdout.strip()
            self.assertEqual(alive, '', 'a grandchild outlived the budget stop')
            self.assertEqual(list(Path(d).iterdir()), [])

    def test_sigterm_removes_the_folder_and_stops_the_command(self):
        import tempfile, subprocess as sp
        with tempfile.TemporaryDirectory() as d:
            rc, err = self.run_scratch(d, '--name', 't', '--storage-override', '--', 'sh', '-c',
                                       'echo x > "$SPLICE87_JOB_DIR/f"; sleep 314', signal_after=1.5)
            self.assertEqual(rc, 128 + 15)
            self.assertEqual(list(Path(d).iterdir()), [])
            self.assertEqual(sp.run(['pgrep', '-f', 'sleep 314'], capture_output=True, text=True).stdout.strip(), '')

    def test_child_exit_code_passes_through_and_signal_death_is_128_plus_n(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.run_scratch(d, '--name', 't', '--storage-override', '--', 'sh', '-c', 'exit 7')[0], 7)
            self.assertEqual(self.run_scratch(d, '--name', 't', '--storage-override', '--', 'sh', '-c', 'kill -9 $$')[0], 128 + 9)


class HarnessScratchGlob(unittest.TestCase):
    def test_default_glob_matches_the_real_harness_layout(self):
        import fnmatch
        real = "/private/tmp/claude-501/-Users-someone-Workspace-project/0123abcd-session/scratchpad"
        self.assertTrue(fnmatch.fnmatch(real, SC.HARNESS_SCRATCH_GLOB))
        self.assertNotIn("**", SC.HARNESS_SCRATCH_GLOB)        # never a recursive walk of every session's files
