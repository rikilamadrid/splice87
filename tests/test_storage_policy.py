#!/usr/bin/env python3
"""Storage policy, gate, vault-first placement, relocation, duplicates and hygiene. Synthetic files only; no real
vault, no Premiere.

    python3 tests/test_storage_policy.py
"""
import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(SKILL / "tests"))
from fe_testkit import ModuleEnv  # noqa: E402
HOME = Path(tempfile.mkdtemp(prefix="fe-storage-home-"))
# applied while this module's tests run (setUpModule), never at import: see fe_testkit
ModuleEnv(FILM_EDITOR_HOME=HOME, FILM_EDITOR_STORAGE_POLICY=None).install(globals())
import storage as S  # noqa: E402
import storage_relocate as R  # noqa: E402
import vault as V  # noqa: E402
import lifecycle as L  # noqa: E402

GB = S.GB
OLD = time.time() - 3600


def fake_disk(free_gb, device=1):
    return lambda path: {"total_gb": 460.0, "free_gb": free_gb, "used_gb": 460.0 - free_gb, "device": device}


def approve(prod):
    """Relocation acts only on Approved productions (lifecycle.gate): record that state for a fixture."""
    doc = L.fresh(Path(prod).name)
    for a, b in (("active", "editing"), ("editing", "review"), ("review", "approved")):
        doc["history"].append({"at": "2026-12-01T00:00:00+00:00", "from": a, "to": b, "by": "test"})
    doc.update(state="approved", deliverables=["Film v01"])
    (Path(prod) / ".film-editor").mkdir(parents=True, exist_ok=True)
    L.write_atomic(Path(prod) / L.STATE_FILE, doc)
    return prod


def write(path, data=b"x", age=OLD):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (age, age))
    return path


class Policy(unittest.TestCase):
    def tearDown(self):
        (HOME / "storage-policy.json").unlink(missing_ok=True)

    def test_default_tiers_and_boundaries(self):
        t = S.load_policy()["tiers_gb"]
        self.assertEqual(t, {"healthy": 80, "warning": 60, "restricted": 40, "critical": 25})
        for free, tier in ((80, "healthy"), (79.9, "ok"), (60, "ok"), (59.9, "warning"), (40, "warning"),
                           (39.9, "restricted"), (25, "restricted"), (24.9, "critical"), (0, "critical")):
            self.assertEqual(S.tier_of(free, t), tier, free)

    def test_policy_file_overrides_and_is_validated(self):
        (HOME / "storage-policy.json").write_text(json.dumps({"tiers_gb": {"healthy": 200}, "refuse_at": ["critical"]}))
        pol = S.load_policy()
        self.assertEqual(pol["tiers_gb"]["healthy"], 200)
        self.assertEqual(pol["tiers_gb"]["critical"], 25)              # merged one level deep
        self.assertEqual(pol["refuse_at"], ["critical"])
        (HOME / "storage-policy.json").write_text(json.dumps({"tiers_gb": {"critical": 90}}))
        with self.assertRaises(SystemExit):
            S.load_policy()
        (HOME / "storage-policy.json").write_text("{not json")
        with self.assertRaises(SystemExit):
            S.load_policy()

    def test_host_policy_is_the_single_source_of_the_floor(self):
        """The live SPLICE87 policy once refused only below 8 GB while the workstation minimum was 100 GiB: a
        policy that names the host policy takes the floor from it, raising (never lowering) the refusing tier."""
        host = HOME / "host-policy.json"
        host.write_text(json.dumps({"permanent_minimum_free_gib": 100,
                                    "thresholds_gib": {"maintenance": 120, "warning": 110, "critical": 100}}))
        try:
            (HOME / "storage-policy.json").write_text(json.dumps({
                "tiers_gb": {"healthy": 120, "warning": 20, "restricted": 8, "critical": 8},
                "host_policy": str(host)}))
            pol = S.load_policy()
            t = pol["tiers_gb"]
            self.assertEqual(t, {"healthy": 120, "warning": 110, "restricted": 100, "critical": 8})
            self.assertEqual(pol["host_floor"], {"gib": 100, "source": str(host), "refusing_tier": "restricted"})
            self.assertEqual(S.tier_of(99.9, t), "restricted")              # refused below the host minimum
            self.assertEqual(S.tier_of(100, t), "warning")
            # a stricter local tier is kept: the host floor never lowers anything
            (HOME / "storage-policy.json").write_text(json.dumps({
                "tiers_gb": {"healthy": 300, "warning": 250, "restricted": 200, "critical": 25},
                "host_policy": str(host)}))
            self.assertEqual(S.load_policy()["tiers_gb"]["restricted"], 200)
            # a named host policy that cannot be read fails closed instead of falling back to local numbers
            host.unlink()
            with self.assertRaises(SystemExit):
                S.load_policy()
        finally:
            host.unlink(missing_ok=True)

    def test_host_policy_floor_refuses_through_the_gate(self):
        host = HOME / "host-policy.json"
        host.write_text(json.dumps({"permanent_minimum_free_gib": 100}))
        try:
            (HOME / "storage-policy.json").write_text(json.dumps({"host_policy": str(host)}))
            with mock.patch.object(S, "disk", fake_disk(99)):
                with self.assertRaises(S.StorageRefused):
                    S.gate(HOME, "render", internal=HOME)
            with mock.patch.object(S, "disk", fake_disk(150)):
                S.gate(HOME, "render", internal=HOME)
        finally:
            host.unlink(missing_ok=True)

    def test_free_space_comes_from_statvfs(self):
        st = os.statvfs(HOME)
        self.assertAlmostEqual(S.disk(HOME)["free_gb"], st.f_bavail * st.f_frsize / GB, delta=0.5)


