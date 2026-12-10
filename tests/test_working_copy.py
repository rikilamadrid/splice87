#!/usr/bin/env python3
"""Compatible working copies: progressive, CMYK, EXIF-rotated and duplicate pictures become verified baseline JPEG
or PNG copies with lineage, the originals untouched; preflight offers them and a native build (fake connector) places
them. Synthetic pictures written by tests/jpeg_fixtures.py only; no Adobe application.

    python3 tests/test_working_copy.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(HERE))
import jpeg_fixtures as J  # noqa: E402
import media_presence as mp  # noqa: E402
import working_copy as wc  # noqa: E402
import test_build_resume as tb  # noqa: E402
from test_build_resume import setUpModule, tearDownModule  # noqa: E402,F401
from test_media_presence import jpeg as broken_jpeg  # noqa: E402

FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
CMYK_PROFILE = "/System/Library/ColorSync/Profiles/Generic CMYK Profile.icc"


def rgb(path, w, h):
    """Decoded RGB pixels of a picture scaled to w x h (orientation tags ignored: copies carry none)."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-noautorotate", "-i", str(path), "-vf", f"scale={w}:{h}",
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True)
    px = r.stdout
    return [[tuple(px[(y * w + x) * 3:(y * w + x) * 3 + 3]) for x in range(w)] for y in range(h)]


def reddish(p):
    return p[0] > 180 and p[2] < 80


def bluish(p):
    return p[2] > 180 and p[0] < 80


def snapshot(path):
    st = Path(path).stat()
    return Path(path).read_bytes(), st.st_mtime_ns, st.st_mode


