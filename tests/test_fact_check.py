#!/usr/bin/env python3
"""Factual integrity on synthetic plans and inventories; scan uses ffmpeg-written tags.

    python3 tests/test_fact_check.py
"""
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(HERE))
import fact_check as fc  # noqa: E402
import jpeg_fixtures as J  # noqa: E402

LISBON, PORTO = (38.72, -9.14), (41.15, -8.61)
INV = {"sources": [
    {"src": "a.mp4", "captured_at": "2025-07-01T10:00:00Z", "lat": LISBON[0], "lon": LISBON[1], "people_confirmed": ["Leo"]},
    {"src": "b.mp4", "captured_at": "2025-07-05T10:00:00Z", "lat": PORTO[0], "lon": PORTO[1]},
    {"src": "c.jpg"}]}


def item(src="a.mp4", **kw):
    return dict(kind="clip", id=kw.pop("id", "x"), src=src, t0=kw.pop("t0", 0), t1=kw.pop("t1", 3), **kw)


def run(*items, inv=INV, **plan):
    rep = fc.check(dict(video=list(items), **plan), inv)
    return sorted(x["code"] for x in rep["findings"]), rep


class Claims(unittest.TestCase):
    def test_matching_claims_pass(self):
        got, rep = run(item(claims=[{"kind": "date", "value": "2025-07-01"}, {"kind": "place", "value": "Lisbon", "lat": 38.7, "lon": -9.1},
                                    {"kind": "person", "value": "Leo"}]))
        self.assertEqual(got, [])
        self.assertTrue(rep["ok"])

    def test_a_wrong_date_and_a_wrong_place_are_contradicted_with_the_distance(self):
        got, rep = run(item(claims=[{"kind": "date", "value": "2025-08-01"}, {"kind": "place", "value": "Porto", "lat": PORTO[0], "lon": PORTO[1]}]))
        self.assertEqual(got, ["date-contradicted", "place-contradicted"])
        self.assertIn("km", rep["findings"][1]["message"])

    def test_no_evidence_is_unsupported_not_wrong(self):
        got, rep = run(item("c.jpg", claims=[{"kind": "date", "value": "2025-07-01"}, {"kind": "place", "value": "Lisbon", "lat": 38.7, "lon": -9.1}]))
        self.assertEqual(got, ["claim-unsupported", "claim-unsupported"])
        self.assertTrue(rep["ok"], "an absent record is a warning for the editor, not proof of error")

    def test_a_place_given_only_by_name_is_unresolved_not_matched(self):
        self.assertEqual(run(item(claims=[{"kind": "place", "value": "Lisbon"}]))[0], ["place-unresolved"])

    def test_people_must_be_confirmed_in_that_source_and_counts_need_evidence(self):
        self.assertEqual(run(item(claims=[{"kind": "person", "value": "Mia"}]))[0], ["person-unconfirmed"])
        self.assertEqual(run(item(claims=[{"kind": "count", "value": "3 days"}]))[0], ["claim-unsupported"])
        self.assertEqual(run(item(claims=[{"kind": "count", "value": "3 days", "evidence": "trip log"}]))[0], [])

    def test_a_claim_may_be_about_another_source(self):
        self.assertEqual(run(item("c.jpg", claims=[{"kind": "date", "value": "2025-07-01", "of": "a.mp4"}]))[0], [])


