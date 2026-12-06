#!/usr/bin/env python3
"""production_model.py and references/production.schema.json: the benchmark edit list is accepted as it is (and wrapped
with a version), each class of problem is caught, operations and editability are derived, the CLI exit codes hold.
Synthetic documents only; no app, no network, temp home.

    python3 tests/test_production_model.py
"""
import copy
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(SKILL / "tests"))
from fe_testkit import ModuleEnv  # noqa: E402
import production_model as pm  # noqa: E402
import av_timeline  # noqa: E402

ENV = ModuleEnv.temp_home(prefix="fe-production-model-home-")


def setUpModule():
    ENV.apply()


def tearDownModule():
    home = ENV["FILM_EDITOR_HOME"]
    ENV.restore()
    shutil.rmtree(home, ignore_errors=True)


FIXTURE = SKILL / "tests" / "fixtures" / "benchmark001_edit.json"


def load():
    return json.loads(FIXTURE.read_text())


def tiny():
    return {"version": 1, "name": "t", "width": 1920, "height": 1080, "fps": 30, "duration": 10,
            "media": [{"id": "m", "kind": "video", "file": "a.mp4"}, {"id": "p", "kind": "image", "file": "p.png"},
                      {"id": "mu", "kind": "audio", "file": "mu.wav"}],
            "tracks": [{"id": "V1", "kind": "video"}, {"id": "V2", "kind": "video"}, {"id": "A1", "kind": "audio"}],
            "clips": [{"id": "c1", "media": "m", "track": "V1", "start": 0, "duration": 5},
                      {"id": "c2", "media": "p", "track": "V1", "start": 4, "duration": 5,
                       "keyframes": {"scale": [{"t": 0, "v": 1.0}, {"t": 5, "v": 1.3}]}}],
            "titles": [{"id": "t1", "text": "Hi", "track": "V2", "start": 1, "duration": 3,
                        "entrance": {"type": "slide_up", "duration": 0.6}, "exit": {"type": "fade", "duration": 0.5}}],
            "transitions": [{"id": "x1", "from": "c1", "to": "c2", "type": "crossfade", "duration": 1}],
            "music": {"id": "mus", "media": "mu", "track": "A1", "start": 0, "duration": 10, "gain_db": -6,
                      "fade_in": 1, "fade_out": 2, "duck": [{"under": "c1", "db": -12}]}}


class Benchmark(unittest.TestCase):
    def test_legacy_edit_list_is_accepted_unchanged(self):
        doc = load()
        self.assertNotIn("version", doc)
        res = pm.check(doc)
        self.assertEqual(res["errors"], [])
        self.assertTrue(res["legacy"])

    def test_wrap_adds_a_version_and_still_validates(self):
        doc = load()
        w = pm.wrap(doc)
        self.assertEqual(w["version"], 1)
        self.assertNotIn("version", doc)               # wrap never alters its input
        res = pm.check(w)
        self.assertEqual((res["errors"], res["legacy"]), ([], False))

    def test_describe_counts_operations_and_variants(self):
        d = pm.describe(load())
        self.assertTrue(d["valid"])
        self.assertEqual(d["elements"]["titles"], 19)
        self.assertIn("v9x16", d["variants"])
        for op in ("title", "clip.move", "reframe.follow", "transition.mask_reveal", "matte", "audio.fade",
                   "transition.whip_pan", "title.counter", "audio.sfx"):
            self.assertIn(op, d["operations"])

    def test_variant_operations_are_its_own_list(self):
        doc = load()
        self.assertGreater(len(pm.element_ops(doc, "v9x16")), 0)
        self.assertTrue(all(r["scope"] == "v9x16" for r in pm.element_ops(doc, "v9x16")))
        with self.assertRaises(pm.ProductionError):
            pm.element_ops(doc, "nope")


