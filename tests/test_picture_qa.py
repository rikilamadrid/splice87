#!/usr/bin/env python3
"""picture_qa.py: faults an eye stops at, on synthetic pictures. Vision results are supplied, so it runs anywhere.

    python3 tests/test_picture_qa.py
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import picture_qa as Q  # noqa: E402

W, H = Q.GRID


def frame(value=lambda x, y: 60 + (x * 7 + y * 5) % 120, black=lambda x, y: False):
    return bytes(0 if black(x, y) else value(x, y) for y in range(H) for x in range(W))


def line(s, box, c=1):
    return {"s": s, "c": c, "box": box}


class Panels(unittest.TestCase):
    def kinds(self, frames):
        return [(f["t"], f["t_end"]) for f in Q.panel_findings(frames, 25)]

    def test_a_missing_half_is_found_once_with_its_times(self):
        half = frame(black=lambda x, y: x >= W // 2)
        found = Q.panel_findings([frame()] * 25 + [half] * 10 + [frame()] * 25, 25)
        self.assertEqual([(f["t"], f["t_end"], f["level"]) for f in found], [(1.0, 1.4, "high")])
        self.assertIn("right 50%", found[0]["detail"])

    def test_a_corner_panel_seen_from_two_sides_is_one_fault(self):
        corner = frame(black=lambda x, y: x >= W // 2 or y >= H * 0.6)
        self.assertEqual(len(self.kinds([frame()] * 25 + [corner] * 10)), 1)

    def test_the_films_own_frame_a_title_on_black_night_and_full_black_are_not_faults(self):
        bars = frame(black=lambda x, y: y < 9 or y >= H - 9)
        self.assertEqual(self.kinds([bars] * 60), [])
        self.assertEqual(self.kinds([frame()] * 25 + [frame(black=lambda x, y: not (12 < x < 20 and 14 < y < 18))] * 25), [])
        self.assertEqual(self.kinds([frame()] * 25 + [frame(value=lambda x, y: 2 if x > 15 else 90)] * 25), [])
        self.assertEqual(self.kinds([frame()] * 25 + [bytes(W * H)] * 25), [])

    def test_inside_a_letterbox_a_missing_panel_still_shows(self):
        bars = frame(black=lambda x, y: y < 9 or y >= H - 9)
        broken = frame(black=lambda x, y: y < 9 or y >= H - 9 or x < W // 2)
        self.assertEqual(self.kinds([bars] * 60 + [broken] * 10), [(2.4, 2.8)])


class Text(unittest.TestCase):
    def rows(self, n, text, faces=()):
        return [{"t": i / 2, "text": text if i < n else [], "faces": [list(f) for f in faces]} for i in range(n + 2)]

    def find(self, rows, size=(1920, 1080)):
        return {f["kind"]: f for f in Q.text_findings(rows, 2.0, size)}

    def test_text_over_a_face_and_not_beside_it(self):
        text = [line("THE LAST DANCE", [0.3, 0.3, 0.4, 0.08])]
        hit = self.find(self.rows(12, text, [(0.4, 0.28, 0.1, 0.18, 0.9)]))["text-on-face"]
        self.assertEqual((hit["level"], hit["t"]), ("high", 0.0))
        self.assertNotIn("text-on-face", self.find(self.rows(12, text, [(0.8, 0.28, 0.1, 0.18, 0.9)])))

    def test_a_card_is_read_as_a_whole(self):
        card = [line("THE SUMMIT OF THE DAY AT NOON", [0.1, 0.2, 0.5, 0.05]),
                line("PUBLISHED AT THE OLD HUT ABOVE THE RIVER", [0.1, 0.4, 0.6, 0.05])]
        hit = self.find(self.rows(4, card))["text-too-brief"]
        self.assertEqual(hit["level"], "high")
        self.assertIn("15 words", hit["detail"])
        self.assertNotIn("text-too-brief", self.find(self.rows(16, card)))

    def test_signs_in_the_scene_and_doubtful_reads_are_not_titles(self):
        moving = [{"t": i / 2, "faces": [], "text": [line("FRESH BREAD AND CAKES", [0.1, 0.3 + i * 0.02, 0.3, 0.05])]}
                  for i in range(3)]
        self.assertEqual(self.find(moving), {})
        self.assertEqual(self.find(self.rows(2, [line("FRESH BREAD AND CAKES", [0.1, 0.3, 0.3, 0.05], c=0.5)])), {})

    def test_subtitles_follow_speech_in_one_language(self):
        two = [line("The ferry leaves at seven!", [0.35, 0.82, 0.3, 0.05]), line("Le bac part à sept !", [0.36, 0.9, 0.28, 0.05])]
        self.assertNotIn("text-too-brief", self.find(self.rows(4, two)))
        long = [line("unless the tide turns first nobody will reach the lighthouse before dark", [0.1, 0.82, 0.8, 0.05])]
        self.assertIn("characters a second", self.find(self.rows(3, long))["text-too-brief"]["detail"])

    def test_small_text_is_judged_on_the_delivered_size(self):
        self.assertIn("text-too-small", self.find(self.rows(20, [line("HARBOUR GATE", [0.1, 0.1, 0.1, 0.016])])))
        self.assertNotIn("text-too-small", self.find(self.rows(20, [line("HARBOUR GATE", [0.1, 0.1, 0.1, 0.03])])))

    def test_cut_faces(self):
        rows = [{"t": 0, "faces": [[0.4, 0.0, 0.1, 0.2, 0.9]]}, {"t": 9, "faces": [[0.4, 0.2, 0.1, 0.2, 0.9]]}]
        self.assertEqual([(f["t"], f["kind"]) for f in Q.face_findings(rows)], [(0, "face-cut")])


class Vision(unittest.TestCase):
    """The helper is replaced by a script: what matters is what is believed when it fails."""

    def run_with(self, body):
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / "vision"
            exe.write_text(f"#!{sys.executable}\nimport json, sys\nc, p, a, b, fps, _ = open(sys.argv[1]).read().split('\\t')\n"
                           "t, out = float(a), open(sys.argv[2], 'w')\nwhile t <= float(b):\n"
                           f"    row = {{'t': t, 'faces': [], 'text': []}}\n    {body}\n"
                           "    out.write(json.dumps(row) + '\\n')\n    t += 1 / float(fps)\n")
            exe.chmod(0o755)
            with mock.patch("swift_tools.compiled", lambda *a, **k: str(exe)):
                return Q.vision(Path(d) / "film.mp4", 65.3)

    def test_every_sample_once_across_the_parallel_parts(self):
        times = [r["t"] for r in self.run_with("pass")]
        self.assertEqual(times, [i / 2 for i in range(len(times))])
        self.assertGreater(times[-1], 64.5)

    def test_frames_vision_could_not_read_are_not_frames_without_faces(self):
        for body in ("row['failed'] = True", "sys.exit(3)", "sys.exit(0)"):
            with self.subTest(body), self.assertRaises(Q.QAError):
                self.run_with(body)


class Pictures(unittest.TestCase):
    def scene(self, k):
        return frame(value=lambda x, y: 30 + (x * x * (k + 2) + y * y * (k + 5) + x * y * k) % 200)

    def test_a_picture_that_returns_is_reported_once(self):
        scenes = [self.scene(k) for k in range(12)]
        film = [s for k in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 0, 10) for s in [scenes[k]] * 50]
        found = Q.repeated(film, 25)
        self.assertEqual(len(found), 1)
        self.assertAlmostEqual(found[0]["other_t"] - found[0]["t"], 20, delta=1)

    def test_changes_name_only_the_corrected_seconds_also_when_the_length_moved(self):
        a = [self.scene(i // 25) for i in range(250)]
        fixed = a[:100] + [self.scene(40)] * 25 + a[125:]
        self.assertEqual(Q.changes(a, a, 25), [])
        self.assertEqual(Q.changes(a, fixed, 25), [[4.0, 5.0]])
        longer = a[:100] + [self.scene(41)] * 40 + a[125:]
        self.assertEqual(Q.changes(a, longer, 25), [[4.0, 5.6]])


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class Command(unittest.TestCase):
    def test_a_real_file_is_read_and_the_gaps_are_named(self):
        with tempfile.TemporaryDirectory() as d:
            film = Path(d) / "film.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=4", "-vf",
                            "drawbox=x=160:y=0:w=160:h=180:color=black:t=fill:enable='between(t,2,2.5)'", "-pix_fmt", "yuv420p",
                            str(film)], check=True)
            p = subprocess.run([sys.executable, str(SCRIPTS / "picture_qa.py"), str(film), "--out", d, "--no-vision",
                                "--against", str(film), "--json"], capture_output=True, text=True)
            rep = json.loads(p.stdout)
            self.assertEqual(p.returncode, 2, p.stderr)
            self.assertEqual([f["kind"] for f in rep["findings"] if f["level"] == "high"], ["panel-black"])
            self.assertAlmostEqual(rep["findings"][0]["t"], 2.0, delta=0.1)
            self.assertEqual(rep["since"]["changed"], [])
            self.assertTrue(any("Vision did not run" in x for x in rep["not_judged"]))
            self.assertIn("Not judged by this tool", (Path(d) / "film.picture-qa.md").read_text())
            for name in ("sound-runs-on.mp4", "sound-runs-on.mkv"):
                longer = Path(d) / name
                subprocess.run(["ffmpeg", "-v", "error", "-i", str(film), "-f", "lavfi", "-i", "sine=duration=6", "-c:v", "copy",
                                str(longer)], check=True)
                rep = Q.inspect(longer, use_vision=False)
                self.assertEqual(rep["frames"], 100, name)
                self.assertEqual([(f["t"], f["level"]) for f in rep["findings"] if f["kind"] == "picture-ends"], [(4.0, "high")])
            self.assertNotIn("picture-ends", [f["kind"] for f in Q.inspect(film, use_vision=False)["findings"]])
            half = Path(d) / "half.mkv"
            subprocess.run(["ffmpeg", "-v", "error", "-i", str(film), "-c", "copy", str(half)], check=True)
            half.write_bytes(half.read_bytes()[:half.stat().st_size // 2])
            p = subprocess.run([sys.executable, str(SCRIPTS / "picture_qa.py"), str(half), "--out", d, "--no-vision"],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 1, "half a film is not a clean film")
            variable = Path(d) / "vfr.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-i", str(film), "-vf", "select='gt(t,1.9)+not(mod(n,5))'", "-fps_mode", "vfr",
                            str(variable)], check=True)
            rep = Q.inspect(variable, use_vision=False)
            self.assertAlmostEqual(next(f["t"] for f in rep["findings"] if f["level"] == "high"), 2.0, delta=0.15)
            broken = Path(d) / "no.mp4"
            broken.write_bytes(b"x")
            self.assertEqual(subprocess.run([sys.executable, str(SCRIPTS / "picture_qa.py"), str(broken), "--out", d],
                                            capture_output=True).returncode, 1)


if __name__ == "__main__":
    unittest.main()
