#!/usr/bin/env python3
"""Review gate and lesson register (scripts/review_gate.py). Synthetic media only; ffmpeg for the measured test.

    python3 tests/test_review_gate.py
"""
import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(SKILL / "tests"))
from fe_testkit import ModuleEnv  # noqa: E402
HOME = Path(tempfile.mkdtemp(prefix="fe-review-gate-home-"))
ModuleEnv(FILM_EDITOR_HOME=HOME).install(globals())
import review_gate as G  # noqa: E402

FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")
CLEAN = {"verify_export": {"verdict": "PASS", "fails": []}, "audio_qa": {"summary": {}, "whole_file_high": []},
         "flags": []}
EVIDENCE = "listened on headphones; at 0:03 the hook lands on the door slam, clean"


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        try:
            rc = G.main([str(a) for a in argv])
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else 1
    return rc, out.getvalue()


def make_media(path, seconds=4.0):
    if FFMPEG:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"testsrc2=size=320x180:rate=30:duration={seconds}", "-f", "lavfi", "-i",
                        f"sine=frequency=440:sample_rate=48000:duration={seconds}", "-shortest",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)], check=True)
    else:
        path.write_bytes(b"synthetic export " + str(seconds).encode())
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="fe-review-gate-prod-")) / "Film A"
        (self.root / "editing").mkdir(parents=True)
        (self.root / "editing" / "brief.json").write_text(json.dumps({"production": "Film A"}))
        for f in ("lessons.json", "review-gate-events.jsonl"):
            (HOME / f).unlink(missing_ok=True)
        self.assertEqual(run("lessons", "init")[0], 0)
        self.proof = make_media(self.root / "proof.mp4", 4)
        self.cut = make_media(self.root / "cut.mp4", 6)

    def gate(self, export, kind, measured=CLEAN, **kw):
        return G.evaluate(self.root, export, kind, measured=measured, **kw)

    def attest_all(self, export, kind):
        for l in G.applicable(G.load_register(), "Film A", kind):
            if l["check"] == "attest":
                self.assertEqual(run("attest", "--project", self.root, "--export", export, "--lesson", l["id"],
                                     "--evidence", EVIDENCE)[0], 0)

    def pass_proof(self, covers="hook,story,music,identity"):
        """Gate the proof to PASS and record the director's approval (the record the CLI would write)."""
        self.attest_all(self.proof, "proof")
        rec = self.gate(self.proof, "proof")
        self.assertEqual(rec["verdict"], "PASS", rec["missing"])
        G.write_atomic(G.gate_record_path(self.root, rec["sha256"], "proof"), json.dumps(rec))
        rc, out = run("approve-proof", "--project", self.root, "--export", self.proof, "--by", "director",
                      "--basis", "yes, this is the film", "--covers", covers, "--scope", "Film A; YouTube; 8 min")
        self.assertEqual(rc, 0, out)


