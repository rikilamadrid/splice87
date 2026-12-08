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


def page(title, licence="CC0", key="cc0", mime="video/webm", size=1000, artist="<a href='x'>A. Photographer</a>", sha1="abc", url=None, extra=None):
    em = {"LicenseShortName": {"value": licence}, "License": {"value": key}, "Artist": {"value": artist},
          "ImageDescription": {"value": "<b>A brook</b> in a park"}}
    em.update(extra or {})
    return {"query": {"pages": {"1": {"title": "File:" + title, "imageinfo": [{
        "size": size, "mime": mime, "url": url or "https://upload.wikimedia.org/x/" + title, "sha1": sha1, "width": 100, "height": 50,
        "extmetadata": em}]}}}}


def sha1(b):
    return hashlib.sha1(b).hexdigest()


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

    def test_a_licence_that_only_starts_like_pd_or_cc0_is_refused(self):
        for short, key in (("pd but cc-by", "pd but cc-by"), ("PD but CC-BY", None), ("pd but cc-by", None), ("CC0 except the soundtrack", None),
                           ("Public domain, with attribution", None), ("pdf", None), ("cc01", None)):
            self.assertIsNone(cf.classify_licence(short, key)[0], f"{short!r} / {key!r}")
        for short, key in (("PDM", None), ("pd-old-100", "pd-old-100"), ("CC0 1.0 Universal", None), ("cc-zero", None), ("Public domain", "pd")):
            self.assertIsNotNone(cf.classify_licence(short, key)[0], f"{short!r} / {key!r}")
        api = fake_api({"x.webm": page("x.webm", "PD but CC-BY", "pd but cc-by")})
        with self.assertRaises(cf.Refused):
            cf.file_info("x.webm", api)

    def test_a_short_name_that_is_not_a_known_form_decides_alone_whatever_the_key_says(self):
        for short, key in (("CC BY 4.0", "pd-x"), ("CC BY-SA 4.0", "pd"), ("CC BY 4.0", "cc0"), ("GFDL", "public domain"), ("Attribution", "pdm")):
            self.assertIsNone(cf.classify_licence(short, key)[0], f"{short!r} / {key!r}")
        for short, key in (("Public Domain Mark 1.0", None), ("Public domain mark", "pdm"), ("PDM 1.0", None), ("CC0", "cc-by"), ("Public domain", "cc-by")):
            self.assertEqual(cf.classify_licence(short, key)[0], "pd" if "ublic" in short or "PDM" in short else "cc0", f"{short!r} / {key!r}")
        self.assertEqual(cf.classify_licence("", "pd")[0], "pd", "the key is consulted when there is no short name")
        self.assertEqual(cf.classify_licence(None, "cc0")[0], "cc0")
        self.assertIsNone(cf.classify_licence("", "cc-by-4.0")[0])
        api = fake_api({"x.webm": page("x.webm", "CC BY 4.0", "pd-x")})
        with self.assertRaises(cf.Refused):
            cf.file_info("x.webm", api)

    def test_a_refused_fetch_leaves_no_empty_folder(self):
        api = fake_api({"ok.webm": page("ok.webm")})
        d = Path(tempfile.mkdtemp())
        try:
            def boom(url):
                raise OSError("network down")
            with self.assertRaises(OSError):
                cf.fetch(["ok.webm"], d / "m", call=api, opener=boom)
            self.assertEqual([p.name for p in (d / "m").iterdir()], [], "the fresh subfolder is removed when nothing was kept")
        finally:
            shutil.rmtree(d, ignore_errors=True)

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
            api = fake_api({"Brook, one.webm": page("Brook, one.webm", sha1=sha1(b"VIDEO-BYTES"))})
            urls = []

            def opener(u):
                urls.append(u)
                return FakeResponse(b"VIDEO-BYTES")
            recs = cf.fetch(["File:Brook, one.webm"], d / "commons", role="real footage", provenance=d / "PROVENANCE.json", call=api, opener=opener,
                            now="2026-12-07", subfolder="f1")
            (r,) = recs
            self.assertEqual(r["path"], "commons/f1/Brook_one.webm")
            self.assertTrue(r["sha1_verified"])
            self.assertEqual(r["sha256"], hashlib.sha256(b"VIDEO-BYTES").hexdigest())
            self.assertEqual((r["licence"], r["fetch_date"], r["author"]), ("CC0", "2026-12-07", "A. Photographer"))
            self.assertTrue(r["licence_page"].startswith("https://commons.wikimedia.org/wiki/File:Brook"))
            for key in ("bytes", "role", "origin", "source_url", "download_url", "licence_url"):
                self.assertIn(key, r)
            self.assertEqual(urls, ["https://upload.wikimedia.org/x/Brook, one.webm"], "video is the original file, not a scaled thumbnail")
            doc = json.loads((d / "PROVENANCE.json").read_text())
            self.assertEqual(doc["total_bytes"], len(b"VIDEO-BYTES"))
            with self.assertRaises(cf.Refused):
                cf.fetch(["Brook, one.webm"], d / "commons", provenance=d / "PROVENANCE.json", call=api, opener=lambda u: FakeResponse(b"AGAIN"), subfolder="f1")
            self.assertEqual((d / "commons" / "f1" / "Brook_one.webm").read_bytes(), b"VIDEO-BYTES", "a second fetch never overwrites")
            api2 = fake_api({"Brook, one.webm": page("Brook, one.webm", sha1=sha1(b"AGAIN"))})
            r2 = cf.fetch(["Brook, one.webm"], d / "commons", provenance=d / "PROVENANCE.json", call=api2, opener=lambda u: FakeResponse(b"AGAIN"), now="2026-12-08")
            self.assertTrue(r2[0]["path"].startswith("commons/fetch-"), "the default is a fresh timestamped subfolder")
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


