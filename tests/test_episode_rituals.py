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
        RN.render(tpl, out, out_alpha=mov, scale=0.25, progress=False)
        v = E.verify(out)
        self.assertTrue(v["ok"], v)
        self.assertEqual(v["codec"], "h264")
        self.assertEqual(v["pix_fmt"], "yuv420p")
        if alpha:
            va = E.verify(mov)
            self.assertTrue(va["ok"], va)
            self.assertTrue(va["pix_fmt"].startswith("yuva"), va)
        return tpl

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
