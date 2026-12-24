#!/usr/bin/env python3
"""Execution-reliability tests: cleanup order, build journal and resume-by-reconcile, import batching, lease
safety and surgical updates, all against the fake MCP server (tests/fake_premiere_mcp.py). No Premiere.

    python3 tests/test_build_resume.py
"""
import argparse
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
sys.path.insert(0, str(Path(__file__).resolve().parent))
import native_build as nb  # noqa: E402
import session  # noqa: E402
import storage as S  # noqa: E402
from fe_testkit import ModuleEnv  # noqa: E402

ENV = ModuleEnv.temp_home(FILM_EDITOR_STORAGE_POLICY=os.environ.get("FILM_EDITOR_STORAGE_POLICY") or str(
    Path(__file__).resolve().parent / "fixtures" / "storage-policy-tests.json"))
ENV.install(globals())

SCRIPT = SKILL / "scripts" / "native_build.py"
FAKE = SKILL / "tests" / "fake_premiere_mcp.py"


def _png():
    import struct
    import zlib

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    raw = zlib.compress(b"\x00\x80\x80\x80")
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", raw) + chunk(b"IEND", b""))


def _png_other():
    import struct
    import zlib
    body = b"Comment\x00another file, another size"
    text = struct.pack(">I", len(body)) + b"tEXt" + body + struct.pack(">I", zlib.crc32(b"tEXt" + body))
    return PNG[:-12] + text + PNG[-12:]


PNG = _png()                         # a real 1x1 picture: source files are preflighted before assembly
DEAD_PID = 2 ** 22 + 12345          # beyond pid_max on macOS and Linux: no such process


def report(out):
    """The JSON build report that native_build prints after its plan summary line."""
    return json.loads(out[out.index("\n{\n") + 1:])


def holder(pid, started=None):
    return {"harness": "claude-code", "config_dir": "~/.claude", "pid": pid, "pid_started": started}


