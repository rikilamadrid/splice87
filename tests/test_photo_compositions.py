#!/usr/bin/env python3
"""Photo compositions and photo lifecycles: the editorial, split, scrapbook and polaroid-row layouts of photo_stack,
entrance-matched photo exits and their order, subject focus kept in every crop, and the photo treatment variety check.
Specs are built with generated images (ffmpeg); the render check needs macOS with swiftc and skips elsewhere.

    python3 tests/test_photo_compositions.py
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
import motion_kit as mk  # noqa: E402
import motion_lifecycle as life  # noqa: E402

HAS_FFMPEG = bool(shutil.which("ffmpeg"))
CAN_RENDER = platform.system() == "Darwin" and bool(shutil.which("swiftc")) and HAS_FFMPEG
SIZES = ((1920, 1080), (1080, 1920))
FOCUS = [0.62, 0.2, 0.2, 0.3]                          # the generated images carry a red block here
TD = {}


def setUpModule():
    TD["dir"] = Path(tempfile.mkdtemp(prefix="fe-photo-comp-"))
    os.environ.setdefault("FILM_EDITOR_HOME", str(TD["dir"] / "home"))
    if not HAS_FFMPEG:
        return
    for name, (w, h) in {"a": (1200, 800), "b": (800, 1200), "c": (1000, 750), "d": (900, 900), "e": (1200, 700)}.items():
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"gradients=s={w}x{h}:seed=3",
                        "-vf", "drawbox=x=iw*0.62:y=ih*0.2:w=iw*0.2:h=ih*0.3:c=0xff2050:t=fill", "-frames:v", "1",
                        str(TD["dir"] / f"{name}.jpg")], check=True, capture_output=True)


def tearDownModule():
    shutil.rmtree(TD["dir"], ignore_errors=True)


def item(name, caption=None):
    it = {"image": str(TD["dir"] / f"{name}.jpg"), "focus": FOCUS}
    if caption:
        it["caption"] = caption
    return it


def content(layout):
    return {"editorial": {"images": [item("a"), item("b"), item("c")], "caption": "Lisbon, spring 1998"},
            "split": {"images": [item("a", "1998"), item("e", "2024")]},
            "scrapbook": {"images": [item("a"), item("b"), item("c"), item("d")], "note": "the summer we stayed"},
            "polaroid-row": {"images": [item("a", "the kitchen"), item("b", "the dog"), item("d", "Sunday")]},
            "comic": {"images": [item("a", "Meanwhile"), dict(item("b"), balloon={"text": "Look!", "at": [0.3, 0.8]}),
                                 dict(item("c"), sfx="Pop!"), item("d")]}}[layout]


def build(layout, size=(1920, 1080), family="travel-journal", **extra):
    k = mk.build("photo_stack", mk.make_style(family, 1), dict(content(layout), layout=layout, **extra), size, 30,
                 tempfile.mkdtemp(dir=TD["dir"]))
    return k, k.spec()


def photos(spec):
    return [L for L in spec["layers"] if L["type"] == "photo"]


def visible(aspect, w, h, pt, push):
    """The image fraction a cover crop shows at the end of the push, as the renderer computes it."""
    s = 1 + push
    cell = w / h
    vw, vh = min(1, cell / aspect) / s, min(1, aspect / cell) / s
    x0, y0 = (1 - vw) * pt[0], (1 - vh) * pt[1]
    return x0, y0, x0 + vw, y0 + vh


class FitFocus(unittest.TestCase):
    def test_box_is_never_cropped(self):
        for aspect in (0.6, 1.0, 1.5, 2.2):
            for (w, h) in ((400, 300), (300, 600), (800, 200)):
                for box in ([0.7, 0.1, 0.25, 0.3], [0.0, 0.6, 0.5, 0.4], [0.3, 0.3, 0.6, 0.6]):
                    for push in (0.0, 0.04, 0.2):
                        w2, h2, pt, p2 = mk.fit_focus(aspect, w, h, box, push)
                        self.assertLessEqual(w2, w + 1e-6)
                        self.assertLessEqual(h2, h + 1e-6)
                        x0, y0, x1, y1 = visible(aspect, w2, h2, pt, p2)
                        with self.subTest(aspect=aspect, cell=(w, h), box=box, push=push):
                            self.assertLessEqual(x0, box[0] + 1e-6)
                            self.assertLessEqual(y0, box[1] + 1e-6)
                            self.assertGreaterEqual(x1, box[0] + box[2] - 1e-6)
                            self.assertGreaterEqual(y1, box[1] + box[3] - 1e-6)

    def test_point_and_none_pass_through(self):
        self.assertEqual(mk.fit_focus(1.5, 400, 300, None)[:3], (400, 300, None))
        self.assertEqual(mk.fit_focus(1.5, 400, 300, [0.2, 0.8])[2], [0.2, 0.8])
        with self.assertRaises(mk.KitError):
            mk.fit_focus(1.5, 400, 300, [0.1, 0.2, 0.3])


class PhotoLifecycle(unittest.TestCase):
    def test_exits_answer_entrances(self):
        self.assertEqual(life.choose_photo("drop", "calm")["exit"], "lift-away")
        self.assertEqual(life.choose_photo("drop", "energetic")["exit"], "fall")
        self.assertEqual(life.choose_photo("slide", "neutral")["exit"], "slide-back")
        self.assertEqual(life.choose_photo("slide", "energetic")["exit"], "slide-through")
        self.assertEqual(life.choose_photo("develop", "calm")["exit"], "fade-to-paper")
        self.assertEqual(life.choose_photo("tape", "calm")["exit"], "peel")
        self.assertEqual(life.choose_photo("tape", "nostalgic")["exit"], "fade")
        for tone in life.TONES:
            for i in range(6):
                self.assertNotEqual(life.choose_photo("drop", tone, i)["exit"], "cut", tone)
        self.assertEqual(life.choose_photo("drop", "calm", prefer="cut")["exit"], "cut")
        with self.assertRaises(life.LifecycleError):
            life.choose_photo("drop", "calm", prefer="explode")

    @unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
    def test_stack_exit_order_and_focus_last(self):
        imgs = [str(TD["dir"] / f"{n}.jpg") for n in "abcd"]
        for tone, rel in (("calm", "mirror"), ("energetic", "pass-through")):
            k = mk.build("photo_stack", mk.make_style("archive-desk", 2), {"images": imgs, "layout": "grid", "tone": tone, "focus": 1},
                         (1920, 1080), 30, tempfile.mkdtemp(dir=TD["dir"]))
            s = k.spec()
            rec = [g for g in k.meta["lifecycle"] if g.get("kind") == "photo"][0]
            self.assertEqual(rec["relation"], rel)
            ids = [x["id"] for x in rec["layers"]]
            self.assertTrue(ids[-1].startswith("focus"), ids)
            cards = [x for x in ids if x.startswith("card")]
            arrival = sorted(cards, key=lambda c: int(c[4:]))
            self.assertEqual(cards, arrival[::-1] if rel == "mirror" else arrival)
            by_id = {L["id"]: L for L in s["layers"]}
            gone = [life._gone_frame(by_id[i]) for i in ids]
            self.assertEqual(gone, sorted(gone))
            self.assertLessEqual(gone[-1], s["frames"] - 1)
            self.assertEqual(life.audit(s), [])

    @unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
    def test_legacy_and_photo_card_exit(self):
        k = mk.build("photo_card", mk.make_style("archive-desk", 2), {"image": str(TD["dir"] / "a.jpg"), "from": "tape", "tone": "calm"},
                     (1920, 1080), 30, tempfile.mkdtemp(dir=TD["dir"]))
        s = k.spec()
        self.assertEqual(k.meta["treatment"]["exit"], "peel")
        tape = [L for L in s["layers"] if L["id"].startswith("tape")][0]
        card = photos(s)[0]
        self.assertLess(life._gone_frame(tape), life._gone_frame(card))     # the tape comes off first
        self.assertEqual(life.audit(s), [])
        k = mk.build("photo_card", mk.make_style("archive-desk", 2), {"image": str(TD["dir"] / "a.jpg"), "exit": "legacy"},
                     (1920, 1080), 30, tempfile.mkdtemp(dir=TD["dir"]))
        self.assertEqual(k.meta["treatment"]["exit"], "fade")


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
class Compositions(unittest.TestCase):
    def test_every_layout_builds_and_audits_in_both_orientations(self):
        for layout in mk.COMPOSITIONS:
            for size in SIZES:
                for tone in ("calm", "energetic", "nostalgic"):
                    with self.subTest(layout=layout, size=size, tone=tone):
                        k, s = build(layout, size, tone=tone)
                        self.assertEqual(life.audit(s), [])
                        cards = photos(s)
                        self.assertEqual(len(cards), len(content(layout)["images"]))
                        for L in cards:
                            gone = life._gone_frame(L)
                            self.assertIsNotNone(gone, L["id"])
                            self.assertLessEqual(gone, s["frames"] - 1, L["id"])
                            x, y, w, h = L["rect"]
                            self.assertTrue(-0.01 <= x and x + w <= 1.01 and -0.01 <= y and y + h <= 1.01, (layout, size, L["rect"]))
                        t = k.meta["treatment"]
                        self.assertEqual(t["layout"], layout)
                        self.assertTrue(all(t[x] for x in ("entrance", "exit", "border", "background")))

    def test_layouts_are_distinct(self):
        seen = {}
        for layout in mk.COMPOSITIONS:
            k, s = build(layout)
            seen[layout] = k.meta["treatment"]
        self.assertEqual(seen["editorial"]["border"], "none")
        self.assertEqual(seen["editorial"]["background"], "flat")
        self.assertEqual(len({(t["entrance"], t["border"]) for t in seen.values()}), len(seen))
        self.assertEqual(life.photo_variety(list(seen.values())), [])

    def test_crops_keep_the_focus_box(self):
        for layout in ("editorial", "split", "polaroid-row"):
            for size in SIZES:
                _, s = build(layout, size)
                for L in photos(s):
                    W, H = size
                    b, bb = L["border"], L["borderBottom"]
                    unit = min(W, H) / 1080
                    win_w = L["rect"][2] * W / unit - 2 * b
                    win_h = L["rect"][3] * H / unit - b - bb
                    img = {"a": 1.5, "b": 2 / 3, "c": 4 / 3, "d": 1.0, "e": 12 / 7}[Path(L["image"]).name.split("-")[1][0]]
                    push = max([k["v"] for k in L["animate"].get("scale", [])] or [1.0]) - 1
                    x0, y0, x1, y1 = visible(img, win_w, win_h, L["focus"], push)
                    with self.subTest(layout=layout, size=size, card=L["id"]):
                        self.assertLessEqual(x0, FOCUS[0] + 0.01)
                        self.assertLessEqual(y0, FOCUS[1] + 0.01)
                        self.assertGreaterEqual(x1, FOCUS[0] + FOCUS[2] - 0.01)
                        self.assertGreaterEqual(y1, FOCUS[1] + FOCUS[3] - 0.01)

    def test_scrapbook_never_covers_a_subject(self):
        for size in SIZES:
            k, s = build("scrapbook", size)
            self.assertFalse([w for w in k.warnings if "covered" in w], k.warnings)
            tapes = [L for L in s["layers"] if L["id"].startswith("tape")]
            self.assertEqual(len(tapes), 4)
            self.assertTrue(all(life._gone_frame(L) is not None for L in tapes))
            self.assertTrue([L for L in s["layers"] if L["id"].startswith("note")])

    def test_counts_refused(self):
        with self.assertRaises(mk.KitError):
            mk.build("photo_stack", mk.make_style("travel-journal", 1), {"images": [item("a")] * 3, "layout": "split"},
                     (1920, 1080), 30, tempfile.mkdtemp(dir=TD["dir"]))


@unittest.skipUnless(HAS_FFMPEG, "needs ffmpeg")
class ReviewRegressions(unittest.TestCase):
    def test_swing_exit_without_a_pivot_falls_back(self):
        st = mk.make_style("archive-desk", 2)
        for comp, ct in (("photo_card", {"image": str(TD["dir"] / "a.jpg"), "from": "drop"}),
                         ("photo_stack", dict(content("scrapbook"), layout="scrapbook")),
                         ("photo_stack", dict(content("editorial"), layout="editorial"))):
            for ex in ("swing-back", "swing-out"):
                with self.subTest(comp=comp, layout=ct.get("layout"), exit=ex):
                    k = mk.build(comp, st, dict(ct, photo_exit=ex), (1920, 1080), 30, tempfile.mkdtemp(dir=TD["dir"]))
                    s = k.spec()
                    rec = [g for g in k.meta["lifecycle"] if g.get("kind") == "photo"][0]
                    self.assertTrue(rec.get("fallbacks"))
                    self.assertFalse([x for x in rec["layers"] if x["exit"].startswith("swing")])
                    self.assertEqual(life.audit(s), [])
        k = mk.build("photo_stack", st, {"images": [str(TD["dir"] / f"{n}.jpg") for n in "abc"], "layout": "fan", "photo_exit": "swing-back"},
                     (1920, 1080), 30, tempfile.mkdtemp(dir=TD["dir"]))
        self.assertEqual(k.meta["photo_exit"], ["swing-back"])
        with self.assertRaises(life.LifecycleError):
            life.apply_photo_exit({"animate": {}}, life.choose_photo("swing", prefer="swing-out"), 30,
                                  {"cx": 0, "cy": 0, "w": 10, "h": 10, "wu": 100, "hu": 100})

    def test_short_photo_card_caption_never_overruns(self):
        st = mk.make_style("clean-editorial", 0)            # captions sit under the card in this family
        k = mk.build("photo_card", st, {"image": str(TD["dir"] / "a.jpg"), "caption": "the harbour", "hold_s": 0.5},
                     (1920, 1080), 30, tempfile.mkdtemp(dir=TD["dir"]))
        s = k.spec()
        caps = [L for L in s["layers"] if L["id"].startswith("caption")]
        self.assertTrue(caps)
        self.assertLessEqual(life._gone_frame(caps[0]), s["frames"])
        self.assertFalse([x for x in life.audit(s) if x["kind"] == "overrun"])

    def test_full_frame_focus_box_never_pushes_negative(self):
        for box in ([0.0, 0.0, 1.0, 1.0], [0.0, 0.002, 0.998, 0.997]):
            w, h, pt, push = mk.fit_focus(1.5, 400, 300, box, 0.06)
            self.assertGreaterEqual(push, 0.0)
            x0, y0, x1, y1 = visible(1.5, w, h, pt, push)
            self.assertTrue(x0 <= box[0] + 1e-3 and y0 <= box[1] + 1e-3 and x1 >= box[0] + box[2] - 1e-3 and y1 >= box[1] + box[3] - 1e-3)

    def test_older_layouts_convert_focus_boxes(self):
        st = mk.make_style("archive-desk", 2)
        imgs = [item(n) for n in "abc"]
        for layout in ("pile", "grid", "fan", "strip"):
            k = mk.build("photo_stack", st, {"images": imgs, "layout": layout, "focus": 0}, (1920, 1080), 30, tempfile.mkdtemp(dir=TD["dir"]))
            for L in photos(k.spec()):
                with self.subTest(layout=layout, card=L["id"]):
                    self.assertEqual(len(L["focus"]), 2)
                    self.assertNotEqual(L["focus"], FOCUS[:2])      # an anchor, not the box's corner
        k = mk.build("photo_card", st, {"image": str(TD["dir"] / "a.jpg"), "focus": FOCUS}, (1920, 1080), 30, tempfile.mkdtemp(dir=TD["dir"]))
        self.assertEqual(len(photos(k.spec())[0]["focus"]), 2)


class Variety(unittest.TestCase):
    def t(self, layout, entrance="drop", exit_="lift-away", bg="paper"):
        return {"component": "photo_stack", "layout": layout, "entrance": entrance, "exit": exit_, "border": "print", "background": bg}

    def test_monotony_and_consecutive(self):
        slideshow = [dict(self.t("pile"), id=f"g{i}") for i in range(5)]
        kinds = [x["kind"] for x in life.photo_variety(slideshow)]
        self.assertIn("repeated-treatment", kinds)
        self.assertEqual(kinds.count("consecutive-treatment"), 4)
        varied = [self.t("pile"), self.t("editorial", "fade-up+scale", "recede+sink", "flat"), self.t("pile"),
                  self.t("split", "slide", "slide-back"), self.t("polaroid-row", "develop", "fade-to-paper")]
        self.assertEqual(life.photo_variety(varied), [])
        two = [self.t("pile"), self.t("grid"), self.t("pile"), self.t("fan"), self.t("pile")]
        self.assertEqual([x["kind"] for x in life.photo_variety(two)], ["repeated-treatment"])   # 3 of 5 > 40 %

    def test_cli_reads_lists_and_manifests(self):
        d = Path(tempfile.mkdtemp(dir=TD["dir"]))
        (d / "list.json").write_text(json.dumps({"photos": [self.t("pile")] * 3}))
        (d / "m").mkdir()
        (d / "m" / "manifest.json").write_text(json.dumps({"name": "x_v01", "treatment": self.t("split")}))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(life.main(["variety", "--photos", str(d / "list.json"), str(d / "m" / "manifest.json")]), 2)
            self.assertEqual(life.main(["variety", "--photos", str(d / "m" / "manifest.json")]), 0)
        self.assertIn("repeated-treatment", out.getvalue())


@unittest.skipUnless(CAN_RENDER, "rendering needs macOS with swiftc and ffmpeg")
class Render(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bin = TD["dir"] / "mr"
        r = subprocess.run(["swiftc", "-O", str(ROOT / "scripts" / "motion_render.swift"), "-o", str(cls.bin)], capture_output=True, text=True)
        if r.returncode:
            raise unittest.SkipTest("renderer did not compile: " + r.stderr[-300:])

    def alpha(self, spec_path, frame, size):
        out = spec_path.parent / f"f{frame}"
        r = subprocess.run([str(self.bin), str(spec_path), "--png", str(out), "--still", str(frame), "--size", size], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(out / f"still_{frame:04d}.png"), "-vf", "alphaextract", "-f", "rawvideo",
                              "-pix_fmt", "gray", "-"], capture_output=True).stdout
        return sum(raw)

    def test_layouts_render_and_clear_on_the_last_frame(self):
        for layout, size in (("polaroid-row", (1920, 1080)), ("editorial", (1080, 1920)), ("scrapbook", (1920, 1080))):
            with self.subTest(layout=layout):
                k, s = build(layout, size, bg="transparent")
                sp = k.out / "spec.json"
                sp.write_text(json.dumps(s))
                chk = subprocess.run([str(self.bin), str(sp), "--check", "--strict", "--size", f"{size[0] // 4}x{size[1] // 4}"],
                                     capture_output=True, text=True)
                self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)
                small = f"{size[0] // 6}x{size[1] // 6}"
                self.assertGreater(self.alpha(sp, int(s["frames"] * 0.6), small), 0)
                self.assertEqual(self.alpha(sp, s["frames"] - 1, small), 0)


if __name__ == "__main__":
    unittest.main(verbosity=1)
