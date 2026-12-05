"""Editing proxies: settings, timing contract, mapping and the refusal on the MLT path (no ffmpeg needed)."""

import json
import sys
import tempfile
import unittest
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import independent_build as ib
import proxies
from backends import fablecut

R30 = Fraction(30)


class ProxySettings(unittest.TestCase):
    def test_target_size_fits_1080_never_upscales_and_stays_even(self):
        self.assertEqual(proxies.target_size(3840, 2160, 1080), (1920, 1080))
        self.assertEqual(proxies.target_size(640, 360, 1080), (640, 360))
        self.assertEqual(proxies.target_size(608, 1080, 1080), (608, 1080))
        self.assertEqual(proxies.target_size(1080, 1920, 720), (720, 1280))
        w, h = proxies.target_size(3841, 2161, 720)
        self.assertEqual((w % 2, h % 2), (0, 0))

    def test_command_is_cfr_short_gop_yuv420p_with_audio_kept(self):
        cmd = proxies.ffmpeg_command("a.webm", "b.mp4", Fraction(30000, 1001), (1280, 720), True,
                                     {**proxies.DEFAULTS, "gop": 8})
        text = " ".join(cmd)
        self.assertIn("fps=30000/1001", text)
        self.assertIn("-fps_mode cfr", text)
        self.assertIn("-g 8", text)
        self.assertIn("-pix_fmt yuv420p", text)
        self.assertIn("-c:a aac", text)
        self.assertNotIn("-an", cmd)
        self.assertIn("-an", proxies.ffmpeg_command("a", "b", R30, (2, 2), False, proxies.DEFAULTS))


class ProxyTiming(unittest.TestCase):
    def clock(self, first, last):
        return {"first_pts": first, "last_pts": last}

    def test_matching_clocks_have_zero_offset(self):
        t = proxies.timing_check(self.clock(0.0, 9.95), self.clock(0.0, 9.9667), R30)
        self.assertTrue(t["ok"])
        self.assertEqual(t["offset_s"], 0.0)

    def test_an_offset_or_length_difference_of_a_frame_fails(self):
        self.assertFalse(proxies.timing_check(self.clock(0.0, 9.9), self.clock(0.05, 9.95), R30)["ok"])
        self.assertFalse(proxies.timing_check(self.clock(0.0, 9.9), self.clock(0.0, 10.2), R30)["ok"])


class ProxyGeneration(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name)
        (self.root / "cam.mov").write_bytes(b"camera")
        (self.root / "still.png").write_bytes(b"png")
        self.sha = sha256(b"camera").hexdigest()
        self.prod = {"width": 640, "height": 360, "rate": {"numerator": 30, "denominator": 1},
                     "media": [{"id": "cam", "file": "cam.mov", "kind": "video", "sha256": self.sha},
                               {"id": "still", "file": "still.png", "kind": "image"}]}
        self.src = {"width": 1920, "height": 1080, "has_audio": True, "first_pts": 0.0, "last_pts": 2.95, "frames": 88}
        self.out = {**self.src, "last_pts": 2.9667, "frames": 90}

    def fake_run(self, cmd, timeout=None):
        Path(cmd[-1]).write_bytes(b"proxy bytes")
        return ""

    def make(self, folder):
        with patch.object(proxies, "probe", side_effect=[self.src, self.out]), \
                patch.object(proxies, "_run", side_effect=self.fake_run) as run:
            return proxies.build_map(self.prod, self.root, folder, height=720, gop=10), run

    def test_mapping_records_digests_rate_frames_and_zero_offset(self):
        folder = self.root / "proxies"
        mapping, run = self.make(folder)
        entry = mapping["entries"]["cam"]
        self.assertEqual(mapping["media"], "proxy")
        self.assertEqual(entry["source_sha256"], self.sha)
        self.assertEqual(entry["proxy_sha256"], sha256(b"proxy bytes").hexdigest())
        self.assertEqual(entry["rate"], {"numerator": 30, "denominator": 1})
        self.assertEqual((entry["frames"], entry["timing"]["offset_s"]), (90, 0.0))
        self.assertTrue(Path(entry["proxy"]).is_relative_to(folder / self.sha))
        self.assertEqual(mapping["passthrough"], ["still"])
        self.assertEqual(run.call_count, 1)
        self.assertEqual([p.name for p in (folder / self.sha).iterdir() if p.suffix == ".mp4"],
                         [Path(entry["proxy"]).name])      # no partial file left behind

    def test_a_second_build_reuses_the_proxy_keyed_by_source_digest(self):
        folder = self.root / "proxies"
        first, _ = self.make(folder)
        with patch.object(proxies, "_run") as run, patch.object(proxies, "probe") as probe:
            second = proxies.build_map(self.prod, self.root, folder, height=720, gop=10)
        run.assert_not_called()
        probe.assert_not_called()
        self.assertTrue(second["entries"]["cam"]["reused"])
        self.assertEqual(second["entries"]["cam"]["proxy"], first["entries"]["cam"]["proxy"])

    def test_a_proxy_that_drifts_is_refused_and_leaves_nothing(self):
        self.out["first_pts"] = 0.2
        with patch.object(proxies, "probe", side_effect=[self.src, self.out]), \
                patch.object(proxies, "_run", side_effect=self.fake_run):
            with self.assertRaises(proxies.ProxyError):
                proxies.build_map(self.prod, self.root, self.root / "proxies")
        self.assertEqual(list((self.root / "proxies").rglob("*.mp4")), [])

    def test_a_changed_source_is_refused(self):
        self.prod["media"][0]["sha256"] = "0" * 64
        with self.assertRaises(proxies.ProxyError):
            proxies.build_map(self.prod, self.root, self.root / "proxies")


