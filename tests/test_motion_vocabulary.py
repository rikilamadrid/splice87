#!/usr/bin/env python3
"""Behaviour tests for the motion vocabulary in scripts/motion_render.swift.

macOS only (needs swiftc and ffmpeg); exits 0 with a note elsewhere. The renderer is compiled once into a temporary
folder, then every case renders a small still (480x270 or 270x480) and reads the pixels back through ffmpeg
(rawvideo). Fixtures (a GeoJSON square, small PNGs) are generated in the temporary folder.

    python3 tests/test_motion_vocabulary.py
"""
import json
import math
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "scripts" / "motion_render.swift"

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fe_testkit import main_testcase  # noqa: E402

TMP = BIN = FIX = None          # set by main(); nothing runs at import (python3 -m unittest discover imports every module)
failures = []


def check(name, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok or not detail else f"   [{detail}]"))
    if not ok:
        failures.append(name)
    return bool(ok)


def sh(*cmd, **kw):
    return subprocess.run([str(c) for c in cmd], capture_output=True, **kw)


def setup():
    """Compile the renderer and generate fixtures in a temporary folder; False when this machine cannot run the suite."""
    global TMP, BIN, FIX
    if sys.platform != "darwin" or not shutil.which("swiftc") or not shutil.which("ffmpeg"):
        print("SKIP  motion vocabulary tests need macOS with swiftc and ffmpeg")
        return False
    TMP = Path(tempfile.mkdtemp(prefix="motion-vocab-"))
    BIN = TMP / "motion_render"
    t0 = time.time()
    p = sh("swiftc", "-O", "-o", BIN, SRC, text=True)
    if p.returncode != 0:
        print(p.stderr)
        raise RuntimeError("could not compile scripts/motion_render.swift")
    print(f"built renderer in {time.time() - t0:.0f}s")
    FIX = TMP / "fixtures"
    FIX.mkdir()
    (FIX / "square.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"ADMIN": "A"}, "geometry": {"type": "Polygon", "coordinates": [[[-20, -10], [20, -10], [20, 15], [-20, 15], [-20, -10]]]}},
        {"type": "Feature", "properties": {"ADMIN": "B"}, "geometry": {"type": "Polygon", "coordinates": [[[25, 0], [45, 0], [45, 20], [25, 20], [25, 0]]]}}]}))
    for name, c in (("red.png", "red"), ("blue.png", "0x2040ff")):
        r = sh("ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={c}:s=64x64", "-frames:v", "1", FIX / name, text=True)
        assert r.returncode == 0, r.stderr
    r = sh("ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x120", "-frames:v", "1", FIX / "test.png", text=True)
    assert r.returncode == 0, r.stderr
    return True


# ---- helpers ----
class Img:
    def __init__(self, w, h, data):
        self.w, self.h, self.d = w, h, data

    def px(self, x, y):
        i = (int(y) * self.w + int(x)) * 4
        return tuple(self.d[i:i + 4])

    def alpha(self, x, y):
        return self.d[(int(y) * self.w + int(x)) * 4 + 3]

    def where(self, pred):
        out = []
        for y in range(self.h):
            row = y * self.w * 4
            for x in range(self.w):
                i = row + x * 4
                if pred(self.d[i], self.d[i + 1], self.d[i + 2], self.d[i + 3]):
                    out.append((x, y))
        return out

    def bbox(self, pred=lambda r, g, b, a: a > 16):
        pts = self.where(pred)
        if not pts:
            return None
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return (min(xs), min(ys), max(xs), max(ys))

    def count(self, pred=lambda r, g, b, a: a > 16):
        return len(self.where(pred))


def sizeof(s):
    w, h = s.split("x")
    return int(w), int(h)


def spec(layers, size=(480, 270), frames=60, bg=None, **extra):
    d = {"size": list(size), "fps": 30, "frames": frames, "background": bg, "layers": layers}
    d.update(extra)
    return d


def render(sp, frame=0, size="480x270", name="s", extra=()):
    """Render one still; returns an Img (straight RGBA) and the process (for stderr / exit code)."""
    f = FIX / f"{name}.json"      # beside the fixtures, so relative asset names resolve
    f.write_text(json.dumps(sp))
    out = TMP / f"out_{name}"
    shutil.rmtree(out, ignore_errors=True)
    p = sh(BIN, f, "--still", frame, "--png", out, "--size", size, *extra, text=True)
    if p.returncode != 0:
        return None, p
    png = out / f"still_{frame:04d}.png"
    w, h = sizeof(size)
    raw = sh("ffmpeg", "-v", "error", "-i", png, "-f", "rawvideo", "-pix_fmt", "rgba", "-")
    return Img(w, h, raw.stdout), p


def run(sp, *flags, size="480x270", name="r"):
    f = FIX / f"{name}.json"
    f.write_text(json.dumps(sp))
    return sh(BIN, f, "--size", size, *flags, text=True)


def keys(*kv):
    return [{"f": f, "v": v, **({"ease": e[0]} if e else {})} for f, v, *e in kv]


# =============================================================== path
def test_path():
    pth = {"type": "path", "points": [[0.2, 0.5], [0.8, 0.5]], "width": 24, "color": "#ff0000"}
    tip_x = 0.8 * 480
    a, _ = render(spec([{**pth, "animate": {"draw": keys((0, 0))}}]), name="path0")
    check("path draw 0 paints nothing", a.bbox() is None)
    b, _ = render(spec([{**pth, "arrow": "end"}]), name="path1")
    bb = b.bbox()
    check("path draw 1 reaches the end point", bb and abs(bb[2] - tip_x) <= 2 and abs(bb[0] - 0.2 * 480) <= 4, bb)
    plain, _ = render(spec([pth]), name="path1b")

    def thickness(img, x):
        return sum(1 for y in range(img.h) if img.alpha(x, y) > 128)
    check("arrowhead is wider than the stroke just behind the tip", thickness(b, tip_x - 20) >= thickness(plain, tip_x - 20) + 6,
          (thickness(b, tip_x - 20), thickness(plain, tip_x - 20)))
    check("arrowhead sits on the tip, not beyond it", b.bbox()[2] <= tip_x + 2, b.bbox())
    half, _ = render(spec([{**pth, "animate": {"draw": keys((0, 0.5))}}]), name="path_half")
    check("path draw 0.5 stops half way", abs(half.bbox()[2] - 0.5 * 480) <= 5, half.bbox())
    tail, _ = render(spec([{**pth, "animate": {"start": keys((0, 0.5))}}]), name="path_start")
    check("path start trims the tail", abs(tail.bbox()[0] - 0.5 * 480) <= 5, tail.bbox())
    # the head rides the drawn tip: at draw 0.5 it is at the middle
    h2, _ = render(spec([{**pth, "arrow": "end", "animate": {"draw": keys((0, 0.5))}}]), name="path_head")
    check("arrowhead travels with the drawn tip", abs(h2.bbox()[2] - 0.5 * 480) <= 3, h2.bbox())
    # diagonal: head oriented along the tangent (a down-right path puts head pixels lower-right of the stroke)
    diag, _ = render(spec([{"type": "path", "points": [[0.2, 0.2], [0.8, 0.8]], "width": 20, "color": "#00ff00", "arrow": "end"}]), name="path_diag")
    bd = diag.bbox()
    check("diagonal arrow reaches its tip", bd and abs(bd[2] - 0.8 * 480) <= 3 and abs(bd[3] - 0.8 * 270) <= 3, bd)
    # smooth (Catmull-Rom) passes through the control points; a polyline of the same points has corners
    pts = [[0.1, 0.8], [0.3, 0.2], [0.5, 0.8], [0.7, 0.2]]
    sm, _ = render(spec([{"type": "path", "points": pts, "smooth": True, "width": 8, "color": "#ffffff"}]), name="path_smooth")
    check("smooth path passes through its control points", all(sm.alpha(x * 480, y * 270) > 100 for x, y in pts[1:3]))
    # wobble: deterministic, differs from straight, boil re-seeds
    wob = {**pth, "wobble": 6}
    w1, _ = render(spec([wob]), 3, name="wob1")
    w2, _ = render(spec([wob]), 3, name="wob2")
    w3, _ = render(spec([wob]), 40, name="wob3")
    boil = {**wob, "boil": 4}
    b1, _ = render(spec([boil]), 0, name="boil1")
    b2, _ = render(spec([boil]), 8, name="boil2")
    check("wobble is deterministic", w1.d == w2.d)
    check("wobble moves the stroke off a straight line", w1.d != plain.d)
    check("static wobble does not change with the frame", w1.d == w3.d)
    check("boil re-seeds the wobble", b1.d != b2.d)
    dash, _ = render(spec([{**pth, "dash": [20, 20], "cap": "butt"}]), name="path_dash")
    check("dash leaves gaps", dash.count() < plain.count() * 0.8)


