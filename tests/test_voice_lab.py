#!/usr/bin/env python3
"""scripts/voice_lab.py: the Voice Lab library, guards and narration pipeline. Synthetic signals and the test-only
tone engine; no speech model, no real voice, nothing written outside a temporary folder. Needs ffmpeg/ffprobe.

    python3 tests/test_voice_lab.py
"""
import ast
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "voice_lab.py"
sys.path.insert(0, str(ROOT / "scripts"))
import voice_lab as vl  # noqa: E402

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
GiB = 1024 ** 3
TEST_BUDGET = 300 * 1024 ** 2   # everything one test class may hold on disk at once
MISSING_VOLUME = Path("/", "Volumes", "S87-NOT-MOUNTED-TEST")  # a production drive that is not connected


def test_root():
    """Where test artifacts go: SPLICE87_TEST_SCRATCH, else the configured Voice Lab scratch folder (on the production
    drive), else the system temp folder. On a studio machine (not CI) the internal disk is used only while it is
    above its permanent minimum; below it, the suite stops before writing anything."""
    root = os.environ.get("SPLICE87_TEST_SCRATCH")
    if not root:
        try:  # tests are isolated from the real home (splice_home); only this one path is read from it, read-only
            from splice_home import real_homes
            real = next((h / "voice-lab" / "config.json" for h in real_homes()
                         if (h / "voice-lab" / "config.json").exists()), None)
            cfg = json.loads(real.read_text()) if real else {}
            sc = cfg.get("scratch") or (str(Path(cfg["sessions"]).parent / "Scratch") if cfg.get("sessions") else "")
            parts = Path(sc).parts
            if sc and not (len(parts) >= 3 and parts[1] == "Volumes" and not Path("/Volumes", parts[2]).is_dir()):
                root = str(Path(sc) / "tests")
        except (OSError, ValueError, KeyError):
            pass
    root = Path(root or Path(tempfile.gettempdir()) / "s87-voicelab-tests")  # its own folder: never sweep all of /tmp
    root.mkdir(parents=True, exist_ok=True)
    internal = os.stat(root).st_dev == os.stat(Path.home()).st_dev
    if internal and not os.environ.get("CI"):
        free = shutil.disk_usage(root).free / GiB
        if free < vl.INTERNAL_MIN_FREE_GIB:
            raise unittest.SkipTest(f"test artifacts would go to the internal disk at {free:.0f} GiB free, below the "
                                    f"{vl.INTERNAL_MIN_FREE_GIB:g} GiB minimum: set SPLICE87_TEST_SCRATCH to a "
                                    "folder on the production drive")
    for name, size in vl.sweep_scratch(root):  # abandoned runs (killed before their cleanup) are removed here
        print(f"swept abandoned test artifacts {name} ({size / GiB:.2f} GiB)", file=sys.stderr)
    return root


def make_test_dir(prefix):
    d = Path(tempfile.mkdtemp(prefix=prefix, dir=test_root()))
    (d / ".owner.json").write_text(json.dumps({"pid": os.getpid(), "started": 0, "command": "tests"}))
    return d

SCRIPT_MD = """# Test Film

language: en

## S01 Opening
First paragraph here. It has two sentences.
[pause: 1.5]

Second paragraph, with Zyxwv in it.

## S02 Middle
A question? And an answer.
[direction: reflective]
"""


def ffmpeg(*args):
    """Fixtures are seconds long: every output is capped at 50 MB and every call at 120 s, so a mistake in a
    generator (an endless lavfi source) fails the test instead of filling the disk."""
    *opts, out = map(str, args)
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", *opts, "-fs", "50M", out], check=True, timeout=120)


