#!/usr/bin/env python3
"""Orchestration hand-off (scripts/handoff.py): the rules that need no render, no process identity and no ledger, so they
run in a command sandbox. The whole chain, with a real ledger, an interrupted render and a resume, is
tests/test_handoff_e2e.py (synthetic-tested, unsandboxed).

    python3 tests/test_handoff.py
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
from types import SimpleNamespace
from unittest.mock import patch

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(SKILL / "tests"))
import delivery as D  # noqa: E402
import handoff as H  # noqa: E402
import splice  # noqa: E402
from fe_testkit import ModuleEnv, make_delivery_package  # noqa: E402

ENV = ModuleEnv.temp_home(prefix="fe-handoff-home-", SPLICE87_OFFLINE="1")
ENV.install(globals())
H.bind(splice)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class Base(unittest.TestCase):
    mode = "director"

    def setUp(self):
        t = Path(tempfile.mkdtemp(prefix="fe-handoff-")).resolve()
        self.addCleanup(shutil.rmtree, t, ignore_errors=True)
        self.root = t / "Summer Film"
        (self.root / "editing").mkdir(parents=True)
        self.brief({"complete": True, "mode": self.mode, "answers": {"story": {"value": "x", "source": "director"}}})

    def brief(self, doc):
        doc = dict({"kind": splice.KIND, "schema": splice.SCHEMA, "discovered": {}, "revision": 0, "answers": {}, "production": "Summer Film"}, **doc)
        write(self.root / "editing" / "brief.json", json.dumps(doc))
        self.assertIsNotNone(splice.load_brief(self.root), "a brief the hand-off can read")

    def ctx(self, **opts):
        return H.context(self.root, None, SimpleNamespace(**opts))

    def snap(self):
        return H.snapshot(self.root)

    def row(self, key):
        return next(r for r in self.snap()["phases"] if r["key"] == key)


class Evidence(Base):
    def test_a_ledger_phase_marked_done_is_not_evidence(self):
        """The ledger says build is done; nothing on disk backs it: the chain does not call it done."""
        write(self.root / ".film-editor" / "tasks.json", json.dumps({"tasks": {"handoff-build": {
            "status": "done", "phase": {"evidence": {"exports/Summer Film v01.mp4": "0" * 64}, "runs": {}}}}}))
        row = self.row("build")
        self.assertFalse(row["done"])
        self.assertIsNone(row["evidence"])
        self.assertFalse(any(r["done"] for r in self.snap()["phases"][2:]))

    def test_the_chain_is_in_order_and_the_first_open_phase_is_the_one_next_action(self):
        self.assertEqual(H.KEYS, ("preflight", "discovery", "direction", "plan", "build", "review", "revision",
                                  "export-qa", "delivery", "archive"))
        snap = self.snap()
        self.assertEqual(snap["open"]["key"], "preflight")
        self.assertEqual(len([x for x in H.next_action(snap, self.root).splitlines() if x]), 1)

    def test_a_later_phase_with_evidence_does_not_count_while_an_earlier_one_is_open(self):
        write(self.root / "editing" / "paper-edit.md", "x" * 400)
        write(self.root / "editing" / "creative-direction.md", "x")
        phases = {r["key"]: r for r in self.snap()["phases"]}
        self.assertFalse(phases["preflight"]["done"])
        self.assertFalse(any(r["done"] for r in phases.values()))

    def test_a_changed_production_reopens_the_build(self):
        prod = self.root / "editing" / "production.json"
        write(prod, "{}")
        master = self.root / "exports" / "Summer Film v01.mp4"
        write(master, "synthetic master")
        result = self.root / "result.json"
        write(result, json.dumps({"status": "render-validated", "ok": True, "backend": "fablecut"}))
        v = {"n": 1, "master": "exports/Summer Film v01.mp4", "sha256": H.sha_file(master), "size": master.stat().st_size,
             "mtime_ns": master.stat().st_mtime_ns, "production_sha256": H.sha_file(prod), "result": str(result)}
        H.update_state(self.root, lambda d: d.update(backend="fablecut", versions=[v]))
        label, note, subject = H.ev_build(self.ctx())
        self.assertIn("render-validated", label)
        self.assertEqual(subject, v["sha256"])
        prod.write_text("{ }")
        label, note, _ = H.ev_build(self.ctx())
        self.assertIsNone(label)
        self.assertIn("production changed after the build", note)


class NativeRoute(Base):
    """The hand-off never runs Premiere and never takes an exported file for a build."""

    def setUp(self):
        super().setUp()
        H.update_state(self.root, lambda d: d.update(backend="premiere"))
        (self.root / "exports").mkdir()
        (self.root / "exports" / "Summer Film v01.mp4").write_bytes(b"x" * 100)       # a 100-byte fake

    def test_an_exported_file_is_not_a_build(self):
        ctx = self.ctx()
        self.assertEqual(ctx.route, "native")
        label, note, subject = H.ev_build(ctx)
        self.assertIsNone(label)
        self.assertIn("not handled by the hand-off", note)

    def test_native_brief_check_uses_explicit_offline_plan_and_stales_on_inventory_edit(self):
        self.brief({"complete": True, "mode": "expert", "authentic_audio": "required"})
        write(self.root / "editing" / "paper-edit.md", "# Paper edit\n\nSynthetic edit")
        self.assertIn("editing/plan.json is needed", H.act_plan(self.ctx()).message)
        write(self.root / "editing" / "plan.json", json.dumps({
            "video": [{"src": "shot.mp4", "kind": "clip"}], "audio": [{"src": "shot.mp4", "role": "sync"}]}))
        inventory = self.root / "editing" / "source-inventory.json"
        write(inventory, json.dumps({"sources": [{"src": "shot.mp4", "kind": "video", "has_audio": True}]}))
        self.assertEqual(H.act_plan(self.ctx()).kind, "done")
        self.assertIn("brief check passed", H.ev_plan(self.ctx())[0])
        before = H.fingerprint(self.ctx(), "paper-edit")
        self.assertIsNotNone(before)
        write(inventory, json.dumps({"sources": [{"src": "shot.mp4", "kind": "video", "has_audio": False}]}))
        self.assertIsNone(H.fingerprint(self.ctx(), "paper-edit"))
        self.assertIn("no source carries usable sound", H.act_plan(self.ctx()).message)
        self.assertIsNone(H.ev_plan(self.ctx())[0])

    def test_legacy_and_empty_onboarding_briefs_need_no_machine_plan(self):
        write(self.root / "editing" / "paper-edit.md", "# Paper edit\n\nSynthetic edit")
        for fields in ({}, {"experiences": {"include": [], "exclude": []}, "protagonists": []}):
            self.brief(dict(fields, complete=True, mode="autopilot"))
            self.assertEqual(H.act_plan(self.ctx()).kind, "done")
            self.assertEqual(H.ev_plan(self.ctx())[0], "editing/paper-edit.md")

    def test_brief_failure_is_independent_of_approval_mode(self):
        write(self.root / "editing" / "paper-edit.md", "# Paper edit\n\nSynthetic edit")
        write(self.root / "editing" / "plan.json", '{"video": [{"experience": "excluded"}]}')
        for mode in ("autopilot", "director", "expert"):
            self.brief({"complete": True, "mode": mode, "experiences": {"exclude": ["excluded"]}})
            act = H.act_plan(self.ctx())
            self.assertEqual(act.kind, "agent", mode)
            self.assertIn("experience 'excluded' was excluded", act.message)

    def test_legacy_director_answers_are_checkable_without_rewriting_the_brief(self):
        write(self.root / "editing" / "paper-edit.md", "# Paper edit\n\nSynthetic edit")
        write(self.root / "editing" / "plan.json", '{"video": [{"experience": "excluded"}]}')
        self.brief({"complete": True, "mode": "director",
                    "answers": {"exclusions": {"value": "Excluded", "source": "user"}}})
        before = (self.root / "editing" / "brief.json").read_bytes()
        self.assertIn("experience 'excluded' was excluded", H.act_plan(self.ctx()).message)
        self.assertEqual((self.root / "editing" / "brief.json").read_bytes(), before)
        row = self.row("build")
        self.assertFalse(row["done"])
        self.assertTrue(all(not r["done"] for r in self.snap()["phases"][4:]))

    def test_every_act_blocks_without_a_recorded_master_and_touches_no_lifecycle(self):
        ctx = self.ctx()
        for act in (H.act_build, H.act_review, H.act_revision, H.act_export_qa, H.act_delivery, H.act_archive):
            got = act(ctx)
            self.assertEqual(got.kind, "blocked", act.__name__)
            self.assertNotIn("Traceback", got.message)
        self.assertIn("not handled by the hand-off", H.act_build(ctx).message)
        self.assertFalse((self.root / ".film-editor" / "lifecycle.json").exists())

    def test_the_independent_route_without_a_version_blocks_the_same_way(self):
        H.update_state(self.root, lambda d: d.update(backend="fablecut"))
        for act in (H.act_review, H.act_revision, H.act_export_qa, H.act_delivery, H.act_archive):
            self.assertEqual(act(self.ctx()).kind, "blocked", act.__name__)
        self.assertFalse(any(self.root.rglob("lifecycle*.json")))


class GuidedPremiere(Base):
    mode = "expert"

    def setUp(self):
        super().setUp()
        H.update_state(self.root, lambda d: d.update(backend=H.NATIVE_BACKEND))
        self.paths = H.native_paths(self.ctx(), 1)
        write(self.root / "editing" / "paper-edit.md", "# Paper edit\n\nSynthetic native assembly")
        write(self.paths.plan, '{"video": [{"src": "shot.mp4"}]}')
        write(self.paths.project, "Verified saved Premiere project")
        write(self.paths.export, "Exact finished native export")
        self.finish_path = Path(f"{self.paths.export}.qa.json")
        self.build = dict(sequence=self.paths.sequence, plan=str(self.paths.plan), saved=True, readback_problems=[],
                          last_verified_save={"path": str(self.paths.project)},
                          guided=dict(evidence_level="native", plan_sha256=H.sha_file(self.paths.plan), plan_subject_sha256=H.ev_plan(self.ctx())[2],
                                      project=str(self.paths.project), project_sha256=H.sha_file(self.paths.project),
                                      sequence_id="premiere-seq-001", timeline_sha256="1" * 64,
                                      export=str(self.paths.export)))
        self.qa = dict(evidence_level="native", sequence=self.paths.sequence, file=str(self.paths.export),
                       native_sequence=dict(name=self.paths.sequence, project=str(self.paths.project),
                                            sequence_id="premiere-seq-001"),
                       saved_project_sha256=H.sha_file(self.paths.project), sha256=H.sha_file(self.paths.export),
                       loudness_ok=True, true_peak_ok=True)

    def save_receipts(self):
        H.jsave(self.paths.report, self.build)
        self.qa["guided_build_sha256"] = H.sha_file(self.paths.report)
        H.jsave(self.finish_path, self.qa)

    def test_version_needs_both_receipts_before_acceptance(self):
        H.jsave(self.paths.report, self.build)
        self.assertIn(self.finish_path.name, H.precheck(self.ctx(), "build").message)
        self.save_receipts()
        self.assertIsNone(H.precheck(self.ctx(), "build"))
        self.assertIsNone(H.ev_build(self.ctx())[0])
        with patch.object(H, "lifecycle_to") as lifecycle, patch.object(H, "run_tool") as run_tool:
            act = H.act_build(self.ctx())
        lifecycle.assert_called_once()
        run_tool.assert_not_called()
        self.assertEqual(act.kind, "done")
        self.assertIn("saved Premiere build", H.ev_build(self.ctx())[0])
        self.assertEqual(H.ledger_output(self.root, "build"), H.rel(self.root, self.paths.report))
        self.assertIn('"premiere_project": "Summer Film.prproj"', H.act_delivery(self.ctx()).message)
        self.assertIsNone(H.ev_review(self.ctx())[0])
        self.assertIsNone(H.ev_export_qa(self.ctx())[0])
        self.assertIsNone(H.subject_of(self.ctx(), "final")[0])

    def test_build_guidance_keeps_both_leases_through_optional_verified_quit(self):
        export = self.paths.export.read_bytes()
        self.paths.export.unlink()
        awaiting_finish = H.precheck(self.ctx(), "build").message
        self.paths.export.write_bytes(export)
        self.save_receipts()
        ready_to_adopt = H.ACT_HINT(self.ctx(), "build")
        for hint in (awaiting_finish, ready_to_adopt):
            with self.subTest(hint=hint):
                self.assertIn("Premiere still open and both leases held", hint)
                self.assertIn("If quitting Premiere", hint)
                self.assertIn(f"`saved_project_sha256` from `{self.finish_path}`", hint)
                self.assertIn(f"--saved-project '{self.paths.project}' --saved-sha256 SAVED_SHA256", hint)
                commands = ["splice.py run", "app_lifecycle.py quit", "session.py release", "splice.py status"]
                positions = [hint.index(command) for command in commands]
                self.assertEqual(positions, sorted(positions))
        self.paths.project.write_text("Changed since the verified finish save")
        stale = H.ACT_HINT(self.ctx(), "build")
        self.assertIn("restore matching verified artifacts", stale)
        self.assertNotIn("app_lifecycle.py quit", stale)

    def test_stale_plan_edition_project_build_readback_and_finish_are_refused(self):
        for doc, key, bad, expected in (
            (self.build["guided"], "evidence_level", "simulated", "lacks live native evidence"),
            (self.qa, "evidence_level", "simulated", "lacks live native evidence"),
            (self.build["guided"], "plan_subject_sha256", "0" * 64, "different live plan"),
            (self.build["guided"], "plan_sha256", "0" * 64, "different live plan"),
            (self.build["guided"], "timeline_sha256", "", "timeline readback"),
            (self.build, "saved", False, "verified save"),
            (self.build, "readback_problems", ["missing clip"], "clean readback"),
            (self.qa["native_sequence"], "sequence_id", "wrong-sequence-id", "sequence ID"),
            (self.qa, "saved_project_sha256", "0" * 64, "changed since the verified finish save"),
            (self.qa, "file", str(self.root / "elsewhere.mp4"), "sequence ID or edition"),
            (self.qa, "sha256", "0" * 64, "export changed"),
            (self.qa, "true_peak_ok", False, "passing measured loudness and true peak"),
        ):
            with self.subTest(key=key), patch.dict(doc, {key: bad}):
                self.save_receipts()
                self.assertIn(expected, H.precheck(self.ctx(), "build").message)
        self.save_receipts()
        H.jsave(self.paths.report, dict(self.build, resumed=True))
        self.assertIn("different build report", H.precheck(self.ctx(), "build").message)

    def test_accepted_project_or_plan_change_reopens_build_and_stales_approvals(self):
        self.save_receipts()
        with patch.object(H, "lifecycle_to"):
            self.assertEqual(H.act_build(self.ctx()).kind, "done")
        self.assertIsNotNone(H.fingerprint(self.ctx(), "rough-cut"))
        before = H.fingerprint(self.ctx(), "paper-edit")
        for path in (self.paths.project, self.paths.plan, self.paths.export):
            data = path.read_bytes()
            try:
                path.write_bytes(data + b" ")
                self.assertIsNone(H.master_ok(self.ctx())[0])
                self.assertIsNone(H.fingerprint(self.ctx(), "rough-cut"))
                if path == self.paths.plan:
                    self.assertNotEqual(before, H.fingerprint(self.ctx(), "paper-edit"))
            finally:
                path.write_bytes(data)
        self.assertIsNotNone(H.ev_build(self.ctx())[0])

    def test_delivery_refuses_another_project_even_with_an_identical_export(self):
        self.save_receipts()
        with patch.object(H, "lifecycle_to"):
            H.act_build(self.ctx())
        package = self.root / "exports" / "delivery.json"
        alt = self.root / "Another.prproj"
        write(alt, "A different Premiere project")
        H.jsave(package, {"master": H.rel(self.root, self.paths.export), "premiere_project": alt.name})
        with patch.object(D, "check", return_value={"ok": True, "stage": "definitive"}):
            self.assertIn("verified Premiere project", H.ev_delivery(self.ctx())[1])
            self.assertIsNone(H.fingerprint(self.ctx(), "final"))
            H.jsave(package, {"master": H.rel(self.root, self.paths.export), "premiere_project": self.paths.project.name})
            self.assertIsNotNone(H.ev_delivery(self.ctx())[0])
            self.assertIsNotNone(H.fingerprint(self.ctx(), "final"))

    def test_native_receipts_reopen_when_an_optional_source_inventory_changes(self):
        self.assertIsNone(H.brief_check_inputs(self.ctx())[3])
        self.save_receipts()
        self.assertIsNone(H.precheck(self.ctx(), "build"))
        write(self.root / "editing" / "source-inventory.json", '{"sources":[{"src":"shot.mp4"}]}')
        self.assertIn("different live plan", H.precheck(self.ctx(), "build").message)

    def test_same_bytes_in_two_editions_require_the_new_archive_manifest(self):
        import cleanup
        import vault
        new = H.native_paths(self.ctx(), 2)
        write(new.export, self.paths.export.read_text())
        digest = H.sha_file(self.paths.export)
        self.assertEqual(H.sha_file(new.export), digest)
        archived = self.root.parent / "archive" / "Travel" / self.root.name
        manifest = archived / vault.PRODUCTS_SIDECAR / "manifest.json"
        v1 = dict(n=1, master=H.rel(self.root, self.paths.export), sha256=digest, native_subject="1" * 64)
        v2 = dict(n=2, master=H.rel(self.root, new.export), sha256=digest, native_subject="2" * 64)
        entry = dict(kind="film", roles=["master"], sources=[v1["master"]], sha256=digest)
        payload = dict(layout="final-products/1", production=self.root.name, collection="Travel",
                       film=self.root.name, approved_version="v01", entries=[entry])

        def record():
            H.jsave(manifest, payload)
            H.jsave(self.root / cleanup.PRODUCTS_RECORD, {"kind": cleanup.PRODUCTS_RECORD_KIND, "archives": [
                {"location": "local", "destination": str(archived), "manifest_sha256": H.sha_file(manifest),
                 "file_count": 1, "verified_at": "now"}]})

        record()
        with patch.object(H, "master_ok", return_value=(v1, self.paths.export)):
            self.assertIsNotNone(H.ev_archive(self.ctx())[0])
        with patch.object(H, "master_ok", return_value=(v2, new.export)):
            self.assertIn("approved edition v02", H.ev_archive(self.ctx())[1])
            payload["approved_version"] = "v02"
            record()
            self.assertIn("exact current master", H.ev_archive(self.ctx())[1])
            entry["sources"] = [v2["master"]]
            for field, wrong, message in (("production", "Unrelated Film", "another production"),
                                          ("collection", "Other", "different collection")):
                with patch.dict(payload, {field: wrong}):
                    record()
                    self.assertIn(message, H.ev_archive(self.ctx())[1])
            record()
            self.assertIsNotNone(H.ev_archive(self.ctx())[0])
    def test_guided_finish_refuses_changed_paper_or_brief_before_any_connector_call(self):
        import native_finish as finish

        self.paths.export.unlink()
        self.save_receipts()
        self.finish_path.unlink()
        paper = self.root / "editing" / "paper-edit.md"
        brief = self.root / "editing" / "brief.json"
        edits = [(paper, b"# Paper edit\n\nDirector changed the opening."),
                 (brief, json.dumps(dict(H.jload(brief), authentic_audio="required")).encode())]
        real_approval = H.approval_valid
        def approval(ctx, point):
            return real_approval(ctx, point) if point == "paper-edit" else ({"by": "Director"}, None)

        with patch.dict(H.EVIDENCE, {k: lambda _: ("checked", None, "1" * 64)
                                    for k in ("preflight", "discovery", "direction")}), \
                patch.object(H, "approval_valid", side_effect=approval), patch.object(finish, "check_lease"), \
                patch.object(finish.storage, "gate_or_exit"), patch.object(finish.prc, "open_client") as connector:
            H.record_approval(self.root, "paper-edit", "Director", "Approve the original plan")
            args = SimpleNamespace(project=str(self.root), sequence=self.paths.sequence, plan=[str(self.paths.plan)],
                                   expect_project=self.paths.project.name, guided_build_report=str(self.paths.report))
            finish.check_guided_decision(args, self.build["guided"])
            def run_finish():
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    rc = finish.main(["--project", str(self.root), "--expect-project", self.paths.project.name,
                                      "--sequence", self.paths.sequence, "--plan", str(self.paths.plan), "--out",
                                      str(self.paths.export), "--target", "-16.5", "--save", "--retention", "report",
                                      "--guided-build-report", str(self.paths.report)])
                self.assertEqual(rc, 7, stderr.getvalue())
                self.assertIn("guided finish is no longer authorized", stderr.getvalue())

            for changed, contents in edits:
                with self.subTest(path=changed.name):
                    old = changed.read_bytes()
                    changed.write_bytes(contents)
                    run_finish()
                    connector.assert_not_called()
                    changed.write_bytes(old)

            # A director changes the paper edit just after activation. Further requests must stop before export.
            client = connector.return_value.__enter__.return_value
            client.status.return_value = (True, {})
            def fake_call(tool, **kw):
                if tool == "get_project_info":
                    return {"name": self.paths.project.name, "path": str(self.paths.project)}
                if tool == "get_sequences":
                    return [{"name": self.paths.sequence, "id": self.build["guided"]["sequence_id"], "audioTracks": 1}]
                if tool == "set_active_sequence":
                    write(paper, "# Paper edit\n\nDirector changed the opening after activation.")
                    return {}
                self.fail(f"unexpected connector request: {tool}")
            client.call_json.side_effect = fake_call
            with patch.object(finish.prc, "simulated_connector", return_value=False):
                run_finish()
            self.assertEqual(client.call_json.call_args_list[-1].args, ("set_active_sequence",))
            self.assertFalse(self.paths.export.exists())

    def test_operator_command_requires_live_plan_approval(self):
        def evidence(_ctx):
            return "checked", None, "1" * 64

        real_approval = H.approval_valid

        def approval(ctx, point):
            return real_approval(ctx, point) if point == "paper-edit" else ({"by": "Director"}, None)

        args = (self.root, H.ev_plan(self.ctx())[2], self.paths.sequence, str(self.paths.plan),
                str(self.paths.report), self.paths.project.name)
        with patch.dict(H.EVIDENCE, {key: evidence for key in ("preflight", "discovery", "direction")}),                 patch.object(H, "approval_valid", side_effect=approval):
            self.assertEqual(self.snap()["open"]["key"], "plan")
            with self.assertRaisesRegex(ValueError, "not waiting at Build"):
                H.guided_native_build(*args)
            H.record_approval(self.root, "paper-edit", "Director", "The current paper edit and plan are approved")
            self.assertEqual(self.snap()["open"]["key"], "build")
            _, raw, digest = H.guided_native_build(*args)
            self.assertEqual(raw, self.paths.plan.read_bytes())
            self.assertEqual(digest, H.sha_file(self.paths.plan))
            write(self.paths.plan, '{"video": [{"src": "alternate.mp4"}]}')
            with self.assertRaisesRegex(ValueError, "not waiting at Build"):
                H.guided_native_build(*args)

    def test_run_adopts_the_receipt_then_stops_for_rough_cut_approval(self):
        self.save_receipts()

        def evidence(_ctx):
            return "checked", None, "1" * 64

        def approval(_ctx, point):
            return (None, "not yet approved") if point == "rough-cut" else ({"by": "Director"}, None)

        with patch.dict(H.EVIDENCE, {key: evidence for key in ("preflight", "discovery", "direction")}),                 patch.object(H, "approval_valid", side_effect=approval), patch.object(H, "lifecycle_to"),                 patch.object(H, "ensure_lease", return_value=(True, "claimed")), patch.object(H, "record_posthoc"),                 patch.object(H, "begin"), patch.object(H, "run_tool") as run_tool:
            report = H.run(self.root)
        self.assertEqual(report["stopped"], "approval")
        self.assertIn("rough cut", report["message"])
        self.assertFalse(H.review_record(self.ctx()).exists())
        run_tool.assert_not_called()

    def test_native_autopilot_retention_only_reports(self):
        with patch("retention.validate") as validate, patch("retention.checkpoint", return_value={}) as checkpoint,                 patch("native_retention.resolve_mode", return_value="apply"):
            ctx = self.ctx()
            ctx.mode = "autopilot"
            result = H.retention_checkpoint(ctx, {"n": 1}, self.paths.export)
        self.assertEqual(result["mode"], "report")
        self.assertFalse(validate.call_args.kwargs["auto_hold"])
        checkpoint.assert_called_once_with(self.root, False, limit=100)


class LedgerCriteria(Base):
    def test_a_phase_is_recorded_on_its_real_output_not_on_the_hand_offs_own_record(self):
        H.update_state(self.root, lambda d: d.update(backend="kdenlive-mlt"))
        outs = {k: H.ledger_output(self.root, k) for k in H.KEYS}
        self.assertEqual(outs["discovery"], ".film-editor/analysis/catalogue.md")
        self.assertEqual(outs["build"], "exports/Summer Film v01.mp4")
        self.assertEqual(outs["review"], "editing/review-record.json")
        self.assertEqual(outs["delivery"], "exports/delivery.json")
        self.assertEqual(outs["archive"], ".film-editor/final-products.json")
        self.assertFalse([k for k, o in outs.items() if k not in ("preflight", "export-qa") and o.startswith(".film-editor/handoff/evidence")])

    def test_the_build_output_names_the_next_version(self):
        H.update_state(self.root, lambda d: d.update(backend="kdenlive-mlt", versions=[{"n": 1}]))
        self.assertEqual(H.ledger_output(self.root, "build"), "exports/Summer Film v02.mp4")

    def test_a_fablecut_master_may_be_mp4_mov_or_m4v_so_its_build_is_recorded_on_the_builds_own_record(self):
        """FableCut's export can be .mp4, .mov or .m4v: the ledger criterion cannot name the master's suffix in advance."""
        H.update_state(self.root, lambda d: d.update(backend="fablecut"))
        self.assertEqual(H.ledger_output(self.root, "build"), ".film-editor/independent/Summer-Film-v01.json")
        self.assertEqual(H.build_name(self.ctx(), 1), "Summer-Film-v01")


class RunLock(Base):
    """Two `splice.py run` from one harness session are both "yours" to the ledger: the run lock keeps them apart."""

    def holder(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: (proc.kill(), proc.wait()))
        import session
        started = (session.proc(proc.pid) or (None, None))[1]
        write(H.run_lock_path(self.root), json.dumps({"pid": proc.pid, "pid_started": started, "at": "now"}))
        return proc

    def test_a_second_run_is_refused_while_the_first_is_alive(self):
        proc = self.holder()
        ok, why = H.acquire_run(self.root)
        self.assertFalse(ok)
        self.assertIn(f"pid {proc.pid}", why)
        out = H.run(self.root, SimpleNamespace())
        self.assertEqual(out["stopped"], "blocked")
        self.assertIn("another `splice.py run`", out["message"])
        self.assertEqual(json.loads(H.run_lock_path(self.root).read_text())["pid"], proc.pid)    # the holder's lock is untouched

    def test_the_refusal_names_the_holders_command_line_when_its_start_time_is_unknown(self):
        self.holder()
        held = json.loads(H.run_lock_path(self.root).read_text())
        write(H.run_lock_path(self.root), json.dumps(dict(held, pid_started=None, command="python3 splice.py run --project X")))
        ok, why = H.acquire_run(self.root)
        self.assertFalse(ok)
        self.assertIn("start time unknown, command line: python3 splice.py run --project X", why)

    def test_a_killed_runs_lock_is_taken_over_and_released_at_the_end(self):
        proc = self.holder()
        proc.kill()
        proc.wait()
        ok, why = H.acquire_run(self.root)
        self.assertTrue(ok, why)
        self.assertEqual(json.loads(H.run_lock_path(self.root).read_text())["pid"], os.getpid())
        ok, _ = H.acquire_run(self.root)                           # the same process may take its own lock again
        self.assertTrue(ok)
        H.release_run(self.root)
        self.assertFalse(H.run_lock_path(self.root).exists())

    def test_release_never_removes_another_runs_lock(self):
        proc = self.holder()
        H.release_run(self.root)
        self.assertEqual(json.loads(H.run_lock_path(self.root).read_text())["pid"], proc.pid)


class Direction(Base):
    def test_a_style_already_composed_is_never_overwritten(self):
        import creative_styles
        sid = sorted(creative_styles.load_all())[0]
        art = self.root / "editing" / "art-direction.json"
        mine = json.dumps({"style": {"id": sid}, "marker": "the director's own composition"})
        write(art, mine)
        self.brief({"complete": True, "mode": "director", "answers": {
            "what": {"value": "a family trip", "source": "user"}, "story": {"value": "a wander", "source": "user"},
            "people": {"value": "Ana", "source": "user"}, "music": {"value": "none", "source": "user"},
            "platforms": {"value": "YouTube", "source": "user"}}})
        got = H.act_direction(self.ctx())
        self.assertEqual(art.read_text(), mine)
        self.assertTrue((self.root / "editing" / "creative-direction.md").is_file())
        self.assertEqual(H.load_state(self.root)["style"]["id"], sid)
        self.assertIn("existing editing/art-direction.json", H.load_state(self.root)["style"]["source"])
        self.assertIn(got.kind, ("done", "agent"))               # drafted from the director's style, then checked


class QaAndReview(Base):
    def test_early_probe_failures_keep_diagnostics_only_for_the_measured_master(self):
        import verify_export

        no_video = json.dumps({"streams": [{"codec_type": "audio"}], "format": {"duration": "1"}})
        cases = (("probe", (1, "", "damaged header"), False),
                 ("video stream", (0, no_video, ""), False),
                 ("probe", (1, "", "damaged header"), True))
        for index, (check, reply, replaced) in enumerate(cases, 1):
            with self.subTest(check=check, replaced=replaced):
                master = self.root / "exports" / f"Summer Film v{index:02d}.mp4"
                write(master, "synthetic master")
                digest = H.sha_file(master)
                version = {"n": index, "master": H.rel(self.root, master), "sha256": digest,
                           "size": master.stat().st_size, "mtime_ns": master.stat().st_mtime_ns}
                H.update_state(self.root, lambda d: d.update(backend="fablecut", versions=[version]))

                def probe(command):
                    self.assertEqual(command[0], "ffprobe")
                    if replaced:
                        write(master, "replaced during verification")
                    return reply

                def run_verifier(root, script, *args):
                    self.assertEqual(script, "verify_export.py")
                    out = io.StringIO()
                    with patch.object(sys, "argv", [script, *map(str, args)]), patch.object(verify_export, "sh", probe), \
                         contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as stopped:
                        verify_export.main()
                    report = json.loads((args[1] / f"{master.stem}.qa.json").read_text())
                    self.assertEqual(report.get("sha256"), None if replaced else digest)
                    checks = [row["check"] for row in report["results"]]
                    self.assertEqual(checks, [check, "export identity"] if replaced else [check])
                    return stopped.exception.code, out.getvalue(), ""

                ctx = self.ctx()
                qa = H.qa_path(ctx, master)
                with patch.object(H, "run_tool", run_verifier):
                    act = H.act_export_qa(ctx)
                self.assertEqual(act.kind, "blocked")
                self.assertIsNone(H.ev_export_qa(ctx)[0])
                if replaced:
                    self.assertFalse(qa.exists())
                    self.assertFalse(qa.with_suffix(".md").exists())
                else:
                    self.assertEqual(json.loads(qa.read_text())["sha256"], digest)
                    self.assertIn(f"FAIL: {check}", qa.with_suffix(".md").read_text())

    def test_failed_verifier_cannot_relabel_an_old_pass_as_current(self):
        master = self.root / "exports" / "Summer Film v01.mp4"
        write(master, "new synthetic master")
        digest = H.sha_file(master)
        v = {"n": 1, "master": "exports/Summer Film v01.mp4", "sha256": digest, "size": master.stat().st_size,
             "mtime_ns": master.stat().st_mtime_ns}
        H.update_state(self.root, lambda d: d.update(backend="fablecut", versions=[v]))
        qa = H.qa_path(self.ctx(), master)
        old = json.dumps({"sha256": "a" * 64, "verdict": "PASS", "results": [{"check": "decode", "level": "PASS"}]})
        write(qa, old)

        def fake(root, script, *args, **kw):
            self.assertEqual(script, "verify_export.py")
            return 1, "", "missing dependency: ffprobe"

        real = H.run_tool
        H.run_tool = fake
        self.addCleanup(setattr, H, "run_tool", real)
        self.assertEqual(H.act_export_qa(self.ctx()).kind, "blocked")
        self.assertEqual(qa.read_text(), old)
        self.assertIsNone(H.ev_export_qa(self.ctx())[0])
        for rows in ([], [{"check": "resolution", "level": "PASS"}]):
            with self.subTest(rows=rows):
                write(qa, json.dumps({"sha256": digest, "verdict": "PASS", "results": rows}))
                self.assertIsNone(H.ev_export_qa(self.ctx())[0])

    def test_audio_qa_findings_are_advisory_and_a_verify_export_failure_still_blocks(self):
        master = self.root / "exports" / "Summer Film v01.mp4"
        write(master, "synthetic master")
        v = {"n": 1, "master": "exports/Summer Film v01.mp4", "sha256": H.sha_file(master), "size": master.stat().st_size,
             "mtime_ns": master.stat().st_mtime_ns}
        H.update_state(self.root, lambda d: d.update(backend="fablecut", versions=[v]))
        qa = self.root / "exports" / "qa" / "Summer Film v01.qa.json"
        results = {"check": "decode", "level": "PASS"}
        measured_sha = v["sha256"]

        def fake(root, script, *args, **kw):
            if script == "verify_export.py":
                self.assertEqual(args[0], master)
                self.assertEqual(args[1].parent, qa.parent)
                self.assertNotEqual(args[1], qa.parent)
                self.assertEqual(args[2:8], ("--platform", "youtube", "--edition-format", "Guided master", "--edition-version", 1))
                failed = results["level"] == "FAIL"
                write(args[1] / qa.name, json.dumps({"sha256": measured_sha, "verdict": "FAIL" if failed else "PASS",
                                                     "results": [results],
                                                     "edition": {"format": "Guided master", "version": "v01"}}))
                write(args[1] / "Summer Film v01.qa.md", "synthetic QA notes")
                return int(failed), "", ""
            return 3, "", "loudness out of range for the platform"          # audio_qa.py

        H.update_state(self.root, lambda d: None)
        real, real_ret = H.run_tool, H.retention_checkpoint
        H.run_tool, H.retention_checkpoint = fake, lambda *a, **k: {"mode": "report"}
        self.addCleanup(lambda: (setattr(H, "run_tool", real), setattr(H, "retention_checkpoint", real_ret)))
        write(self.root / "editing" / "production.json", json.dumps({"rate": {"numerator": 25, "denominator": 1},
                                                                    "clips": [{"start_frame": 0, "duration_frames": 25}],
                                                                    "width": 160, "height": 90}))
        got = H.act_export_qa(self.ctx())
        self.assertEqual(got.kind, "done", got.message)
        self.assertEqual(got.facts["audio_qa"]["exit"], 3)
        self.assertIn("advisory", got.message)
        self.assertEqual(qa.with_suffix(".md").read_text(), "synthetic QA notes")
        self.assertNotIn("edition", json.loads(qa.read_text()))
        self.assertEqual(H.ev_export_qa(self.ctx())[2], measured_sha)
        results["level"] = "FAIL"                                              # the technical gate is unchanged
        self.assertEqual(H.act_export_qa(self.ctx()).kind, "blocked")
        self.assertIsNone(H.ev_export_qa(self.ctx())[0])
        failed_report = qa.read_bytes()
        results["level"], measured_sha = "PASS", "b" * 64
        self.assertEqual(H.act_export_qa(self.ctx()).kind, "blocked")
        self.assertEqual(qa.read_bytes(), failed_report)

    def test_a_review_of_an_older_master_is_kept_never_overwritten(self):
        master = self.root / "exports" / "Summer Film v02.mp4"
        write(master, "two")
        v = {"n": 2, "master": "exports/Summer Film v02.mp4", "sha256": H.sha_file(master), "size": master.stat().st_size,
             "mtime_ns": master.stat().st_mtime_ns}
        H.update_state(self.root, lambda d: d.update(backend="fablecut", versions=[v]))
        rec = self.root / "editing" / "review-record.json"
        hist = self.root / "editing" / "review-history"
        real = H.lifecycle_to
        H.lifecycle_to = lambda *a, **k: None
        self.addCleanup(lambda: setattr(H, "lifecycle_to", real))
        seen = []
        for round_ in (1, 2):                                   # two stale records for the same old master, in one second
            write(rec, json.dumps({"export_sha256": "a" * 64, "round": round_}))
            H.act_review(self.ctx())
            seen.append(sorted(p.name for p in hist.iterdir()))
            self.assertEqual(json.loads(rec.read_text()).get("export_sha256"), H.sha_file(master))   # a fresh record for v02
        self.assertEqual(len(seen[1]), 2, seen)
        self.assertEqual(sorted(json.loads(p.read_text())["round"] for p in hist.iterdir()), [1, 2])


class ModeDowngrade(Base):
    """`answer mode autopilot` mid-production must not silently drop the director's stops."""

    def test_the_strictest_mode_kept_until_the_director_approves_the_lower_one(self):
        H.update_state(self.root, lambda d: d.update(strictest_mode="director"))
        self.brief({"complete": True, "mode": "autopilot", "answers": {"story": {"value": "x", "source": "user"}}})
        ctx = self.ctx()
        self.assertEqual((ctx.mode, ctx.mode_held), ("director", "autopilot"))
        self.assertEqual(set(H.points_of(ctx.mode)), {"direction", "build", "delivery"})        # direction and rough cut still stop
        H.record_approval(self.root, "brief", "Director", "synthetic: yes, go to autopilot")
        ctx = self.ctx()
        self.assertEqual((ctx.mode, ctx.mode_held), ("autopilot", None))
        self.brief({"complete": True, "mode": "autopilot", "answers": {"story": {"value": "changed", "source": "user"}}})
        self.assertEqual(self.ctx().mode, "director", "an approval of an older brief does not carry over to a changed one")

    def test_a_stricter_mode_applies_at_once(self):
        H.update_state(self.root, lambda d: d.update(strictest_mode="director"))
        self.brief({"complete": True, "mode": "expert", "answers": {}})
        self.assertEqual((self.ctx().mode, self.ctx().mode_held), ("expert", None))

    def test_retention_applies_only_in_the_applied_mode(self):
        """A mode held at director keeps retention in report even when the brief now says autopilot."""
        import native_retention
        H.update_state(self.root, lambda d: d.update(strictest_mode="director"))
        self.brief({"complete": True, "mode": "autopilot", "answers": {}})
        self.assertEqual(native_retention.resolve_mode(self.root, "auto"), "apply")           # the raw brief says apply
        recorded, validations = [], []
        import retention
        orig_cp, orig_val = retention.checkpoint, retention.validate
        retention.validate = lambda *a, **k: validations.append(k["auto_hold"])
        retention.checkpoint = lambda root, apply, limit=100, only=None: recorded.append(apply) or {"candidates": 0, "held": 0}
        self.addCleanup(lambda: (setattr(retention, "checkpoint", orig_cp), setattr(retention, "validate", orig_val)))
        rec = H.retention_checkpoint(self.ctx(), {"n": 1}, self.root / "m.mp4")
        self.assertEqual((rec["mode"], recorded), ("report", [False]))
        H.update_state(self.root, lambda d: d.update(strictest_mode="autopilot", backend="kdenlive-mlt"))
        rec = H.retention_checkpoint(self.ctx(), {"n": 2}, self.root / "m.mp4")
        self.assertEqual((rec["requested_mode"], rec["mode"], recorded), ("apply", "report", [False, False]))
        self.assertIn("requires verified project dependencies", rec["blockers"][0])
        self.assertEqual(validations, [False, False])


