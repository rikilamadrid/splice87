#!/usr/bin/env python3
"""Tests for scripts/native_build.py: pure layout maths, and a full build against the fake MCP server. No Premiere.

    python3 tests/test_native_build.py
"""
import argparse
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
from test_build_resume import PNG  # noqa: E402
import native_build as nb  # noqa: E402
from backends import Unsupported  # noqa: E402
from backends import premiere_native as adapter  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fe_testkit import ModuleEnv, fake_audio_meter  # noqa: E402
# storage gate: tests are not a low-disk production. Applied while the tests run, never at import (fe_testkit)
ENV = ModuleEnv(FILM_EDITOR_STORAGE_POLICY=os.environ.get("FILM_EDITOR_STORAGE_POLICY") or str(Path(__file__).resolve().parent / "fixtures" / "storage-policy-tests.json"))
ENV.install(globals())

SCRIPT = SKILL / "scripts" / "native_build.py"
FAKE = SKILL / "tests" / "fake_premiere_mcp.py"
FPS = 30.0


def it(t0, t1, **kw):
    return dict(kw, t0=t0, t1=t1)


class Layout(unittest.TestCase):
    def test_greedy_lanes_per_tier_stack_bottom_to_top(self):
        items = [it(0, 5, kind="clip"), it(4, 8, kind="clip"), it(5, 9, kind="clip"),
                 it(1, 3, kind="img", role="panel"), it(0, 2, kind="clip", role="background")]
        out, tiers, n = nb.allocate(items, nb.PICTURE_TIERS, nb.picture_tier, FPS)
        self.assertEqual(tiers, {"background": (0, 1), "picture": (1, 2), "panel": (3, 1)})
        self.assertEqual(n, 4)
        self.assertEqual(out[4], 0)
        self.assertEqual(out[0], 1)
        self.assertEqual(out[1], 2)          # overlaps the first picture clip
        self.assertEqual(out[2], 1)          # starts when the first ends: shares its lane
        self.assertEqual(out[3], 3)

    def test_source_in_points_are_snapped_to_the_sequence_grid_keeping_their_span(self):
        # native build 2026-12-11: an off-grid sourceIn (variable-frame-rate phone copy) landed a frame early
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "layer.mov").write_bytes(b"mov")
            spec = root / "package.json"
            spec.write_text(json.dumps({"graphics_layers": [
                {"file": "layer.mov", "seq_in": 0, "seq_out": 1, "src_in": 0.512, "src_out": 1.512}]}))
            plan = {"size": [1920, 1080], "fps": 30, "video": [
                {"kind": "clip", "src": "phone.mov", "t0": 0, "t1": 2, "sourceIn": 12.345, "sourceOut": 14.345},
                {"kind": "clip", "src": "open.mov", "t0": 2, "t1": 3, "sourceIn": 7.012},
                {"kind": "clip", "src": "canon.mov", "t0": 3, "t1": 4, "sourceIn": 2 * 1001 / 30000,
                 "sourceOut": 2 * 1001 / 30000 + 1, "source_sha256": "0" * 64},
            ], "audio": [{"src": "voice.wav", "t0": 0, "t1": 2, "sourceIn": 3.21, "sourceOut": 5.21}]}
            _, fps, vids, auds = nb.load_plan(None, [str(spec)], plan_data=json.dumps(plan))
        phone, open_end, canon, layer = vids
        on_grid = lambda t: abs(t * fps - round(t * fps)) < 1e-9
        self.assertAlmostEqual(phone["sourceIn"], 370 / 30)                  # 12.345 s is frame 370.35
        self.assertAlmostEqual(phone["sourceOut"] - phone["sourceIn"], 2)
        self.assertAlmostEqual(open_end["sourceIn"], 210 / 30)
        self.assertIsNone(open_end.get("sourceOut"))
        self.assertEqual(canon["sourceIn"], 2 * 1001 / 30000)                # a canonical source keeps its own grid
        self.assertAlmostEqual(layer["sourceIn"], 15 / 30)
        self.assertAlmostEqual(layer["sourceOut"] - layer["sourceIn"], 1)
        self.assertAlmostEqual(auds[0]["sourceIn"], 96 / 30)
        self.assertAlmostEqual(auds[0]["sourceOut"] - auds[0]["sourceIn"], 2)
        for item, kind in ((phone, "video"), (open_end, "video"), (layer, "video"), (auds[0], "audio")):
            start, end = nb.source_range(item, kind, fps)
            self.assertTrue(on_grid(start), (item["src"], start))
            self.assertAlmostEqual(end - start, (item["t1"] - item["t0"]))

    def test_touching_clips_share_a_lane_but_any_frame_overlap_needs_two(self):
        for overlap_frames in (0, 1, 2, 3):
            with self.subTest(overlap_frames=overlap_frames):
                items = [it(0, 1, kind="clip"), it(1 - overlap_frames / FPS, 2, kind="clip")]
                expected_lanes = 2 if overlap_frames else 1
                self.assertEqual(nb.allocate(items, ["picture"], nb.picture_tier, FPS)[2], expected_lanes)
                self.assertEqual(nb.pack_graphics(items, FPS)[1], expected_lanes)

    def test_graphics_packing_preserves_z_order(self):
        layers = [it(0, 10, z=2), it(0, 10, z=0), it(12, 14, z=1), it(5, 6, z=1)]
        lanes, n = nb.pack_graphics(layers, FPS)
        self.assertEqual(lanes[1], 0)                       # lowest z first
        self.assertEqual(lanes[3], 1)                       # above the overlapping z=0 layer
        self.assertEqual(lanes[0], 2)                       # above every overlapping lower-z layer
        self.assertEqual(lanes[2], 0)                       # free in time: back to the lowest lane
        self.assertEqual(n, 3)

    def test_audio_tiers(self):
        self.assertEqual(nb.audio_tier({"role": "Crowd"}), "secondary")
        self.assertEqual(nb.audio_tier({"role": "room tone"}), "ambience")
        self.assertEqual(nb.audio_tier({}), "spine")


class Geometry(unittest.TestCase):
    def test_video_info(self):
        self.assertEqual(nb.parse_video_info("3024 x 4032 (1.0)"), (3024.0, 4032.0))
        with self.assertRaises(nb.BuildError):
            nb.parse_video_info("")

    def test_cover_fit_centred(self):
        scale, crop, x, y = nb.cover_fit(3024, 4032, [0, 0, 1920, 1080])
        self.assertAlmostEqual(scale, 1920 / 3024 * 100, places=2)
        self.assertAlmostEqual(crop["l"], 0)
        self.assertAlmostEqual(crop["t"], crop["b"])
        self.assertAlmostEqual(crop["t"] + crop["b"], (2560 - 1080) / 2560 * 100, places=6)
        self.assertAlmostEqual((x, y), (960, 540))

    def test_cover_fit_anchor_keeps_the_visible_window_in_the_box(self):
        box = [100, 50, 800, 900]
        for anchor in [(0, 0.5), (1, 0.2), (0.3, 1)]:
            scale, crop, x, y = nb.cover_fit(1920, 1080, box, anchor)
            s = scale / 100
            dw, dh = 1920 * s, 1080 * s
            left = x - dw / 2 + crop["l"] / 100 * dw
            right = x + dw / 2 - crop["r"] / 100 * dw
            top = y - dh / 2 + crop["t"] / 100 * dh
            bottom = y + dh / 2 - crop["b"] / 100 * dh
            for got, want in zip((left, right, top, bottom), (100, 900, 50, 950)):
                self.assertAlmostEqual(got, want, delta=0.05, msg=str(anchor))   # scale is rounded to 0.001 %

    def test_readback(self):
        placed = [({"src": "a", "t0": 0, "t1": 2}, "c1", 0), ({"src": "b", "t0": 2, "t1": 3}, "c2", 1)]
        clips = [{"clipId": "c1", "trackType": "video", "trackIndex": 0, "start": 1 / FPS, "end": 2,
                  "name": "a", "sourceIn": 1 / FPS, "sourceOut": 2, "projectItemId": "n1"},
                 {"clipId": "c2", "trackType": "video", "trackIndex": 2, "start": 2, "end": 3,
                  "name": "b", "sourceIn": 0, "sourceOut": 1, "projectItemId": "n2"}]
        probs = nb.readback(placed, clips, 2, 1, FPS)
        self.assertEqual(len(probs), 3)
        self.assertTrue(any("track" in p and "b" in p for p in probs))
        self.assertIn("audio items 0 != plan 1", probs)


