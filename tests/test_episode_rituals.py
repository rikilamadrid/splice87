#!/usr/bin/env python3
"""Episode ritual templates: the standard-library core (easing, springs, noise, palettes, cue sheets, Venn geometry,
SVG path data) is exact and deterministic; templates validate their parameters; and, where skia-python, numpy and
ffmpeg are available, each template renders a short verified preview with neutral art and an alpha master."""
import importlib.util
import json
import math
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from episode_rituals import core as C  # noqa: E402

HAVE_RASTER = all(importlib.util.find_spec(m) for m in ("skia", "numpy")) and shutil.which("ffmpeg")
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _private_denylist_path():
    """The local private denylist, or None: SPLICE87_PRIVATE_DENYLIST, FILM_EDITOR_PRIVATE_DENYLIST, else
    ~/.splice87/private-denylist.txt when present. The file stays outside the repository."""
    for var in ("SPLICE87_PRIVATE_DENYLIST", "FILM_EDITOR_PRIVATE_DENYLIST"):
        if os.environ.get(var):
            p = Path(os.environ[var]).expanduser()
            return p if p.is_file() else None
    p = Path.home() / ".splice87" / "private-denylist.txt"
    return p if p.is_file() else None


def _load_denylist(path):
    """One case-insensitive term per line; blank lines and # comments are ignored."""
    return [w.strip() for w in Path(path).read_text(encoding="utf-8").splitlines()
            if w.strip() and not w.strip().startswith("#")]


def _denylist_hits(text, deny):
    return [w for w in deny if re.search(rf"(?i)(?<!\w){re.escape(w)}(?!\w)", text)]


def _package_text():
    pkg = ROOT / "scripts" / "episode_rituals"
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(pkg.iterdir())
                     if p.suffix in {".py", ".jsx"})


def _font_pair():
    """Any two TrueType files on the machine (the tests never ship fonts)."""
    cands = []
    for d in ("/System/Library/Fonts", "/System/Library/Fonts/Supplemental", "/usr/share/fonts"):
        p = Path(d)
        if p.exists():
            cands += sorted(p.rglob("*.ttf"))[:4]
    return (str(cands[0]), str(cands[1 if len(cands) > 1 else 0])) if cands else None


