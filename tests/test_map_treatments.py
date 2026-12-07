#!/usr/bin/env python3
"""Map treatments (scripts/map_treatments.py and their use in scripts/motion_kit.py). Spec-level tests run anywhere with
ffmpeg (fixture geodata: fictional countries and places, generated tiny rasters, as tests/test_motion_kit.py); the render
checks need macOS with swiftc and skip otherwise. Nothing real is read.

    python3 tests/test_map_treatments.py
"""
import contextlib
import io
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
import map_treatments as mt  # noqa: E402
import motion_kit as mk  # noqa: E402

ENV = ModuleEnv.temp_home(prefix="fe-maptreat-test-home-",
                          FILM_EDITOR_STORAGE_POLICY=os.environ.get("FILM_EDITOR_STORAGE_POLICY")
                          or str(Path(__file__).resolve().parent / "fixtures" / "storage-policy-tests.json"))
WORK = {}
CAN_RENDER = platform.system() == "Darwin" and bool(shutil.which("swiftc")) and bool(shutil.which("ffmpeg"))
needs_render = unittest.skipUnless(CAN_RENDER, "rendering needs macOS with swiftc and ffmpeg")
ROUTE = {"places": [{"name": "Limaria"}, {"name": "Cuzco-U", "lon": -72.0, "lat": -13.5, "sub": "day 4"},
                    {"name": "Altoville", "lon": -66.0, "lat": -17.0}],
         "route_kind": "symbolic", "highlight": ["Andoria"], "counter": ["Boliland"], "title": "The route"}
REGION = {"regions": ["Andoria"], "counter": ["Boliland"], "label": "Two neighbours"}


def _ring(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]


def write_geodata(home):
    """The same fixture approach as tests/test_motion_kit.py: fictional countries, places and ffmpeg-made rasters."""
    raw = Path(home) / "geodata" / "raw"
    raw.mkdir(parents=True)
    land = [("Andoria", "AND", -80, -20, -70, 0), ("Boliland", "BOL", -70, -22, -60, -8), ("Seaward", "SEA", -85, -40, -75, -25)]
    feats = [{"type": "Feature", "properties": {"ADMIN": n, "NAME": n, "NAME_LONG": n, "ISO_A3": a, "ADM0_A3": a, "SOVEREIGNT": n},
              "geometry": {"type": "Polygon", "coordinates": [_ring(*b)]}} for n, a, *b in land]
    for name in ("ne_110m_admin_0_countries.geojson", "ne_50m_admin_0_countries.geojson"):
        (raw / name).write_text(json.dumps({"type": "FeatureCollection", "features": feats}))
    places = [{"type": "Feature", "properties": {"name": "Limaria", "nameascii": "Limaria", "adm0name": "Andoria", "adm0_a3": "AND",
                                                 "iso_a2": "AN", "sov0name": "Andoria", "pop_max": 9000000, "rank_max": 8, "ne_id": 1},
               "geometry": {"type": "Point", "coordinates": [-77.0, -12.0]}}]
    (raw / "ne_10m_populated_places_simple.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": places}))
    for sub, name in (("sr50", "SR_50M.tif"), ("gray50", "GRAY_50M_SR_OB.tif")):
        d = Path(home) / "geodata" / "relief" / sub
        d.mkdir(parents=True)
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "gradients=s=360x180:c0=0x303030:c1=0xc8c8c8:seed=2",
                        "-frames:v", "1", str(d / name)], check=True, capture_output=True)


def setUpModule():
    ENV.apply()
    WORK["tmp"] = Path(tempfile.mkdtemp(prefix="fe-maptreat-work-"))
    write_geodata(os.environ["FILM_EDITOR_HOME"])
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


def style(family="clean-editorial", treatment=None, **extra):
    st = mk.make_style(family, 0, "film")
    if treatment:
        st["map"]["treatment"] = treatment
    st.update(extra)
    return st


_n = [0]


def build(comp, content, st, size=(640, 360)):
    _n[0] += 1
    d = WORK["tmp"] / "scratch" / f"b{_n[0]}"
    d.mkdir(parents=True, exist_ok=True)
    k = mk.build(comp, mk.load_style(_write(st)), content, size, 30, d)
    return k, k.spec()


