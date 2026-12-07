#!/usr/bin/env python3
"""Motion lifecycle tests: exit vocabulary, tone-driven choice, choreography, audit and variety (standard library),
plus a render check of the renderer's staggered exit properties (macOS with swiftc only; skipped elsewhere)."""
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
import motion_kit as mk  # noqa: E402
import motion_lifecycle as life  # noqa: E402

CAN_RENDER = platform.system() == "Darwin" and bool(shutil.which("swiftc"))


def text_layer(lines, size=100, mask=False, **kw):
    L = {"type": "text", "id": "t", "lines": lines, "size": size, "tracking": 0,
         "animate": {"opacity": [{"f": 0, "v": 0}, {"f": 15, "v": 1}]}}
    if mask:
        L["mask"] = True
    L.update(kw)
    return L


class Choose(unittest.TestCase):
    def test_tones_pick_different_relations(self):
        calm = life.choose("rise", "calm")
        energetic = life.choose("rise", "energetic")
        self.assertEqual((calm["exit"], calm["relation"]), ("drop", "mirror"))
        self.assertEqual((energetic["exit"], energetic["relation"]), ("lift", "pass-through"))
        self.assertGreater(calm["exit_s"], energetic["exit_s"])

    def test_typed_entrance_unwrites(self):
        self.assertEqual(life.choose("type", "neutral")["exit"], "unwrite")
        self.assertEqual(life.choose("type", "energetic")["exit"], "unwrite")

    def test_hard_cut_never_default_for_a_title(self):
        for i in range(6):
            self.assertNotEqual(life.choose("rise", "comedic", role="title", index=i)["exit"], "cut")
        self.assertIn("cut", {life.choose("rise", "comedic", role="label", index=i)["exit"] for i in range(6)})

    def test_preference_wins(self):
        self.assertEqual(life.choose("rise", "energetic", prefer="fade")["exit"], "fade")
        self.assertEqual(life.choose("rise", "calm", prefer="pass-through")["exit"], "lift")

    def test_reading_time_warning(self):
        w = life.choose("rise", "neutral", words=8, hold_s=1.5)["warnings"]
        self.assertTrue(w and "read" in w[0])
        self.assertFalse(life.choose("rise", "neutral", words=2, hold_s=3)["warnings"])

    def test_long_hold_gets_a_hold_behaviour(self):
        self.assertEqual(life.choose("rise", "calm", hold_s=4)["hold"], "breathe")
        self.assertEqual(life.choose("rise", "calm", hold_s=1)["hold"], "still")
        self.assertEqual(life.choose("rise", "calm", role="label", hold_s=5)["hold"], "still")

    def test_unknown_values_refused(self):
        with self.assertRaises(life.LifecycleError):
            life.choose("spin")
        with self.assertRaises(life.LifecycleError):
            life.choose("rise", "melancholy-ish")
        with self.assertRaises(life.LifecycleError):
            life.choose("rise", prefer="explode")