class Gate(unittest.TestCase):
    def gate(self, free, job="export", **kw):
        with mock.patch.object(S, "disk", fake_disk(free)):
            return S.gate(HOME, job, internal=HOME, **kw)

    def test_refused_at_restricted_and_critical(self):
        for free in (39.9, 30, 24.9, 1):
            with self.assertRaises(S.StorageRefused) as e:
                self.gate(free)
            self.assertIn("REFUSED", str(e.exception))
            self.assertIn("--storage-override", str(e.exception))

    def test_allowed_at_warning_and_above(self):
        for free in (40, 59, 80, 300):
            self.assertFalse(self.gate(free)["refused"], free)

    def test_every_disk_intensive_job_is_gated(self):
        for job in ("export", "render", "package", "import", "extract", "download"):
            with self.assertRaises(S.StorageRefused):
                self.gate(30, job)
        with self.assertRaises(ValueError):
            self.gate(30, "listen")

    def test_need_that_would_end_below_critical(self):
        self.assertFalse(self.gate(70, need_gb=40)["refused"])
        with self.assertRaises(S.StorageRefused):
            self.gate(70, need_gb=50)

    def test_override_runs_and_says_so(self):
        r = self.gate(35, override=True, quiet=True)            # below the reserve, above the OS floor (30)
        self.assertTrue(r["refused"] and r["override"])
        with self.assertRaisesRegex(S.StorageRefused, "OS floor"):   # the floor holds even for the explicit flag
            self.gate(10, override=True, quiet=True)

    def test_external_target_keeps_its_minimum(self):
        with mock.patch.object(S, "disk", fake_disk(30, device=2)), mock.patch.object(S, "is_internal", lambda p, i=None: False):
            self.assertEqual(S.gate("/elsewhere", "export")["tier"], "external")       # tiers are internal-only
            with self.assertRaises(S.StorageRefused):
                S.gate("/elsewhere", "export", need_gb=10)

    def test_gate_reports_the_matched_root_floor_for_reservations(self):
        root = {"available": True, "min_free_gib": 100}
        with (mock.patch("production_roots.configured", return_value=[root]),
              mock.patch("production_roots.watch", return_value={"root": root}),
              mock.patch.object(S, "disk", fake_disk(110, device=2)),
              mock.patch.object(S, "is_internal", return_value=False)):
            result = S.gate("/elsewhere", "scratch", need_gb=6, policy=S.DEFAULT_POLICY)
            self.assertEqual(result["floor_gib"], 100)

    def test_vault_first_refuses_extraction_onto_the_internal_volume(self):
        cfg = HOME / "vault.json"
        try:
            self.assertIsNone(S.vault_first(HOME, "extract", internal=HOME))   # no vault registered
            cfg.write_text("{}")
            with self.assertRaises(S.StorageRefused):
                S.vault_first(HOME, "extract", internal=HOME)
            with self.assertRaises(S.StorageRefused):
                S.vault_first(HOME, "download", internal=HOME)
            self.assertIsNone(S.vault_first(HOME, "export", internal=HOME))    # exports may stay internal
            self.assertTrue(S.vault_first(HOME, "extract", override=True, internal=HOME))
        finally:
            cfg.unlink(missing_ok=True)