class ArchiveCheck(Base):
    """status, resume and run read the archive's manifest, not every archived file; only the archive phase re-hashes it."""

    def setUp(self):
        super().setUp()
        import vault
        self.vault = vault
        master = self.root / "exports" / "Summer Film v01.mp4"
        write(master, "the master")
        self.v = {"n": 1, "master": "exports/Summer Film v01.mp4", "sha256": H.sha_file(master), "size": master.stat().st_size,
                  "mtime_ns": master.stat().st_mtime_ns}
        H.update_state(self.root, lambda d: d.update(backend="fablecut", versions=[self.v]))
        self.folder = self.root.parent / "archive" / "Summer Film"
        self.manifest = self.folder / vault.PRODUCTS_SIDECAR / "manifest.json"
        write(self.manifest, json.dumps({"entries": [{"path": "Summer Film v01.mp4", "sha256": self.v["sha256"]}]}))
        write(self.root / ".film-editor" / "final-products.json", json.dumps({"kind": __import__("cleanup").PRODUCTS_RECORD_KIND, "archives": [{
            "location": "local", "destination": str(self.folder), "manifest_sha256": vault.sha256(self.manifest),
            "file_count": 1, "total_bytes": 10, "verified_at": "now"}]}))

    def test_the_cheap_check_reads_the_manifest_and_never_walks_the_archive(self):
        calls = []
        real = self.vault.verify_products
        self.vault.verify_products = lambda *a, **k: calls.append(a) or real(*a, **k)
        self.addCleanup(lambda: setattr(self.vault, "verify_products", real))
        label, note, subject = H.ev_archive(self.ctx())
        self.assertIn("manifest matches", label)
        self.assertNotIn("re-verified", label)
        self.assertEqual(calls, [], "status-time evidence must not re-hash the archive")
        self.assertEqual(subject, self.vault.sha256(self.manifest))

    def test_a_changed_manifest_or_a_missing_master_entry_is_caught_without_a_full_walk(self):
        write(self.manifest, json.dumps({"entries": [{"path": "x", "sha256": "0" * 64}]}))
        label, note, _ = H.ev_archive(self.ctx())
        self.assertIsNone(label)
        self.assertIn("not the one recorded", note)

    def test_the_archive_phase_does_the_full_verification(self):
        label, note, _ = H.ev_archive(self.ctx(), full=True)        # the folder lacks the master file itself: the walk catches it
        self.assertIsNone(label)
        self.assertIn("no longer verifies", note)


