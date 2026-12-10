#!/usr/bin/env python3
"""scripts/subject_mask.py and the motion kit's subject-aware components (type_behind, cutout_depth).

The Python layer runs anywhere on synthetic RGBA fixtures generated here (a fake mask helper stands in for Apple
Vision). A real Vision run on a generated figure, the renderer's strict safe-area check and a rendered occlusion check
need macOS with swiftc and ffmpeg and skip otherwise. No photographs are read.

    python3 tests/test_subject_mask.py
"""
import contextlib
import hashlib
import io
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
import motion_kit as mk  # noqa: E402
import motion_lifecycle as life  # noqa: E402
import subject_mask as sm  # noqa: E402

ENV = ModuleEnv.temp_home(prefix="fe-subject-test-home-",
                          FILM_EDITOR_STORAGE_POLICY=str(Path(__file__).resolve().parent / "fixtures" / "storage-policy-tests.json"))
WORK = {}
DARWIN = platform.system() == "Darwin"
CAN_RENDER = DARWIN and bool(shutil.which("swiftc")) and bool(shutil.which("ffmpeg"))
needs_render = unittest.skipUnless(CAN_RENDER, "rendering needs macOS with swiftc and ffmpeg")
MAC14 = DARWIN and tuple(int(v) for v in (platform.mac_ver()[0] or "0").split(".")[:2] if v.isdigit()) >= (14,)
needs_vision = unittest.skipUnless(MAC14 and shutil.which("swiftc") and shutil.which("ffmpeg"), "Vision needs macOS 14+ with swiftc")


def setUpModule():
    ENV.apply()
    WORK["tmp"] = Path(tempfile.mkdtemp(prefix="fe-subject-work-"))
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


# ====================================================================== generated fixtures
def inside(fx, fy, head, body):
    hx, hy, hr = head
    bx, by, bw, bh = body
    return math.hypot((fx - hx) * 1.5, fy - hy) <= hr or (bx <= fx <= bx + bw and by <= fy <= by + bh)


def figure_pair(d, name="fig", w=480, h=320, head=(0.5, 0.26, 0.09), body=(0.46, 0.36, 0.08, 0.64), cut_rgb=(200, 60, 40)):
    """A photograph (gradient ground, a red figure) and its RGBA cut-out at the same size. head: (cx, cy, r) with r a
    fraction of the height; body: [x, y, w, h]. cut_rgb lets a test tell the cut-out's pixels from the photograph's."""
    d.mkdir(parents=True, exist_ok=True)
    photo, cut = bytearray(), bytearray()
    for y in range(h):
        for x in range(w):
            fx, fy = (x + 0.5) / w, (y + 0.5) / h
            on = inside(fx, fy, head, body)
            photo += bytes((200, 60, 40) if on else (70 + int(60 * fx), 120 + int(60 * fy), 170))
            cut += bytes((*cut_rgb, 255) if on else (0, 0, 0, 0))
    p, c = d / f"{name}.png", d / f"{name}-cut.png"
    sm.write_png(p, w, h, photo, 3)
    sm.write_png(c, w, h, cut, 4)
    return p, c


def matte_png(path, w, h, fn):
    px = bytearray(int(max(0, min(255, round(fn((x + 0.5) / w, (y + 0.5) / h) * 255)))) for y in range(h) for x in range(w))
    sm.write_png(path, w, h, px, 1)
    return path


def fake_runner(coverage=None, faces=(), refuse=None, calls=None, mask=None):
    """Stands in for subject_mask.swift: writes photo/matte/cut-out for a disc subject and reports like the helper."""
    def run(image, out, person, max_edge):
        if calls is not None:
            calls.append(str(image))
        if refuse:
            raise sm.SubjectRefused(refuse)
        w, h = sm.image_size(image)
        fn = mask or (lambda fx, fy: 1.0 if math.hypot((fx - 0.5) * w / h, fy - 0.5) < 0.3 else 0.0)
        matte_png(out / "matte.png", w, h, fn)
        shutil.copyfile(image, out / "photo.jpg")
        cut = bytearray()
        for y in range(h):
            for x in range(w):
                cut += bytes((10, 20, 30, int(fn((x + 0.5) / w, (y + 0.5) / h) * 255)))
        sm.write_png(out / "cutout.png", w, h, cut, 4)
        m = sm.measure(sm.load_grid(out / "matte.png", "matte"))
        return {"source": "vision-person" if person else "vision-instance", "w": w, "h": h,
                "coverage": m["coverage"] if coverage is None else coverage, "bbox": m["bbox"], "edge_ratio": m["edge_ratio"],
                "instances": 1, "faces": [list(f) for f in faces]}
    return run


