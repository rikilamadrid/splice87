#!/usr/bin/env python3
"""End-to-end lifecycle of one disposable production through `splice.py run`, on the independent route, with tiny
generated media (ffmpeg testsrc2 and sine, 160x90): idea, brief, preflight, discovery, creative direction, plan, build,
review, revision, export QA, delivery, archive. Director mode, so it stops where a director would.

    python3 tests/test_handoff_e2e.py

What is real: the session task ledger and the project lease (real process identity: each "session" is a process of its
own), every script the chain calls (analyze_footage, creative_styles, creative_direction, production_model,
independent_build with its build receipts and the kdenlive_mlt adapter's write and read back of the project, audio_master,
story_review, verify_export, audio_qa, delivery, lifecycle, cleanup archive-products, retention), the interruption (a
session killed in the middle of a render) and its resume from the ledger.

What is stood in, and labelled so: `melt` is tests/fixtures/melt_standin.py, which renders the project's real clip ranges
with ffmpeg (trim, scale, concat), so MLT itself does not render here; each session is started under a real process named `codex` (a perl wrapper, on macOS and Linux alike), so the harness
is identified by process ancestry in the session and in every child it starts, and is registered only in the test's temp
home (`session authorise`); the director's
approvals, the independent reviewer's observations and the delivery assets are written by this test, as recorded
decisions and files, because those are people's and agents' work, not the script's. Results are synthetic-tested.

Runs unsandboxed with a temporary FILM_EDITOR_HOME: it needs real process identity (`ps`) and the build's measured
render step, which a command sandbox that refuses setuid `ps` cannot give.
"""
import contextlib
import io
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL / "scripts"
STANDIN = SKILL / "tests" / "fixtures" / "melt_standin.py"
REAL_WRAPPER = SKILL / "tests" / "fixtures" / "melt_real_wrapper.py"
REAL_MELT = os.environ.get("SPLICE87_E2E_REAL_MELT")          # opt-in: the same story with a real melt (Kdenlive's)


def session_main():
    """The 'session': one long-lived process, started under a process named `codex` (see Session), running commands from stdin."""
    sys.path.insert(0, str(SCRIPTS))
    import session
    import splice
    for line in sys.stdin:
        cmd = json.loads(line)
        env = cmd.get("env") or {}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = (session.main(cmd["argv"]) if cmd["tool"] == "session" else splice.main(cmd["argv"]))
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else 1
            if isinstance(e.code, str):
                err.write(e.code)
        finally:
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        print(json.dumps({"rc": rc or 0, "out": out.getvalue(), "err": err.getvalue()}), flush=True)


if __name__ == "__main__" and sys.argv[1:2] == ["--session"]:
    session_main()
    sys.exit(0)

sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SKILL / "tests"))
from fe_testkit import ModuleEnv, permissive_storage_policy  # noqa: E402

ENV = ModuleEnv.temp_home(prefix="fe-handoff-e2e-home-", SPLICE87_OFFLINE="1", SPLICE87_APP_BOUNDARY="fake")


def setUpModule():
    ENV.apply()


def tearDownModule():
    home = ENV["FILM_EDITOR_HOME"]
    ENV.restore()
    shutil.rmtree(home, ignore_errors=True)


def ff(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], check=True)


REAL_OUTPUT = {"preflight": r"\.film-editor/handoff/evidence/preflight\.json", "discovery": r"\.film-editor/analysis/catalogue\.md",
               "direction": r"editing/creative-direction\.md", "plan": r"editing/paper-edit\.md",
               "build": r"exports/Summer Film v\d\d\.mp4", "review": r"editing/review-record\.json",
               "revision": r"editing/revision\.json", "export-qa": r"exports/qa/Summer Film v\d\d\.qa\.json",
               "delivery": r"exports/delivery\.json", "archive": r"\.film-editor/final-products\.json"}


def run_tool_check(proj):
    p = subprocess.run([sys.executable, str(SCRIPTS / "delivery.py"), "check", "--project", str(proj)], capture_output=True,
                       text=True, env=os.environ)
    return p.stdout + p.stderr