class FirstAssembly(Base):
    def test_the_first_assembly_keeps_the_exact_source_rate(self):
        """29.97 stays 30000/1001; it is never rounded to 30/1, which would retime every clip."""
        import production_model as pm
        (self.root / "footage").mkdir()
        files = []
        for name in ("a.mp4", "b.mp4"):
            write(self.root / "footage" / name, "x" * 50)
            files.append({"file": name, "probe": {"duration": 3.0, "fps": 29.97, "avg_frame_rate": "30000/1001",
                                                  "r_frame_rate": "30000/1001", "display_size": [160, 90]}})
        write(self.root / ".film-editor" / "analysis" / "catalogue.json", json.dumps({"clips": files}))
        self.brief({"complete": True, "mode": "director", "answers": {}, "discovered": {"folders": [
            {"path": "footage", "videos": 2}]}})
        doc = H.first_assembly(self.ctx())
        self.assertEqual(doc["rate"], {"numerator": 30000, "denominator": 1001})
        res = pm.check(doc)
        self.assertEqual(res["errors"], [], res["errors"])
        self.assertEqual([c["duration_frames"] for c in doc["clips"]], [89, 89])      # int(3.0 s * 29.97)

    def test_a_mixed_rate_production_takes_the_most_common_exact_rate(self):
        from fractions import Fraction
        self.assertEqual(H.exact_rate({"avg_frame_rate": "25/1"}), Fraction(25))
        self.assertEqual(H.exact_rate({"avg_frame_rate": "0/0", "r_frame_rate": "24000/1001"}), Fraction(24000, 1001))
        self.assertIsNone(H.exact_rate({}))


