#!/usr/bin/env python3
"""A production is never moved to another backend silently: a recorded choice, the first explicit build and existing
Premiere work all make a different backend an explicit, reasoned, logged change; nothing falls back on its own.
No application, no network, temp home.

    python3 tests/test_backend_switching.py
"""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(SKILL / "tests"))
from fe_testkit import ModuleEnv  # noqa: E402
import backend_plan as bp  # noqa: E402
import independent_build as ib  # noqa: E402
from backends import Unsupported, fablecut, kdenlive_mlt, premiere_native  # noqa: E402

ENV = ModuleEnv.temp_home(prefix="fe-backend-switching-home-")
ENV.install(globals())
EDIT = json.loads((SKILL / "tests" / "fixtures" / "benchmark001_edit.json").read_text())


def available(*ids):
    return {i: {"status": "available", "missing": [], "name": i, "dependencies": []} for i in ids}


class Production(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="fe-switch-film-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        (self.root / "editing").mkdir()
        self.manifests = bp.load_manifests()
        self.disc = available(*self.manifests)

    def select(self, backend, **kw):
        return bp.select(self.root, backend, self.disc, self.manifests, **kw)

    def record(self):
        return json.loads(bp.choice_path(self.root).read_text())


class RecordedChoice(Production):
    def test_select_refuses_another_backend_without_a_reason_and_leaves_the_file_alone(self):
        self.select("premiere-native")
        before = bp.choice_path(self.root).read_bytes()
        for other in ("fablecut", "kdenlive-mlt"):
            with self.assertRaises(bp.PlanError) as cm:
                self.select(other)
            self.assertIn("--change-backend", str(cm.exception))
            self.assertEqual(bp.choice_path(self.root).read_bytes(), before)
        for not_a_reason in ({"reason": "just because"}, {"change_reason": "   "}, {"change_reason": ""}):
            with self.assertRaises(bp.PlanError, msg=not_a_reason):
                self.select("fablecut", **not_a_reason)
        self.assertEqual(bp.choice_path(self.root).read_bytes(), before)

    def test_a_change_keeps_who_was_replaced_when_and_why(self):
        self.select("premiere-native", reason="the director's choice")
        doc, wrote = self.select("fablecut", change_reason="Premiere licence lapsed")
        self.assertTrue(wrote)
        self.assertEqual(doc["backend"], "fablecut")
        old = doc["history"][0]
        self.assertEqual((old["backend"], old["change_reason"]), ("premiere-native", "Premiere licence lapsed"))
        self.assertIn("replaced_at", old)
        self.assertEqual(old["reason"], "the director's choice")

    def test_plan_prefer_needs_the_same_reason_and_never_writes(self):
        self.select("premiere-native")
        before = bp.choice_path(self.root).read_bytes()
        rec = bp.read_choice(self.root)
        with self.assertRaises(bp.PlanError):
            bp.plan(EDIT, self.disc, self.manifests, prefer="fablecut", recorded=rec)
        p = bp.plan(EDIT, self.disc, self.manifests, prefer="fablecut", recorded=rec, change_reason="trial render")
        self.assertIn("change from premiere-native", p["primary"]["source"])
        self.assertEqual(bp.choice_path(self.root).read_bytes(), before)

    def test_a_recorded_backend_that_is_not_installed_is_not_replaced_by_another(self):
        self.select("fablecut")
        rec = bp.read_choice(self.root)
        gone = available(*[b for b in self.manifests if b != "fablecut"])
        gone["fablecut"] = {"status": "missing", "missing": ["FableCut checkout"], "name": "fablecut", "dependencies": []}
        with self.assertRaises(bp.PlanError) as cm:
            bp.plan(EDIT, gone, self.manifests, recorded=rec)
        self.assertIn("will not fall back", str(cm.exception))
        self.assertEqual(self.record()["backend"], "fablecut")

    def test_the_build_entrypoint_refuses_a_disagreeing_backend_with_the_real_flag_name(self):
        self.select("kdenlive-mlt")
        for rendering in (False, True):
            backend, why = ib.resolve_backend("fablecut", self.root, rendering)
            self.assertIsNone(backend)
            self.assertIn("--change-backend", why)
            self.assertNotIn("change-reason", why)
        self.assertEqual(ib.resolve_backend("kdenlive-mlt", self.root), ("kdenlive-mlt", None))
        self.assertEqual(ib.resolve_backend(None, self.root), ("kdenlive-mlt", None))

    def test_a_fablecut_production_may_be_rendered_by_mlt_but_never_edited_there(self):
        """The documented hybrid: FableCut is the editor, Kdenlive/MLT renders the master from the originals."""
        doc, _ = self.select("fablecut")
        self.assertEqual(doc["renderers"], ["kdenlive-mlt"])
        self.assertEqual(ib.resolve_backend("kdenlive-mlt", self.root, rendering=True), ("kdenlive-mlt", None))
        backend, why = ib.resolve_backend("kdenlive-mlt", self.root)
        self.assertIsNone(backend)
        self.assertIn("only render", why)
        self.assertIn("--render", why)
        # the renderer is not the recorded backend, and nothing about the record changed
        self.assertEqual(self.record()["backend"], "fablecut")
        # the reverse is a migration: MLT-recorded productions have no renderers
        other = self.root / "other"
        other.mkdir()
        bp.select(other, "kdenlive-mlt", self.disc, self.manifests)
        self.assertIsNone(ib.resolve_backend("fablecut", other, rendering=True)[0])
        self.assertEqual(bp.read_choice(other)["renderers"], [])

    def test_a_record_may_list_its_own_renderers_and_a_malformed_list_is_refused(self):
        self.select("fablecut")
        doc = self.record()
        doc["renderers"] = []
        bp.choice_path(self.root).write_text(json.dumps(doc))
        self.assertIsNone(ib.resolve_backend("kdenlive-mlt", self.root, rendering=True)[0])
        doc["renderers"] = "kdenlive-mlt"
        bp.choice_path(self.root).write_text(json.dumps(doc))
        with self.assertRaises(bp.PlanError):
            bp.read_choice(self.root)
        del doc["renderers"]                         # an older record gets the documented default
        bp.choice_path(self.root).write_text(json.dumps(doc))
        self.assertEqual(ib.resolve_backend("kdenlive-mlt", self.root, rendering=True)[0], "kdenlive-mlt")

    def test_a_premiere_production_has_no_renderers(self):
        (self.root / "film.prproj").write_text("x")
        backend, why = ib.resolve_backend("kdenlive-mlt", self.root, rendering=True)
        self.assertIsNone(backend)
        self.assertIn("already has premiere-native work", why)


class ExistingPremiereWork(Production):
    def test_a_project_file_with_no_record_is_premieres_and_moving_it_needs_a_reason(self):
        (self.root / "Film.prproj").write_bytes(b"synthetic project")
        implied = bp.implied_choice(self.root)
        self.assertEqual((implied["backend"], implied["implied"]), ("premiere-native", True))
        self.assertEqual(implied["status"], "researched")
        self.assertFalse(bp.choice_path(self.root).exists(), "implied is never written by itself")
        with self.assertRaises(bp.PlanError) as cm:
            self.select("fablecut")
        self.assertIn("existing Premiere work", str(cm.exception))
        self.assertFalse(bp.choice_path(self.root).exists())
        doc, wrote = self.select("fablecut", change_reason="moving to the free editor")
        self.assertTrue(wrote)
        self.assertEqual(doc["history"][0]["backend"], "premiere-native")

    def test_a_native_build_journal_counts_and_so_does_recording_premiere_itself(self):
        builds = self.root / ".film-editor" / "builds"
        builds.mkdir(parents=True)
        (builds / "Film.jsonl").write_text("{}\n")
        self.assertEqual(bp.implied_choice(self.root)["backend"], "premiere-native")
        doc, wrote = self.select("premiere-native")
        self.assertTrue(wrote, "recording what was implied is a write, and needs no reason")
        self.assertEqual(bp.read_choice(self.root)["backend"], "premiere-native")

    def test_plan_follows_the_implied_backend_instead_of_picking_the_best_coverage(self):
        (self.root / "editing" / "Film.prproj").write_bytes(b"x")
        p = bp.plan(EDIT, self.disc, self.manifests, recorded=bp.effective_choice(self.root))
        self.assertEqual(p["primary"]["backend"], "premiere-native")
        self.assertIn("implied", p["primary"]["source"])
        with self.assertRaises(bp.PlanError):
            bp.plan(EDIT, self.disc, self.manifests, prefer="fablecut", recorded=bp.effective_choice(self.root))

    def test_a_recorded_choice_wins_over_what_is_implied(self):
        (self.root / "Film.prproj").write_bytes(b"x")
        self.select("premiere-native")
        self.select("kdenlive-mlt", change_reason="render only")
        self.assertEqual(bp.effective_choice(self.root)["backend"], "kdenlive-mlt")

    def test_the_independent_entrypoint_will_not_start_on_a_premiere_production(self):
        (self.root / "Film.prproj").write_bytes(b"x")
        backend, why = ib.resolve_backend("fablecut", self.root)
        self.assertIsNone(backend)
        self.assertIn("already has premiere-native work", why)
        self.assertIn("--change-backend", why)

    def test_a_production_with_no_premiere_work_has_nothing_implied(self):
        self.assertIsNone(bp.implied_choice(self.root))
        self.assertIsNone(bp.effective_choice(self.root))


class FirstExplicitBuild(Production):
    def test_the_first_explicit_build_records_its_backend_through_select(self):
        got = ib.record_first_choice(self.root, "kdenlive-mlt")
        self.assertEqual(got, {"backend": "kdenlive-mlt", "recorded_by": "this build"})
        self.assertEqual(self.record()["backend"], "kdenlive-mlt")
        self.assertEqual(self.record()["reason"], "first explicit build")
        self.assertEqual(ib.record_first_choice(self.root, "kdenlive-mlt")["recorded_by"], "earlier selection")
        backend, why = ib.resolve_backend("fablecut", self.root)
        self.assertIsNone(backend, "so the next build with another backend is a refused change")

    def test_the_first_build_creates_a_missing_project_folder_and_a_race_is_refused(self):
        fresh = self.root / "new-film"
        ib.record_first_choice(fresh, "fablecut")
        self.assertEqual(bp.read_choice(fresh)["backend"], "fablecut")
        raced = self.root / "raced"
        raced.mkdir()
        real = bp.read_choice

        def other_writer_first(root):
            bp.select(raced, "kdenlive-mlt", available("kdenlive-mlt"), self.manifests)
            return None
        with mock.patch.object(ib, "read_choice", other_writer_first):
            with self.assertRaises(bp.PlanError):
                ib.record_first_choice(raced, "fablecut")
        self.assertEqual(real(raced)["backend"], "kdenlive-mlt")


class AdaptersRefuseAChangedBackend(Production):
    """The adapters re-read the recorded choice themselves: calling build() directly cannot bypass it."""

    def test_each_adapter_refuses_when_another_backend_is_recorded(self):
        self.select("premiere-native")
        results = [
            fablecut.build({}, sources=self.root, project=self.root, artifacts=self.root, app=self.root),
            kdenlive_mlt.build({}, sources=self.root, project=self.root, artifacts=self.root,
                               kdenlive_version="x", mlt_version="y"),
        ]
        for r in results:
            self.assertIsInstance(r, Unsupported)
            self.assertIn("records premiere-native", r.reason)
        self.select("fablecut", change_reason="trial")
        r = premiere_native.build({}, sources=self.root, project=self.root, expect_project="x", name="n",
                                  artifacts=self.root)
        self.assertIsInstance(r, Unsupported)
        self.assertIn("records fablecut", r.reason)

    def test_the_mlt_adapter_may_render_a_fablecut_production_but_fablecut_may_not_build_an_mlt_one(self):
        self.select("fablecut")
        with mock.patch.object(kdenlive_mlt, "compile_plan", return_value=Unsupported("stop after the choice check")):
            r = kdenlive_mlt.build({}, sources=self.root, project=self.root, artifacts=self.root,
                                   kdenlive_version="x", mlt_version="y", rendering=True)
            refused = kdenlive_mlt.build({}, sources=self.root, project=self.root, artifacts=self.root,
                                         kdenlive_version="x", mlt_version="y")
        self.assertEqual(r.reason, "stop after the choice check", "the choice did not refuse the renderer")
        self.assertIsInstance(refused, Unsupported)
        self.assertIn("only render", refused.reason, "a direct build that is not rendering would be a second editor")
        self.assertIn("--render", refused.reason)
        other = self.root / "mlt-film"
        (other / "editing").mkdir(parents=True)
        bp.select(other, "kdenlive-mlt", self.disc, self.manifests)
        r = fablecut.build({}, sources=other, project=other, artifacts=other, app=other)
        self.assertIsInstance(r, Unsupported)
        self.assertIn("records kdenlive-mlt", r.reason)

    def test_direct_adapter_builds_honour_existing_premiere_work_before_anything_is_recorded(self):
        (self.root / "film.prproj").write_text("x")
        for r in (fablecut.build({}, sources=self.root, project=self.root, artifacts=self.root, app=self.root),
                  kdenlive_mlt.build({}, sources=self.root, project=self.root, artifacts=self.root,
                                     kdenlive_version="x", mlt_version="y")):
            self.assertIsInstance(r, Unsupported)
            self.assertIn("already has premiere-native work", r.reason)


if __name__ == "__main__":
    unittest.main()
