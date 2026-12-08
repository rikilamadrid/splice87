"""Run the optional pilot controller with a stand-in executable and disposable files."""
from contextlib import redirect_stdout
from fractions import Fraction
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_blender_frames import fixture_png

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import blender_pilot as pilot

STAND_IN = """
import json
import os
from pathlib import Path
import shutil
import sys

data = Path(os.environ["SPLICE87_TEST_BLENDER_FIXTURES"])
if sys.argv[1:] == ["--version"]:
    print("Blender 5.2.5")
    raise SystemExit(0)

assert "--background" in sys.argv and "--disable-autoexec" in sys.argv
assert sys.argv[sys.argv.index("--threads") + 1] == "1"
assert Path(sys.argv[sys.argv.index("--python") + 1]).read_text() == "synthetic adapter"
operation, scene_file, *details = sys.argv[sys.argv.index("--") + 1:]
scene = Path(scene_file)
response = {"operation": operation}
if operation == "render":
    assert scene.read_text() == "synthetic scene"
    start, end = map(int, details[:2])
    if start == 13 and (data / "stop").exists():
        raise SystemExit(42)
    assert 1 <= start <= end <= 48 and end - start + 1 <= 12
    response["frames"] = [start, end]
    for frame in range(start, end + 1):
        choice = ("solid" if 13 <= frame <= 24 else "partial" if 25 <= frame <= 32
                  else "moved" if frame >= 41 else "clear")
        shutil.copyfile(data / f"{choice}.png", Path(details[2]) / f"frame-{frame:04d}.png")
else:
    if operation == "author":
        scene.write_text("synthetic scene")
    else:
        assert scene.read_text() == "synthetic scene"
    response.update(camera="SPLICE87 Fixture Camera", frames=[1, 48], layers={"Stroke": [1], "Fill": [13, 25, 33, 41]},
                    dependencies=[])
print("SPLICE87_BLENDER_RESULT " + json.dumps(response))
"""


