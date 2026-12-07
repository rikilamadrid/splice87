#!/usr/bin/env python3
"""scripts/audio_duck.py: voice regions from a dialogue stem, a deterministic gain envelope, its application and the
measured depth. Synthetic signals only (gated tones for the voice, steady tones for the bed), generated with ffmpeg.

    python3 tests/test_audio_duck.py
"""
import json
import math
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import audio_duck as ad  # noqa: E402

HAVE_FFMPEG = bool(shutil.which("ffmpeg"))
needs_ffmpeg = unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
DUR = 12.0
SPEECH = [(0.5, 2.0), (4.5, 6.0), (8.5, 10.0)]          # seconds, what the gated tone says
W = {}


def gen(name, expr, dur=DUR):
    p = W["dir"] / name
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"aevalsrc='{expr}':s=48000:d={dur}:c=stereo",
                    "-c:a", "pcm_s16le", str(p)], check=True)
    return p


def setUpModule():
    W["dir"] = Path(tempfile.mkdtemp(prefix="fe-duck-"))
    if HAVE_FFMPEG:
        gate = "+".join(f"between(t,{a},{b})" for a, b in SPEECH)
        W["dia"] = gen("dia.wav", f"0.3*sin(2*PI*220*t)*({gate})+0.002*(random(0)-0.5)|0.3*sin(2*PI*220*t)*({gate})+0.002*(random(1)-0.5)")
        W["mus"] = gen("mus.wav", "0.2*sin(2*PI*330*t)+0.1*sin(2*PI*440*t)|0.2*sin(2*PI*330*t)+0.1*sin(2*PI*440*t)")


def tearDownModule():
    shutil.rmtree(W.get("dir", ""), ignore_errors=True)


@needs_ffmpeg
class Regions(unittest.TestCase):
    def test_the_voice_is_found_within_a_frame_and_the_silence_between_is_left_out(self):
        regions, info = ad.find_regions(W["dia"])
        self.assertEqual(len(regions), 3)
        for (a, b), (ta, tb) in zip(regions, SPEECH):
            self.assertAlmostEqual(a, ta, delta=0.04)
            self.assertAlmostEqual(b, tb, delta=0.2)          # the hangover keeps the region on a little past the last sample
        self.assertLess(info["floor_db"], -40)

    def test_a_noise_bed_is_not_speech_and_a_short_click_is_dropped(self):
        levels = [-50.0] * 300 + [-20.0] * 8 + [-50.0] * 300 + [-20.0] * 100 + [-50.0] * 100
        regions, _ = ad.regions_from_levels(levels)
        self.assertEqual(len(regions), 1, "an 80 ms click is shorter than min_speech_s")
        self.assertAlmostEqual(regions[0][0], 6.08, delta=0.02)

    def test_close_phrases_join_into_one_region(self):
        levels = [-60.0] * 100 + [-20.0] * 100 + [-60.0] * 20 + [-20.0] * 100 + [-60.0] * 100
        regions, _ = ad.regions_from_levels(levels)
        self.assertEqual(len(regions), 1)


class Envelope(unittest.TestCase):
    def test_gain_is_down_before_the_first_syllable_and_back_up_after_the_release(self):
        env, dips = ad.build_envelope([[1.0, 2.0]], 5.0, depth_db=12, attack_s=0.2, release_s=0.5, hold_s=0.25)
        at = lambda t: 20 * math.log10(env[int(t * ad.SR)] / 32767)
        self.assertAlmostEqual(at(0.5), 0.0, places=2)
        self.assertAlmostEqual(at(1.0), -12.0, delta=0.1, msg="fully down when the voice starts")
        self.assertAlmostEqual(at(1.5), -12.0, delta=0.05)
        self.assertAlmostEqual(at(2.2), -12.0, delta=0.05, msg="the hold keeps it down after the last word")
        self.assertAlmostEqual(at(3.0), 0.0, delta=0.01)
        self.assertLess(at(0.9), -3.0)
        self.assertGreater(at(0.9), -12.0)
        self.assertEqual(dips, [[1.0, 2.25]])

    def test_ramps_are_monotonic_and_without_steps(self):
        env, _ = ad.build_envelope([[1.0, 2.0]], 4.0, 12, 0.2, 0.5, 0.0)
        a = [env[i] for i in range(int(0.75 * ad.SR), int(1.0 * ad.SR))]
        self.assertTrue(all(x >= y for x, y in zip(a, a[1:])), "the attack only goes down")
        self.assertLess(max(abs(x - y) for x, y in zip(env, env[1:])), 40, "no step larger than 40/32767 between samples")

    def test_regions_closer_than_the_ramps_merge_and_the_result_is_deterministic(self):
        e1, d1 = ad.build_envelope([[1.0, 2.0], [2.4, 3.0]], 5.0)
        self.assertEqual(len(d1), 1)
        e2, d2 = ad.build_envelope([[1.0, 2.0], [2.4, 3.0]], 5.0)
        self.assertEqual(list(e1), list(e2))

    def test_bad_arguments_are_refused(self):
        for kw in ({"attack_s": 0}, {"release_s": 0}, {"depth_db": -1}):
            with self.assertRaises(ad.DuckError):
                ad.build_envelope([[1.0, 2.0]], 3.0, **kw)


