"""Source conform (scripts/source_conform.py) on generated, frame-numbered ffmpeg fixtures.

Every expectation about WHICH picture is displayed comes from the fixture's own construction (a barcode in each picture),
not from the code under test. Status of what this proves: synthetic-tested on generated media; the MLT cases below are
render-validated on those synthetic files only. No real footage, real film-editor home, Adobe application or
network is used."""
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
import wave
from copy import deepcopy
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "scripts"))
import conform_fixtures as cf  # noqa: E402
import fe_testkit  # noqa: E402
import independent_build as ib  # noqa: E402
import source_conform as sc  # noqa: E402

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
ENV = fe_testkit.ModuleEnv.temp_home()
SOURCES = {}
ROOT = []


def setUpModule():
    ENV.apply()
    if not HAVE_FFMPEG:
        return
    folder = Path(tempfile.mkdtemp(prefix="conform-fixtures-"))
    ROOT.append(folder)
    for name, kwargs in {
        "cfr30": dict(audio=True),
        "ntsc24": dict(rate="24000/1001"),
        "ntsc30": dict(rate="30000/1001"),
        "cfr25": dict(rate="25"),
        "offset": dict(video_offset=1.4, audio=True, audio_offset=1.45),
        "late_audio": dict(audio=True, audio_offset=0.1),
        "vfr": dict(drop_every=7, audio=True),
        "p10": dict(video_offset=0.5, audio=True, audio_offset=0.5, pix_fmt="yuv420p10le"),
        "wide43": dict(size=(96, 72)),                       # 4:3 picture for the pillarbox (contain) fit
        "tall": dict(size=(128, 96)),                        # 4:3-ish taller picture for the cover fit
    }.items():
        SOURCES[name] = cf.make_source(folder / f"{name}.mp4", **kwargs)
    SOURCES["ntsc_mkv"] = cf.make_source(folder / "ntsc.mkv", rate="30000/1001")
    SOURCES["static"] = cf.make_static(folder / "static.mp4")
    for scale in (30, 60):                                    # the same picture times, coarser video timescales
        SOURCES[f"ts{scale}"] = folder / f"ts{scale}.mp4"
        cf.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(SOURCES["late_audio"]), "-c", "copy",
                "-video_track_timescale", str(scale), str(SOURCES[f"ts{scale}"])])


def tearDownModule():
    ENV.restore()
    for folder in ROOT:
        shutil.rmtree(folder, ignore_errors=True)


def frames_at(rate, count):
    return Fraction(rate) ** -1 * count


def plan(name, start, frames, rate="30", **kwargs):
    table = sc.load_source(SOURCES[name])
    return table, sc.plan_range(table, start=Fraction(start), frames=frames, rate=Fraction(rate), **kwargs)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe required")