class Keys(unittest.TestCase):
    def test_stagger_never_overruns_the_exit(self):
        for n in (1, 2, 5, 40):
            st = life.stagger_for(n, 18, 6)
            self.assertLessEqual(st * max(0, n - 1), 18 * 0.55 + 1e-9)

    def test_drop_is_masked_and_gone_at_the_end(self):
        L = text_layer(["Across the", "Pyrenees"], mask=True)
        f0 = life.apply_exit(L, life.choose("rise", "calm"), 120)
        a = L["animate"]
        self.assertEqual(L["exitBy"], "line")
        self.assertEqual(L["exitOrder"], "reverse")
        self.assertGreater(a["exitY"][-1]["v"], 100)          # sinks below a 100 px baseline, hidden by the mask
        self.assertNotIn("exitOpacity", a)                     # the mask hides it; no fade needed
        self.assertEqual(a["fade"][-1]["f"], 120)
        self.assertEqual(a["fade"][-1]["v"], 0)
        last_unit_end = a["exitY"][-1]["f"] + L["exitStagger"] * 1
        self.assertLessEqual(last_unit_end, 120)
        self.assertLess(f0, 120)

    def test_a_masked_exit_ends_in_an_opacity_tail_not_a_hard_cut(self):
        for ex_text, mk_kw in ((["Across the", "Pyrenees"], {"mask": True}), (["Oulu"], {})):
            L = text_layer(ex_text, **mk_kw)
            f0 = life.apply_exit(L, life.choose("rise", "calm"), 120)
            fade = L["animate"]["fade"]
            exit_f = 120 - f0
            clear_f = max(3, round(exit_f * 0.3))
            n = max(4, round(exit_f * 0.5))
            self.assertGreaterEqual(n, 4)
            self.assertEqual([(k["f"], k["v"]) for k in fade[-3:]], [(max(f0, 120 - clear_f - n), 1), (120 - clear_f, 0), (120, 0)],
                             "letters the mask leaves behind are gone clear_f frames before the exit ends, then held at zero")
            self.assertEqual(life._gone_frame(L), 120 - clear_f)
        short = text_layer(["Oulu"])
        life.apply_exit(short, {"exit": "drop", "exit_s": 3 / 30, "relation": "mirror", "order": "reverse", "ease": "outCubic"}, 120)
        self.assertEqual([(k["f"], k["v"]) for k in short["animate"]["fade"][-2:]], [(119, 1), (120, 0)], "an exit of four frames or fewer keeps the one-frame cut")

    def test_unwrite_deletes_characters(self):
        L = text_layer(["Lisbon"])
        life.apply_exit(L, life.choose("type"), 90)
        self.assertEqual([k["v"] for k in L["animate"]["chars"]], [6, 0])

    def test_tracking_out_starts_from_current_tracking(self):
        L = text_layer(["Title"], tracking=4)
        L["animate"]["tracking"] = [{"f": 0, "v": 30}, {"f": 20, "v": 4}]
        life.apply_exit(L, life.choose("tracking"), 100)
        tr = L["animate"]["tracking"]
        self.assertEqual(tr[2]["v"], 4)
        self.assertGreater(tr[-1]["v"], 4)

    def test_exit_overrides_later_entrance_keys(self):
        L = text_layer(["x"])
        L["animate"]["fade"] = [{"f": 200, "v": 1}]
        life.apply_exit(L, life.choose("fade", "neutral"), 100)
        self.assertTrue(all(k["f"] <= 100 for k in L["animate"]["fade"]))

    def test_choreography_orders(self):
        def entries(rel_tone):
            a, b = text_layer(["Title"], mask=True), text_layer(["sub line"])
            lf = life.choose("rise", rel_tone)
            return [{"layer": a, "kind": "text", "t": 0.3, "life": lf},
                    {"layer": b, "kind": "text", "t": 1.9, "life": dict(lf)}], a, b
        es, a, b = entries("calm")                              # mirror: last in, first out
        life.choreograph(es, 180)
        self.assertLess(b["animate"]["fade"][-1]["f"], a["animate"]["fade"][-1]["f"])
        es, a, b = entries("energetic")                         # pass-through: first in, first out
        life.choreograph(es, 180)
        self.assertLess(a["animate"]["fade"][-1]["f"], b["animate"]["fade"][-1]["f"])
        self.assertEqual(max(a["animate"]["fade"][-1]["f"], b["animate"]["fade"][-1]["f"]), 180)

    def test_rule_exits(self):
        for rel, prop in (("pass-through", "start"), ("mirror", "draw")):
            L = {"type": "path", "animate": {"draw": [{"f": 0, "v": 0}, {"f": 20, "v": 1}]}}
            life.apply_rule_exit(L, rel, 100, 12, "outCubic")
            self.assertEqual(L["animate"]["opacity"][-2:], [{"f": 95, "v": 1}, {"f": 96, "v": 0}],
                             "the line's round-capped end dot is faded out 4 frames (30 % of the exit, at least 3) before the line is fully retracted")
            self.assertIn(prop, L["animate"])