class Problems(unittest.TestCase):
    def errs(self, doc):
        return pm.validate(doc)

    def test_tiny_is_valid_and_has_duck_and_move(self):
        doc = tiny()
        self.assertEqual(self.errs(doc), [])
        ops = {r["op"] for r in pm.element_ops(doc)}
        self.assertTrue({"clip", "clip.move", "title", "transition.crossfade", "audio.music", "audio.fade",
                         "audio.duck"} <= ops)

    def test_each_problem_class_is_caught(self):
        cases = {
            "version": lambda d: d.update(version=2),
            "track": lambda d: d["clips"][0].update(track="V9"),
            "media": lambda d: d["clips"][0].update(media="nope"),
            "duplicate": lambda d: d["clips"][1].update(id="c1"),
            "duration": lambda d: d["clips"][0].update(duration=0),
            "keyframes": lambda d: d["clips"][1].update(keyframes={"scale": [{"t": 2, "v": 1}, {"t": 1, "v": 1}]}),
            "entrance": lambda d: d["titles"][0].pop("entrance"),
            "no hold": lambda d: d["titles"][0].update(duration=1),
            "transition": lambda d: d["transitions"][0].update(to="zzz"),
            "editability": lambda d: d["clips"][0].update(editability="magic"),
            "overlay source": lambda d: d["titles"][0].update(editability="rendered-overlay"),
            "provenance": lambda d: d["clips"][0].update(provenance={"class": "stolen"}),
            "variant": lambda d: d.update(deliveries=[{"id": "x", "variant": "v1"}]),
            "duck": lambda d: d["music"].update(duck=[{"db": "loud"}]),
            "size": lambda d: d.update(width=0),
            "source audio use": lambda d: d["clips"][0].update(source_audio={"use": "maybe"}),
            "source audio reason": lambda d: d["clips"][0].update(source_audio={"use": "suppressed"}),
            "source audio contradiction": lambda d: d["clips"][0].update(audio=False, source_audio={"use": "included"}),
            "people": lambda d: d["clips"][0].update(people="aunt"),
        }
        for name, mutate in cases.items():
            d = copy.deepcopy(tiny())
            mutate(d)
            self.assertTrue(self.errs(d), name)

    def test_source_audio_decisions_with_reasons_are_valid(self):
        d = copy.deepcopy(tiny())
        d["clips"][0].update(source_audio={"use": "suppressed", "reason": "wind noise"}, people=["P1"])
        self.assertEqual(self.errs(d), [])

    def test_rendered_overlay_with_source_is_valid(self):
        d = tiny()
        d["titles"][0].update(editability="rendered-overlay", backend="kit-swift",
                              editable_source={"path": "graphics/t1.json", "engine": "kit-swift"},
                              provenance={"class": "original"})
        self.assertEqual(self.errs(d), [])

    def test_not_a_production(self):
        self.assertTrue(self.errs([]))
        self.assertTrue(self.errs({}))

    def test_anchor_event_unknown_marker_is_a_note_not_an_error(self):
        d = tiny()
        d["markers"] = [{"id": "hit", "t": 1}]
        d["titles"][0]["anchor_event"] = "other"
        res = pm.check(d)
        self.assertEqual(res["errors"], [])
        self.assertTrue(any("anchor_event" in w for w in res["warnings"]))


