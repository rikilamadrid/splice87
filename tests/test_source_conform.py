"""Source conform (scripts/source_conform.py) on generated, frame-numbered ffmpeg fixtures.

Every expectation about WHICH picture is displayed comes from the fixture's own construction (a barcode in each picture),
not from the code under test. Status of what this proves: synthetic-tested on generated media; the MLT cases below are
render-validated on those synthetic files only. No real footage, real film-editor home, Adobe application or
network is used."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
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
    }.items():
        SOURCES[name] = cf.make_source(folder / f"{name}.mp4", **kwargs)


def tearDownModule():
    ENV.restore()
    for folder in ROOT:
        shutil.rmtree(folder, ignore_errors=True)


def frames_at(rate, count):
    return Fraction(rate) ** -1 * count


def plan(name, start, frames, rate="30", **kwargs):
    table = sc.load_source(SOURCES[name])
    return table, sc.plan_range(table, start=Fraction(start), frames=frames, rate=Fraction(rate), **kwargs)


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
        offset = ev["origins"]["audio_offset_from_picture_ms"]
        self.assertAlmostEqual(offset, 78.0, delta=3)        # 100 ms delay less the AAC encoder priming, as measured
        self.assertTrue(ev["needs_conform"])
        out = ROOT[0] / "late.seg.mov"
        made = sc.render_segment(SOURCES["late_audio"], table, ev, out)
        self.assertAlmostEqual(made["audio"]["head_silence_samples"], offset / 1000 * 48000, delta=2)
        self.assertEqual(made["audio"]["samples"], 48000)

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
        self.assertTrue((Path(root) / "vfr.mp4").is_file())             # originals stay available in the media root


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


def find_melt():
    return ib.find_melt()


@unittest.skipUnless(HAVE_FFMPEG and find_melt(), "ffmpeg and a Kdenlive/MLT melt are required")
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
