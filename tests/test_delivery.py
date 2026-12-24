#!/usr/bin/env python3
"""Delivery package: frame candidates, composition with safe-area metadata, contact sheets and the package check.
Synthetic media made with ffmpeg; no personal material.

    python3 tests/test_delivery.py
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(SKILL / "tests"))
import delivery as D  # noqa: E402
from fe_testkit import make_delivery_package  # noqa: E402

HAVE_FF = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def ff(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], check=True)


@unittest.skipUnless(HAVE_FF, "ffmpeg needed")
class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-delivery-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "Synthetic Trip"
        self.root.mkdir()
        (self.root / "Synthetic Trip.prproj").write_bytes(b"synthetic")


class Package(Base):
    def setUp(self):
        super().setUp()
        self.pkg_path = make_delivery_package(self.root)

    def pkg(self):
        return json.loads(self.pkg_path.read_text())

    def write(self, pkg):
        self.pkg_path.write_text(json.dumps(pkg))

    def problems(self):
        r = D.check(self.root)
        return " | ".join(r["problems"]), r


class PackageCheck(Package):
    def test_complete_package_passes(self):
        text, r = self.problems()
        self.assertTrue(r["ok"], text)
        self.assertTrue(any("independent creative review" in v for v in r["verified"]))
        self.assertTrue(any("safe areas kept" in v for v in r["verified"]))

    def test_missing_package_and_template(self):
        self.pkg_path.unlink()
        text, r = self.problems()
        self.assertFalse(r["ok"])
        self.assertIn("delivery.py template", text)
        self.assertEqual(D.template(self.root)["kind"], D.KIND)

    def test_thumbnail_size_aspect_and_bytes(self):
        ff("-f", "lavfi", "-i", "color=size=1280x700", "-frames:v", "1", self.root / "exports/thumbnails/A.jpg")
        self.assertIn("needs at least 1280x720 at 16:9", self.problems()[0])
        old = D.YT_MAX_BYTES
        D.YT_MAX_BYTES = 10
        self.addCleanup(setattr, D, "YT_MAX_BYTES", old)
        self.assertIn("under 2 MB", self.problems()[0])

    def test_reel_cover_must_be_1080x1920(self):
        ff("-f", "lavfi", "-i", "color=size=1080x1350", "-frames:v", "1", self.root / "exports/thumbnails/Cover A.jpg")
        self.assertIn("needs 1080x1920", self.problems()[0])

    def test_options_recommendation_and_sources(self):
        p = self.pkg()
        p["youtube_thumbnail"]["options"] = p["youtube_thumbnail"]["options"][:1]
        self.write(p)
        self.assertIn("give 2 or 3 options", self.problems()[0])
        p = self.pkg()
        ff("-f", "lavfi", "-i", "color=c=red:size=1280x720", "-frames:v", "1", self.root / "exports/thumbnails/Other.jpg")
        (self.root / "exports/thumbnails/Other.jpg.json").write_text(json.dumps({"text_boxes": [[130, 220, 640, 100]]}))
        p["youtube_thumbnail"]["file"] = "exports/thumbnails/Other.jpg"
        p["youtube_thumbnail"]["options"] = ["exports/thumbnails/A.jpg", "exports/thumbnails/B.jpg"]
        self.write(p)
        self.assertIn("the recommended file is none of the options", self.problems()[0])
        for f in (self.root / "exports/thumbnails/source").iterdir():
            f.unlink()
        self.assertIn("editable sources", self.problems()[0])

    def test_safe_areas(self):
        side = self.root / "exports/thumbnails/Cover A.jpg.json"
        side.write_text(json.dumps({"text_boxes": [[100, 1600, 700, 200]]}))          # under the Reel caption
        self.assertIn("leaves the 3:4 grid centre crop and the Reel UI safe area", self.problems()[0])
        side.write_text(json.dumps({"text_boxes": [[100, 300, 700, 200]], "subject_boxes": [[900, 600, 170, 300]]}))
        self.assertIn("subject box [900, 600, 170, 300]", self.problems()[0])            # under the buttons
        side.unlink()
        self.assertIn("no safe-area sidecar", self.problems()[0])
        (self.root / "exports/thumbnails/A.jpg.json").write_text(json.dumps({"text_boxes": [[1080, 640, 150, 60]]}))
        self.assertIn("duration stamp", self.problems()[0])

    def test_metadata_credits_review_and_project(self):
        (self.root / "exports/publication/credits.md").write_text("## Music\nA song.\n")
        self.assertIn("rights assessment", self.problems()[0])
        (self.root / "exports/publication/title.txt").write_text("")
        self.assertIn("publication title", self.problems()[0])
        p = self.pkg()
        p["creative_review"]["reviewer"] = "Editor"
        self.write(p)
        self.assertIn("reviewer must not be the author", self.problems()[0])
        (self.root / "Synthetic Trip.prproj").unlink()
        self.assertIn("editable Premiere project", self.problems()[0])

    def test_a_review_record_must_match_the_exact_master(self):
        import story_review
        master = self.root / "exports/Synthetic Trip master.mp4"
        rec = story_review.review_init(master, "Independent", "Editor")
        for c in story_review.CATEGORIES:
            rec["observations"][c].update(status="pass", at=["00:00:03"])
        (self.root / "editing/review-record.json").write_text(json.dumps(rec))
        p = self.pkg()
        p["creative_review"]["record"] = "editing/review-record.json"
        self.write(p)
        self.assertEqual(self.problems()[1]["problems"], [])
        master.write_bytes(master.read_bytes() + b"\0")                        # re-exported after the review
        self.assertTrue(any("stale review" in x for x in self.problems()[1]["problems"]), self.problems())

    def test_a_definitive_delivery_needs_a_bound_creative_review_or_a_documented_exception(self):
        p = self.pkg()
        del p["creative_review"]["record"]
        self.write(p)
        text, r = self.problems()
        self.assertFalse(r["ok"])
        self.assertIn("missing creative evidence is not an approved finished film", text)
        p["creative_review"]["exception"] = {"reason": "silent archive restoration, nothing to review", "approved_by": "Director"}
        self.write(p)
        self.assertIn("give a reason, who approved it", self.problems()[0])          # no date: not a documented exception
        p["creative_review"]["exception"]["at"] = "sometime"
        self.write(p)
        self.assertIn("must be a date", self.problems()[0])
        p["creative_review"]["exception"]["at"] = "2026-12-05"
        self.write(p)
        text, r = self.problems()
        self.assertTrue(r["ok"], text)
        self.assertEqual([e["approved_by"] for e in r["exceptions"] if e["what"] == "creative review"], ["Director"])
        self.assertTrue(any(v.startswith("WARNING: the creative review is waived") for v in r["verified"]))

    def test_an_exception_never_excuses_a_stale_record(self):
        master = self.root / "exports/Synthetic Trip master.mp4"
        p = self.pkg()
        p["creative_review"]["exception"] = {"reason": "x", "approved_by": "Director", "at": "2026-12-05"}
        self.write(p)
        master.write_bytes(master.read_bytes() + b"\0")
        self.assertTrue(any("stale review" in x for x in self.problems()[1]["problems"]))

    def test_an_intermediate_review_export_may_go_without_a_record_but_says_so(self):
        p = self.pkg()
        del p["creative_review"]["record"]
        p["stage"] = "review"
        self.write(p)
        text, r = self.problems()
        self.assertTrue(r["ok"], text)
        self.assertTrue(any("intermediate review export" in v for v in r["verified"]))
        p["stage"] = "final"
        self.write(p)
        self.assertIn("stage 'final'", self.problems()[0])

    def test_the_review_plan_hash_is_checked_when_the_package_names_the_plan(self):
        import story_review
        plan = self.root / "editing/plan.json"
        plan.write_text('{"video": []}')
        rec_path = self.root / "editing/review-record.json"
        rec = json.loads(rec_path.read_text())
        rec["plan_sha256"] = story_review.sha256_file(plan)
        rec_path.write_text(json.dumps(rec))
        p = self.pkg()
        p["creative_review"]["plan"] = "editing/plan.json"
        self.write(p)
        self.assertEqual(self.problems()[1]["problems"], [])
        plan.write_text('{"video": [1]}')
        self.assertIn("the plan changed since the review", self.problems()[0])

    def test_a_definitive_delivery_needs_factual_integrity_checked_or_declared_not_applicable(self):
        p = self.pkg()
        del p["factual_integrity"]
        self.write(p)
        self.assertIn("needs factual_integrity", self.problems()[0])
        p["stage"] = "review"
        self.write(p)
        self.assertTrue(self.problems()[1]["ok"])
        p["stage"] = "definitive"
        p["factual_integrity"] = {"not_applicable": {"reason": "x"}}
        self.write(p)
        self.assertIn("give a reason, approved_by and at", self.problems()[0])

    def test_a_rejected_source_blocks_definitive_delivery(self):
        import intent
        import splice
        (self.root / "editing").mkdir(exist_ok=True)
        splice.save_brief(self.root, splice.new_brief(self.root, "director"))
        src = self.root / "footage" / "beach.mov"
        src.parent.mkdir(exist_ok=True)
        src.write_bytes(b"beach" * 400)
        self.assertEqual(intent.main(["add", "--project", str(self.root), "--kind", "exclusion", "--hard",
                                      "--text", "no beach", "--media", str(src)]), 0)
        self.assertIn("needs director_intent", self.problems()[0])          # recorded, so it must be checked
        plan = self.root / "editing" / "final-plan.json"
        plan.write_text(json.dumps({"size": [1920, 1080], "video": [
            {"kind": "video", "src": "../footage/beach.mov", "t0": 2, "t1": 5, "sourceIn": 0}]}))
        p = self.pkg()
        p["director_intent"] = {"plan": "editing/final-plan.json"}
        self.write(p)
        text, r = self.problems()
        self.assertFalse(r["ok"])
        self.assertIn("director requirement R1 violated", text)
        plan.write_text(json.dumps({"size": [1920, 1080], "video": [
            {"kind": "video", "src": "elsewhere/B0001.mov", "t0": 0, "t1": 2}]}))    # cannot be identified
        self.assertIn("R1 cannot be verified", self.problems()[0])
        p["stage"] = "review"
        self.write(p)
        self.assertTrue(self.problems()[1]["ok"])                           # a review export only warns
        p["stage"] = "definitive"
        self.write(p)
        plan.write_text(json.dumps({"size": [1920, 1080], "video": []}))
        text, r = self.problems()
        self.assertTrue(r["ok"], text)
        self.assertTrue(any("director intent checked at planned: 1/1" in v for v in r["verified"]))

    def test_edition_runtime_cap_is_measured_on_each_exact_export(self):
        import intent
        import splice

        splice.save_brief(self.root, splice.new_brief(self.root, "director"))
        package = self.pkg()
        reel = next(row for row in package["exports"] if row["platform"] == "instagram")
        youtube = next(row for row in package["exports"] if row["platform"] == "youtube")
        for entry in (reel, youtube):
            ff("-f", "lavfi", "-i", "testsrc2=size=128x72:rate=30:duration=1.2", "-c:v", "libx264",
               self.root / entry["file"])
        args = ["--project", str(self.root), "--kind", "format", "--hard", "--text", "Portrait runtime",
                "--scope", "edition:instagram"]
        self.assertEqual(intent.main(["add", *args, "--max-duration", "1.19"]), 0)
        text, report = self.problems()
        self.assertFalse(report["ok"])
        self.assertIn(f"{reel['file']} measured 1.2 s (maximum 1.19 s)", text)
        self.assertNotIn(youtube["file"], text)
        package["platforms"] = ["youtube"]
        self.write(package)
        text, report = self.problems()
        self.assertFalse(report["ok"])
        self.assertIn("actual duration was not measured for every applicable file", text)
        package["platforms"].append("instagram")
        self.write(package)
        with self.assertRaisesRegex(SystemExit, "edition:youtube or edition:instagram"):
            intent.main(["add", *args[:-2], "--scope", "edition:portrait", "--max-duration", "1.19"])
        with self.assertRaisesRegex(SystemExit, "Supply the new --max-duration"):
            intent.main(["supersede", "R1", *args])
        without_scope = args[:-2]
        self.assertEqual(intent.main(["supersede", "R1", *without_scope, "--max-duration", "1.2"]), 0)
        text, report = self.problems()
        self.assertTrue(report["ok"], text)
        self.assertTrue(any(f"{reel['file']} measured 1.2 s (maximum 1.2 s)" in row for row in report["verified"]))
        self.assertFalse(any(f"{youtube['file']} measured" in row for row in report["verified"]))

    def test_delivery_does_not_upgrade_intent_from_render_receipt(self):
        import hashlib
        import intent
        import splice

        splice.save_brief(self.root, splice.new_brief(self.root, "director"))
        media = self.root / "footage"
        media.mkdir(exist_ok=True)
        excluded = media / "excluded.mov"
        excluded.write_bytes(b"excluded")
        source = media / "original.mov"
        source.write_bytes(b"original")
        self.assertEqual(intent.main(["add", "--project", str(self.root), "--kind", "exclusion", "--hard",
                                      "--text", "exclude that shot", "--media", str(excluded)]), 0)
        prod = self.root / "editing" / "production.json"
        prod.write_text(json.dumps({
            "width": 640, "height": 360, "rate": {"numerator": 30, "denominator": 1},
            "tracks": [{"id": "V1", "kind": "video"}],
            "media": [{"id": "m", "file": "footage/original.mov", "kind": "video",
                       "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}],
            "clips": [{"id": "c1", "track": "V1", "media": "m", "start_frame": 0, "duration_frames": 60,
                       "in_frame": 0}],
        }))
        receipt = self.root / "editing" / "result.json"
        receipt.write_text(json.dumps({"production_sha256": hashlib.sha256(prod.read_bytes()).hexdigest(),
                                      "render": {"ok": True}}))
        package = self.pkg()
        package["director_intent"] = {"production": "editing/production.json", "sources": ".",
                                      "render": "editing/result.json"}
        self.write(package)

        problems, report = self.problems()
        self.assertTrue(report["ok"], problems)
        self.assertTrue(any("matches the production SHA-256" in note for note in report["verified"]))
        self.assertTrue(any("director intent checked at planned: 1/1" in note for note in report["verified"]))
        self.assertFalse(any("render-verified" in note for note in report["verified"]))

    def test_definitive_delivery_requires_exact_export_evidence_for_hard_creative_requirements(self):
        import intent
        import splice
        import story_review

        splice.save_brief(self.root, splice.new_brief(self.root, "director"))
        self.assertEqual(intent.main(["add", "--project", str(self.root), "--kind", "pacing", "--hard",
                                      "--text", "hold the quiet opening", "--scope", "opening"]), 0)
        plan = self.root / "editing" / "final-plan.json"
        plan.write_text(json.dumps({"video": []}))
        package = self.pkg()
        package["director_intent"] = {"plan": "editing/final-plan.json"}
        self.write(package)
        self.assertIn("requires a timecoded observation", self.problems()[0])

        package["stage"] = "review"
        self.write(package)
        self.assertTrue(self.problems()[1]["ok"])
        package["stage"] = "definitive"
        self.write(package)

        master = self.root / package["master"]
        review_path = self.root / package["creative_review"]["record"]
        review = story_review.review_init(master, "Independent", "Editor", project=self.root)
        for observation in review["observations"].values():
            observation.update(status="pass", at=[0])
        directive = review["director_requirements"]["R1"]
        directive.update(status="pass", basis="creative-review", at=[0], notes="The opening holds for the whole first shot.")
        review_path.write_text(json.dumps(review))
        problems, report = self.problems()
        self.assertTrue(report["ok"], problems)
        self.assertIn("director requirements checked against the exact export: R1", report["verified"])

        directive.update(status="fail", notes="The opening cuts before the action resolves.", at=[0.6])
        review_path.write_text(json.dumps(review))
        self.assertIn("export review at 0.6", self.problems()[0])

        directive.update(status="pass", notes="The opening holds.")
        for invalid in ("0:99:99", 1e90, "00:02.5"):
            with self.subTest(invalid=invalid):
                directive["at"] = [0, invalid]
                review_path.write_text(json.dumps(review))
                self.assertIn("timecodes inside the export", self.problems()[0])

        directive["at"] = [0]
        real_production_id = review["production_id"]
        review["production_id"] = splice.new_brief(self.root)["production_id"]
        review_path.write_text(json.dumps(review))
        self.assertIn("different or unidentified production", self.problems()[0])

        review["production_id"] = real_production_id
        stale_plan = plan.with_name("old-plan.json")
        stale_plan.write_text(json.dumps({"video": [], "revision": 1}))
        review["plan_sha256"] = story_review.sha256_file(stale_plan)
        review_path.write_text(json.dumps(review))
        self.assertIn("different reviewed plan", self.problems()[0])

        review["plan_sha256"] = None
        directive["instruction_sha256"] = "b" * 64
        review_path.write_text(json.dumps(review))
        self.assertIn("R1 cannot be verified", self.problems()[0])

    def test_exact_export_review_cannot_clear_a_mechanical_exclusion(self):
        import intent
        import splice
        import story_review

        splice.save_brief(self.root, splice.new_brief(self.root, "director"))
        source = self.root / "excluded.mov"
        source.write_bytes(b"source")
        self.assertEqual(intent.main(["add", "--project", str(self.root), "--kind", "exclusion", "--hard",
                                      "--text", "exclude this source", "--media", str(source)]), 0)
        plan = self.root / "editing" / "final-plan.json"
        plan.write_text(json.dumps({"video": [{"kind": "video", "src": str(source), "t0": 0, "t1": 1}]}))
        package = self.pkg()
        package["director_intent"] = {"plan": "editing/final-plan.json"}
        self.write(package)

        master = self.root / package["master"]
        review_path = self.root / package["creative_review"]["record"]
        review = story_review.review_init(master, "Independent", "Editor", project=self.root)
        for observation in review["observations"].values():
            observation.update(status="pass", at=[0])
        review["director_requirements"]["R1"].update(status="pass", basis="creative-review", at=[0],
                                                      notes="Did not recognize the source.")
        review_path.write_text(json.dumps(review))
        self.assertIn("director requirement R1 violated", self.problems()[0])

        for target in ("wrong", {"media": "invalid media identity"}):
            with self.subTest(target=target):
                brief = splice.load_brief(self.root)
                brief["requirements"]["items"][0]["target"] = target
                splice.save_brief(self.root, brief)
                current = intent.load_items(self.root)[0]
                review["director_requirements"]["R1"]["instruction_sha256"] = intent.instruction_digest(current)
                review_path.write_text(json.dumps(review))
                self.assertIn("R1 cannot be verified", self.problems()[0])

    def test_factual_integrity_contradictions_unresolved_evidence_and_exceptions(self):
        plan = {"video": [{"kind": "clip", "id": "a", "src": "a.mp4", "t0": 0, "t1": 2,
                           "claims": [{"kind": "date", "value": "2025-08-01"}]}]}
        inv = {"sources": [{"src": "a.mp4", "captured_at": "2025-07-01T10:00:00Z"}]}
        (self.root / "editing/plan.json").write_text(json.dumps(plan))
        (self.root / "editing/facts-inventory.json").write_text(json.dumps(inv))
        p = self.pkg()
        p["factual_integrity"] = {"plan": "editing/plan.json", "inventory": "editing/facts-inventory.json"}
        self.write(p)
        self.assertIn("[contradiction] date-contradicted", self.problems()[0])
        plan["video"][0]["fact_exceptions"] = [{"code": "date-contradicted", "reason": "quotes the diary",
                                                "approved_by": "Director", "at": "2026-12-05"}]
        (self.root / "editing/plan.json").write_text(json.dumps(plan))
        text, r = self.problems()
        self.assertTrue(r["ok"], text)
        self.assertEqual([e["waived"] for e in r["exceptions"]], ["date-contradicted"])
        plan["video"][0]["claims"] = [{"kind": "date", "value": "2025-07-01"}]
        inv["sources"] = [{"src": "a.mp4"}]
        (self.root / "editing/plan.json").write_text(json.dumps(plan))
        (self.root / "editing/facts-inventory.json").write_text(json.dumps(inv))
        self.assertIn("[unresolved] claim-unsupported", self.problems()[0])

    def _accepted(self, p, keys=("creative_approval", "archival_authorization")):
        p["director_acceptance"] = {k: {"approved_by": "Director", "at": "2026-12-10",
                                        "statement": "approved for archival exactly as delivered"} for k in keys}
        return p

    def test_archival_authorization_keeps_factual_findings_open_never_approved(self):
        plan = {"video": [{"kind": "clip", "id": "a", "src": "a.mp4", "t0": 0, "t1": 2,
                           "claims": [{"kind": "date", "value": "2025-08-01"}]}]}
        inv = {"sources": [{"src": "a.mp4", "captured_at": "2025-07-01T10:00:00Z"}]}
        (self.root / "editing/plan.json").write_text(json.dumps(plan))
        (self.root / "editing/facts-inventory.json").write_text(json.dumps(inv))
        p = self.pkg()
        p["factual_integrity"] = {"plan": "editing/plan.json", "inventory": "editing/facts-inventory.json"}
        self.write(self._accepted(p, ("creative_approval",)))     # creative approval alone does not authorise archival
        self.assertIn("[contradiction] date-contradicted", self.problems()[0])
        self.write(self._accepted(p))
        text, r = self.problems()
        self.assertTrue(r["ok"], text)
        self.assertEqual([(f["facet"], f["code"]) for f in r["open_findings"]], [("factual verification", "date-contradicted")])
        self.assertEqual(r["exceptions"], [])                      # never manufactured into per-claim approvals
        self.assertEqual(r["facets"]["factual_verification"], "open findings carried forward")
        self.assertTrue(any("open finding(s) carried forward" in v for v in r["verified"]))

    def test_archival_authorization_still_needs_the_fact_check_run_and_technical_validation(self):
        p = self._accepted(self.pkg())
        del p["factual_integrity"]
        self.write(p)
        self.assertIn("needs factual_integrity", self.problems()[0])
        p = self._accepted(self.pkg())
        self.write(p)
        (self.root / "exports/qa/instagram.qa.json").write_text(json.dumps({"results": [{"level": "FAIL", "check": "true peak"}]}))
        self.assertIn("instagram technical QA fails: true peak", self.problems()[0])

    def test_reviewer_failed_sections_become_open_findings_but_a_stale_review_still_blocks(self):
        import story_review
        master = self.root / "exports/Synthetic Trip master.mp4"
        rec = story_review.review_init(master, "Independent", "Editor")
        for c in story_review.CATEGORIES:
            rec["observations"][c].update(status="pass", at=["00:00:03"])
        rec["observations"]["framing"].update(status="fail", notes="title over a face at 0:03")
        (self.root / "editing/review-record.json").write_text(json.dumps(rec))
        p = self.pkg()
        p["creative_review"]["record"] = "editing/review-record.json"
        self.write(p)
        self.assertIn("the reviewer failed it", self.problems()[0])
        self.write(self._accepted(p))
        text, r = self.problems()
        self.assertTrue(r["ok"], text)
        self.assertEqual([f["facet"] for f in r["open_findings"]], ["creative review"])
        self.assertFalse(any("bound to the final master" in v for v in r["verified"]))   # not reported as a pass
        master.write_bytes(master.read_bytes() + b"\0")
        self.assertTrue(any("stale review" in x for x in self.problems()[1]["problems"]))

    def test_director_acceptance_must_be_signed_dated_and_stated(self):
        p = self.pkg()
        p["director_acceptance"] = {"creative_approval": {"approved_by": "Director", "at": "2026-12-10"}}
        self.write(p)
        self.assertIn("the director's statement", self.problems()[0])
        p["director_acceptance"] = {"archival_authorization": {"approved_by": "Director", "at": "soon", "statement": "ok"}}
        self.write(p)
        self.assertIn("must be a date", self.problems()[0])
        p["director_acceptance"] = {"factual_approval": {}}
        self.write(p)
        self.assertIn("unknown key", self.problems()[0])

    def test_video_integrity_and_qa(self):
        f = self.root / "exports/Synthetic Trip youtube.mp4"
        f.write_bytes(f.read_bytes()[: f.stat().st_size // 3])                          # truncated
        self.assertIn("youtube export", self.problems()[0])
        (self.root / "exports/qa/instagram.qa.json").write_text(json.dumps({"results": [{"level": "FAIL", "check": "true peak"}]}))
        self.assertIn("instagram technical QA fails: true peak", self.problems()[0])

    def test_paths_must_resolve_under_the_project_root(self):
        outside = self.tmp / "outside.mp4"
        outside.write_bytes((self.root / "exports/Synthetic Trip youtube.mp4").read_bytes())
        (self.root / "link.mp4").symlink_to(outside)
        for rel in (str(outside), "../outside.mp4", "link.mp4"):
            pkg = self.pkg()
            pkg["master"] = rel
            self.write(pkg)
            text, r = self.problems()
            self.assertFalse(r["ok"], rel)
            self.assertIn("resolves outside the project folder", text)

    def test_qa_sha256_is_verified_when_recorded(self):
        pkg = self.pkg()
        e = pkg["exports"][0]
        qa_path = self.root / e["qa"]
        qa = json.loads(qa_path.read_text())
        qa["sha256"] = D.sha(self.root / e["file"])
        qa_path.write_text(json.dumps(qa))
        text, r = self.problems()
        self.assertTrue(r["ok"], text)
        self.assertTrue(any("SHA-256 matches" in v for v in r["verified"]))
        qa["sha256"] = "0" * 64
        qa_path.write_text(json.dumps(qa))
        self.assertIn("different file", self.problems()[0])

    def test_not_applicable_and_platforms(self):
        p = self.pkg()
        p["reel_cover"] = {"not_applicable": "no Instagram version of this film"}
        self.write(p)
        text, r = self.problems()
        self.assertTrue(r["ok"], text)
        p["platforms"].append("tiktok")
        self.write(p)
        self.assertIn("no platform export for tiktok", self.problems()[0])
        p = self.pkg()
        del p["youtube_thumbnail"]
        self.write(p)
        self.assertIn("youtube_thumbnail: required for YouTube", self.problems()[0])

    def test_cli_check(self):
        run = lambda: subprocess.run([sys.executable, str(SKILL / "scripts/delivery.py"), "check", "--project", str(self.root)],
                                     capture_output=True, text=True)
        r = run()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("delivery    : COMPLETE", r.stdout)
        (self.root / "exports/publication/description.md").unlink()
        r = run()
        self.assertEqual(r.returncode, 2)
        self.assertIn("MISSING publication description", r.stdout)


class FinalApproval(Package):
    """A closed film was stopped by 28 instructions written for other films or older cuts, after the director had
    approved it. The approval of these exact files ends the creative discussion; nothing else is waved through."""

    def setUp(self):
        super().setUp()
        import intent
        import splice
        import story_review
        self.intent = intent
        splice.save_brief(self.root, splice.new_brief(self.root, "director"))
        for text in ("never return to the lake", "hold the quiet opening"):
            intent.main(["add", "--project", str(self.root), "--kind", "pacing", "--hard", "--text", text])
        (self.root / "editing/final-plan.json").write_text(json.dumps({"video": []}))
        p = self.pkg()
        p["director_intent"] = {"plan": "editing/final-plan.json"}
        self.write(p)
        rec = story_review.review_init(self.root / p["master"], "Independent", "Editor", project=self.root)
        for c in story_review.CATEGORIES:
            rec["observations"][c].update(status="pass", at=[0])
        rec["observations"]["framing"].update(status="fail", notes="half the frame is black at 0:01")
        rec["director_requirements"]["R1"].update(status="fail", basis="creative-review", at=[0.5], notes="returns at 0:00.5")
        (self.root / p["creative_review"]["record"]).write_text(json.dumps(rec))

    def approve(self, **kw):
        return D.approve(self.root, **{"by": "Director", "statement": "I approve both films and accept the review.",
                                       "disclosed": "message of 23 December listing the review findings"} | kw)

    def test_a_final_approval_closes_creative_findings_as_accepted_never_as_passes(self):
        self.assertFalse(self.problems()[1]["ok"])
        r = self.approve()
        self.assertTrue(r["ok"], r["problems"])
        text, r = self.problems()
        self.assertTrue(r["ok"], text)
        self.assertEqual({x["id"] for x in r["accepted_exceptions"]}, {"R1", "R2", "framing"})
        self.assertEqual(r["open_findings"], [])
        self.assertTrue(any("accepted by Director" in v and "not passes" in v for v in r["verified"]))
        self.assertTrue(any("0/2 hard requirement(s) satisfied" in v for v in r["verified"]))

    def test_a_new_export_voids_the_approval(self):
        self.approve()
        master = self.root / self.pkg()["master"]
        master.write_bytes(master.read_bytes() + b"\0")
        self.assertIn("changed since the approval", self.problems()[0])

    def test_a_fault_found_after_the_approval_is_a_problem_again(self):
        self.approve()
        p = self.pkg()
        rec_path = self.root / p["creative_review"]["record"]
        rec = json.loads(rec_path.read_text())
        rec["observations"]["sound"].update(status="fail", notes="a click at 0:01")
        rec_path.write_text(json.dumps(rec))
        self.assertIn("never told to the director", self.problems()[0])

    def change_review(self, change):
        path = self.root / self.pkg()["creative_review"]["record"]
        rec = json.loads(path.read_text())
        change(rec)
        path.write_text(json.dumps(rec))

    def test_another_fault_under_the_same_id_is_a_new_finding(self):
        self.assertTrue(self.approve()["ok"])
        self.change_review(lambda r: r["observations"]["framing"].update(notes="a head is cut at 0:00.5"))
        self.assertIn("a head is cut", self.problems()[0])
        self.assertTrue(self.approve()["ok"])
        self.change_review(lambda r: r["director_requirements"]["R2"].update(
            status="fail", basis="creative-review", at=[0.2], notes="the opening is loud"))
        self.assertIn("R2 violated", self.problems()[0])

    def test_an_instruction_given_after_the_approval_is_not_accepted_in_advance(self):
        self.assertTrue(self.approve()["ok"])
        self.intent.main(["add", "--project", str(self.root), "--kind", "pacing", "--hard", "--text", "add the harbour"])
        self.assertIn("R3 cannot be verified", self.problems()[0])

    def test_damaged_entries_and_rejected_media_nobody_could_look_for_stay_open(self):
        import splice
        clip = self.root / "rejected.mov"
        clip.write_bytes(b"rejected" * 100)
        self.intent.main(["add", "--project", str(self.root), "--kind", "exclusion", "--hard", "--text", "not that clip",
                          "--media", str(clip)])
        plan = self.root / "editing/final-plan.json"
        plan.write_text(json.dumps({"video": [{"id": "x", "path": str(self.root / "gone.mov"), "t0": 0, "t1": 1}]}))
        r = self.approve()
        self.assertTrue(any("R3 cannot be verified" in x for x in r["problems"]), r["problems"])
        plan.write_text(json.dumps({"video": []}))
        self.assertTrue(self.approve()["ok"])
        for kind in ("exclusion", "inclusion"):
            for target in ("oops", {"media": "oops"}, {"media": {"sha256": "short"}}):
                with self.subTest(kind=kind, target=target):
                    splice.update_brief(self.root, lambda d: self.intent.ledger(d)["items"][2].update(kind=kind, target=target))
                    self.assertFalse(self.approve()["ok"])

    def test_facts_that_failed_refuse_the_approval_or_stay_open_never_accepted(self):
        import fact_check

        def contradicted(*a, **k):
            return {"findings": [{"class": "contradiction", "code": "date", "severity": "fail", "message": "the date is wrong"}],
                    "exceptions": []}
        p = self.pkg()
        (self.root / "editing/facts-inventory.json").write_text("{}")
        p["factual_integrity"] = {"plan": "editing/final-plan.json", "inventory": "editing/facts-inventory.json"}
        self.write(p)
        with mock.patch.object(fact_check, "check", contradicted):
            r = self.approve()
            self.assertTrue(any("the date is wrong" in x for x in r["problems"]), r["problems"])
            self.assertNotIn("director_acceptance", self.pkg())
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                D.main(["approve", "--project", str(self.root), "--by", "Director", "--statement", "approved",
                        "--disclosed", "message of 23 December", "--archive", "archive it"])
            r = self.problems()[1]
        self.assertIn("STILL OPEN (factual verification)", out.getvalue())
        self.assertIn("the date is wrong", [x["finding"] for x in r["open_findings"]])
        self.assertNotIn("the date is wrong", str(r["accepted_exceptions"]))

    def test_without_a_final_approval_a_failed_section_still_blocks_as_before(self):
        text, r = self.problems()
        self.assertIn("framing: the reviewer failed it", text)
        self.assertIn("R1 cannot be verified", text)
        self.assertEqual(r["accepted_exceptions"], [])

    def test_a_hand_written_approval_needs_the_disclosure_too(self):
        self.approve()
        p = self.pkg()
        p["director_acceptance"]["creative_approval"]["disclosed"] = " "
        self.write(p)
        self.assertFalse(self.problems()[1]["ok"])

    def test_technical_failures_and_runtime_caps_are_not_the_approvals_to_settle(self):
        qa = self.root / "exports/qa/instagram.qa.json"
        before, package = qa.read_text(), self.pkg_path.read_text()
        qa.write_text(json.dumps({"results": [{"level": "FAIL", "check": "true peak"}]}))
        r = self.approve()
        self.assertFalse(r["ok"])
        self.assertEqual(self.pkg_path.read_text(), package, "a refused approval writes nothing")
        qa.write_text(before)
        self.intent.main(["add", "--project", str(self.root), "--kind", "format", "--hard", "--text", "cap",
                          "--scope", "edition:instagram", "--max-duration", "0.5"])
        r = self.approve()
        self.assertTrue(any("runtime cap" in x for x in r["problems"]), r["problems"])
        self.assertFalse(r["ok"])

    def test_the_words_and_the_disclosure_are_required(self):
        for missing in ("by", "statement", "disclosed"):
            with self.subTest(missing), self.assertRaises(D.DeliveryError):
                self.approve(**{missing: " "})

    def test_an_unseen_black_is_never_the_directors_to_settle(self):
        self.assertTrue("technical: declared black 2.10-2.90 s not looked at".startswith(D.GATE_TECHNICAL))

    def test_a_package_that_asks_for_the_review_gate_needs_it_passed(self):
        import review_gate
        self.assertTrue(any("never ran on" in v for v in self.problems()[1]["verified"]), "older package: a note only")
        self.assertTrue(D.template(self.root)["review_gate"])
        p = self.pkg()
        p["review_gate"] = True
        self.write(p)
        self.assertIn("review gate: never ran on", self.problems()[0])
        for e in p["exports"]:
            digest = D.sha(self.root / e["file"])
            review_gate.write_atomic(review_gate.gate_record_path(self.root, digest, "final"), json.dumps({"verdict": "PASS"}))
        self.assertNotIn("review gate", self.problems()[0])
        review_gate.write_atomic(review_gate.gate_record_path(self.root, digest, "final"),
                                 json.dumps({"verdict": "REFUSED", "missing": ["x", "y"]}))
        self.assertIn("was refused: y", self.problems()[0])
        self.assertTrue(self.approve()["ok"], "the director saw it and approved it: accepted, and named")
        review_gate.write_atomic(review_gate.gate_record_path(self.root, digest, "final"),
                                 json.dumps({"verdict": "REFUSED", "missing": ["x"]}))
        self.assertTrue(self.problems()[1]["ok"], "one point answered since: the rest is still what was approved")
        review_gate.write_atomic(review_gate.gate_record_path(self.root, digest, "cut"),
                                 json.dumps({"verdict": "REFUSED", "missing": ["technical: black at 0:02"]}))
        self.assertIn("black at 0:02", self.problems()[0], "the other stage's technical refusal counts too")
        self.assertFalse(self.approve()["ok"])
        review_gate.write_atomic(review_gate.gate_record_path(self.root, digest, "final"),
                                 json.dumps({"verdict": "REFUSED", "missing": ["x", "technical: frozen picture at 0:01"]}))
        self.assertIn("frozen picture", self.problems()[0])
        self.assertFalse(self.approve()["ok"])

    def test_requirements_of_another_film_are_named_and_not_applied(self):
        film = self.pkg()["production"]
        self.intent.main(["add", "--project", str(self.root), "--kind", "pacing", "--hard", "--text", "show the ferry",
                          "--film", "Another Episode"])
        self.assertNotIn("R3 ", self.problems()[0])
        self.assertTrue(any("do not apply to" in v and "R3" in v for v in self.problems()[1]["verified"]))
        self.intent.main(["add", "--project", str(self.root), "--kind", "pacing", "--hard", "--text", "show the summit",
                          "--film", film.upper()])                       # the same film, typed differently
        self.assertIn("R4 cannot be verified", self.problems()[0])


class Candidates(Base):
    def test_sharp_frames_rank_above_soft_ones_one_per_item(self):
        sharp, soft, film = self.tmp / "sharp.mp4", self.tmp / "soft.mp4", self.tmp / "film.mp4"
        ff("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30:duration=4", "-pix_fmt", "yuv420p", sharp)
        ff("-i", sharp, "-vf", "boxblur=12:4", "-pix_fmt", "yuv420p", soft)
        (self.tmp / "list.txt").write_text(f"file '{soft}'\nfile '{sharp}'\n")
        ff("-f", "concat", "-safe", "0", "-i", self.tmp / "list.txt", "-c", "copy", film)
        plan = {"video": [{"kind": "clip", "src": "a", "t0": 0, "t1": 4, "role": "picture"},
                          {"kind": "clip", "src": "b", "t0": 4, "t1": 8, "role": "picture"},
                          {"kind": "mov", "src": "title.mov", "t0": 0, "t1": 8}]}
        ranked = D.candidates(film, plan, every=1.0, count=5)
        self.assertEqual([c["item"] for c in ranked], [1, 0])                        # the sharp item first
        self.assertGreater(ranked[0]["sharpness"], ranked[1]["sharpness"] * 4)
        self.assertTrue(ranked[1]["soft"])
        self.assertGreaterEqual(ranked[0]["t"], 4.0)
        out = self.tmp / "cands"
        r = subprocess.run([sys.executable, str(SKILL / "scripts/delivery.py"), "candidates", "--video", str(film),
                            "--every", "1", "--count", "3", "--out", str(out)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        files = json.loads((out / "candidates.json").read_text())
        self.assertTrue(all(Path(c["file"]).is_file() for c in files))

    def test_laplacian_variance(self):
        flat = bytes([128]) * (20 * 20)
        edges = bytes([0 if (x // 2) % 2 else 255 for y in range(20) for x in range(20)])
        self.assertEqual(D.sharpness(20, 20, flat), 0.0)
        self.assertGreater(D.sharpness(20, 20, edges), 1000)


class Compose(Base):
    def frame(self, size="1920x1080"):
        f = self.tmp / "frame.png"
        ff("-f", "lavfi", "-i", f"testsrc2=size={size}", "-frames:v", "1", f)
        return f

    def spec(self, **kw):
        src = self.tmp / "source"
        src.mkdir(exist_ok=True)
        spec = {"name": "A", "kind": "youtube", "frame": str(self.frame()), "frame_time": 12.5, **kw}
        p = src / f"{spec['name']}.json"
        p.write_text(json.dumps(spec))
        return p

    def test_youtube_option_without_text(self):
        out, meta = D.compose(self.spec(), self.tmp)
        self.assertEqual(D.image_size(out), (1280, 720))
        self.assertTrue(meta["no_text"])
        self.assertEqual(meta["problems"], [])
        self.assertTrue((self.tmp / "A preview.jpg").is_file())
        self.assertGreater(D.image_size(self.tmp / "A preview.jpg")[0], 1280)
        with self.assertRaisesRegex(D.DeliveryError, "never overwritten"):
            D.compose(self.spec(), self.tmp)

    def test_reel_cover_with_title_records_boxes_and_flags_unsafe_text(self):
        stub = lambda ms, wd: json.loads(Path(ms).read_text())["layers"][0]["image"]     # no Swift here: the frame
        text = [{"text": "Night Ferry", "size": 120, "position": [0.5, 0.3], "box": [0.1, 0.25, 0.7, 0.1]},
                {"text": "Live", "size": 60, "position": [0.5, 0.92], "box": [0.3, 0.9, 0.4, 0.05]}]
        out, meta = D.compose(self.spec(name="Cover A", kind="reel", text=text, focus=[0.6, 0.5]), self.tmp, renderer=stub)
        self.assertEqual(D.image_size(out), (1080, 1920))
        self.assertEqual(meta["text_boxes"][0], [108, 480, 756, 192])
        self.assertEqual(len(meta["problems"]), 1)
        self.assertIn("leaves the 3:4 grid", meta["problems"][0])
        self.assertEqual(D.image_size(self.tmp / "Cover A preview.jpg"), (2160, 1920))

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("swift"), "titles render with Swift on macOS")
    def test_title_renders_with_motion_render(self):
        text = [{"text": "Night Ferry", "size": 110, "position": [0.4, 0.4], "box": [0.1, 0.32, 0.6, 0.16]}]
        out, meta = D.compose(self.spec(name="B", text=text, shapes=[{"rect": [0.08, 0.3, 0.64, 0.2], "color": "#00000099"}]), self.tmp)
        self.assertEqual(D.image_size(out), (1280, 720))
        self.assertEqual(meta["problems"], [])

    def test_sheet(self):
        opts = []
        for n in "ABC":
            o = self.tmp / f"{n}.jpg"
            ff("-f", "lavfi", "-i", "testsrc2=size=1280x720", "-frames:v", "1", o)
            opts.append(o)
        out = D.sheet(opts, self.tmp / "sheet.jpg")
        w, h = D.image_size(out)
        self.assertEqual(h, 380)
        self.assertGreater(w, 3 * 640)
        with self.assertRaises(D.DeliveryError):
            D.sheet(opts[:1], self.tmp / "one.jpg")


if __name__ == "__main__":
    unittest.main(verbosity=2)
