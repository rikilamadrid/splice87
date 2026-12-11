#!/usr/bin/env python3
"""Signature looks (scripts/style_looks.py) measured on generated media: riso halftone plates and misregistration, the
pixel framebuffer's palette and flat cells, CRT scanlines, curvature and afterglow, the glyph grid's density ramp, the
light table's loupe magnification and the pop-up card's foreshortening, on stills and clips. ffmpeg only (no Swift);
the style-frame integration test renders kit frames and needs macOS.

    python3 tests/test_style_looks.py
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
import creative_styles as cs  # noqa: E402
import style_looks as sl  # noqa: E402

HAVE_FF = bool(shutil.which("ffmpeg")) and bool(shutil.which("ffprobe"))
CAN_RENDER = platform.system() == "Darwin" and bool(shutil.which("swiftc")) and HAVE_FF
needs_ff = unittest.skipUnless(HAVE_FF, "needs ffmpeg")
TMP = {}
PAL = {"ground": "#F4EEE2", "ink": "#1F3F7A", "subject": "#FF48B0", "accent": "#0078BF", "muted": "#758099",
       "counter": "#0078BF"}


def setUpModule():
    TMP["d"] = Path(tempfile.mkdtemp(prefix="fe-looks-"))
    TMP["home"] = os.environ.get("FILM_EDITOR_HOME")
    os.environ["FILM_EDITOR_HOME"] = str(TMP["d"] / "home")


def tearDownModule():
    shutil.rmtree(TMP["d"], ignore_errors=True)
    if TMP["home"] is None:
        os.environ.pop("FILM_EDITOR_HOME", None)
    else:
        os.environ["FILM_EDITOR_HOME"] = TMP["home"]


def gen(name, lavfi, still=True, seconds=1):
    p = TMP["d"] / name
    args = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", lavfi]
    args += ["-frames:v", "1"] if still else ["-t", str(seconds), "-pix_fmt", "yuv420p"]
    subprocess.run(args + [str(p)], check=True)
    return p


def rgb(path, frame=None):
    """(w, h, bytes) of one frame as rgb24."""
    w, h, _, _ = sl.probe(path)
    vf = [] if frame is None else ["-vf", f"select=eq(n\\,{frame})"]
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), *vf, "-frames:v", "1", "-f", "rawvideo",
                        "-pix_fmt", "rgb24", "-"], capture_output=True, check=True)
    return w, h, r.stdout


def gray_frames(path):
    w, h, _, _ = sl.probe(path)
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                       capture_output=True, check=True)
    n = w * h
    return [r.stdout[i:i + n] for i in range(0, len(r.stdout) - n + 1, n)], w, h


def px(data, w, x, y):
    o = (y * w + x) * 3
    return tuple(data[o:o + 3])


def hexrgb(h):
    return tuple(int(h.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))


@needs_ff
class Bounded(unittest.TestCase):
    """No look may leave ffmpeg running: every call has a frame bound and a wall-clock timeout. Each check runs in a
    child process under its own timeout, so a regression fails here instead of hanging the suite."""

    def child(self, code, limit=90, env=None):
        e = dict(os.environ, **(env or {}))
        try:
            return subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(ROOT / 'scripts')!r})\n" + code],
                                  capture_output=True, text=True, timeout=limit, env=e)
        except subprocess.TimeoutExpired:
            self.fail(f"still running after {limit} s: an unbounded ffmpeg call")

    def test_an_endless_input_is_stopped_with_a_clear_error(self):
        # a generated colour source never ends; before the timeout existed this call ran forever
        r = self.child("import style_looks as sl\n"
                       "try:\n    sl._ff('-f', 'lavfi', '-i', 'color=s=16x16', '-f', 'null', '-')\n    print('FINISHED')\n"
                       "except sl.LookError as e:\n    print('STOPPED', e)\n", limit=40, env={"SPLICE87_FFMPEG_TIMEOUT_S": "2"})
        self.assertIn("STOPPED", r.stdout, r.stderr[-500:])
        self.assertIn("did not finish within 2 s", r.stdout)

    def test_every_call_has_a_frame_bound_and_a_timeout(self):
        clip = gen("bounded.mp4", "testsrc2=s=320x180:r=30", still=False, seconds=0.5)
        photo = gen("bounded.png", "testsrc2=s=320x180")
        calls = []
        real = sl.subprocess.run

        def rec(args, *a, **kw):
            calls.append((list(args), kw.get("timeout")))
            return real(args, *a, **kw)
        sl.subprocess.run = rec
        try:
            for look in sl.LOOKS:
                for src, ext in ((clip, "mp4"), (photo, "png")):
                    # seconds past the clip's end: the case that once left a pop-up render running for hours
                    sl.apply(look, src, TMP["d"] / f"bounded-{look}.{ext}", None, PAL, seconds=5 if ext == "mp4" else None)
                    if ext == "mp4":
                        self.assertEqual(sl.probe(TMP["d"] / f"bounded-{look}.{ext}")[3] <= 0.6, True, look)
        finally:
            sl.subprocess.run = real
        self.assertTrue(calls)
        for args, timeout in calls:
            self.assertIsNotNone(timeout, args[:6])
            if Path(args[0]).name == "ffmpeg":
                self.assertIn("-frames:v", args, " ".join(map(str, args))[:400])
            graph = " ".join(map(str, args))
            for part in graph.split(";"):
                if "overlay=" in part:
                    self.assertIn("shortest=1", part, part[:300])


class Parameters(unittest.TestCase):
    def test_every_look_is_listed_and_unknowns_refused(self):
        self.assertEqual(set(sl.LOOKS), {"riso", "pixel", "crt", "glyph", "ascii-crt", "light-table", "popup"})
        with self.assertRaises(sl.LookError):
            sl.check_params("riso", {"nope": 1})
        with self.assertRaises(sl.LookError):
            sl.check_params("riso", {"misreg_px": 40})
        with self.assertRaises(sl.LookError):
            sl.check_params("blur", {})
        with self.assertRaises(sl.LookError):
            sl.check_params("glyph", {"ink": "green"})

    def test_styles_name_their_look_and_stay_experimental(self):
        styles = cs.load_all()
        self.assertEqual(cs.check(styles), [])
        want = {"risograph": "riso", "ascii-crt": "ascii-crt", "pixel-rpg": "pixel", "archive-light-table": "light-table",
                "paper-popup": "popup"}
        for sid, look in want.items():
            look_id, params, pal, where = sl.for_style(styles[sid])
            self.assertEqual(look_id, look, sid)
            # rendering is not acceptance: the director has not reviewed these looks yet
            self.assertEqual(styles[sid]["status"], "experimental", sid)
            self.assertIn("style_looks.py", styles[sid]["validation"], sid)
        self.assertEqual(sl.for_style(styles["ascii-crt"])[1]["ink"], styles["ascii-crt"]["palette"]["sets"][0]["ink"])

    def test_check_catches_a_broken_look(self):
        styles = cs.load_all()
        styles["risograph"] = dict(styles["risograph"], look={"id": "riso", "params": {"dot_px": 99}})
        self.assertTrue(any("risograph: look" in p for p in cs.check(styles)))


@needs_ff
class Riso(unittest.TestCase):
    def test_flat_grey_becomes_two_halftone_plates_over_paper(self):
        src = gen("grey.png", "color=c=0x8a8a8a:s=480x270")
        out = TMP["d"] / "riso_grey.png"
        rec = sl.apply("riso", src, out, {"grain": 0}, PAL)
        self.assertEqual(rec["inks"]["plate_b"], PAL["subject"])
        w, h, d = rgb(out)
        P, A, B = hexrgb(PAL["ground"]), hexrgb(PAL["ink"]), hexrgb(PAL["subject"])
        AB = tuple(round(a * b / 255) for a, b in zip(A, B))
        refs = {"paper": P, "a": A, "b": B, "ab": AB}
        counts = dict.fromkeys(refs, 0)
        for i in range(0, len(d), 3):
            c = d[i:i + 3]
            k = min(refs, key=lambda r: sum((x - y) ** 2 for x, y in zip(c, refs[r])))
            counts[k] += 1
        total = len(d) // 3
        for k, n in counts.items():                       # paper, each ink and their overprint all appear: dots, not a tint
            self.assertGreater(n / total, 0.02, (k, counts))
        lum = [sum(d[i:i + 3]) / 3 for i in range(0, len(d), 3)]
        mean = sum(lum) / len(lum)
        self.assertGreater((sum((v - mean) ** 2 for v in lum) / len(lum)) ** 0.5, 25)

    def test_second_plate_is_misregistered(self):
        # a black bar on white paper: both plates print the bar; the misregistered subject plate shows as a pink sliver
        # (subject ink alone, outside plate A) beside the bar's right edge, as wide as the shift
        src = gen("bar.png", "color=c=white:s=600x1080,drawbox=x=200:y=0:w=200:h=1080:color=black:t=fill")
        sliver = {}
        for mis in (0, 6):
            out = TMP["d"] / f"riso_bar_{mis}.png"
            sl.apply("riso", src, out, {"grain": 0, "misreg_px": mis}, PAL)
            w, h, d = rgb(out)
            cols = 0
            for x in range(380, 440):
                pinks = sum(1 for y in range(300, 700, 2) if (lambda c: c[0] > 180 and c[1] < 140)(px(d, w, x, y)))
                cols += pinks > 60
            sliver[mis] = cols
        self.assertLessEqual(sliver[0], 1)
        want = 6 * 600 / 1080 * 1.6                            # misreg_px is at a 1080 short side (x 1.6); here 600
        self.assertGreaterEqual(sliver[6], round(want) - 1)
        self.assertLessEqual(sliver[6], round(want) + 2)

    def test_clip_jitters_a_pixel_and_keeps_length(self):
        src = gen("grey.mp4", "color=c=0x8a8a8a:s=160x90:r=30", still=False, seconds=0.5)
        out = TMP["d"] / "riso.mp4"
        sl.apply("riso", src, out, {"grain": 0}, PAL)
        frames, w, h = gray_frames(out)
        self.assertEqual(len(frames), 15)
        self.assertNotEqual(frames[0], frames[6])            # the plate moves at 12 fps


@needs_ff
class Pixel(unittest.TestCase):
    def test_palette_only_and_flat_cells(self):
        src = gen("grad.png", "gradients=s=640x360:c0=0x203050:c1=0xe8c890:seed=3")
        out = TMP["d"] / "pixel.png"
        rec = sl.apply("pixel", src, out, {"cell_px": 8}, PAL)
        allowed = {hexrgb(c) for c in rec["palette"]}
        w, h, d = rgb(out)
        self.assertEqual((w, h), (640, 360))
        seen = {tuple(d[i:i + 3]) for i in range(0, len(d), 3)}
        self.assertTrue(seen <= allowed, seen - allowed)
        self.assertGreaterEqual(len(seen), 3)
        c = rec["cell_px"]
        for y in (40, 180, 300):                              # colour runs along a row are whole cells
            row = [px(d, w, x, y) for x in range(w)]
            runs, n = [], 1
            for a, b in zip(row, row[1:]):
                if a == b:
                    n += 1
                else:
                    runs.append(n)
                    n = 1
            self.assertGreaterEqual(min(runs[1:] or [c]), c - 1, (y, runs[:12]))

    def test_clip_steps_at_twelve_fps(self):
        src = gen("move.mp4", "testsrc2=s=160x90:r=30", still=False, seconds=1)
        out = TMP["d"] / "pixel.mp4"
        sl.apply("pixel", src, out, {"cell_px": 4, "step_fps": 12}, PAL)
        frames, _, _ = gray_frames(out)
        self.assertEqual(len(frames), 30)
        # a repeated frame survives lossy encoding as (nearly) the same picture; a new step differs clearly
        changes = sum(1 for a, b in zip(frames, frames[1:]) if sum(abs(x - y) for x, y in zip(a, b)) / len(a) > 1.0)
        self.assertLessEqual(changes, 13)
        self.assertGreaterEqual(changes, 9)


@needs_ff
class Crt(unittest.TestCase):
    def test_scanlines_curvature_and_dark_corners(self):
        src = gen("flat.png", "color=c=0xa0a0a0:s=640x360")
        out = TMP["d"] / "crt.png"
        rec = sl.apply("crt", src, out, {"bloom": 0, "mask": 0, "curve": 0}, None)
        per = rec["scanline_period_px"]
        frames, w, h = gray_frames(out)
        g = frames[0]
        rows = [sum(g[y * w + w // 3: y * w + 2 * w // 3]) / (w // 3) for y in range(h // 3, 2 * h // 3)]
        dark = [v for i, v in enumerate(rows) if (i + h // 3) % per == per - 1]
        lit = [v for i, v in enumerate(rows) if (i + h // 3) % per != per - 1]
        self.assertLess(sum(dark) / len(dark), 0.8 * sum(lit) / len(lit))
        curved = TMP["d"] / "crt_curved.png"
        sl.apply("crt", src, curved, {"curve": 0.12}, None)
        g, w, h = (lambda f: (f[0][0], f[1], f[2]))(gray_frames(curved))
        self.assertLess(g[0], 12)                             # barrel curvature leaves the corners dark
        self.assertGreater(g[(h // 2) * w + w // 2], 80)

    def test_clip_afterglow_holds_a_flash(self):
        src = TMP["d"] / "flash.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=160x90:r=30:d=1",
                        "-vf", "drawbox=x=0:y=0:w=160:h=90:color=white:t=fill:enable='eq(n,10)'", "-pix_fmt", "yuv420p",
                        str(src)], check=True)
        glow, plain = TMP["d"] / "crt_glow.mp4", TMP["d"] / "crt_plain.mp4"
        sl.apply("crt", src, glow, {"afterglow": 0.85, "curve": 0}, None)
        sl.apply("crt", src, plain, {"afterglow": 0, "curve": 0}, None)
        fg, w, h = gray_frames(glow)
        fp, _, _ = gray_frames(plain)
        mid = lambda f: f[(h // 2) * w + w // 2]   # noqa: E731
        self.assertGreater(mid(fg[13]), mid(fp[13]) + 40)
        self.assertGreater(mid(fg[10]), 120)


@needs_ff
class Glyph(unittest.TestCase):
    def test_density_follows_brightness_in_two_colours(self):
        src = gen("ramp.png", "color=c=black:s=640x360,format=yuv444p,geq=lum='X*255/W':cb=128:cr=128")
        out = TMP["d"] / "glyph.png"
        p = {"ink": "#7CFF9B", "ground": "#05140A"}
        rec = sl.apply("glyph", src, out, p, None)
        self.assertGreater(rec["grid"][0], 20)
        w, h, d = rgb(out)
        cols = {tuple(d[i:i + 3]) for i in range(0, len(d), 3)}
        self.assertEqual(cols, {hexrgb(p["ink"]), hexrgb(p["ground"])})
        ink = hexrgb(p["ink"])
        thirds = [0, 0, 0]
        for y in range(h):
            for x in range(0, w, 2):
                if px(d, w, x, y) == ink:
                    thirds[min(2, x * 3 // w)] += 1
        self.assertLess(thirds[0], thirds[1])
        self.assertLess(thirds[1], thirds[2])

    def test_ascii_crt_clip(self):
        src = gen("bars.mp4", "testsrc2=s=192x108:r=30", still=False, seconds=0.4)
        out = TMP["d"] / "ascii.mp4"
        rec = sl.apply("ascii-crt", src, out, None, None)
        frames, w, h = gray_frames(out)
        self.assertEqual((w, h, len(frames)), (192, 108, 12))
        self.assertGreaterEqual(sum(1 for n in rec["chars"].values() if n), 5)     # the picture spans the ramp


@needs_ff
class LightTable(unittest.TestCase):
    def test_loupe_magnifies_and_the_table_is_backlit(self):
        src = gen("check.png", "color=c=white:s=800x450,geq=lum='if(mod(floor(X/8)+floor(Y/8),2),30,230)':cb=128:cr=128")
        out = TMP["d"] / "table.png"
        rec = sl.apply("light-table", src, out, {"at": 0.5, "mag": 2.2}, None)
        w, h, d = rgb(out)
        R = rec["loupe_r_px"]
        cx, cy = int((0.32 + (0.66 - 0.32) * 0.5) * w), int((0.4 + (0.6 - 0.4) * 0.5) * h)

        def transitions(x0, x1, y):
            row = [sum(px(d, w, x, y)) > 384 for x in range(x0, x1)]
            return sum(1 for a, b in zip(row, row[1:]) if a != b)
        inside = transitions(cx - R // 2, cx + R // 2, cy)
        outside = transitions(cx - R // 2, cx + R // 2, cy - R - 20)
        self.assertGreater(outside, 0)
        ratio = outside / max(1, inside)
        self.assertGreater(ratio, 1.6)
        self.assertLess(ratio, 3.2)
        edge, corner = px(d, w, 4, h // 2), px(d, w, 4, 4)
        self.assertGreater(min(edge), 200)                    # the table around the transparency is lit
        self.assertLess(sum(corner), sum(edge))               # ... brightest in the middle, falling off to the corners


@needs_ff
class Popup(unittest.TestCase):
    def _card(self, at):
        src = gen("red.png", "color=c=0xd02020:s=640x360")
        out = TMP["d"] / f"popup_{at}.png"
        rec = sl.apply("popup", src, out, {"at": at, "blur": 0}, None)
        w, h, d = rgb(out)
        rows = []
        for y in range(h):
            xs = [x for x in range(0, w) if (lambda c: c[0] > 150 and c[1] < 80)(px(d, w, x, y))]
            if xs:
                rows.append((y, max(xs) - min(xs)))
        return rec, rows

    def test_card_rises_foreshortened_then_stands(self):
        rec_low, low = self._card(0.15)
        rec_up, up = self._card(1.0)
        self.assertLess(len(low), 0.6 * len(up))              # lower card: shorter on screen
        self.assertLess(low[2][1], low[-3][1] - 6)            # its far edge is narrower: perspective
        self.assertLessEqual(abs(up[2][1] - up[-3][1]), 3)    # upright: a flat rectangle
        self.assertAlmostEqual(rec_up["frames"][0]["angle_deg"], 90.0, delta=0.5)

    def test_clip_rises_over_its_frames(self):
        src = gen("pop.mp4", "testsrc2=s=192x108:r=30", still=False, seconds=0.5)
        out = TMP["d"] / "popup.mp4"
        rec = sl.apply("popup", src, out, {"rise_s": 0.4}, None)
        frames, _, _ = gray_frames(out)
        self.assertEqual(len(frames), 15)
        self.assertLess(rec["frames"][0]["height"], rec["frames"][-1]["height"])


@unittest.skipUnless(CAN_RENDER, "style frames need macOS with swiftc and ffmpeg")
class StyleFrames(unittest.TestCase):
    def test_frames_render_the_signature_look(self):
        styles = cs.load_all()
        out = TMP["d"] / "frames-riso"
        res = cs.frames(styles, "risograph", out)
        self.assertEqual([x["component"] for x in res["looks"]], ["title", "lower_third", "photo_stack", "location"])
        self.assertTrue(all(Path(s).name.endswith(".riso.png") for s in res["stills"]))
        self.assertTrue(Path(res["sheet"]).is_file())
        out = TMP["d"] / "frames-table"
        res = cs.frames(styles, "archive-light-table", out)
        self.assertEqual([x["component"] for x in res["looks"]], ["photo_stack"])
        self.assertTrue(Path(res["sheet"]).is_file())


if __name__ == "__main__":
    unittest.main(verbosity=1)
