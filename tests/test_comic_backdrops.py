#!/usr/bin/env python3
"""Procedural backdrops (scripts/backdrops.py, content "backdrop") and the comic page layout (photo_stack layout
"comic") on generated media only. Backdrop fields, determinism and the readability cap run anywhere with ffmpeg; the
comic geometry, balloons and lifecycle are spec checks; frame renders need macOS with swiftc and skip elsewhere.

    python3 tests/test_comic_backdrops.py
"""
import json
import math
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
import backdrops as bd  # noqa: E402
import motion_kit as mk  # noqa: E402
import motion_lifecycle as life  # noqa: E402

ENV = ModuleEnv.temp_home(prefix="fe-comic-home-",
                          FILM_EDITOR_STORAGE_POLICY=os.environ.get("FILM_EDITOR_STORAGE_POLICY")
                          or str(Path(__file__).resolve().parent / "fixtures" / "storage-policy-tests.json"))
WORK = {}
HAVE_FF = bool(shutil.which("ffmpeg"))
CAN_RENDER = platform.system() == "Darwin" and bool(shutil.which("swiftc")) and HAVE_FF
needs_ff = unittest.skipUnless(HAVE_FF, "needs ffmpeg")
needs_render = unittest.skipUnless(CAN_RENDER, "rendering needs macOS with swiftc and ffmpeg")
PAL = {"ground": "#f4eee2", "ink": "#1f2a33", "muted": "#5b6670", "accent": "#d9822b", "subject": "#c8553d"}
COLOURS = ["0x7a9cc6", "0xc67a7a", "0x7ac68a", "0xc6b47a", "0x9a7ac6", "0x6ab0b0"]


def setUpModule():
    ENV.apply()
    WORK["tmp"] = Path(tempfile.mkdtemp(prefix="fe-comic-work-"))
    WORK["saved_bin"] = os.environ.get("FE_MOTION_BIN")
    if HAVE_FF:
        WORK["imgs"] = []
        for i, c in enumerate(COLOURS):
            p = WORK["tmp"] / f"pic{i}.png"
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                            f"color=c={c}:s=800x600,drawbox=x=300:y=200:w=200:h=260:color=white:t=fill", "-frames:v", "1", str(p)],
                           check=True)
            WORK["imgs"].append(str(p))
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


def rgb_frames(path, w, h):
    """All frames of an image, a clip or a 1-based JPEG sequence directory as rgb24 byte strings."""
    src = ["-framerate", "30", "-i", str(Path(path) / "%05d.jpg")] if Path(path).is_dir() else ["-i", str(path)]
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *src, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                       capture_output=True, check=True, timeout=120)
    n = w * h * 3
    return [r.stdout[i:i + n] for i in range(0, len(r.stdout) - n + 1, n)]


def px(data, w, x, y):
    o = (int(y) * w + int(x)) * 3
    return tuple(data[o:o + 3])


def hexc(c):
    return "#" + "".join(f"{v:02x}" for v in c)


_n = [0]


def build(comp, content, family="clean-editorial", size=(1280, 720), style_edit=None):
    _n[0] += 1
    d = WORK["tmp"] / "b" / f"{comp}{_n[0]}"
    d.mkdir(parents=True, exist_ok=True)
    st = mk.make_style(family, 0, "film")
    if style_edit:
        style_edit(st)
    p = d / "style.json"
    p.write_text(json.dumps(st))
    k = mk.build(comp, mk.load_style(p), content, size, 30, d)
    spec = k.spec()
    (d / "spec.json").write_text(json.dumps(spec))
    return k, spec, d


def comic_content(n, **kw):
    items = [{"image": WORK["imgs"][i]} for i in range(n)]
    return dict({"layout": "comic", "images": items}, **kw)