class Core(unittest.TestCase):
    def test_spring_starts_at_start_overshoots_and_settles(self):
        self.assertEqual(C.spring(0.0, 0.5, 3.0, 10.0), 3.0)
        vals = [C.spring(0.5 + i / 48, 0.5, 0.0, 1.0, freq=2.0, damping=0.3) for i in range(200)]
        self.assertGreater(max(vals), 1.0)            # elastic overshoot
        self.assertAlmostEqual(vals[-1], 1.0, places=2)

    def test_easing_endpoints_and_clamping(self):
        for f in (C.ease_out_cubic, C.ease_in_cubic, C.ease_in_out_cubic, C.ease_out_expo, C.smoothstep):
            self.assertAlmostEqual(f(0), 0.0)
            self.assertAlmostEqual(f(1), 1.0)
            self.assertAlmostEqual(f(-3), 0.0)
        self.assertAlmostEqual(C.ease_out_back(1.0), 1.0)
        self.assertEqual(C.remap(5, 0, 10, 0, 2), 1.0)
        self.assertEqual(C.remap(50, 0, 10), 1.0)

    def test_drawings_hold_on_twos(self):
        self.assertEqual(C.drawing_index(0 / 24), C.drawing_index(1 / 24))
        self.assertNotEqual(C.drawing_index(1 / 24), C.drawing_index(2 / 24))
        self.assertEqual(C.on_twos(3 / 24), 2 / 24)

    def test_noise_is_deterministic_and_bounded(self):
        a = [C.value_noise(i * 0.37, 5) for i in range(100)]
        self.assertEqual(a, [C.value_noise(i * 0.37, 5) for i in range(100)])
        self.assertTrue(all(-1 <= v <= 1 for v in a))
        self.assertNotEqual(C.wobble_radius(1.0, 1, 0), C.wobble_radius(1.0, 1, 1))  # boils per drawing

    def test_palette_requires_the_four_ritual_colours_and_hex(self):
        p = C.Palette.from_dict({"left": "#112233", "right": "#445566", "gold": "#FFCC00", "spark": "#000000",
                                 "extra": "#ABCDEF"})
        self.assertEqual(p.rgba("left")[:3], (0x11 / 255, 0x22 / 255, 0x33 / 255))
        self.assertAlmostEqual(p.rgba("extra", 0.5)[3], 0.5)
        with self.assertRaises(ValueError):
            C.Palette.from_dict({"left": "#112233"})
        with self.assertRaises(ValueError):
            C.Palette.from_dict({"left": "red", "right": "#445566", "gold": "#FFCC00", "spark": "#000000"})

    def test_cue_sheets_merge_defaults_and_keep_unknown_ids(self):
        cues = C.load_cues({"cues": [{"id": "hit", "t": 2.0}, {"id": "title", "t": 4.0, "fin_t": 5.5}]},
                           {"hit": 1.0, "enter": (0.25, 1.75)})
        self.assertEqual(cues["hit"], (2.0, None))
        self.assertEqual(cues["enter"], (0.25, 1.75))
        self.assertEqual(C.cue_end(cues, "title"), 5.5)
        self.assertEqual(C.cue_end(cues, "hit", 0.5), 2.5)

    def test_venn_geometry(self):
        (lx, ly), (rx, ry) = C.venn_centres(100, 50, 10, 1.2)
        self.assertAlmostEqual(rx - lx, 12)
        self.assertEqual(ly, ry)
        self.assertAlmostEqual(C.lens_width(10, 12), 8)
        self.assertAlmostEqual(C.lens_half_height(10, 12), 8)
        self.assertEqual(C.lens_half_height(10, 25), 0.0)

    def test_spark_is_a_closed_four_point_shape_of_the_requested_height(self):
        segs = C.spark_points(0, 0, 100)
        self.assertEqual(len(segs), 4)
        self.assertEqual(segs[0][0], segs[-1][-1])
        ys = [p[1] for s in segs for p in (s[0], s[3])]
        self.assertAlmostEqual(max(ys) - min(ys), 100)

    def test_svg_path_data_including_relative_commands_and_arcs(self):
        cmds = C.parse_svg_path("M10 10h20v20H10zm5 5l2 2 c1 1 2 2 3 3 s1 1 2 2 q1 1 2 2 t2 2")
        self.assertEqual(cmds[0], ("M", 10.0, 10.0))
        self.assertEqual(cmds[1], ("L", 30.0, 10.0))
        self.assertEqual(cmds[3], ("L", 10.0, 30.0))
        self.assertEqual(cmds[4], ("Z",))
        self.assertEqual(cmds[5], ("M", 15.0, 15.0))
        arc = C.parse_svg_path("M0 0 A10 10 0 0 1 20 0")
        self.assertTrue(all(c[0] in "MC" for c in arc))
        end = arc[-1]
        self.assertAlmostEqual(end[-2], 20.0, places=6)
        self.assertAlmostEqual(end[-1], 0.0, places=6)
        # the half circle (sweep 1, y down) passes through its top point (10, -10)
        self.assertAlmostEqual(min(c[6] for c in arc[1:]), -10.0, places=6)
        with self.assertRaises(ValueError):
            C.parse_svg_path("10 10")

    def test_package_holds_no_machine_paths(self):
        text = _package_text().lower()
        for banned in ("/users/", "/volumes/"):
            self.assertNotIn(banned, text, banned)

    def test_denylist_matcher_finds_whole_words_only(self):
        # synthetic terms: the real list is private and never lives in the repository
        deny = ["example show", "sample hero"]
        self.assertEqual(_denylist_hits("Intro of Example Show, episode 2", deny), ["example show"])
        self.assertEqual(_denylist_hits("a sample heroine", deny), [])

    def test_package_holds_no_private_terms(self):
        path = _private_denylist_path()
        if path is None:
            self.skipTest("no private denylist (SPLICE87_PRIVATE_DENYLIST or ~/.splice87/private-denylist.txt)")
        docs = [ROOT / "references" / "episode-ritual-templates.md", Path(__file__)]
        text = _package_text() + "\n".join(p.read_text(encoding="utf-8") for p in docs if p.exists())
        hits = _denylist_hits(text, _load_denylist(path))
        # report the count only, never the private terms themselves
        self.assertEqual(len(hits), 0, f"{len(hits)} private term(s) from the local denylist in the package")