class CleanupOrder(unittest.TestCase):
    """Leases are released FIRST, then the project's metadata is removed (`release` needs the metadata)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-cleanup-")).resolve()
        self.home = Path(os.environ["FILM_EDITOR_HOME"])
        self.home.mkdir(parents=True, exist_ok=True)
        self.old = time.time() - 3 * 86400
        self.prod = self.tmp / "scratch" / "Film"
        (self.prod / ".film-editor").mkdir(parents=True)
        (self.prod / "CLAUDE.md").write_text("# test\n")
        (self.prod / "a.json").write_text("{}")
        for f in (self.prod / ".film-editor", self.prod / "CLAUDE.md", self.prod / "a.json", self.prod):
            os.utime(f, (self.old, self.old))
        self.dest = self.tmp / "vault" / "Scratch"
        self.please = self.home / "premiere-lease.json"

    def tearDown(self):
        self.please.unlink(missing_ok=True)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def lease(self, who):
        body = {"holder": who, "project": str(self.prod), "claimed_at": "t", "generation": 4}
        (self.prod / ".film-editor" / "lease.json").write_text(json.dumps(body))
        self.please.write_text(json.dumps(body))
        for f in (self.prod / ".film-editor" / "lease.json",):
            os.utime(f, (self.old, self.old))

    def leases_exist(self):
        return [p.exists() for p in (self.please, self.prod / ".film-editor" / "lease.json")]

    def test_archive_dirs_releases_leases_before_removing_the_folder(self):
        self.lease(holder(DEAD_PID, "x"))
        seen = []
        real = shutil.rmtree

        def spy(path, *a, **k):
            if Path(path) == self.prod:
                seen.append(self.leases_exist())      # what exists the moment the metadata is removed
            return real(path, *a, **k)

        with mock.patch.object(S.shutil, "rmtree", side_effect=spy):
            r = S.archive_dirs([self.prod], self.dest, open_files=lambda p: set())
        self.assertEqual(r[0]["state"], "archived", r)
        self.assertEqual(seen, [[False, False]], "both leases must be gone before the folder is removed")
        self.assertFalse(self.prod.exists())

    def test_a_lease_held_by_another_live_session_blocks_the_cleanup(self):
        sleeper = subprocess.Popen(["sleep", "30"])
        try:
            time.sleep(0.2)
            self.lease(holder(sleeper.pid, (session.proc(sleeper.pid) or (0, None))[1]))
            r = S.archive_dirs([self.prod], self.dest, open_files=lambda p: set())
            self.assertEqual(r[0]["state"], "refused", r)
            self.assertIn("another live session", r[0]["why"])
            self.assertTrue((self.prod / "CLAUDE.md").exists())
            self.assertEqual(self.leases_exist(), [True, True])
            self.assertFalse((self.dest / "Film").exists())
        finally:
            sleeper.kill()
            sleeper.wait()

    def test_release_still_works_when_the_project_markers_are_already_gone(self):
        me = {"pid": os.getpid(), "pid_started": (session.proc(os.getpid()) or (0, None))[1], "harness": "claude-code",
              "config_dir": "~/.claude", "account": "", "harness_overridden": False, "server_pid": None, "thread_id": None}
        self.lease(holder(me["pid"], me["pid_started"]))
        (self.prod / "CLAUDE.md").unlink()                       # what a cleanup leaves behind: no markers
        with mock.patch.object(session, "environment", return_value=me), \
                mock.patch.object(session, "PREMIERE_LEASE", self.please):
            rc = session.cmd_release(argparse.Namespace(harness=None, project=str(self.prod), premiere=False))
        self.assertEqual(rc, 0)
        self.assertEqual(self.leases_exist(), [False, False])
        self.assertTrue((self.prod / "a.json").exists())          # releasing touches nothing else

    def test_release_before_cleanup_does_not_recreate_a_removed_project(self):
        self.please.write_text(json.dumps({"holder": holder(DEAD_PID, "x"), "project": str(self.prod),
                                           "claimed_at": "t", "generation": 1}))
        shutil.rmtree(self.prod)
        out = session.release_before_cleanup(self.prod)
        self.assertEqual(out, [("premiere lease", "stale lease removed")])
        self.assertFalse(self.prod.exists())


class Base(unittest.TestCase):
    """A project, a plan with ids and imports, and the fake server with persistent state (a re-run sees the first run)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-br-")).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        (self.home / "connector.json").write_text(json.dumps({"node": sys.executable, "server": str(FAKE)}))
        self.project = self.tmp / "Film"
        (self.project / ".claude").mkdir(parents=True)
        (self.project / "CLAUDE.md").write_text("# test\n")
        shutil.copy(SKILL / "assets" / "harness" / "claude-settings.json", self.project / ".claude" / "settings.json")
        self.media = self.tmp / "media"
        self.media.mkdir()
        for n in ("g1.png", "g2.png", "g3.png", "g4.png"):
            (self.media / n).write_bytes(PNG)
        self.state, self.leasefile, self.runs = self.tmp / "fake-state.json", self.tmp / "lease.txt", 0
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("FAKE_", "FILM_EDITOR_CONNECTOR_"))}
        self.env.update(FILM_EDITOR_HOME=str(self.home), FAKE_STATE=str(self.state),
                        FAKE_PROJECT_PATH=str(self.project / "Sandbox.prproj"))
        self.plan = self.write_plan("plan.json")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def item(self, id_, src, t0, t1, **kw):
        return dict(kind="img", id=id_, src=src, path=str(self.media / src), bin="03 Graphics", t0=t0, t1=t1, x=960,
                    y=540, scale=100, **kw)

    def write_plan(self, name, **over):
        video = over.pop("video", [
            {"kind": "clip", "id": "a", "src": "A001.mov", "t0": 0, "t1": 4, "sourceIn": 10, "sourceOut": 14},
            {"kind": "clip", "id": "b", "src": "B002.mov", "t0": 4, "t1": 6, "sourceIn": 0, "sourceOut": 2,
             "lumetri": {"saturation": 80}},
            self.item("g1", "g1.png", 0, 2), self.item("g2", "g2.png", 2, 4), self.item("g3", "g3.png", 4, 6)])
        plan = dict({"size": [1920, 1080], "fps": 30, "video": video,
                     "audio": [{"id": "song", "src": "song.wav", "t0": 0, "t1": 6, "sourceIn": 0, "sourceOut": 6,
                                "gain": -6, "fin": 0.5}],
                     "markers": [{"time": 4, "name": "chapter 2"}]}, **over)
        path = self.tmp / name
        path.write_text(json.dumps(plan))
        return path

    def build(self, *extra, plan=None, name="Test v01", real_lease=False, **env):
        if not real_lease and "--assume-lease" not in extra:
            extra = ("--assume-lease", *extra)
        self.runs += 1
        log = self.tmp / f"requests{self.runs}.jsonl"
        self.last_log = log
        p = subprocess.run([sys.executable, str(SCRIPT), "--plan", str(plan or self.plan), "--name", name, "--project",
                            str(self.project), "--expect-project", "Sandbox.prproj", "--timeout", "20", *extra],
                           capture_output=True, text=True, env={**self.env, "FAKE_LOG": str(log), **env}, timeout=180)
        return p.returncode, p.stdout, p.stderr

    def lease_args(self):
        return ["--assume-lease", str(self.leasefile)]

    def requests(self, log=None):
        path = log or self.last_log
        return [json.loads(l)["params"] for l in path.read_text().splitlines()
                if l.strip() and json.loads(l).get("method") == "tools/call"] if path.exists() else []

    def mutations(self, log=None):
        return [r for r in self.requests(log) if not r["name"].startswith(("get_", "find_"))]

    def fake(self):
        return json.loads(self.state.read_text())

    def timeline(self, name):
        seq = next(q for q in self.fake()["sequences"] if q["name"] == name)
        return sorted((c["name"], c["trackType"], c["trackIndex"], c["start"], c["end"]) for c in seq["clips"])

    def journal(self, name):
        return [json.loads(l) for l in (self.project / ".film-editor" / "builds" / f"{name}.jsonl").read_text().splitlines()]