def style_file():
    p = WORK["tmp"] / "style.json"
    if not p.is_file():
        p.write_text(json.dumps(mk.make_style("clean-editorial", 1, "subject test")))
    return p


def build(component, content, size=(640, 360)):
    out = WORK["tmp"] / "builds" / f"{component}-{len(list((WORK['tmp'] / 'builds').glob('*'))) if (WORK['tmp'] / 'builds').exists() else 0}"
    out.mkdir(parents=True, exist_ok=True)
    k = mk.build(component, mk.load_style(style_file()), content, size, 30, out)
    return k, k.spec()


def fixtures():
    if "fig" not in WORK:
        WORK["fig"] = figure_pair(WORK["tmp"] / "img")
    return WORK["fig"]


def ids(spec):
    return [L.get("id", "") for L in spec["layers"]]


def rect_hit(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


# ====================================================================== the Python layer
class MaskLayer(unittest.TestCase):
    def test_png_round_trip_and_measure(self):
        p = matte_png(WORK["tmp"] / "disc.png", 200, 100, lambda fx, fy: 1.0 if math.hypot((fx - 0.5) * 2, fy - 0.5) < 0.3 else 0.0)
        w, h, ch, px = sm.read_png(p)
        self.assertEqual((w, h, ch, len(px)), (200, 100, 1, 20000))
        m = sm.measure(sm.load_grid(p, "matte", cols=200))
        self.assertAlmostEqual(m["coverage"], math.pi * 30 * 30 / 20000, delta=0.01)
        self.assertAlmostEqual(m["bbox"][0], 0.35, delta=0.02)
        self.assertAlmostEqual(m["bbox"][3], 0.6, delta=0.03)
        self.assertLess(m["edge_ratio"], 0.12)

    def test_implausible_coverage_is_refused(self):
        for cov in (0.0, 0.005, 0.95):
            with self.subTest(coverage=cov), self.assertRaises(sm.SubjectRefused):
                sm.quality({"coverage": cov, "edge_ratio": 0.02})
        self.assertFalse(sm.quality({"coverage": 0.3, "edge_ratio": 0.02})["fine_edge_risk"])

    def test_high_edge_ratio_warns_of_fine_edges(self):
        rep = sm.quality({"coverage": 0.3, "edge_ratio": 0.4})
        self.assertTrue(rep["fine_edge_risk"])
        self.assertTrue(any("fine-edge" in w for w in rep["warnings"]))
        self.assertIn("fine-edge risk", rep["quality"])

    def test_isolate_caches_by_content_and_never_touches_the_original(self):
        src = WORK["tmp"] / "orig" / "still.png"
        figure_pair(src.parent, "still")
        before = hashlib.sha256(src.read_bytes()).hexdigest()
        listing = sorted(p.name for p in src.parent.iterdir())
        calls, cache = [], WORK["tmp"] / "cache-a"
        rep = sm.isolate(src, runner=fake_runner(calls=calls), cache=cache)
        self.assertEqual(rep["source"], "vision-instance")
        for k in ("photo", "matte", "cutout", "report"):
            self.assertTrue(Path(rep[k]).is_file(), k)
            self.assertTrue(str(rep[k]).startswith(str(cache)), k)
        again = sm.isolate(src, runner=fake_runner(calls=calls), cache=cache)
        self.assertEqual(len(calls), 1, "the second call is served from the cache")
        self.assertTrue(again["cached"])
        self.assertEqual(again["cutout"], rep["cutout"])
        self.assertEqual(hashlib.sha256(src.read_bytes()).hexdigest(), before)
        self.assertEqual(sorted(p.name for p in src.parent.iterdir()), listing, "nothing is written beside the original")
        sm.isolate(src, person=True, runner=fake_runner(calls=calls), cache=cache)
        self.assertEqual(len(calls), 2, "the person route is cached separately")

    def test_refusals_exit_2_with_the_reason_and_are_cached(self):
        src, _ = figure_pair(WORK["tmp"] / "ref", "r")
        calls, cache = [], WORK["tmp"] / "cache-b"
        for _ in range(2):
            with self.assertRaises(sm.SubjectRefused) as e:
                sm.isolate(src, runner=fake_runner(refuse="no subject found: Vision found no foreground instance", calls=calls), cache=cache)
            self.assertIn("no subject found", str(e.exception))
        self.assertEqual(len(calls), 1)
        with self.assertRaises(sm.SubjectRefused) as e:     # a helper that says yes to a mask covering almost everything
            sm.isolate(src, runner=fake_runner(mask=lambda fx, fy: 1.0 if fx > 0.02 else 0.0), cache=WORK["tmp"] / "cache-b2")
        self.assertIn("implausible", str(e.exception))
        err = io.StringIO()
        orig = sm.isolate
        try:
            sm.isolate = lambda *a, **kw: orig(*a, runner=fake_runner(refuse="no subject found"), cache=cache, **kw)
            with contextlib.redirect_stderr(err):
                rc = sm.main(["isolate", str(WORK["tmp"] / "ref" / "r-cut.png")])
        finally:
            sm.isolate = orig
        self.assertEqual(rc, 2)
        self.assertIn("refused: no subject found", err.getvalue())

    def test_report_is_cross_checked_against_the_matte(self):
        src, _ = figure_pair(WORK["tmp"] / "x", "x")
        rep = sm.isolate(src, runner=fake_runner(coverage=0.5), cache=WORK["tmp"] / "cache-c")
        self.assertTrue(any("matte measures" in w for w in rep["warnings"]), rep["warnings"])
        self.assertLess(abs(rep["measured"]["coverage"] - math.pi * 0.09 * (320 / 480)), 0.03)

    def test_supplied_cutout_must_register_with_its_photograph(self):
        p, c = fixtures()
        rep = sm.supplied(c, p)
        self.assertEqual(rep["source"], "supplied")
        self.assertGreater(rep["coverage"], 0.05)
        small, _ = figure_pair(WORK["tmp"] / "small", "s", w=240, h=160)
        with self.assertRaises(sm.SubjectError):
            sm.supplied(c, small)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(sm.main(["check", str(c), "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue())["source"], "supplied")

    # ---- review regressions
    def test_an_opaque_image_is_never_accepted_as_a_cutout(self):
        p, _ = fixtures()                                   # the RGB photograph itself, no alpha channel
        with self.assertRaises(sm.SubjectRefused) as e:
            sm.supplied(p, p)
        self.assertIn("transparency", str(e.exception))
        opaque = WORK["tmp"] / "opaque-rgba.png"            # RGBA, but every pixel opaque
        sm.write_png(opaque, 480, 320, bytes([120, 90, 60, 255]) * (480 * 320), 4)
        with self.assertRaises(sm.SubjectRefused):
            sm.supplied(opaque, p)
        grey = matte_png(WORK["tmp"] / "grey-matte.png", 120, 80, lambda fx, fy: 1.0 if abs(fx - 0.5) < 0.2 else 0.0)
        with self.assertRaises(sm.SubjectRefused):
            sm.supplied(grey)
        rep = sm.supplied(grey, matte_ok=True)              # only `check` reads an opaque grey matte by value
        self.assertEqual(rep["kind"], "matte")
        self.assertAlmostEqual(rep["coverage"], 0.4, delta=0.03)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(sm.main(["check", str(grey), "--json"]), 0)

    def test_a_refusal_after_a_tool_error_is_not_cached_and_refresh_reruns(self):
        src, _ = figure_pair(WORK["tmp"] / "transient", "t")
        calls, cache = [], WORK["tmp"] / "cache-e"

        def flaky(image, out, person, max_edge):
            calls.append(1)
            raise sm.SubjectRefused("no subject found: the vision-person mask is empty", cacheable=False)
        for _ in range(2):
            with self.assertRaises(sm.SubjectRefused):
                sm.isolate(src, runner=flaky, cache=cache)
        self.assertEqual(len(calls), 2, "a refusal that followed an error is retried")
        mask_after_error = fake_runner(mask=lambda fx, fy: 1.0 if fx > 0.02 else 0.0)

        def fell_back(image, out, person, max_edge):
            calls.append(1)
            return dict(mask_after_error(image, out, person, max_edge), source="vision-person", fallback_reason="instance mask failed")
        for _ in range(2):
            with self.assertRaises(sm.SubjectRefused):
                sm.isolate(src, runner=fell_back, cache=cache)
        self.assertEqual(len(calls), 4)
        sm.isolate(src, runner=fake_runner(calls=calls), cache=cache)
        sm.isolate(src, runner=fake_runner(calls=calls), cache=cache)
        self.assertEqual(len(calls), 5)
        rep = sm.isolate(src, runner=fake_runner(calls=calls), cache=cache, refresh=True)
        self.assertEqual(len(calls), 6, "refresh runs the helper again")
        self.assertTrue(Path(rep["cutout"]).is_file())

    def test_a_concurrent_publish_of_the_same_key_is_not_an_error(self):
        src, _ = figure_pair(WORK["tmp"] / "race", "race")
        cache = WORK["tmp"] / "cache-f"
        first = sm.isolate(src, runner=fake_runner(), cache=cache)
        key_dir = Path(first["report"]).parent

        def racer(image, out, person, max_edge):    # another process finished first: the key now exists
            return fake_runner()(image, out, person, max_edge)
        real = sm.Path.is_file
        orig_publish = sm._publish
        try:
            sm._publish = lambda tmp, d, replace=False: orig_publish(tmp, d, False)
            # bypass the cache read once so this run computes and collides with the published entry
            sm.Path.is_file = lambda self: False if self == key_dir / "report.json" and not getattr(sm, "_seen", False) and not setattr(sm, "_seen", True) else real(self)
            rep = sm.isolate(src, runner=racer, cache=cache)
        finally:
            sm.Path.is_file = real
            sm._publish = orig_publish
            if hasattr(sm, "_seen"):
                delattr(sm, "_seen")
        self.assertEqual(rep["report"], first["report"])
        self.assertFalse([p for p in cache.iterdir() if p.name.startswith(".")], "no temporary folder is left behind")

    def test_the_swift_helper_builds_without_float16(self):
        src = (ROOT / "scripts" / "subject_mask.swift").read_text()
        self.assertNotIn("Float16(", src, "Float16 is unavailable on Intel Macs")
        if DARWIN and shutil.which("swiftc"):
            r = subprocess.run(["swiftc", "-typecheck", str(ROOT / "scripts" / "subject_mask.swift"), "-target", "x86_64-apple-macos14"],
                               capture_output=True, text=True)
            if "no such module" in r.stderr or "unable to load standard library" in r.stderr:
                self.skipTest("this SDK cannot typecheck for x86_64")
            self.assertEqual(r.returncode, 0, r.stderr[-600:])


# ====================================================================== components
class Components(unittest.TestCase):
    def content(self, **kw):
        p, c = fixtures()
        return {"text": "Summer road", "image": str(p), "cutout": str(c), **kw}

    def test_type_behind_layers_text_between_photo_and_cutout_in_both_orientations(self):
        for size in ((640, 360), (360, 640)):
            with self.subTest(size=size):
                k, spec = build("type_behind", self.content(), size)
                order = ids(spec)
                photo = next(i for i, x in enumerate(order) if x.startswith("photo"))
                title = next(i for i, x in enumerate(order) if x.startswith("title"))
                cut = next(i for i, x in enumerate(order) if x.startswith("cutout"))
                self.assertLess(photo, title)
                self.assertLess(title, cut)
                self.assertEqual(spec["size"], list(size))
                self.assertGreater(spec["frames"], 60)
                L = spec["layers"][cut]
                self.assertTrue(L["image"].startswith("assets/") and L["image"].endswith(".png"))
                self.assertTrue((k.out / L["image"]).is_file(), "the cut-out is copied into the graphic, never referenced")
                self.assertEqual(life.audit(spec), [], "lifecycle audit is clean")
                self.assertTrue(k.meta.get("lifecycle"), "the title got a chosen exit")
                h = k.meta["honesty"]["subject"]
                self.assertEqual(h["mask_source"], "supplied")
                vertical = size[1] > size[0]
                self.assertGreaterEqual(h["readable_text_ratio"], mk.READABLE_MIN_VERTICAL if vertical else mk.READABLE_MIN)
                self.assertEqual(h["readable_threshold"]["orientation"], "vertical" if vertical else "horizontal")
                self.assertEqual(h["readable_threshold"]["min"], life.behind_readable(vertical)["min"])
                self.assertGreater(h["text_behind_ratio"], 0.05, "the text really passes behind the subject")
                self.assertIn("assumed", h["face_region"])
                self.assertIn("coverage", h)
                self.assertIn("fine_edge_risk", h)

    def test_cutout_scales_more_than_its_photograph_about_the_pivot(self):
        k, spec = build("cutout_depth", {"image": str(fixtures()[0]), "cutout": str(fixtures()[1]), "depth": 0.05, "push": 0.03})
        self.assertFalse([L for L in spec["layers"] if L["type"] == "text"])
        bg = next(L for L in spec["layers"] if L.get("id", "").startswith("photo"))
        cut = next(L for L in spec["layers"] if L.get("id", "").startswith("cutout"))
        self.assertLess(spec["layers"].index(bg), spec["layers"].index(cut))
        g = mk.CUTOUT_WINDOW
        self.assertAlmostEqual(bg["animate"]["scale"][-1]["v"], 1.03, places=3)
        self.assertAlmostEqual(cut["animate"]["scale"][-1]["v"] * g, 1.08, places=3)
        par = k.meta["parallax"]
        cov = mk.Cover(k, 480, 320)
        px, py = cov.to_frame(*par["pivot"])
        # the pivot stays registered: the written offset is pivot * (photo scale - cut-out scale), applied once by the renderer
        self.assertAlmostEqual(cut["animate"]["x"][-1]["v"], round((px - k.wu / 2) * (1.03 - 1.08), 3), places=2)
        self.assertAlmostEqual(cut["animate"]["y"][-1]["v"], round((py - k.hu / 2) * (1.03 - 1.08), 3), places=2)

    def test_text_never_covers_a_given_face(self):
        k0, _ = build("type_behind", self.content())
        y0 = k0.meta["text_block"]["y"]
        # a face where the text would otherwise go: the block moves
        p, _ = fixtures()
        face_frame_y = y0
        cov = mk.Cover(k0, 480, 320)
        fy = cov.to_image(k0.wu / 2, face_frame_y * k0.hu)[1]
        face = [0.3, fy - 0.06, 0.4, 0.12]
        k, spec = build("type_behind", self.content(faces=[face]))
        self.assertIn("faces (content)", k.meta["honesty"]["subject"]["face_region"])
        tb = k.meta["text_block"]
        self.assertNotAlmostEqual(tb["y"], y0, places=2)
        zone = mk.Cover(k, 480, 320).rect(face, (1.0, 1.04), pad=0.15)
        title = next(L for L in spec["layers"] if L.get("id", "").startswith("title"))
        rects = mk.text_block_rects(k, title["lines"], title["font"], title["size"], title.get("tracking", 0), title.get("case") == "upper",
                                    title["position"][0] * k.wu, title["position"][1] * k.hu, title["align"], title["leading"])
        self.assertFalse(any(rect_hit(r, zone) for r in rects))
        with self.assertRaises(mk.KitError) as e:          # pinning the text onto the face is refused
            build("type_behind", self.content(faces=[face], text_y=face_frame_y, align="center"))
        self.assertIn("face", str(e.exception))

    def test_an_object_subject_declared_without_faces_gets_no_assumed_face_region(self):
        k0, _ = build("type_behind", self.content())
        self.assertIn("assumed", k0.meta["honesty"]["subject"]["face_region"], "by default the top quarter of the subject box is protected")
        y0 = k0.meta["text_block"]["y"]
        k, spec = build("type_behind", self.content(faces="none", text_y=y0, align="center"))     # pinned where the assumed zone would refuse
        h = k.meta["honesty"]["subject"]
        self.assertIn("declared-none", h["face_source"])
        self.assertIn("object subject", h["face_region"])
        self.assertEqual(h["faces"], 0)

    def test_faces_from_a_detections_file(self):
        det = WORK["tmp"] / "dets.jsonl"
        det.write_text(json.dumps({"clip": "a", "t": 0, "w": 480, "h": 320, "faces": [[0.45, 0.15, 0.1, 0.2, 0.9]], "humans": []}) + "\n")
        k, _ = build("type_behind", self.content(detections=str(det)))
        self.assertEqual(k.meta["honesty"]["subject"]["faces"], 1)
        self.assertIn("detections", k.meta["honesty"]["subject"]["face_region"])

    def test_text_mostly_hidden_behind_the_subject_is_refused(self):
        wide, wcut = figure_pair(WORK["tmp"] / "wide", "wide", head=(0.5, 0.1, 0.05), body=(0.06, 0.12, 0.88, 0.88))
        with self.assertRaises(mk.KitError) as e:
            build("type_behind", {"text": "A long summer road home", "image": str(wide), "cutout": str(wcut)})
        self.assertIn("readable", str(e.exception))
        p, c = fixtures()
        with self.assertRaises(mk.KitError):           # a fixed position on a subject this wide is refused too
            build("type_behind", {"text": "Road", "image": str(wide), "cutout": str(wcut), "text_y": 0.6})

    def test_mismatched_cutout_and_no_subject_are_refused(self):
        p, _ = fixtures()
        small, scut = figure_pair(WORK["tmp"] / "small2", "s", w=240, h=160)
        with self.assertRaises(mk.KitError):
            build("cutout_depth", {"image": str(p), "cutout": str(scut)})
        empty = WORK["tmp"] / "empty-cut.png"
        sm.write_png(empty, 480, 320, bytes(480 * 320 * 4), 4)
        with self.assertRaises(mk.KitError) as e:
            build("cutout_depth", {"image": str(p), "cutout": str(empty)})
        self.assertIn("refused", str(e.exception))

    def test_subject_report_route_and_its_refusal(self):
        src, _ = figure_pair(WORK["tmp"] / "rep", "rep")
        rep = sm.isolate(src, runner=fake_runner(faces=[[0.45, 0.2, 0.1, 0.15, 0.9]]), cache=WORK["tmp"] / "cache-d")
        k, spec = build("cutout_depth", {"subject": rep["report"]})
        h = k.meta["honesty"]["subject"]
        self.assertEqual(h["mask_source"], "vision-instance")
        self.assertEqual(h["face_source"], ["vision"])
        self.assertAlmostEqual(k.meta["parallax"]["pivot"][1], 0.275, places=3)
        bad = WORK["tmp"] / "refused.json"
        bad.write_text(json.dumps({"refused": "no subject found"}))
        with self.assertRaises(mk.KitError):
            build("cutout_depth", {"subject": str(bad)})

    # ---- review regressions
    def test_an_opaque_cutout_is_refused_by_the_components(self):
        p, _ = fixtures()
        for comp in ("type_behind", "cutout_depth"):
            with self.subTest(comp), self.assertRaises(mk.KitError) as e:
                build(comp, {"text": "Summer road", "image": str(p), "cutout": str(p)})
            self.assertIn("transparency", str(e.exception))

    def test_a_multi_frame_detections_file_needs_a_time_and_uses_only_that_frame(self):
        det = WORK["tmp"] / "dets-multi.jsonl"
        det.write_text("\n".join(json.dumps(x) for x in (
            {"clip": "a", "t": 0.0, "faces": [[0.05, 0.05, 0.1, 0.1, 0.9], [0.8, 0.05, 0.1, 0.1, 0.9]], "humans": []},
            {"clip": "a", "t": 2.0, "faces": [[0.45, 0.15, 0.1, 0.2, 0.9]], "humans": []})) + "\n")
        with self.assertRaises(mk.KitError) as e:
            build("type_behind", self.content(detections=str(det)))
        self.assertIn("detections_t", str(e.exception))
        k, _ = build("type_behind", self.content(detections=str(det), detections_t=1.9))
        self.assertEqual(k.meta["honesty"]["subject"]["faces"], 1, "only the nearest frame's faces")

    def test_a_stale_subject_report_for_another_image_is_refused(self):
        src, _ = figure_pair(WORK["tmp"] / "stale", "stale")
        other, _ = figure_pair(WORK["tmp"] / "stale", "other", head=(0.3, 0.3, 0.1))
        rep = sm.isolate(src, runner=fake_runner(), cache=WORK["tmp"] / "cache-g")
        with self.assertRaises(mk.KitError) as e:
            build("cutout_depth", {"subject": rep["report"], "image": str(other)})
        self.assertIn("another image", str(e.exception))
        k, _ = build("cutout_depth", {"subject": rep["report"], "image": str(src)})
        self.assertEqual(k.meta["honesty"]["subject"]["mask_source"], "vision-instance")


# ====================================================================== macOS: Vision and the renderer
@needs_vision
class VisionRun(unittest.TestCase):
    def test_vision_on_a_generated_figure_succeeds_or_refuses_cleanly(self):
        d = WORK["tmp"] / "vision"
        d.mkdir(exist_ok=True)
        img = d / "figure.png"
        fig = "lt(hypot(X-480,Y-200),70)+between(X,400,560)*between(Y,270,640)"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x9fb7c8:s=960x640", "-vf",
                        f"geq=r='if({fig},200,80+X/12)':g='if({fig},60,140+Y/10)':b='if({fig},40,190)'", "-frames:v", "1", str(img)],
                       check=True, capture_output=True)
        truth = (math.pi * 70 * 70 + 160 * 370) / (960 * 640)
        try:
            rep = sm.isolate(img)
        except sm.SubjectRefused as e:              # Vision may not see a synthetic shape: the refusal must say why
            self.assertIn("no subject", str(e))
            return
        self.assertIn(rep["source"], ("vision-instance", "vision-person"))
        self.assertAlmostEqual(rep["coverage"], truth, delta=0.03)
        self.assertEqual(sm.image_size(rep["cutout"]), (960, 640))
        self.assertEqual(sm.image_size(rep["photo"]), (960, 640))
        self.assertLess(abs(rep["measured"]["coverage"] - rep["coverage"]), sm.COVERAGE_TOLERANCE)
        flat = d / "flat.png"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x808080:s=320x240", "-frames:v", "1", str(flat)],
                       check=True, capture_output=True)
        with self.assertRaises(sm.SubjectRefused):
            sm.isolate(flat)


@needs_render
class Rendered(unittest.TestCase):
    def render(self, component, content, size, spec_only=True, name=None):
        out = WORK["tmp"] / "renders" / (name or f"{component}_{size[0]}x{size[1]}")
        shutil.rmtree(out, ignore_errors=True)
        out.parent.mkdir(parents=True, exist_ok=True)
        c = WORK["tmp"] / f"content-{out.name}.json"
        c.write_text(json.dumps(content))
        mk.render_component(component, style_file(), c, out, size=size, spec_only=spec_only, do_preview=False)
        return out

    def test_strict_safe_area_check_in_both_orientations(self):
        p, c = fixtures()
        for comp, ct in (("type_behind", {"text": "Summer road", "image": str(p), "cutout": str(c)}),
                         ("cutout_depth", {"image": str(p), "cutout": str(c)})):
            for size in ((640, 360), (360, 640)):
                with self.subTest(component=comp, size=size):
                    out = self.render(comp, ct, size)
                    man = json.loads((out / "manifest.json").read_text())
                    self.assertEqual(man["honesty"]["subject"]["mask_source"], "supplied")
                    self.assertEqual(man["lifecycle"]["audit"], [])

    def test_the_cutout_covers_its_own_subject_in_the_photograph_to_the_last_frame(self):
        # photograph subject red, cut-out subject blue: if the pivot offset were wrong, red would show beside the blue
        p, c = figure_pair(WORK["tmp"] / "rb", "rb", head=(0.25, 0.3, 0.1), body=(0.2, 0.42, 0.1, 0.58), cut_rgb=(30, 60, 220))
        out = self.render("cutout_depth", {"image": str(p), "cutout": str(c), "depth": 0.06, "push": 0.04, "hold_s": 1.5},
                          (640, 360), spec_only=False, name="rb_v01")
        frame = WORK["tmp"] / "rb-last.png"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-sseof", "-0.05", "-i", str(out / "rb_v01.mov"), "-frames:v", "1",
                        "-pix_fmt", "rgb24", str(frame)], check=True, capture_output=True)
        w, h, ch, px = sm.read_png(frame)
        red = sum(1 for i in range(0, len(px), ch) if px[i] > 170 and px[i + 1] < 100 and px[i + 2] < 90)
        blue = sum(1 for i in range(0, len(px), ch) if px[i + 2] > 170 and px[i] < 90)
        self.assertGreater(blue, 2000)
        self.assertLess(red, 40, f"{red} red pixels: the photograph's subject shows beside its cut-out")


if __name__ == "__main__":
    unittest.main(verbosity=1)
