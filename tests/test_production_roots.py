#!/usr/bin/env python3
"""Tests for scripts/production_roots.py and its wiring into storage.py, lifecycle.py and session.py startup.

    python3 tests/test_production_roots.py

Synthetic roots in a temporary folder; drives, UUIDs and the internal disk are simulated with a fake probe, so
nothing here depends on what is mounted on the machine running it.
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fe_testkit import ModuleEnv  # noqa: E402

SKILL = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL / "scripts"
ENV = ModuleEnv.temp_home(prefix="fe-roots-home-", FILM_EDITOR_STORAGE_POLICY=None, SPLICE87_STORAGE_ROOTS=None)
ENV.install(globals())


def load(name):
    sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-roots-")).resolve()
        self.home = Path(os.environ["FILM_EDITOR_HOME"])
        for f in ("storage-roots.json", "storage-policy.json", "storage-roots-perf.json"):
            (self.home / f).unlink(missing_ok=True)
        self.PR = load("production_roots")
        self.internal = self.tmp / "Internal Productions"
        self.ext = self.tmp / "Studio SSD" / "Productions"
        self.archive = self.tmp / "Archive Drive" / "Films"
        for d in (self.internal, self.ext, self.archive):
            d.mkdir(parents=True)
        test = self

        class Probe(self.PR.Probe):
            stray = set()
            uuids = {}
            free = {}

            def is_internal(self, path):
                return any(str(path).startswith(str(s)) for s in self.stray) or str(path).startswith(str(test.internal))

            def identity(self, path):
                for prefix, u in self.uuids.items():
                    if str(path).startswith(prefix):
                        return {"mount_point": prefix, "volume_uuid": u}
                raise RuntimeError("no identity")

            def free_gib(self, path):
                for prefix, g in self.free.items():
                    if str(path).startswith(prefix):
                        return g
                return 500.0

            def volumes(self):
                return []

            def volume_info(self, path):
                return {}                                  # never ask diskutil about the test's folders

        self.probe = Probe()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        for f in ("storage-roots.json", "storage-policy.json", "storage-roots-perf.json"):
            (self.home / f).unlink(missing_ok=True)

    def config(self, roots):
        (self.home / "storage-roots.json").write_text(json.dumps({"schema": 1, "roots": roots}))

    def standard(self, **ext):
        self.config([
            dict({"name": "studio", "path": str(self.ext), "kind": "external", "volume_uuid": "AAAA-1",
                  "min_free_gib": 100, "role": "active-productions"}, **ext),
            {"name": "internal", "path": str(self.internal), "kind": "internal", "min_free_gib": 40,
             "role": "active-productions"},
            {"name": "archive", "path": str(self.archive), "kind": "external", "role": "archive"},
        ])
        self.probe.uuids = {str(self.ext.parent): "aaaa-1"}

    def film(self, root, name="My Film"):
        d = root / name
        (d / ".film-editor").mkdir(parents=True)
        (d / "CLAUDE.md").write_text("# film\n")
        return d


class Availability(Base):
    def test_without_configuration_the_storage_policy_roots_are_used_unchanged(self):
        (self.home / "storage-policy.json").write_text(json.dumps({"production_roots": [str(self.internal)]}))
        rs = self.PR.roots(probe=self.probe)
        self.assertEqual([r["path"] for r in rs], [str(self.internal)])
        self.assertEqual(rs[0]["source"], "storage-policy")
        self.assertEqual(rs[0]["role"], "active-productions")
        S = load("storage")
        self.assertEqual(S.load_policy()["production_roots"], [str(self.internal)])

    def test_list_reports_uuid_floor_and_a_missing_drive(self):
        self.standard()
        self.probe.free = {str(self.internal): 12.0}
        shutil.rmtree(self.archive.parent)                           # archive drive unplugged
        sts = {s["name"]: s for s in self.PR.check_all(probe=self.probe)}
        self.assertTrue(sts["studio"]["available"] and sts["studio"]["uuid_ok"])
        self.assertTrue(sts["internal"]["available"])
        self.assertFalse(sts["internal"]["floor_ok"])
        self.assertIn("below the floor", sts["internal"]["warnings"][0])
        self.assertFalse(sts["archive"]["available"])
        self.assertIn("not mounted", sts["archive"]["problems"][0])

    def test_a_swapped_drive_with_another_uuid_is_unavailable(self):
        self.standard()
        self.probe.uuids = {str(self.ext.parent): "bbbb-2"}
        st = self.PR.check(self.PR.configured()[0], self.probe)
        self.assertFalse(st["available"])
        self.assertIn("is not the configured aaaa-1", st["problems"][0])

    def test_a_stray_folder_on_the_internal_disk_is_never_the_external_root(self):
        self.standard(volume_uuid=None)
        self.probe.stray = {self.ext}
        st = self.PR.check(self.PR.configured()[0], self.probe)
        self.assertFalse(st["available"])
        self.assertIn("stray folder", st["problems"][0])

    def test_twin_volume_names_are_detected(self):
        class P(self.PR.Probe):
            def volumes(self):
                return ["Studio SSD", "Studio SSD 1", "Other"]
        self.assertEqual(self.PR.twins("/Volumes/Studio SSD/Productions", P()), ["/Volumes/Studio SSD 1"])
        self.assertEqual(self.PR.twins("/Volumes/Studio SSD 1/Productions", P()), ["/Volumes/Studio SSD"])
        self.assertEqual(self.PR.twins("/Users/x/Movies", P()), [])

    def test_invalid_configuration_is_an_error_never_ignored(self):
        self.config([{"path": "relative/path", "kind": "usb"}])
        with self.assertRaises(self.PR.RootsError):
            self.PR.configured()
        S = load("storage")
        with self.assertRaises(SystemExit):
            S.load_policy()


class ActiveStorage(Base):
    def test_macos_identity_probes_the_mount_for_a_registered_subdirectory(self):
        import vault
        self.standard()
        probe = self.PR.Probe()
        with patch.object(self.PR.sys, "platform", "darwin"), \
                patch.object(probe, "mount_point", return_value=self.ext.parent) as mount, \
                patch.object(vault, "volume_identity", return_value={"volume_uuid": "aaaa-1"}) as identity:
            self.assertEqual(probe.identity(self.ext)["volume_uuid"], "aaaa-1")
        mount.assert_called_once_with(self.ext)
        identity.assert_called_once_with(self.ext.parent)

    def test_refuses_a_wrong_registered_source_volume_before_work_begins(self):
        self.standard()
        self.probe.uuids = {str(self.ext.parent): "bbbb-2"}
        with self.assertRaisesRegex(self.PR.Unavailable, "is not the configured aaaa-1"):
            self.PR.MountedStorage(self.film(self.internal), [self.ext / "source.mov"], probe=self.probe)

    def test_a_disconnected_mount_is_unavailable_even_if_its_directory_exists(self):
        self.standard()
        project = self.film(self.internal)
        disconnected = False
        ismount = os.path.ismount

        def mounted(path):
            if path == self.ext.parent:
                return not disconnected
            return ismount(path)

        with patch.object(self.PR.os.path, "ismount", side_effect=mounted):
            storage = self.PR.MountedStorage(project, [self.ext / "source.mov"], probe=self.probe)
            disconnected = True
            with self.assertRaisesRegex(self.PR.Unavailable, "volume is not mounted"):
                storage.check()

    def test_a_replacement_source_directory_stops_until_a_fresh_verification(self):
        self.standard()
        project = self.film(self.internal)
        source = self.ext / "source.mov"
        source.touch()
        original = self.ext.with_name("Original Productions")
        ismount = os.path.ismount
        with patch.object(self.PR.os.path, "ismount", side_effect=lambda p: p == self.ext.parent or ismount(p)):
            storage = self.PR.MountedStorage(project, [source], probe=self.probe)
            storage.check()
            self.ext.rename(original)
            self.ext.mkdir()
            source.touch()
            with self.assertRaisesRegex(self.PR.Unavailable, "identity changed"):
                storage.check()
            source.unlink()
            self.ext.rmdir()
            original.rename(self.ext)
            with self.assertRaises(self.PR.Unavailable):
                storage.check()
            self.PR.MountedStorage(project, [source], probe=self.probe).check()


class VolumeClassification(Base):
    """MountedStorage decides what a drive is from the filesystem, not from a /Volumes path prefix. A fake volumes
    folder (SPLICE87_VOLUMES_DIR) and a simulated mount table stand in for the machine's."""

    def setUp(self):
        super().setUp()
        self.vols = self.tmp / "Volumes"
        self.vols.mkdir()
        self.project = self.film(self.internal)
        env = patch.dict(os.environ, {"SPLICE87_VOLUMES_DIR": str(self.vols)})
        env.start()
        self.addCleanup(env.stop)
        self.mounts = set()
        ismount = os.path.ismount
        mounted = patch.object(self.PR.os.path, "ismount",
                               side_effect=lambda p: Path(p) in self.mounts or ismount(p))
        mounted.start()
        self.addCleanup(mounted.stop)

    def drive(self, name, uuid="uuid-1"):
        vol = self.vols / name
        (vol / "media").mkdir(parents=True)
        (vol / "media" / "a.mov").write_bytes(b"x")
        self.mounts.add(vol)
        self.probe.uuids[str(vol)] = uuid
        return vol

    def test_an_alias_of_the_internal_disk_in_volumes_is_followed_not_pinned_as_a_drive(self):
        disk = self.tmp / "internal-disk"
        (disk / "Users").mkdir(parents=True)
        (self.vols / "Macintosh HD").symlink_to(disk)
        storage = self.PR.MountedStorage(self.project, [self.vols / "Macintosh HD" / "Users"], rs=[], probe=self.probe)
        storage.check("save")
        self.assertEqual(list(storage.directories), [self.project])
        self.assertEqual(storage.uuids, {})

    def test_the_real_alias_layout_no_longer_stops_a_build_without_registered_roots(self):
        # regression: /Volumes/<internal disk> is a symlink to /, never a mount; it was pinned as a drive (exit 8)
        (self.vols / "Startup").symlink_to("/")
        self.PR.MountedStorage(self.project, [self.vols / "Startup" / "tmp"], rs=[], probe=self.probe).check("save")

    def test_a_plain_folder_in_volumes_is_a_stray_folder_and_refused(self):
        (self.vols / "Gone SSD" / "media").mkdir(parents=True)
        with self.assertRaisesRegex(self.PR.Unavailable, "not a mount point"):
            self.PR.MountedStorage(self.project, [self.vols / "Gone SSD" / "media" / "a.mov"], rs=[], probe=self.probe)
        with self.assertRaisesRegex(self.PR.Unavailable, "not mounted"):
            self.PR.MountedStorage(self.project, [self.vols / "Absent" / "a.mov"], rs=[], probe=self.probe)

    def test_an_internal_volume_mounted_in_volumes_is_not_treated_as_removable(self):
        vol = self.drive("Second Internal")
        self.probe.volume_info = lambda path: {"internal": True, "removable": False, "ejectable": False}
        storage = self.PR.MountedStorage(self.project, [vol / "media" / "a.mov"], rs=[], probe=self.probe)
        self.assertNotIn(vol, storage.directories)

    def test_a_removable_drive_is_pinned_with_its_uuid_and_a_swap_at_the_same_path_stops(self):
        vol = self.drive("Source SSD")
        now = [0.0]
        storage = self.PR.MountedStorage(self.project, [vol / "media" / "a.mov"], rs=[], probe=self.probe,
                                         clock=lambda: now[0], uuid_every=5)
        self.assertTrue(storage.directories[vol])
        self.assertEqual(storage.uuids, {vol: "uuid-1"})
        self.probe.uuids[str(vol)] = "uuid-2"          # another drive at the same path, same root inode
        now[0] = 1.0
        storage.check("send")                         # within the throttle: stat only
        storage.check()
        now[0] = 6.0
        with self.assertRaisesRegex(self.PR.Unavailable, "UUID is now uuid-2, not uuid-1"):
            storage.check("send")
        with self.assertRaises(self.PR.Unavailable):  # sticky
            storage.check()
        self.assertTrue(storage.project_intact(), "a lost source volume leaves the production directory intact")

    def test_a_save_always_rereads_the_uuid(self):
        vol = self.drive("Source SSD")
        storage = self.PR.MountedStorage(self.project, [vol / "media" / "a.mov"], rs=[], probe=self.probe,
                                         clock=lambda: 0.0, uuid_every=3600)
        storage.check("save")
        del self.probe.uuids[str(vol)]                 # the volume no longer answers
        with self.assertRaisesRegex(self.PR.Unavailable, "cannot re-read the volume UUID"):
            storage.check("save")

    def test_a_replaced_production_directory_is_not_intact(self):
        vol = self.drive("Source SSD")
        storage = self.PR.MountedStorage(self.project, [vol / "media" / "a.mov"], rs=[], probe=self.probe)
        self.project.rename(self.project.with_name("moved"))
        self.project.mkdir()
        with self.assertRaisesRegex(self.PR.Unavailable, "identity changed"):
            storage.check()
        self.assertFalse(storage.project_intact())

    def test_a_production_on_the_lost_volume_is_not_intact(self):
        vol = self.drive("Source SSD")
        project = vol / "Film"
        project.mkdir()
        storage = self.PR.MountedStorage(project, [], rs=[], probe=self.probe, clock=lambda: 0.0)
        self.probe.uuids[str(vol)] = "uuid-9"
        with self.assertRaises(self.PR.Unavailable):
            storage.check("save")
        self.assertFalse(storage.project_intact())


