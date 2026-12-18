#!/usr/bin/env python3
"""scripts/voice_lab.py: the Voice Lab library, guards and narration pipeline. Synthetic signals and the test-only
tone engine; no speech model, no real voice, nothing written outside a temporary folder. Needs ffmpeg/ffprobe.

    python3 tests/test_voice_lab.py
"""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "voice_lab.py"
sys.path.insert(0, str(ROOT / "scripts"))
import voice_lab as vl  # noqa: E402

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))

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
        cls.tmp = Path(tempfile.mkdtemp(prefix="s87-voicelab-"))
        cls.env = {**os.environ, "SPLICE87_VOICE_LAB_CONFIG": str(cls.tmp / "config.json"),
                   "SPLICE87_VOICE_LAB_TEST": "1", "FILM_EDITOR_HOME": str(cls.tmp / "home"),
                   "FILM_EDITOR_WHISPER_CLI": str(cls.tmp / "no-whisper-cli")}
        (cls.tmp / "home").mkdir()
        cls.run_ok("init", "--library", cls.tmp / "lib", "--engine-home", cls.tmp / "eng", "--sessions",
                   cls.tmp / "sess", "--archive", cls.tmp / "archive", "--allow-internal", "--internal-floor-gib", "0")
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

    @classmethod
    def cli(cls, *args):
        return subprocess.run([sys.executable, "-I", str(SCRIPT), *map(str, args)], capture_output=True, text=True,
                              env=cls.env)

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
        for f in [master, self.session / s["master"]["raw"], *(self.session / "scenes" / "processed").glob("*.wav")]:
            st = probe(f)
            self.assertEqual((st["codec_name"], st["sample_rate"], st["channels"]), ("pcm_s24le", "48000", 1), f)
        self.assertEqual(len(list((self.session / "scenes" / "raw").glob("*.wav"))), 2)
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
        self.assertFalse((ROOT / "scripts" / "worker_mlx.py").exists())

    def test_lock_pins_every_package(self):
        lines = [x for x in (ROOT / "assets" / "voice-lab" / "requirements-mlx.lock.txt").read_text().splitlines()
                 if x and not x.startswith("#")]
        self.assertTrue(lines and all("==" in x for x in lines))
        self.assertTrue(any(x.startswith("mlx-audio==") for x in lines))


if __name__ == "__main__":
    unittest.main()