# =============================================================== ellipse
def test_ellipse():
    el = {"type": "ellipse", "rect": [0.3, 0.2, 0.4, 0.6], "stroke": "#ffffff", "width": 16}
    counts = []
    for d in (0, 0.25, 0.5, 1):
        img, _ = render(spec([{**el, "animate": {"draw": keys((0, d))}}]), name=f"el{d}")
        counts.append(img.count())
    check("ellipse draw 0 paints nothing", counts[0] == 0)
    check("ellipse draw progresses", counts[0] < counts[1] < counts[2] < counts[3], counts)
    check("ellipse draw 0.5 is about half of the full outline", 0.4 < counts[2] / counts[3] < 0.6, counts)
    # drawn clockwise from 12 o'clock: at 0.25 only the right side (x > centre) is painted
    q, _ = render(spec([{**el, "animate": {"draw": keys((0, 0.2))}}]), name="el_q")
    bq = q.bbox()
    check("ellipse starts at the top and runs clockwise", bq[0] >= 0.5 * 480 - 6 and bq[1] <= 0.2 * 270 + 4, bq)
    ccw, _ = render(spec([{**el, "cw": False, "animate": {"draw": keys((0, 0.2))}}]), name="el_ccw")
    check("cw false runs the other way", ccw.bbox()[2] <= 0.5 * 480 + 6, ccw.bbox())
    full, _ = render(spec([el]), name="el_full")
    over, _ = render(spec([{**el, "overshoot": 0.15}]), name="el_over")
    check("overshoot draws past the start", over.count() > full.count() * 1.08, (over.count(), full.count()))
    wob, _ = render(spec([{**el, "wobble": 3, "overshoot": 0.1}]), name="el_wob")
    check("ellipse wobble differs from clean", wob.d != over.d)
    fill, _ = render(spec([{"type": "ellipse", "rect": [0.3, 0.2, 0.4, 0.6], "fill": "#00ff00"}]), name="el_fill")
    check("ellipse fill", fill.px(240, 135) == (0, 255, 0, 255) and fill.alpha(10, 10) == 0)


# =============================================================== rect
def test_rect():
    r = {"type": "rect", "rect": [0.2, 0.3, 0.4, 0.3], "color": "#ff0000"}
    a, _ = render(spec([r]), name="rect_a")
    check("rect fills", a.px(150, 100) == (255, 0, 0, 255) and a.bbox() == (96, 81, 287, 161), a.bbox())
    rr, _ = render(spec([{**r, "radius": 40}]), name="rect_r")
    check("rect radius rounds the corners", rr.alpha(97, 82) == 0 and rr.alpha(190, 120) == 255)
    out, _ = render(spec([{"type": "rect", "rect": [0.2, 0.3, 0.4, 0.3], "stroke": "#00ff00", "strokeWidth": 20}]), name="rect_o")
    check("rect with stroke and no colour is an outline: edge painted, interior clear",
          out.alpha(96, 120) > 200 and out.px(96, 120)[1] > 200 and out.alpha(96 + 20, 120) == 0)
    both, _ = render(spec([{**r, "stroke": "#00ff00", "strokeWidth": 8}]), name="rect_both")
    check("colour and stroke give a filled, outlined rect", both.px(192, 120)[:3] == (255, 0, 0))
    sk, _ = render(spec([{**r, "skew": 20}]), name="rect_skew")
    check("skew leans the top to the right", sk.bbox()[2] > a.bbox()[2] + 10 and sk.bbox()[0] < a.bbox()[0] - 10, sk.bbox())
    for frm, cond in (("left", lambda b: b[0] <= 97 and b[2] < 200), ("right", lambda b: b[2] >= 286 and b[0] > 190),
                      ("top", lambda b: b[1] <= 82 and b[3] < 125), ("bottom", lambda b: b[3] >= 160 and b[1] > 120),
                      ("center", lambda b: b[0] > 140 and b[2] < 245)):
        img, _ = render(spec([{**r, "revealFrom": frm, "animate": {"reveal": keys((0, 0.5))}}]), name=f"rect_{frm}")
        check(f"rect reveal from {frm}", cond(img.bbox()), img.bbox())


# =============================================================== photo
def test_photo():
    ph = {"type": "photo", "image": "red.png", "rect": [0.3, 0.2, 0.4, 0.6], "border": 30, "borderColor": "#ffffff"}
    a, _ = render(spec([ph], bg="#202020"), name="photo_a")
    # card is x 144..336, y 54..216; border 30 * 0.25 = 7.5 px
    check("photo border shows the print colour", a.px(147, 135)[:3] == (255, 255, 255) and a.px(240, 135)[0] >= 250 and a.px(240, 135)[1] <= 4, (a.px(147, 135), a.px(240, 135)))
    nosh, _ = render(spec([ph]), name="photo_ns")
    sh_, _ = render(spec([{**ph, "shadow": {"blur": 20, "offset": [0, 40], "opacity": 0.8}}]), name="photo_sh")
    below = (240, 216 + 5)
    check("photo shadow falls outside the card", nosh.alpha(*below) == 0 and sh_.alpha(*below) > 30, (nosh.alpha(*below), sh_.alpha(*below)))
    rot, _ = render(spec([{**ph, "rotation": 15}]), name="photo_rot")
    bn, br = nosh.bbox(), rot.bbox()
    check("photo rotation changes the bounding box", (br[2] - br[0]) != (bn[2] - bn[0]) and (br[3] - br[1]) > (bn[3] - bn[1]) + 10, (bn, br))
    # rotation about the centre keeps the centre in place
    check("photo rotates about its centre", abs((br[0] + br[2]) / 2 - (bn[0] + bn[2]) / 2) <= 2 and abs((br[1] + br[3]) / 2 - (bn[1] + bn[3]) / 2) <= 2)
    cap, _ = render(spec([{**ph, "caption": "Hello", "captionColor": "#000000", "captionSize": 40}]), name="photo_cap")
    strip = [(x, y) for x, y in cap.where(lambda r, g, b, al: al > 0 and r < 100 and g < 100 and b < 100)]
    check("photo caption is drawn under the image inside the card", strip and all(y > 200 * 0.0 + 160 for _, y in strip) and all(144 <= x <= 336 and y <= 216 for x, y in strip),
          (len(strip), strip[:2]))
    # card transforms: cardX moves the whole card, cardScale scales it
    cx, _ = render(spec([{**ph, "animate": {"cardX": keys((0, 100))}}]), name="photo_cx")
    check("cardX shifts the card by 100 px at 1080 scale", abs(cx.bbox()[0] - (nosh.bbox()[0] + 25)) <= 1, (cx.bbox(), nosh.bbox()))
    cs, _ = render(spec([{**ph, "animate": {"cardScale": keys((0, 0.5))}}]), name="photo_cs")
    check("cardScale scales about the centre", abs((cs.bbox()[2] - cs.bbox()[0]) - (nosh.bbox()[2] - nosh.bbox()[0]) / 2) <= 2)
    cy, _ = render(spec([{**ph, "animate": {"cardY": keys((0, 40))}}]), name="photo_cy")
    check("cardY is down-positive like every layer y", abs(cy.bbox()[1] - (nosh.bbox()[1] + 10)) <= 1, (cy.bbox(), nosh.bbox()))
    # fit and focus: a 160x120 test pattern in a tall window: cover crops, contain letterboxes
    tall = {"type": "photo", "image": "test.png", "rect": [0.4, 0.1, 0.2, 0.8], "fit": "cover", "borderColor": "#00ff00"}
    cov, _ = render(spec([tall]), name="photo_cover")
    con, _ = render(spec([{**tall, "fit": "contain"}]), name="photo_contain")
    check("contain letterboxes with the card colour", con.px(240, 60)[:3] == (0, 255, 0) and cov.px(240, 60)[:3] != (0, 255, 0))
    left, _ = render(spec([{**tall, "focus": [0, 0.5]}]), name="photo_fl")
    right, _ = render(spec([{**tall, "focus": [1, 0.5]}]), name="photo_fr")
    check("focus selects which part of a cropped image stays in view", left.d != right.d and cov.d != left.d)
    push, _ = render(spec([{**tall, "animate": {"scale": keys((0, 1.5))}}]), name="photo_push")
    check("inner scale pushes into the window without moving the card", push.bbox() == cov.bbox() and push.d != cov.d)


