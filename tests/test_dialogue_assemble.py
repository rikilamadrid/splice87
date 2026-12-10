#!/usr/bin/env python3
"""scripts/dialogue_assemble.py: placing per-line stems with gaps and overlaps, the scene mix and its cues.
Synthetic tones of known length stand in for the lines.

    python3 tests/test_dialogue_assemble.py
"""
import contextlib
import io
import json
import math
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import dialogue_assemble as da  # noqa: E402

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ffmpeg = unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
W = {}


def tone(name, freq, dur, rate=24000):
    p = W["dir"] / "stems" / name
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency={freq}:sample_rate={rate}:duration={dur}", "-af", "volume=0.3",
                    "-c:a", "pcm_s16le", str(p)], check=True)
    return p


def rms_windows(path, step=0.05):
    """RMS per window of a 24-bit mono WAV, read with the standard library."""
    with wave.open(str(path)) as w:
        rate, width, n = w.getframerate(), w.getsampwidth(), w.getnframes()
        raw = w.readframes(n)
    assert width == 3
    samples = [int.from_bytes(raw[i:i + 3], "little", signed=True) / 8388608 for i in range(0, len(raw), 3)]
    hop = int(rate * step)
    return [math.sqrt(sum(x * x for x in samples[i:i + hop]) / hop) for i in range(0, len(samples) - hop + 1, hop)], rate


def setUpModule():
    W["dir"] = Path(tempfile.mkdtemp(prefix="s87-dialogue-"))
    (W["dir"] / "stems").mkdir()
    if HAVE_FFMPEG:
        tone("01-A.wav", 220, 1.0)
        tone("02-B.wav", 330, 0.8, rate=48000)
        tone("03-A.wav", 440, 1.2)


def tearDownModule():
    shutil.rmtree(W.get("dir", ""), ignore_errors=True)


PLAN = {"scene": "S01", "head_s": 0.5, "tail_s": 0.7, "lines": [
    {"id": "01", "character": "A", "file": "stems/01-A.wav", "text": "It works.",
     "words": [{"word": "It", "start": 0.05, "end": 0.2}, {"word": "works.", "start": 0.25, "end": 0.9}]},
    {"id": "02", "character": "B", "file": "stems/02-B.wav", "text": "Does it?", "gap_s": 0.5},
    {"id": "03", "character": "A", "file": "stems/03-A.wav", "text": "Mostly!", "overlap_s": 0.3,
     "words_file": "words-03.json"}]}


class Timeline(unittest.TestCase):
    def test_gap_overlap_and_default_gap(self):
        plan = {"head_s": 1.0, "tail_s": 1.0, "lines": [{"file": "a"}, {"file": "b", "gap_s": 0.25},
                                                       {"file": "c", "overlap_s": 0.2}, {"file": "d"}]}
        placed, total = da.timeline(plan, Path("."), [1.0, 2.0, 0.5, 1.0])
        self.assertEqual([p["start_s"] for p in placed], [1.0, 2.25, 4.05, 4.95])
        self.assertEqual(placed[2]["overlap_previous_s"], 0.2)
        self.assertEqual(placed[3]["gap_before_s"], da.DEFAULT_GAP)
        self.assertEqual(total, 6.95)

    def test_bad_plans_are_refused(self):
        for lines, msg in (([], "non-empty"),
                           ([{"file": "a"}, {"file": "b", "gap_s": 0.2, "overlap_s": 0.2}], "not both"),
                           ([{"file": "a"}, {"file": "b", "overlap_s": 5}], "longer than"),
                           ([{"file": "a"}, {"file": "b", "gap_s": -0.1}], "negative")):
            with self.assertRaises(da.PlanError) as cm:
                da.timeline({"lines": lines}, Path("."), [1.0, 1.0])
            self.assertIn(msg, str(cm.exception))


@needs_ffmpeg
class Assemble(unittest.TestCase):
    def setUp(self):
        d = W["dir"]
        (d / "words-03.json").write_text(json.dumps({"segments": [{"words": [{"word": "Mostly!", "start": 0.1, "end": 1.0}]}]}))
        (d / "plan.json").write_text(json.dumps(PLAN))

    def test_mix_and_cues(self):
        d = W["dir"]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = da.main([str(d / "plan.json"), "--out", str(d / "scene.wav"), "--cues", str(d / "cues.json")])
        self.assertEqual(rc, 0, out.getvalue())
        cues = json.loads((d / "cues.json").read_text())
        self.assertEqual(cues["schema"], da.SCHEMA)
        starts = [(p["start_s"], p["end_s"]) for p in cues["lines"]]
        self.assertAlmostEqual(starts[0][0], 0.5)
        self.assertAlmostEqual(starts[0][1], 1.5, delta=0.01)
        self.assertAlmostEqual(starts[1][0], 2.0, delta=0.01)
        self.assertAlmostEqual(starts[2][0], 2.5, delta=0.01)     # 0.3 s before line 02 ends at 2.8
        self.assertLess(starts[2][0], starts[1][1])
        self.assertAlmostEqual(cues["duration_s"], 3.7 + 0.7, delta=0.01)
        words = cues["lines"][0]["words"]
        self.assertAlmostEqual(words[1]["start_s"], 0.75)
        self.assertEqual(words[1]["stem_start_s"], 0.25)
        self.assertAlmostEqual(cues["lines"][2]["words"][0]["start_s"], 2.6, delta=0.01)
        self.assertEqual(cues["lines"][1]["words"], [])
        self.assertEqual(cues["mix_sha256"], da.sha256(d / "scene.wav"))
        self.assertEqual(len(cues["lines"][0]["file_sha256"]), 64)

        levels, rate = rms_windows(d / "scene.wav")
        self.assertEqual(rate, 48000)
        self.assertAlmostEqual(len(levels) * 0.05, cues["duration_s"], delta=0.06)
        at = lambda t: levels[int(t / 0.05)]
        self.assertLess(at(0.2), 0.001, "head is silent")
        self.assertGreater(at(1.0), 0.01, "line 01 sounds")
        self.assertLess(at(1.7), 0.001, "the gap is silent")
        self.assertGreater(at(2.6), at(2.2) * 1.2, "two voices overlap at 2.6 s")
        self.assertLess(at(4.1), 0.001, "tail is silent")

    def test_timeline_only_writes_cues_without_a_mix(self):
        d = W["dir"]
        with contextlib.redirect_stdout(io.StringIO()):
            rc = da.main([str(d / "plan.json"), "--timeline-only", "--cues", str(d / "cues-t.json")])
        self.assertEqual(rc, 0)
        cues = json.loads((d / "cues-t.json").read_text())
        self.assertIsNone(cues["mix_sha256"])
        self.assertEqual(len(cues["lines"]), 3)

    def test_missing_stem_is_a_plan_error(self):
        d = W["dir"]
        bad = dict(PLAN, lines=PLAN["lines"] + [{"id": "04", "file": "stems/ghost.wav"}])
        (d / "bad.json").write_text(json.dumps(bad))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = da.main([str(d / "bad.json"), "--timeline-only"])
        self.assertEqual(rc, 2)
        self.assertIn("not found", err.getvalue())


if __name__ == "__main__":
    unittest.main()