class ProxiesReachOnlyTheFableCutEditor(unittest.TestCase):
    def test_mlt_build_refuses_proxies_before_writing_anything(self):
        with tempfile.TemporaryDirectory() as home:
            home = Path(home)
            prod = {"width": 640, "height": 360, "rate": {"numerator": 30, "denominator": 1},
                    "tracks": [{"id": "V1", "kind": "video"}],
                    "media": [{"id": "cam", "file": "s.mov", "kind": "video"}],
                    "clips": [{"id": "c", "track": "V1", "media": "cam", "start_frame": 0, "duration_frames": 30}]}
            (home / "p.json").write_text(json.dumps(prod))
            (home / "s.mov").touch()
            artifacts = home / "out"
            artifacts.mkdir()
            with patch.object(ib, "negotiate", return_value={"ok": True, "warnings": [], "refused": []}), \
                    patch.object(ib, "measured") as measured:
                code = ib.main(["build", "--production", str(home / "p.json"), "--sources", str(home), "--project",
                                str(home), "--artifacts", str(artifacts), "--backend", "kdenlive-mlt",
                                "--proxies", str(home / "proxies")])
            self.assertEqual(code, 3)
            measured.assert_not_called()
            self.assertEqual(list(artifacts.iterdir()), [])

    def test_fablecut_media_points_at_the_proxy_and_the_original_stays_canonical(self):
        mapping = {"entries": {"camera": {"staged": "proxy/abc-source.mp4", "width": 640, "height": 360,
                                          "rate": {"numerator": 30, "denominator": 1}}}}
        with tempfile.TemporaryDirectory() as home:
            root = Path(home)
            (root / "source.mov").touch()
            doc = {"width": 640, "height": 360, "rate": {"numerator": 30, "denominator": 1},
                   "tracks": [{"id": "V1", "kind": "video"}],
                   "media": [{"id": "camera", "file": "source.mov", "kind": "video", "sha256": sha256(b"").hexdigest()}],
                   "clips": [{"id": "first", "track": "V1", "media": "camera", "start_frame": 0, "duration_frames": 30}]}
            with patch.object(fablecut.mapper, "probe", return_value={"duration": 3.0}):
                plain = fablecut.compile_plan(doc, root)
                proxied = fablecut.compile_plan(doc, root, proxies=mapping)
        self.assertEqual(plain["media"][0]["src"], "/media/source.mov")
        self.assertEqual(proxied["media"][0]["src"], "/media/proxy/abc-source.mp4")
        self.assertEqual(proxied["media"][0]["proxyOf"], "source.mov")
        self.assertEqual(doc["media"][0]["file"], "source.mov")


class SettingsKey(unittest.TestCase):
    def test_every_encode_setting_changes_the_cache_name(self):
        from fractions import Fraction
        base = proxies.settings_key(Fraction(30), dict(proxies.DEFAULTS))
        self.assertEqual(base, "1080p-30_1fps-g15")                     # defaults keep existing proxies reusable
        self.assertNotEqual(proxies.settings_key(Fraction(30), {**proxies.DEFAULTS, "crf": 28}), base)


if __name__ == "__main__":
    unittest.main()