def speechlike(path, secs=8, volume=0.3, noise=0.003):
    """A tone with syllable-rate tremolo over faint noise: speech-shaped enough for the level and noise checks."""
    ffmpeg("-f", "lavfi", "-i", f"sine=frequency=330:sample_rate=48000:duration={secs}",
           "-f", "lavfi", "-i", f"anoisesrc=color=pink:amplitude={noise}:sample_rate=48000:duration={secs}",
           "-filter_complex", f"[0]volume={volume},volume='if(lt(mod(t,1.25),0.8),1,0)':eval=frame,"
           "apulsator=hz=4:amount=0.6[s];[s][1]amix=inputs=2:normalize=0",
           "-ac", "1", "-c:a", "pcm_s24le", path)


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                          "stream=codec_name,sample_rate,channels", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)["streams"][0]


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe needed")
class VoiceLab(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = make_test_dir("s87-voicelab-")
        (cls.tmp / "systmp").mkdir()
        cls.env = {**os.environ, "SPLICE87_VOICE_LAB_CONFIG": str(cls.tmp / "config.json"),
                   "TMPDIR": str(cls.tmp / "systmp"),
                   "SPLICE87_VOICE_LAB_TEST": "1", "FILM_EDITOR_HOME": str(cls.tmp / "home"),
                   "FILM_EDITOR_WHISPER_CLI": str(cls.tmp / "no-whisper-cli")}
        (cls.tmp / "home").mkdir()
        cls.run_ok("init", "--library", cls.tmp / "lib", "--engine-home", cls.tmp / "eng", "--sessions",
                   cls.tmp / "sess", "--archive", cls.tmp / "archive", "--scratch", cls.tmp / "scratch",
                   "--allow-internal", "--allow-any-fs", "--internal-floor-gib", "0", "--internal-min-free-gib", "0")
        cls.run_ok("register", "--id", "TEST-001", "--owner", "Test Speaker", "--consent", "self",
                   "--consent-statement", "I authorise this synthetic voice for automated tests.", "--languages",
                   "en,es")
        cls.clean = cls.tmp / "clean.wav"
        speechlike(cls.clean)
        cls.run_ok("ingest", "--id", "TEST-001", cls.clean, "--lang", "en", "--register", "documentary",
                   "--transcript", "This is a synthetic test recording for the library.")
        cls.run_ok("clone", "--id", "TEST-001", "--profile", "documentary", "--lang", "en", "--engine", "fake")
        (cls.tmp / "script.md").write_text(SCRIPT_MD)
        (cls.tmp / "lex.json").write_text(json.dumps({"en": {"Zyxwv": "ziks wave"}}))
        cls.session = cls.tmp / "sess" / "n1"
        cls.run_ok("narrate", "--id", "TEST-001", "--profile", "documentary", "--engine", "fake", "--script",
                   cls.tmp / "script.md", "--out", cls.session, "--takes", "2", "--no-asr", "--lexicon",
                   cls.tmp / "lex.json")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def tearDown(self):
        used = vl.dir_bytes(self.tmp)
        self.assertLess(used, TEST_BUDGET, f"test artifacts hold {used / 1024 ** 2:.0f} MB, over the test budget")

    @classmethod
    def cli(cls, *args, env=None):
        return subprocess.run([sys.executable, "-I", str(SCRIPT), *map(str, args)], capture_output=True, text=True,
                              env=env or cls.env, timeout=300)

    @classmethod
    def run_ok(cls, *args):
        r = cls.cli(*args)
        assert r.returncode == 0, f"{args[0]} failed ({r.returncode}):\n{r.stdout}\n{r.stderr}"
        return r

    # ---------------------------------------------------------------- guards
    def test_register_requires_a_consent_statement(self):
        r = self.cli("register", "--id", "NOCONSENT-001", "--owner", "X", "--consent", "self", "--languages", "en")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("consent", r.stderr)
        r = self.cli("register", "--id", "OTHER-001", "--owner", "X", "--consent", "written",
                     "--consent-statement", "yes", "--languages", "en")
        self.assertEqual(r.returncode, 3, "someone else's voice needs a pointer to the signed record")

    def test_init_refuses_private_data_inside_the_repository(self):
        env = {**self.env, "SPLICE87_VOICE_LAB_CONFIG": str(self.tmp / "other-config.json")}
        r = subprocess.run([sys.executable, "-I", str(SCRIPT), "init", "--library", str(ROOT / "voice-data"),
                            "--engine-home", str(self.tmp / "eng2")], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 3)
        self.assertFalse((ROOT / "voice-data").exists())

    def test_ingest_rejects_clipping_and_noise(self):
        clipped = self.tmp / "clipped.wav"
        ffmpeg("-f", "lavfi", "-i", "sine=frequency=200:sample_rate=48000:duration=6", "-af", "volume=20",
               "-c:a", "pcm_s16le", clipped)
        r = self.cli("ingest", "--id", "TEST-001", clipped, "--lang", "en", "--transcript", "clipped")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("clipping", r.stdout)
        noisy = self.tmp / "noisy.wav"
        speechlike(noisy, volume=0.05, noise=0.2)
        r = self.cli("ingest", "--id", "TEST-001", noisy, "--lang", "en", "--transcript", "noisy")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("noisy", r.stdout)

    def test_force_never_overrides_the_checks_and_drafts_cannot_be_approved(self):
        self.run_ok("register", "--id", "NOISY-001", "--owner", "X", "--consent", "self", "--consent-statement",
                    "yes", "--languages", "en")
        noisy = self.tmp / "noisy-take.wav"
        speechlike(noisy, volume=0.05, noise=0.2)
        for extra in ([], ["--force"]):
            r = self.cli("ingest", "--id", "NOISY-001", noisy, "--lang", "en", "--transcript", "a noisy take", *extra)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertNotIn("stored", r.stdout)
        r = self.cli("ingest", "--id", "NOISY-001", noisy, "--lang", "en", "--transcript", "a noisy take",
                     "--accept-rejected")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("drafts only", r.stdout)
        seg = json.loads(self.run_ok("list", "--json", "--id", "NOISY-001").stdout)[0]
        segs = json.loads((Path(seg["path"]) / "segments.json").read_text())["segments"] if "path" in seg else None
        args = ["--id", "NOISY-001", "--profile", "natural", "--lang", "en", "--engine", "fake"]
        r = self.run_ok("clone", *args, *(["--segment", segs[0]["id"]] if segs else []))
        self.assertIn("DRAFT", r.stdout)
        vd = self.tmp / "lib" / "voices" / "NOISY-001"
        draft = json.loads((vd / "segments.json").read_text())["segments"][0]["id"]
        with self.assertRaises(vl.Refused, msg="a rejected take is never a sentence reference"):
            vl.segment_profile(vd, draft, {"id": "x", "params": {}}, {"sample_rate": 24000})
        r = self.cli("approve", *args, "--by", "X", "--scope", "tests")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("failed the checks", r.stderr)

    def test_ingest_refuses_a_language_the_voice_was_not_registered_for(self):
        r = self.cli("register", "--id", "ENONLY-001", "--owner", "X", "--consent", "self", "--consent-statement",
                     "yes", "--languages", "en")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.cli("ingest", "--id", "ENONLY-001", self.clean, "--lang", "es", "--transcript", "hola")
        self.assertEqual(r.returncode, 3)

    def test_train_is_refused_without_a_fine_tuning_route(self):
        r = self.cli("train", "--id", "TEST-001")
        self.assertEqual(r.returncode, 3)
        self.assertIn("not available", r.stderr)

    def test_clone_refused_without_the_consent_record(self):
        self.run_ok("register", "--id", "GONE-001", "--owner", "X", "--consent", "self", "--consent-statement",
                    "yes", "--languages", "en")
        self.run_ok("ingest", "--id", "GONE-001", self.clean, "--lang", "en", "--transcript", "a test")
        (self.tmp / "lib" / "voices" / "GONE-001" / "consent.md").unlink()
        r = self.cli("clone", "--id", "GONE-001", "--profile", "natural", "--lang", "en", "--engine", "fake")
        self.assertEqual(r.returncode, 3)

    def test_fake_engine_is_test_only(self):
        env = {k: v for k, v in self.env.items() if k != "SPLICE87_VOICE_LAB_TEST"}
        r = subprocess.run([sys.executable, "-I", str(SCRIPT), "clone", "--id", "TEST-001", "--profile",
                            "natural", "--lang", "en", "--engine", "fake"], capture_output=True, text=True, env=env)
        self.assertNotEqual(r.returncode, 0)

    # ---------------------------------------------------------------- library
    def test_ingest_stores_segments_and_profile_is_registered(self):
        vd = self.tmp / "lib" / "voices" / "TEST-001"
        segs = json.loads((vd / "segments.json").read_text())
        self.assertEqual(segs["segments"][0]["text"], "This is a synthetic test recording for the library.")
        st = probe(vd / segs["segments"][0]["file"])
        self.assertEqual((st["codec_name"], st["sample_rate"], st["channels"]), ("pcm_s24le", "48000", 1))
        reg = json.loads((vd / "identities.json").read_text())
        entry = reg["voices"]["TEST-001.documentary.en.fake"]
        self.assertEqual(entry["origin"], "human")
        self.assertIn("consent.md", entry["consent_record"])
        out = json.loads(self.run_ok("list", "--json").stdout)
        mine = next(v for v in out if v["id"] == "TEST-001")
        self.assertEqual(mine["profiles"][0]["status"], "not approved")

    def test_approve_binds_to_the_reference(self):
        self.run_ok("clone", "--id", "TEST-001", "--profile", "natural", "--lang", "en", "--engine", "fake")
        self.run_ok("approve", "--id", "TEST-001", "--profile", "natural", "--lang", "en", "--engine", "fake",
                    "--by", "Test Speaker", "--scope", "tests")
        out = json.loads(self.run_ok("list", "--json", "--id", "TEST-001").stdout)[0]
        status = {p["id"]: p["status"] for p in out["profiles"]}
        self.assertEqual(status["TEST-001.natural.en.fake"], "approved")

    def test_heavy_work_waits_while_the_internal_disk_is_below_its_minimum(self):
        cfg = json.loads((self.tmp / "config.json").read_text())
        cfg["internal_min_free_gib"] = 10 ** 9
        strict = self.tmp / "strict-config.json"
        strict.write_text(json.dumps(cfg))
        env = {**self.env, "SPLICE87_VOICE_LAB_CONFIG": str(strict)}
        r = self.cli("narrate", "--id", "TEST-001", "--profile", "documentary", "--engine", "fake", "--script",
                     self.tmp / "script.md", "--out", self.tmp / "sess" / "blocked", "--no-asr", env=env)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("permanent minimum", r.stderr)
        self.assertFalse((self.tmp / "sess" / "blocked").exists())
        self.assertEqual(self.cli("list", env=env).returncode, 0)

    def test_heavy_work_refuses_when_the_production_drive_is_missing(self):
        cfg = json.loads((self.tmp / "config.json").read_text())
        cfg["scratch"] = str(MISSING_VOLUME / "Voice Lab" / "Scratch")
        gone = self.tmp / "gone-config.json"
        gone.write_text(json.dumps(cfg))
        env = {**self.env, "SPLICE87_VOICE_LAB_CONFIG": str(gone)}
        for args in (("narrate", "--id", "TEST-001", "--profile", "documentary", "--engine", "fake", "--script",
                      self.tmp / "script.md", "--out", self.tmp / "sess" / "nodrive", "--no-asr"),
                     ("mic-check", "--mode", "quiet", "--seconds", "3")):
            r = self.cli(*args, env=env)
            self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
            self.assertIn("not mounted", r.stderr)
        self.assertFalse((self.tmp / "sess" / "nodrive").exists(), "no fallback output anywhere")
        self.assertFalse(MISSING_VOLUME.exists())
        r = self.cli("narrate", "--id", "TEST-001", "--profile", "documentary", "--engine", "fake", "--script",
                     self.tmp / "script.md", "--out", MISSING_VOLUME / "out", "--no-asr")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)

    def test_narration_leaves_no_temporary_files_anywhere(self):
        self.run_ok("narrate", "--id", "TEST-001", "--profile", "documentary", "--engine", "fake", "--script",
                    self.tmp / "script.md", "--out", self.tmp / "sess" / "clean-run", "--no-asr")
        self.assertEqual(list((self.tmp / "systmp").iterdir()), [], "nothing in the system temp folder")
        leftovers = [p for p in (self.tmp / "scratch").iterdir() if p.is_dir()]
        sidecars = [p for p in (self.tmp / "sess" / "clean-run").rglob("._*")]
        self.assertEqual(sidecars, [], "no exFAT '._' sidecars left next to the outputs")
        self.assertEqual(leftovers, [], "scratch folders are removed when the job ends")

    def test_a_runaway_engine_fails_the_take_without_filling_the_disk(self):
        env = {**self.env, "SPLICE87_VOICE_LAB_FAKE_RUNAWAY": "1"}
        out = self.tmp / "sess" / "runaway"
        r = self.cli("narrate", "--id", "TEST-001", "--profile", "documentary", "--engine", "fake", "--script",
                     self.tmp / "script.md", "--out", out, "--no-asr", env=env)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("runaway", r.stdout + r.stderr)
        self.assertLess(vl.dir_bytes(out), 5 * 1024 ** 2)

    def test_ingest_reads_language_and_register_from_kit_file_names(self):
        named = self.tmp / "en_reflective_07.wav"
        speechlike(named, secs=7)
        r = self.run_ok("ingest", "--id", "TEST-001", named, "--transcript", "a reflective line")
        out = json.loads(self.run_ok("list", "--json", "--id", "TEST-001").stdout)[0]
        self.assertIn("en/reflective", out["recorded_minutes"])
        odd = self.tmp / "take seven.wav"
        speechlike(odd, secs=6)
        r = self.cli("ingest", "--id", "TEST-001", odd, "--transcript", "x")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("name the file", r.stderr)

    def test_ingest_rejects_an_export_with_an_empty_stretch_and_names_a_missing_file(self):
        gap = self.tmp / "en_natural_09.wav"
        speech = self.tmp / "speech-part.wav"
        speechlike(speech, secs=6)
        ffmpeg("-f", "lavfi", "-t", "4", "-i", "anullsrc=r=48000:cl=mono", "-i", speech, "-filter_complex",
               "[0][1]concat=n=2:v=0:a=1", "-c:a", "pcm_s24le", gap)
        r = self.cli("ingest", "--id", "TEST-001", gap, "--transcript", "a take after an empty stretch")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("digital silence", r.stdout)
        r = self.cli("ingest", "--id", "TEST-001", self.tmp / "en_natural_01..wav")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no such recording", r.stderr)

    def test_notes_keep_identity_and_reviews_private_and_reach_the_audition_page(self):
        self.run_ok("note", "--id", "TEST-001", "--kind", "identity", "--lang", "en", "--text",
                    "Test accent, softened over time")
        self.run_ok("note", "--id", "TEST-001", "--kind", "review", "--lang", "en", "--engine", "fake",
                    "--verdict", "close", "--text", "close to the real voice")
        out = json.loads(self.run_ok("list", "--json", "--id", "TEST-001").stdout)[0]
        self.assertEqual(out["linguistic_identity"]["en"], "Test accent, softened over time")
        self.assertGreaterEqual(out["reviews"], 1)
        r = self.cli("note", "--id", "TEST-001", "--kind", "review", "--lang", "fr", "--text", "x")
        self.assertNotEqual(r.returncode, 0)

    # ---------------------------------------------------------------- narration
    def sess(self):
        return json.loads((self.session / "session.json").read_text())

    def test_narration_outputs_are_premiere_ready(self):
        s = self.sess()
        master = self.session / s["master"]["processed"]
        for f in [master, self.session / s["master"]["raw"], *[x for x in (self.session / "scenes" / "processed").glob("*.wav") if not x.name.startswith("._")]]:
            st = probe(f)
            self.assertEqual((st["codec_name"], st["sample_rate"], st["channels"]), ("pcm_s24le", "48000", 1), f)
        self.assertEqual(len([x for x in (self.session / "scenes" / "raw").glob("*.wav") if not x.name.startswith("._")]), 2)
        self.assertTrue(-21.5 <= s["master"]["loudness"]["integrated_lufs"] <= -18.5, s["master"]["loudness"])
        srt = (self.session / "master" / f"{s['name']}_narration.srt").read_text()
        times = [vl_time(t) for t in re.findall(r"(\d\d:\d\d:\d\d,\d\d\d)", srt)]
        self.assertEqual(times, sorted(times), "subtitle times must not go backwards")
        self.assertIn("Zyxwv", srt, "subtitles keep the script's spelling")

    def test_pauses_and_directions_are_honoured(self):
        tr = json.loads((self.session / "transcript.json").read_text())["chunks"]
        p1 = [c for c in tr if c["paragraph"] == "S01.P1"]
        p2 = [c for c in tr if c["paragraph"] == "S01.P2"]
        self.assertGreaterEqual(p2[0]["start"] - p1[-1]["end"], 1.49)
        s = self.sess()
        s02 = s["scenes"][1]["paragraphs"][0]
        self.assertEqual(s02["direction"], "reflective")
        self.assertEqual(s02["chunks"][0]["profile"], "documentary", "no reflective profile: falls back")

    def test_lexicon_changes_engine_text_only(self):
        s = self.sess()
        self.assertEqual(s["lexicon"], {"Zyxwv": "ziks wave"})
        chunk = s["scenes"][0]["paragraphs"][1]["chunks"][0]
        self.assertIn("Zyxwv", chunk["text"])
        self.assertEqual(vl.apply_lexicon(chunk["text"], s["lexicon"]), "Second paragraph, with ziks wave in it.")

    def test_performance_script_sentences_stress_and_chosen_references(self):
        segs = json.loads((self.tmp / "lib" / "voices" / "TEST-001" / "segments.json").read_text())
        seg = next(x["id"] for x in segs["segments"] if not vl.rejected_source(self.tmp / "lib" / "voices" / "TEST-001",
                                                                             x["id"]))
        perf = {"title": "Performance", "language": "en", "scenes": [{"id": "S01", "paragraphs": [{"id": "S01.P4c",
                "sentences": [{"text": "Either way, the face never moves.", "pause_after_s": 0.7},
                              {"text": "*You* do.", "pause_after_s": 1.3, "reference": seg},
                              {"text": "That is what a helmet does.", "direction": "reflective"}]}]}]}
        (self.tmp / "perf.json").write_text(json.dumps(perf))
        out = self.tmp / "sess" / "perf"
        self.run_ok("narrate", "--id", "TEST-001", "--profile", "documentary", "--engine", "fake", "--script",
                    self.tmp / "perf.json", "--out", out, "--no-asr")
        s = json.loads((out / "session.json").read_text())
        p = s["scenes"][0]["paragraphs"][0]
        self.assertEqual([c["id"] for c in p["chunks"]], ["S01.P4c.s1", "S01.P4c.s2", "S01.P4c.s3"],
                         "a performance script keeps the paragraph ID and makes one unit per sentence")
        self.assertEqual(p["text"], "Either way, the face never moves. You do. That is what a helmet does.")
        self.assertEqual(p["chunks"][1]["text"], "You do.", "subtitles and checks read the plain text")
        self.assertEqual(p["chunks"][1]["engine_text"], "YOU do.", "the engine reads the stress mark as capitals")
        self.assertEqual(p["chunks"][1]["profile"], f"documentary@{seg}")
        self.assertEqual(p["chunks"][2]["profile"], "documentary", "no reflective profile: falls back")
        ref = s["profiles"][f"documentary@{seg}"]
        self.assertTrue((self.tmp / "lib" / "voices" / "TEST-001" / ref["reference"]).exists())
        self.assertFalse(ref["approved"], "a one-off reference is never an approved profile by itself")
        tr = json.loads((out / "transcript.json").read_text())["chunks"]
        self.assertAlmostEqual(tr[1]["start"] - tr[0]["end"], 0.7, delta=0.02, msg="each sentence keeps its pause")
        self.assertAlmostEqual(tr[2]["start"] - tr[1]["end"], 1.3, delta=0.02)
        self.assertNotIn("*", (out / "master" / next(f.name for f in (out / "master").glob("*.srt"))).read_text())

    def test_reference_choice_skips_takes_that_failed_their_checks(self):
        segs = [{"id": "draft-001", "take": "draft", "lang": "en", "register": "documentary", "duration": 9.0},
                {"id": "good-001", "take": "good", "lang": "en", "register": "documentary", "duration": 12.0}]
        failed = {"draft"}
        ref, _ = vl.pick_reference([s for s in segs if s["take"] not in failed], "en", "documentary")
        self.assertEqual(ref["id"], "good-001")

    def test_prosody_reads_sentences_and_stress_marks(self):
        script = {"scenes": [{"id": "S", "paragraphs": [
            {"id": "S.P1", "sentences": [{"text": "Either way, the face never moves."}, {"text": "*You* do."}]},
            {"id": "S.P2", "text": "He let *somebody else* say it. ¿Y tú? *Tú* también."}]}]}
        got = vl.prosody_sentences(script)
        self.assertEqual([g["text"] for g in got], ["Either way, the face never moves.", "You do.",
                                                   "He let somebody else say it.", "¿Y tú?", "Tú también."])
        self.assertEqual(got[1]["emphasis"], ["You"])
        self.assertEqual(got[2]["emphasis"], ["somebody", "else"])
        self.assertEqual(got[4]["emphasis"], ["Tú"])
        self.assertEqual(vl.engine_text("*Tú* también.", "caps"), "TÚ también.")
        self.assertEqual(vl.engine_text("*Tú* también.", "none"), "Tú también.")

    def test_review_page_matches_loudness_and_saves_notes(self):
        a, b = self.tmp / "loud.wav", self.tmp / "soft.wav"
        speechlike(a, secs=4, volume=0.5)
        speechlike(b, secs=4, volume=0.05)
        spec = {"title": "T", "passages": [{"id": "p1", "title": "P", "text": "<b>x</b>",
                "genuine": {"audio": str(a)}, "variants": [{"key": "A", "label": "A", "audio": str(a)},
                                                           {"key": "B", "label": "B", "audio": str(b)}]}]}
        (self.tmp / "spec.json").write_text(json.dumps(spec))
        out = self.tmp / "sess" / "review"
        self.run_ok("review", "--spec", self.tmp / "spec.json", "--out", out)
        data = json.loads((out / "data.json").read_text())
        self.assertEqual(data["passages"][0]["text"], "&lt;b&gt;x&lt;/b&gt;", "text is escaped")
        levels = [vl.loudness(out / v["audio"])["integrated_lufs"] for v in data["passages"][0]["variants"]]
        self.assertLess(abs(levels[0] - levels[1]), 1.0, "every version plays at the same loudness")
        self.assertTrue((out / "index.html").exists())
        import threading
        import urllib.request
        port = 18000 + os.getpid() % 1000
        t = threading.Thread(target=vl.serve_review, args=(out, port), daemon=True)
        t.start()
        for _ in range(50):
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{port}/feedback", method="POST",
                                             data=json.dumps({"passage": "p1", "preferred": "B"}).encode(),
                                             headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=2)
                break
            except OSError:
                import time
                time.sleep(0.1)
        rec = json.loads((out / "feedback.jsonl").read_text().splitlines()[-1])
        self.assertEqual(rec["preferred"], "B")
        audio = data["passages"][0]["variants"][0]["audio"]
        req = urllib.request.Request(f"http://127.0.0.1:{port}/{audio}", headers={"Range": "bytes=100-199"})
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual((r.status, len(r.read())), (206, 100), "the browser can seek: A/B needs byte ranges")

    def test_regenerate_adds_takes_and_select_restores(self):
        before = self.sess()
        self.run_ok("regenerate", "--session", self.session, "--para", "S01.P2", "--takes", "1", "--seed", "5")
        after = self.sess()
        chunk = after["scenes"][0]["paragraphs"][1]["chunks"][0]
        self.assertEqual(len(chunk["takes"]), 3)
        self.assertEqual(chunk["selected"], "t3")
        untouched = after["scenes"][0]["paragraphs"][0]["chunks"][0]
        self.assertEqual(untouched["selected"], before["scenes"][0]["paragraphs"][0]["chunks"][0]["selected"])
        self.run_ok("regenerate", "--session", self.session, "--para", "S01.P2", "--select", "t1")
        self.assertEqual(self.sess()["scenes"][0]["paragraphs"][1]["chunks"][0]["selected"], "t1")
        r = self.cli("regenerate", "--session", self.session, "--para", "S01.P2", "--select", "t9")
        self.assertEqual(r.returncode, 2)

    def test_export_verifies_and_labels_synthetic_voice(self):
        dest = self.tmp / "export"
        self.run_ok("export", "--session", self.session, "--to", dest, "--name", "TESTFILM")
        meta = json.loads((dest / "TESTFILM_VO_metadata.json").read_text())
        self.assertTrue(meta["synthetic_voice"])
        self.assertEqual(len(meta["scenes"]), 2)
        for rel in meta["files"]:
            st = probe(dest / rel)
            self.assertEqual((st["codec_name"], st["sample_rate"]), ("pcm_s24le", "48000"))
        self.assertTrue((dest / "TESTFILM_VO_master.srt").exists())
        self.assertTrue((dest / "PREMIERE-IMPORT.md").exists())

    def test_audition_package_is_blind(self):
        out = self.tmp / "aud"
        self.run_ok("audition", "--id", "TEST-001", "--profiles", "documentary", "--engines", "fake", "--lang", "en",
                    "--out", out, "--no-asr")
        page = (out / "index.html").read_text()
        key = json.loads((out / ".key.json").read_text())["labels"]
        self.assertEqual(len(key), 5 + 1, "five sides plus one recorded control")
        self.assertNotIn("fake", page, "the page must not reveal which engine made a take")
        self.assertIn("recorded", {v["engine"] for v in key.values()})

    def test_archive_copies_and_verifies(self):
        self.run_ok("archive", "--id", "TEST-001")
        man = next((self.tmp / "archive" / "TEST-001").glob("*/ARCHIVE-MANIFEST.json"))
        files = json.loads(man.read_text())["files"]
        self.assertIn("voice.json", files)
        self.assertTrue((self.tmp / "lib" / "voices" / "TEST-001" / "voice.json").exists(), "library copy kept")