class Audit(unittest.TestCase):
    def spec(self, layer, frames=150):
        return {"fps": 30, "frames": frames, "layers": [layer]}

    def test_no_exit_reported(self):
        self.assertEqual(life.audit(self.spec(text_layer(["Hello"])))[0]["kind"], "no-exit")

    def test_short_hold_reported(self):
        L = text_layer(["one two three four five six seven"])
        L["animate"]["fade"] = [{"f": 40, "v": 1}, {"f": 50, "v": 0}]
        kinds = [x["kind"] for x in life.audit(self.spec(L))]
        self.assertIn("short-hold", kinds)

    def test_good_lifecycle_passes(self):
        L = text_layer(["Hello there"])
        L["animate"]["fade"] = [{"f": 120, "v": 1}, {"f": 140, "v": 0}]
        self.assertEqual(life.audit(self.spec(L)), [])

    def test_variety(self):
        g = [{"id": f"g{i}", "role": "title", "enter": "rise", "exit": "drop"} for i in range(4)]
        kinds = {x["kind"] for x in life.variety(g)}
        self.assertEqual(kinds, {"repeated-pair", "consecutive"})
        mixed = [{"id": "a", "enter": "rise", "exit": "drop"}, {"id": "b", "enter": "type", "exit": "unwrite"},
                 {"id": "c", "enter": "rise", "exit": "lift"}, {"id": "d", "enter": "words", "exit": "scatter"}]
        self.assertEqual(life.variety(mixed), [])


class Kit(unittest.TestCase):
    """The kit writes lifecycle exits for real components, and "legacy" keeps the old plain fade."""

    def setUp(self):
        self.style = mk.make_style("clean-editorial", seed=0)

    def build(self, **content):
        k = mk.build("title", self.style, dict({"text": "Across the Pyrenees", "sub": "Day three, by train", "bg": "ground"},
                                               **content), (1920, 1080), 30, tempfile.mkdtemp())
        return k, k.spec()

    def texts(self, spec):
        return [L for L in spec["layers"] if L["type"] == "text"]

    def test_tone_changes_the_exit(self):
        k1, s1 = self.build(tone="calm")
        k2, s2 = self.build(tone="energetic")
        r1 = {x["relation"] for x in k1.meta["lifecycle"]}
        r2 = {x["relation"] for x in k2.meta["lifecycle"]}
        self.assertNotEqual(r1, r2)
        self.assertEqual(life.audit(s1), [])
        self.assertEqual(life.audit(s2), [])

    def test_everything_gone_by_the_end(self):
        for tone in life.TONES:
            k, s = self.build(tone=tone)
            for L in s["layers"]:
                if L["type"] in ("text", "path"):
                    gone = life._gone_frame(L)
                    self.assertIsNotNone(gone, (tone, L["id"]))
                    self.assertLessEqual(gone, s["frames"], (tone, L["id"]))

    def test_legacy_keeps_plain_fade(self):
        _, s = self.build(exit="legacy")
        for L in self.texts(s):
            self.assertNotIn("exitY", L.get("animate", {}))
            self.assertEqual(len(L["animate"]["fade"]), 2)

    def test_index_varies_successive_graphics(self):
        seen = set()
        for i in range(4):
            k, _ = self.build(tone="neutral", index=i)
            seen.add(json.dumps(k.meta["lifecycle"][0]["layers"][0]) + str(k.meta["lifecycle"][0]["relation"]))
        self.assertGreater(len(seen), 1)