class TestStorage:
    def check(self, _operation):
        return None


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools are required")
class BlenderPilot(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name).resolve()
        self.job = self.temp / "job"
        self.job.mkdir()
        data = self.temp / "fixtures"
        data.mkdir()
        for name, alpha, moved in (("clear", 0, 0), ("solid", 255, 0), ("partial", 128, 0), ("moved", 0, 255)):
            (data / f"{name}.png").write_bytes(fixture_png(alpha, moved))
        self.stop = data / "stop"
        self.binary = self.temp / "blender-fixture"
        self.binary.write_text(f"#!{sys.executable}\n" + STAND_IN)
        self.binary.chmod(0o700)
        self.adapter = self.temp / "phase1.py"
        self.adapter.write_text("synthetic adapter")
        _, self.metadata = pilot.executable(str(self.binary))
        for fixture in (
            patch.dict("os.environ", {"SPLICE87_TEST_BLENDER_FIXTURES": str(data)}),
            patch.object(pilot.host_memory, "sample_host", return_value={"pressure": 1, "swap_used_mb": 10}),
            patch.object(pilot.build_receipt, "process_group", return_value=[]),
            patch.object(pilot.build_receipt, "tree_rss_mb", return_value=32),
            patch.object(pilot, "ADAPTER_SHA256", pilot.file_sha(self.adapter)),
        ):
            fixture.start()
            self.addCleanup(fixture.stop)

    def invoke(self, rate=Fraction(24)):
        return pilot.run_locked(self.binary, self.metadata, self.job, TestStorage(), self.job.stat(), {}, rate,
                                adapter=self.adapter)

    def test_only_the_matching_separate_adapter_is_allowed(self):
        self.assertEqual(pilot.fixture_adapter(self.adapter), self.adapter)
        candidate = self.temp / "different.py"
        candidate.write_text("a different script")
        with self.assertRaisesRegex(pilot.Refused, "separately supplied GPL Phase 1 adapter"):
            pilot.fixture_adapter(candidate)
        self.assertFalse((self.job / "checkpoint.json").exists())

    def test_interruption_repairs_corrupt_committed_frame_and_reuses_the_rest(self):
        self.stop.touch()
        with self.assertRaisesRegex(pilot.Refused, "render failed with exit 42"):
            self.invoke()
        self.assertFalse((self.job / "receipt.json").exists())
        checkpoint = json.loads((self.job / "checkpoint.json").read_text())
        self.assertEqual(len(checkpoint["frames"]), 12)
        damaged = self.job / "frames" / "frame-0005.png"
        damaged.write_bytes(damaged.read_bytes()[:-12])
        self.stop.unlink()

        result = self.invoke()
        self.assertEqual((result["frames_reused"], result["frames_rendered"]), (11, 37))
        handoff = json.loads((self.job / "handoff.json").read_text())
        self.assertEqual(handoff["clips"][0]["editable_source"]["path"], "fixture.blend")
        self.assertEqual(handoff["clips"][0]["editable_source"]["sha256"], result["scene_sha256"])
        with self.assertRaisesRegex(pilot.Refused, "inputs changed"):
            self.invoke(Fraction(30000, 1001))

    def test_expired_deadline_terminates_the_pilot_process_group(self):
        work, frames = self.job / "scratch", self.job / "frames"
        work.mkdir()
        frames.mkdir()
        runtime = pilot.Pilot(self.binary, self.job, TestStorage(), self.job.stat(), work, frames,
                              adapter=self.adapter)
        command = [sys.executable, "-c", "import time; time.sleep(30)"]
        with patch.object(pilot, "LIMIT_SECONDS", 0.4):
            with self.assertRaisesRegex(pilot.Refused, "time budget expired"):
                runtime.run_process(command, "stand-in render")

    def test_check_does_not_execute_the_configured_executable(self):
        output = io.StringIO()
        with patch.object(pilot, "runtime_version", side_effect=AssertionError("unexpected execution")), redirect_stdout(output):
            self.assertEqual(pilot.main(["check", "--blender", str(self.binary)]), 0)
        self.assertEqual(json.loads(output.getvalue())["path"], str(self.binary))

    def test_root_loss_refuses_before_writing_a_checkpoint(self):
        def disappeared(_level):
            raise pilot.production_roots.Unavailable("synthetic root loss")

        mount = TestStorage()
        mount.check = disappeared
        with self.assertRaisesRegex(pilot.production_roots.Unavailable, "root loss"):
            pilot.run_locked(self.binary, self.metadata, self.job, mount, self.job.stat(), {}, Fraction(24),
                             adapter=self.adapter)
        self.assertFalse(any(self.job.iterdir()))

    def test_lease_path_symlinks_are_refused_before_touching_other_directories(self):
        for hidden_state in (Path(".film-editor"), Path(".film-editor/lease.holds")):
            with self.subTest(path=hidden_state):
                project = self.temp / f"project-{hidden_state.name}"
                other = self.temp / f"other-{hidden_state.name}"
                project.mkdir()
                other.mkdir()
                (project / hidden_state).parent.mkdir(exist_ok=True)
                (project / hidden_state).symlink_to(other, target_is_directory=True)
                with (patch.object(pilot, "external_project", return_value=(project, [])),
                      patch.object(pilot.production_roots, "MountedStorage", return_value=TestStorage()),
                      patch.object(pilot.production_roots, "storage_pauses", return_value=[]),
                      patch.object(pilot.storage, "gate"),
                      patch.object(pilot.safety, "hold", side_effect=AssertionError("unsafe lease attempt"))):
                    with self.assertRaises((pilot.Refused, OSError)):
                        pilot.run_pilot(self.binary, self.metadata, project, "untouched", Fraction(24),
                                        adapter=self.adapter)
                self.assertFalse(any(other.iterdir()))

    def test_unregistered_project_refused_before_any_local_outputs(self):
        project = self.temp / "unregistered"
        project.mkdir()
        with patch.object(pilot.production_roots, "configured", return_value=[]):
            with self.assertRaisesRegex(pilot.Refused, "registered external"):
                pilot.run_pilot(self.binary, self.metadata, project, "untouched", Fraction(24),
                                adapter=self.adapter)
        self.assertFalse(any(project.iterdir()))


if __name__ == "__main__":
    unittest.main()
