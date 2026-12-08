#!/usr/bin/env python3
"""Capabilities found while making the creative studies (renderer image offset, map-to-footage handoff).

The renderer checks need macOS with swiftc and ffmpeg and skip elsewhere. Geodata is the fictional fixture set of
tests/test_map_treatments.py; nothing real is read.

    python3 tests/test_creative_studies.py
"""
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fe_testkit import ModuleEnv  # noqa: E402
import motion_kit as mk  # noqa: E402
import subject_mask as sm  # noqa: E402
import test_map_treatments as tmt  # noqa: E402  (fixture geodata)

ENV = ModuleEnv.temp_home(prefix="fe-studies-test-home-",
                          FILM_EDITOR_STORAGE_POLICY=os.environ.get("FILM_EDITOR_STORAGE_POLICY")
                          or str(Path(__file__).resolve().parent / "fixtures" / "storage-policy-tests.json"))
WORK = {}
CAN_RENDER = platform.system() == "Darwin" and bool(shutil.which("swiftc")) and bool(shutil.which("ffmpeg"))
needs_render = unittest.skipUnless(CAN_RENDER, "rendering needs macOS with swiftc and ffmpeg")
ROUTE = {"places": [{"name": "Limaria"}, {"name": "Cuzco-U", "lon": -72.0, "lat": -13.5}], "route_kind": "symbolic"}

FOOTAGE_PLACE = {"name": "Cuzco-U", "evidence": "Synthetic footage location in this fixture"}


