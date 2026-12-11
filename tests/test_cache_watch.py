#!/usr/bin/env python3
"""Cache and disk monitoring on synthetic folders. Read-only; no Adobe application.

    python3 tests/test_cache_watch.py
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import cache_watch as cw  # noqa: E402


class Watch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-cw-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_sizes_are_measured_without_following_links_and_bounded(self):
        (self.tmp / "a").mkdir()
        (self.tmp / "a" / "f").write_bytes(b"x" * 1000)
        (self.tmp / "link").symlink_to(self.tmp / "a")
        self.assertEqual(cw.tree_size(self.tmp), (1000, True))
        self.assertEqual(cw.tree_size(self.tmp, limit=0), (0, False))

    def rep(self, gb=0.0, free=500.0, roots=()):
        return dict(internal=dict(available=True, free_gb=free, path="/"), roots=list(roots),
                    caches=[dict(name="premiere-media-cache", gb=gb, exact=True)])

    def test_gate_levels(self):
        self.assertTrue(cw.gate(self.rep())["ok"])
        g = cw.gate(self.rep(gb=25))
        self.assertTrue(g["ok"] and "premiere-media-cache" in g["warns"][0])
        g = cw.gate(self.rep(gb=80))
        self.assertFalse(g["ok"])
        self.assertIn("clear it from the application", g["stops"][0])
        self.assertFalse(cw.gate(self.rep(free=30))["ok"])

    def test_an_unavailable_root_is_a_warning_that_never_falls_back_to_internal(self):
        g = cw.gate(self.rep(roots=[dict(name="Drive", available=False, problems=["not mounted"])]))
        self.assertTrue(g["ok"])
        self.assertIn("nothing falls back to the internal disk", g["warns"][0])

    def test_an_unreadable_internal_volume_stops(self):
        rep = self.rep()
        rep["internal"] = dict(available=False, problem="gone", path="/")
        self.assertFalse(cw.gate(rep)["ok"])

    def test_report_lists_only_caches_that_exist(self):
        (self.tmp / "c").mkdir()
        (self.tmp / "c" / "f").write_bytes(b"y" * 2048)
        r = cw.report(caches={"one": self.tmp / "c", "two": self.tmp / "missing"}, internal=self.tmp)
        self.assertEqual([c["name"] for c in r["caches"]], ["one"])
        self.assertTrue(r["internal"]["available"])


if __name__ == "__main__":
    unittest.main()


class ConfiguredMediaCache(unittest.TestCase):
    """Native acceptance 2026-12-11: Premiere wrote its media cache and peak files to the policy's external
    paths.media_cache, which the report did not list."""

    def test_the_policy_location_is_measured_whether_it_names_the_folder_or_its_media_cache_child(self):
        base = Path(tempfile.mkdtemp(prefix="fe-cw-")) / "Adobe Shared Cache"
        self.addCleanup(shutil.rmtree, base.parent, ignore_errors=True)
        for sub in ("Media Cache", "Media Cache Files", "Peak Files"):
            (base / sub).mkdir(parents=True)
        (base / "Media Cache Files" / "a.cfa").write_bytes(b"x" * 2048)
        for named in (base, base / "Media Cache"):
            found = cw.configured_caches({"paths": {"media_cache": str(named)}})
            self.assertEqual(sorted(found.values()), sorted(base / s for s in ("Media Cache", "Media Cache Files", "Peak Files")))
            rows = {r["name"]: r for r in cw.report(caches=found, internal=base)["caches"]}
            self.assertEqual(rows["premiere-media-cache (configured)"]["path"], str(base / "Media Cache Files"))

    def test_no_policy_location_adds_nothing(self):
        self.assertEqual(cw.configured_caches({"paths": {"media_cache": None}}), {})
        self.assertEqual(cw.configured_caches({}), {})

    def test_a_cache_left_as_a_symlink_to_its_new_location_is_measured_once_where_it_is(self):
        tmp = Path(tempfile.mkdtemp(prefix="fe-cw-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (tmp / "ext" / "Media Cache Files").mkdir(parents=True)
        (tmp / "ext" / "Media Cache Files" / "a.cfa").write_bytes(b"x" * 4096)
        (tmp / "home").mkdir()
        (tmp / "home" / "Media Cache Files").symlink_to(tmp / "ext" / "Media Cache Files")
        rows = cw.report(caches={"premiere-media-cache": tmp / "home" / "Media Cache Files",
                                 "premiere-media-cache (configured)": tmp / "ext" / "Media Cache Files"},
                         internal=tmp)["caches"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["resolved"], os.path.realpath(tmp / "ext" / "Media Cache Files"))