# =============================================================== camera
def test_camera():
    def sq(z):
        d = {"type": "rect", "rect": [0.45, 0.4, 0.1, 0.2], "color": "#ffffff"}
        if z is not None:
            d["z"] = z
        return d
    cam = {"animate": {"x": keys((0, 0), (10, 100))}}

    def left(z, frame):
        img, _ = render(spec([sq(z)], camera=cam), frame, name=f"cam_{z}_{frame}")
        return img.bbox()[0]
    base = left(1, 0)
    check("camera z=0 does not move", left(0, 10) == base)
    d1, d05, d2 = base - left(1, 10), base - left(0.5, 10), base - left(2, 10)
    check("camera z=1 moves by the camera amount (100 px at 1080 = 25 px)", abs(d1 - 25) <= 1, d1)
    check("camera parallax: z=0.5 moves half, z=2 moves double", abs(d05 - d1 / 2) <= 1.5 and abs(d2 - d1 * 2) <= 1.5, (d05, d1, d2))
    up, _ = render(spec([sq(1)], camera={"animate": {"y": keys((0, 0), (10, 100))}}), 10, name="cam_y")
    check("camera y down moves the picture up (screen coordinates)", abs((render(spec([sq(1)]), 0, name="cam_y0")[0].bbox()[1] - up.bbox()[1]) - 25) <= 1)
    # zoom about the frame centre scaled by z
    zc = {"animate": {"zoom": keys((0, 1), (10, 2))}}
    img, _ = render(spec([sq(1)], camera=zc), 10, name="cam_zoom")
    wz = img.bbox()[2] - img.bbox()[0] + 1
    img0, _ = render(spec([sq(0)], camera=zc), 10, name="cam_zoom0")
    img5, _ = render(spec([sq(0.5)], camera=zc), 10, name="cam_zoom5")
    check("camera zoom doubles a z=1 layer and leaves z=0 alone", abs(wz - 96) <= 3 and img0.bbox()[2] - img0.bbox()[0] + 1 == 48, wz)
    check("camera zoom scales with z", abs((img5.bbox()[2] - img5.bbox()[0] + 1) - 72) <= 3)
    # step holds the camera
    stepped = {"animate": {"x": keys((0, 0), (20, 200))}, "step": 5}
    a, b, c = (render(spec([sq(1)], camera=stepped), f, name=f"cam_step{f}")[0].bbox() for f in (5, 9, 10))
    check("camera step holds for n frames", a == b and b != c)
    # handheld: deterministic, moving, z=0 untouched
    hh = {"handheld": {"amp": 12, "freq": 2, "seed": 7}}
    h1, _ = render(spec([sq(1)], camera=hh), 6, name="hh1")
    h2, _ = render(spec([sq(1)], camera=hh), 6, name="hh2")
    h3, _ = render(spec([sq(1)], camera=hh), 17, name="hh3")
    hz, _ = render(spec([sq(0)], camera=hh), 17, name="hhz")
    check("handheld is deterministic", h1.d == h2.d)
    check("handheld drifts between frames", h1.bbox() != h3.bbox())
    check("handheld leaves z=0 layers fixed", hz.bbox() == (216, 108, 263, 161) or hz.bbox()[0] == 216, hz.bbox())
    # camera applied to every layer type, rotated camera turns the picture
    rc = {"animate": {"rot": keys((0, 0), (10, 90))}}
    rimg, _ = render(spec([{"type": "rect", "rect": [0.45, 0.1, 0.1, 0.3], "color": "#ffffff"}], camera=rc), 10, name="cam_rot")
    rb = rimg.bbox()
    check("camera rot turns the picture about the frame centre", (rb[2] - rb[0]) > (rb[3] - rb[1]), rb)


# =============================================================== textures
def test_texture():
    grain = {"type": "texture", "kind": "grain", "amount": 0.8, "blend": "overlay"}
    g3a, _ = render(spec([grain], bg="#808080"), 3, name="g3a")
    g3b, _ = render(spec([grain], bg="#808080"), 3, name="g3b")
    g4, _ = render(spec([grain], bg="#808080"), 4, name="g4")
    check("grain is deterministic per frame", g3a.d == g3b.d)
    check("grain differs between frames", g3a.d != g4.d)
    spread = {v for v in g3a.d[0::4][:2000]}
    check("grain actually varies the pixels", len(spread) > 20, len(spread))
    pap = {"type": "texture", "kind": "paper", "color": "#e8dcc0", "amount": 0.6}
    p1, _ = render(spec([pap]), 0, name="pap1")
    p2, _ = render(spec([pap]), 0, name="pap2")
    p9, _ = render(spec([pap]), 9, name="pap9")
    check("paper is deterministic and static", p1.d == p2.d == p9.d)
    check("paper is opaque with fibrous variation", p1.alpha(5, 5) == 255 and len({p1.px(x, 100)[0] for x in range(100)}) > 8)
    ps, _ = render(spec([{**pap, "seed": 5}]), 0, name="pap_s")
    check("paper seed changes the sheet", ps.d != p1.d)
    # colour of paper follows the parameter (mean close to the base colour)
    mean = [sum(p1.d[i::4]) / (p1.w * p1.h) for i in range(3)]
    check("paper keeps its base colour", abs(mean[0] - 232) < 16 and abs(mean[1] - 220) < 16 and abs(mean[2] - 192) < 20, mean)
    vg, _ = render(spec([{"type": "texture", "kind": "vignette", "amount": 0.9, "softness": 0.6}]), 0, name="vig")
    check("vignette darkens the corners and leaves the centre clear", vg.alpha(2, 2) > 120 and vg.alpha(240, 135) == 0, (vg.alpha(2, 2), vg.alpha(240, 135)))
    img, _ = render(spec([{"type": "texture", "kind": "image", "image": "blue.png", "mode": "tile", "tileScale": 0.5}]), 0, name="tex_img")
    check("image texture tiles", img.px(400, 40)[2] > 200 and img.px(20, 250)[2] > 200)
    mul, _ = render(spec([{"type": "rect", "rect": [0, 0, 1, 1], "color": "#ff8000", "blend": "multiply"}], bg="#808080"), 0, name="mul")
    px = mul.px(100, 100)
    check("blend multiply composites the layer as a group", abs(px[0] - 128) <= 2 and abs(px[1] - 64) <= 2 and px[2] <= 2, px)
    scr, _ = render(spec([{"type": "rect", "rect": [0, 0, 1, 1], "color": "#404040", "blend": "screen"}], bg="#404040"), 0, name="scr")
    check("blend screen lightens", scr.px(10, 10)[0] > 0x40 + 20)


