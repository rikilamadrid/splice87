#!/usr/bin/env python3
"""Kdenlive/MLT compatibility (issue #115): the generated project carries Kdenlive's neutral track mixer filters
(disabled, 0 dB, centred), and discovery warns on a bundled MLT recorded as known bad. No app, no network.

    python3 tests/test_kdenlive_compat.py
"""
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

    def test_the_kdenlive_manifest_records_tested_minimum_and_known_bad_versions(self):
        m = bp.load_manifests()["kdenlive-mlt"]
        self.assertEqual(bp.validate_manifest(m), [])
        spec = next(d for d in m["dependencies"] if d["name"] == "Kdenlive")["versions"]
        self.assertTrue(spec["tested"] and spec["minimum"] and spec["known_bad"])
        self.assertIn("7.43.0", [v for bad in spec["known_bad"] for v in bad["versions"]])

    def test_a_malformed_versions_record_is_refused(self):
        m = json.loads(json.dumps(bp.load_manifests()["kdenlive-mlt"]))
        m["dependencies"][0]["versions"] = {"minimum": "new", "known_bad": [{"versions": ["7.43.0"]}]}
        problems = bp.validate_manifest(m)
        self.assertTrue(any("minimum" in p for p in problems), problems)
        self.assertTrue(any("known_bad" in p for p in problems), problems)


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

    def test_doctor_deep_warns_on_the_known_bad_bundled_mlt_only(self):
        env = self.machine("7.43.0")
        self.assertEqual(bp.discover(env)["kdenlive-mlt"]["warnings"], [])       # no --version without --deep
        disc = bp.discover(env, versions=True)
        self.assertEqual(disc["kdenlive-mlt"]["status"], "available")
        self.assertTrue(any("7.43.0" in w for w in disc["kdenlive-mlt"]["warnings"]))
        self.assertTrue(any("7.43.0" in w for w in bp.strategy(disc)["warnings"]))
        newer = bp.discover(self.machine("7.44.0"), versions=True)       # a release after the known-bad snapshot
        self.assertEqual(newer["kdenlive-mlt"]["warnings"], [])
        older = bp.discover(self.machine("7.37.0"), versions=True)       # Kdenlive 25.12.2's MLT: below the minimum
        self.assertTrue(any("older than the minimum" in w for w in older["kdenlive-mlt"]["warnings"]))


if __name__ == "__main__":
    unittest.main()
