#!/usr/bin/env python3
"""scripts/study_compose.py on generated media: picture placement in frames, a J-cut's lead, dialogue-driven ducking,
mastering against a loudness target and the cut-frame verification. Clips are colour fields and gated tones made with
ffmpeg; nothing real is read.

    python3 tests/test_study_compose.py
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import audio_duck as ad  # noqa: E402
import study_compose as sc  # noqa: E402

needs_ffmpeg = unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
W = {}


def ff(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], check=True)


def setUpModule():
    d = W["dir"] = Path(tempfile.mkdtemp(prefix="fe-compose-"))
    if shutil.which("ffmpeg"):
        # red and blue fields, each with its own tone; a speech-like gated tone; a bed
        ff("-f", "lavfi", "-i", "color=c=red:s=320x180:r=30:d=4", "-f", "lavfi", "-i", "sine=f=440:d=4", "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", d / "red.mp4")
        ff("-f", "lavfi", "-i", "color=c=blue:s=320x180:r=30:d=4", "-f", "lavfi", "-i", "sine=f=880:d=4", "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", d / "blue.mp4")
        ff("-f", "lavfi", "-i", "aevalsrc='0.3*sin(2*PI*220*t)*between(t,0.4,1.8)':s=48000:d=4", d / "voice.wav")
        ff("-f", "lavfi", "-i", "aevalsrc='0.2*sin(2*PI*330*t)':s=48000:d=4:c=stereo", d / "bed.wav")
        ff("-f", "lavfi", "-i", "aevalsrc='0.9*exp(-30*t)*sin(2*PI*1200*t)':s=48000:d=1", d / "tick.wav")


def tearDownModule():
    shutil.rmtree(W.get("dir", ""), ignore_errors=True)


def spec(**kw):
    d = W["dir"]
    base = {"name": "t", "size": [320, 180], "fps": 30, "duration_s": 4.0,
            "video": [{"id": "red", "src": str(d / "red.mp4"), "in_s": 0, "start_s": 0, "dur_s": 2.0},
                      {"id": "blue", "src": str(d / "blue.mp4"), "in_s": 1.0, "start_s": 2.0, "dur_s": 2.0}],
            "audio": [], "master": {"target_lufs": -18.0, "true_peak_dbtp": -2.0}}
    base.update(kw)
    p = d / "spec.json"
    p.write_text(json.dumps(base))
    return p


@needs_ffmpeg
class Plan(unittest.TestCase):
    def test_placements_are_in_frames_and_hard_cuts_are_listed(self):
        p = sc.plan(sc.load_spec(spec()))
        self.assertEqual(p["frames"], 120)
        self.assertEqual([(v["start_frame"], v["end_frame"]) for v in p["video"]], [(0, 60), (60, 120)])
        self.assertEqual(p["cuts"], [{"between": ["red", "blue"], "frame": 60}])

    def test_a_j_cut_leads_the_picture_by_whole_frames_and_takes_the_sound_from_before_the_in_point(self):
        d = W["dir"]
        s = spec(audio=[{"id": "blue-snd", "role": "ambience", "from_video": "blue", "lead_s": 0.5, "fade_in_s": 0.3}])
        p = sc.plan(sc.load_spec(s))
        a = p["audio"][0]
        self.assertEqual((a["in_s"], a["start_s"], a["dur_s"]), (0.5, 1.5, 2.5))
        self.assertEqual(a["split_edit"]["kind"], "j-cut")
        self.assertEqual((a["split_edit"]["picture_cut_frame"], a["split_edit"]["audio_onset_frame"], a["split_edit"]["lead_frames"]), (60, 45, 15))
        s = spec(audio=[{"id": "x", "role": "ambience", "from_video": "blue", "lead_s": 1.5}])
        with self.assertRaises(sc.Refused) as e:
            sc.plan(sc.load_spec(s))
        self.assertIn("before the in point", str(e.exception))

    def test_an_l_cut_extends_the_outgoing_sound_past_the_picture(self):
        s = spec(audio=[{"id": "red-snd", "role": "ambience", "from_video": "red", "tail_s": 0.4}])
        a = sc.plan(sc.load_spec(s))["audio"][0]
        self.assertEqual((a["split_edit"]["kind"], a["split_edit"]["tail_frames"]), ("l-cut", 12))

    def test_ranges_outside_the_source_and_unknown_roles_are_refused_not_padded(self):
        d = W["dir"]
        bad = spec(video=[{"id": "red", "src": str(d / "red.mp4"), "in_s": 3.5, "start_s": 0, "dur_s": 2.0}])
        with self.assertRaises(sc.Refused) as e:
            sc.plan(sc.load_spec(bad))
        self.assertIn("outside", str(e.exception))
        with self.assertRaises(sc.Refused):
            sc.plan(sc.load_spec(spec(audio=[{"id": "a", "role": "narration", "src": str(d / "voice.wav")}])))
        with self.assertRaises(sc.Refused):
            sc.plan(sc.load_spec(spec(audio=[{"id": "a", "role": "music", "src": str(d / "voice.wav"), "in_s": 3.0, "dur_s": 2.0}])))
        with self.assertRaises(sc.Refused):
            sc.plan(sc.load_spec(spec(duck={"under": "dialogue", "targets": ["music"]})))


@needs_ffmpeg
class Render(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        d = W["dir"]
        s = spec(audio=[{"id": "voice", "role": "dialogue", "src": str(d / "voice.wav"), "in_s": 0, "start_s": 0, "dur_s": 4.0},
                        {"id": "bed", "role": "music", "src": str(d / "bed.wav"), "in_s": 0, "start_s": 0, "dur_s": 4.0, "gain_db": -6},
                        {"id": "blue-snd", "role": "ambience", "from_video": "blue", "lead_s": 0.5, "fade_in_s": 0.3, "gain_db": -12},
                        {"id": "tick", "role": "sfx", "src": str(d / "tick.wav"), "anchor_s": 2.0, "onset_in_src_s": 0.0}],
                 duck={"under": "dialogue", "targets": ["music"], "depth_db": 10, "attack_s": 0.15, "release_s": 0.4, "hold_s": 0.2})
        cls.out = d / "out" / "t.mp4"
        cls.rec, cls.rec_path = sc.render(s, cls.out, keep_stems=d / "stems")

    def test_the_export_has_the_planned_frames_picture_and_sound(self):
        r = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_entries", "stream=codec_type,nb_read_frames,width,height", "-of", "json", str(self.out)],
                           capture_output=True, text=True)
        streams = {s["codec_type"]: s for s in json.loads(r.stdout)["streams"]}
        self.assertEqual(int(streams["video"]["nb_read_frames"]), 120)
        self.assertEqual((streams["video"]["width"], streams["video"]["height"]), (320, 180))
        self.assertIn("audio", streams)

    def test_the_cut_is_found_in_the_decoded_export_on_the_planned_frame(self):
        rows = sc.verify(self.rec_path, self.out)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["found_frame"], 60)
        self.assertTrue(rows[0]["ok"])

    def test_the_music_is_ducked_by_the_requested_depth_under_the_voice_and_unity_outside(self):
        m = self.rec["duck"]["measured"]["music"]
        self.assertAlmostEqual(m["depth_db"]["mean"], 10.0, delta=0.2)
        self.assertEqual(m["problems"], [])
        self.assertAlmostEqual(self.rec["duck"]["regions"][0][0], 0.4, delta=0.05)
        self.assertEqual(self.rec["duck"]["regions_frames"][0][0], 12)
        for o in m["outside"]:
            self.assertAlmostEqual(o["change_db"], 0.0, delta=0.05)

    def test_the_master_reaches_the_target_without_passing_the_ceiling_and_is_measured_again(self):
        mm = self.rec["master"]
        self.assertAlmostEqual(mm["after"]["I"], -18.0, delta=0.6)
        self.assertLessEqual(mm["after"]["TP"], -2.0 + 0.05)
        self.assertEqual(mm["shortfall_lu"], 0.0)

    def test_the_j_cut_sound_starts_on_the_planned_frame_in_its_own_stem(self):
        regions, _ = ad.find_regions(W["dir"] / "stems" / "stem-ambience.wav", threshold_db=-60, margin_db=6, min_speech_s=0.2)
        self.assertTrue(regions)
        self.assertAlmostEqual(regions[0][0], 1.5, delta=0.1, msg="1.5 s = frame 45, fifteen frames before the picture cut at frame 60")
        edit = [a for a in self.rec["audio"] if a["id"] == "blue-snd"][0]["split_edit"]
        self.assertEqual(edit["lead_frames"], 15)

    def test_the_export_is_fully_tagged_bt709_so_delivery_qa_has_nothing_to_guess(self):
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=color_range,color_space,color_transfer,color_primaries",
                            "-of", "json", str(self.out)], capture_output=True, text=True)
        st = json.loads(r.stdout)["streams"][0]
        self.assertEqual((st["color_range"], st["color_space"], st["color_transfer"], st["color_primaries"]), ("tv", "bt709", "bt709", "bt709"))

    def test_the_record_lists_commands_sound_events_and_makes_no_listening_claim(self):
        self.assertTrue(self.rec["commands"])
        self.assertEqual([e["id"] for e in self.rec["timeline"]["events"]], ["tick"])
        self.assertAlmostEqual(self.rec["timeline"]["events"][0]["t"], 2.0)
        self.assertIn("no listening", self.rec["claims"])
        self.assertEqual(len(self.rec["output_sha256"]), 64)


@needs_ffmpeg
class Scrim(unittest.TestCase):
    def luma(self, path, x, y):
        raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-frames:v", "1", "-vf", f"format=gray,crop=1:1:{x}:{y}",
                              "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
        return raw[0]

    def test_a_bottom_scrim_darkens_the_lower_picture_and_leaves_the_top_alone(self):
        d = W["dir"]
        ff("-f", "lavfi", "-i", "color=c=white:s=320x180:r=30:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", d / "white.mp4")
        s = spec(duration_s=1.0, video=[{"id": "w", "src": str(d / "white.mp4"), "in_s": 0, "start_s": 0, "dur_s": 1.0,
                                         "scrim": {"side": "bottom", "strength": 0.6, "from": 0.4}}])
        out = d / "scrim" / "s.mp4"
        sc.render(s, out)
        top, mid, bottom = (self.luma(out, 160, y) for y in (5, 100, 175))
        self.assertGreater(top, 225, "above the start of the gradient the picture is untouched")
        self.assertLess(bottom, 140, "at the bottom edge a 0.6 scrim takes roughly 60 % of the light")
        self.assertGreater(mid, bottom)

    def test_a_scrim_with_an_unknown_side_or_too_strong_is_refused(self):
        d = W["dir"]
        for bad in ({"side": "middle"}, {"strength": 0.99}):
            s = spec(video=[{"id": "r", "src": str(d / "red.mp4"), "in_s": 0, "start_s": 0, "dur_s": 2.0, "scrim": bad}])
            with self.assertRaises(sc.Refused):
                sc.plan(sc.load_spec(s))


if __name__ == "__main__":
    unittest.main(verbosity=1)