# =============================================================== text and state
def test_text_and_state():
    txt = {"type": "text", "text": "TITLE", "size": 120, "color": "#00ff00", "position": [0.5, 0.5], "font": "Helvetica Neue"}
    green = lambda r, g, b, a: a > 100 and g > 200 and r < 80 and b < 80
    alone, _ = render(spec([txt]), 5, name="leak_a")
    base = alone.bbox(green)
    leakers = [
        {"type": "geo", "geojson": "square.geojson", "view": [0, 0, 1.2], "fill": "#223344", "stroke": "#8899aa", "route": [[-10, 0], [30, 10]], "routeColor": "#ff0000",
         "color": "#ff0000", "markers": [{"at": [0, 5], "label": "MARK", "sub": "sub", "f": 0}]},
        {"type": "path", "points": [[0.1, 0.9], [0.4, 0.8]], "width": 12, "color": "#ff0000", "dash": [10, 6], "arrow": "end", "wobble": 3},
        {"type": "ellipse", "rect": [0.05, 0.05, 0.2, 0.2], "stroke": "#ff0000", "width": 8, "overshoot": 0.1},
        {"type": "photo", "image": "red.png", "rect": [0.7, 0.05, 0.25, 0.4], "border": 20, "caption": "cap", "shadow": {"blur": 10}, "rotation": 8},
        {"type": "rect", "rect": [0.1, 0.1, 0.2, 0.1], "color": "#ff0000", "skew": 10, "blend": "multiply", "radius": 5},
        {"type": "texture", "kind": "grain", "amount": 0.2, "blend": "overlay"},
        {"type": "texture", "kind": "vignette", "amount": 0.4},
        {"type": "texture", "kind": "paper", "amount": 0.3, "color": "#ffffff", "opacity": 0.2, "blend": "multiply"},
    ]
    both, pr = render(spec(leakers + [txt]), 5, name="leak_b", extra=())
    got = both.bbox(green)
    check("text bbox is unchanged by preceding path, ellipse, photo, texture and geo layers", got and base and all(abs(a - b) <= 1 for a, b in zip(base, got)), (base, got))
    camera_leak = {"animate": {"x": keys((0, 0))}}
    again, _ = render(spec(leakers + [txt], camera=camera_leak), 5, name="leak_c")
    check("an idle camera changes nothing", again.d == both.d)
    # the same text twice in a row gets drawn in the same place (text position reset between layers)
    twice, _ = render(spec([txt, {**txt, "color": "#00ff00"}]), 5, name="leak_d")
    check("consecutive text layers do not inherit each other's text position", twice.bbox(green) == base)
    # maxWidth in a vertical render never clips; without it the same title does
    long = {"type": "text", "text": "A VERY LONG TITLE INDEED", "size": 120, "color": "#00ff00", "position": [0.5, 0.5]}
    v0, _ = render(spec([long], size=(270, 480)), 0, size="270x480", name="mw0")
    v1, p1 = render(spec([{**long, "maxWidth": 0.9}], size=(270, 480)), 0, size="270x480", name="mw1")
    b0, b1 = v0.bbox(green), v1.bbox(green)
    check("without maxWidth a long title clips in a vertical frame", b0[0] <= 1 or b0[2] >= 268, b0)
    check("maxWidth keeps the title inside the vertical frame", b1[0] >= 270 * 0.05 - 2 and b1[2] <= 270 * 0.95 + 2, b1)
    check("maxWidth warns when it scales the text", "maxWidth" in p1.stderr and "warning" in p1.stderr, p1.stderr)
    # multi-line: leading separates lines; lines are centred on the anchor
    two, _ = render(spec([{"type": "text", "lines": ["ONE", "TWO"], "size": 80, "color": "#00ff00", "leading": 1.5}]), 0, name="lines")
    three, _ = render(spec([{"type": "text", "lines": ["ONE", "TWO"], "size": 80, "color": "#00ff00", "leading": 2.5}]), 0, name="lines2")
    t2, t3 = two.bbox(green), three.bbox(green)
    check("multi-line text stacks lines by leading", (t3[3] - t3[1]) > (t2[3] - t2[1]) + 8 and abs((t2[1] + t2[3]) / 2 - 135) <= 12, (t2, t3))
    up, _ = render(spec([{**txt, "case": "upper", "text": "title"}]), 5, name="case")
    check("case upper", up.d == alone.d)
    # typewriter
    tw = {"type": "text", "text": "ABCDEFGH", "size": 80, "color": "#00ff00", "align": "left", "position": [0.1, 0.5], "animate": {"chars": keys((0, 0), (10, 8))}}
    w = [render(spec([tw]), f, name=f"tw{f}")[0].bbox(green) for f in (0, 5, 10)]
    check("chars reveals the text a glyph at a time", w[0] is None and w[1] and w[1][2] < w[2][2], w)
    cur, _ = render(spec([{**tw, "cursor": "|", "animate": {"chars": keys((0, 3))}}]), 0, name="cursor")
    nocur, _ = render(spec([{**tw, "animate": {"chars": keys((0, 3))}}]), 0, name="nocursor")
    check("cursor draws after the last visible glyph", cur.bbox(green)[2] > nocur.bbox(green)[2])
    # box plate and its reveal
    bx = {"type": "text", "text": "Label", "size": 60, "color": "#00ff00", "box": {"color": "#ff0000", "padding": [20, 10], "radius": 8}}
    pl, _ = render(spec([bx]), 0, name="box")
    red = pl.bbox(lambda r, g, b, a: a > 100 and r > 200 and g < 60)
    check("box plate sits behind the text with padding", red and red[0] < pl.bbox(green)[0] - 3 and red[2] > pl.bbox(green)[2] + 3, (red, pl.bbox(green)))
    half, _ = render(spec([{**bx, "animate": {"boxReveal": keys((0, 0.5))}}]), 0, name="box_half")
    hb = half.bbox(lambda r, g, b, a: a > 100 and r > 200 and g < 60)
    check("box reveal wipes the plate on", hb and hb[2] < red[2] - 20, (hb, red))
    # stagger by word and line: later words/lines start later
    sw = {"type": "text", "text": "ONE TWO", "size": 60, "color": "#00ff00", "stagger": 10, "staggerBy": "word", "animate": {"opacity": keys((0, 0), (1, 1))}}
    f5, _ = render(spec([sw]), 5, name="sw5")
    f15, _ = render(spec([sw]), 15, name="sw15")
    check("staggerBy word delays whole words", f5.bbox(green)[2] < f15.bbox(green)[2] - 20, (f5.bbox(green), f15.bbox(green)))


# =============================================================== safe area
def test_check():
    ok = {"type": "text", "text": "Safe title", "size": 60, "color": "#ffffff"}
    bad = {"type": "text", "text": "Off frame title", "size": 80, "color": "#ffffff", "align": "left", "position": [0.02, 0.5], "id": "t1"}
    r = run(spec([ok]), "--check", "--strict", name="chk_ok")
    check("--check --strict exits 0 for a safe title", r.returncode == 0, r.stdout + r.stderr)
    r = run(spec([bad]), "--check", "--strict", name="chk_bad")
    check("--check --strict exits 2 for an off-frame title", r.returncode == 2 and "VIOLATION" in r.stdout and "\"t1\"" in r.stdout, r.stdout + r.stderr)
    r = run(spec([bad]), "--check", name="chk_nostrict")
    check("--check alone reports but exits 0", r.returncode == 0 and "VIOLATION" in r.stdout)
    check("violation names the frame range and the side", "frames 0-59" in r.stdout and "left" in r.stdout, r.stdout)
    r = run(spec([{**ok, "position": [0.5, 0.97]}]), "--check", "--strict", name="chk_v", size="270x480")
    check("vertical safe check catches the bottom edge", r.returncode == 2 and "bottom" in r.stdout, r.stdout)
    r = run(spec([{**ok, "position": [0.5, 0.97]}], safe=0.99), "--check", "--strict", name="chk_safe")
    check("spec-level safe overrides the 90% default", r.returncode == 0, r.stdout)
    anim = {**ok, "animate": {"x": keys((0, 0), (20, 0), (30, 1200))}}
    r = run(spec([anim]), "--check", name="chk_range")
    check("violations are reported per frame range", "frames 2" in r.stdout or "frames 3" in r.stdout, r.stdout)
    r = run(spec([{**ok, "maxWidth": 0.5, "text": "A rather long line of text that must fit"}]), "--check", "--strict", name="chk_fit", size="270x480")
    check("maxWidth text passes the check in a vertical render", r.returncode == 0, r.stdout)


