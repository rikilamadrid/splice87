#!/usr/bin/env python3
"""Voice Lab continuity: how a passage is cut and chained, engine admission, the worker's context and load errors, the
measurement ruler, and the blind test. Synthetic signals and the test-only tone engine; no speech model, no real voice.

    python3 tests/test_voice_continuity.py

The ruler needs numpy: this Python, or the one named in SPLICE87_TEST_NUMPY_PYTHON; without it those tests are skipped.
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]
import resource_broker as RB  # noqa: E402
import test_voice_lab as T  # noqa: E402
import voice_continuity as vc  # noqa: E402
import voice_lab as vl  # noqa: E402

ASSETS = ROOT / "assets" / "voice-lab"


def numpy_python():
    for p in (os.environ.get("SPLICE87_TEST_NUMPY_PYTHON"), sys.executable):
        if p and subprocess.run([p, "-c", "import numpy"], capture_output=True).returncode == 0:
            return p
    return None


NUMPY = numpy_python() if T.HAVE_FFMPEG else None


def load_asset(name):
    spec = importlib.util.spec_from_file_location(name, ASSETS / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


SPEC = {"title": "Test", "voice": "TEST-001", "language": "en", "engine": "fake", "profile": "documentary", "seed": 5,
        "strategies": ["film", "one-reference", "chained", "continuous"],
        "passages": [{"id": "P", "title": "One", "paragraphs": [
            {"id": "a", "text": "First thing here. Then another thing.", "direction": "documentary"},
            {"id": "b", "text": "A second paragraph now.", "direction": "documentary"},
            {"id": "c", "text": "The third one ends it.", "direction": "documentary"}]}],
        "corrections": [{"passage": "P", "strategy": "chained", "unit": "b.c1"}]}


class Plan(unittest.TestCase):
    def test_every_strategy_reads_the_same_words(self):
        calls, readings = vc.plan(SPEC)
        said = {c["id"]: c["text"] for c in calls}
        whole = {r["id"]: " ".join(said[x["id"]] for x in r["pieces"]) for r in readings}
        self.assertEqual(len(set(whole.values())), 1, whole)
        self.assertEqual(len(readings), 6)

    def test_context_is_made_before_it_is_needed_and_only_by_the_same_reading(self):
        calls, _ = vc.plan(SPEC)
        seen = set()
        for c in calls:
            for x in c["context"]:
                self.assertIn(x["item"], seen)
                self.assertEqual(x["item"].split(".")[1], "chained")
            seen.add(c["id"])
        by = {c["id"]: c for c in calls}
        self.assertEqual([x["item"] for x in by["P.chained.t1.c.c1"]["context"]], ["P.chained.t1.a.c1", "P.chained.t1.b.c1"])
        self.assertFalse(any(c["context"] for c in calls if ".chained." not in c["id"] and "in-context" not in c["id"]))

    def test_a_repair_changes_one_clip_and_sees_only_what_comes_before_it(self):
        calls, readings = vc.plan(SPEC)
        src = next(r for r in readings if r["strategy"] == "chained")
        for how in ("isolated", "in-context"):
            fix = next(r for r in readings if r["strategy"] == f"fix-{how}")
            self.assertEqual([a["unit"] for a, b in zip(src["pieces"], fix["pieces"]) if a["id"] != b["id"]], ["b.c1"])
        by = {c["id"]: c for c in calls}
        self.assertEqual([x["item"] for x in by["P.fix-in-context.b.c1"]["context"]], ["P.chained.t1.a.c1"])
        self.assertEqual(by["P.fix-isolated.b.c1"]["context"], [])

    def test_clashing_or_unsafe_ids_are_refused_before_anything_is_made(self):
        twice = {**SPEC, "corrections": SPEC["corrections"] + [{"passage": "P", "strategy": "chained", "unit": "c.c1"}]}
        with self.assertRaisesRegex(vc.vl.LabError, "share an id"):
            vc.plan(twice)
        outside = {**SPEC, "corrections": [], "passages": [{**SPEC["passages"][0], "id": "../P"}]}
        with self.assertRaisesRegex(vc.vl.LabError, "name files"):
            vc.plan(outside)

    def test_context_budget(self):
        done = [("1", "w " * 30), ("2", "w " * 20), ("3", "w " * 20)]
        self.assertEqual([i for i, _ in vc.context_for(done, 45)], ["2", "3"])
        self.assertEqual([i for i, _ in vc.context_for(done, 5)], ["3"])       # never without any context
        self.assertEqual(vc.context_for(done, 0), [])

    def test_the_film_strategy_keeps_the_pauses_it_is_compared_for(self):
        units = [{"paragraph": p} for p in "aabc"]
        self.assertEqual(vc.pauses_of(units, "clip"), [0.0, 0.24, 0.40, 0.40])
        self.assertEqual(len(set(vc.pauses_of(units, "passage")[2:])), 2)


class Gate(unittest.TestCase):
    def summary(self, **join):
        s = {"join": {"pitch_restart_st": 1.0, "level_restart_db": 1.0, "pitch_step_st": 0.5, **join},
             "inside": {"pitch_restart_st": 2.0, "level_restart_db": 2.0}, "drift": {"pitch_st": 0.2, "level_db": 0.2}}
        return s

    def failed(self, *a, **k):
        return [n for n, (ok, _) in vc.gate(*a, **k).items() if ok is False]

    def test_limits(self):
        self.assertEqual(self.failed(self.summary(), 0.05, 0.90, 0.92), [])
        self.assertEqual(self.failed(self.summary(pitch_restart_st=2.6)), ["pitch restart"])
        self.assertEqual(self.failed(self.summary(pitch_step_st=1.1)), ["pitch step"])
        self.assertEqual(self.failed(self.summary(), 0.06, 0.89, 0.92), ["words", "same person"])
        self.assertEqual(self.failed(self.summary(), 0.0, lost=1), ["words"])

    def test_what_cannot_be_measured_is_not_a_pass(self):
        self.assertIsNone(vc.gate(self.summary(pitch_restart_st=None))["pitch restart"][0])

    def test_take_one_is_heard_unless_its_words_fail(self):
        good, bad = {"words": {"wer": 0.0}, "measure": {}}, {"words": {"wer": 0.2}, "measure": {}}
        lost = {"words": {"wer": 0.0}, "measure": {"sentences_not_found": ["x"]}}
        self.assertIs(vc.chosen_take([good, dict(good)]), good)
        self.assertIs(vc.chosen_take([bad, good]), good)
        self.assertIs(vc.chosen_take([lost, good]), good)
        self.assertIs(vc.chosen_take([bad, lost]), bad)
        self.assertTrue(vc.words_ok(good))
        self.assertFalse(vc.words_ok(bad))
        self.assertFalse(vc.words_ok(lost))


class Admission(unittest.TestCase):
    """The model load goes through the host resource broker, on a pretend host."""

    def setUp(self):
        self.dir = T.make_test_dir("s87-admission-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / "home").mkdir()
        (self.dir / "home" / RB.TEST_MARKER).write_text("")
        self.fake = self.dir / "host.json"
        self.cfg = {"allow_internal": True, "internal_min_free_gib": 0, "internal_floor_gib": 0, "allow_any_fs": True,
                    "library": str(self.dir)}
        self.spec = {**vl.engine("qwen3-1.7b")}
        patch = mock.patch.dict(os.environ, {"RESOURCE_BROKER_HOME": str(self.dir / "home"),
                                             "RESOURCE_BROKER_FAKE_HOST": str(self.fake)})
        patch.start()
        self.addCleanup(patch.stop)
        for k in (RB.ENV_RESERVATION, RB.ENV_JOB_KEY, RB.ENV_WORKERS, RB.ENV_CHECKPOINT, "RESOURCE_BROKER_POLICY"):
            os.environ.pop(k, None)
        mem = mock.patch.object(vl, "available_memory_gb", return_value=20.0)
        mem.start()
        self.addCleanup(mem.stop)

    def admit(self, **host):
        self.fake.write_text(json.dumps(host))
        with vl.engine_admission("qwen3-1.7b", self.spec, self.dir / "job", 60, self.cfg, wait_s=0):
            return json.loads((self.dir / "home" / "ledger.json").read_text())

    def test_the_measured_start_peak_is_what_is_reserved(self):
        self.assertGreater(self.spec["start_peak_gb"], self.spec["memory_gb"])
        self.assertIn(f'"mem_gb": {self.spec["start_peak_gb"]}', json.dumps(self.admit()).replace(".0", ""))

    def test_swap_already_in_use_is_not_a_reason_to_wait(self):
        self.admit(swap_used_gb=12, swap_used_mb=12000)

    def test_pressure_swapping_and_low_memory_are(self):
        for host in ({"pressure": 4}, {"swapout_mb_s": 200.0}, {"free_pct": 4}):
            with self.assertRaises(vl.Refused, msg=host):
                self.admit(**host)

    def test_no_room_on_the_drive_is_refused_before_anything_is_reserved(self):
        with mock.patch.object(vl, "admit", side_effect=vl.Refused("no room")), self.assertRaises(vl.Refused):
            self.admit()
        self.assertFalse((self.dir / "home" / "ledger.json").exists())

    def test_generated_voice_does_not_go_to_the_internal_disk(self):
        self.cfg["allow_internal"] = False
        with mock.patch.object(vl, "is_internal", return_value=True), mock.patch.object(vl, "admit"), \
                self.assertRaises(vl.Refused):
            self.admit()

    def test_a_clip_longer_than_any_measured_is_refused(self):
        with self.assertRaises(vl.Refused) as e:
            vl.generate(self.cfg, "qwen3-1.7b", [{"id": "a", "text": "word " * 211, "out": "x"}], self.dir / "job")
        self.assertIn("Split it", str(e.exception))

    def test_the_older_free_memory_check_still_holds(self):
        with mock.patch.object(vl, "available_memory_gb", return_value=2.0), self.assertRaises(vl.Refused) as e:
            self.admit()
        self.assertIn("not enough free memory", str(e.exception))


class Worker(unittest.TestCase):
    """The engine worker against a stand-in for mlx-audio: what reaches the engine, and what is said when it fails."""

    def run_worker(self, items, tokenizer=True, **job):
        np = __import__("numpy")
        W, calls = load_asset("worker_mlx"), []

        class Model:
            sample_rate = 24000
            speech_tokenizer = object() if tokenizer else None
            _icl_cache = {}

            def extract_speaker_embedding(self, audio, *_):
                calls.append(("voice", len(audio)))
                return np.ones(4, dtype=np.float32)

            def generate(self, **kw):
                calls.append(("say", kw, self.extract_speaker_embedding(np.zeros(7))))
                if kw["text"] == "fail":
                    raise RuntimeError("broken take")
                yield types.SimpleNamespace(audio=np.full(24000, 0.1, dtype=np.float32), sample_rate=24000)

        def load_model(_):
            if not tokenizer:
                print("Warning: Could not load speech tokenizer: unable to open ._model.safetensors")
            return Model()
        core = types.SimpleNamespace(load=lambda f: {"w": f}, set_cache_limit=lambda n: calls.append(("cache", n)), get_peak_memory=lambda: 0,
                                     array=np.asarray, float32=np.float32, clear_cache=lambda: None, eval=lambda *_: None,
                                     random=types.SimpleNamespace(seed=lambda _: None), reset_peak_memory=lambda: None)
        mods = {"mlx": types.ModuleType("mlx"), "mlx.core": core, "mlx_audio": types.ModuleType("mlx_audio"),
                "mlx_audio.tts": types.ModuleType("t"),
                "mlx_audio.audio_io": types.SimpleNamespace(write=lambda f, a, sr: Path(f).write_bytes(b"x")), "huggingface_hub": types.SimpleNamespace(
                    snapshot_download=lambda *a, **k: str(self.dir)),
                "mlx_audio.tts.utils": types.SimpleNamespace(load_model=load_model),
                "mlx_audio.utils": types.SimpleNamespace(
                    load_audio=lambda f, sample_rate=None: np.full(48000, 0.2, dtype=np.float32))}
        mods["mlx"].core = core
        mods["transformers"] = types.SimpleNamespace(AutoTokenizer=None)
        (self.dir / "job.json").write_text(json.dumps({"family": "qwen3", "model": "m", "revision": "r", "items": items, **job}))
        with mock.patch.dict(sys.modules, mods), contextlib.redirect_stdout(io.StringIO()):
            W.main(self.dir / "job.json", self.dir / "res.json")
        return json.loads((self.dir / "res.json").read_text()), calls

    def item(self, iid, text="hello", **k):
        return {"id": iid, "text": text, "lang": "en", "seed": 1, "ref_audio": "ref.wav", "ref_text": "Reference words.",
                "params": {}, "out": str(self.dir / f"{iid}.wav"), "max_audio_s": 60, **k}

    def setUp(self):
        if importlib.util.find_spec("numpy") is None:
            self.skipTest("numpy needed in this Python")
        self.dir = T.make_test_dir("s87-worker-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_context_follows_the_reference_and_the_voice_stays_the_persons(self):
        res, calls = self.run_worker([self.item("a"), self.item("b", context=[{"item": "a", "text": "Before this."}])])
        self.assertTrue(res["ok"], res)
        first, second = [c for c in calls if c[0] == "say"]
        self.assertEqual(first[1]["ref_text"], "Reference words.")
        self.assertEqual(second[1]["ref_text"], "Reference words. Before this.")
        self.assertGreater(len(second[1]["ref_audio"]), 48000 + 24000)
        self.assertIn(("voice", 48000), calls)                              # from the genuine reference
        self.assertEqual(sum(c == ("voice", 7) for c in calls), 1)          # only the item without context asks again

    def test_an_item_whose_context_failed_is_not_attempted(self):
        res, calls = self.run_worker([self.item("a", "fail"), self.item("b", context=[{"item": "a", "text": "x"}])])
        self.assertIn("not attempted", res["items"][1]["error"])
        self.assertEqual(len([c for c in calls if c[0] == "say"]), 1)

    def test_the_real_reason_a_tokenizer_did_not_load_is_reported_and_nothing_is_tried(self):
        res, calls = self.run_worker([self.item("a"), self.item("b")], tokenizer=False)
        self.assertFalse(res["ok"])
        self.assertIn("._model.safetensors", res["stopped"])
        self.assertEqual([i["ok"] for i in res["items"]], [False, False])
        self.assertEqual([c for c in calls if c[0] == "say"], [])

    def test_the_model_is_read_before_the_gpu_needs_it(self):
        (self.dir / "speech_tokenizer").mkdir()
        (self.dir / "speech_tokenizer" / "model.safetensors").write_bytes(b"x" * 2_000_000_0)
        (self.dir / "speech_tokenizer" / "._model.safetensors").write_bytes(b"x" * 2_000_000_0)
        W = load_asset("worker_mlx")
        _, gb, held = W.warm(self.dir, "speech_tokenizer")
        self.assertEqual(gb, 0.02)                                               # and not the AppleDouble file
        self.assertEqual([f.closed for f in held], [False])                      # held until the model is loaded
        held[0].close()
        res, _ = self.run_worker([self.item("a")])
        self.assertGreaterEqual(res["model_gb"], 0.02)

    def test_weights_are_read_when_opened_and_the_engine_is_left_as_it_was(self):
        seen, W = [], load_asset("worker_mlx")
        mx = types.SimpleNamespace(load=lambda f, **k: ({"w": f}, {}) if k else {"w": f}, eval=seen.append)
        lazy = mx.load
        with self.assertRaises(ValueError), W.eager_weights(mx):
            mx.load("a")
            mx.load("b", return_metadata=True)
            raise ValueError
        self.assertEqual(seen, [{"w": "a"}, {"w": "b"}])
        self.assertIs(mx.load, lazy)

    def test_the_reuse_cache_is_capped_when_asked(self):
        _, calls = self.run_worker([self.item("a")], cache_limit_gb=1)
        self.assertEqual(calls[0], ("cache", 10 ** 9))


@unittest.skipUnless(NUMPY, "numpy needed (SPLICE87_TEST_NUMPY_PYTHON)")
class Ruler(unittest.TestCase):
    """The measurement must fail a voice that restarts and pass one that does not."""

    @classmethod
    def setUpClass(cls):
        cls.dir = T.make_test_dir("s87-ruler-")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, True)

    def reading(self, name, bump_st):
        """Three paragraphs of two sentences. Every sentence falls 3 semitones; a paragraph starts bump_st higher."""
        words, units, t = [], [], 0.3
        parts, n = ["anullsrc=r=48000:cl=mono:d=0.3"], 0
        for u in range(3):
            sents = []
            for s in range(2):
                hz = 120 * 2 ** ((bump_st if u and s == 0 else 0) / 12)
                parts.append(f"aevalsrc='0.2*sin(2*PI*{hz:.2f}*(t-0.0397*t*t))+0.1*sin(4*PI*{hz:.2f}*(t-0.0397*t*t))':"
                             "s=48000:d=2")
                parts.append("anullsrc=r=48000:cl=mono:d=0.4")
                toks = [f"word{n}{c}" for c in "abc"] + [f"end{n}."]
                n += 1
                words += [[t + i * 0.5, t + i * 0.5 + 0.48, w] for i, w in enumerate(toks)]
                sents.append(" ".join(toks))
                t += 2.4
            units.append({"id": str(u), "text": " ".join(sents), "sentences": sents})
        f = self.dir / f"{name}.wav"
        T.ffmpeg(*[a for p in parts for a in ("-f", "lavfi", "-i", p)], "-filter_complex",
                 "".join(f"[{i}]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=0:a=1", "-ac", "1", f)
        return {"id": name, "audio": str(f), "words": words, "units": units}

    def run_job(self, job):
        (self.dir / "j.json").write_text(json.dumps(job))
        subprocess.run([NUMPY, "-I", str(ASSETS / "continuity_worker.py"), str(self.dir / "j.json"),
                        str(self.dir / "r.json")], check=True)
        return json.loads((self.dir / "r.json").read_text())

    def test_a_restart_at_paragraphs_fails_and_an_even_voice_passes(self):
        res = self.run_job({"measure": [self.reading("even", 0), self.reading("restarts", 4)]})["measure"]
        for m in res:
            self.assertNotIn("error", m)
            self.assertEqual(m["sentences_not_found"], [])
            self.assertEqual([b["kind"] for b in m["boundaries"]], ["inside", "join", "inside", "join", "inside"])
        even, bad = (vc.gate(vc.summarise([m])) for m in res)
        self.assertTrue(even["pitch restart"][0], even)
        self.assertFalse(bad["pitch restart"][0], bad)

    def test_clips_are_joined_at_the_pause_asked_for(self):
        f = self.dir / "clip.wav"
        T.ffmpeg("-f", "lavfi", "-i", "sine=frequency=200:sample_rate=24000:duration=1", "-af", "adelay=700,apad=pad_dur=1", f)
        out = self.dir / "joined.wav"
        r = self.run_job({"assemble": [{"out": str(out), "pieces": [{"id": "1", "file": str(f), "gap_s": 0},
                                                                   {"id": "2", "file": str(f), "gap_s": 0.5}]}]})["assemble"][0]
        a, b = r["places"]
        self.assertAlmostEqual(b["start"] - a["end"], 0.5, places=2)
        self.assertAlmostEqual(a["end"] - a["start"], 1.2, delta=0.06)           # the clip's own silence is gone
        self.assertAlmostEqual(vl.duration(out), r["seconds"], places=1)


class Blind(unittest.TestCase):
    def test_a_tap_counts_for_the_join_just_before_it_and_only_once(self):
        self.assertEqual(vc.tapped([5.9, 6.1, 20.0], [5.0, 12.0]), (1, 2))
        self.assertEqual(vc.tapped([], [5.0]), (0, 0))

    def answers(self, scores):
        key = {"samples": {n: {"part": "main", "passage": p, "strategy": s, "unit_starts": [5.0], "repair_at": []}
                           for n, (p, s, _) in scores.items()}}
        return key, {"samples": {n: {"scores": {"one": v}, "taps": []} for n, (_, _, v) in scores.items()}, "best": {}}

    def test_a_strategy_goes_forward_only_if_it_beats_the_film_everywhere(self):
        win = {"1": ("P", "film", 2), "2": ("P", "chained", 5), "3": ("F", "film", 3), "4": ("F", "chained", 4)}
        self.assertTrue(vc.reveal(*self.answers(win))["main"]["chained"]["goes_forward"])
        tie = {**win, "3": ("F", "film", 4)}
        self.assertFalse(vc.reveal(*self.answers(tie))["main"]["chained"]["goes_forward"])

    def test_answers_to_another_test_are_refused(self):
        key, ans = self.answers({"1": ("P", "film", 2)})
        with self.assertRaises(vl.LabError):
            vc.reveal({"samples": {}}, ans)

    def test_the_page_makes_no_request_and_carries_no_answer(self):
        page = (ASSETS / "blind.html").read_text()
        for bad in ("http://", "https://", "fetch(", "XMLHttpRequest", "key.json", "src=\"//"):
            self.assertNotIn(bad, page)
        self.assertIn("connect-src 'none'", page)


@unittest.skipUnless(NUMPY, "numpy needed (SPLICE87_TEST_NUMPY_PYTHON)")
class EndToEnd(unittest.TestCase):
    """The whole tool with the tone engine and a pretend transcription."""

    @classmethod
    def setUpClass(cls):
        T.VoiceLab.setUpClass()
        cls.lab = T.VoiceLab
        cls.out = cls.lab.tmp / "sess" / "exp"
        cls.spec = cls.lab.tmp / "spec.json"
        cls.spec.write_text(json.dumps(SPEC))

    @classmethod
    def tearDownClass(cls):
        T.VoiceLab.tearDownClass()

    def tool(self, *args, code=0):
        words = [w for p in SPEC["passages"][0]["paragraphs"] for w in p["text"].split()]

        def heard(f, lang, words_=True, **_):
            step = (vl.duration(f) - 0.7) / len(words)
            return [{"start": 0.3 + i * step, "end": 0.3 + (i + 0.9) * step, "text": w} for i, w in enumerate(words)]
        err = io.StringIO()
        import contextlib as c
        with mock.patch.dict(os.environ, self.lab.env), mock.patch.object(vc, "engine_python", return_value=Path(NUMPY)), \
                mock.patch.object(vl, "transcribe", side_effect=lambda f, lang, words=True: heard(f, lang)), \
                mock.patch.object(RB, "reservation", return_value=c.nullcontext()), \
                c.redirect_stdout(io.StringIO()) as out, c.redirect_stderr(err):
            rc = vc.main([str(a) for a in args])
        self.assertEqual(rc, code, err.getvalue() + out.getvalue())
        return out.getvalue() + err.getvalue()

    def test_generate_measure_blind_reveal(self):
        self.tool("generate", "--spec", self.spec, "--out", self.out)
        self.assertIn("0 to make", self.tool("generate", "--spec", self.spec, "--out", self.out))    # nothing paid twice
        self.assertIn("run measure first", self.tool("blind", "--out", self.out, code=2))
        self.tool("measure", "--out", self.out)
        report = json.loads((self.out / "report.json").read_text())
        self.assertEqual(set(report["strategies"]), {"film", "one-reference", "chained", "continuous", "fix-isolated",
                                                    "fix-in-context"})
        self.tool("blind", "--out", self.out)
        key = json.loads((self.out / vc.KEY_DIR / "key.json").read_text())["samples"]
        room = self.out / "LISTEN"
        page = (room / "index.html").read_text()
        self.assertEqual({f.stem for f in (room / "audio").glob("*.wav")}, set(key))
        for name in [*vc.STRATEGIES, "fix-", "in-context", vc.KEY_DIR]:
            if name not in ("film", "continuous"):       # ordinary words the page may use
                self.assertNotIn(name, page)
        data = page.split("const DATA=", 1)[1].split(";\n", 1)[0]
        self.assertNotIn("film", data)
        self.assertNotIn("continuous", data)
        loud = [vl.loudness(f)["integrated_lufs"] for f in (room / "audio").glob("*.wav")]
        self.assertLess(max(loud) - min(loud), 0.5)
        self.assertIn("already holds a key", self.tool("blind", "--out", self.out, code=2))
        ans = self.lab.tmp / "answers.json"
        ans.write_text(json.dumps({"samples": {c: {"scores": {"one": 3}, "taps": []} for c in key}, "best": {}}))
        self.assertIn("chained", self.tool("reveal", "--out", self.out, "--answers", ans))


if __name__ == "__main__":
    unittest.main()
