#!/usr/bin/env python3
"""The guided native Premiere route after Build (issue #63 item 04): Review, the director's revision decision, Export QA,
Delivery, the final approval and the archive, driven through scripts/handoff.py with tiny generated media.

    python3 tests/test_handoff_native_route.py

What is real: the guided hand-off's evidence and acts for every phase from Build on, verify_export.py and audio_qa.py on
the finished export, story_review.py's binding of the review to that export, delivery.py check of the package,
lifecycle.py, cleanup's final-products archive with its manifest and vault re-verification, and the retention checkpoint.

What is stood in, and labelled so: Premiere. The two producer receipts the exclusive operator's native_build.py and
native_finish.py write (`evidence_level: native`) are written by this test around a generated export and a placeholder
.prproj, under the fake app boundary (SPLICE87_APP_BOUNDARY=fake); no connector is called. The director's approvals,
the independent reviewer's observations and the delivery assets are recorded by the test as decisions and files.
This is synthetic-tested evidence of the guided route's software, not native acceptance: a live director-led Premiere
lifecycle on a disposable project remains the acceptance step (references/native-acceptance-plan.md).
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(SKILL / "tests"))
import handoff as H  # noqa: E402
import splice  # noqa: E402
from fe_testkit import ModuleEnv, permissive_storage_policy  # noqa: E402

ENV = ModuleEnv.temp_home(prefix="fe-native-route-home-", SPLICE87_OFFLINE="1", SPLICE87_APP_BOUNDARY="fake")
ENV.install(globals())
H.bind(splice)


def ff(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], check=True)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def checked(_ctx):
    return "checked (stood in: earlier phases are covered by test_handoff_e2e)", None, "1" * 64


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg and ffprobe are needed")
class NativeRouteAfterBuild(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        t = Path(tempfile.mkdtemp(prefix="fe-native-route-")).resolve()
        self.addCleanup(shutil.rmtree, t, ignore_errors=True)
        self.root = t / "Summer Film"
        self.archive = t / "archive"
        self.archive.mkdir()
        (self.root / "editing").mkdir(parents=True)
        self.env = patch.dict("os.environ", {"FILM_EDITOR_STORAGE_POLICY": permissive_storage_policy()})
        self.env.start()
        self.addCleanup(self.env.stop)
        write(self.root / "editing" / "brief.json", json.dumps({
            "kind": splice.KIND, "schema": splice.SCHEMA, "discovered": {}, "revision": 0, "production": "Summer Film",
            "complete": True, "mode": "director",
            "answers": {"story": {"value": "a synthetic native test", "source": "director"},
                        "platforms": {"value": "none", "source": "director"}}}))
        H.update_state(self.root, lambda d: d.update(backend=H.NATIVE_BACKEND))
        self.paths = H.native_paths(self.ctx(), 1)
        write(self.root / "editing" / "paper-edit.md", "# Paper edit\n\nSynthetic native assembly")
        write(self.paths.plan, '{"video": [{"src": "shot.mp4"}]}')
        write(self.paths.project, "Placeholder for the saved Premiere project (stood in)")
        self.paths.export.parent.mkdir(parents=True, exist_ok=True)
        ff("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=2", "-f", "lavfi",
           "-i", "sine=frequency=440:duration=2:sample_rate=48000", "-af", "volume=-12dB", "-c:v", "libx264",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", self.paths.export)
        self.patches = [patch.dict(H.EVIDENCE, {k: checked for k in ("preflight", "discovery", "direction")})]
        real = H.approval_valid
        self.patches.append(patch.object(H, "approval_valid", side_effect=lambda ctx, point: (
            ({"by": "Test Director"}, None) if point == "direction" else real(ctx, point))))
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        H.record_approval(self.root, "paper-edit", "Test Director", "synthetic: the paper edit and plan are approved")
        self.write_receipts()

    def ctx(self, **opts):
        return H.context(self.root, None, SimpleNamespace(**opts))

    def write_receipts(self):
        """What the exclusive operator's guided native_build.py and native_finish.py write (stood in, no connector)."""
        ctx = self.ctx()
        build = dict(sequence=self.paths.sequence, plan=str(self.paths.plan), saved=True, readback_problems=[],
                     last_verified_save={"path": str(self.paths.project)},
                     guided=dict(evidence_level="native", plan_sha256=H.sha_file(self.paths.plan),
                                 plan_subject_sha256=H.ev_plan(ctx)[2], project=str(self.paths.project),
                                 project_sha256=H.sha_file(self.paths.project), sequence_id="premiere-seq-001",
                                 timeline_sha256="1" * 64, export=str(self.paths.export)))
        H.jsave(self.paths.report, build)
        H.jsave(Path(f"{self.paths.export}.qa.json"), dict(
            evidence_level="native", sequence=self.paths.sequence, file=str(self.paths.export),
            native_sequence=dict(name=self.paths.sequence, project=str(self.paths.project), sequence_id="premiere-seq-001"),
            saved_project_sha256=H.sha_file(self.paths.project), sha256=H.sha_file(self.paths.export),
            loudness_ok=True, true_peak_ok=True, guided_build_sha256=H.sha_file(self.paths.report)))

    def open_key(self):
        return H.snapshot(self.root)["open"]["key"]

    def fill_review(self):
        import story_review
        rec = story_review.review_init(self.paths.export, "Independent Reviewer", "splice.py run (the editing session)")
        for category in story_review.CATEGORIES:
            rec["observations"][category].update(status="pass", at=["00:00:01.0"], notes=f"{category}: synthetic")
        write(H.review_record(self.ctx()), json.dumps(rec))

    def assemble_delivery(self):
        root, master = self.root, self.paths.export
        pub = root / "exports" / "publication"
        (pub / "title.txt").parent.mkdir(parents=True, exist_ok=True)
        (pub / "title.txt").write_text("Summer Film\n")
        (pub / "description.md").write_text("A synthetic film made for a test.\n")
        (pub / "credits.md").write_text("## Music\nNone: a synthetic tone.\n\n## Rights\nNo third-party material.\n")
        (root / "editing" / "review-notes.md").write_text("Independent review: ready.\n")
        th = root / "exports" / "thumbnails"
        (th / "source").mkdir(parents=True, exist_ok=True)
        youtube = root / "exports" / "Summer Film YT.mp4"
        shutil.copy2(master, youtube)
        for name, colour in (("A", "navy"), ("B", "olive")):
            ff("-f", "lavfi", "-i", f"color=c={colour}:size=1280x720:duration=1", "-frames:v", "1", "-q:v", "4",
               th / f"{name}.jpg")
            (th / f"{name}.jpg.json").write_text(json.dumps({"no_text": True, "text_boxes": [], "subject_boxes": []}))
        (th / "source" / "A.json").write_text("{}")
        pkg = {"schema": 1, "kind": "film-editor/delivery-package", "production": "Summer Film", "platforms": ["youtube"],
               "master": H.rel(root, master),
               "exports": [{"platform": "youtube", "file": H.rel(root, youtube),
                            "qa": H.rel(root, H.qa_path(self.ctx(), master))}],
               "youtube_thumbnail": {"file": "exports/thumbnails/A.jpg",
                                     "options": ["exports/thumbnails/A.jpg", "exports/thumbnails/B.jpg"],
                                     "sources": "exports/thumbnails/source"},
               "metadata": {"title": "exports/publication/title.txt", "description": "exports/publication/description.md",
                            "credits": "exports/publication/credits.md"},
               "premiere_project": self.paths.project.name,
               "creative_review": {"file": "editing/review-notes.md", "reviewer": "Independent Reviewer",
                                   "author": "splice.py run (the editing session)", "record": "editing/review-record.json"},
               "factual_integrity": {"not_applicable": {"reason": "synthetic film with no factual claims",
                                                        "approved_by": "Test Director", "at": "2026-12-10"}},
               "stage": "definitive"}
        write(root / "exports" / "delivery.json", json.dumps(pkg, indent=1))

    def test_build_to_archive_on_the_guided_native_route(self):
        # Build: the operator's receipts are adopted; nothing is rebuilt and no connector is called
        self.assertEqual(self.open_key(), "build")
        with patch.object(H, "run_tool") as run_tool:
            act = H.act_build(self.ctx())
        run_tool.assert_not_called()
        self.assertEqual(act.kind, "done", act.message)
        H.record_approval(self.root, "rough-cut", "Test Director", "synthetic: the rough cut works")
        self.assertEqual(self.open_key(), "review")

        # Review: bound to the exact finished export; the director's decision then closes the revision phase
        with self.assertRaises(SystemExit):
            H.revise(self.root, True, None, "Test Director", "synthetic: nothing more")
        self.fill_review()
        self.assertIsNotNone(H.ev_review(self.ctx())[0])
        self.assertEqual(self.open_key(), "revision")
        H.revise(self.root, True, None, "Test Director", "synthetic: that is the cut")
        self.assertEqual(self.open_key(), "export-qa")

        # Export QA: the real verifier on the finished export; retention stays report-only on the native route
        act = H.act_export_qa(self.ctx())
        self.assertEqual(act.kind, "done", act.message)
        qa = json.loads(H.qa_path(self.ctx(), self.paths.export).read_text())
        self.assertEqual(qa["sha256"], H.sha_file(self.paths.export))
        self.assertEqual(qa["measured_by"], "verify_export.py, run by splice.py run")
        self.assertIsNotNone(H.ev_export_qa(self.ctx())[0])
        last = json.loads((self.root / ".film-editor" / "retention" / "files-last.json").read_text())
        self.assertEqual((last["mode"], last["blockers"][0]), ("report", "guided Premiere retention is report-only"))
        self.assertEqual(self.open_key(), "delivery")
        self.assertIn('"premiere_project": "Summer Film.prproj"', H.act_delivery(self.ctx()).message)

        # Delivery: the definitive package names the exact export and the verified Premiere project
        self.assemble_delivery()
        label, note, _ = H.ev_delivery(self.ctx())
        self.assertIsNotNone(label, note)
        self.assertIsNone(H.approval_valid(self.ctx(), "final")[0])
        self.assertEqual(self.open_key(), "delivery")                # waits for the final approval
        H.record_approval(self.root, "final", "Test Director", "synthetic: this is the final film",
                          confirm=H.fingerprint(self.ctx(), "final"))
        self.assertEqual(self.open_key(), "archive")
        self.assertEqual(H.precheck(self.ctx(), "archive").kind, "decision")

        # Archive: local final products, re-verified against the manifest, naming the approved edition
        act = H.act_archive(self.ctx(archive_to=str(self.archive)))
        self.assertEqual(act.kind, "done", act.message)
        label, note, _ = H.ev_archive(self.ctx(), full=True)
        self.assertIsNotNone(label, note)
        self.assertIn("re-verified", label)
        snap = H.snapshot(self.root)
        self.assertTrue(all(p["done"] for p in snap["phases"]), [(p["key"], p.get("note")) for p in snap["phases"]
                                                                 if not p["done"]])
        film = self.archive / "Summer Film"
        import vault
        self.assertEqual(vault.verify_products(film)["status"], "verified")
        manifest = json.loads((film / vault.PRODUCTS_SIDECAR / "manifest.json").read_text())
        self.assertEqual(manifest["approved_version"], "v01")
        self.assertIn(H.sha_file(self.paths.export), {e["sha256"] for e in manifest["entries"]})
        self.assertTrue(self.paths.project.is_file() and self.paths.export.is_file(), "the archive moved an original")

        # Nothing is inferred: a changed saved project reopens Build and everything after it
        keep = self.paths.project.read_bytes()
        self.paths.project.write_bytes(keep + b" changed after the archive")
        snap = H.snapshot(self.root)
        done = {p["key"]: p["done"] for p in snap["phases"]}
        self.assertFalse(any(done[k] for k in ("build", "review", "revision", "export-qa", "delivery", "archive")), done)
        self.paths.project.write_bytes(keep)
        self.assertTrue(all(p["done"] for p in H.snapshot(self.root)["phases"]))

    def test_export_qa_on_exfat_tolerates_appledouble_companions_that_move_with_their_files(self):
        # native acceptance 2026-12-11 (#63): on exFAT each QA frame had a "._" companion; moving the frame moved
        # the companion too, and the sidecar loop then crashed on the companion it had listed
        H.act_build(self.ctx())
        H.record_approval(self.root, "rough-cut", "Test Director", "synthetic: the rough cut works")
        self.fill_review()
        H.revise(self.root, True, None, "Test Director", "synthetic: that is the cut")
        real_tool, real_replace = H.run_tool, H.os.replace

        def tool(root, script, *args):
            result = real_tool(root, script, *args)
            if script == "verify_export.py":
                staging = Path(args[1])
                for f in list(staging.iterdir()):
                    (staging / f"._{f.name}").write_bytes(b"\x00\x05\x16\x07")
            return result

        def replace(src, dst):
            real_replace(src, dst)
            companion = Path(src).with_name(f"._{Path(src).name}")
            if companion.exists():
                real_replace(companion, Path(dst).with_name(companion.name))

        with patch.object(H, "run_tool", side_effect=tool), patch.object(H.os, "replace", side_effect=replace):
            act = H.act_export_qa(self.ctx())
        self.assertEqual(act.kind, "done", act.message)

    def test_export_qa_refuses_an_export_that_differs_from_the_finish_receipt(self):
        with patch.object(H, "run_tool"):
            H.act_build(self.ctx())
        H.record_approval(self.root, "rough-cut", "Test Director", "synthetic: the rough cut works")
        self.fill_review()
        H.revise(self.root, True, None, "Test Director", "synthetic: that is the cut")
        ff("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
           self.paths.export)                                       # re-exported outside the operator's finish
        act = H.act_export_qa(self.ctx())
        self.assertEqual(act.kind, "blocked")
        self.assertFalse(H.qa_path(self.ctx(), self.paths.export).exists())
        self.assertEqual(self.open_key(), "build", "a changed export is a new edition the operator must finish")

    def test_delivery_without_the_verified_project_never_reaches_the_archive(self):
        with patch.object(H, "run_tool"):
            H.act_build(self.ctx())
        H.record_approval(self.root, "rough-cut", "Test Director", "synthetic: the rough cut works")
        self.fill_review()
        H.revise(self.root, True, None, "Test Director", "synthetic: that is the cut")
        self.assertEqual(H.act_export_qa(self.ctx()).kind, "done")
        self.assemble_delivery()
        pkg = json.loads((self.root / "exports" / "delivery.json").read_text())
        pkg["premiere_project"] = "Another.prproj"
        write(self.root / "Another.prproj", "another project")
        write(self.root / "exports" / "delivery.json", json.dumps(pkg))
        self.assertIsNone(H.fingerprint(self.ctx(), "final"))
        act = H.act_archive(self.ctx(archive_to=str(self.archive)))
        self.assertEqual(act.kind, "blocked")
        self.assertFalse((self.archive / "Summer Film").exists())


if __name__ == "__main__":
    unittest.main()
