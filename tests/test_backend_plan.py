#!/usr/bin/env python3
"""backend_plan.py and references/backends/*.json: manifests honour the contract, discovery finds fake backends in temp
dirs and PATH without launching anything, capability negotiation, refusals with reasons, the recorded backend is never
changed silently, and splice.py doctor/status show the result. No app, no network, temp home.

    python3 tests/test_backend_plan.py
"""
import json
import os
import threading
from unittest import mock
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
import backend_plan as bp  # noqa: E402
import production_model as pm  # noqa: E402

ENV = ModuleEnv.temp_home(prefix="fe-backend-plan-home-")
IDS = {"premiere-native", "fablecut", "kdenlive-mlt", "web-render", "kit-swift", "ffmpeg-composite", "resolve-import"}
FIXTURE = SKILL / "tests" / "fixtures" / "benchmark001_edit.json"


def setUpModule():
    ENV.apply()


def tearDownModule():
    home = ENV["FILM_EDITOR_HOME"]
    ENV.restore()
    shutil.rmtree(home, ignore_errors=True)


class Fake(unittest.TestCase):
    """A fake machine: a PATH folder and an application folder, both under a temp dir."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-bp-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.bin, self.apps, self.marker = self.tmp / "bin", self.tmp / "apps", self.tmp / "launched"
        self.bin.mkdir()
        self.apps.mkdir()
        self.manifests = bp.load_manifests()

    def tool(self, name, version="1.0"):
        p = self.bin / name
        # records any call that is not a version query: discovery must never run anything else
        p.write_text(f'#!/bin/sh\ncase "$1" in -version|--version) echo "{name} version {version}";;'
                     f' *) echo launched >> "{self.marker}";; esac\n')
        p.chmod(0o755)

    def app(self, folder, with_melt=False):
        d = self.apps / folder
        (d / "Contents" / "MacOS").mkdir(parents=True)
        gui = d / "Contents" / "MacOS" / "gui"
        gui.write_text(f'#!/bin/sh\necho launched >> "{self.marker}"\n')
        gui.chmod(0o755)
        if with_melt:
            m = d / "Contents" / "MacOS" / "melt"
            m.write_text(f'#!/bin/sh\ncase "$1" in --version) echo "melt 7.43.0";; *) echo launched >> "{self.marker}";; esac\n')
            m.chmod(0o755)

    @property
    def env(self):
        return {"PATH": str(self.bin), "HOME": str(self.tmp), "SPLICE87_APP_DIRS": str(self.apps)}

    def disc(self, versions=False):
        return bp.discover(self.env, versions=versions)

    def production(self, **over):
        return json.loads(FIXTURE.read_text()) | over


class Manifests(unittest.TestCase):
    def test_all_seven_exist_and_honour_the_contract(self):
        ms = bp.load_manifests()
        self.assertEqual(set(ms), IDS)
        for bid, m in ms.items():
            self.assertEqual(bp.validate_manifest(m), [], bid)
            self.assertEqual(m["id"], bid)

    def test_status_words_are_exactly_the_vocabulary(self):
        self.assertEqual(bp.VALIDATION, ("researched", "implemented", "fake-connector-tested", "synthetic-tested",
                                         "render-validated", "native-tested", "production-proven"))
        used = set()
        for m in bp.load_manifests().values():
            used |= {o["validation"] for o in m["ops"]["supported"]}
            used |= {c["validation"] for k in ("native_editing", "rendering") for c in m[k]}
        self.assertLessEqual(used, set(bp.VALIDATION))

    def test_route_and_approval_evidence_are_validated_independently(self):
        manifest = bp.load_manifests()["premiere-native"]
        op = manifest["ops"]["supported"][0]
        op.update(route="mcp", approval={"status": "director-approved", "evidence": ["record.json"]})
        self.assertEqual(bp.validate_manifest(manifest), [])
        op.update(route="unavailable", approval={"status": "director-approved"})
        self.assertTrue(any("approval" in p or "director-approved" in p for p in bp.validate_manifest(manifest)))
        self.assertTrue(any("route" in p for p in bp.validate_manifest(manifest)))

    def test_nothing_is_claimed_production_proven_without_evidence(self):
        for m in bp.load_manifests().values():
            for o in m["ops"]["supported"]:
                self.assertTrue(o["evidence"], (m["id"], o["op"]))
                self.assertNotEqual(o["validation"], "production-proven", (m["id"], o["op"]))

    def test_resolve_is_a_manual_import_target_only(self):
        m = bp.load_manifests()["resolve-import"]
        self.assertEqual(m["kind"], "exporter")
        self.assertEqual(m["role"], "import")
        self.assertEqual(m["validation"]["overall"], "researched")
        self.assertTrue(any("21.1" in o["reason"] for o in m["ops"]["unsupported"]))

    def test_kdenlive_does_not_claim_gui_editing(self):
        m = bp.load_manifests()["kdenlive-mlt"]
        gui = {c["capability"]: c["validation"] for c in m["native_editing"]}
        self.assertEqual(gui["hand editing / reopen persistence"], "researched")
        self.assertNotIn("native-tested", gui.values())

    def test_operations_used_are_in_the_shared_vocabulary(self):
        base = set(pm.BASE_OPS)
        for m in bp.load_manifests().values():
            for o in m["ops"]["supported"] + m["ops"]["unsupported"]:
                self.assertTrue(o["op"] in base or o["op"].startswith("transition.") or "." not in o["op"]
                                or o["op"].startswith(("native.", "title-")), (m["id"], o["op"]))


class Discovery(Fake):
    def test_empty_machine_has_nothing_available(self):
        d = self.disc()
        self.assertTrue(all(r["status"] != "available" for r in d.values()))
        self.assertEqual(d["resolve-import"]["status"], "missing")
        self.assertFalse(self.marker.exists())

    def test_finds_tools_on_path_with_versions_and_launches_nothing_else(self):
        for t in ("ffmpeg", "ffprobe", "swiftc"):
            self.tool(t, "9.9")
        d = self.disc()
        self.assertIsNone(next(x for x in d["ffmpeg-composite"]["dependencies"] if x["name"] == "ffmpeg")["version"])
        d = self.disc(versions=True)
        self.assertEqual(d["ffmpeg-composite"]["status"], "available")
        self.assertEqual(d["kit-swift"]["status"], "available")
        ff = next(x for x in d["ffmpeg-composite"]["dependencies"] if x["name"] == "ffmpeg")
        self.assertEqual(ff["path"], str(self.bin / "ffmpeg"))
        self.assertIn("9.9", ff["version"])
        self.assertFalse(self.marker.exists(), "discovery ran something other than --version")

    def test_apps_are_found_by_folder_and_never_launched(self):
        self.tool("ffmpeg")
        self.app("Adobe Premiere Pro 2026/Adobe Premiere Pro 2026.app")
        self.app("Kdenlive.app", with_melt=True)
        self.tool("python3")
        d = self.disc(versions=True)
        self.assertEqual(d["premiere-native"]["status"], "available")
        pre = next(x for x in d["premiere-native"]["dependencies"] if x["name"] == "Adobe Premiere Pro")
        self.assertIsNone(pre["version"])               # a GUI app's version is never queried
        self.assertEqual(d["kdenlive-mlt"]["status"], "available")
        kd = next(x for x in d["kdenlive-mlt"]["dependencies"] if x["name"] == "Kdenlive")
        self.assertIn("7.43.0", kd["version"])          # the bundled command line melt, not the GUI executable
        self.assertFalse(self.marker.exists())

    def test_partial_names_what_is_missing(self):
        self.tool("ffmpeg")
        self.tool("node")
        d = self.disc()
        self.assertEqual(d["web-render"]["status"], "partial")
        self.assertIn("Google Chrome", d["web-render"]["missing"])

    def test_fablecut_needs_its_checkout_from_the_environment(self):
        for t in ("ffmpeg", "node"):
            self.tool(t)
        self.app("Google Chrome.app")
        self.assertEqual(self.disc()["fablecut"]["missing"], ["FableCut checkout"])
        co = self.tmp / "fablecut"
        co.mkdir()
        (co / "server.js").write_text("")
        d = bp.discover({**self.env, "SPLICE87_FABLECUT_DIR": str(co)})
        self.assertEqual(d["fablecut"]["status"], "available")

    def test_strategy_in_plain_words(self):
        s = bp.strategy(self.disc())
        self.assertEqual(s["ready"], [])
        self.assertIn("ffmpeg", s["recommended"])
        self.tool("ffmpeg")
        self.tool("ffprobe")
        self.tool("swiftc")
        s = bp.strategy(self.disc())
        self.assertIn("No editor is installed", s["recommended"])
        self.assertTrue(all(m["why"] for m in s["missing"]))


class Planning(Fake):
    def machine(self, *names):
        for t in ("ffmpeg", "ffprobe", "swiftc", "node", "python3"):
            self.tool(t)
        if "premiere" in names:
            self.app("Adobe Premiere Pro 2026/Adobe Premiere Pro 2026.app")
        if "kdenlive" in names:
            self.app("Kdenlive.app", with_melt=True)
        return self.disc()

    def plan(self, disc, **kw):
        return bp.plan(self.production(), disc, self.manifests, **kw)

    def test_premiere_takes_what_it_can_and_engines_do_the_rest(self):
        p = self.plan(self.machine("premiere"))
        self.assertEqual(p["primary"]["backend"], "premiere-native")
        by = p["summary"]["by_backend"]
        self.assertGreater(by["premiere-native"], 0)
        self.assertGreater(by["kit-swift"], 0)               # titles and maps as overlays, not Premiere text
        titles = [e for e in p["elements"] if e["op"] == "title"]
        self.assertTrue(titles and all(e["backend"] == "kit-swift" and e["placed_by"] == "premiere-native"
                                       and e["editability"] == "rendered-overlay" for e in titles))
        # not the lowest common denominator: native picks stay native
        self.assertTrue(any(e["backend"] == "premiere-native" and e["editability"] == "native" for e in p["elements"]))

    def test_unsupported_work_is_refused_with_a_reason_not_dropped(self):
        p = self.plan(self.machine("premiere"))
        self.assertFalse(p["ok"])
        ops = {r["op"] for r in p["refused"]}
        self.assertIn("reframe.follow", ops)
        self.assertIn("matte", ops)
        self.assertTrue(all(r["reason"] for r in p["refused"]))
        self.assertTrue(all(r["op"] != "marker" for r in p["refused"]))       # markers are skipped, not refused
        self.assertTrue(any(s["op"] == "marker" for s in p["skipped"]))

    def test_no_machine_no_plan(self):
        with self.assertRaises(bp.PlanError):
            self.plan(self.disc())

    def test_researched_only_capabilities_are_not_offered(self):
        p = self.plan(self.machine(), assume=["fablecut"], prefer="fablecut")
        self.assertTrue(p["ok"])
        strict = self.plan(self.machine(), assume=["fablecut"], prefer="fablecut", min_validation="native-tested")
        self.assertFalse(strict["ok"])
        self.assertTrue(any("only render-validated" in r["reason"] for r in strict["refused"]))

    def test_prefer_unavailable_backend_refuses_without_falling_back(self):
        d = self.machine("premiere")
        with self.assertRaises(bp.PlanError) as cm:
            self.plan(d, prefer="kdenlive-mlt")
        self.assertIn("not available", str(cm.exception))
        self.assertIn("will not fall back", str(cm.exception))

    def test_import_target_cannot_be_primary(self):
        with self.assertRaises(bp.PlanError):
            self.plan(self.machine(), prefer="resolve-import", assume=["resolve-import"])

    def test_assume_is_labelled(self):
        p = self.plan(self.machine(), prefer="fablecut", assume=["fablecut"])
        self.assertEqual(p["assumed"], ["fablecut"])

    def test_recorded_element_editability_is_never_degraded(self):
        doc = self.production()
        doc["titles"][0]["editability"] = "native-parametric"
        p = bp.plan(doc, self.machine("premiere"), self.manifests)
        row = next(r for r in p["refused"] if r["id"] == doc["titles"][0]["id"] and r["op"] == "title")
        self.assertIn("reduce the recorded editability", json.dumps(row["tried"]))

    def test_invalid_production_is_refused(self):
        with self.assertRaises(bp.PlanError):
            bp.plan({"width": 1}, self.machine("premiere"), self.manifests)


class Recorded(Fake):
    def setUp(self):
        super().setUp()
        for t in ("ffmpeg", "ffprobe", "swiftc", "node", "python3"):
            self.tool(t)
        self.app("Adobe Premiere Pro 2026/Adobe Premiere Pro 2026.app")
        self.app("Kdenlive.app", with_melt=True)
        self.root = self.tmp / "film"
        (self.root / "editing").mkdir(parents=True)
        self.d = self.disc()

    def sel(self, backend, **kw):
        return bp.select(self.root, backend, self.d, self.manifests, **kw)

    def test_plan_never_writes_and_select_is_the_only_writer(self):
        bp.plan(self.production(), self.d, self.manifests)
        self.assertFalse(bp.choice_path(self.root).exists())
        doc, wrote = self.sel("premiere-native", reason="the director's choice")
        self.assertTrue(wrote)
        self.assertEqual(bp.read_choice(self.root)["backend"], "premiere-native")
        self.assertEqual(json.loads(bp.choice_path(self.root).read_text())["schema"], bp.CHOICE_SCHEMA)

    def test_changing_the_recorded_backend_needs_a_reason(self):
        self.sel("premiere-native")
        before = bp.choice_path(self.root).read_text()
        with self.assertRaises(bp.PlanError) as cm:
            self.sel("kdenlive-mlt")
        self.assertIn("--change-backend", str(cm.exception))
        self.assertEqual(bp.choice_path(self.root).read_text(), before)          # untouched
        with self.assertRaises(bp.PlanError):
            bp.plan(self.production(), self.d, self.manifests, prefer="kdenlive-mlt",
                    recorded=bp.read_choice(self.root))
        doc, wrote = self.sel("kdenlive-mlt", change_reason="Premiere licence lapsed")
        self.assertTrue(wrote)
        self.assertEqual(doc["backend"], "kdenlive-mlt")
        self.assertEqual(doc["history"][0]["backend"], "premiere-native")
        self.assertEqual(doc["history"][0]["change_reason"], "Premiere licence lapsed")

    def test_plan_follows_the_recorded_backend_and_does_not_switch_when_it_vanishes(self):
        self.sel("kdenlive-mlt")
        rec = bp.read_choice(self.root)
        p = bp.plan(self.production(), self.d, self.manifests, recorded=rec)
        self.assertEqual(p["primary"]["backend"], "kdenlive-mlt")
        self.assertIn("recorded", p["primary"]["source"])
        shutil.rmtree(self.apps / "Kdenlive.app")
        with self.assertRaises(bp.PlanError):
            bp.plan(self.production(), self.disc(), self.manifests, recorded=rec)
        self.assertEqual(bp.read_choice(self.root)["backend"], "kdenlive-mlt")

    def test_plan_with_a_change_reason_reports_it_but_still_does_not_write(self):
        self.sel("premiere-native")
        before = bp.choice_path(self.root).read_text()
        p = bp.plan(self.production(), self.d, self.manifests, prefer="kdenlive-mlt",
                    recorded=bp.read_choice(self.root), change_reason="trial")
        self.assertIn("change from premiere-native", p["primary"]["source"])
        self.assertEqual(bp.choice_path(self.root).read_text(), before)

    def test_select_refuses_unknown_unavailable_and_import_targets(self):
        for name in ("nope", "web-render", "resolve-import"):
            with self.assertRaises(bp.PlanError, msg=name):
                self.sel(name)
        self.assertFalse(bp.choice_path(self.root).exists())

    def test_same_backend_again_is_a_no_op(self):
        self.sel("premiere-native")
        _, wrote = self.sel("premiere-native")
        self.assertFalse(wrote)

    def test_corrupt_choice_is_reported_not_overwritten(self):
        bp.choice_path(self.root).write_text("{not json")
        with self.assertRaises(bp.PlanError):
            self.sel("premiere-native")
        self.assertEqual(bp.choice_path(self.root).read_text(), "{not json")


class NoProgramRuns(Fake):
    """Plain discovery, doctor, plan and select execute no program (a /usr/bin shim can open an installer)."""

    def boom(self, *a, **k):
        self.calls.append(a[0] if a else k)
        raise AssertionError("a program was executed: %r" % (a[:1],))

    def setUp(self):
        super().setUp()
        self.calls = []
        for t in ("ffmpeg", "ffprobe", "swiftc", "node", "python3"):
            self.tool(t)
        self.app("Kdenlive.app", with_melt=True)
        bp._VERSION_CACHE.clear()

    def patched(self):
        import contextlib
        st = contextlib.ExitStack()
        for n in ("run", "Popen", "check_output", "call", "check_call"):
            st.enter_context(mock.patch.object(subprocess, n, self.boom))
        st.enter_context(mock.patch.object(os, "system", self.boom))
        return st

    def test_discover_plan_select_run_nothing(self):
        root = self.tmp / "film"
        (root / "editing").mkdir(parents=True)
        with self.patched():
            d = self.disc()
            bp.strategy(d)
            bp.plan(self.production(), d, self.manifests, prefer="kdenlive-mlt")
            bp.select(root, "kdenlive-mlt", d, self.manifests)
        self.assertEqual(self.calls, [])

    def test_plain_doctor_runs_nothing(self):
        sys.path.insert(0, str(SKILL / "scripts"))
        import splice
        self.tool("git")
        self.tool("gh")
        roots = self.tmp / "pinned-roots.json"
        roots.write_text(json.dumps({"roots": [{"path": str(self.tmp), "kind": "internal", "volume_uuid": "test"}]}))
        env = self.env | {"FILM_EDITOR_HOME": str(self.tmp / "data"), "SPLICE87_STORAGE_ROOTS": str(roots)}
        with mock.patch.dict(os.environ, env), self.patched():
            seen = []
            real = bp._run_version
            with mock.patch.object(bp, "_run_version", lambda *a: seen.append(a[0]) or "v"):
                try:
                    result = splice.doctor(deep=False)
                except AssertionError:
                    self.fail("plain doctor executed a program: %r" % self.calls)
            self.assertEqual(seen, [])
            self.assertEqual(self.calls, [])
            self.assertTrue(result["skill"]["version"])
            self.assertFalse(result["storage"]["roots"][0]["available"])
            self.assertIn("doctor --deep", result["storage"]["roots"][0]["problems"][0])

    def test_versions_are_cached_per_resolved_path_and_skip_usr_bin_shims(self):
        n = []
        with mock.patch.object(bp, "_run_version", lambda *a: n.append(a[0]) or "v1"):
            self.disc(versions=True)
            self.disc(versions=True)
        self.assertTrue(n and len(n) == len(set(n)), n)
        n.clear()
        with mock.patch.object(bp, "_run_version", lambda *a: n.append(a[0]) or "v1"):
            self.assertIsNone(bp._version("/usr/bin/swiftc", ["--version"], self.env))
        self.assertEqual(n, [])


class Hardening(Fake):
    def setUp(self):
        super().setUp()
        for t in ("ffmpeg", "ffprobe", "swiftc", "node", "python3"):
            self.tool(t)
        self.app("Adobe Premiere Pro 2026/Adobe Premiere Pro 2026.app")
        self.app("Kdenlive.app", with_melt=True)
        self.root = self.tmp / "film"
        (self.root / "editing").mkdir(parents=True)
        self.d = self.disc()

    def test_select_race_second_writer_must_refuse(self):
        """B passes its read-check while A is writing: B's read happens only after A released the lock."""
        errs, order = [], []
        started = threading.Event()
        a_hook_ran = threading.Event()

        def hook():
            if threading.current_thread().name == "A":
                started.set()
                a_hook_ran.wait(0.5)         # B would race in here without the lock
                order.append("A-between-read-and-write")
        orig = bp._AFTER_READ
        bp._AFTER_READ = hook
        self.addCleanup(setattr, bp, "_AFTER_READ", orig)

        def run(name, backend):
            try:
                bp.select(self.root, backend, self.d, self.manifests)
                order.append(name + "-wrote")
            except bp.PlanError as e:
                errs.append((name, str(e)))
        ta = threading.Thread(target=run, args=("A", "premiere-native"), name="A")
        tb = threading.Thread(target=run, args=("B", "kdenlive-mlt"), name="B")
        ta.start()
        started.wait(5)
        tb.start()
        a_hook_ran.set()
        ta.join(10)
        tb.join(10)
        self.assertEqual(bp.read_choice(self.root)["backend"], "premiere-native")
        self.assertEqual([n for n, _ in errs], ["B"])
        self.assertIn("--change-backend", errs[0][1])

    def test_select_file_mode_temp_cleanup_and_lock(self):
        bp.select(self.root, "premiere-native", self.d, self.manifests)
        ed = self.root / "editing"
        self.assertEqual(oct(bp.choice_path(self.root).stat().st_mode & 0o777), "0o644")
        self.assertEqual(sorted(x.name for x in ed.iterdir()), [".backend.lock", "backend.json"])
        with mock.patch.object(os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                bp.select(self.root, "kdenlive-mlt", self.d, self.manifests, change_reason="x")
        self.assertEqual(sorted(x.name for x in ed.iterdir()), [".backend.lock", "backend.json"])
        self.assertEqual(bp.read_choice(self.root)["backend"], "premiere-native")

    def test_per_element_backend_is_honoured_or_refused(self):
        doc = self.production()
        t0, t1, s0 = doc["titles"][0], doc["titles"][1], doc["shapes"][0]
        t0["backend"] = "kit-swift"                 # an engine that can do titles
        t1["backend"] = "ffmpeg-composite"          # a compositor that cannot do titles
        s0["backend"] = "web-render"                # an engine that does not declare shapes
        p = bp.plan(doc, self.d, self.manifests, prefer="premiere-native")
        got = next(e for e in p["elements"] if e["id"] == t0["id"] and e["op"] == "title")
        self.assertEqual((got["backend"], got["placed_by"]), ("kit-swift", "premiere-native"))
        r1 = next(r for r in p["refused"] if r["id"] == t1["id"] and r["op"] == "title")
        self.assertIn("asks for backend ffmpeg-composite", r1["reason"])
        r2 = next(r for r in p["refused"] if r["id"] == s0["id"])
        self.assertIn("asks for backend web-render", r2["reason"])
        doc2 = self.production()
        doc2["titles"][0]["backend"] = "fablecut"   # an editor that is not the primary
        p2 = bp.plan(doc2, self.d, self.manifests, prefer="premiere-native")
        r3 = next(r for r in p2["refused"] if r["id"] == doc2["titles"][0]["id"] and r["op"] == "title")
        self.assertIn("fablecut", r3["reason"])

    def test_unknown_assume_is_a_plan_error(self):
        with self.assertRaises(bp.PlanError) as cm:
            bp.plan(self.production(), self.d, self.manifests, assume=["nope"])
        self.assertIn("nope", str(cm.exception))

    def test_note_is_optional(self):
        ms = {k: json.loads(json.dumps(v)) for k, v in self.manifests.items()}
        for m in ms.values():
            for o in m["ops"]["supported"]:
                o.pop("note", None)
        self.assertTrue(all(bp.validate_manifest(m) == [] for m in ms.values()))
        p = bp.plan(self.production(), self.d, ms, prefer="premiere-native")
        self.assertTrue(p["elements"])
        strict = bp.plan(self.production(), self.d, ms, prefer="premiere-native", min_validation="production-proven")
        self.assertTrue(strict["refused"])

    def test_statuses_below_synthetic_tested_resolve_with_warnings(self):
        p = bp.plan(self.production(), self.d, self.manifests, prefer="premiere-native")
        warned = [w for w in p["warnings"] if w["backend"] == "premiere-native" and w["op"] == "audio.duck"]
        pre = [e for e in p["elements"] if e["backend"] == "premiere-native" and e["op"] == "audio.duck"]
        if pre:
            self.assertTrue(warned and warned[0]["warning"].startswith("only implemented"))
        r = bp.plan(self.production(), self.d, self.manifests, prefer="kdenlive-mlt")
        self.assertTrue(any(w["op"] == "audio.duck" for w in r["warnings"]) or not
                        any(e["op"] == "audio.duck" for e in r["elements"]))
        self.assertTrue(r["ok"] or r["refused"])
        self.assertTrue(all(isinstance(w["warning"], str) for w in r["warnings"]))
        for e in r["elements"]:
            if bp.VRANK[e["status"]] < bp.VRANK["synthetic-tested"]:
                self.assertTrue(e["warning"])

    def test_warnings_are_printed_and_keep_ok_true(self):
        import io
        import contextlib
        doc = {"schema": "x"}
        m = json.loads(json.dumps(self.manifests["fablecut"]))
        for o in m["ops"]["supported"]:
            if o["op"] == "audio.sfx":
                o["validation"] = "implemented"
        ms = dict(self.manifests, fablecut=m)
        p = bp.plan(self.production(), self.d, ms, prefer="fablecut", assume=["fablecut"], min_validation="implemented")
        self.assertTrue(p["warnings"])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            bp._print_plan(p)
        self.assertIn("WARNING fablecut audio.sfx", buf.getvalue())
        self.assertTrue(p["ok"])

    def test_only_editors_can_be_primary_or_recorded(self):
        for bid in ("ffmpeg-composite", "web-render", "kit-swift", "resolve-import"):
            self.assertNotEqual(self.manifests[bid]["role"], "editor", bid)
            with self.assertRaises(bp.PlanError, msg=bid):
                bp.plan(self.production(), self.d, self.manifests, prefer=bid, assume=[bid])
            with self.assertRaises(bp.PlanError, msg=bid):
                bp.select(self.root, bid, self.d, self.manifests)
        self.assertFalse(bp.choice_path(self.root).exists())

    def test_auto_never_picks_a_compositor(self):
        d = bp.discover({"PATH": str(self.bin), "HOME": str(self.tmp), "SPLICE87_APP_DIRS": str(self.tmp / "none")})
        self.assertEqual(d["ffmpeg-composite"]["status"], "available")
        with self.assertRaises(bp.PlanError) as cm:
            bp.plan(self.production(), d, self.manifests)
        self.assertIn("no editor", str(cm.exception))
        p = bp.plan(self.production(), self.d, self.manifests)
        self.assertEqual(self.manifests[p["primary"]["backend"]]["role"], "editor")

    def test_kdenlive_requires_an_explicit_render_choice(self):
        disc = {"kdenlive-mlt": self.d["kdenlive-mlt"]}
        with self.assertRaisesRegex(bp.PlanError, "choose --prefer kdenlive-mlt explicitly"):
            bp.plan(self.production(), disc, self.manifests)
        automatic = bp.plan(self.production(), self.d, self.manifests)
        self.assertNotEqual(automatic["primary"]["backend"], "kdenlive-mlt")
        selected = bp.plan(self.production(), disc, self.manifests, prefer="kdenlive-mlt")
        self.assertEqual(selected["primary"]["mode"], "render")
        recorded, _ = bp.select(self.root, "kdenlive-mlt", disc, self.manifests)
        self.assertEqual(bp.plan(self.production(), disc, self.manifests, recorded=recorded)["primary"]["mode"],
                         "render")

    def test_role_is_validated(self):
        m = json.loads(json.dumps(self.manifests["kit-swift"]))
        m["role"] = "editor"
        self.assertTrue(any("does not match kind" in x for x in bp.validate_manifest(m)))
        del m["role"]
        self.assertTrue(any("role must be" in x for x in bp.validate_manifest(m)))
        self.assertEqual({k: v["role"] for k, v in self.manifests.items()},
                         {"premiere-native": "editor", "fablecut": "editor", "kdenlive-mlt": "editor",
                          "kit-swift": "engine", "web-render": "engine", "ffmpeg-composite": "compositor",
                          "resolve-import": "import"})

    def test_evidence_rules_for_reviewed_claims(self):
        fc, kd, kit = (self.manifests[k] for k in ("fablecut", "kdenlive-mlt", "kit-swift"))
        v = lambda m, op: next(o["validation"] for o in m["ops"]["supported"] if o["op"] == op)  # noqa: E731
        self.assertEqual(v(fc, "marker"), "synthetic-tested")
        self.assertEqual(v(kit, "title.plate"), "implemented")
        self.assertEqual(v(kd, "audio.duck"), "implemented")
        caps = {c["capability"]: c["validation"] for c in fc["native_editing"]}
        self.assertEqual(caps["project opens in the editor"], "synthetic-tested")
        self.assertEqual(caps["UI save round trip"], "synthetic-tested")
        for m in self.manifests.values():           # synthetic media never earns native-tested outside Premiere
            if m["id"] != "premiere-native":
                for o in m["ops"]["supported"]:
                    self.assertNotEqual(o["validation"], "native-tested", (m["id"], o["op"]))


class Cli(Fake):
    """The command line and splice.py on a fake machine: a temp PATH, temp application folders, a temp home."""

    def setUp(self):
        super().setUp()
        for t in ("ffmpeg", "ffprobe", "swiftc"):
            self.tool(t)
        self.app("Kdenlive.app", with_melt=True)
        self.root = self.tmp / "Summer Film"
        self.root.mkdir()
        self.data = self.tmp / "data"
        self.data.mkdir()
        self.e = {"PATH": str(self.bin), "HOME": str(self.tmp), "SPLICE87_APP_DIRS": str(self.apps),
                  "FILM_EDITOR_HOME": str(self.data), "SPLICE87_OFFLINE": "1", "SPLICE87_APP_BOUNDARY": "fake",
                  "SPLICE87_HOST": "unknown", "SPLICE87_APPLICATIONS": str(self.tmp / "apps2"),
                  "SPLICE87_VOLUMES_DIR": str(self.tmp / "volumes"), "SPLICE_WEB_NODE": str(self.tmp / "no-node"),
                  "FILM_EDITOR_STORAGE_POLICY": permissive_storage_policy()}

    def run_py(self, script, *args, rc=0):
        p = subprocess.run([sys.executable, str(SKILL / "scripts" / script), *args], capture_output=True, text=True,
                           env=self.e, timeout=120)
        self.assertEqual(p.returncode, rc, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def test_discover_json_and_exit_codes(self):
        out = json.loads(self.run_py("backend_plan.py", "discover", "--json"))
        self.assertEqual(out["backends"]["kdenlive-mlt"]["status"], "available")
        self.assertFalse(self.marker.exists())

    def test_select_then_conflict_then_change(self):
        self.run_py("backend_plan.py", "select", "kdenlive-mlt", "--project", str(self.root))
        out = self.run_py("backend_plan.py", "select", "kit-swift", "--project", str(self.root), rc=3)
        self.assertIn("refused", out)
        self.assertEqual(json.loads((self.root / "editing" / "backend.json").read_text())["backend"], "kdenlive-mlt")
        out = self.run_py("backend_plan.py", "plan", "--production", str(FIXTURE), "--prefer", "kit-swift",
                          "--project", str(self.root), rc=3)
        self.assertIn("--change-backend", out)

    def test_plan_exit_codes(self):
        # kdenlive recorded, fully available: everything resolves with exit 0 or reports refusals with exit 4
        self.run_py("backend_plan.py", "select", "kdenlive-mlt", "--project", str(self.root))
        out = self.run_py("backend_plan.py", "plan", "--production", str(FIXTURE), "--project", str(self.root), rc=0)
        self.assertIn("primary backend: kdenlive-mlt", out)
        self.run_py("backend_plan.py", "plan", "--production", str(FIXTURE), "--prefer", "kdenlive-mlt",
                    "--min-validation", "native-tested", "--project", str(self.tmp / "other"), rc=4)

    def test_doctor_shows_backends_and_stays_read_only(self):
        out = self.run_py("splice.py", "doctor", "--project", str(self.root))
        self.assertIn("where your film can be built", out)
        self.assertIn("ready: ", out)
        self.assertIn("not installed: premiere-native", out)
        self.assertIn("recommended: ", out)
        rep = json.loads(self.run_py("splice.py", "doctor", "--json", "--project", str(self.root)))
        self.assertIn("kdenlive-mlt", rep["editing_backends"]["ready"])
        self.assertFalse(any(self.root.iterdir()))
        self.assertFalse(self.marker.exists())

    def test_status_shows_the_selected_backend_only_when_recorded(self):
        self.run_py("splice.py", "start", "--project", str(self.root))
        self.assertNotIn("backend:", self.run_py("splice.py", "status", "--project", str(self.root)))
        self.run_py("backend_plan.py", "select", "kdenlive-mlt", "--project", str(self.root), "--reason", "free")
        out = self.run_py("splice.py", "status", "--project", str(self.root))
        self.assertIn("backend: kdenlive-mlt", out)
        d = json.loads(self.run_py("splice.py", "status", "--json", "--project", str(self.root)))
        self.assertEqual(d["backend"]["backend"], "kdenlive-mlt")


if __name__ == "__main__":
    unittest.main()
