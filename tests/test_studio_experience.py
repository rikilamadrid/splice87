#!/usr/bin/env python3
"""Studio Experience: the splice.py router, host-aware help, first run, the onboarding interview and brief, modes,
status, resume and doctor. Temporary FILM_EDITOR_HOME, HOME and project roots; no Adobe app, no browser, no network.

    python3 tests/test_studio_experience.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(SKILL / "tests"))
from fe_testkit import ModuleEnv, permissive_storage_policy  # noqa: E402
import splice  # noqa: E402

ENV = ModuleEnv.temp_home(prefix="fe-studio-experience-home-", SPLICE87_OFFLINE="1", SPLICE87_APP_BOUNDARY="fake")


def setUpModule():
    ENV.apply()


def tearDownModule():
    home = ENV["FILM_EDITOR_HOME"]
    ENV.restore()
    shutil.rmtree(home, ignore_errors=True)


SCRIPT = SKILL / "scripts" / "splice.py"


class Base(unittest.TestCase):
    def setUp(self):
        t = Path(tempfile.mkdtemp(prefix="fe-sx-"))
        self.addCleanup(shutil.rmtree, t, ignore_errors=True)
        self.tmp = t
        self.home, self.data, self.proj = t / "home", t / "data", t / "Summer Film"
        for d in (self.home, self.data, self.proj, t / "apps", t / "volumes"):
            d.mkdir(parents=True, exist_ok=True)
        self.env = {**os.environ, "HOME": str(self.home), "FILM_EDITOR_HOME": str(self.data),
                    "SPLICE87_OFFLINE": "1", "SPLICE87_APP_BOUNDARY": "fake", "SPLICE87_HOST": "unknown",
                    "SPLICE87_APPLICATIONS": str(t / "apps"), "SPLICE87_VOLUMES_DIR": str(t / "volumes"),
                    "SPLICE_WEB_NODE": str(t / "no-node"), "FILM_EDITOR_STORAGE_POLICY": permissive_storage_policy()}
        self.env.pop("CLAUDE_CONFIG_DIR", None)

    def run_splice(self, *args, host=None, project=True, rc=0):
        env = dict(self.env, **({"SPLICE87_HOST": host} if host else {}))
        argv = [sys.executable, str(SCRIPT), *args] + (["--project", str(self.proj)] if project else [])
        p = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(p.returncode, rc, p.stdout + p.stderr)
        return p.stdout + (p.stderr if rc else "")

    def link(self, folder, name, target):
        path = self.home / folder / "skills" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)
        return path

    def media(self):
        (self.proj / "footage").mkdir()
        (self.proj / "photos").mkdir()
        for f in ("footage/a.mov", "footage/b.MP4", "photos/x.jpg", "photos/y.heic"):
            (self.proj / f).write_bytes(b"0")

    def brief(self):
        return json.loads((self.proj / "editing" / "brief.json").read_text())


class Routing(Base):
    def test_every_verb_routes_to_a_handler_or_an_honest_fallback(self):
        for verb, (_, plain, route) in splice.VERBS.items():
            out = self.run_splice(verb, "--help", project=False) if verb in {"checkpoint", "recover", "approve", "revise"} else self.run_splice(verb)
            if route is None:
                self.assertNotIn("is not automated", out, verb)
            else:
                self.assertIn("is not automated by splice.py yet", out, verb)
                self.assertIn(plain, out, verb)
                self.assertIn("scripts/", out, verb)
        self.assertEqual(set(splice.VERBS), {"start", "resume", "status", "import", "inspire", "edit", "review",
                                             "export", "archive", "doctor", "update", "help", "checkpoint", "recover", "run", "approve",
                                             "revise", "housekeeping"})
        for route in (r for _, _, r in splice.VERBS.values() if r):
            for item in route:
                if item.startswith("python3 scripts/"):
                    self.assertTrue((SKILL / item.split()[1]).is_file(), item)

    def test_checkpoint_round_trip_through_normal_studio_router(self):
        result = self.run_splice("checkpoint", "save", "--id", "synthetic", "--identity", "test",
                                 "--initiative", "fixture", "--boundary", "handoff", "--next-operation", "resume proof")
        self.assertIn("periodic-checkpoints", result)
        recovered = json.loads(self.run_splice("checkpoint", "recover", "--id", "synthetic"))
        self.assertEqual(recovered["checkpoint"]["next_operation"], "resume proof")
        self.assertTrue(Path(recovered["path"]).is_relative_to(self.data))

    def test_no_verb_prints_help(self):
        self.assertIn("start", self.run_splice(project=False))


class Host(Base):
    def test_detection_reuses_ancestry_then_environment(self):
        self.assertEqual(splice.detect_host({}, False)[0], "unknown")
        self.assertEqual(splice.detect_host({"CLAUDECODE": "1"}, False)[0], "claude-code")
        self.assertEqual(splice.detect_host({"CODEX_THREAD_ID": "x"}, False)[0], "codex")
        self.assertEqual(splice.detect_host({}, (1, "t", "codex")), ("codex", "process ancestry"))
        self.assertEqual(splice.detect_host({"SPLICE87_HOST": "unknown", "CLAUDECODE": "1"}, False)[0], "unknown")

    def test_help_never_claims_syntax_the_host_lacks(self):
        out = self.run_splice("help", host="unknown", project=False)
        self.assertIn("unknown host: use plain language", out)
        self.assertNotIn("/splice", out)
        self.assertNotIn("$splice", out)
        for host in ("claude-code", "codex"):                # nothing linked in this HOME: plain language only
            out = self.run_splice("help", host=host, project=False)
            self.assertIn("use plain language", out)
            self.assertNotIn("/splice", out)
            self.assertNotIn("$splice", out)
        self.link(".agents", "splice87", SKILL)
        out = self.run_splice("help", host="codex", project=False)
        self.assertIn("$splice87 start", out)
        self.assertNotIn("/splice", out)
        self.link(".claude", "splice87", SKILL)
        out = self.run_splice("help", host="claude-code", project=False)
        self.assertIn("/splice87 start", out)
        self.assertNotIn("/splice start", out)               # the alias is not installed in this HOME
        self.assertNotIn("$splice", out)
        self.assertEqual(splice.syntax("unknown", alias=True, primary=True), [])

    def test_a_foreign_splice_skill_is_never_advertised(self):
        foreign = self.tmp / "other" / "splice"
        foreign.mkdir(parents=True)
        (foreign / "SKILL.md").write_text("---\nname: splice\n---\n")
        self.link(".claude", "splice87", SKILL)
        self.link(".claude", "splice", foreign)
        self.assertNotIn("/splice start", self.run_splice("help", host="claude-code", project=False))
        (self.home / ".claude" / "skills" / "splice").unlink()
        self.link(".claude", "splice", SKILL / "compat" / "splice")
        self.assertIn("/splice start", self.run_splice("help", host="claude-code", project=False))

    def test_install_skips_the_claude_alias_when_the_shared_one_is_foreign(self):
        foreign = self.tmp / "other" / "splice"
        foreign.mkdir(parents=True)
        self.link(".agents", "splice", foreign)
        p = subprocess.run(["sh", str(SKILL / "install.sh")], capture_output=True, text=True,
                           env={**self.env, "HOME": str(self.home)})
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("IN THE WAY", p.stderr)
        claude_alias = self.home / ".claude" / "skills" / "splice"
        self.assertFalse(claude_alias.exists() or claude_alias.is_symlink(), "linked to a foreign skill")
        self.assertEqual((self.home / ".claude" / "skills" / "splice87").resolve(), SKILL)


class FirstRun(Base):
    def test_marker_written_by_start_and_doctor_only_reads(self):
        self.assertIn("first time", self.run_splice("help", project=False))
        rep = json.loads(self.run_splice("doctor", "--json", project=False))
        self.assertTrue(rep["first_run"])
        self.assertFalse((self.data / splice.MARKER).exists())        # doctor is read-only
        self.run_splice("start")
        self.assertTrue((self.data / splice.MARKER).is_file())
        self.assertNotIn("first time", self.run_splice("help", project=False))
        self.assertFalse(json.loads(self.run_splice("doctor", "--json", project=False))["first_run"])

    def test_volume_probes_are_bounded(self):
        import time
        self.assertEqual(splice.bounded(lambda: 7, 1), (7, None))
        value, err = splice.bounded(lambda: time.sleep(5), 0.2)
        self.assertIsNone(value)
        self.assertIn("no answer within", err)


class Onboarding(Base):
    def test_interview_state_machine_and_resume(self):
        self.media()
        (self.home / "Pictures" / "Private.photoslibrary").mkdir(parents=True)
        out = self.run_splice("start")
        self.assertIn("Question 1 of", out)
        self.assertIn("What would you like to make", out)
        self.assertIn("Skip:", out)
        self.assertIn("Why it matters", out)
        self.assertEqual(self.brief()["discovered"]["folders"],
                         [{"path": "footage", "videos": 2, "photos": 0, "archives": 0},
                          {"path": "photos", "videos": 0, "photos": 2, "archives": 0}])
        out = self.run_splice("answer", "what", "a film of our summer trip for the family")
        self.assertIn("How involved", out)
        self.run_splice("answer", "mode", "director")
        self.assertNotIn("Private", (self.proj / "editing" / "brief.json").read_text())   # libraries never listed
        out = self.run_splice("start")                       # interrupted: a new process continues, it does not restart
        self.assertIn("Where are the photos and videos", out)
        self.assertIn("I found: footage/ (2 videos); photos/ (2 photos)", out)
        self.run_splice("answer", "sources", "yes")
        b = self.brief()
        self.assertEqual(b["answers"]["sources"]["confirmed"], ["footage", "photos"])
        self.assertEqual(b["answers"]["what"]["source"], "user")
        out = self.run_splice("skip", "story")
        self.assertIn("(default)", out)
        b = self.brief()
        self.assertEqual(b["answers"]["story"]["source"], "default")    # never recorded as the director's words
        self.assertEqual(b["film_type"]["value"], "travel")
        self.run_splice("answer", "people", "Ana, my sister; Leo, our son")
        self.run_splice("answer", "events", "the boat trip, Leo's first swim")
        self.run_splice("answer", "exclusions", "the hospital visit")
        out = self.run_splice("answer", "direction", "propose it")
        self.assertIn("proposal", out)
        self.assertTrue(self.brief()["answers"]["direction"]["proposals"])
        out = self.run_splice("answer", "platforms", "YouTube")
        self.assertIn("complete", out)
        b = self.brief()
        self.assertTrue(b["complete"])
        self.assertEqual([p["name"] for p in b["protagonists"]], ["Ana", "Leo"])
        self.assertEqual(b["experiences"]["exclude"], ["the-hospital-visit"])
        self.assertNotIn("length", b["answers"])            # an expert question, not asked in director mode

    def test_unknown_key_and_bad_mode_are_refused(self):
        self.run_splice("start")
        for args in (["answer", "colour", "blue"], ["answer", "mode", "boss"], ["skip", "nope"]):
            p = subprocess.run([sys.executable, str(SCRIPT), *args, "--project", str(self.proj)],
                               capture_output=True, text=True, env=self.env)
            self.assertNotEqual(p.returncode, 0, args)

    def test_brief_schema_markdown_and_brief_check(self):
        self.run_splice("start", "a", "birthday", "film")
        self.run_splice("answer", "people", "Ana; Leo")
        b = self.brief()
        self.assertEqual((b["schema"], b["kind"]), (1, "splice87/production-brief"))
        self.assertEqual(b["answers"]["what"]["value"], "a birthday film")
        md = (self.proj / "editing" / "brief.md").read_text()
        for heading in ("# Creative brief: Summer Film", "- **One-sentence story:**", "## Must-have moments",
                        "## Avoid", "## Music direction", "## Look and sound", "## Deliverables", "## Constraints",
                        "**Approved:** no"):
            self.assertIn(heading, md)
        self.assertIn("(default)", md)
        self.run_splice("answer", "events", "the cake")
        self.assertIn("- the cake", (self.proj / "editing" / "brief.md").read_text())     # regenerated
        plan = self.proj / "plan.json"
        plan.write_text(json.dumps({"video": [{"src": "a.mov", "t0": 0, "t1": 2, "people": ["Ana"],
                                               "experience": "the-cake"}]}))
        p = subprocess.run([sys.executable, str(SKILL / "scripts" / "brief_check.py"), "check", "--brief",
                            str(self.proj / "editing" / "brief.json"), "--plan", str(plan), "--json"],
                           capture_output=True, text=True, env=self.env)
        codes = {f["code"] for f in json.loads(p.stdout)["findings"]}
        self.assertIn("protagonist-missing", codes)          # Leo, from the director's own answer
        self.assertNotIn("experience-missing", codes)
        b["schema"] = 99
        (self.proj / "editing" / "brief.json").write_text(json.dumps(b))
        p = subprocess.run([sys.executable, str(SCRIPT), "start", "--project", str(self.proj)],
                           capture_output=True, text=True, env=self.env)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("newer", p.stdout + p.stderr)

    def test_autopilot_uses_discovered_material_without_asking(self):
        self.media()
        self.run_splice("start", "--mode", "autopilot", "our", "trip")
        self.run_splice("skip", "exclusions")
        b = self.brief()
        self.assertTrue(b["complete"])
        self.assertNotIn("sources", b["answers"])
        self.assertIn("footage/", splice.effective(b, "sources")[0])
        self.assertEqual(splice.effective(b, "sources")[1], "discovered")


class Modes(unittest.TestCase):
    def test_every_mode_keeps_the_same_safety_gates(self):
        for mode in splice.MODES:
            g = splice.gates(mode)
            self.assertEqual(g["safety"], list(splice.SAFETY_GATES), mode)
            self.assertIn("the final film", g["approvals"], mode)
            doc = splice.new_brief("/tmp/x", mode)
            self.assertIn("exclusions", [q["key"] for q in splice.asked(doc)], mode)   # privacy asked in every mode
        joined = " ".join(splice.SAFETY_GATES)
        for word in ("read-only", "storage", "lease", "factual integrity", "privacy", "QA", "deleted"):
            self.assertIn(word, joined)
        depth = [len(splice.asked(splice.new_brief("/tmp/x", m))) for m in splice.MODES]
        self.assertTrue(depth[0] < depth[1] < depth[2], depth)
        self.assertEqual(splice.gates("director")["approvals"],
                         ["the creative direction", "the rough cut", "the final film"])

    def test_brief_markdown_lists_the_safety_gates_in_every_mode(self):
        for mode in splice.MODES:
            doc = splice.new_brief("/tmp/x", mode)
            splice.derive(doc)
            md = splice.render_md(doc)
            for gate in splice.SAFETY_GATES:
                self.assertIn(gate, md, mode)


class StatusResume(Base):
    def test_status_without_a_production(self):
        out = self.run_splice("status")
        self.assertIn("No production", out)
        self.assertIn("splice.py start", out)
        self.assertEqual(json.loads(self.run_splice("status", "--json"))["production"], None)

    def test_status_dashboard_has_one_next_action(self):
        self.run_splice("start", "a", "trip")
        out = self.run_splice("status")
        self.assertEqual(sum(line.startswith("Next:") for line in out.splitlines()), 1)
        self.assertIn("open decisions: brief question", out)
        d = json.loads(self.run_splice("status", "--json"))
        for key in ("production", "lifecycle", "phases", "exports", "decisions", "resources", "blockers", "next"):
            self.assertIn(key, d)
        self.assertIn("brief", d["next"])

    def test_status_reports_retention_without_failing(self):
        self.run_splice("start", "a", "trip")
        d = json.loads(self.run_splice("status", "--json"))
        self.assertIn("retention", d)                                # evaluated, or a note saying why not: never a crash
        self.assertTrue(d["retention"].get("available") is not None)

    def test_status_shows_superseded_editions(self):
        import splice
        self.run_splice("start", "a", "trip")
        fake = {"candidates": [{"path": "exports/a_v01.mp4", "bytes": 2_000_000_000}], "dependency_blockers": []}
        orig = splice.retention_of
        try:
            import storage_plan
            saved = storage_plan.retention_report
            storage_plan.retention_report = lambda root, keep=2: fake
            r = splice.retention_of(self.proj)
        finally:
            storage_plan.retention_report = saved
            splice.retention_of = orig
        self.assertEqual((r["candidates"], r["bytes"]), (1, 2_000_000_000))
        self.assertIn("storage_plan.py retention", r["command"])

    def test_status_shows_the_last_native_sequence_retention_run(self):
        self.run_splice("start", "a", "trip")
        rec = self.proj / ".film-editor" / "retention"
        rec.mkdir(parents=True, exist_ok=True)
        (rec / "native-last.json").write_text(json.dumps(dict(at="2026-12-05T10:00:00", mode="report", planned_removals=3,
                                                              removed=0, kept=5, ambiguous=["X"], blockers=[], exit=0,
                                                              next="python3 scripts/native_retention.py apply")))
        d = json.loads(self.run_splice("status", "--json"))
        self.assertEqual((d["retention"]["native"]["mode"], d["retention"]["native"]["planned_removals"]), ("report", 3))
        out = self.run_splice("status")
        self.assertIn("native sequences (report", out)
        self.assertIn("3 planned", out)

    def test_status_shows_the_files_of_the_last_checkpoint_and_how_to_restore(self):
        self.run_splice("start", "a", "trip")
        rec = self.proj / ".film-editor" / "retention"
        rec.mkdir(parents=True, exist_ok=True)
        (rec / "native-last.json").write_text(json.dumps(dict(
            at="2026-12-05T10:00:00", mode="apply", trigger="build", planned_removals=2, removed=2, kept=4, ambiguous=[],
            blockers=[], exit=0, files=dict(mode="apply", candidates=3, held=3, refused=None))))
        out = self.run_splice("status")
        self.assertIn("2 planned, 2 removed", out)
        self.assertIn("3 held of 3 candidate(s)", out)
        self.assertIn("retention.py restore", out)

    def test_status_blocks_loudly_when_the_last_run_failed_after_removals(self):
        self.run_splice("start", "a", "trip")
        rec = self.proj / ".film-editor" / "retention"
        rec.mkdir(parents=True, exist_ok=True)
        (rec / "native-last.json").write_text(json.dumps(dict(
            at="2026-12-05T10:00:00", mode="apply", trigger="build", outcome="failed", planned_removals=2, removed=2, kept=4,
            ambiguous=[], blockers=[], exit=6, readback_ok=False, backup="/x/backups/r1/Sandbox.prproj",
            error="readback mismatch after the removals: kept sequence 'A v04' is missing")))
        d = json.loads(self.run_splice("status", "--json"))
        self.assertIn("failed after removing 2", d["retention"]["native"]["blocked"])
        blocked = [line for line in self.run_splice("status").splitlines() if line.startswith("BLOCKED: native sequence retention")]
        self.assertEqual(len(blocked), 1)
        self.assertIn("native_retention.py recover", blocked[0])
        self.assertIn("readback mismatch", blocked[0])

    def test_a_failure_that_removed_nothing_is_not_a_blocked_line(self):
        self.run_splice("start", "a", "trip")
        rec = self.proj / ".film-editor" / "retention"
        rec.mkdir(parents=True, exist_ok=True)
        (rec / "native-last.json").write_text(json.dumps(dict(
            at="2026-12-05T10:00:00", mode="apply", outcome="failed", planned_removals=2, removed=0, kept=4, ambiguous=[],
            blockers=[], exit=5, error="the panel is gone")))
        self.assertNotIn("BLOCKED: native sequence retention", self.run_splice("status"))

    def complete_autopilot_brief(self):
        self.run_splice("start", "--mode", "autopilot", "a", "trip")
        self.run_splice("skip", "sources")
        self.run_splice("skip", "exclusions")

    def next_line(self, out):
        return [line for line in out.splitlines() if line.startswith("Next:")][0]

    def test_resume_skips_completed_phases_and_never_infers_earlier_ones(self):
        self.complete_autopilot_brief()
        (self.proj / ".film-editor" / "analysis").mkdir(parents=True)
        (self.proj / ".film-editor" / "analysis" / "catalogue.md").write_text("| clip |\n|---|\n| a.mov |\n")
        (self.proj / "editing" / "paper-edit.md").write_text("# Paper edit\n\n1. Harbour at dawn, 0:00-0:12\n")
        (self.proj / "exports").mkdir()
        (self.proj / "exports" / "Summer rough v01.mp4").write_bytes(b"0")
        out = self.run_splice("resume")
        self.assertIn("Already done, not repeated", out)
        self.assertIn("Discovery and analysis (.film-editor/analysis/catalogue.md)", out)
        self.assertIn("Story plan (paper edit) (editing/paper-edit.md)", out)
        self.assertIn("To confirm", out)                     # a gap is work to confirm, not assumed done
        nxt = self.next_line(out)
        self.assertIn("confirm creative direction", nxt)
        self.assertIn("creative_direction.py check", nxt)
        self.assertNotIn("analyze_footage", nxt)             # discovery has evidence: never repeated
        self.assertIn("Summer rough v01.mp4", self.run_splice("status"))

    def test_status_and_resume_surface_ready_inline_work_during_a_worker_run(self):
        import orchestrate_plan as orchestration
        self.complete_autopilot_brief()
        plan = orchestration.dispatch([{"id": "render", "kind": "research"},
                                       {"id": "fill-cue-sheet", "kind": "mechanical", "tokens": 500}],
                                      host="codex", ws=dict(cpus=8, pressure=1, swap_gb=0, observed=True),
                                      phase="production")
        plan.update(project=str(self.proj.resolve()), phase="production")
        orchestration.save_plan(orchestration.plan_file_default(self.proj, "production"), plan)
        ledger = self.proj / ".film-editor/tasks.json"
        ledger.write_text(json.dumps({"tasks": {"production": {"id": "production", "status": "running",
            "phase": {"max_workers": 1, "runs": {"production.render": {
                "status": "running", "mechanism": "Codex sub-agent", "worker_id": "host-render"}}}}}}))
        for verb in ("status", "resume"):
            dashboard = json.loads(self.run_splice(verb, "--json"))
            self.assertEqual(dashboard["orchestration"][0]["productive_inline"], "fill-cue-sheet")
            self.assertIn("fill-cue-sheet", dashboard["next"])

    def test_templates_are_not_evidence(self):
        self.complete_autopilot_brief()
        subprocess.run([sys.executable, str(SKILL / "scripts" / "creative_direction.py"), "init", "--project",
                        str(self.proj), "--film-type", "travel"], capture_output=True, env=self.env, check=True)
        tpl = SKILL / "assets" / "templates"
        shutil.copy(tpl / "handover.md", self.proj / "editing" / "handover.md")
        shutil.copy(tpl / "review-notes.md", self.proj / "editing" / "review-notes.md")
        (self.proj / "editing" / "paper-edit.md").write_text(
            (tpl / "paper-edit.md").read_text().replace("{PROJECT}", "Summer Film"))
        (self.proj / "editing" / "footage-catalogue.md").write_text(
            (tpl / "footage-catalogue.md").read_text().replace("{PROJECT}", "Summer Film"))
        p = subprocess.run([sys.executable, str(SKILL / "scripts" / "delivery.py"), "template", "--project",
                            str(self.proj)], capture_output=True, text=True, env=self.env, check=True)
        (self.proj / "exports").mkdir()
        (self.proj / "exports" / "delivery.json").write_text(p.stdout)
        d = json.loads(self.run_splice("status", "--json"))
        self.assertEqual([x["key"] for x in d["phases"] if x["done"]], ["brief"])
        self.assertEqual(d["to_confirm"], [])
        self.assertIn("analyze_footage", d["next"])
        notes = " ".join(x["note"] or "" for x in d["phases"])
        self.assertIn("not READY", notes)
        self.assertIn("delivery.json is not complete", notes)

    def test_task_ledger_counts_as_evidence(self):
        self.complete_autopilot_brief()
        (self.proj / ".film-editor").mkdir()
        (self.proj / ".film-editor" / "tasks.json").write_text(json.dumps(
            {"tasks": {"discovery": {"id": "discovery", "status": "done"}}}))
        out = self.run_splice("resume")
        self.assertIn("task ledger: discovery done", out)
        self.assertIn("creative_direction.py", self.next_line(out))

    def test_a_lease_held_elsewhere_is_the_blocker_and_the_next_action(self):
        import session
        self.run_splice("start", "a", "trip")
        started = session.proc(os.getpid())[1]
        (self.data / "premiere-lease.json").write_text(json.dumps(
            {"holder": {"harness": "codex", "pid": os.getpid(), "pid_started": started}, "generation": 1}))
        out = self.run_splice("status")
        self.assertIn("BLOCKED: Premiere is held by another session", out)
        self.assertIn("Next: Premiere is held", out)
        rep = json.loads(self.run_splice("doctor", "--json", project=False))
        self.assertEqual(rep["adobe"]["premiere"]["lease"], "held")
        self.assertTrue(rep["blockers"])


class StaleLeases(Base):
    """Status, resume and doctor see a lease left by a gone session (an exited zombie) as recoverable, never as a live
    owner, and a live holder as a blocker that names `session.py recover`. Synthetic leases in the test's own folders."""

    def write_lease(self, path, holder):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"holder": holder, "project": str(self.proj), "claimed_at": "2026-12-01T10:00:00+01:00",
                                    "generation": 2}))

    def test_a_zombie_holder_is_recoverable_in_status_resume_and_doctor(self):
        from test_lease_recovery import Zombie, started
        self.run_splice("start", "a", "trip")
        with Zombie() as z:
            holder = {"pid": z.pid, "pid_started": started(z.pid), "harness": "codex", "config_dir": "~/.codex"}
            self.write_lease(self.proj / ".film-editor" / "lease.json", holder)
            self.write_lease(self.data / "premiere-lease.json", holder)
            d = json.loads(self.run_splice("status", "--json"))
            self.assertEqual({r["verdict"] for r in d["leases"]}, {"recoverable"})
            self.assertFalse([b for b in d["blockers"] if "lease" in b], d["blockers"])
            self.assertTrue(d["lease_notes"])
            self.assertIn("startup takes it over by itself", self.run_splice("status"))
            self.assertIn("note:", self.run_splice("resume"))
            plain = json.loads(self.run_splice("doctor", "--json", project=False))   # runs no program: cannot see a zombie
            self.assertTrue([b for b in plain["blockers"] if "premiere" in b and "--deep" in b], plain["blockers"])
            rep = json.loads(self.run_splice("doctor", "--json", "--deep", project=False))
            self.assertEqual(rep["adobe"]["premiere"]["lease"], "stale")
            self.assertTrue(rep["stale_leases"])
            self.assertFalse([b for b in rep["blockers"] if "premiere" in b])

    def test_an_unconfirmed_native_operation_makes_resume_point_at_the_native_resume(self):
        from test_lease_recovery import Zombie, started
        self.run_splice("start", "a", "trip")
        (self.proj / ".film-editor" / "builds").mkdir(parents=True, exist_ok=True)
        (self.proj / ".film-editor" / "builds" / "Film v01.jsonl").write_text(
            json.dumps({"ev": "intent", "key": "p:b", "t": "2026-12-01T10:02:00"}) + "\n")
        with Zombie() as z:
            self.write_lease(self.proj / ".film-editor" / "lease.json",
                             {"pid": z.pid, "pid_started": started(z.pid), "harness": "codex"})
            d = json.loads(self.run_splice("status", "--json"))
            self.assertIn("native_build.py --resume", d["next"])

    def test_a_live_holder_blocks_and_status_names_recover_without_stopping_anything(self):
        import time
        from test_lease_recovery import started
        self.run_splice("start", "a", "trip")
        p = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (p.kill(), p.wait()))
        time.sleep(0.2)
        self.write_lease(self.proj / ".film-editor" / "lease.json",
                         {"pid": p.pid, "pid_started": started(p.pid), "harness": "claude-code"})
        d = json.loads(self.run_splice("status", "--json"))
        self.assertEqual([r["verdict"] for r in d["leases"]], ["blocked"])
        self.assertTrue(any("session.py recover" in b for b in d["blockers"]), d["blockers"])
        self.assertIsNone(p.poll(), "the holder was left running")


