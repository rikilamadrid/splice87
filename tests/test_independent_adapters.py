"""Canonical independent project construction and readback regressions."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from backends import Unsupported, fablecut, kdenlive_mlt


class IndependentAdapters(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name)
        (self.root / "source.mov").touch()
        self.doc = {
            "width": 640, "height": 360, "rate": {"numerator": 30, "denominator": 1},
            "tracks": [{"id": "V1", "kind": "video"}],
            "media": [{"id": "camera", "file": "source.mov", "kind": "video", "sha256": sha256(b"").hexdigest()}],
            "clips": [{"id": "first", "track": "V1", "media": "camera", "start_frame": 0,
                       "duration_frames": 30, "in_frame": 15}],
        }

    @patch.object(fablecut.mapper, "probe", return_value={"duration": 3.0})
    def test_fablecut_reads_frames_and_detects_one_frame_of_drift(self, probe):
        native = fablecut.compile_plan(self.doc, self.root)
        self.assertEqual(native["clips"][0]["in"], 0.5)
        self.assertEqual(native["clips"][0]["duration"], 1)
        before = {"saved": native, "sources": self.root}
        self.assertTrue(fablecut.verify(self.doc, before)["ok"])
        changed = deepcopy(native)
        changed["clips"][0]["start"] = 1 / 30
        result = fablecut.verify(self.doc, before | {"saved": changed})
        self.assertFalse(result["ok"])
        self.assertTrue(result["placement"]["misplaced"])

    def test_fablecut_vfr_media_probe_matches_reopen_without_changing_edit_timing(self):
        stream = dict(codec_type="video", codec_name="h264", width=608, height=1080,
                      r_frame_rate="30/1", avg_frame_rate="1100/53")
        probe = Mock(stdout=json.dumps({"format": {"duration": "5.3"}, "streams": [stream]}))
        with patch.object(fablecut.mapper.subprocess, "run", return_value=probe) as invoked:
            native = fablecut.compile_plan(self.doc, self.root)
            self.assertIn("avg_frame_rate", invoked.call_args.args[0][4])
            self.assertEqual(native["media"][0]["fps"], 20.755)
            self.assertEqual(native["fps"], 30)
            self.assertEqual(native["clips"][0]["in"], 0.5)
            self.assertTrue(fablecut.verify(self.doc, {"sources": self.root, "saved": native})["ok"])
            stream["avg_frame_rate"] = "0/0"
            probe.stdout = json.dumps({"format": {"duration": "5.3"}, "streams": [stream]})
            self.assertEqual(fablecut.mapper.probe(self.root / "source.mov")["fps"], 30)

    @patch.object(kdenlive_mlt.mapper, "probe", return_value=(True, True, 3.0))
    @patch.object(fablecut.mapper, "probe", return_value={"duration": 3.0})
    def test_both_backends_keep_camera_sound_unless_a_decision_says_otherwise(self, *_):
        mlt, _ = kdenlive_mlt.compile_plan(self.doc, self.root)
        self.assertIs(mlt["clips"][0]["audio"], True)                       # MLT used to drop it silently
        fable = fablecut.compile_plan(self.doc, self.root)
        self.assertNotEqual(fable["clips"][0]["props"].get("volume"), 0)
        doc = deepcopy(self.doc)
        doc["clips"][0]["source_audio"] = {"use": "suppressed", "reason": "wind"}
        mlt, _ = kdenlive_mlt.compile_plan(doc, self.root)
        self.assertIs(mlt["clips"][0]["audio"], False)
        self.assertEqual(fablecut.compile_plan(doc, self.root)["clips"][0]["props"].get("volume"), 0)

    @patch.object(kdenlive_mlt.mapper, "probe", return_value=(True, True, 3.0))
    def test_mlt_checks_persisted_source_and_timeline_frames(self, probe):
        result = kdenlive_mlt.build(self.doc, sources=self.root, project=self.root, artifacts=self.root,
                                   kdenlive_version="26.08.3", mlt_version="7.43.0")
        self.assertTrue(result["ok"], result)
        actual = kdenlive_mlt.read_native(result["artifacts"][0])
        track = next(t for t in actual["tracks"] if t["name"] == "V1")
        track["lanes"][0]["entries"][0]["source_in_frame"] += 1
        self.assertFalse(kdenlive_mlt.verify(self.doc, {"saved": actual, "sources": self.root})["ok"])

    def test_differing_backend_choice_prevents_fablecut_build(self):
        with patch.object(fablecut, "read_choice", return_value={"backend": "premiere-native"}):
            result = fablecut.build(self.doc, sources=self.root, project=self.root, artifacts=self.root, app=self.root)
        self.assertIsInstance(result, Unsupported)
        self.assertEqual(list(self.root.iterdir()), [self.root / "source.mov"])


class IndependentBuildEntrypoint(unittest.TestCase):
    """The normal entrypoint: explicit backend choice, element negotiation, render verification (no programs)."""

    def setUp(self):
        import independent_build as ib
        self.ib = ib
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name)
        self.doc = {
            "width": 640, "height": 360, "rate": {"numerator": 30, "denominator": 1},
            "tracks": [{"id": "V1", "kind": "video"}, {"id": "V2", "kind": "video"}],
            "media": [{"id": "camera", "file": "source.mov", "kind": "video", "sha256": sha256(b"").hexdigest()}],
            "clips": [{"id": "first", "track": "V1", "media": "camera", "start_frame": 0, "duration_frames": 30}],
        }

    def test_no_backend_is_chosen_silently(self):
        backend, why = self.ib.resolve_backend(None, self.root)
        self.assertIsNone(backend)
        self.assertIn("--backend", why)

    def test_a_recorded_choice_is_used_and_never_overridden(self):
        with patch.object(self.ib, "read_choice", return_value={"backend": "kdenlive-mlt"}):
            self.assertEqual(self.ib.resolve_backend(None, self.root), ("kdenlive-mlt", None))
            backend, why = self.ib.resolve_backend("fablecut", self.root)
        self.assertIsNone(backend)
        self.assertIn("change-backend", why)

    def test_premiere_is_not_an_independent_build(self):
        with patch.object(self.ib, "read_choice", return_value={"backend": "premiere-native"}):
            backend, why = self.ib.resolve_backend(None, self.root)
        self.assertIsNone(backend)

    def test_unsupported_elements_are_refused_by_name_not_dropped(self):
        doc = deepcopy(self.doc)
        doc["clips"].append({"id": "spin", "track": "V1", "media": "camera", "start_frame": 30, "duration_frames": 30,
                             "keyframes": {"rotation": [{"t": 0, "v": 0}, {"t": 1, "v": 90}]}})
        report = self.ib.negotiate(doc, "fablecut")
        self.assertFalse(report["ok"])
        self.assertEqual([r["key"] for r in report["refused"]], ["default:spin"])
        self.assertEqual(report["native"], 1)

    def test_mlt_records_markers_as_skipped_and_fablecut_keeps_them(self):
        doc = deepcopy(self.doc) | {"markers": [{"id": "sync", "t": 0.5, "time_frame": 15}]}
        mlt = self.ib.negotiate(doc, "kdenlive-mlt")
        self.assertTrue(mlt["ok"])
        self.assertEqual([r["key"] for r in mlt["skipped"]], ["default:sync"])
        fable = self.ib.negotiate(doc, "fablecut")
        self.assertEqual((fable["native"], fable["skipped"]), (2, []))

    def test_music_ducks_need_a_real_clip_and_get_the_shared_envelope(self):
        from backends import audio
        row = audio.music({"id": "bed", "duck": [{"under": "first", "db": -20}]}, {"first"})
        self.assertEqual(row["duck"], [{"under": "first", "amount_db": -20, "attack": 0.2, "release": 0.5}])
        with self.assertRaises(ValueError):
            audio.music({"id": "bed", "duck": [{"under": "gone", "db": -20}]}, {"first"})

    def test_rendered_overlays_are_not_counted_as_native(self):
        doc = deepcopy(self.doc)
        doc["clips"].append({"id": "lower-third", "track": "V2", "media": "camera", "start_frame": 0,
                             "duration_frames": 30, "editability": "rendered-overlay",
                             "editable_source": {"path": "graphics/lower-third.json"}})
        report = self.ib.negotiate(doc, "fablecut")
        self.assertEqual((report["native"], report["overlays"], report["refused"]), (1, ["default:lower-third"], []))
        doc["tracks"].append({"id": "V3", "kind": "video"})
        doc["clips"][1]["track"] = "V3"
        mlt = self.ib.negotiate(doc, "kdenlive-mlt")
        self.assertEqual((mlt["native"], mlt["overlays"]), (1, ["default:lower-third"]))
        doc["clips"][1]["track"] = "V1"
        self.assertTrue(self.ib.negotiate(doc, "kdenlive-mlt")["refused"])   # overlays never share the picture track

    def test_overlapping_overlays_on_the_mlt_lane_are_refused_up_front_by_name(self):
        doc = deepcopy(self.doc)
        doc["tracks"].append({"id": "V3", "kind": "video"})
        for cid, start in (("card-a", 0), ("card-b", 10)):
            doc["clips"].append({"id": cid, "track": "V3", "media": "camera", "start_frame": start,
                                 "duration_frames": 20, "editability": "rendered-overlay",
                                 "editable_source": {"path": f"graphics/{cid}.json"}})
        (self.root / doc["media"][0]["file"]).touch()
        with patch.object(kdenlive_mlt.mapper, "probe", return_value=(True, True, 9.0)):
            report = self.ib.negotiate(doc, "kdenlive-mlt", sources=self.root)
            self.assertFalse(report["ok"])
            self.assertIn("card-b overlaps card-a", json.dumps(report))
            doc["clips"][-1]["start_frame"] = 20                   # back to back is fine
            self.assertTrue(self.ib.negotiate(doc, "kdenlive-mlt", sources=self.root)["ok"])

    def test_render_check_compares_size_and_duration(self):
        out = self.root / "film.mp4"
        out.touch()
        expected = self.ib.expected_output(self.doc)
        self.assertEqual(expected["frames"], 30)
        with patch.object(self.ib, "probe", return_value={"width": 640, "height": 360, "duration": 1.0}):
            self.assertTrue(self.ib.check_render(out, expected)["ok"])
        with patch.object(self.ib, "probe", return_value={"width": 640, "height": 360, "duration": 1.5}):
            self.assertFalse(self.ib.check_render(out, expected)["ok"])
        self.assertFalse(self.ib.check_render(self.root / "missing.mp4", expected)["ok"])

    def test_font_lookup_does_not_match_inside_other_names(self):
        fonts = self.root / "fonts"
        fonts.mkdir()
        (fonts / "SignPainter.ttc").touch()
        (fonts / "AvenirNext-Bold.otf").touch()
        with patch.object(self.ib, "FONT_DIRS", (fonts,)):
            self.assertFalse(self.ib.font_installed("Inter"))
            self.assertTrue(self.ib.font_installed("Avenir Next"))


class FableCutEditorImport(unittest.TestCase):
    """Editor changes come back only through mapped fields; everything else refuses the whole import."""

    def setUp(self):
        from backends import fablecut_import
        self.fi = fablecut_import
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name)
        (self.root / "source.mov").touch()
        self.doc = {
            "width": 640, "height": 360, "rate": {"numerator": 30, "denominator": 1},
            "tracks": [{"id": "V1", "kind": "video"}, {"id": "V2", "kind": "video"}],
            "media": [{"id": "camera", "file": "source.mov", "kind": "video", "sha256": sha256(b"").hexdigest()}],
            "clips": [{"id": "first", "track": "V1", "media": "camera", "start_frame": 0, "duration_frames": 60,
                       "in_frame": 15}],
            "titles": [{"id": "name", "track": "V2", "text": "Before", "start_frame": 15, "duration_frames": 30,
                        "entrance": {"type": "fade", "duration_frames": 6}, "exit": {"type": "fade", "duration_frames": 6}}],
        }
        with patch.object(fablecut.mapper, "probe", return_value={"duration": 9.0}):
            self.staged = fablecut.compile_plan(self.doc, self.root)

    def saved(self):
        return deepcopy(self.staged)

    def clip(self, doc, cid):
        return next(c for c in doc["clips"] if c["id"] == cid)

    def test_a_title_edit_and_a_trim_come_back_on_the_frame_grid(self):
        saved = self.saved()
        self.clip(saved, "name")["props"]["text"] = "After"
        self.clip(saved, "first")["in"] = 1.0
        revised, changes = self.fi.import_changes(self.doc, self.staged, saved)
        self.assertEqual(revised["titles"][0]["text"], "After")
        self.assertEqual(revised["clips"][0]["in_frame"], 30)
        self.assertEqual({c["field"] for c in changes}, {"props.text", "in"})
        self.assertEqual(self.doc["titles"][0]["text"], "Before")          # the input is never modified

    def test_off_grid_added_and_unmapped_changes_refuse_everything(self):
        saved = self.saved()
        self.clip(saved, "name")["props"]["text"] = "After"
        self.clip(saved, "first")["start"] = 0.01
        result = self.fi.import_changes(self.doc, self.staged, saved)
        self.assertIsInstance(result, self.fi.ImportRefused)
        saved = self.saved()
        saved["clips"].append({"id": "extra", "kind": "text", "track": "V2", "start": 0, "duration": 1})
        self.assertIn("extra: added in the editor", str(self.fi.import_changes(self.doc, self.staged, saved)))
        saved = self.saved()
        self.clip(saved, "first")["props"]["fit"] = "fill"
        self.assertIn("props.fit changed and has no mapping",
                      str(self.fi.import_changes(self.doc, self.staged, saved)))

    def test_keys_the_editor_added_refuse_the_import(self):
        saved = self.saved()
        self.clip(saved, "first")["transitionIn"] = {"type": "fade", "duration": 0.5}
        self.clip(saved, "first").setdefault("props", {})["volume"] = 0.5
        result = self.fi.import_changes(self.doc, self.staged, saved)
        self.assertIsInstance(result, self.fi.ImportRefused)
        self.assertIn("transitionIn was added", str(result))

    def test_a_trim_keeps_out_consistent_and_uses_the_media_grid(self):
        doc = deepcopy(self.doc)
        doc["media"][0]["rate"] = {"numerator": 24, "denominator": 1}
        doc["clips"][0].update(in_frame=12, out_frame=60)       # 0.5 s .. 2.5 s at 24 fps; 60 frames at 30 = 2 s
        with patch.object(fablecut.mapper, "probe", return_value={"duration": 9.0}):
            staged = fablecut.compile_plan(doc, self.root)
        self.assertNotIsInstance(staged, fablecut.Unsupported, staged)
        saved = deepcopy(staged)
        self.clip(saved, "first")["in"] = 1.0
        revised, _ = self.fi.import_changes(doc, staged, saved)
        clip = revised["clips"][0]
        self.assertEqual((clip["in_frame"], clip["out_frame"]), (24, 72))   # source grid; out = in + 2 s
        import production_model as pm
        pm.elements(revised, "default")

    def test_tracks_reordered_by_the_editor_are_not_a_change(self):
        saved = self.saved()
        saved["tracks"] = list(reversed(saved["tracks"]))
        self.assertNotIsInstance(self.fi.import_changes(self.doc, self.staged, saved), self.fi.ImportRefused)

    def test_an_unchanged_project_imports_no_changes(self):
        revised, changes = self.fi.import_changes(self.doc, self.staged, self.saved())
        self.assertEqual((revised, changes), (self.doc, []))

    def test_the_active_project_is_read_from_the_live_file(self):
        import independent_build as ib
        (self.root / "projects" / "p_1").mkdir(parents=True)
        (self.root / "projects" / "index.json").write_text('{"active": "p_1"}')
        self.assertEqual(ib.saved_project_file(self.root, "p_1"), self.root / "project.json")
        self.assertEqual(ib.saved_project_file(self.root, "p_2"), self.root / "projects" / "p_2" / "project.json")
        (self.root / "projects" / "index.json").unlink()
        self.assertIsNone(ib.saved_project_file(self.root, "p_1"))      # unknown active project: refuse, not stale



if __name__ == "__main__":
    unittest.main()
