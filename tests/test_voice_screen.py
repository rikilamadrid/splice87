#!/usr/bin/env python3
"""scripts/voice_screen.py: proxy measurements of voice takes. Synthetic gated tones and silence, made with ffmpeg.

    python3 tests/test_voice_screen.py
"""
import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import voice_screen as vs  # noqa: E402

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ffmpeg = unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
W = {}
SCRIPT = "The machine is almost ready, I promise."


def gen(name, expr, dur):
    p = W["dir"] / name
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"aevalsrc='{expr}':s=48000:d={dur}",
                    "-c:a", "pcm_s16le", str(p)], check=True)
    return p


def setUpModule():
    W["dir"] = Path(tempfile.mkdtemp(prefix="s87-voice-screen-"))
    if HAVE_FFMPEG:
        # speech-like bursts at 0.5–1.5 s and 2.0–3.2 s in a 4.0 s take: lead 0.5, one 0.5 s pause, tail 0.8
        W["take"] = gen("take.wav", "0.25*sin(2*PI*180*t)*(between(t,0.5,1.5)+between(t,2.0,3.2))", 4.0)
        W["loud"] = gen("loud.wav", "0.999*sin(2*PI*180*t)*between(t,0.2,1.8)", 2.0)
        W["silent"] = gen("silent.wav", "0", 1.5)
        W["long"] = gen("long.wav", "0.25*sin(2*PI*180*t)*(between(t,0.2,0.8)+between(t,2.3,3.0))", 3.2)


def tearDownModule():
    shutil.rmtree(W.get("dir", ""), ignore_errors=True)


class WordErrors(unittest.TestCase):
    def test_identical_text_ignoring_case_accents_and_punctuation(self):
        self.assertEqual(vs.word_errors("¡Qué máquina, Señor!", "que maquina senor")["wer"], 0.0)

    def test_substitution_deletion_and_insertion_are_listed(self):
        r = vs.word_errors("the machine is almost ready", "the engine is ready now")
        self.assertEqual(r["substitutions"], [["machine", "engine"]])
        self.assertEqual(r["deletions"], ["almost"])
        self.assertEqual(r["insertions"], ["now"])
        self.assertAlmostEqual(r["wer"], 0.6)

    def test_transcript_shapes(self):
        d = W["dir"]
        (d / "a.json").write_text(json.dumps({"text": " hello there "}))
        (d / "b.json").write_text(json.dumps({"segments": [{"text": "hello"}, {"text": "there"}]}))
        (d / "c.json").write_text(json.dumps({"words": [{"word": "hello"}, {"word": "there"}]}))
        (d / "d.txt").write_text("hello there\n")
        for n in ("a.json", "b.json", "c.json", "d.txt"):
            self.assertEqual(vs.read_transcript(d / n), "hello there", n)

    def test_pause_structure_from_intervals(self):
        r = vs.pause_structure([(0.0, 0.5), (1.5, 2.0), (3.2, 4.0)], 4.0)
        self.assertEqual((r["lead_silence_s"], r["tail_silence_s"], r["pauses"]), (0.5, 0.8, 1))
        self.assertAlmostEqual(r["active_s"], 2.7)


@needs_ffmpeg
class Measure(unittest.TestCase):
    def test_duration_loudness_and_pause_structure(self):
        r = vs.screen_take({"file": W["take"], "script": SCRIPT, "transcript_text": SCRIPT})
        self.assertAlmostEqual(r["duration_s"], 4.0, delta=0.01)
        self.assertTrue(r["speech_found"])
        self.assertAlmostEqual(r["lead_silence_s"], 0.5, delta=0.03)
        self.assertAlmostEqual(r["tail_silence_s"], 0.8, delta=0.03)
        self.assertEqual(r["pauses"], 1)
        self.assertAlmostEqual(r["pause_max_s"], 0.5, delta=0.03)
        self.assertIsNotNone(r["integrated_lufs"])
        self.assertLess(r["true_peak_dbtp"], -1.0)
        self.assertEqual(r["wer"], 0.0)
        self.assertGreater(r["syllables_per_s"], 0)
        self.assertEqual(r["flags"], [])

    def test_flags_off_script_clipping_long_pause_and_silence(self):
        off = vs.screen_take({"file": W["take"], "script": SCRIPT, "transcript_text": "the market is a sandwich"})
        self.assertTrue(any("off-script" in f for f in off["flags"]))
        loud = vs.screen_take({"file": W["loud"]})
        self.assertTrue(any("true peak" in f for f in loud["flags"]), loud)
        long = vs.screen_take({"file": W["long"]})
        self.assertTrue(any("internal pause" in f for f in long["flags"]), long)
        silent = vs.screen_take({"file": W["silent"]})
        self.assertFalse(silent["speech_found"])
        notx = vs.screen_take({"file": W["take"], "script": SCRIPT})
        self.assertIsNone(notx["wer"])
        self.assertTrue(any("no transcript" in f for f in notx["flags"]))

    def test_manifest_cli_prints_banner_and_writes_json(self):
        d = W["dir"]
        (d / "t1.json").write_text(json.dumps({"text": SCRIPT}))
        (d / "takes.json").write_text(json.dumps({"takes": [
            {"id": "03-t1", "line": "03", "file": "take.wav", "script": SCRIPT, "transcript": "t1.json",
             "external": {"f0_median_hz": 180.0}},
            {"id": "03-t2", "line": "03", "file": "missing.wav", "script": SCRIPT}]}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = vs.main(["--manifest", str(d / "takes.json"), "--json", str(d / "screen.json")])
        self.assertEqual(rc, 1, "a take that cannot be measured is reported")
        self.assertTrue(out.getvalue().startswith("MEASUREMENTS, NOT LISTENING"))
        data = json.loads((d / "screen.json").read_text())
        self.assertIn("NOT LISTENING", data["notice"])
        first, second = data["takes"]
        self.assertEqual(first["wer"], 0.0)
        self.assertEqual(first["external"]["f0_median_hz"], 180.0)
        self.assertIn("not measured", first["external"]["source"])
        self.assertIn("error", second)
        self.assertNotIn("score", first)
        self.assertNotIn("rank", first)


if __name__ == "__main__":
    unittest.main()