class ProofBeforeProduction(Base):
    def test_cut_is_refused_without_an_approved_proof(self):
        self.attest_all(self.cut, "cut")
        rec = self.gate(self.cut, "cut")
        self.assertEqual(rec["verdict"], "REFUSED")
        self.assertTrue(any("no approved proof" in m for m in rec["missing"]), rec["missing"])
        self.assertTrue(any("scope is not frozen" in m for m in rec["missing"]))

    def test_proof_approval_needs_a_passing_proof_gate(self):
        rc, out = run("approve-proof", "--project", self.root, "--export", self.proof, "--by", "director",
                      "--basis", "ok", "--covers", "hook,music,identity", "--scope", "x")
        self.assertEqual(rc, 2)
        self.assertIn("no passing gate record", out)

    def test_partial_coverage_still_refuses_and_names_what_is_missing(self):
        self.pass_proof(covers="hook,music")
        self.attest_all(self.cut, "cut")
        rec = self.gate(self.cut, "cut")
        self.assertEqual(rec["verdict"], "REFUSED")
        self.assertTrue(any("identity" in m for m in rec["missing"]), rec["missing"])

    def test_full_flow_passes(self):
        self.pass_proof()
        self.attest_all(self.cut, "cut")
        rec = self.gate(self.cut, "cut")
        self.assertEqual(rec["verdict"], "PASS", rec["missing"])

    def test_the_story_is_part_of_the_proof_but_older_approvals_keep_their_word(self):
        """31 of 54 full exports of one film were of premises later rejected: a proof of the hook alone hid that."""
        self.pass_proof(covers="hook,music,identity")
        self.attest_all(self.cut, "cut")
        self.assertTrue(any("covers: story" in m for m in self.gate(self.cut, "cut")["missing"]))
        doc = G.proofs(self.root)
        for a in doc["approvals"]:
            del a["asked"]                                # as recorded before the story was asked for
        doc["approvals"].append({**doc["approvals"][0], "covers": ["music"], "asked": G.SINCE_STORY})
        G.save_proofs(self.root, doc)
        self.assertEqual(self.gate(self.cut, "cut")["verdict"], "PASS")

    def test_picture_faults_are_looked_at_before_the_director_sees_them(self):
        self.pass_proof()
        self.attest_all(self.cut, "cut")
        found = {**CLEAN, "picture_qa": {"notes": 2, "report": "x"}, "flags": [
            {"t": 2.0, "t_end": 2.4, "kind": "panel-black", "detail": "right 50% of the frame is black", "sense": "look"}]}
        rec = self.gate(self.cut, "cut", measured=found)
        self.assertEqual(len(rec["missing"]), 1)
        self.assertTrue(rec["missing"][0].startswith("look at 0:02"), rec["missing"])
        run("attest", "--project", self.root, "--export", self.cut, "--flag", "2.0", "--evidence",
            "at 0:02 listened twice on headphones, nothing wrong there")
        self.assertEqual(self.gate(self.cut, "cut", measured=found)["verdict"], "REFUSED", "listening is not looking")
        run("attest", "--project", self.root, "--export", self.cut, "--look", "2.0", "--evidence",
            "at 0:02 the panel is a deliberate wipe, seen frame by frame")
        blind = {**CLEAN, "picture_qa": {"vision": False}}
        self.assertTrue(any("NOT CHECKED" in n for n in self.gate(self.cut, "cut", measured=blind)["notes"]))
        self.assertEqual(self.gate(self.cut, "cut", measured=found)["verdict"], "PASS")
        failed = {**CLEAN, "picture_qa": {"error": "no decoder"}}
        self.assertTrue(any("picture not examined" in m for m in self.gate(self.cut, "cut", measured=failed)["missing"]))

    def test_a_long_file_is_not_a_proof(self):
        if not FFMPEG:
            self.skipTest("ffprobe needed for durations")
        self.attest_all(self.cut, "proof")
        rec = self.gate(self.cut, "proof", proof_max=5)
        self.assertTrue(any("a proof is short" in m for m in rec["missing"]), rec["missing"])

    def test_unknown_duration_is_not_a_short_proof(self):
        """No ffprobe (or not media): the length check refuses instead of waving the file through."""
        self.attest_all(self.proof, "proof")
        with mock.patch.object(G, "duration", lambda p: None):
            rec = self.gate(self.proof, "proof")
            self.assertEqual(rec["verdict"], "REFUSED")
            self.assertTrue(any("duration could not be read" in m for m in rec["missing"]), rec["missing"])
            rc, out = run("waive-proof", "--project", self.root, "--by", "director", "--reason", "deadline",
                          "--proof", self.proof, "--scope", "x")
            self.assertEqual(rc, 2)
            self.assertIn("could not be read", out)

    def test_approving_a_missing_proof_is_a_message(self):
        rc, _ = run("approve-proof", "--project", self.root, "--export", self.root / "nope.mp4", "--by", "d",
                    "--basis", "ok", "--covers", "hook", "--scope", "x")
        self.assertEqual(rc, 1)

    def test_waiver_still_names_a_short_proof_and_is_shown(self):
        rc, out = run("waive-proof", "--project", self.root, "--by", "director", "--reason", "deadline",
                      "--proof", self.root / "missing.mp4", "--scope", "x")
        self.assertEqual(rc, 2)
        self.assertIn("still names a short proof", out)
        rc, out = run("waive-proof", "--project", self.root, "--by", "director", "--reason", "deadline",
                      "--proof", self.proof, "--scope", "Film A; YouTube")
        self.assertEqual(rc, 0, out)
        self.attest_all(self.cut, "cut")
        rec = self.gate(self.cut, "cut")
        self.assertEqual(rec["verdict"], "PASS", rec["missing"])
        self.assertTrue(any("PROOF WAIVED" in n for n in rec["notes"]))