class Hardening(unittest.TestCase):
    def fetch_one(self, d, pg, body=b"DATA", **kw):
        api = fake_api({"x.webm": pg})
        return cf.fetch(["x.webm"], d / "m", call=api, opener=lambda u: FakeResponse(body), subfolder="f", **kw)

    def test_attribution_required_and_restrictions_are_refused_even_for_cc0(self):
        d = Path(tempfile.mkdtemp())
        try:
            with self.assertRaises(cf.Refused) as e:
                self.fetch_one(d, page("x.webm", extra={"AttributionRequired": {"value": "true"}}))
            self.assertIn("attribution", str(e.exception))
            with self.assertRaises(cf.Refused) as e:
                self.fetch_one(d, page("x.webm", extra={"Restrictions": {"value": "personality"}}))
            self.assertIn("restrictions", str(e.exception))
            self.assertFalse((d / "m").exists())
            self.fetch_one(d, page("x.webm", sha1=sha1(b"DATA"), extra={"AttributionRequired": {"value": "false"}}))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_a_sha1_mismatch_removes_the_file_and_refuses(self):
        d = Path(tempfile.mkdtemp())
        try:
            with self.assertRaises(cf.Refused) as e:
                self.fetch_one(d, page("x.webm", sha1=sha1(b"other")))
            self.assertIn("sha1", str(e.exception))
            self.assertFalse((d / "m" / "f").exists(), "the refused file is removed and, nothing being kept, so is the fresh folder")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_a_scaled_photograph_cannot_be_verified_and_says_so(self):
        d = Path(tempfile.mkdtemp())
        try:
            api = fake_api({"x.webm": page("x.webm", mime="image/jpeg", sha1="whatever")})
            (r,) = cf.fetch(["x.webm"], d / "m", call=api, opener=lambda u: FakeResponse(b"JPG"), subfolder="f")
            self.assertFalse(r["sha1_verified"])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_only_https_wikimedia_hosts_and_their_redirects(self):
        cf.check_url("https://thumb.wikimedia.org/wikipedia/commons/thumb/a/ab/x.jpg/2400px-x.jpg")
        for bad in ("http://upload.wikimedia.org/x", "https://example.com/x.webm", "https://upload.wikimedia.org.evil.net/x", "file:///etc/passwd"):
            with self.assertRaises(cf.Refused, msg=bad):
                cf.check_url(bad)
        cf.check_url("https://upload.wikimedia.org/wikipedia/commons/a/ab/x.webm")
        d = Path(tempfile.mkdtemp())
        try:
            with self.assertRaises(cf.Refused):
                cf.fetch(["x.webm"], d / "m", call=fake_api({"x.webm": page("x.webm", url="https://evil.example/x.webm")}), opener=lambda u: self.fail("fetched"))
        finally:
            shutil.rmtree(d, ignore_errors=True)
        h = cf._Redirects()
        req = cf.urllib.request.Request("https://commons.wikimedia.org/wiki/Special:FilePath/x.jpg")
        with self.assertRaises(cf.Refused):
            h.redirect_request(req, None, 302, "Found", {}, "https://evil.example/x.jpg")
        self.assertIsNotNone(h.redirect_request(req, None, 302, "Found", {}, "https://upload.wikimedia.org/x.jpg"))

    def test_the_download_is_cut_off_at_the_cap_while_streaming(self):
        d = Path(tempfile.mkdtemp())
        try:
            api = fake_api({"x.webm": page("x.webm", size=10)})
            big = FakeResponse(b"x" * 3_000_000)
            with self.assertRaises(cf.Refused) as e:
                cf.fetch(["x.webm"], d / "m", max_mb=1, call=api, opener=lambda u: big, subfolder="f")
            self.assertIn("cap", str(e.exception))
            self.assertFalse((d / "m" / "f").exists(), "no partial file is left behind, and no empty folder either")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_allow_over_limit_lets_one_file_through_up_to_its_reported_size(self):
        d = Path(tempfile.mkdtemp())
        try:
            body = b"y" * 2_000_000
            api = fake_api({"x.webm": page("x.webm", size=len(body), sha1=sha1(body))})
            with self.assertRaises(cf.Refused) as e:
                cf.fetch(["x.webm"], d / "m", max_mb=1, call=api, opener=lambda u: FakeResponse(body), subfolder="f")
            self.assertIn("--allow-over-limit", str(e.exception))
            (r,) = cf.fetch(["x.webm"], d / "m", max_mb=1, allow_over_limit=True, call=api, opener=lambda u: FakeResponse(body), subfolder="f")
            self.assertEqual(r["bytes"], len(body))
            api2 = fake_api({"x.webm": page("x.webm", size=len(body))})
            with self.assertRaises(cf.Refused):
                cf.fetch(["x.webm"], d / "m", max_mb=1, allow_over_limit=True, call=api2, opener=lambda u: FakeResponse(b"z" * 4_000_000), subfolder="g")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_a_later_failure_still_records_the_files_already_kept(self):
        d = Path(tempfile.mkdtemp())
        try:
            api = fake_api({"a.webm": page("a.webm", sha1=sha1(b"AAA")), "b.webm": page("b.webm", sha1=sha1(b"expected"))})
            bodies = {"a.webm": b"AAA", "b.webm": b"corrupt"}
            with self.assertRaises(cf.Refused):
                cf.fetch(["a.webm", "b.webm"], d / "m", call=api, opener=lambda u: FakeResponse(bodies[u.rsplit("/", 1)[1]]), subfolder="f", provenance=d / "P.json")
            doc = json.loads((d / "P.json").read_text())
            self.assertEqual([f["path"] for f in doc["files"]], ["m/f/a.webm"])
            self.assertFalse((d / "m" / "f" / "b.webm").exists())
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_local_names_are_sanitised_and_collisions_refused(self):
        self.assertEqual(cf.safe_name("../../etc/pass wd.webm"), "pass_wd.webm")
        self.assertEqual(cf.safe_name(".hidden"), "hidden")
        self.assertEqual(cf.safe_name("A\\B/C d,e;f.ogg"), "C_def.ogg")
        self.assertEqual(cf.safe_name("Brook, one.webm"), "Brook_one.webm")
        api = fake_api({"a b.webm": page("a b.webm"), "a_b.webm": page("a_b.webm")})
        with self.assertRaises(cf.Refused) as e:
            cf.fetch(["a b.webm", "a_b.webm"], tempfile.mkdtemp(), call=api, opener=lambda u: self.fail("fetched"))
        self.assertIn("same local file name", str(e.exception))

    def test_a_subfolder_that_exists_or_climbs_is_refused(self):
        d = Path(tempfile.mkdtemp())
        try:
            api = fake_api({"x.webm": page("x.webm")})
            (d / "m" / "f").mkdir(parents=True)
            with self.assertRaises(cf.Refused):
                cf.fetch(["x.webm"], d / "m", call=api, opener=lambda u: self.fail("fetched"), subfolder="f")
            with self.assertRaises(cf.Refused):
                cf.fetch(["x.webm"], d / "m", call=api, opener=lambda u: self.fail("fetched"), subfolder="../up")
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

    def test_adopt_refuses_a_licence_that_is_not_cc0_or_pd_but_reads_the_licence_url_too(self):
        d = Path(tempfile.mkdtemp())
        try:
            fx = self.fixture(d)
            for n, (lic, url, ok) in enumerate((("CC BY-SA 4.0", "https://creativecommons.org/licenses/by-sa/4.0/", False), ("", None, False),
                                 ("original, generated here (CC0)", "https://creativecommons.org/publicdomain/zero/1.0/", True),
                                 ("Public Domain", None, True))):
                row = {"path": "video/a.mp4", "sha256": hashlib.sha256(b"clip").hexdigest(), "licence": lic, "bytes": 4}
                if url:
                    row["licence_url"] = url
                (fx / "PROVENANCE.json").write_text(json.dumps({"files": [row]}))
                if ok:
                    cf.adopt(fx, ["video/a.mp4"], d / f"media{n}")
                else:
                    with self.assertRaises(cf.Refused, msg=lic) as e:
                        cf.adopt(fx, ["video/a.mp4"], d / f"refused{n}")
                    self.assertIn("not CC0 or public domain", str(e.exception))
            self.assertFalse((d / f"refused{n}").exists())
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_adopt_keeps_every_path_inside_the_fixture_and_the_destination(self):
        d = Path(tempfile.mkdtemp())
        try:
            fx = self.fixture(d)
            (d / "secret.txt").write_text("secret")
            rows = [{"path": p, "sha256": hashlib.sha256(b"clip").hexdigest(), "licence": "CC0"} for p in ("../secret.txt", str(d / "secret.txt"), "video/link.mp4")]
            (fx / "PROVENANCE.json").write_text(json.dumps({"files": rows}))
            (fx / "video" / "link.mp4").symlink_to(d / "secret.txt")
            for rel in ("../secret.txt", str(d / "secret.txt"), "video/link.mp4"):
                with self.assertRaises(cf.Refused, msg=rel):
                    cf.adopt(fx, [rel], d / "media")
            self.assertFalse((d / "media").exists())
            with self.assertRaises(cf.Refused):
                cf.adopt(fx, ["video/../../secret.txt"], d / "media")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_adopt_never_follows_a_symlink_planted_at_the_target(self):
        d = Path(tempfile.mkdtemp())
        try:
            fx = self.fixture(d)
            outside = d / "outside.mp4"
            outside.write_bytes(b"precious")
            (d / "media" / "video").mkdir(parents=True)
            (d / "media" / "video" / "a.mp4").symlink_to(outside)
            with self.assertRaises(cf.Refused) as e:
                cf.adopt(fx, ["video/a.mp4"], d / "media")
            self.assertIn("symlink", str(e.exception))
            self.assertEqual(outside.read_bytes(), b"precious", "the file the link points at is untouched")
            self.assertTrue((d / "media" / "video" / "a.mp4").is_symlink())
            (d / "media" / "video" / "a.mp4").unlink()
            (d / "media" / "video" / "a.mp4").symlink_to(d / "nowhere.mp4")        # a dangling link is refused too
            with self.assertRaises(cf.Refused):
                cf.adopt(fx, ["video/a.mp4"], d / "media")
            self.assertFalse((d / "nowhere.mp4").exists())
            (d / "media" / "video" / "a.mp4").unlink()
            (d / "media" / "video").rmdir()
            (d / "media" / "video").symlink_to(d)                                  # a linked directory that leaves the destination
            with self.assertRaises(cf.Refused):
                cf.adopt(fx, ["video/a.mp4"], d / "media")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_adopt_does_not_overwrite_an_existing_file_and_leaves_no_temp_file(self):
        d = Path(tempfile.mkdtemp())
        try:
            fx = self.fixture(d)
            (d / "media" / "video").mkdir(parents=True)
            (d / "media" / "video" / "a.mp4").write_bytes(b"mine")
            with self.assertRaises(cf.Refused) as e:
                cf.adopt(fx, ["video/a.mp4"], d / "media")
            self.assertIn("already exists", str(e.exception))
            self.assertEqual((d / "media" / "video" / "a.mp4").read_bytes(), b"mine")
            self.assertEqual(sorted(p.name for p in (d / "media" / "video").iterdir()), ["a.mp4"], "no .part file is left behind")
            (d / "media" / "video" / "a.mp4").unlink()
            rows = cf.adopt(fx, ["video/a.mp4"], d / "media")                      # a clean target still works
            self.assertEqual((d / "media" / "video" / "a.mp4").read_bytes(), b"clip")
            self.assertEqual(sorted(p.name for p in (d / "media" / "video").iterdir()), ["a.mp4"])
            self.assertEqual(len(rows), 1)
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