class EntryPoints(unittest.TestCase):
    """Real entry points refuse before doing any work when the policy puts the disk in a refused tier."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-gate-"))
        self.policy = self.tmp / "policy.json"
        self.policy.write_text(json.dumps({"tiers_gb": {"healthy": 10 ** 9, "warning": 10 ** 9, "restricted": 10 ** 9,
                                                        "critical": 10 ** 9 - 1}}))
        self.env = dict(os.environ, FILM_EDITOR_STORAGE_POLICY=str(self.policy), FILM_EDITOR_HOME=str(self.tmp / "home"))
        self.project = self.tmp / "Film"
        self.project.mkdir()
        (self.project / "CLAUDE.md").write_text("# t\n")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_script(self, *args):
        return subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True, env=self.env, timeout=60)

    def test_gate_command(self):
        p = self.run_script(SKILL / "scripts/storage.py", "gate", "--job", "render", "--target", self.project)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("REFUSED", p.stdout)
        p = self.run_script(SKILL / "scripts/storage.py", "gate", "--job", "render", "--target", self.project, "--override")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("OVERRIDE", p.stdout)

    def test_takeout_extraction_is_refused_before_reading_the_zip(self):
        p = self.run_script(SKILL / "scripts/takeout_import.py", "import", self.tmp / "missing.zip", "--project", self.project)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("REFUSED", p.stderr)
        self.assertFalse((self.project / ".film-editor").exists())

    def test_remaster_render_is_refused(self):
        p = self.run_script(SKILL / "scripts/remaster.py", "mezzanine", self.tmp / "in.mov", self.tmp / "out" / "m.mov")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("REFUSED", p.stderr)

    def test_native_finish_export_is_refused(self):
        p = self.run_script(SKILL / "scripts/native_finish.py", "--project", self.project, "--expect-project", "x.prproj",
                            "--sequence", "s", "--out", self.tmp / "exports" / "f.mp4", "--target", "-16", "--assume-lease")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("REFUSED", p.stderr)
        self.assertFalse((self.tmp / "exports").exists())


def prproj(path, media_paths, extra=""):
    xml = "<?xml version='1.0'?><PremiereData>" + "".join(
        f"<ActualMediaFilePath>{p.replace('&', '&amp;').replace(chr(39), '&apos;')}</ActualMediaFilePath>"
        for p in media_paths) + extra + "</PremiereData>"
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes(gzip.compress(xml.encode()))


class PrprojParsing(unittest.TestCase):
    def test_gzip_xml_references_with_entities(self):
        tmp = Path(tempfile.mkdtemp(prefix="fe-pr-"))
        try:
            a, b = "/Volumes/Media/Film/exports/Tom & Jerry's cut.mov", "/Volumes/Vault/data/clip.mp4"
            prproj(tmp / "Film.prproj", [a, b])
            refs = S.referenced_paths(tmp)
            self.assertIn(S.norm(a), refs)
            self.assertIn(S.norm(b), refs)
            (tmp / "Plain.prproj").write_text("<x><ActualMediaFilePath>/tmp/plain.wav</ActualMediaFilePath></x>")
            self.assertIn(S.norm("/tmp/plain.wav"), S.referenced_paths(tmp))     # uncompressed XML too
        finally:
            shutil.rmtree(tmp)

    def test_scratch_settings_are_read_and_compared_with_policy(self):
        tmp = Path(tempfile.mkdtemp(prefix="fe-pr-"))
        try:
            prproj(tmp / "Film.prproj", [], "<CapturedVideoLocation0>Same as Project</CapturedVideoLocation0>"
                                            "<VideoPreviewLocation0>/Volumes/Vault/scratch</VideoPreviewLocation0>")
            st = {s["setting"]: s["value"] for s in S.scratch_settings(tmp)}
            self.assertEqual(st, {"CapturedVideoLocation0": "Same as Project", "VideoPreviewLocation0": "/Volumes/Vault/scratch"})
            pol = S.load_policy()
            pol["paths"] = {"scratch": "/Volumes/Vault/scratch", "media_cache": "/Volumes/Vault/cache", "staging": "/Volumes/Vault/st"}
            home = tmp / "home"
            (home / S.MEDIA_CACHE_DEFAULTS[0]).mkdir(parents=True)
            found = S.paths_check(tmp, pol, home)
            bad = [f for f in found if f.get("say")]
            self.assertEqual({f["path"] for f in bad}, {"scratch", "media_cache"})
            self.assertTrue(all("director" in f["say"] or "Settings" in f["say"] for f in bad))
        finally:
            shutil.rmtree(tmp)


class Relocation(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-reloc-")).resolve()
        self.prod = self.tmp / "Productions" / "Film A"
        self.vault = self.tmp / "Vault"
        self.vault.mkdir(parents=True)
        (self.prod / "CLAUDE.md").parent.mkdir(parents=True)
        (self.prod / "CLAUDE.md").write_text("# t\n")
        approve(self.prod)
        self.pol = S.load_policy()
        self.pol["relocate"]["min_mb"] = 0
        self.big = write(self.prod / "exports" / "film v01.mp4", b"A" * 4096)
        self.exp = write(self.prod / ".film-editor" / "experiments" / "try.mov", b"B" * 4096)
        self.src_dir = write(self.prod / "01 - Footage" / "clip.mov", b"C" * 4096)    # not selected
        self.vaultinfo = {"state": "connected", "root": str(self.vault), "free_gb": 10 ** 6}
        R_LOG = HOME / "storage-relocations.jsonl"
        R_LOG.unlink(missing_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def plan(self):
        return R.plan([self.prod], self.pol, self.vault)

    def apply(self, planned, **kw):
        kw.setdefault("open_files", lambda paths: set())
        return R.apply(planned, self.pol, self.vaultinfo, True, **kw)

    def test_relocation_refuses_productions_not_approved(self):
        for state in ("active", "editing", "review"):
            doc = L.fresh("Film A")
            chain = ["active", "editing", "review"][:["active", "editing", "review"].index(state) + 1]
            doc["history"] = [{"at": "t", "from": a, "to": b, "by": "test"} for a, b in zip(chain, chain[1:])]
            doc["state"] = state
            L.write_atomic(self.prod / L.STATE_FILE, doc)
            p = self.plan()
            self.assertEqual(p["items"], [], state)
            self.assertIn(f"relocation refused: Film A is {L.LABELS[state]}", p["skipped"][0]["why"])
        (self.prod / L.STATE_FILE).unlink()
        self.assertIn("no lifecycle recorded", self.plan()["skipped"][0]["why"])
        approve(self.prod)
        planned = self.plan()
        self.assertEqual(len(planned["items"]), 2)
        doc = L.load(self.prod)                                  # reopened between plan and apply
        doc["history"].append({"at": "t", "from": "approved", "to": "editing", "by": "test", "note": "recut"})
        doc["state"] = "editing"
        L.write_atomic(self.prod / L.STATE_FILE, doc)
        r = self.apply(planned)
        self.assertEqual((r["relocated"], r["skipped"]), (0, 2))
        log = [json.loads(x) for x in (HOME / "storage-relocations.jsonl").read_text().splitlines()]
        self.assertTrue(all("Film A is Editing" in x["reason"] for x in log if x.get("op") == "skip"), log)
        self.assertTrue(self.big.is_file() and not self.big.is_symlink())

    def test_plan_selects_only_policy_folders_and_maps_to_the_vault(self):
        p = self.plan()
        srcs = {Path(i["src"]).name for i in p["items"]}
        self.assertEqual(srcs, {"film v01.mp4", "try.mov"})
        dest = [i["dest"] for i in p["items"] if i["src"].endswith("film v01.mp4")][0]
        self.assertEqual(Path(dest), self.vault / "Productions" / "Film A" / "exports" / "film v01.mp4")
        self.pol["vault_destinations"] = {"Film A": "Concerts/Film A/data"}
        dest = [i["dest"] for i in self.plan()["items"] if i["src"].endswith("try.mov")][0]
        self.assertTrue(dest.startswith(str(self.vault / "Concerts" / "Film A" / "data")))

    def test_happy_path_copies_verifies_links_and_logs(self):
        r = self.apply(self.plan())
        self.assertEqual(r["relocated"], 2)
        self.assertTrue(self.big.is_symlink())
        self.assertEqual(self.big.read_bytes(), b"A" * 4096)                    # reads through the link
        dest = self.vault / "Productions" / "Film A" / "exports" / "film v01.mp4"
        self.assertTrue(dest.is_file() and not dest.is_symlink())
        self.assertFalse(list(self.tmp.rglob("*.partial")) or list(self.tmp.rglob("*.relocating")))
        ops = [json.loads(l)["op"] for l in (HOME / "storage-relocations.jsonl").read_text().splitlines()]
        self.assertEqual(ops.count("relocated"), 2)

    def test_sha_mismatch_stops_and_leaves_the_original(self):
        calls = iter(["aaa", "bbb"])
        with self.assertRaises(R.Refused) as e:
            self.apply(self.plan(), hasher=lambda p: next(calls))
        self.assertEqual(e.exception.code, 2)
        originals = [p for p in (self.big, self.exp) if p.is_file() and not p.is_symlink()]
        self.assertEqual(len(originals), 2)                                     # both still regular files
        self.assertFalse(list(self.vault.rglob("*.mp4")) + list(self.vault.rglob("*.mov")))   # fresh copy removed
        ops = [json.loads(l)["op"] for l in (HOME / "storage-relocations.jsonl").read_text().splitlines()]
        self.assertIn("MISMATCH", ops)

    def test_failed_link_verification_rolls_back(self):
        with self.assertRaises(R.Refused) as e:
            self.apply(self.plan(), verify=lambda src, dest, size: False)
        self.assertEqual(e.exception.code, 3)
        first = [p for p in (self.big, self.exp)]
        self.assertTrue(all(p.is_file() and not p.is_symlink() for p in first))
        self.assertFalse(list(self.prod.rglob("*.relocating")))
        self.assertEqual(self.big.read_bytes(), b"A" * 4096)

    def test_open_recent_and_referenced_files_are_skipped(self):
        planned = self.plan()
        os.utime(self.exp, None)                                                # modified just now
        r = self.apply(planned, open_files=lambda paths: {str(self.big)})
        self.assertEqual(r["relocated"], 0)
        self.assertEqual(r["skipped"], 2)
        self.assertFalse(self.big.is_symlink() or self.exp.is_symlink())
        # referenced by a .prproj, at plan and at apply
        prproj(self.prod / "Film A.prproj", [str(self.big)])
        self.assertNotIn(str(self.big), [i["src"] for i in self.plan()["items"]])
        r = self.apply(planned)
        self.assertFalse(self.big.is_symlink())

    def test_recent_files_are_not_planned(self):
        os.utime(self.big, None)
        p = self.plan()
        self.assertIn("modified in the last", [s["why"] for s in p["skipped"] if s.get("src") == str(self.big)][0])

    def test_unknown_open_files_refuse_the_whole_apply(self):
        with self.assertRaises(R.Refused):
            self.apply(self.plan(), open_files=lambda paths: None)
        self.assertFalse(self.big.is_symlink())

    def test_protected_productions_and_conflicting_destinations(self):
        self.pol["protected_productions"] = ["Film A"]
        self.assertEqual(self.plan()["items"], [])
        self.pol["protected_productions"] = []
        write(self.vault / "Productions" / "Film A" / "exports" / "film v01.mp4", b"different and longer")
        p = self.plan()
        self.assertNotIn(str(self.big), [i["src"] for i in p["items"]])
        self.assertTrue(any("different file" in s["why"] for s in p["skipped"]))

    def test_an_identical_vault_copy_is_reused_after_hashing(self):
        write(self.vault / "Productions" / "Film A" / "exports" / "film v01.mp4", b"A" * 4096)
        p = self.plan()
        self.assertTrue([i for i in p["items"] if i["src"] == str(self.big)][0]["reuse"])
        self.apply(p)
        self.assertTrue(self.big.is_symlink())

    def test_apply_needs_yes_the_same_vault_and_room(self):
        p = self.plan()
        with self.assertRaises(R.Refused):
            R.apply(p, self.pol, self.vaultinfo, False)
        with self.assertRaises(R.Refused):
            R.apply(p, self.pol, dict(self.vaultinfo, root=str(self.tmp)), True, open_files=lambda x: set())
        with self.assertRaises(R.Refused):
            R.apply(p, self.pol, {"state": "refused", "why": "swapped"}, True)
        with self.assertRaises(R.Refused):
            R.apply(p, self.pol, dict(self.vaultinfo, free_gb=1), True, open_files=lambda x: set())


class Duplicates(unittest.TestCase):
    def test_same_size_then_sha256_hard_links_once_and_against_the_vault(self):
        tmp = Path(tempfile.mkdtemp(prefix="fe-dup-"))
        try:
            a = write(tmp / "A" / "x.mov", b"1" * 2048)
            write(tmp / "B" / "copy of x.mov", b"1" * 2048)
            write(tmp / "B" / "same size other.mov", b"2" * 2048)
            os.link(a, tmp / "A" / "hardlink.mov")
            write(tmp / "Vault" / "x.mov", b"1" * 2048)
            hashed = []

            def hasher(p):
                hashed.append(Path(p))
                return S.sha256_file(p)
            groups = S.find_duplicates([tmp / "A", tmp / "B"], 1024, tmp / "Vault", hasher=hasher)
            self.assertEqual(len(groups), 1)
            g = groups[0]
            self.assertEqual(len(g["paths"]), 3)                                # x, its copy and the vault copy
            self.assertEqual(len(g["on_vault"]), 1)
            self.assertAlmostEqual(g["waste_gb"], 2 * 2048 / GB, places=6)
            self.assertEqual(len({a, tmp / "A" / "hardlink.mov"} & set(hashed)), 1)   # one inode hashed once
            write(tmp / "A" / "unique.mov", b"3" * 4000)
            groups = S.find_duplicates([tmp / "A", tmp / "B"], 1024, None, hasher=hasher)
            self.assertNotIn(tmp / "A" / "unique.mov", hashed)                  # a unique size is never hashed
        finally:
            shutil.rmtree(tmp)


class StartupNeverHashesMedia(unittest.TestCase):
    def test_startup_asks_for_no_duplicate_scan_and_preflight_honours_it(self):
        """2026-12-24: session.py startup hashed every production's large files for over ten minutes before READY."""
        tmp = Path(tempfile.mkdtemp(prefix="fe-dup-start-"))
        try:
            with mock.patch.object(S, "find_duplicates", side_effect=AssertionError("startup must not hash media")):
                r = S.preflight(tmp, S.load_policy(), vault_config=tmp / "none.json", home=tmp, scan_duplicates=False)
            self.assertEqual(r["duplicates"], [])
            startup = (Path(S.__file__).parent / "session.py").read_text()
            self.assertIn("st.preflight(project, st.load_policy(), scan_duplicates=False)", startup)
        finally:
            shutil.rmtree(tmp)