class Robustness(Base):
    def test_the_skill_checkout_is_never_a_production(self):
        for verb in ("start", "status", "answer"):
            args = [verb] + (["what", "x"] if verb == "answer" else [])
            out = self.run_splice(*args, "--project", str(SKILL), project=False, rc=1)
            self.assertIn("skill checkout", out)
        self.assertFalse((SKILL / "editing").exists())

    def test_an_unreadable_brief_blocks_and_is_never_overwritten(self):
        (self.proj / "editing").mkdir()
        bp = self.proj / "editing" / "brief.json"
        for bad in ("{broken", "[]", json.dumps({"schema": 1, "kind": "splice87/production-brief", "answers": []})):
            bp.write_text(bad)
            out = self.run_splice("status")                  # informational: exit 0
            self.assertIn("BLOCKED: brief unreadable", out)
            self.assertIn("Next: brief unreadable", out)
            self.run_splice("resume")
            out = self.run_splice("start", rc=1)
            self.assertIn("Nothing was overwritten", out)
            self.assertEqual(bp.read_text(), bad)
            self.assertTrue(list(bp.parent.glob("brief.json.unreadable-*")))

    def test_skip_never_replaces_the_directors_own_answer(self):
        self.run_splice("start", "--mode", "autopilot")
        out = self.run_splice("skip", "mode", rc=1)
        self.assertIn("director's own answer", out)
        self.assertEqual(self.brief()["mode"], "autopilot")
        self.run_splice("skip", "mode", "--force")
        self.assertEqual(self.brief()["answers"]["mode"]["source"], "default")

    def test_exclusions_keep_labels_commas_and_any_script(self):
        self.run_splice("start", "trip")
        self.run_splice("answer", "exclusions", "the hospital, room 4; 病院; Ünïcode café")
        b = self.brief()
        self.assertEqual([x["label"] for x in b["exclusions"]], ["the hospital, room 4", "病院", "Ünïcode café"])
        ids = [x["id"] for x in b["exclusions"]]
        self.assertEqual(len(set(ids)), 3)
        self.assertNotIn("item", ids)
        self.assertEqual(b["experiences"]["exclude"], ids)
        self.assertTrue(splice.slug("!!!").startswith("item-"))

    def test_answers_starting_with_a_dash(self):
        self.run_splice("start")
        self.run_splice("answer", "what", "--project", str(self.proj), "--", "-30 seconds of the race", project=False)
        self.assertEqual(self.brief()["answers"]["what"]["value"], "-30 seconds of the race")

    def test_autopilot_resurfaces_defaulted_exclusions_and_found_sources(self):
        self.media()
        self.run_splice("start", "--mode", "autopilot", "trip")
        self.run_splice("skip", "exclusions")
        d = json.loads(self.run_splice("status", "--json"))
        joined = " ".join(d["decisions"])
        self.assertIn("exclusions: default in use", joined)
        self.assertIn("sources: using the material found", joined)

    def test_updates_are_locked_and_revision_checked(self):
        self.run_splice("start", "trip")
        rev = self.brief()["revision"]

        def sneaky(doc):                                     # a writer that bypassed the lock
            other = dict(self.brief(), revision=rev + 5)
            (self.proj / "editing" / "brief.json").write_text(json.dumps(other))
        with self.assertRaises(SystemExit) as cm:
            splice.update_brief(self.proj, sneaky)
        self.assertIn("changed while it was being updated", str(cm.exception))
        self.assertEqual(self.brief()["revision"], rev + 5)
        self.assertFalse((self.proj / "editing" / "brief.json.lock").exists())
        splice.update_brief(self.proj, lambda doc: None)
        self.assertEqual(self.brief()["revision"], rev + 6)