def setUpModule():
    ENV.apply()
    WORK["tmp"] = Path(tempfile.mkdtemp(prefix="fe-studies-work-"))
    tmt.write_geodata(os.environ["FILM_EDITOR_HOME"])
    WORK["saved_bin"] = os.environ.get("FE_MOTION_BIN")
    if CAN_RENDER:
        binp = WORK["tmp"] / "motion_render"
        r = subprocess.run(["swiftc", "-O", str(ROOT / "scripts" / "motion_render.swift"), "-o", str(binp)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-800:]
        os.environ["FE_MOTION_BIN"] = str(binp)


def tearDownModule():
    if WORK.get("saved_bin") is None:
        os.environ.pop("FE_MOTION_BIN", None)
    else:
        os.environ["FE_MOTION_BIN"] = WORK["saved_bin"]
    shutil.rmtree(WORK.get("tmp", ""), ignore_errors=True)
    shutil.rmtree(os.environ.get("FILM_EDITOR_HOME", ""), ignore_errors=True)
    ENV.restore()


_n = [0]


def build(comp, content, st, size=(640, 360)):
    _n[0] += 1
    sp = WORK["tmp"] / f"tstyle{_n[0]}.json"
    sp.write_text(json.dumps(st))
    d = WORK["tmp"] / "scratch" / f"b{_n[0]}"
    d.mkdir(parents=True, exist_ok=True)
    k = mk.build(comp, mk.load_style(sp), content, size, 30, d)
    return k, k.spec()


def treatment_style(treatment):
    st = mk.make_style("clean-editorial", 0, "film")
    st["map"]["treatment"] = treatment
    return st


def geography(spec):
    """What a map says about the world: views, data, highlighted names, routes and marker positions."""
    out = []
    for L in spec["layers"]:
        if L["type"] == "geo":
            out.append((tuple(L.get("view") or ()), tuple(L.get("highlight") or ()), json.dumps([r["points"] for r in L.get("routes", [])]),
                        json.dumps([m["at"] for m in L.get("markers", [])])))
    return sorted(set(out), key=str)


def still(spec, frame, size):
    sp = WORK["tmp"] / "spec.json"
    sp.write_text(json.dumps(spec))
    d = WORK["tmp"] / f"still{frame}"
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir()
    r = mk.run_renderer(sp, "--still", frame, "--png", d, size=size)
    return sm.read_png(Path(r.stdout.strip().splitlines()[-1]))


class HandoffEvidence(unittest.TestCase):
    def test_legacy_overlay_renders_without_claiming_a_verified_place(self):
        ct = {"map": ROUTE, "handoff": True, "open_at_s": 7.0, "close_at_s": 11.0}
        k, _ = build("map_window", ct, treatment_style("documentary"))
        window = k.meta["window"]
        self.assertEqual(window["anchor"]["place"], FOOTAGE_PLACE["name"])
        self.assertIsNone(window["footage_place"])
        self.assertNotIn("close_at_s", window)
        self.assertTrue(any("no verified footage place" in warning for warning in k.warnings))

    def test_requires_named_footage_evidence_before_a_handoff(self):
        ct = {"map": ROUTE, "handoff": True}
        for evidence in (None, {"name": "Cuzco-U"}, {"name": "Cuzco-U", "evidence": " "}):
            with self.subTest(evidence=evidence), self.assertRaisesRegex(mk.KitError, "needs footage_place"):
                build("map_window", dict(ct, footage_place=evidence), treatment_style("documentary"))
        with self.assertRaisesRegex(mk.KitError, "must match one unambiguous map marker"):
            build("map_window", dict(ct, footage_place=FOOTAGE_PLACE, handoff={"anchor": "Limaria"}),
                  treatment_style("documentary"))
        with self.assertRaisesRegex(mk.KitError, "not one of the map's places"):
            build("map_window", dict(ct, footage_place=FOOTAGE_PLACE, handoff={"anchor": [-73, -13.5]}),
                  treatment_style("documentary"))

    def test_coordinates_must_resolve_to_the_verified_marker(self):
        ct = {"map": ROUTE, "footage_place": FOOTAGE_PLACE, "handoff": {"anchor": [-72.0, -13.5]}}
        k, _ = build("map_window", ct, treatment_style("documentary"))
        self.assertEqual(k.meta["window"]["anchor"]["place"], FOOTAGE_PLACE["name"])
        self.assertEqual(k.meta["window"]["footage_place"], FOOTAGE_PLACE)

    def test_a_repeated_place_name_needs_a_coordinate_anchor(self):
        places = [*ROUTE["places"], {"name": FOOTAGE_PLACE["name"], "lon": -74, "lat": -14}]
        ct = {"map": {**ROUTE, "places": places}, "footage_place": FOOTAGE_PLACE, "handoff": True}
        with self.assertRaisesRegex(mk.KitError, "must match one unambiguous map marker"):
            build("map_window", ct, treatment_style("documentary"))
        ct["handoff"] = {"anchor": [-74, -14]}
        k, _ = build("map_window", ct, treatment_style("documentary"))
        self.assertEqual(k.meta["window"]["anchor"]["lon"], -74)

    def test_return_needs_a_full_footage_hold(self):
        ct = {"map": ROUTE, "footage_place": FOOTAGE_PLACE, "handoff": {"grow_s": 1.2},
              "open_at_s": 7.0, "close_at_s": 8.3}
        with self.assertRaisesRegex(mk.KitError, "after the iris is fully open"):
            build("map_window", ct, treatment_style("documentary"))


@needs_render
class ImageOffset(unittest.TestCase):
    """An image layer's x/y moves the picture inside its fixed window; it used to move the window too (applied twice)."""

    def picture(self):
        p = WORK["tmp"] / "halves.png"
        w, h, px = 200, 100, bytearray()
        for y in range(h):
            for x in range(w):
                px += bytes((230, 30, 30) if x < w // 2 else (30, 30, 230))
        sm.write_png(p, w, h, px, 3)
        return str(p)

    def spec(self, x):
        return {"size": [480, 270], "fps": 30, "frames": 2, "background": None, "layers": [
            {"type": "image", "image": self.picture(), "rect": [0.25, 0.25, 0.5, 0.5],
             "animate": {"scale": [{"f": 0, "v": 1.5}], "x": [{"f": 0, "v": x}]}}]}

    def window(self, w, h, ch, px):
        xs = [x for y in range(h) for x in range(w) if px[(y * w + x) * ch + 3] > 128]
        ys = [y for y in range(h) for x in range(w) if px[(y * w + x) * ch + 3] > 128]
        return min(xs), max(xs), min(ys), max(ys)

    def boundary(self, w, h, ch, px, y=135):
        """The first column that is more blue than red along row y."""
        for x in range(w):
            i = (y * w + x) * ch
            if px[i + 3] > 128 and px[i + 2] > px[i]:
                return x
        return None

    def test_the_window_stays_put_and_the_picture_moves_by_the_offset_once(self):
        unit = 270 / 1080
        w0, h0, c0, p0 = still(self.spec(0), 0, (480, 270))
        w1, h1, c1, p1 = still(self.spec(80), 0, (480, 270))
        win0, win1 = self.window(w0, h0, c0, p0), self.window(w1, h1, c1, p1)
        self.assertEqual(win0, win1, "the window did not move")
        self.assertAlmostEqual(win0[0], 120, delta=1)
        self.assertAlmostEqual(win0[1], 359, delta=1)
        shift = self.boundary(w1, h1, c1, p1) - self.boundary(w0, h0, c0, p0)
        self.assertAlmostEqual(shift, 80 * unit, delta=1.5, msg="the picture moved by x once (20 px at this size), not twice")

    def test_a_cutout_that_scales_apart_keeps_its_pivot_registered_in_the_kit(self):
        k = mk.build("cutout_depth", mk.load_style(self._style()), {"image": self._photo(), "cutout": self._cut(), "depth": 0.05, "push": 0.03},
                     (480, 270), 30, WORK["tmp"] / "kitout")
        cut = next(L for L in k.spec()["layers"] if str(L.get("id", "")).startswith("cutout"))
        par = k.meta["parallax"]
        self.assertEqual(cut["animate"]["x"][0]["v"], 0)
        self.assertNotEqual(cut["animate"]["x"][-1]["v"], 0, "the full offset is written once; the renderer no longer halves it")
        self.assertEqual(par["photo_scale"][0], 1.0)

    def _style(self):
        p = WORK["tmp"] / "style.json"
        p.write_text(json.dumps(mk.make_style("clean-editorial", 0, "f")))
        return p

    def _photo(self):
        return self._fig()[0]

    def _cut(self):
        return self._fig()[1]

    def _fig(self):
        a, b = WORK["tmp"] / "fig.png", WORK["tmp"] / "fig-cut.png"
        if not a.is_file():
            w, h, photo, cut = 480, 320, bytearray(), bytearray()
            for y in range(h):
                for x in range(w):
                    on = abs(x - 300) < 40 and y > 90
                    photo += bytes((200, 60, 40) if on else (90, 130, 170))
                    cut += bytes((200, 60, 40, 255) if on else (0, 0, 0, 0))
            sm.write_png(a, w, h, photo, 3)
            sm.write_png(b, w, h, cut, 4)
        return str(a), str(b)


@needs_render
class MapHandoff(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = WORK["tmp"] / "handoff"
        c = WORK["tmp"] / "handoff.json"
        c.write_text(json.dumps({"map": ROUTE, "footage_place": FOOTAGE_PLACE, "handoff": {"anchor": "Cuzco-U", "grow_s": 1.2, "feather_px": 0}, "open_at_s": 7.0}))
        st = WORK["tmp"] / "hstyle.json"
        st.write_text(json.dumps(mk.make_style("clean-editorial", 0, "f")))
        cls.man = mk.render_component("map_window", st, c, cls.out, size=(320, 180), do_preview=False)
        cls.manifest = json.loads((cls.out / "manifest.json").read_text())

    def alpha(self, t, x, y):
        png = WORK["tmp"] / f"a{t}.png"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", str(t), "-i", str(self.out / "handoff.mov"), "-frames:v", "1", "-vf", "alphaextract",
                        str(png)], check=True, capture_output=True)
        raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(png), "-vf", f"crop=1:1:{x}:{y},format=gray", "-f", "rawvideo", "-"],
                             capture_output=True, check=True).stdout
        return raw[0]

    def test_the_window_is_anchored_on_the_named_place_and_the_manifest_says_where_and_when(self):
        w = self.manifest["window"]
        self.assertEqual(w["kind"], "handoff")
        self.assertEqual(w["anchor"]["place"], "Cuzco-U")
        self.assertEqual((w["anchor"]["lon"], w["anchor"]["lat"]), (-72.0, -13.5))
        fx, fy = w["anchor"]["frame"]
        self.assertTrue(0.02 < fx < 0.98 and 0.02 < fy < 0.98)
        self.assertAlmostEqual(w["full_at_s"] - w["open_at_s"], 1.2, places=2)

    def test_the_map_is_opaque_then_opens_at_the_marker_then_is_gone(self):
        w = self.manifest["window"]
        ax, ay = int(w["anchor"]["frame"][0] * 320), int(w["anchor"]["frame"][1] * 180)
        self.assertGreater(self.alpha(w["open_at_s"] - 0.3, ax, ay), 240, "before the window opens the map is opaque")
        mid = w["open_at_s"] + 0.6 * (w["full_at_s"] - w["open_at_s"])
        self.assertLess(self.alpha(mid, ax, ay), 15, "mid-growth: the footage shows at the marker")
        far = (3, 3) if ax > 160 else (316, 176)
        self.assertGreater(self.alpha(w["open_at_s"] + 0.1, *far), 240, "early in the growth the far corner is still map")
        late = w["open_at_s"] + 0.7 * (w["full_at_s"] - w["open_at_s"])
        self.assertGreater(self.alpha(late, *far), 200, "the iris eases: at 70 % of the time the far corner is still map")
        for pt in ((3, 3), (316, 3), (3, 176), (316, 176), (160, 90)):
            self.assertLess(self.alpha(w["full_at_s"] + 0.2, *pt), 15, f"after the handoff nothing of the map remains at {pt}")

    def test_the_movie_ends_fully_transparent_and_the_note_tells_the_editor_where_the_footage_goes(self):
        self.assertIn("footage", self.manifest["note"])
        self.assertLess(self.alpha(self.manifest["duration_s"] - 0.1, 160, 90), 15)

    def test_a_place_that_is_not_in_the_map_or_a_too_fast_iris_is_refused(self):
        st = WORK["tmp"] / "hstyle.json"
        for bad, text in (({"anchor": "Nowhere"}, "not one of the map's places"), ({"grow_s": 0.3}, "at least 0.6 s"),
                          ({"ease": "wobble"}, "not an easing name")):
            c = WORK["tmp"] / "bad.json"
            c.write_text(json.dumps({"map": ROUTE, "footage_place": FOOTAGE_PLACE, "handoff": bad}))
            with self.assertRaises(mk.KitError) as e:
                mk.render_component("map_window", st, c, WORK["tmp"] / "bad-out", size=(320, 180), do_preview=False, spec_only=True)
            self.assertIn(text, str(e.exception))
            shutil.rmtree(WORK["tmp"] / "bad-out", ignore_errors=True)

    def test_a_region_map_cannot_hand_off_because_it_has_no_place_to_open_on(self):
        st = WORK["tmp"] / "hstyle.json"
        c = WORK["tmp"] / "reg.json"
        c.write_text(json.dumps({"map": {"regions": ["Andoria"]}, "footage_place": FOOTAGE_PLACE, "handoff": True}))
        with self.assertRaises(mk.KitError) as e:
            mk.render_component("map_window", st, c, WORK["tmp"] / "reg-out", size=(320, 180), do_preview=False, spec_only=True)
        self.assertIn("places", str(e.exception))