class PlanCheck(Base):
    def test_a_refused_production_names_the_reason_and_the_alternatives(self):
        report = {"ok": False, "refused": [{"key": "c2", "reason": "the range sits between two source pictures",
                                            "alternatives": ["round to the earlier picture", "round to the later picture"],
                                            "evidence": {}}]}
        msg = H.plan_refusal_message(SimpleNamespace(backend="kdenlive-mlt"), report)
        self.assertIn("c2: the range sits between two source pictures", msg)
        self.assertIn("alternatives: round to the earlier picture; round to the later picture", msg)
        self.assertIn("--conform-spec", msg)

    def test_the_run_decides_by_outcome_and_the_status_is_only_the_capped_claim(self):
        """After #72 `status` is the vocabulary word capped by the backend's capability record; `outcome` is what the run did."""
        capped = {"outcome": "render-validated", "status": "implemented", "ok": True, "backend": "kdenlive-mlt"}
        self.assertEqual(H.outcome_of(capped), "render-validated")
        self.assertIn("capped by the backend's capability record", H.capped_note(capped))
        self.assertIn("implemented", H.capped_note(capped))
        full = {"outcome": "render-validated", "status": "render-validated", "ok": True}
        self.assertIsNone(H.capped_note(full))
        self.assertEqual(H.outcome_of({"status": "render-validated"}), "render-validated")      # a record from before the split
        self.assertIsNone(H.capped_note({"status": "render-validated"}))
        # a capped claim is not blamed on unverified boundaries, and an unverified outcome is
        self.assertNotIn("unverified", H.not_validated_note({"outcome": "failed", "status": "implemented", "ok": False}))
        both = {"outcome": "synthetic-tested", "status": "synthetic-tested", "ok": True, "render": {"conform_check": {
            "unverified_count": 2, "unverified": [{"clip": "c1", "what": "audio offset"}]}}}
        self.assertIn("2 boundary(ies) unverified", H.not_validated_note(both))
        self.assertIn("synthetic-tested", H.unverified_message(both, "Film-v01"))
        self.assertIn("no unverified boundary is recorded", H.unverified_message({"outcome": "synthetic-tested"}, "Film-v01"))

    def test_a_capped_but_render_validated_build_is_a_master_and_says_why_the_claim_is_lower(self):
        master = self.root / "exports" / "Summer Film v01.mp4"
        write(master, "synthetic master")
        prod = self.root / "editing" / "production.json"
        write(prod, "{}")
        result = self.root / "result.json"
        write(result, json.dumps({"outcome": "render-validated", "status": "implemented", "ok": True, "backend": "kdenlive-mlt"}))
        v = {"n": 1, "master": "exports/Summer Film v01.mp4", "sha256": H.sha_file(master), "size": master.stat().st_size,
             "mtime_ns": master.stat().st_mtime_ns, "production_sha256": H.sha_file(prod), "result": str(result)}
        H.update_state(self.root, lambda d: d.update(backend="kdenlive-mlt", versions=[v]))
        label, note, subject = H.ev_build(self.ctx())
        self.assertIn("render-validated", label)
        self.assertIn("capped by the backend's capability record", label)
        self.assertEqual(subject, v["sha256"])
        write(result, json.dumps({"outcome": "synthetic-tested", "status": "synthetic-tested", "ok": True}))
        label, note, _ = H.ev_build(self.ctx())
        self.assertIsNone(label)
        self.assertIn("outcome is synthetic-tested", note)

    def test_an_unverified_build_is_reported_with_its_count(self):
        result = {"render": {"conform_check": {"unverified_count": 3, "unverified": [
            {"clip": "c1", "what": "audio offset"}, {"clip": "c2", "what": "first picture"}, {"clip": "c2", "what": "audio offset"}]}}}
        self.assertEqual(H.unverified_note(result)[0], 3)
        msg = H.unverified_message(result, "Film-v01")
        self.assertIn("synthetic-tested", msg)
        self.assertIn("3 boundary(ies)", msg)
        self.assertIn("c1: audio offset", msg)
        self.assertEqual(H.unverified_note({}), (0, []))


