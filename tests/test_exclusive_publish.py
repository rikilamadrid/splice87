"""exclusive_publish: sweep never removes a live publish's files; a lock is removed only by its holder."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import exclusive_publish as E  # noqa: E402


class Sweep(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(self.live.wait)
        self.addCleanup(self.live.kill)

    def test_a_live_owners_partial_with_an_old_mtime_is_kept(self):  # review finding 3
        # a staged partial carries its source's mtime (copystat), often years old
        part = self.dir / f"{E.PARTIAL_PREFIX}{self.live.pid}-abc-clip.mov"
        part.write_bytes(b"x")
        old = time.time() - 5 * 86400
        os.utime(part, (old, old))
        self.assertEqual(E.sweep(self.dir), [])
        self.assertTrue(part.exists())

    def test_a_dead_owners_partial_is_removed(self):
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        part = self.dir / f"{E.PARTIAL_PREFIX}{dead.pid}-abc-clip.mov"
        part.write_bytes(b"x")
        self.assertEqual(len(E.sweep(self.dir)), 1)
        self.assertFalse(part.exists())

    def test_a_lock_is_never_removed_by_a_process_that_does_not_hold_it(self):
        out = self.dir / "final.mov"
        with E._publish_lock(out):
            lock = next(self.dir.glob(f"{E.LOCK_PREFIX}*{E.LOCK_SUFFIX}"))
            lock.unlink()                                   # someone broke it and took it over
            lock.write_text(f"{self.live.pid} other\n")
        self.assertEqual(lock.read_text(), f"{self.live.pid} other\n")

    def test_a_dead_holders_lock_is_broken_and_taken(self):
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        out = self.dir / "final.mov"
        key = E.hashlib.sha256(out.name.casefold().encode()).hexdigest()[:16]
        stale = self.dir / f"{E.LOCK_PREFIX}{key}{E.LOCK_SUFFIX}"
        stale.write_text(f"{dead.pid}\n")
        with E._publish_lock(out):
            self.assertTrue(stale.read_text().startswith(f"{os.getpid()} "))
        self.assertFalse(stale.exists())
        self.assertEqual(list(self.dir.glob("*.broken")), [])


if __name__ == "__main__":
    unittest.main()