class Doctor(Base):
    def test_doctor_without_adobe_or_browser(self):
        rep = json.loads(self.run_splice("doctor", "--json", project=False))
        for key in ("skill", "host", "tools", "adobe", "backends", "storage", "missing", "blockers"):
            self.assertIn(key, rep)
        self.assertFalse(rep["adobe"]["premiere"]["installed"])
        self.assertEqual(rep["adobe"]["premiere"]["lease"], "free")
        self.assertFalse(rep["backends"]["web_render"]["ok"])
        meanings = {m["what"]: m["meaning"] for m in rep["missing"]}
        self.assertIn("not cut a timeline", meanings["premiere"])
        self.assertIn("web_render", meanings)
        st = rep["storage"]
        self.assertEqual(st["roots"], [])
        self.assertEqual(st["proposal"]["kind"], "internal")     # no external volume in the fake /Volumes
        self.assertGreater(st["render_need_gib"], 0)
        self.assertEqual(rep["skill"]["version"], splice.install_report()["version"])
        out = self.run_splice("doctor", project=False)
        self.assertIn("without Premiere I can plan", out)
        self.assertIn("proposal: keep productions in", out)

    def test_doctor_warns_that_default_scratch_is_on_the_internal_disk(self):
        self.env.pop("SPLICE87_SCRATCH_ROOT", None)
        self.env["TMPDIR"] = str(self.home)                     # the default scratch lives on the internal disk
        sc = json.loads(self.run_splice("doctor", "--json", project=False))["storage"]["scratch"]
        self.assertEqual(sc["source"], "default")
        self.assertTrue(sc["internal"])
        self.assertIn("internal disk", sc["warning"])
        self.assertIn("WARNING: job scratch is on the internal disk", self.run_splice("doctor", project=False))

    def test_doctor_reports_a_configured_scratch_root_that_is_missing(self):
        self.env.pop("SPLICE87_SCRATCH_ROOT", None)
        gone = self.tmp / "Scratch Drive" / "Jobs"
        (self.data / "storage-roots.json").write_text(json.dumps({"roots": [
            {"name": "jobs", "path": str(gone), "kind": "external", "role": "scratch"}]}))
        sc = json.loads(self.run_splice("doctor", "--json", project=False))["storage"]["scratch"]
        self.assertEqual(sc["source"], "storage-roots")
        self.assertTrue(sc["problems"])
        self.assertIn("scratch jobs are refused", self.run_splice("doctor", project=False))

    def test_doctor_flags_missing_configured_paths(self):
        policy = self.data / "storage-policy.json"
        policy.write_text(json.dumps({"paths": {"media_cache": str(self.tmp / "gone-cache")},
                                      "production_roots": [str(self.proj)]}))
        self.env["FILM_EDITOR_STORAGE_POLICY"] = str(policy)
        (self.data / "vault.json").write_text(json.dumps({"root": str(self.tmp / "Gone Vault" / "Films")}))
        found = {(f["source"], f["key"]): f for f in
                 json.loads(self.run_splice("doctor", "--json", project=False))["storage"]["configured_paths"]}
        self.assertEqual(set(found), {("storage-policy.json", "paths.media_cache"), ("vault.json", "root")})
        self.assertEqual({f["state"] for f in found.values()}, {"missing"})
        out = self.run_splice("doctor", project=False)
        self.assertIn(f"paths.media_cache: {self.tmp / 'gone-cache'} is missing", out)

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_worktree_check_counts_prunable_and_temporary_worktrees_and_never_prunes(self):
        repo, temp, keep = self.tmp / "checkout", self.tmp / "tmpdir", self.tmp / "work"
        repo.mkdir()
        temp.mkdir()
        keep.mkdir()

        def git(*args, cwd=repo):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                            *args], cwd=cwd, check=True, capture_output=True)
        git("init", "-q", "-b", "main")
        (repo / "f").write_text("x")
        git("add", "f")
        git("commit", "-q", "-m", "init")
        git("worktree", "add", "-q", str(temp / "gone"), "-b", "a")
        git("worktree", "add", "-q", str(temp / "alive"), "-b", "b")
        git("worktree", "add", "-q", str(keep / "fine"), "-b", "c")
        shutil.rmtree(temp / "gone")
        meta = sorted((repo / ".git" / "worktrees").iterdir())
        r = splice.worktree_report(repo, prefixes=[temp])
        self.assertEqual(r["total"], 3)
        self.assertEqual([Path(w["path"]).name for w in r["prunable"]], ["gone"])
        self.assertEqual([Path(w["path"]).name for w in r["temp"]], ["alive"])
        self.assertIn("worktree prune --dry-run", r["advice"][0])
        self.assertIn("review each", r["advice"][1])
        self.assertEqual(splice.worktree_report(keep / "fine", prefixes=[temp])["total"], 3)   # from a linked one too
        self.assertEqual(sorted((repo / ".git" / "worktrees").iterdir()), meta)                # nothing pruned
        self.assertEqual(splice.worktree_report(self.tmp / "no-checkout")["checkout"], None)
        # worktree.useRelativePaths: gitdir is relative to the admin folder; a live worktree is not prunable
        for m in (repo / ".git" / "worktrees").iterdir():
            target = Path((m / "gitdir").read_text().strip())
            (m / "gitdir").write_text(os.path.relpath(target, m) + "\n")
        r = splice.worktree_report(repo, prefixes=[temp])
        self.assertEqual([Path(w["path"]).name for w in r["prunable"]], ["gone"])
        self.assertEqual([Path(w["path"]).name for w in r["temp"]], ["alive"])

    def test_plain_doctor_does_not_call_a_uuid_pinned_scratch_root_unavailable(self):
        import production_roots as pr
        root = self.tmp / "Scratch Drive" / "Jobs"
        root.mkdir(parents=True)
        (self.data / "storage-roots.json").write_text(json.dumps({"roots": [
            {"name": "jobs", "path": str(root), "kind": "external", "volume_uuid": "ABCD-1", "role": "scratch"}]}))

        class NoIdentity(pr.Probe):
            def identity(self, path):
                raise AssertionError("plain doctor must not read the volume UUID")

            def is_internal(self, path):
                return False                                       # the temporary folder stands in for a drive
        saved = {k: os.environ.get(k) for k in ("FILM_EDITOR_HOME", "SPLICE87_SCRATCH_ROOT", "SPLICE87_STORAGE_ROOTS")}
        os.environ["FILM_EDITOR_HOME"] = str(self.data)
        os.environ.pop("SPLICE87_SCRATCH_ROOT", None)
        os.environ.pop("SPLICE87_STORAGE_ROOTS", None)
        try:
            sc = splice.scratch_report(NoIdentity(), deep=False)
            self.assertEqual((sc["source"], sc["problems"]), ("storage-roots", []))
            self.assertIn("not checked", sc["uuid"])
            import scratch as SC                                   # the real scratch path still checks the UUID
            self.assertTrue(any("UUID" in p for p in SC.scratch_problems(SC.scratch_choice(), NoIdentity())))
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_a_renamed_volume_with_the_same_uuid_is_suggested_never_rewritten(self):
        import storage as S
        old = "/Volumes/Example Renamed Zq"                     # never mounted on any machine
        new = self.tmp / "New Name"
        (new / "Films").mkdir(parents=True)
        vault = {"root": f"{old}/Films", "mount_point": old, "volume_uuid": "ABCD-1234"}
        (self.data / "vault.json").write_text(json.dumps(vault))
        (self.data / "storage-policy.json").write_text(json.dumps({"paths": {"staging": f"{old}/Staging"}}))
        before = {p.name: p.read_text() for p in self.data.iterdir()}
        asked = []
        locate = lambda u: asked.append(u) or (str(new) if u == "abcd-1234" else None)   # noqa: E731
        found = {f["key"]: f for f in S.configured_path_findings(home=self.data, locate=locate)}
        self.assertEqual(asked, ["abcd-1234"])
        self.assertEqual(found["root"]["state"], "renamed")
        self.assertEqual(found["root"]["suggest"], f"{new}/Films")
        self.assertEqual(found["paths.staging"]["suggest"], f"{new}/Staging")   # same volume, no UUID of its own
        self.assertEqual({p.name: p.read_text() for p in self.data.iterdir()}, before)
        plain = {f["key"]: f for f in S.configured_path_findings(home=self.data)}
        self.assertEqual(plain["root"]["state"], "missing")
        self.assertIn("--deep", plain["root"]["hint"])


if __name__ == "__main__":
    ENV.apply()
    try:
        unittest.main(verbosity=1)
    finally:
        ENV.restore()
