#!/usr/bin/env python3
"""Studio housekeeping (scripts/housekeeping.py) on synthetic preferences and temporary folders only.

    python3 tests/test_housekeeping.py
"""
import contextlib
import io
import json
import os
import re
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

TMP = Path(tempfile.mkdtemp(prefix="s87-housekeeping-test-")).resolve()
HOME = TMP / "data"
HOME.mkdir()
ENV = ModuleEnv(FILM_EDITOR_HOME=HOME, FILM_EDITOR_STORAGE_POLICY=None)
ENV.install(globals())
import housekeeping as H  # noqa: E402


def ae_value(path):
    """The way After Effects writes a path: ASCII quoted, other bytes in hexadecimal, long values continued."""
    raw, out, run = path.encode(), "", b""
    for i in range(len(raw)):
        if raw[i] < 128:
            run += raw[i:i + 1]
        else:
            out += f'"{run.decode()}"' if run else ""
            out += f"{raw[i]:02X}"
            run = b""
    out += f'"{run.decode()}"' if run else ""
    if out.count('"') == 2 and len(out) > 40:
        out = out[:30] + '"\\\r\t\t"' + out[30:]
    return out


def ae_prefs(paths):
    body = "".join(f'\t"MRU Project Path ID # {n}, File Path" = {ae_value(p)}\r'
                   f'\t"MRU Project Path ID # {n}, IsAnywhere" = 00\r'
                   f'\t"MRU Project Path ID # {n}, Last Opened" = "2026010{n}T000000"\r' for n, p in enumerate(paths))
    return ('# After Effects Preferences\r["Most Recently Used (MRU) Search v2"]\r\t"MRU Footage Path ID # 0, File Path" = "/f/scene.aep"\r'
            + body + '\t"MRU Version" = 00000004\r\r["Notifications"]\r').encode()


def pr_prefs(paths):
    rows = [f"\t\t<BE.Prefs.MRU.Document.{n}>{p.replace('&', '&amp;')}</BE.Prefs.MRU.Document.{n}>\n" for n, p in enumerate(paths)]
    rows += [f"\t\t<BE.Prefs.MRU.Document.Date.{n}>date{n}</BE.Prefs.MRU.Document.Date.{n}>\n" for n in range(len(paths))]
    return ("<Prefs>\n" + "".join(rows) + "\t\t<BE.Prefs.MRU.SequencePreset>x</BE.Prefs.MRU.SequencePreset>\n</Prefs>\n").encode()


