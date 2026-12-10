#!/usr/bin/env python3
"""Song manifest: schema, lyric matching, whisper.cpp wrapper (a fake whisper-cli), title consistency across plans.
Synthetic songs and plans only.

    python3 tests/test_song_manifest.py
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
import song_manifest as M  # noqa: E402

SCRIPT = SKILL / "scripts" / "song_manifest.py"
LYRICS = {
    "Paper Lanterns": "we hang paper lanterns over the harbour wall and wait for the tide to carry them home",
    "Copper Sky": "under a copper sky the engines hum and every window keeps a little of the sun",
    "Night Ferry": "the night ferry leaves at nine with all the lights we never named",
}


def ev(t, d="observed"):
    return {"type": t, "detail": d}


def manifest():
    return {"schema": 1, "kind": M.KIND,
            "songs": [{"title": "Paper Lanterns", "aliases": ["Lanterns"]}, {"title": "Copper Sky"},
                      {"title": "Night Ferry"}],
            "clips": [{"src": "concert_a.mov", "segments": [
                {"src_in": 0, "src_out": 200, "song": "Paper Lanterns", "status": "verified", "confidence": 0.95,
                 "evidence": [ev("lyrics", "chorus words"), ev("setlist", "opener on the printed setlist")]},
                {"src_in": 200, "src_out": 400, "song": "Copper Sky", "status": "probable", "confidence": 0.6,
                 "evidence": [ev("melody", "riff hummed back")]},
                {"src_in": 400, "src_out": 500, "song": None, "status": "unresolved", "confidence": 0.2,
                 "evidence": [ev("tempo", "about 120 BPM")], "candidates": ["Night Ferry"]}]},
                      {"src": "crowd/phone_b.mp4", "segments": [
                {"src_in": 10, "src_out": 90, "song": "Paper Lanterns", "status": "verified", "confidence": 0.9,
                 "evidence": [ev("chronology", "filmed during the opener"), ev("lyrics", "singalong")]}]}]}


def plan(titles, audio, video=()):
    return {"size": [1920, 1080], "fps": 30, "titles": titles, "audio": audio, "video": list(video)}


class Schema(unittest.TestCase):
    def test_fixture_is_valid(self):
        self.assertEqual(M.validate(manifest()), [])

    def test_rules(self):
        def errs(mutate):
            d = manifest()
            mutate(d["clips"][0]["segments"])
            return " | ".join(M.validate(d))
        self.assertIn("2 independent evidence types", errs(lambda s: s[0].update(evidence=[ev("lyrics")])))
        self.assertIn("confidence >= 0.8", errs(lambda s: s[0].update(confidence=0.5)))
        self.assertIn("names its song", errs(lambda s: s[1].update(song=None)))
        self.assertIn("needs evidence", errs(lambda s: s[1].update(evidence=[])))
        self.assertIn("names no song", errs(lambda s: s[2].update(song="Night Ferry")))
        self.assertIn("status must be", errs(lambda s: s[2].update(status="maybe")))
        self.assertIn("evidence[0].type", errs(lambda s: s[1].update(evidence=[ev("vibes")])))
        self.assertIn("needs a detail", errs(lambda s: s[1].update(evidence=[{"type": "melody", "detail": " "}])))
        self.assertIn("overlaps", errs(lambda s: s[1].update(src_in=150)))
        self.assertIn("src_in < src_out", errs(lambda s: s[1].update(src_out=200)))
        self.assertIn("not in songs[]", errs(lambda s: s[1].update(song="Unknown Song")))
        self.assertIn("confidence must be", errs(lambda s: s[1].update(confidence=1.5)))
        d = manifest()
        d["clips"].append({"src": "concert_a.mov", "segments": []})
        self.assertTrue(any("listed twice" in e for e in M.validate(d)))
        self.assertTrue(M.validate({"schema": 1, "kind": "other", "clips": []}))

    def test_cli_validate(self):
        with tempfile.TemporaryDirectory() as t:
            good, bad = Path(t) / "g.json", Path(t) / "b.json"
            good.write_text(json.dumps(manifest()))
            d = manifest()
            d["clips"][0]["segments"][0]["confidence"] = 0.1
            bad.write_text(json.dumps(d))
            r = subprocess.run([sys.executable, str(SCRIPT), "validate", str(good)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            r = subprocess.run([sys.executable, str(SCRIPT), "validate", str(bad)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 2)
            self.assertIn("confidence >= 0.8", r.stdout)


class Lyrics(unittest.TestCase):
    def test_misheard_transcript_still_ranks_the_right_song_first(self):
        heard = "we hang paper lantern over the harbor wall and wait for the type"
        ranked = M.rank_candidates(heard, LYRICS)
        self.assertEqual(ranked[0]["song"], "Paper Lanterns")
        self.assertGreater(ranked[0]["score"], 0.6)
        self.assertLess(ranked[1]["score"], 0.3)

    def test_accents_and_case_fold(self):
        self.assertEqual(M.norm("Canción  DEL Mar!"), "cancion del mar")
        self.assertEqual(M.lyric_score("CANCION del mar", "la canción del mar"), M.lyric_score("cancion del mar", "la cancion del mar"))
        self.assertGreater(M.lyric_score("CANCION del mar", "la canción del mar"), 0.45)
        self.assertEqual(M.lyric_score("", "x"), 0.0)

    def test_whisper_command_uses_the_configured_model(self):
        cmd = M.whisper_command("/t/w.wav", "/t/w", "/models/m.bin", "es")
        self.assertEqual(cmd[:3], ["whisper-cli", "-m", "/models/m.bin"])
        self.assertIn("-oj", cmd)
        self.assertEqual(cmd[cmd.index("-l") + 1], "es")
        self.assertEqual(M.DEFAULT_MODEL, "models/ggml-large-v3-turbo.bin")   # under the data home

    def test_missing_model_is_a_clear_error(self):
        with self.assertRaisesRegex(M.ManifestError, "whisper model not found"):
            M.transcribe_window("clip.mov", 0, 5, model="/nonexistent/model.bin")


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class FakeWhisper(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp(prefix="fe-whisper-test-"))
        self.addCleanup(shutil.rmtree, self.t, True)
        self.clip = self.t / "clip.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                        str(self.clip)], check=True)
        self.model = self.t / "ggml-test.bin"
        self.model.write_bytes(b"not a real model")
        self.cli = self.t / "whisper-cli"
        self.cli.write_text("#!/usr/bin/env python3\n"
                            "import json, os, sys, wave\n"
                            "a = sys.argv\n"
                            "w = wave.open(a[a.index('-f') + 1])\n"
                            "assert w.getframerate() == 16000 and w.getnchannels() == 1\n"
                            "secs = w.getnframes() / 16000\n"
                            "open(a[a.index('-of') + 1] + '.json', 'w').write(json.dumps({'transcription': [\n"
                            "  {'text': os.environ['FAKE_TRANSCRIPT']}, {'text': ' (%.1f s)' % secs}]}))\n")
        self.cli.chmod(self.cli.stat().st_mode | stat.S_IEXEC)

    def test_windows_are_extracted_transcribed_and_matched(self):
        os.environ["FAKE_TRANSCRIPT"] = "under a coper sky the engine hum"
        self.addCleanup(os.environ.pop, "FAKE_TRANSCRIPT", None)
        res = M.lyrics_evidence(self.clip, [(1.0, 3.0), (3.0, 6.0)], LYRICS, model=self.model, binary=str(self.cli))
        self.assertEqual([r["transcript"] for r in res],
                         ["under a coper sky the engine hum (2.0 s)", "under a coper sky the engine hum (3.0 s)"])
        self.assertEqual(res[0]["candidates"][0]["song"], "Copper Sky")
        self.assertEqual(res[0]["evidence"]["type"], "lyrics")
        self.assertIn("Copper Sky", res[0]["evidence"]["detail"])

    def test_cli_transcribe_json(self):
        cands = self.t / "lyrics.json"
        cands.write_text(json.dumps(LYRICS))
        r = subprocess.run([sys.executable, str(SCRIPT), "transcribe", str(self.clip), "--in", "0", "--out", "2",
                            "--candidates", str(cands), "--model", str(self.model), "--json"],
                           capture_output=True, text=True,
                           env={**os.environ, "FILM_EDITOR_WHISPER_CLI": str(self.cli),
                                "FAKE_TRANSCRIPT": "the night ferry leaves at nine"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)[0]["candidates"][0]["song"], "Night Ferry")
        self.assertFalse((self.t / ".film-editor").exists(), "without --project nothing is recorded")

    def test_cli_transcribe_records_the_model_for_the_production(self):
        project = self.t / "film"
        project.mkdir()
        r = subprocess.run([sys.executable, str(SCRIPT), "transcribe", str(self.clip), "--in", "0", "--out", "2",
                            "--model", str(self.model), "--project", str(project), "--json"],
                           capture_output=True, text=True,
                           env={**os.environ, "FILM_EDITOR_WHISPER_CLI": str(self.cli), "FAKE_TRANSCRIPT": "words"})
        self.assertEqual(r.returncode, 0, r.stderr)
        entries = json.loads((project / ".film-editor" / "model_provenance.json").read_text())["entries"]
        self.assertEqual([(e["file"], e["size"], e["sha256"], e["source"], e["used_by"]) for e in entries],
                         [("ggml-test.bin", len(b"not a real model"), hashlib.sha256(b"not a real model").hexdigest(),
                           "user-supplied, unverified", ["song_manifest"])])


class Consistency(unittest.TestCase):
    def test_chapter_title_and_repeated_source_ranges_respect_plan_bounds(self):
        clip = {"kind": "clip", "src": "concert_a.mov", "t0": 0, "t1": 2, "sourceIn": 10}
        edit = plan([{"song": "Paper Lanterns", "t0": 3, "t1": 6}], [], [clip, dict(clip, t0=2, t1=4)])
        edit["markers"] = [{"type": "chapter", "time": 4}]
        findings = M.check(manifest(), {"Synthetic": edit})
        self.assertEqual({p["kind"] for p in findings}, {"chapter-bounds", "title-bounds", "duplicate-range"})
        edit["titles"][0]["t1"] = 4
        edit["markers"][0]["time"] = 3
        edit["video"][1]["repeat_reason"] = "intentional callback"
        edit["video"].reverse()
        edit["_packages"] = [("graphic", {"graphics_layers": [{"role": "outro", "seq_in": 4, "seq_out": 6}]})]
        edit["markers"].append({"type": "chapter", "time": 5})
        self.assertEqual(M.check(manifest(), {"Synthetic": edit}), [])

    spine = [{"src": "concert_a.mov", "t0": 0, "t1": 100, "sourceIn": 150, "role": "spine"}]

    def kinds(self, plans):
        return sorted(p["kind"] for p in M.check(manifest(), plans))

    def test_correct_titles_pass(self):
        p = plan([{"song": "Paper Lanterns", "t0": 2, "t1": 4}, {"song": "Lanterns", "t0": 10, "t1": 12}], self.spine)
        self.assertEqual(M.check(manifest(), {"YT": p}), [])

    def test_title_over_another_song_is_a_mismatch(self):
        p = plan([{"song": "Night Ferry", "t0": 10, "t1": 12}], self.spine)        # source 161 s: Paper Lanterns
        [pr] = M.check(manifest(), {"YT": p})
        self.assertEqual(pr["kind"], "mismatch")
        self.assertEqual(pr["manifest_song"], "Paper Lanterns")
        self.assertEqual(pr["src_time"], 160.0)                          # the title's whole span is checked

    def test_unresolved_and_probable(self):
        late = [{"src": "concert_a.mov", "t0": 0, "t1": 60, "sourceIn": 400}]
        self.assertEqual(self.kinds({"A": plan([{"song": "Night Ferry", "t0": 5, "t1": 7}], late)}), ["unresolved"])
        mid = plan([{"song": "Copper Sky", "t0": 60, "t1": 62}], self.spine)      # source 211 s: probable
        self.assertEqual(self.kinds({"A": mid}), ["probable"])
        self.assertEqual(M.check(manifest(), {"A": mid}, allow_probable=True), [])

    def test_no_audio_unknown_clip_and_gap(self):
        self.assertEqual(self.kinds({"A": plan([{"song": "Copper Sky", "t0": 200, "t1": 202}], self.spine)}),
                         ["no-audio"])
        other = [{"src": "unknown.mov", "t0": 0, "t1": 10}]
        self.assertEqual(self.kinds({"A": plan([{"song": "Copper Sky", "t0": 1, "t1": 2}], other)}), ["unknown-clip"])
        gap = [{"src": "crowd/phone_b.mp4", "t0": 0, "t1": 20, "sourceIn": 0}]
        self.assertEqual(self.kinds({"A": plan([{"song": "Paper Lanterns", "t0": 1, "t1": 3}], gap)}), ["no-segment"])

    def test_same_segment_titled_differently_in_two_sequences(self):
        yt = plan([{"song": "Paper Lanterns", "t0": 2, "t1": 4}], self.spine)
        reel = plan([{"song": "Copper Sky", "t0": 1, "t1": 3}],
                    [{"src": "concert_a.mov", "t0": 0, "t1": 30, "sourceIn": 20}])
        probs = M.check(manifest(), {"YT": yt, "Reel": reel})
        self.assertEqual(sorted(p["kind"] for p in probs), ["inconsistent", "mismatch"])
        inc = next(p for p in probs if p["kind"] == "inconsistent")
        self.assertEqual({t["sequence"] for t in inc["titles"]}, {"YT", "Reel"})

    def test_titles_from_graphics_and_video_items_and_linked_clip_audio(self):
        p = {"size": [1080, 1920],
             "graphics": [{"song": "Night Ferry", "seq_in": 1, "seq_out": 3}],
             "video": [{"kind": "clip", "src": "crowd/phone_b.mp4", "t0": 0, "t1": 30, "sourceIn": 20},
                       {"kind": "img", "src": "title.png", "song": "Paper Lanterns", "t0": 5, "t1": 7}]}
        probs = M.check(manifest(), {"Reel": p})
        self.assertEqual([(x["kind"], x.get("where")) for x in probs], [("mismatch", "graphics[0]"), ("inconsistent", None)])

    def test_cli_check_and_export_check(self):
        with tempfile.TemporaryDirectory() as t:
            mf, p1 = Path(t) / "songs.json", Path(t) / "yt.json"
            mf.write_text(json.dumps(manifest()))
            p1.write_text(json.dumps(dict(plan([{"song": "Night Ferry", "t0": 10, "t1": 12}], self.spine), name="YT v03")))
            r = subprocess.run([sys.executable, str(SCRIPT), "check", "--manifest", str(mf), "--plan", str(p1)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("MISMATCH", r.stdout)
            lines = M.export_check(mf, [p1])
            self.assertEqual(len(lines), 1)
            self.assertTrue(lines[0].startswith("YT v03: 'Night Ferry'"))



class SecondReview(unittest.TestCase):
    """Independent review of 1.8.0: one case per finding."""
    spine = [{"src": "concert_a.mov", "t0": 0, "t1": 100, "sourceIn": 150, "role": "spine"}]

    def test_1_package_spec_title_layers_are_read_and_zero_titles_is_a_problem(self):
        with tempfile.TemporaryDirectory() as t:
            plan, pkg = Path(t) / "yt.json", Path(t) / "titles.json"
            plan.write_text(json.dumps({"name": "YT", "size": [1920, 1080], "audio": self.spine}))
            pkg.write_text(json.dumps({"graphics_layers": [
                {"file": "t1.mov", "role": "title", "song": "Night Ferry", "seq_in": 10, "seq_out": 12},
                {"file": "t2.mov", "role": "title", "start": 2, "end": 4, "text": "Paper Lanterns"},
                {"file": "t3.mov", "role": "song-title", "seq_in": 20, "seq_out": 22},
                {"file": "bg.mov", "role": "background", "seq_in": 0, "seq_out": 90}]}))
            probs = M.check(manifest(), M.load_plans([plan], {str(plan): [pkg]}))
            kinds = sorted(p["kind"] for p in probs)
            self.assertEqual(kinds, ["inconsistent", "mismatch", "unrecorded-title"], probs)   # both titles sit on one segment
            self.assertEqual(M.check(manifest(), M.load_plans([plan]))[0]["kind"], "no-titles")
            self.assertEqual(M.check(manifest(), M.load_plans([plan]), allow_no_titles=True), [])
            r = subprocess.run([sys.executable, str(SCRIPT), "check", "--manifest", "/dev/null", "--pkg", str(pkg)],
                               capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0)

    def test_4_clips_with_the_same_name_in_two_folders_are_not_confused(self):
        d = manifest()
        d["clips"].append({"src": "cam2/concert_a.mov", "segments": []})
        d["clips"][0]["src"] = "cam1/concert_a.mov"
        p = plan([{"song": "Paper Lanterns", "t0": 2, "t1": 4}], self.spine)
        self.assertEqual([x["kind"] for x in M.check(d, {"A": p})], ["ambiguous-clip"])
        p["audio"][0]["src"] = "cam1/concert_a.mov"
        self.assertEqual(M.check(d, {"A": p}), [])

    def test_5_every_segment_under_the_title_is_checked(self):
        p = plan([{"song": "Paper Lanterns", "t0": 45, "t1": 55}], self.spine)      # source 195-205: crosses into Copper Sky
        kinds = [x["kind"] for x in M.check(manifest(), {"A": p}, allow_probable=True)]
        self.assertEqual(kinds, ["mismatch"])
        two = plan([{"song": "Paper Lanterns", "t0": 8, "t1": 12}],
                   [{"src": "concert_a.mov", "t0": 0, "t1": 10, "sourceIn": 150},
                    {"src": "concert_a.mov", "t0": 10, "t1": 20, "sourceIn": 410}])      # second item: unresolved
        self.assertIn("unresolved", [x["kind"] for x in M.check(manifest(), {"A": two})])

    def test_6_songs_list_required_and_short_transcripts_weak(self):
        d = manifest()
        d["songs"] = []
        self.assertTrue(any("songs[] is empty" in e for e in M.validate(d)))
        self.assertLess(M.lyric_score("harbour", LYRICS["Paper Lanterns"]), 0.25)
        self.assertGreater(M.lyric_score("we hang paper lanterns over the harbour wall", LYRICS["Paper Lanterns"]), 0.8)



if __name__ == "__main__":
    unittest.main(verbosity=2)