class VaultIdentity(unittest.TestCase):
    def test_uuid_must_match_the_registration(self):
        tmp = Path(tempfile.mkdtemp(prefix="fe-vid-")).resolve()
        try:
            root = tmp / "mnt" / "Film Vault"
            root.mkdir(parents=True)
            ident = {"mount_point": str(tmp / "mnt"), "volume_uuid": "1111-2222"}
            cfg = tmp / "home" / "vault.json"
            with mock.patch("os.path.ismount", lambda p: str(p) == str(tmp / "mnt")):
                V.Vault(cfg, inspector=lambda p: dict(ident)).register(root)
                self.assertEqual(S.vault_check(cfg, inspector=lambda p: dict(ident))["state"], "connected")
                swapped = S.vault_check(cfg, inspector=lambda p: dict(ident, volume_uuid="9999-0000"))
                self.assertEqual(swapped["state"], "refused")
                self.assertIn("identity", swapped["why"])
            self.assertEqual(S.vault_check(tmp / "nowhere" / "vault.json")["state"], "not-registered")
        finally:
            shutil.rmtree(tmp)


class Hygiene(unittest.TestCase):
    def test_stale_clones_and_scratch_are_reported_and_running_chrome_blocks(self):
        tmp = Path(tempfile.mkdtemp(prefix="fe-hyg-"))
        try:
            old = time.time() - 5 * 86400
            write(tmp / "folders" / "aa" / "bb" / "X" / "com.google.Chrome.code_sign_clone" / "c1" / "f", b"z" * 100, old)
            write(tmp / "folders" / "aa" / "bb" / "X" / "com.google.Chrome.code_sign_clone" / "c2" / "f", b"z", time.time())
            write(tmp / "agents" / "s1" / "scratch.txt", b"y", old)
            clone1 = tmp / "folders" / "aa" / "bb" / "X" / "com.google.Chrome.code_sign_clone" / "c1"
            os.utime(clone1, (old, old))                       # a clone's age is its folder's own
            kw = dict(clone_glob=str(tmp / "folders" / "*" / "*" / "X" / "com.google.Chrome.code_sign_clone"),
                      scratch_glob=str(tmp / "agents" / "*"))
            c = S.hygiene_candidates(1, chrome_running=False, **kw)
            self.assertEqual(sorted((x["kind"], Path(x["path"]).name) for x in c),
                             [("agent-scratch", "s1"), ("chrome-code-sign-clone", "c1")])
            c = S.hygiene_candidates(1, chrome_running=True, **kw)
            self.assertTrue([x for x in c if x["kind"] == "chrome-code-sign-clone"][0].get("blocked"))
        finally:
            shutil.rmtree(tmp)

    def test_cleanup_plan_keeps_only_entries_older_than_n_days(self):
        tmp = Path(tempfile.mkdtemp(prefix="fe-old-"))
        try:
            a = write(tmp / "a.mov", b"1", time.time() - 20 * 86400)
            b = write(tmp / "b.mov", b"1", time.time() - 2 * 86400)
            plan = {"entries": [{"path": str(a), "bytes": 4096, "class": "cache"},
                                {"path": str(b), "bytes": 4096, "class": "cache"}]}
            kept = S.only_older(plan, 14)
            self.assertEqual([Path(e["path"]).name for e in kept["entries"]], ["a.mov"])
            self.assertEqual(kept["older_than_days"], 14)
        finally:
            shutil.rmtree(tmp)