class LeaseSafety(Base):
    def test_assumed_lease_outside_fake_boundary_is_refused_before_any_request(self):
        rc, out, err = self.build(SPLICE87_APP_BOUNDARY="")
        self.assertEqual(rc, 7, out + err)
        self.assertIn("test boundary", err)
        self.assertFalse(self.last_log.exists())

    def test_a_stale_lease_stops_the_build_before_anything_is_sent(self):
        stale = {"holder": holder(DEAD_PID, "x"), "project": str(self.project), "claimed_at": "t", "generation": 3}
        (self.project / ".film-editor").mkdir()
        (self.project / ".film-editor" / "lease.json").write_text(json.dumps(stale))
        (self.home / "premiere-lease.json").write_text(json.dumps(stale))
        rc, out, err = self.build(real_lease=True)
        self.assertEqual(rc, 7, out + err)
        self.assertEqual(self.requests(), [])

    def test_the_recorded_generation_is_passed_to_every_check(self):
        (self.project / ".film-editor").mkdir()
        (self.project / ".film-editor" / "lease.json").write_text(json.dumps({"generation": 9}))
        self.assertEqual(nb.read_generation(self.project), 9)
        seen = []
        fake_run = lambda cmd, **k: seen.append(cmd) or subprocess.CompletedProcess(cmd, 0, "ok", "")
        with mock.patch.object(nb.subprocess, "run", fake_run):
            nb.check_lease(self.project, 9)
        self.assertEqual(seen[0][-2:], ["--generation", "9"])
        self.assertIn("--premiere", seen[0])

    def test_a_lease_lost_mid_build_stops_and_nothing_more_is_sent(self):
        rc, out, err = self.build(*self.lease_args(), "--lease-every", "1", FAKE_LEASE_FILE=str(self.leasefile),
                                  FAKE_LEASE_LOSE_AFTER="12")
        self.assertEqual(rc, 7, out + err)
        self.assertIn("lease was lost", err)
        sent = self.requests()
        self.assertEqual(len(self.mutations()), 12, "the 12th mutation lost the lease; the 13th must not be sent")
        self.assertFalse(any(r["name"] == "set_track_locked" and not r["arguments"]["locked"] for r in sent),
                         "no cleanup call (unlock) may follow a failed lease check")
        self.assertEqual(sent[-1], self.mutations()[-1], "the last thing sent was the mutation that lost the lease")
        self.assertEqual([r for r in self.journal("Test v01") if r["ev"] == "halt"][-1]["code"], 7)

    def test_every_n_mutations_and_before_every_batch_import(self):
        # a lease lost right after the first mutation (create_bin) is caught before the first import batch is sent,
        # although --lease-every would allow 100 more mutations
        rc, out, err = self.build(*self.lease_args(), "--lease-every", "100", FAKE_LEASE_FILE=str(self.leasefile),
                                  FAKE_LEASE_LOSE_AFTER="1")
        self.assertEqual(rc, 7, out + err)
        self.assertEqual([r["name"] for r in self.mutations()], ["create_bin"])
        self.assertFalse([r for r in self.requests() if r["name"] == "import_media"])

    def test_periodic_checks_run_every_n_mutations(self):
        checks = []
        client = mock.Mock()
        client.call_json = lambda tool, **kw: {}
        a = argparse.Namespace(gfx_bin="g", stills_bin="s", media_root=None, plan="p", limiter_ceiling=None, lease_every=3)
        b = nb.Builder(client, {"size": [1, 1]}, 30.0, [], [], a, lease=lambda: checks.append(1))
        for _ in range(10):
            b.call("set_clip_transform", clipId="c")
        self.assertEqual(len(checks), 3)                    # before mutations 4, 7 and 10
        b.call("get_sequences")
        self.assertEqual(len(checks), 3)                    # reads are never counted