# ====================================================================== backdrops
@needs_ff
class Backdrops(unittest.TestCase):
    def render(self, kind, seed, out, seconds=1.0, size=(320, 180), **kw):
        return bd.render(kind, seed, size, seconds, 30, WORK["tmp"] / out, PAL, **kw)

    def test_same_seed_same_frames_and_another_seed_differs(self):
        for kind in bd.KINDS:
            with self.subTest(kind=kind):
                self.render(kind, 5, f"{kind}-a", seconds=0.4)
                self.render(kind, 5, f"{kind}-b", seconds=0.4)
                self.render(kind, 6, f"{kind}-c", seconds=0.4)
                a, b, c = (rgb_frames(WORK["tmp"] / f"{kind}-{x}", 320, 180) for x in "abc")
                self.assertEqual(len(a), 12)
                self.assertEqual(a, b)                                  # deterministic, frame for frame
                self.assertNotEqual(a, c)

    def test_it_moves_unless_speed_is_zero(self):
        for kind in bd.KINDS:
            with self.subTest(kind=kind):
                self.render(kind, 2, f"{kind}-mv.mp4", seconds=2.0)
                fr = rgb_frames(WORK["tmp"] / f"{kind}-mv.mp4", 320, 180)
                self.assertEqual(len(fr), 60)
                diff = sum(abs(x - y) for x, y in zip(fr[0], fr[-1])) / len(fr[0])
                self.assertGreater(diff, 0.3)
        self.render("gradient", 2, "still-0.mp4", seconds=1.0, speed=0)
        fr = rgb_frames(WORK["tmp"] / "still-0.mp4", 320, 180)
        self.assertLess(sum(abs(x - y) for x, y in zip(fr[0], fr[-1])) / len(fr[0]), 0.5)

    def test_type_keeps_its_contrast_on_every_colour(self):
        rec = self.render("stripes", 3, "stripes-full.png", size=(480, 270), amount=1.0)
        self.assertIn("capped", rec)
        self.assertLess(rec["amount"], 1.0)
        self.assertGreaterEqual(rec["contrast"][PAL["ink"]], 4.5)
        self.assertGreaterEqual(rec["contrast"][PAL["muted"]], 3.0)
        d = rgb_frames(WORK["tmp"] / "stripes-full.png", 480, 270)[0]
        worst = min(bd.contrast(PAL["ink"], hexc(px(d, 480, x, y))) for x in range(0, 480, 3) for y in range(0, 270, 3))
        self.assertGreater(worst, 4.4)                                  # measured on the rendered pixels
        tinted = sum(1 for x in range(0, 480, 3) for y in range(0, 270, 3) if px(d, 480, x, y) != px(d, 480, 0, 0))
        self.assertGreater(tinted, 500)                                 # ... and there is a pattern to read
        # a dark ink on a light ground with a light tint keeps the amount it asked for
        ok = bd.safe_amount("#f4eee2", "#e9d9b0", [("#111111", 4.5)], 0.5)
        self.assertEqual(ok, 0.5)
        with self.assertRaises(bd.BackdropError):
            bd.safe_amount("#777777", "#000000", [("#808080", 4.5)], 0.3)   # unreadable before any pattern

    def test_sunburst_has_its_rays_and_grid_its_pitch(self):
        rec = self.render("sunburst", 4, "sun.png", size=(640, 360))
        d = rgb_frames(WORK["tmp"] / "sun.png", 640, 360)[0]
        cx, cy = rec["params"]["cx"] * 640, rec["params"]["cy"] * 360
        ring = [sum(px(d, 640, cx + 120 * math.cos(2 * math.pi * i / 720), cy + 120 * math.sin(2 * math.pi * i / 720))) for i in range(720)]
        mid = (max(ring) + min(ring)) / 2
        changes = sum(1 for a, b in zip(ring, ring[1:] + ring[:1]) if (a > mid) != (b > mid))
        self.assertEqual(changes, 2 * rec["params"]["rays"])
        rec = self.render("grid", 4, "grid.png", size=(640, 360))
        d = rgb_frames(WORK["tmp"] / "grid.png", 640, 360)[0]
        row = [sum(px(d, 640, x, 7)) for x in range(640)]
        g = max(row)
        lines = [x for x in range(1, 640) if row[x] < g - 30 and row[x - 1] >= g - 30]
        gaps = [b - a for a, b in zip(lines, lines[1:])]
        self.assertTrue(gaps)
        self.assertAlmostEqual(sum(gaps) / len(gaps), rec["params"]["pitch_px"], delta=1.5)

    def test_refusals_and_cli(self):
        with self.assertRaises(bd.BackdropError):
            bd.params_for("plasma", 1, 100, 100)
        with self.assertRaises(bd.BackdropError):
            self.render("grid", 1, "x.png", amount=1.5)
        out = WORK["tmp"] / "plate.mov"
        self.assertEqual(bd.main(["render", "--kind", "blobs", "--seed", "9", "--size", "320x180", "--seconds", "0.5", str(out)]), 0)
        r = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(out)],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.strip(), "15")
        with self.assertRaises(SystemExit):
            bd.main(["render", "--kind", "nope", str(out)])


