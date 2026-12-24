#!/usr/bin/env python3
"""Production cleanup (scripts/cleanup.py): inventory, plans, fail-closed apply, verify and recovery. Synthetic
productions, a synthetic vault volume and synthetic leases in temporary folders; no real disks, no Premiere, never
the real Trash (every apply here passes --quarantine).

    python3 tests/test_cleanup.py
"""
import gzip
import errno
import hashlib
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
from xml.sax.saxutils import escape

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(SKILL / "tests"))
from fe_testkit import ModuleEnv  # noqa: E402
import cleanup as C  # noqa: E402
import lifecycle as L  # noqa: E402
import session as SE  # noqa: E402
import storage as S  # noqa: E402
import storage_plan as SP  # noqa: E402
import vault as V  # noqa: E402

ENV = ModuleEnv.temp_home(prefix="fe-cleanup-home-", FILM_EDITOR_STORAGE_POLICY=None)
ENV.install(globals())
HOME = Path(ENV["FILM_EDITOR_HOME"])
SLEEPERS = []


def tearDownModule():                     # noqa: F811 - also stop the simulated sessions
    for p in SLEEPERS:
        p.kill()
        p.wait()
    ENV.restore()


# ---------------------------------------------------------------- fixtures

def prproj(path, sequences):
    """A gzip Premiere-like project (the shape test_lifecycle.py uses): Sequence -> track group -> track -> track
    item -> subclip -> clip -> source -> Media, linked by ObjectRef/ObjectURef. sequences: {name: [media path]}."""
    parts, n = ['<?xml version="1.0" encoding="UTF-8"?>', '<PremiereData Version="3">'], [0]

    def oid():
        n[0] += 1
        return str(n[0])
    for name, media in sequences.items():
        tg, tr = oid(), f"track-{oid()}"
        parts.append(f'<Sequence ObjectUID="seq-{oid()}"><Node Version="1"/><Name>{escape(name)}</Name>'
                     f'<TrackGroups><TrackGroup><Second ObjectRef="{tg}"/></TrackGroup></TrackGroups></Sequence>')
        items = []
        for m in media:
            ti, sc, cl, so, mu = oid(), oid(), oid(), oid(), f"media-{oid()}"
            items.append(f'<TrackItem ObjectRef="{ti}"/>')
            parts.append(f'<VideoClipTrackItem ObjectID="{ti}"><ClipTrackItem><SubClip ObjectRef="{sc}"/></ClipTrackItem></VideoClipTrackItem>')
            parts.append(f'<SubClip ObjectID="{sc}"><Clip ObjectRef="{cl}"/></SubClip>')
            parts.append(f'<VideoClip ObjectID="{cl}"><Clip><Source ObjectRef="{so}"/></Clip></VideoClip>')
            parts.append(f'<VideoMediaSource ObjectID="{so}"><MediaSource><Media ObjectURef="{mu}"/></MediaSource></VideoMediaSource>')
            parts.append(f'<Media ObjectUID="{mu}"><FilePath>{escape(str(m))}</FilePath>'
                         f'<ActualMediaFilePath>{escape(str(m))}</ActualMediaFilePath></Media>')
        parts.append(f'<VideoTrackGroup ObjectID="{tg}"><TrackGroup><Tracks><Track Index="0" ObjectURef="{tr}"/></Tracks></TrackGroup></VideoTrackGroup>')
        parts.append(f'<VideoClipTrack ObjectUID="{tr}"><ClipTrack><ClipItems><TrackItems>{"".join(items)}</TrackItems></ClipItems></ClipTrack></VideoClipTrack>')
    parts.append("</PremiereData>")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes(gzip.compress("\n".join(parts).encode()))


_MEDIA = {}


class EditionRetention(unittest.TestCase):
    def test_keeps_two_validated_editions_per_format_and_preserves_approval_and_references(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            superseded = root / "exports" / "superseded"
            superseded.mkdir(parents=True)
            for name, fmt, version in (("older", "YouTube", 1), ("approved", "YouTube", 2),
                                       ("referenced", "YouTube", 3), ("rollback", "YouTube", 4),
                                       ("latest", "YouTube", 5), ("reel", "Reel", 1), ("stale", "YouTube", 6)):
                path = superseded / f"{name}.mp4"
                path.write_bytes(name.encode())
                jwrite(path.with_suffix(".qa.json"), {"edition": {"format": fmt, "version": f"v{version:02d}"},
                                                       "sha256": S.sha256_file(path),
                                                       "results": [{"level": "PASS", "check": "decode"}]})
            (superseded / "stale.mp4").write_bytes(b"changed")
            prproj(root / "Synthetic.prproj", {"Synthetic v05": [superseded / "referenced.mp4"]})
            jwrite(root / C.VERSIONS_FILE, {"kind": C.VERSIONS_KIND, "films": {"*": {"approved": "v02"}}})
            report = SP.retention_report(root)
            self.assertEqual([Path(row["path"]).stem for row in report["candidates"]], ["older"])
            self.assertTrue(report["dry_run"])
            self.assertTrue((superseded / "older.mp4").exists())
            self.assertEqual({Path(row["path"]).stem for row in report["retained"]},
                             {"approved", "referenced", "rollback", "latest", "reel", "stale"})

            collision = superseded / "ambiguous-v04.mp4"
            collision.write_bytes(b"competing edition")
            jwrite(collision.with_suffix(".qa.json"), {"edition": {"format": "YouTube", "version": "v04"},
                                                       "sha256": S.sha256_file(collision),
                                                       "results": [{"level": "PASS", "check": "decode"}]})
            report = SP.retention_report(root)
            kept = {Path(row["path"]).stem: row["reason"] for row in report["retained"]}
            self.assertEqual(kept["referenced"], "latest or rollback edition")
            self.assertEqual(kept["ambiguous-v04"], "conflicting content for this edition version")

            package = root / "exports" / "delivery.json"
            package.write_text("{malformed")
            self.assertEqual(SP.retention_report(root)["candidates"], [])
            jwrite(package, {"kind": "film-editor/delivery-package", "master": "exports/superseded/latest.mp4",
                             "exports": [{"file": "exports/superseded/OLDER.mp4"}]})
            with mock.patch.object(C, "delivery_paths", return_value=(set(), set(), True)):
                self.assertEqual(SP.retention_report(root)["candidates"], [])
            package.unlink()

            jwrite(root / C.VERSIONS_FILE, {"kind": C.VERSIONS_KIND, "films": {"*": {"approved": "v02", "keep": ["v01"]}}})
            self.assertEqual(SP.retention_report(root)["candidates"], [])

            (root / "Synthetic.prproj").write_bytes(b"unreadable project")
            self.assertEqual(SP.retention_report(root)["candidates"], [])


EP = SP.exclusive_publish
NO_LINK_ERRNOS = (errno.ENOTSUP, errno.EINVAL, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP))


class ExclusivePublish(unittest.TestCase):
    """One publish for every volume. Native acceptance 2026-12-11: on the macOS exFAT production drive both os.link
    and renamex_np(RENAME_EXCL) fail with ENOTSUP (errno 45). The final name must only ever hold the complete,
    verified file, an existing destination is never replaced, and the source goes only after verification."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.src, self.dst = self.dir / "complete", self.dir / "export.mp4"
        self.payload = os.urandom(3 * EP.MiB + 17)          # several copy blocks
        self.src.write_bytes(self.payload)

    def no_primitives(self, link=errno.ENOTSUP, rename=errno.ENOTSUP):
        return (mock.patch.object(EP.os, "link", side_effect=OSError(link, os.strerror(link))),
                mock.patch.object(EP, "rename_exclusive", side_effect=OSError(rename, os.strerror(rename))))

    def leftovers(self):
        return sorted(p.name for p in self.dir.iterdir() if EP.is_partial(p.name))

    def test_every_refusal_of_link_and_exclusive_rename_publishes_without_replacing(self):
        for link in NO_LINK_ERRNOS:
            for rename in (errno.ENOTSUP, errno.EINVAL):
                with self.subTest(link=link, rename=rename):
                    self.src.write_bytes(self.payload)
                    self.dst.unlink(missing_ok=True)
                    a, b = self.no_primitives(link, rename)
                    with a, b:
                        self.assertEqual(SP.publish_output(self.src, self.dst), "checked-rename")
                        self.assertEqual(self.dst.read_bytes(), self.payload)
                        self.assertFalse(self.src.exists())
                        self.src.write_bytes(b"other")
                        with self.assertRaises(FileExistsError):
                            SP.publish_output(self.src, self.dst)
                    self.assertEqual(self.dst.read_bytes(), self.payload)
                    self.assertEqual(self.src.read_bytes(), b"other")
                    self.assertEqual(self.leftovers(), [])

    @unittest.skipUnless(sys.platform == "darwin" or sys.platform.startswith("linux"), "needs an exclusive rename")
    def test_no_hardlinks_uses_the_exclusive_rename_where_the_volume_has_one(self):
        with mock.patch.object(EP.os, "link", side_effect=OSError(errno.ENOTSUP, "no hardlinks")), \
                mock.patch.object(EP, "_checked_rename") as checked:
            self.assertEqual(SP.publish_output(self.src, self.dst), "rename-exclusive")
        checked.assert_not_called()
        self.assertEqual(self.dst.read_bytes(), self.payload)

    def test_another_rename_failure_is_not_hidden(self):
        a, b = self.no_primitives(rename=errno.EIO)
        with a, b, self.assertRaises(OSError) as caught:
            SP.publish_output(self.src, self.dst)
        self.assertEqual(caught.exception.errno, errno.EIO)
        self.assertTrue(self.src.exists())
        self.assertFalse(self.dst.exists())

    def cross_volume(self):
        return mock.patch.object(EP, "_same_volume", return_value=False)

    def test_across_volumes_copies_to_a_hidden_verified_partial_then_publishes(self):
        seen = []
        real = EP._copy_blocks

        def watch(source, target, digest):
            real(source, target, digest)
            seen.append((self.dst.exists(), self.leftovers()))
        a, b = self.no_primitives(link=errno.EXDEV)
        with a, b, self.cross_volume(), mock.patch.object(EP, "_copy_blocks", side_effect=watch):
            self.assertEqual(SP.publish_output(self.src, self.dst), "copy+checked-rename")
        self.assertEqual(len(seen), 1)
        exists, partials = seen[0]
        self.assertFalse(exists)                                  # the final name never held the copy in progress
        self.assertEqual(len(partials), 1)
        self.assertTrue(partials[0].startswith(EP.PARTIAL_PREFIX + str(os.getpid()) + "-"))
        self.assertEqual(self.dst.read_bytes(), self.payload)
        self.assertFalse(self.src.exists())
        self.assertEqual(self.leftovers(), [])

    def test_an_interruption_mid_copy_leaves_no_final_name_no_partial_and_the_source(self):
        def interrupted(source, target, digest):
            target.write(source.read(EP.MiB))
            raise KeyboardInterrupt
        for copy in (lambda: SP.publish_output(self.src, self.dst), lambda: EP.publish_copy(self.src, self.dst)):
            a, b = self.no_primitives(link=errno.EXDEV)
            with a, b, self.cross_volume(), mock.patch.object(EP, "_copy_blocks", side_effect=interrupted), \
                    self.assertRaises(KeyboardInterrupt):
                copy()
            self.assertFalse(self.dst.exists())
            self.assertEqual(self.leftovers(), [])
            self.assertEqual(self.src.read_bytes(), self.payload)

    def test_a_verification_mismatch_publishes_nothing_and_keeps_the_source(self):
        a, b = self.no_primitives(link=errno.EXDEV)
        with a, b, self.cross_volume(), mock.patch.object(EP, "_sha256", return_value="0" * 64), \
                self.assertRaises(OSError) as caught:
            SP.publish_output(self.src, self.dst)
        self.assertEqual(caught.exception.errno, errno.EIO)
        self.assertFalse(self.dst.exists())
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(self.src.read_bytes(), self.payload)
        with self.assertRaises(OSError):                          # a known-good hash that does not match
            EP.publish_copy(self.src, self.dst, expected_sha256="1" * 64)
        self.assertFalse(self.dst.exists())

    def test_an_existing_destination_is_never_replaced(self):
        self.dst.write_bytes(b"the director's file")
        for link, cross in ((errno.ENOTSUP, False), (errno.EXDEV, True)):
            a, b = self.no_primitives(link=link)
            with a, b, mock.patch.object(EP, "_same_volume", return_value=not cross), \
                    self.assertRaises(FileExistsError):
                SP.publish_output(self.src, self.dst)
            self.assertEqual(self.dst.read_bytes(), b"the director's file")
            self.assertEqual(self.src.read_bytes(), self.payload)
            self.assertEqual(self.leftovers(), [])

    def test_a_destination_that_appears_during_the_copy_is_not_replaced(self):
        real = EP._copy_blocks

        def late_arrival(source, target, digest):
            real(source, target, digest)
            self.dst.write_bytes(b"arrived meanwhile")
        a, b = self.no_primitives(link=errno.EXDEV)
        with a, b, self.cross_volume(), mock.patch.object(EP, "_copy_blocks", side_effect=late_arrival), \
                self.assertRaises(FileExistsError):
            SP.publish_output(self.src, self.dst)
        self.assertEqual(self.dst.read_bytes(), b"arrived meanwhile")
        self.assertEqual(self.src.read_bytes(), self.payload)
        self.assertEqual(self.leftovers(), [])

    def dead_pid(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        return p.pid

    def test_crash_leftovers_are_recognised_and_swept_but_a_live_owners_are_kept(self):
        dead = self.dead_pid()
        abandoned = self.dir / f"{EP.PARTIAL_PREFIX}{dead}-abc"
        live = self.dir / f"{EP.PARTIAL_PREFIX}1-def"                # pid 1 is always alive
        stale_lock = self.dir / f"{EP.LOCK_PREFIX}0123456789abcdef{EP.LOCK_SUFFIX}"
        for p in (abandoned, live):
            p.write_bytes(b"half")
        stale_lock.write_text(f"{dead}\n")
        self.assertTrue(all(EP.is_partial(p) for p in (abandoned, live, stale_lock)))
        self.assertFalse(EP.is_partial("export.mp4"))
        self.assertEqual(sorted(EP.sweep(self.dir)), sorted([abandoned.name, stale_lock.name]))
        self.assertTrue(live.exists())
        old = time.time() - EP.STALE_PARTIAL_S - 60
        os.utime(live, (old, old))                                 # copystat's old mtime: ctime is still fresh
        self.assertEqual(EP.sweep(self.dir), [])
        later = time.time() + EP.STALE_PARTIAL_S + 60
        with mock.patch.object(EP.time, "time", return_value=later):
            self.assertEqual(EP.sweep(self.dir), [live.name])      # untouched for a day: abandoned whoever owns it

    def test_a_stale_lock_is_reclaimed_and_a_live_one_waits_then_refuses(self):
        key = EP.hashlib.sha256(self.dst.name.casefold().encode()).hexdigest()[:16]
        lock = self.dir / f"{EP.LOCK_PREFIX}{key}{EP.LOCK_SUFFIX}"
        lock.write_text(f"{self.dead_pid()}\n")
        a, b = self.no_primitives()
        with a, b:
            SP.publish_output(self.src, self.dst)
        self.assertEqual(self.dst.read_bytes(), self.payload)
        self.assertFalse(lock.exists())
        self.dst.unlink()
        self.src.write_bytes(self.payload)
        lock.write_text("1\n")
        a, b = self.no_primitives()
        with a, b, mock.patch.object(EP, "LOCK_WAIT_S", 0.1), self.assertRaises(OSError) as caught:
            SP.publish_output(self.src, self.dst)
        self.assertEqual(caught.exception.errno, errno.EBUSY)
        self.assertFalse(self.dst.exists())
        self.assertTrue(self.src.exists())

    def test_allow_copy_false_refuses_a_cross_volume_move(self):
        with mock.patch.object(EP.os, "link", side_effect=OSError(errno.EXDEV, "cross-device")), \
                self.assertRaises(OSError) as caught:
            EP.publish(self.src, self.dst, allow_copy=False)
        self.assertEqual(caught.exception.errno, errno.EXDEV)
        self.assertTrue(self.src.exists())
        self.assertFalse(self.dst.exists())

    def test_publish_copy_keeps_the_source(self):
        a, b = self.no_primitives()
        with a, b:
            self.assertEqual(EP.publish_copy(self.src, self.dst), "copy+checked-rename")
        self.assertEqual(self.dst.read_bytes(), self.payload)
        self.assertEqual(self.src.read_bytes(), self.payload)
        self.assertEqual(self.leftovers(), [])


def media(path, kind="video", payload=None, variant=0):
    """A small real video or JPEG when ffmpeg is available (deliverables are decoded by verify), else bytes. A
    different `variant` gives different bytes."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if payload is not None or not shutil.which("ffmpeg"):
        path.write_bytes(payload if payload is not None else f"synthetic {kind} {variant} {path.name}".encode() * 64)
        return path
    if (kind, variant) not in _MEDIA:
        cache = Path(tempfile.mkdtemp(prefix="fe-cleanup-media-"))
        out = cache / ("a.mp4" if kind == "video" else "a.jpg")
        colour = ["navy", "maroon", "olive", "teal"][variant % 4]
        args = (["-f", "lavfi", "-i", f"testsrc2=size=160x90:rate=10:duration={0.5 + 0.1 * variant}", "-pix_fmt", "yuv420p"]
                if kind == "video" else ["-f", "lavfi", "-i", f"color=c={colour}:size=160x90", "-frames:v", "1"])
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args, str(out)], check=True)
        _MEDIA[(kind, variant)] = out.read_bytes()
    path.write_bytes(_MEDIA[(kind, variant)])
    return path


