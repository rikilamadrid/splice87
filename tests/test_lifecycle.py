#!/usr/bin/env python3
"""Production lifecycle: schema, guarded transitions, vault verification, cleanup, protected productions and the
preflight report. Synthetic productions, a synthetic vault volume; no real disks, no Premiere.

    python3 tests/test_lifecycle.py
"""
import gzip
import json
import os
import shutil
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
import lifecycle as L  # noqa: E402
import storage as S  # noqa: E402
import vault as V  # noqa: E402

ENV = ModuleEnv.temp_home(prefix="fe-lifecycle-home-", FILM_EDITOR_STORAGE_POLICY=None)
ENV.install(globals())
HOME = Path(ENV["FILM_EDITOR_HOME"])


def prproj(path, sequences):
    """A gzip Premiere-like project: Sequence -> track group -> track -> track item -> subclip -> clip -> source ->
    Media, linked by ObjectRef/ObjectURef as Premiere links them. sequences: {name: [media path, ...]}."""
    parts, n = ['<?xml version="1.0" encoding="UTF-8"?>', '<PremiereData Version="3">'], [0]

    def oid():
        n[0] += 1
        return str(n[0])
    for name, media in sequences.items():
        tg, tr = oid(), f"track-{oid()}"
        parts.append(f'<Sequence ObjectUID="seq-{oid()}"><Node Version="1"/><Name>{name}</Name>'
                     f'<TrackGroups><TrackGroup><Second ObjectRef="{tg}"/></TrackGroup></TrackGroups></Sequence>')
        items = []
        for m in media:
            ti, sc, cl, so, mu = oid(), oid(), oid(), oid(), f"media-{oid()}"
            items.append(f'<TrackItem ObjectRef="{ti}"/>')
            parts.append(f'<VideoClipTrackItem ObjectID="{ti}"><ClipTrackItem><SubClip ObjectRef="{sc}"/></ClipTrackItem></VideoClipTrackItem>')
            parts.append(f'<SubClip ObjectID="{sc}"><Clip ObjectRef="{cl}"/></SubClip>')
            parts.append(f'<VideoClip ObjectID="{cl}"><Clip><Source ObjectRef="{so}"/></Clip></VideoClip>')
            parts.append(f'<VideoMediaSource ObjectID="{so}"><MediaSource><Media ObjectURef="{mu}"/></MediaSource></VideoMediaSource>')
            parts.append(f'<Media ObjectUID="{mu}"><FilePath>{m}</FilePath><ActualMediaFilePath>{m}</ActualMediaFilePath></Media>')
        parts.append(f'<VideoTrackGroup ObjectID="{tg}"><TrackGroup><Tracks><Track Index="0" ObjectURef="{tr}"/></Tracks></TrackGroup></VideoTrackGroup>')
        parts.append(f'<VideoClipTrack ObjectUID="{tr}"><ClipTrack><ClipItems><TrackItems>{"".join(items)}</TrackItems></ClipItems></ClipTrack></VideoClipTrack>')
    parts.append("</PremiereData>")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes(gzip.compress("\n".join(parts).encode()))


class Base(unittest.TestCase):
    def setUp(self):
        ENV.apply()     # also when these classes run from another module: never the real FILM_EDITOR_HOME
        assert Path(os.environ["FILM_EDITOR_HOME"]) == HOME
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-lifecycle-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        kind = mock.patch.object(V, "filesystem_type", return_value="apfs")      # the vault here is a plain folder
        kind.start()
        self.addCleanup(kind.stop)
        p = mock.patch.object(V.os.path, "ismount", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.trash = self.tmp / "Trash"          # the synthetic volume's Trash: Linux CI has none of its own
        self.trash.mkdir()
        p = mock.patch.object(V, "default_trash", return_value=self.trash)
        p.start()
        self.addCleanup(p.stop)
        idx = HOME / L.INDEX_FILE
        idx.unlink(missing_ok=True)
        self.addCleanup(idx.unlink, missing_ok=True)
        self.volume = self.tmp / "volume"
        self.volume.mkdir()
        self.identity = {"mount_point": str(self.volume), "volume_uuid": "synthetic-volume"}
        self.inspector = lambda path: dict(self.identity)
        self.vcfg = self.tmp / "config" / "vault.json"
        self.vault = V.Vault(self.vcfg, inspector=self.inspector)
        self.vault.register(self.volume)
        self.roots = self.tmp / "Productions"
        self.prod = self.roots / "Synthetic Trip"
        (self.prod / "01 - Footage").mkdir(parents=True)
        (self.prod / "01 - Footage" / "a.mp4").write_bytes(b"synthetic clip a" * 100)
        (self.prod / "01 - Footage" / "b.mp4").write_bytes(b"synthetic clip b" * 100)
        (self.prod / "music").mkdir()
        (self.prod / "music" / "song.wav").write_bytes(b"synthetic song" * 50)
        (self.prod / "exports").mkdir()
        (self.prod / "exports" / "film.mp4").write_bytes(b"synthetic export")
        prproj(self.prod / "Synthetic Trip.prproj", {
            "Film Master": [self.prod / "01 - Footage" / "a.mp4", self.prod / "music" / "song.wav"],
            "Old Draft": [self.prod / "01 - Footage" / "gone.mp4"]})
        self.pol = {**S.load_policy(), "production_roots": [str(self.roots)], "protected_productions": []}

    def set(self, to, **kw):
        kw.setdefault("by", "test agent")
        # the delivery package has its own tests (test_delivery.py) and one real case below (DeliveryGate)
        kw.setdefault("delivery", lambda prod: {"ok": True, "problems": [], "verified": ["stub package"], "package": "stub"})
        return L.transition(self.prod, to, pol=self.pol, vault_config=self.vcfg, inspector=self.inspector, **kw)

    def to_approved(self, deliverables=("Film Master",)):
        self.set("editing")
        self.set("review")
        return self.set("approved", approved_by="director", deliverables=deliverables)

    def archive(self, rel="Productions/Synthetic Trip"):
        return self.vault.archive(self.prod, rel)

    def clear_local(self, keep_state=True):
        """What vault.py reclaim-apply does with the director's approval: local copies go (here: deleted)."""
        for child in list(self.prod.iterdir()):
            if child.name == ".film-editor" and keep_state:
                for c in child.iterdir():
                    if c.name != "lifecycle.json":
                        shutil.rmtree(c) if c.is_dir() else c.unlink()
                continue
            shutil.rmtree(child) if child.is_dir() and not child.is_symlink() else child.unlink()


class Schema(unittest.TestCase):
    def test_valid_and_invalid_documents(self):
        doc = L.fresh("P")
        self.assertEqual(L.validate(doc), [])
        doc["history"] = [{"at": "t", "from": "active", "to": "editing", "by": "x"}]
        self.assertEqual(L.validate(doc), ["state differs from the last history entry"])
        doc["state"] = "editing"
        self.assertEqual(L.validate(doc), [])
        bad = dict(doc, state="finished")
        self.assertTrue(any("state must be" in e for e in L.validate(bad)))
        skip = dict(doc, history=[{"at": "t", "from": "active", "to": "approved", "by": "x"}], state="approved")
        self.assertTrue(any("not an allowed transition" in e for e in L.validate(skip)))
        self.assertTrue(L.validate({"schema": 1}))
        ex = dict(doc, cleanup_exception={"reason": "", "approved_by": "d", "at": "t", "keep": ["x"]})
        self.assertTrue(any("cleanup_exception" in e for e in L.validate(ex)))
        self.assertTrue(any("archive" in e for e in L.validate(dict(doc, archive="../escape"))))

    def test_invalid_state_file_is_refused_not_reset(self):
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / ".film-editor").mkdir()
            (Path(t) / L.STATE_FILE).write_text('{"schema": 1, "state": "archived"}')
            with self.assertRaises(L.Refused):
                L.load(t)
            (Path(t) / L.STATE_FILE).write_text("{nope")
            with self.assertRaises(L.Refused):
                L.load(t)

    def test_cli_validate_exit_codes(self):
        with tempfile.TemporaryDirectory() as t:
            good, bad = Path(t) / "good.json", Path(t) / "bad.json"
            good.write_text(json.dumps(L.fresh("P")))
            bad.write_text(json.dumps({**L.fresh("P"), "state": "done"}))
            run = lambda f: subprocess.run([sys.executable, str(SKILL / "scripts" / "lifecycle.py"), "validate", str(f)],
                                           capture_output=True, text=True, env={**os.environ, "FILM_EDITOR_HOME": t})
            self.assertEqual(run(good).returncode, 0)
            r = run(bad)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("INVALID", r.stdout)