class Resolution(Base):
    def test_resolve_finds_a_production_and_refuses_duplicates(self):
        self.standard()
        self.film(self.ext, "My Film")
        self.film(self.internal, "Other Film")
        self.assertEqual(self.PR.resolve("My Film", probe=self.probe)["path"], str(self.ext / "My Film"))
        self.assertEqual(self.PR.resolve("my film", probe=self.probe)["root"], "studio")
        self.film(self.internal, "My Film 1")
        with self.assertRaises(self.PR.Unavailable) as c:
            self.PR.resolve("My Film", probe=self.probe)
        self.assertIn("ambiguous", str(c.exception))
        self.film(self.internal, "My Film")
        with self.assertRaises(self.PR.Unavailable):
            self.PR.resolve("Other Film 1", probe=self.probe)

    def test_a_scratch_role_root_is_scratch_only_never_a_production_root(self):
        scratch = self.tmp / "Scratch Drive" / "Jobs"
        scratch.mkdir(parents=True)
        self.film(scratch, "My Film")                               # a job folder that happens to share the name
        self.config([{"name": "studio", "path": str(self.ext), "kind": "external", "role": "active-productions"},
                     {"name": "jobs", "path": str(scratch), "kind": "external", "role": "scratch"}])
        self.film(self.ext, "My Film")
        self.assertEqual([r["name"] for r in self.PR.scratch_roots()], ["jobs"])
        self.assertEqual(self.PR.active_paths(), [str(self.ext)])
        self.assertEqual(self.PR.resolve("My Film", probe=self.probe)["root"], "studio")
        self.assertEqual(self.PR.default(probe=self.probe)["name"], "studio")
        self.config([{"name": "x", "path": str(scratch), "kind": "external", "role": "temp"}])
        with self.assertRaisesRegex(self.PR.RootsError, "role must be one of"):
            self.PR.configured()

    def test_not_found_names_the_unavailable_roots_that_might_hold_it(self):
        self.standard()
        shutil.rmtree(self.ext.parent)
        with self.assertRaises(self.PR.Unavailable) as c:
            self.PR.resolve("My Film", probe=self.probe)
        self.assertIn("studio", str(c.exception))

    def test_default_is_the_first_available_active_root_above_its_floor(self):
        self.standard()
        self.assertEqual(self.PR.default(probe=self.probe)["name"], "studio")
        self.probe.free = {str(self.ext): 50.0}                    # below the 100 GiB floor
        with self.assertRaisesRegex(self.PR.Unavailable, "does not fall back to the internal disk"):
            self.PR.default(probe=self.probe)
        self.standard()
        self.config([dict(r, allow_fallback=True) if r["kind"] == "internal" else r
                     for r in json.loads((self.home / "storage-roots.json").read_text())["roots"]])
        self.assertEqual(self.PR.default(probe=self.probe)["name"], "internal", "an explicit, recorded opt-in")
        self.probe.free = {str(self.ext): 50.0, str(self.internal): 10.0}
        with self.assertRaises(self.PR.Unavailable):
            self.PR.default(probe=self.probe)

    def test_configured_active_roots_are_production_roots_for_lifecycle_and_storage(self):
        self.standard()
        S = load("storage")
        pol = S.load_policy()
        self.assertIn(str(self.ext), pol["production_roots"])
        self.assertIn(str(self.internal), pol["production_roots"])
        self.assertNotIn(str(self.archive), pol["production_roots"])
        prod = self.film(self.ext)
        (prod / "exports").mkdir()
        L = load("lifecycle")
        self.assertEqual(L.production_of(prod / "exports", pol), prod.resolve())
        names = [r["production"] for r in L.status(pol, measure=False)]
        self.assertIn("My Film", names)