class PCMCarrier(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "example.wav"
        self.raw = bytes(range(256)) * 100       # distinct interleaved stereo PCM, four 30 fps frames
        with wave.open(str(self.source), "wb") as w:
            w.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
            w.writeframes(self.raw)
        self.plan = self.root / "plan.json"
        self.row = dict(id="cue", src=self.source.name, path=str(self.source),
                        source_sha256=hashlib.sha256(self.source.read_bytes()).hexdigest(),
                        t0=0, t1=0.1, sourceIn=0, sourceOut=0.1)
        self.folder = self.root / "prepared"

    def prepare(self, fps=30, **changes):
        self.plan.write_text(json.dumps({"fps": fps, "audio": [dict(self.row, **changes)]}))
        return sc.prepare_pcm_carrier(self.plan, "cue", self.folder)

    def test_exact_stereo_full_length_and_bound_receipt(self):
        receipt = self.prepare(sourceIn=1/30, sourceOut=4/30)
        self.assertEqual(receipt["plan_sha256"], hashlib.sha256(self.plan.read_bytes()).hexdigest())
        self.assertEqual(receipt["source"]["sha256"], self.row["source_sha256"])
        import intent
        self.assertTrue(intent.looks_derived(receipt["carrier"]["path"]))
        self.assertEqual(receipt["pcm"]["source_range_samples"], [1600, 6400])
        self.assertEqual(receipt["pcm"]["samples"], 6400)
        self.assertEqual(receipt["pcm"]["sha256"], hashlib.sha256(self.raw).hexdigest())
        movie = Path(receipt["carrier"]["path"])
        samples = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(movie), "-map", "0:a:0",
                                           "-c:a", "copy", "-f", "s16le", "-"])
        self.assertEqual(samples, self.raw)
        self.assertEqual(hashlib.sha256(movie.read_bytes()).hexdigest(), receipt["carrier"]["sha256"])
        self.assertEqual(json.loads((self.folder/"lineage.json").read_text()), receipt)
        with self.assertRaises(FileExistsError):
            sc.prepare_pcm_carrier(self.plan, "cue", self.folder)

    def test_plan_and_production_sound_decisions(self):
        for use in ("included", "ducked", "suppressed", "replaced", "removed", "unknown"):
            for form, decision in (("string", use), ("object", {"use": use})):
                with self.subTest(use=use, form=form):
                    self.folder = self.root / f"{use}-{form}"
                    if use in ("included", "ducked"):
                        receipt = self.prepare(source_audio=decision)
                        self.assertEqual(receipt["pcm"]["sha256"], hashlib.sha256(self.raw).hexdigest())
                    else:
                        with self.assertRaisesRegex(sc.ConformRefused, "audible playback"):
                            self.prepare(source_audio=decision)
                        self.assertFalse(self.folder.exists())
        for controls in ({"audio": False}, {"muted": True}, {"enabled": False}, {"disabled": True}):
            with self.subTest(controls=controls), self.assertRaisesRegex(sc.ConformRefused, "audible playback"):
                self.prepare(source_audio="included", **controls)
            self.assertFalse(self.folder.exists())

    def test_refuses_unapproved_or_unsupported_rows(self):
        for changes in ({"audio": False}, {"source_audio": {"use": "suppressed"}}, {"id": "other"},
                        {"source_sha256": "0"*64}, {"fps": "30000/1001"}, {"sourceIn": 0.01}):
            with self.subTest(changes=changes), self.assertRaises(sc.ConformRefused):
                self.prepare(**changes)
        self.assertFalse(self.folder.exists())

    def test_wrong_pcm_rate_channels_or_length_refused(self):
        for channels, rate, count in ((2, 44100, 6400), (1, 48000, 6400), (2, 48000, 6401)):
            with self.subTest(channels=channels, rate=rate, count=count):
                with wave.open(str(self.source), "wb") as w:
                    w.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
                    w.writeframes(bytes(channels * 2 * count))
                digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
                with self.assertRaises(sc.ConformRefused):
                    self.prepare(source_sha256=digest)
                self.assertFalse(self.folder.exists())

    def test_riff_timing_and_unknown_chunks_refused_even_when_pinned(self):
        def chunk(kind, payload):
            return struct.pack("<4sI", kind, len(payload)) + payload + bytes(len(payload) % 2)

        original = self.source.read_bytes()
        smpte = struct.pack("<9I", 0, 0, 20833, 60, 0, 30, 0x01020304, 0, 0)
        ixml = b"<BWFXML><SPEED><TIMESTAMP_SAMPLES_SINCE_MIDNIGHT_LO>172800000</TIMESTAMP_SAMPLES_SINCE_MIDNIGHT_LO></SPEED></BWFXML>"
        for kind, payload in [(b"smpl", smpte), (b"iXML", ixml), (b"bext", bytes(602)), (b"xxxx", b"unknown"),
                              (b"LIST", b"INFO"+chunk(b"ICRD", b"2026-12-08\0")),
                              (b"JUNK", b"unexpected"), (b"data", bytes(4))]:
            with self.subTest(kind=kind):
                body = original[8:] + chunk(kind, payload)  # metadata can appear after the full data payload
                updated = b"RIFF" + struct.pack("<I", len(body)) + body
                self.source.write_bytes(updated)
                with self.assertRaises(sc.ConformRefused):
                    self.prepare(source_sha256=hashlib.sha256(updated).hexdigest())
                self.assertFalse(self.folder.exists())
        self.source.write_bytes(original + chunk(b"iXML", ixml))  # beyond the claimed RIFF extent
        with self.assertRaisesRegex(sc.ConformRefused, "complete RIFF"):
            self.prepare(source_sha256=hashlib.sha256(self.source.read_bytes()).hexdigest())
        self.assertFalse(self.folder.exists())

    def test_riff_encoder_and_zero_padding_preserve_pcm(self):
        original = self.source.read_bytes()
        # A standard INFO/ISFT string and two legal padding chunk IDs, one with an odd-length payload.
        body = (original[8:] + b"LIST" + struct.pack("<I", 20) + b"INFOISFT" + struct.pack("<I", 8)
                + b"Encoder\0" + b"JUNK" + struct.pack("<I", 3) + bytes(4) + b"PAD " + struct.pack("<I", 4) + bytes(4))
        self.source.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
        receipt = self.prepare(source_sha256=hashlib.sha256(self.source.read_bytes()).hexdigest())
        self.assertEqual(receipt["pcm"]["sha256"], hashlib.sha256(self.raw).hexdigest())

    def test_corrupt_encoded_pcm_leaves_no_bundle(self):
        real_tool = sc.tool
        def corrupt_digest(cmd, **kwargs):
            if "-hash" in cmd:
                return "SHA256=" + "0"*64
            return real_tool(cmd, **kwargs)
        with unittest.mock.patch.object(sc, "tool", side_effect=corrupt_digest):
            with self.assertRaisesRegex(sc.ConformRefused, "full stereo PCM"):
                self.prepare()
        self.assertFalse(self.folder.exists())


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not installed")
class ExactBoundaries(unittest.TestCase):
    def test_constant_rate_sources_at_their_own_rate_need_no_conform_and_name_exact_pictures(self):
        for name, rate in (("cfr30", "30"), ("ntsc24", "24000/1001"), ("ntsc30", "30000/1001"), ("cfr25", "25")):
            with self.subTest(rate=rate):
                grid = Fraction(rate)
                table, ev = plan(name, Fraction(30) / grid, 20, rate)
                self.assertFalse(ev["needs_conform"], ev["reasons"])
                self.assertEqual((ev["first"]["index"], ev["last"]["index"]), (30, 49))
                self.assertEqual((ev["before"]["index"], ev["after"]["index"]), (29, 50))
                self.assertTrue(ev["mapping"]["one_to_one"])
                self.assertEqual(ev["cadence"]["kind"], "cfr")
                # the stream itself says picture 30 is number 30: read it back through the barcode
                numbers = cf.picture_numbers(SOURCES[name])
                self.assertEqual(numbers[ev["first"]["index"]], 30)
                self.assertEqual(numbers[ev["last"]["index"]], 49)

    def test_a_trim_within_one_timebase_tick_is_that_picture_and_a_larger_one_is_between_pictures(self):
        table = sc.load_source(SOURCES["ntsc24"])
        exact = table["times"][30]
        ev = sc.plan_range(table, start=exact + table["time_base"] / 2, frames=10, rate=Fraction(24000, 1001))
        self.assertEqual(ev["first"]["index"], 30)
        self.assertFalse(ev["trim"]["between_frames"])
        with self.assertRaises(sc.ConformRefused) as why:
            sc.plan_range(table, start=exact + 3 * table["time_base"] + Fraction(1, 5000), frames=10,
                          rate=Fraction(24000, 1001))
        self.assertIn("ambiguous", why.exception.reason)

    def test_non_zero_stream_origins_are_measured_and_conformed_to_exact_pictures_and_samples(self):
        table, ev = plan("offset", 1, 30)
        self.assertTrue(ev["needs_conform"])
        self.assertEqual(ev["origins"]["video_start_s"], "7/5")
        self.assertAlmostEqual(ev["origins"]["audio_offset_from_picture_ms"], 28.0, delta=2.5)
        self.assertEqual((ev["first"]["index"], ev["last"]["index"]), (30, 59))
        out = ROOT[0] / "offset.seg.mov"
        made = sc.render_segment(SOURCES["offset"], table, ev, out)
        ev["segment"] = made
        self.assertEqual(cf.picture_numbers(out), list(range(30, 60)))
        self.assertEqual(made["audio"]["samples"], 48000)
        check = sc.check_segment(out, SOURCES["offset"], table, ev)
        self.assertTrue(check["ok"], check)
        segment = sc.load_source(out)
        self.assertEqual(segment["video_origin"], 0)
        self.assertEqual(segment["streams"]["audio"]["_start"], 0)
        # audio content: the conformed audio lines up with the source audio window to the millisecond
        mine = sc.audio_samples(out, segment["video_origin"], Fraction(0), Fraction(1), segment["streams"])
        theirs = sc.audio_samples(SOURCES["offset"], table["video_origin"], Fraction(1), Fraction(1), table["streams"])
        lag, strength = sc.audio_lag(mine, theirs)
        self.assertLessEqual(abs(lag), 1)
        self.assertGreater(strength, 0.9)

    def test_other_containers_and_a_large_audio_lead_conform_to_the_same_pictures_and_sound(self):
        for ext in ("mov", "mkv"):
            for video, audio in ((2.0, 0.3), (0.5, 0.5)):
                with self.subTest(container=ext, video_start=video, audio_start=audio):
                    folder = ROOT[0] / f"{ext}-{video}-{audio}"
                    folder.mkdir()
                    source = cf.make_source(folder / f"s.{ext}", video_offset=video, audio=True, audio_offset=audio)
                    table = sc.load_source(source)
                    ev = sc.plan_range(table, start=Fraction(1), frames=30, rate=Fraction(30))
                    self.assertEqual(ev["origins"]["video_start_s"], str(Fraction(str(video))))
                    out = folder / "seg.mov"
                    ev["segment"] = sc.render_segment(source, table, ev, out)
                    self.assertEqual(cf.picture_numbers(out), list(range(30, 60)))
                    self.assertTrue(sc.check_segment(out, source, table, ev)["ok"])
                    segment = sc.load_source(out)
                    mine = sc.audio_samples(out, segment["video_origin"], Fraction(0), Fraction(1), segment["streams"])
                    theirs = sc.audio_samples(source, table["video_origin"], Fraction(1), Fraction(1), table["streams"])
                    lag, strength = sc.audio_lag(mine, theirs)
                    self.assertLessEqual(abs(lag), 1)
                    self.assertGreater(strength, 0.9)

    def test_audio_that_starts_after_the_picture_is_padded_with_exact_silence(self):
        table, ev = plan("late_audio", 0, 30)
        # independent of the module: ffprobe's own stream start times, and where the first burst actually plays
        probe = cf.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=start_time",
                        "-of", "csv=p=0", str(SOURCES["late_audio"])])
        offset = ev["origins"]["audio_offset_from_picture_ms"]
        self.assertAlmostEqual(offset, float(probe) * 1000, delta=1)
        self.assertAlmostEqual(offset, 78.0, delta=3)         # the 100 ms delay less AAC encoder priming
        self.assertTrue(ev["needs_conform"])
        out = ROOT[0] / "late.seg.mov"
        made = sc.render_segment(SOURCES["late_audio"], table, ev, out)
        self.assertAlmostEqual(made["audio"]["head_silence_samples"], offset / 1000 * 48000, delta=2)
        self.assertEqual(made["audio"]["samples"], 48000)
        # the conformed audio plays its first burst exactly where the source did, measured from the picture start
        self.assertAlmostEqual(cf.onset_ms(out), cf.onset_ms(SOURCES["late_audio"]), delta=2)
        self.assertAlmostEqual(cf.onset_ms(out), 300, delta=25)   # burst at 0.2 s of audio + the 0.1 s delay

    def test_a_coarse_video_timescale_is_refused_instead_of_selecting_the_wrong_pictures(self):
        # a timescale of 30 puts one whole picture in a tick: a trim cannot be told from the next picture
        table = sc.load_source(SOURCES["ts30"])
        self.assertEqual(table["time_base"], Fraction(1, 30))
        with self.assertRaises(sc.ConformRefused) as why:
            sc.plan_range(table, start=Fraction(1), frames=10, rate=Fraction(30))
        self.assertIn("cannot represent half", why.exception.reason)
        self.assertEqual(why.exception.evidence["shortest_interval_ms"], 33.333)
        self.assertTrue(any("-video_track_timescale" in a for a in why.exception.alternatives))
        # half-picture ticks are the finest allowed: still exact, never two pictures late
        table = sc.load_source(SOURCES["ts60"])
        ev = sc.plan_range(table, start=Fraction(1), frames=10, rate=Fraction(30))
        numbers = cf.picture_numbers(SOURCES["ts60"])
        self.assertEqual((numbers[ev["first"]["index"]], numbers[ev["last"]["index"]]), (30, 39))
        self.assertLessEqual(Fraction(ev["range"]["tolerance"]), table["time_base"] / 2)   # a quarter picture at most

    def test_a_millisecond_matroska_timebase_does_not_force_a_needless_conform(self):
        table = sc.load_source(SOURCES["ntsc_mkv"])
        self.assertEqual(table["time_base"], Fraction(1, 1000))
        rate = Fraction(30000, 1001)
        ev = sc.plan_range(table, start=Fraction(30) / rate, frames=10, rate=rate)
        self.assertTrue(ev["mapping"]["one_to_one"])
        self.assertFalse(ev["needs_conform"], ev["reasons"])
        self.assertAlmostEqual(ev["cadence"]["nominal_fps"], 29.97, places=2)

    def test_ten_bit_sources_keep_their_bit_depth_and_unsupported_formats_are_refused(self):
        table, ev = plan("p10", 1, 30)
        self.assertTrue(ev["needs_conform"])
        out = ROOT[0] / "p10.seg.mov"
        made = sc.render_segment(SOURCES["p10"], table, ev, out)
        self.assertEqual(made["pix_fmt"], "yuv420p10le")
        self.assertEqual(sc.load_source(out)["streams"]["video"]["pix_fmt"], "yuv420p10le")
        self.assertTrue(sc.check_segment(out, SOURCES["p10"], table, ev | {"segment": made})["ok"])
        odd = dict(table, streams={**table["streams"], "video": {**table["streams"]["video"], "pix_fmt": "yuv420p12le"}})
        with self.assertRaisesRegex(sc.ConformRefused, "cannot be kept in a conformed segment"):
            sc.plan_range(odd, start=Fraction(1), frames=10, rate=Fraction(30))

    def test_variable_rate_maps_each_slot_to_the_picture_displayed_then(self):
        table, ev = plan("vfr", 1, 30)
        self.assertEqual(ev["cadence"]["kind"], "vfr")
        self.assertTrue(ev["needs_conform"])
        kept = cf.kept_numbers(90, 7)
        wanted = [cf.shown_at(kept, 30, 1 + Fraction(k, 30)) for k in range(30)]
        out = ROOT[0] / "vfr.seg.mov"
        ev["segment"] = sc.render_segment(SOURCES["vfr"], table, ev, out)
        self.assertEqual(cf.picture_numbers(out), wanted)
        self.assertEqual(wanted[0], 30)
        self.assertEqual(wanted[-1], 58)                 # picture 59 does not exist; 60 is the next shot
        self.assertEqual(ev["mapping"]["repeated"], len(wanted) - len(set(wanted)))
        self.assertTrue(sc.check_segment(out, SOURCES["vfr"], table, ev)["ok"])

    def test_mixed_rate_sources_are_mapped_slot_by_slot_and_the_repeats_are_recorded(self):
        for name, rate_in in (("cfr25", Fraction(25)), ("ntsc30", Fraction(30000, 1001))):
            with self.subTest(source=name):
                start = Fraction(30) / rate_in
                table, ev = plan(name, start, 30, "30")
                out = ROOT[0] / f"{name}.mixed.mov"
                ev["segment"] = sc.render_segment(SOURCES[name], table, ev, out)
                wanted = [int((start + Fraction(k, 30)) * rate_in) for k in range(30)]        # exact: displayed at the slot
                self.assertEqual(cf.picture_numbers(out), wanted)
                self.assertEqual(ev["mapping"]["repeated"], 30 - len(set(wanted)))
                self.assertTrue(ev["needs_conform"])

    def test_a_trim_between_pictures_is_refused_with_evidence_unless_the_choice_is_recorded(self):
        with self.assertRaises(sc.ConformRefused) as why:
            plan("cfr30", Fraction(1) + Fraction(1, 60), 10)
        trim = why.exception.evidence["trim"]
        self.assertEqual((trim["displayed"]["index"], trim["next"]["index"]), (30, 31))
        self.assertAlmostEqual(trim["early_ms"], 16.667, places=2)
        self.assertAlmostEqual(trim["late_ms"], 16.667, places=2)
        self.assertTrue(any("between-frames display" in a for a in why.exception.alternatives))
        _, ev = plan("cfr30", Fraction(1) + Fraction(1, 60), 10, between_frames="display")
        self.assertEqual(ev["first"]["index"], 30)                 # the displayed picture, never the next one
        self.assertTrue(ev["trim"]["between_frames"])
        self.assertEqual(ev["trim"]["policy"], "display")
        self.assertTrue(ev["needs_conform"])
        self.assertIn("trim between pictures", " ".join(ev["reasons"]))

    def test_ranges_outside_the_decoded_stream_are_refused(self):
        with self.assertRaisesRegex(sc.ConformRefused, "beyond the verified picture duration"):
            plan("cfr30", 2, 31)                                       # picture 90 does not exist
        with self.assertRaisesRegex(sc.ConformRefused, "before the first presented picture"):
            plan("cfr30", Fraction(-1, 30), 5)
        _, ev = plan("cfr30", 2, 30)                                   # exactly to the last picture is fine
        self.assertEqual(ev["last"]["index"], 89)

    def test_retimed_ranges_are_refused_never_approximated(self):
        for speed in (2, "0.5", Fraction(1, 3)):
            with self.assertRaisesRegex(sc.ConformRefused, "retimed range"):
                plan("cfr30", 1, 10, speed=speed)
        self.assertIsNone(sc.check_speed(1))
        self.assertIsNone(sc.check_speed("1"))


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not installed")
class AdjacentShots(unittest.TestCase):
    shot = (Fraction(1), Fraction(2))                                   # picture numbers 30..59 are the middle shot

    def test_a_range_that_reaches_the_neighbouring_shot_is_refused_with_both_pictures(self):
        for start, frames, bad in ((Fraction(29, 30), 31, "first"), (Fraction(1), 31, "last")):
            with self.subTest(case=bad):
                with self.assertRaises(sc.ConformRefused) as why:
                    plan("cfr30", start, frames, shot=self.shot)
                self.assertIn("outside the confirmed shot", why.exception.reason)
                evidence = why.exception.evidence
                self.assertTrue(evidence["cross_shot"]["crosses"])
                self.assertFalse(evidence["ok"])
                self.assertEqual(evidence["cross_shot"]["confirmed_shot"], ["1", "2"])
                self.assertIsNotNone(evidence["before"] if bad == "first" else evidence["after"])

    def test_a_range_inside_the_shot_passes_and_an_intentional_excerpt_needs_its_reason(self):
        _, ev = plan("cfr30", 1, 30, shot=self.shot)
        self.assertFalse(ev["cross_shot"]["crosses"])
        self.assertTrue(ev["ok"])
        with self.assertRaisesRegex(sc.ConformRefused, "needs a recorded reason"):
            plan("cfr30", Fraction(29, 30), 31, shot=self.shot, allow_cross_shot=True)
        _, ev = plan("cfr30", Fraction(29, 30), 31, shot=self.shot, allow_cross_shot=True,
                     reason="match cut from the end of the previous shot")
        self.assertTrue(ev["cross_shot"]["crosses"])
        self.assertTrue(ev["cross_shot"]["intentional"])
        self.assertEqual(ev["cross_shot"]["reason"], "match cut from the end of the previous shot")
        self.assertTrue(ev["cross_shot"]["window"]["intentional_cross_shot"])     # the v1.21.0 record is kept verbatim

    def test_shot_bounds_must_be_decoded_picture_boundaries(self):
        with self.assertRaisesRegex(sc.ConformRefused, "exact decoded frame boundaries"):
            plan("cfr30", 1, 10, shot=(Fraction(999, 1000), Fraction(2)))