class Check(unittest.TestCase):
    """`check` validates template, parameters and cues with the standard library alone."""

    VALID = {
        "opening": {"palette": {"left": "#8FA3C7", "right": "#E3A57E", "gold": "#F4C95D", "spark": "#2C2A35"},
                    "title": {"kicker": "THE SERIES", "name": "TITLE", "tagline": None},
                    "variant": {"entry": "rise", "look": "ink", "layout": "below"}, "fps": 24, "size": [1280, 720]},
        "overlap_resolution": {"palette": {"left": "#8FA3C7", "right": "#E3A57E", "gold": "#F4C95D",
                                           "spark": "#2C2A35"}, "stations": [{"year": "1900", "text": "a clue"}]},
        "board_to_world": {"strokes": [{"d": "M0 0 L10 10", "width": 4, "paint": "#2C2A35"}], "focal": [0.4, 0.6]},
        "archive": {"texts": {"title": "Episode title"}, "cues": {"plate": 4.9, "motif": [5.0, 7.4]}},
        "findings": {"discoveries": [{"title": "A first finding"}], "cues": {"d1": 2.0, "l1": 9.0}},
        "credits": {"cards": [{"kind": "note", "lines": ["x"], "bars": 2}], "bar": 2.0},
    }

    def _cli(self, *argv, params=None, cues=None):
        import contextlib
        import io
        from episode_rituals import __main__ as M
        tmp = Path(tempfile.mkdtemp(prefix="rituals-check-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        args = list(argv)
        if params is not None:
            (tmp / "p.json").write_text(json.dumps(params))
            args += ["--params", str(tmp / "p.json")]
        if cues is not None:
            (tmp / "c.json").write_text(json.dumps(cues))
            args += ["--cues", str(tmp / "c.json")]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = M.main(args)
        return rc, json.loads(buf.getvalue())

    def test_valid_parameters_pass_for_every_template(self):
        from episode_rituals.validate import TEMPLATES, validate
        self.assertEqual(sorted(self.VALID), sorted(TEMPLATES))
        for name, params in self.VALID.items():
            self.assertEqual(validate(name, params), [], name)
            rc, out = self._cli("check", "--template", name, params=params)
            self.assertEqual((rc, out["ok"]), (0, True), out)

    def test_cli_rejects_unknown_template_missing_keys_and_bad_values(self):
        rc, out = self._cli("check", "--template", "nope", params={})
        self.assertEqual(rc, 2)
        self.assertIn("unknown template", out["errors"][0])
        rc, out = self._cli("check", "--template", "opening", params={})
        self.assertEqual(rc, 2)
        self.assertIn("palette: required for opening", out["errors"])
        self.assertIn("title: required for opening", out["errors"])
        bad = dict(self.VALID["opening"], fps=0, size=[1280, "720"], palette={"left": "#zz0000"},
                   variant={"entry": "fly"}, title_notes=[4.0, 3.0, 5.0, 6.0])
        rc, out = self._cli("check", "--template", "opening", params=bad)
        text = "\n".join(out["errors"])
        for needle in ("fps: 0 is below", "size: expected [width, height]", "palette: missing",
                       "palette.left: not a hex colour", "variant.entry: 'fly'", "title_notes: times must ascend"):
            self.assertIn(needle, text)
        rc, out = self._cli("check", "--template", "opening", params=self.VALID["opening"],
                            cues={"cues": [{"id": "spark", "t": -1}, {"id": "title", "t": 4, "fin_t": 3},
                                           {"t": 2}]})
        text = "\n".join(out["errors"])
        self.assertEqual(rc, 2)
        for needle in ("cue sheet.cues[0].t: -1 is below", "fin_t 3 is before t 4", "cues[2]: missing id"):
            self.assertIn(needle, text)

    def test_template_specific_ranges(self):
        from episode_rituals.validate import validate
        self.assertTrue(any("1–4" in e for e in validate("overlap_resolution", dict(
            self.VALID["overlap_resolution"], stations=[{"text": "x"}] * 5))))
        self.assertTrue(any("strokes[0].d" in e for e in validate("board_to_world", {"strokes": [{"d": "10 10"}]})))
        self.assertTrue(any("cards[0].kind" in e for e in validate("credits", {"cards": [{"kind": "crawl"}]})))
        self.assertTrue(any("cues.l1" in e for e in validate("findings", dict(self.VALID["findings"],
                                                                               cues={"l1": "soon"}))))
        self.assertEqual(validate("opening", "not an object"), ["params: expected a JSON object, got str"])
        # previews fill placeholders: without require_content only present values are checked
        self.assertEqual(validate("opening", {}, require_content=False), [])


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg and ffprobe")
class Verify(unittest.TestCase):
    """verify() compares what decodes with what was rendered, on synthetic ffmpeg-generated files."""

    @classmethod
    def setUpClass(cls):
        import subprocess
        cls.tmp = Path(tempfile.mkdtemp(prefix="rituals-verify-"))
        cls.mp4, cls.mov = cls.tmp / "opaque.mp4", cls.tmp / "alpha.mov"
        ff = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi"]
        subprocess.run(ff + ["-i", "testsrc=size=64x48:rate=24", "-frames:v", "12", "-c:v", "libx264",
                             "-pix_fmt", "yuv420p", str(cls.mp4)], check=True)
        subprocess.run(ff + ["-i", "color=c=red@0.5:size=64x48:rate=24,format=rgba", "-frames:v", "12",
                             "-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le",
                             "-alpha_bits", "16", str(cls.mov)], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_matching_expectations_pass(self):
        from episode_rituals import encode as E
        v = E.verify(self.mp4, {"frames": 12, "width": 64, "height": 48, "fps": 24, "codec": "h264", "alpha": False})
        self.assertTrue(v["ok"], v)
        self.assertEqual(v["frames"], 12)
        va = E.verify(self.mov, {"frames": 12, "width": 64, "height": 48, "fps": 24, "codec": "prores",
                                 "alpha": True})
        self.assertTrue(va["ok"], va)
        self.assertTrue(E.has_alpha(va["pix_fmt"]))

    def test_differences_fail_with_reasons(self):
        from episode_rituals import encode as E
        v = E.verify(self.mp4, {"frames": 13, "width": 32, "height": 48, "fps": 25})
        self.assertFalse(v["ok"])
        text = " ".join(v["mismatches"])
        for needle in ("frames: expected 13", "width: expected 32", "fps: expected 25"):
            self.assertIn(needle, text)
        self.assertNotIn("height", text)
        no_alpha = E.verify(self.mp4, {"alpha": True})
        self.assertFalse(no_alpha["ok"])
        self.assertIn("alpha", no_alpha["mismatches"][0])

    def test_missing_and_truncated_files_fail(self):
        from episode_rituals import encode as E
        self.assertFalse(E.verify(self.tmp / "absent.mov", {"alpha": True})["ok"])
        cut = self.tmp / "cut.mov"
        data = self.mov.read_bytes()
        cut.write_bytes(data[: len(data) // 3])
        self.assertFalse(E.verify(cut, {"frames": 12, "alpha": True})["ok"])


@unittest.skipUnless(HAVE_RASTER and _font_pair(), "needs skia-python, numpy, ffmpeg and two TrueType fonts")
class Render(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rituals-"))
        sans, serif = _font_pair()
        self.fonts = {"sans": sans, "serif": serif}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _preview(self, name, alpha=False, params=None):
        from episode_rituals import __main__ as M
        from episode_rituals import encode as E
        from episode_rituals import render as RN
        tpl = M.build(name, params or {}, None, self.fonts)
        tpl.duration = min(tpl.duration, 2.0) if name != "opening" else tpl.duration
        out = self.tmp / f"{name}.mp4"
        mov = self.tmp / f"{name}.mov" if alpha else None
        info = RN.render(tpl, out, out_alpha=mov, scale=0.25, progress=False)
        self.assertTrue(all(c["ok"] for c in info["verify"]), info["verify"])
        self.assertEqual(info["verify"][0]["frames"], info["frames"])
        self.assertEqual(sorted(x.name for x in self.tmp.iterdir() if ".partial" in x.name), [])
        v = E.verify(out)
        self.assertTrue(v["ok"], v)
        self.assertEqual(v["codec"], "h264")
        self.assertEqual(v["pix_fmt"], "yuv420p")
        if alpha:
            va = E.verify(mov)
            self.assertTrue(va["ok"], va)
            self.assertTrue(va["pix_fmt"].startswith("yuva"), va)
        return tpl

    def test_failed_render_leaves_no_master_under_its_final_name(self):
        from episode_rituals import __main__ as M
        from episode_rituals import render as RN
        tpl = M.build("board_to_world", {}, None, self.fonts)
        tpl.duration = 1.0
        draw, calls = tpl.draw, []

        def failing(canvas, t):
            calls.append(t)
            if len(calls) > 5:
                raise RuntimeError("boom")
            return draw(canvas, t)
        tpl.draw = failing
        out, mov = self.tmp / "fail.mp4", self.tmp / "fail.mov"
        with self.assertRaises(RuntimeError):
            RN.render(tpl, out, out_alpha=mov, scale=0.25, progress=False)
        self.assertEqual(list(self.tmp.iterdir()), [])
        # an unverified render (here: a wrong frame expectation) is not renamed into place either
        tpl.draw = draw
        real = RN.E.verify
        RN.E.verify = lambda path, expect=None: dict(real(path, expect), ok=False, mismatches=["forced"])
        try:
            with self.assertRaises(RuntimeError) as e:
                RN.render(tpl, out, scale=0.25, progress=False)
        finally:
            RN.E.verify = real
        self.assertIn("forced", str(e.exception))
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_opening_with_alpha_and_hit_times_follow_the_cue_sheet(self):
        cues = {"cues": [{"id": "spark", "t": 3.2}, {"id": "title", "t": 3.8, "fin_t": 5.0}]}
        from episode_rituals.opening import Opening
        from episode_rituals import __main__ as M
        o = Opening({"palette": M.NEUTRAL, "fonts": self.fonts, "duration": 6.0,
                     "title": {"kicker": "A", "name": "BCDEF", "tagline": "g"}}, cues)
        hits = o.hit_times()
        self.assertEqual(hits["spark"], 3.2)
        self.assertEqual(hits["title_note_times"], [3.8, 4.05, 4.3, 4.55])
        self.assertEqual(len(hits["steps"]), 6)
        self.assertTrue(json.dumps(hits))
        self._preview("opening", alpha=True, params={"duration": 6.0})

    def test_every_variant_renders(self):
        from episode_rituals.opening import Opening
        from episode_rituals import __main__ as M
        from episode_rituals import render as RN
        for entry in ("slide", "rise", "draw"):
            for look, layout in (("flat", "side"), ("night", "below"), ("ink", "side")):
                o = Opening({"palette": M.NEUTRAL, "fonts": self.fonts, "variant":
                             {"entry": entry, "look": look, "layout": layout}}, None)
                RN.still(o, 3.7, self.tmp / f"{entry}-{look}.png", scale=0.2)
        with self.assertRaises(ValueError):
            Opening({"palette": M.NEUTRAL, "fonts": self.fonts, "variant": {"entry": "fly"}}, None)

    def test_overlap_board_and_archive_render(self):
        for name in ("overlap_resolution", "board_to_world", "archive"):
            self._preview(name)

    def test_findings_and_credits_render_with_readable_timings(self):
        from episode_rituals import __main__ as M
        from episode_rituals import render as RN
        v = M.build("findings", {}, None, self.fonts)
        hits = v.hit_times()
        lands = [hits[f"discovery_{i}_lands"] for i in (1, 2, 3)]
        self.assertEqual(lands, sorted(lands))
        self.assertGreater(hits["spark"], lands[-1])
        self.assertGreaterEqual(round(hits["end"] - hits["spark"], 6), 3.0)
        for t in (hits["discovery_1_big"] + 1.0, hits["end"] - 0.05):
            RN.still(v, t, self.tmp / f"disc-{t:.1f}.png", scale=0.25)
        portrait = M.build("findings", {"size": [1080, 1350]}, None, self.fonts)
        self.assertLessEqual(portrait.r * (2 + portrait.p["ratio"]), 1080 * 0.94 + 1e-6)
        timed = M.build("findings", {"cues": {"d1": 2.0, "l1": 9.0, "d2": 9.5, "l2": 15.0, "d3": 15.5,
                                                 "l3": 21.0, "link": 22.0, "spark": 23.0, "end": 27.0}},
                        None, self.fonts)
        th = timed.hit_times()
        self.assertEqual([th[f"discovery_{i}_lands"] for i in (1, 2, 3)], [9.0, 15.0, 21.0])
        cr = M.build("credits", {}, None, self.fonts)
        cards = cr.card_times()
        self.assertEqual([c["t"] for c in cards], [0.0, 4.0, 16.0, 20.0])
        self.assertGreaterEqual(next(c for c in cards if c["kind"] == "list")["dur"], 12.0)
        self._preview("credits")
        with self.assertRaises(ValueError):
            M.build("findings", {"discoveries": []}, None, self.fonts)

    def test_ae_outline_scene_matches_the_raster_glyphs(self):
        from episode_rituals import ae_outlines as A
        g = A.text_glyphs("Hi", self.fonts["sans"], 80, 10, 100, axes={"wght": 5000})   # axis clamped, not an error
        self.assertEqual([x["char"] for x in g if x.get("contours")], ["H", "i"])
        for gl in g:
            for ct in gl.get("contours", []):
                self.assertEqual(len(ct["v"]), len(ct["i"]))
                self.assertEqual(len(ct["v"]), len(ct["o"]))
        with self.assertRaises(ValueError):
            A.scene({"name": "x"}, [])
        groups = [{"name": gl["char"], "contours": gl["contours"], "fill": "#000000"} for gl in g]
        sc = A.scene({"name": "x", "width": 400, "height": 200, "fps": 24, "duration": 1.0, "bg": "#ffffff"},
                     [{"name": "line", "groups": groups}])
        self.assertEqual(sc["schema"], "episode_rituals.ae_scene/1")
        out = self.tmp / "scene.json"
        A.write(sc, out)
        self.assertEqual(json.loads(out.read_text())["layers"][0]["name"], "line")
        self.assertIn("<path", A.to_svg(sc))

    def test_opening_lockup_geometry_is_configurable(self):
        from episode_rituals.opening import Opening
        from episode_rituals import __main__ as M
        base = {"palette": M.NEUTRAL, "fonts": self.fonts, "title": {"kicker": "A", "name": "BCDEF", "tagline": "g"}}
        a = Opening(base)
        b = Opening({**base, "lockup": {"gap": 1.2, "name": {"base": 0.3}}})
        self.assertLess(b.r1, a.r1)                    # a wider gap leaves less room for the Venn
        self.assertAlmostEqual(b.base["name"] - b.c1[1], 0.3 * b.r1)
        self.assertAlmostEqual(a.base["name"] - a.c1[1], 0.05 * a.r1)

    def test_templates_reject_incomplete_parameters(self):
        from episode_rituals.board_world import BoardToWorld
        from episode_rituals.overlap_resolution import OverlapResolution
        from episode_rituals import __main__ as M
        with self.assertRaises(ValueError):
            BoardToWorld({"strokes": []})
        with self.assertRaises(ValueError):
            OverlapResolution({"palette": M.NEUTRAL, "fonts": self.fonts, "stations": []})


if __name__ == "__main__":
    unittest.main()