class Approvals(Base):
    def direction(self, text="a look"):
        write(self.root / "editing" / "creative-direction.md", text)
        write(self.root / "editing" / "art-direction.json", "{}")

    def test_an_approval_covers_exactly_the_artifact_it_was_given_on(self):
        self.direction()
        with self.assertRaises(SystemExit) as nothing:
            H.record_approval(self.root, "rough-cut", "Director", "synthetic: too early")
        self.assertIn("nothing to approve", str(nothing.exception))
        H.record_approval(self.root, "direction", "Director", "synthetic: I like it")
        self.assertIsNotNone(H.approval_valid(self.ctx(), "direction")[0])
        self.direction("a different look")
        ok, why = H.approval_valid(self.ctx(), "direction")
        self.assertIsNone(ok)
        self.assertIn("changed since it was approved", why)

    def test_confirm_binds_the_approval_to_what_the_director_was_shown(self):
        self.direction()
        fp = H.fingerprint(self.ctx(), "direction")
        self.assertEqual(len(fp), 12)
        self.assertIn(fp, H.next_action(H.snapshot(self.root), self.root) + fp)
        self.direction("another look, written after the director looked")
        with self.assertRaises(SystemExit) as e:
            H.record_approval(self.root, "direction", "Director", "synthetic: I like it", confirm=fp)
        self.assertIn("no longer the artifact you were shown", str(e.exception))
        self.assertEqual(H.load_approvals(self.root)["approvals"], [])
        H.record_approval(self.root, "direction", "Director", "synthetic: I like it", confirm=H.fingerprint(self.ctx(), "direction"))
        self.assertEqual(len(H.load_approvals(self.root)["approvals"]), 1)

    def test_confirm_must_be_the_whole_fingerprint(self):
        self.direction()
        fp = H.fingerprint(self.ctx(), "direction")
        for bad in (" ", "", fp[0], fp[:6], fp[:11], fp + "0", "g" * 12, "not-a-print!"):
            with self.assertRaises(SystemExit) as e:
                H.record_approval(self.root, "direction", "Director", "synthetic: I like it", confirm=bad)
            self.assertIn("12-character fingerprint", str(e.exception), repr(bad))
        self.assertEqual(H.load_approvals(self.root)["approvals"], [])
        H.record_approval(self.root, "direction", "Director", "synthetic: I like it", confirm=fp.upper())   # case does not matter
        self.assertEqual(len(H.load_approvals(self.root)["approvals"]), 1)

    def test_an_approval_needs_a_name_and_the_directors_words(self):
        self.direction()
        for by, basis in (("", "synthetic: words here"), ("Director", "ok")):
            with self.assertRaises(SystemExit):
                H.record_approval(self.root, "direction", by, basis)
        with self.assertRaises(SystemExit) as bad:
            H.record_approval(self.root, "no-such-point", "Director", "synthetic: words here")
        self.assertIn("unknown approval point", str(bad.exception))

    def test_the_rough_cut_approval_survives_later_versions_of_the_same_production(self):
        m1 = self.root / "exports" / "a v01.mp4"
        write(m1, "one")
        v1 = {"n": 1, "master": "exports/a v01.mp4", "sha256": H.sha_file(m1), "size": m1.stat().st_size,
              "mtime_ns": m1.stat().st_mtime_ns}
        H.update_state(self.root, lambda d: d.update(versions=[v1]))
        H.record_approval(self.root, "rough-cut", "Director", "synthetic: the rough cut works")
        m2 = self.root / "exports" / "a v02.mp4"
        write(m2, "two")
        v2 = {"n": 2, "master": "exports/a v02.mp4", "sha256": H.sha_file(m2), "size": m2.stat().st_size,
              "mtime_ns": m2.stat().st_mtime_ns}
        H.update_state(self.root, lambda d: d["versions"].append(v2))
        self.assertIsNotNone(H.approval_valid(self.ctx(), "rough-cut")[0])        # not asked again for the fine cut
        H.update_state(self.root, lambda d: d.update(versions=[v2]))               # an approval of a master that is not ours
        self.assertIsNone(H.approval_valid(self.ctx(), "rough-cut")[0])

    def test_the_final_film_approval_is_bound_to_the_master_and_the_delivery_package(self):
        master = self.root / "exports" / "a v01.mp4"
        write(master, "one")
        v = {"n": 1, "master": "exports/a v01.mp4", "sha256": H.sha_file(master), "size": master.stat().st_size,
             "mtime_ns": master.stat().st_mtime_ns}
        H.update_state(self.root, lambda d: d.update(versions=[v]))
        write(self.root / "exports" / "delivery.json", "{}")
        H.record_approval(self.root, "final", "Director", "synthetic: this is the film")
        self.assertIsNotNone(H.approval_valid(self.ctx(), "final")[0])
        write(self.root / "exports" / "delivery.json", '{"changed": true}')
        self.assertIsNone(H.approval_valid(self.ctx(), "final")[0])

    def test_the_final_approval_covers_every_file_the_package_names(self):
        """After `approve final` a rewritten credits file, title or platform export makes the approval stale."""
        master = self.root / "exports" / "a v01.mp4"
        write(master, "one")
        v = {"n": 1, "master": "exports/a v01.mp4", "sha256": H.sha_file(master), "size": master.stat().st_size,
             "mtime_ns": master.stat().st_mtime_ns}
        H.update_state(self.root, lambda d: d.update(versions=[v]))
        for rel_path in ("exports/publication/credits.md", "exports/publication/title.txt", "exports/a YT.mp4",
                         "exports/thumbnails/A.jpg", "exports/qa/a v01.qa.json", "editing/review-record.json",
                         "timeline.kdenlive"):
            write(self.root / rel_path, "original " + rel_path)
        write(self.root / "exports" / "thumbnails" / "A.jpg.json", "{}")
        write(self.root / "exports" / "delivery.json", json.dumps({
            "master": "exports/a v01.mp4", "exports": [{"platform": "youtube", "file": "exports/a YT.mp4",
                                                        "qa": "exports/qa/a v01.qa.json"}],
            "youtube_thumbnail": {"file": "exports/thumbnails/A.jpg", "options": ["exports/thumbnails/A.jpg"]},
            "metadata": {"title": "exports/publication/title.txt", "credits": "exports/publication/credits.md"},
            "editable_project": "timeline.kdenlive", "creative_review": {"record": "editing/review-record.json"}}))
        H.record_approval(self.root, "final", "Director", "synthetic: this is the film")
        H.record_approval(self.root, "platform-versions", "Director", "synthetic: the versions are right")
        names = H.package_files(self.root)
        for rel_path in ("exports/publication/credits.md", "exports/thumbnails/A.jpg.json", "exports/a YT.mp4",
                         "exports/qa/a v01.qa.json", "editing/review-record.json", "timeline.kdenlive"):
            self.assertIn(rel_path, names)
        for rel_path in ("exports/publication/credits.md", "exports/publication/title.txt", "exports/a YT.mp4",
                         "exports/thumbnails/A.jpg.json", "editing/review-record.json"):
            f = self.root / rel_path
            keep = f.read_bytes()
            self.assertIsNotNone(H.approval_valid(self.ctx(), "final")[0], rel_path)
            f.write_bytes(keep + b" rewritten")
            self.assertIsNone(H.approval_valid(self.ctx(), "final")[0], rel_path)
            self.assertIsNone(H.approval_valid(self.ctx(), "platform-versions")[0], rel_path)
            f.write_bytes(keep)
            self.assertIsNotNone(H.approval_valid(self.ctx(), "final")[0], rel_path)