# =============================================================== cue sheet
def test_cues():
    layers = [
        {"id": "arrow", "type": "path", "points": [[0.1, 0.5], [0.9, 0.5]], "arrow": "end", "color": "#ffffff", "sfx": {"event": "pen-stroke", "cue": "draw", "gain": -6},
         "animate": {"draw": keys((10, 0), (30, 1))}},
        {"id": "ring", "type": "ellipse", "rect": [0.3, 0.3, 0.2, 0.2], "stroke": "#ffffff", "animate": {"draw": keys((40, 0), (55, 1))}},
        {"id": "card", "type": "photo", "image": "red.png", "rect": [0.5, 0.1, 0.3, 0.4], "animate": {"cardY": keys((5, -300), (20, 0, "outBack")), "cardScale": keys((5, 0.8), (24, 1))}},
        {"id": "hed", "type": "text", "text": "Hello", "animate": {"reveal": keys((4, 0), (12, 1)), "opacity": keys((30, 1), (40, 0))}},
        {"id": "hl", "type": "rect", "rect": [0.1, 0.1, 0.3, 0.1], "color": "#ffee00", "animate": {"reveal": keys((8, 0), (14, 1))}},
        {"id": "map", "type": "geo", "geojson": "square.geojson", "fill": "#223344", "highlight": ["B"], "highlightColor": "#ffaa00", "stroke": "#ffffff", "color": "#ffffff",
         "routes": [{"points": [[-10, 0], [30, 10]], "kind": "symbolic"}, {"points": [[30, 10], [40, 5]], "kind": "actual"}],
         "markers": [{"at": [30, 10], "label": "X", "f": 12}],
         "animate": {"draw": keys((0, 0), (20, 1)), "draw2": keys((20, 0), (35, 1)), "borderDraw": keys((2, 0), (18, 1))}},
    ]
    sp = spec(layers, camera={"animate": {"x": keys((15, 0), (25, 50)), "zoom": keys((22, 1), (34, 1.2))}})
    out = TMP / "cues.json"
    r = run(sp, "--cues", out, name="cues")
    check("--cues alone writes the sheet and exits 0", r.returncode == 0 and out.exists(), r.stderr)
    doc = json.loads(out.read_text())
    ev = doc["events"]

    def find(layer, event, **kw):
        return [e for e in ev if e["layer"] == layer and e["event"] == event and all(e.get(k) == v for k, v in kw.items())]
    check("cue sheet header", doc["version"] == 1 and doc["fps"] == 30 and doc["frames"] == 60)
    check("path draw-start and draw-end at the key frames", find("arrow", "draw-start")[0]["frame"] == 10 and find("arrow", "draw-end")[0]["frame"] == 30)
    e = find("arrow", "draw-start")[0]
    check("cue carries seconds, layer type, index and the sfx tag", abs(e["t"] - 10 / 30) < 1e-3 and e["type"] == "path" and e["index"] == 0 and e["sfx"] == {"event": "pen-stroke", "cue": "draw", "gain": -6}, e)
    check("ellipse draw events", find("ring", "draw-start")[0]["frame"] == 40 and find("ring", "draw-end")[0]["frame"] == 55)
    check("photo land is the last cardY / cardScale key", sorted(x["frame"] for x in find("card", "land")) == [20, 24], find("card", "land"))
    check("text reveal-start", find("hed", "reveal-start")[0]["frame"] == 4)
    check("rect reveal-start", find("hl", "reveal-start")[0]["frame"] == 8)
    check("exit when opacity reaches 0", find("hed", "exit")[0]["frame"] == 40)
    check("marker appears at its frame", find("map", "marker")[0]["frame"] == 12)
    check("symbolic and actual routes are recorded", find("map", "draw-start", route=0)[0]["kind"] == "symbolic" and find("map", "draw-start", route=1)[0]["kind"] == "actual"
          and find("map", "draw-start", route=1)[0]["frame"] == 20)
    check("borderDraw events", find("map", "draw-start", what="borderDraw")[0]["frame"] == 2 and find("map", "draw-end", what="borderDraw")[0]["frame"] == 18)
    cam = [x for x in ev if x["type"] == "camera"]
    check("camera-move-start and -end merge overlapping moves", [(x["event"], x["frame"]) for x in cam] == [("camera-move-start", 15), ("camera-move-end", 34)], cam)
    check("events are sorted by frame", [x["frame"] for x in ev] == sorted(x["frame"] for x in ev))
    man = TMP / "manifest.json"
    run(sp, "--manifest", man, name="man")
    m = json.loads(man.read_text())
    check("manifest records symbolic routes", [x["kind"] for x in m["layers"][5]["routes"]] == ["symbolic", "actual"] and "red.png" in m["assets"])
    r = run(sp, "--cues", str(TMP / "Footage" / "c.json"), name="cues_foot")
    check("cue sheet refuses a footage folder", r.returncode == 1 and "footage" in r.stderr)


# =============================================================== geo
def test_geo():
    globe = {"type": "geo", "projection": "ortho", "view": [0, 0, 1], "sphere": {"fill": "#2060a0", "stroke": "#ffffff", "width": 2}}
    img, _ = render(spec([globe]), name="globe")
    R = 0.45 * 270
    check("ortho globe draws a disc", img.px(240, 135)[:3] == (0x20, 0x60, 0xa0) and img.alpha(240 + R - 6, 135) == 255 and img.alpha(240 + R + 6, 135) == 0 and img.alpha(5, 5) == 0)
    bb = img.bbox()
    check("globe radius is 0.45 of the frame height at zoom 1", abs((bb[2] - bb[0]) / 2 - R) <= 2.5, bb)
    zoomed, _ = render(spec([{**globe, "view": [0, 0, 0.5]}]), name="globe_z")
    zb = zoomed.bbox()
    check("zoom scales the globe radius", abs((zb[2] - zb[0]) / 2 - R / 2) <= 2.5, zb)
    land = {**globe, "geojson": "square.geojson", "fill": "#00aa00"}
    near, _ = render(spec([land]), name="globe_land")
    check("ortho draws land on the near side", near.px(240, 135 + 5)[:3] == (0, 0xaa, 0))
    far, _ = render(spec([{**land, "view": [180, 0, 1]}]), name="globe_far")
    check("ortho culls the far hemisphere", far.px(240, 135)[:3] == (0x20, 0x60, 0xa0) and far.count(lambda r, g, b, a: g == 0xaa and r == 0) == 0)
    grat, _ = render(spec([{"type": "geo", "projection": "ortho", "view": [0, 0, 1], "sphere": {"fill": "#000000"}, "graticule": {"step": 30, "color": "#ff0000", "width": 3}}]), name="grat")
    check("graticule draws lines on the globe", grat.count(lambda r, g, b, a: r > 100 and g < 60) > 100)
    # equirect graticule: meridian 0 at the centre
    gq, _ = render(spec([{"type": "geo", "view": [0, 0, 1], "graticule": {"step": 30, "color": "#ff0000", "width": 12}}]), name="grat_eq")
    check("equirect graticule draws the meridian through the centre", gq.alpha(240, 40) > 100 and gq.alpha(240 + 81, 40) > 100)
    # raster placement
    def expect(cx, cy, zoom, b, w=480, h=270):
        ppd = h * zoom / 100.0
        k = math.cos(math.radians(cy))
        return (w / 2 + (b[0] - cx) * k * ppd, h / 2 - (b[3] - cy) * ppd, w / 2 + (b[2] - cx) * k * ppd, h / 2 - (b[1] - cy) * ppd)
    for view, bounds in (([0, 0, 1], [-20, -10, 20, 10]), ([10, 40, 1.5], [0, 30, 25, 45])):
        ras = {"type": "geo", "view": view, "raster": {"image": "red.png", "bounds": bounds}}
        img, _ = render(spec([ras]), name="raster")
        x0, y0, x1, y1 = expect(view[0], view[1], view[2], bounds)
        bb = img.bbox(lambda r, g, b, a: a > 16)
        # the raster is drawn clipped to the frame
        want = (max(0, x0), max(0, y0), min(479, x1), min(269, y1))
        check(f"raster within bounds lands where its corners project {view}", bb and all(abs(a - b) <= 1.6 for a, b in zip(bb, want)), (bb, want))
    ras = {"type": "geo", "view": [0, 0, 1], "raster": {"image": "red.png", "bounds": [-20, -10, 20, 10]}, "animate": {"rasterOpacity": keys((0, 0), (10, 1))}}
    r0, _ = render(spec([ras]), 0, name="ras0")
    r5, _ = render(spec([ras]), 5, name="ras5")
    check("rasterOpacity cross-fades", r0.bbox() is None and 100 < r5.alpha(240, 135) < 160, r5.alpha(240, 135))
    both, _ = render(spec([{**ras, "geojson": "square.geojson", "fill": "#00ff00", "animate": {}}]), name="ras_land")
    check("raster sits under the vector layer", both.px(240, 135)[:3] == (0, 255, 0))
    # hi blends the highlight colour in
    hl = {"type": "geo", "view": [10, 5, 2.4], "geojson": "square.geojson", "fill": "#000000", "highlight": ["A"], "highlightColor": "#ff0000", "color": "#ffffff", "animate": {"hi": keys((0, 0), (10, 1))}}
    h0, _ = render(spec([hl]), 0, name="hi0")
    h5, _ = render(spec([hl]), 5, name="hi5")
    h10, _ = render(spec([hl]), 10, name="hi10")
    probe = (480 / 2 + (0 - 10) * 2.4 * 2.7 * math.cos(math.radians(5)), 135 - (2.5 - 5) * 2.7 * 2.4)
    probe = (int(probe[0]), int(probe[1]))
    reds = [i.px(*probe)[0] for i in (h0, h5, h10)]
    check("hi fades the highlight in instead of popping", reds[0] < 10 and 110 < reds[1] < 145 and reds[2] > 245, reds)
    # borderDraw traces the outlines
    bd = {"type": "geo", "view": [10, 5, 2.4], "geojson": "square.geojson", "fill": "#000000", "highlight": ["A"], "highlightColor": "#000000", "highlightStroke": "#00ff00",
          "highlightWidth": 6, "animate": {"borderDraw": keys((0, 0), (10, 1))}}
    cs = [render(spec([bd]), f, name=f"bd{f}")[0].count(lambda r, g, b, a: g > 200 and r < 60) for f in (0, 5, 10)]
    check("borderDraw traces the highlighted outline on", cs[0] == 0 and 0 < cs[1] < cs[2], cs)
    # routes: symbolic defaults to dashed; drawKey draw2 drives the second route
    rt = {"type": "geo", "view": [10, 5, 2.4], "color": "#ffffff", "width": 8, "curve": 0}
    actual, _ = render(spec([{**rt, "width": 2, "routes": [{"points": [[-15, 0], [35, 0]], "color": "#ffffff", "kind": "actual"}]}], size=(960, 540)), size="960x540", name="rt_a")
    symb, _ = render(spec([{**rt, "width": 2, "routes": [{"points": [[-15, 0], [35, 0]], "color": "#ffffff", "kind": "symbolic"}]}], size=(960, 540)), size="960x540", name="rt_s")
    check("symbolic routes default to dashed", symb.count() < actual.count() * 0.85, (symb.count(), actual.count()))
    two = {**rt, "routes": [{"points": [[-15, 10], [35, 10]], "color": "#ff0000"}, {"points": [[-15, -10], [35, -10]], "color": "#00ff00"}],
           "animate": {"draw": keys((0, 1)), "draw2": keys((0, 0), (10, 1))}}
    t0, _ = render(spec([two]), 0, name="two0")
    t10, _ = render(spec([two]), 10, name="two10")
    isg = lambda r, g, b, a: g > 200 and r < 60
    check("second route follows draw2", t0.count(isg) == 0 and t10.count(isg) > 100 and t0.count(lambda r, g, b, a: r > 200 and g < 60) > 100)
    single, _ = render(spec([{**rt, "width": 2, "route": [[-15, 0], [35, 0]]}], size=(960, 540)), size="960x540", name="rt_single")
    check("the single route form still works", single.count() == actual.count())
    # area labels fade and settle in
    al = {"type": "geo", "view": [0, 0, 1], "color": "#ffffff", "areaLabels": [{"at": [0, 0], "text": "REGION", "f": 5, "dur": 10, "size": 40}]}
    l0, _ = render(spec([al]), 4, name="al0")
    l1, _ = render(spec([al]), 20, name="al1")
    check("area labels appear after their frame", l0.bbox() is None and l1.bbox() and abs((l1.bbox()[0] + l1.bbox()[2]) / 2 - 240) <= 3, l1.bbox())


