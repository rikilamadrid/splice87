from array import array
from contextlib import contextmanager
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import music_composition as composition


def example(root):
    rate = 8000
    cues = [0.4, 1.2, 1.53, 2.45, 2.55, 3.18, 3.69, 4.12, 4.83, 5.26, 6.72]
    samples = array("h", (int(sum(16000 * math.sin(2 * math.pi * 280 * t) * (1-(t-cue)*25)
                                  for cue in cues if 0 <= t-cue < 0.04))
                           for i in range(8*rate) for t in (i/rate,)))
    delay = round(0.18*rate)
    for name, audio in (("master.wav", samples), ("delayed.wav", array("h", [0])*delay + samples[:-delay])):
        with wave.open(str(root / name), "wb") as stream:
            stream.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            stream.writeframes(audio.tobytes())
    for name, background in (("camera-a.mp4", "red"), ("camera-b.mp4", "blue")):
        composition.ffmpeg("-f", "lavfi", "-i", f"color={background}:s=320x180:r=24:d=4",
                           "-vf", "drawbox=x=200:y=30:w=20:h=30:color=white:t=fill",
                           "-c:v", "libx264", "-threads", "2", str(root / name))
    # Rasterized white letterforms on a black matte, equivalent to a production title asset.
    pixels = bytes(255 if 30 < y < 150 and (95 < x < 128 or 185 < x < 218 or (
        78 < y < 100 and 95 < x < 218)) else 0 for y in range(180) for x in range(320))
    (root / "title.pgm").write_bytes(b"P5\n320 180\n255\n" + pixels)
    plan = root / "example.json"
    shutil.copyfile(Path(__file__).resolve().parents[1] / "examples/music-composition.json", plan)
    return plan


@contextmanager
def test_scratch(*args, **kwargs):
    class Job:
        def __fspath__(self):
            return self.path

        def check(self):
            pass

    with tempfile.TemporaryDirectory() as folder:
        job = Job()
        job.path = folder
        yield job


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg needed")
class MusicComposition(unittest.TestCase):
    def test_synthetic_edit_and_measured_sync(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            plan = example(root)
            sync = composition.align(root / "master.wav", root / "delayed.wav", 1, 4, 0.5)
            self.assertAlmostEqual(sync["offset_seconds"], 0.18, delta=0.01)
            out = root / "render.mp4"
            with patch.object(composition.storage, "gate"), patch.object(composition.scratch, "job_dir", test_scratch):
                result = composition.render(plan, out)
            self.assertEqual(result["cuts"], 3)
            self.assertAlmostEqual(result["duration"], 3, places=1)
            streams = composition.probe(out)["streams"]
            self.assertEqual({stream["codec_type"] for stream in streams}, {"audio", "video"})

            def frame(at):
                return subprocess.check_output(["ffmpeg", "-v", "error", "-ss", str(at), "-i", str(out),
                                                "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])

            def rgb(data, x, y):
                index = 3 * (y*320 + x)
                return tuple(data[index:index+3])

            grey = rgb(frame(0.04), 10, 10)
            red = rgb(frame(0.92), 10, 10)
            self.assertLess(max(grey) - min(grey), 30)
            self.assertGreater(red[0] - red[2], 130)
            collage = frame(1.45)
            self.assertGreater(rgb(collage, 135, 125)[0] - rgb(collage, 135, 125)[2], 130)
            self.assertGreater(rgb(collage, 305, 125)[2] - rgb(collage, 305, 125)[0], 130)
            def yellow_count(data):
                return sum(r > 115 and g > 85 and g > 1.4*b
                           for r, g, b in zip(data[::3], data[1::3], data[2::3]))

            self.assertGreater(yellow_count(collage), 20)
            # The waveform is tall only in the few frames that carry a cue (2.45 s, 2.55 s), and which frame a seek
            # lands on varies between ffmpeg builds: compare the whole struck passage with the silent one before it.
            struck = max(yellow_count(frame(i / 24)) for i in range(58, 64))
            silent = max(yellow_count(frame(i / 24)) for i in range(49, 56))
            self.assertGreater(struck, silent + 4)
            title = frame(2.42)
            self.assertLess(max(rgb(title, 20, 20)), 36)
            self.assertGreater(rgb(title, 110, 125)[0], 150)


if __name__ == "__main__":
    unittest.main()