@needs_render
class PortraitMapReturn(unittest.TestCase):
    def test_full_footage_then_the_iris_returns_to_the_same_marker(self):
        out = WORK["tmp"] / "return"
        c = WORK["tmp"] / "return.json"
        c.write_text(json.dumps({"map": ROUTE, "footage_place": FOOTAGE_PLACE, "open_at_s": 8.0, "close_at_s": 10.0,
                                 "handoff": {"grow_s": 1.2, "feather_px": 0, "drift_px": [80, -80]}}))
        st = WORK["tmp"] / "returnstyle.json"
        st.write_text(json.dumps(treatment_style("documentary")))
        w, h = 180, 320
        mk.render_component("map_window", st, c, out, size=(w, h), do_preview=False)
        man = json.loads((out / "manifest.json").read_text())
        win = man["window"]
        self.assertEqual(win["footage_place"], FOOTAGE_PLACE)
        self.assertAlmostEqual(win["closed_at_s"], 11.2)

        def alpha(t):
            return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", str(t), "-i", str(out / "return.mov"),
                                   "-frames:v", "1", "-vf", "alphaextract,format=gray", "-f", "rawvideo", "-"],
                                  capture_output=True, check=True).stdout

        self.assertLess(max(alpha(9.8)), 15, "full frame is footage after the camera drift")
        nearly_closed = alpha(11.13)
        fx, fy = win["anchor"]["frame"]
        unit = min(w, h) / 1080
        ax, ay = round(fx * w - 80 * unit), round(fy * h + 80 * unit)
        self.assertLess(nearly_closed[ay * w + ax], 15, "last opening is on the displaced marker")
        self.assertGreater(min(nearly_closed[i] for i in (0, w - 1, (h - 1) * w, w * h - 1)), 240)
        self.assertGreater(min(alpha(11.4)), 240, "the map covers the full frame again")


