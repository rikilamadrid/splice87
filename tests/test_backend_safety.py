#!/usr/bin/env python3
"""Production safety expressed through each backend's capability contract: the leases it needs (Premiere's existing
application lease, project-only leases for FableCut and Kdenlive/MLT), the zombie-aware recovery path, checkpoint,
readback and retention, negotiated per backend and never reduced to a common denominator. Also the guard that keeps
every test away from a real lease (#70). Real processes (a real zombie), isolated data home and temp projects; no
Adobe application, nothing outside temp folders.

    python3 tests/test_backend_safety.py
"""
import argparse
import contextlib
import copy
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from hashlib import sha256
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(SKILL / "tests"))
from fe_testkit import ModuleEnv  # noqa: E402
import adobe_common  # noqa: E402
import backend_plan as bp  # noqa: E402
import backends  # noqa: E402
import independent_build as ib  # noqa: E402
import session as S  # noqa: E402
import splice_home  # noqa: E402
from backends import safety  # noqa: E402
from test_lease_recovery import Zombie, gone_pid, started  # noqa: E402

ENV = ModuleEnv.temp_home(prefix="fe-backend-safety-home-")
ENV.install(globals())
EDIT = json.loads((SKILL / "tests" / "fixtures" / "benchmark001_edit.json").read_text())
EDITORS = ("premiere-native", "fablecut", "kdenlive-mlt")


def manifests():
    return copy.deepcopy(bp.load_manifests())


def available(*ids):
    return {i: {"status": "available", "missing": [], "name": i, "dependencies": []} for i in ids}