class Preflight(unittest.TestCase):
    def test_restricted_internal_volume_blocks_and_estimate_uses_multipliers(self):
        tmp = Path(tempfile.mkdtemp(prefix="fe-pf-"))
        try:
            proj = tmp / "Film"
            write(proj / "01 - Footage" / "a.mov", b"0" * (1 << 20))
            (proj / "CLAUDE.md").write_text("# t\n")
            pol = S.load_policy()
            pol["estimate_multipliers"] = {"intermediates": 2.0, "graphics": 1.0, "exports": 0.5}
            with mock.patch.object(S, "disk", fake_disk(30)):
                r = S.preflight(proj, pol, vault_config=tmp / "none.json", home=tmp)
            self.assertFalse(r["ready"])
            self.assertEqual(r["internal"]["tier"], "restricted")
            self.assertTrue(any("RESTRICTED" in b for b in r["blockers"]))
            e = r["estimate"]
            self.assertAlmostEqual(e["parts_gb"]["intermediates"], 2 * e["source_gb"], places=2)
            with mock.patch.object(S, "disk", fake_disk(100)):
                self.assertTrue(S.preflight(proj, pol, vault_config=tmp / "none.json", home=tmp)["ready"])
        finally:
            shutil.rmtree(tmp)


class OfflineReferences(unittest.TestCase):
    def test_reported_per_main_project_apart_from_backups(self):
        tmp = Path(tempfile.mkdtemp(prefix="fe-off-")).resolve()
        try:
            present = write(tmp / "exports" / "here.mov")
            prproj(tmp / "Film.prproj", [str(present), str(tmp / "cleaned" / "gone.mov")])
            prproj(tmp / "Adobe Premiere Pro Auto-Save" / "Film-1.prproj", [str(tmp / "a.mov"), str(tmp / "b.mov")])
            prproj(tmp / "editing" / "backups" / "Film-old.prproj", [str(tmp / "c.mov")])
            r = S.missing_references(tmp)
            self.assertEqual([(m["prproj"], m["references"], m["missing"]) for m in r["main"]], [("Film.prproj", 2, 1)])
            self.assertEqual(r["backups_and_autosaves"], {"projects": 2, "missing": 3})
            pol = S.load_policy()
            with mock.patch.object(S, "disk", fake_disk(100)):
                pf = S.preflight(tmp, pol, vault_config=tmp / "none.json", home=tmp)
            self.assertTrue(pf["ready"])                                        # offline references are not errors
            self.assertTrue(any("1 of 2 references offline" in n for n in pf["notes"]))
        finally:
            shutil.rmtree(tmp)