class Orientation(unittest.TestCase):
    """Photo and phone-video orientation: Premiere places the displayed size, not the stored one."""

    def test_exif_orientations_that_swap(self):
        for o in (5, 6, 7, 8):
            self.assertEqual(nb.oriented_size(4032, 3024, exif_orientation=o), (3024.0, 4032.0), o)
        for o in (1, 2, 3, 4, None):
            self.assertEqual(nb.oriented_size(4032, 3024, exif_orientation=o), (4032.0, 3024.0), o)

    def test_rotation_side_data(self):
        for r in (90, -90, 270, -270, "90"):
            self.assertEqual(nb.oriented_size(1920, 1080, rotation=r), (1080.0, 1920.0), r)
        for r in (0, 180, -180, None):
            self.assertEqual(nb.oriented_size(1920, 1080, rotation=r), (1920.0, 1080.0), r)

    def test_builder_notes_a_plan_size_that_disagrees_with_premiere(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            builder(MockClient(dims="3024 x 4032 (1.0)")).transform(
                {"kind": "photo", "src": "p.jpg", "t0": 0, "t1": 1, "box": [0, 0, 100, 100], "src_size": [4032, 3024]}, "c")
        self.assertIn("differs from Premiere's", buf.getvalue())
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            builder(MockClient(dims="3024 x 4032 (1.0)")).transform(
                {"kind": "photo", "src": "p.jpg", "t0": 0, "t1": 1, "box": [0, 0, 100, 100], "src_size": [4032, 3024],
                 "exif_orientation": 6}, "c")
        self.assertNotIn("differs", buf.getvalue())

    def test_portrait_cover_fit_differs_from_the_stored_landscape_size(self):
        box = [960, 0, 960, 1080]
        portrait = nb.cover_fit(*nb.oriented_size(4032, 3024, exif_orientation=6), box)
        stored = nb.cover_fit(4032, 3024, box)
        self.assertNotEqual(portrait[0], stored[0])
        self.assertAlmostEqual(portrait[0], 960 / 3024 * 100, places=3)     # width-limited when portrait
        self.assertAlmostEqual(portrait[1]["l"] + portrait[1]["r"], 0, places=6)
        self.assertGreater(portrait[1]["t"] + portrait[1]["b"], 0)


class Crop(unittest.TestCase):
    def test_same_aspect_needs_no_crop(self):
        scale, crop, x, y = nb.cover_fit(3840, 2160, [0, 0, 1920, 1080])
        self.assertAlmostEqual(scale, 50)
        self.assertTrue(all(abs(v) < 1e-9 for v in crop.values()))
        self.assertEqual((x, y), (960, 540))

    def test_exact_fit_never_returns_a_negative_crop(self):
        # 3:2 into 3:2: the unclamped crop is -1.4e-14, and the connector rejects any negative crop
        scale, crop, x, y = nb.cover_fit(5472, 3648, [0, 0, 1620, 1080])
        self.assertTrue(all(v >= 0 for v in crop.values()), crop)
        self.assertTrue(all(v < 1e-9 for v in crop.values()), crop)
        for sw in range(640, 6001, 16):                      # and across many exact-fit sizes and anchors
            for bw, bh in ((1280, 720), (1620, 1080), (1080, 1350), (1080, 1080)):
                for anchor in ((0.5, 0.5), (0.0, 1.0), (0.3, 0.7)):
                    _, crop, _, _ = nb.cover_fit(sw, sw * bh // bw if sw * bh % bw == 0 else sw, [0, 0, bw, bh], anchor)
                    self.assertTrue(all(v >= 0 for v in crop.values()), (sw, bw, bh, anchor, crop))

    def test_crop_percentages_leave_exactly_the_box_visible(self):
        sw, sh, box = 1920, 1080, [100, 200, 600, 800]
        scale, crop, x, y = nb.cover_fit(sw, sh, box, (0.25, 0.5))
        dw, dh = sw * scale / 100, sh * scale / 100
        self.assertAlmostEqual(dh, 800, delta=0.01)                        # height-limited
        self.assertAlmostEqual(dw * (1 - (crop["l"] + crop["r"]) / 100), 600, delta=0.01)
        self.assertAlmostEqual(crop["l"] / (crop["l"] + crop["r"]), 0.25)
        # the visible window's centre lands on the box centre
        left = x - dw / 2 + crop["l"] / 100 * dw
        self.assertAlmostEqual(left + 300, 400, delta=0.01)

    def test_top_anchor_crops_only_the_bottom(self):
        _, crop, _, y = nb.cover_fit(1080, 1920, [0, 0, 1920, 1080], (0.5, 0.0))
        self.assertAlmostEqual(crop["t"], 0)
        self.assertGreater(crop["b"], 0)
        self.assertGreater(y, 540)                                          # centre moves down to show the top


class Normalisation(unittest.TestCase):
    """Numeric effect parameters: the plan speaks dB and names, Premiere wants its own scales and indices."""

    def test_track_names_lose_the_characters_premiere_refuses(self):
        self.assertEqual(nb.track_name('LIVE 2 / CROWD: "A" <1>?*|\\'), "LIVE 2 - CROWD- -A- -1-----")
        self.assertEqual(nb.track_name("///"), "---")
        self.assertEqual(nb.track_name("  "), "TRACK")

    def test_markers(self):
        mk = nb.normalise_markers([{"t": 1.5, "name": "a", "type": "beat"}, {"time": 3, "type": "chapter", "color": 2}])
        self.assertEqual(mk, [{"time": 1.5, "name": "a", "type": "comment"},
                              {"time": 3, "name": "", "type": "chapter", "color": 2}])
        with self.assertRaises(nb.BuildError):
            nb.normalise_markers([{"name": "no time"}])

    def test_lumetri_by_index_and_looks(self):
        self.assertEqual(nb.LUMETRI["saturation"], 16)
        self.assertEqual(nb.LUMETRI["contrast"], 20)
        self.assertEqual(nb.LUMETRI["blacks"], 24)
        for look, values in nb.LOOKS.items():
            self.assertTrue(set(values) <= set(nb.LUMETRI), look)

    def test_lumetri_and_look_reach_premiere_as_indices(self):
        c = MockClient()
        b = builder(c)
        b.transform({"kind": "clip", "src": "A001.mov", "t0": 0, "t1": 2, "look": "xerox",
                     "lumetri": {"exposure": 0.5}}, "c1")
        sets = {(x["property"], x["value"]) for t, x in c.calls if t == "set_effect_property"}
        self.assertEqual(sets, {(16, 0), (20, 45), (24, -20), (19, 0.5)})
        with self.assertRaises(nb.BuildError):
            builder(MockClient()).transform({"kind": "clip", "src": "x", "t0": 0, "t1": 1, "lumetri": {"vibrance": 3}}, "c")
        with self.assertRaises(nb.BuildError):
            builder(MockClient()).transform({"kind": "clip", "src": "x", "t0": 0, "t1": 1, "look": "sepia"}, "c")

    def test_keyframes_crop_and_clamp(self):
        c = MockClient()
        builder(c).transform({"kind": "mov", "src": "g.mov", "t0": 1, "t1": 3, "keyframes": [
            {"prop": "cropRight", "t_seq": 0.2, "value": 100, "ease": "ease"},
            {"prop": "cropRight", "t_seq": 9, "value": 0}]}, "c1")
        times = [x["time"] for t, x in c.calls if t == "set_clip_transform"]
        self.assertEqual(times, [1.0, nb.snap(3 - 1 / FPS, FPS)])
        interp = [x for t, x in c.calls if t == "set_keyframe_interpolation"]
        self.assertEqual(interp[0]["property"], "Crop Right")
        with self.assertRaises(nb.BuildError):
            builder(MockClient()).transform({"kind": "mov", "src": "g", "t0": 0, "t1": 1,
                                             "keyframes": [{"prop": "skew", "t_seq": 0, "value": 1}]}, "c")

    def test_motion_is_rebased_after_cover_fit(self):
        c = MockClient(dims="1920 x 1080 (1.0)")
        builder(c).transform({"kind": "photo", "src": "B002.mov", "t0": 0, "t1": 2, "x": 500, "y": 500, "scale": 50,
                              "box": [0, 0, 960, 1080],
                              "motion": [{"prop": "position", "keys": [{"t": 0, "v": [500, 500]}, {"t": 1, "v": [520, 500]}]},
                                         {"prop": "scale", "keys": [{"t": 0, "v": 50}, {"t": 1, "v": 55}]}]}, "c1")
        scale, crop, x, y = nb.cover_fit(1920, 1080, [0, 0, 960, 1080])
        tr = [x_ for t, x_ in c.calls if t == "set_clip_transform"]
        self.assertAlmostEqual(tr[0]["scale"], scale)
        pos = [k for k in tr if "time" in k and "x" in k]
        self.assertAlmostEqual(pos[0]["x"], x)
        self.assertAlmostEqual(pos[1]["x"], x + 20)
        sc = [k["scale"] for k in tr if "time" in k and "scale" in k]
        self.assertAlmostEqual(sc[1], 55 * scale / 50)


    def test_motion_of_a_boxed_item_without_plan_position_is_relative_to_the_box(self):
        c = MockClient(dims="1920 x 1080 (1.0)")
        builder(c).transform({"kind": "photo", "src": "B002.mov", "t0": 0, "t1": 2, "box": [0, 0, 960, 1080],
                              "motion": [{"prop": "position", "keys": [{"t": 0, "v": [480, 540]}]},
                                         {"prop": "scale", "keys": [{"t": 1, "v": 110}]}]}, "c1")
        scale, crop, x, y = nb.cover_fit(1920, 1080, [0, 0, 960, 1080])
        tr = [x_ for t, x_ in c.calls if t == "set_clip_transform" and "time" in x_]
        self.assertAlmostEqual(tr[0]["x"], x)
        self.assertAlmostEqual(tr[1]["scale"], 1.1 * scale)


class MockClient:
    """In-process stand-in for premiere_client.Client: records calls, answers what the builder reads."""

    def __init__(self, dims="1920 x 1080 (1.0)"):
        self.calls, self.dims = [], dims

    def call_json(self, tool, **kw):
        self.calls.append((tool, kw))
        if tool == "find_project_items":
            return [{"name": kw["query"], "nodeId": "n-" + kw["query"], "type": "clip"}]
        if tool == "get_project_item_info":
            return {"Video Info": self.dims}
        return {}


def builder(client, **args):
    a = argparse.Namespace(gfx_bin="03 Graphics", stills_bin="Stills", media_root=None, plan="plan.json",
                           limiter_ceiling=-2.5, **args)
    return nb.Builder(client, {"size": [1920, 1080]}, FPS, [], [], a)


class PremiereNameCollision(unittest.TestCase):
    """Premiere names an imported item after its file. Two different files with one name (After Effects packages
    all render composition.mov) must never collapse onto one project item, in a plan or across builds."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-nb-name-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.files = {}
        for name, byte in (("shed", b"S"), ("mirror", b"M")):
            (self.tmp / name).mkdir()
            f = self.tmp / name / "composition.mov"
            f.write_bytes(byte * 4096)                         # same size, different content
            self.files[name] = f

    def item(self, name, t0, src=None, **kw):
        return it(t0, t0 + 1, kind="clip", src=src or "composition.mov", path=str(self.files[name]), **kw)

    def test_plan_refuses_two_files_that_share_a_premiere_name(self):
        vids = [self.item("shed", 0), self.item("mirror", 1)]
        with self.assertRaisesRegex(nb.BuildError, "same Premiere name"):
            nb.validate_plan(vids, [], {"size": [1080, 1920], "fps": 30})

    def test_the_name_comparison_ignores_case_and_unicode_form(self):
        vids = [self.item("shed", 0), self.item("mirror", 1, src="Composition.MOV")]
        with self.assertRaisesRegex(nb.BuildError, "same Premiere name"):
            nb.validate_plan(vids, [], {"size": [1080, 1920], "fps": 30})

    def test_one_file_used_twice_is_still_one_item(self):
        vids = [self.item("shed", 0), self.item("shed", 2)]
        nb.validate_plan(vids, [], {"size": [1080, 1920], "fps": 30})

    def lookup_against(self, existing):
        class Client(MockClient):
            def call_json(inner, tool, **kw):
                inner.calls.append((tool, kw))
                if tool == "find_project_items":
                    return [{"name": "composition.mov", "nodeId": "n-old", "type": "clip", "mediaPath": str(existing)}]
                return {}
        return builder(Client()).lookup("composition.mov", str(self.files["mirror"]))

    def test_an_existing_item_from_a_same_size_different_file_is_not_reused(self):
        self.assertEqual(self.files["shed"].stat().st_size, self.files["mirror"].stat().st_size)
        with self.assertRaisesRegex(nb.BuildError, "already holds .*different content"):
            self.lookup_against(self.files["shed"])

    def test_an_existing_item_from_a_different_size_file_is_not_reused(self):
        other = self.tmp / "longer" / "composition.mov"
        other.parent.mkdir()
        other.write_bytes(b"L" * 8192)
        with self.assertRaisesRegex(nb.BuildError, "already holds .*8192 bytes, not 4096"):
            self.lookup_against(other)

    def test_an_existing_item_from_an_identical_copy_is_reused(self):
        copy = self.tmp / "copy.mov"
        shutil.copy(self.files["mirror"], copy)
        self.assertEqual([h["nodeId"] for h in self.lookup_against(copy)], ["n-old"])


class Build(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-nb-"))
        home = self.tmp / "home"
        home.mkdir()
        (home / "connector.json").write_text(json.dumps({"node": sys.executable, "server": str(FAKE)}))
        self.project = self.tmp / "Film"
        (self.project / ".claude").mkdir(parents=True)
        (self.project / "CLAUDE.md").write_text("# test\n")
        shutil.copy(SKILL / "assets" / "harness" / "claude-settings.json", self.project / ".claude" / "settings.json")
        self.log = self.tmp / "requests.jsonl"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("FAKE_", "FILM_EDITOR_CONNECTOR_"))}
        self.env.update(FILM_EDITOR_HOME=str(home), FAKE_LOG=str(self.log),
                        FAKE_PROJECT_PATH=str(self.project / "Sandbox.prproj"))
        pkg_dir = self.tmp / "pkg"
        pkg_dir.mkdir()
        (pkg_dir / "spec.json").write_text(json.dumps({"graphics_layers": [
            {"file": "title_plate.mov", "role": "plates", "z_order": 0, "seq_in": 0, "seq_out": 4},
            {"file": "title_type.mov", "role": "type", "z_order": 2, "seq_in": 0.5, "seq_out": 4,
             "native_keyframes": [{"prop": "opacity", "t_seq": 0.5, "value": 0, "ease": "ease"},
                                  {"prop": "opacity", "t_seq": 1.0, "value": 100}]}]}))
        self.pkg = pkg_dir / "spec.json"
        for name in ("title_plate.mov", "title_type.mov"):
            (pkg_dir / name).write_bytes(PNG)
        self.plan = self.tmp / "plan.json"
        self.plan.write_text(json.dumps({
            "size": [1920, 1080], "fps": 30,
            "video": [
                {"kind": "clip", "src": "A001.mov", "t0": 0, "t1": 4, "sourceIn": 10, "sourceOut": 14},
                {"kind": "clip", "src": "B002.mov", "t0": 4, "t1": 6, "sourceIn": 0, "sourceOut": 2,
                 "lumetri": {"saturation": 80, "contrast": 10}},
                {"kind": "photo", "src": "portrait.jpg", "t0": 1, "t1": 3, "box": [960, 0, 960, 1080],
                 "slide": {"from_x": 1600, "to_x": 1440, "t": [1, 2]}},
            ],
            "audio": [
                {"src": "song.wav", "t0": 0, "t1": 6, "sourceIn": 0, "sourceOut": 6, "gain": -6, "fin": 0.5,
                 "env": [[3, -12]]},
                {"src": "interview.mov", "t0": 2, "t1": 5, "sourceIn": 30, "sourceOut": 33, "role": "secondary"},
            ],
            "markers": [{"time": 4, "name": "chapter 2"}],
        }))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def build(self, *extra, **env):
        p = subprocess.run([sys.executable, str(SCRIPT), "--plan", str(self.plan), "--name", "Test v01",
                            "--pkg", str(self.pkg), "--project", str(self.project), "--expect-project", "Sandbox.prproj",
                            "--assume-lease", "--timeout", "20", *extra],
                           capture_output=True, text=True, env={**self.env, **env}, timeout=120)
        return p.returncode, p.stdout, p.stderr

    def calls(self, tool=None):
        msgs = [json.loads(l) for l in self.log.read_text().splitlines()]
        return [m["params"] for m in msgs if m.get("method") == "tools/call" and (tool is None or m["params"]["name"] == tool)]

    def test_canonical_track_identity_and_exact_span_through_fake_connector(self):
        media = self.tmp / "photo.png"
        media.write_bytes(PNG)
        production = {
            "version": 1, "width": 1920, "height": 1080,
            "rate": {"numerator": 30000, "denominator": 1001},
            "tracks": [{"id": "lower", "kind": "video"}, {"id": "upper", "kind": "video"}],
            "media": [{"id": "photo", "kind": "image", "file": media.name, "sha256": hashlib.sha256(PNG).hexdigest()}],
            "clips": [{"id": "still", "track": "upper", "media": "photo", "start_frame": 30, "duration_frames": 45}],
        }
        compiled = adapter.compile_plan(production, self.tmp)
        self.assertIsInstance(compiled, dict, compiled)
        self.assertEqual(compiled["fps"], "30000/1001")
        self.pkg.write_text("{}")
        self.plan.write_text(json.dumps(compiled))
        rc, out, err = self.build("--save", "--no-limiter")
        self.assertEqual(rc, 0, out + err)
        report = json.loads((self.tmp / "build_Test_v01.json").read_text())
        self.assertEqual(report["observed_clips"][0]["trackIndex"], 1)
        self.assertTrue(adapter.verify(production, report)["ok"])
        report["observed_clips"][0]["projectItemId"] = "wrong-item"
        self.assertTrue(any("source identity" in c["reason"] for c in adapter.verify(production, report)["content"]))
        report["observed_clips"][0]["projectItemId"] = report["observed_sources"]["still"]["projectItemId"]
        report["observed_clips"][0]["start"] += 1001 / 30000
        self.assertTrue(adapter.verify(production, report)["misplaced"])
        production["clips"][0]["layout"] = {"test": True}
        refusal = adapter.compile_plan(production, self.tmp)
        self.assertIsInstance(refusal, Unsupported)
        self.assertIn("layout", refusal.reason)

    def test_mixed_source_identities_save_and_resume_through_fake_connector(self):
        digest_media = self.tmp / "digest.png"
        path_media = self.tmp / "path.png"
        for path in (digest_media, path_media):
            path.write_bytes(PNG)
        plan = {"size": [1920, 1080], "fps": 30, "video": [
            {"id": "digest", "kind": "img", "src": digest_media.name, "path": str(digest_media), "t0": 0, "t1": 1,
             "source_sha256": hashlib.sha256(PNG).hexdigest()},
            {"kind": "img", "src": path_media.name, "path": str(path_media), "t0": 1, "t1": 2},
        ]}
        self.plan.write_text(json.dumps(plan))
        self.pkg.write_text("{}")
        state = self.tmp / "mixed.json"
        for flags in ((), ("--resume",)):
            rc, out, err = self.build("--save", "--no-limiter", *flags, FAKE_STATE=str(state))
            self.assertEqual(rc, 0, out + err)
            report = json.loads((self.tmp / "build_Test_v01.json").read_text())
            self.assertEqual(report["readback_problems"], [])
            self.assertTrue(report["saved"])
            self.assertEqual(len(self.calls("overwrite_clip")), 2)

        # Legacy import lookup accepts an online same-size file. Final readback must verify the exact path.
        wrong_dir = self.tmp / "wrong"
        wrong_dir.mkdir()
        wrong_path = wrong_dir / path_media.name
        wrong_path.write_bytes(PNG)
        saved = json.loads(state.read_text())
        saved["items"][path_media.name]["mediaPath"] = str(wrong_path)
        state.write_text(json.dumps(saved))
        saves = len(self.calls("save_project"))
        rc, out, err = self.build("--save", "--no-limiter", "--resume", FAKE_STATE=str(state))
        self.assertEqual(rc, 2, out + err)
        self.assertIn(f"{path_media.name!r} does not match its verified path", err)
        self.assertEqual(len(self.calls("save_project")), saves)

        requests = len(self.calls())
        digest_media.write_bytes(b"x" * len(PNG))
        rc, out, err = self.build("--save", "--no-limiter", "--resume", FAKE_STATE=str(state))
        self.assertEqual(rc, 2, out + err)
        self.assertIn("cannot verify the declared source SHA-256", err)
        self.assertEqual(len(self.calls()), requests)

    def test_canonical_build_requires_a_digest_for_every_item(self):
        media = self.tmp / "path.png"
        media.write_bytes(PNG)
        self.plan.write_text(json.dumps({
            "size": [1920, 1080], "fps": 30, "canonical_tracks": [{"id": "V1", "kind": "video"}],
            "video": [{"id": "still", "kind": "img", "src": media.name, "path": str(media), "t0": 0, "t1": 1,
                       "track_id": "V1"}],
        }))
        self.pkg.write_text("{}")
        rc, out, err = self.build()
        self.assertEqual(rc, 1, out + err)
        self.assertIn("a canonical native item needs a source path and SHA-256", err)
        self.assertFalse(self.log.exists())

    def test_canonical_compile_refuses_equal_basenames_and_preserves_a_mixed_rate_trim(self):
        for directory in ("left", "right"):
            folder = self.tmp / directory
            folder.mkdir()
            (folder / "shared.mov").write_bytes(directory.encode())
        doc = {"version": 1, "width": 1920, "height": 1080, "fps": 30,
               "tracks": [{"id": "V1", "kind": "video"}],
               "media": [{"id": name, "kind": "video", "file": f"{name}/shared.mov",
                          "rate": {"numerator": 30000, "denominator": 1001}} for name in ("left", "right")],
               "clips": [{"id": name + "-cut", "track": "V1", "media": name, "start_frame": n * 1001,
                           "duration_frames": 1001, "in_frame": 2, "out_frame": 1002}
                          for n, name in enumerate(("left", "right"))]}
        result = adapter.compile_plan(doc, self.tmp)
        self.assertIsInstance(result, Unsupported)
        self.assertIn("same Premiere basename", result.reason)
        doc["clips"].pop()
        plan = adapter.compile_plan(doc, self.tmp)
        shot = plan["video"][0]
        self.assertAlmostEqual(nb.source_range(shot, "video", 30)[0], 2 * 1001 / 30000)
        self.assertNotEqual(nb.source_range(shot, "video", 30)[0], 2 / 30)
        doc["clips"][0].update(duration_frames=1000)
        self.assertIn("normal-speed placement", adapter.compile_plan(doc, self.tmp).reason)

    def test_canonical_build_refuses_wrong_source_bytes_before_connector(self):
        path = self.tmp / "wrong.png"
        path.write_bytes(PNG)
        with self.assertRaisesRegex(nb.BuildError, "declared source SHA-256"):
            import intent
            nb.verify_source_digests([{"src": path.name, "path": str(path), "source_sha256": "0" * 64}],
                                     intent.Hashes(self.tmp), lambda: None)

    def test_canonical_build_refuses_a_same_size_wrong_existing_project_item_before_mutation(self):
        good_dir, other_dir = self.tmp / "good", self.tmp / "other"
        good_dir.mkdir()
        other_dir.mkdir()
        good, wrong = good_dir / "photo.png", other_dir / "photo.png"
        good.write_bytes(PNG)
        wrong.write_bytes(b"x" * len(PNG))
        plan = {"size": [1920, 1080], "fps": 30, "canonical_tracks": [{"id": "V1", "kind": "video"}],
                "video": [{"kind": "img", "id": "still", "src": good.name, "path": str(good), "t0": 0, "t1": 1,
                           "track_id": "V1", "source_sha256": hashlib.sha256(PNG).hexdigest()}]}
        self.plan.write_text(json.dumps(plan))
        self.pkg.write_text("{}")
        state = self.tmp / "wrong-source.json"
        state.write_text(json.dumps({"locked": [], "bins": [], "volumes": {},
                                     "items": {"photo.png": {"name": "photo.png", "nodeId": "foreign", "type": "file",
                                                             "mediaPath": str(wrong)}}}))
        rc, out, err = self.build(FAKE_STATE=str(state))
        self.assertEqual(rc, 2, out + err)
        self.assertIn("verified path and digest", err)
        self.assertFalse(any(self.calls(name) for name in ("import_media", "create_sequence", "overwrite_clip", "save_project")))

    def test_full_build_removes_linked_halves_and_reads_back_clean(self):
        state = self.tmp / "linked.json"
        rc, out, err = self.build(FAKE_STATE=str(state))
        self.assertEqual(rc, 0, out + err)
        report = json.loads((self.tmp / "build_Test_v01.json").read_text())
        self.assertEqual(report["readback_problems"], [])
        self.assertEqual(report["linked_halves_removed"], 3)     # A001 and B002 audio, interview.mov video
        self.assertFalse(report["saved"])
        self.assertEqual(self.calls("save_project"), [])
        removes = self.calls("remove_clip")
        self.assertEqual(len(removes), 3)
        self.assertTrue(all(r["arguments"]["includeLinked"] is False for r in removes))
        clips = json.loads(state.read_text())["sequences"][0]["clips"]
        self.assertEqual({(c["name"], c["trackType"]) for c in clips}, {
            ("A001.mov", "video"), ("B002.mov", "video"), ("portrait.jpg", "video"),
            ("title_plate.mov", "video"), ("title_type.mov", "video"), ("song.wav", "audio"), ("interview.mov", "audio"),
        })
        self.assertFalse(any(c["linkedIds"] for c in clips))
        # cover-fit used Premiere's dimensions (portrait), not ffprobe's
        info = self.calls("get_project_item_info")
        self.assertEqual(len(info), 1)
        # Lumetri by index, never by name
        props = [c["arguments"]["property"] for c in self.calls("set_effect_property")
                 if c["arguments"]["effect"] == "Lumetri Color"]
        self.assertEqual(sorted(props), [16, 20])
        # Occupied picture tracks are protected during the linked interview audio overwrite.
        locked = set()
        for call in self.calls():
            args = call["arguments"]
            if call["name"] == "set_track_locked":
                track = args["trackType"], args["trackIndex"]
                (locked.add if args["locked"] else locked.discard)(track)
            if call["name"] == "overwrite_clip" and args["trackType"] == "audio" and args["sourceIn"] == 30:
                self.assertIn(("video", 0), locked)
        self.assertFalse(locked)
        names = [c["arguments"]["name"] for c in self.calls("rename_track")]
        self.assertIn("GFX 1", names)
        self.assertIn("SECONDARY", names)

    def test_portrait_photo_is_fitted_with_premieres_dimensions(self):
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        scale = nb.cover_fit(3024, 4032, [960, 0, 960, 1080])[0]        # the fake reports 3024 x 4032 (EXIF)
        scales = {c["arguments"]["scale"] for c in self.calls("set_clip_transform") if "scale" in c["arguments"]}
        self.assertIn(scale, scales)
        self.assertNotIn(nb.cover_fit(4032, 3024, [960, 0, 960, 1080])[0], scales)

    def test_every_audio_clip_gets_a_normalised_safety_limiter(self):
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        lim = [c["arguments"] for c in self.calls("set_effect_property") if c["arguments"]["effect"] == "Hard Limiter"]
        self.assertEqual(sorted((x["property"], x["value"]) for x in lim), [(1, 0.975), (1, 0.975), (7, 1), (7, 1)])
        report = json.loads((self.tmp / "build_Test_v01.json").read_text())
        self.assertEqual((report["limiter_ceiling_db"], report["limited_audio_clips"]), (-2.5, 2))

    def test_limiter_ceiling_option_and_no_limiter(self):
        rc, out, err = self.build("--limiter-ceiling", "-1")
        self.assertEqual(rc, 0, out + err)
        vals = {c["arguments"]["value"] for c in self.calls("set_effect_property")
                if c["arguments"]["effect"] == "Hard Limiter" and c["arguments"]["property"] == 1}
        self.assertEqual(vals, {0.99})
        self.log.unlink()
        rc, out, err = self.build("--no-limiter", "--name", "Test v02")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual([c for c in self.calls("apply_effect") if c["arguments"]["effectName"] == "Hard Limiter"], [])

    def test_a_limiter_ceiling_above_0_db_is_a_usage_error(self):
        rc, out, err = self.build("--limiter-ceiling", "3")
        self.assertEqual(rc, 1, out + err)
        self.assertFalse(self.log.exists())

    def test_package_photo_replaces_the_plan_item_at_its_box(self):
        plan = json.loads(self.plan.read_text())
        plan["video"][2].update(id="ph1", sourceIn=30, sourceOut=32)
        self.plan.write_text(json.dumps(plan))
        spec = json.loads(self.pkg.read_text())
        spec.update(id="G-01", photos=[{"plan_video": "ph1", "file": "photos/ph1.png", "box_xywh_px": [1000, 100, 600, 800],
                                        "native_keyframes": [{"prop": "rotation", "t_seq": 1, "value": -3}]}])
        self.pkg.write_text(json.dumps(spec))
        (self.pkg.parent / "photos").mkdir()
        (self.pkg.parent / "photos" / "ph1.png").write_bytes(PNG)
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        imp = [c["arguments"] for c in self.calls("import_media") if c["arguments"]["filePaths"][0].endswith("ph1.png")]
        self.assertEqual(imp[0]["targetBinPath"], "03 Graphics/G-01 photos")
        bins = [c["arguments"] for c in self.calls("create_bin")]
        self.assertIn({"name": "G-01 photos", "parentBinPath": "03 Graphics"}, bins)
        self.assertEqual(len(bins), len({b["name"] for b in bins}))       # an existing bin is never created again
        tr = [c["arguments"] for c in self.calls("set_clip_transform")]
        self.assertIn(1300, [t.get("x") for t in tr])
        self.assertIn(-3, [t.get("rotation") for t in tr])
        self.assertEqual(self.calls("get_project_item_info"), [])          # no cover-fit: the PNG is box-sized
        ov = [c["arguments"] for c in self.calls("overwrite_clip") if c["arguments"]["time"] == 1.0]
        self.assertEqual((ov[0]["sourceIn"], ov[0]["sourceOut"]), (0.0, 2.0))   # a still starts at 0

    def test_package_photo_for_an_unknown_plan_item_stops(self):
        spec = json.loads(self.pkg.read_text())
        spec["photos"] = [{"plan_video": "nope", "file": "x.png", "box_xywh_px": [0, 0, 10, 10]}]
        self.pkg.write_text(json.dumps(spec))
        rc, out, err = self.build()
        self.assertEqual(rc, 1, out + err)
        self.assertIn("do not exist", err)

    def test_missing_layer_file_stops_before_premiere(self):
        (self.pkg.parent / "title_type.mov").unlink()
        rc, out, err = self.build()
        self.assertEqual(rc, 1, out + err)
        self.assertIn("layer file missing", err)
        self.assertFalse(self.log.exists())

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_freeze_at_places_a_still_of_that_frame(self):
        media = self.tmp / "media"
        media.mkdir()
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=30:duration=2",
                        str(media / "B002.mov")], check=True)
        plan = json.loads(self.plan.read_text())
        plan["video"][1]["freeze_at"] = 1.0
        self.plan.write_text(json.dumps(plan))
        rc, out, err = self.build("--media-root", str(media))
        self.assertEqual(rc, 0, out + err)
        stills = list((self.tmp / "stills").glob("B002_*_f1.000.png"))
        self.assertEqual(len(stills), 1)
        still = stills[0].resolve()
        self.assertGreater(still.stat().st_size, 0)
        imp = [c["arguments"] for c in self.calls("import_media")]
        self.assertIn({"filePaths": [str(still)], "targetBinPath": "02 Photos/Stills"}, imp)

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_verified_freeze_regenerates_an_untrusted_cached_picture(self):
        import intent
        media = self.tmp / "source.mov"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=30:duration=1",
                        str(media)], check=True)
        item = {"src": media.name, "path": str(media), "still": True, "freeze_at": 0.5}
        png = Path(nb.extract_stills([item], self.plan, hashes=intent.Hashes(self.project))[0]["path"])
        first = png.read_bytes()
        png.write_bytes(b"untrusted pixels")
        got = nb.extract_stills([item], self.plan, hashes=intent.Hashes(self.project))
        self.assertEqual(Path(got[0]["path"]).read_bytes(), first)

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_freeze_at_past_the_end_stops_before_premiere(self):
        media = self.tmp / "media"
        media.mkdir()
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=30:duration=1",
                        str(media / "B002.mov")], check=True)
        plan = json.loads(self.plan.read_text())
        plan["video"][1]["freeze_at"] = 30.0
        self.plan.write_text(json.dumps(plan))
        rc, out, err = self.build("--media-root", str(media))
        self.assertEqual(rc, 1, out + err)
        self.assertIn("no frame extracted", err)
        self.assertFalse(self.log.exists())

    def test_freeze_at_without_its_source_stops_before_premiere(self):
        plan = json.loads(self.plan.read_text())
        plan["video"][1]["freeze_at"] = 1.0
        self.plan.write_text(json.dumps(plan))
        rc, out, err = self.build("--media-root", str(self.tmp / "nowhere"))
        self.assertEqual(rc, 1, out + err)
        self.assertIn("needs the source file", err)
        self.assertFalse(self.log.exists())

    def test_track_names_and_markers_are_normalised(self):
        plan = json.loads(self.plan.read_text())
        plan["track_names"] = {"secondary": "LIVE 2 / CROWD"}
        plan["markers"] = [{"t": 4, "name": "chapter 2", "type": "beat"}]
        self.plan.write_text(json.dumps(plan))
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("LIVE 2 - CROWD", [c["arguments"]["name"] for c in self.calls("rename_track")])
        self.assertEqual(self.calls("add_markers")[0]["arguments"]["markers"],
                         [{"time": 4, "name": "chapter 2", "type": "comment"}])

    def test_readback_catches_a_misplaced_clip(self):
        rc, out, err = self.build(FAKE_SHIFT="B002.mov")
        self.assertEqual(rc, 6, out + err)
        report = self.tmp / "build_Test_v01.json"
        problems = json.loads(report.read_text())["readback_problems"] if report.exists() else []
        self.assertIn("B002.mov", out + err + "\n".join(problems))

    def test_build_accepts_source_marks_serialized_to_milliseconds(self):
        plan = json.loads(self.plan.read_text())
        plan.update(video=[dict(plan["video"][0], t0=0, t1=1.033, sourceIn=10.033, sourceOut=11.067)],
                    audio=[])
        self.plan.write_text(json.dumps(plan))
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        args = self.calls("overwrite_clip")[0]["arguments"]
        self.assertAlmostEqual(args["sourceIn"], 10 + 1 / 30)
        self.assertAlmostEqual(args["sourceOut"], 11 + 2 / 30)

    def test_readback_rejects_a_one_frame_gap_a_source_slip_and_a_wrong_item(self):
        for i, fault in enumerate(("FAKE_SHORT", "FAKE_SLIP", "FAKE_WRONG_ITEM"), 1):
            with self.subTest(fault=fault):
                self.log.unlink(missing_ok=True)
                report_path = self.tmp / f"build_Fault_{i}_v01.json"
                rc, out, err = self.build("--save", "--name", f"Fault {i} v01", **{fault: "A001.mov"})
                self.assertEqual(rc, 6, out + err)
                diagnostics = out + err
                if report_path.exists():
                    diagnostics += "\n".join(json.loads(report_path.read_text())["readback_problems"])
                self.assertIn("A001.mov", diagnostics)
                calls = self.calls()
                self.assertFalse(any(c["name"] == "save_project" for c in calls))
                attempted = [(j, c["arguments"]) for j, c in enumerate(calls) if c["name"] == "overwrite_clip"]
                placed_at, target = next((j, c) for j, c in attempted if (c["sourceIn"], c["sourceOut"]) == (10, 14))
                self.assertEqual(sum(c["nodeId"] == target["nodeId"] for _, c in attempted), 1)
                self.assertFalse(any(c["name"] in ("unlink_clip", "remove_clip", "trim_clip")
                                     for c in calls[placed_at + 1:]))

    def test_a_still_is_judged_on_its_timeline_span_not_on_premieres_still_source_timing(self):
        # Native acceptance 2026-12-11 (#53 step 11): Premiere 26.5.3 placed a 1 s still at 2.0 s ending at 2.9667 s
        # with sourceIn 3599.9667 (a still is conformed to a 29.97 fps item timebase), and the build stopped (exit 6)
        state = self.tmp / "still.json"
        rc, out, err = self.build("--save", FAKE_STATE=str(state), FAKE_STILL_TIMEBASE="portrait.jpg")
        self.assertEqual(rc, 0, out + err)
        clips = [c for q in json.loads(state.read_text())["sequences"] for c in q["clips"] if c["name"] == "portrait.jpg"]
        self.assertGreater(clips[0]["sourceIn"], 3599)
        self.assertAlmostEqual(clips[0]["end"], 3)          # extended over the frame Premiere left black
        trims = self.calls("trim_clip")
        self.assertEqual(len(trims), 1)
        self.assertEqual((trims[0]["arguments"]["newEnd"], trims[0]["arguments"]["includeLinked"]), (3, False))
        self.log.unlink(missing_ok=True)
        rc, out, err = self.build("--save", "--resume", FAKE_STATE=str(state), FAKE_STILL_TIMEBASE="portrait.jpg")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.calls("trim_clip"), [])        # a resume reads the extended still and leaves it
        # the same native behaviour on a clip is still a readback failure: clip checks are not loosened
        self.log.unlink(missing_ok=True)
        rc, out, err = self.build("--save", "--name", "Clip v01", FAKE_STILL_TIMEBASE="A001.mov")
        self.assertEqual(rc, 6, out + err)
        self.assertIn("A001.mov", out + err)

    def test_a_still_may_end_one_frame_early_but_never_late_or_two_frames_early(self):
        want = nb.expected_clip({"kind": "photo", "src": "p.jpg", "t0": 2, "t1": 3}, "video", 1, 30)
        self.assertTrue(want["still"])
        ok = dict(trackType="video", trackIndex=1, start=2.0, end=2.9667, sourceIn=3599.9667, sourceOut=3600.9333)
        self.assertEqual(nb.clip_differences(want, ok), [])
        self.assertEqual(nb.clip_differences(want, dict(ok, end=3.0)), [])
        for end in (3.0334, 2.9334):
            self.assertTrue(nb.clip_differences(want, dict(ok, end=end)), end)
        self.assertTrue(nb.clip_differences(want, dict(ok, start=2.0334)))
        clip = nb.expected_clip({"kind": "clip", "src": "a.mov", "t0": 2, "t1": 3, "sourceIn": 0, "sourceOut": 1},
                                "video", 0, 30)
        self.assertNotIn("still", clip)
        self.assertTrue(nb.clip_differences(clip, dict(ok, trackIndex=0, sourceIn=0, sourceOut=0.9667)))

    def test_lean_and_full_reads_refuse_save_with_an_unreported_one_frame_residual(self):
        for mode, flags, diagnostic in (
            ("lean", (), "unexpected clip"),
            ("full", ("--full-reads",), "unidentifiable placement"),
        ):
            with self.subTest(mode=mode):
                self.log.unlink(missing_ok=True)
                state = self.tmp / f"residual-{mode}.json"
                rc, out, err = self.build("--save", "--retention", "off", "--name", f"Residual {mode} v01", *flags,
                                          FAKE_STATE=str(state), FAKE_RESIDUAL="portrait.jpg")
                self.assertEqual(rc, 6, out + err)
                self.assertIn(diagnostic, err)
                self.assertFalse(self.calls("save_project"))
                recorded = json.loads(state.read_text())
                clips = [c for seq in recorded["sequences"] for c in seq["clips"]]
                portrait = next(clip for clip in clips if clip["name"] == "portrait.jpg")
                residual, = [clip for clip in clips if clip["name"] == "residual.mov"]
                self.assertEqual(residual["start"], portrait["end"])
                self.assertAlmostEqual(residual["end"] - residual["start"], 1 / FPS)
                self.assertEqual(residual["trackType"], "video")
                self.assertEqual(residual["trackIndex"], portrait["trackIndex"])
                self.assertEqual(residual["projectItemId"], recorded["items"]["A001.mov"]["nodeId"])
                self.assertNotIn(residual["clipId"], [c["arguments"].get("clipId") for c in self.calls("get_clip_info")])

    def test_a_one_frame_overlap_preserves_both_planned_ends(self):
        plan = json.loads(self.plan.read_text())
        plan["video"][1].update(t0=4 - 1 / FPS, sourceOut=2 + 1 / FPS)
        self.plan.write_text(json.dumps(plan))
        state = self.tmp / "overlap.json"
        rc, out, err = self.build(FAKE_STATE=str(state))
        self.assertEqual(rc, 0, out + err)
        clips = json.loads(state.read_text())["sequences"][0]["clips"]
        first, second = [next(c for c in clips if c["name"] == name) for name in ("A001.mov", "B002.mov")]
        self.assertNotEqual(first["trackIndex"], second["trackIndex"])
        self.assertEqual((first["start"], first["end"], second["end"]), (0, 4, 6))
        self.assertAlmostEqual(second["start"], 4 - 1 / FPS)

    def test_fractional_frame_rates_keep_late_cuts_on_the_ntsc_grid(self):
        ntsc_fps = 30000 / 1001
        for label in (29.97, ntsc_fps):
            with self.subTest(fps=label):
                frame = 150000
                start, boundary, end = [n / ntsc_fps for n in (frame, frame + 2, frame + 4)]
                off_grid = 0.4 / ntsc_fps
                self.plan.write_text(json.dumps({"size": [1920, 1080], "fps": label, "audio": [], "video": [
                    {"kind": "clip", "src": "A001.mov", "t0": start - off_grid, "t1": boundary + off_grid,
                     "sourceIn": 10.01, "sourceOut": 10.01 + 2 / ntsc_fps},
                    {"kind": "clip", "src": "B002.mov", "t0": boundary - off_grid, "t1": end + off_grid,
                     "sourceIn": 20.02, "sourceOut": 20.02 + 2 / ntsc_fps},
                ]}))
                state = self.tmp / f"ntsc-{label}.json"
                rc, out, err = self.build(FAKE_STATE=str(state))
                self.assertEqual(rc, 0, out + err)
                clips = json.loads(state.read_text())["sequences"][0]["clips"]
                first, second = [next(c for c in clips if c["name"] == name) for name in ("A001.mov", "B002.mov")]
                self.assertEqual(first["trackIndex"], second["trackIndex"])
                for actual, expected in zip((first["start"], first["end"], second["start"], second["end"]),
                                            (start, boundary, boundary, end)):
                    self.assertAlmostEqual(actual, expected, places=6)

    def test_wrong_project_stops_before_any_mutation(self):
        rc, out, err = self.build(FAKE_PROJECT="Other Film.prproj")
        self.assertEqual(rc, 7, out + err)
        self.assertIn("never switch projects", err)
        self.assertEqual(self.calls("create_sequence"), [])

    def test_same_name_project_elsewhere_stops(self):
        rc, out, err = self.build(FAKE_PROJECT_PATH="/Volumes/Backup/Sandbox.prproj")
        self.assertEqual(rc, 7, out + err)
        self.assertIn("not inside the project root", err)
        self.assertEqual(self.calls("create_sequence"), [])

    def test_another_open_project_stops(self):
        rc, out, err = self.build(FAKE_OTHER_OPEN="Old.prproj")
        self.assertEqual(rc, 7, out + err)
        self.assertEqual(self.calls("create_sequence"), [])

    def test_new_sequence_must_become_active_before_any_placement(self):
        rc, out, err = self.build(FAKE_NO_ACTIVATE="yes")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("active sequence", err)
        self.assertEqual(self.calls("overwrite_clip"), [])

    def test_ambiguous_item_names_stop(self):
        rc, out, err = self.build(FAKE_DUPLICATE="A001.mov")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("named 'A001.mov'", err)

    def test_save_only_when_asked_and_clean(self):
        rc, out, err = self.build("--save")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(len(self.calls("save_project")), 1)
        rc, out, err = self.build("--save", FAKE_SHIFT="B002.mov")
        self.assertEqual(rc, 6)

    def test_dry_run_needs_no_premiere(self):
        p = subprocess.run([sys.executable, str(SCRIPT), "--plan", str(self.plan), "--name", "x", "--pkg", str(self.pkg),
                            "--dry-run"], capture_output=True, text=True, env=self.env)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("title_type.mov", p.stdout)
        self.assertFalse(self.log.exists())

    def test_live_build_needs_the_lease(self):
        p = subprocess.run([sys.executable, str(SCRIPT), "--plan", str(self.plan), "--name", "x",
                            "--project", str(self.project), "--expect-project", "Sandbox.prproj"],
                           capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(p.returncode, 7, p.stdout + p.stderr)
        self.assertFalse(self.log.exists())


import premiere_levels as pl  # noqa: E402
import native_finish as nf  # noqa: E402


class Levels(unittest.TestCase):
    def test_clip_level_scale(self):
        self.assertAlmostEqual(pl.db_to_level(0), 0.17783, places=5)
        self.assertAlmostEqual(pl.db_to_level(3.0), 0.2512, places=4)
        self.assertAlmostEqual(pl.db_to_level(7.8), 0.4365, places=4)
        self.assertAlmostEqual(pl.db_to_level(15), 1.0)
        for db in (-30, -6, 0, 2.5, 15):
            self.assertAlmostEqual(pl.level_to_db(pl.db_to_level(db)), db)
        self.assertEqual(pl.level_to_db(0), float("-inf"))

    def test_hard_limiter_maximum_amplitude(self):
        self.assertAlmostEqual(pl.db_to_limiter(0), 1.0)
        self.assertAlmostEqual(pl.db_to_limiter(-2.5), 0.975)
        self.assertAlmostEqual(pl.db_to_limiter(-15), 0.85)
        self.assertAlmostEqual(pl.db_to_limiter(-100), 0.0)
        self.assertAlmostEqual(pl.limiter_to_db(0.85), -15)
        self.assertAlmostEqual(pl.limiter_to_db(0.975), -2.5)
        with self.assertRaises(ValueError):
            pl.db_to_limiter(1)
        with self.assertRaises(ValueError):
            pl.limiter_to_db(1.2)
        self.assertEqual(pl.LIMIT_TRUE_PEAK_INDEX, 7)

    def test_deliver_never_overwrites_and_falls_back_without_hard_links(self):
        tmp = Path(tempfile.mkdtemp(prefix="fe-dl-"))
        try:
            src, out = tmp / "f.r2.wav", tmp / "f.wav"
            src.write_bytes(b"new")
            real = os.link
            os.link = lambda *a, **k: (_ for _ in ()).throw(OSError(1, "Operation not permitted"))
            try:
                nf.deliver(src, out)
            finally:
                os.link = real
            self.assertEqual(out.read_bytes(), b"new")
            self.assertFalse(src.exists())
            src.write_bytes(b"newer")
            with self.assertRaises(nb.BuildError):
                nf.deliver(src, out)
            self.assertEqual(out.read_bytes(), b"new")
            self.assertTrue(src.exists())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_correction(self):
        self.assertEqual(nf.correction({"I": -16.4, "TP": -3}, -16.5, -2, 0.5), (0.0, None))
        self.assertEqual(nf.correction({"I": -20, "TP": -8}, -16.5, -2, 0.5), (3.5, None))
        off, note = nf.correction({"I": -20, "TP": -4}, -16.5, -2, 0.5)
        self.assertAlmostEqual(off, 2.0 - nf.PEAK_MARGIN)
        self.assertIn("true peak", note)
        self.assertEqual(nf.correction({"I": -14, "TP": -1}, -16.5, -2, 0.5), (-2.5, None))

    def test_a_tenth_of_a_decibel_is_not_worth_another_export(self):
        off, _ = nf.correction({"I": -17.2, "TP": 0.0}, -16.5, -2, 0.5)
        self.assertAlmostEqual(off, -2.0 - nf.PEAK_MARGIN)             # lands under the ceiling at the first correction
        self.assertEqual(nf.correction({"I": -19.3, "TP": -2.1}, -16.5, -2, 0.5)[0], 0.0)
        self.assertEqual(nf.correction({"I": -17.2, "TP": -2.45}, -16.5, -2, 0.5)[0], 0.25)       # this one reaches the target
        self.assertLess(nf.correction({"I": -19.2, "TP": -1.9}, -16.5, -2, 0.5)[0], 0)      # over the ceiling: still fixed


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class Finish(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-nf-"))
        home = self.tmp / "home"
        home.mkdir()
        (home / "connector.json").write_text(json.dumps({"node": sys.executable, "server": str(FAKE)}))
        self.project = self.tmp / "Film"
        (self.project / ".claude").mkdir(parents=True)
        (self.project / "CLAUDE.md").write_text("# test\n")
        self.log = self.tmp / "requests.jsonl"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("FAKE_", "FILM_EDITOR_CONNECTOR_"))}
        self.env.update(FILM_EDITOR_HOME=str(home), FAKE_LOG=str(self.log), FAKE_SEQUENCE="Film v07",
                        FAKE_PROJECT_PATH=str(self.project / "Sandbox.prproj"))
        self.out = self.tmp / "exports" / "Film_v07.wav"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def finish(self, *extra, **env):
        p = subprocess.run([sys.executable, str(SKILL / "scripts" / "native_finish.py"), "--project", str(self.project),
                            "--expect-project", "Sandbox.prproj", "--sequence", "Film v07", "--out", str(self.out),
                            "--target", "-16.5", "--assume-lease", "--timeout", "60", "--gate", "none", *extra],
                           capture_output=True, text=True, env={**self.env, **env}, timeout=180)
        return p.returncode, p.stdout, p.stderr

    def volume_calls(self):
        msgs = [json.loads(l) for l in self.log.read_text().splitlines()]
        return [m["params"]["arguments"] for m in msgs
                if m.get("method") == "tools/call" and m["params"]["name"] == "set_track_volume"]

    def test_gain_only_same_offset_on_every_track_then_verified(self):
        rc, out, err = self.finish()
        self.assertEqual(rc, 0, out + err)
        qa = json.loads(Path(f"{self.out}.qa.json").read_text())
        self.assertTrue(qa["loudness_ok"] and qa["true_peak_ok"], qa)
        self.assertGreaterEqual(len(qa["rounds"]), 2)                  # corrected, then re-exported and measured
        for n in range(1, len(qa["rounds"]) + 1):
            path = nf.round_path(self.out, n)
            record = json.loads(Path(f"{path}.round.json").read_text())
            self.assertEqual(record["round"], n)
            self.assertEqual(record["sha256"], nf.file_sha256(path if path.exists() else self.out))
        self.assertAlmostEqual(nf.measure(self.out)["I"], qa["final"]["I"], places=1)
        vols = self.volume_calls()
        self.assertEqual(len(vols), 4)
        self.assertEqual(len({v["volumeDb"] for v in vols}), 1)        # one delta for every track: balance kept
        self.assertTrue(self.out.exists())

    def exports_asked(self):
        return sum('"name": "export_sequence"' in x for x in self.log.read_text().splitlines())

    def test_a_loudness_correction_does_not_export_the_film_again(self):
        self.out = self.out.with_suffix(".mp4")
        rc, out, err = self.finish()
        self.assertEqual(rc, 0, out + err)
        qa = json.loads(Path(f"{self.out}.qa.json").read_text())
        self.assertEqual((qa["full_exports"], self.exports_asked(), len(qa["rounds"])), (1, 1, 2), qa)
        self.assertTrue(qa["loudness_ok"] and qa["true_peak_ok"], qa)
        self.assertEqual(len(self.volume_calls()), 4)                   # the project's tracks carry the same gain
        self.assertEqual(nf.audio_master.video_md5(nf.round_path(self.out, 1)), nf.audio_master.video_md5(self.out))
        event = json.loads((self.tmp / "home" / "review-gate-events.jsonl").read_text().splitlines()[-1])
        self.assertEqual((event["event"], event["full_exports"]), ("export", 1))

    def test_clipped_sound_and_a_direct_request_still_export_from_premiere(self):
        self.out = self.out.with_suffix(".mp4")
        rc, out, err = self.finish(FAKE_BASE_DB="24")
        self.assertGreaterEqual(self.exports_asked(), 2, out + err)
        self.log.unlink()
        self.out = self.out.with_name("Film_v08.mp4")
        self.finish("--correct", "export")
        self.assertEqual(self.exports_asked(), 2)

    def test_a_copy_never_replaces_a_file_or_changes_the_channels(self):
        src, out = self.tmp / "a.mov", self.tmp / "b.mov"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:duration=1", "-f", "lavfi", "-i",
                        "anoisesrc=duration=1", "-ac", "6", "-c:a", "pcm_s16le", str(src)], check=True)
        self.assertEqual(nf.gain_copy(src, out, -1)[0], None)
        self.assertFalse(out.exists())
        out.write_text("someone else's")
        with self.assertRaises(nf.BuildError):
            nf.gain_copy(src, out, -1)
        self.assertEqual(out.read_text(), "someone else's")

    def test_an_uncounted_export_is_still_delivered(self):
        (self.tmp / "home" / "review-gate-events.jsonl").mkdir()
        rc, out, err = self.finish()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("not counted", err)

    def test_the_review_gate_runs_on_the_delivered_file_and_only_reports(self):
        self.out = self.out.with_suffix(".mp4")
        rc, out, err = self.finish("--gate", "cut")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("REFUSED", out)
        self.assertEqual(len(list((self.project / ".film-editor" / "review-gate").glob("*.cut.json"))), 1)

    def test_sequence_switch_between_track_adjustments_stops_before_next_mutation(self):
        rc, output, error = self.finish("--save", FAKE_SWITCH_AT="3")
        self.assertEqual(rc, 7, output + error)
        self.assertEqual(len(self.volume_calls()), 1)
        self.assertFalse(self.out.exists())
        self.assertNotIn('"name": "save_project"', self.log.read_text())

    def test_same_project_name_at_another_path_refuses_gain_and_save(self):
        rc, output, error = self.finish("--save", FAKE_PROJECT_SWITCH_AT="2")
        self.assertEqual(rc, 7, output + error)
        self.assertIn("project path changed", error)
        self.assertEqual(self.volume_calls(), [])
        self.assertFalse(self.out.exists())
        self.assertNotIn('"name": "save_project"', self.log.read_text())

    def test_sequence_switch_after_last_export_refuses_save(self):
        rc, output, error = self.finish("--save", "--rounds", "1", FAKE_SWITCH_AT="2")
        self.assertEqual(rc, 7, output + error)
        self.assertFalse(self.out.exists())
        self.assertNotIn('"name": "save_project"', self.log.read_text())

    def guided_fixture(self):
        root = self.project.resolve()
        project = root / "Sandbox.prproj"
        project.write_bytes(b"verified saved native build")
        plan = root / "editing" / "plan.json"
        plan.parent.mkdir()
        plan.write_text("{}")
        self.out = root / "exports" / "Film v07.wav"
        clip = dict(clipId="c1", projectItemId="n1", trackType="audio", trackIndex=0, start=0, end=4,
                    sourceIn=0, sourceOut=4, name="tone")
        sequence = dict(id="seq-1", name="Film v07", clips=[clip], fps=30, audioTracks=4, videoTracks=1)
        state = self.tmp / "guided-state.json"
        state.write_text(json.dumps(dict(sequences=[sequence], locked=[], volumes={}, bins=[], media={})))
        self.env.update(FAKE_STATE=str(state), FAKE_PROJECT_PATH=str(project))
        report = root / ".film-editor" / "handoff" / "native" / "v07.build.json"
        report.parent.mkdir(parents=True)
        binding = dict(evidence_level="simulated", plan_sha256=nf.file_sha256(plan), project=str(project), project_sha256=nf.file_sha256(project),
                       plan_subject_sha256="1" * 64, sequence_id="seq-1", timeline_sha256=nb.timeline_fingerprint([clip]),
                       export=str(self.out))
        report.write_text(json.dumps(dict(guided=binding, saved=True, readback_problems=[], sequence="Film v07", plan=str(plan))))
        return project, plan, report

    def test_guided_finish_binds_receipt_saved_bytes_and_export(self):
        project, plan, report = self.guided_fixture()
        rc, output, error = self.finish("--save", "--retention", "report", "--plan", str(plan), "--guided-build-report", str(report))
        self.assertEqual(rc, 0, output + error)
        qa = json.loads(Path(f"{self.out}.qa.json").read_text())
        self.assertEqual(qa["evidence_level"], "simulated")
        self.assertEqual(qa["guided_build_sha256"], nf.file_sha256(report))
        self.assertEqual(qa["saved_project_sha256"], nf.file_sha256(project))
        self.assertEqual(qa["sha256"], nf.file_sha256(self.out))
        self.assertEqual(qa["native_sequence"]["sequence_id"], "seq-1")

    def test_guided_finish_refuses_edits_on_same_sequence_after_export_or_final_save(self):
        _, plan, report = self.guided_fixture()
        for tool in ("export_sequence", "save_project"):
            with self.subTest(tool=tool):
                self.out = self.project.resolve() / "exports" / f"{tool}.wav"
                data = json.loads(report.read_text())
                data["guided"]["export"] = str(self.out)
                report.write_text(json.dumps(data))
                rc, output, error = self.finish("--save", "--retention", "report", "--plan", str(plan),
                                                "--guided-build-report", str(report), FAKE_CHANGE_CLIP_AFTER=tool)
                self.assertEqual(rc, 7, output + error)
                self.assertIn("live timeline differs", error)
                self.assertFalse(self.out.exists())
                self.assertFalse(Path(f"{self.out}.qa.json").exists())
                # Restore the synthetic state for the next independent failure point.
                state_path = Path(self.env["FAKE_STATE"])
                state = json.loads(state_path.read_text())
                state["sequences"][0]["clips"][0]["end"] = 4
                state_path.write_text(json.dumps(state))
        sent = [json.loads(row) for row in self.log.read_text().splitlines()]
        self.assertEqual(sum(m.get("params", {}).get("name") == "save_project" for m in sent), 1)

    def test_guided_finish_refuses_stale_build_or_timeline_before_export(self):
        project, plan, report = self.guided_fixture()
        original = json.loads(report.read_text())
        for field in ("plan_sha256", "project_sha256", "sequence_id", "timeline_sha256", "export", "evidence_level"):
            with self.subTest(field=field):
                changed = dict(original, guided=dict(original["guided"], **{field: "0" * 64}))
                report.write_text(json.dumps(changed))
                rc, output, error = self.finish("--save", "--retention", "report", "--plan", str(plan),
                                                "--guided-build-report", str(report))
                self.assertNotEqual(rc, 0, (output, error))
                self.assertFalse(self.out.exists())
                if self.log.exists():
                    self.assertFalse(self.exported())
                self.assertEqual(project.read_bytes(), b"verified saved native build")

    def test_invalid_audio_measurement_stops_before_gain_or_publish(self):
        summary = "Summary:\n  Integrated loudness:\n    I: -22 LUFS\n  Loudness range:\n    LRA: 1.0 LU\n"
        peak = "  True peak:\n    Peak: -10.0 dBFS"
        for label, stderr, status in (
            ("partial decode", summary + peak, 1),
            ("missing peak", summary, 0),
            ("digital silence", summary + "  True peak:\n    Peak: -inf dBFS", 0),
        ):
            with self.subTest(label=label):
                self.out = self.tmp / "exports" / f"{label}.wav"
                self.log.unlink(missing_ok=True)
                rc, out, err = self.finish(PATH=fake_audio_meter(self.tmp, stderr, status))
                self.assertEqual(rc, 2, out + err)
                self.assertTrue(self.exported())
                self.assertEqual(self.volume_calls(), [])
                self.assertFalse(self.out.exists())
                self.assertFalse(Path(f"{self.out}.qa.json").exists())

    def test_measurement_rejects_split_summary_after_audio_format_change(self):
        pieces = []
        for rate in (44100, 48000):
            part = self.tmp / f"part-{rate}.aac"
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", f"sine=r={rate}:d=1",
                            "-c:a", "aac", "-f", "adts", str(part)], check=True)
            pieces.append(part.read_bytes())
        stream = self.tmp / "format-change.aac"
        stream.write_bytes(b"".join(pieces))
        with self.assertRaises(nb.BuildError) as error:
            nf.measure(stream)
        self.assertEqual(error.exception.code, 2)

    def test_never_overwrites_an_export(self):
        self.out.parent.mkdir(parents=True)
        self.out.write_bytes(b"approved")
        rc, out, err = self.finish()
        self.assertEqual(rc, 1, out + err)
        self.assertIn("never overwritten", err)
        self.assertEqual(self.out.read_bytes(), b"approved")

    def test_track_gain_ceiling_never_turns_a_boost_into_a_cut(self):
        rc, out, err = self.finish("--max-track-gain", "6", FAKE_TRACK_DB="8")
        self.assertEqual(rc, 6, out + err)
        qa = json.loads(Path(f"{self.out}.qa.json").read_text())
        self.assertEqual(qa["gain_applied_db"], 0)
        self.assertEqual(self.volume_calls(), [])
        self.assertTrue(any("ceiling" in n for n in qa["notes"]))

    def test_wrong_project_path_stops(self):
        rc, out, err = self.finish(FAKE_PROJECT_PATH="/elsewhere/Sandbox.prproj")
        self.assertEqual(rc, 7, out + err)
        self.assertFalse(self.out.exists())

    def song_files(self, title):
        ev = [{"type": "lyrics", "detail": "chorus"}, {"type": "setlist", "detail": "opener"}]
        manifest = {"schema": 1, "kind": "film-editor/song-manifest", "songs": [{"title": "Song One"}, {"title": "Song Two"}],
                    "clips": [{"src": "live.mov", "segments": [{"src_in": 0, "src_out": 100, "song": "Song One",
                                                                "status": "verified", "confidence": 0.9, "evidence": ev}]}]}
        (self.project / ".film-editor").mkdir(exist_ok=True)
        (self.project / ".film-editor" / "song-manifest.json").write_text(json.dumps(manifest))
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"name": "Film v07", "size": [1920, 1080], "titles": [{"song": title, "t0": 1, "t1": 3}],
                                    "audio": [{"src": "live.mov", "t0": 0, "t1": 10, "sourceIn": 5}]}))
        return plan

    def exported(self):
        return self.log.exists() and any('"export_sequence"' in l for l in self.log.read_text().splitlines())

    def test_song_title_mismatch_refuses_the_export_before_it_starts(self):
        plan = self.song_files("Song Two")
        rc, out, err = self.finish("--plan", str(plan))
        self.assertEqual(rc, 2, out + err)
        self.assertIn("SONG TITLE: Film v07: 'Song Two'", err)
        self.assertFalse(self.exported())
        self.assertFalse(self.out.exists())

    def test_song_title_override_exports_and_records_the_reason(self):
        plan = self.song_files("Song Two")
        rc, out, err = self.finish("--plan", str(plan), "--allow-title-mismatch", "director: medley title")
        self.assertEqual(rc, 0, out + err)
        qa = json.loads(Path(f"{self.out}.qa.json").read_text())
        self.assertTrue(any("override (director: medley title)" in n for n in qa["notes"]), qa["notes"])

    def test_consistent_titles_pass_and_a_manifest_without_plan_refuses(self):
        plan = self.song_files("Song One")
        rc, out, err = self.finish("--plan", str(plan))
        self.assertEqual(rc, 0, out + err)
        self.assertIn("song titles : consistent", out)
        shutil.rmtree(self.out.parent)
        self.log.unlink()
        rc, out, err = self.finish()
        self.assertEqual(rc, 2, out + err)             # a manifest without a plan refuses
        self.assertFalse(self.exported())
        rc, out, err = self.finish("--allow-title-mismatch", "director: no plan")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("musical metadata NOT checked", err)
        qa = json.loads(Path(f"{self.out}.qa.json").read_text())
        self.assertTrue(any("NOT checked" in n for n in qa["notes"]))

    def test_a_sibling_plan_cannot_satisfy_the_check_for_the_exported_sequence(self):
        plan = self.song_files("Song One")
        data = json.loads(plan.read_text())
        data["name"] = "Other cut"
        plan.write_text(json.dumps(data))
        rc, out, err = self.finish("--plan", str(plan))
        self.assertEqual(rc, 2, out + err)
        self.assertIn("no plan for the exported sequence", err)
        self.assertFalse(self.exported())

    def test_no_titles_flag_lets_a_film_without_titles_export(self):
        plan = self.song_files("Song One")
        data = json.loads(plan.read_text())
        data["titles"] = []
        plan.write_text(json.dumps(data))
        rc, out, err = self.finish("--plan", str(plan))
        self.assertEqual(rc, 2, out + err)
        self.log.unlink(missing_ok=True)
        rc, out, err = self.finish("--plan", str(plan), "--no-titles")
        self.assertEqual(rc, 0, out + err)

    def test_true_peak_ceiling_limits_the_offset_and_reports_it(self):
        rc, out, err = self.finish("--tp", "-15")
        self.assertEqual(rc, 6, out + err)
        qa = json.loads(Path(f"{self.out}.qa.json").read_text())
        self.assertFalse(qa["loudness_ok"])
        self.assertTrue(qa["true_peak_ok"])
        self.assertTrue(any("true peak" in n for n in qa["notes"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)


class BoundaryWording(unittest.TestCase):
    def test_the_native_refusal_of_a_key_past_the_clip_end_is_recognised(self):
        # recorded natively on 2026-12-11 (#53 step 5)
        self.assertTrue(nb.BOUNDARY_WORDS.search("Time 2.5s is outside the clip"))
        self.assertFalse(nb.BOUNDARY_WORDS.search("Clip not found: 000f4299"))