class Context(unittest.TestCase):
    def test_media_presented_as_an_event_must_come_from_it(self):
        got, _ = run(item("b.mp4", place={"name": "Lisbon", "lat": LISBON[0], "lon": LISBON[1]}))
        self.assertEqual(got, ["context-mismatch"])
        self.assertEqual(run(item("b.mp4", place={"name": "Lisbon", "lat": LISBON[0], "lon": LISBON[1]}, illustrative=True))[0], ["illustrative-material"])

    def test_classes_exceptions_and_the_definitive_stage(self):
        bad = item(claims=[{"kind": "date", "value": "2025-08-01"}])
        rep = fc.check(dict(video=[bad]), INV)
        self.assertEqual([x["class"] for x in rep["findings"]], ["contradiction"])
        waived = dict(bad, fact_exceptions=[{"code": "date-contradicted", "reason": "the card quotes the trip diary",
                                             "approved_by": "Director", "at": "2026-12-05"}])
        rep = fc.check(dict(video=[waived]), INV)
        self.assertTrue(rep["ok"])
        self.assertEqual([(x["class"], x["waived"]) for x in rep["exceptions"]], [("exception", "date-contradicted")])
        partial = dict(bad, fact_exceptions=[{"code": "date-contradicted", "reason": "x"}])
        got = fc.check(dict(video=[partial]), INV)
        self.assertFalse(got["ok"])
        self.assertIn("exception-incomplete", [x["code"] for x in got["findings"]])
        unresolved = item("c.jpg", claims=[{"kind": "date", "value": "2025-07-01"}])
        self.assertTrue(fc.check(dict(video=[unresolved]), INV)["ok"])
        d = fc.check(dict(video=[unresolved]), INV, stage="definitive")
        self.assertFalse(d["ok"])
        self.assertEqual(d["findings"][0]["class"], "unresolved")
        self.assertTrue(fc.applies(dict(video=[unresolved])))
        self.assertFalse(fc.applies(dict(video=[item()])))

    def test_presented_date_must_match_capture(self):
        self.assertEqual(run(item(shot_on="2025-07-09"))[0], ["context-mismatch"])
        self.assertEqual(run(item(shot_on="2025-07-02"))[0], [], "one day of tolerance for time zones")

    def test_non_captured_material_must_be_disclosed(self):
        self.assertEqual(run(item("c.jpg", provenance="stock"))[0], ["provenance-undisclosed"])
        self.assertEqual(run(item("c.jpg", provenance="stock", disclosed=True))[0], [])
        inv = {"sources": [{"src": "g.png", "provenance": "generated"}]}
        self.assertEqual(run(item("g.png"), inv=inv)[0], ["provenance-undisclosed"])

    def test_a_chronological_film_must_not_run_backwards_unless_marked(self):
        a, b = item("a.mp4", t0=5, t1=8), item("b.mp4", t0=0, t1=3)
        self.assertEqual(run(a, b, chronological=True)[0], ["chronology-broken"])
        self.assertEqual(run(a, dict(b, flashback=True), chronological=True)[0], [])
        self.assertEqual(run(a, b)[0], [])

    def test_a_malformed_claim_never_crashes(self):
        got, _ = run(item(claims=[{"kind": "date", "value": "someday"}, {"kind": "place", "value": "x", "lat": "north"}]))
        self.assertEqual(got, ["claim-unsupported", "place-unresolved"])


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg")
class Scan(unittest.TestCase):
    def test_capture_time_and_gps_are_read_and_missing_ones_stay_missing(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=64x64:d=1", "-metadata",
                            "creation_time=2025-07-01T10:00:00Z", "-metadata", "location=+38.7223-009.1393/", str(d / "a.mp4")], check=True)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=64x64:d=1", str(d / "n.mp4")], check=True)
            a, n = fc.scan_file(d / "a.mp4"), fc.scan_file(d / "n.mp4")
            self.assertTrue(a["captured_at"].startswith("2025-07-01"))
            self.assertAlmostEqual(a["lat"], 38.7223, places=3)
            self.assertNotIn("lat", n)
            self.assertNotIn("captured_at", n)


