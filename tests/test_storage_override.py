#!/usr/bin/env python3
"""Owner-authorised storage override (storage.py authorise-override): the per-production record, the gate with and
without it, the OS floor that nothing overrides, preflight output, heavy_queue admission, revoke, no effect on other
productions, worker briefs, splice resources, the ledger cross-reference, and the scratch drive check that retries a
slow `diskutil` instead of refusing. Synthetic folders and mocked free space only.

    python3 tests/test_storage_override.py
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(SKILL / "tests"))
from fe_testkit import ModuleEnv  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="s87-override-test-"))
HOME = TMP / "home"
HOME.mkdir()
ENV = ModuleEnv(FILM_EDITOR_HOME=HOME, FILM_EDITOR_STORAGE_POLICY=None, SPLICE87_PRODUCTION=None,
                SPLICE87_STORAGE_ROOTS=None, SPLICE87_SCRATCH_ROOT=None)
ENV.install(globals())
import storage as S  # noqa: E402
import intent  # noqa: E402
import splice  # noqa: E402
import heavy_queue as Q  # noqa: E402
import orchestrate_plan as O  # noqa: E402
import production_roots as PR  # noqa: E402
import vault as V  # noqa: E402
import scratch as SC  # noqa: E402

WORDS = "Dana: I authorise Trip Film to continue below the 100 GiB storage reserve; keep going, do not wait."
POLICY_100 = {"tiers_gb": {"healthy": 120, "warning": 110, "restricted": 100, "critical": 100}}   # the owner's reserve


def fake_disk(free_gb, device=1):
    return lambda path: {"total_gb": 460.0, "free_gb": free_gb, "used_gb": 460.0 - free_gb, "device": device}


def production(name):
    root = Path(tempfile.mkdtemp(prefix="prod-", dir=TMP)) / name
    (root / "editing").mkdir(parents=True)
    (root / ".film-editor").mkdir()
    splice.save_brief(root, splice.new_brief(root, "director"))
    return root.resolve()


def quiet(fn, *a, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        rc = fn(*a, **kw)
    return rc, out.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        (HOME / "storage-policy.json").write_text(json.dumps(POLICY_100))
        self.addCleanup(lambda: (HOME / "storage-policy.json").unlink(missing_ok=True))
        os.environ.pop("SPLICE87_PRODUCTION", None)
        self.trip = production("Trip Film")
        self.other = production("Other Film")

    def authorise(self, root=None, **kw):
        return S.authorise_override(root or self.trip, kw.pop("basis", WORDS), kw.pop("by", "Dana"), **kw)

    def gate(self, free, target, **kw):
        with mock.patch.object(S, "disk", fake_disk(free)):
            return S.gate(target, kw.pop("job", "render"), internal=HOME, **kw)


class Recognition(unittest.TestCase):
    def test_explicit_words_are_recognised_and_negations_are_not(self):
        self.assertTrue(S.recognise_authorisation(WORDS)["explicit"])
        self.assertTrue(S.recognise_authorisation("go ahead below the disk reserve for this film")["explicit"])
        self.assertTrue(S.recognise_authorisation("autorizo continuar por debajo de la reserva de disco")["explicit"])
        self.assertFalse(S.recognise_authorisation("do not continue below the storage reserve")["explicit"])
        self.assertFalse(S.recognise_authorisation("make the opening warmer")["explicit"])
        self.assertFalse(S.recognise_authorisation("continue with the edit")["explicit"])     # no storage word


class GateWithAndWithoutRecord(Base):
    def test_without_a_record_the_reserve_refuses_as_before(self):
        with self.assertRaisesRegex(S.StorageRefused, "REFUSED.*RESTRICTED|REFUSED.*CRITICAL"):
            self.gate(65, self.trip / "exports" / "v01.mp4")
        self.assertFalse(self.gate(150, self.trip / "exports" / "v01.mp4")["refused"])

    def test_with_the_record_the_gate_runs_and_reports_the_owner(self):
        rec = self.authorise()
        r = self.gate(65, self.trip / "exports" / "v01.mp4", quiet=True)
        self.assertTrue(r["refused"] and r["override"])
        self.assertEqual(r["authorised_by"], "Dana")
        self.assertIn("OVERRIDE (authorised by Dana", r["label"])
        self.assertIn(rec["ledger_id"], r["label"])
        self.assertEqual(r["floor_gib"], 30)                     # what the shared ledger must still keep free
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.gate(65, self.trip / "exports" / "v01.mp4")
        self.assertIn("OVERRIDE (authorised by Dana", err.getvalue())
        self.assertNotIn("REFUSED", err.getvalue())

    def test_the_os_floor_is_never_overridden(self):
        self.authorise()
        with self.assertRaisesRegex(S.StorageRefused, "below the OS floor.*Not overridable"):
            self.gate(29.5, self.trip / "exports" / "v01.mp4")
        with self.assertRaisesRegex(S.StorageRefused, "needs 40.0 GiB but only 35.0 GiB"):
            self.gate(65, self.trip / "exports" / "v01.mp4", need_gb=40)
        self.assertTrue(self.gate(65, self.trip / "exports" / "v01.mp4", need_gb=30, quiet=True)["override"])
        with self.assertRaisesRegex(S.StorageRefused, "OS floor"):          # nor by the per-job flag
            self.gate(20, self.other / "exports" / "v01.mp4", override=True, quiet=True)

    def test_the_floor_comes_from_the_policy(self):
        (HOME / "storage-policy.json").write_text(json.dumps(dict(POLICY_100, os_floor_gb=50)))
        self.authorise()
        with self.assertRaisesRegex(S.StorageRefused, "OS floor \\(50 GiB\\)"):
            self.gate(45, self.trip / "exports" / "v01.mp4")

    def test_no_effect_on_other_productions(self):
        self.authorise()
        with self.assertRaises(S.StorageRefused):
            self.gate(65, self.other / "exports" / "v01.mp4")
        # a target inside another production is ruled by that production, whatever the project or environment says
        with mock.patch.dict(os.environ, {"SPLICE87_PRODUCTION": str(self.trip)}):
            with self.assertRaises(S.StorageRefused):
                self.gate(65, self.other / "exports" / "v01.mp4", project=self.trip)

    def test_a_target_outside_every_production_takes_the_jobs_production(self):
        self.authorise()
        outside = Path(tempfile.mkdtemp(prefix="staging-", dir=TMP))
        with self.assertRaises(S.StorageRefused):
            self.gate(65, outside)
        self.assertTrue(self.gate(65, outside, project=self.trip, quiet=True)["override"])
        with mock.patch.dict(os.environ, {"SPLICE87_PRODUCTION": str(self.trip)}):
            self.assertTrue(self.gate(65, outside, quiet=True)["override"])
        with mock.patch.dict(os.environ, {"SPLICE87_PRODUCTION": str(self.other)}):
            with self.assertRaises(S.StorageRefused):
                self.gate(65, outside)
        # a job that names another production never inherits this one's record from the environment
        with mock.patch.dict(os.environ, {"SPLICE87_PRODUCTION": str(self.trip)}):
            with self.assertRaises(S.StorageRefused):
                self.gate(65, outside, project=self.other)

    def test_the_external_minimum_is_not_lifted_by_the_record(self):
        self.authorise()
        with mock.patch.object(S, "disk", fake_disk(30, device=2)), \
                mock.patch.object(S, "is_internal", lambda p, i=None: False):
            with self.assertRaisesRegex(S.StorageRefused, "external minimum"):
                S.gate(self.trip / "exports" / "v.mp4", "export", need_gb=10)

    def test_gate_or_exit_passes_the_project(self):
        self.authorise()
        outside = Path(tempfile.mkdtemp(prefix="out-", dir=TMP))
        with mock.patch.object(S, "disk", fake_disk(65)), mock.patch.object(S, "is_internal", lambda p, i=None: True):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertTrue(S.gate_or_exit(outside, "export", project=self.trip)["override"])
                with self.assertRaises(SystemExit) as e:
                    S.gate_or_exit(outside, "export")
        self.assertEqual(e.exception.code, 2)


class RecordLifecycle(Base):
    def test_record_cross_references_the_ledger(self):
        rec = self.authorise()
        on_disk = json.loads(S.override_path(self.trip).read_text())
        self.assertEqual((on_disk["authorised_by"], on_disk["basis"], on_disk["scope"]), ("Dana", WORDS, "internal-reserve"))
        item = next(i for i in intent.load_items(self.trip) if i["id"] == rec["ledger_id"])
        self.assertEqual((item["kind"], item["strength"]), ("other", "hard"))
        self.assertIn(WORDS, item["text"])
        self.assertEqual(item["target"]["storage_override"]["record"], ".film-editor/storage-override.json")

    def test_an_existing_ledger_entry_can_be_named(self):
        code = intent.main(["add", "--project", str(self.trip), "--kind", "other", "--hard", "--text", WORDS])
        self.assertEqual(code, 0)
        rid = intent.load_items(self.trip)[-1]["id"]
        before = len(intent.load_items(self.trip, include_all=True))
        rec = self.authorise(ledger_id=rid)
        self.assertEqual(rec["ledger_id"], rid)
        self.assertEqual(len(intent.load_items(self.trip, include_all=True)), before)
        with self.assertRaisesRegex(S.StorageRefused, "not in this production's ledger"):
            self.authorise(ledger_id="R999")
        intent.main(["add", "--project", str(self.trip), "--kind", "tone", "--hard", "--text", "keep it warm"])
        creative = intent.load_items(self.trip)[-1]["id"]
        with self.assertRaisesRegex(S.StorageRefused, "not a storage authorisation"):
            self.authorise(ledger_id=creative)

    def test_withdrawing_the_ledger_entry_ends_the_override(self):
        rec = self.authorise()
        intent.main(["withdraw", "--project", str(self.trip), rec["ledger_id"], "--reason", "lifted"])
        self.assertEqual(S.read_override(self.trip)["state"], "withdrawn")
        with self.assertRaises(S.StorageRefused):
            self.gate(65, self.trip / "exports" / "v01.mp4")

    def test_a_copied_record_never_exempts_another_productions_requirement(self):
        rec = self.authorise()
        intent.main(["add", "--project", str(self.other), "--kind", "other", "--hard", "--text", "credit the band"])
        data = json.loads(S.override_path(self.trip).read_text())
        S.override_path(self.other).write_text(json.dumps(data))
        items = [i for i in intent.load_items(self.other) if i["id"] == rec["ledger_id"]]
        self.assertTrue(items)
        res = intent.check(self.other, [], items, intent.Hashes(self.other), {})
        self.assertNotEqual(res[0].get("operational"), "storage-override")

    def test_the_ledger_check_treats_it_as_operational(self):
        rec = self.authorise()
        items = [i for i in intent.load_items(self.trip) if i["id"] == rec["ledger_id"]]
        res = intent.check(self.trip, [], items, intent.Hashes(self.trip), {})
        self.assertEqual(res[0]["status"], "satisfied")
        self.assertEqual(res[0]["operational"], "storage-override")
        self.assertFalse(intent.blocks_build(res[0]))

    def test_vague_words_are_not_recorded_without_explicit(self):
        with self.assertRaisesRegex(S.StorageRefused, "not recorded"):
            self.authorise(basis="sounds good")
        self.assertFalse(S.override_path(self.trip).exists())
        self.assertEqual(self.authorise(basis="sounds good", explicit=True)["basis"], "sounds good")

    def test_revoke_restores_the_default_and_withdraws_the_ledger_entry(self):
        rec = self.authorise()
        S.revoke_override(self.trip, "space recovered", "Dana")
        self.assertEqual(S.read_override(self.trip)["state"], "revoked")
        with self.assertRaises(S.StorageRefused):
            self.gate(65, self.trip / "exports" / "v01.mp4")
        item = next(i for i in intent.load_items(self.trip, include_all=True) if i["id"] == rec["ledger_id"])
        self.assertEqual(item["status"], "withdrawn")
        hist = json.loads(S.override_path(self.trip).read_text())["history"]
        self.assertEqual([h["event"] for h in hist], ["authorised", "revoked"])

    def test_expired_and_copied_records_do_not_apply(self):
        with self.assertRaisesRegex(S.StorageRefused, "in the past"):
            self.authorise(expires="2020-01-01")
        rec = self.authorise(expires="2099-12-31")
        data = json.loads(S.override_path(self.trip).read_text())
        data["expires"] = "2020-01-01"
        S.override_path(self.trip).write_text(json.dumps(data))
        self.assertEqual(S.read_override(self.trip)["state"], "expired")
        with self.assertRaises(S.StorageRefused):
            self.gate(65, self.trip / "exports" / "v01.mp4")
        data["expires"] = None
        S.override_path(self.other).write_text(json.dumps(data))       # copied into another production
        self.assertEqual(S.read_override(self.other)["state"], "invalid")
        with self.assertRaises(S.StorageRefused):
            self.gate(65, self.other / "exports" / "v01.mp4")
        self.assertTrue(rec["ledger_id"])

    def test_cli_authorise_show_revoke(self):
        script = str(SKILL / "scripts" / "storage.py")
        env = dict(os.environ, FILM_EDITOR_HOME=str(HOME))
        r = subprocess.run([sys.executable, script, "authorise-override", "--project", str(self.trip), "--by", "Dana",
                            "--basis", WORDS], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OVERRIDE (authorised by Dana", r.stdout)
        self.assertIn("do not ask again", r.stdout)
        r = subprocess.run([sys.executable, script, "show-override", "--project", str(self.trip)],
                           capture_output=True, text=True, env=env)
        self.assertIn("OVERRIDE (authorised by Dana", r.stdout)
        self.assertIn("OS floor 30 GiB", r.stdout)
        r = subprocess.run([sys.executable, script, "revoke-override", "--project", str(self.trip), "--by", "Dana",
                            "--reason", "export finished"], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("revoked", r.stdout)


class PreflightOutput(Base):
    def preflight_cli(self, free, root):
        a = mock.Mock(project=str(root), production=[], minutes=None, res="1920x1080",
                      vault_config=str(TMP / "none.json"), dup_min_mb=100, json=False)
        with mock.patch.object(S, "disk", fake_disk(free)), \
                mock.patch.object(S, "paths_check", lambda *a, **k: []):
            return quiet(S.cmd_preflight, a)

    def test_override_instead_of_blocked(self):
        rc, out = self.preflight_cli(65, self.trip)
        self.assertEqual(rc, 2)
        self.assertIn("BLOCKED: internal volume", out)
        self.authorise()
        rc, out = self.preflight_cli(65, self.trip)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("BLOCKED", out)
        self.assertRegex(out, r"storage     : OVERRIDE \(owner-authorised by Dana, .*R\d+\) — internal 65\.0 GiB, "
                              r"floor 30 GiB")

    def test_below_the_floor_preflight_still_blocks(self):
        self.authorise()
        rc, out = self.preflight_cli(25, self.trip)
        self.assertEqual(rc, 2)
        self.assertIn("below the OS floor", out)
        self.assertIn("not overridable", out)

    def test_other_productions_still_block(self):
        self.authorise()
        rc, out = self.preflight_cli(65, self.other)
        self.assertEqual(rc, 2)
        self.assertIn("BLOCKED: internal volume", out)

    def test_status_and_splice_resources(self):
        self.authorise()
        with mock.patch.object(S, "disk", fake_disk(65)):
            res = splice.resources_of(self.trip)
            self.assertFalse(res["blocks"])
            self.assertIn("OVERRIDE (authorised by Dana", res["override"])
            self.assertTrue(splice.resources_of(self.other)["blocks"])
            rc, out = quiet(S.cmd_status, mock.Mock(project=str(self.trip), need_gb=None))
            self.assertEqual(rc, 0, out)
            self.assertIn("OVERRIDE", out)
        with mock.patch.object(S, "disk", fake_disk(20)):
            self.assertTrue(splice.resources_of(self.trip)["blocks"])


class HeavyQueueAdmission(Base):
    def run_queue(self, free, jobs):
        ran, logs = [], []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(S, "disk", fake_disk(free)), \
                mock.patch.object(S, "is_internal", lambda p, i=None: True):
            st = Q.run({"jobs": jobs}, Path(d) / "s.json", home=d, gate=lambda *a: (True, ""), sleep=lambda s: None,
                       log=logs.append, runner=lambda j: (ran.append(j["name"]) or
                                                          {"exit": 0, "seconds": 0, "peak_rss_mb": 1, "tail": ""}))
        return st, ran, "\n".join(logs)

    def test_undeclared_jobs_are_admitted_as_before(self):
        st, ran, _ = self.run_queue(10, [{"name": "a", "cmd": ["true"]}])
        self.assertEqual(ran, ["a"])

    def test_without_a_record_the_reserve_refuses_without_waiting(self):
        st, ran, log = self.run_queue(65, [{"name": "r", "cmd": ["true"], "project": str(self.trip), "need_gb": 5}])
        self.assertEqual(ran, [])
        self.assertEqual(st["failed"]["r"]["exit"], 2)
        self.assertIn("REFUSED", log)

    def test_with_the_record_the_render_is_admitted_as_override(self):
        self.authorise()
        st, ran, log = self.run_queue(65, [{"name": "r", "cmd": ["true"], "project": str(self.trip), "need_gb": 5}])
        self.assertEqual(ran, ["r"])
        self.assertIn("OVERRIDE (authorised by Dana", log)

    def test_the_os_floor_refuses_even_with_the_record(self):
        self.authorise()
        st, ran, log = self.run_queue(65, [{"name": "r", "cmd": ["true"], "project": str(self.trip), "need_gb": 40}])
        self.assertEqual(ran, [])
        self.assertIn("OS floor", st["failed"]["r"]["refused"])
        st, ran, log = self.run_queue(28, [{"name": "s", "cmd": ["true"], "project": str(self.trip)}])
        self.assertEqual(ran, [])

    def test_other_productions_are_not_admitted(self):
        self.authorise()
        st, ran, _ = self.run_queue(65, [{"name": "o", "cmd": ["true"], "project": str(self.other), "need_gb": 1}])
        self.assertEqual(ran, [])

    def test_the_job_carries_its_own_production_not_an_inherited_one(self):
        seen = {}
        real = subprocess.Popen

        def popen(cmd, **kw):
            seen.update(kw["env"])
            return real(["true"], **{k: v for k, v in kw.items() if k != "env"})
        with mock.patch.object(Q.subprocess, "Popen", popen), \
                mock.patch.dict(os.environ, {"SPLICE87_PRODUCTION": str(self.trip)}):
            Q.run_job({"name": "x", "cmd": ["true"], "project": str(self.other)})
        self.assertEqual(seen["SPLICE87_PRODUCTION"], str(self.other))

    def test_the_job_carries_its_production(self):
        seen = {}
        real = subprocess.Popen

        def popen(cmd, **kw):
            seen.update(kw["env"])
            return real(["true"], **{k: v for k, v in kw.items() if k != "env"})
        with mock.patch.object(Q.subprocess, "Popen", popen):
            Q.run_job({"name": "x", "cmd": ["true"], "project": str(self.trip)})
        self.assertEqual(seen["SPLICE87_PRODUCTION"], str(self.trip))


class WorkerBriefs(Base):
    def test_workers_of_the_authorised_production_are_told_once(self):
        self.assertIsNone(O.storage_brief(str(self.trip)))
        self.authorise()
        brief = O.storage_brief(str(self.trip))
        self.assertIn("OVERRIDE (authorised by Dana", brief)
        self.assertIn("do not wait for storage recovery", brief)
        self.assertIsNone(O.storage_brief(str(self.other)))
        tasks = [dict(id="r1", title="r1", kind="research", tokens=9000),
                 dict(id="r2", title="r2", kind="research", tokens=9000)]
        calm = dict(pressure=1, swap_gb=0.0, cpus=10, observed=True)
        st = O.dispatch(tasks, host="claude-code", ws=calm, project=str(self.trip),
                        route=lambda profile: ("sonnet", "medium"))
        self.assertIn("OVERRIDE", st["storage"])
        self.assertNotIn("storage", O.dispatch(tasks, host="claude-code", ws=calm, project=str(self.other),
                                               route=lambda profile: ("sonnet", "medium")))
        prompts = [i["prompt"] for i in st["items"].values() if i["prompt"]]
        self.assertTrue(prompts)
        self.assertTrue(all("OVERRIDE (authorised by Dana" in p for p in prompts))
        self.assertTrue(all(p.endswith("Model sonnet, effort medium.") for p in prompts))   # refresh_prompt contract


class SlowDriveCheck(unittest.TestCase):
    """A busy USB drive keeps `diskutil info` waiting: retry, then confirm by the mount; never refuse a mounted drive
    for being slow. A remounted (possibly swapped) drive still needs diskutil."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="drive-", dir=TMP))
        self.mount = self.base / "WORKDRIVE"
        self.root_path = self.mount / "Scratch" / "jobs"
        self.root_path.mkdir(parents=True)
        self.root = {"name": "Production job scratch", "path": str(self.root_path), "kind": "external",
                     "volume_uuid": "71c8f528-aaaa", "min_free_gib": 0, "role": "scratch"}
        PR._IDENTITY_MEMO.clear()
        (HOME / "state" / PR.IDENTITY_CACHE).unlink(missing_ok=True)
        p = mock.patch.object(PR, "IDENTITY_BACKOFF_S", 0.0)
        p.start()
        self.addCleanup(p.stop)
        mount = self.mount
        real_ismount = os.path.ismount
        p = mock.patch.object(PR.os.path, "ismount", lambda x: os.path.abspath(x) == str(mount) or real_ismount(x))
        p.start()
        self.addCleanup(p.stop)

    def probe(self, answers):
        mount, calls = self.mount, []

        class P(PR.Probe):
            def identity(self, path, timeout=None):
                calls.append(timeout)
                a = answers.pop(0) if answers else "timeout"
                if a == "timeout":
                    raise V.IdentityTimeout("cannot establish volume identity: Command 'diskutil' timed out after 15 seconds")
                return {"volume_uuid": a, "mount_point": str(mount)}

            def is_internal(self, path):
                return False

            def mount_point(self, path):
                return mount

            def volumes(self):
                return ["WORKDRIVE"]
        return P(), calls

    def check(self, probe):
        with mock.patch.object(PR, "volume_name", lambda p: ("WORKDRIVE", str(self.mount))):
            return PR.check(self.root, probe)

    def test_a_timeout_is_retried_with_backoff(self):
        probe, calls = self.probe(["timeout", "71c8f528-aaaa"])
        st = self.check(probe)
        self.assertTrue(st["available"], st["problems"])
        self.assertEqual(calls, list(PR.IDENTITY_TIMEOUTS_S))

    def test_persistent_timeouts_fall_back_to_the_recorded_fingerprint(self):
        probe, _ = self.probe(["71c8f528-aaaa"])
        self.assertTrue(self.check(probe)["available"])          # diskutil answered once: fingerprint recorded
        probe, calls = self.probe([])                            # now it only times out
        st = self.check(probe)
        self.assertTrue(st["available"], st["problems"])
        self.assertEqual(st["identity_fallback"], "fingerprint")
        self.assertTrue(any("timed out" in w for w in st["warnings"]))
        self.assertEqual(len(calls), len(PR.IDENTITY_TIMEOUTS_S))

    def test_without_a_fingerprint_the_mount_itself_is_checked(self):
        probe, _ = self.probe([])
        st = self.check(probe)
        self.assertTrue(st["available"], st["problems"])      # disposable job scratch only
        self.assertEqual(st["identity_fallback"], "mount-point")
        self.assertIsNone(st["uuid_ok"])                         # never an invented UUID
        probe, _ = self.probe([])
        self.root["role"] = "active-productions"                 # a same-name drive swapped in: not for productions
        st = self.check(probe)
        self.assertFalse(st["available"])
        self.assertTrue(any("diskutil timed out" in x for x in st["problems"]))

    def test_a_remounted_drive_or_a_twin_still_needs_diskutil(self):
        probe, _ = self.probe(["71c8f528-aaaa"])
        self.check(probe)
        PR._IDENTITY_MEMO[self.root["volume_uuid"]]["st_dev"] = -1      # remounted since the UUID was read
        probe, _ = self.probe([])
        st = self.check(probe)
        self.assertFalse(st["available"])
        self.assertTrue(any("cannot establish the volume UUID" in x for x in st["problems"]))
        PR._IDENTITY_MEMO.clear()
        probe, _ = self.probe([])
        probe.volumes = lambda: ["WORKDRIVE", "WORKDRIVE 1"]
        self.assertFalse(self.check(probe)["available"])

    def test_a_wrong_uuid_is_still_refused(self):
        probe, _ = self.probe(["ffff-0000"])
        self.assertFalse(self.check(probe)["available"])

    def test_scratch_does_not_refuse_a_busy_mounted_drive(self):
        probe, _ = self.probe([])
        choice = {"path": self.root_path, "source": "storage-roots", "root": dict(self.root)}
        with mock.patch.object(PR, "volume_name", lambda p: ("WORKDRIVE", str(self.mount))), \
                mock.patch.object(PR, "volumes_dir", lambda: self.base):
            self.assertEqual(SC.scratch_problems(choice, probe), [])
            SC.require_available(choice, probe)                  # no "Reconnect the drive" refusal

    def test_vault_reports_a_timeout_as_such(self):
        with mock.patch.object(V.sys, "platform", "darwin"), \
                mock.patch.object(V.subprocess, "run", side_effect=subprocess.TimeoutExpired("diskutil", 15)):
            with self.assertRaises(V.IdentityTimeout):
                V.volume_identity(self.mount, timeout=15)


if __name__ == "__main__":
    unittest.main()