def quiet(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = H.main([str(a) for a in argv])
    return code, out.getvalue()


class Recents(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(dir=TMP))
        self.files = []
        for name in ("Film • V01 & more with a long descriptive name.aep", "scene.aep", "Film B.aep"):
            (self.d / name).write_bytes(b"x")
            self.files.append(str(self.d / name))
        self.files.insert(1, str(self.d / "gone.aep"))
        self.home = self.d / "home"

    def prefs(self, app):
        name = {"after-effects": "Library/Preferences/Adobe/After Effects/27.0/Adobe After Effects 27.0 Prefs.txt",
                "premiere": "Documents/Adobe/Premiere Pro/26.0/Profile-x/Adobe Premiere Pro Prefs"}[app]
        p = self.home / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes((ae_prefs if app == "after-effects" else pr_prefs)(self.files))
        return p

    def test_reads_back_every_path(self):
        self.assertEqual(list(H.entries("after-effects", ae_prefs(self.files)).values()), self.files)
        self.assertEqual(list(H.entries("premiere", pr_prefs(self.files)).values()), self.files)

    def test_pruning_equals_a_file_written_without_the_entry(self):
        kept = [self.files[0], self.files[2], self.files[3]]
        for app, make in (("after-effects", ae_prefs), ("premiere", pr_prefs)):
            pruned = H.prune(app, make(self.files), {1})
            self.assertEqual(list(H.entries(app, pruned).values()), kept)
            self.assertEqual(H.prune(app, make(self.files), set()), make(self.files), "no drop, no change")
        self.assertIn(b"MRU Footage Path ID # 0", H.prune("after-effects", ae_prefs(self.files), {0, 1, 2, 3}))
        self.assertIn(b"<BE.Prefs.MRU.Document.Date.1>date2<", H.prune("premiere", pr_prefs(self.files), {1}),
                      "an entry keeps its own date")

    def test_default_drops_missing_and_generic_is_opt_in(self):
        for app in H.APPS:
            p = self.prefs(app)
            before = p.read_bytes()
            with mock.patch.object(H, "running", return_value=False):
                quiet("--home", self.home, "recents", "--app", app)
                self.assertEqual(p.read_bytes(), before, "a preview writes nothing")
                self.assertEqual(quiet("--home", self.home, "recents", "--app", app, "--apply")[0], 0)
                self.assertEqual(list(H.entries(app, p.read_bytes()).values()), [self.files[0], *self.files[2:]])
                self.assertEqual(quiet("--home", self.home, "recents", "--app", app, "--generic", "--apply")[0], 0)
                self.assertEqual(list(H.entries(app, p.read_bytes()).values()), [self.files[0], self.files[3]])
            backups = sorted(p.parent.glob("*.bak-recents-*"))
            self.assertEqual(backups[0].read_bytes(), before)
        self.assertTrue(all(Path(f).exists() for f in self.files if "gone" not in f), "projects are never touched")

    def test_refuses_while_running_or_unknown(self):
        for state in (True, None):
            p = self.prefs("premiere")
            before = p.read_bytes()
            with mock.patch.object(H, "running", return_value=state):
                code, out = quiet("--home", self.home, "recents", "--app", "premiere", "--apply")
            self.assertEqual((code, p.read_bytes()), (2, before))
            self.assertIn("refused", out)

    def test_app_started_meanwhile_writes_nothing(self):
        p = self.prefs("premiere")
        before = p.read_bytes()
        with mock.patch.object(H, "running", return_value=True), self.assertRaises(H.Refusal):
            H.prune_file("premiere", p, {1}, H.entries("premiere", before))
        self.assertEqual(p.read_bytes(), before)
        self.assertEqual(list(p.parent.iterdir()), [p], "a refusal leaves no backup or partial file")

    def test_a_list_that_changed_since_it_was_read_is_refused(self):
        p = self.prefs("premiere")
        seen = H.entries("premiere", p.read_bytes())
        p.write_bytes(H.prune("premiere", p.read_bytes(), {1}))
        now = p.read_bytes()
        with mock.patch.object(H, "running", return_value=False), self.assertRaisesRegex(H.Refusal, "changed since"):
            H.prune_file("premiere", p, {1}, seen)
        self.assertEqual(p.read_bytes(), now)

    def test_unknown_forms_and_repeated_numbers_are_refused(self):
        tag = b"<BE.Prefs.MRU.Document.%d>%s</BE.Prefs.MRU.Document.%d>\n"
        for app, data in (("premiere", tag % (0, b"/f/live", 0) + tag % (1, b"/f/b", 1) + tag % (0, b"/f/gone", 0)),
                          ("premiere", tag % (0, b"/f/a", 0) + b"<BE.Prefs.MRU.Document.1/>\n"),
                          ("premiere", tag % (0, b"/f/a", 0) + b"<BE.Prefs.MRU.Document.Is.Cloud.0>1</BE.Prefs.MRU.Document.Is.Cloud.0>\n"),
                          ("after-effects", ae_prefs(["/f/a", "/f/b"]).split(b'\r\t"MRU Version"')[0])):
            p = self.prefs(app)
            p.write_bytes(data)
            with mock.patch.object(H, "running", return_value=False), self.assertRaisesRegex(H.Refusal, "does not know"):
                H.prune_file(app, p, {0}, H.entries(app, data))
            self.assertEqual(p.read_bytes(), data)

    def test_more_than_ten_entries_in_text_order(self):
        paths = [f"/f/{n}.aep" for n in range(12)]
        for app, make in (("after-effects", ae_prefs), ("premiere", pr_prefs)):
            p, data = self.prefs(app), make(paths)
            rx = H.AE_ENTRY if app == "after-effects" else H.PR_ENTRY
            blocks = sorted((m[0] for m in rx.finditer(data)), key=lambda b: b.split(b"#")[-1] if app == "after-effects" else b)
            p.write_bytes(rx.sub(b"", data) + b"".join(blocks))
            with mock.patch.object(H, "running", return_value=False):
                H.prune_file(app, p, {3}, H.entries(app, p.read_bytes()))
            self.assertEqual([v for _, v in sorted(H.entries(app, p.read_bytes()).items())], paths[:3] + paths[4:])

    def test_unmounted_volume_is_not_missing(self):
        self.assertEqual(H.verdict("/Volumes/X/Film/Film.prproj"), "offline")
        (self.d / "films").symlink_to("/Volumes/X/Films")
        self.assertEqual(H.verdict(str(self.d / "films" / "a.prproj")), "offline", "also through a link")
        self.assertEqual(H.verdict(None), "unreadable")
        self.assertEqual(H.verdict("/f/a\0"), "unreadable")
        self.assertIsNone(H.ae_path(b'"/a"E2809'), "an odd hexadecimal run is not guessed")

    def test_generic_names(self):
        for n in ("scene.aep", "composition.aep", "Untitled Project.prproj", "Untitled Project fe3ed5d1 - 1.aep", "validate-162540.prproj"):
            self.assertTrue(H.GENERIC.fullmatch(n), n)
        for n in ("Harbour Film.prproj", "Project Face.prproj", "Project Decade.prproj", "Comp Ada.aep", "testbed.aep", "Opening scene.aep", "Scene of the crime.aep", "Project Summer.prproj"):
            self.assertFalse(H.GENERIC.fullmatch(n), n)


class Quarantine(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(dir=TMP))
        self.a = self.make("a/notes.txt")
        self.b = self.make("b/notes.txt")
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(H.storage, "open_paths", return_value=set()).start()

    def make(self, rel, age_hours=72):
        p = self.d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(rel)
        t = time.time() - age_hours * 3600
        os.utime(p, (t, t))
        os.utime(p.parent, (t, t))
        return p.parent

    def test_round_trip(self):
        rows, manifest = H.quarantine([self.a, self.b], "test", self.d / "q")
        self.assertIsNone(manifest)
        self.assertTrue(self.a.exists(), "a preview moves nothing")
        rows, manifest = H.quarantine([self.a, self.b], "test", self.d / "q", apply=True)
        self.assertFalse(self.a.exists() or self.b.exists())
        self.assertEqual([i["state"] for i in json.loads(manifest.read_text())["items"]], ["quarantined"] * 2)
        self.assertIn(str(manifest), [q["manifest"] for q in H.held()])
        self.assertEqual([r["why"] for r in H.restore(manifest, apply=True)], [None, None])
        self.assertEqual((self.a / "notes.txt").read_text(), "a/notes.txt")
        self.assertEqual({r["why"] for r in H.restore(manifest, apply=True)}, {"already in place"})
        self.assertNotIn(str(manifest), [q["manifest"] for q in H.held()])

    def test_restore_never_replaces(self):
        _, manifest = H.quarantine([self.a], "test", self.d / "q", apply=True)
        self.make("a/new.txt")
        self.assertEqual(H.restore(manifest, apply=True)[0]["why"], "something else is at the original place")
        self.assertTrue((self.a / "new.txt").exists())

    def test_refusals(self):
        self.make("prod/.film-editor/x"), self.make("prod/exports/x")
        self.make("repo/.git/x"), self.make("outer/inner/.git/x")
        link = self.d / "link"
        link.symlink_to(self.a)
        for path, why in ((self.d / "prod/exports", "production"), (self.d / "repo", "git checkout"),
                          (self.d / "outer", "contains"), (link, "symlink"), (self.make("new/x", 1), "changed"),
                          (self.d / "nothing", "missing"), (Path("/"), "mount point")):
            self.assertIn(why, H.refusal(path, 24) or "", str(path))
        with mock.patch.object(H.storage, "open_paths", return_value=None):
            self.assertIn("cannot be checked", H.refusal(self.a, 24))
        with mock.patch.object(H.storage, "open_paths", return_value={str(self.a / "notes.txt")}):
            self.assertIn("open in", H.refusal(self.a, 24))
        for bad in ([self.a, self.a / "notes.txt"], [self.a, self.a]):
            with self.assertRaises(H.Refusal):
                H.quarantine(bad, "test", self.d / "q", apply=True)
        with self.assertRaises(H.Refusal):
            H.quarantine([self.a], "test", self.a / "q", apply=True)

    def test_a_linked_data_home_and_a_moved_folder_still_restore(self):
        link = self.d / "home-link"
        link.symlink_to(HOME)
        with mock.patch.object(H, "data_home", return_value=link), mock.patch.object(H.storage, "is_internal", return_value=True):
            _, manifest = H.quarantine([self.a], "test", apply=True)
            self.assertEqual([r["why"] for r in H.restore(manifest, apply=True)], [None])
        _, manifest = H.quarantine([self.b], "test", self.d / "q", apply=True)
        moved = self.d / "q-renamed"
        (self.d / "q").rename(moved)
        self.assertEqual([r["why"] for r in H.restore(moved / manifest.parent.name / "manifest.json", apply=True)], [None])
        self.assertTrue((self.a / "notes.txt").exists() and (self.b / "notes.txt").exists())

    def test_a_failed_move_is_reported_and_the_rest_continue(self):
        real = os.rename
        with mock.patch.object(H.os, "rename", side_effect=lambda s, d: real(s, d) if Path(s) != self.a else self.fail_move()):
            code, out = quiet("quarantine", self.a, self.b, "--reason", "x", "--to", self.d / "q", "--apply")
        self.assertEqual(code, 2)
        self.assertIn("could not be moved", out)
        manifest = Path(re.search(r"manifest: (.*)", out)[1])
        self.assertTrue(self.a.exists() and not self.b.exists())
        self.assertEqual([r["why"] for r in H.restore(manifest, apply=True)], ["already in place", None])

    @staticmethod
    def fail_move():
        raise PermissionError(13, "Permission denied")

    def test_hostile_or_stale_manifests(self):
        _, manifest = H.quarantine([self.a], "test", self.d / "q", apply=True)
        self.assertIn("already in a quarantine", H.refusal(manifest.parent / "000" / "a", 24))
        doc = json.loads(manifest.read_text())
        (manifest.parent / "001").symlink_to(self.b.parent)
        for to in ("001/b", "../../b", str(self.b), "000/.."):
            manifest.write_text(json.dumps({**doc, "items": [{**doc["items"][0], "to": to}]}))
            self.assertEqual(H.restore(manifest, apply=True)[0]["why"], "not in this quarantine folder", to)
        self.assertTrue(self.b.exists())
        manifest.write_text(json.dumps(doc))
        (manifest.parent / "000" / "a").rename(self.d / "elsewhere")
        self.make("a/other.txt")
        self.assertEqual(H.restore(manifest)[0]["why"], "the quarantined copy is gone")
        for bad in ("[]", '{"kind": "splice87/quarantine", "items": null}', '{"kind": "splice87/quarantine", "items": ["x"]}'):
            manifest.write_text(bad)
            self.assertEqual(quiet("restore", manifest)[0], 2, bad)

    def test_a_manifest_that_cannot_be_updated_hides_nothing(self):
        real, calls = H.write_json, []

        def full_disk(path, doc):
            calls.append(path)
            if len(calls) == 2:
                raise OSError(28, "No space left on device")
            real(path, doc)
        with mock.patch.object(H, "write_json", full_disk):
            rows, manifest = H.quarantine([self.a, self.b], "test", self.d / "q", apply=True)
        self.assertEqual([bool(r["why"]) for r in rows], [False, True])
        self.assertTrue(self.b.exists() and not self.a.exists(), "nothing else moves")
        calls.clear()
        with mock.patch.object(H, "write_json", full_disk), self.assertRaises(OSError):
            H.restore(manifest, apply=True)
        self.assertTrue(self.a.exists(), "it moved back before the write failed")
        self.assertEqual([r["why"] for r in H.restore(manifest)], ["already in place"] * 2)

    def test_a_refused_item_does_not_stop_the_others(self):
        code, out = quiet("quarantine", self.a, self.d / "nothing", "--reason", "x", "--to", self.d / "q", "--apply")
        self.assertEqual(code, 2)
        self.assertFalse(self.a.exists())
        self.assertIn("refused", out)


class Audit(unittest.TestCase):
    def test_the_router_reaches_it_with_a_project_and_audits_by_default(self):
        import splice
        with mock.patch.object(H, "audit", return_value={"free_gb": {}, "generic_projects": None, "recents": [],
                                                         "worktrees": None, "quarantine": []}):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(splice.main(["housekeeping", "--project", str(TMP)]), 0)
        self.assertIn("read-only", out.getvalue())

    def test_reads_only_and_survives_missing_tools(self):
        with mock.patch.object(H.subprocess, "run", side_effect=OSError("no such tool")):
            rep = H.audit(TMP / "empty-home", checkout=SKILL)
        self.assertIsNone(rep["generic_projects"])
        self.assertIsNone(rep["worktrees"])
        self.assertTrue(rep["free_gb"])


if __name__ == "__main__":
    unittest.main()