def make_production(media_dir, **overrides):
    sha = lambda name: hashlib.sha256((media_dir / name).read_bytes()).hexdigest()
    production = {
        "name": "conform", "width": 128, "height": 72, "rate": {"numerator": 30, "denominator": 1},
        "tracks": [{"id": "V1", "kind": "video"}],
        "media": [{"id": "vfr", "file": "vfr.mp4", "kind": "video", "sha256": sha("vfr.mp4")},
                  {"id": "off", "file": "offset.mp4", "kind": "video", "sha256": sha("offset.mp4")}],
        "clips": [{"id": "b", "track": "V1", "media": "vfr", "start_frame": 0, "duration_frames": 30, "in_frame": 30},
                  {"id": "c", "track": "V1", "media": "off", "start_frame": 30, "duration_frames": 20, "in_frame": 10}]}
    production.update(overrides)
    return production


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not installed")
class ProductionConform(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.production = make_production(ROOT[0])

    def test_analysis_flags_exactly_the_clips_that_need_a_conform(self):
        result = sc.analyze_production(self.production, ROOT[0])
        self.assertEqual(result["refused"], [])
        self.assertTrue(result["clips"]["b"]["needs_conform"])
        self.assertTrue(result["clips"]["c"]["needs_conform"])
        clean = deepcopy(self.production)
        clean["media"] = [{"id": "vfr", "file": "cfr30.mp4", "kind": "video",
                           "sha256": hashlib.sha256((ROOT[0] / "cfr30.mp4").read_bytes()).hexdigest()}]
        clean["clips"] = [clean["clips"][0]]
        self.assertFalse(sc.analyze_production(clean, ROOT[0])["clips"]["b"]["needs_conform"])

    def test_retimed_and_ambiguous_clips_are_refused_by_name_before_any_file_is_written(self):
        production = deepcopy(self.production)
        production["clips"][0]["speed"] = 2
        result = sc.analyze_production(production, ROOT[0])
        self.assertEqual([r["key"] for r in result["refused"]], ["default:b"])
        self.assertIn("retimed range", result["refused"][0]["reason"])
        production = deepcopy(self.production)
        production["clips"][0]["in_frame"] = 31       # the variable-rate source has no picture 31: 1.0333 s is between two
        refused = sc.analyze_production(production, ROOT[0])["refused"]
        self.assertEqual([r["key"] for r in refused], ["default:b"])
        self.assertIn("ambiguous", refused[0]["reason"])
        self.assertEqual(refused[0]["evidence"]["trim"]["displayed"]["index"], 26)
        derived, root, record = sc.conform_production(production, ROOT[0], self.work)
        self.assertIsNone(derived)
        self.assertFalse(record["ok"])
        self.assertFalse((self.work / "conformed").exists())

    def test_conform_production_swaps_only_the_media_of_clips_that_need_it(self):
        derived, root, record = sc.conform_production(self.production, ROOT[0], self.work)
        self.assertTrue(record["ok"])
        self.assertTrue(record["applied"])
        self.assertEqual(self.production, make_production(ROOT[0]))     # the canonical production is untouched
        clips = {c["id"]: c for c in derived["clips"]}
        self.assertEqual(clips["b"]["media"], "vfr.b.conform")
        self.assertNotIn("in_frame", clips["b"])
        self.assertEqual(clips["b"]["duration_frames"], 30)
        segment = Path(root) / next(m["file"] for m in derived["media"] if m["id"] == "vfr.b.conform")
        self.assertEqual(cf.picture_numbers(segment),
                         [cf.shown_at(cf.kept_numbers(90, 7), 30, 1 + Fraction(k, 30)) for k in range(30)])
        self.assertTrue(record["clips"]["b"]["segment"]["check"]["ok"])
        # both clips were conformed, so neither original is read any more: nothing is linked or copied for them
        self.assertEqual(sorted(m["id"] for m in derived["media"]), ["off.c.conform", "vfr.b.conform"])
        self.assertEqual(sorted(p.name for p in Path(root).iterdir()), sorted(m["file"] for m in derived["media"]))

    def test_only_media_still_in_use_is_linked_and_a_passthrough_clip_keeps_its_original(self):
        production = make_production(ROOT[0])
        production["media"].append({"id": "clean", "file": "cfr30.mp4", "kind": "video",
                                    "sha256": hashlib.sha256((ROOT[0] / "cfr30.mp4").read_bytes()).hexdigest()})
        production["media"].append({"id": "idle", "file": "static.mp4", "kind": "video",
                                    "sha256": hashlib.sha256((ROOT[0] / "static.mp4").read_bytes()).hexdigest()})
        production["clips"].append({"id": "d", "track": "V1", "media": "clean", "start_frame": 50,
                                    "duration_frames": 10, "in_frame": 30, "audio": False})
        derived, root, record = sc.conform_production(production, ROOT[0], self.work)
        self.assertFalse(record["clips"]["d"]["needs_conform"])
        self.assertEqual(sorted(m["id"] for m in derived["media"]), ["clean", "off.c.conform", "vfr.b.conform"])
        self.assertTrue((Path(root) / "cfr30.mp4").is_file())
        self.assertFalse((Path(root) / "static.mp4").exists())          # referenced by no element


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not installed")
class VariantsAndCoverage(unittest.TestCase):
    def test_a_variant_is_conformed_in_its_own_scope_and_leaves_the_default_alone(self):
        production = make_production(ROOT[0])
        production["variants"] = {"short": {"name": "short", "width": 128, "height": 72, "clips": [
            {"id": "s1", "track": "V1", "media": "vfr", "start_frame": 0, "duration_frames": 30, "in_frame": 30}]}}
        with tempfile.TemporaryDirectory() as work:
            derived, root, record = sc.conform_production(production, ROOT[0], work, "short")
            self.assertEqual(list(record["clips"]), ["s1"])
            self.assertEqual(derived["variants"]["short"]["clips"][0]["media"], "vfr.s1.conform")
            self.assertEqual([c["media"] for c in derived["clips"]], ["vfr", "off"])

    def test_pictures_hidden_by_a_title_are_verified_inward_and_a_fully_covered_clip_is_reported_unverified(self):
        production = {
            "name": "covered", "width": 128, "height": 72, "rate": {"numerator": 30, "denominator": 1},
            "tracks": [{"id": "V1", "kind": "video"}, {"id": "V2", "kind": "video"}],
            "media": [{"id": "cam", "file": "cfr30.mp4", "kind": "video",
                       "sha256": hashlib.sha256((ROOT[0] / "cfr30.mp4").read_bytes()).hexdigest()}],
            "clips": [{"id": "mid", "track": "V1", "media": "cam", "start_frame": 0, "duration_frames": 30,
                       "in_frame": 30, "audio": False}],
            "titles": [{"id": "t", "track": "V2", "text": "x", "start_frame": 25, "duration_frames": 5,
                        "entrance": {"type": "hold", "duration_frames": 0}, "exit": {"type": "hold"}}]}
        record = {"clips": sc.analyze_production(production, ROOT[0])["clips"]}
        with tempfile.TemporaryDirectory() as work:
            export = make_export(Path(work) / "e.mp4", [(SOURCES["cfr30"], 30, 30)])
            report = sc.verify_export(record, production, ROOT[0], export)
            self.assertTrue(report["ok"], report["problems"])
            last = next(c for c in report["clips"][0]["checks"] if c["which"] == "last")
            self.assertEqual((last["inward_offset"], last["nearest_index"]), (5, 54))
            production["titles"][0].update(start_frame=0, duration_frames=30)
            report = sc.verify_export(record, production, ROOT[0], export)
            self.assertTrue(all(c["verified"] is False for c in report["clips"][0]["checks"]))


def make_export(path, pictures, *, audio_source=None, audio_delay=0.0):
    """A synthetic 'export': the source segments cut by exact picture time with stream copy of nothing but pixels, so a
    test can build both a correct export and a contaminated one without any NLE."""
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    filters, labels = [], []
    for n, (source, start_picture, count) in enumerate(pictures):
        cmd += ["-i", str(source)]
        filters.append(f"[{n}:v]select='between(n,{start_picture},{start_picture + count - 1})',setpts=N/30/TB,"
                       f"fps=30,format=yuv420p[v{n}]")
        labels.append(f"[v{n}]")
    graph = ";".join(filters) + ";" + "".join(labels) + f"concat=n={len(labels)}:v=1:a=0[v]"
    maps = ["-map", "[v]"]
    if audio_source:
        source, start_s, seconds = audio_source
        cmd += ["-ss", f"{start_s}", "-t", f"{seconds}", "-i", str(source)]
        graph += f";[{len(pictures)}:a]adelay={int(audio_delay * 1000)}:all=1,asetpts=PTS-STARTPTS[a]"
        maps += ["-map", "[a]"]
    subprocess.run(cmd + ["-filter_complex", graph, *maps, "-c:v", "libx264", "-crf", "12", "-g", "1",
                          "-pix_fmt", "yuv420p", *(["-c:a", "aac", "-b:a", "128k"] if audio_source else []),
                          str(path)], check=True, capture_output=True)
    return path


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not installed")
class ExportReadback(unittest.TestCase):
    """verify_export reads the real file: it passes the intended pictures and fails a leaked neighbour or shifted sound."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.production = {
            "name": "readback", "width": 128, "height": 72, "rate": {"numerator": 30, "denominator": 1},
            "tracks": [{"id": "V1", "kind": "video"}],
            "media": [{"id": "cam", "file": "cfr30.mp4", "kind": "video",
                       "sha256": hashlib.sha256((ROOT[0] / "cfr30.mp4").read_bytes()).hexdigest()}],
            "clips": [{"id": "mid", "track": "V1", "media": "cam", "start_frame": 0, "duration_frames": 30,
                       "in_frame": 30}]}
        analysis = sc.analyze_production(self.production, ROOT[0])
        self.record = {"clips": analysis["clips"]}

    def verify(self, export, **kwargs):
        return sc.verify_export(self.record, self.production, ROOT[0], export, **kwargs)

    def test_the_intended_first_and_last_pictures_and_the_audio_offset_pass(self):
        export = make_export(self.work / "good.mp4", [(SOURCES["cfr30"], 30, 30)],
                             audio_source=(SOURCES["cfr30"], 1.0, 1.0))
        report = self.verify(export)
        self.assertTrue(report["ok"], report["problems"])
        checks = {c["which"]: c for c in report["clips"][0]["checks"]}
        self.assertEqual((checks["first"]["nearest_index"], checks["last"]["nearest_index"]), (30, 59))
        self.assertEqual(report["clips"][0]["audio"]["status"], "ok")
        self.assertLessEqual(report["clips"][0]["audio"]["max_abs_lag_ms"], 2)

    def test_one_leaked_adjacent_picture_at_either_end_fails_with_the_picture_it_matched(self):
        for start, which, got in ((29, "first", 29), (31, "last", 60)):
            with self.subTest(leak=which):
                # a window shifted by one picture: it starts one early (29..58) or ends one late (31..60)
                export = make_export(self.work / f"leak{start}.mp4", [(SOURCES["cfr30"], start, 30)])
                report = self.verify(export)
                self.assertFalse(report["ok"])
                self.assertTrue(any(f"matches source picture {got}" in p for p in report["problems"]), report["problems"])

    def test_grossly_wrong_pictures_fail_when_the_clip_is_a_plain_modelled_cut(self):
        # intended 30..59: a window five pictures late, in another shot, ten pictures early. None of them resembles
        # the intended picture or its two neighbours either side, and with nothing to blame it on that is a failure.
        for label, start in (("five late", 35), ("another shot", 65), ("ten early", 20)):
            with self.subTest(export=label):
                export = make_export(self.work / f"wrong{start}.mp4", [(SOURCES["cfr30"], start, 30)])
                report = self.verify(export)
                self.assertFalse(report["ok"], report)
                self.assertFalse(report["fully_verified"])
                checks = report["clips"][0]["checks"]
                self.assertEqual([c["status"] for c in checks], ["failed", "failed"])
                self.assertTrue(any("resembles no source picture" in p for p in report["problems"]), report["problems"])

    def test_a_black_export_fails_for_a_plain_clip_but_stays_unverified_under_a_declared_effect(self):
        black = self.work / "black.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=c=black:s=128x72:r=30:d=1", "-c:v", "libx264", "-g", "1", "-pix_fmt", "yuv420p",
                        str(black)], check=True, capture_output=True)
        report = self.verify(black)
        self.assertFalse(report["ok"])
        self.assertEqual([c["status"] for c in report["clips"][0]["checks"]], ["failed", "failed"])
        graded = deepcopy(self.production)
        graded["clips"][0]["grade"] = "warm"       # the readback cannot model it, so a poor match proves nothing
        report = sc.verify_export(self.record, graded, ROOT[0], black)
        self.assertFalse(report["fully_verified"])
        self.assertEqual([c["status"] for c in report["clips"][0]["checks"]], ["unverified", "unverified"])
        self.assertFalse([p for p in report["problems"] if "picture" in p], report["problems"])   # sound-less export

    def test_sound_shifted_beyond_the_stated_tolerance_fails_and_is_measured(self):
        export = make_export(self.work / "late.mp4", [(SOURCES["cfr30"], 30, 30)],
                             audio_source=(SOURCES["cfr30"], 1.0, 1.0), audio_delay=0.09)
        report = self.verify(export)
        self.assertFalse(report["ok"])
        audio = report["clips"][0]["audio"]
        self.assertEqual(audio["status"], "failed")
        self.assertAlmostEqual(audio["max_abs_lag_ms"], 90, delta=4)
        tolerant = self.verify(export, audio_tolerance_ms=120)
        self.assertTrue(tolerant["ok"], tolerant["problems"])

    def test_an_export_that_is_not_the_timeline_rate_is_reported(self):
        export = self.work / "wrong-rate.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(SOURCES["cfr30"]), "-vf",
                        "select='between(n,30,59)',setpts=N/25/TB,fps=25", "-c:v", "libx264", "-g", "1", str(export)],
                       check=True, capture_output=True)
        report = self.verify(export)
        self.assertFalse(report["ok"])
        self.assertTrue(any("constant 30.000 fps" in p for p in report["problems"]))


def export_from(source, vf, path, first=30, count=30):
    """A synthetic export of `count` pictures from `first`, put through the ffmpeg filter chain `vf`."""
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(source), "-vf",
                    f"select='between(n,{first},{first + count - 1})',setpts=N/30/TB,fps=30,{vf},format=yuv420p",
                    "-c:v", "libx264", "-crf", "12", "-g", "1", "-pix_fmt", "yuv420p", str(path)],
                   check=True, capture_output=True)
    return path


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not installed")
class ReadbackThroughTheFit(unittest.TestCase):
    """The export is compared with the source picture through the clip's own fit; what the model cannot reproduce is
    reported unverified, never failed and never silently passed."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)

    def production(self, file, **clip):
        row = {"id": "mid", "track": "V1", "media": "cam", "start_frame": 0, "duration_frames": 30,
               "in_frame": 30, "audio": False}
        row.update(clip)
        return {"name": "fit", "width": 128, "height": 72, "rate": {"numerator": 30, "denominator": 1},
                "tracks": [{"id": "V1", "kind": "video"}, {"id": "V2", "kind": "video"}],
                "media": [{"id": "cam", "file": file, "kind": "video",
                           "sha256": hashlib.sha256((ROOT[0] / file).read_bytes()).hexdigest()}], "clips": [row]}

    def verify(self, production, export):
        record = {"clips": sc.analyze_production(production, ROOT[0])["clips"]}
        return sc.verify_export(record, production, ROOT[0], export)

    def statuses(self, report):
        return [c["status"] for c in report["clips"][0]["checks"]]

    def test_a_pillarboxed_contain_fit_is_verified_through_the_same_geometry(self):
        export = export_from(SOURCES["wide43"], "scale=96:72,pad=128:72:16:0", self.work / "contain.mp4")
        report = self.verify(self.production("wide43.mp4"), export)
        self.assertTrue(report["ok"], report["problems"])
        self.assertEqual(self.statuses(report), ["verified", "verified"])

    def test_a_cover_fit_is_verified_through_the_same_crop(self):
        export = export_from(SOURCES["tall"], "scale=128:96,crop=128:72", self.work / "cover.mp4")
        report = self.verify(self.production("tall.mp4", fit="cover"), export)
        self.assertTrue(report["ok"], report["problems"])
        self.assertEqual(self.statuses(report), ["verified", "verified"])

    def test_the_right_pictures_still_fail_when_the_fit_is_applied_to_the_wrong_ones(self):
        export = export_from(SOURCES["wide43"], "scale=96:72,pad=128:72:16:0", self.work / "early.mp4", first=29)
        report = self.verify(self.production("wide43.mp4"), export)
        self.assertFalse(report["ok"])
        self.assertTrue(any("matches source picture 29, intended 30" in p for p in report["problems"]), report["problems"])

    def test_a_grade_is_matched_and_a_declared_reframe_is_unverified_while_an_undeclared_one_fails(self):
        graded = export_from(SOURCES["cfr30"], "eq=brightness=0.08:saturation=1.3", self.work / "graded.mp4")
        report = self.verify(self.production("cfr30.mp4"), graded)
        self.assertTrue(report["ok"], report["problems"])
        self.assertEqual(self.statuses(report), ["verified", "verified"])
        shrunk = export_from(SOURCES["cfr30"], "scale=64:36,pad=128:72:32:18", self.work / "shrunk.mp4")
        # a reframe the production does not declare is a wrong picture, not an unknown one
        report = self.verify(self.production("cfr30.mp4"), shrunk)
        self.assertFalse(report["ok"])
        self.assertEqual(self.statuses(report), ["failed", "failed"])
        # declared (a picture-in-picture or scale), the same export is only unverified
        report = self.verify(self.production("cfr30.mp4", scale=0.5), shrunk)
        self.assertTrue(report["ok"], report["problems"])
        self.assertEqual(self.statuses(report), ["unverified", "unverified"])
        self.assertEqual(len(report["unverified"]), 2)
        self.assertFalse(report["fully_verified"])

    def test_clips_with_effects_overlays_or_blends_are_reported_unverified(self):
        export = export_from(SOURCES["cfr30"], "null", self.work / "plain.mp4")
        report = self.verify(self.production("cfr30.mp4", opacity=0.5), export)
        self.assertEqual(self.statuses(report), ["unverified", "unverified"])
        self.assertIn("opacity", report["unverified"][0]["reason"])
        production = self.production("cfr30.mp4")
        production["titles"] = [{"id": "t", "track": "V2", "text": "x", "start_frame": 0, "duration_frames": 30,
                                 "entrance": {"type": "hold", "duration_frames": 0}, "exit": {"type": "hold"}}]
        report = self.verify(production, export)
        self.assertEqual(self.statuses(report), ["unverified", "unverified"])
        self.assertIn("covered", report["unverified"][0]["reason"])

    def test_neutral_transform_values_are_not_a_declared_transform(self):
        for key, value in (("scale", 1), ("scale", 1.0), ("scale", "100%"), ("scale", 100), ("scale", [1, 1]),
                           ("scale", {"x": 1, "y": 1}), ("opacity", 100), ("opacity", 1), ("opacity", "100%"),
                           ("crop", 0), ("crop", {"left": 0, "top": 0, "right": 0, "bottom": 0}), ("offset", 0),
                           ("offset", [0, 0]), ("position", {"x": 0, "y": 0}), ("rotation", 0), ("rotation", 0.0),
                           ("transform", {"scale": 1, "rotation": 0, "offset": [0, 0]}), ("grade", None),
                           ("effects", [])):
            with self.subTest(neutral=(key, value)):
                self.assertTrue(sc.neutral(key, value))
                self.assertIsNone(sc.declared_transform({key: value}))
        for key, value in (("scale", 0.5), ("scale", 0), ("opacity", 0), ("opacity", 50), ("opacity", "99%"),
                           ("crop", 4), ("crop", {"left": 0, "top": 8}), ("offset", [0, 12]), ("rotation", 5),
                           ("position", {"x": 0, "y": 3}), ("transform", {"scale": 1.2}), ("grade", "warm"),
                           ("effects", ["blur"]), ("scale", "big")):
            with self.subTest(real=(key, value)):
                self.assertFalse(sc.neutral(key, value))
                self.assertEqual(sc.declared_transform({key: value}), key)

    def test_a_clip_with_only_neutral_transforms_is_verified_not_downgraded(self):
        export = export_from(SOURCES["cfr30"], "null", self.work / "plain.mp4")
        neutral = dict(scale=1, opacity=100, crop=0, offset=[0, 0], rotation=0)
        report = self.verify(self.production("cfr30.mp4", **neutral), export)
        self.assertTrue(report["ok"], report["problems"])
        self.assertEqual(self.statuses(report), ["verified", "verified"])
        self.assertEqual(report["unverified"], [])
        # one real value among the neutral ones still declares the transform
        for real in ({"opacity": 0}, {"scale": 0.8}, {"rotation": 3}):
            with self.subTest(real=real):
                report = self.verify(self.production("cfr30.mp4", **{**neutral, **real}), export)
                self.assertEqual(self.statuses(report), ["unverified", "unverified"])
                self.assertIn(next(iter(real)), report["unverified"][0]["reason"])

    def test_look_alike_neighbours_are_unverified_and_never_counted_as_verified(self):
        static = SOURCES["static"]
        export = export_from(static, "null", self.work / "static.mp4")
        report = self.verify(self.production("static.mp4", in_frame=10), export)
        self.assertTrue(report["ok"])
        self.assertEqual(self.statuses(report), ["unverified", "unverified"])
        check = report["clips"][0]["checks"][0]
        self.assertTrue(check["indistinguishable_neighbours"])
        self.assertFalse(check["verified"])
        self.assertIn("one-picture slip cannot be excluded", check["reason"])

    def test_a_segment_that_starts_one_picture_early_is_caught_against_the_pictures_outside_the_range(self):
        table, ev = plan("cfr30", 1, 30)
        ev = dict(ev, segment={"audio": None})
        early = export_from(SOURCES["cfr30"], "null", self.work / "early.mov", first=29)       # pictures 29..58
        result = sc.check_segment(early, SOURCES["cfr30"], table, ev)
        self.assertFalse(result["ok"])
        self.assertIn("matches source picture 29, expected 30", result["problems"][0])
        late = export_from(SOURCES["cfr30"], "null", self.work / "late.mov", first=31)         # pictures 31..60
        self.assertFalse(sc.check_segment(late, SOURCES["cfr30"], table, ev)["ok"])


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not installed")
class SourceTables(unittest.TestCase):
    def test_packet_timestamps_agree_with_decoded_ones_and_each_source_is_probed_once(self):
        for name in ("vfr", "offset", "cfr30", "ntsc_mkv"):
            with self.subTest(source=name):
                packets = sc.af.picture_table(SOURCES[name], method="packets")
                decoded = sc.af.picture_table(SOURCES[name], method="frames")
                self.assertEqual((packets["method"], decoded["method"]), ("packets", "frames"))
                for key in ("ticks", "origin", "time_base", "source_sha256"):
                    self.assertEqual(packets[key], decoded[key], key)
        sc.TABLES.clear()
        with unittest.mock.patch.object(sc.af, "picture_table", wraps=sc.af.picture_table) as probe:
            first = sc.load_source(SOURCES["vfr"])
            again = sc.load_source(SOURCES["vfr"])
        self.assertIs(first, again)
        self.assertEqual(probe.call_count, 1)

    @unittest.skipUnless(HAVE_FFMPEG and "libx265" in subprocess.run(
        ["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout, "libx265 not available")
    def test_an_open_gop_copy_cut_does_not_take_its_origin_from_dropped_leading_pictures(self):
        with tempfile.TemporaryDirectory() as tmp:
            ts = cf.make_open_gop_cut(Path(tmp) / "open.ts")
            decoded = cf.picture_numbers(ts)
            packets = sc.af.picture_table(ts, method="frames")
            # the premise: the demuxer lists more pictures than the decoder presents
            listed = json.loads(subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "V:0", "-show_packets", "-show_entries", "packet=pts",
                 "-of", "json", str(ts)], capture_output=True, text=True).stdout)["packets"]
            self.assertGreater(len(listed), len(decoded))
            self.assertEqual(len(packets["ticks"]), len(decoded))     # (this one is the decoder's table)
            with self.assertRaises(ValueError) as refused:
                sc.af.picture_table(ts, method="packets")
            self.assertIn("not a keyframe", str(refused.exception))
            sc.TABLES.clear()
            table = sc.load_source(ts)
            self.assertEqual(table["method"], "frames")
            self.assertEqual(len(table["ticks"]), len(decoded))
            # source time 1.0 s is the 31st decoded picture, counted from the first one the decoder presents
            evidence = sc.plan_range(table, start=Fraction(1), frames=10, rate=Fraction(30))
            self.assertEqual(evidence["first"]["index"], 30)
            segment = Path(tmp) / "segment.mov"
            evidence["segment"] = sc.render_segment(ts, table, evidence, segment)
            self.assertEqual(cf.picture_numbers(segment), decoded[30:40])
            self.assertTrue(sc.check_segment(segment, ts, table, evidence)["ok"])
            sc.TABLES.clear()

    def test_invalid_packet_timestamps_fall_back_to_the_decoder(self):
        sc.TABLES.clear()
        real = sc.af.picture_table

        def packets_fail(source, timeout=None, method="frames"):
            if method == "packets":
                raise ValueError("packets lack a PTS")
            return real(source, timeout, method)

        with unittest.mock.patch.object(sc.af, "picture_table", side_effect=packets_fail):
            table = sc.load_source(SOURCES["cfr30"])
        self.assertEqual(table["method"], "frames")
        sc.TABLES.clear()

    def test_tables_persist_for_a_subprocess_and_a_changed_file_is_probed_again(self):
        sc.TABLES.clear()
        table = sc.load_source(SOURCES["offset"])
        with tempfile.TemporaryDirectory() as folder:
            sc.export_tables(folder)
            sc.TABLES.clear()
            sc.import_tables(folder)
            with unittest.mock.patch.object(sc.af, "picture_table", side_effect=AssertionError("probed again")):
                loaded = sc.load_source(SOURCES["offset"])
            for key in ("ticks", "times", "time_base", "video_origin", "source_sha256", "video_end", "method"):
                self.assertEqual(loaded[key], table[key], key)
            self.assertEqual(loaded["streams"]["audio"]["_start"], table["streams"]["audio"]["_start"])
            self.assertEqual(loaded["streams"]["format_start"], table["streams"]["format_start"])
            altered = Path(folder) / "copy.mp4"
            shutil.copy(SOURCES["offset"], altered)
            sc.TABLES.clear()
            sc.load_source(altered)
            sc.export_tables(folder)
            altered.write_bytes(altered.read_bytes() + b"\0")          # a different size: the stored table is stale
            sc.TABLES.clear()
            sc.import_tables(folder)
            self.assertNotIn(sc.file_key(altered), sc.TABLES)
        sc.TABLES.clear()

    def test_an_explicit_timeout_wins_and_the_default_scales_with_the_duration(self):
        self.assertEqual(sc.af.probe_timeout(SOURCES["cfr30"], 7), 7)
        self.assertGreaterEqual(sc.af.probe_timeout(SOURCES["cfr30"], None), 120)
        long_probe = subprocess.CompletedProcess([], 0, json.dumps({"format": {"duration": "7200"}}), "")
        with unittest.mock.patch.object(sc.af.subprocess, "run", return_value=long_probe):
            self.assertEqual(sc.af.probe_timeout(SOURCES["cfr30"], None), 120 + 4 * 7200)


def find_melt():
    return ib.find_melt()


def can_list_processes():
    """The measured render step sweeps the process list through the render gate (build_receipt.conflicting_processes);
    where that sweep cannot be read (a sandbox that refuses `ps`) the gate fails closed and nothing renders."""
    import build_receipt
    try:
        return build_receipt.conflicting_processes(build_receipt.DEFAULT_GATE_PROCESSES) is not None
    except (OSError, subprocess.SubprocessError):
        return False


@unittest.skipUnless(HAVE_FFMPEG and find_melt() and can_list_processes(),
                     "ffmpeg, a Kdenlive/MLT melt and a readable render-gate process sweep are required")
class MltRoute(unittest.TestCase):
    """The real MLT render on the synthetic variable-rate source: the raw route leaks the neighbouring shot's picture and
    the verification catches it; the conformed route delivers exactly the intended pictures."""

    @classmethod
    def setUpClass(cls):
        cls.work = Path(tempfile.mkdtemp(prefix="conform-mlt-"))
        cls.production = make_production(ROOT[0])
        (cls.work / "p.json").write_text(json.dumps(cls.production))
        cls.results = {}
        for mode in ("off", "auto"):
            project, artifacts = cls.work / f"project-{mode}", cls.work / f"art-{mode}"
            project.mkdir()
            artifacts.mkdir()
            run = subprocess.run(
                [sys.executable, str(HERE.parent / "scripts" / "independent_build.py"), "build", "--production",
                 str(cls.work / "p.json"), "--sources", str(ROOT[0]), "--project", str(project), "--artifacts",
                 str(artifacts), "--backend", "kdenlive-mlt", "--render", "--conform", mode, "--melt", find_melt()],
                capture_output=True, text=True, timeout=600)
            result_file = next(artifacts.glob("*/*.result.json"), None)
            cls.results[mode] = (run, json.loads(result_file.read_text()) if result_file else None, artifacts)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.work, ignore_errors=True)

    def test_without_the_conform_the_raw_export_leaks_the_neighbouring_shot_and_readback_catches_it(self):
        run, record, _ = self.results["off"]
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(record["status"], "render-validated")                 # the old structural checks pass it
        self.assertEqual(record["conform"], {"mode": "off", "applied": False})
        numbers = cf.picture_numbers(record["render"]["output"])
        self.assertEqual(numbers[29], 60)                                      # shot C leaked into shot B's last slot
        analysis = sc.analyze_production(self.production, ROOT[0])
        report = sc.verify_export({"clips": analysis["clips"]}, self.production, ROOT[0], record["render"]["output"])
        self.assertFalse(report["ok"])
        # the last slot of clip b shows the first picture of the next shot (number 60, decoded index 51), not index 50
        self.assertTrue(any("b: export last picture" in p and "matches source picture 51, intended 50" in p
                            for p in report["problems"]), report["problems"])
        self.assertFalse(any(p.startswith("c:") for p in report["problems"]), report["problems"])

    def test_with_the_conform_the_export_holds_exactly_the_intended_pictures(self):
        run, record, _ = self.results["auto"]
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(record["status"], "render-validated")
        self.assertTrue(record["conform"]["applied"])
        self.assertEqual({r["clip"]: r["action"] for r in record["conform"]["summary"]["clips"]},
                         {"b": "conformed", "c": "conformed"})
        numbers = cf.picture_numbers(record["render"]["output"])
        kept = cf.kept_numbers(90, 7)
        wanted = [cf.shown_at(kept, 30, 1 + Fraction(k, 30)) for k in range(30)] + list(range(10, 30))
        self.assertEqual(numbers, wanted)
        self.assertNotIn(60, numbers[:30])
        check = record["render"]["conform_check"]
        self.assertTrue(check["ok"], check["problems"])
        report = json.loads(Path(check["report"]).read_text())
        for clip in report["clips"]:
            self.assertTrue(all(c["ok"] and c["verified"] for c in clip["checks"]))
            self.assertEqual(clip["audio"]["status"], "ok")
            self.assertLessEqual(clip["audio"]["max_abs_lag_ms"], 2)
            self.assertLess(abs(clip["audio"]["export_audio_beyond_picture_ms"]), 33.4)
        self.assertEqual(report["audio_tolerance_ms"], 33.333)

    def test_the_conformed_build_keeps_the_original_production_identity(self):
        _, record, _ = self.results["auto"]
        self.assertEqual(record["production_sha256"], hashlib.sha256((self.work / "p.json").read_bytes()).hexdigest())
        evidence = json.loads(Path(record["conform"]["evidence"]).read_text())
        self.assertEqual(set(evidence["clips"]), {"b", "c"})
        self.assertTrue(evidence["clips"]["b"]["segment"]["check"]["ok"])
        self.assertTrue(all(len(v["source_sha256"]) == 64 for v in evidence["clips"].values()))


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not installed")
class BuildReadbackWiring(unittest.TestCase):
    """cmd_build with the staging and the render mocked (no melt): the conform and the readback run for real, so CI covers
    what a failed readback does to the record, the receipt note and mastering."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.artifacts = self.work / "out"
        self.artifacts.mkdir()
        self.production = {
            "name": "wired", "width": 128, "height": 72, "rate": {"numerator": 30, "denominator": 1},
            "tracks": [{"id": "V1", "kind": "video"}],
            "media": [{"id": "cam", "file": "cfr30.mp4", "kind": "video",
                       "sha256": hashlib.sha256((ROOT[0] / "cfr30.mp4").read_bytes()).hexdigest()}],
            "clips": [{"id": "mid", "track": "V1", "media": "cam", "start_frame": 0, "duration_frames": 30,
                       "in_frame": 30}]}
        self.good = make_export(self.work / "good.mp4", [(SOURCES["cfr30"], 30, 30)],
                                audio_source=(SOURCES["cfr30"], 1.0, 1.0))
        self.leaked = make_export(self.work / "leaked.mp4", [(SOURCES["cfr30"], 31, 30)],
                                  audio_source=(SOURCES["cfr30"], 1.0, 1.0))

    def build(self, export, *extra, production=None):
        (self.work / "p.json").write_text(json.dumps(production or self.production))
        real, labels = ib.measured, []

        def fake(cmd, backend, label, folder, outputs=(), gate=None, version=None):
            labels.append(label)
            if label == "stage":
                (folder / "stage.json").write_text(json.dumps({"ok": True, "artifacts": [str(folder / "p.kdenlive")]}))
                return {"exit_code": 0}, folder / "stage.receipt.json"
            if label == "render":
                shutil.copy(export, outputs[0])
                return {"exit_code": 0}, folder / "render.receipt.json"
            return real(cmd, backend, label, folder, outputs=outputs, gate=gate, version=version)

        with unittest.mock.patch.object(ib, "negotiate", return_value={"ok": True, "warnings": [], "refused": []}), \
                unittest.mock.patch.object(ib, "find_melt", return_value="/usr/bin/true"), \
                unittest.mock.patch.object(ib, "melt_versions", return_value=("25.0", "7.30.0")), \
                unittest.mock.patch.object(ib, "check_render", return_value={"ok": True, "measured": {}, "problems": []}), \
                unittest.mock.patch.object(ib, "measured", side_effect=fake):
            code = ib.main(["build", "--production", str(self.work / "p.json"), "--sources", str(ROOT[0]),
                            "--project", str(self.work), "--artifacts", str(self.artifacts), "--backend", "kdenlive-mlt",
                            "--render", *extra])
        record = json.loads(next(self.artifacts.glob("*/*.result.json")).read_text())
        return code, record, labels

    def test_a_correct_export_passes_and_keeps_render_validated(self):
        code, record, labels = self.build(self.good)
        self.assertEqual(code, 0)
        self.assertEqual(labels, ["stage", "render"])          # constant-rate source with zero origins: passthrough
        self.assertFalse(record["conform"]["applied"])
        self.assertEqual(record["status"], "render-validated")
        self.assertTrue(record["render"]["ok"])
        check = record["render"]["conform_check"]
        self.assertTrue(check["ok"])
        self.assertEqual(check["unverified_count"], 0)
        self.assertTrue(check["fully_verified"])
        self.assertEqual(check["clips"], [{"clip": "mid", "pictures": ["verified", "verified"], "audio": "ok"}])

    def test_a_failed_readback_is_not_a_successful_render_and_is_never_mastered(self):
        with unittest.mock.patch.object(ib, "master_step", side_effect=AssertionError("mastered a bad export")):
            code, record, labels = self.build(self.leaked, "--master", "--destination", "youtube")
        self.assertEqual(code, 1)
        self.assertEqual(record["outcome"], "failed")
        self.assertEqual(record["status"], "implemented", "a failed render is capped in the status vocabulary")
        self.assertFalse(record["render"]["ok"])
        self.assertFalse(record["ok"])
        self.assertNotIn("master", labels)
        self.assertNotIn("master_audio", record["render"])
        self.assertTrue(any("matches source picture" in p for p in record["render"]["problems"]))
        self.assertFalse(record["master"])
        # the director-intent receipt note reads render.ok: it must not call this a successful render
        import intent
        note = intent.render_receipt_note(str(self.work / "p.json"), next(self.artifacts.glob("*/*.result.json")))
        self.assertIn("does not establish a successful render", note)

    def test_unverified_boundaries_are_counted_and_keep_the_status_below_render_validated(self):
        production = deepcopy(self.production)
        production["clips"][0]["grade"] = "warm"          # a picture change the readback cannot model
        code, record, _ = self.build(self.good, production=production)
        self.assertEqual(code, 0)
        self.assertTrue(record["render"]["ok"])
        self.assertEqual(record["status"], "synthetic-tested")
        check = record["render"]["conform_check"]
        self.assertEqual(check["unverified_count"], 2)
        self.assertFalse(check["fully_verified"])
        self.assertEqual(check["clips"][0]["pictures"], ["unverified", "unverified"])
        self.assertFalse(record["master"])
        # the receipt note must not call a render with unverified boundaries simply successful
        import intent
        note = intent.render_receipt_note(str(self.work / "p.json"), next(self.artifacts.glob("*/*.result.json")))
        self.assertIn("2 boundary check(s)", note)
        self.assertIn("unverified", note)
        self.assertNotIn("The successful render receipt", note)

    def test_conform_off_says_plainly_that_boundaries_were_not_checked(self):
        import intent
        code, record, _ = self.build(self.good, "--conform", "off")
        self.assertEqual(code, 0)
        self.assertEqual(record["conform"], {"mode": "off", "applied": False})
        self.assertNotIn("conform_check", record["render"])
        note = intent.render_receipt_note(str(self.work / "p.json"), next(self.artifacts.glob("*/*.result.json")))
        self.assertIn("--conform off", note)
        self.assertIn("were not checked", note)
        self.assertIn("does not establish", note)
        for word in ("successful", "verified"):
            self.assertNotIn(word, note.replace("unverified", ""))

    def test_the_receipt_note_calls_only_a_fully_verified_conform_successful(self):
        import intent
        production = self.work / "note-production.json"
        production.write_text("{}")
        digest = hashlib.sha256(production.read_bytes()).hexdigest()

        def note(check):
            receipt = self.work / "note-receipt.json"
            render = {"ok": True} if check is None else {"ok": True, "conform_check": check}
            receipt.write_text(json.dumps({"production_sha256": digest, "render": render}))
            return intent.render_receipt_note(str(production), receipt)

        self.assertIn("The successful render receipt", note(None))
        self.assertIn("The successful render receipt", note({"ok": True, "fully_verified": True,
                                                              "unverified_count": 0}))
        self.assertIn("3 boundary check(s)", note({"ok": True, "fully_verified": False, "unverified_count": 3}))
        self.assertNotIn("The successful render receipt", note({"ok": True}))


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not installed")
class BuildEntrypoint(unittest.TestCase):
    """independent_build.py: refusals happen before anything is written, and the choice to skip is recorded."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.production = make_production(ROOT[0])
        self.production["clips"][1]["in_frame"] = 10

    def run_build(self, production, *extra):
        (self.work / "p.json").write_text(json.dumps(production))
        project = self.work / "project"
        project.mkdir(exist_ok=True)
        artifacts = self.work / "art"
        artifacts.mkdir(exist_ok=True)
        return subprocess.run(
            [sys.executable, str(HERE.parent / "scripts" / "independent_build.py"), "build", "--production",
             str(self.work / "p.json"), "--sources", str(ROOT[0]), "--project", str(project), "--artifacts",
             str(artifacts), "--backend", "kdenlive-mlt", "--melt", "/usr/bin/true", *extra],
            capture_output=True, text=True, timeout=120), artifacts

    def test_an_ambiguous_trim_stops_the_build_with_its_evidence_and_writes_nothing(self):
        production = deepcopy(self.production)
        production["clips"][0]["in_frame"] = 31       # no picture 31 in the variable-rate source
        run, artifacts = self.run_build(production)
        self.assertEqual(run.returncode, 3)
        self.assertIn("ambiguous", run.stderr)
        self.assertIn('"displayed"', run.stderr)                    # the measured neighbours are in the refusal
        self.assertEqual(list(artifacts.iterdir()), [])

    def test_check_reports_the_conform_plan_and_refusals(self):
        (self.work / "p.json").write_text(json.dumps(self.production))
        run = subprocess.run([sys.executable, str(HERE.parent / "scripts" / "independent_build.py"), "check",
                              "--production", str(self.work / "p.json"), "--sources", str(ROOT[0]), "--backend",
                              "kdenlive-mlt", "--json"], capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(report["conform"]["needs_conform"], 2)
        self.assertEqual(report["conform"]["refused"], [])

    def test_the_spec_file_carries_the_confirmed_shot_and_the_cross_shot_decision(self):
        production = deepcopy(self.production)
        production["clips"][0]["in_frame"] = 29                       # starts in the previous shot
        production["clips"][0]["duration_frames"] = 31
        spec = {"schema": sc.SPEC_SCHEMA, "clips": {"b": {"confirmed_shot": ["1", "2"]}}}
        result = sc.analyze_production(production, ROOT[0], spec=spec)
        self.assertEqual([r["key"] for r in result["refused"]], ["default:b"])
        self.assertIn("outside the confirmed shot", result["refused"][0]["reason"])
        spec["clips"]["b"].update(allow_cross_shot=True, reason="J-cut from the previous shot")
        result = sc.analyze_production(production, ROOT[0], spec=spec)
        self.assertEqual(result["refused"], [])
        self.assertTrue(result["clips"]["b"]["cross_shot"]["intentional"])


if __name__ == "__main__":
    unittest.main()