class Modes(unittest.TestCase):
    def test_modes_change_the_approval_points_only(self):
        points = {m: {p for ps in H.points_of(m).values() for p in ps} for m in splice.APPROVALS}
        self.assertEqual(points["autopilot"], {"final"})
        self.assertEqual(points["director"], {"direction", "rough-cut", "final"})
        self.assertLess(points["autopilot"], points["director"])
        self.assertLess(points["director"], points["expert"])
        self.assertEqual(points["expert"], set(H.POINT_IDS))
        for m in points:
            self.assertIn("final", points[m], "no mode skips the director's approval of the final film")

    def test_every_chain_phase_is_dispatched_by_the_existing_router_not_the_directors_choice(self):
        import orchestrate_plan as op
        for key, kind in H.KIND_OF.items():
            self.assertIn(kind, {"mechanical", "research", "implement", "review", "test", "docs"}, key)
        self.assertEqual(set(H.KIND_OF), set(H.KEYS))
        self.assertTrue(hasattr(op, "dispatch") and hasattr(op, "begin_phase"))

    def test_the_safety_gates_are_the_same_in_every_mode(self):
        self.assertEqual(len(splice.SAFETY_GATES), 8)
        self.assertIn("nothing is deleted without an approved plan", splice.SAFETY_GATES)


class Prechecks(Base):
    def test_no_editor_is_chosen_silently(self):
        pre = H.precheck(self.ctx(), "preflight")
        self.assertEqual(pre.kind, "decision")
        self.assertIn("--backend", pre.message)
        self.assertIsNone(H.precheck(self.ctx(backend="kdenlive-mlt"), "preflight"))

    def test_the_archive_needs_a_folder_the_director_named_and_never_a_drive(self):
        pre = H.precheck(self.ctx(), "archive")
        self.assertEqual(pre.kind, "decision")
        self.assertIn("--archive-to DIR", pre.message)
        self.assertNotIn("/Volumes", pre.message)
        self.assertNotIn("VAULT", pre.message.upper())
        self.assertIsNone(H.precheck(self.ctx(archive_to="/somewhere"), "archive"))

    def test_revise_comes_after_a_build_and_its_review(self):
        with self.assertRaises(SystemExit) as e:
            H.revise(self.root, True, None, "Director", "synthetic: nothing more")
        self.assertIn("no current master", str(e.exception))