# =============================================================== effects, pitch, big rasters
def test_effects():
    box = {"type": "rect", "rect": [0.4, 0.4, 0.2, 0.2], "color": "#ffffff"}      # x 192..288, y 108..162
    plain, _ = render(spec([box]), name="fx0")
    glow, _ = render(spec([{**box, "effects": {"glow": {"color": "#ff0000", "radius": 20, "intensity": 1.5}}}]), name="fx1")
    outside = glow.px(192 - 6, 135)
    check("glow paints outside the shape bounds, in the glow colour", plain.alpha(192 - 6, 135) == 0 and outside[3] > 40 and outside[0] > 200 and outside[1] < 60, outside)
    check("glow leaves the shape itself intact", glow.px(240, 135)[:3] == (255, 255, 255))
    core, _ = render(spec([{**box, "color": "#ff0000", "effects": {"glow": {"color": "#ff0000", "radius": 10, "core": 1, "coreColor": "#ffffff"}}}]), name="fx_core")
    check("glow core washes the inside of the shape", core.px(240, 135)[1] > 200 and core.alpha(192 - 3, 135) > 0)
    sh, _ = render(spec([{**box, "effects": {"shadow": {"blur": 8, "offset": [0, 40], "opacity": 0.8, "color": "#000000"}}}]), name="fx_sh")
    check("effects.shadow drops a shadow below any layer", sh.alpha(240, 162 + 5) > 60 and plain.alpha(240, 162 + 5) == 0)

    def soft(img):      # pixels on the edge row that are neither empty nor solid
        return sum(1 for x in range(150, 330) if 10 < img.alpha(x, 135) < 245)
    blur, _ = render(spec([{**box, "effects": {"blur": 20}}]), name="fx_blur")
    anim, _ = render(spec([{**box, "animate": {"blur": keys((0, 0), (10, 40))}}]), 10, name="fx_blura")
    check("blur softens the edge", soft(blur) > soft(plain) + 6, (soft(blur), soft(plain)))
    check("blur is animatable (rack focus)", soft(anim) > soft(blur) and render(spec([{**box, "animate": {"blur": keys((0, 0), (10, 40))}}]), 0, name="fx_blur0")[0].d == plain.d)
    again, _ = render(spec([{**box, "effects": {"blur": 20}}]), name="fx_blur2")
    check("effects are deterministic", blur.d == again.d)
    # geo glows
    geo = {"type": "geo", "view": [10, 5, 2.4], "geojson": "square.geojson", "fill": "#000000", "highlight": ["A"], "highlightColor": "#ffffff", "color": "#ffffff"}
    g0, _ = render(spec([geo]), name="gg0")
    g1, _ = render(spec([{**geo, "highlightGlow": {"color": "#00ff00", "radius": 40}}]), name="gg1")
    edge = (int(240 + (-20 - 10) * 2.4 * 2.7 * math.cos(math.radians(5))) - 6, 135)
    check("highlightGlow glows around the highlighted country", g0.alpha(*edge) == 0 and g1.alpha(*edge) > 30 and g1.px(*edge)[1] > g1.px(*edge)[0], (g0.alpha(*edge), g1.px(*edge)))
    rt = {"type": "geo", "view": [10, 5, 2.4], "color": "#ffffff", "width": 6, "curve": 0, "route": [[-15, 0], [35, 0]]}
    r0, _ = render(spec([rt]), name="rg0")
    r1, _ = render(spec([{**rt, "routeGlow": {"color": "#00ffff", "radius": 10, "intensity": 2}}]), name="rg1")
    check("routeGlow widens the route's light", r1.count() > r0.count() * 2 and r1.count(lambda r, g, b, a: a > 40 and r < g) > 0)