class MeasuredIsNotHeard(Base):
    def test_every_high_audio_flag_needs_a_listening_note(self):
        flagged = dict(CLEAN, flags=[{"t": 2.5, "t_end": 3.0, "kind": "jump", "detail": "+7 LU entry"}])
        self.attest_all(self.proof, "proof")
        rec = self.gate(self.proof, "proof", measured=flagged)
        self.assertTrue(any(m.startswith("listen at 0:02.5") for m in rec["missing"]), rec["missing"])
        rc, _ = run("attest", "--project", self.root, "--export", self.proof, "--flag", "3.4",
                    "--evidence", "at 0:03 the music enters on the downbeat; designed, not a fault")
        self.assertEqual(rc, 0)
        self.assertEqual(self.gate(self.proof, "proof", measured=flagged)["verdict"], "PASS")

    def test_thin_or_untimed_evidence_is_refused(self):
        for text in ("checked", "listened to it all carefully and it sounds good to me"):
            rc, out = run("attest", "--project", self.root, "--export", self.proof, "--lesson", "L01",
                          "--evidence", text)
            self.assertEqual(rc, 2, text)
            self.assertIn("REFUSED", out)

    def test_attestations_bind_to_the_exact_export(self):
        self.attest_all(self.proof, "proof")
        self.assertEqual(self.gate(self.proof, "proof")["verdict"], "PASS")
        with open(self.proof, "ab") as f:
            f.write(b"\0")                                   # one changed byte: a different export
        rec = self.gate(self.proof, "proof")
        self.assertEqual(rec["verdict"], "REFUSED")
        self.assertTrue(any(m.startswith("L01") for m in rec["missing"]))

    def test_unmeasured_never_passes(self):
        self.attest_all(self.proof, "proof")
        rec = self.gate(self.proof, "proof", measured=None, skip_measure="no ffmpeg on this host")
        self.assertEqual(rec["verdict"], "REFUSED")

    def test_a_failed_tool_never_reads_an_earlier_report(self):
        """The measurement folder is keyed by the export's bytes, not the platform: a report left by an earlier run
        must not stand in for a tool that failed this time."""
        out = self.root / "m"
        for sub, name in (("verify", "proof.qa.json"), ("audio", "proof.audio-qa.json")):
            (out / sub).mkdir(parents=True)
        (out / "verify" / "proof.qa.json").write_text(json.dumps({"verdict": "PASS", "results": []}))
        (out / "audio" / "proof.audio-qa.json").write_text(json.dumps({"summary": {}, "problems": [],
                                                                       "whole_file": []}))
        with mock.patch.object(G, "run_tool", lambda args, timeout: (1, "crashed")):
            m = G.measure(self.proof, out, "youtube")
        self.assertEqual(m["verify_export"]["verdict"], "ERROR")
        self.assertIn("error", m["audio_qa"])

    def test_declared_frame_rate_and_blacks_reach_the_technical_check(self):
        seen = []
        with mock.patch.object(G, "run_tool", lambda args, timeout: (seen.append([str(a) for a in args]), (1, ""))[1]):
            G.measure(self.proof, self.root / "m", "youtube", fps=25, black_ok=["1-2", "4-5.5"])
            G.measure(self.proof, self.root / "m", "youtube")
        verify = [a for a in seen if a[0].endswith("verify_export.py")]
        self.assertEqual(verify[0][-6:], ["--fps", "25", "--black-ok", "1-2", "--black-ok", "4-5.5"])
        self.assertNotIn("--fps", verify[1])

    def test_a_declared_black_still_needs_an_eye_on_this_export(self):
        self.pass_proof()
        self.attest_all(self.cut, "cut")
        dark = {**CLEAN, "blacks": [[2.1, 2.9]]}
        gate = lambda m=dark, **kw: self.gate(self.cut, "cut", measured=m, **kw)
        rec = gate(fps=25, black_ok=["2-3"])
        self.assertEqual(len(rec["missing"]), 1)
        self.assertTrue(rec["missing"][0].startswith("technical: declared black 2.10-2.90 s not looked at"), rec["missing"])
        run("attest", "--project", self.root, "--export", self.cut, "--flag", "2.5", "--evidence",
            "at 0:02 listened twice on headphones, nothing wrong there")
        self.assertEqual(gate(black_ok=["2-3"])["verdict"], "REFUSED", "listening is not looking")
        run("attest", "--project", self.root, "--export", self.cut, "--look", "2.5", "--evidence",
            "at 0:02 the picture fades to black before the title, as designed")
        rec = gate(fps=25, black_ok=["2-3"])
        self.assertEqual(rec["verdict"], "PASS", rec["missing"])
        self.assertEqual(rec["declared"], {"fps": 25, "black_ok": ["2-3"]})
        two = {**CLEAN, "blacks": [[2.1, 2.9], [4.0, 4.6]]}
        rec = gate(two, black_ok=["0-5.5"])
        self.assertEqual(len(rec["missing"]), 1, "one look does not cover a second black in a wide range")
        self.assertIn("4.00-4.60", rec["missing"][0])
        near = {**CLEAN, "blacks": [[2.1, 2.9], [2.95, 3.4]]}
        self.assertEqual(len(gate(near, black_ok=["2-3.5"])["missing"]), 1, "one look, one black")
        self.assertTrue(any("0.00–2.00s at the head" in n for n in
                            gate({**dark, "edges": ["0.00–2.00s at the head"]}, black_ok=["2-3"])["notes"]))
        self.assertIn("matches no black", gate(black_ok=["2-3", "4-5"])["missing"][0])
        for bad in ("3-2", "0-inf", "0-9999", "nan-3", "x"):
            with self.assertRaises(SystemExit, msg=bad):
                gate(black_ok=[bad])
        with self.assertRaises(SystemExit):
            gate(fps=0)

    @unittest.skipUnless(FFMPEG, "ffmpeg needed")
    def test_a_25_fps_film_passes_only_with_its_blacks_declared(self):
        film = self.root / "film25.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=size=1920x1080:rate=25:duration=6,drawbox=c=black:t=fill:enable='between(t,1,1.6)+between(t,3,3.6)'",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(film)], check=True)
        def fails(**kw):
            return [f for f in G.measure(film, self.root / "m25", "youtube", **kw)["verify_export"]["fails"]
                    if f.startswith(("frame rate", "black"))]
        self.assertEqual(len(fails()), 3)
        self.assertEqual(len(fails(fps=25, black_ok=["1-1.7"])), 1, "the undeclared black still fails")
        self.assertEqual(fails(fps=25, black_ok=["1-1.7", "3-3.7"]), [])
        found = G.measure(film, self.root / "m25", "youtube", fps=25, black_ok=["0.9-3.9"])["blacks"]
        self.assertEqual([round(b[0]) for b in found], [1, 3], "every black a wide range hides is reported")

    def test_technical_fail_blocks(self):
        self.attest_all(self.proof, "proof")
        bad = dict(CLEAN, verify_export={"verdict": "FAIL", "fails": ["true peak: -0.3 dBTP"]})
        rec = self.gate(self.proof, "proof", measured=bad)
        self.assertIn("technical: true peak: -0.3 dBTP", rec["missing"])
        self.assertIn({"id": "L02", "title": "Technical delivery check", "severity": "hard",
                       "check": "verify_export", "state": "measured-fail"}, rec["lessons"])


