#!/usr/bin/env python3
"""Title hold measured on the decoded export (scripts/title_hold.py, story_review.py qa --export).

Fixtures are generated with ffmpeg only: synthetic "text" (rows of filled strokes drawn with drawbox, four word
blocks) fading or cutting over a plain picture, encoded to H.264 and decoded back. No real media, no names.

    python3 tests/test_title_hold.py
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import motion_kit as mk  # noqa: E402
import motion_lifecycle as life  # noqa: E402
import story_review as sr  # noqa: E402
import title_hold as th  # noqa: E402

SCRIPT = HERE.parent / "scripts" / "title_hold.py"
STORY = HERE.parent / "scripts" / "story_review.py"
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
FPS = 30
BOX = (60, 260, 240, 80)                # the title's box in a 360x640 vertical frame


def strokes(box, color):
    """Four word blocks of three horizontal strokes each: synthetic text, glyph-like edges, deterministic."""
    x, y, w, h = box
    out = []
    bw = (w - 30) // 4
    for i in range(4):
        for j in range(3):
            out.append(f"drawbox=x={x + 6 + i * (bw + 6)}:y={y + 8 + j * 24}:w={bw}:h=12:color={color}@1:t=fill:replace=1")
    return ",".join(out)


def make_title(path, size=(360, 640), box=BOX, fade_in=(1.0, 0.5), out_at=4.0, out_d=0.5, dur=6.0,
               ground="0x303030", ink="white", subject=None):
    """A title over a plain ground: fades in from fade_in[0] over fade_in[1] s, leaves at out_at with a fade of out_d s
    (0: a one-frame cut). `subject` is an x,y,w,h box drawn over the title, as a subject in front of the text."""
    return make_titles(path, [(fade_in, out_at, out_d)], size, box, dur, ground, ink, subject)


def make_titles(path, segments, size=(360, 640), box=BOX, dur=6.0, ground="0x303030", ink="white", subject=None):
    """Several titles one after another in the same box: each segment is ((in_at, in_d), out_at, out_d); a duration of
    0 is a one-frame cut in or out."""
    W, H = size
    graph, prev = f"color=c={ground}:s={W}x{H}:r={FPS}:d={dur}[v0]", "v0"
    for n, ((in_at, in_d), out_at, out_d) in enumerate(segments):
        layer = f"color=c=black@0:s={W}x{H}:r={FPS}:d={dur},format=rgba,{strokes(box, ink)}"
        if in_d:
            layer += f",fade=t=in:st={in_at}:d={in_d}:alpha=1"
        if out_d:
            layer += f",fade=t=out:st={out_at}:d={out_d}:alpha=1"
        enable = []
        if not in_d:
            enable.append(f"gte(t,{in_at})")
        if not out_d:
            enable.append(f"lt(t,{out_at})")
        over = "overlay=shortest=1" + (f":enable='{'*'.join(enable)}'" if enable else "")
        graph += f";{layer}[t{n}];[{prev}][t{n}]{over}[v{n + 1}]"
        prev = f"v{n + 1}"
    graph += f";[{prev}]null"
    if subject:
        sx, sy, sw, sh = subject
        graph += f",drawbox=x={sx}:y={sy}:w={sw}:h={sh}:color=0x806040@1:t=fill"
    graph += ",format=yuv420p"
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-filter_complex", graph, "-c:v", "libx264", "-crf", "16",
                        "-pix_fmt", "yuv420p", "-r", str(FPS), str(path)], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr[-600:])
    return path


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe needed")
class DecodedHold(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="title-hold-"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def m(self, path, words=4, t0=1.0, t1=4.5, box=BOX):
        return th.measure(path, box, t0, t1, words)

    def test_a_faded_title_reports_entrance_exit_and_hold_against_reading_time(self):
        p = make_title(self.tmp / "fade.mp4")                  # readable from 1.5 s, leaves from 4.0 s
        r = self.m(p)
        self.assertEqual(r["status"], "pass", r)
        self.assertAlmostEqual(r["entrance_complete_s"], 1.5, delta=2 / FPS)
        self.assertAlmostEqual(r["exit_start_s"], 4.0, delta=2 / FPS)
        self.assertAlmostEqual(r["hold_s"], 2.5, delta=3 / FPS)
        self.assertEqual(r["need_s"], life.reading_time(4))
        self.assertTrue(r["exit_kind"].startswith("fade"), r["exit_kind"])
        self.assertAlmostEqual(r["exit_s"], 0.5, delta=3 / FPS)
        self.assertAlmostEqual(r["entrance_s"], 0.5, delta=3 / FPS)

    def test_a_short_hold_fails_with_its_numbers(self):
        p = make_title(self.tmp / "short.mp4", out_at=3.0)      # readable 1.5-3.0 s: 1.5 s against 2.2 s
        r = self.m(p, t1=3.5)
        self.assertEqual(r["status"], "fail", r)
        self.assertAlmostEqual(r["hold_s"], 1.5, delta=3 / FPS)
        self.assertIn("2.2s", r["why"])

    def test_the_hold_is_the_readable_part_not_the_time_on_screen(self):
        # on screen 1.0-4.0 s (3.0 s, enough for 4 words over the whole time) but fading in for 1.2 s: 1.8 s readable
        p = make_title(self.tmp / "slowin.mp4", fade_in=(1.0, 1.2), out_at=4.0, out_d=0)
        r = self.m(p, t1=4.0)
        self.assertEqual(r["status"], "fail", r)
        self.assertAlmostEqual(r["hold_s"], 1.8, delta=3 / FPS)
        self.assertEqual(r["exit_kind"], "cut")

    def test_dark_text_on_a_light_picture_is_measured_too(self):
        p = make_title(self.tmp / "dark.mp4", ground="0xe0e0e0", ink="0x101010")
        r = self.m(p)
        self.assertEqual(r["status"], "pass", r)
        self.assertAlmostEqual(r["hold_s"], 2.5, delta=3 / FPS)

    def test_a_box_without_a_title_is_unmeasured_never_passed(self):
        p = make_title(self.tmp / "fade.mp4")
        r = self.m(p, box=(60, 500, 240, 80))
        self.assertEqual(r["status"], "unmeasured", r)
        self.assertEqual(th.verdict(r), "unmeasured")

    def test_a_window_that_misses_the_exit_is_unmeasured(self):
        p = make_title(self.tmp / "long.mp4", out_at=5.8, out_d=0.1, dur=6.0)
        r = th.measure(p, BOX, 1.0, 3.0, 4)                     # the window ends at 3.5 s, the title stays to 5.8 s
        self.assertEqual(r["status"], "unmeasured", r)

    def test_text_behind_a_subject_is_measured_on_its_visible_part_and_held_to_the_vertical_threshold(self):
        p = make_title(self.tmp / "behind.mp4", subject=(150, 240, 70, 140))
        titles = [dict(id="t", box=list(BOX), t0=1.0, t1=4.5, words=4, behind_subject=True, readable_share=0.45)]
        r = th.measure_titles(p, titles)[0]
        self.assertEqual(r["status"], "pass", r)               # the visible part holds long enough
        self.assertEqual(r["behind_subject"]["orientation"], "vertical")
        self.assertEqual(r["behind_subject"]["status"], "fail", "45 % read poorly in vertical (#50)")
        self.assertEqual(th.verdict(r), "fail")
        titles[0]["readable_share"] = 0.6
        self.assertEqual(th.verdict(th.measure_titles(p, titles)[0]), "pass")

    def test_a_cold_open_title_is_measured_from_frame_0_like_the_same_title_later(self):
        # cut in, readable 2.04 s, then a 0.3 s fade; 2 words need 1.6 s. At t=0 and at t=1 it must pass alike.
        for at in (0.0, 1.0):
            with self.subTest(at=at):
                p = make_title(self.tmp / f"cold{at}.mp4", fade_in=(at, 0), out_at=at + 2.04, out_d=0.3)
                r = th.measure(p, BOX, at, at + 2.34, 2)
                self.assertEqual(r["status"], "pass", r)
                self.assertAlmostEqual(r["hold_s"], 2.04, delta=2 / FPS)
                self.assertAlmostEqual(r["entrance_complete_s"], at, delta=1 / FPS)
                self.assertEqual(r["entrance"], "start-of-export" if at == 0 else "measured")

    def test_two_adjacent_titles_in_one_box_are_each_measured_on_their_own_interval(self):
        # A: fades in 0.5-0.8 s, cut out at 2.6 s (1.8 s readable, 2 words need 1.6 s). B: a 0.1 s flash at 2.8 s.
        # Widened by 0.5 s, B's window would start inside A's hold and lock onto it.
        p = make_titles(self.tmp / "adjacent.mp4", [((0.5, 0.3), 2.6, 0), ((2.8, 0), 2.9, 0)], dur=4.0)
        titles = [dict(id="a", box=list(BOX), t0=0.5, t1=2.6, words=2),
                  dict(id="b", box=list(BOX), t0=2.8, t1=2.9, text="Flash")]
        a, b = th.measure_titles(p, titles)
        self.assertEqual(a["status"], "pass", a)
        self.assertAlmostEqual(a["hold_s"], 1.8, delta=2 / FPS)
        self.assertEqual(b["status"], "fail", b)
        self.assertEqual(b["words"], 1, "the word count comes from the text")
        self.assertAlmostEqual(b["entrance_complete_s"], 2.8, delta=1 / FPS)
        self.assertAlmostEqual(b["hold_s"], 0.1, delta=1 / FPS)
        self.assertEqual(th.neighbours(titles[1], titles), (2.6, None))
        self.assertEqual(b["window_s"][0], 2.6, "B's window starts where A's plan time ends, not 0.5 s before B")
        self.assertEqual(a["window_s"][1], 2.8, "A's window ends where B starts")

    def test_a_title_without_words_or_text_is_unmeasured_not_passed(self):
        p = make_title(self.tmp / "fade.mp4")
        r = th.measure_titles(p, [dict(id="t", box=list(BOX), t0=1.0, t1=4.5)])[0]
        self.assertEqual(r["status"], "unmeasured", r)
        self.assertIn("no word count", r["why"])
        self.assertEqual(th.word_count({"text": "Four synthetic test words"}), 4)
        self.assertEqual(th.word_count({"words": 3, "text": "ignored"}), 3)
        self.assertIsNone(th.word_count({"text": "  "}))

    def test_a_title_never_fully_readable_says_so(self):
        # the reference frame is always readable against itself, so force the empty case: no frame can reach the bar
        p = make_title(self.tmp / "fade.mp4")
        saved = th.FULL_SHARE
        th.FULL_SHARE = 1.01
        try:
            r = th.measure(p, BOX, 1.0, 4.5, 4)
        finally:
            th.FULL_SHARE = saved
        self.assertEqual(r["status"], "unmeasured", r)
        self.assertIn("never fully readable", r["why"])
        self.assertNotIn("max()", r["why"])

    def test_cli_exit_codes_and_json(self):
        p = make_title(self.tmp / "fade.mp4")
        args = [sys.executable, str(SCRIPT), str(p), "--box", ",".join(map(str, BOX)), "--window", "1-4.5", "--json"]
        r = subprocess.run(args + ["--words", "4"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["titles"][0]["status"], "pass")
        r = subprocess.run(args + ["--words", "10"], capture_output=True, text=True)     # 10 words need 4.0 s
        self.assertEqual(r.returncode, 2, r.stdout)
        r = subprocess.run([sys.executable, str(SCRIPT), str(self.tmp / "absent.mp4"), "--box", "1,1,9,9",
                            "--window", "0-1"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("Traceback", r.stderr)


def title(id_, t0, t1, **kw):
    return {**dict(kind="mov", role="title", id=id_, t0=t0, t1=t1, box=list(BOX), font_px=64, words=4),
            "in": 0.5, "out": 0.5, **kw}


def plan(video, size=(360, 640)):
    return dict(size=list(size), fps=FPS, video=video, audio=[])


def picture(id_, t0, t1):
    return dict(kind="photo", id=id_, src=f"{id_}.jpg", t0=t0, t1=t1, motion=[{"prop": "scale"}])


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe needed")
class StoryQaExport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="title-hold-qa-"))
        cls.good = make_title(cls.tmp / "good.mp4")
        cls.short = make_title(cls.tmp / "short.mp4", out_at=3.0)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_qa(self, p, export, *extra):
        f = self.tmp / "plan.json"
        f.write_text(json.dumps(p))
        r = subprocess.run([sys.executable, str(STORY), "qa", str(f), "--export", str(export), *extra],
                           capture_output=True, text=True)
        return r

    def test_qa_export_reports_each_title_with_numbers(self):
        # the plan says 1.0-4.5 s with 0.5 s entrance and exit: 2.5 s planned, which passes the plan check too
        p = plan([picture("a", 0, 6), title("t", 1.0, 4.5, anchor="a")])
        r = self.run_qa(p, self.good)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("TITLE PASS", r.stdout)
        self.assertIn("hold 2.", r.stdout)
        r = self.run_qa(p, self.good, "--json")
        doc = json.loads(r.stdout)
        self.assertEqual(doc["title_hold"][0]["id"], "t")
        self.assertEqual(doc["title_hold"][0]["status"], "pass")

    def test_an_export_that_cuts_the_hold_short_blocks_even_when_the_plan_was_right(self):
        p = plan([picture("a", 0, 6), title("t", 1.0, 4.5, anchor="a")])
        self.assertNotIn("title-dwell", [f["code"] for f in sr.qa(p, p["video"][:1], p["video"][1:])])
        r = self.run_qa(p, self.short, "--json")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        doc = json.loads(r.stdout)
        f = next(f for f in doc["findings"] if f["code"] == "title-hold-export")
        self.assertEqual(f["severity"], "fail")
        self.assertIn("need 2.2s", f["message"])

    def test_a_plan_box_is_scaled_to_the_export_size(self):
        p = plan([picture("a", 0, 6), title("t", 1.0, 4.5, anchor="a", box=[b * 3 for b in BOX], font_px=192)],
                 size=(1080, 1920))
        found, held = sr.export_titles(p, p["video"][1:], self.good)
        self.assertEqual(held[0]["status"], "pass", held)
        self.assertEqual(found, [])

    def test_the_word_count_comes_from_the_text_and_without_either_the_title_blocks(self):
        p = plan([picture("a", 0, 6), title("t", 1.0, 4.5, anchor="a", words=None, text="Four synthetic test words")])
        found, held = sr.export_titles(p, p["video"][1:], self.good)
        self.assertEqual((held[0]["status"], held[0]["words"], found), ("pass", 4, []))
        p = plan([picture("a", 0, 6), title("t", 1.0, 4.5, anchor="a", words=None)])
        found, _ = sr.export_titles(p, p["video"][1:], self.good)
        self.assertEqual([(f["code"], f["severity"]) for f in found], [("title-hold-unmeasured", "fail")])

    def test_a_title_behind_a_subject_needs_more_in_front_of_it_in_vertical(self):
        p = plan([picture("a", 0, 6), title("t", 1.0, 4.5, anchor="a", behind_subject=True, readable_share=0.45)])
        found, _ = sr.export_titles(p, p["video"][1:], self.good)
        self.assertEqual([(f["code"], f["severity"]) for f in found], [("title-behind-subject", "fail")])


class Thresholds(unittest.TestCase):
    def test_vertical_text_behind_a_subject_has_its_own_stricter_threshold(self):
        v, h = life.behind_readable(True), life.behind_readable(False)
        self.assertGreater(v["min"], 0.40, "40 % passed and read poorly in vertical (#50)")
        self.assertGreater(v["min"], h["min"])
        self.assertGreater(v["warn"], v["min"])
        self.assertEqual((mk.READABLE_MIN, mk.READABLE_WARN), (h["min"], h["warn"]))
        self.assertEqual((mk.READABLE_MIN_VERTICAL, mk.READABLE_WARN_VERTICAL), (v["min"], v["warn"]))
        self.assertEqual(th.behind_subject_check(0.45, False)["status"], "warn")
        self.assertEqual(th.behind_subject_check(0.45, True)["status"], "fail")
        self.assertEqual(th.behind_subject_check(None, True)["status"], "unchecked")

    def test_the_hold_rule_is_the_lifecycle_reading_time(self):
        self.assertIs(th.lifecycle, life)
        self.assertIs(sr.title_hold, th)


if __name__ == "__main__":
    unittest.main()