@needs_render
class HandoffCalm(unittest.TestCase):
    """The handoff's restraint: the text goes before the iris, no rim, and a slide of the map under an iris that stays on the marker."""
    DRIFT = [-60, 30]

    @classmethod
    def setUpClass(cls):
        cls.out = WORK["tmp"] / "calm"
        c = WORK["tmp"] / "calm.json"
        c.write_text(json.dumps({"map": ROUTE, "footage_place": FOOTAGE_PLACE, "handoff": {"anchor": "Cuzco-U", "grow_s": 1.2, "feather_px": 0, "drift_px": cls.DRIFT}, "open_at_s": 7.0}))
        st = WORK["tmp"] / "calmstyle.json"
        st.write_text(json.dumps(mk.make_style("clean-editorial", 0, "f")))
        mk.render_component("map_window", st, c, cls.out, size=(320, 180), do_preview=False)
        cls.spec = json.loads((cls.out / "spec.json").read_text())
        cls.manifest = json.loads((cls.out / "manifest.json").read_text())

    def hole_bbox(self, t):
        raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", str(t), "-i", str(self.out / "calm.mov"), "-frames:v", "1", "-vf", "alphaextract,format=gray",
                              "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
        pts = [(i % 320, i // 320) for i, v in enumerate(raw) if v < 128]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, len(pts)

    def test_every_text_layer_is_gone_before_the_hole_opens_and_there_is_no_rim_by_default(self):
        w = self.manifest["window"]
        f_open = round(w["open_at_s"] * 30)
        texts = [L for L in self.spec["layers"] if L["type"] == "text"]
        self.assertTrue(texts)
        for L in texts:
            fade = L["animate"]["fade"]
            self.assertEqual(fade[-1]["f"], f_open)
            self.assertEqual(fade[-1]["v"], 0.0, f"{L['id']} is fully faded when the hole opens")
            self.assertEqual(fade[-2]["v"], 1.0)
            self.assertGreater(fade[-1]["f"] - fade[-2]["f"], 8, "a fade of at least a quarter second, not a cut")
        areas = [(L["id"], al) for L in self.spec["layers"] for al in L.get("areaLabels") or []]
        for _, al in areas:
            self.assertEqual(al["out"] + al["outDur"], f_open, "a region name (drawn inside the geo layer) leaves on the same frame")
        self.assertEqual(sorted(w["labels_faded"]), sorted([L["id"] for L in texts] + [f"{i}:{al['text']}" for i, al in areas]))
        self.assertFalse(any(L.get("id", "").startswith("window-rim") for L in self.spec["layers"]), "no magnifier rim unless asked for")
        self.assertFalse(w["rim"])

    def test_a_label_fade_that_starts_before_the_labels_have_finished_revealing_is_warned_about(self):
        def warnings_for(name, open_at, out_s):
            out = WORK["tmp"] / name
            c = WORK["tmp"] / f"{name}.json"
            c.write_text(json.dumps({"map": ROUTE, "footage_place": FOOTAGE_PLACE, "handoff": {"anchor": "Cuzco-U", "grow_s": 1.2, "feather_px": 0, "labels_out_s": out_s}, "open_at_s": open_at}))
            mk.render_component("map_window", WORK["tmp"] / "calmstyle.json", c, out, size=(320, 180), do_preview=False, spec_only=True)
            man = json.loads((out / "manifest.json").read_text())
            return [w for w in man.get("warnings") or [] if w.startswith("handoff:")]
        self.assertEqual(warnings_for("late", 14.0, 0.5), [], "labels long since revealed: nothing to warn about")
        found = warnings_for("early", 3.0, 2.5)
        self.assertTrue(found)
        self.assertIn("before", found[0])
        self.assertIn("finish revealing", found[0])

    def test_label_scale_also_scales_the_region_names_the_highlight_draws(self):
        def area_sizes(scale_opt):
            style = mk.make_style("clean-editorial", 0, "f")
            if scale_opt:
                style["map"]["label_scale"] = scale_opt
            st = WORK["tmp"] / f"ls{scale_opt}.style.json"
            st.write_text(json.dumps(style))
            c = WORK["tmp"] / f"ls{scale_opt}.json"
            c.write_text(json.dumps({"map": {**ROUTE, "highlight": ["Andoria"]}, "footage_place": FOOTAGE_PLACE, "handoff": {"anchor": "Cuzco-U", "grow_s": 1.2}, "open_at_s": 14.0}))
            out = WORK["tmp"] / f"ls{scale_opt}"
            mk.render_component("map_window", st, c, out, size=(320, 180), do_preview=False, spec_only=True)
            spec = json.loads((out / "spec.json").read_text())
            return [al["size"] for L in spec["layers"] for al in L.get("areaLabels") or []]
        base, doubled = area_sizes(None), area_sizes(2.0)
        self.assertTrue(base)
        self.assertEqual([round(b * 2, 3) for b in base], [round(d, 3) for d in doubled])

    def test_in_9x16_an_explicit_label_scale_of_one_is_the_same_as_leaving_it_out(self):
        def area_sizes(scale_opt, scale_by=1.0):
            style = mk.make_style("clean-editorial", 0, "f")
            if scale_opt is not None:
                style["map"]["label_scale"] = scale_opt
            tag = f"v{scale_opt}"
            st = WORK["tmp"] / f"{tag}.style.json"
            st.write_text(json.dumps(style))
            c = WORK["tmp"] / f"{tag}.json"
            c.write_text(json.dumps({"map": {**ROUTE, "highlight": ["Andoria"]}, "footage_place": FOOTAGE_PLACE, "handoff": {"anchor": "Cuzco-U", "grow_s": 1.2}, "open_at_s": 14.0}))
            out = WORK["tmp"] / tag
            mk.render_component("map_window", st, c, out, size=(180, 320), do_preview=False, spec_only=True)
            spec = json.loads((out / "spec.json").read_text())
            return [round(al["size"], 4) for L in spec["layers"] for al in L.get("areaLabels") or []]
        omitted, one, two = area_sizes(None), area_sizes(1.0), area_sizes(2.0)
        self.assertTrue(omitted)
        self.assertEqual(one, omitted, "label_scale 1.0 must not change 9:16 output (it used to add the treatment's vertical factor)")
        self.assertEqual(two, [round(v * 2, 4) for v in omitted], "other values multiply by label_scale alone")

    def test_sub_scale_shrinks_only_the_sub_lines_and_region_label_dy_moves_the_region_name_down(self):
        def spec_for(tag, opts, dy=0):
            style = mk.make_style("clean-editorial", 0, "f")
            style["map"].update(opts)
            st = WORK["tmp"] / f"{tag}.style.json"
            st.write_text(json.dumps(style))
            places = [{"name": "Limaria", "sub": "65.0 N"}, {"name": "Cuzco-U", "lon": -72.0, "lat": -13.5, "sub": "13.5 S"}]
            c = WORK["tmp"] / f"{tag}.json"
            c.write_text(json.dumps({"map": {"places": places, "route_kind": "symbolic", "highlight": ["Andoria"], "region_label_dy": dy},
                                     "footage_place": FOOTAGE_PLACE, "handoff": {"anchor": "Cuzco-U", "grow_s": 1.2}, "open_at_s": 14.0}))
            out = WORK["tmp"] / tag
            mk.render_component("map_window", st, c, out, size=(320, 180), do_preview=False, spec_only=True)
            return json.loads((out / "spec.json").read_text())
        def sizes(spec):
            return {L["id"]: L["size"] for L in spec["layers"] if L["type"] == "text"}
        base, small = spec_for("sub1", {}), spec_for("sub2", {"sub_scale": 0.9})
        b, sm = sizes(base), sizes(small)
        subs = [i for i in b if "sub" in i]
        names = [i for i in b if "sub" not in i]
        self.assertTrue(subs and names)
        for i in subs:
            self.assertAlmostEqual(sm[i], b[i] * 0.9, places=3)
        for i in names:
            self.assertAlmostEqual(sm[i], b[i], places=3)
        at0 = [al["at"] for L in base["layers"] for al in L.get("areaLabels") or []]
        at1 = [al["at"] for L in spec_for("dy", {}, dy=0.1)["layers"] for al in L.get("areaLabels") or []]
        self.assertTrue(at0 and at1)
        self.assertEqual(at0[0][0], at1[0][0] if abs(at0[0][0] - at1[0][0]) < 1e-3 else at0[0][0], "longitude is unchanged")
        self.assertLess(at1[0][1], at0[0][1], "the region name moved south (down the frame)")

    def test_region_label_dy_is_a_bounded_number_and_warns_when_the_name_leaves_the_frame(self):
        def run(tag, dy):
            style = mk.make_style("clean-editorial", 0, "f")
            st = WORK["tmp"] / f"{tag}.style.json"
            st.write_text(json.dumps(style))
            places = [{"name": "Limaria", "sub": "65.0 N"}, {"name": "Cuzco-U", "lon": -72.0, "lat": -13.5, "sub": "13.5 S"}]
            c = WORK["tmp"] / f"{tag}.json"
            c.write_text(json.dumps({"map": {"places": places, "route_kind": "symbolic", "highlight": ["Andoria"], "region_label_dy": dy},
                                     "footage_place": FOOTAGE_PLACE, "handoff": {"anchor": "Cuzco-U", "grow_s": 1.2}, "open_at_s": 14.0}))
            out = WORK["tmp"] / tag
            mk.render_component("map_window", st, c, out, size=(320, 180), do_preview=False, spec_only=True)
            man = json.loads((out / "manifest.json").read_text())
            spec = json.loads((out / "spec.json").read_text())
            return [w for w in man.get("warnings") or [] if w.startswith("region_label_dy")], [al["at"] for L in spec["layers"] for al in L.get("areaLabels") or []]
        for i, bad in enumerate((5.0, -0.31, "abc", True, [0.1], float("nan"))):
            with self.assertRaises(mk.KitError, msg=repr(bad)) as e:
                run(f"dybad{i}", bad)
            self.assertIn("region_label_dy", str(e.exception))
        self.assertIn("region_label_dy?", mk.COMPONENTS["route_map"]["schema"])
        w0, at0 = run("dy0", 0)
        self.assertEqual(w0, [])
        w_up, at_up = run("dyup", -0.1)
        self.assertGreater(at_up[0][1], at0[0][1], "a negative value moves the name up the frame (north)")
        edge = [run(f"dyedge{i}", v) for i, v in enumerate((0.3, -0.3))]
        self.assertTrue(any("leaves the frame" in w for ws, _ in edge for w in ws), "the largest values push this name past an edge, and the kit says so")

    def test_the_iris_follows_the_slide_so_it_stays_on_the_marker_for_the_whole_growth(self):
        w = self.manifest["window"]
        ax, ay = w["anchor"]["frame"][0] * 320, w["anchor"]["frame"][1] * 180
        cam, hole = self.spec["camera"]["animate"], self.manifest_matte_hole()
        for axis in ("x", "y"):
            self.assertEqual([q["f"] for q in cam[axis]], [q["f"] for q in hole[axis]])
            for a, b in zip(cam[axis], hole[axis]):
                self.assertAlmostEqual(b["v"], -a["v"], places=3)
        for L in self.spec["layers"]:
            self.assertIn(L.get("z", 1), (0, 1), f"{L.get('id')}: a layer at another depth would slide differently from the hole")
        f_a, f_b = cam["x"][1]["f"], cam["x"][2]["f"]
        for t in (w["open_at_s"] + 0.15, w["open_at_s"] + 0.25):      # while the circle is still whole inside the frame
            frac = (t * 30 - f_a) / (f_b - f_a)
            cx, cy, n = self.hole_bbox(t)
            self.assertGreater(n, 30)
            self.assertAlmostEqual(cx, ax - self.DRIFT[0] * frac / 6, delta=1.6, msg=f"hole centre x at {t:.2f}s")
            self.assertAlmostEqual(cy, ay - self.DRIFT[1] * frac / 6, delta=1.6, msg=f"hole centre y at {t:.2f}s")

    def test_a_highlighted_region_name_leaves_with_the_other_labels(self):
        st = WORK["tmp"] / "calmstyle.json"
        c = WORK["tmp"] / "calm-hl.json"
        c.write_text(json.dumps({"map": {**ROUTE, "highlight": ["Andoria"]}, "footage_place": FOOTAGE_PLACE, "handoff": {"anchor": "Cuzco-U"}, "open_at_s": 7.0}))
        out = WORK["tmp"] / "calm-hl"
        mk.render_component("map_window", st, c, out, size=(320, 180), do_preview=False, spec_only=True)
        sp = json.loads((out / "spec.json").read_text())
        names = [al for L in sp["layers"] for al in L.get("areaLabels") or []]
        self.assertTrue(names, "the fixture draws a region name")
        for al in names:
            self.assertEqual((al["out"], al["outDur"]), (195, 15), "fully gone on frame 210 = 7.0 s, the frame the hole opens")

    def manifest_matte_hole(self):
        return json.loads((self.out / "window.spec.json").read_text())["layers"][0]["animate"]

    def test_rim_and_the_old_text_hold_are_available_on_request_and_bad_values_are_refused(self):
        st = WORK["tmp"] / "calmstyle.json"
        c = WORK["tmp"] / "calm-rim.json"
        c.write_text(json.dumps({"map": ROUTE, "footage_place": FOOTAGE_PLACE, "handoff": {"anchor": "Cuzco-U", "rim": True, "labels_out_s": 0}, "open_at_s": 7.0}))
        out = WORK["tmp"] / "calm-rim"
        mk.render_component("map_window", st, c, out, size=(320, 180), do_preview=False, spec_only=True)
        sp = json.loads((out / "spec.json").read_text())
        self.assertTrue(any(L.get("id", "").startswith("window-rim") for L in sp["layers"]))
        self.assertTrue(all("fade" not in L["animate"] or all(q["v"] == 1 for q in L["animate"]["fade"][:-1]) for L in sp["layers"] if L["type"] == "text"),
                        "labels_out_s 0 leaves the text for the iris to cover")
        for bad, text in (({"labels_out_s": 9}, "labels_out_s"), ({"drift_px": [500, 0]}, "drift_px"), ({"drift_px": [1]}, "drift_px")):
            c.write_text(json.dumps({"map": ROUTE, "footage_place": FOOTAGE_PLACE, "handoff": {"anchor": "Cuzco-U", **bad}, "open_at_s": 7.0}))
            with self.assertRaises(mk.KitError) as e:
                mk.render_component("map_window", st, c, WORK["tmp"] / "calm-bad", size=(320, 180), do_preview=False, spec_only=True)
            self.assertIn(text, str(e.exception))
            shutil.rmtree(WORK["tmp"] / "calm-bad", ignore_errors=True)


class TreatmentOptions(unittest.TestCase):
    """Knobs on a treatment change how loud the map is, never what it says."""

    def spec(self, treatment, options=None, style_options=None, comp="route_map", content=None):
        st = treatment_style(treatment)
        if style_options:
            st["map"]["options"] = style_options
        ct = dict(content or tmt.ROUTE)
        if options is not None:
            ct["treatment_options"] = options
        k, spec = build(comp, ct, st)
        return k, spec

    def highlight_alpha(self, spec):
        vals = [int(L["highlightColor"][-2:], 16) / 255 for L in spec["layers"] if L["type"] == "geo" and L.get("highlight")]
        return max(vals) if vals else None

    def test_highlight_options_change_the_fill_and_nothing_about_the_geography(self):
        k0, base = self.spec("documentary")
        k1, quiet = self.spec("documentary", {"highlight_alpha": 0.1, "glow": False, "graticule": False})
        a0, a1 = self.highlight_alpha(base), self.highlight_alpha(quiet)
        self.assertGreater(a0, 0.25)
        self.assertAlmostEqual(a1, 0.1, delta=0.01)
        self.assertEqual(geography(base), geography(quiet))
        self.assertEqual(k1.meta["map_treatment"]["options"], {"highlight_alpha": 0.1, "glow": False, "graticule": False})
        self.assertEqual(k0.meta["map_treatment"]["options"], {})

    def test_style_options_apply_first_and_a_graphics_own_options_win(self):
        _, spec = self.spec("documentary", {"highlight_alpha": 0.5}, style_options={"highlight_alpha": 0.1, "border_alpha": 0.4})
        self.assertAlmostEqual(self.highlight_alpha(spec), 0.5, delta=0.01)
        k, _ = self.spec("documentary", {"highlight_alpha": 0.5}, style_options={"highlight_alpha": 0.1, "border_alpha": 0.4})
        self.assertEqual(k.meta["map_treatment"]["options"], {"highlight_alpha": 0.5, "border_alpha": 0.4})

    def test_topographic_steps_change_the_derived_relief_and_only_topographic_has_them(self):
        k, _ = self.spec("topographic", {"relief_steps": 5})
        self.assertEqual(k.meta["map_treatment"]["options"], {"relief_steps": 5})
        with self.assertRaises(mk.KitError) as e:
            self.spec("documentary", {"relief_steps": 5})
        self.assertIn("derived relief", str(e.exception))
        with self.assertRaises(mk.KitError) as e:
            self.spec("minimal-editorial", {"relief_brightness": 0.1})
        self.assertIn("flat land", str(e.exception))

    def test_glow_intensity_halves_the_edge_glow_of_the_documentary_treatment(self):
        def edge(spec):
            return next(L for L in spec["layers"] if "-edge" in L.get("id", ""))["effects"]["glow"]
        region = {"regions": ["Andoria"], "counter": ["Boliland"], "label": "Two neighbours"}
        _, full = self.spec("documentary", comp="region_highlight", content=region)
        k, half = self.spec("documentary", {"glow_radius": 5.5, "glow_intensity": 0.75}, comp="region_highlight", content=region)
        self.assertEqual((edge(full)["radius"], edge(full)["intensity"]), (11, 1.5))
        self.assertEqual((edge(half)["radius"], edge(half)["intensity"]), (5.5, 0.75))
        self.assertEqual(k.meta["map_treatment"]["options"], {"glow_radius": 5.5, "glow_intensity": 0.75})
        with self.assertRaises(mk.KitError):
            self.spec("documentary", {"glow_intensity": 3}, comp="region_highlight", content=region)

    def test_label_scale_scales_the_place_names_in_both_orientations_and_is_range_checked(self):
        def size(spec):
            return next(L["size"] for L in spec["layers"] if L["type"] == "text" and L["id"].startswith("place") and not L["id"].startswith("place-sub"))
        for orient, dims in (("h", (640, 360)), ("v", (360, 640))):
            st = treatment_style("documentary")
            ct = dict(tmt.ROUTE)
            ct["treatment_options"] = {"label_scale": 2.0}
            s0 = size(build("route_map", dict(tmt.ROUTE), st, dims)[1])
            s1 = size(build("route_map", ct, st, dims)[1])
            self.assertAlmostEqual(s1 / s0, 2.0, delta=0.05, msg=f"{orient}: {s0} -> {s1}")
        for bad in (0.1, 5):
            with self.assertRaises(mk.KitError):
                self.spec("documentary", {"label_scale": bad})

    def test_unknown_and_out_of_range_options_are_refused(self):
        for bad, text in (({"loudness": 1}, "unknown treatment option"), ({"highlight_alpha": 1.5}, "between"), ({"glow": "yes"}, "true or false"),
                          ({"relief_tint": "blue"}, "#rrggbb"), ({"relief_steps": 2}, "between"), ({"highlight_width": True}, "must be a number")):
            with self.subTest(bad=bad):
                with self.assertRaises(mk.KitError) as e:
                    self.spec("documentary", bad)
                self.assertIn(text, str(e.exception))


if __name__ == "__main__":
    unittest.main(verbosity=1)