# ====================================================================== kit: backdrop under a graphic
@needs_ff
class KitBackdrop(unittest.TestCase):
    def test_title_on_a_backdrop(self):
        k, spec, d = build("title", {"text": "A short title", "bg": "ground", "backdrop": {"kind": "blobs", "seed": 3}})
        L = spec["layers"][0]
        self.assertEqual(L["id"], "backdrop")
        self.assertEqual(L["frameCount"], spec["frames"])
        self.assertEqual(L["z"], 0)
        self.assertEqual(len(list((d / "backdrop").glob("*.jpg"))), spec["frames"])
        rec = json.loads((d / "backdrop" / "backdrop.json").read_text())
        self.assertEqual(rec["seed"], 3)
        self.assertTrue(all(v >= 3.0 for v in rec["contrast"].values()))
        self.assertGreaterEqual(rec["contrast"][k.ink], 4.5)
        self.assertNotIn("paper", [x["id"] for x in spec["layers"]])     # the backdrop replaces the paper ground
        self.assertEqual(k.meta["backdrop"]["kind"], "blobs")

    def test_the_seed_defaults_to_the_style_and_index(self):
        k1, _, _ = build("chapter", {"title": "One", "backdrop": "grid", "index": 0})
        k2, _, _ = build("chapter", {"title": "Two", "backdrop": "grid", "index": 1})
        self.assertEqual(k2.meta["backdrop"]["seed"], k1.meta["backdrop"]["seed"] + 1)

    def test_refusals(self):
        for comp, ct in (("route_map", {"places": [{"name": "A", "lon": 0, "lat": 0}, {"name": "B", "lon": 5, "lat": 5}]}),
                         ("lower_third", {"name": "Someone"})):
            with self.subTest(comp=comp), self.assertRaises(mk.KitError):
                build(comp, dict(ct, backdrop="grid"))
        for bad in ({"kind": "grid", "colour": "red"}, {"kind": "plasma"}, {"seed": 2}, 7, {"kind": "grid", "seed": "x"}):
            with self.subTest(bad=bad), self.assertRaises(mk.KitError):
                build("chapter", {"title": "One", "backdrop": bad})

    @needs_render
    def test_render_moves_behind_still_type(self):
        k, spec, d = build("chapter", {"title": "Part two", "backdrop": {"kind": "stripes", "seed": 1, "speed": 2}})
        a = rgb_frames(mk.render_still(d, "spec.json", 40, (1280, 720), d / "s"), 1280, 720)[0]
        b = rgb_frames(mk.render_still(d, "spec.json", 80, (1280, 720), d / "s"), 1280, 720)[0]
        corner = [(x, y) for x in range(20, 200, 7) for y in range(20, 120, 7)]
        moved = sum(1 for x, y in corner if px(a, 1280, x, y) != px(b, 1280, x, y))
        self.assertGreater(moved, len(corner) // 4)


# ====================================================================== comic page
@needs_ff
class Comic(unittest.TestCase):
    def test_panels_tile_the_safe_frame_in_reading_order(self):
        for vertical in (False, True):
            for n in range(2, 7):
                with self.subTest(vertical=vertical, n=n):
                    size = (1080, 1920) if vertical else (1920, 1080)
                    k = mk.K(mk.make_style("clean-editorial", 0, "film"), *size)
                    cells = mk.comic_cells(k, n, 26)
                    self.assertEqual(len(cells), n)
                    for x, y, w, h in cells:
                        self.assertGreaterEqual(x / k.wu, 0.05)
                        self.assertLessEqual((x + w) / k.wu, 0.95 + 1e-9)
                        self.assertGreaterEqual(y / k.hu, 0.05)
                        self.assertLessEqual((y + h) / k.hu, 0.95 + 1e-9)
                    for i, a in enumerate(cells):
                        for b in cells[i + 1:]:
                            gx = max(b[0] - (a[0] + a[2]), a[0] - (b[0] + b[2]))
                            gy = max(b[1] - (a[1] + a[3]), a[1] - (b[1] + b[3]))
                            self.assertGreaterEqual(max(gx, gy), 26 - 1e-6)      # never overlapping, a gutter apart
                    order = sorted(range(n), key=lambda i: (round(cells[i][1]), cells[i][0]))
                    self.assertEqual(order, list(range(n)))                    # left to right, then down
                    if vertical:
                        self.assertLessEqual(max(sum(1 for c in cells if abs(c[1] - r[1]) < 1) for r in cells), 2)

    def test_lettering_stays_inside_its_panel_and_points_at_the_speaker(self):
        ct = comic_content(4)
        ct["images"][0]["caption"] = "Meanwhile, at the harbour"
        ct["images"][1]["balloon"] = {"text": "Is that our boat?", "at": [0.2, 0.8]}
        ct["images"][2]["sfx"] = "Splash!"
        ct["images"][3].update(caption="Later", balloon={"text": "Told you.", "at": [0.75, 0.8]})
        k, spec, _ = build("photo_stack", ct)
        page = k.meta["comic"]
        panels = page["panels"]
        self.assertEqual(len(panels), 4)

        def inside(r, p, tol=1.0):
            return r[0] >= p[0] - tol and r[1] >= p[1] - tol and r[0] + r[2] <= p[0] + p[2] + tol and r[1] + r[3] <= p[1] + p[3] + tol
        for c in page["captions"]:
            self.assertTrue(inside(c["rect"], panels[c["panel"]]), c)
        self.assertEqual(len(page["balloons"]), 2)
        for b in page["balloons"]:
            P = panels[b["panel"]]
            self.assertTrue(inside(b["rect"], P), b)
            bx, by, bw, bh = b["rect"]
            cx, cy = bx + bw / 2, by + bh / 2
            sx, sy = b["speaker"]
            self.assertGreater(((sx - cx) / (bw / 2)) ** 2 + ((sy - cy) / (bh / 2)) ** 2, 1.0)   # the speaker stays visible
            tx, ty = b["tail_tip"]
            self.assertLess(math.hypot(sx - tx, sy - ty), math.hypot(sx - cx, sy - cy))       # the tail points at them
            self.assertGreaterEqual(b["size"], mk.MIN_TEXT)
            self.assertTrue((cx > P[0] + P[2] / 2) == (sx < P[0] + P[2] / 2))                 # on the side away from them
        cap3 = next(c for c in page["captions"] if c["panel"] == 3)
        b3 = next(b for b in page["balloons"] if b["panel"] == 3)
        self.assertGreaterEqual(b3["rect"][1], cap3["rect"][1] + cap3["rect"][3])            # below the caption
        s = page["sfx"][0]
        self.assertTrue(panels[2][0] < s["center"][0] < panels[2][0] + panels[2][2])
        # panels arrive one per beat; everything leaves by the end
        starts = [next(kk["f"] for kk in L["animate"]["opacity"] if kk["v"] == 1) for L in spec["layers"] if L["id"].startswith("panel")]
        self.assertEqual(starts, sorted(starts))
        self.assertEqual(len(set(starts)), 4)
        self.assertEqual(life.audit(spec), [])                         # every word readable long enough, all gone by the end
        self.assertEqual(k.meta["treatment"]["layout"], "comic")

    def test_refusals(self):
        with self.assertRaises(mk.KitError):
            build("photo_stack", comic_content(2, gutter=80))
        with self.assertRaises(mk.KitError):
            build("photo_stack", dict(comic_content(6), images=[{"image": WORK["imgs"][0]}] * 7))
        long = comic_content(6)
        long["images"][0]["balloon"] = {"text": " ".join(["word"] * 60), "at": [0.2, 0.8]}
        with self.assertRaisesRegex(mk.KitError, "do not fit"):
            build("photo_stack", long, size=(1080, 1920))
        bad = comic_content(2)
        bad["images"][0]["balloon"] = {"text": "Hi", "at": [1.4, 0.2]}
        with self.assertRaises(mk.KitError):
            build("photo_stack", bad)
        hidden = comic_content(6)
        hidden["images"][0]["balloon"] = {"text": "Who goes there in the night?", "at": [0.5, 0.1]}
        with self.assertRaisesRegex(mk.KitError, "cover its speaker"):
            build("photo_stack", hidden, size=(1080, 1920))

    def test_a_comic_page_on_a_halftone_backdrop(self):
        k, spec, _ = build("photo_stack", comic_content(3, backdrop={"kind": "halftone", "seed": 2}))
        self.assertEqual(spec["layers"][0]["id"], "backdrop")
        self.assertEqual(k.meta["backdrop"]["kind"], "halftone")

    @needs_render
    def test_render_gutters_rules_and_balloon(self):
        ct = comic_content(3)
        ct["images"][1]["balloon"] = {"text": "Over here!", "at": [0.2, 0.8]}
        k, spec, d = build("photo_stack", ct, size=(1280, 720))
        f = int(spec["frames"] * 0.7)
        img = rgb_frames(mk.render_still(d, "spec.json", f, (1280, 720), d / "s"), 1280, 720)[0]
        u = 720 / 1080
        P = k.meta["comic"]["panels"]
        ground = px(img, 1280, 10, 360)
        gx = (P[0][0] + P[0][2] + P[1][0]) / 2 * u                    # the middle of the gutter between panels 0 and 1
        self.assertLess(sum(abs(a - b) for a, b in zip(px(img, 1280, gx, 360), ground)), 30)
        rule = px(img, 1280, (P[0][0] + 2) * u, (P[0][1] + P[0][3] / 2) * u)
        self.assertLess(sum(rule), 200)                                  # the panel's ink rule
        b = k.meta["comic"]["balloons"][0]
        bx, by, bw, bh = (v * u for v in b["rect"])
        inner = px(img, 1280, bx + bw * 0.12, by + bh / 2)               # inside the ellipse, left of the lettering
        self.assertGreater(min(inner), 230)


if __name__ == "__main__":
    unittest.main(verbosity=1)