def _write(st):
    _n[0] += 1
    p = WORK["tmp"] / f"style{_n[0]}.json"
    p.write_text(json.dumps(st))
    return p


def geography(spec):
    """What a map says about the world: views, data, highlighted names, routes and marker positions."""
    out = []
    for L in spec["layers"]:
        if L["type"] != "geo":
            continue
        out.append((tuple(L.get("view") or ()), L.get("projection"), Path(L["geojson"]).name if L.get("geojson") else None,
                    tuple(L.get("highlight") or ()), json.dumps([r["points"] for r in L.get("routes", [])]),
                    json.dumps([m["at"] for m in L.get("markers", [])])))
    return sorted({g for g in out if g[2] or g[4] != "[]" or g[5] != "[]"}, key=str)


def place_labels(spec):
    return [L for L in spec["layers"] if L["type"] == "text" and str(L.get("id", "")).startswith("place") and not str(L["id"]).startswith("place-sub")]


# ====================================================================== selection
class Selection(unittest.TestCase):
    def test_at_least_six_treatments_each_complete(self):
        self.assertGreaterEqual(len(mt.TREATMENTS), 6)
        for name in ("minimal-editorial", "analogue-atlas", "topographic", "documentary", "vintage-postcard", "contemporary-infographic"):
            t = mt.TREATMENTS[name]
            for key in ("about", "for", "map", "texture", "kit", "motion", "vertical", "vary", "lines", "tempo"):
                self.assertIn(key, t, (name, key))
            self.assertIn("labels", t["map"])
        self.assertNotIn("urban", mt.TREATMENTS)

    def test_treatments_command_lists_them_and_explains_a_choice(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(mk.main(["treatments"]), 0)
        for name in mt.TREATMENTS:
            self.assertIn(name, buf.getvalue())
        self.assertIn("no urban treatment", buf.getvalue())
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(mk.main(["treatments", "--family", "night-atlas", "--tone", "tense", "--json"]), 0)
        ch = json.loads(buf.getvalue())
        self.assertEqual(ch["treatment"], "documentary")
        self.assertTrue(ch["reasons"])

    def test_motivated_defaults(self):
        self.assertIn(mt.choose_treatment("archive-desk", tone="nostalgic")["treatment"], ("analogue-atlas", "vintage-postcard"))
        self.assertIn(mt.choose_treatment("clean-editorial", "explainer", "neutral")["treatment"], ("minimal-editorial", "contemporary-infographic"))
        self.assertEqual(mt.choose_treatment("night-atlas", tone="tense")["treatment"], "documentary")
        self.assertEqual(mt.choose_treatment("sand-relief", "nature", "calm")["treatment"], "topographic")
        self.assertEqual(mt.choose_treatment("travel-journal", "travel", "nostalgic")["treatment"], "vintage-postcard")
        ch = mt.choose_treatment("archive-desk", tone="nostalgic")
        self.assertTrue(any("archive-desk" in r for r in ch["reasons"]))
        self.assertNotEqual(ch["alternative"], ch["treatment"])

    def test_never_one_house_map(self):
        seen = {mt.choose_treatment(f, ft, t)["treatment"] for f in mk.FAMILIES for ft in (None, "explainer", "nature", "family")
                for t in (None, "tense", "nostalgic", "energetic")}
        self.assertGreaterEqual(len(seen), 5, seen)

    def test_deterministic_and_index_only_varies_the_variant(self):
        a = mt.choose_treatment("field-notebook", "personal", "calm", None, 0)
        self.assertEqual(a, mt.choose_treatment("field-notebook", "personal", "calm", None, 0))
        for i in range(1, 7):
            b = mt.choose_treatment("field-notebook", "personal", "calm", None, i)
            self.assertEqual(b["treatment"], a["treatment"])
        self.assertEqual({mt.choose_treatment("field-notebook", "personal", "calm", None, i)["variant"] for i in range(6)}, {0, 1, 2})

    def test_a_different_purpose_may_choose_a_different_treatment(self):
        base = mt.choose_treatment("travel-journal", tone="calm")["treatment"]
        terrain = mt.choose_treatment("travel-journal", tone="calm", purpose="terrain")["treatment"]
        self.assertEqual(base, "vintage-postcard")
        self.assertEqual(terrain, "topographic")

    def test_unknown_inputs_are_noted_not_guessed(self):
        ch = mt.choose_treatment("night-atlas", film_type="opera")
        self.assertTrue(any("opera" in r for r in ch["reasons"]))
        with self.assertRaises(mt.TreatmentError):
            mt.get("satellite")

    def test_style_command_fixes_the_treatment_once_for_the_film(self):
        out = WORK["tmp"] / "ad" / "art-direction.json"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(mk.main(["style", "--family", "archive-desk", "--seed", "3", "--name", "Treat film", "--tone", "nostalgic",
                                      "--map-treatment", "auto", "--out", str(out)]), 0)
        st = json.loads(out.read_text())
        self.assertEqual(st["map"]["treatment"], "analogue-atlas")
        self.assertTrue(st["map"]["treatment_reasons"])
        self.assertEqual(st["motion"]["tone"], "nostalgic")

    def test_style_no_history_neither_reads_nor_writes_the_style_history(self):
        hist = Path(os.environ["FILM_EDITOR_HOME"]) / "style-history.jsonl"
        hist.unlink(missing_ok=True)
        out = WORK["tmp"] / "nh" / "art-direction.json"
        for _ in range(2):          # an identical style twice in a row is refused with history, accepted without
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(mk.main(["style", "--family", "archive-desk", "--seed", "3", "--name", "Quiet film", "--no-history", "--out", str(out)]), 0)
        self.assertFalse(hist.exists(), "--no-history must not create or append the data home's style-history.jsonl")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(mk.main(["style", "--family", "archive-desk", "--seed", "3", "--name", "Loud film", "--out", str(out)]), 0)
        self.assertEqual(len(hist.read_text().splitlines()), 1, "the default still records")


# ====================================================================== specs
class Specs(unittest.TestCase):
    def test_unset_treatment_keeps_the_family_map(self):
        k, sp = build("route_map", ROUTE, style("night-atlas"))
        self.assertIsNone(k.treatment)
        self.assertNotIn("map_treatment", k.meta)

    def test_each_treatment_has_its_own_look(self):
        specs = {}
        for name in mt.TREATMENTS:
            k, sp = build("route_map", ROUTE, style("clean-editorial", name))
            self.assertEqual(k.meta["map_treatment"]["name"], name)
            self.assertIn("Natural Earth", k.meta["map_treatment"]["attribution"])
            specs[name] = sp
        ids = {n: [L.get("id", "") for L in sp["layers"]] for n, sp in specs.items()}
        # analogue atlas: hatched water under the land and a graticule
        self.assertTrue(any(i.startswith("hatch") for i in ids["analogue-atlas"]))
        self.assertTrue(any(L.get("graticule") for L in specs["analogue-atlas"]["layers"] if L["type"] == "geo"))
        self.assertTrue(any(i == "paper" for i in ids["analogue-atlas"]))
        # topographic: banded relief multiplied over flat land, plus contour-like lines
        topo = {L.get("id", "").rstrip("0123456789"): L for L in specs["topographic"]["layers"]}
        self.assertEqual(topo["relief"]["blend"], "multiply")
        self.assertIn("bands", topo["relief"]["raster"]["image"])
        self.assertEqual(topo["contours"]["blend"], "multiply")
        self.assertTrue(Path(topo["contours"]["raster"]["image"]).is_file())
        # documentary: dark ground, glowing highlight edge and route
        self.assertLess(mk.lum(specs["documentary"]["background"]), 0.05)
        self.assertTrue(any("glow" in L.get("effects", {}) for L in specs["documentary"]["layers"] if L["type"] == "geo"))
        self.assertTrue(any(L.get("routeGlow") for L in specs["documentary"]["layers"]))
        # vintage postcard: deckled border and stamp plates
        self.assertTrue(any(i.startswith("deckle") for i in ids["vintage-postcard"]))
        self.assertTrue(any(i.startswith("stamp-rule") for i in ids["vintage-postcard"]))
        # infographic: no texture at all, solid fills, plates in a heavy sans
        self.assertFalse([L for L in specs["contemporary-infographic"]["layers"] if L["type"] == "texture"])
        hi = [L for L in specs["contemporary-infographic"]["layers"] if L["type"] == "geo" and L.get("highlightColor")]
        self.assertTrue(all(int(L["highlightColor"][7:9], 16) > 150 for L in hi if "counter" not in L["id"]))
        self.assertTrue(all(L["font"] == "AvenirNext-Bold" and L.get("box") for L in place_labels(specs["contemporary-infographic"])))
        # minimal editorial: flat, no texture
        self.assertFalse([L for L in specs["minimal-editorial"]["layers"] if L["type"] == "texture"])
        # and they differ from each other in palette
        self.assertEqual(len({sp["background"] for sp in specs.values()}), len(specs))

    def test_treatments_never_change_geography(self):
        for comp, ct in (("route_map", ROUTE), ("region_highlight", REGION), ("globe_zoom", {"to": "Limaria", "highlight": ["Andoria"]})):
            for size in ((640, 360), (360, 640)):
                _, ref = build(comp, ct, style("clean-editorial"), size)
                for name in mt.TREATMENTS:
                    with self.subTest(component=comp, treatment=name, size=size):
                        _, sp = build(comp, ct, style("clean-editorial", name), size)
                        self.assertEqual(geography(sp), geography(ref))

    def test_symbolic_route_stays_dashed_under_every_treatment(self):
        for name in mt.TREATMENTS:
            _, sp = build("route_map", ROUTE, style("night-atlas", name))
            routes = [r for L in sp["layers"] for r in L.get("routes", [])]
            self.assertTrue(routes and all(r["kind"] == "symbolic" and r.get("dash") for r in routes), name)

    def test_vertical_is_composed_not_cropped(self):
        for name in mt.TREATMENTS:
            with self.subTest(treatment=name):
                kh, h = build("route_map", ROUTE, style("travel-journal", name), (640, 360))
                kv, v = build("route_map", ROUTE, style("travel-journal", name), (360, 640))
                self.assertNotEqual(kh.meta["view"], kv.meta["view"])
                lh, lv = place_labels(h), place_labels(v)
                vscale = mt.TREATMENTS[name]["vertical"]["label_scale"]
                self.assertAlmostEqual(lv[0]["size"] / lh[0]["size"], vscale, places=3)
                self.assertNotEqual([(L["position"], L["align"]) for L in lh], [(L["position"], L["align"]) for L in lv])

    def test_vertical_label_sides_follow_the_treatment(self):
        k, _ = build("route_map", {"places": [{"name": "Limaria"}], "route_kind": "symbolic"}, style("clean-editorial", "minimal-editorial"), (360, 640))
        ls = mk.label_style(k)
        self.assertEqual(ls["sides"][0], "above")
        boxes, _ = mk.place_label_boxes(k, k.meta["view"], [{"lon": -77.0, "lat": -12.0, "label": "Limaria", "sub": None, "side": None}], ls, 1.03)
        self.assertTrue(boxes[0]["side"].startswith("above"), boxes[0]["side"])      # horizontal prefers "right"

    def test_graphics_of_one_film_share_the_treatment_but_vary(self):
        st = style("archive-desk", "auto", film_type="family")
        st["motion"]["tone"] = "nostalgic"
        k0, s0 = build("route_map", {**ROUTE, "index": 0}, st)
        k1, s1 = build("route_map", {**ROUTE, "index": 1}, st)
        self.assertEqual(k0.treatment["name"], k1.treatment["name"])
        self.assertEqual(k0.treatment["name"], "analogue-atlas")
        self.assertNotEqual(k0.treatment["variant"], k1.treatment["variant"])
        hatch = [[L["image"] for L in s["layers"] if str(L.get("id", "")).startswith("hatch")] for s in (s0, s1)]
        self.assertNotEqual(hatch[0], hatch[1])
        self.assertTrue(k0.treatment["chosen"]["reasons"])
        k2, _ = build("route_map", {**ROUTE, "index": 2, "purpose": "data"}, st)
        self.assertEqual(k2.treatment["chosen"]["inputs"]["purpose"], "data")

    def test_content_treatment_overrides_the_style_and_titles_are_untouched(self):
        k, _ = build("route_map", {**ROUTE, "treatment": "documentary"}, style("clean-editorial", "minimal-editorial"))
        self.assertEqual(k.treatment["name"], "documentary")
        k, sp = build("title", {"text": "A title"}, style("clean-editorial", "documentary"))
        self.assertIsNone(k.treatment)
        with self.assertRaises(mt.TreatmentError):
            build("route_map", {**ROUTE, "treatment": "satellite"}, style())

    def test_topographic_raster_is_derived_reproducibly_and_declared(self):
        b1, l1, rec = mt.derived_relief("sr50", 7)
        data = (b1.read_bytes(), l1.read_bytes())
        b1.unlink()
        l1.unlink()
        b2, l2, rec2 = mt.derived_relief("sr50", 7)
        self.assertEqual((b1, l1), (b2, l2))
        self.assertEqual((b2.read_bytes(), l2.read_bytes()), data)
        self.assertIn("not elevation", rec["note"])
        self.assertIn("not elevation", mt.attribution("topographic"))
        k, _ = build("route_map", ROUTE, style("sand-relief", "topographic"))
        self.assertEqual(k.meta["map_treatment_derived"]["source_sha256"], rec["source_sha256"])

    def test_generated_pngs_are_valid(self):
        d = WORK["tmp"] / "png"
        n = mt.hatch_tile(d, "lines", "#335566")
        self.assertTrue((d / n).read_bytes().startswith(b"\x89PNG"))
        n2 = mt.deckle_frame(d, 360, 640, "#f6ead0", 2)
        self.assertIn("360x640", n2)
        self.assertEqual(mt.deckle_frame(d, 360, 640, "#f6ead0", 2), n2)


class Readability(unittest.TestCase):
    def test_badges_sit_above_the_route_and_read(self):
        st = style("clean-editorial", "contemporary-infographic")
        st.setdefault("kit", {})["marker"] = "badge"
        _, sp = build("route_map", ROUTE, st, (1280, 720))
        ids = [L.get("id", "") for L in sp["layers"]]
        route_i = max(i for i, x in enumerate(ids) if x.startswith("route"))
        badge_i = [i for i, x in enumerate(ids) if x.startswith("badge")]
        self.assertTrue(badge_i)
        self.assertTrue(all(i > route_i for i in badge_i), "a route dash must never cross a badge number")
        nums = [L for L in sp["layers"] if L.get("id", "").startswith("badge-n")]
        self.assertTrue(nums and all(L["size"] >= 40 for L in nums))
        disc = next(L for L in sp["layers"] if L.get("id", "").startswith("badge") and L["type"] == "ellipse")
        self.assertGreaterEqual(mk.contrast(nums[0]["color"], disc["fill"]), 4.5)


# ====================================================================== rendering
@needs_render
class Renders(unittest.TestCase):
    def test_each_treatment_renders_a_frame_in_both_orientations(self):
        for name in mt.TREATMENTS:
            for size in ((640, 360), (360, 640)):
                with self.subTest(treatment=name, size=size):
                    out = WORK["tmp"] / "out" / f"{name}_{size[0]}"
                    shutil.rmtree(out, ignore_errors=True)
                    c = WORK["tmp"] / f"c-{name}-{size[0]}.json"
                    c.write_text(json.dumps(ROUTE))
                    mk.render_component("route_map", _write(style("sand-relief", name)), c, out, size=size, spec_only=True, do_preview=False)
                    man = json.loads((out / "manifest.json").read_text())
                    self.assertEqual(man["map_treatment"]["name"], name)
                    self.assertIn("Natural Earth", man["attribution"])
                    if name == "topographic":
                        self.assertIn("not elevation", man["attribution"])
                        self.assertTrue(man["map_treatment"]["derived"])
                    fr = int(man["preview_t"][4] * 30)
                    png = mk.render_still(out, "spec.json", fr, size, out / "stills")
                    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(png), "-vf", "format=gray,scale=32:18", "-f", "rawvideo", "-"],
                                       capture_output=True, check=True)
                    px = r.stdout
                    self.assertGreater(max(px) - min(px), 40, "the frame is flat")


if __name__ == "__main__":
    unittest.main(verbosity=1)