def sha(path):
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Session:
    """A session process; `splice(...)` runs a verb in it, `kill()` ends it like a crash."""

    def __init__(self, env):
        # The harness is a real process ancestor named `codex`, so every process the session starts (the build runs
        # session.py again in its own child) identifies it the same way, with no patching: the framework Python of macOS
        # re-execs itself and cannot be renamed, a perl wrapper can, on macOS and Linux alike.
        self.proc = subprocess.Popen(["perl", "-e", '$0="codex"; exit(system(@ARGV) >> 8)', sys.executable, __file__, "--session"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env, start_new_session=True)

    def send(self, tool, argv, env=None):
        self.proc.stdin.write(json.dumps({"tool": tool, "argv": argv, "env": env or {}}) + "\n")
        self.proc.stdin.flush()

    def reply(self):
        return json.loads(self.proc.stdout.readline())

    def call(self, tool, argv, env=None):
        self.send(tool, argv, env)
        return self.reply()

    def kill(self):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self.proc.pid, signal.SIGKILL)
        self.proc.wait()
        self._shut()

    def _shut(self):
        for f in (self.proc.stdin, self.proc.stdout):
            with contextlib.suppress(OSError, ValueError):
                f.close()

    def close(self):
        if self.proc.poll() is None:
            self.proc.stdin.close()
            self.proc.wait(timeout=30)
        self._shut()


def process_identity_works():
    """The ledger and the leases need real process identity (`ps`); a sandbox that refuses it cannot run this story."""
    import session
    return session.proc(os.getpid()) is not None


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe") and shutil.which("perl"),
                     "ffmpeg, ffprobe and perl are needed (perl names the session's process `codex`)")