@unittest.skipUnless(FFMPEG, "ffmpeg")
class Copies(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-wc-")).resolve()
        self.root = self.tmp / "Film"
        self.root.mkdir()
        self.src = self.tmp / "src"
        self.src.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, name, data):
        p = self.src / name
        p.write_bytes(data)
        return p

    def test_the_fixtures_are_what_they_claim(self):
        self.assertEqual(mp.jpeg_structure(J.jpeg(J.halves(), progressive=True))[0], "progressive-jpeg")
        self.assertEqual(mp.jpeg_structure(J.jpeg([[(0, 255, 255, 0)] * 2] * 2, cmyk=True))[0], "cmyk-jpeg")
        self.assertEqual(mp.jpeg_structure(J.jpeg(J.halves()))[0], "ok")
        for name, data in (("p.jpg", J.jpeg(J.halves(), progressive=True)),
                           ("c.jpg", J.jpeg([[(0, 255, 255, 0)] * 2] * 2, cmyk=True))):
            self.assertTrue(mp.decode_one_frame(self.write(name, data)), name)

    def test_a_progressive_jpeg_gets_a_baseline_copy_and_the_original_is_untouched(self):
        p = self.write("shot.jpg", J.jpeg(J.halves(), progressive=True))
        before = snapshot(p)
        got = wc.make(self.root, p, reason="progressive-jpeg")
        self.assertEqual(snapshot(p), before, "the original must not change")
        copy = Path(got["path"])
        self.assertEqual(copy.name, "shot.jpg", "the copy keeps the name the plan and Premiere use")
        self.assertTrue(copy.is_relative_to(self.root / ".film-editor" / "working-copies"))
        self.assertEqual(mp.jpeg_structure(copy.read_bytes())[0], "ok")
        self.assertEqual(mp.preflight_file(copy), [])
        self.assertEqual(got["label"], wc.DECODER)
        self.assertEqual((got["tool"], got["converted"], got["reused"]), ("ffmpeg", True, False))
        px = rgb(copy, 2, 1)
        self.assertTrue(reddish(px[0][0]) and bluish(px[0][1]), px)
        # provenance through intent.py lineage: source path and hash -> copy hash, tool, parameters
        lineage = json.loads((self.root / ".film-editor" / "lineage.json").read_text())["derived"]
        rec = lineage[got["sha256"]]
        self.assertEqual(rec["path"], str(copy))
        (entry,) = rec["sources"]
        self.assertEqual((entry["path"], entry["sha256"]), (str(p), wc.sha256(p)))
        self.assertIn("ffmpeg", entry["tool"])
        self.assertEqual(entry["parameters"]["format"], "jpeg")
        self.assertEqual(entry["parameters"]["reason"], "progressive-jpeg")
        self.assertFalse(entry["parameters"]["autorotate"])
        index = json.loads((self.root / ".film-editor" / "working-copies.json").read_text())
        self.assertEqual(list(index["sources"]), [wc.sha256(p)])

    def test_a_cmyk_jpeg_becomes_rgb(self):
        p = self.write("print.jpg", J.jpeg([[(0, 255, 255, 0)] * 4] * 2, cmyk=True))
        got = wc.make(self.root, p, reason="cmyk-jpeg")
        data = Path(got["path"]).read_bytes()
        self.assertEqual(mp.jpeg_structure(data)[0], "ok")
        sof = data.index(b"\xff\xc0")
        self.assertEqual(data[sof + 9], 3, "three components: RGB (YCbCr), not CMYK")
        self.assertEqual(wc.jpeg_info(data)[("w")], 32)
        (entry,) = self.lineage(got)
        self.assertIn("without a colour profile", entry["parameters"]["colour_conversion"])

    def lineage(self, got):
        return json.loads((self.root / ".film-editor" / "lineage.json").read_text())["derived"][got["sha256"]]["sources"]

    @unittest.skipUnless(shutil.which("sips") and Path(CMYK_PROFILE).is_file(), "macOS sips and its CMYK profile")
    def test_a_cmyk_jpeg_with_an_icc_profile_converts_through_it(self):
        icc = Path(CMYK_PROFILE).read_bytes()
        cyan_magenta = [[(0, 255, 255, 255) if c < 2 else (255, 0, 255, 255) for c in range(4)] for _ in range(2)]
        p = self.write("profiled.jpg", J.jpeg(cyan_magenta, cmyk=True, icc=icc, exif_payload=J.exif(6)))
        before = snapshot(p)
        got = wc.make(self.root, p, reason="cmyk-jpeg")
        self.assertEqual(snapshot(p), before)
        self.assertEqual(got["tool"], "sips+ffmpeg")
        info = wc.jpeg_info(Path(got["path"]).read_bytes())
        self.assertEqual((info["w"], info["h"], info["components"], info["orientation"]), (16, 32, 3, 1))
        (entry,) = self.lineage(got)
        self.assertIn("embedded ICC profile matched to sRGB", entry["parameters"]["colour_conversion"])
        # the profile changes the colours: the result differs from ffmpeg's profile-less conversion
        naive = self.write("naive.jpg", J.jpeg(cyan_magenta, cmyk=True, exif_payload=J.exif(6)))
        plain = wc.make(self.root, naive, reason="cmyk-jpeg")
        self.assertNotEqual(rgb(got["path"], 1, 2), rgb(plain["path"], 1, 2))

    def test_a_cmyk_jpeg_with_an_icc_profile_is_refused_without_sips(self):
        p = self.write("profiled.jpg", J.jpeg([[(0, 255, 255, 0)] * 4] * 2, cmyk=True, icc=b"\0" * 128))
        real = wc.available
        wc.available = lambda tool: tool != "sips" and real(tool)
        try:
            with self.assertRaisesRegex(wc.CopyError, "ICC profile needs sips"):
                wc.make(self.root, p, reason="cmyk-jpeg")
        finally:
            wc.available = real
        self.assertIsNone(wc.lookup(self.root, p))

    def test_a_fallback_converter_that_writes_a_damaged_picture_is_refused(self):
        # an image ffmpeg cannot read (a HEIC, say) goes to sips; whatever sips writes must decode strictly at size
        p = self.write("phone.heic", b"\0\0\0\x18ftypheic" + b"\0" * 200)
        good = J.jpeg(J.halves())
        outputs = {"damaged": good[:-30] + b"\xff\xd9", "resized": J.jpeg(J.halves(cols=2))}
        real = (wc.describe, wc.available, wc.convert_sips)
        wc.describe = lambda path: dict(kind="heic", w=32, h=16, orientation=1, oriented=[32, 16])
        wc.available = lambda tool: True
        try:
            for case, data in outputs.items():
                with self.subTest(case=case):
                    wc.convert_sips = lambda src, out, fmt, info, data=data: (Path(out).write_bytes(data) and None) \
                        or ("sips", {"colour_conversion": "test"})
                    with self.assertRaises(wc.CopyError) as caught:
                        wc.make(self.root, p, reason="undecodable")
                    self.assertIn("sips", str(caught.exception))
            self.assertEqual(list((self.root / ".film-editor").glob("working-copies/*")), [])
        finally:
            wc.describe, wc.available, wc.convert_sips = real

    def test_exif_orientation_is_applied_and_dimensions_are_checked(self):
        # stored 32x16, left red, right blue. Orientation 6 shows it rotated clockwise: red on top.
        for orientation, top in ((6, reddish), (8, bluish)):
            with self.subTest(orientation=orientation):
                p = self.write(f"phone{orientation}.jpg",
                               J.jpeg(J.halves(), progressive=True, exif_payload=J.exif(orientation)))
                got = wc.make(self.root, p, reason="progressive-jpeg")
                info = wc.jpeg_info(Path(got["path"]).read_bytes())
                self.assertEqual((info["w"], info["h"], info["orientation"]), (16, 32, 1))
                px = rgb(got["path"], 1, 2)
                self.assertTrue(top(px[0][0]), px)
        # a copy whose dimensions disagree with the original is never kept
        self.assertIn("16x32", wc.verify_copy(got["path"], "jpeg", [32, 16]) or "")

    def test_a_png_or_alpha_source_and_a_mislabelled_file(self):
        p = self.write("named.jpg", tb.PNG)                       # PNG bytes under a JPEG name
        (f,) = mp.preflight_file(p, decode=False)
        self.assertEqual(f["id"], "not-an-image")
        got = wc.resolve(self.root, str(p), [f])
        self.assertEqual(Path(got["path"]).name, "named.jpg")
        self.assertEqual(mp.preflight_file(got["path"]), [])
        q = self.write("prog.png", J.jpeg(J.halves(), progressive=True))   # a progressive JPEG named .png
        got = wc.make(self.root, q, reason="progressive-jpeg")
        self.assertEqual(Path(got["path"]).read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(mp.preflight_file(got["path"]), [])

    def test_duplicates_are_converted_once(self):
        data = J.jpeg(J.halves(), progressive=True)
        a, b = self.write("a.jpg", data), self.write("b.jpg", data)
        calls = []
        real = wc.convert_ffmpeg
        wc.convert_ffmpeg = lambda *args: calls.append(args[0]) or real(*args)
        try:
            first = wc.make(self.root, a, reason="progressive-jpeg")
            again = wc.resolve(self.root, str(a), mp.preflight_file(a))
            twin = wc.make(self.root, b, reason="progressive-jpeg")
        finally:
            wc.convert_ffmpeg = real
        self.assertEqual(calls, [a], "the same bytes are converted once")
        self.assertTrue(again["reused"])
        self.assertEqual(again["path"], first["path"])
        self.assertFalse(twin["converted"])
        self.assertEqual(twin["sha256"], first["sha256"])
        self.assertEqual(Path(twin["path"]).name, "b.jpg")
        index = json.loads((self.root / ".film-editor" / "working-copies.json").read_text())
        (rec,) = index["sources"].values()
        self.assertEqual(sorted(Path(x).name for x in rec["source_paths"]), ["a.jpg", "b.jpg"])
        lineage = json.loads((self.root / ".film-editor" / "lineage.json").read_text())["derived"]
        self.assertEqual(sorted(Path(s["path"]).name for s in lineage[first["sha256"]]["sources"]), ["a.jpg", "b.jpg"])

    def test_a_changed_copy_is_not_trusted_and_is_made_again(self):
        p = self.write("x.jpg", J.jpeg(J.halves(), progressive=True))
        got = wc.make(self.root, p)
        os.chmod(got["path"], 0o644)
        Path(got["path"]).write_bytes(J.jpeg(J.halves()))
        self.assertIsNone(wc.lookup(self.root, p))
        again = wc.make(self.root, p)
        self.assertEqual(again["sha256"], got["sha256"])
        self.assertTrue(again["converted"])

    def test_a_damaged_source_is_refused_not_concealed(self):
        p = self.write("bad.jpg", broken_jpeg(sof=0xC2))
        with self.assertRaises(wc.CopyError):
            wc.make(self.root, p)
        self.assertEqual(list((self.root / ".film-editor").glob("working-copies/*")), [], "nothing half-made is kept")
        self.assertIsNone(wc.lookup(self.root, p))

    def test_only_native_evidence_sets_adobe_verified(self):
        p = self.write("v.jpg", J.jpeg(J.halves(), progressive=True))
        got = wc.make(self.root, p)
        self.assertEqual(got["label"], wc.DECODER)
        good = dict(status="native-verified", app="Premiere Pro", app_version="26.0", at="2026-12-10T10:00:00Z",
                    file_sha256=got["sha256"], observed="imported without a dialog")
        for bad in (dict(good, file_sha256="0" * 64), dict(good, status="decoded"), dict(good, app="ffmpeg"),
                    dict(good, app_version=""), {k: v for k, v in good.items() if k != "at"}):
            with self.assertRaises(wc.CopyError):
                wc.attach_native(self.root, got["path"], bad)
        self.assertEqual(wc.lookup(self.root, p)["label"], wc.DECODER)
        ev = self.tmp / "evidence.json"
        ev.write_text(json.dumps(good))
        r = subprocess.run([sys.executable, str(SCRIPTS / "working_copy.py"), "native", "--project", str(self.root),
                            "--copy", got["path"], "--evidence", str(ev)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(wc.lookup(self.root, p)["label"], wc.ADOBE)
        # remaking the copy from changed bytes would not carry the evidence: it names exact bytes
        self.assertFalse(wc.native_ok(good, "f" * 64))

    def test_the_cli_makes_reports_and_refuses_what_a_copy_cannot_fix(self):
        p = self.write("p.jpg", J.jpeg(J.halves(), progressive=True))
        ok = self.write("ok.jpg", J.jpeg(J.halves()))
        cut = self.write("cut.jpg", J.jpeg(J.halves())[:-40])
        cmd = [sys.executable, str(SCRIPTS / "working_copy.py"), "make", "--project", str(self.root), "--json"]
        r = subprocess.run(cmd + [str(p), str(ok)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = json.loads(r.stdout)
        self.assertEqual([x["status"] for x in rows], ["made", "compatible"])
        r = subprocess.run(cmd + [str(p), str(cut)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertEqual([x["status"] for x in json.loads(r.stdout)], ["reused", "refused"])
        r = subprocess.run([sys.executable, str(SCRIPTS / "working_copy.py"), "status", "--project", str(self.root),
                            "--json"], capture_output=True, text=True)
        self.assertEqual([x["label"] for x in json.loads(r.stdout)], [wc.DECODER])


@unittest.skipUnless(FFMPEG, "ffmpeg")
class Preflight(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-wcp-")).resolve()
        self.root = self.tmp / "Film"
        self.root.mkdir()
        self.pic = self.tmp / "p.jpg"
        self.pic.write_bytes(J.jpeg(J.halves(), progressive=True))
        self.plan = self.tmp / "plan.json"
        self.plan.write_text(json.dumps(dict(video=[dict(kind="img", id="a", src="p.jpg", path=str(self.pic),
                                                         t0=0, t1=2)])))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def preflight(self, *extra):
        r = subprocess.run([sys.executable, str(SCRIPTS / "media_presence.py"), "preflight", "--plan", str(self.plan),
                            *extra], capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    def test_preflight_offers_makes_and_then_uses_the_copy(self):
        rc, out = self.preflight()
        self.assertEqual(rc, 2)
        self.assertIn("progressive-jpeg", out)
        rc, out = self.preflight("--project", str(self.root))
        self.assertEqual(rc, 2, "without --make-copies nothing is written")
        self.assertIn("working_copy.py make --project", out)
        self.assertFalse((self.root / ".film-editor" / "working-copies.json").exists())
        rc, out = self.preflight("--project", str(self.root), "--make-copies")
        self.assertEqual(rc, 0, out)
        self.assertIn("working copy (decoder-compatible)", out)
        self.assertIn("(made now)", out)
        rc, out = self.preflight("--project", str(self.root))
        self.assertEqual(rc, 0, out)
        self.assertNotIn("made now", out)

    def test_findings_a_copy_cannot_fix_stay(self):
        cut = self.tmp / "cut.jpg"
        cut.write_bytes(J.jpeg(J.halves())[:-40])
        plan = json.loads(self.plan.read_text())
        plan["video"].append(dict(kind="img", id="b", src="cut.jpg", path=str(cut), t0=2, t1=4))
        self.plan.write_text(json.dumps(plan))
        rc, out = self.preflight("--project", str(self.root), "--make-copies")
        self.assertEqual(rc, 2)
        self.assertIn("truncated", out)
        self.assertNotIn("progressive-jpeg:", out)


@unittest.skipUnless(FFMPEG, "ffmpeg")
class NativeBuildUsesTheCopy(tb.Base):
    """Through the real builder against the fake connector."""

    def test_the_build_places_the_copy_and_keeps_the_original(self):
        g1 = self.media / "g1.png"
        g1.write_bytes(J.jpeg(J.halves(), progressive=True, exif_payload=J.exif(6)))     # the bytes decide
        before = snapshot(g1)
        rc, out, err = self.build("--working-copies")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("uses a working copy (decoder-compatible, progressive-jpeg)", err)
        self.assertEqual(snapshot(g1), before)
        item = self.fake()["items"]["g1.png"]
        copy = Path(item["mediaPath"])
        self.assertNotEqual(copy, g1)
        self.assertTrue(copy.is_relative_to(self.project / ".film-editor" / "working-copies"))
        self.assertEqual(copy.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(wc.png_info(copy.read_bytes())[("w")], 16, "orientation applied")
        report = json.loads((self.tmp / "build_Test_v01.json").read_text())
        (used,) = report["working_copies"]
        self.assertEqual((used["src"], used["original"], used["label"]), ("g1.png", str(g1), wc.DECODER))
        index = self.project / ".film-editor" / "working-copies.json"
        made = index.read_text()
        rc, out, err = self.build("--resume", "--working-copies")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(index.read_text(), made, "a resume reuses the verified copy: no second conversion")
        self.assertEqual(self.fake()["items"]["g1.png"]["mediaPath"], str(copy))

    def test_by_default_the_build_refuses_and_names_the_option(self):
        (self.media / "g1.png").write_bytes(J.jpeg(J.halves(), progressive=True))
        for n, extra in enumerate(((), ("--no-working-copies",))):  # the old flag is accepted and changes nothing
            with self.subTest(extra=extra):
                rc, out, err = self.build(*extra, name=f"Test v0{n + 1}")
                self.assertEqual(rc, 2, out + err)
                self.assertIn("progressive", err)
                self.assertIn("--working-copies", err)
                self.assertEqual(self.mutations(), [])
                self.assertFalse((self.project / ".film-editor" / "working-copies.json").exists())

    def test_a_substitution_is_journaled_even_when_the_build_then_fails(self):
        g1 = self.media / "g1.png"
        g1.write_bytes(J.jpeg(J.halves(), progressive=True))
        (self.media / "g2.png").write_bytes(tb.PNG[:-12])                 # cut short: no copy can fix this
        rc, out, err = self.build("--working-copies")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("g2.png: the file ends before its image data does", err)
        self.assertEqual(self.mutations(), [])
        (rec,) = [r for r in self.journal("Test v01") if r.get("ev") == "working-copy"]
        self.assertEqual((rec["src"], rec["original"], rec["label"], rec["reason"]),
                         ("g1.png", str(g1), wc.DECODER, "progressive-jpeg"))
        self.assertTrue(Path(rec["copy"]).is_file())


if __name__ == "__main__":
    unittest.main()