def blob(path, text=None, size=2048):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (text or f"synthetic {path.name} ").encode()
    path.write_bytes((data * (size // len(data) + 1))[:size])
    return path


def jwrite(path, doc):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1))
    return path


class RetentionCopies(unittest.TestCase):
    """native_retention.py keeps a verified copy of the project before it removes a sequence: cleanup must treat it as a
    record, never as an old project backup to age out (the copy is the only way back for the removed sequence)."""

    def test_pre_retention_copies_are_never_candidates_and_do_not_displace_the_real_autosave(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve() / "Film"
            clip = blob(root / "footage" / "a.mov")
            gone = blob(root / "graphics" / "only_in_removed_v01.mov")
            prproj(root / "Film.prproj", {"Film v05": [clip]})
            prproj(root / "Adobe Premiere Pro Auto-Save" / "Film-2026-01-01.prproj", {"Film v05": [clip]})
            copies = [root / C.RETENTION_DIR / "backups" / run / "Film.prproj" for run in ("20260101T000000-a", "20260102T000000-b")]
            for n, copy in enumerate(copies):
                prproj(copy, {"Film v01": [gone]})
                os.utime(copy, (1_700_000_000 + n, 1_700_000_000 + n))
            jwrite(root / C.VERSIONS_FILE, {"kind": C.VERSIONS_KIND, "films": {"*": {"approved": "v05"}}})
            ctx = C.Context(root, S.load_policy(), "approve-version", None, {5}, set(), None, C.lifecycle_doc(root),
                            C.load_versions(root))
            classes = ctx.classify_all()
            rels = [c.relative_to(root).as_posix() for c in copies]
            for rel in rels:
                self.assertEqual(classes[rel]["class"], C.RECORD, rel)
                self.assertNotIn(rel, ctx.candidate_projects)
            self.assertEqual(ctx.main_projects, ["Film.prproj"])
            self.assertEqual(ctx.backups, ["Adobe Premiere Pro Auto-Save/Film-2026-01-01.prproj"])
            self.assertEqual(ctx.newest_backup, ctx.backups[0])
            # the shared classification (what native_retention's one-main-project blocker uses) is the Context's own
            files = C.scan_files(root)[0]
            projects, mains, autosaves, copies_found = C.project_classes(files)
            self.assertEqual((mains, autosaves, copies_found), (ctx.main_projects, ctx.backups, set(rels)))
            # the media only a removed sequence used stays referenced by the copy: cleanup cannot release it either
            self.assertNotEqual(classes["graphics/only_in_removed_v01.mov"]["class"], C.REDUNDANT)
            plan, _ = C.make_plan(root, "approve-version", version="v05", pol=S.load_policy())
            self.assertFalse([c["path"] for c in plan["candidates"] if C.in_retention(c["path"])])


def build_production(base):
    """A production with four versions of one film, disposable work, protected sources and a second production
    sharing one file. Returns (production root, production roots folder, outside folder)."""
    base = Path(base).resolve()
    roots, outside = base / "Productions", base / "outside"
    p = roots / "Trip"
    foot = p / "01 - Footage"
    a, b = blob(foot / "a.mov", size=8192), blob(foot / "b.mov", size=8192)
    blob(p / "02 - Photography" / "IMG_0001.jpg", size=4096)
    blob(p / "02 - Photography" / "IMG_0002.heic", size=4096)
    blob(p / "downloads" / "takeout-001.zip", size=4096)
    # graphics: v02 title package (two renders, one shared with another production), v04 title package
    g2, g4 = p / "graphics" / "title_v02", p / "graphics" / "title_v04"
    blob(g2 / "title_v02.mov", size=6000)
    blob(g2 / "title_v02_alt.mov", size=6000)
    blob(g2 / "shared_v02.mov", size=3000)
    jwrite(g2 / "package.json", {"version": "v02", "name": "TRIP title",
                                 "graphics_layers": [{"file": "title_v02.mov"}, {"file": "title_v02_alt.mov"},
                                                     {"file": "shared_v02.mov"}]})
    (g2 / "motion-spec.md").write_text(f"Title slides in over 12 frames. Source: {foot}/a.mov\n")
    blob(g4 / "title_v04.mov", size=6000)
    jwrite(g4 / "package.json", {"version": "v04", "graphics_layers": [{"file": "title_v04.mov"}]})
    lower = blob(p / "graphics" / "lower_v01.mov", size=2500)          # obsolete-looking, used by the approved cut
    # audio
    blob(p / "audio" / "stem_v03.wav", size=5000)
    jwrite(p / "audio" / "stem_v03.wav.json", {"version": "v03"})
    shared_mix = blob(p / "audio" / "mix_shared.wav", size=5000)
    jwrite(p / "audio" / "mix_shared.wav.json", {"version": "v03"})
    old_stem = blob(p / "audio" / "old_v02_stem.wav", size=2000)          # name says v02; v04's build plan uses it
    # build folders
    b2 = p / "editing" / "build_v02"
    jwrite(b2 / "TRIP YT fine v02.plan.json", {"name": "TRIP YT fine v02", "shots": [{"path": str(a)}],
                                               "stills": ["still_01.png"]})
    for ext in (".xml", ".edl.md", ".native.json"):
        blob(b2 / f"TRIP YT fine v02{ext}", size=1500)
    blob(b2 / "still_01.png", size=3000)
    blob(b2 / "IMG_9999.heic", size=3000)                                # a camera original that wandered in
    blob(b2 / "bundle.zip", size=3000)
    b4 = p / "editing" / "build_v04"
    jwrite(b4 / "TRIP YT fine v04.plan.json", {"name": "TRIP YT fine v04",
                                               "shots": [{"path": str(a)}, {"path": "../../graphics/lower_v01.mov"}],
                                               "audio": [{"src": str(old_stem)}]})
    blob(b4 / "TRIP YT fine v04.xml", size=1500)
    # experiments of v03 (versions.json names the folder)
    exp = p / "editing" / "experiments" / "opening-B"
    blob(exp / "opening-B.mov", size=7000)
    (exp / "notes.md").write_text(f"Opening B: whip pan into title. Rendered from {base}/Productions/Trip/editing.\n")
    jwrite(p / ".film-editor" / "versions.json", {
        "schema": 1, "kind": "film-editor/versions",
        "films": {"*": {"versions": {"v03": {"artifacts": ["editing/experiments/opening-B"]}}}}})
    # exports with sidecars, plus two without any metadata
    ex = p / "exports"
    for v in ("v02", "v03"):
        blob(ex / f"Trip_YT_fine_{v}_20261101.mp4", size=9000)
        jwrite(ex / "qa" / f"Trip_YT_fine_{v}_20261101.qa.json", {"sequence": f"TRIP YT fine {v}", "results": []})
    master = media(ex / "Trip_YT_fine_v04_20261120.mp4")
    jwrite(ex / "qa" / "Trip_YT_fine_v04_20261120.qa.json", {"sequence": "TRIP YT fine v04", "results": []})
    blob(ex / "old_cut.mp4", size=4000)
    blob(ex / "Trip_v01_draft.mp4", size=4000)
    thumb = media(ex / "thumbnails" / "Cover A.jpg", kind="image")
    (ex / "publication").mkdir(parents=True)
    (ex / "publication" / "title.txt").write_text("Trip\n")
    jwrite(ex / "delivery.json", {"schema": 1, "kind": "film-editor/delivery-package", "production": "Trip",
                                  "master": "exports/Trip_YT_fine_v04_20261120.mp4",
                                  "youtube_thumbnail": {"file": "exports/thumbnails/Cover A.jpg"},
                                  "metadata": {"title": "exports/publication/title.txt"},
                                  "premiere_project": "Trip.prproj"})
    # caches and discovery
    blob(p / ".film-editor" / "tmp" / "preview_0001.mp4", size=3000)
    blob(p / ".film-editor" / "analysis" / "a.json", size=1000)
    # the Premiere project: four cuts; v04 is the approved one
    prproj(p / "Trip.prproj", {
        "TRIP YT rough v02": [a, g2 / "title_v02.mov"],
        "TRIP YT fine v03": [a, b, shared_mix],
        "TRIP YT fine v04": [a, b, g4 / "title_v04.mov", lower, shared_mix],
        "TRIP Selects": [a, b]})
    auto = p / "Adobe Premiere Pro Auto-Save"
    prproj(auto / "Trip-2026-11-01.prproj", {"TRIP YT fine v04": [a]})
    prproj(auto / "Trip-2026-11-02.prproj", {"TRIP YT fine v04": [a]})
    os.utime(auto / "Trip-2026-11-01.prproj", (time.time() - 3600, time.time() - 3600))
    # a symlink to a file outside the production
    blob(outside / "target.mov", size=2000)
    (p / "editing" / "linked").mkdir(parents=True)
    (p / "editing" / "linked" / "outside_v02.mov").symlink_to(outside / "target.mov")
    (p / "editing" / "build_v02" / "linked-folder").symlink_to(outside)
    # another production that reuses one of Trip's files
    other = roots / "Other"
    prproj(other / "Other.prproj", {"OTHER YT v01": [g2 / "shared_v02.mov"]})
    return p, roots, outside


def tree_hash(root, skip=(C.CLEANUP_DIR,)):
    h = hashlib.sha256()
    for d, dirs, files in os.walk(root):
        rel_d = os.path.relpath(d, root)
        dirs[:] = sorted(x for x in dirs if os.path.normpath(os.path.join(rel_d, x)) not in skip)
        for f in sorted(files):
            p = os.path.join(d, f)
            st = os.lstat(p)
            h.update(os.path.normpath(os.path.relpath(p, root)).encode())
            h.update(str((st.st_size, st.st_mtime_ns, st.st_mode)).encode())
            if os.path.islink(p):
                h.update(os.readlink(p).encode())
            else:
                h.update(Path(p).read_bytes())
    return h.hexdigest()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def sleeper():
    proc = subprocess.Popen(["sleep", "900"])
    SLEEPERS.append(proc)
    info = None
    for _ in range(50):
        info = SE.proc(proc.pid)
        if info:
            break
        time.sleep(0.05)
    return {"harness": "claude-code", "config_dir": "~/.claude-other", "account": "0ther0account",
            "pid": proc.pid, "pid_started": info[1], "harness_overridden": False}


# ---------------------------------------------------------------- tests

class Base(unittest.TestCase):
    def setUp(self):
        ENV.apply()          # also when these classes run from another module: never the real FILM_EDITOR_HOME
        assert Path(os.environ["FILM_EDITOR_HOME"]) == HOME
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-cleanup-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.prod, self.roots, self.outside = build_production(self.tmp)
        self.pol = {**S.load_policy(), "production_roots": [str(self.roots)], "protected_productions": []}
        self.quarantine = self.tmp / "quarantine"
        self.quarantine.mkdir()

    def plan(self, op="approve-version", **kw):
        kw.setdefault("version", "v04" if op == "approve-version" else None)
        plan, d = C.make_plan(self.prod, op, pol=self.pol, **kw)
        return plan

    def apply(self, plan, **kw):
        kw.setdefault("quarantine", self.quarantine)
        return C.apply_plan(self.prod, plan["plan_id"], plan["token"], pol=self.pol, **kw)

    def candidates(self, plan):
        return {c["path"] for c in plan["candidates"]}

    def keep_uncovered(self, products, vault_config=None, inspector=None, extra=()):
        """The director keeps locally (lifecycle exception) what the final-products archive does not cover."""
        doc = {**L.load(self.prod), "archive_kind": "final-products", "products_archive": None,
               "products_folder": None, **products}
        rep = L.verify_final_products(self.prod, doc, self.pol, vault_config, inspector)
        old = (L.load(self.prod).get("cleanup_exception") or {}).get("keep") or []
        keep = sorted(set(rep["not_covered"]) | set(extra) | set(old))
        if keep:
            L.record_exception(self.prod, self.pol, "kept locally by the director", "director", keep)
        return keep

    def approve_lifecycle(self, archive=None, **kw):
        stub = lambda prod: {"ok": True, "problems": [], "verified": ["stub"], "package": "stub"}  # noqa: E731
        for to in ("editing", "review"):
            L.transition(self.prod, to, "test agent", self.pol)
        L.transition(self.prod, "approved", "test agent", self.pol, approved_by="director",
                     deliverables=["TRIP YT fine v04"], archive=archive, delivery=stub, **kw)


class VersionCleanup(Base):
    APPROVE = {
        "exports/Trip_YT_fine_v02_20261101.mp4", "exports/Trip_YT_fine_v03_20261101.mp4",
        "editing/build_v02/TRIP YT fine v02.plan.json", "editing/build_v02/TRIP YT fine v02.xml",
        "editing/build_v02/TRIP YT fine v02.edl.md", "editing/build_v02/TRIP YT fine v02.native.json",
        "editing/build_v02/still_01.png", "graphics/title_v02/title_v02_alt.mov", "audio/stem_v03.wav",
        "editing/experiments/opening-B/opening-B.mov", ".film-editor/tmp/preview_0001.mp4"}

    def test_plan_proposes_only_verified_redundant_files_and_changes_nothing(self):
        before = tree_hash(self.prod)
        other_before = tree_hash(self.roots / "Other")
        plan = self.plan(by="director")
        self.assertEqual(tree_hash(self.prod), before)                       # planning modified nothing
        self.assertEqual(tree_hash(self.roots / "Other"), other_before)
        self.assertEqual(self.candidates(plan), self.APPROVE)
        d = self.prod / C.CLEANUP_DIR / plan["plan_id"]
        self.assertTrue((d / "plan.json").is_file() and (d / "summary.md").is_file())
        summary = (d / "summary.md").read_text()
        self.assertIn("Older exports of superseded versions", summary)
        self.assertIn(plan["token"], summary)
        self.assertNotIn("still_01.png", summary)                            # grouped, not a file list
        self.assertTrue(all(c["sha256"] and c["reason"] for c in plan["candidates"]))
        self.assertEqual(plan["estimate"]["logical_bytes"], sum(c["size"] for c in plan["candidates"]))
        self.assertIn("Trash", plan["estimate"]["trash_note"])
        self.assertIn("APFS", plan["estimate"]["apfs_caveat"])

    def test_protected_files_with_their_reasons(self):
        plan = self.plan()
        ctx_classes = C.Context(self.prod, self.pol, "approve-version", None, {4}, set(), None,
                                L.load(self.prod), C.load_versions(self.prod)).classify_all()
        cls = {k: v["class"] for k, v in ctx_classes.items()}
        why = {k: v["reason"] for k, v in ctx_classes.items()}
        self.assertEqual(cls["01 - Footage/a.mov"], C.ORIGINAL)
        self.assertEqual(cls["02 - Photography/IMG_0001.jpg"], C.ORIGINAL)  # unique original photo
        self.assertEqual(cls["editing/build_v02/IMG_9999.heic"], C.ORIGINAL)  # in a superseded build folder
        self.assertEqual(cls["editing/build_v02/bundle.zip"], C.ORIGINAL)
        self.assertEqual(cls["downloads/takeout-001.zip"], C.ORIGINAL)
        # a retained sequence and the retained build plan keep obsolete-looking files
        self.assertEqual(cls["graphics/lower_v01.mov"], C.REQUIRED)
        self.assertEqual(cls["audio/old_v02_stem.wav"], C.REQUIRED)
        self.assertIn("retained metadata", why["audio/old_v02_stem.wav"])
        # shared between the v03 and v04 sequences, and attributed to v03: the retained sequence keeps it
        self.assertEqual(cls["audio/mix_shared.wav"], C.REQUIRED)
        # used by another production
        self.assertEqual(cls["graphics/title_v02/shared_v02.mov"], C.REQUIRED)
        self.assertIn("another production", why["graphics/title_v02/shared_v02.mov"])
        # no metadata: unknown, kept (a name token alone never makes a file redundant)
        self.assertEqual(cls["exports/old_cut.mp4"], C.UNKNOWN)
        self.assertEqual(cls["exports/Trip_v01_draft.mp4"], C.UNKNOWN)
        self.assertIn("name suggests v01", why["exports/Trip_v01_draft.mp4"])
        self.assertEqual(cls["exports/Trip_YT_fine_v04_20261120.mp4"], C.DELIVERABLE)
        self.assertEqual(cls["Trip.prproj"], C.REQUIRED)
        self.assertEqual(cls["editing/experiments/opening-B/notes.md"], C.CONTRIBUTION)
        self.assertNotIn("editing/linked/outside_v02.mov", cls)              # symlinks are never items
        self.assertEqual(plan["symlinks"]["pointing_outside"], 2)
        self.assertGreaterEqual(plan["unknown_count"], 2)

    def test_premiere_consolidation_is_listed_not_done(self):
        plan = self.plan()
        removed = {a["sequence"] for a in plan["premiere_actions"]}
        self.assertEqual(removed, {"TRIP YT rough v02", "TRIP YT fine v03"})
        # title_v02.mov is used only by the v02 sequence: kept until Premiere removes it, then a new plan finds it
        self.assertNotIn("graphics/title_v02/title_v02.mov", self.candidates(plan))
        self.assertEqual(plan["after_consolidation"]["files"], 1)
        self.assertIn("TRIP Selects", plan["retained_sequences"]["Trip.prproj"])
        self.assertTrue(any("TRIP Selects" in u for u in plan["uncertainties"]))
        before = sha(self.prod / "Trip.prproj")
        r = C.checkpoint(self.prod, plan["plan_id"], pol=self.pol)
        self.assertEqual(r["checkpoint"][0]["sha256"], before)
        self.assertEqual(sha(self.prod / "Trip.prproj"), before)
        # after the sequence is removed in Premiere (simulated), a new plan proposes its exclusive media
        g2, foot = self.prod / "graphics" / "title_v02", self.prod / "01 - Footage"
        prproj(self.prod / "Trip.prproj", {"TRIP YT fine v04": [foot / "a.mov", foot / "b.mov",
                                                                self.prod / "graphics/title_v04/title_v04.mov",
                                                                self.prod / "graphics/lower_v01.mov",
                                                                self.prod / "audio/mix_shared.wav"]})
        again = self.plan()
        self.assertIn("graphics/title_v02/title_v02.mov", self.candidates(again))
        self.assertNotIn("graphics/title_v02/shared_v02.mov", self.candidates(again))   # still another production's
        self.assertNotIn("audio/mix_shared.wav", self.candidates(again))
        self.assertTrue((g2 / "title_v02.mov").exists())

    def test_apply_moves_to_quarantine_records_approval_and_verifies(self):
        plan = self.plan(keep=())
        result = self.apply(plan)
        self.assertEqual(result["status"], "applied")
        self.assertEqual(result["moved"], len(self.APPROVE))
        bucket = self.quarantine / f"SPLICE 87 cleanup {plan['plan_id']}"
        for rel in self.APPROVE:
            self.assertFalse(os.path.lexists(self.prod / rel), rel)
            self.assertTrue((bucket / rel).is_file(), rel)
        for rel in ("01 - Footage/a.mov", "graphics/lower_v01.mov", "audio/old_v02_stem.wav", "exports/old_cut.mp4",
                    "editing/build_v02/IMG_9999.heic", "editing/build_v02/bundle.zip", "Trip.prproj"):
            self.assertTrue((self.prod / rel).is_file(), rel)
        versions = json.loads((self.prod / C.VERSIONS_FILE).read_text())
        self.assertEqual(versions["films"]["*"]["approved"], "v04")
        self.assertEqual(versions["films"]["*"]["history"][-1]["plan_id"], plan["plan_id"])
        self.assertEqual(L.load(self.prod)["state"], "active")               # lifecycle unchanged
        # estimate and measurement are reported separately
        self.assertIn("estimate", result)
        self.assertIn("measured_free_change_bytes", result)
        v = C.verify_plan(self.prod, plan["plan_id"], pol=self.pol)
        self.assertTrue(v["ok"], v["problems"])
        self.assertEqual(v["moved"], len(self.APPROVE))
        self.assertEqual(v["logical_bytes_in_trash"], plan["estimate"]["logical_bytes"])
        self.assertIn("measured_free_change_bytes", v)
        self.assertNotEqual(v["estimated_recoverable_bytes"], None)
        manifest = json.loads(Path(v["recovery_manifest"]).read_text())
        self.assertEqual(len(manifest["items"]), len(self.APPROVE))
        self.assertTrue(all(i["in_bucket"] and i["sha256"] for i in manifest["items"]))
        # re-applying a completed plan is a no-op
        again = self.apply(plan)
        self.assertEqual(again["status"], "already-done")
        self.assertEqual(C.plan_list(self.prod, pol=self.pol)[0]["state"], "applied")

    def test_recover_restores_the_exact_bytes(self):
        plan = self.plan()
        want = {c["path"]: c["sha256"] for c in plan["candidates"]}
        self.apply(plan)
        r = C.recover(self.prod, plan["plan_id"], ["audio/stem_v03.wav"], pol=self.pol)
        self.assertEqual(r["recovered"], ["audio/stem_v03.wav"])
        self.assertEqual(sha(self.prod / "audio/stem_v03.wav"), want["audio/stem_v03.wav"])
        # a destination that exists again is never overwritten
        blob(self.prod / "exports/Trip_YT_fine_v02_20261101.mp4", text="new work", size=100)
        r = C.recover(self.prod, plan["plan_id"], pol=self.pol)
        self.assertEqual(len(r["refused"]), 1)
        self.assertIn("already at the original path", r["refused"][0])
        self.assertEqual((self.prod / "exports/Trip_YT_fine_v02_20261101.mp4").read_bytes(), b"new work" * 12 + b"new ")
        for rel in want:
            if rel != "exports/Trip_YT_fine_v02_20261101.mp4":
                self.assertEqual(sha(self.prod / rel), want[rel], rel)

    def test_exclude_keeps_items_and_never_adds(self):
        plan = self.plan()
        with self.assertRaisesRegex(C.Refused, "names nothing.*\n.*01 - footage/a.mov"):
            self.apply(plan, exclude=["editing/build_v02", "01 - Footage/a.mov"])
        self.assertTrue((self.prod / "exports/Trip_YT_fine_v02_20261101.mp4").exists())       # nothing moved
        r = self.apply(plan, exclude=["editing/build_v02", "audio/stem_v03.wav"])
        self.assertEqual(r["excluded"], 6)
        self.assertTrue((self.prod / "editing/build_v02/still_01.png").exists())
        self.assertTrue((self.prod / "audio/stem_v03.wav").exists())
        self.assertTrue((self.prod / "01 - Footage/a.mov").exists())
        self.assertFalse((self.prod / "exports/Trip_YT_fine_v02_20261101.mp4").exists())

    def test_exclude_matches_like_references_case_and_unicode(self):
        # review 1: APFS is case-insensitive; an exclude spelled differently still keeps the file
        plan = self.plan()
        r = self.apply(plan, exclude=["Exports/TRIP_YT_fine_v02_20261101.mp4",
                                      str(self.prod).replace("/Trip", "/TRIP") + "/audio/stem_v03.wav"])
        self.assertEqual(r["excluded"], 2)
        self.assertTrue((self.prod / "exports/Trip_YT_fine_v02_20261101.mp4").exists())
        self.assertTrue((self.prod / "audio/stem_v03.wav").exists())

    def test_hard_links_are_excluded_from_the_recoverable_estimate(self):
        os.link(self.prod / "audio/stem_v03.wav", self.tmp / "elsewhere.wav")
        plan = self.plan()
        e = plan["estimate"]
        self.assertEqual(e["hard_linked_count"], 1)
        self.assertLess(e["recoverable_estimate_bytes"], e["allocated_bytes"])


class FailClosed(Base):
    def assertNothingMoved(self, plan):
        for c in plan["candidates"]:
            self.assertTrue((self.prod / c["path"]).is_file(), c["path"])

    def test_a_build_still_running_under_the_project_lease_blocks_cleanup(self):
        holds = self.prod / ".film-editor" / "lease.holds"
        holds.mkdir(parents=True)
        self.assertEqual(C.lease_blockers(self.prod), [])
        (holds / "gone.hold").write_text(json.dumps({"pid": 2 ** 22 + 12345}))      # a dead registration is no blocker
        self.assertEqual(C.lease_blockers(self.prod), [])
        (holds / "live.hold").write_text(json.dumps({"pid": os.getpid()}))
        self.assertTrue(any("build is still running" in b for b in C.lease_blockers(self.prod)))

    def test_project_saved_after_the_plan_refuses_the_whole_plan(self):
        plan = self.plan()
        data = (self.prod / "Trip.prproj").read_bytes()
        (self.prod / "Trip.prproj").write_bytes(data)                       # opened and saved: same bytes, new mtime
        with self.assertRaisesRegex(C.Refused, "stale"):
            self.apply(plan)
        self.assertNothingMoved(plan)

    def test_media_reference_added_after_approval(self):
        plan = self.plan()
        # a new graphics spec for the approved version now uses the v03 stem
        jwrite(self.prod / "graphics/end_v04/package.json",
               {"version": "v04", "graphics_layers": [{"file": "end.mov"}], "audio": "../../audio/stem_v03.wav"})
        with self.assertRaisesRegex(C.Refused, "changed since the plan.*\n.*stem_v03"):
            self.apply(plan)
        self.assertNothingMoved(plan)

    def test_another_production_starts_using_a_candidate(self):
        plan = self.plan()
        prproj(self.roots / "Other" / "Other.prproj",
               {"OTHER YT v01": [self.prod / "graphics/title_v02/shared_v02.mov", self.prod / "audio/stem_v03.wav"]})
        with self.assertRaisesRegex(C.Refused, "another production"):
            self.apply(plan)
        self.assertNothingMoved(plan)

    def test_edited_plan_and_wrong_token_are_refused(self):
        plan = self.plan()
        with self.assertRaisesRegex(C.Refused, "token"):
            C.apply_plan(self.prod, plan["plan_id"], "wrong", pol=self.pol, quarantine=self.quarantine)
        p = self.prod / C.CLEANUP_DIR / plan["plan_id"] / "plan.json"
        doc = json.loads(p.read_text())
        doc["candidates"].append(dict(doc["candidates"][0], path="01 - Footage/a.mov"))
        p.write_text(json.dumps(doc))
        with self.assertRaisesRegex(C.Refused, "edited"):
            self.apply(plan)
        self.assertTrue((self.prod / "01 - Footage/a.mov").exists())

    def test_lease_held_by_another_live_session(self):
        plan = self.plan()
        lease = self.prod / ".film-editor" / "lease.json"
        lease.write_text(json.dumps({"holder": sleeper(), "project": str(self.prod), "claimed_at": "2026-12-01T10:00:00"}))
        with self.assertRaisesRegex(C.Refused, "held by another live session"):
            self.apply(plan)
        self.assertNothingMoved(plan)
        self.assertTrue(lease.exists())
        lease.unlink()
        premiere = HOME / "premiere-lease.json"
        premiere.write_text(json.dumps({"holder": sleeper(), "project": str(self.prod)}))
        self.addCleanup(premiere.unlink, missing_ok=True)
        with self.assertRaisesRegex(C.Refused, "Premiere lease"):
            self.apply(plan)
        self.assertNothingMoved(plan)

    def test_interrupted_apply_resumes_idempotently(self):
        plan = self.plan()
        moved = []

        def crash(c):
            moved.append(c["path"])
            if len(moved) == 3:
                raise KeyboardInterrupt("simulated crash")
        with mock.patch.object(C, "AFTER_MOVE", crash), self.assertRaises(KeyboardInterrupt):
            self.apply(plan)
        self.assertEqual(sum(not (self.prod / c["path"]).exists() for c in plan["candidates"]), 3)
        self.assertEqual(C.plan_list(self.prod, pol=self.pol)[0]["state"], "partly applied")
        # a crash between the link and the unlink of the fourth file
        fourth = plan["candidates"][3]
        bucket = self.quarantine / f"SPLICE 87 cleanup {plan['plan_id']}"
        (bucket / fourth["path"]).parent.mkdir(parents=True, exist_ok=True)
        os.link(self.prod / fourth["path"], bucket / fourth["path"])
        r = self.apply(plan)
        self.assertEqual(r["status"], "applied")
        self.assertEqual(r["already_done"], 3)
        self.assertEqual(r["moved"], len(plan["candidates"]) - 3)
        for c in plan["candidates"]:
            self.assertFalse((self.prod / c["path"]).exists())
            self.assertEqual(sha(bucket / c["path"]), c["sha256"])
        self.assertEqual(self.apply(plan)["status"], "already-done")

    def test_a_file_changed_after_the_plan_refuses(self):
        plan = self.plan()
        blob(self.prod / "audio/stem_v03.wav", text="re-rendered", size=5000)
        with self.assertRaisesRegex(C.Refused, "stem_v03.wav: changed since the plan"):
            self.apply(plan)
        self.assertNothingMoved(plan)

    def test_symlink_outside_is_never_touched(self):
        target = self.outside / "target.mov"
        before = sha(target)
        plan = self.plan()
        self.assertFalse(any("linked" in c["path"] for c in plan["candidates"]))
        self.apply(plan)
        self.assertEqual(sha(target), before)
        self.assertTrue((self.prod / "editing/linked/outside_v02.mov").is_symlink())
        self.assertTrue((self.prod / "editing/build_v02/linked-folder").is_symlink())
        self.assertEqual(sorted(os.listdir(self.outside)), ["target.mov"])

    def test_a_candidate_reached_through_a_new_symlink_is_refused(self):
        plan = self.plan()
        exp = self.prod / "editing/experiments/opening-B"
        moved = self.tmp / "moved-away"
        exp.rename(moved)
        exp.symlink_to(moved)
        with self.assertRaises(C.Refused):
            self.apply(plan)
        self.assertTrue((moved / "opening-B.mov").exists())

    def test_quarantine_on_another_volume_or_inside_the_production_is_refused(self):
        plan = self.plan()
        with self.assertRaisesRegex(C.Refused, "inside the production"):
            self.apply(plan, quarantine=self.prod / "editing")
        real = os.stat

        def other_device(path, *a, **k):
            st = real(path, *a, **k)
            if str(path).startswith(str(self.quarantine)):
                return os.stat_result((st.st_mode, st.st_ino, st.st_dev + 1, *tuple(st)[3:]))
            return st
        with mock.patch.object(C.Path, "stat", lambda self_, **k: other_device(self_, **k)):
            with self.assertRaisesRegex(C.Refused, "another volume"):
                self.apply(plan)
        self.assertNothingMoved(plan)


class ReviewRegressions(Base):
    """Independent review findings: each case failed before its fix."""

    def test_quarantine_inside_any_production_is_refused(self):
        plan = self.plan()
        for q in (self.prod / ".film-editor" / "tmp", Path(str(self.prod).replace("/Trip", "/TRIP")) / "exports",
                  self.roots / "Other"):
            q.mkdir(parents=True, exist_ok=True)
            with self.assertRaisesRegex(C.Refused, "inside the production", msg=str(q)):
                self.apply(plan, quarantine=q)
        for c in plan["candidates"]:
            self.assertTrue((self.prod / c["path"]).is_file(), c["path"])

    def test_parked_files_are_never_proposed_again(self):
        plan = self.plan()
        with mock.patch.object(C.V, "default_trash", return_value=None):
            r = self.apply(plan, quarantine=None)
        self.assertIn(".film-editor/quarantine", r["bucket"])
        again = self.plan()
        self.assertFalse([c for c in again["candidates"] if "quarantine" in c["path"]])

    def test_a_forged_journal_bucket_or_bucket_named_folder_hides_nothing(self):
        # re-review: an unsigned journal line (or a folder named like a bucket) must not hide a project from the scan
        target = self.prod / "exports" / "Trip_YT_fine_v02_20261101.mp4"
        baseline = {c["path"] for c in self.plan()["candidates"]}
        for hidden in (self.prod / "editing" / "proj", self.prod / "editing" / "SPLICE 87 cleanup 20260101T000000Z-abcdef"):
            prproj(hidden / "Alt.prproj", {"ALT v02": [target]})
            j = self.prod / C.CLEANUP_DIR / "20260101T000000Z-forged" / "journal.jsonl"
            j.parent.mkdir(parents=True, exist_ok=True)
            j.write_text(json.dumps({"event": "apply-started", "bucket": str(hidden)}) + "\n")
            names = {c["path"] for c in self.plan()["candidates"]}
            self.assertNotIn(target.relative_to(self.prod).as_posix(), names, str(hidden))
            self.assertNotIn("Alt.prproj", " ".join(names))
        self.assertIn(target.relative_to(self.prod).as_posix(), baseline)   # it was a candidate before

    def test_playback_keeps_media_without_derivation_metadata(self):
        self.approve_lifecycle()
        blob(self.prod / "editing/music/licensed_song.mp3", size=3000)
        blob(self.prod / "graphics/photos/grandma_1962.jpg", size=3000)
        blob(self.prod / "graphics/footage_copy.mov", size=3000)
        plan = self.plan("closeout", profile="playback")
        got = self.candidates(plan)
        for kept in ("editing/music/licensed_song.mp3", "graphics/photos/grandma_1962.jpg", "graphics/footage_copy.mov",
                     "graphics/lower_v01.mov", "audio/old_v02_stem.wav"):    # last two: inputs of the retained plan
            self.assertNotIn(kept, got)
        self.assertIn("graphics/title_v04/title_v04.mov", got)              # a render its spec declares

    def test_a_folder_named_build_attributes_nothing(self):
        d = self.prod / "build-interviews"
        jwrite(d / "x v02.plan.json", {"name": "x v02", "audio": ["interview_take.wav"]})
        blob(d / "interview_grandpa.wav", size=3000)
        blob(d / "interview_take.wav", size=3000)
        jwrite(self.prod / "editing/build_v02/y v02.plan.json",
               {"name": "y v02", "outputs": ["../../audio/old_v02_stem.wav"], "audio": ["../../audio/old_v02_stem.wav"]})
        got = self.candidates(self.plan())
        self.assertEqual([c for c in got if c.startswith("build-interviews/")], ["build-interviews/x v02.plan.json"])
        self.assertNotIn("audio/old_v02_stem.wav", got)                     # an input is never an output

    def test_recover_trusts_only_the_keyed_bucket_and_safe_paths(self):
        plan = self.plan()
        d = self.prod / C.CLEANUP_DIR / plan["plan_id"]
        victim = self.tmp / "victim.txt"
        victim.write_text("precious")
        C.append_jsonl(d / "journal.jsonl", {"event": "apply-started", "bucket": str(self.tmp)})   # no keyed mark
        for path in ("../../escaped.txt", "victim.txt"):
            C.append_jsonl(d / "journal.jsonl", {"event": "moved", "path": path, "parked": str(victim),
                                                 "sha256": sha(victim), "size": 8})
        r = C.recover(self.prod, plan["plan_id"], pol=self.pol)
        self.assertEqual(r["recovered"], [])
        self.assertTrue(r["refused"])
        self.assertEqual(victim.read_text(), "precious")
        self.assertFalse((self.prod / "../../escaped.txt").exists())
        self.assertFalse((self.prod / "victim.txt").exists())
        with self.assertRaisesRegex(C.Refused, "journal does not verify"):
            self.apply(plan)

    def test_an_error_while_resuming_is_journalled_and_resumable(self):
        plan = self.plan()
        first = plan["candidates"][0]
        bucket = self.quarantine / f"SPLICE 87 cleanup {plan['plan_id']}"
        with mock.patch.object(C, "AFTER_MOVE", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.apply(plan)
        second = plan["candidates"][1]
        (bucket / second["path"]).parent.mkdir(parents=True, exist_ok=True)
        os.link(self.prod / second["path"], bucket / second["path"])        # crash between link and unlink
        real = os.unlink

        def failing(path, *a, **k):
            if str(path) == str(self.prod / second["path"]):
                raise PermissionError(13, "Operation not permitted", str(path))
            return real(path, *a, **k)
        with mock.patch.object(C.os, "unlink", failing), self.assertRaisesRegex(C.Refused, "stopped"):
            self.apply(plan)
        events = C.read_jsonl(self.prod / C.CLEANUP_DIR / plan["plan_id"] / "journal.jsonl")
        self.assertEqual(events[-1]["event"], "stopped")
        self.assertFalse((self.prod / first["path"]).exists())
        self.assertEqual(self.apply(plan)["status"], "applied")             # resumes once the error is gone
        for c in plan["candidates"]:
            self.assertEqual(sha(bucket / c["path"]), c["sha256"])


class MissingMetadata(Base):
    def setUp(self):
        super().setUp()
        # strip every piece of version metadata
        for p in self.prod.rglob("*.json"):
            if C.CLEANUP_DIR not in str(p):
                p.unlink()

    def test_without_metadata_only_caches_are_proposed(self):
        self.assertFalse((self.prod / L.STATE_FILE).exists())
        self.assertFalse((self.prod / C.VERSIONS_FILE).exists())
        before = tree_hash(self.prod)
        plan = self.plan()
        self.assertEqual(self.candidates(plan), {".film-editor/tmp/preview_0001.mp4"})
        self.assertEqual(tree_hash(self.prod), before)
        self.assertGreater(plan["unknown_count"], 5)
        self.assertFalse(plan["lifecycle_recorded"])
        self.assertFalse(plan["versions_recorded"])

    def test_closeout_needs_an_approved_production(self):
        with self.assertRaisesRegex(C.Refused, "Active"):
            self.plan("closeout")
        self.assertFalse((self.prod / C.CLEANUP_DIR).exists())

    def test_inventory_answers_what_takes_space_read_only(self):
        before = tree_hash(self.prod)
        r = C.inventory(self.prod, pol=self.pol)
        self.assertEqual(tree_hash(self.prod), before)
        self.assertEqual(r["files"], sum(b["count"] for b in r["by_class"].values()))
        self.assertIn(C.ORIGINAL, r["by_class"])
        self.assertEqual(r["approved_version"], None)
        self.assertEqual(set(r["reclaimable_by_category"]), {"cache-temp"})


class Closeout(Base):
    def setUp(self):
        super().setUp()
        self.approve_lifecycle()

    def test_full_profile_removes_only_caches(self):
        plan = self.plan("closeout", profile="full")
        self.assertEqual(self.candidates(plan), {".film-editor/tmp/preview_0001.mp4"})
        self.assertEqual(plan["premiere_actions"], [])
        self.assertEqual(plan["approved_versions"], ["v04"])
        self.assertEqual(plan["vault"]["status"], "no Film Vault configured (not needed)")

    def test_final_cut_profile(self):
        before = tree_hash(self.prod)
        plan = self.plan("closeout", profile="final-cut")           # final-cut: the editable project kept (optional)
        self.assertEqual(tree_hash(self.prod), before)
        got = self.candidates(plan)
        self.assertTrue(VersionCleanup.APPROVE <= got)
        self.assertIn(".film-editor/analysis/a.json", got)                    # discovery
        self.assertIn("Adobe Premiere Pro Auto-Save/Trip-2026-11-01.prproj", got)
        self.assertNotIn("Adobe Premiere Pro Auto-Save/Trip-2026-11-02.prproj", got)   # newest backup kept
        for kept in ("Trip.prproj", "01 - Footage/a.mov", "exports/Trip_YT_fine_v04_20261120.mp4",
                     "exports/thumbnails/Cover A.jpg", "exports/publication/title.txt", "graphics/title_v04/title_v04.mov",
                     "graphics/title_v04/package.json", "editing/build_v04/TRIP YT fine v04.xml",
                     "downloads/takeout-001.zip", "02 - Photography/IMG_0001.jpg"):
            self.assertNotIn(kept, got)
        self.assertEqual({a["sequence"] for a in plan["premiere_actions"]}, {"TRIP YT rough v02", "TRIP YT fine v03"})
        contributions = {c["path"] for c in plan["contributions"]}
        self.assertIn("graphics/title_v02/motion-spec.md", contributions)
        self.assertIn("editing/experiments/opening-B/notes.md", contributions)
        r = self.apply(plan)
        self.assertEqual(r["status"], "applied")
        self.assertGreaterEqual(r["contributions_copied"], 2)
        out = HOME / "contributions" / "trip"
        index = json.loads((out / "index.json").read_text())
        self.assertTrue(any(i["source"] == "graphics/title_v02/motion-spec.md" for i in index["items"]))
        for f in out.iterdir():
            text = f.read_text()
            self.assertNotIn(str(self.tmp), text)
            self.assertNotIn("/Users/", text)
        self.assertIn("<production>", (out / "graphics__title_v02__motion-spec.md").read_text())
        v = C.verify_plan(self.prod, plan["plan_id"], pol=self.pol)
        self.assertTrue(v["ok"], v["problems"])
        self.assertEqual(json.loads((self.prod / C.VERSIONS_FILE).read_text())["films"]["*"]["final"], "v04")
        self.assertEqual(L.load(self.prod)["state"], "approved")

    def test_playback_profile_needs_a_second_confirmation(self):
        plan = self.plan("closeout", profile="playback")
        self.assertTrue(plan["requires_second_confirmation"])
        summary = (self.prod / C.CLEANUP_DIR / plan["plan_id"] / "summary.md").read_text()
        self.assertIn("can no longer be re-edited", summary)
        got = self.candidates(plan)
        self.assertIn("Trip.prproj", got)
        self.assertIn("graphics/title_v04/title_v04.mov", got)                # project-specific working media
        self.assertIn("editing/build_v04/TRIP YT fine v04.xml", got)
        for kept in ("01 - Footage/a.mov", "01 - Footage/b.mov", "02 - Photography/IMG_0002.heic",
                     "downloads/takeout-001.zip", "exports/Trip_YT_fine_v04_20261120.mp4", "exports/thumbnails/Cover A.jpg",
                     "exports/publication/title.txt", "exports/delivery.json", "graphics/title_v02/shared_v02.mov",
                     "editing/build_v02/IMG_9999.heic"):
            self.assertNotIn(kept, got)
        with self.assertRaisesRegex(C.Refused, "--remove-editable-project"):
            self.apply(plan)
        self.assertTrue((self.prod / "Trip.prproj").exists())
        r = self.apply(plan, remove_editable_project=True)
        self.assertEqual(r["status"], "applied")
        self.assertFalse((self.prod / "Trip.prproj").exists())
        self.assertTrue((self.prod / "01 - Footage/a.mov").exists())
        v = C.verify_plan(self.prod, plan["plan_id"], pol=self.pol)
        self.assertTrue(v["ok"], v["problems"])

    def test_the_cli_runs_the_whole_cycle(self):
        out = subprocess.run([sys.executable, str(SKILL / "scripts/cleanup.py"), "space", "--project", str(self.prod)],
                             capture_output=True, text=True, env={**os.environ,
                                                                  "FILM_EDITOR_STORAGE_POLICY": str(self.write_policy())})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("protected-original", out.stdout)
        with mock.patch.object(S, "load_policy", return_value=self.pol), mock.patch("sys.stdout"):
            self.assertEqual(C.main(["closeout", "--project", str(self.prod), "--profile", "full"]), 0)
        plan = json.loads(next((self.prod / C.CLEANUP_DIR).glob("*/plan.json")).read_text())
        with mock.patch.object(S, "load_policy", return_value=self.pol), mock.patch("sys.stdout"), \
                mock.patch("sys.stderr"):
            self.assertEqual(C.main(["apply", "--project", str(self.prod), "--plan", plan["plan_id"],
                                     "--confirm", "nope", "--quarantine", str(self.quarantine)]), 2)
            self.assertEqual(C.main(["apply", "--project", str(self.prod), "--plan", plan["plan_id"],
                                     "--confirm", plan["token"], "--quarantine", str(self.quarantine)]), 0)
            self.assertEqual(C.main(["verify", "--project", str(self.prod), "--plan", plan["plan_id"]]), 0)
            self.assertEqual(C.main(["list", "--project", str(self.prod)]), 0)

    def write_policy(self):
        p = self.tmp / "policy.json"
        p.write_text(json.dumps({"production_roots": [str(self.roots)]}))
        return p


def enrich_delivery(prod):
    """A full delivery package: YouTube export (byte-identical to the master), Instagram export, approved cover and
    thumbnail with an option and an editable source, credits, a music licence and an approved extra."""
    ex = prod / "exports"
    master = ex / "Trip_YT_fine_v04_20261120.mp4"
    (ex / "final").mkdir(parents=True, exist_ok=True)
    shutil.copy2(master, ex / "final" / "Trip YT.mp4")
    media(ex / "final" / "Trip Reel.mp4", variant=1)
    media(ex / "final" / "Trip trailer.mp4", variant=2)
    media(ex / "thumbnails" / "Option B.jpg", kind="image", variant=1)
    media(ex / "thumbnails" / "Reel Cover.jpg", kind="image", variant=2)
    blob(ex / "thumbnails" / "source" / "cover.psd", size=5000)
    (ex / "publication" / "credits.md").write_text("Music: Song by Artist, licensed (see rights/).\n")
    blob(prod / "rights" / "music-license.pdf", size=1200)
    jwrite(ex / "delivery.json", {
        "schema": 1, "kind": "film-editor/delivery-package", "production": "Trip",
        "master": "exports/Trip_YT_fine_v04_20261120.mp4",
        "exports": [{"platform": "youtube", "file": "exports/final/Trip YT.mp4",
                     "qa": "exports/qa/Trip_YT_fine_v04_20261120.qa.json"},
                    {"platform": "instagram", "file": "exports/final/Trip Reel.mp4"}],
        "youtube_thumbnail": {"file": "exports/thumbnails/Cover A.jpg",
                              "options": ["exports/thumbnails/Cover A.jpg", "exports/thumbnails/Option B.jpg"],
                              "sources": "exports/thumbnails/source"},
        "reel_cover": {"file": "exports/thumbnails/Reel Cover.jpg"},
        "metadata": {"title": "exports/publication/title.txt", "credits": "exports/publication/credits.md"},
        "rights": ["rights/music-license.pdf"], "extras": ["exports/final/Trip trailer.mp4"],
        "premiere_project": "Trip.prproj"})


class FinalProducts(Base):
    KEPT = ("exports/Trip_YT_fine_v04_20261120.mp4", "exports/final/Trip YT.mp4", "exports/final/Trip Reel.mp4",
            "exports/final/Trip trailer.mp4", "exports/thumbnails/Cover A.jpg", "exports/thumbnails/Reel Cover.jpg",
            "exports/publication/credits.md", "exports/publication/title.txt", "rights/music-license.pdf",
            "exports/delivery.json", "01 - Footage/a.mov", "01 - Footage/b.mov", "02 - Photography/IMG_0001.jpg",
            "02 - Photography/IMG_0002.heic", "downloads/takeout-001.zip", "editing/build_v02/IMG_9999.heic",
            "exports/old_cut.mp4", "exports/Trip_v01_draft.mp4", ".film-editor/versions.json")

    def setUp(self):
        super().setUp()
        self.approve_lifecycle()
        enrich_delivery(self.prod)

    def test_default_profile_is_final_products(self):
        self.assertEqual(C.DEFAULT_PROFILE, "final-products")
        before = tree_hash(self.prod)
        plan = self.plan("closeout")
        self.assertEqual(tree_hash(self.prod), before)
        self.assertEqual(plan["profile"], "final-products")
        got = self.candidates(plan)
        for gone in ("Trip.prproj", "Adobe Premiere Pro Auto-Save/Trip-2026-11-02.prproj",
                     "graphics/title_v04/title_v04.mov", "editing/build_v04/TRIP YT fine v04.xml",
                     "exports/thumbnails/Option B.jpg"):
            self.assertIn(gone, got)
        self.assertNotIn("exports/thumbnails/source/cover.psd", got)        # in a folder named source: kept
        self.assertTrue(VersionCleanup.APPROVE <= got)
        for kept in self.KEPT:                                  # finals, covers, extras, provenance, originals, unknown
            self.assertNotIn(kept, got)
        kept = {k["path"]: k for k in plan["final_products"]["kept"]}
        self.assertEqual(kept["exports/final/Trip Reel.mp4"]["kind"], "film")
        self.assertEqual(kept["rights/music-license.pdf"]["kind"], "provenance")
        self.assertEqual(kept["exports/final/Trip trailer.mp4"]["kind"], "extra")
        self.assertTrue(plan["requires_second_confirmation"])
        summary = (self.prod / C.CLEANUP_DIR / plan["plan_id"] / "summary.md").read_text()
        self.assertIn("this ends timeline re-editing", summary)
        self.assertIn("--remove-editable-project", summary)
        self.assertIn("not archived yet", summary)
        with mock.patch.object(S, "load_policy", return_value=self.pol), mock.patch("sys.stdout"):
            self.assertEqual(C.main(["closeout", "--project", str(self.prod), "--json"]), 0)
        newest = sorted((self.prod / C.CLEANUP_DIR).glob("*/plan.json"))
        self.assertEqual({json.loads(p.read_text())["profile"] for p in newest}, {"final-products"})

    def test_apply_without_the_editability_confirmation_moves_nothing(self):
        plan = self.plan("closeout")
        before = tree_hash(self.prod)
        with self.assertRaisesRegex(C.Refused, "--remove-editable-project"):
            self.apply(plan)
        self.assertEqual(tree_hash(self.prod), before)
        self.assertEqual(list(self.quarantine.iterdir()), [])
        r = self.apply(plan, remove_editable_project=True)
        self.assertEqual(r["status"], "applied")
        self.assertFalse((self.prod / "Trip.prproj").exists())
        for kept in self.KEPT:
            self.assertTrue((self.prod / kept).exists(), kept)
        v = C.verify_plan(self.prod, plan["plan_id"], pol=self.pol)
        self.assertTrue(v["ok"], v["problems"])

    def test_originals_with_only_photos_evidence_stay(self):
        ev = {"verified_at": "2026-12-01T00:00:00+00:00", "sha256": sha(self.prod / "02 - Photography/IMG_0001.jpg"),
              "checked": "full"}
        with mock.patch.object(C.PV, "evidence_map", return_value={"02 - Photography/IMG_0001.jpg": ev}), \
                mock.patch.object(C.PV, "photos_evidence", return_value=ev):
            plan = self.plan("closeout")
        self.assertNotIn("02 - Photography/IMG_0001.jpg", self.candidates(plan))
        self.assertEqual(plan["photos_evidence"]["count"], 1)
        self.assertEqual(plan["final_products"]["preserved_originals"]["count"], 0)

    def test_a_second_independent_copy_is_rehashed_at_apply(self):
        copy = self.outside / "copies" / "a.mov"
        copy.parent.mkdir(parents=True)
        shutil.copy2(self.prod / "01 - Footage/a.mov", copy)
        with self.assertRaisesRegex(C.Refused, "same volume"):
            C.record_copy(self.prod, "01 - Footage/a.mov", copy, pol=self.pol)
        other = lambda p: 999 if str(p).startswith(str(self.outside)) else os.stat(p).st_dev  # noqa: E731
        with mock.patch.object(C, "device_of", other):
            C.record_copy(self.prod, "01 - Footage/a.mov", copy, by="director", pol=self.pol)
            with self.assertRaisesRegex(C.Refused, "inside the production"):
                C.record_copy(self.prod, "01 - Footage/a.mov", self.prod / "01 - Footage/b.mov", pol=self.pol)
            plan = self.plan("closeout")
            cand = {c["path"]: c for c in plan["candidates"]}
            self.assertEqual(cand["01 - Footage/a.mov"]["preserved_by"]["evidence"], C.SECOND_COPY)
            self.assertNotIn("01 - Footage/b.mov", cand)                          # no evidence: stays
            copy.write_bytes(b"z" * copy.stat().st_size)                          # the copy goes bad
            with self.assertRaisesRegex(C.Refused, "protected-original"):
                self.apply(plan, remove_editable_project=True)
        self.assertTrue((self.prod / "01 - Footage/a.mov").exists())

    def test_second_copy_independence_is_rechecked_at_plan_and_apply(self):
        copy = self.outside / "copies" / "a.mov"
        copy.parent.mkdir(parents=True)
        shutil.copy2(self.prod / "01 - Footage/a.mov", copy)
        other = lambda p: 999 if str(p).startswith(str(self.outside)) else os.stat(p).st_dev  # noqa: E731
        with mock.patch.object(C, "device_of", other):
            C.record_copy(self.prod, "01 - Footage/a.mov", copy, pol=self.pol)
        self.assertNotIn("01 - Footage/a.mov", self.candidates(self.plan("closeout")))   # same volume now
        with mock.patch.object(C, "device_of", other):
            plan = self.plan("closeout")
        self.assertIn("01 - Footage/a.mov", self.candidates(plan))
        with self.assertRaisesRegex(C.Refused, "protected-original"):
            self.apply(plan, remove_editable_project=True)
        self.assertTrue((self.prod / "01 - Footage/a.mov").is_file())

    def test_a_same_volume_products_folder_does_not_preserve_an_original(self):
        d = json.loads((self.prod / "exports/delivery.json").read_text())
        d["extras"].append("01 - Footage/a.mov")
        jwrite(self.prod / "exports/delivery.json", d)
        films = self.tmp / "Films"
        films.mkdir()
        C.archive_products(self.prod, to=films, pol=self.pol, apply=True)
        self.apply(self.plan("closeout"), remove_editable_project=True)
        doc = dict(L.load(self.prod), archive_kind="final-products", products_folder=str(films / "Trip"))
        rep = L.verify_final_products(self.prod, doc, self.pol)
        self.assertNotIn("01 - Footage/a.mov", rep["files"])
        self.assertIn("01 - Footage/a.mov", rep["not_covered"])
        other = lambda p: 999 if str(p).startswith(str(films)) else os.stat(p).st_dev  # noqa: E731
        with mock.patch.object(C, "device_of", other):                          # on another volume: it counts
            rep = L.verify_final_products(self.prod, doc, self.pol)
        self.assertEqual(rep["files"]["01 - Footage/a.mov"]["kind"], "archived")

    def test_a_nested_collection_keeps_its_folders_and_the_result_reports_verified(self):
        dest = self.tmp / "Library"
        dest.mkdir()
        r = C.archive_products(self.prod, to=dest, collection="01 - Film Library/Travel", pol=self.pol, apply=True)
        self.assertTrue((dest / "01 - Film Library" / "Travel" / "Trip" / ".provenance" / "manifest.json").is_file())
        self.assertFalse((dest / "01 - Film Library Travel").exists())         # not flattened into one name
        self.assertTrue(r["verified"])                                          # the manifest says verified
        self.assertEqual(C.safe_collection("../a//b:c/."), "a/b c")

    def test_appledouble_files_are_not_premiere_projects(self):
        root = self.tmp / "exfat-like"
        (root / "sub").mkdir(parents=True)
        for rel in ("._Film.prproj", "sub/._Old.prproj"):          # macOS companions: name and AppleDouble magic
            (root / rel).write_bytes(b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X        ")
        (root / "._Odd.prproj").write_bytes(b"not AppleDouble")   # a ._ name alone proves nothing: still a project
        files = ["Film.prproj", "._Film.prproj", "sub/._Old.prproj", "._Odd.prproj"]
        projects, main, _, _ = C.project_classes(files, root)
        self.assertEqual(projects, ["._Odd.prproj", "Film.prproj"])
        self.assertEqual(main, ["._Odd.prproj", "Film.prproj"])

    def test_local_final_products_archive_layout(self):
        dest = self.tmp / "Films"
        dest.mkdir()
        before = tree_hash(self.prod)
        dry = C.archive_products(self.prod, to=dest, pol=self.pol)
        self.assertEqual(dry["status"], "planned")
        self.assertEqual(list(dest.iterdir()), [])
        r = C.archive_products(self.prod, to=dest, pol=self.pol, apply=True)
        self.assertEqual(r["status"], "archived")
        record = self.prod / C.PRODUCTS_RECORD
        saved = record.read_bytes()
        record.unlink()
        self.assertEqual(tree_hash(self.prod), before)                       # the production only gains the record
        record.write_bytes(saved)
        film = dest / "Trip"
        top = sorted(p.name for p in film.iterdir())
        self.assertEqual(top, [".provenance", "Cover A.jpg", "Reel Cover.jpg", "Trip Reel.mp4", "Trip trailer.mp4",
                               "Trip_YT_fine_v04_20261120.mp4"])                # one copy of master == YouTube export
        self.assertFalse(any(p.name == "data" for p in film.rglob("*")))
        self.assertFalse(any(p.suffix in (".prproj", ".psd") for p in film.rglob("*")))
        side = film / ".provenance"
        self.assertTrue((side / "manifest.json").is_file())
        self.assertTrue((side / "records/rights/music-license.pdf").is_file())
        self.assertTrue((side / "records/exports/publication/credits.md").is_file())
        doc = json.loads((side / "manifest.json").read_text())
        self.assertEqual(doc["status"], "verified")
        self.assertNotIn("history", doc)
        master = next(e for e in doc["entries"] if e["path"] == "Trip_YT_fine_v04_20261120.mp4")
        self.assertEqual(set(master["roles"]), {"master", "youtube export"})
        self.assertEqual(len(doc["duplicates_collapsed"]), 1)
        self.assertEqual(V.verify_products(film)["status"], "verified")
        self.assertEqual(C.archive_products(self.prod, to=dest, pol=self.pol, apply=True)["status"], "archived")
        (film / "Trip Reel.mp4").write_bytes(b"x" * (film / "Trip Reel.mp4").stat().st_size)
        with self.assertRaisesRegex(V.VaultError, "integrity"):
            V.verify_products(film)
        with self.assertRaisesRegex(C.Refused, "inside the production"):
            C.archive_products(self.prod, to=self.prod / "exports", pol=self.pol, apply=True)
        plan = self.plan("closeout")
        self.assertTrue(plan["final_products"]["archive"]["archived"])

    def test_without_a_delivery_package_final_products_is_blocked(self):
        (self.prod / "exports/delivery.json").unlink()
        plan = self.plan("closeout")
        self.assertTrue(any("delivery package" in b for b in plan["blockers"]))


class FinalProductsSetup(Base):
    """An approved production with a full delivery package and a local final-products archive."""
    UNKNOWN = ["exports/old_cut.mp4", "exports/Trip_v01_draft.mp4", "exports/thumbnails/source",
               "editing/linked", "editing/build_v02/linked-folder"]          # unknown files and outside links

    def setUp(self):
        super().setUp()
        self.approve_lifecycle()
        enrich_delivery(self.prod)
        self.films = self.tmp / "Films"
        self.films.mkdir()
        C.archive_products(self.prod, to=self.films, pol=self.pol, apply=True)
        self.film = self.films / "Trip"
        self.other_dev = lambda p: 999 if str(p).startswith(str(self.outside)) else os.stat(p).st_dev  # noqa: E731

    def local_cleanup(self):
        return L.transition(self.prod, "local-cleanup", "test agent", self.pol, products_folder=str(self.film))

    def closeout(self):
        plan = self.plan("closeout")
        self.apply(plan, remove_editable_project=True)
        return plan

    def preserve_originals(self):
        classes = C.Context(self.prod, self.pol, "closeout", "final-products", {4}, set(), None, L.load(self.prod),
                            C.load_versions(self.prod)).classify_all()
        for rel, c in classes.items():
            if c["class"] == C.ORIGINAL and not rel.startswith("exports/thumbnails/source"):
                copy = self.outside / "copies" / rel
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(self.prod / rel, copy)
                C.record_copy(self.prod, rel, copy, pol=self.pol)


class FinalProductsLifecycle(FinalProductsSetup):
    """Local cleanup and Archived accept a verified final-products archive instead of a full envelope."""

    def test_needs_the_applied_closeout_and_verified_originals(self):
        with self.assertRaisesRegex(L.Refused, "no final-products closeout was applied"):
            self.local_cleanup()
        L.record_exception(self.prod, self.pol, "unknown, kept for review", "director", self.UNKNOWN)
        self.closeout()
        with self.assertRaisesRegex(L.Refused, "original without verified preservation"):
            self.local_cleanup()
        ev = {"verified_at": "2026-12-01T00:00:00+00:00", "sha256": "0" * 64, "checked": "full"}
        with mock.patch.object(C.PV, "evidence_map", return_value={"01 - Footage/a.mov": ev}):
            with self.assertRaisesRegex(L.Refused, "Apple Photos evidence alone is not enough"):
                self.local_cleanup()
        self.assertEqual(L.load(self.prod)["state"], "approved")

    def test_local_cleanup_and_archived_with_a_local_final_products_folder(self):
        L.record_exception(self.prod, self.pol, "unknown, kept for review", "director", self.UNKNOWN)
        plan = self.closeout()
        with mock.patch.object(C, "device_of", self.other_dev):
            self.preserve_originals()
            kept = self.keep_uncovered({"products_folder": str(self.film)})
            self.assertIn("graphics/title_v02/shared_v02.mov", kept)          # used by another production
            doc, _ = self.local_cleanup()
        self.assertEqual(doc["archive_kind"], "final-products")
        ev = doc["history"][-1]["evidence"]
        self.assertEqual(ev["archive_kind"], "final-products")
        self.assertEqual(ev["closeout_plan"], plan["plan_id"])
        self.assertGreater(ev["local_matched"], 0)
        self.assertGreater(ev["local_preserved"], 0)
        self.assertEqual(ev["local_by_plan"], 0)                             # what the closeout moved is gone
        rec = self.film / ".provenance" / "lifecycle.json"
        self.assertEqual(json.loads(rec.read_text())["state"], "local-cleanup")
        self.assertEqual(V.verify_products(self.film)["status"], "verified")   # the record does not break it
        with self.assertRaisesRegex(L.Refused, "local cleanup is not complete"), \
                mock.patch.object(C, "device_of", self.other_dev):
            L.transition(self.prod, "archived", "test agent", self.pol)
        keep = {self.prod / k for k in kept} | {self.prod / ".film-editor"}
        for fp in sorted(self.prod.rglob("*"), reverse=True):          # the director removes the rest
            if fp.is_symlink() or fp.is_file():
                if fp != self.prod / L.STATE_FILE and not any(fp == k or k in fp.parents for k in keep):
                    fp.unlink()
        with mock.patch.object(C, "device_of", self.other_dev):
            doc, _ = L.transition(self.prod, "archived", "test agent", self.pol)
        self.assertEqual(doc["state"], "archived")
        self.assertEqual(json.loads(rec.read_text())["state"], "archived")
        V.verify_products(self.film)

    def test_reclaim_needs_local_cleanup(self):
        with self.assertRaisesRegex(C.Refused, "Approved"):
            C.make_reclaim_plan(self.prod, products_folder=self.film, pol=self.pol)
        self.assertFalse((self.prod / C.CLEANUP_DIR).exists())

    def test_a_damaged_final_products_archive_refuses(self):
        L.record_exception(self.prod, self.pol, "unknown", "director", self.UNKNOWN)
        self.closeout()
        (self.film / "Trip Reel.mp4").write_bytes(b"x")
        with self.assertRaisesRegex(L.Refused, "final-products archive not verified"):
            self.local_cleanup()


class FinalProductsReclaim(FinalProductsSetup):
    """cleanup.py reclaim: from Local cleanup to Archived without removing anything by hand."""

    def setUp(self):
        super().setUp()
        for rel in self.UNKNOWN[:2] + self.UNKNOWN[3:]:          # a production without unknown files or outside links
            (self.prod / rel).unlink() if (self.prod / rel).is_symlink() or (self.prod / rel).is_file() \
                else shutil.rmtree(self.prod / rel)
        self.closeout()
        with mock.patch.object(C, "device_of", self.other_dev):
            self.preserve_originals()
            src = "exports/thumbnails/source/cover.psd"
            copy = self.outside / "copies" / src
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self.prod / src, copy)
            C.record_copy(self.prod, src, copy, pol=self.pol)
            self.kept = self.keep_uncovered({"products_folder": str(self.film)})
            self.local_cleanup()

    def reclaim(self):
        plan, d = C.make_reclaim_plan(self.prod, products_folder=self.film, pol=self.pol)
        return plan

    def test_reclaim_then_archived_with_no_manual_removal(self):
        with mock.patch.object(C, "device_of", self.other_dev):
            with self.assertRaisesRegex(C.Refused, "another final-products archive"):
                C.make_reclaim_plan(self.prod, products_folder=self.tmp, pol=self.pol)   # not the recorded archive
            before = tree_hash(self.prod)
            plan = self.reclaim()
            self.assertEqual(tree_hash(self.prod), before)                    # planning moved nothing
            self.assertEqual(plan["blockers"], [])
            cats = {c["category"] for c in plan["candidates"]}
            self.assertEqual(cats, {"archived-identical", "preserved-original"})
            for stays in self.kept + [".film-editor/preservation.json", ".film-editor/versions.json"]:
                self.assertNotIn(stays, self.candidates(plan))
            summary = (self.prod / C.CLEANUP_DIR / plan["plan_id"] / "summary.md").read_text()
            self.assertIn(plan["token"], summary)
            with self.assertRaisesRegex(C.Refused, "token"):
                C.apply_plan(self.prod, plan["plan_id"], "nope", pol=self.pol, quarantine=self.quarantine)
            r = self.apply(plan)
            self.assertEqual(r["status"], "applied")
            left, kept = L.remaining_local(self.prod, L.load(self.prod))
            self.assertEqual(left, [])
            self.assertTrue((self.prod / "graphics/title_v02/shared_v02.mov").is_file())
            v = C.verify_plan(self.prod, plan["plan_id"], pol=self.pol)
            self.assertTrue(v["ok"], v["problems"])
            self.assertEqual(v["remaining_local"], 0)
            doc, _ = L.transition(self.prod, "archived", "test agent", self.pol)
        self.assertEqual(doc["state"], "archived")
        self.assertEqual(json.loads((self.film / ".provenance/lifecycle.json").read_text())["state"], "archived")
        r = C.recover(self.prod, plan["plan_id"], ["01 - Footage/a.mov"], pol=self.pol)
        self.assertEqual(r["recovered"], ["01 - Footage/a.mov"])

    def test_new_files_and_records_stay_and_shared_media_is_rechecked(self):
        blob(self.prod / "notes" / "diary.txt", text="private diary ", size=500)    # written after Local cleanup
        with mock.patch.object(C, "device_of", self.other_dev):
            plan = self.reclaim()
            got = self.candidates(plan)
            self.assertNotIn("notes/diary.txt", got)
            self.assertNotIn(".film-editor/preservation.json", got)
            self.assertTrue(any("notes/diary.txt" in b for b in plan["blockers"]))
            (self.prod / "notes/diary.txt").unlink()
            plan = self.reclaim()
            self.assertIn("01 - Footage/a.mov", self.candidates(plan))
            prproj(self.roots / "Later" / "Later.prproj", {"LATER v01": [self.prod / "01 - Footage/a.mov"]})
            with self.assertRaisesRegex(C.Refused, "01 - Footage/a.mov: no longer covered"):
                self.apply(plan)                                               # apply re-scans other productions
            self.assertTrue((self.prod / "01 - Footage/a.mov").is_file())
            self.assertNotIn("01 - Footage/a.mov", self.candidates(self.reclaim()))

    def test_apply_checks_the_archive_manifest_sha(self):
        with mock.patch.object(C, "device_of", self.other_dev):
            plan = self.reclaim()
            m = self.film / ".provenance" / "manifest.json"
            m.write_text(json.dumps(json.loads(m.read_text()), indent=4))     # same content, other bytes
            with self.assertRaisesRegex(C.Refused, "archive changed"):
                self.apply(plan)
        self.assertTrue((self.prod / "exports/final/Trip trailer.mp4").is_file())

    def test_apply_refuses_a_candidate_reached_through_a_new_symlink(self):
        with mock.patch.object(C, "device_of", self.other_dev):
            plan = self.reclaim()
            self.assertIn("exports/final/Trip trailer.mp4", self.candidates(plan))
            (self.prod / "exports/final").rename(self.prod / "exports/final-real")
            (self.prod / "exports/final").symlink_to(self.prod / "exports/final-real")
            with self.assertRaisesRegex(C.Refused, "symlink"):
                self.apply(plan)
        self.assertTrue((self.prod / "exports/final-real/Trip trailer.mp4").is_file())

    def test_a_damaged_archive_copy_keeps_that_file(self):
        with mock.patch.object(C, "device_of", self.other_dev):
            plan = self.reclaim()
            reel = self.film / "Trip Reel.mp4"
            reel.write_bytes(b"x" * reel.stat().st_size)                      # same size, other bytes
            r = self.apply(plan)
        self.assertEqual(r["status"], "applied, some files kept")
        self.assertEqual([x.split(":")[0] for x in r["refused"]], ["exports/final/Trip Reel.mp4"])
        self.assertTrue((self.prod / "exports/final/Trip Reel.mp4").is_file())
        self.assertFalse((self.prod / "exports/final/Trip trailer.mp4").exists())
        with self.assertRaisesRegex(L.Refused, "not verified|integrity"):
            L.transition(self.prod, "archived", "test agent", self.pol)


class AdobeDerived(Base):
    """Adobe-generated assets carry <output>.splice87.json (kind splice87/derived-asset)."""

    def setUp(self):
        super().setUp()
        ae = self.prod / "graphics" / "ae"
        blob(ae / "title.aep", size=4000)
        blob(ae / "plate.png", size=3000)                                    # an intermediate input
        blob(ae / "title_v04.mov", size=5000)
        blob(ae / "title_v02.mov", size=5000)
        blob(ae / "old.psd", size=4000)
        blob(ae / "plate.psd", size=3000)
        blob(self.prod / "graphics" / "family_photo.jpg", size=3000)           # an original, no metadata
        jwrite(ae / "plate.png.splice87.json", {"kind": "splice87/derived-asset", "version": "v04", "app": "photoshop",
                                               "editable_sources": ["graphics/ae/plate.psd"],
                                               "outputs": ["graphics/ae/plate.png"], "generator": "test"})
        for v, out, src in (("v04", "title_v04.mov", "title.aep"), ("v02", "title_v02.mov", "old.psd")):
            jwrite(ae / f"{out}.splice87.json", {
                "kind": "splice87/derived-asset", "version": v, "app": "after-effects",
                "editable_sources": [f"graphics/ae/{src}", "graphics/family_photo.jpg", "/etc/hosts"],
                "inputs": ["graphics/ae/plate.png", "01 - Footage/a.mov", "graphics/family_photo.jpg"],
                "outputs": [f"graphics/ae/{out}"], "generator": "test"})

    def test_version_cleanup_and_final_cut_keep_editable_sources(self):
        got = self.candidates(self.plan())
        self.assertIn("graphics/ae/title_v02.mov", got)                      # superseded output
        for kept in ("graphics/ae/title_v04.mov", "graphics/ae/title.aep", "graphics/ae/old.psd",
                     "graphics/ae/plate.png"):
            self.assertNotIn(kept, got)
        self.approve_lifecycle()
        got = self.candidates(self.plan("closeout", profile="final-cut"))
        for kept in ("graphics/ae/title.aep", "graphics/ae/old.psd", "graphics/ae/plate.png", "01 - Footage/a.mov"):
            self.assertNotIn(kept, got)

    def test_final_products_removes_them_only_with_the_confirmation(self):
        self.approve_lifecycle()
        plan = self.plan("closeout")
        cand = {c["path"]: c for c in plan["candidates"]}
        for gone in ("graphics/ae/title.aep", "graphics/ae/old.psd", "graphics/ae/plate.png"):
            self.assertEqual(cand[gone]["category"], "editable-project")
        self.assertNotIn("01 - Footage/a.mov", cand)                          # an original input stays
        self.assertNotIn("graphics/family_photo.jpg", cand)                   # a sidecar never makes it editable
        self.assertFalse(any("hosts" in k for k in cand))
        self.assertTrue(plan["requires_second_confirmation"])
        with self.assertRaisesRegex(C.Refused, "--remove-editable-project"):
            self.apply(plan)
        self.assertTrue((self.prod / "graphics/ae/title.aep").exists())


class Vaulted(Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(V.os.path, "ismount", return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.volume = self.tmp / "volume"
        self.volume.mkdir()
        self.identity = {"mount_point": str(self.volume), "volume_uuid": "synthetic-volume"}
        self.inspector = lambda path: dict(self.identity)
        self.vcfg = self.tmp / "config" / "vault.json"
        self.vault = V.Vault(self.vcfg, inspector=self.inspector)
        self.vault.register(self.volume)
        self.approve_lifecycle(archive="Productions/Trip")
        with mock.patch.object(V, "lifecycle_gate", return_value=None):
            self.vault.archive(self.prod, "Productions/Trip",
                               exclude=["editing/linked/outside_v02.mov", "editing/build_v02/linked-folder"])
        self.data = self.volume / "Productions/Trip/data"

    def plan_v(self, profile="final-cut"):
        return self.plan("closeout", profile=profile, vault_config=self.vcfg, inspector=self.inspector)

    def apply_v(self, plan):
        return self.apply(plan, vault_config=self.vcfg, inspector=self.inspector)

    def test_verified_archive_is_recorded_and_rechecked(self):
        plan = self.plan_v()
        self.assertEqual(plan["vault"]["status"], "verified")
        self.assertTrue(plan["vault"]["used"])
        r = self.apply_v(plan)
        self.assertEqual(r["status"], "applied")
        self.assertTrue(C.verify_plan(self.prod, plan["plan_id"], pol=self.pol, vault_config=self.vcfg,
                                      inspector=self.inspector)["ok"])

    def test_checksum_mismatch_on_the_archive_refuses(self):
        plan = self.plan_v()
        (self.data / "01 - Footage/a.mov").write_bytes(b"x" * 8192)            # same size, other bytes
        with self.assertRaisesRegex(C.Refused, "no longer verifies"):
            self.apply_v(plan)
        self.assertTrue((self.prod / "audio/stem_v03.wav").exists())

    def test_missing_archive_copy_refuses(self):
        plan = self.plan_v()
        (self.data / "02 - Photography/IMG_0001.jpg").unlink()
        with self.assertRaisesRegex(C.Refused, "no longer verifies"):
            self.apply_v(plan)
        self.assertTrue((self.prod / "audio/stem_v03.wav").exists())

    def test_unverifiable_archive_is_an_uncertainty_not_a_dependency(self):
        (self.data / "01 - Footage/b.mov").write_bytes(b"y" * 8192)
        plan = self.plan_v()
        self.assertFalse(plan["vault"]["used"])
        self.assertTrue(any("vault" in u for u in plan["uncertainties"]))
        self.assertEqual(self.apply_v(plan)["status"], "applied")
        self.assertTrue((self.prod / "01 - Footage/b.mov").exists())         # originals never removed


class VaultedFinalProducts(Vaulted):
    def test_originals_with_a_verified_vault_copy_are_proposed_and_rechecked(self):
        plan = self.plan_v("final-products")
        cand = {c["path"]: c for c in plan["candidates"]}
        for orig in ("01 - Footage/a.mov", "02 - Photography/IMG_0002.heic", "downloads/takeout-001.zip"):
            self.assertEqual(cand[orig]["category"], "preserved-original")
            self.assertEqual(cand[orig]["preserved_by"]["evidence"], C.VAULT_COPY)
        self.assertNotIn("exports/old_cut.mp4", cand)                            # unknown stays
        self.assertNotIn("exports/Trip_YT_fine_v04_20261120.mp4", cand)
        (self.data / "01 - Footage/a.mov").write_bytes(b"x" * 8192)            # vault copy no longer matches
        with self.assertRaisesRegex(C.Refused, "no longer verifies"):
            self.apply_v_flag(plan)
        self.assertTrue((self.prod / "01 - Footage/a.mov").exists())

    def test_apply_with_a_verified_vault_copy(self):
        plan = self.plan_v("final-products")
        r = self.apply_v_flag(plan)
        self.assertEqual(r["status"], "applied")
        self.assertFalse((self.prod / "01 - Footage/a.mov").exists())
        self.assertTrue((self.prod / "exports/Trip_YT_fine_v04_20261120.mp4").exists())

    def apply_v_flag(self, plan):
        return self.apply(plan, vault_config=self.vcfg, inspector=self.inspector, remove_editable_project=True)

    def test_vault_final_products_archive_and_read_only_migration_proposal(self):
        before = tree_hash(self.volume)
        prop = C.migration_proposal(archive="Productions/Trip", vault_config=self.vcfg, inspector=self.inspector)
        self.assertEqual(tree_hash(self.volume), before)                      # read-only
        self.assertTrue(prop["read_only"])
        self.assertEqual(prop["proposed_destination"], "Films/Trip")
        self.assertIn("Trip_YT_fine_v04_20261120.mp4", {e["path"] for e in prop["layout"]})
        self.assertGreater(prop["not_in_final_products"]["editable project"]["files"], 0)
        envelope = self.volume / "Productions/Trip"
        self.assertEqual(C.migration_proposal(envelope=envelope)["layout"], prop["layout"])
        self.assertEqual(tree_hash(self.volume), before)
        r = C.archive_products(self.prod, vault=True, pol=self.pol, vault_config=self.vcfg, inspector=self.inspector,
                               apply=True)
        self.assertEqual(r["status"], "archived")
        film = self.volume / "Films" / "Trip"
        self.assertTrue((film / "Trip_YT_fine_v04_20261120.mp4").is_file())
        self.assertFalse((film / "data").exists())
        self.assertTrue((film / ".provenance/manifest.json").is_file())
        self.assertEqual(self.vault.verify_products("Films/Trip")["status"], "verified")
        self.assertTrue((envelope / "manifest.json").is_file())               # the old envelope is untouched
        self.vault.verify("Productions/Trip")

    def test_a_film_inside_a_channel_folder_is_copied_but_never_cleaned(self):
        film = self.roots / "Channel" / "Film 01"
        film.parent.mkdir()
        self.prod.rename(film)
        go = lambda **kw: C.archive_products(film, pol=self.pol, vault_config=self.vcfg,  # noqa: E731
                                             inspector=self.inspector, apply=True, **kw)
        self.assertEqual(go(vault=True)["status"], "archived")
        (self.tmp / "local").mkdir()
        for refused in (lambda: go(to=self.tmp / "local"), lambda: C.make_plan(film, "closeout", pol=self.pol)):
            with self.assertRaisesRegex(C.Refused, "is not a production folder"):
                refused()
        (film.parent / "Main.prproj").write_text("x")           # the channel is a production itself: it answers
        with self.assertRaisesRegex(C.Refused, "is not a production folder"):
            go(vault=True)


class VaultedFinalProductsLifecycle(Vaulted):
    def test_local_cleanup_with_a_vault_final_products_archive(self):
        C.archive_products(self.prod, vault=True, pol=self.pol, vault_config=self.vcfg, inspector=self.inspector,
                           apply=True)
        L.record_exception(self.prod, self.pol, "unknown", "director", ["exports/old_cut.mp4", "exports/Trip_v01_draft.mp4",
                                                                  "editing/linked", "editing/build_v02/linked-folder"])
        plan = self.plan_v("final-products")
        self.apply(plan, vault_config=self.vcfg, inspector=self.inspector, remove_editable_project=True)
        self.keep_uncovered({"products_archive": "Films/Trip"}, self.vcfg, self.inspector)
        doc, _ = L.transition(self.prod, "local-cleanup", "test agent", self.pol, products_archive="Films/Trip",
                              vault_config=self.vcfg, inspector=self.inspector)
        self.assertEqual(doc["archive_kind"], "final-products")
        self.assertEqual(doc["archive"], "Productions/Trip")                     # the envelope stays recorded
        self.assertTrue((self.volume / "Films/Trip/.provenance/lifecycle.json").is_file())
        self.assertEqual(self.vault.verify_products("Films/Trip")["status"], "verified")


class Protection(Base):
    def test_protected_production_is_refused(self):
        pol = dict(self.pol, protected_productions=["Trip"])
        with self.assertRaisesRegex(C.Refused, "protected"):
            C.make_plan(self.prod, "approve-version", version="v04", pol=pol)

    def test_a_subfolder_is_not_a_production(self):
        with self.assertRaisesRegex(C.Refused, "production"):
            C.make_plan(self.prod / "editing", "approve-version", version="v04", pol=self.pol)

    def test_a_symlinked_production_sharing_media_is_read(self):
        elsewhere = self.tmp / "elsewhere" / "Linked"
        prproj(elsewhere / "Linked.prproj", {"LINKED v01": [self.prod / "audio/stem_v03.wav"]})
        (self.roots / "Linked").symlink_to(elsewhere)
        plan = self.plan()
        self.assertNotIn("audio/stem_v03.wav", self.candidates(plan))

    def test_unreadable_project_blocks_apply(self):
        (self.prod / "Broken.prproj").write_bytes(b"\x1f\x8bnot really gzip")
        plan = self.plan()
        self.assertTrue(plan["blockers"])
        with self.assertRaisesRegex(C.Refused, "blockers"):
            self.apply(plan)


if __name__ == "__main__":
    ENV.apply()
    unittest.main()
