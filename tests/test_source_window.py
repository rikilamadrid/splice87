"""Frame-boundary verification on a disposable mixed-cadence source."""
import json
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import analyze_footage as af  # noqa: E402


class SourceWindow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "edited.mov"
        self.source.write_bytes(b"synthetic fixture")
        self.probe = {"streams": [{"time_base": "1/90000", "start_pts": 45000}],
                      "frames": [{"pts": pts, "duration": 3000}
                                 for pts in (45000, 48000, 54000, 57000, 66000)]}
        self.shot = (Fraction(1, 10), Fraction(7, 30))
        runner = patch.object(af.subprocess, "run", side_effect=self.probe_result)
        runner.start()
        self.addCleanup(runner.stop)

    def probe_result(self, *args, **kwargs):
        return subprocess.CompletedProcess(args, 0, json.dumps(self.probe), "")

    def inspect(self, start, end, **kwargs):
        return af.inspect_source_window(self.source, Fraction(start), Fraction(end), **kwargs)

    def test_exact_half_open_window_identifies_neighboring_shots(self):
        got = self.inspect(*self.shot, shot=self.shot)
        self.assertTrue(got["ok"])
        self.assertEqual(got["frame_count"], 2)
        self.assertEqual([got[key]["pts"] for key in ("before", "first", "last", "after")],
                         [48000, 54000, 57000, 66000])
        self.assertEqual(got["before"]["time"], "1/30")

    def test_fractionally_early_start_keeps_the_unwanted_displayed_frame(self):
        got = self.inspect("0.0999", self.shot[1], shot=self.shot)
        self.assertFalse(got["ok"])
        self.assertEqual(got["first"]["pts"], 48000)
        intentional = self.inspect("0.0999", self.shot[1], shot=self.shot, allow_cross_shot=True)
        self.assertTrue(intentional["ok"])
        self.assertTrue(intentional["crosses_confirmed_shot"])
        self.assertEqual(got["first"], intentional["first"])

    def test_fractionally_late_out_includes_the_adjacent_frame(self):
        got = self.inspect(self.shot[0], "0.234", shot=self.shot)
        self.assertFalse(got["ok"])
        self.assertEqual(got["last"]["pts"], 66000)

    def test_unverified_cut_or_repeated_timestamp_is_refused(self):
        with self.assertRaisesRegex(ValueError, "exact decoded frame boundaries"):
            self.inspect(*self.shot, shot=(Fraction("0.0999"), self.shot[1]))
        self.probe["frames"][1]["pts"] = 45000
        with self.assertRaisesRegex(ValueError, "repeated"):
            self.inspect(*self.shot)

    def test_best_effort_only_is_not_exact_source_evidence(self):
        missing = self.probe["frames"][0]
        missing["best_effort_timestamp"] = missing.pop("pts")
        with self.assertRaisesRegex(ValueError, "actual PTS"):
            self.inspect(*self.shot)

    def test_decode_errors_refuse_even_if_ffprobe_exits_zero(self):
        with patch.object(af.subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 0, json.dumps(self.probe), "invalid NAL")):
            with self.assertRaisesRegex(ValueError, "reported an error"):
                self.inspect(*self.shot)

    def test_missing_picture_end_cannot_verify_last_frame_extent(self):
        self.probe["frames"][-1].pop("duration")
        self.assertEqual(self.inspect(*self.shot)["last"]["pts"], 57000)
        with self.assertRaisesRegex(ValueError, "verified picture duration"):
            self.inspect(self.shot[0], "0.245")


if __name__ == "__main__":
    unittest.main()
