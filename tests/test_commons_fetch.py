#!/usr/bin/env python3
"""scripts/commons_fetch.py: only CC0 / public-domain file pages are fetched, the licence is read from the live page
metadata, and every download is recorded in PROVENANCE.json. The Commons API and the download are replaced by fakes: no
network is used.

    python3 tests/test_commons_fetch.py
"""
import hashlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import commons_fetch as cf  # noqa: E402


def page(title, licence="CC0", key="cc0", mime="video/webm", size=1000, artist="<a href='x'>A. Photographer</a>"):
    return {"query": {"pages": {"1": {"title": "File:" + title, "imageinfo": [{
        "size": size, "mime": mime, "url": "https://upload.wikimedia.org/x/" + title, "sha1": "abc", "width": 100, "height": 50,
        "extmetadata": {"LicenseShortName": {"value": licence}, "License": {"value": key}, "Artist": {"value": artist},
                        "ImageDescription": {"value": "<b>A brook</b> in a park"}}}]}}}}


def fake_api(table):
    def call(**params):
        t = params["titles"][5:]
        if t not in table:
            return {"query": {"pages": {"-1": {"title": params["titles"], "missing": ""}}}}
        return table[t]
    return call


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class Licence(unittest.TestCase):
    def test_only_cc0_and_public_domain_are_accepted(self):
        for short, key in (("CC0", "cc0"), ("CC0 1.0", None), ("Public domain", "pd"), ("Public Domain", None), ("PD-USGov-NASA", "pd-usgov-nasa")):
            self.assertIsNotNone(cf.classify_licence(short, key)[0], short)
        for short, key in (("CC BY-SA 4.0", "cc-by-sa-4.0"), ("CC BY 3.0", "cc-by-3.0"), ("", ""), (None, None), ("Attribution", "attribution"),
                           ("GFDL", "gfdl")):
            self.assertIsNone(cf.classify_licence(short, key)[0], short)

    def test_a_page_that_is_not_cc0_is_refused_before_anything_is_downloaded(self):
        api = fake_api({"ok.webm": page("ok.webm"), "bad.ogg": page("bad.ogg", "CC BY-SA 3.0", "cc-by-sa-3.0")})
        d = Path(tempfile.mkdtemp())
        opened = []
        try:
            with self.assertRaises(cf.Refused) as e:
                cf.fetch(["ok.webm", "bad.ogg"], d / "m", call=api, opener=lambda u: opened.append(u))
            self.assertIn("CC BY-SA 3.0", str(e.exception))
            self.assertEqual(opened, [], "the good file is not fetched either: one refusal stops the batch")
            self.assertFalse((d / "m").exists())
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_a_missing_page_and_an_oversize_file_are_refused(self):
        api = fake_api({"big.webm": page("big.webm", size=300_000_000)})
        with self.assertRaises(cf.Refused):
            cf.file_info("nothing.webm", api)
        with self.assertRaises(cf.Refused) as e:
            cf.fetch(["big.webm"], tempfile.mkdtemp(), max_mb=120, call=api, opener=lambda u: None)
        self.assertIn("limit", str(e.exception))


class Record(unittest.TestCase):
    def test_download_is_recorded_in_the_fixture_format_with_sha_and_date(self):
        d = Path(tempfile.mkdtemp())
        try:
            api = fake_api({"Brook, one.webm": page("Brook, one.webm")})
            urls = []

            def opener(u):
                urls.append(u)
                return FakeResponse(b"VIDEO-BYTES")
            recs = cf.fetch(["File:Brook, one.webm"], d / "commons", role="real footage", provenance=d / "PROVENANCE.json", call=api, opener=opener,
                            now="2026-12-07")
            (r,) = recs
            self.assertEqual(r["path"], "commons/Brook_one.webm")
            self.assertEqual(r["sha256"], hashlib.sha256(b"VIDEO-BYTES").hexdigest())
            self.assertEqual((r["licence"], r["fetch_date"], r["author"]), ("CC0", "2026-12-07", "A. Photographer"))
            self.assertTrue(r["licence_page"].startswith("https://commons.wikimedia.org/wiki/File:Brook"))
            for key in ("bytes", "role", "origin", "source_url", "download_url", "licence_url"):
                self.assertIn(key, r)
            self.assertEqual(urls, ["https://upload.wikimedia.org/x/Brook, one.webm"], "video is the original file, not a scaled thumbnail")
            doc = json.loads((d / "PROVENANCE.json").read_text())
            self.assertEqual(doc["total_bytes"], len(b"VIDEO-BYTES"))
            cf.fetch(["Brook, one.webm"], d / "commons", provenance=d / "PROVENANCE.json", call=api, opener=lambda u: FakeResponse(b"AGAIN"), now="2026-12-08")
            doc = json.loads((d / "PROVENANCE.json").read_text())
            self.assertEqual([f["path"] for f in doc["files"]], ["commons/Brook_one.webm"], "a re-fetch replaces its record")
            self.assertEqual(doc["files"][0]["fetch_date"], "2026-12-08")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_photographs_are_requested_scaled_and_dry_run_downloads_nothing(self):
        api = fake_api({"p.jpg": page("p.jpg", mime="image/jpeg")})
        info = cf.file_info("p.jpg", api)
        self.assertIn("Special:FilePath/p.jpg?width=2400", cf.download_url(info, 2400))
        d = Path(tempfile.mkdtemp())
        try:
            rows = cf.fetch(["p.jpg"], d / "m", dry_run=True, call=api, opener=lambda u: self.fail("downloaded"))
            self.assertEqual(rows[0]["licence"], "CC0")
            self.assertFalse((d / "m").exists())
        finally:
            shutil.rmtree(d, ignore_errors=True)


class Adopt(unittest.TestCase):
    def fixture(self, d, body=b"clip"):
        fx = d / "fx"
        (fx / "video").mkdir(parents=True)
        (fx / "video" / "a.mp4").write_bytes(body)
        row = {"path": "video/a.mp4", "sha256": hashlib.sha256(b"clip").hexdigest(), "licence": "CC0", "bytes": 4}
        (fx / "PROVENANCE.json").write_text(json.dumps({"files": [row]}))
        return fx

    def test_adopt_copies_a_verified_file_and_carries_its_record(self):
        d = Path(tempfile.mkdtemp())
        try:
            fx = self.fixture(d)
            rows = cf.adopt(fx, ["video/a.mp4"], d / "media", provenance=d / "media" / "PROVENANCE.json")
            self.assertEqual((d / "media" / "video" / "a.mp4").read_bytes(), b"clip")
            self.assertEqual(rows[0]["licence"], "CC0")
            self.assertEqual(rows[0]["adopted_from"], str(fx / "PROVENANCE.json"))
            self.assertEqual(json.loads((d / "media" / "PROVENANCE.json").read_text())["files"][0]["sha256"], rows[0]["sha256"])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_adopt_refuses_a_changed_or_unrecorded_file_and_copies_nothing(self):
        d = Path(tempfile.mkdtemp())
        try:
            fx = self.fixture(d, body=b"edited")
            with self.assertRaises(cf.Refused):
                cf.adopt(fx, ["video/a.mp4"], d / "media")
            with self.assertRaises(cf.Refused):
                cf.adopt(fx, ["video/other.mp4"], d / "media")
            self.assertFalse((d / "media").exists())
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=1)