def test_pitch():
    full = {"type": "rect", "rect": [0, 0, 1, 1], "color": "#ff8000"}

    def span(img, y):
        xs = [x for x in range(img.w) if img.alpha(x, y) > 128]
        return (xs[-1] - xs[0] + 1) if xs else 0
    flat, _ = render(spec([full]), name="pt0")
    tilt, _ = render(spec([full], pitch={"deg": 40}), name="pt1")
    top = next(y for y in range(tilt.h) if tilt.alpha(240, y) > 128)
    check("spec-level pitch narrows the top edge", span(flat, 20) == 480 and span(tilt, top + 2) < 480 * 0.9 and span(tilt, 260) >= span(tilt, top + 2) + 50, (span(tilt, top + 2), span(tilt, 260)))
    check("pitch lowers the top edge and keeps the bottom on the frame", top > 15 and tilt.alpha(240, 268) > 128 and tilt.alpha(240, 269) > 60 and tilt.alpha(240, 2) == 0, top)
    lay, _ = render(spec([{**full, "pitch": 40}]), name="pt2")
    check("a layer pitch matches the spec-level tilt", lay.d == tilt.d or abs(span(lay, top + 2) - span(tilt, top + 2)) <= 2)
    mid, _ = render(spec([{**full, "animate": {"pitch": keys((0, 0), (10, 60))}}]), 5, name="pt3")
    mt = next(y for y in range(mid.h) if mid.alpha(240, y) > 128)
    check("pitch is animatable", 0 < mt < top + 40 and span(mid, mt + 2) < 480, mt)
    bg, _ = render(spec([full], bg="#101010", pitch={"deg": 40}), name="pt4")
    check("a spec background stays behind the tilted frame", bg.px(240, 2)[:3] == (16, 16, 16) and bg.alpha(240, 2) == 255)
    hz, _ = render(spec([full], pitch={"deg": 40, "haze": {"color": "#0000ff", "amount": 0.9}}), name="pt5")
    check("haze tints toward the horizon", hz.px(240, top + 3)[2] > tilt.px(240, top + 3)[2] + 80 and hz.px(240, 262)[2] < 40)
    # tilt-shift: a detailed image: the focus band stays sharper than the top
    img = {"type": "image", "image": "test.png", "rect": [0, 0, 1, 1]}
    ts, _ = render(spec([img], pitch={"deg": 0, "tiltShift": {"focus": 0.5, "width": 0.2, "maxBlur": 60}}), name="ts1")
    nots, _ = render(spec([img]), name="ts0")

    def sharp(i, y0, y1):
        return sum(abs(i.d[(y * i.w + x) * 4 + 1] - i.d[(y * i.w + x + 1) * 4 + 1]) for y in range(y0, y1) for x in range(0, i.w - 1))
    c0, t0 = sharp(nots, 120, 150), sharp(nots, 5, 35)
    c1, t1 = sharp(ts, 120, 150), sharp(ts, 5, 35)
    check("tilt-shift keeps the centre band sharp", c1 >= c0 * 0.9, (c1, c0))
    check("tilt-shift blurs the far (top) region", t1 < t0 * 0.6 and t1 / t0 < c1 / c0 - 0.3, (t1, t0, c1, c0))