class DriveProtection(Base):
    def unplug(self):
        self.config([{"name": "studio", "path": str(self.ext), "kind": "external", "role": "active-productions"}])
        prod = self.film(self.ext)
        shutil.rmtree(self.ext.parent)
        return prod

    def test_watch_stops_a_long_job_when_the_drive_goes(self):
        self.config([{"name": "studio", "path": str(self.ext), "kind": "external", "role": "active-productions"}])
        prod = self.film(self.ext)
        w = self.PR.watch(prod, probe=self.probe)
        self.assertTrue(w["ok"], w)
        shutil.rmtree(self.ext.parent)
        w = self.PR.watch(prod, probe=self.probe)
        self.assertFalse(w["ok"])
        self.assertIn("not mounted", w["problems"][0])
        p = subprocess.run([sys.executable, str(SCRIPTS / "storage.py"), "watch", "--project", str(prod)],
                           capture_output=True, text=True, env=os.environ.copy())
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("STOP", p.stdout)

    def test_the_storage_gate_refuses_writing_to_an_unplugged_root_even_with_override(self):
        prod = self.unplug()
        S = load("storage")
        for override in (False, True):
            with self.assertRaises(S.StorageRefused) as c:
                S.gate(prod / "exports" / "film.mp4", "export", 1.0, override=override, quiet=True)
            self.assertIn("unavailable", str(c.exception))

    def test_lifecycle_status_shows_the_root_offline_not_the_production_gone(self):
        self.unplug()
        L = load("lifecycle")
        S = load("storage")
        rows = L.status(S.load_policy(), measure=False)
        root_rows = [r for r in rows if r.get("root")]
        self.assertEqual(root_rows[0]["state"], "unavailable")
        self.assertEqual(L.warnings(S.load_policy()), [])            # the storage preflight reports it instead

    def test_startup_refuses_premiere_work_when_the_production_root_is_missing(self):
        prod = self.unplug()
        env = {**os.environ, "SPLICE87_APP_BOUNDARY": "fake"}
        p = subprocess.run([sys.executable, str(SCRIPTS / "session.py"), "startup", "--project", str(prod),
                            "--expect-project", "My Film.prproj"], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("BLOCKED: production root:", p.stdout)
        self.assertIn("NOT READY", p.stdout)
        self.assertFalse((self.home / "premiere-lease.json").exists())

    def test_preflight_blocks_on_its_own_root_and_warns_about_others(self):
        self.standard()
        prod = self.film(self.internal)
        self.probe.free = {str(self.internal): 20.0}
        S = load("storage")
        shutil.rmtree(self.ext.parent)
        f = S.production_root_findings(prod, self.probe)
        self.assertEqual(f["root"], "internal")
        self.assertEqual(f["problems"], [])
        self.assertTrue(any("below the floor" in w for w in f["warnings"]))
        self.assertTrue(any("studio" in w and "unavailable" in w for w in f["warnings"]))


class Perf(Base):
    def test_perf_is_bounded_self_cleaning_and_cached(self):
        self.config([{"name": "internal", "path": str(self.internal), "kind": "internal", "role": "active-productions"}])
        before = sorted(os.listdir(self.internal))
        r = self.PR.perf("internal", size_mib=2, small_files=5, probe=self.probe)
        self.assertTrue(r["cleaned"])
        self.assertGreater(r["write_mib_s"], 0)
        self.assertEqual(sorted(os.listdir(self.internal)), before)
        self.assertEqual(self.PR.cached_perf(str(self.internal))["size_mib"], 2)
        with self.assertRaises(self.PR.RootsError):
            self.PR.perf("internal", size_mib=999999, probe=self.probe)

    def test_perf_refuses_an_unavailable_root(self):
        self.config([{"name": "studio", "path": str(self.ext), "kind": "external", "role": "active-productions"}])
        shutil.rmtree(self.ext.parent)
        with self.assertRaises(self.PR.Unavailable):
            self.PR.perf("studio", size_mib=1, probe=self.probe)

    def test_cli_list_and_default_with_the_example_configuration_shape(self):
        example = json.loads((SKILL / "assets" / "templates" / "storage-roots.example.json").read_text())
        self.assertEqual(self.PR.validate(example), [])
        self.config([{"name": "internal", "path": str(self.internal), "kind": "internal", "role": "active-productions"}])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.PR.main(["default"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), str(self.internal))


if __name__ == "__main__":
    unittest.main()
