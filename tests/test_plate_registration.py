from fractions import Fraction
from hashlib import sha256
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from plate_registration import contain, verified_plate


class PlateRegistrationTest(unittest.TestCase):
    def test_equal_scale_and_safe_containment(self):
        placement = contain(900, 450, 1600, 900)
        self.assertEqual((placement.x, placement.y, placement.width, placement.height), (0, 50, 1600, 800))
        odd = contain(7, 5, 720, 1280)
        self.assertEqual(odd.height / 5, odd.width / 7)
        self.assertEqual(odd.height, Fraction(3600, 7))

    def test_path_escape_and_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            plate = root / "plate.jpg"
            plate.write_bytes(b"fixture")
            digest = sha256(b"fixture").hexdigest()
            self.assertEqual(verified_plate(root, "plate.jpg", digest), b"fixture")
            with self.assertRaisesRegex(ValueError, "relative"):
                verified_plate(root, "../other.jpg", digest)
            plate.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "differ"):
                verified_plate(root, "plate.jpg", digest)


if __name__ == "__main__":
    unittest.main()