class ResumeByReconcile(Base):
    def clean(self):
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        return self.timeline("Test v01"), self.fake()["mutations"], self.mutations()

    def test_interrupted_builds_resume_without_duplicates_wherever_they_stopped(self):
        want, total, clean_calls = self.clean()
        self.assertGreater(total, 30)
        for n in sorted({2, 5, 9, total // 3, total // 2, total - 8, total - 2}):
            with self.subTest(hang_at=n):
                self.tearDown()
                self.setUp()
                rc, out, err = self.build("--timeout", "2", "--import-timeout", "2", FAKE_HANG_AT=str(n))
                self.assertEqual(rc, 4, out + err)
                self.assertIn("--resume", err)
                first = self.last_log
                # a blind re-run is refused: it must reconcile, never repeat
                rc2, out2, err2 = self.build()
                self.assertIn(rc2, (1, 2), out2 + err2)
                self.assertEqual(self.mutations(), [], "a refused re-run must send nothing")
                rc3, out3, err3 = self.build("--resume")
                if rc3 == 2 and "has no connector receipt" in err3:
                    self.assertFalse(any(c["name"] in ("overwrite_clip", "unlink_clip", "remove_clip")
                                         for c in self.mutations()))
                    continue
                if rc3 == 2:                              # a started effect that cannot be read back: stop, report
                    self.assertIn("cannot be read back", err3)
                    rc3, out3, err3 = self.build("--resume", "--redo-unverified")
                self.assertEqual(rc3, 0, out3 + err3)
                state = self.fake()
                self.assertEqual([q["name"] for q in state["sequences"]], ["Test v01"])
                names = [v["name"] for v in state["items"].values() if v["type"] != "sequence"]
                self.assertEqual(len(names), len(set(names)), names)
                clips = self.timeline("Test v01")
                self.assertEqual(clips, want, "no duplicate and no missing clip after the resume")
                imports = [p for r in self.requests(first) + self.requests() if r["name"] == "import_media"
                           for p in r["arguments"]["filePaths"]]
                self.assertEqual(len(imports), len(set(imports)), "a file was imported twice")

    def test_resume_skips_what_is_verifiably_there(self):
        timeline, _, _ = self.clean()
        clips = self.fake()["sequences"][0]["clips"]
        # the build finished; a resume of it has nothing to do and sends no mutation
        rc, out, err = self.build("--resume")
        self.assertEqual(rc, 0, out + err)
        self.assertFalse([r for r in self.mutations() if r["name"] in (
            "overwrite_clip", "apply_effect", "import_media", "create_sequence", "add_markers", "remove_clip")])
        self.assertEqual(self.timeline("Test v01"), timeline)
        self.assertEqual(self.fake()["sequences"][0]["clips"], clips)

    def test_completed_placement_drift_stops_resume_without_changing_the_timeline(self):
        self.clean()
        pristine = self.fake()
        for fault in ("short tail", "source slip", "wrong project item"):
            with self.subTest(fault=fault):
                self.state.write_text(json.dumps(pristine))
                tampered = self.fake()
                clips = tampered["sequences"][0]["clips"]
                clip = next(c for c in clips if c["name"] == "A001.mov")
                if fault == "short tail":
                    clip["end"] -= 1 / 30     # a one-frame gap before B002.mov
                elif fault == "source slip":
                    clip["sourceIn"] += 1 / 30    # same timeline position, duration, name and clip ID
                else:
                    clip["projectItemId"] = tampered["items"]["B002.mov"]["nodeId"]
                self.state.write_text(json.dumps(tampered))
                rc, out, err = self.build("--resume", "--save")
                self.assertEqual(rc, 2, out + err)
                self.assertIn("A001.mov", out + err)
                self.assertFalse([r for r in self.mutations() if r["name"] in
                                  ("overwrite_clip", "unlink_clip", "remove_clip", "trim_clip", "save_project")])
                self.assertEqual(self.fake()["sequences"][0]["clips"], clips)

    def test_interrupted_linked_cleanup_preserves_the_intentional_same_source_picture(self):
        # A separate planned picture and soundtrack edit may share the same source and both ranges.
        self.plan = self.write_plan("paired.json", video=[
            {"id": "picture", "kind": "clip", "src": "A001.mov", "t0": 0, "t1": 4, "sourceIn": 10, "sourceOut": 14},
        ], audio=[{"id": "sync", "src": "A001.mov", "t0": 0, "t1": 4, "sourceIn": 10, "sourceOut": 14}])
        _, _, calls = self.clean()
        audio_place = next(i for i, c in enumerate(calls, 1)
                           if c["name"] == "overwrite_clip" and c["arguments"]["trackType"] == "audio")
        interrupted_unlink = next(i for i, c in enumerate(calls, 1) if i > audio_place and c["name"] == "unlink_clip")
        self.state.unlink()
        (self.project / ".film-editor" / "builds" / "Test v01.jsonl").unlink()

        rc, out, err = self.build("--timeout", "2", FAKE_HANG_AT=str(interrupted_unlink))
        self.assertEqual(rc, 4, out + err)
        clips = self.fake()["sequences"][0]["clips"]
        picture = min((c for c in clips if c["trackType"] == "video"), key=lambda c: c["trackIndex"])
        self.assertEqual(picture["trackType"], "video")
        audio = next(c for c in clips if c["trackType"] == "audio")
        stray_id, = [c["clipId"] for c in clips if c["trackType"] == "video" and c is not picture]
        self.assertEqual(len(clips), 3)

        rc, out, err = self.build("--resume")
        self.assertEqual(rc, 0, out + err)
        self.assertFalse([r for r in self.mutations() if r["name"] == "overwrite_clip"])
        removed = [r["arguments"]["clipId"] for r in self.mutations() if r["name"] == "remove_clip"]
        self.assertEqual(removed, [stray_id])
        remaining = self.fake()["sequences"][0]["clips"]
        self.assertEqual({c["clipId"] for c in remaining}, {picture["clipId"], audio["clipId"]})
        self.assertEqual(next(c for c in remaining if c["trackType"] == "video"), picture)

    def test_unacknowledged_overwrite_does_not_adopt_or_remove_matching_clips(self):
        overwrite = self.mutating_names().index("overwrite_clip") + 1
        rc, out, err = self.build("--timeout", "2", FAKE_HANG_AT=str(overwrite))
        self.assertEqual(rc, 4, out + err)

        live = self.fake()
        clips = live["sequences"][0]["clips"]
        for i, clip in enumerate(clips):
            clip["clipId"] = f"manual-{i}"
            clip["linkedIds"] = [f"manual-{1 - i}"]
        self.state.write_text(json.dumps(live))

        rc, out, err = self.build("--resume", "--save", "--redo-unverified")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("has no connector receipt", err)
        self.assertFalse(any(c["name"] in ("overwrite_clip", "unlink_clip", "remove_clip", "save_project")
                             for c in self.mutations()))
        self.assertEqual(self.fake()["sequences"][0]["clips"], clips)

    def test_a_slipped_companion_is_not_deleted_after_interrupted_unlink(self):
        unlink = self.mutating_names().index("unlink_clip") + 1
        rc, out, err = self.build("--timeout", "2", FAKE_HANG_AT=str(unlink))
        self.assertEqual(rc, 4, out + err)

        tampered = self.fake()
        clips = tampered["sequences"][0]["clips"]
        companion = next(c for c in clips if c["trackType"] == "audio")
        self.assertFalse(companion["linkedIds"])
        companion["sourceIn"] += 1 / 30
        self.state.write_text(json.dumps(tampered))

        rc, out, err = self.build("--resume", "--save")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("A001.mov", out + err)
        self.assertFalse([r for r in self.mutations() if r["name"] in
                          ("overwrite_clip", "unlink_clip", "remove_clip", "trim_clip", "save_project")])
        self.assertEqual(self.fake()["sequences"][0]["clips"], clips)

    def test_resume_without_a_journal_for_an_existing_sequence_stops(self):
        rc, out, err = self.build("--resume", FAKE_SEQUENCE="Test v01")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("no build journal", err)

    def test_resume_does_not_adopt_an_unacknowledged_sequence(self):
        create = self.mutating_names().index("create_sequence") + 1
        rc, out, err = self.build("--timeout", "2", FAKE_HANG_AT=str(create))
        self.assertEqual(rc, 4, out + err)
        live = self.fake()
        live["sequences"][0]["id"] = "manually-created"
        self.state.write_text(json.dumps(live))

        rc, out, err = self.build("--resume", "--save")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("creation of 'Test v01' has no connector receipt", err)
        self.assertEqual(self.mutations(), [])
        self.assertEqual(self.mutations(), [])

    def test_an_unreadable_started_step_is_never_repeated_blindly(self):
        want, total, _ = self.clean()
        self.tearDown()
        self.setUp()
        # stop right after the first apply_effect (Lumetri) was applied but never answered
        first_fx = next(i for i, r in enumerate(self.mutating_names(), 1) if r == "apply_effect")
        rc, out, err = self.build("--timeout", "2", FAKE_HANG_AT=str(first_fx))
        self.assertEqual(rc, 4)
        rc, out, err = self.build("--resume")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("cannot be read back", err)
        self.assertFalse([r for r in self.mutations() if r["name"] == "apply_effect"])

    def mutating_names(self):
        """The mutation order of a clean build, read from a scratch run in its own state."""
        saved = dict(self.env), self.runs
        self.env["FAKE_STATE"] = str(self.tmp / "scratch-state.json")
        rc, out, err = self.build(name="Scratch v01")
        self.env, self.runs = saved
        self.assertEqual(rc, 0, out + err)
        return [r["name"] for r in self.mutations(self.tmp / f"requests{self.runs + 1}.jsonl")]


class ImportBatching(Base):
    def imports(self, log=None):
        return [r["arguments"] for r in self.requests(log) if r["name"] == "import_media"]

    def test_imports_go_in_small_batches(self):
        rc, out, err = self.build("--import-batch", "2")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual([len(i["filePaths"]) for i in self.imports()], [2, 1])

    def test_existing_items_are_reused_by_path_and_size(self):
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        rc, out, err = self.build(name="Test v02")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.imports(), [], "nothing is imported twice")
        self.assertEqual(sorted(report(out)["reused_imports"]), ["g1.png", "g2.png", "g3.png"])

    def test_a_different_file_with_the_same_name_stops_instead_of_duplicating(self):
        self.build()
        other = self.tmp / "media2"
        other.mkdir()
        (other / "g1.png").write_bytes(_png_other())
        plan = self.write_plan("plan_other.json", video=[
            self.item("g1", "g1.png", 0, 2) | {"path": str(other / "g1.png")}])
        rc, out, err = self.build(name="Test v02", plan=plan)
        self.assertEqual(rc, 2, out + err)
        self.assertIn("already holds 'g1.png'", err)
        self.assertEqual(self.mutations(), [])

    def test_an_offline_or_missing_item_is_not_reused_and_not_duplicated(self):
        self.build()
        rc, out, err = self.build(name="Test v02", FAKE_OFFLINE="g2.png")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("not reusable (offline", err)
        (self.media / "g1.png").unlink()                 # the item's file is gone from disk
        rc, out, err = self.build(name="Test v03")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("does not exist or cannot be read", err)      # the source preflight names it before any call
        self.assertEqual(self.mutations(), [])

    def test_a_timeout_reads_back_what_arrived_records_it_and_stops_with_exit_4(self):
        rc, out, err = self.build("--import-batch", "1", "--import-timeout", "1", FAKE_IMPORT_HANG_AT="2", FAKE_HANG_SECS="3")
        self.assertEqual(rc, 4, out + err)
        self.assertIn("modal dialog", err)
        self.assertIn("1 of 1 files had arrived (g2.png)", err)
        self.assertEqual(len(self.imports()), 2, "no automatic retry")
        rec = [r for r in self.journal("Test v01") if r["ev"] == "timeout"][0]
        self.assertEqual((rec["arrived"], rec["missing"]), (["g2.png"], []))
        self.assertFalse([r for r in self.requests() if r["name"] == "create_sequence"])
        first = self.last_log
        rc, out, err = self.build("--import-batch", "1", "--resume")
        self.assertEqual(rc, 0, out + err)
        every = [p for r in self.imports(first) + self.imports() for p in r["filePaths"]]
        self.assertEqual(sorted(Path(p).name for p in every), ["g1.png", "g2.png", "g3.png"], "each file imported once")


class CheckpointPolicy(unittest.TestCase):
    def test_first_dispatched_removal_can_reconcile_after_a_saved_removal_checkpoint(self):
        journal = nb.Journal(None)
        journal.append(ev="checkpoint", verified=True, saved=True, removalPhase=True, removedIds=[],
                       clipIds=["old", "kept"])
        journal.intent("u:rm:video:old", clipId="old")
        fake = mock.Mock(j=journal)
        fake.actual.return_value = [{"clipId": "kept"}]
        nb.Builder.check_resume_checkpoint(fake)
        fake.actual.return_value = []
        with self.assertRaisesRegex(nb.BuildError, "checkpoint mismatch"):
            nb.Builder.check_resume_checkpoint(fake)

    def test_caps_follow_host_memory_and_timeline_scale(self):
        self.assertEqual(nb.checkpoint_limits(120, None), (25, 25))
        self.assertEqual(nb.checkpoint_limits(120, 24 * 1024), (50, 50))
        self.assertEqual(nb.checkpoint_limits(120, 64 * 1024), (50, 200))
        self.assertEqual(nb.checkpoint_limits(300, 64 * 1024), (50, 50))
        self.assertEqual(nb.checkpoint_limits(612, 64 * 1024), (25, 25))


class SurgicalUpdate(Base):
    def setUp(self):
        super().setUp()
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        self.v01 = self.timeline("Test v01")
        self.plan2 = self.write_plan("plan2.json", video=[
            {"kind": "clip", "id": "a", "src": "A001.mov", "t0": 0, "t1": 4, "sourceIn": 10, "sourceOut": 14},
            {"kind": "clip", "id": "b", "src": "B002.mov", "t0": 4.5, "t1": 6.5, "sourceIn": 0, "sourceOut": 2,
             "lumetri": {"saturation": 80}},                                              # moved
            self.item("g1", "g1.png", 0, 2),                                              # unchanged
            self.item("g2", "g2.png", 2, 4, opacity=50),                                  # changed
            self.item("g4", "g4.png", 4, 6)])                                             # added; g3 removed

    def update(self, *extra, **kw):
        return self.build("--update", *extra, plan=kw.pop("plan", self.plan2), **kw)

    def test_update_journals_the_checkpoint_copy_it_creates_as_its_temporary_sequence(self):
        """#67: the ownership record native retention removes temporary build sequences by (fake connector only)."""
        import native_retention as NR
        rc, out, err = self.update("--save", FAKE_CHECKPOINT_SEQUENCE="yes")
        self.assertEqual(rc, 0, out + err)
        seqs = {q["name"]: q["id"] for q in self.fake()["sequences"]}
        copy = "Test v02 · before surgical update Test v02"
        self.assertIn(copy, seqs)
        temps = [r for r in self.journal("Test v02") if r.get("ev") == "temp-sequence"]
        self.assertEqual([(r["id"], r["name"], r["of"], r["ofName"]) for r in temps],
                         [(seqs[copy], copy, seqs["Test v02"], "Test v02")])
        live = [dict(id=sid, name=name) for name, sid in seqs.items()]
        claims = NR.temporary_claims(self.project, live)
        self.assertEqual(list(claims), [seqs[copy]])
        self.assertIsNone(claims[seqs[copy]]["problem"], "a saved, finished update proves its ownership")

    def test_update_without_a_checkpoint_copy_journals_no_temporary_sequence(self):
        rc, out, err = self.update("--save")
        self.assertEqual(rc, 0, out + err)
        self.assertFalse([r for r in self.journal("Test v02") if str(r.get("ev")).startswith("temp-sequence")])

    def test_update_refuses_an_overwrite_that_could_damage_a_later_kept_clip(self):
        plan = json.loads(self.plan.read_text())
        plan["video"][0]["sourceIn"] += 1
        plan["video"][0]["sourceOut"] += 1
        self.plan2.write_text(json.dumps(plan))
        rc, out, err = self.update("--save", FAKE_LONG="A001.mov")
        self.assertEqual(rc, 6, out + err)
        self.assertIn("could be overwritten", out + err)
        self.assertEqual(self.timeline("Test v02"), self.v01)
        self.assertFalse(any(c["name"] in ("overwrite_clip", "remove_clip", "save_project")
                             for c in self.mutations()))

    def test_update_refuses_drifted_volume_on_retained_audio(self):
        live = self.fake()
        audio = next(c for c in live["sequences"][0]["clips"] if c["trackType"] == "audio")
        audio.get("volumeKeys", []).clear()
        audio["volumeDb"] = -1
        self.state.write_text(json.dumps(live))

        rc, out, err = self.update("--save")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("Volume", err)
        self.assertFalse(any(c["name"] in ("overwrite_clip", "remove_clip", "save_project")
                             for c in self.mutations()))

    def test_resume_refuses_ambiguous_linkage_to_an_earlier_same_source_clip(self):
        sound = {"id": "sound", "src": "A001.mov", "t0": 0, "t1": 4, "sourceIn": 10, "sourceOut": 14}
        plan = self.write_plan("audio-only.json", video=[], audio=[sound], markers=[])
        self.assertEqual(self.build(plan=plan, name="Audio v01")[0], 0)
        new = self.write_plan("with-picture.json", audio=[sound], markers=[], video=[
            dict(sound, id="picture", kind="clip", t0=4, t1=8)])
        rc, out, err = self.update("--timeout", "2", plan=new, name="Audio v01", FAKE_HANG="unlink_clip")
        self.assertEqual(rc, 4, out + err)

        live = self.fake()
        target = next(q for q in live["sequences"] if q["name"] == "Audio v02")
        actual = target["clips"]
        primary = next(c for c in actual if c["trackType"] == "video")
        kept, companion = sorted((c for c in actual if c["trackType"] == "audio"), key=lambda c: c["start"])
        self.assertEqual(kept["trackIndex"], companion["trackIndex"])
        primary["linkedIds"] = [kept["clipId"]]
        kept["linkedIds"] = [primary["clipId"]]
        companion["linkedIds"] = []
        self.state.write_text(json.dumps(live))

        rc, out, err = self.update("--resume", "--save", plan=new, name="Audio v01")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("linked clip readback is ambiguous", err)
        self.assertFalse(any(c["name"] in ("overwrite_clip", "unlink_clip", "remove_clip", "save_project")
                             for c in self.mutations()))

    def test_only_the_changed_items_are_touched_on_a_clone(self):
        rc, out, err = self.update()
        self.assertEqual(rc, 0, out + err)
        rep = report(out)
        self.assertEqual((rep["removed"], rep["moved"], rep["changed"], rep["added"]),
                         (["video:g3"], ["video:b"], ["video:g2"], ["video:g4"]))
        self.assertEqual(rep["unchanged"], ["audio:song", "video:a", "video:g1"])
        self.assertEqual(rep["readback_problems"], [])
        self.assertEqual(rep["sequence"], "Test v02")
        self.assertEqual(self.timeline("Test v01"), self.v01, "the source version is never touched")
        calls = self.mutations()
        names = [r["name"] for r in calls]
        self.assertEqual(names.count("clone_sequence"), 1)
        self.assertLess(names.index("create_checkpoint"), names.index("remove_clip"))
        self.assertLess(names.index("clone_sequence"), names.index("create_checkpoint"))
        first_place = names.index("overwrite_clip")
        self.assertEqual(names[:first_place].count("remove_clip"), 3, "g3, g2 and B002 are removed; nothing else")
        self.assertEqual(names.count("remove_clip"), 4, "plus B002's linked audio half, as in a build")
        placed = sorted(r["arguments"]["time"] for r in calls if r["name"] == "overwrite_clip")
        self.assertEqual(placed, [2, 4, 4.5], "only g2, g4 and B002 are placed again")
        self.assertFalse([r for r in calls if r["name"] in ("overwrite_clip",) and r["arguments"]["trackType"] == "audio"])
        self.assertFalse([r for r in calls if r["name"] in ("create_sequence", "add_markers")])
        self.assertEqual([Path(p).name for r in calls if r["name"] == "import_media" for p in r["arguments"]["filePaths"]],
                         ["g4.png"], "only the new file is imported; g1 to g3 are reused")
        v02 = self.timeline("Test v02")
        self.assertIn(("B002.mov", "video", 0, 4.5, 6.5), v02)
        self.assertNotIn(("g3.png", "video", 0, 4, 6), [(c[0], c[1], c[2], c[3], c[4]) for c in v02])
        self.assertEqual(len([c for c in v02 if c[0] == "g4.png"]), 1)

    def test_removal_bound_saves_and_resumes_with_the_whole_inventory(self):
        plan = json.loads(self.plan.read_text())
        plan["video"] = [row for row in plan["video"] if row["id"] == "a"]
        plan["audio"] = []
        self.plan2.write_text(json.dumps(plan))
        rc, out, err = self.update("--save", "--max-ops", "8", "--checkpoint-every", "6")
        self.assertEqual(rc, 8, out + err)
        checkpoints = [r for r in self.journal("Test v02") if r.get("ev") == "checkpoint"]
        self.assertTrue(checkpoints[-1]["saved"])
        self.assertTrue(checkpoints[-1]["verified"])
        self.assertTrue(checkpoints[-1]["clipIds"])
        self.assertTrue(checkpoints[-1]["removedIds"])
        rc, out, err = self.update("--resume", "--save")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(len(self.timeline("Test v02")), 1)
        self.assertEqual(self.timeline("Test v01"), self.v01)

    def test_a_second_update_chains_from_the_first(self):
        self.assertEqual(self.update()[0], 0)
        plan3 = self.write_plan("plan3.json", video=json.loads(self.plan2.read_text())["video"][:-1])
        rc, out, err = self.build("--update", plan=plan3, name="Test v02")
        self.assertEqual(rc, 0, out + err)
        rep = report(out)
        self.assertEqual((rep["sequence"], rep["removed"], rep["changed"], rep["moved"], rep["added"]),
                         ("Test v03", ["video:g4"], [], [], []))

    def test_an_approved_sequence_is_refused(self):
        for name, extra in (("Test v01 APPROVED", ()), ("Test v01", ("--to", "Test v02 APPROVED"))):
            rc, out, err = self.update(*extra, name=name)
            self.assertEqual(rc, 2, out + err)
            self.assertIn("APPROVED", err)
            self.assertEqual(self.mutations(), [])

    def test_ids_are_required_for_update(self):
        plan = self.write_plan("noids.json", video=[{"kind": "clip", "src": "A001.mov", "t0": 0, "t1": 4}])
        rc, out, err = self.update(plan=plan)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("`id`", err)
        self.assertEqual(self.requests(), [])

    def test_a_sequence_without_a_build_journal_cannot_be_updated(self):
        (self.project / ".film-editor" / "builds" / "Test v01.jsonl").unlink()
        rc, out, err = self.update(name="Test v01")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("no finished build journal", err)
        self.assertEqual(self.mutations(), [])

    def test_an_existing_target_is_never_overwritten(self):
        self.assertEqual(self.update()[0], 0)
        rc, out, err = self.update()
        self.assertEqual(rc, 1, out + err)
        self.assertIn("exists", err)
        self.assertEqual(self.mutations(), [])

    def test_an_interrupted_update_resumes_without_duplicates(self):
        rc, out, err = self.update()
        self.assertEqual(rc, 0)
        want = self.timeline("Test v02")
        total = len(self.mutations())
        for n in (3, 8, total - 3):
            with self.subTest(hang_at=n):
                self.tearDown()
                self.setUp()
                base = self.fake()["mutations"]
                rc, out, err = self.update("--timeout", "2", "--import-timeout", "2", FAKE_HANG_AT=str(base + n))
                self.assertEqual(rc, 4, out + err)
                rc, out, err = self.update()
                self.assertIn(rc, (1, 2), out + err)
                rc, out, err = self.update("--resume")
                if rc == 2 and "has no connector receipt" in err:
                    self.assertFalse(any(c["name"] in ("overwrite_clip", "unlink_clip", "remove_clip")
                                         for c in self.mutations()))
                    continue
                if rc == 2:
                    self.assertIn("cannot be read back", err)
                    rc, out, err = self.update("--resume", "--redo-unverified")
                self.assertEqual(rc, 0, out + err)
                self.assertEqual(self.timeline("Test v02"), want)
                self.assertEqual([q["name"] for q in self.fake()["sequences"]], ["Test v01", "Test v02"])


class FinishLease(unittest.TestCase):
    def test_native_finish_rechecks_the_lease_before_every_correction(self):
        tmp = Path(tempfile.mkdtemp(prefix="fe-fl-")).resolve()
        try:
            home = tmp / "home"
            home.mkdir()
            (home / "connector.json").write_text(json.dumps({"node": sys.executable, "server": str(FAKE)}))
            project = tmp / "Film"
            (project / ".claude").mkdir(parents=True)
            (project / "CLAUDE.md").write_text("# test\n")
            lease, log = tmp / "lease.txt", tmp / "log.jsonl"
            env = {k: v for k, v in os.environ.items() if not k.startswith(("FAKE_", "FILM_EDITOR_CONNECTOR_"))}
            env.update(FILM_EDITOR_HOME=str(home), FAKE_LOG=str(log), FAKE_SEQUENCE="Film v07",
                       FAKE_PROJECT_PATH=str(project / "Sandbox.prproj"), FAKE_LEASE_FILE=str(lease),
                       FAKE_LEASE_LOSE_AFTER="2")        # set_active_sequence, then the first export: lease lost
            p = subprocess.run([sys.executable, str(SKILL / "scripts" / "native_finish.py"), "--project", str(project),
                                "--expect-project", "Sandbox.prproj", "--sequence", "Film v07", "--out",
                                str(tmp / "exports" / "Film_v07.wav"), "--gate", "none", "--target", "-16.5", "--assume-lease", str(lease),
                                "--timeout", "60"], capture_output=True, text=True, env=env, timeout=180)
            self.assertEqual(p.returncode, 7, p.stdout + p.stderr)
            names = [json.loads(l)["params"]["name"] for l in log.read_text().splitlines()
                     if json.loads(l).get("method") == "tools/call"]
            self.assertNotIn("set_track_volume", names)
            self.assertEqual(names.count("export_sequence"), 1)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