def test_big_raster():
    big = FIX / "world.png"
    r = sh("ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "gradients=s=10800x5400:c0=0x1d3b2a:c1=0xc8b27a:c2=0x6b8f71:nb_colors=3:seed=7", "-frames:v", "1", "-compression_level", "1", big, text=True)
    check("generated a 10800x5400 world raster", r.returncode == 0 and big.exists(), r.stderr)
    base = {"type": "geo", "view": [0, 0, 1.2], "raster": {"image": "world.png", "bounds": [-180, -90, 180, 90]}, "animate": {"cx": keys((0, -20), (10, 20))}}
    times = {}
    for n in (1, 11):
        f = FIX / f"world{n}.json"
        f.write_text(json.dumps(spec([base], size=(1920, 1080), frames=n)))
        t = time.time()
        sh(BIN, f, "--png", TMP / f"world_out{n}", text=True)
        times[n] = time.time() - t
    per = (times[11] - times[1]) / 10
    check(f"a 10800x5400 raster costs well under 0.3 s per 1080p frame once decoded (decode {times[1]:.2f}s, {per:.3f}s/frame)", per < 0.3, times)
    # adjust: desaturate, tint and brighten a solid red raster
    ras = {"type": "geo", "view": [0, 0, 1], "raster": {"image": "red.png", "bounds": [-20, -10, 20, 10]}}
    plain, _ = render(spec([ras]), name="adj0")
    grey, _ = render(spec([{**ras, "rasterAdjust": {"saturation": 0}}]), name="adj1")
    gold, _ = render(spec([{**ras, "rasterAdjust": {"saturation": 0, "tint": "#ffc060"}}]), name="adj2")
    dark, _ = render(spec([{**ras, "rasterAdjust": {"brightness": -0.5}}]), name="adj3")
    pg, pl, pd = grey.px(240, 135), plain.px(240, 135), dark.px(240, 135)
    check("rasterAdjust saturation 0 gives grey", pl[0] > 240 and abs(pg[0] - pg[1]) <= 2 and abs(pg[1] - pg[2]) <= 2 and 40 < pg[0] < 90, pg)
    pt = gold.px(240, 135)
    check("rasterAdjust tint colours the relief", pt[0] > pt[1] > pt[2] + 15, pt)
    check("rasterAdjust brightness darkens", pd[0] < pl[0] - 100, pd)
    check("rasterAdjust keeps the placement", grey.bbox() == plain.bbox())
    zoomed, _ = render(spec([{**ras, "view": [0, 0, 6]}]), name="adj4")
    check("a zoomed raster is cropped to the visible part and fills the frame", zoomed.alpha(2, 2) == 255 and zoomed.alpha(477, 267) == 255)


def test_path_morph():
    points = [[.2, .65], [.5, .4], [.8, .65]]
    first = [[.2, .35], [.5, .2], [.8, .35]]
    second = [[.35, .8], [.5, .6], [.65, .8]]
    path = {"type": "path", "points": points, "smooth": True, "width": 20, "arrow": "end",
            "color": "#e8c25a", "animate": {"draw": keys((0, .83))}}
    morph = [{"f": 12, "points": first}, {"f": 24, "points": second, "ease": "inCubic"}]

    def between(a, b, fraction):
        return [[x + (y - x) * fraction for x, y in zip(v, w)] for v, w in zip(a, b)]

    expected = [(0, points), (6, between(points, first, .5)), (12, first),
                (18, between(first, second, .125)), (24, second), (35, second)]
    for frame, shape in expected:
        got, p = render(spec([{**path, "morph": morph}]), frame, name=f"morph_{frame}")
        still, _ = render(spec([{**path, "points": shape}]), frame, name=f"static_{frame}")
        check(f"morph frame {frame} matches the exact static path including trim and arrow",
              got is not None and still is not None and got.d == still.d, p.stderr)

    closed = [[.2, .5], [.5, .2], [.8, .5], [.5, .8], [.2, .5]]
    wider = [[.1, .5], [.5, .3], [.9, .5], [.5, .7], [.1, .5]]
    contour = {"type": "path", "points": closed, "width": 16, "color": "#ffffff"}
    got, p = render(spec([{**contour, "morph": [{"f": 12, "points": wider}]}]), 6, name="morph_closed")
    still, _ = render(spec([{**contour, "points": between(closed, wider, .5)}]), 6, name="morph_closed_static")
    check("closed morph preserves the authored loop", got is not None and still is not None and got.d == still.d, p.stderr)

    malformed = [
        ("empty", {**path, "morph": []}, "at least one target"),
        ("wrong layer", {"type": "rect", "rect": [0, 0, 1, 1], "morph": morph}, "requires a path"),
        ("zero frame", {**path, "morph": [{"f": 0, "points": first}]}, "target frames"),
        ("duplicate frame", {**path, "morph": [morph[0], morph[0]]}, "target frames"),
        ("outside duration", {**path, "morph": [{"f": 60, "points": first}]}, "target frames"),
        ("changed vertex count", {**path, "morph": [{"f": 12, "points": first[:2]}]}, "same number"),
        ("outside the canvas", {**path, "morph": [{"f": 12, "points": [[-.2, .65], *first[1:]]}]}, "normalized"),
        ("changed closure", {**contour, "morph": [{"f": 12, "points": [*wider[:-1], [.2, .7]]}]}, "topology"),
        ("unsupported ease", {**path, "morph": [{**morph[0], "ease": "outBack"}]}, "morph ease"),
    ]
    for index, (name, layer, error) in enumerate(malformed):
        out = TMP / f"bad_morph_{index}"
        result = run(spec([layer]), "--still", "0", "--png", out, name=f"bad_morph_{index}")
        check(f"morph refuses {name} before writing frames", result.returncode == 1 and error in result.stderr
              and not out.exists(), result.stderr)


# =============================================================== motion blur, back-compat, failures, perf
def test_misc():
    mv = {"type": "rect", "rect": [0.1, 0.4, 0.1, 0.2], "color": "#ffffff", "animate": {"x": keys((0, 0), (10, 400))}}
    sharp, _ = render(spec([mv]), 5, name="mb0")
    blur, _ = render(spec([mv], motionBlur={"samples": 8, "shutter": 1.0}), 5, name="mb1")
    blur2, _ = render(spec([mv], motionBlur={"samples": 8, "shutter": 1.0}), 5, name="mb2")
    partial = blur.count(lambda r, g, b, a: 10 < a < 245)
    check("motion blur smears a moving layer into partial alpha", partial > sharp.count(lambda r, g, b, a: 10 < a < 245) + 40 and blur.bbox()[2] - blur.bbox()[0] > sharp.bbox()[2] - sharp.bbox()[0], partial)
    check("motion blur is deterministic", blur.d == blur2.d)
    px = blur.px(*[int(v) for v in ((blur.bbox()[0] + blur.bbox()[2]) / 2, 135)])
    check("motion blur keeps colour premultiplied-correct (white stays white)", px[:3] == (255, 255, 255))
    # back-compat: every original layer type still renders and draws something where expected
    old = [{"type": "geo", "geojson": "square.geojson", "view": [10, 5, 1.4], "fill": "#334455", "stroke": "#888899", "highlight": ["B"], "highlightColor": "#cc8844",
            "route": [[-10, 0], [30, 10], [40, 5]], "routeColor": "#ffaa00", "color": "#ffffff", "markers": [{"at": [30, 10], "label": "HERE", "f": 0}],
            "animate": {"draw": keys((0, 0), (40, 1))}},
           {"type": "image", "image": "blue.png", "rect": [0.7, 0.7, 0.2, 0.2]},
           {"type": "rect", "rect": [0.1, 0.1, 0.3, 0.05], "color": "#ffff00", "animate": {"reveal": keys((0, 0), (30, 1))}},
           {"type": "line", "from": [0.1, 0.8], "to": [0.5, 0.8], "width": 6, "color": "#ffffff"},
           {"type": "text", "text": "Hello", "size": 90, "color": "#ffffff", "stagger": 2, "mask": True, "animate": {"y": keys((0, -40), (20, 0, "outCubic")), "opacity": keys((0, 0), (10, 1))}}]
    img, p = render(spec(old, bg="#101820"), 40, name="old")
    check("existing spec types still render", img is not None, p.stderr if p else "")
    check("existing image, rect and line layers draw", img.px(380, 220)[2] > 200 and img.px(100, 30)[:3] == (255, 255, 0) and img.alpha(100, 216) == 255 and img.px(100, 216)[0] > 150)
    bright = sum(1 for x in range(150, 330) for y in range(100, 170) if min(img.px(x, y)[:3]) > 200)
    check("existing text layer draws its glyphs mid-frame", bright > 40, bright)
    check("existing geo layer draws land and route", img.count(lambda r, g, b, a: (r, g, b) == (0x33, 0x44, 0x55)) > 500 and img.count(lambda r, g, b, a: r > 200 and 100 < g < 200 and b < 80) > 10)
    # failing clearly
    for name, layers, needle in (
            ("missing image", [{"type": "photo", "image": "nope.png", "rect": [0, 0, 1, 1]}], "cannot read image"),
            ("missing geojson", [{"type": "geo", "geojson": "nope.geojson"}], "cannot read geojson"),
            ("bad colour", [{"type": "rect", "rect": [0, 0, 1, 1], "color": "red"}], "bad colour"),
            ("bad blend", [{"type": "rect", "rect": [0, 0, 1, 1], "color": "#ffffff", "blend": "burn"}], "unknown blend"),
            ("bad layer type", [{"type": "hologram"}], "unknown layer type"),
            ("path without points", [{"type": "path", "points": [[0, 0]]}], "points"),
            ("bad ease", [{"type": "rect", "rect": [0, 0, 1, 1], "color": "#ffffff", "animate": {"x": keys((0, 0), (5, 1, "wobbly"))}}], "unknown ease"),
            ("bad texture kind", [{"type": "texture", "kind": "stone"}], "kind")):
        r = run(spec(layers), "--still", "0", "--png", str(TMP / "fail_out"), name="fail")
        check(f"fails clearly on {name}", r.returncode == 1 and needle in r.stderr, r.stderr.strip()[:120])
    r = run(spec([{"type": "rect", "rect": [0, 0, 1, 1], "color": "#ffffff", "mystery": 5, "animate": {}}]), "--still", "0", "--png", str(TMP / "fail_out"), name="unk")
    check("unknown fields stay ignored", r.returncode == 0)
    # performance: a 1920x1080 frame with about 20 layers (wall clock, whole process, PNG written)
    layers = [{"type": "texture", "kind": "paper", "color": "#e8dfc8", "amount": 0.4},
              {"type": "geo", "geojson": "square.geojson", "view": [10, 5, 1.4], "fill": "#334455", "stroke": "#888899", "highlight": ["B"], "highlightColor": "#cc8844",
               "graticule": {"step": 10, "color": "#ffffff22"}, "routes": [{"points": [[-10, 0], [30, 10]], "color": "#ffaa00"}], "color": "#ffffff",
               "markers": [{"at": [30, 10], "label": "HERE", "f": 0}], "areaLabels": [{"at": [0, 5], "text": "REGION"}]}]
    for i in range(4):
        layers.append({"type": "path", "points": [[0.1, 0.1 + i * 0.05], [0.4, 0.2 + i * 0.05], [0.7, 0.1 + i * 0.05]], "smooth": True, "width": 6, "color": "#ff4040", "arrow": "end", "wobble": 2})
        layers.append({"type": "ellipse", "rect": [0.1 + i * 0.1, 0.5, 0.15, 0.2], "stroke": "#ffffff", "width": 4, "overshoot": 0.1, "wobble": 2})
        layers.append({"type": "text", "text": f"Label {i}", "size": 50, "color": "#ffffff", "position": [0.2 + i * 0.2, 0.9], "box": {"color": "#000000aa", "radius": 6}})
    layers += [{"type": "photo", "image": "test.png", "rect": [0.6, 0.1, 0.3, 0.4], "border": 20, "caption": "photo", "shadow": {"blur": 20}, "rotation": 5},
               {"type": "rect", "rect": [0.1, 0.05, 0.3, 0.05], "color": "#ffee0099", "skew": -10, "blend": "multiply"},
               {"type": "texture", "kind": "vignette", "amount": 0.5}, {"type": "texture", "kind": "grain", "blend": "overlay"}]
    sp = spec(layers, size=(1920, 1080), camera={"animate": {"zoom": keys((0, 1), (30, 1.05))}, "handheld": {"amp": 3}})
    f = FIX / "perf.json"
    f.write_text(json.dumps(sp))
    times = []
    for _ in range(3):
        t = time.time()
        r = sh(BIN, f, "--still", 7, "--png", TMP / "perf_out", text=True)
        times.append(time.time() - t)
    check(f"a 1920x1080 frame with {len(layers)} layers renders well under 0.5 s (best {min(times):.2f}s)", r.returncode == 0 and min(times) < 0.5, times)
    sp2 = dict(sp, motionBlur={"samples": 4, "shutter": 0.5})
    f.write_text(json.dumps(sp2))
    t = time.time()
    sh(BIN, f, "--still", 7, "--png", TMP / "perf_out", text=True)
    print(f"INFO  same frame with motionBlur samples 4: {time.time() - t:.2f}s")


def test_examples():
    """Every shipped example renders (also under the safe-area check) at a small size, horizontal and vertical."""
    ex = TMP / "examples-motion"            # a copy: generated images never land in the repository tree
    shutil.copytree(ROOT / "examples" / "motion", ex, ignore=shutil.ignore_patterns("*.png"))
    sh("sh", ex / "make_assets.sh")
    for f in sorted(ex.glob("*.json")):
        for size in ("480x270", "270x480"):
            r = sh(BIN, f, "--still", 45, "--png", TMP / "ex_out", "--size", size, "--check", text=True)
            check(f"example {f.name} renders at {size}", r.returncode == 0, r.stderr.strip()[:160])


def main():
    failures.clear()
    if not setup():
        return 0
    try:
        for t in (test_examples, test_path, test_path_morph, test_ellipse, test_rect, test_photo, test_camera, test_texture, test_text_and_state, test_check,
                  test_cues, test_geo, test_effects, test_pitch, test_big_raster, test_misc):
            print(f"--- {t.__name__}")
            t()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print()
    print(f"{len(failures)} failure(s)" if failures else "all motion vocabulary tests passed")
    return 1 if failures else 0


Main = main_testcase(__name__, main)

if __name__ == "__main__":
    sys.exit(main())
