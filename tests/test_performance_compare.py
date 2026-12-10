"""Regression cases for a read-only acting comparison receipt."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from performance_compare import compare, inspect_clip


VIDEO = dict(codec_type="video", width=800, height=450, avg_frame_rate="24/1",
             r_frame_rate="24/1", nb_frames="240", start_time="0.000", duration="10")
AUDIO = dict(codec_type="audio", sample_rate="48000", channels=2,
             channel_layout="stereo", start_time="0.000", duration="10")
DIGEST = "4" * 64


class PerformanceCompareTest(unittest.TestCase):
    def inspect(self, data=None, pcm=DIGEST, content=b"generic fixture"):
        with tempfile.TemporaryDirectory() as root:
            clip = Path(root) / "fixture.mp4"
            clip.write_bytes(content)
            streams = [VIDEO, AUDIO] if data is None else data
            with patch("performance_compare.run_media",
                       side_effect=[json.dumps({"streams": streams}), f"SHA256={pcm}\n"]) as command:
                record = inspect_clip(clip)
            self.assertIn("mov", command.call_args_list[0].args[0])
            self.assertIn("pcm_s16le", command.call_args_list[1].args[0])
            return record

    def test_controlled_pair_still_requires_creative_review(self):
        report = compare(self.inspect(), self.inspect(content=b"other picture"))
        self.assertTrue(report["technical_match"])
        self.assertEqual(report["creative_review"], "required")

    def test_refuses_same_export_relabelled(self):
        clip = self.inspect()
        self.assertFalse(compare(clip, deepcopy(clip))["technical_match"])

    def test_audio_offset_and_samples_are_independent_checks(self):
        baseline = self.inspect()
        shifted = self.inspect([VIDEO, dict(AUDIO, start_time="0.020")], content=b"shifted")
        self.assertFalse(compare(baseline, shifted)["checks"]["audio_metadata_matches"])
        different = self.inspect(pcm="f" * 64, content=b"another")
        self.assertFalse(compare(baseline, different)["checks"]["decoded_pcm_s16le_matches"])

    def test_bad_evidence_never_reports_match(self):
        with self.assertRaisesRegex(ValueError, "exactly one"):
            self.inspect([VIDEO, AUDIO, AUDIO])
        with self.assertRaisesRegex(ValueError, "no longer than"):
            self.inspect([dict(VIDEO, duration="61"), AUDIO])
        with self.assertRaisesRegex(ValueError, "digest is missing"):
            self.inspect(pcm="no hash")


if __name__ == "__main__":
    unittest.main()