@unittest.skipUnless(process_identity_works(), "needs real process identity (ps is refused here): run it unsandboxed")
class Lifecycle(unittest.TestCase):
    maxDiff = None
    melt, melt_env = STANDIN, {}                     # the stand-in: synthetic picture and tone, MLT is not rendered

    def setUp(self):
        t = Path(tempfile.mkdtemp(prefix="fe-handoff-e2e-")).resolve()
        self.addCleanup(shutil.rmtree, t, ignore_errors=True)
        self.tmp = t
        self.data = Path(os.environ["FILM_EDITOR_HOME"])
        self.proj = t / "Productions" / "Summer Film"
        self.archive = t / "archive"
        apps = t / "apps" / "Kdenlive.app" / "Contents" / "MacOS"
        apps.mkdir(parents=True)
        (apps / "melt").symlink_to(self.melt)
        for d in (self.proj / "footage", self.archive, t / "home"):
            d.mkdir(parents=True)
        for name, hz in (("harbour.mp4", 440), ("market.mp4", 660)):
            ff("-f", "lavfi", "-i", "testsrc2=size=160x90:rate=25:duration=3", "-f", "lavfi", "-i", f"sine=frequency={hz}:duration=3",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", self.proj / "footage" / name)
        self.originals = {p.name: sha(p) for p in (self.proj / "footage").iterdir()}
        self.env = {**os.environ, "HOME": str(t / "home"), "CODEX_HOME": str(t / "home" / ".codex"),
                    "FILM_EDITOR_HOME": str(self.data), "SPLICE87_OFFLINE": "1", "SPLICE87_APP_BOUNDARY": "fake",
                    "SPLICE87_HOST": "unknown", "SPLICE87_APP_DIRS": str(t / "apps"), "SPLICE87_MELT": str(self.melt), **self.melt_env,
                    "FILM_EDITOR_STORAGE_POLICY": permissive_storage_policy(), "SPLICE87_VOLUMES_DIR": str(t / "volumes")}
        for k in ("CLAUDE_CONFIG_DIR", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CODEX_THREAD_ID"):
            self.env.pop(k, None)
        if shutil.which("memory_pressure") is None:
            # Linux CI: the render gate reads free memory from macOS `memory_pressure` and rightly refuses when it is
            # unreadable. A stand-in on this test's PATH only reports a free host, so the gate's other checks still run.
            fake_bin = t / "bin"
            fake_bin.mkdir()
            mp = fake_bin / "memory_pressure"
            mp.write_text("#!/bin/sh\necho 'System-wide memory free percentage: 80%'\n")
            mp.chmod(0o755)
            self.env["PATH"] = f"{fake_bin}{os.pathsep}{self.env.get('PATH', '')}"
        self.sessions = []

    def tearDown(self):
        for s in self.sessions:
            s.kill()

    def new_session(self):
        s = Session(self.env)
        self.sessions.append(s)
        return s

    # -- helpers: every call goes through a session process
    def sx(self, s, *argv, rc=0, env=None, project=True):
        argv = list(argv)
        if project:
            # before any "--" separator: after it the words are the director's value
            at = argv.index("--") if "--" in argv else len(argv)
            argv[at:at] = ["--project", str(self.proj)]
        r = s.call("splice", argv, env)
        self.assertEqual(r["rc"], rc, f"splice {' '.join(argv)}: {r['out']}{r['err']}")
        return r["out"] + r["err"]

    def js(self, s, *argv, rc=0):
        return json.loads(self.sx(s, *argv, "--json", rc=rc))

    def ledger(self):
        p = self.proj / ".film-editor" / "tasks.json"
        return json.loads(p.read_text())["tasks"] if p.is_file() else {}

    def assert_no_done_phase_without_evidence(self):
        """Every ledger phase the hand-off closed carries evidence digests the session verified, and its evidence file
        is on disk and non-empty; every phase the status calls done has live evidence text."""
        for tid, t in self.ledger().items():
            if not tid.startswith("handoff-") or t["status"] != "done":
                continue
            phase = t["phase"]
            self.assertTrue(phase["evidence"], tid)
            key = re.sub(r"^handoff-|-\d+$", "", tid)                 # the ledger criteria are the phase's REAL output
            want = REAL_OUTPUT[key]
            self.assertEqual(len(phase["criteria"]), 1, tid)
            self.assertTrue(re.fullmatch(want, phase["criteria"][0]), (tid, phase["criteria"]))
            self.assertEqual(set(phase["evidence"]), set(phase["criteria"]), tid)
            for rel_, digest in phase["evidence"].items():
                self.assertEqual(len(digest), 64, (tid, rel_))
                self.assertGreater((self.proj / rel_).stat().st_size, 0, (tid, rel_))
            done_runs = [r for r in phase["runs"].values() if r["status"] == "done"]
            self.assertTrue(done_runs and all(r["evidence"] for r in done_runs), tid)

    def phases(self, s):
        d = self.js(s, "status")
        return {p["key"]: p for p in d["phases"]}, d

    def one_next(self, out):
        lines = [x for x in out.splitlines() if x.startswith("Next:")]
        self.assertEqual(len(lines), 1, out)
        return lines[0]

    # -- the story
    def test_the_whole_lifecycle(self):
        s1 = self.new_session()
        self.assertEqual(s1.call("session", ["authorise", "--label", "e2e session", "--basis",
                                             "synthetic test session, no director involved", "--scope", "this test only"])["rc"], 0)

        # 1. idea -> brief: the interview, one answer at a time, in plain words
        self.sx(s1, "start", "--mode", "director", "a short film of the summer trip for the family")
        for key, value in (("sources", "yes"), ("story", "we wander the harbour and the market and end up happy"),
                           ("people", "Ana (my sister)"), ("events", "the harbour at dawn"), ("exclusions", "nothing"),
                           ("direction", "propose it"), ("platforms", "YouTube")):
            self.sx(s1, "answer", key, "--", value)
        brief = json.loads((self.proj / "editing" / "brief.json").read_text())
        self.assertTrue(brief["complete"])
        self.assertEqual(brief["mode"], "director")

        # 2. a dry run says what is next and writes nothing; no editor is picked silently
        out = self.sx(s1, "run", "--dry-run")
        self.assertIn("next phase: Preflight", out)
        self.assertFalse((self.proj / ".film-editor" / "handoff").exists(), "a dry run wrote the hand-off state")
        out = self.sx(s1, "run")
        self.assertIn("choose the editor first", out)
        self.assertFalse(self.ledger(), "a decision only the director can make must not open a ledger phase")

        # 3. the brief drives the chain to the first approval point: direction (Director mode)
        out = self.sx(s1, "run", "--backend", "kdenlive-mlt")
        r = self.js(s1, "run", "--dry-run")
        self.assertEqual(r["stopped"], "approval")
        self.assertIn("the creative direction", r["message"])
        for phase, note in (("preflight", "preflight record"), ("discovery", "catalogue.md"),
                            ("direction", "creative_direction.py check: READY")):
            self.assertIn(note, out + json.dumps(r["phases"]), phase)
        phases, d = self.phases(s1)
        self.assertEqual([k for k, p in phases.items() if p["evidence"]], ["preflight", "discovery", "direction"])
        self.assertTrue(phases["preflight"]["done"] and phases["discovery"]["done"])
        self.assertFalse(phases["direction"]["done"], "the director has not approved the look yet")
        self.assertEqual(phases["direction"]["awaiting"][0]["point"], "direction")
        self.assertIn("splice.py approve direction", d["next"])
        self.assertIn("splice.py approve direction", self.one_next(self.sx(s1, "status")))
        self.assertEqual({k: v["status"] for k, v in self.ledger().items()},
                         {"handoff-preflight": "done", "handoff-discovery": "done", "handoff-direction": "running"},
                         "a phase is closed in the ledger only when its approval is in: direction is drafted, not the director's yet")
        self.assert_no_done_phase_without_evidence()
        art = json.loads((self.proj / "editing" / "art-direction.json").read_text())
        self.assertIn("style", art)                          # composed from the style library, not invented
        state = json.loads((self.proj / ".film-editor" / "handoff" / "state.json").read_text())
        self.assertTrue(state["style"]["id"] and state["style"]["source"])
        catalogue = self.proj / ".film-editor" / "analysis" / "catalogue.md"
        catalogue_mtime = catalogue.stat().st_mtime_ns

        # 4. PAUSE 1, at an approval point: the session ends; a new one resumes without repeating finished phases
        s1.close()
        s2 = self.new_session()
        out = self.sx(s2, "resume")
        self.assertIn("Already done, not repeated", out)
        self.assertIn("Discovery", out)
        self.assertIn("Done and waiting for the director", out)
        self.assertNotIn("analyze_footage", out)

        # 5. the director's approval of the look, recorded as a decision bound to the exact files
        out = self.sx(s2, "approve", "rough-cut", "--by", "Test Director", "--basis", "synthetic: too early", rc=1)
        self.assertIn("nothing to approve", out)                   # an approval is bound to an artifact that exists
        fp = re.search(r"--confirm ([0-9a-f]{12})", self.one_next(self.sx(s2, "status"))).group(1)   # printed at the stop
        out = self.sx(s2, "approve", "direction", "--by", "Test Director", "--basis", "synthetic: I like this look",
                      "--confirm", "0" * 12, rc=1)
        self.assertIn("no longer the artifact you were shown", out)
        self.sx(s2, "approve", "direction", "--by", "Test Director", "--basis", "synthetic: I like this look",
                "--confirm", fp)
        self.assertEqual(catalogue.stat().st_mtime_ns, catalogue_mtime, "discovery was repeated")

        brief_path = self.proj / "editing" / "brief.json"
        brief = json.loads(brief_path.read_text())
        brief["chapters"] = [{"id": "opening", "required": True}]
        brief["protagonists"][0].update(confirmed_by="Test Director", reference="synthetic fixture")
        brief_path.write_text(json.dumps(brief))
        refused = self.js(s2, "run")
        self.assertEqual(refused["stopped"], "agent")
        self.assertIn("required chapter 'opening'", refused["message"])
        self.assertNotIn("handoff-build", self.ledger())
        self.assertIn("brief check failed", self.js(s2, "resume")["next"])
        production_path = self.proj / "editing" / "production.json"
        production = json.loads(production_path.read_text())
        production["clips"][0].update(chapter="opening", people=["Ana"], experience="the-harbour-at-dawn")
        production_path.write_text(json.dumps(production))

        # 6. plan, then build; a session is killed in the middle of the render
        mark = self.tmp / "melt.started"
        s2.send("splice", ["run", "--project", str(self.proj)], env={"MELT_STANDIN_MARK": str(mark), "MELT_STANDIN_SLEEP": "60"})
        for _ in range(300):
            if mark.exists() or select.select([s2.proc.stdout], [], [], 0.1)[0]:
                break
        if not mark.exists():                                # the run ended before any render: say why
            self.fail(f"the render never started: {s2.reply()}")
        melt_pid = int(mark.read_text())
        s2.kill()                                            # a crash mid-render: no clean-up, no ledger update
        with contextlib.suppress(ProcessLookupError):
            os.kill(melt_pid, signal.SIGKILL)

        # 7. RECOVERABILITY and RESUME: a new session sees the interrupted phase, loses nothing, and finishes it
        s3 = self.new_session()
        d = self.js(s3, "status")
        self.assertEqual([i["phase"] for i in d["handoff"]["interrupted"]], ["build"], d["handoff"])
        self.assertIn("interrupted build", d["next"])
        self.assertFalse({k: p["done"] for k, p in {p["key"]: p for p in d["phases"]}.items()}["build"])
        self.assertEqual(self.originals, {p.name: sha(p) for p in (self.proj / "footage").iterdir()},
                         "the originals changed")
        partial = [p for p in (self.proj / ".film-editor" / "independent" / "artifacts").iterdir()]
        self.assertTrue(partial, "the interrupted build left no artifacts to inspect")
        state = json.loads((self.proj / ".film-editor" / "handoff" / "state.json").read_text())
        self.assertTrue(state["building"], "the build in progress was not recorded")
        self.assertEqual(state["versions"], [])
        out = self.sx(s3, "run")
        self.assertIn("(resumed from the ledger)", out)
        self.assertIn("rough cut", out)                      # Director mode: it stops for the rough cut
        state = json.loads((self.proj / ".film-editor" / "handoff" / "state.json").read_text())
        self.assertEqual([v["n"] for v in state["versions"]], [1])
        self.assertTrue(state["interrupted"], "the interrupted build was not kept on record")
        self.assertTrue(all(Path(p).exists() for p in partial), "the interrupted build's artifacts were removed")
        self.assertEqual(catalogue.stat().st_mtime_ns, catalogue_mtime, "discovery was repeated on resume")
        names = sorted(self.ledger())
        self.assertEqual([n for n in names if n.startswith("handoff-discovery")], ["handoff-discovery"])
        self.assertEqual([n for n in names if n.startswith("handoff-plan")], ["handoff-plan"])
        self.assertEqual([n for n in names if n.startswith("handoff-build")], ["handoff-build"], "the build phase was not resumed")
        self.assertEqual(self.ledger()["handoff-direction"]["status"], "done")      # closed once the approval was in
        self.assertNotEqual(self.ledger()["handoff-build"]["status"], "done")      # built, but the rough cut is not approved yet
        self.assertIn("reclaim", json.dumps(self.ledger()["handoff-build"]["history"]))
        self.assert_no_done_phase_without_evidence()
        master1 = self.proj / state["versions"][0]["master"]
        self.assertTrue(master1.is_file())
        probe = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height:format=duration",
                                           "-of", "json", master1], capture_output=True, text=True).stdout)
        self.assertEqual((probe["streams"][0]["width"], probe["streams"][0]["height"]), (160, 90))
        self.assertAlmostEqual(float(probe["format"]["duration"]), 6.0, delta=0.2)
        self.assertEqual(self.js(s3, "status")["lifecycle"], "editing")

        # 8. the rough cut is approved by the director (a recorded decision), then the review opens
        out = self.sx(s3, "approve", "rough-cut", "--by", "Test Director", "--basis", "synthetic: the rough cut works for me")
        self.assertIn("a record of the director's word, not proof", out)
        out = self.sx(s3, "run")
        self.assertEqual(self.ledger()["handoff-build"]["status"], "done")          # the approval closes the phase
        self.assertIn("an independent review", out)
        self.assertEqual(self.js(s3, "status")["lifecycle"], "review")
        self.sx(s3, "revise", "--none", "--by", "Test Director", "--basis", "synthetic: nothing more", rc=1)   # review comes first
        record = self.proj / "editing" / "review-record.json"
        self.fill_review(record, "Independent Reviewer")

        # 9. revision round 1: the director asks for a change; it joins the requirements ledger; the production changes
        out = self.sx(s3, "run")
        self.assertIn("director's decision", out)
        out = self.sx(s3, "revise", "--note", "shorten the market clip to two seconds", "--kind", "pacing", "--by", "Test Director",
                      "--basis", "synthetic: the market is too long")
        self.assertIn("changes requested", out)
        brief = json.loads((self.proj / "editing" / "brief.json").read_text())
        self.assertTrue(any("market" in i["text"] for i in brief["requirements"]["items"]))
        self.shorten_market()
        out = self.sx(s3, "run")
        self.assertIn("v02", out)
        state = json.loads((self.proj / ".film-editor" / "handoff" / "state.json").read_text())
        self.assertEqual([v["n"] for v in state["versions"]], [1, 2])
        names = sorted(self.ledger())
        self.assertIn("handoff-plan-2", names, "a changed production must be checked again, not assumed")
        self.assertIn("handoff-build-2", names)
        self.assertEqual([n for n in names if n.startswith("handoff-discovery")], ["handoff-discovery"])
        phases, d = self.phases(s3)
        self.assertFalse(phases["review"]["done"], "the review of v01 must not stand for v02")
        self.assertTrue((self.proj / "editing" / "review-history").is_dir(), "the review of v01 was not kept")
        self.assertEqual(d["lifecycle"], "review")

        # 10. review and decision on v02, export QA, then the delivery package is the agent's to assemble
        self.fill_review(record, "Independent Reviewer")
        out = self.sx(s3, "run")
        self.assertIn("director's decision on v02", out)
        self.sx(s3, "revise", "--none", "--by", "Test Director", "--basis", "synthetic: that is the cut")
        out = self.sx(s3, "run")
        self.assertIn("export-qa: export QA passed", out)
        self.assertIn("assemble the delivery package", out)
        qa = self.proj / "exports" / "qa" / "Summer Film v02.qa.json"
        self.assertEqual(json.loads(qa.read_text())["sha256"], sha(self.proj / state["versions"][1]["master"]))
        last = json.loads((self.proj / ".film-editor" / "retention" / "files-last.json").read_text())
        self.assertEqual((last["trigger"], last["version"], last["mode"]), ("export-qa", 2, "report"))
        status = self.sx(s3, "status")
        self.assertIn("file retention (last checkpoint: export-qa v2", status)
        # the guided checkpoint proves the built editions' dependencies (independent_retention_proof); Director mode
        # still only reports, so nothing is held
        self.assertTrue(last["dependency_proof"]["ok"], last["dependency_proof"])
        self.assertEqual((last["requested_mode"], last["held"]), ("report", 0))
        self.assertIn("independent dependencies verified", status)
        # the built Kdenlive project's media inventory is read, so its dependencies no longer block the storage engine
        self.assertNotIn("independent editor project dependencies are unverified", status)
        self.assertIn("retention: no superseded edition beyond the latest validated version and one rollback", status)
        self.assertNotIn("choose a look", status)
        self.assertIn("delivery", self.one_next(status))
        self.assert_no_done_phase_without_evidence()

        # 11. delivery: the package is checked by delivery.py, the final film waits for the director
        self.assemble_delivery(state["versions"][1])
        out = self.sx(s3, "run")
        self.assertIn("approval of the final film", out, run_tool_check(self.proj))
        phases, d = self.phases(s3)
        self.assertTrue(phases["delivery"]["evidence"] and not phases["delivery"]["done"])
        self.assertFalse(phases["archive"]["evidence"])
        self.sx(s3, "run", "--archive-to", str(self.archive), "--dry-run")
        self.sx(s3, "approve", "final", "--by", "Test Director", "--basis", "synthetic: this is the final film")
        credits = self.proj / "exports" / "publication" / "credits.md"          # an asset rewritten after the approval
        keep = credits.read_bytes()
        credits.write_bytes(keep + b"\nRewritten after the approval.\n")
        out = self.sx(s3, "run")
        self.assertIn("approval of the final film", out)
        self.assertIn("changed since it was approved", self.sx(s3, "status"))
        credits.write_bytes(keep)

        # 12. archive: a disposable, local-only final-products archive, re-hashed against its manifest
        out = self.sx(s3, "run")
        self.assertIn("name a local folder", out)
        out = self.sx(s3, "run", "--archive-to", str(self.archive))
        self.assertIn("archived", out)
        self.assertIn("every phase is done and approved", out)
        phases, d = self.phases(s3)
        self.assertTrue(all(p["done"] for p in phases.values()), {k: p["evidence"] for k, p in phases.items() if not p["done"]})
        self.assertEqual(d["lifecycle"], "approved")
        self.assertIn("delivered and archived", d["next"])
        film = self.archive / "Summer Film"
        self.assertTrue(film.is_dir())
        import vault
        self.assertEqual(vault.verify_products(film)["status"], "verified")
        self.assertIn(sha(self.proj / state["versions"][1]["master"]),
                      {e["sha256"] for e in json.loads((film / ".provenance" / "manifest.json").read_text())["entries"]})
        manifest = json.loads((film / ".provenance" / "manifest.json").read_text())
        self.assertEqual(manifest["approved_version"], "v02", "versions.json final was not set before the archive")
        self.assertTrue((self.proj / "footage").is_dir() and self.originals == {p.name: sha(p) for p in (self.proj / "footage").iterdir()})
        self.assertNotIn("/Volumes", json.dumps(json.loads((self.proj / ".film-editor" / "handoff" / "state.json").read_text())))
        self.assert_no_done_phase_without_evidence()
        self.assertIn("reused as it stood", self.ledger()["handoff-review"].get("note", ""))     # a phase recorded after the fact says so
        self.assertNotIn("reused as it stood", self.ledger()["handoff-discovery"].get("note", ""))
        approvals = json.loads((self.proj / ".film-editor" / "handoff" / "approvals.json").read_text())["approvals"]
        self.assertEqual([a["point"] for a in approvals], ["direction", "rough-cut", "final"])

        # 13. nothing is inferred: change the production and everything that rests on it is open again
        prod = self.proj / "editing" / "production.json"
        keep = prod.read_bytes()
        prod.write_bytes(keep + b"\n")
        phases, d = self.phases(s3)
        self.assertFalse(phases["build"]["done"])
        self.assertIn("production changed after the build", phases["build"]["note"])
        self.assertFalse(any(phases[k]["done"] for k in ("review", "revision", "export-qa", "delivery", "archive")),
                         {k: phases[k]["done"] for k in phases})
        prod.write_bytes(keep)
        phases, d = self.phases(s3)
        self.assertTrue(all(p["done"] for p in phases.values()))

        # 14. a second run at the end is a no-op: nothing finished is repeated
        before = sorted(self.ledger())
        out = self.sx(s3, "run")
        self.assertIn("every phase is done and approved", out)
        self.assertEqual(sorted(self.ledger()), before)

    # -- the parts of the story that stand in for people and agents
    def fill_review(self, record, reviewer):
        doc = json.loads(record.read_text())
        doc["reviewer"] = reviewer
        for category, obs in doc["observations"].items():
            obs.update(status="pass", at=["00:00:01.0"], notes=f"{category}: looked at the synthetic cut")
        for item in (doc.get("director_requirements") or {}).values():
            item.update(status="satisfied", basis="synthetic", at=["00:00:01.0"])
        record.write_text(json.dumps(doc, indent=1))

    def shorten_market(self):
        prod = self.proj / "editing" / "production.json"
        doc = json.loads(prod.read_text())
        market = doc["clips"][1]
        market["duration_frames"] = 50
        market["out_frame"] = 50                             # the first assembly speaks in frames
        prod.write_text(json.dumps(doc, indent=1))
        pe = self.proj / "editing" / "paper-edit.md"
        pe.write_text(pe.read_text() + "\nRevision 1: the market clip is two seconds.\n")

    def assemble_delivery(self, version):
        root = self.proj
        master = root / version["master"]
        ex, th, pub = root / "exports", root / "exports" / "thumbnails", root / "exports" / "publication"
        for d in (th / "source", pub):
            d.mkdir(parents=True, exist_ok=True)
        yt = ex / "Summer Film YT.mp4"
        shutil.copy2(master, yt)
        for name, colour in (("A", "navy"), ("B", "olive")):
            ff("-i", master, "-vf", "scale=1280:720", "-frames:v", "1", "-q:v", "4", th / f"{name}.jpg")
            (th / f"{name}.jpg.json").write_text(json.dumps({"no_text": True, "text_boxes": [], "subject_boxes": []}))
        (th / "B.jpg").write_bytes((th / "B.jpg").read_bytes() + b"\x00")       # options differ
        (th / "source" / "A.json").write_text("{}")
        (pub / "title.txt").write_text("Summer Film\n")
        (pub / "description.md").write_text("A synthetic film made for a test.\n")
        (pub / "credits.md").write_text("## Music\nNone: the camera sound only.\n\n## Rights\nNo third-party material.\n")
        (root / "editing" / "review-notes.md").write_text("Independent review: ready.\n")
        pkg = {"schema": 1, "kind": "film-editor/delivery-package", "production": "Summer Film", "platforms": ["youtube"],
               "master": version["master"],
               "exports": [{"platform": "youtube", "file": "exports/Summer Film YT.mp4",
                            "qa": f"exports/qa/{master.stem}.qa.json"}],
               "youtube_thumbnail": {"file": "exports/thumbnails/A.jpg",
                                     "options": ["exports/thumbnails/A.jpg", "exports/thumbnails/B.jpg"],
                                     "sources": "exports/thumbnails/source"},
               "metadata": {"title": "exports/publication/title.txt", "description": "exports/publication/description.md",
                            "credits": "exports/publication/credits.md"},
               "editable_project": os.path.relpath(version["editable_project"], root),
               "creative_review": {"file": "editing/review-notes.md", "reviewer": "Independent Reviewer",
                                   "author": "splice.py run (the editing session)", "record": "editing/review-record.json"},
               "factual_integrity": {"not_applicable": {"reason": "synthetic film with no factual claims",
                                                        "approved_by": "Test Director", "at": "2026-12-07"}},
               "stage": "definitive"}
        (ex / "delivery.json").write_text(json.dumps(pkg, indent=1))


@unittest.skipUnless(process_identity_works(), "needs real process identity (ps is refused here): run it unsandboxed")
@unittest.skipUnless(REAL_MELT and os.access(REAL_MELT or "", os.X_OK) and shutil.which("ffmpeg"),
                     "opt-in: set SPLICE87_E2E_REAL_MELT=/path/to/melt (Kdenlive's bundled melt) to render with real MLT")
class LifecycleWithRealMelt(Lifecycle):
    """The same story, rendered by real melt: only the render is different, the interruption hooks are kept by the wrapper.
    Not part of CI (it needs Kdenlive); run it by hand and say so in the report."""
    melt, melt_env = REAL_WRAPPER, {"MELT_REAL": REAL_MELT or ""}


if __name__ == "__main__":
    unittest.main()
