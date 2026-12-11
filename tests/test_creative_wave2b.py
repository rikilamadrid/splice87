#!/usr/bin/env python3
"""Creative Lab wave 2b on generated media: the textured dissolve exit, the delayed-bearing map orbit with upright
labels, the archival double stroke on highlighted borders, envelope-based whoosh and impact cues, and the 2-3 frame
visual lead. Spec, plan and audio checks run anywhere with ffmpeg; renders need macOS with swiftc and skip elsewhere.
Geography is the fictional fixture of tests/test_map_treatments.py; nothing real is read.

    python3 tests/test_creative_wave2b.py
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
from test_map_treatments import REGION, ROUTE, write_geodata  # noqa: E402
import av_timeline as av  # noqa: E402
import map_treatments as mt  # noqa: E402
import motion_kit as mk  # noqa: E402
import motion_lifecycle as life  # noqa: E402
import sfx_synth as syn  # noqa: E402
import sound_plan as sp  # noqa: E402

ENV = ModuleEnv.temp_home(prefix="fe-wave2b-home-",
                          FILM_EDITOR_STORAGE_POLICY=os.environ.get("FILM_EDITOR_STORAGE_POLICY")
                          or str(Path(__file__).resolve().parent / "fixtures" / "storage-policy-tests.json"))
WORK = {}
CAN_RENDER = platform.system() == "Darwin" and bool(shutil.which("swiftc")) and bool(shutil.which("ffmpeg"))
needs_render = unittest.skipUnless(CAN_RENDER, "rendering needs macOS with swiftc and ffmpeg")
needs_ff = unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")


def setUpModule():
    ENV.apply()
    WORK["tmp"] = Path(tempfile.mkdtemp(prefix="fe-wave2b-work-"))
    write_geodata(os.environ["FILM_EDITOR_HOME"])
    WORK["saved_bin"] = os.environ.get("FE_MOTION_BIN")
    if CAN_RENDER:
        binp = WORK["tmp"] / "motion_render"
        r = subprocess.run(["swiftc", "-O", str(ROOT / "scripts" / "motion_render.swift"), "-o", str(binp)],
                           capture_output=True, text=True)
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
    d = WORK["tmp"] / "b" / f"{comp}{_n[0]}"
    d.mkdir(parents=True, exist_ok=True)
    p = d / "style.json"
    p.write_text(json.dumps(st))
    k = mk.build(comp, mk.load_style(p), content, size, 30, d)
    spec = k.spec()
    (d / "spec.json").write_text(json.dumps(spec))
    return k, spec, d


def atlas(double=False):
    st = mk.make_style("archive-desk", 0, "film")
    st["map"]["treatment"] = "analogue-atlas"
    if double:
        st["map"]["options"] = {"border_double": True}
    return st


def render_spec(spec, d, frame, size=None):
    p = d / f"s{_n[0]}_{frame}.json"
    _n[0] += 1
    p.write_text(json.dumps(spec))
    return mk.render_still(d, p.name, frame, size or tuple(spec["size"]), d / "stills")


def rgba(png):
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(png), "-f", "rawvideo", "-pix_fmt", "rgba", "-"],
                       capture_output=True, check=True)
    return r.stdout


# ====================================================================== textured dissolve exit
class DissolveExit(unittest.TestCase):
    def test_vocabulary_and_choice(self):
        self.assertEqual(life.EXITS["dissolve"][1], "soft")
        lf = life.choose("rise", "nostalgic", "title", 0, 3, 4.0, "dissolve")
        self.assertEqual(lf["exit"], "dissolve")
        self.assertLessEqual(lf["exit_s"], life.DISSOLVE_MAX_F / 30 + 1e-3)    # about 8 frames, never a slow fade
        self.assertGreaterEqual(lf["exit_s"], life.DISSOLVE_MIN_F / 30 - 1e-3)

    def test_keys_complete_before_the_end_and_audit_is_clean(self):
        L = {"type": "text", "text": "Three short words", "size": 90, "animate": {}}
        lf = life.choose("fade", "calm", "title", 0, 3, 4.0, "dissolve")
        f0 = life.apply_exit(L, lf, 200)
        a = L["animate"]
        self.assertEqual(a["dissolve"][0], {"f": f0, "v": 0})
        self.assertEqual(a["dissolve"][-1]["v"], 1)
        self.assertLess(a["dissolve"][-1]["f"], 200)                          # remnants clear before the beat
        self.assertGreaterEqual(a["dissolve"][-1]["f"] - f0, life.DISSOLVE_MIN_F - 2)
        self.assertEqual(a["fade"][-1], {"f": 200, "v": 0})
        self.assertTrue(3 <= L["dissolveScale"] <= 14)
        spec = {"fps": 30, "frames": 210, "layers": [dict(L, arrivedAt=20)]}
        self.assertEqual([x for x in life.audit(spec) if x["kind"] in ("overrun", "no-exit")], [])

    def test_a_style_can_ask_for_it(self):
        st = mk.make_style("archive-desk", 0, "film")
        st["kit"]["exit"] = "dissolve"
        _, spec, _ = build("title", {"text": "A quiet title", "sub": "and its line"}, st)
        texts = [L for L in spec["layers"] if L["type"] == "text"]
        self.assertTrue(texts and all("dissolve" in L["animate"] for L in texts))

    @needs_render
    def test_render_eats_the_type_through_a_texture(self):
        st = mk.make_style("archive-desk", 0, "film")
        st["kit"]["exit"] = "dissolve"
        _, spec, d = build("title", {"text": "A quiet title"}, st)
        T = next(L for L in spec["layers"] if L["type"] == "text" and "dissolve" in L["animate"])
        keys = T["animate"]["dissolve"]
        solo = dict(spec, background=None, layers=[T])                       # the title alone, on transparency
        f0, f1 = keys[0]["f"], keys[-1]["f"]
        cover = []
        partial = []
        for f in (f0 - 1, f0 + (f1 - f0) // 3, f0 + (f1 - f0) // 2, f1):
            px = rgba(render_spec(solo, d, f))
            alpha = px[3::4]
            cover.append(sum(1 for a in alpha if a > 8))
            partial.append(sum(1 for a in alpha if 24 < a < 200))
        self.assertGreater(cover[0], 500)
        self.assertGreater(cover[0], cover[1])
        self.assertGreater(cover[1], cover[2])
        self.assertEqual(cover[3], 0)                                         # gone when the threshold completes
        # a textured dissolve leaves islands of whole type, not a uniform half-transparent fade
        self.assertLess(partial[2], 0.5 * cover[2])


# ====================================================================== delayed-bearing orbit
class Orbit(unittest.TestCase):
    def test_bearing_starts_after_the_push_and_labels_are_billboards(self):
        k, spec, _ = build("region_highlight", dict(REGION, orbit={"deg": 24, "delay": 0.3}), atlas())
        rot, zoom = spec["camera"]["animate"]["rot"], spec["camera"]["animate"]["zoom"]
        move0, move1 = k.meta["orbit"]["move_s"]
        self.assertEqual(rot[-1]["v"], 24.0)
        self.assertEqual(rot[-1]["f"], zoom[-1]["f"])                       # the orbit completes with the push
        self.assertAlmostEqual(rot[1]["f"], round((move0 + 0.3 * (move1 - move0)) * 30), delta=1)
        self.assertGreater(rot[1]["f"], zoom[1]["f"])                       # ... and starts after it
        labelled = [L for L in spec["layers"] if L["type"] == "geo" and L.get("areaLabels")]
        self.assertTrue(labelled and all(L.get("billboard") for L in labelled))
        self.assertTrue(all(L.get("billboard") for L in spec["layers"] if L["type"] == "text" and L.get("z", 1) != 0))

    def test_globe_zoom_orbits_its_arrival(self):
        k, spec, _ = build("globe_zoom", {"to": "Limaria", "orbit": True}, atlas())
        self.assertEqual(k.meta["orbit"]["deg"], 22.0)
        self.assertIn("rot", spec["camera"]["animate"])

    def test_refusals(self):
        for bad in ({"deg": 60}, {"deg": 4}, {"deg": 20, "delay": 0.8}, {"deg": 20, "speed": 2}, "yes"):
            with self.subTest(bad=bad), self.assertRaises(mk.KitError):
                build("region_highlight", dict(REGION, orbit=bad), atlas())
        with self.assertRaises(mk.KitError):
            build("route_map", dict(ROUTE, orbit=True), atlas())             # long routes disorient

    def test_without_orbit_nothing_changes(self):
        _, spec, _ = build("region_highlight", dict(REGION), atlas())
        self.assertNotIn("rot", spec.get("camera", {}).get("animate", {}))
        self.assertFalse(any(L.get("billboard") for L in spec["layers"]))

    @needs_render
    def test_billboard_type_stays_upright_and_the_rolled_raster_fills_the_corners(self):
        d = WORK["tmp"] / "orbit-render"
        d.mkdir(exist_ok=True)
        text = {"type": "text", "text": "UPRIGHT", "font": "Helvetica-Bold", "size": 70, "color": "#ffffff",
                "position": [0.5, 0.5], "z": 1}
        cam = {"animate": {"rot": [{"f": 0, "v": 30}, {"f": 1, "v": 30}]}}
        heights = {}
        for bb in (False, True):
            spec = {"size": [640, 360], "fps": 30, "frames": 2, "background": None, "camera": cam,
                    "layers": [dict(text, billboard=bb)]}
            px = rgba(render_spec(spec, d, 0))
            rows = [y for y in range(360) if any(px[(y * 640 + x) * 4 + 3] > 40 for x in range(0, 640, 2))]
            heights[bb] = max(rows) - min(rows)
        self.assertLess(heights[True], 0.6 * heights[False])                 # rolled type is tall; upright type is not
        img = WORK["tmp"] / "relief.png"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x808080:s=360x180", "-frames:v", "1",
                        str(img)], check=True)
        geo = {"type": "geo", "view": [0, 0, 3.0], "raster": {"image": str(img), "bounds": [-180, -90, 180, 90]}}
        spec = {"size": [640, 360], "fps": 30, "frames": 2, "background": None, "camera": cam, "layers": [geo]}
        px = rgba(render_spec(spec, d, 0))
        for x, y in ((2, 2), (637, 2), (2, 357), (637, 357)):
            self.assertGreater(px[(y * 640 + x) * 4 + 3], 200, (x, y))      # no empty corners under the roll


# ====================================================================== double stroke
class DoubleStroke(unittest.TestCase):
    def test_option_adds_a_companion_to_the_subject_only(self):
        self.assertIn("border_double", mt.OPTIONS)
        _, spec, _ = build("region_highlight", dict(REGION), atlas(double=True))
        dbl = [L for L in spec["layers"] if L.get("highlightDouble")]
        self.assertEqual(len(dbl), 1)                                         # the quiet counter-party keeps one line
        h = dbl[0]["highlightDouble"]
        self.assertGreater(h["offset"], h["width"])
        self.assertTrue(0 < h["opacity"] <= 1)
        _, plain, _ = build("region_highlight", dict(REGION), atlas())
        self.assertFalse(any(L.get("highlightDouble") for L in plain["layers"]))
        with self.assertRaises(mt.TreatmentError):
            mt.check_options({"border_double": "yes"})

    @needs_render
    def test_companion_line_sits_inside_the_border(self):
        k0, s0, d0 = build("region_highlight", dict(REGION), atlas(), size=(1280, 720))
        k1, s1, d1 = build("region_highlight", dict(REGION), atlas(double=True), size=(1280, 720))
        f = int(k0.meta["preview_t"][3] * 30)
        a = rgba(mk.render_still(d0, "spec.json", f, (1280, 720), d0 / "stills"))
        b = rgba(mk.render_still(d1, "spec.json", f, (1280, 720), d1 / "stills"))
        diff = [i // 4 for i in range(0, len(a), 4) if sum(abs(a[i + c] - b[i + c]) for c in range(3)) > 24]
        self.assertGreater(len(diff), 200)
        L = next(x for x in s1["layers"] if x.get("highlightDouble"))
        # every changed pixel is close to a border of the highlighted region: a line, not a tint
        view = L["view"]
        rec = mk.geodata.country(REGION["regions"][0], "110m")
        x0, y0, x1, y1 = rec["bbox"]
        proj = mk.Proj(view, 1280, 720)
        (fx0, fy0), (fx1, fy1) = proj.pt(x0, y1), proj.pt(x1, y0)
        z = next((kk["v"] for kk in reversed(s1["camera"]["animate"]["zoom"]) if kk["f"] <= f), 1.0)   # the push, roughly
        px0, px1 = [640 + (v * 1280 - 640) * z for v in (fx0, fx1)]
        py0, py1 = [360 + (v * 720 - 360) * z for v in (fy0, fy1)]
        near = 0
        for p in diff:
            x, y = p % 1280, p // 1280
            inside = px0 - 10 <= x <= px1 + 10 and py0 - 10 <= y <= py1 + 10     # the push is estimated, not exact
            edge = min(abs(x - px0), abs(x - px1), abs(y - py0), abs(y - py1))
            near += inside and edge <= 24
        self.assertGreater(near / len(diff), 0.8)


# ====================================================================== whoosh and impact envelopes
GESTURES = {"fps": 30, "gestures": [
    {"id": "card", "t0": 1.0, "t1": 1.6, "peak_t": 1.3, "travel": 0.5, "stops": True, "label": "a card"},
    {"id": "title", "t0": 4.0, "t1": 4.4, "travel": 0.3, "stops": True, "kind": "title"},
    {"id": "flick", "t0": 6.0, "t1": 6.18, "travel": 0.1},
    {"id": "fly", "t0": 8.5, "t1": 9.7, "travel": 1.0}]}


class Envelopes(unittest.TestCase):
    def setUp(self):
        self.plan = sp.plan_from_gestures(GESTURES)
        self.c = {c["id"]: c for c in self.plan["cues"]}

    def test_cross_on_the_speed_peak_and_size_from_the_gesture(self):
        for gid in ("card", "title", "flick", "fly"):
            w = self.c[f"{gid}-whoosh"]
            m = w["markers"]
            self.assertAlmostEqual(m["release"] - m["prepare"], w["duration"], places=5)
            self.assertAlmostEqual(m["prepare"] + syn.WHOOSH_CROSS * w["duration"], m["cross"], places=5)
        self.assertEqual(self.c["fly-whoosh"]["markers"]["cross"], 9.1)        # the middle of an unpeaked move
        self.assertAlmostEqual(self.c["fly-whoosh"]["duration"], 1.15)          # the widest cue for the biggest move
        self.assertLess(self.c["flick-whoosh"]["duration"], 0.31)               # a small gesture, a short envelope
        self.assertEqual(self.c["card-whoosh"]["gesture"]["size"], "medium")

    def test_impact_is_a_separate_cue_on_the_stop_and_tails_clear(self):
        self.assertEqual(self.c["card-impact"]["anchor"]["t"], 1.6)
        self.assertEqual(self.c["card-impact"]["purpose"], "impact")
        self.assertNotIn("fly-impact", self.c)                                  # nothing stops: no impact
        self.assertLessEqual(self.c["card-whoosh"]["markers"]["release"], 1.6 + 1e-9)
        self.assertLessEqual(self.c["title-whoosh"]["markers"]["release"], 4.4 - sp.TITLE_GAP_S + 1e-9)
        res = sp.check(self.plan, duration=11.0)
        self.assertEqual(res["problems"], [])
        self.assertEqual(res["dropped"], [])

    def test_a_too_short_whoosh_is_left_out_with_its_reason(self):
        plan = sp.plan_from_gestures({"fps": 30, "gestures": [{"id": "g", "t0": 1.0, "t1": 1.3, "peak_t": 1.28,
                                                                "travel": 0.4, "stops": True}]})
        ids = [c["id"] for c in plan["cues"]]
        self.assertEqual(ids, ["g-impact"])
        self.assertTrue(any("no whoosh" in n for n in plan["suggestions"]))

    def test_next_sound_shortens_the_tail(self):
        plan = sp.plan_from_gestures({"fps": 30, "next_sound_t": 2.2, "gestures": [{"id": "g", "t0": 1.0, "t1": 2.6,
                                                                                   "travel": 0.9}]})
        w = plan["cues"][0]
        self.assertLessEqual(w["markers"]["release"], 2.2 + 1e-9)
        self.assertEqual(w["markers"]["cross"], 1.8)

    def test_check_refuses_bad_envelopes(self):
        bad = json.loads(json.dumps(self.plan))
        c = next(x for x in bad["cues"] if x["id"] == "card-whoosh")
        c["duration"] = 3.0                                                     # the tail runs over the impact
        c["markers"]["release"] = c["markers"]["prepare"] + 3.0
        res = sp.check(bad, duration=11.0)
        rules = {p["rule"] for p in res["problems"] if p["id"] == "card-whoosh"}
        self.assertIn("tail", rules)
        self.assertIn("markers", rules)                                         # its peak no longer sits on the cross
        bad = json.loads(json.dumps(self.plan))
        i = next(x for x in bad["cues"] if x["id"] == "card-impact")
        i["anchor"]["t"] = 1.3                                                  # impact moved onto the whoosh peak
        self.assertIn("separate-jobs", {p["rule"] for p in sp.check(bad, duration=11.0)["problems"]})

    def test_whoosh_synth_peaks_at_the_cross(self):
        for d in (0.3, 0.8, 1.15):
            xs = syn.render("whoosh", 5, duration=d)
            self.assertEqual(len(xs), round(d * syn.SR))
            win = int(0.01 * syn.SR)
            env = [sum(v * v for v in xs[i:i + win]) for i in range(0, len(xs) - win, win)]
            peak = (env.index(max(env)) + 0.5) * win / len(xs)
            self.assertAlmostEqual(peak, syn.WHOOSH_CROSS, delta=0.08)

    @needs_ff
    def test_rendered_stem_peaks_on_the_cross_marker(self):
        out = WORK["tmp"] / "whoosh-stem.wav"
        plan = sp.plan_from_gestures({"fps": 30, "gestures": [{"id": "fly", "t0": 1.0, "t1": 2.2, "travel": 1.0}]})
        rep, _ = sp.render(plan, 4.0, str(out))
        self.assertEqual(rep["problems"], [])
        r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(out), "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                           capture_output=True, check=True)
        import array
        a = array.array("h", r.stdout)
        win = 80                                                                # 10 ms
        env = [sum(v * v for v in a[i:i + win]) for i in range(0, len(a) - win, win)]
        t_peak = (env.index(max(env)) + 0.5) * win / 8000
        self.assertAlmostEqual(t_peak, plan["cues"][0]["markers"]["cross"], delta=2 / 30 + 0.04)


# ====================================================================== visual lead
TL = {"version": 1, "fps": 30, "duration": 10, "events": [
    {"t": 2.0, "kind": "sfx", "id": "s1", "source": "plan:x"},
    {"t": 4.0, "kind": "beat", "id": "b1", "source": "music:x", "accent": True},
    {"t": 4.5, "kind": "beat", "id": "b2", "source": "music:x"},
    {"t": 1.9333, "kind": "visual-hit", "id": "v-ok", "source": "kit:x"},
    {"t": 4.0, "kind": "visual-hit", "id": "v-late", "source": "kit:x"},
    {"t": 7.0, "kind": "visual-hit", "id": "v-alone", "source": "kit:x"}]}


class VisualLead(unittest.TestCase):
    def test_keys_lead_their_sounds(self):
        tl = av.timeline(TL["events"], 30, 10)
        keys = av.visual_lead(tl, 2)["keys"]
        self.assertEqual([k["sound"] for k in keys], ["s1", "b1"])            # unaccented beats are not targets
        for k in keys:
            self.assertGreaterEqual(k["lead_frames"], 2 - 1e-6)
            self.assertLess(k["lead_frames"], 3 + 1e-6)
        self.assertEqual(keys[0]["frame"], 58)
        with self.assertRaises(av.TimelineError):
            av.visual_lead(tl, 5)

    def test_check_verdicts(self):
        tl = av.timeline(TL["events"], 30, 10)
        r = av.lead_check(tl)
        v = {row["visual"]: row["verdict"] for row in r["rows"]}
        self.assertEqual(v, {"v-ok": "in-sync", "v-late": "late", "v-alone": "unpaired"})
        self.assertFalse(r["ok"])
        self.assertEqual(r["late"], 1)

    def test_cli(self):
        p = WORK["tmp"] / "tl.json"
        p.write_text(json.dumps(TL))
        self.assertEqual(av.main(["lead-check", str(p)]), 1)
        out = WORK["tmp"] / "keys.json"
        self.assertEqual(av.main(["lead", str(p), "--frames", "3", "--out", str(out)]), 0)
        self.assertEqual(json.loads(out.read_text())["lead_frames"], 3.0)


if __name__ == "__main__":
    unittest.main(verbosity=1)
