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


@needs_ffmpeg
class Review(unittest.TestCase):
    """Regressions found in review: truncation, an un-ducked pass, the padded floor, the lead ramp, held pauses."""

    def dur(self, p):
        return ad.probe_duration(p)

    def test_apply_keeps_the_whole_stem_when_the_envelope_is_shorter(self):
        regions, _ = ad.find_regions(W["dia"])
        env, _ = ad.build_envelope(regions, 6.0, depth_db=9.0)            # the stem is 12 s; the envelope only 6 s
        envp, out = W["dir"] / "short-env.wav", W["dir"] / "short.ducked.wav"
        ad.write_envelope_wav(envp, env)
        ad.apply_envelope(W["mus"], envp, out)
        self.assertAlmostEqual(self.dur(out), DUR, delta=0.01, msg="amultiply alone would end the stem at 6 s")
        tail = ad.window_levels(out, 8.0, 11.0, 1.0)
        ref = ad.window_levels(W["mus"], 8.0, 11.0, 1.0)
        for (t, a), (_, b) in zip(tail, ref):
            self.assertAlmostEqual(a, b, delta=0.05, msg=f"unity after the envelope ends (t={t})")

    def test_apply_refuses_a_short_envelope_it_cannot_continue_at_unity(self):
        odd = W["dir"] / "env.flac"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", "3", str(odd)], check=True)
        with self.assertRaises(ad.DuckError):
            ad.apply_envelope(W["mus"], odd, W["dir"] / "x.wav")

    def test_apply_does_not_clip_a_hot_stem(self):
        loud = W["dir"] / "loud.wav"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(W["mus"]), "-af", "volume=12dB", "-c:a", "pcm_f32le", "-t", "3", str(loud)], check=True)
        env = array_unity(3.0)
        envp, out = W["dir"] / "unity.wav", W["dir"] / "loud.out.wav"
        ad.write_envelope_wav(envp, env)
        ad.apply_envelope(loud, envp, out)
        peak = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", str(out), "-af", "astats=measure_overall=Peak_level", "-f", "null", "-"],
                              capture_output=True, text=True).stderr
        self.assertIn("Peak level dB: ", peak)
        level = float(peak.split("Peak level dB: ")[-1].split()[0])
        self.assertGreater(level, 0.0, "the hot sum stays above full scale in float instead of being clipped to s16")

    def test_an_unducked_stem_is_never_a_pass(self):
        regions, _ = ad.find_regions(W["dia"])
        res = ad.measure_depth(regions, W["mus"], W["mus"])           # "after" is the untouched stem: depth 0 dB everywhere
        problems = ad.verdict(res, requested_db=10.0)
        self.assertEqual(len(problems), 3)
        self.assertTrue(all("not ducked" in p for p in problems))
        self.assertTrue(ad.verdict(res))                                # also without a requested depth: previously []

    def test_a_region_shallower_than_the_requested_depth_is_flagged_even_if_all_agree(self):
        res = {"regions": [{"t0": 0, "t1": 1, "depth_db": 6.0}, {"t0": 2, "t1": 3, "depth_db": 6.0}], "outside": [],
               "depth_db": {"min": 6.0, "max": 6.0, "mean": 6.0}}
        self.assertEqual(ad.verdict(res), [], "without a request there is nothing to compare with")
        self.assertEqual(len(ad.verdict(res, requested_db=12.0)), 2)
        self.assertEqual(ad.verdict(res, requested_db=6.5), [])

    def test_clean_speech_padded_with_digital_silence_yields_no_regions_and_a_warning(self):
        clean = gen("clean.wav", "0.3*sin(2*PI*220*t)*between(t,1,3)", 6.0)
        regions, info = ad.find_regions(clean)
        self.assertEqual(regions, [])
        self.assertIn("no noise floor", info["warning"])
        regions, info = ad.find_regions(clean, floor_db=-60.0)           # the caller knows the floor: speech is found
        self.assertEqual(len(regions), 1)
        self.assertAlmostEqual(regions[0][0], 1.0, delta=0.05)
        self.assertEqual(ad.main(["envelope", str(clean), "--out", str(W["dir"] / "none.wav")]), 2, "no voice: no envelope")
        self.assertEqual(ad.main(["envelope", str(clean), "--out", str(W["dir"] / "some.wav"), "--floor-db", "-60"]), 0)

    def test_pure_digital_silence_is_reported_not_guessed(self):
        sil = gen("sil.wav", "0", 3.0)
        regions, info = ad.find_regions(sil)
        self.assertEqual(regions, [])
        self.assertIn("digital silence", info["warning"])

    def test_the_lead_ramp_is_not_measured_as_outside_the_dips(self):
        regions = [[4.0, 5.0]]
        lead = 1.0
        env, dips = ad.build_envelope(regions, DUR, depth_db=9.0, attack_s=0.2, release_s=0.4, hold_s=0.2, lead_s=lead)
        envp, out = W["dir"] / "lead-env.wav", W["dir"] / "lead.ducked.wav"
        ad.write_envelope_wav(envp, env)
        ad.apply_envelope(W["mus"], envp, out)
        ramps = {"attack_s": 0.2, "release_s": 0.4, "hold_s": 0.2, "lead_s": lead}
        res = ad.measure_depth(regions, W["mus"], out, ramps)
        for o in res["outside"]:
            self.assertAlmostEqual(o["change_db"], 0.0, delta=0.05, msg=f"{o} sits in the lead ramp")
        self.assertTrue(all(o["t1"] <= 4.0 - lead - 0.2 + 1e-6 or o["t0"] >= 5.0 + 0.2 + 0.4 - 1e-6 for o in res["outside"]),
                        "outside spans end before the lead ramp begins")

    def test_hold_through_keeps_the_duck_down_in_a_short_pause(self):
        regions = [[1.0, 3.0], [4.0, 6.0]]                              # a 1.0 s pause
        env_open, _ = ad.build_envelope(regions, 8.0, depth_db=10.0, attack_s=0.1, release_s=0.3, hold_s=0.1)
        env_held, dips = ad.build_envelope(regions, 8.0, depth_db=10.0, attack_s=0.1, release_s=0.3, hold_s=0.1, hold_through_s=1.5)
        mid = int(3.55 * ad.SR)
        self.assertEqual(env_open[mid], 32767, "by default the bed returns to unity in the pause")
        self.assertLess(env_held[mid], 32767 * 10 ** (-9.5 / 20), "held through: still down about 10 dB mid-pause")
        self.assertEqual(len(dips), 1)
        _, dips_long = ad.build_envelope([[1.0, 3.0], [5.0, 7.0]], 9.0, hold_through_s=1.5)
        self.assertEqual(len(dips_long), 2, "a pause longer than hold_through is not held")


def array_unity(seconds):
    import array
    return array.array("h", [32767]) * int(seconds * ad.SR)


if __name__ == "__main__":
    unittest.main(verbosity=1)