class RetentionSurface(Base):
    def test_status_shows_the_last_file_retention_checkpoint(self):
        self.assertIsNone(splice.files_retention_of(self.root))
        write(self.root / ".film-editor" / "retention" / "files-last.json", json.dumps({
            "at": "2026-12-07T10:00:00+01:00", "trigger": "export-qa", "version": 2, "mode": "report", "candidates": 3,
            "held": 0, "blockers": ["no Premiere project found in the production: its references are unknown"]}))
        ret = splice.retention_of(self.root)
        self.assertEqual((ret["files_last"]["trigger"], ret["files_last"]["version"]), ("export-qa", 2))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            splice.main(["status", "--project", str(self.root)])
        self.assertIn("file retention (last checkpoint: export-qa v2", out.getvalue())
        self.assertIn("kept everything: no Premiere project found", out.getvalue())

    def test_retention_applies_at_an_autopilot_checkpoint_and_reports_otherwise(self):
        import native_retention
        self.brief({"complete": True, "mode": "autopilot"})
        self.assertEqual(native_retention.resolve_mode(self.root, "auto"), "apply")
        for mode in ("director", "expert"):
            self.brief({"complete": True, "mode": mode})
            self.assertEqual(native_retention.resolve_mode(self.root, "auto"), "report", mode)

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is needed")
    def test_the_checkpoint_records_what_it_did_and_keeps_what_it_cannot_trace(self):
        """Independent route: no Premiere project to prove the superseded edition unreferenced, so #67's guard keeps
        everything, says so, and the record shows it (never a silent no-op, never a deletion)."""
        (self.root / "exports").mkdir(exist_ok=True)
        for n, hz in ((1, 300), (2, 400)):
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                            "testsrc2=size=64x48:rate=10:duration=1", "-f", "lavfi", "-i", f"sine=frequency={hz}:duration=1",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                            str(self.root / "exports" / f"Film v{n:02d}.mp4")], check=True)
        for n in (1, 2):
            rec = H.retention_checkpoint(SimpleNamespace(root=self.root), {"n": n}, self.root / "exports" / f"Film v{n:02d}.mp4")
            self.assertEqual((rec["trigger"], rec["version"]), ("export-qa", n))
        saved = json.loads((self.root / ".film-editor" / "retention" / "files-last.json").read_text())
        self.assertEqual(saved["version"], 2)
        self.assertEqual(saved["held"], 0)
        self.assertTrue(saved["blockers"])
        self.assertEqual(sorted(p.name for p in (self.root / "exports").iterdir()), ["Film v01.mp4", "Film v02.mp4"])


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is needed")
class IndependentRetentionProof(Base):
    """Guided independent retention (#63 item 04, #67): the media inventory of every guided edition's editable project,
    its build receipt, the production's sources and the delivery package are proven out of the hold before Autopilot
    may apply it, and the hold is bound to the proven candidates by path and digest."""
    mode = "autopilot"

    def setUp(self):
        super().setUp()
        import retention
        self.retention = retention
        old = os.path.getmtime(self.root) - 3 * 3600
        footage = self.root / "footage" / "harbour.mp4"
        footage.parent.mkdir(parents=True)
        self.ffmpeg(footage, "red")
        os.utime(footage, (old, old))
        doc = {"schema": 1, "kind": "film-editor/versions", "films": {"*": {"versions": {}}}}
        production = self.root / "editing" / "production.json"
        write(production, json.dumps({"clips": [{"src": "footage/harbour.mp4"}]}))
        versions = []
        for n in range(1, 5):
            master = self.root / "exports" / f"Summer Film v{n:02d}.mp4"
            master.parent.mkdir(exist_ok=True)
            self.ffmpeg(master, ("gray", "blue", "green", "white")[n - 1])
            os.utime(master, (old, old))
            doc["films"]["*"]["versions"][f"v{n:02d}"] = {"artifacts": [H.rel(self.root, master)]}
            build = self.root / ".film-editor" / "independent" / "artifacts" / f"v{n:02d}"   # where independent_build puts it
            project = build / "timeline.kdenlive"
            write(project, f'<mlt><chain id="c"><property name="resource">{footage}</property></chain></mlt>')
            receipt = build / "result.json"
            write(receipt, json.dumps({"status": "render-validated", "stage": {"artifacts": [str(project)]}}))
            write(self.root / ".film-editor" / "independent" / f"Summer_Film_v{n:02d}.json", json.dumps({"result": str(receipt)}))
            versions.append({"n": n, "master": H.rel(self.root, master), "sha256": H.sha_file(master),
                             "production_sha256": H.sha_file(production), "size": master.stat().st_size,
                             "mtime_ns": master.stat().st_mtime_ns, "editable_project": str(project),
                             "result": str(receipt), "backend": "kdenlive-mlt"})
        write(self.root / ".film-editor" / "versions.json", json.dumps(doc))
        H.update_state(self.root, lambda d: d.update(backend="kdenlive-mlt", versions=versions))
        for n in (3, 4):
            retention.validate(self.root, "*", f"v{n:02d}", self.root / "exports" / f"Summer Film v{n:02d}.mp4", "tester",
                               auto_hold=False)
        self.versions = versions

    def ffmpeg(self, path, colour):
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={colour}:s=64x48:d=1",
                        str(path)], check=True)

    def test_a_proven_production_holds_only_superseded_renders_and_restores_them(self):
        proof = H.independent_retention_proof(self.ctx())
        self.assertTrue(proof["ok"], proof["blockers"])
        self.assertEqual(sorted(proof["candidates"]), ["exports/Summer Film v01.mp4", "exports/Summer Film v02.mp4"])
        rec = H.retention_checkpoint(self.ctx(), {"n": 4}, self.root / "exports" / "Summer Film v04.mp4")
        self.assertEqual((rec["requested_mode"], rec["mode"], rec["held"]), ("apply", "apply", 2), rec)
        self.assertTrue(rec["dependency_proof"]["ok"])
        self.assertFalse((self.root / "exports" / "Summer Film v01.mp4").exists())
        for v in self.versions:                                  # every edition stays editable
            self.assertTrue(Path(v["editable_project"]).is_file() and Path(v["result"]).is_file())
        self.assertTrue((self.root / "footage" / "harbour.mp4").is_file())
        self.assertTrue((self.root / "exports" / "Summer Film v04.mp4").is_file())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            splice.main(["status", "--project", str(self.root)])
        self.assertIn("independent dependencies verified", out.getvalue())
        self.retention.SP.restore_held(self.root)
        self.assertTrue((self.root / "exports" / "Summer Film v01.mp4").is_file())

    def test_director_mode_reports_the_proof_and_holds_nothing(self):
        self.brief({"complete": True, "mode": "director", "answers": {"story": {"value": "x", "source": "director"}}})
        rec = H.retention_checkpoint(self.ctx(), {"n": 4}, self.root / "exports" / "Summer Film v04.mp4")
        self.assertEqual((rec["requested_mode"], rec["mode"], rec["held"], rec["candidates"]), ("report", "report", 0, 2))
        self.assertTrue(rec["dependency_proof"]["ok"])
        self.assertTrue((self.root / "exports" / "Summer Film v01.mp4").is_file())

    def assert_refused(self, expected):
        proof = H.independent_retention_proof(self.ctx())
        self.assertFalse(proof["ok"])
        self.assertEqual(proof["candidates"], {})
        self.assertTrue(any(expected in b for b in proof["blockers"]), proof["blockers"])
        rec = H.retention_checkpoint(self.ctx(), {"n": 4}, self.root / "exports" / "Summer Film v04.mp4")
        self.assertEqual((rec["requested_mode"], rec["mode"], rec["held"]), ("apply", "report", 0))
        self.assertIn("independent retention requires verified project dependencies", rec["blockers"][0])
        self.assertTrue((self.root / "exports" / "Summer Film v01.mp4").is_file())

    def test_a_missing_build_receipt_refuses(self):
        Path(self.versions[0]["result"]).unlink()
        self.assert_refused("v01 build receipt is missing")

    def test_an_unreadable_editable_project_refuses(self):
        write(Path(self.versions[1]["editable_project"]), "<mlt><chain>")
        self.assert_refused("v02 editable project cannot be inventoried")

    def test_an_edition_without_an_editable_project_refuses(self):
        H.update_state(self.root, lambda d: d["versions"][0].pop("editable_project"))
        write(Path(self.versions[0]["result"]), json.dumps({"status": "render-validated", "stage": {"artifacts": []}}))
        self.assert_refused("v01 has no editable project on record")

    def test_missing_referenced_media_refuses(self):
        write(Path(self.versions[2]["editable_project"]),
              f'<mlt><chain id="c"><property name="resource">{self.root / "footage" / "gone.mp4"}</property></chain></mlt>')
        self.assert_refused("v03 editable project references 1 missing file(s)")

    def test_an_unreadable_hold_manifest_refuses(self):
        write(self.root / self.retention.SP.HOLDING / "manifest.json", "{not json")
        self.assert_refused("restore is unproven")

    def test_a_candidate_that_an_edition_relies_on_refuses(self):
        rep = self.retention.SP.retention_report(self.root)
        for path, why in ((self.versions[0]["result"], "v01 build receipt"),
                          (self.versions[0]["editable_project"], "v01 editable project"),
                          ("footage/harbour.mp4", "editable source"),
                          (self.versions[3]["master"], "v04 kept edition")):
            with self.subTest(path=path):
                rel_path = os.path.relpath(path, self.root) if os.path.isabs(path) else path
                fake = dict(rep, candidates=[{"path": rel_path, "sha256": "0" * 64}])
                with patch("storage_plan.retention_report", return_value=fake):
                    proof = H.independent_retention_proof(self.ctx())
                self.assertFalse(proof["ok"])
                self.assertTrue(any(why in b for b in proof["blockers"]), proof["blockers"])

    def test_a_delivery_reference_is_never_a_proven_candidate(self):
        write(self.root / "exports" / "delivery.json", json.dumps({"master": "exports/Summer Film v04.mp4",
                                                                  "extras": ["exports/Summer Film v01.mp4"]}))
        rep = self.retention.SP.retention_report(self.root)
        fake = dict(rep, candidates=[{"path": "exports/Summer Film v01.mp4", "sha256": "0" * 64}])
        with patch("storage_plan.retention_report", return_value=fake):
            proof = H.independent_retention_proof(self.ctx())
        self.assertFalse(proof["ok"])
        self.assertTrue(any("delivery reference" in b for b in proof["blockers"]), proof["blockers"])

    def test_a_fablecut_edition_is_proven_through_its_editor_project(self):
        """FableCut's adapter lists [plan.json, native/editor]: the editor project is the editable project, and an
        edition recorded with plan.json (before this was recorded) is re-derived from its build receipt."""
        footage = self.root / "footage" / "harbour.mp4"
        for v in self.versions:
            build = Path(v["result"]).parent
            for stale in build.glob("*.kdenlive"):
                stale.unlink()
            plan = build / "plan.json"
            write(plan, json.dumps({"compiled": True}))
            editor = build / "native" / "editor"
            write(editor / "project.json", json.dumps({"media": [{"id": "m1", "src": str(footage)}]}))
            write(Path(v["result"]), json.dumps({"status": "render-validated",
                                                "stage": {"artifacts": [str(plan), str(editor)]}}))
            self.assertEqual(H.editable_project_of([str(plan), str(editor)]), str(editor / "project.json"))
            v.update(backend="fablecut", editable_project=str(plan))            # as editions built before this fix
        H.update_state(self.root, lambda d: d.update(backend="fablecut", versions=self.versions))
        proof = H.independent_retention_proof(self.ctx())
        self.assertTrue(proof["ok"], proof["blockers"])
        self.assertEqual(sorted(proof["candidates"]), ["exports/Summer Film v01.mp4", "exports/Summer Film v02.mp4"])
        self.assertNotIn("editable_project", H.act_delivery(self.ctx()).message)   # delivery.py takes Kdenlive only
        (Path(self.versions[0]["result"]).parent / "native" / "editor" / "project.json").write_text("{broken")
        self.assert_refused("v01 editable project cannot be inventoried")

    def test_a_candidate_changed_after_the_proof_is_not_held(self):
        proof = H.independent_retention_proof(self.ctx())
        v02 = self.root / "exports" / "Summer Film v02.mp4"
        only = dict(proof["candidates"], **{"exports/Summer Film v02.mp4": "0" * 64})
        held = self.retention.hold_superseded(self.root, only=only)
        self.assertEqual(held.get("held"), 1, held)
        self.assertTrue(v02.is_file(), "a file whose digest differs from the proven one was held")
        self.assertFalse((self.root / "exports" / "Summer Film v01.mp4").exists())


