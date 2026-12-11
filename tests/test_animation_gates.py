#!/usr/bin/env python3
"""Animation Studio gate measurements (scripts/animation_gates.py, issue #102 phases 2 to 4) on synthetic media only:
generated tones, generated PNG frames and fictional viewer records. Nothing here is a creative acceptance.

    python3 tests/test_animation_gates.py
"""
import hashlib
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import animation_gates as G  # noqa: E402


def tone_wav(path, seconds=2.0, sr=48000):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"".join(struct.pack("<h", (i * 37) % 2000 - 1000) for i in range(int(seconds * sr))))
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class MouthKeysAndSync(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-anim-gates-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.wav = self.tmp / "scene.wav"
        self.audio = tone_wav(self.wav)
        rhubarb = {"mouthCues": [{"start": 0.00, "end": 0.40, "value": "X"}, {"start": 0.40, "end": 0.55, "value": "A"},
                                 {"start": 0.55, "end": 0.80, "value": "C"}, {"start": 0.80, "end": 0.95, "value": "A"},
                                 {"start": 0.95, "end": 1.30, "value": "D"}, {"start": 1.30, "end": 1.42, "value": "A"},
                                 {"start": 1.42, "end": 2.00, "value": "X"}]}
        self.keys = G.mouth_keys_from_rhubarb(rhubarb, "24", self.audio)
        # closures (A) marked by a person on the sound at frames 10, 20 and 32 (2000 samples a frame at 24 fps)
        self.targets = {"schema": G.TARGETS_SCHEMA, "audio_sha256": self.audio, "sample_rate": 48000,
                        "events": [{"name": f"closure {i}", "sample": f * 2000, "shapes": ["A"],
                                    "marked_by": "Synthetic Marker"} for i, f in enumerate((10, 20, 32), 1)]}

    def corrected(self):
        return dict(self.keys, corrected_by="Synthetic Animator")

    def test_rhubarb_cues_become_editable_frame_keys_labelled_as_a_first_pass(self):
        self.assertEqual(self.keys["keys"], [{"frame": 0, "shape": "X"}, {"frame": 10, "shape": "A"},
                                             {"frame": 14, "shape": "C"}, {"frame": 20, "shape": "A"},
                                             {"frame": 23, "shape": "D"}, {"frame": 32, "shape": "A"},
                                             {"frame": 35, "shape": "X"}])
        self.assertIsNone(self.keys["corrected_by"])
        ntsc = G.mouth_keys_from_rhubarb({"mouthCues": [{"start": 1.0, "value": "A"}]}, "30000/1001", self.audio)
        self.assertEqual(ntsc["keys"], [{"frame": 30, "shape": "A"}])           # 29.97 frames: the next frame at or after
        with self.assertRaises(G.Refused):
            G.mouth_keys_from_rhubarb({"mouthCues": []}, "24", self.audio)
        with self.assertRaises(G.Refused):
            G.mouth_keys_from_rhubarb({"mouthCues": [{"start": 0, "value": "A"}]}, "23.976", self.audio)

    def test_an_uncorrected_first_pass_is_blocked_even_when_it_lands(self):
        rep = G.sync(self.keys, self.targets, self.wav)
        self.assertEqual(rep["verdict"], "blocked")
        self.assertIn("uncorrected first pass", rep["problems"][0])
        self.assertTrue(all(r["verdict"] == "within-aim" for r in rep["events"]), rep["events"])

    def test_aim_limit_and_block_by_frame_offset(self):
        rep = G.sync(self.corrected(), self.targets, self.wav)
        self.assertEqual(rep["verdict"], "within-aim", rep)
        self.assertIn("measurement only", rep["acceptance"])
        for shift, verdict in ((1, "within-aim"), (2, "within-limit"), (3, "blocked"), (-2, "within-limit")):
            with self.subTest(shift=shift):
                keys = self.corrected()
                keys["keys"] = [dict(k, frame=k["frame"] + shift) if k["frame"] == 20 else k for k in keys["keys"]]
                keys["keys"].sort(key=lambda k: k["frame"])
                rep = G.sync(keys, self.targets)
                row = next(r for r in rep["events"] if r["name"] == "closure 2")
                self.assertEqual((row["verdict"], rep["verdict"]), (verdict, verdict))
                self.assertAlmostEqual(row["offset_frames"], shift, places=3)

    def test_fewer_than_three_events_missing_marker_or_shape_block(self):
        targets = dict(self.targets, events=self.targets["events"][:2])
        self.assertIn("at least 3", G.sync(self.corrected(), targets)["problems"][0])
        targets = json.loads(json.dumps(self.targets))
        targets["events"][0]["marked_by"] = ""
        self.assertEqual(G.sync(self.corrected(), targets)["verdict"], "blocked")
        targets = json.loads(json.dumps(self.targets))
        targets["events"][0]["shapes"] = ["M"]
        row = G.sync(self.corrected(), targets)["events"][0]
        self.assertEqual((row["verdict"], row["key_frame"]), ("blocked", None))

    def test_other_audio_or_unordered_keys_are_refused_or_blocked(self):
        other = self.tmp / "other.wav"
        tone_wav(other, seconds=1.0)
        with self.assertRaisesRegex(G.Refused, "not the audio"):
            G.sync(self.corrected(), self.targets, other)
        with self.assertRaisesRegex(G.Refused, "different audio"):
            G.sync(self.corrected(), dict(self.targets, audio_sha256="0" * 64))
        keys = self.corrected()
        keys["keys"] = list(reversed(keys["keys"]))
        self.assertIn("ascending", G.sync(keys, self.targets)["problems"][0])

    def test_command_line_exit_codes(self):
        keys, targets = self.tmp / "keys.json", self.tmp / "targets.json"
        keys.write_text(json.dumps(self.corrected()))
        targets.write_text(json.dumps(self.targets))
        script = Path(G.__file__)
        ok = subprocess.run([sys.executable, script, "sync", "--keys", keys, "--targets", targets, "--audio", self.wav],
                            capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(json.loads(ok.stdout)["verdict"], "within-aim")
        keys.write_text(json.dumps(self.keys))
        self.assertEqual(subprocess.run([sys.executable, script, "sync", "--keys", keys, "--targets", targets],
                                        capture_output=True).returncode, 1)
        targets.write_text("{}")
        self.assertEqual(subprocess.run([sys.executable, script, "sync", "--keys", keys, "--targets", targets],
                                        capture_output=True).returncode, 2)


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is needed")
class CleanCopyRevision(unittest.TestCase):
    """A 24-frame PNG shot; the revised copy changes only declared frames (a delayed gesture, a recoloured swatch)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-anim-rev-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.before = self.render("before", {})
        self.after = self.render("after", {8: "red", 9: "red", 10: "red", 11: "red", 20: "teal"})

    def render(self, name, changes):
        folder = self.tmp / name
        folder.mkdir()
        for i in range(24):
            colour = changes.get(i, "gray")
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={colour}:s=32x18",
                            "-frames:v", "1", str(folder / f"f_{i:03d}.png")], check=True)
        return folder / "f_%03d.png"

    def test_declared_changes_are_isolated(self):
        rep = G.revision(self.before, self.after, ["8-11", "20"])
        self.assertEqual(rep["verdict"], "isolated", rep["problems"])
        self.assertEqual(rep["changed_frames"], [8, 9, 10, 11, 20])

    def test_an_undeclared_change_or_an_unchanged_declaration_blocks(self):
        rep = G.revision(self.before, self.after, ["8-11"])
        self.assertEqual((rep["verdict"], rep["undeclared_changes"]), ("blocked", [20]))
        rep = G.revision(self.before, self.after, ["8-11", "20", "2-3"])
        self.assertIn("did not change: 2-3", rep["problems"][0])

    def test_a_changed_length_blocks(self):
        (self.tmp / "after" / "f_023.png").unlink()
        rep = G.revision(self.before, self.after, ["8-11", "20"])
        self.assertIn("frame counts differ", rep["problems"][0])

    def test_bad_ranges_are_refused(self):
        for bad in ([], ["5-2"], ["x"]):
            with self.subTest(bad=bad), self.assertRaises(G.Refused):
                G.revision(self.before, self.after, bad)


class BriefBlindViewers(unittest.TestCase):
    REV = "a" * 64

    def response(self, viewer, notice=True, shield=True, release=True, **extra):
        return dict({"viewer": viewer, "revision_sha256": self.REV, "saw_brief": False, "recorded_by": "Synthetic Host",
                     "identified": {"notice": notice, "shield": shield, "release": release}}, **extra)

    def tally(self, responses):
        doc = {"schema": G.RESPONSES_SCHEMA, "responses": responses}
        return G.viewers(doc, self.REV, ["notice", "shield", "release"])

    def test_two_of_three_brief_blind_viewers_meet_the_criterion(self):
        rep = self.tally([self.response("V1"), self.response("V2", release=False), self.response("V3", shield=False)])
        self.assertEqual((rep["verdict"], rep["tally"]), ("met", {"notice": 3, "shield": 2, "release": 2}))
        self.assertIn("human answers", rep["acceptance"])

    def test_ineligible_answers_are_not_counted(self):
        rep = self.tally([self.response("V1"), self.response("V1"), self.response("V2", saw_brief=True),
                          self.response("V3", revision_sha256="b" * 64), self.response("V4", recorded_by="")])
        self.assertEqual(rep["verdict"], "unmet")
        self.assertEqual(rep["eligible"], 1)
        self.assertEqual([e["why"] for e in rep["excluded"]],
                         ["listed twice", "saw the brief", "answered another revision", "no recorded_by"])

    def test_digest_case_never_decides_eligibility(self):
        rep = self.tally([self.response("V1", revision_sha256="A" * 64), self.response("V2"), self.response("V3")])
        self.assertEqual((rep["verdict"], rep["eligible"]), ("met", 3))
        doc = {"schema": G.RESPONSES_SCHEMA, "responses": [self.response("V1")]}
        self.assertEqual(G.viewers(doc, "A" * 64, ["notice"], panel=1)["eligible"], 1)

    def test_a_beat_two_viewers_missed_is_unmet(self):
        rep = self.tally([self.response("V1", release=False), self.response("V2", release=False), self.response("V3")])
        self.assertEqual(rep["problems"], ["release: identified by 1 of 3"])


if __name__ == "__main__":
    unittest.main()
