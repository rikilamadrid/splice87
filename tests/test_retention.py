#!/usr/bin/env python3
"""The one retention engine (storage_plan.py) and its command line (retention.py) on synthetic productions: cleanup's
protected set (film-level approved/final/keep), case and Unicode folding, source kinds, the lease guard, reversible hold,
and purge against a verified independent copy. Temp folders and an isolated data home only; no Adobe application.

    python3 tests/test_retention.py

The purge tests reach the cross-device check with `device_of` replaced (a second volume is not available to a test);
every refusal test runs the real check, and `test_purge_refuses_an_archive_on_the_same_device` uses the real devices.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
sys.path.insert(0, str(HERE))
import cleanup as C  # noqa: E402
import retention as R  # noqa: E402
import storage_plan as SP  # noqa: E402
from fe_testkit import ModuleEnv  # noqa: E402

_policy_dir = tempfile.mkdtemp(prefix="fe-ret-policy-")
Path(_policy_dir, "policy.json").write_text(json.dumps({"production_roots": []}))
ENV = ModuleEnv.temp_home(prefix="fe-ret-home-", FILM_EDITOR_STORAGE_POLICY=str(Path(_policy_dir) / "policy.json"),
                          SPLICE87_STORAGE_ROOTS=None)
ENV.install(globals())
OLD = time.time() - 3 * 3600
OTHER_DEVICE = lambda p: 1 if "archive" in str(p) else 2   # noqa: E731  (only where a second volume is needed)


def master(path):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=64x64:d=1", str(path)], check=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-ret-")).resolve()
        self.root = self.tmp / "Film"
        (self.root / "exports").mkdir(parents=True)
        (self.root / ".film-editor").mkdir()
        (self.root / "fixture.prproj").write_bytes(b"<PremiereData/>")      # references are known (none): holding may proceed
        self.doc = {"schema": 1, "kind": "film-editor/versions", "films": {"*": {"versions": {}}}}
        for n in range(1, 6):
            f = self.root / "exports" / f"Film v{n:02d}.mp4"
            if n in (1, 2, 3, 4):
                master(f)
            else:
                f.write_bytes(b"x" * 100)
            os.utime(f, (OLD, OLD))
            self.doc["films"]["*"]["versions"][f"v{n:02d}"] = {"artifacts": [f"exports/{f.name}"]}
        self.save()
        for n in (3, 4):
            R.validate(self.root, "*", f"v{n:02d}", self.root / "exports" / f"Film v{n:02d}.mp4", "tester")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def reload(self):
        self.doc = json.loads((self.root / ".film-editor" / "versions.json").read_text())

    def save(self):
        (self.root / ".film-editor" / "versions.json").write_text(json.dumps(self.doc))

    def versions(self):
        return self.doc["films"]["*"]["versions"]

    def roles(self):
        return {r["version"]: r["role"] for r in R.status(self.root)["versions"]["*"]}

    def held_names(self):
        return sorted(Path(h["path"]).name for h in R.make_plan(self.root)["hold"])

    def write(self, rel, data=b"derived", old=True):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        if old:
            os.utime(p, (OLD, OLD))
        return p

    def hold_all(self):
        plan = R.make_plan(self.root)
        SP.write_plan(plan)
        SP.apply_hold(self.root, plan["plan_id"], yes=True)
        return plan

    def archive_copy(self, plan, names=None):
        archive = self.tmp / "archive"
        for h in plan["hold"]:
            dst = archive / h["path"]
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(self.root / SP.HOLDING / next(
                e["held"] for e in json.loads((self.root / SP.HOLDING / "manifest.json").read_text())
                if Path(e["original"]).name == Path(h["path"]).name), dst)
        return archive

    def purge(self, plan, archive=None, **kw):
        return SP.purge(self.root, plan["plan_id"], archive or self.tmp / "archive", yes=True, device_of=OTHER_DEVICE, **kw)

    def manifest(self):
        return json.loads((self.root / SP.HOLDING / "manifest.json").read_text())


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg")
class Classification(Base):
    def test_a_kept_kdenlive_reference_protects_its_media_from_a_hold(self):
        candidate = self.root / "exports" / "Film v01.mp4"
        plan = R.make_plan(self.root)
        self.assertIn(candidate.name, self.held_names())
        SP.write_plan(plan)
        self.write("editing/Current.KDENLIVE", f'''<mlt><chain id="clip1">
            <property name="resource">{candidate.as_posix()}</property>
            </chain><playlist id="main_bin"><entry producer="clip1"/></playlist></mlt>'''.encode())

        report = SP.retention_report(self.root)
        self.assertEqual([Path(c["path"]).name for c in report["candidates"]], ["Film v02.mp4"])
        self.assertFalse(report["dependency_blockers"])
        self.assertIn("exports/Film v01.mp4", report["protected"])
        with self.assertRaisesRegex(SP.Refused, "no longer a retention candidate"):
            SP.apply_hold(self.root, plan["plan_id"], yes=True)
        self.assertTrue(candidate.is_file())
        self.assertFalse((self.root / SP.HOLDING).exists())

    def test_appledouble_companions_of_projects_are_not_projects(self):
        # exFAT, FAT and network volumes (native acceptance 2026-12-11): a copied .prproj gets a `._` companion beside it
        self.write(".film-editor/retention/backups/run/fixture.prproj", b"<PremiereData/>", old=False)
        self.write(".film-editor/retention/backups/run/._fixture.prproj",
                   b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X        " + b"\xb0" * 64, old=False)
        self.write("._fixture.prproj", b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X        ", old=False)
        report = SP.retention_report(self.root)
        self.assertFalse(report["dependency_blockers"], report["dependency_blockers"])
        self.assertIn("Film v01.mp4", self.held_names())
        projects = [p.name for p in C.project_files(self.root, include_unverified_projects=True)]
        self.assertNotIn("._fixture.prproj", projects)

    def test_storage_prproj_files_applies_the_same_appledouble_filter(self):
        import storage
        self.write("editing/Film.prproj", b"<PremiereData/>", old=False)
        self.write("editing/._Film.prproj", b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X        ", old=False)
        self.write("editing/._Other.prproj", b"<PremiereData/>", old=False)   # named ._ but no magic: still a project
        names = sorted(p.name for p in storage.prproj_files(self.root / "editing"))
        self.assertEqual(names, ["._Other.prproj", "Film.prproj"])
        self.assertIs(C.is_appledouble, storage.is_appledouble, "one filter, not two")

    def test_appledouble_companions_are_not_review_exports(self):
        # #53: on exFAT a `._` companion beside an export must not count as the cut's review export
        import splice
        self.write("exports/._Film v02.mp4", b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X        ", old=False)
        self.write("exports/._Other.mp4", b"not appledouble", old=False)     # named ._ but no magic: still listed
        listed = splice.exports_of(self.root, 100)
        self.assertNotIn("._Film v02.mp4", listed)
        self.assertIn("._Other.mp4", listed)

    def test_a_dot_underscore_project_that_is_not_appledouble_still_blocks(self):
        self.write("._fixture.prproj", b"<PremiereData>", old=False)
        report = SP.retention_report(self.root)
        self.assertTrue(any("cannot read the Premiere project" in b for b in report["dependency_blockers"]))

    def test_an_unreadable_kdenlive_project_still_blocks_every_hold(self):
        plan = R.make_plan(self.root)
        SP.write_plan(plan)
        self.write("editing/Current.kdenlive", b"<mlt><chain id='clip1'>")
        report = SP.retention_report(self.root)
        self.assertFalse(report["candidates"])
        self.assertIn("independent editor project dependencies are unverified", report["dependency_blockers"])
        with self.assertRaisesRegex(SP.Refused, "no longer a retention candidate"):
            SP.apply_hold(self.root, plan["plan_id"], yes=True)
        self.assertFalse((self.root / SP.HOLDING).exists())

    def test_an_independent_only_production_can_hold_unreferenced_superseded_exports(self):
        (self.root / "fixture.prproj").unlink()
        self.write("editing/cut.mlt", b'''<mlt root="../exports"><producer id="p">
            <property name="resource">Film v02.mp4</property></producer>
            <producer id="q"><property name="resource">gone.mov</property></producer></mlt>''', old=False)
        report = SP.retention_report(self.root)
        self.assertFalse(report["dependency_blockers"])
        self.assertEqual([Path(c["path"]).name for c in report["candidates"]], ["Film v01.mp4"])
        self.assertIn("exports/Film v02.mp4", report["protected"])
        self.assertEqual(report["missing_media"], {"editing/cut.mlt": [str(self.root / "exports" / "gone.mov")]})

    def test_a_build_pointer_to_an_out_of_tree_kdenlive_project_protects_its_media(self):
        folder = self.tmp / "outside" / "artifacts" / "cut_v01-20261210T000000"
        folder.mkdir(parents=True)
        (folder / "timeline.kdenlive").write_text(
            f'<mlt><chain id="c"><property name="resource">{self.root / "exports" / "Film v01.mp4"}</property></chain></mlt>')
        (folder / "cut_v01.result.json").write_text(json.dumps({"stage": {"artifacts": [str(folder / "timeline.kdenlive")]}}))
        self.write(".film-editor/independent/cut_v01.json", json.dumps({"result": str(folder / "cut_v01.result.json")}).encode())
        report = SP.retention_report(self.root)
        self.assertFalse(report["dependency_blockers"])
        self.assertEqual([Path(c["path"]).name for c in report["candidates"]], ["Film v02.mp4"])
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        (folder / "timeline.kdenlive").write_text(
            f'<mlt><chain id="c"><property name="resource">{self.root / "exports" / "Film v02.mp4"}</property></chain></mlt>')
        result = self.purge(plan, archive)          # the out-of-tree project now uses the held file: it stays held
        self.assertEqual((result["deleted"], result["kept"]), (0, 1))
        self.assertIn("independent editor project", result["skipped"]["exports/Film v02.mp4"])
        (folder / "timeline.kdenlive").write_text("<mlt><chain>")
        with self.assertRaisesRegex(SP.Refused, "independent editor project dependencies are unverified"):
            self.purge(plan, archive)

    def test_another_productions_kdenlive_project_protects_shared_media(self):
        shared = self.tmp / "Other film"
        (shared / "edit").mkdir(parents=True)
        (shared / "edit" / "cut.kdenlive").write_text(
            '<mlt><chain id="c"><property name="resource">../../Film/exports/Film v01.mp4</property></chain></mlt>')
        report = SP.retention_report(self.root, also_scan=(shared,))
        self.assertFalse(report["dependency_blockers"])
        self.assertEqual([Path(c["path"]).name for c in report["candidates"]], ["Film v02.mp4"])
        (shared / "edit" / "cut.kdenlive").write_text("<mlt><chain>")
        report = SP.retention_report(self.root, also_scan=(shared,))
        self.assertFalse(report["candidates"])
        self.assertIn("independent editor project dependencies are unverified in Other film",
                      report["dependency_blockers"])

    def test_a_fablecut_project_protects_the_media_it_names(self):
        (self.root / "fixture.prproj").unlink()
        editor = Path(".film-editor/independent/artifacts/fablecut-x/native/editor")
        self.write(editor / "project.json", json.dumps({"media": [
            {"id": "m_a", "src": "/media/clip.mp4", "proxyOf": str(self.root / "exports" / "Film v01.mp4")}]}).encode(),
            old=False)
        self.write(editor / "media" / "clip.mp4", b"staged", old=False)
        report = SP.retention_report(self.root)
        self.assertFalse(report["dependency_blockers"])
        self.assertEqual([Path(c["path"]).name for c in report["candidates"]], ["Film v02.mp4"])

    def test_a_related_independent_store_is_a_blocker_even_if_its_target_is_unavailable(self):
        shared = self.tmp / "Other film"
        (shared / ".film-editor").mkdir(parents=True)
        (shared / ".film-editor" / "independent").symlink_to(self.tmp / "missing", target_is_directory=True)
        report = SP.retention_report(self.root, also_scan=(shared,))
        self.assertFalse(report["candidates"])
        self.assertIn("independent editor project dependencies are unverified in Other film",
                      report["dependency_blockers"])

    def test_latest_validated_plus_one_rollback_and_the_rest_superseded(self):
        self.assertEqual(self.roles(), {5: "in-flight", 4: "current", 3: "rollback", 2: "superseded", 1: "superseded"})

    def test_nothing_validated_means_nothing_superseded(self):
        self.reload()
        for v in self.versions().values():
            v.pop("validated", None)
        self.save()
        self.assertEqual(set(self.roles().values()), {"in-flight"})
        self.assertEqual(R.make_plan(self.root)["hold"], [])

    def test_a_validated_master_that_changed_is_not_evidence_and_stays_kept(self):
        (self.root / "exports" / "Film v04.mp4").write_bytes(b"re-exported after validation")
        os.utime(self.root / "exports" / "Film v04.mp4", (OLD, OLD))
        roles = self.roles()
        self.assertEqual(roles[4], "unverified")
        self.assertEqual(roles[3], "current")
        self.assertEqual(roles[1], "superseded")
        self.assertNotIn("Film v04.mp4", self.held_names())

    def test_the_plan_holds_only_superseded_files_and_changes_nothing(self):
        self.assertEqual(self.held_names(), ["Film v01.mp4", "Film v02.mp4"])
        self.assertTrue((self.root / "exports" / "Film v01.mp4").exists())

    def test_a_file_shared_with_a_kept_version_and_recent_files_are_protected(self):
        self.reload()
        self.versions()["v04"]["artifacts"].append("exports/Film v01.mp4")
        self.save()
        os.utime(self.root / "exports" / "Film v02.mp4", None)
        plan = R.make_plan(self.root)
        self.assertEqual(plan["hold"], [])
        self.assertIn("kept version", plan["protected"]["exports/Film v01.mp4"])
        self.assertIn("15 minutes", plan["protected"]["exports/Film v02.mp4"])

    def test_files_inside_a_git_working_tree_are_never_held(self):
        (self.root / "exports" / ".git").mkdir()
        plan = R.make_plan(self.root)
        self.assertEqual(plan["hold"], [])
        self.assertIn("git working tree", plan["protected"]["exports/Film v01.mp4"])

    def test_a_hard_linked_file_is_never_held(self):
        os.link(self.root / "exports" / "Film v01.mp4", self.tmp / "elsewhere.mp4")
        self.assertEqual(self.held_names(), ["Film v02.mp4"])

    def test_a_file_another_production_references_is_never_held(self):
        other = self.tmp / "Other Film"
        (other / ".film-editor").mkdir(parents=True)
        victim = os.path.realpath(self.root / "exports" / "Film v02.mp4")
        (other / "Other.prproj").write_text(f"<Project><FilePath>{victim}</FilePath></Project>")
        names = sorted(Path(h["path"]).name for h in R.make_plan(self.root, also_scan=[other])["hold"])
        self.assertEqual(names, ["Film v01.mp4"])

    def test_a_production_without_records_is_refused(self):
        os.remove(self.root / ".film-editor" / "versions.json")
        with self.assertRaises(R.Refused):
            R.status(self.root)

    def test_validate_needs_a_real_master_and_records_its_hash(self):
        with self.assertRaises(R.Refused):
            R.validate(self.root, "*", "v05", self.root / "exports" / "Film v05.mp4", "x")
        self.reload()
        self.assertEqual(len(self.versions()["v04"]["validated"]["sha256"]), 64)

    def test_native_edition_is_bound_only_to_its_exact_validated_master(self):
        project = self.root / "fixture.prproj"
        project.write_text("<PremiereData><Sequence><Name>Film v04</Name></Sequence></PremiereData>")
        master = self.root / "exports" / "Film v04.mp4"
        qa_path = Path(f"{master}.qa.json")
        qa = {
            "sha256": SP.digest_file(master), "loudness_ok": True, "true_peak_ok": True,
            "native_sequence": {"project": str(project), "sequence_id": "id-04", "name": "Film v04",
                                "width": 64, "height": 64, "duration": 1, "fps": 25},
            "probe": {"duration": 1, "streams": [{"codec_type": "video", "width": 64, "height": 64}]},
        }
        qa_path.write_text(json.dumps(qa))
        version = R.validate(self.root, "*", "v04", master, "tester")
        self.assertEqual(version["native_editions"]["1x1"]["sequence_id"], "id-04")
        self.assertEqual(version["native_editions"]["1x1"]["project"], "fixture.prproj")
        qa["sha256"] = "0" * 64
        qa_path.write_text(json.dumps(qa))
        self.assertIsNone(R.native_edition(self.root, master, SP.digest_file(master), 4, "*"))

    def test_the_default_archive_comes_from_the_configured_archive_role_root(self):
        cfg = self.tmp / "roots.json"
        cfg.write_text(json.dumps({"roots": [{"path": str(self.tmp / "arch"), "kind": "internal", "role": "archive"}]}))
        old = os.environ.get("SPLICE87_STORAGE_ROOTS")
        try:
            os.environ["SPLICE87_STORAGE_ROOTS"] = str(cfg)
            self.assertEqual(SP.configured_archive(self.root), self.tmp / "arch" / "Film")
            self.assertEqual(R.status(self.root)["archive_root"], str(self.tmp / "arch" / "Film"))
        finally:
            if old is None:
                os.environ.pop("SPLICE87_STORAGE_ROOTS", None)
            else:
                os.environ["SPLICE87_STORAGE_ROOTS"] = old


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg")
class ClevelApproval(Base):
    """Item 1: cleanup writes film-level approved/final/keep; the engine must keep exactly what cleanup keeps."""

    def test_film_level_approved_and_keep_are_both_kept_and_nothing_is_planned(self):
        self.reload()
        self.doc["films"]["*"]["approved"] = "v01"
        self.doc["films"]["*"]["keep"] = ["v02"]
        self.save()
        roles = self.roles()
        self.assertEqual((roles[1], roles[2]), ("approved", "approved"))
        self.assertEqual(R.make_plan(self.root)["hold"], [])
        self.assertTrue(R.gate(self.root)["ok"])

    def test_final_is_kept_too(self):
        self.reload()
        self.doc["films"]["*"]["final"] = "v02"
        self.save()
        self.assertEqual(self.held_names(), ["Film v01.mp4"])

    def test_a_version_approved_after_it_was_held_is_never_purged(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        self.reload()
        self.doc["films"]["*"]["approved"] = "v01"
        self.doc["films"]["*"]["keep"] = ["v02"]
        self.save()
        got = self.purge(plan, archive)
        self.assertEqual(got["deleted"], 0, got)
        self.assertEqual(len(self.manifest()), 2)
        self.assertEqual(SP.restore_held(self.root)["restored"], 2)

    def test_hold_refuses_a_plan_made_before_the_approval(self):
        plan = R.make_plan(self.root)
        SP.write_plan(plan)
        self.reload()
        self.doc["films"]["*"]["approved"] = "v01"
        self.save()
        with self.assertRaisesRegex(R.Refused, "no longer a retention candidate"):
            SP.apply_hold(self.root, plan["plan_id"], yes=True)
        self.assertTrue((self.root / "exports" / "Film v01.mp4").exists())

    def test_an_approved_version_record_and_lifecycle_deliverables(self):
        self.reload()
        self.versions()["v02"]["approved"] = True
        self.save()
        self.assertEqual(self.roles()[2], "approved")


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg")
class Folding(Base):
    """Item 4: case and Unicode NFC folding on realpaths."""

    def test_a_kept_version_naming_a_file_in_another_case_keeps_it(self):
        self.reload()
        self.versions()["v04"]["artifacts"].append("exports/FILM V01.MP4")
        self.save()
        self.assertEqual(self.held_names(), ["Film v02.mp4"])

    def test_a_superseded_record_spelled_in_another_case_is_never_held_twice_or_as_another_file(self):
        self.reload()
        self.versions()["v02"]["artifacts"] = ["exports/FILM V02.MP4", "exports/Film v02.mp4"]
        self.save()
        names = [h["path"] for h in R.make_plan(self.root)["hold"]]
        self.assertEqual(len(names), len(set(n.casefold() for n in names)), names)
        self.assertTrue(set(names) <= {"exports/Film v01.mp4", "exports/Film v02.mp4"})

    def test_the_delivery_package_protects_a_file_whatever_its_spelling(self):
        (self.root / "exports" / "delivery.json").write_text(json.dumps(
            {"kind": "film-editor/delivery-package", "master": "exports/FILM V01.MP4",
             "exports": [{"file": "exports/FILM V01.MP4"}]}))
        self.assertNotIn("Film v01.mp4", self.held_names())

    def test_unicode_normalisation_forms_are_one_name(self):
        nfd = unicodedata.normalize("NFD", "exports/Café v01.mp4")
        nfc = unicodedata.normalize("NFC", "exports/Café v01.mp4")
        self.assertNotEqual(nfd, nfc)
        self.write(nfd, b"d")
        self.reload()
        self.versions()["v01"]["artifacts"].append(nfd)
        self.versions()["v04"]["artifacts"].append(nfc)        # a kept version names it in the other form
        self.save()
        self.assertNotIn(unicodedata.normalize("NFC", "Café v01.mp4"),
                         [unicodedata.normalize("NFC", n) for n in self.held_names()])

    def test_a_case_variant_of_a_held_file_is_not_purged_when_a_kept_version_names_it(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        self.reload()
        self.versions()["v04"]["artifacts"].append("exports/FILM V01.MP4")
        self.save()
        got = self.purge(plan, archive)
        self.assertEqual(got["deleted"], 1)
        self.assertIn("a kept version", list(got["skipped"].values())[0])


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg")
class SourceKinds(Base):
    """Item 5: only cleanup's derived categories are ever held."""

    def test_sources_of_a_superseded_version_are_never_held(self):
        sources = ["music/theme.wav", "photos/portrait.png", "graphics/sources/title.png", "originals/clip.mov",
                   "Film.prproj", "graphics/title.psd", "footage/A001.mov", "camera/IMG_1.dng", "assets/logo.png"]
        for rel in sources:
            self.write(rel, b"<Project></Project>" if rel.endswith(".prproj") else b"derived")
        self.reload()
        self.versions()["v01"]["artifacts"] += sources
        self.write("exports/Film v01.srt")
        self.save()
        names = [h["path"] for h in R.make_plan(self.root)["hold"]]
        for rel in sources:
            self.assertNotIn(rel, names)
        self.assertIn("exports/Film v01.mp4", names)
        self.hold_all()
        for rel in sources:
            self.assertTrue((self.root / rel).exists(), rel)

    def test_a_derived_render_and_build_output_of_a_superseded_version_can_be_held(self):
        self.write("exports/mix v02.wav")
        self.write("graphics/renders/title v02.mov")
        self.reload()
        self.versions()["v02"]["artifacts"] += ["exports/mix v02.wav", "graphics/renders/title v02.mov"]
        self.save()
        names = [h["path"] for h in R.make_plan(self.root)["hold"]]
        self.assertIn("exports/mix v02.wav", names)
        self.assertIn("graphics/renders/title v02.mov", names)


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg")
class Guard(Base):
    """Item 2: the lease guard uses session.lease_state and refuses on anything not mine, free or stale."""

    def lease(self, text):
        p = self.root / ".film-editor" / "lease.json"
        p.write_text(text)
        return p

    def live_holder(self):
        import session
        return {"holder": {"pid": os.getpid(), "pid_started": session.proc(os.getpid())[1], "harness": "other"}}

    def plan(self):
        plan = R.make_plan(self.root)
        SP.write_plan(plan)
        return plan

    def test_no_lease_and_a_stale_lease_allow_the_hold(self):
        self.assertEqual(SP.guard(self.root), [])
        self.lease(json.dumps({"holder": {"pid": 2 ** 22 + 12345, "pid_started": "gone"}}))
        self.assertEqual(SP.guard(self.root), [])

    def test_a_live_lease_of_another_session_refuses_and_moves_nothing(self):
        self.lease(json.dumps(self.live_holder()))
        self.assertTrue(SP.guard(self.root))
        plan = self.plan()
        with self.assertRaisesRegex(R.Refused, "another session holds"):
            SP.apply_hold(self.root, plan["plan_id"], yes=True)
        self.assertTrue((self.root / "exports" / "Film v01.mp4").exists())

    def test_an_unreadable_or_corrupt_lease_is_a_refusal_not_a_pass(self):
        p = self.lease("{not json")
        self.assertTrue(SP.guard(self.root))
        p.write_text(json.dumps({"holder": {}}))
        p.chmod(0)
        try:
            if os.access(p, os.R_OK):
                self.skipTest("running as a user that can read mode 000 files")
            self.assertTrue(SP.guard(self.root))
        finally:
            p.chmod(0o600)

    def test_purge_is_refused_while_another_session_holds_the_lease(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        self.lease(json.dumps(self.live_holder()))
        with self.assertRaisesRegex(R.Refused, "another session holds"):
            self.purge(plan, archive)
        self.assertEqual(len(self.manifest()), 2)

    def test_an_unmounted_volume_refuses_as_well(self):
        cfg = self.tmp / "roots.json"
        cfg.write_text(json.dumps({"roots": [{"path": str(self.tmp), "kind": "external", "role": "active-productions",
                                              "volume_uuid": "00000000-0000-0000-0000-000000000000"}]}))
        os.environ["SPLICE87_STORAGE_ROOTS"] = str(cfg)
        self.addCleanup(os.environ.pop, "SPLICE87_STORAGE_ROOTS", None)
        self.assertTrue(SP.guard(self.root))


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg")
class Hold(Base):
    def test_hold_needs_yes_a_written_plan_and_is_rechecked_at_apply_time(self):
        plan = R.make_plan(self.root)
        with self.assertRaises(R.Refused):
            SP.apply_hold(self.root, plan["plan_id"], yes=True)          # never written by `plan`
        SP.write_plan(plan)
        with self.assertRaises(R.Refused):
            SP.apply_hold(self.root, plan["plan_id"], yes=False)
        with self.assertRaises(R.Refused):
            SP.apply_hold(self.root, "../etc/passwd", yes=True)
        (self.root / "exports" / "Film v01.mp4").write_bytes(b"changed after the plan")
        with self.assertRaisesRegex(R.Refused, "changed since the plan"):
            SP.apply_hold(self.root, plan["plan_id"], yes=True)
        self.assertTrue((self.root / "exports" / "Film v02.mp4").exists(), "a refused apply moves nothing")

    def test_hold_is_reversible_through_the_one_store(self):
        plan = self.hold_all()
        self.assertFalse((self.root / "exports" / "Film v02.mp4").exists())
        self.assertTrue((self.root / "exports" / "Film v04.mp4").exists())
        self.assertTrue(R.gate(self.root)["ok"])
        self.assertTrue(all(e["plan_id"] == plan["plan_id"] and len(e["sha256"]) == 64 for e in self.manifest()))
        self.assertEqual(SP.restore_held(self.root)["restored"], 2)
        self.assertTrue((self.root / "exports" / "Film v02.mp4").exists())

    def test_restore_refuses_a_manifest_entry_pointing_outside_the_production(self):
        self.hold_all()
        entries = self.manifest()
        entries[0]["original"] = str(self.tmp / "outside.mp4")
        (self.root / SP.HOLDING / "manifest.json").write_text(json.dumps(entries))
        self.assertEqual(SP.restore_held(self.root)["restored"], 1)
        self.assertFalse((self.tmp / "outside.mp4").exists())

    def test_auto_hold_on_validation_is_reversible_and_survives_a_refusal(self):
        self.reload()
        self.doc["retention"] = {"auto": "hold"}
        self.save()
        master(self.root / "exports" / "Film v05.mp4")
        os.utime(self.root / "exports" / "Film v05.mp4", (OLD, OLD))
        rec = R.validate(self.root, "*", "v05", self.root / "exports" / "Film v05.mp4", "tester")
        self.assertEqual(rec["auto"]["held"], 3, "v05 current, v04 rollback: v01, v02 and v03 are superseded")
        master(self.root / "exports" / "Film v06.mp4")
        os.utime(self.root / "exports" / "Film v06.mp4", (OLD, OLD))
        self.reload()
        self.versions()["v06"] = {"artifacts": ["exports/Film v06.mp4"]}
        self.save()
        lease = self.root / ".film-editor" / "lease.json"
        import session
        lease.write_text(json.dumps({"holder": {"pid": os.getpid(), "pid_started": session.proc(os.getpid())[1]}}))
        rec = R.validate(self.root, "*", "v06", self.root / "exports" / "Film v06.mp4", "tester")
        self.assertEqual(rec["auto"]["held"], 0)
        self.assertIn("another session holds", rec["auto"]["refused"])
        self.assertTrue((self.root / "exports" / "Film v04.mp4").exists(), "a refused hold moves nothing")

    def test_checkpoint_reports_without_moving_and_applies_through_the_one_store(self):
        before = sorted(p.name for p in (self.root / "exports").iterdir())
        rep = R.checkpoint(self.root, apply=False)
        self.assertEqual((rep["mode"], rep["candidates"], rep["held"], rep["plan_id"]), ("report", 2, 0, None))
        self.assertEqual(sorted(p.name for p in (self.root / "exports").iterdir()), before)
        self.assertFalse((self.root / SP.HOLDING).exists())
        rep = R.checkpoint(self.root, apply=True)
        self.assertEqual((rep["mode"], rep["candidates"], rep["held"]), ("apply", 2, 2))
        self.assertTrue(rep["plan_id"] and not rep["refused"])
        self.assertEqual(SP.restore_held(self.root), {"restored": 2, "blocked": 0})
        self.assertEqual(sorted(p.name for p in (self.root / "exports").iterdir()), before)

    def test_checkpoint_is_bounded_and_a_second_checkpoint_takes_the_rest(self):
        rep = R.checkpoint(self.root, apply=True, limit=1)
        self.assertEqual((rep["candidates"], rep["held"], rep["bounded"]), (2, 1, True))
        rep = R.checkpoint(self.root, apply=True, limit=1)
        self.assertEqual((rep["candidates"], rep["held"], rep["bounded"]), (1, 1, False))
        rep = R.checkpoint(self.root, apply=True)                      # nothing left: a no-op that writes no plan
        self.assertEqual((rep["candidates"], rep["held"], rep["plan_id"]), (0, 0, None))

    def test_checkpoint_with_a_blocker_or_another_sessions_lease_holds_nothing(self):
        (self.root / "exports" / "delivery.json").write_text("{not json")
        rep = R.checkpoint(self.root, apply=True)
        self.assertEqual(rep["held"], 0)
        self.assertTrue(rep["blockers"])                               # the engine releases nothing past a blocker
        (self.root / "exports" / "delivery.json").unlink()
        import session
        (self.root / ".film-editor" / "lease.json").write_text(
            json.dumps({"holder": {"pid": os.getpid(), "pid_started": session.proc(os.getpid())[1]}}))
        rep = R.checkpoint(self.root, apply=True)
        self.assertEqual(rep["held"], 0)
        self.assertIn("another session holds", rep["refused"])
        self.assertTrue((self.root / "exports" / "Film v01.mp4").exists())


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg")
class Purge(Base):
    def test_purge_rechecks_version_approval_after_acquiring_the_version_lock(self):
        from contextlib import contextmanager
        from unittest.mock import patch

        plan = self.hold_all()
        archive = self.archive_copy(plan)
        lock = R.C.versions_locked

        @contextmanager
        def lock_after_approval(root):
            with lock(root):
                self.reload()
                self.doc["films"]["*"]["approved"] = "v01"
                self.save()
                yield

        with patch.object(R.C, "versions_locked", lock_after_approval):
            result = self.purge(plan, archive)
        self.assertEqual((result["deleted"], result["kept"]), (1, 1))
        self.assertEqual([Path(e["original"]).name for e in self.manifest()], ["Film v01.mp4"])

    def test_purge_refuses_symlinked_saved_projects(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        target = self.tmp / "linked-project.prproj"
        (self.root / "linked.prproj").symlink_to(target)
        with self.assertRaisesRegex(SP.Refused, "Premiere project .* is not a regular file"):
            self.purge(plan, archive)
        self.assertEqual(len(self.manifest()), len(plan["hold"]))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO requires POSIX")
    def test_purge_does_not_send_a_special_file_to_the_project_parser(self):
        from unittest.mock import patch

        plan = self.hold_all()
        archive = self.archive_copy(plan)
        special = self.root / "special.prproj"
        os.mkfifo(special)
        parse = R.C.project_refs

        def verify_regular(path):
            self.assertNotEqual(path, special)
            return parse(path)

        with patch.object(R.C, "project_refs", verify_regular):
            with self.assertRaisesRegex(SP.Refused, "Premiere project .* is not a regular file"):
                self.purge(plan, archive)
        self.assertEqual(len(self.manifest()), len(plan["hold"]))

    def test_purge_requires_a_main_project_in_the_production(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        (self.root / "fixture.prproj").rename(self.root / "fixture backup.prproj")
        sibling = self.tmp / "Other film"
        sibling.mkdir()
        (sibling / "other.prproj").write_bytes(b"<PremiereData/>")
        with self.assertRaisesRegex(SP.Refused, "no main Premiere project"):
            self.purge(plan, archive, also_scan=(sibling,))
        self.assertEqual(len(self.manifest()), len(plan["hold"]))

    def test_purge_keeps_held_media_referenced_by_a_saved_project_since_hold(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        self.write("fixture.prproj", b"<PremiereData><RelativePath>exports/Film v01.mp4</RelativePath></PremiereData>")
        sibling = self.tmp / "Other film"
        sibling.mkdir()
        (sibling / "other.prproj").write_text(
            "<PremiereData><RelativePath>../Film/exports/Film v02.mp4</RelativePath></PremiereData>")

        result = self.purge(plan, archive, also_scan=(sibling,))
        self.assertEqual((result["deleted"], result["kept"]), (0, 2))
        self.assertTrue(all("Premiere project" in reason for reason in result["skipped"].values()))
        self.assertEqual(SP.restore_held(self.root), {"restored": 2, "blocked": 0})

    def test_purge_refuses_new_unreadable_protection_evidence(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        project = self.write("broken.prproj", b"<PremiereData>")
        with self.assertRaisesRegex(SP.Refused, "cannot read the Premiere project"):
            self.purge(plan, archive)
        project.unlink()
        self.write("exports/delivery.json", b"{invalid json")
        with self.assertRaisesRegex(SP.Refused, "delivery package is unreadable"):
            self.purge(plan, archive)
        self.assertEqual(len(self.manifest()), len(plan["hold"]))

    def test_purge_rechecks_independent_project_artifacts_created_after_a_hold(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        project = self.write("editing/Current.MLT", b"<mlt>")
        with self.assertRaisesRegex(SP.Refused, "independent editor project dependencies are unverified"):
            self.purge(plan, archive)
        self.assertEqual(len(SP.held_entries(self.root)), len(plan["hold"]))
        project.write_text('<mlt><producer id="p"><property name="resource">../exports/Film v01.mp4</property>'
                           '</producer></mlt>')
        result = self.purge(plan, archive)
        self.assertEqual((result["deleted"], result["kept"]), (1, 1))
        self.assertIn("independent editor project", result["skipped"]["exports/Film v01.mp4"])
        self.assertEqual([Path(e["original"]).name for e in self.manifest()], ["Film v01.mp4"])

    def test_purge_deletes_only_what_an_independent_copy_holds_identically(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        (archive / "exports" / "Film v01.mp4").write_bytes(b"not the same file")
        got = self.purge(plan, archive)
        self.assertEqual((got["deleted"], got["kept"]), (1, 1))
        self.assertEqual([Path(e["original"]).name for e in self.manifest()], ["Film v01.mp4"])

    def commission_naming(self, rel):
        """Commission records (commission.py) that rely on `rel`, written after the hold."""
        import commission
        c = commission.Commission(self.root, "late-commission")
        c.dir.mkdir(parents=True)
        c.save("manifest", {"brief": {"path": "briefs/late.md"}, "dependencies": [{"path": rel, "sha256": "0" * 64}]})
        c.save("jobs", {"revisions": {"1": {"revision": 1, "inputs": [rel]}}})
        return c

    def test_purge_keeps_a_held_file_a_commission_references_now(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        self.commission_naming("exports/Film v01.mp4")
        got = self.purge(plan, archive)
        self.assertEqual((got["deleted"], got["kept"]), (1, 1))
        self.assertIn("commission", got["skipped"]["exports/Film v01.mp4"])
        self.assertEqual([Path(e["original"]).name for e in self.manifest()], ["Film v01.mp4"])

    def test_purge_refuses_while_commission_records_are_unreadable(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        c = self.commission_naming("exports/Film v01.mp4")
        (c.dir / "jobs.json").write_text("{broken")
        with self.assertRaisesRegex(R.Refused, "commission records"):
            self.purge(plan, archive)
        self.assertEqual(len(self.manifest()), 2)

    def test_purge_refuses_an_archive_on_the_same_device(self):
        plan = self.hold_all()
        same = self.tmp / "copy"
        same.mkdir()
        with self.assertRaisesRegex(R.Refused, "same volume"):
            SP.purge(self.root, plan["plan_id"], same, yes=True)        # real devices, nothing stubbed
        self.assertEqual(len(self.manifest()), 2)

    def test_purge_needs_a_plan_id_yes_an_applied_plan_and_an_archive(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        with self.assertRaisesRegex(R.Refused, "no archive root"):
            SP.purge(self.root, plan["plan_id"], None, yes=True)
        with self.assertRaises(R.Refused):
            SP.purge(self.root, plan["plan_id"], archive, yes=False, device_of=OTHER_DEVICE)
        for bad in (None, "", "nonexistent-plan", "../x"):
            with self.assertRaises(R.Refused):
                SP.purge(self.root, bad, archive, yes=True, device_of=OTHER_DEVICE)
        unapplied = R.make_plan(self.root)
        SP.write_plan(unapplied)
        with self.assertRaisesRegex(R.Refused, "never applied"):
            SP.purge(self.root, unapplied["plan_id"], archive, yes=True, device_of=OTHER_DEVICE)
        self.assertEqual(len(self.manifest()), 2)

    def test_the_cli_requires_a_plan_id(self):
        run = lambda *a: subprocess.run([sys.executable, str(HERE.parent / "scripts/retention.py"), *a], capture_output=True, text=True)  # noqa: E731
        self.assertEqual(run("purge", "--project", str(self.root), "--archive-root", str(self.tmp), "--yes").returncode, 2)

    def test_a_file_held_by_another_plan_is_not_purged_by_this_one(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        entries = self.manifest()
        entries[0]["plan_id"] = "some-other-plan"
        (self.root / SP.HOLDING / "manifest.json").write_text(json.dumps(entries))
        self.assertEqual(self.purge(plan, archive)["deleted"], 1)

    def test_an_archive_entry_that_is_a_symlink_into_the_hold_is_not_a_copy(self):
        plan = self.hold_all()
        archive = self.tmp / "archive"
        for e in self.manifest():
            dst = archive / "exports" / Path(e["original"]).name
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(self.root / SP.HOLDING / e["held"], dst)
        got = self.purge(plan, archive)
        self.assertEqual(got["deleted"], 0, got)
        self.assertEqual(len(self.manifest()), 2)
        for e in self.manifest():
            self.assertTrue((self.root / SP.HOLDING / e["held"]).is_file(), "the only copy is still there")

    def test_a_symlinked_folder_on_the_archive_path_is_refused(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        real = self.tmp / "elsewhere"
        shutil.move(str(archive / "exports"), str(real))
        os.symlink(real, archive / "exports")
        got = self.purge(plan, archive)
        self.assertEqual(got["deleted"], 0, got)
        self.assertTrue(all("symlink" in w for w in got["skipped"].values()))

    def test_a_symlinked_archive_root_is_refused(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        link = self.tmp / "archive-link"
        os.symlink(archive, link)
        with self.assertRaisesRegex(R.Refused, "symlink"):
            self.purge(plan, link)
        self.assertEqual(len(self.manifest()), 2)

    def test_an_archive_that_resolves_inside_the_production_is_refused(self):
        plan = self.hold_all()
        inside = self.root / "archive"
        inside.mkdir()
        with self.assertRaisesRegex(R.Refused, "outside the production"):
            self.purge(plan, inside)

    def test_a_symlinked_held_entry_is_not_deleted_or_followed(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        e = self.manifest()[0]
        held = self.root / SP.HOLDING / e["held"]
        target = self.tmp / "precious.mp4"
        shutil.move(str(held), str(target))
        os.symlink(target, held)
        got = self.purge(plan, archive)
        self.assertEqual(got["deleted"], 1)
        self.assertTrue(target.exists())
        self.assertTrue(held.is_symlink())

    def test_a_held_file_changed_since_it_was_held_is_not_deleted(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        for e in self.manifest():
            (self.root / SP.HOLDING / e["held"]).write_bytes(b"tampered")
            (archive / "exports" / Path(e["original"]).name).write_bytes(b"tampered")
        self.assertEqual(self.purge(plan, archive)["deleted"], 0)

    def test_purge_re_hashes_the_current_and_rollback_masters_first(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        (self.root / "exports" / "Film v03.mp4").write_bytes(b"the rollback master was damaged")
        with self.assertRaisesRegex(R.Refused, "rollback master"):
            self.purge(plan, archive)
        self.assertEqual(len(self.manifest()), 2)
        os.remove(self.root / "exports" / "Film v04.mp4")
        with self.assertRaises(R.Refused):
            self.purge(plan, archive)                                   # the current master is gone
        self.assertEqual(len(self.manifest()), 2)

    def test_purge_needs_a_validated_current_version_to_remain(self):
        plan = self.hold_all()
        archive = self.archive_copy(plan)
        self.reload()
        for v in self.versions().values():
            v.pop("validated", None)
        self.save()
        with self.assertRaises(R.Refused):
            self.purge(plan, archive)
        self.assertEqual(len(self.manifest()), 2)


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg")
class StatusAndGateAgree(Base):
    """One engine: the report `splice.py status` reads, `retention.py gate` and the plan are the same candidates."""

    def run_cli(self, *a):
        return subprocess.run([sys.executable, str(HERE.parent / "scripts" / a[0]), *a[1:]], capture_output=True, text=True,
                              env=dict(os.environ))

    def test_gate_status_and_plan_name_the_same_files_before_and_after_a_hold(self):
        for step in range(2):
            report = SP.retention_report(self.root)
            gate = R.gate(self.root)
            plan = R.make_plan(self.root)
            names = sorted(c["path"] for c in report["candidates"])
            self.assertEqual(names, sorted(h["path"] for h in plan["hold"]))
            self.assertEqual(gate["outstanding_files"], len(names))
            self.assertEqual(gate["ok"], not names)
            rc = self.run_cli("retention.py", "gate", "--project", str(self.root)).returncode
            self.assertEqual(rc, 0 if gate["ok"] else 2)
            cli = json.loads(self.run_cli("storage_plan.py", "retention", str(self.root), "--report").stdout)
            self.assertEqual(sorted(c["path"] for c in cli["candidates"]), names)
            if step == 0:
                self.assertEqual(len(names), 2)
                self.hold_all()
        self.assertEqual(R.gate(self.root)["outstanding_files"], 0)

    def test_agreement_with_film_level_approval_keep(self):
        self.reload()
        self.doc["films"]["*"]["approved"] = "v01"
        self.doc["films"]["*"]["keep"] = ["v02"]
        self.save()
        self.assertEqual(SP.retention_report(self.root)["candidates"], [])
        self.assertEqual(R.gate(self.root)["ok"], True)
        self.assertEqual(self.run_cli("retention.py", "gate", "--project", str(self.root)).returncode, 0)

    @unittest.skipUnless((HERE.parent / "scripts" / "splice.py").is_file(), "splice.py is on main, not on this branch yet")
    def test_splice_status_reads_the_same_candidates(self):
        import splice
        got = splice.retention_of(self.root)
        self.assertEqual(got["candidates"], R.gate(self.root)["outstanding_files"])

    def test_the_engine_exposes_the_kept_set_for_a_native_sequence_step(self):
        kept = SP.retention_kept(self.root)["*"]
        self.assertEqual(kept["kept"], [3, 4, 5])
        self.assertEqual(kept["superseded"], [1, 2])
        self.assertEqual(kept["roles"][4], "current")
        self.assertEqual(SP.retention_report(self.root)["kept_versions"]["*"], [3, 4, 5])


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg")
class StoreSafety(Base):
    """L1 manifest before rename, L2 lock, L3 locked validate, L6 gate and purge scope."""

    def test_l1_the_manifest_lists_a_file_before_it_moves_and_a_crash_leaves_nothing_unknown(self):
        plan = R.make_plan(self.root)
        SP.write_plan(plan)
        seen = []
        real = os.rename

        def crash(src, dst):
            seen.append([e["held"] for e in json.loads((self.root / SP.HOLDING / "manifest.json").read_text())])
            raise KeyboardInterrupt("simulated crash at the rename")
        SP.os.rename = crash
        try:
            with self.assertRaises(KeyboardInterrupt):
                SP.apply_hold(self.root, plan["plan_id"], yes=True)
        finally:
            SP.os.rename = real
        self.assertEqual(Path(seen[0][0]).name, seen[0][0])
        self.assertTrue(seen[0], "the entry was on disk before the rename was attempted")
        self.assertTrue((self.root / "exports" / "Film v01.mp4").exists())
        # a crash AFTER the rename but before the entry was settled: the file is held and must stay known
        entry = dict(original=str(self.root / "exports" / "Film v01.mp4"), held="x-held.mp4", bytes=1, at=0, pending=True)
        (self.root / SP.HOLDING).mkdir(exist_ok=True)
        os.rename(self.root / "exports" / "Film v01.mp4", self.root / SP.HOLDING / "x-held.mp4")
        (self.root / SP.HOLDING / "manifest.json").write_text(json.dumps([entry]))
        self.assertEqual(SP.restore_held(self.root)["restored"], 1)
        self.assertTrue((self.root / "exports" / "Film v01.mp4").exists())

    def test_l2_hold_waits_for_the_manifest_lock(self):
        import threading
        plan = R.make_plan(self.root)
        SP.write_plan(plan)
        (self.root / SP.HOLDING).mkdir(parents=True)
        done = threading.Event()
        with SP._locked(self.root / SP.HOLDING):
            t = threading.Thread(target=lambda: (SP.apply_hold(self.root, plan["plan_id"], yes=True), done.set()))
            t.start()
            self.assertFalse(done.wait(0.7), "hold must wait while the manifest is locked")
        t.join(20)
        self.assertTrue(done.is_set())
        self.assertEqual(len(self.manifest()), 2)

    def test_l3_concurrent_validations_keep_every_record(self):
        import threading
        for _round in range(4):
            ts = [threading.Thread(target=lambda n=n: R.validate(self.root, "*", f"v{n:02d}", self.root / "exports" / f"Film v{n:02d}.mp4", "t"))
                  for n in (1, 2, 3, 4)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.reload()
        self.assertTrue(all("validated" in self.versions()[f"v{n:02d}"] for n in (1, 2, 3, 4)))
        self.assertEqual([p.name for p in (self.root / ".film-editor").glob(".versions-*")], [])

    def test_l_c_an_approval_racing_a_validation_is_never_lost(self):
        import threading
        import cleanup
        started = threading.Event()
        order = []
        with cleanup.versions_locked(self.root):                       # an approval holds the lock mid-write
            t = threading.Thread(target=lambda: (started.set(), R.validate(
                self.root, "*", "v01", self.root / "exports" / "Film v01.mp4", "t"), order.append("validated")))
            t.start()
            started.wait(5)
            t.join(0.7)
            self.assertTrue(t.is_alive(), "validate must wait for the approval's lock")
            self.reload()
            self.doc["films"]["*"]["approved"] = "v02"
            self.save()
        t.join(30)
        self.reload()
        self.assertEqual(self.doc["films"]["*"].get("approved"), "v02", "the approval survived the validation")
        self.assertIn("validated", self.versions()["v01"])
        plan = {"film_key": "*", "operation": "approve-version", "plan_id": "p1", "approved_version": "v03", "keep": [], "profile": None}
        cleanup.record_versions(self.root, plan)
        self.reload()
        self.assertEqual(self.doc["films"]["*"]["approved"], "v03")

    def test_l6_gate_reports_candidates_and_held_files_and_purge_is_scoped_to_its_plan(self):
        g = R.gate(self.root)
        self.assertEqual((g["outstanding_files"], g["held_files"]), (2, 0))
        plan = self.hold_all()
        g = R.gate(self.root)
        self.assertEqual((g["ok"], g["outstanding_files"], g["held_files"]), (True, 0, 2))
        self.assertEqual(g["held_plans"], [plan["plan_id"]])
        out = subprocess.run([sys.executable, str(HERE.parent / "scripts/retention.py"), "gate", "--project", str(self.root)],
                             capture_output=True, text=True).stdout
        self.assertIn("2 held file(s) not yet purged", out)


class Raw(unittest.TestCase):
    """Productions built from plain bytes (no ffmpeg): the independent review's reproductions as regression tests."""

    def setUp(self):
        import hashlib
        self.hashlib = hashlib
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-ret-raw-")).resolve()
        self.p = self.tmp / "prod"
        for d in ("exports", ".film-editor"):
            (self.p / d).mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def project(self):
        (self.p / "fixture.prproj").write_bytes(b"<PremiereData/>")

    def mk(self, rel, data, old=True):
        f = self.p / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        if old:
            os.utime(f, (OLD, OLD))
        return f, self.hashlib.sha256(data).hexdigest()

    def versions(self, films):
        (self.p / ".film-editor/versions.json").write_text(json.dumps(
            {"schema": 1, "kind": "film-editor/versions", "films": films}))

    def paths(self, rep):
        return sorted(c["path"] for c in rep["candidates"])

    def hold_plan(self, **kw):
        plan = SP.make_plan(self.p, **kw)
        SP.write_plan(plan)
        return plan


class EditionQaVeto(Raw):
    """H1: edition-QA candidates go through the same kept veto and are counted per film."""

    def qa(self, i, f, h, fmt="youtube", version=None):
        (self.p / "exports/qa").mkdir(exist_ok=True)
        (self.p / "exports/qa" / f"{f.stem}.qa.json").write_text(json.dumps({
            "edition": {"format": fmt, "version": version or "v%02d" % i}, "sha256": h,
            "results": [{"level": "PASS", "check": "decode"}]}))

    def test_an_approval_protects_an_edition_qa_file_after_an_older_hold_plan(self):
        import story_review

        self.project()
        (self.p / "exports/superseded").mkdir()
        for i in range(1, 4):
            path, sha = self.mk(f"exports/superseded/Film v{i:02d}.mp4", bytes([i]) * 1000)
            self.qa(i, path, sha)
        rel = "exports/superseded/Film v01.mp4"
        plan = self.hold_plan()
        self.assertIn(rel, [row["path"] for row in plan["hold"]])
        record = story_review.approve_artifact(self.p, "opening-study", "opening", 1, rel, [], "Director")
        self.assertNotIn(rel, self.paths(SP.retention_report(self.p)))
        with self.assertRaisesRegex(SP.Refused, "no longer a retention candidate"):
            SP.apply_hold(self.p, plan["plan_id"], yes=True)
        record.write_text("{unreadable")
        result = SP.retention_report(self.p)
        self.assertEqual(self.paths(result), [])
        self.assertTrue(result["dependency_blockers"])

    def test_an_approval_in_another_scanned_production_protects_its_dependency(self):
        import story_review

        self.project()
        (self.p / "exports/superseded").mkdir()
        for i in range(1, 4):
            path, sha = self.mk(f"exports/superseded/Film v{i:02d}.mp4", bytes([i]) * 1000)
            self.qa(i, path, sha)
        rel = "exports/superseded/Film v01.mp4"
        other = self.tmp / "Other"
        other.mkdir()
        (other / "Other.prproj").write_text("<PremiereData/>")
        (other / "preview.mov").write_bytes(b"approved creative study")
        (other / "dependency.mp4").symlink_to(self.p / rel)
        record = story_review.approve_artifact(other, "opening-study", "opening", 1, "preview.mov",
                                              ["dependency.mp4"], "Director")
        self.assertEqual(story_review.check_approval(other, json.loads(record.read_text()), "opening-study"), [])
        self.assertNotIn(rel, self.paths(SP.retention_report(self.p, also_scan=(other,))))

    def test_an_approval_for_held_bytes_protects_them_from_purge(self):
        import story_review

        self.project()
        vers = {}
        for i in range(1, 4):
            path, sha = self.mk(f"exports/Film v{i:02d}.mp4", bytes([i]) * 1000)
            vers[f"v{i:02d}"] = {"artifacts": [str(path.relative_to(self.p))]}
            if i >= 2:
                vers[f"v{i:02d}"]["validated"] = {"master": str(path), "sha256": sha}
        self.versions({"*": {"versions": vers}})
        plan = self.hold_plan()
        self.assertEqual(len(plan["hold"]), 1)
        SP.apply_hold(self.p, plan["plan_id"], yes=True)
        held, = SP.held_entries(self.p)
        local = self.p / SP.HOLDING / held["held"]
        copy = self.tmp / "archive" / plan["hold"][0]["path"]
        copy.parent.mkdir(parents=True)
        shutil.copy2(local, copy)
        record = story_review.approve_artifact(self.p, "opening-study", "opening", 1, local, [], "Director")
        result = SP.purge(self.p, plan["plan_id"], self.tmp / "archive", yes=True, device_of=OTHER_DEVICE)
        self.assertEqual(result["deleted"], 0)
        self.assertTrue(local.is_file())
        record.write_text("{unreadable")
        with self.assertRaisesRegex(SP.Refused, "creative approval evidence"):
            SP.purge(self.p, plan["plan_id"], self.tmp / "archive", yes=True, device_of=OTHER_DEVICE)

    def test_current_and_rollback_masters_in_exports_superseded_are_never_candidates_or_held(self):
        self.project()
        (self.p / "exports/superseded").mkdir()
        vers = {}
        for i in range(1, 5):
            f, h = self.mk(("exports/superseded" if i <= 2 else "exports") + "/Film v%02d.mp4" % i, bytes([i]) * 1000)
            self.qa(i, f, h)
            rec = {"artifacts": [str(f.relative_to(self.p))]}
            if i <= 2:
                rec["validated"] = {"master": str(f), "sha256": h}
            vers["v%02d" % i] = rec
        self.versions({"*": {"versions": vers}})
        rep = SP.retention_report(self.p)
        self.assertEqual({r["version"]: r["role"] for r in rep["versions"]["*"]}[2], "current")
        self.assertEqual(self.paths(rep), [])
        plan = self.hold_plan()
        self.assertEqual(plan["hold"], [])
        self.assertEqual(SP.version_state(self.p)["current"]["*"], 2, "the film still has its current version")

    def test_two_films_sharing_a_format_are_counted_per_film(self):
        self.project()
        (self.p / "exports/superseded").mkdir()
        films = {}
        for film in ("A", "B"):
            vers = {}
            for i in range(1, 4):
                f, h = self.mk(f"exports/superseded/{film} v{i:02d}.mp4", film.encode() + bytes([i]) * 1000)
                self.qa(i, f, h)
                vers["v%02d" % i] = {"artifacts": [str(f.relative_to(self.p))]}
                if i >= 2:
                    vers["v%02d" % i]["validated"] = {"master": str(f), "sha256": h}
            films[film] = {"versions": vers}
        self.versions(films)
        rep = SP.retention_report(self.p)
        self.assertEqual(self.paths(rep), ["exports/superseded/A v01.mp4", "exports/superseded/B v01.mp4"])

    def test_an_edition_qa_file_no_version_record_names_is_not_released_when_versions_exist(self):
        self.project()
        (self.p / "exports/superseded").mkdir()
        f, h = self.mk("exports/superseded/Stray v01.mp4", b"s" * 500)
        self.qa(1, f, h)
        f2, h2 = self.mk("exports/superseded/Stray v02.mp4", b"t" * 500)
        self.qa(2, f2, h2)
        f3, h3 = self.mk("exports/superseded/Stray v03.mp4", b"u" * 500)
        self.qa(3, f3, h3)
        m, mh = self.mk("exports/Film v01.mp4", b"m" * 500)
        self.versions({"*": {"versions": {"v01": {"artifacts": ["exports/Film v01.mp4"],
                                                  "validated": {"master": str(m), "sha256": mh}}}}})
        self.assertEqual(self.paths(SP.retention_report(self.p)), [])


class FilmFilter(Raw):
    """H2: the film filter chooses what to release; what is kept is computed over ALL films."""

    def setUp(self):
        super().setUp()
        self.project()
        (self.p / "graphics/renders").mkdir(parents=True)
        self.mk("graphics/renders/map v01.mov", b"m" * 500)
        a = {}
        for i in range(1, 5):
            f, h = self.mk("exports/A v%02d.mp4" % i, bytes([i]) * 1000)
            a["v%02d" % i] = {"artifacts": [str(f.relative_to(self.p))]}
            if i == 1:
                a["v01"]["artifacts"].append("graphics/renders/map v01.mov")
            if i >= 3:
                a["v%02d" % i]["validated"] = {"master": str(f), "sha256": h}
        f, h = self.mk("exports/B v01.mp4", b"B" * 1000)
        b = {"v01": {"artifacts": ["exports/B v01.mp4", "graphics/renders/map v01.mov"],
                     "validated": {"master": str(f), "sha256": h}}}
        self.versions({"A": {"versions": a}, "B": {"versions": b}})

    def test_an_artifact_another_film_keeps_is_never_a_candidate_with_or_without_film(self):
        for film in (None, "A"):
            self.assertNotIn("graphics/renders/map v01.mov", self.paths(SP.retention_report(self.p, film=film)), film)
            self.assertIn("exports/A v01.mp4", self.paths(SP.retention_report(self.p, film=film)))

    def test_purge_with_a_film_filter_does_not_delete_another_films_shared_artifact(self):
        plan = self.hold_plan(film="A")
        SP.apply_hold(self.p, plan["plan_id"], yes=True)
        entries = json.loads((self.p / SP.HOLDING / "manifest.json").read_text())
        archive = self.tmp / "archive"
        for e in entries:
            dst = archive / Path(e["original"]).relative_to(self.p)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(self.p / SP.HOLDING / e["held"], dst)
        # B's current version now claims the held file too (a record edited after the hold)
        doc = json.loads((self.p / ".film-editor/versions.json").read_text())
        doc["films"]["B"]["versions"]["v01"]["artifacts"].append("exports/A v01.mp4")
        (self.p / ".film-editor/versions.json").write_text(json.dumps(doc))
        got = SP.purge(self.p, plan["plan_id"], archive, yes=True, device_of=OTHER_DEVICE)
        self.assertIn("exports/A v01.mp4", got["skipped"])
        self.assertEqual(got["deleted"], 1, "only A v02, which nothing else names")
        self.assertTrue(any(Path(e["original"]).name == "A v01.mp4" for e in json.loads(
            (self.p / SP.HOLDING / "manifest.json").read_text())), "A v01 is still held")


class KeptFolders(Raw):
    """A kept version that lists a FOLDER keeps everything under it (H-a), and attribution looks inside folders (L-b)."""

    def setUp(self):
        super().setUp()
        self.project()
        (self.p / "renders/B").mkdir(parents=True)
        self.mk("renders/B/title.mov", b"t" * 400)
        films = {}
        for name in ("A", "C"):
            vers = {}
            for i in range(1, 5):
                f, h = self.mk("exports/%s v%02d.mp4" % (name, i), (name + str(i)).encode() * 100)
                vers["v%02d" % i] = {"artifacts": [str(f.relative_to(self.p))]}
                if i >= 3:
                    vers["v%02d" % i]["validated"] = {"master": str(f), "sha256": h}
            films[name] = {"versions": vers}
        films["A"]["versions"]["v01"]["artifacts"].append("renders/B/title.mov")
        f, h = self.mk("exports/B v01.mp4", b"B" * 1000)
        films["B"] = {"versions": {"v01": {"artifacts": ["exports/B v01.mp4", "renders/B"],
                                           "validated": {"master": str(f), "sha256": h}}}}
        self.versions(films)

    def test_h_a_a_file_under_a_kept_folder_is_never_a_candidate(self):
        for film in (None, "A", "C"):
            rep = SP.retention_report(self.p, film=film)
            self.assertNotIn("renders/B/title.mov", self.paths(rep), film)
            self.assertIn("exports/A v01.mp4", self.paths(rep) if film != "C" else ["exports/A v01.mp4"])
        self.assertTrue(any(r["path"] == "renders/B/title.mov" for r in SP.retention_report(self.p)["retained"]))

    def test_h_a_purge_does_not_delete_a_held_file_a_kept_folder_covers(self):
        plan = self.hold_plan()
        SP.apply_hold(self.p, plan["plan_id"], yes=True)
        # the kept folder is recorded after the hold, and the held file used to live under it
        entries = json.loads((self.p / SP.HOLDING / "manifest.json").read_text())
        victim = next(e for e in entries if Path(e["original"]).name == "A v01.mp4")
        doc = json.loads((self.p / ".film-editor/versions.json").read_text())
        doc["films"]["B"]["versions"]["v01"]["artifacts"].append("exports")
        (self.p / ".film-editor/versions.json").write_text(json.dumps(doc))
        archive = self.tmp / "archive"
        for e in entries:
            dst = archive / Path(e["original"]).relative_to(self.p)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(self.p / SP.HOLDING / e["held"], dst)
        got = SP.purge(self.p, plan["plan_id"], archive, yes=True, device_of=OTHER_DEVICE)
        self.assertEqual(got["deleted"], 0, got)
        self.assertTrue((self.p / SP.HOLDING / victim["held"]).exists())

    def test_l_b_a_folder_artifact_attributes_the_files_inside_it(self):
        owners = SP._artifact_films(self.p, json.loads((self.p / ".film-editor/versions.json").read_text()))
        import cleanup
        keys = cleanup.keys_of(self.p / "renders/B/title.mov")
        self.assertEqual(set().union(*(owners.get(k, set()) for k in keys)), {"A", "B"})


class SharedScan(KeptFolders):
    """The report is computed from ONE scan shared by every film; decisions must equal fresh per-film Contexts."""

    def report_json(self, **kw):
        rep = SP.retention_report(self.p, **kw)
        for key in ("candidates", "retained"):
            for row in rep[key]:
                row.pop("mtime_ns", None)
        return json.dumps(rep, sort_keys=True, default=str)

    def test_the_shared_scan_decides_exactly_like_a_fresh_context_per_film(self):
        import cleanup
        shared = {f: self.report_json(film=f) for f in (None, "A", "B", "C")}
        original = cleanup.Context.for_approved

        def fresh(ctx, approved, keep=(), operation=None):
            return cleanup.Context(ctx.root, ctx.pol, operation or ctx.operation, ctx.profile, approved, keep, ctx.film,
                                   ctx.lifecycle, ctx.versions)
        cleanup.Context.for_approved = fresh
        try:
            reference = {f: self.report_json(film=f) for f in (None, "A", "B", "C")}
        finally:
            cleanup.Context.for_approved = original
        self.assertEqual(shared, reference)

    def test_each_distinct_folder_is_walked_once_however_many_versions_name_it(self):
        walks = []
        real = os.walk
        SP.os.walk = lambda top, *a, **k: (walks.append(str(top)), real(top, *a, **k))[1]
        try:
            SP._artifact_films(self.p, json.loads((self.p / ".film-editor/versions.json").read_text()))
        finally:
            SP.os.walk = real
        self.assertEqual(len(walks), len(set(walks)), walks)

    def test_a_folder_outside_the_production_is_recorded_not_walked_and_never_a_candidate(self):
        import cleanup
        outside = self.tmp / "shared-library"
        outside.mkdir()
        (outside / "clip.mov").write_bytes(b"x")
        doc = json.loads((self.p / ".film-editor/versions.json").read_text())
        doc["films"]["A"]["versions"]["v01"]["artifacts"].append(str(outside))
        (self.p / ".film-editor/versions.json").write_text(json.dumps(doc))
        walks = []
        real = os.walk
        SP.os.walk = lambda top, *a, **k: (walks.append(str(top)), real(top, *a, **k))[1]
        try:
            owners = SP._artifact_films(self.p, doc)
        finally:
            SP.os.walk = real
        self.assertNotIn(str(outside), walks)
        self.assertTrue(set().union(*(owners.get(k, set()) for k in cleanup.keys_of(outside))))
        self.assertEqual(set().union(*(owners.get(k, set()) for k in cleanup.keys_of(outside / "clip.mov"))), set())
        self.assertTrue(all(not c["path"].startswith(str(outside)) for c in SP.retention_report(self.p)["candidates"]))


class RecordPathSafety(Raw):
    def graphics_production(self, with_project):
        for d in ("graphics/v01", "editing"):
            (self.p / d).mkdir(parents=True)
        if with_project:
            self.project()
        self.mk("graphics/v01/render.mov", b"r" * 300)
        self.mk("graphics/v01/grandma-scan.jpg", b"j" * 300)
        self.mk("graphics/v01/map-base.png", b"k" * 300)
        self.mk("graphics/v01/title.spec.json", json.dumps({"version": "v01", "photos": ["grandma-scan.jpg"],
                                                            "renders": ["render.mov"], "inputs": ["map-base.png"]}).encode())
        self.mk("editing/v01 selects.mov", b"s" * 300)
        vers = {}
        for i in range(1, 5):
            f, h = self.mk("exports/Film v%02d.mp4" % i, bytes([i]) * 1000)
            rec = {"artifacts": [str(f.relative_to(self.p))]}
            if i == 1:
                rec["artifacts"] += ["graphics/v01", "editing/v01 selects.mov"]
            if i >= 3:
                rec["validated"] = {"master": str(f), "sha256": h}
            vers["v%02d" % i] = rec
        self.versions({"*": {"versions": vers}})

    def test_m1_nothing_is_held_while_no_premiere_project_exists(self):
        self.graphics_production(with_project=False)
        rep = SP.retention_report(self.p)
        self.assertEqual(self.paths(rep), [])
        self.assertIn("project dependencies unavailable", " ".join(r["reason"] for r in rep["retained"]))
        self.assertTrue(rep["dependency_blockers"])

    def test_m2_photos_and_inputs_of_a_superseded_versions_spec_are_never_held(self):
        self.graphics_production(with_project=True)
        got = self.paths(SP.retention_report(self.p))
        self.assertNotIn("graphics/v01/grandma-scan.jpg", got)
        self.assertNotIn("graphics/v01/map-base.png", got)
        self.assertIn("exports/Film v01.mp4", got)


class DeliveredVersions(Raw):
    """M3: a version the delivery package names is a kept role, and the kept set is per film."""

    def test_a_delivered_version_is_never_listed_superseded_for_a_native_step(self):
        self.project()
        vers = {}
        for i in range(1, 5):
            f, h = self.mk("exports/Film v%02d.mp4" % i, bytes([i]) * 1000)
            rec = {"artifacts": [str(f.relative_to(self.p))]}
            if i >= 3:
                rec["validated"] = {"master": str(f), "sha256": h}
            vers["v%02d" % i] = rec
        self.versions({"Film": {"versions": vers}})
        (self.p / "exports/delivery.json").write_text(json.dumps(
            {"kind": "film-editor/delivery-package", "master": "exports/Film v01.mp4",
             "exports": [{"file": "exports/Film v01.mp4"}]}))
        kept = SP.retention_kept(self.p)
        self.assertEqual(kept["Film"]["superseded"], [2])
        self.assertEqual(kept["Film"]["roles"][1], "approved")
        self.assertEqual(SP.retention_report(self.p)["superseded_versions"]["Film"], [2])



@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg")
class ProjectBackupRollback(unittest.TestCase):
    """`"retention": {"rollback": "project-backup"}`: the newest verified version only; the project backup is the rollback.
    `validate-tree` records the exported sequence and every versioned sequence it nests from native_finish's QA record."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-ret-pb-")).resolve()
        self.root = self.tmp / "Show"
        (self.root / "exports").mkdir(parents=True)
        (self.root / ".film-editor").mkdir()
        self.project = self.root / "Show.prproj"
        self.project.write_text(
            "<PremiereData>"
            "<Sequence ObjectUID='m2'><Name>Show · Instagram master v02</Name><Track ObjectRef='t2'/></Sequence>"
            "<Sequence ObjectUID='i2'><Name>Show · Instagram v02</Name><Track ObjectRef='t3'/></Sequence>"
            "<Sequence ObjectUID='o1'><Name>Show · opening v01</Name></Sequence>"
            "<Sequence ObjectUID='x'><Name>Show · title card</Name></Sequence>"
            "<Sequence ObjectUID='r4'><Name>Reel 02 • Your Move • V04</Name></Sequence>"
            "<TrackItem ObjectID='t2'><Clip ObjectURef='i2'/><Clip ObjectURef='x'/></TrackItem>"
            "<TrackItem ObjectID='t3'><Clip ObjectURef='o1'/></TrackItem>"
            "</PremiereData>")
        self.master = self.root / "exports" / "Show - Instagram.mp4"
        master(self.master)
        os.utime(self.master, (OLD, OLD))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def qa(self, **over):
        doc = {"sha256": SP.digest_file(self.master), "loudness_ok": True, "true_peak_ok": True,
               "native_sequence": {"project": str(self.project), "sequence_id": "id-m2", "name": "Show · Instagram master v02",
                                   "width": 64, "height": 64, "duration": 1, "fps": 25},
               "probe": {"duration": 1, "streams": [{"codec_type": "video", "width": 64, "height": 64}]}}
        doc.update(over)
        Path(f"{self.master}.qa.json").write_text(json.dumps(doc))

    def write(self, doc):
        (self.root / C.VERSIONS_FILE).write_text(json.dumps(doc))

    def test_validate_tree_records_the_export_and_its_nested_versions(self):
        self.qa()
        self.write({"schema": 1, "kind": C.VERSIONS_KIND, "films": {}, "retention": {"rollback": "project-backup"}})
        out = R.validate_tree(self.root, self.master, "tester")
        got = {(r["sequence"], r["film"], r["version"], r["native_edition"]) for r in out["recorded"]}
        self.assertEqual(got, {("Show · Instagram master v02", "Show · Instagram master", "v02", True),
                               ("Show · Instagram v02", "Show · Instagram", "v02", False),
                               ("Show · opening v01", "Show · opening", "v01", False)})
        self.assertEqual([s["sequence"] for s in out["skipped"]], ["Show · title card"])
        films = C.load_versions(self.root)["films"]
        self.assertNotIn("Reel 02 • Your Move", films, "a sequence the export does not nest is never recorded")
        self.assertEqual(films["Show · Instagram master"]["versions"]["v02"]["native_editions"]["1x1"]["sequence_id"], "id-m2")
        self.assertEqual(C.load_versions(self.root)["retention"], {"rollback": "project-backup"})

    def test_validate_tree_refuses_a_failed_or_mismatched_export(self):
        for over in ({"loudness_ok": False}, {"sha256": "0" * 64}):
            with self.subTest(over=over):
                self.qa(**over)
                with self.assertRaises(R.Refused):
                    R.validate_tree(self.root, self.master)
        self.qa(native_sequence={"project": str(self.project), "name": "Show · not saved v09", "sequence_id": "q"})
        with self.assertRaises(R.Refused):
            R.validate_tree(self.root, self.master)
        self.assertIsNone(C.load_versions(self.root))

    def versions_with(self, policy):
        recs = {}
        for n in (1, 2, 3):
            f = self.root / "exports" / f"Show v{n:02d}.mp4"
            master(f)
            recs[f"v{n:02d}"] = {"validated": {"master": str(f), "sha256": SP.digest_file(f)}, "artifacts": [str(f)]}
        doc = {"schema": 1, "kind": C.VERSIONS_KIND, "films": {"Show": {"versions": recs}}}
        if policy:
            doc["retention"] = policy
        self.write(doc)
        return recs

    def roles(self):
        return {r["version"]: r["role"] for r in SP.version_state(self.root)["roles"]["Show"]}

    def test_only_the_newest_verified_version_is_kept_under_the_policy(self):
        self.versions_with(None)
        self.assertEqual(self.roles(), {3: "current", 2: "rollback", 1: "superseded"})
        self.versions_with({"rollback": "project-backup", "keep_rollback": 3})     # the policy wins over keep_rollback
        self.assertEqual(self.roles(), {3: "current", 2: "superseded", 1: "superseded"})
        self.assertEqual(SP.retention_kept(self.root)["Show"]["superseded"], [1, 2])

    def test_under_the_policy_a_missing_old_master_is_superseded_but_a_missing_new_one_is_not(self):
        recs = self.versions_with({"rollback": "project-backup"})
        os.remove(recs["v02"]["validated"]["master"])
        self.assertEqual(self.roles(), {3: "current", 2: "superseded", 1: "superseded"})
        os.remove(recs["v03"]["validated"]["master"])
        self.assertEqual(self.roles(), {3: "unverified", 2: "unverified", 1: "current"})

    def test_approval_still_wins_under_the_policy(self):
        self.versions_with({"rollback": "project-backup"})
        doc = C.load_versions(self.root)
        doc["films"]["Show"]["approved"] = "v02"
        self.write(doc)
        self.assertEqual(self.roles(), {3: "current", 2: "approved", 1: "superseded"})


if __name__ == "__main__":
    unittest.main()
