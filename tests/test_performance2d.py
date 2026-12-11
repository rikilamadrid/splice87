#!/usr/bin/env python3
"""performance2d: path geometry, deformers, springs, exposure, rig evaluation, eye/limb components, speech
analysis, acting generators and the SVG display-list writer. Standard library only (the skia backend is
exercised only when skia-python and numpy are installed).

    python3 tests/test_performance2d.py
"""
import math
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(SKILL, "scripts"))

from performance2d import acting as A  # noqa: E402
from performance2d import backends as B  # noqa: E402
from performance2d import components as C  # noqa: E402
from performance2d import deform as D  # noqa: E402
from performance2d import library as LIB  # noqa: E402
from performance2d import locomotion as LOCO  # noqa: E402
from performance2d import motion as M  # noqa: E402
from performance2d import paths as P  # noqa: E402
from performance2d import speech as SP  # noqa: E402
from performance2d.rig import Part, Rig  # noqa: E402
from performance2d.scene import Character, Look, Scene  # noqa: E402
from performance2d.svgsource import SvgSource  # noqa: E402

MASTER = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">
<defs><style>.ink{fill:#111111}.line{stroke:#222222;stroke-width:2}</style>
<g id="body"><path d="M-10 0h20v-60h-20z" class="ink line"/></g>
<g id="head"><circle cx="0" cy="-80" r="20" fill="#ffeecc" class="line"/></g>
<g id="both"><use href="#body"/><use href="#head" transform="translate(5 0)"/></g>
</defs><g stroke="#333333"><path id="loose" d="M0 0l10 10"/></g></svg>"""


class Paths(unittest.TestCase):
    def test_parse_relative_absolute_and_close(self):
        subs = P.parse("M10 10h10v10H10z m30 0 l5 5")
        self.assertEqual(len(subs), 2)
        self.assertTrue(subs[0]["closed"])
        self.assertEqual(subs[0]["segs"][-1][2], (10.0, 20.0))
        self.assertEqual(subs[1]["start"], (40.0, 10.0))
        self.assertEqual(subs[1]["segs"][0][2], (45.0, 15.0))

    def test_quadratic_smooth_and_arc_become_cubics(self):
        subs = P.parse("M0 0q10-10 20 0t20 0a10 10 0 0 1 20 0")
        ends = [s[2] for s in subs[0]["segs"]]
        self.assertEqual(ends[0], (20.0, 0.0))
        self.assertEqual(ends[1], (40.0, 0.0))
        self.assertAlmostEqual(ends[-1][0], 60.0)
        # the arc bulges upward (sweep=1 from left to right in y-down space goes through y=-10)
        pts = P.sample([{"start": (40.0, 0.0), "segs": subs[0]["segs"][2:], "closed": False}], 8)[0]
        self.assertLess(min(p[1] for p in pts), -9.0)

    def test_packed_arc_flags(self):
        subs = P.parse("M0 0a5 5 0 1010 0")
        self.assertAlmostEqual(subs[0]["segs"][-1][2][0], 10.0)

    def test_round_trip_and_measures(self):
        sq = P.rect(0, 0, 10, 10)
        again = P.parse(P.to_d(sq))
        self.assertAlmostEqual(abs(P.area(again)), 100.0, places=3)
        circ = P.ellipse(0, 0, 10, 10)
        self.assertAlmostEqual(P.length(circ, 32), 2 * math.pi * 10, delta=0.2)
        p, ang = P.point_at(P.polyline([(0, 0), (10, 0), (10, 10)]), 0.75)
        self.assertAlmostEqual(p[0], 10.0)
        self.assertAlmostEqual(p[1], 5.0)
        self.assertAlmostEqual(ang, math.pi / 2)

    def test_transforms_compose_like_svg(self):
        m = P.parse_transform("translate(10 0) rotate(90) scale(2)")
        x, y = P.apply(m, (1, 0))
        self.assertAlmostEqual(x, 10.0)
        self.assertAlmostEqual(y, 2.0)


class Source(unittest.TestCase):
    def test_flattens_use_classes_and_inherited_style(self):
        src = SvgSource(text=MASTER)
        shapes = src.shapes("both")
        self.assertEqual(len(shapes), 2)
        body, head = shapes
        self.assertEqual(body["fill"], "#111111")
        self.assertEqual(body["stroke"], "#222222")
        self.assertEqual(body["width"], 2.0)
        x0, y0, x1, y1 = P.bbox(head["subs"])
        self.assertAlmostEqual((x0 + x1) / 2, 5.0)
        loose = src.shapes("loose")
        self.assertEqual(loose[0]["stroke"], "#333333")


class Deformers(unittest.TestCase):
    def test_squash_preserves_area(self):
        sq = P.rect(-10, -20, 20, 20)
        a0 = abs(P.area(sq))
        for s in (0.7, 1.0001, 1.3):
            fn = D.squash_fn((0, 0), -90, s)
            out = D.apply(sq, fn)
            self.assertAlmostEqual(abs(P.area(out)), a0, delta=a0 * 1e-6)
        out = D.apply(sq, D.squash_fn((0, 0), -90, 1.5))
        x0, y0, x1, y1 = P.bbox(out)
        self.assertAlmostEqual(y1 - y0, 30.0)

    def test_bend_keeps_base_and_turns_tip(self):
        fn = D.bend_fn((0, 0), -90, 100, 30)
        self.assertEqual(fn((0, 0)), (0, 0))
        tip = fn((0, -100))
        self.assertGreater(tip[0], 10)            # bent toward +x (clockwise on screen)
        self.assertAlmostEqual(math.hypot(*tip), 2 * (100 / math.radians(30)) * math.sin(math.radians(15)), places=3)
        m = D.bend_end_transform((0, 0), -90, 100, 30)
        q = P.apply(m, (0, -100))
        self.assertAlmostEqual(q[0], tip[0], places=6)
        self.assertAlmostEqual(q[1], tip[1], places=6)

    def test_boil_is_stable_per_drawing_and_changes_between_drawings(self):
        a = D.boil_fn(3, 1.0)((50, 50))
        b = D.boil_fn(3, 1.0)((50, 50))
        c = D.boil_fn(4, 1.0)((50, 50))
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        self.assertLess(math.hypot(a[0] - 50, a[1] - 50), 1.5)

    def test_smear_only_when_fast(self):
        self.assertIsNone(D.smear_fn((0, 0), (1, 0)))
        self.assertIsNotNone(D.smear_fn((0, 0), (40, 0), gain=0.01))


class Springs(unittest.TestCase):
    def test_snap_overshoots_and_settles(self):
        tr = M.Track(0.0).key(0.5, 10.0, "snap")
        v = tr.sample(24, 72)
        self.assertEqual(v[0], 0.0)
        self.assertGreater(max(v), 10.2)           # overshoot
        self.assertAlmostEqual(v[-1], 10.0, delta=0.15)
        # never a straight line: equal steps would mean linear interpolation
        steps = [round(v[i + 1] - v[i], 4) for i in range(12, 20)]
        self.assertGreater(len(set(steps)), 4)

    def test_glide_does_not_overshoot_much_and_anticipation_dips_first(self):
        v = M.Track(0.0).key(0.2, 10.0, "glide").sample(24, 96)
        self.assertLess(max(v), 10.3)
        tr = M.Track(0.0).key(1.0, 10.0, "snap", anticipate=0.3)
        v = tr.sample(24, 48)
        self.assertLess(min(v[:24]), -1.0)         # moves the other way before the action

    def test_follow_is_later_and_looser(self):
        tr = M.Track(0.0).key(0.2, 10.0, "settle")
        a = tr.sample(24, 48)
        b = tr.follow(24, 48, delay=0.15, looseness=0.7)
        first = lambda arr: next(i for i, x in enumerate(arr) if x > 5)
        self.assertGreater(first(b), first(a))
        self.assertGreater(max(b), max(a))

    def test_cut_jumps_on_its_frame_and_stiff_springs_are_refused(self):
        v = M.Track(0.0).key(0.5, 10.0, "cut").sample(24, 24)
        self.assertEqual(v[11], 0.0)
        self.assertEqual(v[12], 10.0)
        self.assertEqual(v[-1], 10.0)
        with self.assertRaises(ValueError):
            M.Track(0.0).key(0.5, 1.0, (60.0, 1.0)).sample(24, 24)

    def test_exposure_twos_with_ones_for_fast_action(self):
        self.assertEqual(M.exposure(6), [0, 0, 2, 2, 4, 4])
        mask = [False, False, False, True, True, False]
        self.assertEqual(M.exposure(6, mask), [0, 0, 2, 3, 4, 4])

    def test_spring_filter_lags(self):
        sig = [0.0] * 5 + [1.0] * 40
        out = M.spring_filter(sig, 24, 2.0, 0.3, delay=0.1)
        self.assertEqual(out[5], 0.0)
        self.assertGreater(max(out), 1.0)


def tiny_rig():
    body = [{"subs": P.rect(-10, -60, 20, 60), "fill": "#3355aa", "stroke": "#111111", "width": 2.0}]
    head = [{"subs": P.ellipse(0, -80, 15, 15), "fill": "#ffeecc", "stroke": "#111111", "width": 2.0}]
    eye = C.Eye(white={"subs": P.ellipse(0, -82, 6, 4), "fill": "#ffffff", "stroke": "#111111", "width": 1.0},
                pupil=[{"subs": P.ellipse(0, -82, 2, 2), "fill": "#000000"}])
    limb = C.Limb((8, -50), 15, 15, hands={"rest": [], "point": [{"subs": P.polyline([(0, 0), (6, 0)]), "stroke": "#111111", "width": 2}]})
    parts = [Part("root", None, (0, 0)),
             Part("body", "root", (0, 0), body, z=0, bend={"origin": (0, 0), "angle": -90, "length": 60}),
             Part("head", "body", (0, -60), head, z=5),
             Part("eye", "head", (0, -82), z=6, component=eye, ride="deform"),
             Part("arm", "body", (8, -50), z=7, component=limb)]
    return Rig("tiny", parts, ground=(0, 0), height=95, points={"hand": ("arm", "hand"), "top": ("head", (0, -95))})


class Rigs(unittest.TestCase):
    def test_child_rides_parent_bend_and_squash(self):
        rig = tiny_rig()
        top0 = rig.point("top", {})
        bent = rig.point("top", {"body.bend": 30})
        self.assertGreater(bent[0], top0[0] + 10)
        squashed = rig.point("top", {"body.stretch": 0.8})
        self.assertGreater(squashed[1], top0[1] + 8)      # head comes down with the squash
        shapes = rig.shapes({"body.stretch": 0.8})
        head = [s for s in shapes if s["part"] == "head"][0]
        x0, y0, x1, y1 = P.bbox(head["subs"])
        self.assertAlmostEqual(x1 - x0, 30.0, places=4)    # carried, not distorted

    def test_shapes_sorted_by_z_and_hidden_parts_skip_children(self):
        rig = tiny_rig()
        parts = [s["part"] for s in rig.shapes({})]
        self.assertEqual(parts[0], "body")
        self.assertNotIn("eye", [s["part"] for s in rig.shapes({"head.hide": 1})])

    def test_limb_hand_point_follows_angles(self):
        rig = tiny_rig()
        a = rig.point("hand", {"arm.a1": 0, "arm.a2": 0})
        self.assertAlmostEqual(a[0], 38.0, places=4)
        b = rig.point("hand", {"arm.a1": 0, "arm.a2": 0, "arm.reach": 1.5})
        self.assertAlmostEqual(b[0], 53.0, places=4)

    def test_eye_closes_to_a_single_line_and_lid_mode_line_clips_pupil(self):
        eye = C.Eye(white={"subs": P.ellipse(0, 0, 10, 6), "fill": "#fff", "stroke": "#000", "width": 1},
                    pupil=[{"subs": P.ellipse(0, 0, 3, 3), "fill": "#000"}])
        open_ = eye.draw({}, "e")
        closed = eye.draw({"e.close": 1.0}, "e")
        self.assertGreater(len(open_), len(closed))
        self.assertTrue(all(s.get("fill") is None for s in closed))
        lid = {"subs": P.polyline([(-10, -2), (10, -2)]), "stroke": "#000", "width": 1}
        lens = C.Eye(white={"subs": P.ellipse(0, 0, 10, 10)}, pupil=[{"subs": P.ellipse(0, 2, 3, 3), "fill": "#000"}],
                     lid_mode="line", lid_line=lid, lid_travel=8, draw_white=False)
        pup = [s for s in lens.draw({"e.close": 0.5}, "e") if s.get("fill") == "#000"][0]
        self.assertIsNotNone(pup["clip"])

    def test_hinge_opens(self):
        h = C.Hinge([{"subs": P.rect(0, -2, 30, 4), "fill": "#f99", "stroke": "#000", "width": 1}], (0, 0))
        self.assertEqual(len(h.draw({}, "b")), 1)
        self.assertEqual(len(h.draw({"b.open": 15}, "b")), 3)


class Speech(unittest.TestCase):
    def test_spanish_syllables_and_stress(self):
        self.assertEqual(len(SP.syllables_es("hipótesis")), 4)
        self.assertEqual(SP.stress_index_es("hipótesis"), 1)
        self.assertEqual(SP.stress_index_es("cuchara"), 1)       # llana
        self.assertEqual(SP.stress_index_es("ordenador"), 3)     # aguda (ends in r)
        self.assertEqual(len(SP.syllables_es("cuadradito")), 4)  # diphthong ua
        self.assertEqual(len(SP.syllables_es("ríe")), 2)          # hiatus with accented i
        self.assertEqual(len(SP.syllables_es("que")), 1)          # silent u

    def test_cues_accept_spanish_keys_and_visemes_close_on_bilabials(self):
        cues = SP.load_cues({"lineas": [{"personaje": "a", "inicio": 1.0, "fin": 2.0, "texto": "mamá",
                                         "palabras": [{"palabra": "mamá", "inicio": 1.0, "fin": 1.6}]}]})
        self.assertEqual(cues[0]["who"], "a")
        syls = SP.syllable_events(cues[0])
        self.assertEqual(len(syls), 2)
        self.assertTrue(syls[1].stressed)
        keys = SP.viseme_keys(syls, cues[0]["end"])
        names = [k[1] for k in keys]
        self.assertIn("MBP", names)
        self.assertEqual(names[-1], "rest")

    def test_cues_with_seconds_suffixed_keys(self):
        cues = SP.load_cues({"lines": [{"character": "a", "start_s": 1.0, "end_s": 2.0, "text": "hola tú",
                                        "words": [{"word": "hola", "start_s": 1.0, "end_s": 1.4},
                                                  {"word": "tú", "start_s": 1.5, "end_s": 2.0}]}]})
        self.assertEqual([(w["start"], w["end"]) for w in cues[0]["words"]], [(1.0, 1.4), (1.5, 2.0)])

    def test_words_spread_without_timestamps(self):
        w = SP.words_from_text("una lata viajera", 0.0, 3.0)
        self.assertEqual(len(w), 3)
        self.assertAlmostEqual(w[-1]["end"], 3.0)


class Acting(unittest.TestCase):
    def test_blinks_irregular_seeded_and_forced(self):
        a = A.blink_times(60, 1)
        self.assertEqual(a, A.blink_times(60, 1))
        gaps = [y - x for x, y in zip(a, a[1:])]
        self.assertGreater(max(gaps) - min(gaps), 1.0)
        forced = A.blink_times(10, 1, extra=[5.0])
        self.assertIn(5.0, forced)
        self.assertFalse([t for t in A.blink_times(20, 2, suppress=[(0, 20)])])

    def test_breath_never_repeats_exactly(self):
        b = A.breath(24 * 30, 24, 3)
        period = int(24 / 0.24)
        diffs = [abs(b[i] - b[i + period]) for i in range(0, len(b) - period, 7)]
        self.assertGreater(max(diffs), 0.05)


class Rendering(unittest.TestCase):
    def test_scene_to_svg_is_well_formed_with_twos_and_boil(self):
        rig = tiny_rig()
        S = Scene(320, 180, 24, 12)
        ch = Character("t", rig, 160, 170, 1.5, frames=12, look=Look(boil=1.0))
        ch.track("body.bend").key(0.1, 20, "snap")
        S.add_character(ch, 10)
        S.add_layer(20, "label", lambda f: [{"op": "text", "text": "x", "x": 10, "y": 20, "size": 12, "fill": "#000"}], camera=False)
        S.bake()
        self.assertEqual(ch.exposure[1], 0)
        svg = B.to_svg(S.frame(3), 320, 180)
        ET.fromstring(svg)
        self.assertIn("<path", svg)
        f2 = B.to_svg(S.frame(2), 320, 180)
        f3 = B.to_svg(S.frame(3), 320, 180)
        if ch.exposure[3] == ch.exposure[2]:
            self.assertEqual(f2, f3)                      # same drawing held on twos

    def test_camera_bounds_keep_the_view_on_the_set(self):
        S = Scene(320, 180, 24, 4)
        S.camera.bounds = (0, 0, 320, 180)
        S.camera.cx.rest, S.camera.zoom.rest = 300.0, 1.5
        S.bake()
        m = S.camera.matrix(0)
        right = P.apply(P.inverse(m) if hasattr(P, "inverse") else _inv(m), (320, 0))
        self.assertLessEqual(right[0], 320.0 + 1e-6)
        S.camera.zoom.rest = 0.5
        S.bake()
        self.assertAlmostEqual(S.camera.clamp(160, 90, 0.5, (0, 0, 320, 180))[2], 1.0)

    def test_trimmed_stroke_in_svg(self):
        svg = B.to_svg([{"op": "path", "d": P.polyline([(0, 0), (10, 0)]), "stroke": "#000", "width": 2, "trim": (0, 0.5)}], 10, 10)
        self.assertIn('pathLength="1"', svg)

    def test_root_scale_shrinks_about_the_ground_point(self):
        rig = tiny_rig()
        ch = Character("t", rig, 100, 100, 2.0, frames=2)
        ch.track("root.scale", 1.0).key(0, 0.5, "cut")
        ch.bake(2)
        base = Character("b", rig, 100, 100, 2.0, frames=2).bake(2)
        top, top0 = ch.screen_point("top", 1), base.screen_point("top", 1)
        self.assertAlmostEqual(100 - top[1], (100 - top0[1]) * 0.5, places=6)

    def test_screen_point_follows_root_squash(self):
        rig = tiny_rig()
        ch = Character("t", rig, 100, 100, 2.0, frames=2)
        ch.track("root.stretch", 1.0).key(0, 0.5, "cut")
        ch.bake(2)
        base = Character("b", rig, 100, 100, 2.0, frames=2).bake(2)
        top, top0 = ch.screen_point("top", 1), base.screen_point("top", 1)
        self.assertAlmostEqual(100 - top[1], (100 - top0[1]) * 0.5, places=6)

    def test_stretch_limits_cap_squash(self):
        rig = tiny_rig()
        ch = Character("t", rig, 100, 100, 2.0, frames=2)
        ch.track("root.stretch", 1.0).key(0, 2.0, "cut")
        ch.stretch_limits = (0.75, 1.3)
        ch.bake(2)
        base = Character("b", rig, 100, 100, 2.0, frames=2).bake(2)
        top, top0 = ch.screen_point("top", 1), base.screen_point("top", 1)
        self.assertAlmostEqual(100 - top[1], (100 - top0[1]) * 1.3, places=6)

    def test_articulated_hand_points_with_the_index(self):
        from performance2d import components as C
        arm = C.ElasticArm((0, 0), direction=0.0, length=50.0, hand_size=20.0, articulated=True)
        pose = {"m.out": 1.0, "m.hand": "point"}
        pose.update(C.finger_pose("m", "point"))
        tip = arm.point(pose, "m", "tip")
        wrist = arm.point(pose, "m", "hand")
        self.assertGreater(tip[0] - wrist[0], 15.0)
        pose.update(C.finger_pose("m", "grasp"))
        self.assertLess(arm.point(pose, "m", "tip")[0] - wrist[0], tip[0] - wrist[0])
        self.assertTrue(arm.draw(pose, "m"))

    def test_secondary_follows_departure_from_rest(self):
        ch = Character("t", tiny_rig(), 0, 0, 1.0, frames=48)
        ch.track("body.stretch", 1.0)
        ch.secondary("head.rot", {"body.stretch": -40.0})
        ch.bake(48)
        self.assertAlmostEqual(max(abs(v) for v in ch.channels["head.rot"]), 0.0)

    def test_root_channels_place_the_character_once_even_with_a_root_part(self):
        rig = tiny_rig()                                   # its top part is called "root"
        ch = Character("t", rig, 100, 100, 2.0, frames=2)
        ch.track("root.x").key(0, 50.0, "cut")
        ch.bake(2)
        base = Character("b", rig, 100, 100, 2.0, frames=2).bake(2)
        self.assertAlmostEqual(ch.screen_point("top", 1)[0] - base.screen_point("top", 1)[0], 50.0, places=6)

    @unittest.skipUnless(B.available(), "skia-python and numpy not installed")
    def test_skia_draws_pixels(self):
        R = B.SkiaRenderer(64, 64)
        buf = R.render([{"op": "clear", "color": "#ffffff"},
                        {"op": "path", "d": P.rect(16, 16, 32, 32), "fill": "#ff0000"}])
        self.assertEqual(tuple(buf[32, 32][:3]), (255, 0, 0))
        self.assertEqual(tuple(buf[2, 2][:3]), (255, 255, 255))


def _inv(m):
    from performance2d.rig import inverse
    return inverse(m)


class EncodeCalls(unittest.TestCase):
    """Every ffmpeg call in encode.py gets -nostdin and a timeout; no ffmpeg runs here (subprocess is faked)."""

    def test_every_call_has_nostdin_and_a_timeout(self):
        import subprocess
        from unittest import mock
        from performance2d import encode as E
        calls = []

        def run(cmd, **kw):
            calls.append((cmd, kw))
            if cmd[0] == "ffprobe":
                out = "2.0" if "format=duration" in cmd else ("24/1" if "csv=p=0" in cmd else "{}")
                return subprocess.CompletedProcess(cmd, 0, out, "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        class Buf:
            shape = (4, 4, 4)

            def tobytes(self):
                return b"\0" * 64

        with mock.patch.object(E.subprocess, "run", side_effect=run):
            E.save_png(Buf(), "x.png")
            E.contact_sheet("v.mp4", "sheet.png")
            E.verify("v.mp4")
        self.assertTrue(calls)
        for cmd, kw in calls:
            self.assertIn("timeout", kw, cmd)
            self.assertGreater(kw["timeout"], 0)
            if cmd[0] == "ffmpeg":
                self.assertEqual(cmd[1], "-nostdin", cmd)

    def test_the_streaming_encoder_has_nostdin_and_a_bounded_wait(self):
        import inspect
        from performance2d import encode as E
        source = inspect.getsource(E.encode)
        self.assertIn('cmd = ["ffmpeg", "-nostdin"', source)
        self.assertIn("proc.wait(timeout=LONG_TIMEOUT)", source)
        self.assertIn("proc.kill()", source)


class Cli(unittest.TestCase):
    def test_svg_still_from_a_json_rig(self):
        import json
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "m.svg"), "w") as fh:
                fh.write(MASTER)
            spec = {"name": "j", "sources": {"m": "m.svg"}, "ground": [0, 0], "height": 100,
                    "parts": [{"id": "body", "source": "m#body", "pivot": [0, 0]},
                              {"id": "head", "parent": "body", "source": "m#head", "pivot": [0, -60], "z": 2}]}
            with open(os.path.join(d, "rig.json"), "w") as fh:
                json.dump(spec, fh)
            out = os.path.join(d, "still.svg")
            r = subprocess.run([sys.executable, "-m", "performance2d", "still", os.path.join(d, "rig.json"), out,
                                "--pose", '{"head.rot": 10}'], cwd=os.path.join(SKILL, "scripts"), capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            ET.parse(out)


class Refinement(unittest.TestCase):
    """S-curve necks, eye smiles, elastic arms, varied locomotion and performance libraries."""

    def neck_rig(self):
        neck = [{"subs": P.rect(-5, -100, 10, 100), "fill": "#fff", "stroke": "#000", "width": 1}]
        head = [{"subs": P.ellipse(0, -110, 8, 8), "fill": "#fff", "stroke": "#000", "width": 1}]
        bends = [{"origin": (0, 0), "angle": -90, "length": 50},
                 {"origin": (0, -50), "angle": -90, "length": 50}]
        return Rig("neck", [Part("neck", None, (0, 0), neck, bend=bends), Part("head", "neck", (0, -100), head)],
                   points={"top": ("head", (0, -110))})

    def test_two_bends_make_an_s_curve_and_carry_the_head(self):
        rig = self.neck_rig()
        lower_only = rig.point("top", {"neck.bend": 30})
        s_curve = rig.point("top", {"neck.bend": 30, "neck.bend2": -30})
        self.assertGreater(abs(lower_only[0]), 5)
        # the upper bend turns the head back toward vertical: less lean than the lower bend alone
        self.assertLess(abs(s_curve[0]), abs(lower_only[0]))
        self.assertNotAlmostEqual(s_curve[0], 0.0, places=1)

    def test_eye_smile_draws_a_lower_lid_in_both_modes(self):
        eye = C.Eye(white={"subs": P.ellipse(0, 0, 10, 6), "fill": "#fff", "stroke": "#000", "width": 1},
                    pupil=[{"subs": P.ellipse(0, 0, 3, 3), "fill": "#000"}])
        self.assertGreater(len(eye.draw({"e.smile": 1.0}, "e")), len(eye.draw({}, "e")))
        lid = {"subs": P.polyline([(-10, -6), (10, -6)]), "stroke": "#000", "width": 1}
        lens = C.Eye(white={"subs": P.ellipse(0, 0, 10, 10)}, pupil=[{"subs": P.ellipse(0, 2, 3, 3), "fill": "#000"}],
                     lid_mode="line", lid_line=lid, lid_travel=8, draw_white=False)
        self.assertEqual(len(lens.draw({"e.smile": 0.8}, "e")), len(lens.draw({}, "e")) + 1)
        arched = [s for s in lens.draw({"e.lid_arch": 1.0}, "e") if s is not lid and s.get("stroke")][0]
        self.assertLess(P.bbox(arched["subs"])[1], -6.0)

    def test_elastic_arm_emerges_grows_its_hand_and_reaches(self):
        arm = C.ElasticArm((0, 0), direction=0, length=40, hand_size=10)
        self.assertEqual(arm.draw({"a.out": 0.0}, "a"), [])
        half = arm.draw({"a.out": 0.3}, "a")
        full = arm.draw({"a.out": 1.0, "a.hand": "open"}, "a")
        self.assertGreater(len(full), len(half))
        self.assertAlmostEqual(arm.point({"a.out": 1.0}, "a")[0], 40.0, places=4)
        reach = arm.point({"a.out": 1.0, "a.tx": 0.0, "a.ty": 60.0}, "a")
        self.assertAlmostEqual(reach[1], 60.0, places=4)
        far = arm.point({"a.out": 1.0, "a.tx": 1000.0, "a.ty": 0.0}, "a")
        self.assertAlmostEqual(far[0], 100.0, places=4)          # clamped to max_reach * length
        tip = arm.point({"a.out": 1.0, "a.hand": "point"}, "a", "tip")
        self.assertGreater(tip[0], 40.0)

    def test_hops_arrive_never_repeat_and_spin_returns(self):
        lo = LOCO.Locomotion(240, 24, 100, 500, seed=3)
        t = lo.hop(0.5, x=300, height=60)
        t = lo.hop(t + 0.1, x=500, height=60)
        self.assertAlmostEqual(lo.at(9.0)["x"], 500.0)
        self.assertAlmostEqual(lo.at(9.0)["y"], 500.0)
        self.assertNotEqual(lo.used[0], lo.used[1])
        t = lo.spin(t + 0.2, turns=1)
        self.assertAlmostEqual(lo.at(9.9)["facing"], 1.0)
        mid = min(lo.arr["facing"])
        self.assertLess(mid, -0.9)
        t = lo.lean_walk(t + 0.1, x=200, scale=0.8)
        self.assertAlmostEqual(lo.at(9.9)["scale"], 0.8)
        ch = Character("t", tiny_rig(), 100, 500, 1.0, frames=240)
        lo.apply(ch)
        ch.bake(240)
        self.assertAlmostEqual(ch.channels["root.x"][-1], 100.0)

    def test_library_round_trip_play_and_validate(self):
        lib = {"character": "tiny", "neutral": {"head.rot": 0.0},
               "poses": {"nod": {"head.rot": 12.0}, "up": {"head.rot": -8.0, "arm.hand": "point"}},
               "actions": {"nod_twice": {"keys": [{"t": 0.0, "pose": "nod", "tempo": "snap"},
                                                  {"t": 0.3, "pose": "up"}, {"t": 0.6, "pose": "nod"}]}}}
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "lib.json")
            LIB.save(lib, path)
            lib2 = LIB.load(path)
        self.assertEqual(lib2["poses"]["nod"]["head.rot"], 12.0)
        self.assertEqual(LIB.validate(lib2, tiny_rig()), [])
        lib2["poses"]["bad"] = {"wing.rot": 1.0}
        self.assertTrue(LIB.validate(lib2, tiny_rig()))
        ch = Character("t", tiny_rig(), 0, 0, 1.0, frames=48)
        end = LIB.play(ch, lib2, "nod_twice", 0.5, speed=2.0)
        self.assertAlmostEqual(end, 0.8)
        ch.bake(48)
        self.assertAlmostEqual(ch.channels["head.rot"][-1], 12.0, places=2)


if __name__ == "__main__":
    unittest.main()
