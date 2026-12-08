"""Generated plates for the Blender pilot, with no Blender executable."""
from fractions import Fraction
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import blender_frames as frames


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def fixture_png(first_alpha=0, last_alpha=0, first_rgb=(154, 95, 55)):
    width, height = frames.WIDTH, frames.HEIGHT
    pixels = bytearray(width * height * 4)
    for name, alpha in (("stroke", 255), ("first", first_alpha), ("last", last_alpha)):
        cx, cy = frames.ANCHORS[name]
        rgb = first_rgb if name == "first" else (154, 95, 55)
        for y in range(cy - 12, cy + 12):
            i = (y * width + cx - 12) * 4
            pixels[i:i + 24 * 4] = bytes((*rgb, alpha)) * 24
    stride = width * 4
    scanlines = b"".join(b"\x00" + row for row in
                         (pixels[i:i + stride] for i in range(0, len(pixels), stride)))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(scanlines)) + chunk(b"IEND", b""))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg tools are required")
class BlenderFrames(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        clear, solid, partial, return_fill = [fixture_png(a, b) for a, b in ((0, 0), (255, 0), (128, 0), (0, 255))]
        for frame in range(1, frames.COUNT + 1):
            picture = solid if 13 <= frame <= 24 else partial if 25 <= frame <= 32 else return_fill if frame >= 41 else clear
            frames.frame_path(self.root, frame).write_bytes(picture)

    def test_exact_rate_and_alpha_survive_prores_handoff(self):
        observations = frames.verify_anchors(self.root)
        self.assertEqual(observations["25"]["first"], 128)
        self.assertEqual(observations["41"]["last"], 255)
        from backends import Unsupported, kdenlive_mlt

        scene = self.root / "fixture.blend"
        scene.write_bytes(b"synthetic stand-in for an editable source")
        for rate in (Fraction(24), Fraction(30000, 1001)):
            with self.subTest(rate=rate):
                output = self.root / f"{rate.numerator}.mov"
                plate = frames.inspect_plate(self.root, rate, output)
                self.assertEqual((plate["frames"], plate["rate"], plate["alpha"]), (48, str(rate), "straight"))
                self.assertGreaterEqual(plate["anchors"]["13"]["first"], 240)
                self.assertLessEqual(plate["composite_sample_max_rgb_delta"], 16)
                handoff = frames.production_handoff(scene, output, rate)
                self.assertEqual(handoff["clips"][0]["editable_source"]["path"], scene.name)
                self.assertEqual(handoff["media"][0]["provenance"]["class"], "original")
                clock = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                                 "-show_entries", "stream=time_base", "-of", "json", str(output)])
                self.assertEqual(Fraction(json.loads(clock)["streams"][0]["time_base"]), Fraction(1, 120000))
                mlt = kdenlive_mlt.compile_plan(handoff, self.root)
                if rate == 24:
                    self.assertNotIsInstance(mlt, Unsupported)
                    self.assertEqual(mlt[0]["clips"][0]["track"], "V3")
                else:
                    self.assertIsInstance(mlt, Unsupported)
                    self.assertIn("integer timeline rate", mlt.reason)
                with self.assertRaises(FileExistsError):
                    frames.inspect_plate(self.root, rate, output)

    def test_premultiplied_color_in_straight_alpha_png_is_rejected(self):
        frames.frame_path(self.root, 25).write_bytes(fixture_png(128, first_rgb=(77, 48, 28)))
        with self.assertRaisesRegex(ValueError, "partial fill RGB"):
            frames.verify_anchors(self.root)
        encoded = self.root / "bad.mov"
        with self.assertRaisesRegex(ValueError, "partial fill RGB"):
            frames.inspect_plate(self.root, Fraction(24), encoded)
        self.assertFalse(encoded.exists())

    def test_truncated_frame_and_wrong_exposure_are_rejected(self):
        path = frames.frame_path(self.root, 13)
        original = path.read_bytes()
        digest = frames.digest_frame(path)
        path.write_bytes(original[:-12])
        with self.assertRaisesRegex(ValueError, "missing PNG end marker"):
            frames.digest_frame(path)
        path.write_bytes(fixture_png())
        self.assertNotEqual(digest, frames.digest_frame(path))
        with self.assertRaisesRegex(ValueError, "frame 13: first alpha"):
            frames.verify_anchors(self.root)


if __name__ == "__main__":
    unittest.main()