class TimelineContract(unittest.TestCase):
    def exact(self):
        return {"version": 1, "schema": pm.SCHEMA, "width": 1920, "height": 1080,
                "rate": {"numerator": 30000, "denominator": 1001}, "duration_frames": 120,
                "tracks": [{"id": "V1", "kind": "video"}],
                "media": [{"id": "shot", "kind": "video", "file": "shot.mp4", "sha256": "a" * 64}],
                "clips": [{"id": "cut", "media": "shot", "track": "V1", "start_frame": 30,
                           "duration_frames": 60, "in_frame": 100, "out_frame": 160}],
                "titles": [{"id": "card", "track": "V1", "text": "Title", "start_frame": 0, "duration_frames": 30,
                            "entrance": {"type": "hold", "duration_frames": 0}}]}

    def test_nested_frame_fields_reach_adapters_as_seconds(self):
        doc = self.exact()
        doc["titles"][0]["entrance"] = {"type": "fade", "duration_frames": 15}
        doc["clips"][0]["keyframes"] = {"scale": [{"time_frame": 0, "v": 1.0}, {"time_frame": 30, "v": 1.5}]}
        clip, title = pm.elements(doc)
        self.assertAlmostEqual(title["element"]["entrance"]["duration"], 0.5005)
        self.assertAlmostEqual(clip["element"]["keyframes"]["scale"][1]["t"], 1.001)
        self.assertEqual(doc["titles"][0]["entrance"], {"type": "fade", "duration_frames": 15})

    def test_exact_ntsc_frames_and_source_ranges(self):
        doc = self.exact()
        self.assertEqual(pm.validate(doc), [])
        cut = pm.elements(doc)[0]
        self.assertEqual(cut["frames"]["in_frame"], 100)
        self.assertEqual(cut["placement"]["end"]["frame"], 90)
        self.assertEqual(pm.rate(29.97), pm.rate(doc["rate"]))
        self.assertIsNone(pm.frame(0.01, pm.rate(29.97))[0])

    def test_off_grid_and_frame_conflicts_are_reported(self):
        doc = self.exact()
        doc["clips"][0].update(start=1.0)
        self.assertTrue(any("conflicts" in e for e in pm.validate(doc)))
        doc["clips"][0].pop("start_frame")
        self.assertTrue(any("off the" in e for e in pm.validate(doc)))

    def test_stable_ids_and_media_hashes(self):
        doc = self.exact()
        doc["variants"] = {"portrait": {"width": 1080, "height": 1920, "clips": copy.deepcopy(doc["clips"])}}
        self.assertTrue(any("duplicate id 'cut'" in e for e in pm.validate(doc)))
        doc["variants"]["portrait"]["clips"][0]["id"] = "cut:dispatch"
        doc["media"][0].pop("sha256")
        errors = pm.validate(doc)
        self.assertTrue(any("reserved" in e for e in errors))
        self.assertTrue(any("sha256" in e for e in errors))

    def test_one_title_edit_and_moved_clip_keep_stable_keys(self):
        doc = self.exact()
        new = copy.deepcopy(doc)
        new["titles"][0]["text"] = "New title"
        new["clips"][0]["start_frame"] = 31
        plan = pm.diff(doc, new)
        self.assertEqual(plan["changed"], ["default:card"])
        self.assertEqual(plan["moved"], ["default:cut"])
        actual = pm.readback(doc, new)
        self.assertFalse(actual["ok"])
        self.assertEqual(actual["content"][0]["key"], "default:card")
        self.assertEqual(actual["misplaced"][0]["key"], "default:cut")

    def test_verified_relink_leaves_media_identity_intact(self):
        doc = self.exact()
        actual = copy.deepcopy(doc)
        actual["media"][0]["file"] = "relinked/shot.mp4"
        self.assertTrue(pm.readback(doc, actual)["ok"])
        actual["media"][0]["sha256"] = "b" * 64
        self.assertEqual(pm.diff(doc, actual)["changed"], ["default:cut"])


class Vocabulary(unittest.TestCase):
    """One vocabulary: the schema file, the module and av_timeline agree."""

    def test_schema_file_matches_module_constants(self):
        schema = json.loads((SKILL / "references" / "production.schema.json").read_text())
        defs = schema["$defs"]
        self.assertEqual(tuple(defs["editability"]["enum"]), pm.EDITABILITY)
        self.assertEqual(tuple(defs["provenanceClass"]["enum"]), pm.PROVENANCE_CLASSES)
        self.assertEqual(schema["properties"]["version"]["const"], pm.VERSION)

    def test_marker_events_reuse_av_timeline_kinds(self):
        # markers carry av_timeline event ids; the kinds list is the one in av_timeline, not a copy here
        self.assertFalse(hasattr(pm, "KINDS"))
        self.assertIn("graphic-in", av_timeline.KINDS)


class Cli(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(SKILL / "scripts" / "production_model.py"), *args],
                              capture_output=True, text=True, timeout=60)

    def test_exit_codes(self):
        p = self.run_cli("validate", str(FIXTURE))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("valid production", p.stdout)
        bad = Path(ENV["FILM_EDITOR_HOME"]) / "bad.json"
        bad.write_text(json.dumps({"width": 1}))
        self.assertEqual(self.run_cli("validate", str(bad)).returncode, 1)
        self.assertEqual(self.run_cli("validate", str(bad.with_name("missing.json"))).returncode, 2)

    def test_describe_and_wrap(self):
        p = self.run_cli("describe", str(FIXTURE), "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(json.loads(p.stdout)["valid"])
        w = self.run_cli("wrap", str(FIXTURE))
        self.assertEqual(json.loads(w.stdout)["version"], 1)


if __name__ == "__main__":
    unittest.main()
