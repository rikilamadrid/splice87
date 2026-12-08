import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import coverage_checkpoint as coverage


class CoverageCheckpointTests(unittest.TestCase):
    def test_bad_evidence_is_rejected_before_decode(self):
        with tempfile.TemporaryDirectory() as work, tempfile.TemporaryDirectory() as outside:
            root = Path(work)
            (root / "inside").touch()
            external = Path(outside) / "external"
            external.touch()
            (root / "link").symlink_to(external)
            valid = dict(id="valid", status="recovered", media="inside", window=[0, 1], source_basis="index")
            rows = [
                dict(valid, id="absolute", media=str(external)),
                dict(valid, id="escape", media="link"),
                dict(valid, id="nan", window=[0, float("nan")]),
                dict(valid, id="basis", source_basis=None),
                dict(id="blocked", status="blocked", blocker="Archive offline", attempts={"prior_index": "read"}),
                dict(valid, id="good"),
                dict(valid, id="good"),
            ]
            decoded = []

            def decode(path, start, end):
                decoded.append((path, start, end))
                return {}

            reports = coverage.check(root, rows, decode)
            self.assertEqual([row["status"] for row in reports], ["invalid"] * 5 + ["recovered", "invalid"])
            self.assertEqual(decoded, [(root.resolve() / "inside", 0, 1)])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires ffmpeg")
    def test_cli_writes_playable_evidence_and_preserves_a_board_on_retry(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "review").mkdir()
            video = root / "proof #1.mp4"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x36:r=25:d=1",
                 "-c:v", "libx264", str(video)], check=True,
            )
            manifest = root / "coverage.json"
            manifest.write_text(json.dumps([
                dict(id="<Scene>", status="recovered", media=video.name, window=[0.1, 0.9], source_basis="index"),
                dict(id="Missing", status="blocked", blocker="Archive offline",
                     attempts=dict.fromkeys(coverage.CHANNELS, "checked")),
            ]))
            board = root / "review" / "v01.html"
            command = [sys.executable, str(SCRIPTS / "coverage_checkpoint.py"), "--root", work,
                       "--manifest", str(manifest), "--board", "review/v01.html", "--proof", video.name]
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual([row["status"] for row in json.loads(result.stdout)], ["recovered", "blocked"])
            html = board.read_text()
            self.assertIn('../proof%20%231.mp4#t=0.1,0.9', html)
            self.assertIn("&lt;Scene&gt;", html)
            self.assertIn("Archive offline", html)
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(board.read_text(), html)

            (root / "broken.mp4").write_bytes(b"not a video")
            command[command.index("--board") + 1] = "review/broken.html"
            command[-1] = "broken.mp4"
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("could not decode the proof picture", result.stderr)
            self.assertFalse((root / "review" / "broken.html").exists())

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires ffmpeg")
    def test_selects_a_displayed_picture_inside_a_hold(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "hold.mp4"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x36:r=1:d=1",
                 "-c:v", "libx264", str(path)], check=True,
            )
            window = coverage.video_window(path, 0.2, 0.8)
            self.assertEqual(window["first_picture"]["index"], 0)
            self.assertEqual(window["last_picture"]["index"], 0)


if __name__ == "__main__":
    unittest.main()
