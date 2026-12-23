#!/usr/bin/env python3
"""Studio housekeeping (scripts/housekeeping.py) on synthetic preferences and temporary folders only.

    python3 tests/test_housekeeping.py
"""
import contextlib
import io
import json
import os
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
            H.prune_file("premiere", p, {1})
        self.assertEqual(p.read_bytes(), before)

    def test_unmounted_volume_is_not_missing(self):
        self.assertEqual(H.verdict("/Volumes/No Such Drive 87/Film/Film.prproj"), "offline")
        self.assertEqual(H.verdict(None), "unreadable")
        self.assertIsNone(H.ae_path(b'"/a"E2809'), "an odd hexadecimal run is not guessed")

    def test_generic_names(self):
        for n in ("scene.aep", "composition.aep", "Untitled Project.prproj", "Untitled Project fe3ed5d1 - 1.aep", "validate-162540.prproj"):
            self.assertTrue(H.GENERIC.fullmatch(n), n)
        for n in ("Eurotrip.prproj", "Opening scene.aep", "Scene of the crime.aep", "Project Summer.prproj"):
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
