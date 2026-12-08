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
        ff("-f", "lavfi", "-i", "aevalsrc='0.3*sin(2*PI*220*t)*between(t,0.4,1.8)+0.002*(random(0)-0.5)':s=48000:d=4", d / "voice.wav")
        ff("-f", "lavfi", "-i", "aevalsrc='0.3*sin(2*PI*220*t)*between(t,0.4,1.8)':s=48000:d=4", d / "voice-clean.wav")      # no noise floor
        # a clip whose video stream starts 0.5 s after its audio: red for its first second, then blue
        ff("-f", "lavfi", "-i", "color=c=red:s=320x180:r=30:d=1", "-f", "lavfi", "-i", "color=c=blue:s=320x180:r=30:d=1", "-filter_complex",
           "[0][1]concat=n=2:v=1:a=0[v]", "-map", "[v]", "-c:v", "libx264", "-pix_fmt", "yuv420p", d / "offset-v.mkv")
        ff("-itsoffset", "0.5", "-i", d / "offset-v.mkv", "-f", "lavfi", "-t", "3", "-i", "sine=f=440", "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", d / "offset.mkv")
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

    def test_no_video_output_is_marked_unmastered_in_the_record_and_on_stdout(self):
        d = W["dir"]
        s = spec(audio=[{"id": "bed", "role": "music", "src": str(d / "bed.wav"), "in_s": 0, "start_s": 0, "dur_s": 4.0}])
        out = d / "out" / "nv.mp4"
        rec, rec_path = sc.render(s, out, no_video=True)
        self.assertEqual(rec["master"]["status"], "unmastered")
        self.assertEqual(json.loads(Path(rec_path).read_text())["master"]["status"], "unmastered")
        self.assertTrue(out.with_suffix(".wav").is_file())
        r = subprocess.run([sys.executable, str(Path(sc.__file__)), "render", str(s), "--out", str(d / "out" / "nv2.mp4"), "--no-video"], capture_output=True, text=True)
        self.assertIn("UNMASTERED", r.stdout, r.stderr)
        self.assertNotIn("LUFS", r.stdout)

    def test_the_master_is_audio_masters_on_the_encoded_file_and_its_record_is_kept(self):
        mm = self.rec["master"]
        self.assertEqual(mm["schema"], "splice87.audio-master/1")
        self.assertIn(mm["exit_code"], (0, 6))
        self.assertAlmostEqual(mm["result"]["integrated_lufs"], -18.0, delta=0.6)
        self.assertLessEqual(mm["result"]["true_peak_dbtp"], -2.0 + 0.05)
        self.assertFalse(mm["parameters"]["limiter"], "no hidden limiting: the limiter is an opt-in")
        self.assertTrue(Path(self.out).with_suffix(".master.json").is_file())
        self.assertNotIn("alimiter", " ".join(" ".join(c) for c in self.rec["commands"]), "study_compose no longer limits by itself")

    def test_stems_and_the_mix_are_32_bit_float_until_the_master(self):
        for name in ("stem-music.wav", "stem-dialogue.wav", "mix.wav"):
            r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_name", "-of", "csv=p=0",
                                str(W["dir"] / "stems" / name)], capture_output=True, text=True)
            self.assertEqual(r.stdout.strip(), "pcm_f32le", name)

    def test_the_j_cut_sound_starts_on_the_planned_frame_in_its_own_stem(self):
        regions, _ = ad.find_regions(W["dir"] / "stems" / "stem-ambience.wav", threshold_db=-60, margin_db=6, min_speech_s=0.2, floor_db=-90)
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
    def luma(self, path, x, y, t=0.0):
        raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", str(t), "-i", str(path), "-frames:v", "1", "-vf", f"format=gray,crop=1:1:{x}:{y}",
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

    def test_a_scrim_with_from_s_and_to_s_is_only_there_while_the_type_is(self):
        d = W["dir"]
        ff("-f", "lavfi", "-i", "color=c=white:s=320x180:r=30:d=4", "-c:v", "libx264", "-pix_fmt", "yuv420p", d / "white4.mp4")
        s = spec(duration_s=4.0, video=[{"id": "w", "src": str(d / "white4.mp4"), "in_s": 0, "start_s": 0, "dur_s": 4.0,
                                         "scrim": {"side": "bottom", "strength": 0.6, "from": 0.4, "from_s": 1.0, "to_s": 3.0, "ramp_s": 0.5}}])
        out = d / "scrim" / "timed.mp4"
        sc.render(s, out)
        before, during, after = (self.luma(out, 160, 175, t) for t in (0.4, 2.0, 3.6))
        self.assertGreater(before, 225, "no scrim before the type arrives")
        self.assertLess(during, 140, "full scrim while it is up")
        self.assertGreater(after, 225, "and none after it has left")
        self.assertGreater(self.luma(out, 160, 175, 1.25), during + 20, "it eases in over ramp_s, not a pop")
        for bad in ({"from_s": 3.0, "to_s": 1.0}, {"from_s": 0, "to_s": 9.0}, {"from_s": 1.0, "to_s": 1.6, "ramp_s": 0.5}):
            with self.assertRaises(sc.Refused):
                sc.plan(sc.load_spec(spec(video=[{"id": "w", "src": str(d / "white4.mp4"), "in_s": 0, "start_s": 0, "dur_s": 4.0,
                                                  "scrim": {"side": "bottom", "strength": 0.6, **bad}}])))

    def test_a_scrim_with_an_unknown_side_or_too_strong_is_refused(self):
        d = W["dir"]
        for bad in ({"side": "middle"}, {"strength": 0.99}):
            s = spec(video=[{"id": "r", "src": str(d / "red.mp4"), "in_s": 0, "start_s": 0, "dur_s": 2.0, "scrim": bad}])
            with self.assertRaises(sc.Refused):
                sc.plan(sc.load_spec(s))