class JournalTrust(unittest.TestCase):
    """A digest is reused only where a changed file cannot look unchanged."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name).resolve() / "clip.mov"
        self.file.write_bytes(b"a" * 4096)
        self.journal = V.HashJournal(Path(tmp.name) / "journal.jsonl")

    def disguise(self):
        st = self.file.stat()
        with self.file.open("r+b") as f:
            f.write(b"b" * 4096)
        os.utime(self.file, ns=(st.st_atime_ns, st.st_mtime_ns))

    def test_same_size_and_date_but_other_bytes_is_read_again(self):
        first = self.journal(self.file)
        self.assertEqual((self.journal(self.file), self.journal.reused), (first, 1), V.filesystem_type(self.file))
        self.disguise()
        self.assertNotEqual(self.journal(self.file), first)

    def test_without_a_real_change_time_nothing_is_reused(self):
        for kind in ("exfat", "msdos", "smbfs", None):
            with self.subTest(kind), mock.patch.object(V, "filesystem_type", lambda p, k=kind: k):
                hashed = self.journal.hashed
                self.journal(self.file)
                self.journal(self.file)
                self.assertEqual(self.journal.hashed, hashed + 2)


class CloseoutCost(Base):
    """A real closeout spent 42 minutes asking the disk utility who the vault was, once per file, and read 34 GB again
    that it had verified minutes before. The checks stay; the repetition goes."""

    def closeout(self, state="local-cleanup", hasher=None, **kw):
        return self.set(state, hasher=hasher, **({"archive": "Productions/Synthetic Trip"} | kw
                                                 if state == "local-cleanup" else kw))

    def test_the_guard_asks_for_the_volume_identity_a_fixed_number_of_times(self):
        counts = []
        for extra in (0, 60):
            for n in range(extra):
                (self.prod / "music" / f"note {n}.txt").write_text(str(n))
            rel = f"Productions/Trip {extra}"
            asked = []
            self.vault.inspector = self.inspector
            self.to_approved() if not extra else None
            self.vault.archive(self.prod, rel)
            inspector = lambda path: asked.append(1) or dict(self.identity)  # noqa: E731
            vroot, vault = L.vault_root(self.vcfg, inspector)
            rep = L.verify_vault_copy(self.prod, L.load(self.prod), vroot, archive=rel, vault=vault)
            self.assertEqual(rep["problems"], [])
            counts.append(len(asked))
        self.assertEqual(counts[0], counts[1], "identity checks must not grow with the number of files")

    def test_a_vault_swapped_during_the_pass_is_still_caught(self):
        self.to_approved()
        self.archive()
        answers = iter([dict(self.identity), dict(self.identity)])
        inspector = lambda path: next(answers, {**self.identity, "volume_uuid": "another-volume"})  # noqa: E731
        vroot, vault = L.vault_root(self.vcfg, inspector)
        rep = L.verify_vault_copy(self.prod, L.load(self.prod), vroot, archive="Productions/Synthetic Trip", vault=vault)
        self.assertTrue(any("identity" in p for p in rep["problems"]), rep["problems"])

    def test_the_guard_reuses_what_the_archive_just_read_and_never_a_changed_file(self):
        self.to_approved()
        self.archive()
        rel = "Productions/Synthetic Trip"
        digests = V.HashJournal.for_archive(rel)
        doc, _ = self.closeout(hasher=digests)
        self.assertGreater(digests.reused, 0)
        ev = doc["history"][-1]["evidence"]["hash_journal"]
        self.assertEqual((ev["reused"], ev["hashed"]), (digests.reused, digests.hashed))
        clip = self.volume / rel / "data" / "01 - Footage" / "a.mp4"
        st = clip.stat()
        clip.write_bytes(b"damaged clip   a" * 100)                      # same size, and its old time put back
        os.utime(clip, ns=(st.st_atime_ns, st.st_mtime_ns))
        vroot, vault = L.vault_root(self.vcfg, self.inspector)
        rep = L.verify_vault_copy(self.prod, L.load(self.prod), vroot, vault=vault, hasher=V.HashJournal.for_archive(rel))
        self.assertTrue(any("integrity" in p for p in rep["problems"]), rep["problems"])

    def test_links_recorded_in_the_manifest_do_not_block_the_cleanup(self):
        (self.prod / "CLAUDE.md").write_text("notes")
        os.symlink("CLAUDE.md", self.prod / "AGENTS.md")
        (self.prod / ".claude" / "skills").mkdir(parents=True)
        os.symlink("/nowhere/installed-skill", self.prod / ".claude" / "skills" / "splice87")
        self.to_approved()
        self.archive()                                                    # no --exclude needed for the skill link
        manifest = json.loads((self.volume / "Productions/Synthetic Trip" / "manifest.json").read_text())
        self.assertEqual([x["reason"] for x in manifest["exclusions"]], ["installed skill link"])
        self.assertEqual(self.closeout()[0]["state"], "local-cleanup")

    def test_a_link_that_changed_or_was_never_recorded_still_blocks(self):
        (self.prod / "CLAUDE.md").write_text("notes")
        self.to_approved()
        self.archive()
        os.symlink("CLAUDE.md", self.prod / "AGENTS.md")
        with self.assertRaisesRegex(L.Refused, "AGENTS.md"):
            self.closeout()

    def test_an_external_link_that_is_not_the_skill_still_needs_a_decision(self):
        elsewhere = self.tmp / "footage-elsewhere"
        elsewhere.mkdir()
        os.symlink(elsewhere, self.prod / "more footage")
        self.to_approved()
        with self.assertRaisesRegex(V.VaultError, "requires explicit --exclude"):
            self.archive()
        self.vault.archive(self.prod, "Productions/Synthetic Trip", exclude=["more footage"])
        with self.assertRaisesRegex(L.Refused, "more footage"):           # excluded, so not proven to be archived
            self.closeout()


class Transitions(Base):
    def test_unrecorded_production_is_active_and_skipping_is_refused(self):
        self.assertEqual(L.load(self.prod)["state"], "active")
        with self.assertRaisesRegex(L.Refused, "Active -> Approved is not allowed; from Active: Editing"):
            self.set("approved", approved_by="director", deliverables=["Film Master"])
        self.set("editing")
        doc, _ = self.set("review", note="cut ready for notes")
        self.assertEqual(doc["state"], "review")
        self.assertEqual([h["to"] for h in doc["history"]], ["editing", "review"])
        self.assertEqual(L.validate(json.loads((self.prod / L.STATE_FILE).read_text())), [])
        self.assertEqual(L.load_index()["productions"][L.index_key(self.prod)]["state"], "review")

    def test_approval_needs_the_director_and_deliverables(self):
        self.set("editing")
        self.set("review")
        with self.assertRaisesRegex(L.Refused, "approved-by"):
            self.set("approved", deliverables=["Film Master"])
        with self.assertRaisesRegex(L.Refused, "deliverable"):
            self.set("approved", approved_by="director")
        doc, _ = self.set("approved", approved_by="director", deliverables=["Film Master", "Film Master"])
        self.assertEqual(doc["deliverables"], ["Film Master"])
        self.assertEqual(doc["history"][-1]["approved_by"], "director")
        with self.assertRaisesRegex(L.Refused, "--note"):
            self.set("editing")
        self.assertEqual(self.set("editing", note="director wants a new ending")[0]["state"], "editing")

    def test_an_intermediate_review_export_cannot_be_approved_and_exceptions_are_recorded(self):
        self.set("editing")
        self.set("review")
        stub = lambda stage, exceptions=(): (lambda prod: {"ok": True, "problems": [], "verified": [],  # noqa: E731
                                                          "stage": stage, "exceptions": list(exceptions)})
        with self.assertRaisesRegex(L.Refused, "intermediate review export"):
            L.transition(self.prod, "approved", "me", self.pol, approved_by="director", deliverables=["Film Master"],
                         delivery=stub("review"))
        waiver = {"reason": "silent restoration", "approved_by": "director", "at": "2026-12-05"}
        doc, _ = L.transition(self.prod, "approved", "me", self.pol, approved_by="director", deliverables=["Film Master"],
                              delivery=stub("definitive", [waiver]))
        self.assertEqual(doc["history"][-1]["evidence"]["delivery"]["exceptions"], [dict(waiver)])

    def test_approval_records_open_findings_and_the_directors_statements_separately(self):
        self.set("editing")
        self.set("review")
        acc = {k: {"approved_by": "director", "at": "2026-12-10", "statement": "archive exactly as delivered"}
               for k in ("creative_approval", "archival_authorization")}
        found = [{"facet": "factual verification", "class": "unresolved", "code": "place-unresolved", "item": "a",
                  "finding": "no GPS"}]
        d = lambda prod: {"ok": True, "problems": [], "verified": [], "stage": "definitive", "exceptions": [],  # noqa: E731
                          "open_findings": found, "director_acceptance": acc,
                          "facets": {"factual_verification": "open findings carried forward"}}
        doc, _ = L.transition(self.prod, "approved", "me", self.pol, approved_by="director", deliverables=["Film Master"],
                              delivery=d)
        ev = doc["history"][-1]["evidence"]["delivery"]
        self.assertEqual(ev["open_findings"], found)
        self.assertEqual(ev["director_acceptance"], acc)
        self.assertEqual(ev["exceptions"], [])

    def test_by_is_required(self):
        with self.assertRaisesRegex(L.Refused, "--by"):
            L.transition(self.prod, "editing", " ", self.pol)


class VaultGuard(Base):
    def test_local_cleanup_needs_a_registered_connected_vault_and_an_archive(self):
        self.to_approved()
        with self.assertRaisesRegex(L.Refused, "no vault archive recorded"):
            self.set("local-cleanup")
        with self.assertRaisesRegex(L.Refused, "no valid manifest"):
            self.set("local-cleanup", archive="Productions/Missing")
        self.archive()
        self.identity["volume_uuid"] = "another-disk"
        with self.assertRaisesRegex(L.Refused, "Film Vault not usable"):
            self.set("local-cleanup", archive="Productions/Synthetic Trip")
        self.identity["volume_uuid"] = "synthetic-volume"
        self.assertEqual(L.load(self.prod)["state"], "approved")

    def test_verified_copy_allows_local_cleanup_with_evidence(self):
        self.to_approved()
        self.archive()
        doc, _ = self.set("local-cleanup", archive="Productions/Synthetic Trip")
        ev = doc["history"][-1]["evidence"]
        self.assertEqual(ev["media_checked"], 2)             # Film Master only: Old Draft's missing clip is not a deliverable
        self.assertEqual(ev["local_files"], ev["local_matched"])
        side = self.volume / "Productions" / "Synthetic Trip" / "lifecycle.json"
        self.assertEqual(json.loads(side.read_text())["state"], "local-cleanup")
        self.assertEqual(self.vault.verify("Productions/Synthetic Trip")["status"], "verified")   # envelope unchanged

    def test_a_unique_local_file_refuses(self):
        self.to_approved()
        self.archive()
        (self.prod / "editing").mkdir()
        (self.prod / "editing" / "notes.md").write_text("written after the archive")
        (self.prod / "exports" / "film.mp4").write_bytes(b"re-exported, different")
        with self.assertRaises(L.Refused) as e:
            self.set("local-cleanup", archive="Productions/Synthetic Trip")
        self.assertIn("editing/notes.md", str(e.exception))
        self.assertIn("exports/film.mp4 (differs from the vault copy)", str(e.exception))

    def test_moved_but_identical_file_counts_as_on_the_vault(self):
        self.to_approved()
        self.archive()
        (self.prod / "exports" / "copy of film.mp4").write_bytes(b"synthetic export")
        rep = L.verify_vault_copy(self.prod, L.load(self.prod), self.volume, "Productions/Synthetic Trip", vault=self.vault)
        self.assertTrue(rep["ok"], rep["problems"])

    def test_corrupted_vault_media_refuses(self):
        self.to_approved()
        self.archive()
        (self.volume / "Productions/Synthetic Trip/data/music/song.wav").write_bytes(b"synthetic songXX" * 50)
        with self.assertRaises(L.Refused) as e:
            self.set("local-cleanup", archive="Productions/Synthetic Trip")
        self.assertIn("integrity", str(e.exception))

    def test_deliverable_missing_from_the_vault_project_refuses(self):
        self.to_approved(deliverables=("Film Master", "Reel 9x16"))
        self.archive()
        with self.assertRaisesRegex(L.Refused, "'Reel 9x16' not found in the vault project copy"):
            self.set("local-cleanup", archive="Productions/Synthetic Trip")

    def test_deliverable_media_outside_production_and_vault_refuses(self):
        outside = self.tmp / "elsewhere" / "library song.wav"
        outside.parent.mkdir()
        outside.write_bytes(b"not archived")
        prproj(self.prod / "Synthetic Trip.prproj", {"Film Master": [self.prod / "01 - Footage" / "a.mp4", outside]})
        self.to_approved()
        self.archive()
        with self.assertRaisesRegex(L.Refused, "outside the production and the vault"):
            self.set("local-cleanup", archive="Productions/Synthetic Trip")

    def _external_original(self):
        originals = self.tmp / "Original Media" / "trip"
        originals.mkdir(parents=True)
        cam = originals / "IMG_0001.MOV"
        cam.write_bytes(b"camera original" * 64)
        (originals / "IMG_0002.MOV").write_bytes(b"not used by the film")
        prproj(self.prod / "Synthetic Trip.prproj", {"Film Master": [self.prod / "01 - Footage" / "a.mp4", cam]})
        self.to_approved()
        self.archive()
        return originals, cam

    def test_external_original_passes_with_an_identical_copy_in_a_verified_originals_archive(self):
        originals, _ = self._external_original()
        with self.assertRaisesRegex(L.Refused, "outside the production and the vault"):
            self.set("local-cleanup", archive="Productions/Synthetic Trip")
        self.vault.archive(originals, "Originals/trip", exclude=["IMG_0002.MOV"])
        doc, _ = self.set("local-cleanup", archive="Productions/Synthetic Trip", originals_archives=["Originals/trip"])
        ev = doc["history"][-1]["evidence"]
        self.assertEqual(ev["originals_archives"], ["Originals/trip"])
        self.assertEqual(ev["external_matched"], 1)
        self.assertEqual(doc["originals_archives"], ["Originals/trip"])       # recorded for the Archived step

    def test_external_original_refuses_when_the_archived_copy_differs_or_is_corrupt(self):
        originals, cam = self._external_original()
        self.vault.archive(originals, "Originals/trip", exclude=["IMG_0002.MOV"])
        cam.write_bytes(b"camera original" * 63 + b"edited locally!")   # same size, different bytes
        with self.assertRaisesRegex(L.Refused, "no identical copy in the originals archives"):
            self.set("local-cleanup", archive="Productions/Synthetic Trip", originals_archives=["Originals/trip"])
        cam.write_bytes(b"camera original" * 64)
        (self.volume / "Originals/trip/data/IMG_0001.MOV").write_bytes(b"camera originaX" * 64)
        with self.assertRaisesRegex(L.Refused, "SHA-256 differs from the manifest"):
            self.set("local-cleanup", archive="Productions/Synthetic Trip", originals_archives=["Originals/trip"])

    def test_an_unverified_or_missing_originals_archive_refuses(self):
        originals, _ = self._external_original()
        with self.assertRaisesRegex(L.Refused, "originals archive Originals/none: no valid manifest"):
            self.set("local-cleanup", archive="Productions/Synthetic Trip", originals_archives=["Originals/none"])
        self.vault.archive(originals, "Originals/trip", exclude=["IMG_0002.MOV"])
        m = self.volume / "Originals/trip/manifest.json"
        m.write_text(json.dumps(dict(json.loads(m.read_text()), status="copying")))
        with self.assertRaisesRegex(L.Refused, "originals archive Originals/trip is not verified"):
            self.set("local-cleanup", archive="Productions/Synthetic Trip", originals_archives=["Originals/trip"])

    def test_appledouble_companions_are_not_premiere_projects(self):
        """exFAT keeps macOS metadata in ._name files; a ._x.prproj is not XML and must not be read as a project."""
        self.to_approved()
        (self.prod / "._Synthetic Trip.prproj").write_bytes(b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X        ")
        self.archive()
        doc, _ = self.set("local-cleanup", archive="Productions/Synthetic Trip")
        self.assertEqual(doc["state"], "local-cleanup")
        self.assertFalse(L.is_project_file(self.prod / "._Synthetic Trip.prproj"))
        odd = self.tmp / "._odd.prproj"
        odd.write_bytes(b"not AppleDouble")            # a ._ name without the AppleDouble magic is still a project
        self.assertTrue(L.is_project_file(odd))
        lone = self.tmp / "loose" / "sub"
        lone.mkdir(parents=True)
        (lone.parent / "._stray.prproj").write_bytes(b"\x00\x05\x16\x07\x00\x02\x00\x00")
        self.assertFalse(L._has_project(lone.parent))

    def test_relinked_vault_project_and_relocated_links(self):
        """A relinked project referencing the vault directly, and a local file relocated to the vault as a link."""
        self.to_approved()
        big = self.prod / "exports" / "master.mov"
        big.write_bytes(b"master" * 100)
        moved = self.volume / "Relocated" / "data" / "master.mov"      # a single-file archive keeps the bare name
        res = self.vault.archive(big, "Relocated")
        self.assertEqual(res["status"], "archived")
        self.assertTrue(moved.is_file())
        big.unlink()
        big.symlink_to(moved)
        self.vault.archive(self.prod, "Productions/Synthetic Trip", exclude=["exports/master.mov"])
        vproj = self.volume / "Productions/Synthetic Trip/data/Synthetic Trip.prproj"
        data = self.volume / "Productions/Synthetic Trip/data"
        # the vault copy points at vault paths, including media in another envelope
        prproj(self.tmp / "relinked.prproj", {"Film Master": [data / "01 - Footage" / "a.mp4", moved]})
        rep_doc = L.load(self.prod)
        rep_doc["archive"] = "Productions/Synthetic Trip"
        shutil.copy(self.tmp / "relinked.prproj", self.prod / "Synthetic Trip.prproj")
        shutil.copy(self.tmp / "relinked.prproj", vproj)
        with self.assertRaises(V.VaultError):        # the envelope now differs from its manifest: integrity catches it
            self.vault.verify("Productions/Synthetic Trip")
        shutil.rmtree(self.volume / "Productions")
        self.vault.archive(self.prod, "Productions/Synthetic Trip", exclude=["exports/master.mov"])
        rep = L.verify_vault_copy(self.prod, rep_doc, self.volume, vault=self.vault)
        self.assertTrue(rep["ok"], rep["problems"])
        self.assertEqual(rep["local_relocated"], 1)
        self.assertEqual(rep["media_checked"], 2)
        moved.write_bytes(b"master" * 99 + b"MASTER")
        rep = L.verify_vault_copy(self.prod, rep_doc, self.volume, vault=self.vault)
        self.assertTrue(any("SHA-256 differs" in p for p in rep["problems"]), rep["problems"])


class Cleanup(Base):
    def ready_for_cleanup(self):
        self.to_approved()
        self.archive()
        self.set("local-cleanup", archive="Productions/Synthetic Trip")

    def test_archived_refused_until_local_copies_are_removed(self):
        self.ready_for_cleanup()
        with self.assertRaisesRegex(L.Refused, "local cleanup is not complete: 5 files remain"):
            self.set("archived")
        self.assertEqual(L.load(self.prod)["state"], "local-cleanup")

    def test_full_cleanup_archives_and_leaves_no_local_trace(self):
        self.ready_for_cleanup()
        self.clear_local()
        (self.prod / ".DS_Store").write_bytes(b"finder")
        doc, removed = self.set("archived")
        self.assertEqual(doc["state"], "archived")
        self.assertFalse(self.prod.exists())
        self.assertTrue(removed)
        side = json.loads((self.volume / "Productions/Synthetic Trip/lifecycle.json").read_text())
        self.assertEqual(side["state"], "archived")
        self.assertEqual(L.validate(side), [])
        rec = L.load_index()["productions"][L.index_key(self.prod)]
        self.assertEqual((rec["state"], rec["local_present"]), ("archived", False))
        rows = L.status(self.pol)
        self.assertEqual([(r["production"], r["state"], r.get("local_present")) for r in rows],
                         [("Synthetic Trip", "archived", False)])
        self.assertEqual(L.warnings(self.pol), [])

    def test_folder_removed_entirely_by_reclaim_still_archives_from_the_vault_record(self):
        self.ready_for_cleanup()
        shutil.rmtree(self.prod)
        doc, _ = self.set("archived")
        self.assertEqual(doc["state"], "archived")
        self.assertEqual(L.load_index()["productions"][L.index_key(self.prod)]["local_present"], False)

    def test_explicit_exception_keeps_listed_files_and_is_reported(self):
        self.ready_for_cleanup()
        with self.assertRaisesRegex(L.Refused, "--reason"):
            L.record_exception(self.prod, self.pol, "", "director", ["exports"])
        with self.assertRaisesRegex(L.Refused, "not found"):
            L.record_exception(self.prod, self.pol, "upload pending", "director", ["exports/nope.mp4"])
        L.record_exception(self.prod, self.pol, "YouTube upload pending", "director", ["exports/"])
        with self.assertRaisesRegex(L.Refused, "4 files remain"):
            self.set("archived")
        for p in ("01 - Footage", "music"):
            shutil.rmtree(self.prod / p)
        (self.prod / "Synthetic Trip.prproj").unlink()
        doc, removed = self.set("archived")
        self.assertEqual(removed, [])
        self.assertEqual(doc["history"][-1]["evidence"]["kept_by_exception"], 1)
        self.assertEqual(L.load(self.prod)["state"], "archived")
        w = L.warnings(self.pol)
        self.assertEqual(len(w), 1)
        self.assertIn("Archived but still in internal storage", w[0])
        self.assertIn("YouTube upload pending", w[0])

    def test_kept_file_must_still_be_identical_on_the_vault(self):
        self.ready_for_cleanup()
        L.record_exception(self.prod, self.pol, "upload pending", "director", ["exports"])
        self.clear_local()
        (self.prod / "exports").mkdir()
        (self.prod / "exports" / "film.mp4").write_bytes(b"changed after archiving")
        with self.assertRaisesRegex(L.Refused, "no identical vault copy"):
            self.set("archived")

    def test_reopen_an_archived_production_needs_a_note(self):
        self.ready_for_cleanup()
        shutil.rmtree(self.prod)
        self.set("archived")
        self.vault.restore("Productions/Synthetic Trip", self.prod)
        with self.assertRaisesRegex(L.Refused, "--note"):
            self.set("active")
        doc, _ = self.set("active", note="director's cut")
        self.assertEqual(doc["state"], "active")


class LifecycleRecords(Base):
    """Records the closeout itself writes (.film-editor/: cleanup plans, journals, hand-offs) after the editable
    envelope was made go to their own immutable snapshot envelope instead of invalidating the archive."""
    def closeout_records(self):
        rec = self.prod / ".film-editor" / "cleanup" / "plan-1"
        rec.mkdir(parents=True, exist_ok=True)
        (rec / "journal.jsonl").write_text('{"event": "moved"}\n')
        (self.prod / ".film-editor" / "handoffs.jsonl").write_text('{"to": "next"}\n')

    def test_records_written_after_the_archive_are_snapshotted_not_refused(self):
        self.to_approved()
        self.archive()
        self.closeout_records()
        doc, _ = self.set("local-cleanup", archive="Productions/Synthetic Trip")
        ev = doc["history"][-1]["evidence"]
        self.assertEqual(ev["local_records"], 2)
        snap = doc["records_archives"][-1]
        self.assertTrue(snap.startswith("Productions/Synthetic Trip — Lifecycle Records/"))
        self.assertEqual(self.vault.verify(snap)["status"], "verified")
        self.assertEqual(self.vault.verify("Productions/Synthetic Trip")["status"], "verified")   # envelope untouched
        names = {e["path"] for e in json.loads((self.volume / snap / "manifest.json").read_text())["entries"]}
        self.assertEqual(names, {"cleanup/plan-1/journal.jsonl", "handoffs.jsonl"})               # no state file

    def test_archived_takes_a_final_snapshot_and_moves_records_to_the_trash(self):
        self.to_approved()
        self.archive()
        self.closeout_records()
        self.set("local-cleanup", archive="Productions/Synthetic Trip")
        self.clear_local(keep_state=True)
        self.closeout_records()                               # the reclaim wrote its own journal afterwards
        (self.prod / ".film-editor" / "cleanup" / "plan-1" / "journal.jsonl").write_text('{"event": "done"}\n')
        for op in ("local-reclaim", "mark-archived"):
            L.authorize(self.prod, op, ["Synthetic Trip"], "director", "Yes.", "test agent")
        doc, removed = self.set("archived")
        self.assertEqual(doc["state"], "archived")
        self.assertFalse(self.prod.exists())
        self.assertEqual(len(doc["records_archives"]), 2)     # local-cleanup snapshot, then the final one
        final = self.volume / doc["records_archives"][-1] / "data" / "cleanup/plan-1/journal.jsonl"
        self.assertEqual(final.read_text(), '{"event": "done"}\n')
        self.assertEqual({x["status"] for x in doc["authorizations"]}, {"consumed"})
        bucket = next(self.trash.iterdir())
        _, late = L.authorize(self.prod, "restore", ["Synthetic Trip"], "director", "Later.", "test agent",
                              vault_config=self.vcfg, inspector=self.inspector)
        self.assertFalse(self.prod.exists())                  # recorded beside the vault archive, no local folder
        L.consume_authorization(self.prod, late["id"], "test agent", vault_config=self.vcfg, inspector=self.inspector)
        side = json.loads((self.volume / "Productions/Synthetic Trip/lifecycle.json").read_text())
        self.assertEqual([x["status"] for x in side["authorizations"] if x["id"] == late["id"]], ["consumed"])
        self.assertTrue((bucket / "handoffs.jsonl").is_file())  # recoverable, never deleted
        side = json.loads((self.volume / "Productions/Synthetic Trip/lifecycle.json").read_text())
        self.assertEqual(side["records_archives"], doc["records_archives"])

    def test_no_trash_on_the_volume_refuses_before_anything_is_recorded(self):
        self.to_approved()
        self.archive()
        self.closeout_records()
        self.set("local-cleanup", archive="Productions/Synthetic Trip")
        self.clear_local(keep_state=True)
        self.closeout_records()
        with mock.patch.object(V, "default_trash", return_value=None):   # a fresh drive with no .Trashes yet
            with self.assertRaisesRegex(L.Refused, "no Trash folder"):
                self.set("archived")
        self.assertEqual(L.load(self.prod)["state"], "local-cleanup")
        side = self.volume / "Productions/Synthetic Trip/lifecycle.json"
        self.assertFalse(side.exists() and json.loads(side.read_text())["state"] == "archived")

    def test_records_changed_after_their_snapshot_are_reported(self):
        self.to_approved()
        self.archive()
        self.closeout_records()
        doc, _ = self.set("local-cleanup", archive="Productions/Synthetic Trip")
        self.assertEqual(L.records_changed(self.prod, doc, self.volume), [])
        (self.prod / ".film-editor" / "handoffs.jsonl").write_text("changed")
        (self.prod / ".film-editor" / "new.json").write_text("{}")
        self.assertEqual(sorted(L.records_changed(self.prod, doc, self.volume)),
                         [".film-editor/handoffs.jsonl", ".film-editor/new.json"])


class Authorizations(Base):
    def test_record_find_invalidate_and_consume(self):
        bound = self.prod / "exports" / "film.mp4"
        doc, a = L.authorize(self.prod, "remove-sequences", ["Film v01", "Film v02"], "director",
                             "I explicitly authorize removal of v01-v02.", "test agent", scope="incomplete builds",
                             bind=[f"master={bound}"])
        self.assertEqual(a["status"], "active")
        self.assertEqual(L.validate(L.load(self.prod)), [])
        doc2, again = L.authorize(self.prod, "remove-sequences", ["Film v01", "Film v02"], "director", "again",
                                  "another harness", bind=[f"master={bound}"])
        self.assertEqual(again["id"], a["id"])                # idempotent: nobody asks twice
        self.assertEqual(len(L.load(self.prod)["authorizations"]), 1)
        self.assertIsNotNone(L.find_authorization(L.load(self.prod), "remove-sequences", ["Film v01"]))
        self.assertIsNone(L.find_authorization(L.load(self.prod), "remove-sequences", ["Film v03"]))
        self.assertIsNone(L.find_authorization(L.load(self.prod), "local-reclaim"))
        bound.write_bytes(b"re-exported")                     # material change: the authorization no longer applies
        self.assertTrue(L.authorization_status(L.load(self.prod)["authorizations"][0]).startswith("invalidated"))
        self.assertIsNone(L.find_authorization(L.load(self.prod), "remove-sequences", ["Film v01"]))
        L.consume_authorization(self.prod, a["id"], "test agent", "done")
        self.assertEqual(L.load(self.prod)["authorizations"][0]["status"], "consumed")

    def test_cli_authorize_and_list(self):
        out = subprocess.run([sys.executable, str(SKILL / "scripts" / "lifecycle.py"), "authorize", "--project",
                              str(self.prod), "--operation", "local-reclaim", "--approved-by", "director",
                              "--basis", "Yes.", "--by", "cli test"], capture_output=True, text=True,
                             env=dict(os.environ))
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        rows = subprocess.run([sys.executable, str(SKILL / "scripts" / "lifecycle.py"), "authorizations",
                               "--project", str(self.prod), "--json"], capture_output=True, text=True,
                              env=dict(os.environ))
        self.assertEqual(json.loads(rows.stdout)[0]["effective"], "active")
        bad = dict(L.load(self.prod))
        bad["authorizations"] = [{"id": "x"}]
        self.assertTrue(L.validate(bad))


class ProtectedAndReport(Base):
    def test_protected_production_is_never_touched(self):
        self.pol["protected_productions"] = ["Synthetic Trip"]
        (self.prod / ".film-editor").mkdir()
        (self.prod / L.STATE_FILE).write_text("{deliberately invalid")
        before = (self.prod / L.STATE_FILE).read_bytes()
        for fn in (lambda: self.set("editing"),
                   lambda: L.record_exception(self.prod, self.pol, "r", "d", ["exports"])):
            with self.assertRaisesRegex(L.Refused, "protected"):
                fn()
        rows = L.status(self.pol)
        self.assertEqual([(r["production"], r["protected"], r["state"], r["warnings"]) for r in rows],
                         [("Synthetic Trip", True, None, [])])
        self.assertEqual((self.prod / L.STATE_FILE).read_bytes(), before)
        pol = self.tmp / "policy.json"
        pol.write_text(json.dumps({"protected_productions": ["Synthetic Trip"], "production_roots": [str(self.roots)]}))
        env = {**os.environ, "FILM_EDITOR_STORAGE_POLICY": str(pol)}
        for args in (["verify", "--project", str(self.prod)], ["show", "--project", str(self.prod)]):
            r = subprocess.run([sys.executable, str(SKILL / "scripts" / "lifecycle.py"), *args],
                               capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("protected", r.stdout)

    def test_preflight_warns_about_an_approved_production_on_internal_storage(self):
        other = self.roots / "Second Film"
        other.mkdir()
        self.to_approved()
        r = S.preflight(other, self.pol, vault_config=self.tmp / "none.json", home=self.tmp)
        self.assertEqual(len(r["lifecycle"]), 1, r["lifecycle"])
        self.assertIn("Synthetic Trip is Approved and still occupies internal storage", r["lifecycle"][0])
        self.assertTrue(any(n.startswith("lifecycle: Synthetic Trip") for n in r["notes"]))
        self.assertTrue(r["ready"])                         # a note, never a blocker

    def test_preflight_survives_an_unreadable_lifecycle(self):
        (self.prod / ".film-editor").mkdir()
        (self.prod / L.STATE_FILE).write_text("{broken")
        r = S.preflight(self.prod, self.pol, vault_config=self.tmp / "none.json", home=self.tmp)
        self.assertTrue(any("not valid JSON" in w for w in r["lifecycle"]), r["lifecycle"])

    def test_status_cli_lists_production_roots(self):
        self.set("editing")
        pol = self.tmp / "policy.json"
        pol.write_text(json.dumps({"production_roots": [str(self.roots)]}))
        r = subprocess.run([sys.executable, str(SKILL / "scripts" / "lifecycle.py"), "status", "--json"],
                           capture_output=True, text=True, env={**os.environ, "FILM_EDITOR_STORAGE_POLICY": str(pol)})
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = json.loads(r.stdout)
        self.assertEqual([(x["production"], x["state"]) for x in rows], [("Synthetic Trip", "editing")])



class ReviewRegressions(Base):
    """Independent review of 1.7.0: one case per finding."""

    def protected(self, name="Protected Synthetic"):
        self.pol["protected_productions"] = [name]

    def assert_refused_untouched(self, path, real):
        with self.assertRaisesRegex(L.Refused, "protected"):
            L.transition(path, "editing", "x", self.pol)
        with self.assertRaisesRegex(L.Refused, "protected"):
            L.record_exception(path, self.pol, "r", "d", ["x"])
        self.assertFalse((real / L.STATE_FILE).exists())

    def test_1_protected_routes(self):
        import unicodedata
        nfc = unicodedata.normalize("NFC", "Dalí 7")
        d = self.roots / unicodedata.normalize("NFD", nfc)
        (d / "sub").mkdir(parents=True)
        self.protected(nfc)
        self.assert_refused_untouched(d, d)                               # NFD folder, NFC policy
        self.assert_refused_untouched(d / "sub" / "..", d)                # '..'
        self.assert_refused_untouched(d / "sub", d)                       # a path inside it
        alias = self.tmp / "alias"
        alias.symlink_to(d)
        self.assert_refused_untouched(alias, d)                           # symlink alias
        cwd = os.getcwd()
        os.chdir(d)
        self.addCleanup(os.chdir, cwd)
        self.assert_refused_untouched(Path("."), d)                       # '.'
        e = self.roots / "dali 8"
        e.mkdir()
        self.protected("DALI 8")
        self.assert_refused_untouched(self.roots / "Dali 8", e)           # case variant
        self.assertTrue(L.is_protected(e, self.pol))
        self.assertFalse(L.is_protected(self.prod, self.pol))

    def test_2_deliverable_without_decodable_media_refuses(self):
        prproj(self.prod / "Synthetic Trip.prproj", {"Film Master": ["01 - Footage/a.mp4"]})      # relative only
        self.to_approved()
        self.archive()
        with self.assertRaisesRegex(L.Refused, "no usable absolute path"):
            self.set("local-cleanup", archive="Productions/Synthetic Trip")
        prproj(self.prod / "Synthetic Trip.prproj", {"Film Master": []})
        shutil.rmtree(self.volume / "Productions")
        self.archive()
        with self.assertRaisesRegex(L.Refused, "references no media"):
            self.set("local-cleanup", archive="Productions/Synthetic Trip")

    def test_3_every_path_of_a_media_object_must_resolve(self):
        outside = self.tmp / "elsewhere.wav"
        outside.write_bytes(b"x")
        p = self.prod / "Synthetic Trip.prproj"
        prproj(p, {"Film Master": [self.prod / "01 - Footage" / "a.mp4"]})
        raw = gzip.decompress(p.read_bytes()).decode().replace(
            f"<ActualMediaFilePath>{self.prod}/01 - Footage/a.mp4</ActualMediaFilePath>",
            f"<ActualMediaFilePath>{outside}</ActualMediaFilePath>")
        p.write_bytes(gzip.compress(raw.encode()))
        self.to_approved()
        self.archive()
        with self.assertRaisesRegex(L.Refused, "elsewhere.wav: outside the production and the vault"):
            self.set("local-cleanup", archive="Productions/Synthetic Trip")

    def test_4_duplicate_sequence_names_are_all_checked(self):
        import re
        outside = self.tmp / "elsewhere.wav"
        outside.write_bytes(b"x")
        p = self.prod / "Synthetic Trip.prproj"
        prproj(p, {"Film Master": [self.prod / "01 - Footage" / "a.mp4"]})
        prproj(self.tmp / "two.prproj", {"Film Master": [outside]})
        body = gzip.decompress((self.tmp / "two.prproj").read_bytes()).decode()
        body = body.split('<PremiereData Version="3">')[1].replace("</PremiereData>", "")
        body = re.sub(r'(Object(?:U)?(?:ID|Ref|URef)?="(?:seq-|track-|media-)?)(\d+)"', lambda m: f'{m.group(1)}9{m.group(2)}"', body)
        p.write_bytes(gzip.compress(gzip.decompress(p.read_bytes()).decode().replace("</PremiereData>", body + "</PremiereData>").encode()))
        self.assertEqual(len(L.sequence_media(p, {"Film Master"})["Film Master"]), 2)
        self.to_approved()
        self.archive()
        with self.assertRaisesRegex(L.Refused, "elsewhere.wav"):
            self.set("local-cleanup", archive="Productions/Synthetic Trip")

    def relocate_deliverable(self):
        a = self.prod / "01 - Footage" / "a.mp4"
        self.vault.archive(a, "Relocated")
        moved = self.volume / "Relocated" / "data" / "a.mp4"
        a.unlink()
        a.symlink_to(moved)
        self.vault.archive(self.prod, "Productions/Synthetic Trip", exclude=["01 - Footage/a.mp4"])
        return moved

    def test_5_relocated_deliverable_media_passes_and_survives_cleanup(self):
        self.to_approved()
        moved = self.relocate_deliverable()
        doc, _ = self.set("local-cleanup", archive="Productions/Synthetic Trip")
        self.assertEqual(doc["history"][-1]["evidence"]["local_relocated"], 1)
        self.assertEqual(doc["relocated"], {"01 - Footage/a.mp4": str(moved)})
        self.clear_local()                                       # the link goes with the cleanup
        self.assertEqual(self.set("archived")[0]["state"], "archived")

    def test_6_relocation_link_target_must_match_its_manifest(self):
        self.to_approved()
        moved = self.relocate_deliverable()
        moved.chmod(0o644)
        moved.write_bytes(b"tampered after relocation" * 10)
        with self.assertRaises(L.Refused) as e:
            self.set("local-cleanup", archive="Productions/Synthetic Trip")
        self.assertIn("link without a verified vault target", str(e.exception))
        stray = self.volume / "stray.bin"
        stray.write_bytes(b"not in any envelope")
        (self.prod / "exports" / "stray.bin").symlink_to(stray)
        rep = L.verify_vault_copy(self.prod, L.load(self.prod), self.volume, "Productions/Synthetic Trip", vault=self.vault)
        self.assertIn("exports/stray.bin (link without a verified vault target)", rep["unique_local"])

    def test_7_history_must_start_at_active(self):
        doc = L.fresh("X")
        doc["state"] = "archived"
        self.assertIn("a production with no history is Active", L.validate(doc))
        doc["history"] = [{"at": "t", "by": "b", "from": None, "to": "archived"}]
        self.assertTrue(L.validate(doc))
        doc["history"] = [{"at": "t", "by": "b", "from": "approved", "to": "local-cleanup"}]
        doc["state"] = "local-cleanup"
        self.assertTrue(any("starts from approved" in e for e in L.validate(doc)))

    def test_8_files_appearing_during_archiving_refuse(self):
        self.to_approved()
        self.archive()
        doc, _ = self.set("local-cleanup", archive="Productions/Synthetic Trip")
        self.clear_local()
        doc["state"] = "archived"
        doc["history"].append({"at": "t", "from": "local-cleanup", "to": "archived", "by": "x"})
        (self.prod / "late.txt").write_text("appeared after the check")
        with self.assertRaisesRegex(L.Refused, "appeared during archiving"):
            L.archive_record(self.prod, doc, self.vcfg, self.inspector)
        self.assertTrue((self.prod / L.STATE_FILE).exists())

    def test_9_show_reads_the_vault_record_when_the_folder_is_gone(self):
        self.to_approved()
        self.archive()
        self.set("local-cleanup", archive="Productions/Synthetic Trip")
        shutil.rmtree(self.prod)
        self.assertEqual(L.load_any(self.prod, self.vcfg, self.inspector)["state"], "local-cleanup")

    def test_10_index_keys_are_resolved_paths(self):
        L.transition(self.prod / "01 - Footage" / "..", "editing", "x", self.pol)
        idx = L.load_index()["productions"]
        self.assertEqual(list(idx), [L.index_key(self.prod)])
        self.assertEqual(idx[L.index_key(self.prod)]["path"], str(self.prod.resolve()))
        import unicodedata
        nfd = Path(unicodedata.normalize("NFD", str(self.prod).upper().replace(str(self.tmp).upper(), str(self.tmp))))
        self.assertEqual(L.index_key(nfd), L.index_key(self.prod))       # case and Unicode form fold (review 3)

    def test_11_unreadable_vault_record_is_a_clean_refusal(self):
        self.to_approved()
        self.archive()
        self.set("local-cleanup", archive="Productions/Synthetic Trip")
        (self.volume / "Productions/Synthetic Trip/lifecycle.json").write_text("{broken")
        shutil.rmtree(self.prod)
        with self.assertRaisesRegex(L.Refused, "cannot read the vault lifecycle record"):
            L.load_any(self.prod, self.vcfg, self.inspector)

    def test_12_symlinked_production_root_refuses(self):
        alias = self.roots / "Alias Trip"
        alias.symlink_to(self.prod)
        with self.assertRaisesRegex(L.Refused, "is a symlink"):
            L.transition(alias, "editing", "x", self.pol)
        rep = L.verify_vault_copy(alias, L.load(self.prod), self.volume, "Productions/X")
        self.assertFalse(rep["ok"])
        self.assertIn("is a symlink", rep["problems"][0])



class SecondReview(Base):
    """Second independent review of 1.7.0."""

    def setUp(self):
        super().setUp()
        (self.roots / "Protected Synthetic").mkdir()
        (self.roots / "Protected Synthetic" / "CLAUDE.md").write_text("# protected\n")
        (self.roots / "Protected Synthetic" / "x.mov").write_bytes(b"d" * 4096)
        self.pol["protected_productions"] = ["Protected Synthetic"]

    def test_1_a_production_root_or_an_ancestor_is_refused(self):
        for path in (self.roots, self.tmp):
            with self.assertRaisesRegex(L.Refused, "holds productions"):
                L.gate(path, L.ARCHIVAL_STATES, "vault archive", self.pol)
        loose = self.tmp / "Takeout batch"
        (loose / "part1").mkdir(parents=True)
        self.assertIsNone(L.gate(loose, L.CLEANUP_STATES, "reclaim-plan", self.pol))
        pol = self.tmp / "policy.json"
        pol.write_text(json.dumps({"protected_productions": ["Protected Synthetic"], "production_roots": [str(self.roots)]}))
        os.environ["FILM_EDITOR_STORAGE_POLICY"] = str(pol)
        self.addCleanup(os.environ.pop, "FILM_EDITOR_STORAGE_POLICY", None)
        with self.assertRaisesRegex(V.VaultError, "holds productions"):
            self.vault.archive(self.roots, "All")
        with self.assertRaisesRegex(V.VaultError, "holds productions"):
            self.vault.reclaim_plan(self.roots, "All", self.tmp / "plan.json")
        self.assertTrue((self.roots / "Protected Synthetic" / "x.mov").exists())

    def test_1_path_inside_a_production_without_a_marker_is_gated(self):
        prod = self.tmp / "Unmarked" / "Prod"
        (prod / "footage").mkdir(parents=True)
        (prod / "footage" / "c.mov").write_bytes(b"x")
        (prod / "Premiere").mkdir()
        (prod / "Premiere" / "a.prproj").write_bytes(b"p")
        for path in (prod, prod / "footage", prod / "footage" / "c.mov"):
            with self.assertRaisesRegex(L.Refused, "Active|holds productions"):
                L.gate(path, L.CLEANUP_STATES, "reclaim-plan", self.pol)

    def test_1_relocation_of_a_root_and_per_file(self):
        import storage_relocate as SR
        pol = dict(self.pol, relocate={**self.pol["relocate"], "min_mb": 0, "recent_minutes": 0})
        (self.prod / "exports" / "big.mov").write_bytes(b"e" * 4096)
        p = SR.plan([self.roots], pol, self.volume)
        self.assertEqual(p["items"], [])
        self.assertIn("holds productions", p["skipped"][0]["why"])
        item = {"production": "Synthetic Trip", "project": str(self.roots / "Protected Synthetic"), "src": str(self.prod / "exports" / "big.mov"),
                "dest": str(self.volume / "x"), "bytes": 4096, "reuse": False}
        self.assertIn("Synthetic Trip is Active", SR.lifecycle_refusal(item["src"], pol))

    def test_2_a_refused_archived_records_nothing_on_the_vault(self):
        from unittest import mock
        self.to_approved()
        self.archive()
        self.set("local-cleanup", archive="Productions/Synthetic Trip")
        self.clear_local()
        real, calls = L.remaining_local, [0]

        def late(prod, doc):
            calls[0] += 1
            return (["late.mov"], []) if calls[0] >= 2 else real(prod, doc)
        with mock.patch.object(L, "remaining_local", late):
            with self.assertRaisesRegex(L.Refused, "appeared during archiving"):
                self.set("archived")
        self.assertEqual(L.load_any(self.prod, self.vcfg, self.inspector)["state"], "local-cleanup")
        side = json.loads((self.volume / "Productions/Synthetic Trip/lifecycle.json").read_text())
        self.assertEqual(side["state"], "local-cleanup")

    def test_4_a_missing_production_folder_is_refused_explicitly(self):
        gone = self.roots / "Gone Film"
        with self.assertRaisesRegex(L.Refused, "is missing, so its lifecycle cannot be checked"):
            L.gate(gone / "exports" / "x.mov", L.ARCHIVAL_STATES, "relocation", self.pol)



class Gates(Base):
    """Archival, cleanup and relocation commands act only on Approved (or later) productions, never protected ones."""

    def test_vault_archive_refused_before_approval(self):
        for state in ("active", "editing", "review"):
            if state != "active":
                self.set(state)
            with self.assertRaisesRegex(V.VaultError, f"vault archive refused: Synthetic Trip is {L.LABELS[state]}"):
                self.archive()
            self.assertFalse((self.volume / "Productions").exists())
            with self.assertRaisesRegex(L.Refused, "is not allowed"):
                self.set("local-cleanup", archive="Productions/Synthetic Trip")
        self.set("approved", approved_by="director", deliverables=["Film Master"])
        self.assertEqual(self.archive()["status"], "archived")

    def test_a_film_inside_a_channel_folder_answers_with_its_own_record(self):
        channel = self.prod.parent / "Channel"
        film, other = channel / "Film 01", channel / "Film 02"
        for f in (film, other):
            (f / ".film-editor").mkdir(parents=True)
            (f / "a.txt").write_text("x")
            (f / "a.prproj").write_text("x")
        def record(folder, state):
            steps = L.STATES[:L.STATES.index(state) + 1]
            history = [{"from": x, "to": y, "at": L.now(), "by": "t"} for x, y in zip(steps, steps[1:])]
            for h in history:
                if h["to"] == "approved":
                    h["approved_by"] = "director"
            doc = {**L.fresh(folder.name), "state": state, "history": history, "deliverables": ["Film Master"]}
            (folder / L.STATE_FILE).write_text(json.dumps(doc))
        record(film, "approved")
        record(other, "editing")
        gate = lambda p: L.gate(p, L.ARCHIVAL_STATES, "vault archive", self.pol, channel_films=True)  # noqa: E731
        self.assertEqual(gate(film), "approved")
        self.assertEqual(gate(film / "a.txt"), "approved")
        # anything that removes or moves files still sees the channel: sibling films may use this film's media
        with self.assertRaisesRegex(L.Refused, "Channel is Active"):
            L.gate(film, L.ARCHIVAL_STATES, "cleanup", self.pol)
        with mock.patch.object(L.S, "load_policy", return_value=self.pol):      # the vault gate reads the host policy
            self.vault.archive(film, "Productions/Film 01")                      # the copy itself is allowed
            record(film, "local-cleanup")
            with self.assertRaisesRegex(V.VaultError, "reclaim-plan refused: Channel is Active"):
                self.vault.reclaim_plan(film, "Productions/Film 01", self.tmp / "plan.json")
        record(film, "approved")
        # a stray record deeper in an editing film never answers, and neither does a linked record
        stray = other / "old"
        (stray / ".film-editor").mkdir(parents=True)
        (stray / "a.prproj").write_text("x")
        record(stray, "approved")
        with self.assertRaisesRegex(L.Refused, "Film 02 is Editing"):
            gate(stray)
        linked = channel / "Film 03"
        linked.mkdir()
        (linked / "a.prproj").write_text("x")
        (linked / ".film-editor").symlink_to(film / ".film-editor")
        with self.assertRaisesRegex(L.Refused, "Channel is Active"):
            gate(linked)
        for p, name in ((other, "Film 02 is Editing"), (channel, "Channel is Active"), (channel / "loose", "Channel is Active")):
            with self.assertRaisesRegex(L.Refused, name):
                gate(p)
        # a channel folder that is itself a production keeps answering: an approved copy inside it is not a way through
        (channel / "Main.prproj").write_text("x")
        with self.assertRaisesRegex(L.Refused, "Channel is Active"):
            gate(film)
        (channel / "Main.prproj").unlink()
        (channel / "CLAUDE.md").write_text("a production whose project sits in a sub-folder")
        with self.assertRaisesRegex(L.Refused, "Channel is Active"):
            gate(film)
        (channel / "CLAUDE.md").unlink()
        record_dir = channel / ".film-editor"
        record_dir.mkdir()
        record(channel, "editing")
        with self.assertRaisesRegex(L.Refused, "Channel is Editing"):
            gate(film)

    def test_reclaim_needs_local_cleanup(self):
        self.to_approved()
        self.archive()
        out = self.tmp / "reclaim.json"
        with self.assertRaisesRegex(V.VaultError, "reclaim-plan refused: Synthetic Trip is Approved; it must be Local cleanup"):
            self.vault.reclaim_plan(self.prod, "Productions/Synthetic Trip", out)
        self.assertFalse(out.exists())
        self.set("local-cleanup", archive="Productions/Synthetic Trip")
        self.vault.reclaim_plan(self.prod, "Productions/Synthetic Trip", out)
        self.assertTrue(out.exists())
        plan = json.loads(out.read_text())
        self.set("approved", note="cleanup abandoned")
        with self.assertRaisesRegex(V.VaultError, "reclaim-apply refused"):
            self.vault.reclaim_apply(out, plan["token"], trash_dir=self.tmp / "Trash")
        self.assertTrue((self.prod / "01 - Footage" / "a.mp4").exists())

    def test_protected_production_refused_in_any_state(self):
        self.to_approved()
        pol = self.tmp / "policy.json"
        pol.write_text(json.dumps({"protected_productions": ["synthetic trip"]}))
        os.environ["FILM_EDITOR_STORAGE_POLICY"] = str(pol)
        self.addCleanup(os.environ.pop, "FILM_EDITOR_STORAGE_POLICY", None)
        with self.assertRaisesRegex(V.VaultError, "protected production"):
            self.archive()
        with self.assertRaisesRegex(L.Refused, "protected"):
            L.gate(self.prod / "exports" / "film.mp4", L.ARCHIVAL_STATES, "relocation")

    def test_paths_outside_productions_pass_and_the_gate_never_changes_state(self):
        loose = self.tmp / "Takeout batch"
        loose.mkdir()
        self.assertIsNone(L.gate(loose, L.CLEANUP_STATES, "reclaim-plan", self.pol))
        self.set("editing")
        before = (self.prod / L.STATE_FILE).read_bytes()
        with self.assertRaises(L.Refused):
            L.gate(self.prod, L.ARCHIVAL_STATES, "vault archive", self.pol)
        self.assertEqual((self.prod / L.STATE_FILE).read_bytes(), before)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg needed for a real delivery package")
class DeliveryGate(Base):
    def test_approved_needs_a_verified_delivery_package(self):
        from fe_testkit import make_delivery_package
        self.set("editing")
        self.set("review")
        with self.assertRaisesRegex(L.Refused, "delivery package is not complete"):
            L.transition(self.prod, "approved", "x", self.pol, approved_by="director", deliverables=["Film Master"])
        make_delivery_package(self.prod)
        doc, _ = L.transition(self.prod, "approved", "x", self.pol, approved_by="director", deliverables=["Film Master"])
        self.assertEqual(doc["state"], "approved")
        self.assertTrue(doc["history"][-1]["evidence"]["delivery"]["verified"])

if __name__ == "__main__":
    unittest.main(verbosity=2)


class TempFolderIsNotAProduction(unittest.TestCase):
    """A stray .prproj left in the shared temp folder by another session must not make that folder a production."""

    def test_stray_project_in_the_temp_root_does_not_capture_subfolders(self):
        root = Path(tempfile.mkdtemp(prefix="fe-tmproot-"))
        self.addCleanup(shutil.rmtree, root, True)
        stray = root / "stray"
        stray.mkdir()
        (stray / "Film.prproj").write_text("x")
        sub = root / "work" / "loose"
        sub.mkdir(parents=True)
        old = tempfile.tempdir
        tempfile.tempdir = str(root)
        self.addCleanup(setattr, tempfile, "tempdir", old)
        self.assertIsNone(L.production_of(sub, {"production_roots": []}))
        self.assertEqual(L.production_of(stray / "exports", {"production_roots": []}), stray.resolve())
