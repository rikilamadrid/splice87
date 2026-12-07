#!/usr/bin/env python3
"""One status vocabulary in every backend record: capability records (manifests and adapter capabilities), the backend
selection record (editing/backend.json), plan output, and build/render receipts. Unknown words are rejected, a record
from before the vocabulary loads at the lowest status and is never upgraded, and a status is capped when in doubt.
No application, no network, temp home.

    python3 tests/test_backend_status.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(SKILL / "tests"))
from fe_testkit import ModuleEnv  # noqa: E402
import backends  # noqa: E402
import backend_plan as bp  # noqa: E402
import build_receipt as br  # noqa: E402
import independent_build as ib  # noqa: E402

ENV = ModuleEnv.temp_home(prefix="fe-backend-status-home-")
ENV.install(globals())
WORDS = ("researched", "implemented", "fake-connector-tested", "synthetic-tested", "render-validated",
         "native-tested", "production-proven")


def available(*ids):
    return {i: {"status": "available", "missing": []} for i in ids}


class Vocabulary(unittest.TestCase):
    def test_the_vocabulary_is_defined_once_in_code_and_in_this_order(self):
        self.assertEqual(backends.TECHNICAL_STATUS, WORDS)
        self.assertEqual(backends.STATUS, WORDS + ("director-approved",))
        self.assertIs(bp.VALIDATION, backends.TECHNICAL_STATUS, "backend_plan reuses it, it does not copy it")
        self.assertEqual(br.backends.TECHNICAL_STATUS, WORDS)

    def test_the_reference_documents_every_word(self):
        text = (SKILL / "references" / "backends.md").read_text()
        for word in backends.STATUS:
            self.assertIn(f"`{word}`", text, word)

    def test_unknown_words_are_rejected_and_director_approval_is_not_a_technical_status(self):
        for bad in ("verified", "draft-validated", "", None, 3, "Render-Validated", "director-approved"):
            with self.assertRaises(backends.StatusError, msg=repr(bad)):
                backends.check_status(bad)
        for word in WORDS:
            self.assertEqual(backends.check_status(word), word)

    def test_weakest_and_cap_only_ever_lower(self):
        self.assertEqual(backends.weakest("render-validated", "implemented", "native-tested"), "implemented")
        self.assertEqual(backends.cap("native-tested", "synthetic-tested"), "synthetic-tested")
        self.assertEqual(backends.cap("researched", "native-tested"), "researched")
        with self.assertRaises(backends.StatusError):
            backends.weakest("render-validated", "nonsense")

    def test_a_record_without_a_status_is_the_lowest_and_old_words_never_map_upward(self):
        self.assertEqual(backends.status_of({}), ("researched", "legacy-default"))
        self.assertEqual(backends.status_of({"status": "draft-validated"}), ("synthetic-tested", "legacy-alias"))
        self.assertEqual(backends.status_of({"status": "failed"}), ("implemented", "legacy-alias"))
        self.assertEqual(backends.status_of({"validation": "render-validated"}), ("render-validated", "recorded"))
        self.assertEqual(backends.status_of({"validation": {"overall": "native-tested"}})[0], "native-tested")
        for old, new in backends.LEGACY_STATUS.items():
            self.assertLess(backends.RANK[new], backends.RANK["render-validated"], old)
        with self.assertRaises(backends.StatusError):
            backends.status_of({"status": "verified"})

    def test_normalize_keeps_a_recorded_word_and_never_raises_it(self):
        out = backends.normalize_record({"status": "synthetic-tested", "x": 1})
        self.assertEqual((out["status"], out["status_basis"], out["x"]), ("synthetic-tested", "recorded", 1))
        out = backends.normalize_record({"x": 1})
        self.assertEqual((out["status"], out["status_basis"]), ("researched", "legacy-default"))


class CapabilityRecords(unittest.TestCase):
    def test_every_capability_record_of_every_manifest_carries_an_explicit_valid_status(self):
        for bid, m in bp.load_manifests().items():
            self.assertEqual(bp.validate_manifest(m), [], bid)
            n = backends.normalize_capabilities(m)
            records = n["ops"]["supported"] + n["native_editing"] + n["rendering"]
            self.assertTrue(records, bid)
            for r in records:
                self.assertIn(r["status"], backends.TECHNICAL_STATUS, (bid, r))
                self.assertEqual(r["status"], r.get("validation", r["status"]))
                self.assertEqual(r["status_basis"], "recorded")
            self.assertEqual(n["status"], m["validation"]["overall"], bid)

    def test_the_adapters_expose_normalised_capabilities(self):
        from backends import fablecut, kdenlive_mlt, premiere_native
        for mod in (fablecut, kdenlive_mlt, premiere_native):
            caps = mod.capabilities()
            self.assertIn(caps["status"], backends.TECHNICAL_STATUS, mod.__name__)
            for r in caps["ops"]["supported"]:
                self.assertIn(r["status"], backends.TECHNICAL_STATUS, (mod.__name__, r["op"]))

    def test_a_missing_status_is_the_lowest_and_disagreeing_spellings_are_refused(self):
        m = json.loads((SKILL / "references" / "backends" / "fablecut.json").read_text())
        del m["ops"]["supported"][0]["validation"]
        n = backends.normalize_capabilities(m)
        self.assertEqual(n["ops"]["supported"][0]["status"], "researched")
        self.assertEqual(n["ops"]["supported"][0]["status_basis"], "legacy-default")
        self.assertTrue(any("validation must be one of" in p or "not a status word" in p
                            for p in bp.validate_manifest(m)))
        m = json.loads((SKILL / "references" / "backends" / "fablecut.json").read_text())
        m["ops"]["supported"][0]["status"] = "researched"        # disagrees with its validation
        self.assertTrue(any("disagree" in p for p in bp.validate_manifest(m)))
        with self.assertRaises(backends.StatusError):
            backends.normalize_capabilities(m)

    def test_unknown_words_in_a_manifest_are_rejected(self):
        m = json.loads((SKILL / "references" / "backends" / "fablecut.json").read_text())
        m["ops"]["supported"][0]["validation"] = "verified"
        self.assertTrue(any("not a status word" in p for p in bp.validate_manifest(m)))
        m = json.loads((SKILL / "references" / "backends" / "fablecut.json").read_text())
        m["rendering"][0]["status"] = "production-ready"
        m["rendering"][0].pop("validation")
        self.assertTrue(any("not a status word" in p for p in bp.validate_manifest(m)))

    def test_plan_output_names_the_status_of_every_element_and_of_the_primary(self):
        doc = json.loads((SKILL / "tests" / "fixtures" / "benchmark001_edit.json").read_text())
        disc = {b: {"status": "available", "missing": [], "name": b, "dependencies": []}
                for b in bp.load_manifests()}
        p = bp.plan(doc, disc, bp.load_manifests(), prefer="fablecut")
        self.assertIn(p["primary"]["status"], backends.TECHNICAL_STATUS)
        self.assertTrue(p["elements"])
        for e in p["elements"]:
            self.assertIn(e["status"], backends.TECHNICAL_STATUS)
            self.assertEqual(e["validation"], e["status"], "the old field name is an alias for one release")
        self.assertEqual(p["primary"]["validation"], p["primary"]["status"])
        out = json.loads(subprocess.run([sys.executable, str(SKILL / "scripts" / "backend_plan.py"), "plan", "--production",
                                         str(SKILL / "tests" / "fixtures" / "benchmark001_edit.json"), "--assume",
                                         "fablecut,kdenlive-mlt,premiere-native", "--json"],
                                        capture_output=True, text=True, check=True).stdout)
        self.assertTrue(all(e["validation"] == e["status"] for e in out["elements"]))


class SelectionRecord(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="fe-status-film-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        (self.root / "editing").mkdir()
        self.manifests = bp.load_manifests()

    def select(self, backend, **kw):
        return bp.select(self.root, backend, available("fablecut", "kdenlive-mlt", "premiere-native"), self.manifests, **kw)

    def test_select_records_the_status_the_backend_capability_record_supports(self):
        doc, wrote = self.select("fablecut")
        self.assertTrue(wrote)
        on_disk = json.loads(bp.choice_path(self.root).read_text())
        for d in (doc, on_disk):
            self.assertEqual(d["status"], self.manifests["fablecut"]["validation"]["overall"])
            self.assertEqual(d["status_basis"], "manifest")
        self.assertEqual(bp.read_choice(self.root)["status"], on_disk["status"])

    def test_a_record_from_before_the_vocabulary_loads_at_the_lowest_status_and_stays_there(self):
        legacy = {"schema": bp.CHOICE_SCHEMA, "backend": "kdenlive-mlt", "selected_at": "2026-12-01T00:00:00Z",
                  "reason": "selected", "production": None, "history": [{"backend": "premiere-native"}]}
        bp.choice_path(self.root).write_text(json.dumps(legacy))
        got = bp.read_choice(self.root)
        self.assertEqual((got["status"], got["status_basis"]), ("researched", "legacy-default"))
        self.assertEqual(got["history"][0]["status"], "researched")
        _, wrote = self.select("kdenlive-mlt")
        self.assertFalse(wrote, "re-selecting the same backend is a no-op: nothing upgrades the legacy record")
        self.assertEqual(bp.read_choice(self.root)["status"], "researched")
        self.assertNotIn("status", json.loads(bp.choice_path(self.root).read_text()), "the file itself is untouched")

    def test_an_unknown_status_in_a_stored_choice_is_refused_not_guessed(self):
        bp.choice_path(self.root).write_text(json.dumps({"backend": "fablecut", "status": "verified"}))
        with self.assertRaises(bp.PlanError) as cm:
            bp.read_choice(self.root)
        self.assertIn("not a status word", str(cm.exception))
        with self.assertRaises(bp.PlanError):
            self.select("fablecut")
        self.assertIn("verified", bp.choice_path(self.root).read_text(), "never overwritten silently")

    def test_a_change_keeps_the_replaced_choice_status_in_history(self):
        self.select("fablecut")
        doc, _ = self.select("kdenlive-mlt", change_reason="render pass")
        old = doc["history"][0]
        self.assertEqual((old["backend"], old["status"]), ("fablecut", self.manifests["fablecut"]["validation"]["overall"]))
        self.assertEqual(doc["status"], self.manifests["kdenlive-mlt"]["validation"]["overall"])


class Receipts(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-status-receipt-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def run_receipt(self, code=0, **kw):
        return br.run([sys.executable, "-c", f"raise SystemExit({code})"], "fablecut", interval=0.05,
                      sample=lambda: {}, tree=lambda pid: None, free_pct=lambda: None,
                      group=lambda pid: [], **kw)

    def test_a_receipt_asserts_nothing_unless_the_caller_does(self):
        r = self.run_receipt()
        self.assertEqual((r["status"], r["status_basis"]), ("researched", "default-not-asserted"))

    def test_a_caller_status_is_kept_and_a_failed_run_is_capped(self):
        r = self.run_receipt(status="render-validated")
        self.assertEqual((r["status"], r["status_basis"]), ("render-validated", "caller-asserted"))
        failed = self.run_receipt(code=3, status="render-validated")
        self.assertEqual(failed["status"], backends.FAILED_CEILING)
        self.assertIn("capped", failed["status_basis"])
        low = self.run_receipt(code=3, status="researched")
        self.assertEqual(low["status"], "researched", "capping never raises")

    def test_an_asserted_status_is_capped_at_what_the_backend_capability_record_supports(self):
        """`build_receipt.py run --status production-proven` cannot raise a receipt above its manifest."""
        r = self.run_receipt(status="production-proven")
        self.assertEqual(r["status"], "render-validated", "fablecut's manifest supports render-validated")
        self.assertIn("capped", r["status_basis"])
        self.assertIn("capability record", r["status_basis"])
        native = br.run([sys.executable, "-c", "pass"], "premiere-native", interval=0.05, sample=lambda: {},
                        tree=lambda pid: None, free_pct=lambda: None, group=lambda pid: [], status="production-proven")
        self.assertEqual(native["status"], "native-tested")
        unknown = br.run([sys.executable, "-c", "pass"], "no-such-backend", interval=0.05, sample=lambda: {},
                         tree=lambda pid: None, free_pct=lambda: None, group=lambda pid: [], status="render-validated")
        self.assertEqual(unknown["status"], backends.LOWEST, "a backend with no manifest supports nothing")
        low = self.run_receipt(status="implemented")
        self.assertEqual((low["status"], low["status_basis"]), ("implemented", "caller-asserted"))

    def test_the_command_line_cannot_upgrade_either(self):
        out = self.tmp / "up.json"
        r = subprocess.run([sys.executable, str(SKILL / "scripts" / "build_receipt.py"), "run", "--backend", "resolve-import",
                            "--out", str(out), "--status", "production-proven", "--", sys.executable, "-c", "pass"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(out.read_text())["status"], "researched")

    def test_an_unknown_status_is_refused_before_anything_runs(self):
        with self.assertRaises(backends.StatusError):
            self.run_receipt(status="draft-validated")

    def test_the_command_line_only_accepts_the_vocabulary(self):
        out = self.tmp / "r.json"
        cmd = [sys.executable, str(SKILL / "scripts" / "build_receipt.py"), "run", "--backend", "fablecut", "--out", str(out)]
        bad = subprocess.run(cmd + ["--status", "verified", "--", sys.executable, "-c", "pass"],
                             capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)
        ok = subprocess.run(cmd + ["--status", "synthetic-tested", "--", sys.executable, "-c", "pass"],
                            capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(json.loads(out.read_text())["status"], "synthetic-tested")

    def test_a_receipt_from_before_the_field_still_compares_and_reads_as_the_lowest(self):
        old = {"schema": "splice87.build-receipt/2", "backend": "fablecut", "label": "old", "exit_code": 0,
               "wall_s": 1.0, "benchmark": {}, "journal": {}, "disk": {}}
        rows = br.compare([old, self.run_receipt()])
        self.assertEqual(len(rows), 2)
        self.assertEqual(backends.status_of(old), ("researched", "legacy-default"))

    def test_the_premiere_adapter_never_claims_more_than_it_can_vouch_for(self):
        from backends import premiere_native as pn
        self.assertEqual(pn.build_status("native-tested", True), "native-tested")
        self.assertEqual(pn.build_status("fake-connector-tested", True), "fake-connector-tested")
        self.assertEqual(pn.build_status("production-proven", True), "native-tested",
                         "capped by the manifest: nothing is production-proven")
        self.assertEqual(pn.build_status("native-tested", False), backends.FAILED_CEILING)
        with self.assertRaises(backends.StatusError):
            pn.build_status("verified", True)


class BuildRecords(unittest.TestCase):
    def test_outcomes_map_to_the_vocabulary_and_never_claim_a_master_for_a_draft(self):
        self.assertEqual(set(ib.OUTCOME_STATUS.values()) - set(WORDS), set())
        self.assertEqual(ib.OUTCOME_STATUS["draft-validated"], "synthetic-tested")
        self.assertEqual(ib.OUTCOME_STATUS["failed"], "implemented")
        self.assertEqual(ib.run_status("render-validated", "fablecut")[0], "render-validated")
        self.assertEqual(ib.run_status("draft-validated", "fablecut")[0], "synthetic-tested")

    def test_a_build_is_capped_at_what_the_backend_record_supports(self):
        weak = {"kdenlive-mlt": {"validation": {"overall": "implemented"}}}
        self.assertEqual(ib.run_status("render-validated", "kdenlive-mlt", weak), ("implemented", "run-evidence"))
        self.assertEqual(ib.run_status("render-validated", "unknown", weak)[0], "researched")

    def test_an_old_result_loads_at_the_lowest_status_and_an_old_draft_word_is_lowered(self):
        d = Path(tempfile.mkdtemp(prefix="fe-status-result-"))
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        for name, doc, want in (("none", {"backend": "fablecut"}, ("researched", "legacy-default", None)),
                                ("draft", {"status": "draft-validated"}, ("synthetic-tested", "legacy-alias", "draft-validated")),
                                ("master", {"status": "render-validated"}, ("render-validated", "recorded", "render-validated")),
                                ("failed", {"status": "failed"}, ("implemented", "legacy-alias", "failed"))):
            (d / name).write_text(json.dumps(doc))
            got = ib.load_result(d / name)
            self.assertEqual((got["status"], got["status_basis"], got.get("outcome")), want, name)
        (d / "bad").write_text(json.dumps({"status": "verified"}))
        with self.assertRaises(backends.StatusError):
            ib.load_result(d / "bad")


class BuildEntrypointRecords(unittest.TestCase):
    """cmd_build end to end with the measured steps replaced: the result, pointer and step receipts carry status."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-status-build-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.src, self.project, self.out = self.tmp / "src", self.tmp / "film", self.tmp / "out"
        for d in (self.src, self.project, self.out):
            d.mkdir()
        (self.src / "source.mov").touch()
        self.production = self.tmp / "production.json"
        self.production.write_text(json.dumps({
            "width": 640, "height": 360, "rate": {"numerator": 30, "denominator": 1},
            "tracks": [{"id": "V1", "kind": "video"}, {"id": "V2", "kind": "video"}],
            "media": [{"id": "camera", "file": "source.mov", "kind": "video", "sha256": sha256(b"").hexdigest()}],
            "clips": [{"id": "first", "track": "V1", "media": "camera", "start_frame": 0, "duration_frames": 30}]}))

    def measured(self, stage_ok=True):
        def fake(cmd, backend, label, folder, outputs=(), gate=None, version=None):
            path = folder / f"{label}.receipt.json"
            if label == "stage":
                out = Path(cmd[cmd.index("--out") + 1])
                res = {"ok": stage_ok, "artifacts": [str(folder / "timeline.kdenlive")], "media": "original",
                       "editor_data": str(folder / "data"), "project_id": "p1"}
                if not stage_ok:
                    res["reason"] = "readback differed"
                out.write_text(json.dumps(res))
            elif label == "render":
                Path(outputs[0]).write_bytes(b"x")
            code = 0 if (stage_ok or label != "stage") else 1
            receipt = br.run([sys.executable, "-c", f"raise SystemExit({code})"], backend, label=label,
                             interval=0.05, sample=lambda: {}, tree=lambda pid: None, free_pct=lambda: None,
                             group=lambda pid: [])
            br.write_atomic(path, receipt)
            return receipt, path
        return fake

    def build(self, *extra, backend="kdenlive-mlt", stage_ok=True, check_ok=True):
        melt = self.tmp / "melt"
        melt.touch()
        app = self.tmp / "fablecut-app"
        app.mkdir(exist_ok=True)
        (app / "server.js").touch()
        argv = ["build", "--production", str(self.production), "--sources", str(self.src), "--project",
                str(self.project), "--artifacts", str(self.out), "--backend", backend, "--melt", str(melt),
                "--fablecut-app", str(app), "--conform", "off", *extra]     # conform has its own tests (empty source files here)
        with mock.patch.object(ib, "measured", self.measured(stage_ok)), \
                mock.patch.object(ib, "find_melt", return_value=str(melt)), \
                mock.patch.object(ib, "melt_versions", return_value=("26.08.3", "7.43.0")), \
                mock.patch.object(ib, "check_render", return_value={"ok": check_ok}), \
                mock.patch.object(ib, "intent_refusals", return_value=([], [])):
            rc = ib.main(argv)
        results = sorted(self.out.glob("*/*.result.json"), key=lambda r: r.stat().st_mtime_ns)
        return rc, (json.loads(results[-1].read_text()) if results else None)

    def test_a_staged_build_records_the_staging_word_and_the_choice_it_made(self):
        rc, rec = self.build()
        self.assertEqual(rc, 0)
        self.assertEqual((rec["status"], rec["outcome"], rec["status_basis"]), ("synthetic-tested", "synthetic-tested", "run-evidence"))
        pointer = json.loads(next((self.project / ".film-editor" / "independent").glob("*.json")).read_text())
        self.assertEqual((pointer["status"], pointer["outcome"]), ("synthetic-tested", "synthetic-tested"))
        self.assertEqual(rec["backend_choice"], {"backend": "kdenlive-mlt", "recorded_by": "this build"})
        self.assertEqual(bp.read_choice(self.project)["backend"], "kdenlive-mlt")
        stage_receipt = json.loads(next(self.out.glob("*/stage.receipt.json")).read_text())
        self.assertEqual(stage_receipt["status"], "synthetic-tested")

    def test_a_validated_render_is_render_validated_and_a_failed_check_is_not(self):
        rc, rec = self.build("--render")
        self.assertEqual((rc, rec["status"], rec["outcome"], rec["master"]), (0, "render-validated", "render-validated", True))
        render_receipt = json.loads(sorted(self.out.glob("*/render.receipt.json"))[-1].read_text())
        self.assertEqual(render_receipt["status"], "render-validated")
        rc, rec = self.build("--render", "--name", "second", check_ok=False)
        self.assertEqual(rc, 1)
        self.assertEqual((rec["status"], rec["outcome"], rec["master"]), ("implemented", "failed", False))

    def test_a_failed_stage_is_capped_at_implemented(self):
        rc, rec = self.build(stage_ok=False)
        self.assertEqual(rc, 1)
        self.assertEqual((rec["status"], rec["outcome"], rec["ok"]), ("implemented", "failed", False))

    def choice_file(self):
        return bp.choice_path(self.project)

    def test_the_choice_is_recorded_only_after_a_successful_stage(self):
        rc, rec = self.build(stage_ok=False)
        self.assertEqual(rc, 1)
        self.assertFalse(self.choice_file().exists(), "a failed stage must leave the production unrecorded")
        self.assertIsNone(rec["backend_choice"]["recorded_by"])
        rc, rec = self.build("--name", "again", backend="fablecut")    # another backend is still a free first choice
        self.assertEqual(rc, 0)
        self.assertEqual(bp.read_choice(self.project)["backend"], "fablecut")

    def test_the_hybrid_workflow_edit_in_fablecut_then_render_the_master_in_mlt(self):
        rc, rec = self.build("--name", "editor", backend="fablecut")
        self.assertEqual((rc, rec["backend_choice"]["recorded_by"]), (0, "this build"))
        self.assertEqual(bp.read_choice(self.project)["renderers"], ["kdenlive-mlt"])
        before = self.choice_file().read_bytes()
        rc, rec = self.build("--render", "--name", "master", backend="kdenlive-mlt")
        self.assertEqual((rc, rec["status"], rec["master"]), (0, "render-validated", True))
        self.assertEqual(rec["backend_choice"], {"backend": "fablecut", "recorded_by": "earlier selection",
                                                 "rendered_by": "kdenlive-mlt"})
        self.assertEqual(self.choice_file().read_bytes(), before, "rendering must not rewrite the recorded editor")
        # an MLT staging build with no render would be a second editable project: refused
        results = len(list(self.out.glob("*/*.result.json")))
        rc, _ = self.build("--name", "second-project", backend="kdenlive-mlt")
        self.assertEqual(rc, 3)
        self.assertEqual(len(list(self.out.glob("*/*.result.json"))), results, "a refused build ran nothing")
        self.assertEqual(self.choice_file().read_bytes(), before)
        # and a failed MLT render does not touch the record either
        rc, rec = self.build("--render", "--name", "bad", backend="kdenlive-mlt", stage_ok=False)
        self.assertEqual(rc, 1)
        self.assertEqual(self.choice_file().read_bytes(), before)

    def test_an_mlt_render_on_an_unrecorded_production_records_nothing_and_fablecut_may_still_edit_it(self):
        rc, rec = self.build("--render", "--name", "master", backend="kdenlive-mlt")
        self.assertEqual((rc, rec["status"]), (0, "render-validated"))
        self.assertFalse(self.choice_file().exists(), "a render does not choose the production's editor")
        self.assertIsNone(rec["backend_choice"]["recorded_by"])
        self.assertEqual(rec["backend_choice"]["rendered_by"], "kdenlive-mlt")
        rc, rec = self.build("--name", "editor", backend="fablecut")          # the editing build records the editor
        self.assertEqual((rc, rec["backend_choice"]["recorded_by"]), (0, "this build"))
        self.assertEqual(bp.read_choice(self.project)["backend"], "fablecut")
        rc, rec = self.build("--render", "--name", "master2", backend="kdenlive-mlt")
        self.assertEqual((rc, rec["backend_choice"]["rendered_by"]), (0, "kdenlive-mlt"))
        self.assertEqual(bp.read_choice(self.project)["backend"], "fablecut")

    def test_an_mlt_build_that_is_not_rendering_still_records_the_first_choice(self):
        rc, rec = self.build("--name", "project-only", backend="kdenlive-mlt")
        self.assertEqual((rc, rec["backend_choice"]["recorded_by"]), (0, "this build"))
        self.assertEqual(bp.read_choice(self.project)["backend"], "kdenlive-mlt")

    def test_a_conform_refusal_or_failure_records_no_backend_choice(self):
        """Source conform (#79) refuses before any folder exists, or fails after one does; neither may choose the
        production's backend: only a successful stage records it."""
        rc, _ = self.build("--conform", "auto", backend="fablecut")           # empty source: conform cannot read it
        self.assertEqual(rc, 3)
        self.assertEqual(list(self.out.iterdir()), [], "a conform refusal makes no folder")
        self.assertFalse(self.choice_file().exists())
        refused = {"refused": [{"key": "clip", "reason": "no", "alternatives": [], "evidence": {}}], "clips": {}}
        with mock.patch.object(ib, "conform_plan", return_value=refused):
            rc, _ = self.build("--conform", "auto", backend="fablecut")
        self.assertEqual(rc, 3)
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertFalse(self.choice_file().exists())
        # a conform step that fails after the folder exists
        base = self.measured()

        def failing(cmd, backend, label, folder, **kw):
            if label == "conform":
                receipt, path = base(cmd, backend, label, folder, **kw)
                receipt["exit_code"] = 1
                return receipt, path
            return base(cmd, backend, label, folder, **kw)
        ok = {"refused": [], "clips": {}}
        with mock.patch.object(ib, "conform_plan", return_value=ok), \
                mock.patch.object(ib, "conform_summary", return_value={"needs_conform": True}), \
                mock.patch.object(ib.source_conform, "export_tables"):
            melt = self.tmp / "melt"
            app = self.tmp / "fablecut-app"
            argv = ["build", "--production", str(self.production), "--sources", str(self.src), "--project",
                    str(self.project), "--artifacts", str(self.out), "--backend", "fablecut", "--fablecut-app", str(app),
                    "--conform", "auto"]
            with mock.patch.object(ib, "measured", failing), mock.patch.object(ib, "intent_refusals", return_value=([], [])):
                self.assertEqual(ib.main(argv), 1)
        self.assertFalse(self.choice_file().exists(), "a failed conform chose nothing")

    def test_check_accepts_the_renderer_only_with_render(self):
        self.build("--name", "editor", backend="fablecut")
        argv = ["check", "--production", str(self.production), "--sources", str(self.src), "--project",
                str(self.project), "--backend", "kdenlive-mlt", "--conform", "off", "--json"]
        with mock.patch.object(ib, "intent_refusals", return_value=([], [])):
            self.assertEqual(ib.main(argv), 3)
            self.assertEqual(ib.main(argv + ["--render"]), 0)


if __name__ == "__main__":
    unittest.main()
