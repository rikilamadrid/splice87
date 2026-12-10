"""Regression cases for native exposure packaging."""
import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest
import wave
import xml.etree.ElementTree as ET
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pencil2d_exposures import package


PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a0uQAAAAASUVORK5CYII="
)


class PencilExposureTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "draw.png").write_bytes(PIXEL)
        self.spec = self.root / "spec.json"
        self.output = self.root / "test.pclx"
        self.view = {"width": 4, "height": 4, "fps": 24, "frames": 2,
                     "layers": [{"name": "Drawing", "exposures": [{"frame": 0, "asset": "draw.png", "x": 1, "y": 2}]}]}

    def pack(self):
        self.spec.write_text(json.dumps(self.view))
        return package(self.spec, self.output)

    def test_native_layers_sound_and_checkpoint_integrity(self):
        sound = self.root / "take.wav"
        with wave.open(str(sound), "wb") as stream:
            stream.setparams((1, 2, 48_000, 0, "NONE", "not compressed"))
            stream.writeframes(b"\0" * 8000)
        self.view["audio"] = sound.name
        self.assertEqual(self.pack(), 2)
        with ZipFile(self.output) as project:
            self.assertIsNone(project.testzip())
            xml = ET.fromstring(project.read("main.xml"))
            self.assertEqual(xml.find("projectdata/markOutFrame").get("value"), "2")
            drawing = xml.find("object/layer[@type='1']/image")
            self.assertEqual((drawing.get("frame"), drawing.get("topLeftX"), drawing.get("topLeftY")),
                             ("1", "-1", "0"))
            self.assertEqual(project.read("data/" + drawing.get("src")), PIXEL)
            self.assertEqual(project.read("data/reference.wav"), sound.read_bytes())
        checkpoint = self.output.read_bytes()
        with self.assertRaises(FileExistsError):
            self.pack()
        self.assertEqual(self.output.read_bytes(), checkpoint)

    def test_reject_duplicate_hold_or_escaped_asset(self):
        exposures = self.view["layers"][0]["exposures"]
        exposures.append({"frame": 0, "asset": "draw.png"})
        with self.assertRaisesRegex(ValueError, "ordered"):
            self.pack()
        exposures.pop()
        exposures[0]["asset"] = "../draw.png"
        with self.assertRaisesRegex(ValueError, "relative"):
            self.pack()
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