def catalogue(path, folder):
    r = subprocess.run([sys.executable, str(SCRIPTS / "media_catalog.py"), "discover", str(path), "--source", "fs",
                        "--dir", str(folder)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def scan_cli(*argv):
    r = subprocess.run([sys.executable, str(SCRIPTS / "fact_check.py"), "scan", *map(str, argv)],
                       capture_output=True, text=True)
    return r.returncode, (json.loads(r.stdout)["sources"] if r.returncode == 0 else r.stderr)


class StillsFromTheCatalogue(unittest.TestCase):
    """A still's capture time and GPS come from its media_catalog record (Photos, or its own EXIF), not ffprobe."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-fc-")).resolve()
        self.dir = self.tmp / "stills"
        self.dir.mkdir()
        self.tagged = self.dir / "lisbon.jpg"
        self.tagged.write_bytes(J.jpeg(J.halves(), exif_payload=J.exif(1, "2025:07:01 10:00:00", LISBON)))
        self.bare = self.dir / "bare.jpg"
        self.bare.write_bytes(J.jpeg(J.halves(left=J.GREEN)))
        self.catalog = self.tmp / "catalog.sqlite"
        catalogue(self.catalog, self.dir)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def scan(self, *files, catalog=None, project=None):
        con = fc.open_catalog(catalog or self.catalog)
        try:
            return [fc.scan_source(f, con, project) for f in files]
        finally:
            if con is not None:
                con.close()

    def test_the_catalogue_keeps_the_still_exif_and_never_the_file_time_as_capture(self):
        con = sqlite3.connect(self.catalog)
        rows = dict(con.execute("SELECT original_filename, json_extract(meta, '$.exif') FROM assets"))
        lat = con.execute("SELECT lat FROM assets WHERE original_filename='lisbon.jpg'").fetchone()[0]
        con.close()
        self.assertEqual(json.loads(rows["lisbon.jpg"])["captured_at"], "2025-07-01T10:00:00")
        self.assertAlmostEqual(lat, LISBON[0], places=3)
        self.assertEqual(json.loads(rows["bare.jpg"]), {})

    def test_scan_reads_the_catalogue_record(self):
        tagged, bare = self.scan(self.tagged, self.bare)
        self.assertEqual(tagged["captured_at"], "2025-07-01T10:00:00")
        self.assertAlmostEqual(tagged["lat"], LISBON[0], places=3)
        self.assertEqual((tagged["evidence"]["from"], tagged["evidence"]["basis"]), ("media_catalog", "exif"))
        self.assertNotIn("captured_at", bare, "a still without EXIF has no capture time, not its file time")
        self.assertNotIn("lat", bare)
        rep = fc.check(dict(video=[item("lisbon.jpg", shot_on="2025-07-01",
                                        place=dict(lat=PORTO[0], lon=PORTO[1], name="Porto"))]), {"sources": [tagged]})
        self.assertEqual([x["code"] for x in rep["findings"]], ["context-mismatch"])
        code, got = scan_cli(self.tagged, "--catalog", self.catalog)
        self.assertEqual(code, 0, got)
        self.assertEqual(got[0]["evidence"]["from"], "media_catalog")

    def test_a_photos_library_record_supplies_its_capture_and_place(self):
        moved = self.tmp / "exported.jpg"
        moved.write_bytes(J.jpeg(J.halves(left=J.BLUE)))
        con = sqlite3.connect(self.catalog)
        con.execute("INSERT INTO assets(id, source, kind, created, lat, lon, local_path, local_sha) "
                    "VALUES('photos:x:1', 'photos', 'photo', '2025-07-05T09:00:00+01:00', ?, ?, '/elsewhere/m.jpg', ?)",
                    (PORTO[0], PORTO[1], hashlib.sha256(moved.read_bytes()).hexdigest()))
        con.commit()
        con.close()
        (got,) = self.scan(moved)                  # found by content hash: the managed copy was moved
        self.assertEqual((got["captured_at"], got["lat"]), ("2025-07-05T09:00:00+01:00", PORTO[0]))
        self.assertEqual((got["evidence"]["basis"], got["evidence"]["asset"]), ("photos library", "photos:x:1"))

    def test_a_file_the_catalogue_lacks_falls_back_cleanly(self):
        loose = self.tmp / "loose.jpg"
        loose.write_bytes(J.jpeg(J.halves(), exif_payload=J.exif(None, "2024:01:02 03:04:05")))
        (got,) = self.scan(loose)
        self.assertEqual((got["captured_at"], got["evidence"]["from"]), ("2024-01-02T03:04:05", "file"))
        plain = self.tmp / "plain.jpg"
        plain.write_bytes(J.jpeg(J.halves(left=J.BLUE, right=J.GREEN)))
        (got,) = self.scan(plain, catalog=self.tmp / "none.sqlite")
        self.assertEqual(got["src"], "plain.jpg")
        self.assertNotIn("captured_at", got)
        self.assertNotIn("lat", got)
        code, _ = scan_cli(self.tagged, "--catalog", self.tmp / "none.sqlite")
        self.assertEqual(code, 2, "a named catalogue that does not exist is an error, not silence")

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg")
    def test_a_working_copy_is_read_through_its_original(self):
        import working_copy
        root = self.tmp / "Film"
        (root / ".film-editor" / "catalog").mkdir(parents=True)
        prog = self.dir / "prog.jpg"
        prog.write_bytes(J.jpeg(J.halves(), progressive=True, exif_payload=J.exif(6, "2025:07:03 12:00:00", LISBON)))
        catalogue(root / ".film-editor" / "catalog" / "catalog.sqlite", self.dir)
        copy = working_copy.make(root, prog, reason="progressive-jpeg")["path"]
        code, got = scan_cli(copy, "--project", root)
        self.assertEqual(code, 0, got)
        self.assertEqual((got[0]["src"], got[0]["captured_at"], got[0]["read_from_original"]),
                         ("prog.jpg", "2025-07-03T12:00:00", str(prog)))
        self.assertEqual(got[0]["evidence"]["from"], "media_catalog")


if __name__ == "__main__":
    unittest.main()