def vl_time(t):
    h, m, rest = t.split(":")
    s, ms = rest.split(",")
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


class Units(unittest.TestCase):
    def test_markdown_script_parsing(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.md"
            p.write_text(SCRIPT_MD)
            s = vl.parse_script(p)
        self.assertEqual([sc["id"] for sc in s["scenes"]], ["S01", "S02"])
        self.assertEqual(s["scenes"][0]["paragraphs"][0]["pause_after_s"], 1.5)
        self.assertEqual(s["scenes"][1]["paragraphs"][0]["id"], "S02.P1")
        self.assertEqual(s["language"], "en")

    def test_chunks_respect_sentences_and_length(self):
        text = " ".join(f"Sentence number {i} has exactly seven words." for i in range(12))
        chunks = vl.chunks_of(text, max_words=20)
        self.assertTrue(all(len(c.split()) <= 21 for c in chunks))
        self.assertEqual(" ".join(chunks), text)
        self.assertEqual(vl.chunks_of("¿Qué pasó? Nadie lo sabe."), ["¿Qué pasó? Nadie lo sabe."])

    def test_lexicon_matches_whole_terms(self):
        lex = {"Guy-Manuel": "Ghee Manuel", "Guy": "Gee"}
        self.assertEqual(vl.apply_lexicon("Guy-Manuel and Guy, Guyana.", lex), "Ghee Manuel and Gee, Guyana.")

    def test_engine_catalogue_is_pinned_and_licensed(self):
        cat = json.loads((ROOT / "assets" / "voice-lab" / "engines.json").read_text())
        self.assertIn(cat["default_engine"], cat["engines"])
        for name, e in cat["engines"].items():
            self.assertRegex(e["revision"], r"^[0-9a-f]{40}$", name)
            for k in ("licence_code", "licence_weights", "languages", "family", "train", "memory_gb"):
                self.assertIn(k, e, f"{name}: {k}")
            self.assertTrue({"en", "es"} <= set(e["languages"]))
        self.assertTrue(set(vl.REGISTERS) <= set(cat["profiles"]))

    def test_worker_is_valid_python_and_stays_out_of_scripts(self):
        worker = ROOT / "assets" / "voice-lab" / "worker_mlx.py"
        ast.parse(worker.read_text())
        ast.parse((ROOT / "assets" / "voice-lab" / "prosody_worker.py").read_text())
        self.assertFalse((ROOT / "scripts" / "prosody_worker.py").exists())
        self.assertFalse((ROOT / "scripts" / "worker_mlx.py").exists())

    def test_a_model_that_cannot_load_is_named_before_the_batch(self):
        spec = {"model": "org/tts", "revision": "a" * 40, "family": "qwen3"}
        with tempfile.TemporaryDirectory() as t, mock.patch.object(vl, "hf_hub_dir", lambda: Path(t)):
            snap = Path(t) / "models--org--tts" / "snapshots" / spec["revision"]
            (snap / "speech_tokenizer").mkdir(parents=True)
            (snap / "._model.safetensors").write_bytes(b"x")
            self.assertFalse(vl.model_cached(spec), "a companion file is not a model")
            (snap / "._model.safetensors").unlink()
            (snap / "model.safetensors").write_bytes(b"x")
            self.assertTrue(vl.model_cached(spec))
            self.assertIn("speech_tokenizer/ has no weights", vl.model_problem(spec))
            weights = snap / "speech_tokenizer" / "model.safetensors"
            weights.write_bytes(b"")
            self.assertIn("empty", vl.model_problem(spec))
            weights.write_bytes(b"x")
            self.assertIsNone(vl.model_problem(spec))
            (snap / "speech_tokenizer" / "._model.safetensors").write_bytes(b"x")
            self.assertIn("companion", vl.model_problem(spec))
            self.assertIn("speech_tokenizer/._model.safetensors", vl.model_problem(spec))

    def test_a_hopeless_batch_stops_early_but_one_bad_take_does_not(self):
        spec = importlib.util.spec_from_file_location("worker_mlx", ROOT / "assets" / "voice-lab" / "worker_mlx.py")
        w = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(w)
        items = [{"text": x, "ref_audio": r} for x, r in (("one", "a"), ("two", "a"), ("three", "b"))]
        bad = lambda *errors: w.hopeless([{"ok": False, "error": e} for e in errors], items)
        self.assertIsNone(bad())
        self.assertIn("not loaded", bad("ValueError: Speech tokenizer not loaded"))
        self.assertIsNone(bad(*["RuntimeError: runaway generation: more than 12 s"] * 3), "a runaway depends on its seed")
        self.assertIsNone(bad(*["RuntimeError: engine returned no audio"] * 3))
        self.assertIsNone(bad("same", "same"), "one bad reference must not condemn the others")
        self.assertEqual(bad("same", "same", "same"), "same")
        one = [{"text": x, "ref_audio": "a"} for x in ("one", "two")]
        self.assertEqual(w.hopeless([{"ok": False, "error": "same"}] * 2, one), "same", "the only reference there is")
        self.assertIsNone(w.hopeless([{"ok": True}, *({"ok": False, "error": "same"},) * 2], items), "the engine works")

    def test_lock_pins_every_package(self):
        lines = [x for x in (ROOT / "assets" / "voice-lab" / "requirements-mlx.lock.txt").read_text().splitlines()
                 if x and not x.startswith("#")]
        self.assertTrue(lines and all("==" in x for x in lines))
        self.assertTrue(any(x.startswith("mlx-audio==") for x in lines))


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe needed")
class StorageGuard(unittest.TestCase):
    """Regressions for the 2026-12-18 incident: an endless ffmpeg source filled the internal disk."""

    def setUp(self):
        self.tmp = make_test_dir("s87-guard-")
        self.scratch = self.tmp / "scratch"
        vl.GUARD.__init__()
        vl.GUARD.cfg = {"scratch": str(self.scratch), "allow_internal": True}

    def tearDown(self):
        vl.GUARD.__init__()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_job_that_outgrows_its_budget_is_killed_and_cleaned(self):
        out = self.scratch / "job"
        out.mkdir(parents=True)
        vl.GUARD.start(vl.GUARD.cfg, [out], 0.005, None)  # 5 MB for the whole job
        with self.assertRaises(vl.Refused) as e:
            vl.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
                    "-c:a", "pcm_s24le", out / "endless.wav"], timeout=60)
        self.assertIn("budget", str(e.exception))
        # killed within a watchdog tick: the overshoot is what the disk can write in a fraction of a second
        self.assertLess(vl.dir_bytes(out), 200 * 1024 ** 2)

    def test_every_subprocess_has_a_time_limit(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            vl.run(["sleep", "30"], timeout=1)

    def test_the_internal_minimum_stops_a_running_job(self):
        vl.GUARD.start(vl.GUARD.cfg, [], None, vl.internal_free_gib() + 10_000)
        with self.assertRaises(vl.Refused) as e:
            vl.run(["sleep", "20"], timeout=60)
        self.assertIn("permanent minimum", str(e.exception))

    def test_scratch_is_never_on_the_internal_disk(self):
        probe = Path.home() / ".s87-voicelab-scratch-must-not-exist"
        with self.assertRaises(vl.Refused):
            vl.scratch_root({"scratch": str(probe)})
        self.assertFalse(probe.exists())

    def test_sweep_removes_only_abandoned_marked_folders(self):
        root = self.tmp / "root"
        root.mkdir()
        p = subprocess.Popen(["true"])
        p.wait()
        for name, pid in (("dead", p.pid), ("live", os.getppid())):
            (root / name).mkdir()
            (root / name / ".owner.json").write_text(json.dumps({"pid": pid}))
            (root / name / "x.wav").write_bytes(b"0" * 1000)
        (root / "unmarked").mkdir()
        removed = [n for n, _ in vl.sweep_scratch(root)]
        self.assertEqual(removed, ["dead"])
        self.assertTrue((root / "live").exists() and (root / "unmarked").exists())

    def test_scratch_folders_are_removed_when_the_job_ends_or_fails(self):
        with vl.scratch_dir("vl-test") as d:
            (d / "a.wav").write_bytes(b"0" * 100)
        self.assertFalse(d.exists())
        with self.assertRaises(RuntimeError):
            with vl.scratch_dir("vl-test") as d2:
                raise RuntimeError("boom")
        self.assertFalse(d2.exists())

    def test_a_missing_production_drive_stops_heavy_work_without_falling_back(self):
        gone = str(MISSING_VOLUME / "Voice Lab" / "Scratch")
        with self.assertRaises(vl.Refused) as e:
            vl.scratch_root({"scratch": gone})
        self.assertIn("not mounted", str(e.exception))
        self.assertFalse(MISSING_VOLUME.exists(), "a missing mount point is never created")

    def test_an_interrupted_job_leaves_nothing_behind(self):
        code = ("import sys,time; sys.path.insert(0, sys.argv[1]); import voice_lab as vl\n"
                "vl.GUARD.cfg = {'scratch': sys.argv[2], 'allow_internal': True}\n"
                "with vl.scratch_dir('vl-int') as d:\n"
                "    (d / 'partial.wav').write_bytes(b'0' * 4096); print(d, flush=True); time.sleep(60)\n")
        for sig, swept in ((signal.SIGTERM, False), (signal.SIGKILL, True)):
            p = subprocess.Popen([sys.executable, "-c", code, str(ROOT / "scripts"), str(self.scratch)],
                                 stdout=subprocess.PIPE, text=True)
            d = Path(p.stdout.readline().strip())
            self.assertTrue((d / "partial.wav").exists())
            p.send_signal(sig)
            p.wait(timeout=30)
            p.stdout.close()
            if not swept:
                self.assertFalse(d.exists(), "SIGTERM: the job removes its own scratch")
            else:
                self.assertTrue(d.exists(), "SIGKILL cannot be caught ...")
                self.assertIn(d.name, [n for n, _ in vl.sweep_scratch(self.scratch)])
                self.assertFalse(d.exists(), "... so the next command's sweep removes it")

    def test_a_job_stopped_by_the_guard_removes_its_scratch(self):
        vl.GUARD.start(vl.GUARD.cfg, [], 0.002, None)
        with self.assertRaises(vl.Refused):
            with vl.scratch_dir("vl-fail") as d:
                vl.GUARD.watch.append(d)
                vl.GUARD.base[d] = 0
                vl.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
                        "-c:a", "pcm_s24le", d / "endless.wav"], timeout=60)
        self.assertFalse(d.exists())

    def test_runaway_generation_is_cut_off(self):
        self.assertLessEqual(vl.max_audio_s("one two three four"), 13)
        out = vl.fake_generate([{"id": "x", "text": "a short line", "out": str(self.tmp / "x.wav"),
                                 "max_audio_s": 0.5}])
        self.assertFalse(out["items"][0]["ok"])
        self.assertIn("runaway", out["items"][0]["error"])
        self.assertFalse((self.tmp / "x.wav").exists())


if __name__ == "__main__":
    unittest.main()
