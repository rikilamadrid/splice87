#!/usr/bin/env python3
"""Portability audit, manifest, unique-match relink planning and the fallback capability matrix, on a synthetic
production with a plain-XML project file. No Adobe application.

    python3 tests/test_portability.py
"""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import portability as P  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-port-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "old" / "Film"
        (self.root / "media").mkdir(parents=True)
        (self.root / "media" / "a.mov").write_bytes(b"A" * 100)
        (self.root / "media" / "b.mov").write_bytes(b"B" * 200)
        self.elsewhere = self.tmp / "elsewhere" / "c.mov"
        self.elsewhere.parent.mkdir()
        self.elsewhere.write_bytes(b"C" * 50)
        self.write_project()

    def write_project(self, extra=()):
        refs = [self.root / "media" / "a.mov", self.root / "media" / "b.mov", self.elsewhere, *extra]
        xml = "<Project>" + "".join(f'<FilePath>{r}</FilePath>' for r in refs) + "</Project>"
        (self.root / "Film.prproj").write_text(xml)


class Audit(Base):
    def test_references_outside_the_production_make_it_not_portable(self):
        rep = P.audit(self.root)
        self.assertEqual((rep["inside"], rep["outside"], rep["missing"], rep["portable"]), (2, 1, 0, False))

    def test_a_self_contained_production_is_portable(self):
        (self.root / "Film.prproj").write_text("<Project>" + "".join(
            f"<FilePath>{self.root / 'media' / n}</FilePath>" for n in ("a.mov", "b.mov")) + "</Project>")
        self.assertTrue(P.audit(self.root)["portable"])

    def test_missing_files_are_counted(self):
        (self.root / "media" / "a.mov").unlink()
        self.assertEqual(P.audit(self.root)["missing"], 1)


class PremiereCaches(Base):
    """Native acceptance 2026-12-11 (#53 step 13): a saved Premiere project also names its peak and conformed-audio
    cache files under ~/Library/.../Peak Files; they are not media and made every production non-portable."""

    def peaks(self):
        return [self.tmp / "Library" / "Peak Files" / "2026-12-11" / "a.mov 48000.pek",
                self.tmp / "Library" / "Media Cache Files" / "a.mov 48000.cfa"]

    def test_cache_references_are_counted_apart_and_do_not_make_a_production_non_portable(self):
        (self.root / "Film.prproj").write_text("<Project>" + "".join(
            f"<FilePath>{r}</FilePath>" for r in [self.root / "media" / "a.mov", *self.peaks()]) + "</Project>")
        rep = P.audit(self.root)
        self.assertEqual((rep["inside"], rep["outside"], rep["missing"], rep["portable"]), (1, 0, 0, True))
        self.assertEqual(rep["projects"][0]["cache_references"], 2)

    def test_a_missing_cache_file_never_enters_a_relink_plan(self):
        self.write_project(extra=self.peaks())
        P.manifest(self.root)
        new = self.tmp / "new" / "Film"
        shutil.copytree(self.root, new)
        shutil.rmtree(self.root / "media")
        plan = P.relink_plan(self.root, new)                 # no --old-root: the prefix is inferred from what is missing
        self.assertEqual((plan["missing"], len(plan["matched"]), plan["unresolved"]), (2, 2, []))
        self.assertNotIn(".pek", json.dumps(plan))


class Manifest(Base):
    def test_only_files_inside_the_production_are_recorded_with_hashes(self):
        doc = P.manifest(self.root)
        self.assertEqual([f["path"] for f in doc["files"]], ["media/a.mov", "media/b.mov"])
        self.assertEqual(len(doc["files"][0]["sha256"]), 64)
        self.assertTrue((self.root / P.MANIFEST).is_file())


