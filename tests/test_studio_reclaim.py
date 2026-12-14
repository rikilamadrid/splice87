import os
from pathlib import Path
import tempfile
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import studio_reclaim


class Reclaim(unittest.TestCase):
    def test_preview_budget_and_open_file_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            cache = home / "cache"
            cache.mkdir()
            paths = [cache / f"motion_render-{index:012x}" for index in range(5)]
            now = time.time()
            for index, path in enumerate(paths):
                path.write_bytes(b"fixture")
                os.utime(path, (now - studio_reclaim.EXPIRY * 2 + index,) * 2)
            unrelated = cache / "source.mov"
            unrelated.write_bytes(b"original")
            with patch.object(studio_reclaim.scratch, "scratch_choice", return_value={"source": "default"}), \
                 patch.object(studio_reclaim, "protected_renderers", return_value={paths[1].name}), \
                 patch.object(studio_reclaim.storage, "open_paths", side_effect=lambda paths: {str(paths[0])}
                                   if paths[0].name.endswith("0") else set()):
                self.assertEqual(studio_reclaim.reclaim(home, now=now)["entries"], [str(paths[2])])
                self.assertTrue(paths[2].exists())
                result = studio_reclaim.reclaim(home, apply=True, now=now)
            self.assertEqual(result["entries"], [str(paths[2])])
            self.assertFalse(paths[2].exists())
            self.assertTrue(all(path.exists() for path in (unrelated, paths[0], paths[1], paths[3], paths[4])))

    def test_marker_requires_explicit_disposable_flag_and_vanished_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory) / "render-fixture"
            job.mkdir()
            marker = job / studio_reclaim.scratch.MARKER
            marker.write_text('{"name":"render","pid":424,"keep":true}')
            with patch.object(studio_reclaim, "expired_process", return_value=True):
                self.assertFalse(studio_reclaim.marked_orphan(job))
                marker.write_text('{"name":"render","pid":424,"keep":false}')
                self.assertTrue(studio_reclaim.marked_orphan(job))
            with patch.object(studio_reclaim, "expired_process", return_value=False):
                self.assertFalse(studio_reclaim.marked_orphan(job))


if __name__ == "__main__":
    unittest.main()
