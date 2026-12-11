#!/usr/bin/env python3
"""Synthetic offline Photoshop package and verification tests; no Adobe app is launched."""
import hashlib
import json
import re
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import adobe_ps as ps


def failure_handler(script):
    """The JSX catch block (between the catch and its finally) of a generated Photoshop builder."""
    match = re.search(r'\}\s*catch\s*\(error\)\s*\{(.*?)\}\s*finally\s*\{', script, re.S)
    assert match, 'generated JSX has no catch(error) ... finally block'
    return match.group(1)


class PhotoshopTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name)
        self.out = self.project / "graphics" / "cover_v01"

    def fixture_outputs(self):
        ps.build({}, self.out, self.project)
        header = b"8BPS\x00\x01" + b"\x00" * 6 + struct.pack(">HIIHH", 4, 720, 1280, 8, 3)
        (self.out / "cover.psd").write_bytes(header)
        (self.out / "cover.png").write_bytes(b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 1280, 720))
        (self.out / "photoshop-report.json").write_text(json.dumps({"schema": 1, "app": "photoshop", "layers": 6,
                                                                 "width": 1280, "height": 720, "status": "saved"}))

    def test_build_only_prepares_and_hashes(self):
        result = ps.build({}, self.out, self.project)
        self.assertEqual(result["state"], "prepared")
        self.assertEqual(result["script_sha256"], hashlib.sha256((self.out / "build.jsx").read_bytes()).hexdigest())
        self.assertFalse((self.out / "cover.psd").exists())
        self.assertFalse((self.out / "cover.png.splice87.json").exists())

    def test_refuses_overwrite(self):
        ps.build({}, self.out, self.project)
        with self.assertRaises(FileExistsError):
            ps.build({}, self.out, self.project)

    def test_rejects_bad_content_before_write(self):
        for content in ({"script": "arbitrary()"}, {"width": True}, {"height": 99999}, {"accent": "garbage"},
                        {"title": ""}, {"title": "x" * 161}, {"font": None}):
            with self.subTest(content=content), self.assertRaises(ValueError):
                ps.build(content, self.out, self.project)
        self.assertFalse(self.out.exists())

    def test_rejects_outside_project(self):
        with self.assertRaises(ValueError):
            ps.build({}, self.project.parent / "outside", self.project)

    def test_text_is_encoded_data(self):
        title = '"; alert("unsafe"); //\nCafé'
        ps.build({"title": title}, self.out, self.project)
        source = (self.out / "build.jsx").read_text()
        self.assertIn(json.dumps(title, ensure_ascii=True), source)
        self.assertIn("doc = app.open(psd)", source)
        self.assertIn("previousUnits", source)
        # A failed build closes the document it created, without saving, before rethrowing:
        # a failure leaves no state in Photoshop.
        handler = failure_handler(source)
        self.assertIn('doc.close(SaveOptions.DONOTSAVECHANGES)', handler.replace(' ', ''))
        self.assertLess(handler.index('DONOTSAVECHANGES'), handler.index('throw error'))
        self.assertIn('doc!==null', handler.replace(' ', ''))

    def test_malformed_packages_never_reach_app(self):
        ps.build({}, self.out, self.project)
        target = self.out / "package.json"
        original = json.loads(target.read_text())
        for field, value in (("schema", 2), ("schema", True), ("app", "after-effects"),
                             ("version", "bad"), ("version", None), ("output", "../escape.png"),
                             ("state", "saved"), ("script_sha256", "0" * 64)):
            with self.subTest(field=field, value=value):
                target.write_text(json.dumps(dict(original, **{field: value})))
                with patch("adobe_common.run_script") as transport:
                    with self.assertRaises(ValueError):
                        ps.run(self.out, self.project)
                    transport.assert_not_called()
        target.write_text(json.dumps(original))

    def test_verification_callback_runs_inside_transport(self):
        self.fixture_outputs()
        def transport(app, source, out, verify=None):
            self.assertFalse((out / "cover.png.splice87.json").exists())
            self.assertTrue(callable(verify))
            verify()
            self.assertTrue((out / "cover.png.splice87.json").exists())
            return "returned"
        with patch("adobe_common.run_script", side_effect=transport) as mocked:
            sidecar = ps.run(self.out, self.project)
        mocked.assert_called_once()
        self.assertEqual(sidecar["app"], "photoshop")

    def test_verify_requires_app_outputs(self):
        ps.build({}, self.out, self.project)
        with self.assertRaises(FileNotFoundError):
            ps.verify(self.out, self.project)

    def test_relative_c2_sidecar_from_fixture_headers(self):
        self.fixture_outputs()
        sidecar = ps.verify(self.out, self.project)
        self.assertEqual(sidecar["editable_sources"][0], "graphics/cover_v01/cover.psd")
        self.assertEqual(sidecar["outputs"], ["graphics/cover_v01/cover.png"])
        self.assertEqual(sidecar["version"], "v01")
        self.assertIn("not visual approval", sidecar["verification"])

    def test_mismatch_refused_without_sidecar(self):
        self.fixture_outputs()
        (self.out / "cover.png").write_bytes(b"bad")
        with self.assertRaises(ValueError):
            ps.verify(self.out, self.project)
        self.assertFalse((self.out / "cover.png.splice87.json").exists())


if __name__ == "__main__":
    unittest.main()
