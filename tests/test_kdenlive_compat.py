#!/usr/bin/env python3
"""Kdenlive/MLT compatibility (issue #115): the generated project carries Kdenlive's neutral track mixer filters
(disabled, 0 dB, centred), a project from before 1.32 gets a rebuild warning, and discovery warns on a known-bad or
too-old bundled MLT but only notes a scoped GUI caveat. No app, no network.

    python3 tests/test_kdenlive_compat.py
"""
from hashlib import sha256
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(SKILL / "tools" / "independence"))
import backend_plan as bp  # noqa: E402
import kdenlive_project  # noqa: E402
from backends import kdenlive_mlt  # noqa: E402

FILTER = re.compile(r'<filter mlt_service="(volume|panner)">(.*?)</filter>', re.S)
PROP = re.compile(r'<property name="([^"]+)">([^<]*)</property>')


class TrackMixerFilters(unittest.TestCase):
    @patch("kdenlive_project.probe", return_value=(True, True, 2))
    def test_audio_tracks_carry_disabled_neutral_mixer_filters(self, probe):
        tmp = Path(tempfile.mkdtemp(prefix="fe-kdc-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (tmp / "source.mp4").touch()
        edit = {"width": 640, "height": 360, "fps": 30,
                "media": [{"id": "m", "file": "source.mp4", "kind": "video"}],
                "clips": [{"id": "c", "media": "m", "track": "V1", "start": 0, "in": 0, "duration": 1, "audio": True}]}
        xml = kdenlive_project.generate(edit, tmp, "26.08.3", "7.43.0")
        found = [(service, dict(PROP.findall(body))) for service, body in FILTER.findall(xml)]
        services = [s for s, _ in found]
        self.assertTrue(services and services.count("volume") == services.count("panner"), services)
        for service, props in found:
            self.assertEqual(props["internal_added"], "237")
            self.assertEqual(props["disable"], "1", f"an enabled track {service} crashed Kdenlive 26.08.3 (#115)")
            if service == "volume":
                self.assertEqual(float(props["level"]), 0.0, "MLT reads level in dB: anything else changes the mix")
            else:
                self.assertEqual((props["channel"], float(props["start"])), ("-1", 0.5))
        self.assertNotIn('internal_added="237"><property name="level">1', xml)


class KnownBadVersions(unittest.TestCase):
    DEP = {"name": "Kdenlive", "versions": {"of": "MLT", "minimum": "7.37.0", "tested": ["7.37.0", "7.43.0"],
                                            "known_bad": [{"versions": ["7.43.0"], "scope": "GUI playback",
                                                           "problem": "crash", "advice": "use X",
                                                           "evidence": "issue #115"}]}}

    def test_version_numbers_are_read_from_tool_output(self):
        self.assertEqual(bp.version_tuple("melt 7.43.0"), (7, 43, 0))
        self.assertEqual(bp.version_tuple("ffmpeg version 8.0.1 Copyright"), (8, 0, 1))
        self.assertIsNone(bp.version_tuple("melt"))
        self.assertIsNone(bp.version_tuple(None))

    def test_known_bad_and_too_old_versions_warn_and_unknown_says_nothing(self):
        bad = bp.version_findings(self.DEP, "melt 7.43.0")
        self.assertEqual(len(bad), 1)
        self.assertIn("known-bad", bad[0])
        self.assertIn("use X", bad[0])
        self.assertEqual(bp.version_findings(self.DEP, "melt 7.42.0"), [])
        self.assertIn("older than the minimum", bp.version_findings(self.DEP, "melt 7.36.1")[0])
        self.assertEqual(bp.version_findings(self.DEP, None), [])
        self.assertEqual(bp.version_findings({"name": "x"}, "melt 7.43.0"), [])

    def test_the_kdenlive_manifest_records_tested_minimum_and_a_scoped_gui_caveat(self):
        m = bp.load_manifests()["kdenlive-mlt"]
        self.assertEqual(bp.validate_manifest(m), [])
        spec = next(d for d in m["dependencies"] if d["name"] == "Kdenlive")["versions"]
        self.assertEqual(spec["minimum"], "7.43.0")
        self.assertIn("7.43.0", spec["tested"])
        self.assertEqual(spec["known_bad"], [])          # the generated project and its render are fine on 7.43.0
        self.assertIn("7.43.0", [v for c in spec["caveats"] for v in c["versions"]])
        self.assertEqual(m["validation"]["gui_editing"], "partial")
        self.assertIn("rebuild", m["validation"]["gui_editing_note"])

    def test_a_caveat_is_a_note_not_a_warning(self):
        dep = {"name": "Kdenlive", "versions": {"caveats": [{"versions": ["7.43.0"], "scope": "GUI",
                                                             "note": "keep balance centred", "evidence": "#115"}]}}
        self.assertEqual(bp.version_findings(dep, "melt 7.43.0"), [])
        self.assertIn("keep balance centred", bp.version_notes(dep, "melt 7.43.0")[0])
        self.assertEqual(bp.version_notes(dep, "melt 7.44.0"), [])

    def test_a_malformed_versions_record_is_refused(self):
        m = json.loads(json.dumps(bp.load_manifests()["kdenlive-mlt"]))
        m["dependencies"][0]["versions"] = {"minimum": "new", "known_bad": [{"versions": ["7.43.0"]}],
                                            "caveats": [{"versions": ["7.43.0"]}]}
        problems = bp.validate_manifest(m)
        for part in ("minimum", "known_bad", "caveats"):
            self.assertTrue(any(part in p for p in problems), (part, problems))


class DiscoveryWarns(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-kdc-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "bin").mkdir()
        ff = self.tmp / "bin" / "ffmpeg"
        ff.write_text('#!/bin/sh\necho "ffmpeg version 8.0"\n')
        ff.chmod(0o755)
        bp._VERSION_CACHE.clear()

    def machine(self, mlt):
        melt = self.tmp / "apps" / "Kdenlive.app" / "Contents" / "MacOS" / "melt"
        melt.parent.mkdir(parents=True, exist_ok=True)
        melt.write_text(f'#!/bin/sh\necho "melt {mlt}"\n')
        melt.chmod(0o755)
        bp._VERSION_CACHE.clear()
        return {"PATH": str(self.tmp / "bin"), "HOME": str(self.tmp), "SPLICE87_APP_DIRS": str(self.tmp / "apps")}

    def test_doctor_deep_notes_the_gui_caveat_and_warns_only_below_the_minimum(self):
        env = self.machine("7.43.0")
        self.assertEqual(bp.discover(env)["kdenlive-mlt"]["notes"], [])          # no --version without --deep
        disc = bp.discover(env, versions=True)
        self.assertEqual(disc["kdenlive-mlt"]["status"], "available")
        self.assertEqual(disc["kdenlive-mlt"]["warnings"], [])
        self.assertTrue(any("balance centred" in n for n in disc["kdenlive-mlt"]["notes"]))
        self.assertTrue(any("7.43.0" in n for n in bp.strategy(disc)["notes"]))
        self.assertEqual(bp.strategy(disc)["warnings"], [])
        newer = bp.discover(self.machine("7.44.0"), versions=True)       # a later release: no caveat recorded
        self.assertEqual((newer["kdenlive-mlt"]["warnings"], newer["kdenlive-mlt"]["notes"]), ([], []))
        older = bp.discover(self.machine("7.37.0"), versions=True)       # Kdenlive 25.12.2's MLT: below the minimum
        self.assertTrue(any("older than the minimum" in w for w in older["kdenlive-mlt"]["warnings"]))


class LegacyProjects(unittest.TestCase):
    OLD = ('<filter mlt_service="volume" internal_added="237"><property name="level">1</property></filter>'
           '<filter mlt_service="panner" internal_added="237"><property name="start">0.5</property></filter>')

    def project(self, filters):
        root = Path(tempfile.mkdtemp(prefix="fe-kdc-"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        native = root / "out" / "timeline.kdenlive"
        native.parent.mkdir()
        native.write_text(f'<mlt><tractor id="tractor_A1"><track producer="p"/>{filters}</tractor></mlt>')
        result = root / "out" / "film.result.json"
        result.write_text(json.dumps({"stage": {"artifacts": [str(native)]}}))
        pointer = root / ".film-editor" / "independent" / "film.json"
        pointer.parent.mkdir(parents=True)
        pointer.write_text(json.dumps({"result": str(result), "backend": "kdenlive-mlt"}))
        return root, native

    def test_a_pre_132_project_gets_a_rebuild_warning(self):
        root, native = self.project(self.OLD)
        self.assertEqual(kdenlive_mlt.legacy_track_filters(native),
                         ["a track volume at level 1 dB", "an enabled audio track panner"])
        warnings = kdenlive_mlt.rebuild_warnings(root)
        self.assertEqual(len(warnings), 1)
        self.assertIn("rebuild", warnings[0])

    def test_the_current_generator_form_gets_none(self):
        root, native = self.project(kdenlive_project.TRACK_AUDIO_FILTERS)
        self.assertEqual(kdenlive_mlt.legacy_track_filters(native), [])
        self.assertEqual(kdenlive_mlt.rebuild_warnings(root), [])

    def test_check_reports_it(self):
        import independent_build as ib
        root, _ = self.project(self.OLD)
        production = root / "p.json"
        (root / "source.mov").touch()
        production.write_text(json.dumps({
            "width": 640, "height": 360, "rate": {"numerator": 30, "denominator": 1},
            "tracks": [{"id": "V1", "kind": "video"}],
            "media": [{"id": "camera", "file": "source.mov", "kind": "video", "sha256": sha256(b"").hexdigest()}],
            "clips": [{"id": "first", "track": "V1", "media": "camera", "start_frame": 0, "duration_frames": 30}]}))
        from io import StringIO
        out = StringIO()
        with patch("sys.stdout", out):
            ib.main(["check", "--production", str(production), "--sources", str(root), "--backend",
                     "kdenlive-mlt", "--project", str(root), "--conform", "off"])
        self.assertIn("written before 1.32", out.getvalue())


if __name__ == "__main__":
    unittest.main()