class DeliveryEditableProject(unittest.TestCase):
    """delivery.py accepts an editable .kdenlive in place of the .prproj only for a production whose recorded backend is
    kdenlive-mlt, and only the project of the build that rendered THIS package's master: a regular MLT file with a
    timeline over the production's media, staged by a result under .film-editor/independent/artifacts. A Premiere
    production always needs its .prproj."""

    def setUp(self):
        t = Path(tempfile.mkdtemp(prefix="fe-handoff-del-")).resolve()
        self.addCleanup(shutil.rmtree, t, ignore_errors=True)
        self.tmp = t
        self.root = t / "Film"
        self.root.mkdir()
        self.pkg_path = make_delivery_package(self.root, platforms=("youtube",))
        self.pkg = json.loads(self.pkg_path.read_text())
        self.master = self.root / self.pkg["master"]
        self.media = self.root / "footage" / "a.mp4"
        write(self.media, "source clip")
        write(self.root / "editing" / "production.json", json.dumps({"media": [{"id": "m1", "file": "footage/a.mp4"}]}))
        self.backend("kdenlive-mlt")

    def backend(self, name):
        write(self.root / "editing" / "backend.json", json.dumps({"backend": name}))

    def mlt(self, resource=None, entries=1):
        resource = resource or self.media
        clips = "".join('<entry in="0" out="24" producer="chain2"/>' for _ in range(entries))
        return ('<?xml version="1.0"?><mlt><profile/>'
                f'<chain id="chain2"><property name="resource">{resource}</property></chain>'
                f'<playlist id="playlist4">{clips}</playlist><playlist id="main_bin"><entry producer="chain2"/></playlist></mlt>')

    def build(self, name, renders_master, text=None):
        """A recorded build in .film-editor/independent/artifacts/<name>-stamp: its staged .kdenlive and result record."""
        folder = self.root / ".film-editor" / "independent" / "artifacts" / f"{name}-20261208T000000"
        folder.mkdir(parents=True)
        out = folder / f"{name}.mp4"
        out.write_bytes(self.master.read_bytes() if renders_master else b"another version's render")
        project = folder / "mlt-x" / "timeline.kdenlive"
        write(project, text or self.mlt())
        write(folder / f"{name}.result.json", json.dumps({"render": {"output": str(out)},
                                                          "stage": {"artifacts": [str(project)]}}))
        return project

    def check(self, **change):
        pkg = dict(self.pkg)
        for k, v in change.items():
            if v is None:
                pkg.pop(k, None)
            else:
                pkg[k] = v
        self.pkg_path.write_text(json.dumps(pkg))
        return D.check(self.root)

    def deliver(self, project):
        return self.check(premiere_project=None, editable_project=os.path.relpath(project, self.root))

    def problems(self, r):
        return " | ".join(r["problems"]) if isinstance(r, dict) and "problems" in r else str(r)

    def test_the_original_premiere_package_still_passes(self):
        self.assertTrue(self.check()["ok"])

    def test_a_kdenlive_production_may_deliver_the_project_of_the_build_that_rendered_its_master(self):
        r = self.deliver(self.build("Film-v01", renders_master=True))
        self.assertTrue(r["ok"], r)

    def test_a_premiere_production_still_needs_its_prproj(self):
        """The weakened rule let a stub .kdenlive (or a folder named x.kdenlive) stand for the .prproj of a Premiere film."""
        project = self.build("Film-v01", renders_master=True)
        for choice in ("premiere", None):
            if choice:
                self.backend(choice)
            else:
                (self.root / "editing" / "backend.json").unlink()
            r = self.deliver(project)
            self.assertFalse(r["ok"], choice)
            self.assertIn("needs premiere_project", self.problems(r))
        self.backend("premiere")
        self.assertTrue(self.check()["ok"])                          # with its .prproj it passes again

    def test_an_earlier_versions_timeline_cannot_stand_in_a_later_versions_delivery(self):
        v1 = self.build("Film-v01", renders_master=False)
        v2 = self.build("Film-v02", renders_master=True)
        self.assertIn("not the project of the recorded build that rendered this package's master", self.problems(self.deliver(v1)))
        self.assertTrue(self.deliver(v2)["ok"])

    def test_a_planted_pointer_or_result_outside_the_artifacts_folder_vouches_for_nothing(self):
        stub = self.root / "stub.kdenlive"
        write(stub, self.mlt())
        outside = self.tmp / "elsewhere"
        out = outside / "Film.mp4"
        write(out, "x")
        out.write_bytes(self.master.read_bytes())
        result = outside / "zz.result.json"
        write(result, json.dumps({"render": {"output": str(out)}, "stage": {"artifacts": [str(stub)]}}))
        write(self.root / ".film-editor" / "independent" / "zz.json", json.dumps({"result": str(result)}))
        self.assertFalse(self.deliver(stub)["ok"])
        # the same planted result inside the project but outside artifacts/
        inside = self.root / ".film-editor" / "independent" / "zz2" / "zz2.result.json"
        write(inside, json.dumps({"render": {"output": str(out)}, "stage": {"artifacts": [str(stub)]}}))
        self.assertFalse(self.deliver(stub)["ok"])

    def test_a_symlink_out_of_the_artifacts_folder_is_not_followed(self):
        """A complete, matching build kept outside the project and linked into artifacts/ vouches for nothing."""
        real = self.build("Film-v01", renders_master=True).parent.parent
        outside = self.tmp / "outside" / real.name
        outside.parent.mkdir()
        shutil.move(str(real), str(outside))
        link = self.root / ".film-editor" / "independent" / "artifacts" / real.name
        link.symlink_to(outside)
        project = link / "mlt-x" / "timeline.kdenlive"
        self.assertTrue(project.is_file())
        self.assertFalse(self.deliver(project)["ok"])
        self.assertIsNotNone(D._editable_problem(self.root, project, self.master))

    def test_the_staged_path_overwritten_with_an_empty_project_is_refused(self):
        project = self.build("Film-v01", renders_master=True)
        write(project, "<mlt><profile/></mlt>")
        self.assertIn("empty project", self.problems(self.deliver(project)))

    def test_a_timeline_over_other_media_is_refused(self):
        other = self.tmp / "not-the-productions.mp4"
        write(other, "x")
        project = self.build("Film-v01", renders_master=True, text=self.mlt(resource=other))
        self.assertIn("neither a media file of editing/production.json nor part of its build", self.problems(self.deliver(project)))

    def test_the_editable_project_must_be_a_regular_mlt_file(self):
        project = self.build("Film-v01", renders_master=True)
        write(self.root / "notes.txt", "x")
        self.assertFalse(self.check(premiere_project=None, editable_project="notes.txt")["ok"])
        self.assertFalse(self.check(premiere_project=None, editable_project="missing.kdenlive")["ok"])
        (self.root / "dir.kdenlive").mkdir()
        self.assertIn("not a regular file", self.problems(self.check(premiere_project=None, editable_project="dir.kdenlive")))
        write(project, "<html/>")
        self.assertIn("not an MLT project", self.problems(self.deliver(project)))
        self.assertFalse(self.check(premiere_project=None)["ok"])


if __name__ == "__main__":
    unittest.main()