class ArchiveDirs(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-arch-")).resolve()
        self.old = time.time() - 2 * 86400
        self.d = self.tmp / "scratch" / "session-1"
        write(self.d / "a.json", b"{}", self.old)
        write(self.d / "sub" / "b.bin", b"0" * 5000, self.old)
        os.symlink("a.json", self.d / "link")
        self.dest = self.tmp / "vault" / "Scratch"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_verified_copy_then_removal(self):
        r = S.archive_dirs([self.d], self.dest, open_files=lambda p: set())
        self.assertEqual(r[0]["state"], "archived")
        self.assertFalse(self.d.exists())
        self.assertEqual((self.dest / "session-1" / "sub" / "b.bin").read_bytes(), b"0" * 5000)
        self.assertTrue((self.dest / "session-1" / "link").is_symlink())

    def test_recent_writes_and_open_files_refuse(self):
        os.utime(self.d / "a.json", None)
        self.assertEqual(S.archive_dirs([self.d], self.dest, open_files=lambda p: set())[0]["state"], "skipped")
        os.utime(self.d / "a.json", (self.old, self.old))
        r = S.archive_dirs([self.d], self.dest, open_files=lambda p: {str(self.d / "a.json")})
        self.assertEqual(r[0]["why"], "open files")
        self.assertEqual(S.archive_dirs([self.d], self.dest, open_files=lambda p: None)[0]["state"], "refused")
        self.assertTrue(self.d.is_dir())

    def test_sha_mismatch_stops_and_keeps_the_folder(self):
        n = iter(range(100))
        with self.assertRaises(S.StorageRefused):
            S.archive_dirs([self.d], self.dest, open_files=lambda p: set(), hasher=lambda p: next(n))
        self.assertTrue((self.d / "sub" / "b.bin").is_file())


import takeout_batch as TB  # noqa: E402
import takeout_import as TI  # noqa: E402


class TakeoutParts(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-tko-")).resolve()
        self.inbox = self.tmp / "inbox"
        self.project = self.tmp / "Archive"
        self.project.mkdir()
        (self.project / "CLAUDE.md").write_text("# t\n")
        import zipfile
        self.inbox.mkdir()
        with zipfile.ZipFile(self.inbox / "takeout-20261130T000000Z-001.zip", "w") as z:
            z.writestr("Takeout/YouTube/videos/a.mp4", b"not really a video")
        self.bare = write(self.inbox / "Big trip.mp4", b"V" * 3000)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_bare_part_number_from_the_download_url(self):
        url = "https://takeout.google.com/takeout/download?j=abc&i=1&user=x"
        self.assertEqual(TB.bare_part_number(self.bare, urls=[url]), 2)
        self.assertIsNone(TB.bare_part_number(self.bare, urls=["https://example.com/x?i=3"]))
        self.assertEqual(TB.bare_part_number(self.bare, explicit={"Big trip.mp4": 2}, urls=[]), 2)

    def test_a_bare_part_is_observed_and_imported_as_that_part(self):
        with mock.patch.object(TB, "origin_urls", lambda p: ["https://takeout.google.com/x?j=1&i=1"]):
            st = TB.observe(self.project, [self.inbox], 2, clock=1000)
            self.assertEqual(st["visible_parts"], [1, 2])
            self.assertEqual(st["missing_parts"], [])
            bare = [f for f in st["files"] if f["bare"]][0]
            self.assertEqual(bare["part"], 2)
            film, entry = TI.import_bare(self.project, self.bare, 2, st["batch"])
            self.assertEqual((self.project / film["local_path"]).read_bytes(), b"V" * 3000)
            self.assertEqual(entry["kind"], "bare-media")
            st = TB.observe(self.project, [self.inbox], 2, clock=2000)
            self.assertIn(2, st["imported_parts"])
            again, _ = TI.import_bare(self.project, self.bare, 2, st["batch"])       # idempotent
            m = json.loads((self.project / ".film-editor/archive/manifest.json").read_text())
            m["archives"][-1]["batch"] = "takeout-another-export"                   # a bare part of another export
            (self.project / ".film-editor/archive/manifest.json").write_text(json.dumps(m))
            self.bare.unlink()
            st = TB.observe(self.project, [self.inbox], 2, clock=3000)
            self.assertNotIn(2, st["imported_parts"])
            m = json.loads((self.project / ".film-editor/archive/manifest.json").read_text())
            self.assertEqual(len(m["films"]), 1)

    def test_tidy_removes_only_proven_leftovers_not_open(self):
        z = self.inbox / "takeout-20261130T000000Z-001.zip"
        shutil.copy(z, self.inbox / "takeout-20261130T000000Z-001 (1).zip")
        write(self.inbox / "takeout-20261130T000000Z-002 (1).zip", b"different")
        write(self.inbox / "takeout-20261130T000000Z-002.zip", b"other bytes")
        part = self.inbox / "Big trip.mp4.crdownload"
        part.write_bytes(b"V" * 1000)                                           # a byte prefix of the bare file
        write(self.inbox / "orphan.mp4.crdownload", b"x")
        found = {Path(f["path"]).name: f for f in TB.tidy(self.inbox, open_files=lambda p: set())}
        self.assertEqual(found["takeout-20261130T000000Z-001 (1).zip"]["proof"], "sha256")
        self.assertIsNone(found["takeout-20261130T000000Z-002 (1).zip"]["proof"])
        self.assertEqual(found["Big trip.mp4.crdownload"]["proof"], "byte-prefix")
        self.assertIn("no completed file", found["orphan.mp4.crdownload"]["why"])
        self.assertTrue(all(Path(f["path"]).exists() for f in found.values()))   # report only
        TB.tidy(self.inbox, apply=True, open_files=lambda p: {str(part)})
        self.assertTrue(part.exists())                                          # open: kept
        self.assertFalse((self.inbox / "takeout-20261130T000000Z-001 (1).zip").exists())
        self.assertTrue((self.inbox / "takeout-20261130T000000Z-002 (1).zip").exists())
        TB.tidy(self.inbox, apply=True, open_files=lambda p: None)
        self.assertTrue(part.exists())                                          # unknown open state: kept


class ReviewRegressions(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-rr-")).resolve()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    @unittest.skipUnless(shutil.which("lsof"), "lsof not installed")
    def test_a_file_open_inside_a_folder_is_seen_by_the_real_lsof(self):
        d = self.tmp / "scratch"
        f = write(d / "deep" / "held.txt", b"x")
        with open(f, "rb"):
            busy = S.open_paths([d])
            self.assertIsNotNone(busy)
            self.assertTrue(S.open_inside(busy, d), busy)
        self.assertFalse(S.open_inside(S.open_paths([d]) or set(), d))

    def make(self):
        prod = self.tmp / "Prods" / "Film B"
        (prod / "CLAUDE.md").parent.mkdir(parents=True)
        (prod / "CLAUDE.md").write_text("# t\n")
        approve(prod)
        vault = self.tmp / "Vault"
        vault.mkdir()
        pol = S.load_policy()
        pol["relocate"]["min_mb"] = 0
        return prod, vault, pol

    def test_originals_never_move_by_default(self):
        prod, vault, pol = self.make()
        write(prod / "Takeout" / "takeout-x-001.zip", b"z" * 100)
        write(prod / "00 - Source" / "takeout" / "abc.mp4", b"m" * 100)
        pol["relocate"]["select"] = pol["relocate"]["select"] + ["Takeout/", "00 - Source/takeout/"]
        self.assertEqual(R.plan([prod], pol, vault)["items"], [])              # selected but not allowed
        pol["relocate"]["originals_allowed"] = ["Takeout/"]
        self.assertEqual([Path(i["src"]).name for i in R.plan([prod], pol, vault)["items"]], ["takeout-x-001.zip"])

    def test_an_edited_plan_cannot_write_outside_the_vault_or_move_unselected_files(self):
        prod, vault, pol = self.make()
        f = write(prod / "exports" / "a.mov", b"a" * 100)
        p = R.plan([prod], pol, vault)
        p["items"][0]["dest"] = str(self.tmp / "elsewhere" / "a.mov")
        r = R.apply(p, pol, {"state": "connected", "root": str(vault), "free_gb": 1e6}, True, open_files=lambda x: set())
        self.assertEqual(r["relocated"], 0)
        self.assertFalse((self.tmp / "elsewhere").exists())
        g = write(prod / "notes" / "b.mov", b"b" * 100)
        p["items"][0].update(src=str(g), dest=str(vault / "Productions" / "Film B" / "notes" / "b.mov"))
        self.assertEqual(R.apply(p, pol, {"state": "connected", "root": str(vault), "free_gb": 1e6}, True,
                                 open_files=lambda x: set())["relocated"], 0)
        self.assertFalse(f.is_symlink() or g.is_symlink())

    def test_a_failed_copy_refuses_and_leaves_no_partial(self):
        prod, vault, pol = self.make()
        f = write(prod / "exports" / "a.mov", b"a" * 100)
        p = R.plan([prod], pol, vault)
        with mock.patch.object(R.shutil, "copyfileobj", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(R.Refused):
                R.apply(p, pol, {"state": "connected", "root": str(vault), "free_gb": 1e6}, True, open_files=lambda x: set())
        self.assertFalse(list(vault.rglob("*.partial")))
        self.assertTrue(f.is_file() and not f.is_symlink())

    def test_an_interrupted_relocation_is_recovered(self):
        prod, vault, pol = self.make()
        aside = write(prod / "exports" / "a.mov.relocating", b"a" * 100)
        p = R.plan([prod], pol, vault)
        self.assertTrue(any("interrupted" in s["why"] for s in p["skipped"]))
        self.assertEqual(R.recover(aside), "renamed back")
        self.assertTrue((prod / "exports" / "a.mov").is_file())
        dest = write(vault / "a.mov", b"a" * 100)
        os.rename(prod / "exports" / "a.mov", aside)
        os.symlink(dest, prod / "exports" / "a.mov")
        self.assertEqual(R.recover(aside), "finished")
        self.assertFalse(aside.exists())

    def test_a_file_another_production_references_does_not_move(self):
        prod, vault, pol = self.make()
        f = write(prod / "exports" / "shared.mov", b"s" * 100)
        other = self.tmp / "Prods" / "Film C"
        prproj(other / "Film C.prproj", [str(f)])
        pol["production_roots"] = [str(self.tmp / "Prods")]
        self.assertEqual(R.plan([prod], pol, vault)["items"], [])

    def test_status_keeps_the_refused_tier_exit_code_with_need_gb(self):
        a = mock.Mock(project=str(self.tmp), need_gb=1.0)
        with mock.patch.object(S, "disk", fake_disk(30)):
            with mock.patch("sys.stdout"):
                self.assertEqual(S.cmd_status(a), 2)

    def test_an_unplugged_vault_is_a_note_a_swapped_one_a_blocker(self):
        with mock.patch.object(S, "vault_check", lambda *a, **k: {"state": "disconnected", "why": "Film Vault disconnected"}), \
                mock.patch.object(S, "disk", fake_disk(100)):
            (self.tmp / "CLAUDE.md").write_text("# t\n")
            r = S.preflight(self.tmp, S.load_policy(), home=self.tmp)
            self.assertTrue(r["ready"])
        with mock.patch.object(S, "vault_check", lambda *a, **k: {"state": "refused", "why": "swapped"}), \
                mock.patch.object(S, "disk", fake_disk(100)):
            self.assertFalse(S.preflight(self.tmp, S.load_policy(), home=self.tmp)["ready"])


class PreflightCli(unittest.TestCase):
    def test_preflight_runs_with_the_vault_unplugged(self):
        tmp = Path(tempfile.mkdtemp(prefix="fe-pfc-")).resolve()
        try:
            home = tmp / "home"
            home.mkdir()
            (home / "vault.json").write_text(json.dumps({"schema_version": V.SCHEMA, "root": str(tmp / "missing" / "Vault"),
                                                         "mount_point": str(tmp / "missing"), "volume_uuid": "1", "vault_id": "v"}))
            (home / "storage-policy.json").write_text(json.dumps({"tiers_gb": {"healthy": 0, "warning": 0, "restricted": 0, "critical": 0}}))
            proj = tmp / "Film"
            proj.mkdir()
            (proj / "CLAUDE.md").write_text("# t\n")
            env = {k: v for k, v in os.environ.items() if k != "FILM_EDITOR_STORAGE_POLICY"}
            env["FILM_EDITOR_HOME"] = str(home)
            p = subprocess.run([sys.executable, str(SKILL / "scripts/storage.py"), "preflight", "--project", str(proj)],
                               capture_output=True, text=True, env=env, timeout=120)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("vault       : not connected", p.stdout)
            self.assertIn("storage     : READY", p.stdout)
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    try:
        unittest.main(verbosity=2)
    finally:
        shutil.rmtree(HOME, ignore_errors=True)