class ReviewRegressions(unittest.TestCase):
    def test_present_text_never_cuts_by_default(self):
        for tone in life.TONES:
            self.assertNotEqual(life.choose("none", tone, role="title")["exit"], "cut", tone)

    def test_date_ticker_leaves_together_and_hidden_items_untouched(self):
        k = mk.build("date_ticker", mk.make_style("clean-editorial", seed=0),
                     {"items": [{"t": i * 8, "text": f"Item {i}", "day": i + 1} for i in range(10)], "label": "Day", "bg": "ground"},
                     (1920, 1080), 30, tempfile.mkdtemp())
        s = k.spec()
        gone = [life._gone_frame(L) for L in s["layers"] if L["type"] == "text"
                and not life._hidden_at(L, s["frames"] - 20) and life._gone_frame(L) is not None]
        self.assertTrue(gone)
        self.assertLessEqual(max(gone) - min(gone), 16)         # spread capped at 0.5 s
        self.assertEqual(life.audit(s), [])

    def test_widen_hold_is_not_a_short_hold(self):
        st = mk.make_style("clean-editorial", seed=0)
        for comp, content in (("counter", {"to": 1200, "unit": "km", "label": "by train", "bg": "ground"}),
                              ("title", {"text": "Across the Pyrenees", "sub": "Day three", "bg": "ground"})):
            k = mk.build(comp, st, dict(content, tone="tense"), (1920, 1080), 30, tempfile.mkdtemp())
            s = k.spec()
            self.assertEqual([x for x in life.audit(s) if x["kind"] == "short-hold"], [], comp)

    def test_rules_get_their_own_record(self):
        k = mk.build("chapter", mk.make_style("clean-editorial", seed=0),
                     {"title": "The Crossing", "sub": "1998", "number": 2}, (1920, 1080), 30, tempfile.mkdtemp())
        k.spec()
        rules = [x for g in k.meta["lifecycle"] for x in g["layers"] if x["exit"] in ("undraw", "retract", "cut", "fade")
                 and x["hold"] == "still" and x.get("enter") == "draw"]
        self.assertTrue(rules)


@unittest.skipUnless(CAN_RENDER, "rendering needs macOS with swiftc")
class Render(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = Path(tempfile.mkdtemp())
        cls.bin = cls.td / "mr"
        r = subprocess.run(["swiftc", "-O", str(ROOT / "scripts" / "motion_render.swift"), "-o", str(cls.bin)],
                           capture_output=True, text=True)
        if r.returncode:
            raise unittest.SkipTest("renderer did not compile: " + r.stderr[-300:])

    def alpha_sum(self, spec, frame):
        sp = self.td / "spec.json"
        sp.write_text(json.dumps(spec))
        out = self.td / f"f{frame}"
        r = subprocess.run([str(self.bin), str(sp), "--png", str(out), "--still", str(frame), "--size", "320x180"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        png = out / f"still_{frame:04d}.png"
        raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(png), "-vf", "alphaextract", "-f", "rawvideo",
                              "-pix_fmt", "gray", "-"], capture_output=True).stdout
        return sum(raw)

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_staggered_exit_renders_and_clears(self):
        L = {"type": "text", "lines": ["ONE TWO THREE"], "font": "Helvetica-Bold", "size": 120, "color": "#ffffff",
             "position": [0.5, 0.5], "align": "center", "mask": True}
        life.apply_exit(L, life.choose("rise", "calm"), 40)
        spec = {"size": [1920, 1080], "fps": 30, "frames": 41, "background": None, "layers": [L]}
        full, mid, end = self.alpha_sum(spec, 5), self.alpha_sum(spec, 30), self.alpha_sum(spec, 40)
        self.assertGreater(full, 0)
        self.assertLess(mid, full)
        self.assertGreater(mid, 0)
        self.assertEqual(end, 0)

    def test_unknown_exit_order_refused(self):
        sp = self.td / "bad.json"
        sp.write_text(json.dumps({"size": [320, 180], "fps": 30, "frames": 2, "layers": [
            {"type": "text", "lines": ["x"], "size": 60, "position": [0.5, 0.5], "exitOrder": "sideways",
             "exitStagger": 1, "animate": {"exitY": [{"f": 0, "v": 0}, {"f": 1, "v": 10}]}}]}))
        r = subprocess.run([str(self.bin), str(sp), "--png", str(self.td / "b"), "--still", "1"], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("exitOrder", r.stderr)


if __name__ == "__main__":
    os.environ.setdefault("FILM_EDITOR_HOME", tempfile.mkdtemp())
    unittest.main()
