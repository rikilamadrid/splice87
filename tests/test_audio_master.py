#!/usr/bin/env python3
"""Final audio master (scripts/audio_master.py) on synthetic ffmpeg fixtures, and its wiring into
independent_build.py build --render --master. Every number checked here is measured from the files."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import audio_master as am  # noqa: E402
import fe_testkit  # noqa: E402
import independent_build as ib  # noqa: E402

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def make(path, audio, seconds=6, channels="stereo", video=True):
    """A small H.264 + AAC file: testsrc2 picture and the lavfi audio graph given."""
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    if video:
        cmd += ["-f", "lavfi", "-i", f"testsrc2=s=160x90:r=25:d={seconds}"]
    cmd += ["-f", "lavfi", "-i", audio]
    ai = 1 if video else 0
    pan = {"stereo": "pan=stereo|c0=c0|c1=c0", "mono": "pan=mono|c0=c0",
           "5.1": "pan=5.1|c0=c0|c1=c0|c2=c0|c3=c0|c4=c0|c5=c0"}[channels]
    cmd += ["-filter_complex", f"[{ai}]{pan}[a]"] + (["-map", "0:v"] if video else []) + ["-map", "[a]"]
    if video:
        cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-g", "25"]
    cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-t", str(seconds), str(path)]
    subprocess.run(cmd, check=True)
    return path


def video_framemd5(path):
    """Per-packet hashes of the video stream only, copied (never decoded)."""
    out = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:v", "-c", "copy",
                          "-f", "framemd5", "-"], capture_output=True, text=True, check=True).stdout
    return [ln.split(",")[-1].strip() for ln in out.splitlines() if ln and not ln.startswith("#")]


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not installed")
class AudioMaster(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = cls.dir = Path(cls.tmp.name)
        # quiet mix: pink noise well below the target, plenty of headroom
        cls.quiet = make(d / "quiet.mp4", "anoisesrc=d=6:c=pink:a=0.04:r=48000:seed=3,"
                                          "volume=1.0")
        # a quiet bed with one loud passage: the full gain would push true peak over -2 dBTP
        cls.hot = make(d / "hot.mp4", "anoisesrc=d=8:c=pink:a=0.08:r=48000:seed=7,"
                                      "volume='if(between(t,3,4.5),5,1)':eval=frame", seconds=8)
        cls.silent = make(d / "silent.mp4", "anullsrc=r=48000:cl=mono", seconds=3)
        cls.mono = make(d / "mono.mp4", "sine=f=330:sample_rate=48000:d=5,volume=-26dB", seconds=5,
                        channels="mono")
        cls.surround = make(d / "surround.mp4", "sine=f=330:sample_rate=48000:d=3,volume=-20dB", seconds=3,
                            channels="5.1")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def out(self, name):
        return self.dir / name

    def test_quiet_mix_reaches_the_target_measured_and_video_is_bit_exact(self):
        out = self.out("quiet.master.mp4")
        code, rec = am.master(self.quiet, out, destination="youtube", with_advice=False)
        self.assertEqual(code, 0, rec["problems"])
        self.assertEqual(rec["status"], "mastered")
        before = rec["before"]["loudness"]["integrated_lufs"]
        self.assertLess(before, -21)                                          # the fixture is quiet
        after = am.measure(out)["loudness"]                                   # measured again, independently
        self.assertAlmostEqual(after["integrated_lufs"], -16.5, delta=0.5)
        self.assertEqual(rec["result"]["integrated_lufs"], after["integrated_lufs"])   # record = measured numbers
        self.assertLessEqual(after["true_peak_dbtp"], -2.0)
        self.assertAlmostEqual(after["lra_lu"], rec["before"]["loudness"]["lra_lu"], delta=1.0)
        self.assertEqual(video_framemd5(out), video_framemd5(self.quiet))
        self.assertTrue(rec["checks"]["video_bit_exact"])
        self.assertLessEqual(abs(rec["checks"]["audio_duration_change_s"]), am.AAC_FRAME_S + 1e-3)
        written = json.loads(out.with_suffix(".master.json").read_text())
        for key in ("input", "before", "parameters", "rounds", "after", "output", "tools"):
            self.assertIn(key, written)
        self.assertEqual(written["input"]["sha256"], am.sha256(self.quiet))
        self.assertEqual(written["output"]["sha256"], am.sha256(out))
        self.assertIn("ffmpeg", written["tools"]["ffmpeg"])
        self.assertIn("-c:v", written["rounds"][-1]["command"])
        self.assertIn("Nobody has listened", written["note"])
        self.assertNotIn("listened to", json.dumps(written).lower())
        self.assertTrue(self.quiet.is_file())                                 # the input is kept

    def test_true_peak_limits_the_gain_and_the_shortfall_is_reported_without_a_limiter(self):
        out = self.out("hot.master.mp4")
        code, rec = am.master(self.hot, out, destination="youtube", with_advice=True)
        self.assertEqual(code, 6)                                             # delivered, outside the range
        self.assertEqual(rec["status"], "mastered-outside-target")
        self.assertTrue(out.is_file())
        self.assertEqual(rec["parameters"]["limited_by"], "true peak")
        self.assertNotIn("alimiter", rec["rounds"][-1]["filter"])
        after = am.measure(out)["loudness"]
        self.assertLessEqual(after["true_peak_dbtp"], -2.0)
        self.assertLess(after["integrated_lufs"], -17.0)
        self.assertGreater(rec["result"]["shortfall_lu"], 0.5)
        self.assertTrue(any("short by" in p for p in rec["problems"]))
        self.assertTrue(rec["advice"]["true_peak_blockers"])                  # the peaks that block, by time
        self.assertTrue(any(3.0 <= b["t"] <= 5.0 for b in rec["advice"]["true_peak_blockers"]))
        self.assertIn("gain_db", " ".join(rec["advice"]["advice"]))

    def test_the_opt_in_limiter_is_reported_and_keeps_the_loudness_range(self):
        out = self.out("hot.limited.mp4")
        code, rec = am.master(self.hot, out, destination="youtube", limiter=True, with_advice=False)
        self.assertEqual(code, 0, rec["problems"])
        self.assertIn("alimiter", rec["rounds"][-1]["filter"])
        self.assertIn("limiter", rec)
        self.assertLessEqual(abs(rec["limiter"]["lra_change_lu"]), 1.0)
        after = am.measure(out)["loudness"]
        self.assertLessEqual(after["true_peak_dbtp"], -2.0)
        self.assertGreaterEqual(after["integrated_lufs"], -17.05)
        self.assertEqual(video_framemd5(out), video_framemd5(self.hot))

    def test_reported_codec_overshoot_retries_and_verifies_the_encoded_master(self):
        out = self.out("hot.codec-overshoot.mp4")
        measure = am.measure
        encoded = []

        def observe(path, *args, **kwargs):
            result = measure(path, *args, **kwargs)
            if Path(path).stem.endswith(".part"):
                encoded.append(path)
                if len(encoded) <= 2:           # persistent overshoot, as in the Linux hosted fixture
                    result["loudness"]["true_peak_dbtp"] = -1.9
            return result

        with patch.object(am, "measure", side_effect=observe):
            code, rec = am.master(self.hot, out, destination="youtube", limiter=True, with_advice=False)
        self.assertEqual(code, 0, rec["problems"])
        self.assertGreaterEqual(len(rec["rounds"]), 3)
        self.assertLess(rec["limiter"]["limit_dbtp"], rec["rounds"][0]["limiter_at_dbtp"])
        self.assertEqual(rec["limiter"]["limit_dbtp"], rec["rounds"][-1]["limiter_at_dbtp"])
        baseline = rec["before"]["loudness"]["integrated_lufs"] + rec["rounds"][-1]["gain_db"]
        self.assertEqual(rec["limiter"]["integrated_vs_gain_only_lu"],
                         round(rec["after"]["loudness"]["integrated_lufs"] - baseline, 2))
        self.assertLessEqual(measure(out)["loudness"]["true_peak_dbtp"], -2.0)
        self.assertTrue(rec["checks"]["video_bit_exact"])

    def test_a_limiter_that_moves_the_loudness_range_is_rejected(self):
        out = self.out("hot.rejected-limit.mp4")
        code, rec = am.master(self.hot, out, destination="youtube", limiter=True, lra_tol=0.05, with_advice=False)
        self.assertEqual(code, 1)
        self.assertEqual(rec["status"], "rejected")
        self.assertFalse(out.exists())
        self.assertTrue(Path(rec["rejected_file"]).is_file())

    def test_digital_silence_is_refused_and_nothing_is_encoded(self):
        out = self.out("silent.master.mp4")
        code, rec = am.master(self.silent, out, destination="reel", with_advice=False)
        self.assertEqual(code, 3)
        self.assertEqual(rec["status"], "refused")
        self.assertIn("silent", rec["problems"][-1])
        self.assertFalse(out.exists())
        self.assertEqual(rec["rounds"], [])
        self.assertTrue(out.with_suffix(".master.json").is_file())

    def test_mono_is_flagged_and_delivered_as_stereo_or_refused_when_stereo_is_required(self):
        code, rec = am.master(self.mono, self.out("mono.master.mp4"), destination="reel", with_advice=False)
        self.assertEqual(code, 0, rec["problems"])
        self.assertTrue(any("mono input" in n for n in rec["notes"]))
        self.assertEqual(rec["checks"]["channels"], 2)
        self.assertAlmostEqual(rec["result"]["integrated_lufs"], -16.0, delta=0.5)
        code, rec = am.master(self.mono, self.out("mono.strict.mp4"), destination="reel", require_stereo=True,
                              with_advice=False)
        self.assertEqual(code, 3)

    def test_more_than_two_channels_and_an_existing_output_are_refused(self):
        code, rec = am.master(self.surround, self.out("surround.master.mp4"), with_advice=False)
        self.assertEqual(code, 3)
        self.assertIn("expected stereo or mono", rec["problems"][-1])
        taken = self.out("taken.mp4")
        taken.write_bytes(b"x")
        code, rec = am.master(self.quiet, taken, with_advice=False)
        self.assertEqual(code, 3)
        self.assertEqual(taken.read_bytes(), b"x")                           # never overwritten

    def test_custom_target_and_ceiling_override_the_destination(self):
        t, lo, hi, tp, _ = am.resolve_target("youtube", -20.0, -3.0)
        self.assertEqual((t, lo, hi, tp), (-20.0, -21.0, -19.0, -3.0))
        self.assertEqual(am.resolve_target("reel")[:4], (-16.0, -17.0, -15.0, -2.0))
        self.assertEqual(am.resolve_target(None)[:4], (-16.0, -17.0, -15.0, -2.0))
        gain, wanted, why = am.plan_gain({"integrated_lufs": -30.0, "true_peak_dbtp": -6.0}, -16.0, -2.0, 0.2)
        self.assertEqual((gain, wanted, why), (3.8, 14.0, "true peak"))

    def test_requested_short_term_ceiling_limits_gain_and_is_measured_after_encode(self):
        out = self.out("quiet.short-term.mp4")
        code, rec = am.master(self.quiet, out, target=-16.0, short_term_max=-19.0, with_advice=False)
        self.assertEqual(code, 6, rec["problems"])
        self.assertEqual(rec["parameters"]["limited_by"], "short-term loudness")
        self.assertEqual(rec["parameters"]["short_term_ceiling_lufs"], -19.0)
        self.assertNotIn("alimiter", rec["rounds"][-1]["filter"])
        after = am.measure(out)["loudness"]
        self.assertLessEqual(after["short_term_max_lufs"], -19.0)
        self.assertEqual(after["short_term_max_lufs"], rec["result"]["short_term_max_lufs"])
        self.assertGreater(rec["result"]["shortfall_lu"], 0.5)
        self.assertEqual(video_framemd5(out), video_framemd5(self.quiet))

    def test_short_term_measurement_retains_precision_at_a_ceiling(self):
        def probe_series(command, *args, **kwargs):
            filter_chain = command[command.index("-af") + 1]
            metadata = filter_chain.split(":file=", 1)[1].split(",astats", 1)[0]
            Path(metadata).write_text("lavfi.r128.S=-18.999\n")
            return 0, "", ""

        with patch.object(am, "run", side_effect=probe_series), \
                patch.object(am, "parse_ebur128_summary", return_value={"I": -19.0, "LRA": 0.1, "TP": -4.0}):
            measured = am.loudness(self.quiet)
        self.assertEqual(measured["short_term_max_lufs"], -18.999)
        self.assertGreater(measured["short_term_max_lufs"], -19.0)

    def test_persistent_measured_short_term_overshoot_is_not_delivered(self):
        out = self.out("quiet.short-overshoot.mp4")
        measure = am.measure

        def observe(path, *args, **kwargs):
            result = measure(path, *args, **kwargs)
            if Path(path).stem.endswith(".part"):
                result["loudness"]["short_term_max_lufs"] = -18.999
            return result

        with patch.object(am, "measure", side_effect=observe):
            code, rec = am.master(self.quiet, out, target=-16.0, short_term_max=-19.0, rounds=2, with_advice=False)
        self.assertEqual(code, 1, rec["problems"])
        self.assertEqual(len(rec["rounds"]), 2)
        self.assertLess(rec["rounds"][1]["gain_db"], rec["rounds"][0]["gain_db"])
        self.assertIn("exceeds", rec["problems"][-1])
        self.assertFalse(out.exists())

    def test_final_round_does_not_report_an_unapplied_short_term_gain_cap(self):
        target = -16.0
        measure = am.measure
        before = measure(self.quiet)["loudness"]
        wanted = target - before["integrated_lufs"]
        ceiling = before["short_term_max_lufs"] + wanted + 0.4

        def observe(path, *args, **kwargs):
            result = measure(path, *args, **kwargs)
            if Path(path).stem.endswith(".part"):
                result["loudness"].update(integrated_lufs=-17.8, short_term_max_lufs=ceiling - 0.1)
            return result

        out = self.out("quiet.final-short-term-round.mp4")
        with patch.object(am, "measure", side_effect=observe):
            code, rec = am.master(self.quiet, out, target=target, short_term_max=ceiling, rounds=1,
                                  with_advice=False)
        self.assertEqual(code, 6, rec["problems"])
        self.assertEqual(len(rec["rounds"]), 1)
        self.assertAlmostEqual(rec["parameters"]["gain_db"], wanted, places=2)
        self.assertIsNone(rec["parameters"]["limited_by"])

    def test_unmeasurable_short_term_ceiling_refuses_before_encode(self):
        short = make(self.out("too-short.mp4"), "sine=d=1", seconds=1)
        out = self.out("too-short.master.mp4")
        code, rec = am.master(short, out, short_term_max=-19.0, with_advice=False)
        self.assertEqual(code, 3, rec["problems"])
        self.assertIn("no measurable three-second", rec["problems"][-1])
        self.assertFalse(out.exists())
        self.assertEqual(rec["rounds"], [])

    def test_measure_reports_layout_peaks_and_av(self):
        m = am.measure(self.quiet)
        self.assertEqual(m["probe"]["audio"]["channels"], 2)
        for k in ("integrated_lufs", "lra_lu", "true_peak_dbtp", "short_term_max_lufs", "sample_peak_dbfs",
                  "clipped_samples"):
            self.assertIn(k, m["loudness"])
        self.assertIn("start_offset_s", m["probe"]["av"])


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not installed")
class BuildMasterWiring(unittest.TestCase):
    """independent_build.py build --render --master: melt mocked, the master step run for real."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        fe_testkit.authorise_for(self, self.home)      # the build holds a lease: pass its gates under any harness
        self.render_fixture = make(self.home / "fixture.mp4", "anoisesrc=d=4:c=pink:a=0.03:r=48000:seed=5",
                                   seconds=4)
        prod = {"name": "wired", "width": 160, "height": 90, "rate": {"numerator": 25, "denominator": 1},
                "tracks": [{"id": "V1", "kind": "video"}],
                "media": [{"id": "cam", "file": "s.mov", "kind": "video", "sha256": hashlib.sha256(b"").hexdigest()}],
                "clips": [{"id": "c", "track": "V1", "media": "cam", "start_frame": 0, "duration_frames": 100}]}
        (self.home / "p.json").write_text(json.dumps(prod))
        (self.home / "s.mov").touch()
        self.artifacts = self.home / "out"
        self.artifacts.mkdir()

    def build(self, *extra, backend="kdenlive-mlt"):
        real = ib.measured
        labels = []

        def fake(cmd, backend, label, folder, outputs=(), gate=None, version=None):
            labels.append((label, cmd))
            if label == "stage":
                (folder / "stage.json").write_text(json.dumps({"ok": True, "artifacts": [str(folder / "p.kdenlive")]}))
                return {"exit_code": 0}, folder / "stage.receipt.json"
            if label == "render":
                shutil.copy(self.render_fixture, outputs[0])
                return {"exit_code": 0}, folder / "render.receipt.json"
            return real(cmd, backend, label, folder, outputs=outputs, gate=gate, version=version)

        ok = {"ok": True, "measured": {}, "problems": []}
        with patch.object(ib, "negotiate", return_value={"ok": True, "warnings": [], "refused": []}), \
                patch.object(ib, "find_melt", return_value="/usr/bin/true"), \
                patch.object(ib, "melt_versions", return_value=("25.0", "7.30.0")), \
                patch.object(ib, "check_render", return_value=ok), \
                patch.object(ib, "measured", side_effect=fake):
            code = ib.main(["build", "--production", str(self.home / "p.json"), "--sources", str(self.home),
                            "--project", str(self.home), "--artifacts", str(self.artifacts), "--backend", backend,
                            "--conform", "off",      # these cases cover mastering; source conform has its own suite
                            *extra])
        return code, labels

    def result(self):
        return json.loads(next(self.artifacts.glob("*/*.result.json")).read_text())

    def test_master_runs_after_the_render_check_and_the_master_is_the_deliverable(self):
        code, labels = self.build("--render", "--master", "--destination", "youtube")
        self.assertEqual(code, 0)
        self.assertEqual([l for l, _ in labels], ["stage", "render", "master"])
        master_cmd = labels[-1][1]
        self.assertIn("--destination", master_cmd)
        self.assertEqual(master_cmd[master_cmd.index("--destination") + 1], "youtube")
        r = self.result()
        self.assertEqual(r["status"], "render-validated")
        audio = r["render"]["master_audio"]
        self.assertEqual(audio["status"], "mastered")
        self.assertTrue(audio["delivered"])
        self.assertTrue(audio["video_bit_exact"])
        self.assertAlmostEqual(audio["measured_after"]["integrated_lufs"], -16.5, delta=0.5)
        self.assertTrue(r["render"]["output"].endswith("wired-default.mp4"))
        self.assertTrue(r["render"]["unmastered"].endswith("wired-default.unmastered.mp4"))
        self.assertTrue(Path(r["render"]["unmastered"]).is_file())
        self.assertTrue(Path(r["render"]["output"]).is_file())
        self.assertTrue(Path(audio["record"]).is_file())
        self.assertTrue(any(p.endswith("master.receipt.json") for p in r["receipts"]))
        pointer = json.loads((self.home / ".film-editor" / "independent" / "wired-default.json").read_text())
        self.assertEqual(pointer["master_audio"], "mastered")

    def test_build_passes_its_short_term_ceiling_into_measured_mastering(self):
        code, labels = self.build("--render", "--master", "--short-term-max", "-19")
        self.assertEqual(code, 6)
        cmd = labels[-1][1]
        self.assertEqual(cmd[cmd.index("--short-term-max") + 1], "-19.0")
        master = self.result()["render"]["master_audio"]
        self.assertEqual(master["parameters"]["short_term_ceiling_lufs"], -19.0)
        self.assertLessEqual(master["measured_after"]["short_term_max_lufs"], -19.0)

    def test_build_refuses_a_short_term_ceiling_without_mastering_or_with_nan(self):
        for args in (("--render", "--short-term-max", "-19"), ("--render", "--master", "--short-term-max", "nan")):
            with self.subTest(args=args):
                code, labels = self.build(*args)
                self.assertEqual(code, 2)
                self.assertEqual(labels, [])

    def test_without_master_the_render_keeps_its_name(self):
        code, labels = self.build("--render")
        self.assertEqual(code, 0)
        self.assertEqual([l for l, _ in labels], ["stage", "render"])
        self.assertTrue(self.result()["render"]["output"].endswith("wired-default.mp4"))

    def test_master_refuses_proxies_fablecut_and_a_missing_render(self):
        code, labels = self.build("--render", "--master", "--proxies", str(self.home / "px"))
        self.assertEqual((code, labels), (3, []))
        code, labels = self.build("--render", "--master", backend="fablecut")
        self.assertEqual((code, labels), (3, []))
        code, labels = self.build("--master")
        self.assertEqual((code, labels), (2, []))
        code, labels = self.build("--render", "--destination", "reel")
        self.assertEqual((code, labels), (2, []))
        self.assertEqual(list(self.artifacts.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