class Relink(Base):
    def moved(self):
        P.manifest(self.root)
        new = self.tmp / "new" / "Film"
        shutil.copytree(self.root, new)
        shutil.rmtree(self.root / "media")
        return new

    def test_a_moved_production_relinks_by_one_prefix(self):
        new = self.moved()
        plan = P.relink_plan(self.root, new, old_root=self.root)
        self.assertEqual((plan["missing"], len(plan["matched"]), plan["ambiguous"], plan["unresolved"]), (2, 2, [], []))
        self.assertEqual(plan["prefix"], {"from": str(self.root), "to": str(new)})
        self.assertIn("vault.py relink", plan["apply"])

    def test_a_renamed_folder_is_matched_by_name_and_size_never_by_name_alone(self):
        new = self.moved()
        (new / "media" / "a.mov").rename(new / "media" / "a-renamed.mov")      # the name no longer matches: unresolved
        shutil.copy(new / "media" / "b.mov", new / "b-copy.mov")
        plan = P.relink_plan(self.root, new, old_root=self.root)
        self.assertEqual([m["old"].endswith("b.mov") for m in plan["matched"]], [True])
        self.assertEqual(len(plan["unresolved"]), 1)
        self.assertTrue(plan["apply"].startswith("not applicable"))

    def test_two_candidates_are_ambiguous_and_not_guessed(self):
        new = self.moved()
        (new / "media" / "b.mov").rename(new / "media" / "elsewhere-b.mov")
        (new / "media").joinpath("sub").mkdir()
        shutil.copy(new / "media" / "elsewhere-b.mov", new / "media" / "sub" / "b.mov")
        (new / "other").mkdir()
        shutil.copy(new / "media" / "sub" / "b.mov", new / "other" / "b.mov")
        plan = P.relink_plan(self.root, new, old_root=self.root)
        self.assertEqual(len(plan["ambiguous"]), 1)
        self.assertEqual(len(plan["ambiguous"][0]["candidates"]), 2)

    def test_without_a_manifest_only_the_relative_path_can_match(self):
        new = self.tmp / "new" / "Film"
        shutil.copytree(self.root, new)
        shutil.rmtree(self.root / "media")
        plan = P.relink_plan(self.root, new, old_root=self.root)
        self.assertEqual(len(plan["matched"]), 2)

    def test_same_name_and_size_but_different_content_is_unresolved_not_relinked(self):
        new = self.moved()
        (new / "media" / "b.mov").rename(new / "b-moved.mov")
        (new / "other").mkdir()
        (new / "other" / "b.mov").write_bytes(b"X" * 200)                 # same name, same size, other content
        plan = P.relink_plan(self.root, new, old_root=self.root)
        self.assertFalse([m for m in plan["matched"] if m["old"].endswith("b.mov")])
        self.assertTrue([u for u in plan["unresolved"] if u.endswith("b.mov")])
        self.assertIn("sha256 differs", plan["rejected"][0]["reason"])

    def test_a_prefix_match_with_the_wrong_size_is_unresolved(self):
        new = self.moved()
        (new / "media" / "a.mov").write_bytes(b"A" * 101)
        plan = P.relink_plan(self.root, new, old_root=self.root)
        self.assertEqual([m["old"].endswith("b.mov") for m in plan["matched"]], [True])
        self.assertTrue([u for u in plan["unresolved"] if u.endswith("a.mov")])
        self.assertIn("size differs", plan["rejected"][0]["reason"])

    def test_a_prefix_match_with_the_same_size_and_other_content_is_unresolved(self):
        new = self.moved()
        (new / "media" / "a.mov").write_bytes(b"Z" * 100)
        plan = P.relink_plan(self.root, new, old_root=self.root)
        self.assertTrue([u for u in plan["unresolved"] if u.endswith("a.mov")])

    def test_a_matching_hash_resolves_and_is_reported_as_verified(self):
        new = self.moved()
        (new / "media" / "b.mov").rename(new / "b-moved.mov")
        (new / "other").mkdir()
        shutil.copy(new / "b-moved.mov", new / "other" / "b.mov")
        plan = P.relink_plan(self.root, new, old_root=self.root)
        self.assertEqual(plan["unresolved"], [])
        self.assertEqual({m["verified"] for m in plan["matched"]}, {"sha256"})
        self.assertEqual(plan["unverified_by_hash"], 0)

    def test_a_restored_project_uses_its_original_manifest_path_for_same_name_media(self):
        other = self.root / "other" / "b.mov"
        other.parent.mkdir()
        other.write_bytes(b"X" * 200)
        self.write_project(extra=[other])
        new = self.moved()
        (new / "media" / "b.mov").write_bytes(other.read_bytes())
        other.unlink()
        plan = P.relink_plan(new, new, old_root=self.root)
        self.assertIn(str(self.root / "media" / "b.mov"), plan["unresolved"])
        self.assertIn("sha256 differs", plan["rejected"][0]["reason"])
        self.assertIn(str(other), {row["old"] for row in plan["matched"]})

    def test_a_manifest_without_hashes_matches_by_size_and_says_it_is_unverified_by_hash(self):
        P.manifest(self.root, hash_files=False)
        new = self.tmp / "new" / "Film"
        shutil.copytree(self.root, new)
        shutil.rmtree(self.root / "media")
        (new / "media" / "b.mov").rename(new / "b-moved.mov")
        (new / "other").mkdir()
        (new / "other" / "b.mov").write_bytes(b"X" * 200)                 # cannot be told apart without a hash
        plan = P.relink_plan(self.root, new, old_root=self.root)
        self.assertEqual(plan["unresolved"], [])
        self.assertEqual(plan["unverified_by_hash"], 2)
        self.assertTrue(all("unverified by hash" in m["verified"] for m in plan["matched"]))

    def test_without_a_manifest_matches_are_reported_unverified(self):
        new = self.tmp / "new" / "Film"
        shutil.copytree(self.root, new)
        shutil.rmtree(self.root / "media")
        plan = P.relink_plan(self.root, new, old_root=self.root)
        self.assertEqual(plan["unverified_by_hash"], 2)


class Capabilities(unittest.TestCase):
    def test_each_unavailable_stage_names_what_is_missing_and_its_fallback(self):
        rows = {r["stage"]: r for r in P.capabilities(which=lambda t: None, connector=lambda: False, apps=lambda: [], vault=lambda: False)}
        self.assertEqual(rows["plan QA, story and brief checks, facts, delivery gate"]["status"], "available")
        premiere = rows["native Premiere assembly"]
        self.assertEqual(premiere["status"], "unavailable")
        self.assertIn("resume", premiere["fallback"])
        self.assertIn("ffmpeg", rows["media preflight and presence"]["missing"])
        self.assertEqual(rows["vault archive and restore"]["missing"], ["a mounted vault volume"])

    def test_everything_present_means_available(self):
        rows = P.capabilities(which=lambda t: "/bin/" + t, connector=lambda: True, apps=lambda: ["Adobe Photoshop"], vault=lambda: True)
        self.assertTrue(all(r["status"] == "available" for r in rows))


if __name__ == "__main__":
    unittest.main()