class Lessons(Base):
    def test_same_category_is_a_recurrence_not_a_new_lesson(self):
        rc, out = run("lessons", "add", "--production", "Film A", "--title", "Music jumps", "--rule", "r",
                      "--category", "music-editing")
        self.assertEqual(rc, 2)
        self.assertIn("lessons recur", out)
        self.assertEqual(run("lessons", "recur", "L09", "--production", "Film A", "--note", "jarring entry")[0], 0)
        self.assertEqual(len(G.find_lesson(G.load_register(), "L09")["recurrences"]), 1)

    def test_one_films_taste_stays_scoped_until_a_second_film_shows_it(self):
        rc, out = run("lessons", "add", "--production", "Film A", "--title", "Louder tactile typing",
                      "--rule", "typing SFX forward in the mix", "--category", "sfx-taste", "--severity", "advisory")
        self.assertEqual(rc, 0, out)
        lid = out.split()[0]
        reg = G.load_register()
        self.assertIn(lid, [l["id"] for l in G.applicable(reg, "Film A", "cut")])
        self.assertNotIn(lid, [l["id"] for l in G.applicable(reg, "Film B", "cut")])
        rc, out = run("lessons", "promote", lid, "--by", "director")
        self.assertEqual(rc, 2)
        self.assertIn("not a studio rule", out)
        run("lessons", "recur", lid, "--production", "Film B", "--note", "same need on Film B")
        self.assertEqual(run("lessons", "promote", lid, "--by", "director")[0], 0)
        self.assertIn(lid, [l["id"] for l in G.applicable(G.load_register(), "Film C", "cut")])

    def test_exemption_lifts_one_lesson_with_its_reason(self):
        self.attest_all(self.proof, "proof")
        reg = G.load_register()
        reg["lessons"].append({"id": "L90", "title": "Native project", "rule": "editable project", "category":
                               "native", "severity": "hard", "check": "attest", "applies_to": ["proof"],
                               "scope": "studio"})
        G.write_atomic(G.register_path(), json.dumps(reg))
        self.assertEqual(self.gate(self.proof, "proof")["verdict"], "REFUSED")
        run("exempt", "--project", self.root, "--lesson", "L90", "--by", "director", "--reason", "script route ok")
        rec = self.gate(self.proof, "proof")
        self.assertEqual(rec["verdict"], "PASS", rec["missing"])
        self.assertTrue(any("L90 exempt" in n for n in rec["notes"]))

    def test_stats_measure_the_learning_curve(self):
        run("lessons", "recur", "L05", "--production", "Film A", "--note", "approved icon swapped", "--date",
            "2999-01-01")
        G.write_atomic(G.register_path(), json.dumps(  # the origin is dated, so the recurrence counts after it
            {**G.load_register(), "lessons": [dict(l, origin=[{"production": "Film A", "date": "2000-01-01"}])
                                              for l in G.load_register()["lessons"]]}))
        rc, out = run("check", "--project", self.root, "--export", self.proof, "--kind", "proof",
                      "--skip-measure", "unit test")
        self.assertEqual(rc, 2)
        doc = json.loads(run("lessons", "stats", "--json")[1])
        self.assertEqual(doc["documented_but_recurring"], 1)
        self.assertEqual(doc["refusals"], 1)
        self.assertEqual(doc["productions"]["Film A"]["proof"], 1)
        self.assertGreaterEqual(next(r for r in doc["lessons"] if r["id"] == "L01")["caught_by_gate"], 1)

    def test_without_a_register_the_seed_floors_still_apply(self):
        """Before `lessons init` the gate must not run on an empty register that always passes."""
        G.register_path().unlink()
        rec = self.gate(self.proof, "proof")
        self.assertEqual(rec["verdict"], "REFUSED")
        self.assertTrue(any(m.startswith("L01") for m in rec["missing"]), rec["missing"])
        self.assertFalse(G.register_path().exists())               # reading the seed writes nothing

    def test_shipped_seed_is_valid_and_generic(self):
        seed = json.loads(G.SEED.read_text())
        G.validate_register(seed)
        self.assertTrue(all(l["scope"] == "studio" and not l["origin"] for l in seed["lessons"]))


@unittest.skipUnless(FFMPEG, "ffmpeg needed")
class MeasuredEndToEnd(Base):
    def test_real_tools_run_and_the_record_is_written(self):
        self.attest_all(self.proof, "proof")
        rc, out = run("check", "--project", self.root, "--export", self.proof, "--kind", "proof",
                      "--platform", "none", "--json")
        rec = json.loads(out)
        self.assertIsNotNone(rec["measurement"]["verify_export"]["verdict"])
        self.assertIn("summary", rec["measurement"]["audio_qa"])
        path = G.gate_record_path(self.root, rec["sha256"], "proof")
        self.assertTrue(path.is_file() and path.with_suffix(".md").is_file())
        self.assertEqual(rc, 0 if rec["verdict"] == "PASS" else 2)
        rc, out = run("status", "--project", self.root)
        self.assertIn("proof", out)


if __name__ == "__main__":
    unittest.main()