@needs_ffmpeg
class EndToEnd(unittest.TestCase):
    def test_apply_and_measure_report_the_depth_under_each_phrase_and_unity_elsewhere(self):
        regions, _ = ad.find_regions(W["dia"])
        env, _ = ad.build_envelope(regions, DUR, depth_db=9.0)
        envp, out = W["dir"] / "env.wav", W["dir"] / "mus.ducked.wav"
        ad.write_envelope_wav(envp, env)
        ad.apply_envelope(W["mus"], envp, out)
        res = ad.measure_depth(regions, W["mus"], out)
        self.assertEqual(len(res["regions"]), 3)
        for r in res["regions"]:
            self.assertAlmostEqual(r["depth_db"], 9.0, delta=0.15)
        self.assertTrue(res["outside"], "there are spans clear of every dip")
        for o in res["outside"]:
            self.assertAlmostEqual(o["change_db"], 0.0, delta=0.05)
        self.assertEqual(ad.verdict(res), [])

    def test_verdict_flags_a_phrase_that_was_not_ducked_enough(self):
        res = {"regions": [{"t0": 0, "t1": 1, "depth_db": 9.0}, {"t0": 2, "t1": 3, "depth_db": 4.0}], "outside": [],
               "depth_db": {"min": 4.0, "max": 9.0, "mean": 6.5}}
        self.assertEqual(len(ad.verdict(res)), 1)

    def test_command_line_regions_envelope_measure(self):
        d = W["dir"]
        self.assertEqual(ad.main(["regions", str(W["dia"]), "--json"]), 0)
        self.assertEqual(ad.main(["envelope", str(W["dia"]), "--out", str(d / "e2.wav"), "--depth-db", "10", "--json", str(d / "e2.json")]), 0)
        self.assertEqual(ad.main(["apply", str(W["mus"]), "--envelope", str(d / "e2.wav"), "--out", str(d / "m2.wav")]), 0)
        self.assertEqual(ad.main(["measure", "--dialogue", str(W["dia"]), "--before", str(W["mus"]), "--after", str(d / "m2.wav"),
                                  "--regions", str(d / "e2.json"), "--json", str(d / "m2.json")]), 0)
        res = json.loads((d / "m2.json").read_text())
        self.assertAlmostEqual(res["depth_db"]["mean"], 10.0, delta=0.2)
        self.assertEqual(ad.main(["regions", str(d / "missing.wav")]), 2)

    def test_window_levels_read_the_voice_on_and_off(self):
        rows = dict(ad.window_levels(W["dia"], 0.0, 3.0, 0.5))
        self.assertGreater(rows[1.0], -20.0, "0.3 amplitude sine is about -13 dBFS")
        self.assertLess(rows[2.5], -50.0, "after the phrase only the noise floor remains")
        self.assertEqual(ad.main(["levels", str(W["dia"]), "--from", "0", "--to", "2", "--step", "0.5", "--json"]), 0)

    def test_digital_silence_padding_does_not_become_the_noise_floor(self):
        # a stem placed on a timeline: zeros, then two phrases separated by room noise, then zeros
        d = W["dir"]
        gate = "between(t,2,3.5)+between(t,4.5,6)"
        p = d / "padded.wav"
        expr = f"(0.3*sin(2*PI*220*t)*({gate})+0.003*(random(0)-0.5)*between(t,1.5,6.5))"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"aevalsrc='{expr}':s=48000:d=8:c=mono", "-c:a", "pcm_s16le", str(p)], check=True)
        regions, info = ad.find_regions(p)
        self.assertEqual(len(regions), 2, f"the pause between the phrases is room noise, not speech: {regions} {info}")
        self.assertGreater(info["floor_db"], -100.0)


if __name__ == "__main__":
    unittest.main(verbosity=1)
