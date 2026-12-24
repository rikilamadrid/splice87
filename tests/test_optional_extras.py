#!/usr/bin/env python3
"""Optional extras (skia-python, NumPy): the core imports and works without them, a missing extra refuses with the
install command instead of an ImportError, doctor reports them as optional, and the raster path works when they
are installed. Synthetic inputs only; passes with or without the extras.

    python3 tests/test_optional_extras.py
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(SKILL, "scripts")
sys.path.insert(0, SCRIPTS)

import optional_extras as X  # noqa: E402

HAVE_EXTRAS = all(importlib.util.find_spec(m) for m in X.EXTRAS.values())
NO_EXTRAS = "skia-python and numpy are not installed in this Python"

MASTER = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">'
          '<g id="body"><rect x="-20" y="-60" width="40" height="60" fill="#e0c080" stroke="#000"/></g>'
          '<g id="head"><circle cx="0" cy="-80" r="15" fill="#fff" stroke="#000"/></g></svg>')
RIG = {"name": "j", "sources": {"m": "m.svg"}, "ground": [0, 0], "height": 100,
       "parts": [{"id": "body", "source": "m#body", "pivot": [0, 0]},
                 {"id": "head", "parent": "body", "source": "m#head", "pivot": [0, -60], "z": 2}]}


def bare(code, *args, cwd=SCRIPTS):
    """Run code in this interpreter without site-packages (-S), where the extras cannot be found."""
    return subprocess.run([sys.executable, "-S", "-c", code, *args], cwd=cwd, capture_output=True, text=True)


def bare_cli(*args, cwd=SCRIPTS):
    return subprocess.run([sys.executable, "-S", "-m", "performance2d", *args], cwd=cwd, capture_output=True,
                          text=True)


def write_rig(d):
    with open(os.path.join(d, "m.svg"), "w") as fh:
        fh.write(MASTER)
    path = os.path.join(d, "rig.json")
    with open(path, "w") as fh:
        json.dump(RIG, fh)
    return path


class WithoutExtras(unittest.TestCase):
    """Run in a child without site-packages, so these hold on machines that have the extras too."""

    @classmethod
    def setUpClass(cls):
        r = bare("import importlib.util,sys; sys.exit(any(importlib.util.find_spec(m) for m in ('skia','numpy')))")
        if r.returncode != 0:
            raise unittest.SkipTest("the extras are importable even without site-packages here")

    def test_core_imports_without_the_extras(self):
        code = ("import importlib, pkgutil, sys, performance2d, optional_extras, episode_rituals.core, splice\n"
                "for m in pkgutil.iter_modules(performance2d.__path__):\n"
                "    if m.name != '__main__': importlib.import_module('performance2d.' + m.name)\n"
                "assert not {'skia', 'numpy'} & set(sys.modules), 'an extra was imported'\n"
                "print('ok')")
        r = bare(code)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "ok"), r.stderr)

    def test_a_raster_render_refuses_with_the_install_command(self):
        code = ("import optional_extras as X\nfrom performance2d import backends as B\n"
                "assert not B.available()\n"
                "try:\n    B.SkiaRenderer(8, 8)\nexcept X.MissingExtra as e:\n    print(e)\n"
                "else:\n    raise SystemExit('no refusal')")
        r = bare(code)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(X.INSTALL, r.stdout)
        self.assertIn("skia-python and numpy", r.stdout)

    def test_the_cli_refuses_a_png_cleanly_and_still_writes_svg(self):
        with tempfile.TemporaryDirectory() as d:
            rig = write_rig(d)
            png = bare_cli("still", rig, os.path.join(d, "s.png"))
            self.assertEqual(png.returncode, 2)
            self.assertIn(X.INSTALL, png.stderr)
            self.assertNotIn("Traceback", png.stderr)
            self.assertFalse(os.path.exists(os.path.join(d, "s.png")))
            svg = bare_cli("still", rig, os.path.join(d, "s.svg"))
            self.assertEqual(svg.returncode, 0, svg.stderr)
            self.assertTrue(os.path.getsize(os.path.join(d, "s.svg")) > 0)

    def test_episode_rituals_raster_refuses_with_the_install_command(self):
        r = bare("import episode_rituals.raster")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("MissingExtra", r.stderr)
        self.assertIn(X.INSTALL, r.stderr)

    def test_report_says_optional_and_not_ready(self):
        r = bare("import json, optional_extras; print(json.dumps(optional_extras.report()))")
        rep = json.loads(r.stdout)
        self.assertTrue(rep["optional"])
        self.assertFalse(rep["ready"])
        self.assertEqual(set(rep["packages"]), {"skia-python", "numpy"})
        self.assertFalse(any(p["installed"] for p in rep["packages"].values()))
        line = bare("import optional_extras; print(optional_extras.summary())").stdout
        self.assertIn("not installed", line)
        self.assertIn(X.INSTALL, line)


class Report(unittest.TestCase):
    def test_report_matches_this_interpreter(self):
        rep = X.report()
        self.assertTrue(rep["optional"])
        self.assertEqual(rep["ready"], bool(HAVE_EXTRAS))
        for dist, row in rep["packages"].items():
            self.assertEqual(row["installed"], importlib.util.find_spec(X.EXTRAS[dist]) is not None)
        self.assertIn("skia-python", rep["install"])
        self.assertIn("numpy", rep["install"])

    def test_doctor_lists_the_extras_as_optional(self):
        with tempfile.TemporaryDirectory() as home:
            env = {**os.environ, "HOME": home, "SPLICE87_HOME": os.path.join(home, ".splice87"),
                   "FILM_EDITOR_HOME": os.path.join(home, ".splice87"),
                   "SPLICE87_APPLICATIONS": os.path.join(home, "Applications")}
            r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "splice.py"), "doctor", "--json"], cwd=home,
                               env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        report = json.loads(r.stdout)
        missing = {item["what"]: item["meaning"] for item in report["missing"]}
        self.assertFalse(report["adobe"]["illustrator"]["installed"])
        self.assertIn("vector recipes", missing["illustrator"])
        self.assertTrue(set(report["adobe"]) <= set(missing))
        ox = report["optional_extras"]
        self.assertTrue(ox["optional"])
        self.assertEqual(set(ox["packages"]), {"skia-python", "numpy"})
        self.assertNotIn("optional_extras", missing)

    def test_an_installed_extra_that_cannot_load_says_so(self):
        from unittest import mock
        with mock.patch.object(X.importlib, "import_module", side_effect=ImportError("libEGL.so.1: missing")):
            with self.assertRaises(X.MissingExtra) as cm:
                X.require("json", "a feature")             # present on every Python, made unloadable here
        self.assertIn("cannot load", str(cm.exception))
        self.assertIn("libEGL.so.1", str(cm.exception))

    def test_every_extra_has_a_licence_entry(self):
        with open(os.path.join(SKILL, "LICENSES", "registry.json")) as fh:
            reg = json.load(fh)
        names = {n for e in reg["entries"] for n in e.get("dependency_names", [])}
        self.assertLessEqual(set(X.EXTRAS), names)


@unittest.skipUnless(HAVE_EXTRAS, NO_EXTRAS)
class WithExtras(unittest.TestCase):
    def test_skia_renderer_draws(self):
        from performance2d import backends as B
        from performance2d import paths as P
        buf = B.SkiaRenderer(32, 32).render([{"op": "clear", "color": "#ffffff"},
                                             {"op": "path", "d": P.rect(8, 8, 16, 16), "fill": "#0000ff"}])
        self.assertEqual(tuple(buf[16, 16][:3]), (0, 0, 255))

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is not installed")
    def test_cli_png_still(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "s.png")
            r = subprocess.run([sys.executable, "-m", "performance2d", "still", write_rig(d), out, "--size", "160x120"],
                               cwd=SCRIPTS, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(out, "rb") as fh:
                self.assertEqual(fh.read(8), b"\x89PNG\r\n\x1a\n")


if __name__ == "__main__":
    unittest.main()