@needs_ffmpeg
class Review(unittest.TestCase):
    """Regressions found in review."""

    def test_an_anchored_sound_lands_its_onset_on_the_anchor_inside_the_trimmed_range(self):
        d = W["dir"]
        a = sc.plan(sc.load_spec(spec(audio=[{"id": "t", "role": "sfx", "src": str(d / "tick.wav"), "in_s": 0.2, "onset_in_src_s": 0.5,
                                              "anchor_s": 2.0, "dur_s": 0.5}])))["audio"][0]
        self.assertAlmostEqual(a["start_s"], 2.0 - (0.5 - 0.2), places=6, msg="onset 0.3 s into the trimmed range lands on the anchor")
        with self.assertRaises(sc.Refused) as e:
            sc.plan(sc.load_spec(spec(audio=[{"id": "t", "role": "sfx", "src": str(d / "tick.wav"), "in_s": 0.4, "onset_in_src_s": 0.1, "anchor_s": 2.0}])))
        self.assertIn("before the in point", str(e.exception))

    def test_lead_and_tail_are_snapped_to_whole_frames_and_the_snap_is_reported(self):
        a = sc.plan(sc.load_spec(spec(audio=[{"id": "x", "role": "ambience", "from_video": "blue", "lead_s": 0.51, "tail_s": 0.0}])))["audio"][0]
        self.assertAlmostEqual(a["lead_s"], 0.5, places=6)
        self.assertEqual(a["split_edit"]["lead_frames"], 15)

    def test_a_zoom_below_one_and_a_duck_that_targets_its_own_stem_are_refused(self):
        d = W["dir"]
        with self.assertRaises(sc.Refused) as e:
            sc.plan(sc.load_spec(spec(video=[{"id": "r", "src": str(d / "red.mp4"), "dur_s": 2.0, "zoom": [0.9, 1.0]}])))
        self.assertIn(">= 1", str(e.exception))
        with self.assertRaises(sc.Refused) as e:
            sc.plan(sc.load_spec(spec(audio=[{"id": "v", "role": "dialogue", "src": str(d / "voice.wav")}],
                                      duck={"under": "dialogue", "targets": ["dialogue"]})))
        self.assertIn("cannot duck itself", str(e.exception))

    def test_a_source_whose_timestamps_do_not_start_at_zero_is_trimmed_by_its_own_clock(self):
        d = W["dir"]
        s = spec(duration_s=0.5, video=[{"id": "o", "src": str(d / "offset.mkv"), "in_s": 1.2, "start_s": 0, "dur_s": 0.5}])
        p = sc.plan(sc.load_spec(s))
        # The expected offset is the fixture's own: its video start minus the container start (what the ffmpeg CLI trims
        # by). It is about 0.5 s, but encoder priming of the AAC track moves the container start by a few ms on some
        # ffmpeg builds (0.523 on Ubuntu's), so the oracle is read from the file, not assumed.
        probe = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=start_time:stream=codec_type,start_time",
                                           "-of", "json", str(d / "offset.mkv")], capture_output=True, check=True, text=True).stdout)
        v0 = float(next(st["start_time"] for st in probe["streams"] if st["codec_type"] == "video"))
        expected = v0 - float(probe["format"].get("start_time") or 0.0)
        self.assertAlmostEqual(expected, 0.5, delta=0.05, msg="the fixture is offset by about half a second")
        self.assertAlmostEqual(p["video"][0]["pts0"], expected, delta=0.002)
        out = d / "offset" / "o.mp4"
        sc.render(s, out)
        px = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(out), "-frames:v", "1", "-vf", "scale=1:1,format=rgb24", "-f", "rawvideo", "-"],
                            capture_output=True, check=True).stdout
        self.assertGreater(px[2], px[0], "source time 1.2 s is in the blue second; trimming on the unshifted clock would give red")

    def test_a_clean_voice_with_no_noise_floor_stops_the_render_instead_of_ducking_nothing(self):
        d = W["dir"]
        s = spec(audio=[{"id": "v", "role": "dialogue", "src": str(d / "voice-clean.wav"), "dur_s": 4.0},
                        {"id": "m", "role": "music", "src": str(d / "bed.wav"), "dur_s": 4.0}],
                 duck={"under": "dialogue", "targets": ["music"], "depth_db": 10})
        with self.assertRaises(sc.Refused) as e:
            sc.render(s, d / "clean" / "c.mp4")
        self.assertIn("no noise floor", str(e.exception))
        s2 = spec(audio=[{"id": "v", "role": "dialogue", "src": str(d / "voice-clean.wav"), "dur_s": 4.0},
                         {"id": "m", "role": "music", "src": str(d / "bed.wav"), "dur_s": 4.0}],
                  duck={"under": "dialogue", "targets": ["music"], "depth_db": 10, "floor_db": -60})
        rec, _ = sc.render(s2, d / "clean" / "c2.mp4")
        self.assertEqual(len(rec["duck"]["regions"]), 1)

    def test_verify_with_no_cuts_is_its_own_status_not_a_pass(self):
        d = W["dir"]
        out = d / "nocuts" / "n.mp4"
        s = spec(video=[{"id": "red", "src": str(d / "red.mp4"), "in_s": 0, "start_s": 0, "dur_s": 4.0}])
        rec, path = sc.render(s, out)
        self.assertEqual(rec["cuts"], [])
        self.assertEqual(sc.main(["verify", str(path), "--export", str(out)]), 3)

    def test_a_mix_hotter_than_full_scale_is_not_clipped_before_the_master(self):
        d = W["dir"]
        s = spec(audio=[{"id": "m1", "role": "music", "src": str(d / "bed.wav"), "dur_s": 4.0, "gain_db": 12},
                        {"id": "m2", "role": "ambience", "src": str(d / "bed.wav"), "dur_s": 4.0, "gain_db": 12}])
        rec, _ = sc.render(s, d / "hot" / "h.mp4", keep_stems=d / "hot" / "stems")
        mix = d / "hot" / "stems" / "mix.wav"
        r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", str(mix), "-af", "astats=measure_overall=Peak_level", "-f", "null", "-"],
                           capture_output=True, text=True)
        peak = float(r.stderr.split("Peak level dB: ")[-1].split()[0])
        self.assertGreater(peak, 0.0, "the summed stems pass 0 dBFS and stay intact in float")
        self.assertLessEqual(rec["master"]["result"]["true_peak_dbtp"], -2.0 + 0.05, "the master brings the peak down by gain, not by clipping")


if __name__ == "__main__":
    unittest.main(verbosity=1)