class TheContract(unittest.TestCase):
    def test_every_manifest_declares_a_valid_safety_contract_with_evidence_that_exists(self):
        for bid, m in manifests().items():
            self.assertEqual(bp.validate_manifest(m), [], bid)
            sf = safety.contract(m)
            self.assertEqual(set(sf), set(backends.SAFETY_PARTS), bid)
            for name, part in sf.items():
                self.assertIn(part["status"], backends.TECHNICAL_STATUS, (bid, name))
                for item in part["evidence"]:
                    target = re.split(r" \(", item)[0].split(" ")[0]
                    if "/" in target and not target.startswith("http"):
                        self.assertTrue((SKILL / target).exists(), (bid, name, target))

    def test_leases_follow_what_each_backend_really_needs(self):
        ms = manifests()
        for bid in EDITORS:
            lease = ms[bid]["safety"]["lease"]
            self.assertTrue(lease["project"], bid)
            self.assertEqual(lease["recovery"], "zombie-aware", bid)
        self.assertEqual(ms["premiere-native"]["safety"]["lease"]["application"], "premiere")
        for bid in ("fablecut", "kdenlive-mlt", "web-render", "kit-swift", "ffmpeg-composite"):
            self.assertIsNone(ms[bid]["safety"]["lease"]["application"], bid)
        self.assertFalse(ms["resolve-import"]["safety"]["lease"]["project"], "nothing of Resolve is driven")
        for bid, m in ms.items():          # the older resource flag says the same thing
            self.assertEqual(bool(m["resources"]["needs_app_lease"]), m["safety"]["lease"]["application"] is not None, bid)

    def test_the_premiere_contract_names_the_lease_session_py_keeps_and_native_build_checks(self):
        import inspect
        import native_build
        key = manifests()["premiere-native"]["safety"]["lease"]["application"]
        self.assertIn(key, backends.APPLICATION_LEASES)
        self.assertEqual(S.application_lease_path(key), S.PREMIERE_LEASE)
        self.assertIn('"--premiere"', inspect.getsource(native_build.check_lease))
        for app in backends.APPLICATION_LEASES:      # every key a manifest may name resolves to a real lease file
            self.assertIsInstance(S.application_lease_path(app), Path)

    def test_the_contract_is_validated_and_each_rule_has_a_failing_case(self):
        base = manifests()

        def broken(bid, edit):
            m = copy.deepcopy(base[bid])
            edit(m["safety"])
            return " | ".join(bp.validate_manifest(m))

        cases = [
            ("fablecut", lambda s: s.pop("lease"), "safety.lease is required"),
            ("fablecut", lambda s: s.update(extra={}), "not a safety part"),
            ("fablecut", lambda s: s["readback"].update(status="verified"), "not a status word"),
            ("fablecut", lambda s: s["readback"].update(status="production-proven"), "above the manifest's overall"),
            ("fablecut", lambda s: s["readback"].update(evidence=[]), "needs its evidence"),
            ("fablecut", lambda s: s["lease"].update(project=False), "an editor backend holds the project lease"),
            ("fablecut", lambda s: s["lease"].update(application="photoshop"), "application must be null or one of"),
            ("kit-swift", lambda s: s["lease"].update(project=False, application="premiere"),
             "taken together with the project lease"),
            ("kit-swift", lambda s: s["lease"].update(project=False), "only a manual import target"),
            ("fablecut", lambda s: s["lease"].update(recovery="kill-the-parent"), "zombie-aware"),
            ("fablecut", lambda s: s["checkpoint"].update(kind="magic"), "checkpoint.kind must be one of"),
            ("fablecut", lambda s: s["checkpoint"].update(kind="none"), "an editor backend has a checkpoint"),
            ("fablecut", lambda s: s["checkpoint"].update(mechanism=""), "mechanism must say how"),
            ("fablecut", lambda s: s["retention"].update(keeps=["everything"]), "keeps must list only"),
            ("fablecut", lambda s: s["retention"].update(keeps=["project-file"]), "keeps its project file and its receipts"),
        ]
        for bid, edit, needle in cases:
            self.assertIn(needle, broken(bid, edit), needle)
        m = copy.deepcopy(base["fablecut"])
        del m["safety"]
        self.assertIn("safety must be an object", " | ".join(bp.validate_manifest(m)))
        with self.assertRaises(safety.ContractMissing):
            safety.contract(m)

    def test_nothing_overclaims_and_retention_is_declared_not_pretended(self):
        for bid, m in manifests().items():
            overall = m["validation"]["overall"]
            for name, part in m["safety"].items():
                self.assertLessEqual(backends.RANK[part["status"]], backends.RANK[overall], (bid, name))
            self.assertEqual(m["safety"]["retention"]["status"], "researched",
                             f"{bid}: no retention code reads `keeps` yet, so it cannot be tested")

    def test_plan_lists_each_backends_own_contract_and_the_union_of_leases(self):
        ms = manifests()
        disc = available(*ms)
        plan = bp.plan(EDIT, disc, ms, prefer="premiere-native")
        rows = {r["backend"]: r for r in plan["safety"]["backends"]}
        self.assertIn("premiere-native", rows)
        self.assertEqual(rows["premiere-native"]["lease"]["application"], "premiere")
        self.assertEqual(rows["premiere-native"]["checkpoint"]["kind"], "native-journal")
        self.assertEqual({x["lease"] for x in plan["safety"]["leases"]} >= {"project", "premiere"}, True)
        premiere_only = [x for x in plan["safety"]["leases"] if x["lease"] == "premiere"][0]
        self.assertEqual(premiere_only["required_by"], ["premiere-native"])
        fable = bp.plan(EDIT, disc, ms, prefer="fablecut")
        self.assertEqual([x["lease"] for x in fable["safety"]["leases"]], ["project"],
                         "FableCut needs no Premiere lease and the plan does not ask for one")
        fr = {r["backend"]: r for r in fable["safety"]["backends"]}["fablecut"]
        self.assertEqual((fr["checkpoint"]["kind"], fr["lease"]["application"]), ("project-file", None))
        self.assertNotEqual(rows["premiere-native"]["checkpoint"]["status"], fr["checkpoint"]["status"],
                            "each backend is judged on its own evidence")
        self.assertIn(plan["safety"]["weakest"], backends.TECHNICAL_STATUS)

    def test_a_manifest_without_the_contract_is_visible_in_the_plan_not_assumed_safe(self):
        ms = manifests()
        del ms["fablecut"]["safety"]
        plan = bp.plan(EDIT, available(*ms), ms, prefer="fablecut")
        row = [r for r in plan["safety"]["backends"] if r["backend"] == "fablecut"][0]
        self.assertEqual((row["declared"], row["status"]), (False, "researched"))

    def test_the_printed_plan_names_the_leases_and_the_floor(self):
        ms = manifests()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            bp._print_plan(bp.plan(EDIT, available(*ms), ms, prefer="fablecut"))
        self.assertRegex(buf.getvalue(), r"leases: project \(fablecut[^)]*\); weakest production-safety status \w")

    def test_retention_hook_reports_what_the_productions_backend_keeps(self):
        root = Path(tempfile.mkdtemp(prefix="fe-keeps-"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self.assertEqual(safety.retention_keeps(root), {"backend": None, "keeps": [], "status": None,
                                                        "declared": False, "implied": False})
        (root / "Film.prproj").write_bytes(b"x")
        got = safety.retention_keeps(root)
        self.assertEqual((got["backend"], got["implied"]), ("premiere-native", True))
        self.assertEqual(set(got["keeps"]), {"project-file", "journal", "editable-sources", "receipts"})
        (root / "editing").mkdir()
        bp.select(root, "fablecut", available("fablecut"), bp.load_manifests(), change_reason="trial")
        got = safety.retention_keeps(root)
        self.assertEqual((got["backend"], got["implied"], got["declared"]), ("fablecut", False, True))
        self.assertIn("editable-sources", got["keeps"])
        for m in manifests().values():
            self.assertTrue(set(m["safety"]["retention"]["keeps"]) <= set(backends.RETENTION_KEEPS))


class Leases(unittest.TestCase):
    """hold() over the real session.py lease code: a real `sleep` process is this session, a real zombie is a stale
    holder, and a vanished pid is a holder that left. The project lives in a temp folder."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-hold-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.proj = self.tmp / "film"
        (self.proj / ".film-editor" / "builds").mkdir(parents=True)
        self.lease = self.proj / ".film-editor" / "lease.json"
        self.me_proc = subprocess.Popen(["sleep", "120"])
        self.addCleanup(lambda: (self.me_proc.kill(), self.me_proc.wait()))
        time.sleep(0.2)
        self.me = {"pid": self.me_proc.pid, "pid_started": started(self.me_proc.pid), "harness": "claude-code",
                   "config_dir": "c", "account": "a", "thread_id": None, "server_pid": None,
                   "workstation": os.uname().nodename}
        self.premiere = self.tmp / "premiere-lease.json"
        self.register = self.tmp / "environments.json"
        self.authorise()
        patches = [mock.patch.object(S, "environment", lambda override=None: self.me),
                   mock.patch.object(S, "REGISTER", self.register),
                   mock.patch.object(S, "PREMIERE_LEASE", self.premiere),
                   mock.patch.object(S, "DATA", self.tmp),
                   mock.patch.object(S, "OUTSTANDING", self.tmp / "outstanding.json")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.ms = manifests()

    def authorise(self, authorised=True):
        self.register.write_text(json.dumps({"environments": [
            {"harness": self.me["harness"], "config_dir": self.me["config_dir"], "account": self.me["account"],
             "label": "test", "basis": "scratch test"}] if authorised else []}))

    def hold(self, bid="fablecut", **kw):
        return safety.hold(self.ms[bid], self.proj, **kw)

    def events(self):
        f = self.proj / ".film-editor" / "handoffs.jsonl"
        return [json.loads(line) for line in f.read_text().splitlines()] if f.exists() else []

    def quiet(self):
        return contextlib.redirect_stdout(io.StringIO())

    def write_holder(self, holder, path=None, **extra):
        (path or self.lease).write_text(json.dumps(dict(
            holder=holder, project=str(self.proj), claimed_at="2026-12-01T10:00:00+01:00", generation=3, **extra)))

    def test_a_project_only_backend_holds_the_project_lease_and_releases_it(self):
        with self.quiet(), self.hold() as report:
            self.assertEqual([(x["lease"], x["action"]) for x in report["leases"]], [("project", "claimed")])
            self.assertEqual(report["recovery"], "zombie-aware")
            held = json.loads(self.lease.read_text())
            self.assertEqual(held["holder"]["pid"], self.me["pid"])
            self.assertFalse(self.premiere.exists(), "FableCut and MLT never touch the Premiere lease")
        self.assertFalse(self.lease.exists())
        self.assertEqual([e["event"] for e in self.events()], ["claim", "release"])

    def test_it_is_released_when_the_build_fails_and_a_lease_already_held_is_left_alone(self):
        with self.quiet():
            with self.assertRaises(RuntimeError):
                with self.hold():
                    raise RuntimeError("the build failed")
            self.assertFalse(self.lease.exists())
            self.assertIsNotNone(S.claim_one(self.lease, self.me, self.proj, "operator"))
            with self.hold() as report:
                self.assertEqual([x["action"] for x in report["leases"]], ["already-held"])
        self.assertTrue(self.lease.exists(), "a lease the operator claimed is not ours to release")

    def test_storage_guard_leaves_recovery_records_without_writing_to_replaced_state_path(self):
        state = self.lease.parent
        identity = state.lstat()
        detached = self.tmp / "detached-state"

        def verify():
            if not os.path.samestat(state.lstat(), identity):
                raise OSError("project state changed identity")

        with self.quiet(), self.assertRaisesRegex(safety.LeaseRefused, "lease release skipped"):
            with self.hold(storage_check=verify):
                state.rename(detached)
                state.mkdir()
        self.assertTrue((detached / self.lease.name).is_file())
        self.assertFalse(any(state.iterdir()))
        with self.assertRaisesRegex(OSError, "changed identity"):
            with self.hold(storage_check=verify):
                self.fail("acquired a lease on the replacement path")
        self.assertFalse(any(state.iterdir()))

    # ---- the gates of `session.py claim` apply to hold() too (one shared claim_gates)
    def test_an_unauthorised_environment_cannot_hold_and_nothing_is_written(self):
        self.authorise(False)
        with self.quiet(), self.assertRaises(safety.LeaseRefused) as cm:
            with self.hold():
                self.fail("the body must not run")
        self.assertIn("not-registered", str(cm.exception))
        self.assertFalse(self.lease.exists())
        self.assertEqual(self.events(), [])

    def test_another_session_open_in_the_project_blocks_the_hold(self):
        with mock.patch.object(S, "other_sessions", lambda project, env, strict=False: [
                {"pid": 4242, "harness": "codex", "cwd": str(self.proj)}]), \
                self.quiet(), self.assertRaises(safety.LeaseRefused) as cm:
            with self.hold():
                self.fail("the body must not run")
        self.assertIn("another session is open in this project", str(cm.exception))
        self.assertIn("pid 4242", str(cm.exception))
        self.assertFalse(self.lease.exists())

    def test_handoff_leftovers_block_until_cleared_and_clearing_is_logged(self):
        left = {"agents": [{"text": "a sub-agent", "from": {"pid": 1}, "at": "t", "old_format": False}],
                "continuations": []}
        patches = (mock.patch.object(S, "leftovers", lambda project: left),
                   mock.patch.object(S, "assess_leftovers", lambda l: (["agents: a sub-agent may still run"], None, "")),
                   mock.patch.object(S, "other_sessions", lambda project, env, strict=False: []))
        with patches[0], patches[1], patches[2], self.quiet():
            with self.assertRaises(safety.LeaseRefused) as cm:
                with self.hold():
                    self.fail("the body must not run")
            self.assertIn("handoffs left work running", str(cm.exception))
            self.assertFalse(self.lease.exists())
            with self.hold(outstanding_cleared=True) as report:
                self.assertEqual([x["action"] for x in report["leases"]], ["claimed"])
        self.assertIn("outstanding-cleared", [e["event"] for e in self.events()])

    def test_claim_and_hold_share_one_gate_function(self):
        calls = []
        (self.proj / "CLAUDE.md").write_text("a film project root")

        def gates(env, project, outstanding_cleared=False):
            calls.append(outstanding_cleared)
            return None, "BLOCKED: the shared gate said no"
        with mock.patch.object(S, "claim_gates", gates), self.quiet():
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                ns = argparse.Namespace(harness=None, project=str(self.proj), outstanding_cleared=True, premiere=False,
                                        note="n", acknowledge_inflight=False)
                self.assertEqual(S.cmd_claim(ns), 2)
            self.assertIn("the shared gate said no", out.getvalue())
            with self.assertRaises(safety.LeaseRefused) as cm:
                with self.hold():
                    self.fail("the body must not run")
            self.assertIn("the shared gate said no", str(cm.exception))
        self.assertEqual(calls, [True, False])
        self.assertFalse(self.lease.exists())

    def test_a_lease_this_session_already_holds_needs_no_new_gate(self):
        with self.quiet():
            self.assertIsNotNone(S.claim_one(self.lease, self.me, self.proj, "operator"))
            self.authorise(False)
            with self.hold() as report:
                self.assertEqual([x["action"] for x in report["leases"]], ["already-held"])

    # ---- two builds of one session do not drop each other's lease
    def test_overlapping_holds_of_one_session_release_only_when_the_last_leaves(self):
        with self.quiet():
            first, second = self.hold(), self.hold()
            first.__enter__()
            report = second.__enter__()
            self.assertEqual([x["action"] for x in report["leases"]], ["already-held"])
            first.__exit__(None, None, None)
            self.assertTrue(self.lease.exists(), "the second build is still running under it")
            self.assertEqual(json.loads(self.lease.read_text())["holder"]["pid"], self.me["pid"])
            second.__exit__(None, None, None)
            self.assertFalse(self.lease.exists(), "the last one out released what the first took")
            self.assertEqual([e["event"] for e in self.events()].count("release"), 1)
            left = sorted(f.name for f in (self.proj / ".film-editor" / "lease.holds").iterdir())
            self.assertEqual(left, [".lock"], "only the permanent lock file stays: no registration, no took marker")

    def test_the_registry_lock_is_never_unlinked(self):
        holds = self.proj / ".film-editor" / "lease.holds"
        with self.quiet():
            with self.hold():
                inode = (holds / ".lock").stat().st_ino
            self.assertEqual((holds / ".lock").stat().st_ino, inode)
            with self.hold():
                pass
            self.assertEqual((holds / ".lock").stat().st_ino, inode, "the same file serves every hold")

    def test_a_lock_file_swapped_after_it_was_opened_is_noticed_and_the_current_one_is_locked(self):
        holds_dir = self.proj / ".film-editor" / "lease.holds"
        opened, seen = [], []

        def swap_once(holds):
            opened.append(1)
            if len(opened) == 1:                         # someone replaces the lock file under an opener
                (holds_dir / ".lock").unlink()
                (holds_dir / ".lock").write_text("")

        def check(holds):
            seen.append(os.fstat(holds._lockfile.fileno()).st_ino == os.stat(holds_dir / ".lock").st_ino)
        with mock.patch.dict(safety._HOOKS, {"open": swap_once, "locked": check}), self.quiet(), self.hold():
            pass
        self.assertGreaterEqual(len(opened), 2, "the first attempt locked an orphaned file and was retried")
        self.assertTrue(seen and all(seen), "the critical section only ever ran on the file at the path")

    def test_three_holds_interleaved_around_a_leave_never_share_the_critical_section_or_lose_the_lease(self):
        """The reviewer's race: B is waiting on the registry lock while A leaves, then C arrives. A removed the lock
        file while B had it open, so B locked an orphaned file while C locked a new one, both were 'alone', C counted
        as last and released the lease under B's running build. Deterministic here with hooks at open, locked, tidy
        and register, over the real lease_state, claim_one and release_one."""
        ev = {n: threading.Event() for n in ("b_open", "c_open", "a_left", "a_in_tidy", "b_in", "c_in", "go_b", "go_c", "go_a")}
        state = {"inside": 0, "worst": 0, "errors": []}
        guard = threading.Lock()

        def hook(name, holds):
            who = threading.current_thread().name
            with guard:
                if name == "locked":
                    state["inside"] += 1
                    state["worst"] = max(state["worst"], state["inside"])
                if name == "unlocking":
                    state["inside"] -= 1
            if name == "open" and who in ("B", "C"):
                ev[who.lower() + "_open"].set()
            if name == "tidy" and who == "A":
                ev["a_in_tidy"].set()                 # A has left and released, and still holds the registry lock
                ev["b_open"].wait(5)                  # B holds the lock file open, waiting for A's lock
            if name == "locked" and who == "B":
                ev["c_open"].wait(5)                  # C is at the lock too before B lets go of it

        def body(name, entered, go):
            try:
                with self.hold():
                    entered.set()
                    go.wait(10)
            except BaseException as e:               # noqa: BLE001 - reported by the test thread
                state["errors"].append((name, repr(e)))
                entered.set()
        with mock.patch.dict(safety._HOOKS, {n: (lambda h, n=n: hook(n, h)) for n in
                                             ("open", "locked", "unlocking", "tidy", "register")}), self.quiet():
            a = threading.Thread(target=body, args=("A", ev["a_left"], ev["go_a"]), name="A")
            a.start()
            self.assertTrue(ev["a_left"].wait(10), "A is in its build")
            self.assertTrue(self.lease.exists())
            ev["a_left"].clear()
            b = threading.Thread(target=body, args=("B", ev["b_in"], ev["go_b"]), name="B")
            ev["go_a"].set()                              # A leaves ...
            # B may only arrive once A is inside its leave: if B got in first it would register and A would rightly
            # not release, which is a different (and correct) order that other tests cover. On a loaded runner the two
            # threads race, so the order is made explicit here instead of being left to the scheduler.
            self.assertTrue(ev["a_in_tidy"].wait(10), "A is leaving")
            b.start()                                     # ... while B is arriving at the lock
            a.join(10)
            c = threading.Thread(target=body, args=("C", ev["c_in"], ev["go_c"]), name="C")
            ev["b_open"].wait(5)
            c.start()
            self.assertTrue(ev["b_in"].wait(10) and ev["c_in"].wait(10), state["errors"])
            self.assertEqual(state["errors"], [])
            self.assertEqual(state["worst"], 1, "two holds were inside the registry's critical section at once")
            held = json.loads(self.lease.read_text())
            self.assertEqual(held["holder"]["pid"], self.me["pid"], "B and C are building under the lease")
            ev["go_b"].set()                              # B leaves while C still builds
            b.join(10)
            self.assertTrue(self.lease.exists(), "C is still building: B is not the last out")
            ev["go_c"].set()
            c.join(10)
        self.assertFalse(self.lease.exists(), "the last one out released it")
        self.assertEqual(state["worst"], 1)
        self.assertEqual([e["event"] for e in self.events()].count("release"), 2,
                         "once when A left alone, once when C did: never under a running build")

    def stale_took_then_operator_claim(self):
        """A build took the lease and died without running its finally (SIGKILL, OOM): `took` and a dead .hold are
        left. The operator then reclaims the lease with `session.py claim`, which knows nothing of lease.holds/."""
        holds = self.proj / ".film-editor" / "lease.holds"
        holds.mkdir(parents=True)
        (holds / "took").write_text("dead-build")
        (holds / "dead-build.hold").write_text(json.dumps({"pid": gone_pid()}))
        self.assertIsNotNone(S.claim_one(self.lease, self.me, self.proj, "the build that died"))
        self.assertIsNotNone(S.claim_one(self.lease, self.me, self.proj, "operator reclaims"))
        return holds

    def test_a_stale_took_marker_never_releases_a_lease_the_operator_reclaimed(self):
        holds = self.stale_took_then_operator_claim()
        self.assertFalse((holds / "took").exists(), "a claim is a new owner: the old marker is cleared")
        with self.quiet(), self.hold() as report:
            self.assertEqual([x["action"] for x in report["leases"]], ["already-held"])
        self.assertTrue(self.lease.exists(), "the operator's lease is still there after the build")
        self.assertEqual(json.loads(self.lease.read_text())["note"], "operator reclaims")
        self.assertNotIn("release", [e["event"] for e in self.events()])

    def test_the_hold_itself_discards_a_stale_marker_even_if_the_claim_did_not_clear_it(self):
        with mock.patch.object(S, "clear_hold_marker", lambda path: None):
            holds = self.stale_took_then_operator_claim()
        self.assertTrue((holds / "took").exists(), "the claim side was disabled for this test")
        with self.quiet(), self.hold() as report:
            self.assertEqual([x["action"] for x in report["leases"]], ["already-held"])
        self.assertTrue(self.lease.exists(), "no live hold was using it, so the stale marker is not believed")

    def test_a_live_hold_keeps_its_marker_when_another_build_joins(self):
        with self.quiet():
            first, second = self.hold(), self.hold()
            first.__enter__()
            second.__enter__()
            self.assertTrue((self.proj / ".film-editor" / "lease.holds" / "took").exists())
            second.__exit__(None, None, None)
            first.__exit__(None, None, None)
        self.assertFalse(self.lease.exists(), "the build that took it still releases it")

    def test_a_hold_that_died_does_not_keep_the_lease_forever(self):
        with self.quiet():
            with self.hold():
                holds = self.proj / ".film-editor" / "lease.holds"
                (holds / "deadbeef.hold").write_text(json.dumps({"pid": gone_pid()}))
            self.assertFalse(self.lease.exists(), "a crashed build's registration is ignored and pruned")

    def test_a_lease_the_operator_took_is_never_released_by_an_overlapping_hold(self):
        with self.quiet():
            self.assertIsNotNone(S.claim_one(self.lease, self.me, self.proj, "operator"))
            first, second = self.hold(), self.hold()
            first.__enter__()
            second.__enter__()
            first.__exit__(None, None, None)
            second.__exit__(None, None, None)
            self.assertTrue(self.lease.exists())

    def test_the_project_is_resolved_so_a_relative_or_linked_path_names_one_lease(self):
        link = self.tmp / "link-to-film"
        link.symlink_to(self.proj)
        with self.quiet(), safety.hold(self.ms["fablecut"], link) as report:
            self.assertEqual([x["action"] for x in report["leases"]], ["claimed"])
            self.assertTrue(self.lease.exists())
            with safety.hold(self.ms["fablecut"], self.proj) as again:
                self.assertEqual([x["action"] for x in again["leases"]], ["already-held"])
        self.assertFalse(self.lease.exists())

    def test_a_live_holder_blocks_the_build_and_nothing_changes(self):
        other = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (other.kill(), other.wait()))
        time.sleep(0.2)
        self.write_holder({"pid": other.pid, "pid_started": started(other.pid), "harness": "codex", "config_dir": "~/.codex"},
                          heartbeat_at="2020-01-01T00:00:00+00:00")
        before = self.lease.read_bytes()
        with self.quiet(), self.assertRaises(safety.LeaseRefused) as cm:
            with self.hold():
                self.fail("the body must not run")
        self.assertIn("session.py recover", str(cm.exception))
        self.assertIn("Nothing was taken or stopped", str(cm.exception))
        self.assertEqual(self.lease.read_bytes(), before, "a stale heartbeat never overrides a live holder")
        self.assertTrue(other.poll() is None, "and nothing was signalled")

    def test_a_zombie_holder_is_recovered_by_the_zombie_aware_path_and_nothing_is_killed(self):
        with Zombie() as z:
            self.write_holder({"pid": z.pid, "pid_started": started(z.pid), "harness": "codex", "config_dir": "~/.codex"})
            with self.quiet(), self.hold() as report:
                self.assertEqual([x["action"] for x in report["leases"]], ["taken-over-stale"])
                self.assertEqual(json.loads(self.lease.read_text())["holder"]["pid"], self.me["pid"])
            takeover = [e for e in self.events() if e["event"] == "takeover-stale"][0]
            self.assertIn("zombie", takeover["reason"])
            self.assertTrue(S.sh("ps", "-o", "pid=", "-p", str(z.parent.pid)), "the zombie's parent was left running")
            z.parent.stdout.close()

    def test_unconfirmed_native_operations_hold_the_claim_back_until_acknowledged(self):
        (self.proj / ".film-editor" / "builds" / "Film v01.jsonl").write_text(
            json.dumps({"ev": "intent", "key": "p:b", "t": "2026-12-01T10:02:00"}) + "\n")
        self.write_holder({"pid": gone_pid(), "pid_started": "x", "harness": "codex"})
        before = self.lease.read_bytes()
        with self.quiet(), self.assertRaises(safety.LeaseRefused):
            with self.hold():
                self.fail("held back")
        self.assertEqual(self.lease.read_bytes(), before)
        with self.quiet(), self.hold(acknowledge_inflight=True) as report:
            self.assertEqual([x["action"] for x in report["leases"]], ["taken-over-stale"])
        self.assertEqual([o["key"] for o in self.events()[0]["inflight"]], ["p:b"])

    def test_without_an_identifiable_session_no_lease_is_written(self):
        self.me = dict(self.me, pid=None, pid_started=None)
        with self.quiet(), self.hold() as report:
            self.assertEqual([x["action"] for x in report["leases"]], ["checked-only"])
            self.assertFalse(self.lease.exists(), "a lease nobody could own or release is never written")
        other = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (other.kill(), other.wait()))
        time.sleep(0.2)
        self.write_holder({"pid": other.pid, "pid_started": started(other.pid)})
        with self.quiet(), self.assertRaises(safety.LeaseRefused):
            with self.hold():
                self.fail("held")
        self.write_holder({"pid": gone_pid(), "pid_started": "x"})
        with self.quiet(), self.assertRaises(safety.LeaseRefused):
            with self.hold():
                self.fail("a stale lease needs a session to take it over")

    def test_premiere_needs_the_application_lease_and_hold_only_verifies_it(self):
        with self.quiet(), self.assertRaises(safety.LeaseRefused) as cm:
            with self.hold("premiere-native"):
                self.fail("no Premiere lease is held")
        self.assertIn("not held by this session", str(cm.exception))
        self.assertFalse(self.premiere.exists(), "hold never claims the application lease")
        self.assertFalse(self.lease.exists(), "and took nothing else on the way")
        with self.quiet():
            S.claim_one(self.premiere, self.me, self.proj, "operator")
            with self.hold("premiere-native") as report:
                self.assertEqual([(x["lease"], x["action"]) for x in report["leases"]],
                                 [("project", "claimed"), ("premiere", "verified-held")])
            self.assertTrue(self.premiere.exists(), "the operator's Premiere lease is untouched")
            self.assertFalse(self.lease.exists())

    def test_a_backend_that_needs_no_lease_does_not_even_read_the_session(self):
        with mock.patch.object(S, "environment", side_effect=AssertionError("must not be read")):
            with self.hold("resolve-import") as report:
                self.assertEqual(report["leases"], [])

    def test_the_requirements_name_the_real_lease_files(self):
        self.assertEqual([(r["name"], r["path"]) for r in safety.lease_requirements(self.ms["fablecut"], self.proj)],
                         [("project", S.lease_path(self.proj))])
        self.assertEqual([(r["name"], r["scope"]) for r in safety.lease_requirements(self.ms["premiere-native"], self.proj)],
                         [("project", "project"), ("premiere", "application")])
        self.assertEqual(safety.lease_requirements(self.ms["resolve-import"], self.proj), [])


class Build(unittest.TestCase):
    """The independent build holds the lease its backend's contract names, and records what it held."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-safety-build-"))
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
        self.me_proc = subprocess.Popen(["sleep", "120"])
        self.addCleanup(lambda: (self.me_proc.kill(), self.me_proc.wait()))
        time.sleep(0.2)
        self.me = {"pid": self.me_proc.pid, "pid_started": started(self.me_proc.pid), "harness": "claude-code",
                   "config_dir": "c", "account": "a", "thread_id": None, "server_pid": None,
                   "workstation": os.uname().nodename}
        self.register = self.tmp / "environments.json"
        self.register.write_text(json.dumps({"environments": [
            {"harness": "claude-code", "config_dir": "c", "account": "a", "label": "test", "basis": "scratch test"}]}))

    def build(self, *extra):
        melt = self.tmp / "melt"
        melt.touch()

        def measured(cmd, backend, label, folder, outputs=(), gate=None, version=None):
            if label == "stage":
                Path(cmd[cmd.index("--out") + 1]).write_text(json.dumps(
                    {"ok": True, "artifacts": [str(folder / "timeline.kdenlive")], "media": "original"}))
            return {"exit_code": 0}, folder / f"{label}.receipt.json"
        argv = ["build", "--production", str(self.production), "--sources", str(self.src), "--project", str(self.project),
                "--artifacts", str(self.out), "--backend", "kdenlive-mlt", "--melt", str(melt),
                "--conform", "off", *extra]
        with mock.patch.object(S, "environment", lambda override=None: self.me), \
                mock.patch.object(S, "REGISTER", self.register), mock.patch.object(S, "DATA", self.tmp), \
                mock.patch.object(S, "OUTSTANDING", self.tmp / "outstanding.json"), \
                mock.patch.object(ib, "measured", measured), mock.patch.object(ib, "find_melt", return_value=str(melt)), \
                mock.patch.object(ib, "melt_versions", return_value=("26.08.3", "7.43.0")), \
                mock.patch.object(ib, "intent_refusals", return_value=([], [])), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = ib.main(argv)
        results = sorted(self.out.glob("*/*.result.json"))
        return rc, (json.loads(results[-1].read_text()) if results else None)

    def test_the_result_records_the_contract_it_ran_under_and_what_it_held(self):
        rc, rec = self.build()
        self.assertEqual(rc, 0)
        self.assertEqual([(x["lease"], x["action"]) for x in rec["safety"]["held"]["leases"]], [("project", "claimed")])
        contract = rec["safety"]["contract"]
        self.assertEqual((contract["lease"]["project"], contract["lease"]["application"]), (True, None))
        self.assertEqual((contract["checkpoint"], contract["lease"]["recovery"]), ("project-file", "zombie-aware"))
        self.assertIn("kdenlive_readback", contract["readback"])
        self.assertEqual(set(contract["retention"]), {"project-file", "editable-sources", "receipts"})
        self.assertIn(contract["status"], backends.TECHNICAL_STATUS)
        self.assertFalse((self.project / ".film-editor" / "lease.json").exists(), "released after the build")

    def test_another_live_session_blocks_the_build_before_anything_is_written(self):
        other = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (other.kill(), other.wait()))
        time.sleep(0.2)
        lease = self.project / ".film-editor" / "lease.json"
        lease.parent.mkdir(parents=True)
        lease.write_text(json.dumps({"holder": {"pid": other.pid, "pid_started": started(other.pid), "harness": "codex",
                                                "config_dir": "~/.codex", "workstation": os.uname().nodename},
                                     "project": str(self.project), "generation": 1,
                                     "claimed_at": "2026-12-01T10:00:00+01:00"}))
        rc, rec = self.build()
        self.assertEqual((rc, rec), (3, None))
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertFalse((self.project / "editing" / "backend.json").exists(), "no backend choice was recorded either")


class RealStateGuard(unittest.TestCase):
    """#70: a test can never take a real lease. Under unittest the data home is a temp folder; and should anything
    point at the real home anyway, the writers refuse instead of writing."""

    def setUp(self):
        self.fake = Path(tempfile.mkdtemp(prefix="fe-fake-real-"))
        self.addCleanup(shutil.rmtree, self.fake, ignore_errors=True)
        patch = mock.patch.object(splice_home, "real_homes", lambda: [self.fake / ".splice87", self.fake / ".film-editor"])
        patch.start()
        self.addCleanup(patch.stop)
        self.lease = self.fake / ".film-editor" / "premiere-lease.json"
        self.env = {"harness": "claude-code", "config_dir": "c", "account": "a", "pid": os.getpid(),
                    "pid_started": started(os.getpid()), "workstation": os.uname().nodename}

    def test_the_data_home_of_this_process_is_not_the_real_one(self):
        self.assertTrue(splice_home.under_test())
        real = [Path(os.path.realpath(h)) for h in
                (Path(os.path.expanduser("~/.splice87")), Path(os.path.expanduser("~/.film-editor")))]
        for path in (S.PREMIERE_LEASE, S.OUTSTANDING, S.REGISTER, S.application_lease_path("premiere")):
            for r in real:
                self.assertNotIn(r, [Path(os.path.realpath(path)), *Path(os.path.realpath(path)).parents], str(path))

    def test_a_path_inside_the_real_home_is_refused_under_test(self):
        for p in (self.lease, self.fake / ".splice87" / "leases" / "x.json", self.fake / ".splice87"):
            with self.assertRaises(RuntimeError) as cm:
                splice_home.refuse_real_state(p)
            self.assertIn("real data home", str(cm.exception))
        splice_home.refuse_real_state(self.fake / "elsewhere" / "lease.json")
        splice_home.refuse_real_state(self.fake / ".splice87-backup" / "x.json")

    def test_every_lease_writer_refuses_it_and_nothing_is_created(self):
        for call in (lambda: S.save(self.lease, {"x": 1}),
                     lambda: S.claim_one(self.lease, self.env, self.fake, "test"),
                     lambda: S.release_one(self.lease, self.env, self.fake),
                     lambda: adobe_common.atomic_json(self.lease, {"x": 1}),
                     lambda: S.locked(self.lease).__enter__()):
            with self.assertRaises(RuntimeError):
                call()
        self.assertFalse((self.fake / ".film-editor").exists())

    def test_a_symlink_into_the_real_home_does_not_hide_it(self):
        real = self.fake / ".splice87"
        real.mkdir()
        link = self.fake / "innocent"
        link.symlink_to(real)
        with self.assertRaises(RuntimeError):
            splice_home.refuse_real_state(link / "lease.json")

    def test_a_deliberate_native_run_opts_out_and_so_does_anything_outside_a_test(self):
        with mock.patch.dict(os.environ, {"SPLICE87_ALLOW_REAL_HOME": "1", "SPLICE87_NATIVE": "1"}):
            self.assertFalse(splice_home.under_test())
            splice_home.refuse_real_state(self.lease)
        with mock.patch.object(splice_home, "under_test", lambda: False):
            splice_home.refuse_real_state(self.lease)

    def test_an_allow_variable_inherited_from_the_shell_does_not_lift_the_guard_under_unittest(self):
        env = {k: v for k, v in os.environ.items() if k != "SPLICE87_NATIVE"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.dict(os.environ, {"SPLICE87_ALLOW_REAL_HOME": "1"}):
            self.assertTrue(splice_home.under_test())
            with self.assertRaises(RuntimeError):
                splice_home.refuse_real_state(self.lease)

    def test_a_differently_cased_spelling_of_the_real_home_is_the_real_home(self):
        real = self.fake / ".splice87"
        real.mkdir()
        shouted = self.fake / ".Splice87" / "premiere-lease.json"
        on_this_volume_same = os.path.exists(self.fake / ".Splice87")
        if sys.platform != "darwin" and not on_this_volume_same:
            self.skipTest("a case-sensitive volume names a different folder")
        with self.assertRaises(RuntimeError):
            splice_home.refuse_real_state(shouted)
        self.assertFalse(shouted.exists())

    @unittest.skipUnless(sys.platform == "darwin", "macOS volumes fold case by default")
    def test_case_folding_holds_even_before_the_real_home_exists(self):
        with self.assertRaises(RuntimeError):
            splice_home.refuse_real_state(self.fake / ".SPLICE87" / "lease.json")
        with self.assertRaises(RuntimeError):
            splice_home.refuse_real_state(self.fake / ".Film-Editor" / "x" / "index.json")
        self.assertFalse((self.fake / ".SPLICE87").exists())

    def test_the_marker_is_exported_when_an_explicit_home_decides(self):
        with mock.patch.dict(os.environ, {"FILM_EDITOR_HOME": str(self.fake / "elsewhere")}):
            os.environ.pop("SPLICE87_TEST_ISOLATION", None)
            splice_home.data_home()
            self.assertEqual(os.environ.get("SPLICE87_TEST_ISOLATION"), "1")

    def test_an_account_the_password_database_cannot_name_does_not_crash_the_guard(self):
        with mock.patch.object(splice_home.pwd, "getpwuid", side_effect=KeyError("no such uid")):
            homes = splice_home.real_homes()
        self.assertEqual([h.name for h in homes], [".splice87", ".film-editor"])

    def test_an_explicit_real_home_variable_cannot_get_a_test_a_real_lease(self):
        real = self.fake / ".splice87"
        with mock.patch.dict(os.environ, {"FILM_EDITOR_HOME": str(real)}):
            self.assertEqual(splice_home.data_home(), real)
            with self.assertRaises(RuntimeError):
                S.save(splice_home.data_home() / "premiere-lease.json", {"x": 1})

    def test_every_test_module_that_takes_leases_runs_isolated(self):
        """A static guard: a test file that claims, holds or writes leases must be a unittest module (so it gets the
        isolated home) and may not opt out of isolation. The native scripts under tests/native are opt-in and
        guarded by native_guard, and are never named test_*."""
        touching = re.compile(r"claim_one|PREMIERE_LEASE|application_lease_path|safety\.hold|application_operation|"
                              r"session\.py[\"',\s]+[^\n]*claim")
        offending, seen = [], []
        for path in sorted((SKILL / "tests").glob("test_*.py")):
            text = path.read_text(encoding="utf-8")
            if not touching.search(text) or path.name == Path(__file__).name:
                continue
            seen.append(path.name)
            isolated = "import unittest" in text or "fe_testkit" in text
            opted_out = "SPLICE87_ALLOW_REAL_HOME" in text or re.search(r"Path\.home\(\)[^\n]*(\.film-editor|\.splice87)", text)
            if not isolated or (opted_out and path.name != "test_isolation.py"):    # that one tests the opt-out itself
                offending.append(path.name)
        self.assertTrue({"test_lease_recovery.py", "test_build_resume.py", "test_adobe_common.py"} <= set(seen), seen)
        self.assertEqual(offending, [], "these tests could take a real lease")


if __name__ == "__main__":
    unittest.main()
