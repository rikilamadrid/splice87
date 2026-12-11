#!/usr/bin/env python3
"""A finished build must carry its pictures: source preflight, timeline presence (linked media, overwrites, targeted
repairs) and exported-frame sampling. Synthetic files and the fake MCP server only; no Adobe application.

    python3 tests/test_media_presence.py
"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
sys.path.insert(0, str(HERE))
import media_presence as mp  # noqa: E402
import test_build_resume as tb  # noqa: E402
from test_build_resume import setUpModule, tearDownModule  # noqa: E402,F401

FFMPEG = shutil.which("ffmpeg") is not None


def seg(marker, body):
    return b"\xff" + bytes([marker]) + (len(body) + 2).to_bytes(2, "big") + body


def jpeg(sof=0xC0, precision=8, components=3, end=True):
    frame = bytes([precision]) + (8).to_bytes(2, "big") + (8).to_bytes(2, "big") + bytes([components]) + b"\x01\x11\x00" * components
    return b"\xff\xd8" + seg(0xE0, b"JFIF\x00" + b"\x00" * 7) + seg(sof, frame) + seg(0xDA, b"\x00" * 6) + b"\x12\x34" + (b"\xff\xd9" if end else b"")


class SourceFiles(unittest.TestCase):
    def test_jpeg_variants(self):
        self.assertEqual(mp.jpeg_structure(jpeg())[0], "ok")
        self.assertEqual(mp.jpeg_structure(jpeg(sof=0xC2))[0], "progressive-jpeg")
        self.assertEqual(mp.jpeg_structure(jpeg(sof=0xC9))[0], "unsupported-jpeg")
        self.assertEqual(mp.jpeg_structure(jpeg(precision=12))[0], "unsupported-jpeg")
        self.assertEqual(mp.jpeg_structure(jpeg(components=4))[0], "cmyk-jpeg")
        self.assertEqual(mp.jpeg_structure(jpeg(end=False))[0], "truncated")
        self.assertEqual(mp.jpeg_structure(b"\xff\xd8\xff\xe0")[0], "truncated")
        self.assertEqual(mp.jpeg_structure(b"GIF89a")[0], "not-an-image")

    def test_the_progressive_jpeg_is_named_with_its_fix(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "shot.jpg"
            p.write_bytes(jpeg(sof=0xC2))
            (f,) = mp.preflight_file(p, decode=False)
            self.assertEqual(f["id"], "progressive-jpeg")
            self.assertIn("baseline", f["fix"])

    def test_missing_empty_and_misnamed_files(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "e.png").write_bytes(b"")
            (d / "n.png").write_bytes(b"not a png at all")
            self.assertEqual(mp.preflight_file(d / "none.jpg")[0]["id"], "missing-file")
            self.assertEqual(mp.preflight_file(d / "e.png")[0]["id"], "empty")
            self.assertEqual(mp.preflight_file(d / "n.png", decode=False)[0]["id"], "not-an-image")
            (d / "ok.png").write_bytes(tb.PNG)
            self.assertEqual(mp.preflight_file(d / "ok.png", decode=False), [])

    @unittest.skipUnless(FFMPEG, "ffmpeg")
    def test_a_real_decode_and_a_real_failure(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "ok.png").write_bytes(tb.PNG)
            self.assertEqual(mp.preflight_file(d / "ok.png"), [])
            (d / "bad.mp4").write_bytes(b"\x00" * 2048)
            self.assertIn(mp.preflight_file(d / "bad.mp4")[0]["id"], ("undecodable", "no-picture-stream"))

    def test_the_plan_preflight_checks_each_file_once_and_only_pictures_need_a_picture(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "p.jpg").write_bytes(jpeg(sof=0xC2))
            plan = dict(video=[dict(kind="img", id="a", src="p.jpg", path=str(d / "p.jpg")),
                               dict(kind="img", id="b", src="p.jpg", path=str(d / "p.jpg"))],
                        audio=[dict(src="s.wav", path=str(d / "gone.wav"))])
            got = mp.preflight_plan(plan, decode=False)
            self.assertEqual(sorted(f["id"] for f in got), ["missing-file", "progressive-jpeg"])


def clip(name, kind, t0, t1, track=0, **kw):
    return dict(clipId=f"{kind}-{name}-{t0}", name=name, trackType=kind, trackIndex=track, start=t0, end=t1, **kw)


class TimelinePresence(unittest.TestCase):
    items = [dict(kind="clip", id="a", src="A.mov", t0=0, t1=4), dict(kind="img", id="g", src="g.png", t0=4, t1=6),
             dict(kind="mov", id="lt", src="lower.mov", t0=0, t1=2)]          # a graphic is not judged here

    def ids(self, clips, **kw):
        return sorted(f["id"] for f in mp.check_timeline(self.items, clips, **kw))

    def test_a_complete_timeline_is_clean(self):
        self.assertEqual(self.ids([clip("A.mov", "video", 0, 4), clip("A.mov", "audio", 0, 4), clip("g.png", "video", 4, 6)]), [])

    def test_audio_that_survived_without_its_picture_is_named(self):
        got = mp.check_timeline(self.items, [clip("A.mov", "audio", 0, 4), clip("g.png", "video", 4, 6)])
        self.assertEqual([f["id"] for f in got], ["audio-without-picture"])
        self.assertIn("A.mov", got[0]["where"])

    def test_a_background_or_under_picture_item_must_be_present_too(self):
        items = [dict(kind="clip", src="BG.mov", t0=0, t1=4, role="background"),
                 dict(kind="clip", src="UP.mov", t0=4, t1=8, under_picture=True)]
        got = mp.check_timeline(items, [])
        self.assertEqual(sorted(f["id"] for f in got), ["picture-missing", "picture-missing"])
        ok = [clip("BG.mov", "video", 0, 4), clip("UP.mov", "video", 4, 8)]
        self.assertEqual(mp.check_timeline(items, ok), [])

    def test_a_picture_with_nothing_at_all_is_missing(self):
        self.assertEqual(self.ids([clip("A.mov", "video", 0, 4)]), ["picture-missing"])

    def test_the_clip_count_can_match_while_a_picture_is_offline(self):
        for flag in (dict(offline=True), dict(mediaOffline=True), dict(online=False), dict(mediaStatus="Offline")):
            self.assertEqual(self.ids([clip("A.mov", "video", 0, 4, **flag), clip("g.png", "video", 4, 6)]),
                             ["picture-offline"], flag)

    def test_disabled_empty_and_partial_pictures(self):
        self.assertEqual(self.ids([clip("A.mov", "video", 0, 4, enabled=False), clip("g.png", "video", 4, 6)]), ["picture-disabled"])
        self.assertEqual(self.ids([clip("A.mov", "video", 0, 2), clip("g.png", "video", 4, 6)]), ["picture-missing"])
        self.assertEqual(self.ids([clip("A.mov", "video", 0, 2), clip("A.mov", "video", 2, 4), clip("g.png", "video", 4, 6)]), [])

    def test_a_picture_elsewhere_in_time_does_not_count(self):
        self.assertEqual(self.ids([clip("A.mov", "video", 10, 14), clip("g.png", "video", 4, 6)]), ["picture-missing"])

    def test_an_offline_project_item_is_found_although_the_native_clip_record_says_nothing(self):
        # Premiere 26.5.3 (native acceptance 2026-12-11): an offline picture's timeline record and get_clip_info carry
        # no offline field at all; only get_project_items / get_project_item_info report `offline: true`
        native = [clip("A.mov", "video", 0, 4, projectItemId="n7"), clip("g.png", "video", 4, 6, projectItemId="n8")]
        self.assertEqual(self.ids(native), [])
        listing = [{"name": "A.mov", "nodeId": "n7", "type": "clip", "offline": True},
                   {"name": "g.png", "nodeId": "n8", "type": "clip"}, {"name": "Bin", "nodeId": "b1", "type": "bin"}]
        self.assertEqual(mp.offline_item_ids(listing), {"n7"})
        got = mp.check_timeline(self.items, native, offline_items=mp.offline_item_ids(listing))
        self.assertEqual([f["id"] for f in got], ["picture-offline"])
        self.assertIn("project item offline", got[0]["problem"])

    def test_an_offline_item_nested_in_bins_is_found(self):
        listing = {"items": [
            {"name": "Bin", "nodeId": "b1", "type": "bin", "children": [
                {"name": "g.png", "nodeId": "n8", "type": "clip"},
                {"name": "Sub", "nodeId": "b2", "type": "bin", "items": [
                    {"name": "A.mov", "nodeId": "n7", "type": "clip", "offline": True}]}]},
            {"name": "C.mov", "nodeId": "n9", "type": "clip", "offline": False}]}
        self.assertEqual(mp.offline_item_ids(listing), {"n7"})
        native = [clip("A.mov", "video", 0, 4, projectItemId="n7"), clip("g.png", "video", 4, 6, projectItemId="n8")]
        got = mp.check_timeline(self.items, native, offline_items=mp.offline_item_ids(listing))
        self.assertEqual([f["id"] for f in got], ["picture-offline"])

    def test_the_timeline_command_reads_the_offline_state_from_the_project_items(self):
        d = Path(tempfile.mkdtemp(prefix="fe-mp-items-"))
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        (d / "plan.json").write_text(json.dumps({"video": self.items}))
        (d / "clips.json").write_text(json.dumps({"clips": [clip("A.mov", "video", 0, 4, projectItemId="n7"),
                                                            clip("g.png", "video", 4, 6, projectItemId="n8")]}))
        (d / "items.json").write_text(json.dumps([{"name": "A.mov", "nodeId": "n7", "type": "clip", "offline": True}]))
        args = ["timeline", "--plan", str(d / "plan.json"), "--clips", str(d / "clips.json"), "--json"]
        with mock.patch("sys.stdout"):
            self.assertEqual(mp.main(args), 0)
            self.assertEqual(mp.main(args + ["--items", str(d / "items.json")]), 2)

    def test_a_project_item_id_matches_a_renamed_clip(self):
        got = self.ids([clip("renamed", "video", 0, 4, projectItemId="n7"), clip("g.png", "video", 4, 6)],
                       project_ids={"A.mov": "n7"})
        self.assertEqual(got, [])


@unittest.skipUnless(FFMPEG, "ffmpeg")
class ExportedFrames(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-mp-"))
        self.master = self.tmp / "master.mp4"
        # 0-2 s a picture, 2-4 s flat black, 4-6 s a picture
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=10:d=2",
                        "-f", "lavfi", "-i", "color=c=black:s=320x180:r=10:d=2",
                        "-f", "lavfi", "-i", "testsrc2=s=320x180:r=10:d=2",
                        "-filter_complex", "[0][1][2]concat=n=3:v=1:a=0", "-pix_fmt", "yuv420p", str(self.master)],
                       check=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_blank_frame_where_a_picture_was_planned_is_found(self):
        items = [dict(kind="img", id="a", src="a.jpg", t0=0, t1=2), dict(kind="img", id="b", src="b.jpg", t0=2, t1=4),
                 dict(kind="clip", id="c", src="c.mov", t0=4, t1=6)]
        got = mp.check_export_frames(items, self.master)
        self.assertEqual([(f["id"], f["where"].split()[0]) for f in got], [("frame-blank", "b.jpg")])

    def test_an_intentionally_flat_item_is_not_judged_and_the_sample_is_bounded(self):
        items = [dict(kind="img", id="b", src="b.jpg", t0=2, t1=4, flat_ok=True)]
        self.assertEqual(mp.check_export_frames(items, self.master), [])
        many = [dict(kind="img", id=str(i), src=f"{i}.jpg", t0=i * 0.1, t1=i * 0.1 + 0.1) for i in range(50)]
        calls = []
        real = mp.frame_stats
        mp.frame_stats = lambda e, t, timeout=30: calls.append(t) or (100.0, 50.0)
        try:
            mp.check_export_frames(many, self.master, limit=7)
        finally:
            mp.frame_stats = real
        self.assertEqual(len(calls), 7)

    def test_an_unreadable_master_is_reported_not_assumed_fine(self):
        got = mp.check_export_frames([dict(kind="img", id="a", src="a.jpg", t0=0, t1=2)], self.tmp / "none.mp4")
        self.assertEqual([f["id"] for f in got], ["frame-unreadable"])


class BuildNeverFinishesWithoutPictures(tb.Base):
    """Through the real builder against the fake connector."""

    def test_a_progressive_jpeg_stops_before_any_native_call(self):
        (self.media / "g1.png").write_bytes(jpeg(sof=0xC2))            # even named .png: the bytes decide
        rc, out, err = self.build()
        self.assertEqual(rc, 2, out + err)
        self.assertIn("progressive", err)
        self.assertEqual(self.mutations(), [])
        # native acceptance 2026-12-11: re-running the same name (the refusal's own --working-copies recipe) is
        # judged on the media again, never refused because the refused run left a journal behind
        rc, out, err = self.build("--working-copies")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("cannot be imported as they are", err)   # these test bytes cannot be converted
        self.assertNotIn("an earlier run was interrupted", err)
        self.assertEqual(self.mutations(), [])

    def test_a_plan_that_contradicts_its_evidence_stops_before_any_native_call(self):
        plan = json.loads(self.plan.read_text())
        plan["video"][0]["claims"] = [{"kind": "date", "value": "2025-08-01"}]
        self.plan.write_text(json.dumps(plan))
        (self.plan.parent / "facts-inventory.json").write_text(json.dumps(
            {"sources": [{"src": "A001.mov", "captured_at": "2025-07-01T10:00:00Z"}]}))
        rc, out, err = self.build()
        self.assertEqual(rc, 2, out + err)
        self.assertIn("contradicts its evidence", err)
        self.assertEqual(self.mutations(), [])
        plan["video"][0]["fact_exceptions"] = [{"code": "date-contradicted", "reason": "quotes the diary",
                                                "approved_by": "Director", "at": "2026-12-05"}]
        self.plan.write_text(json.dumps(plan))
        rc, out, err = self.build(name="Test v02")
        self.assertEqual(rc, 0, out + err)

    def test_unresolved_claims_do_not_block_assembly_but_are_journaled(self):
        plan = json.loads(self.plan.read_text())
        plan["video"][0]["claims"] = [{"kind": "date", "value": "2025-07-01"}]
        self.plan.write_text(json.dumps(plan))
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("unresolved", err)
        facts = [r for r in self.journal("Test v01") if r.get("ev") == "facts"]
        self.assertEqual((facts[0]["unresolved"], facts[0]["contradictions"]), (1, 0))

    def test_a_linked_picture_lost_on_overwrite_never_ends_as_a_finished_build(self):
        rc, out, err = self.build(FAKE_PICTURE_LOST="A001.mov")
        self.assertNotEqual(rc, 0, out + err)
        self.assertIn("the picture is missing: only linked audio arrived", out + err)
        seq = next(q for q in self.fake()["sequences"] if q["name"] == "Test v01")
        self.assertTrue(any(c["name"] == "A001.mov" and c["trackType"] == "audio" for c in seq["clips"]),
                        "the scenario must leave the linked audio behind")
        self.assertFalse(any(c["name"] == "A001.mov" and c["trackType"] == "video" for c in seq["clips"]))

    def test_offline_picture_media_is_a_problem_even_when_the_counts_match(self):
        rc, out, err = self.build(FAKE_CLIP_OFFLINE="g2.png")
        self.assertNotEqual(rc, 0, out + err)
        self.assertIn("offline", out + err)

    def test_media_offline_only_on_its_project_item_still_stops_the_build(self):
        # the real connector's shape: the clip records say nothing, the project item says offline
        rc, out, err = self.build(FAKE_ITEM_OFFLINE="g2.png")
        self.assertNotEqual(rc, 0, out + err)
        self.assertIn("offline", out + err)

    def test_a_picture_lost_after_a_clean_build_is_found_and_repaired_without_touching_the_rest(self):
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        want = self.timeline("Test v01")
        state = self.fake()
        seq = next(q for q in state["sequences"] if q["name"] == "Test v01")
        seq["clips"] = [c for c in seq["clips"] if not (c["name"] == "B002.mov" and c["trackType"] == "video")]
        self.state.write_text(json.dumps(state))
        rc, out, err = self.build("--resume")
        self.assertNotEqual(rc, 0, "a resume must not report a build whose picture is gone as finished: " + out + err)
        rc, out, err = self.build("--resume", "--repair")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.timeline("Test v01"), want)

    def test_a_lost_background_picture_is_found_like_any_other(self):
        plan = json.loads(self.plan.read_text())
        plan["video"][1]["role"] = "background"
        self.plan.write_text(json.dumps(plan))
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        state = self.fake()
        seq = next(q for q in state["sequences"] if q["name"] == "Test v01")
        seq["clips"] = [c for c in seq["clips"] if not (c["name"] == "B002.mov" and c["trackType"] == "video")]
        self.state.write_text(json.dumps(state))
        rc, out, err = self.build("--resume")
        self.assertNotEqual(rc, 0, "a missing background exposes black: " + out + err)
        self.assertIn("B002.mov", out + err)

    def test_a_repair_that_loses_the_picture_again_is_not_reported_as_repaired(self):
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        state = self.fake()
        seq = next(q for q in state["sequences"] if q["name"] == "Test v01")
        seq["clips"] = [c for c in seq["clips"] if not (c["name"] == "B002.mov" and c["trackType"] == "video")]
        self.state.write_text(json.dumps(state))
        rc, out, err = self.build("--resume", "--repair", FAKE_PICTURE_LOST="B002.mov")
        self.assertNotEqual(rc, 0, out + err)


if __name__ == "__main__":
    unittest.main()
