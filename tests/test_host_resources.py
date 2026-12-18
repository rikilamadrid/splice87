#!/usr/bin/env python3
"""Host-resource safety for native builds, entirely synthetic: the memory gate's policy, bounded batches, verified
checkpoints, pause and resume. Samples come from files; the connector is the fake MCP server. No Adobe application
is read, launched or touched.

    python3 tests/test_host_resources.py
"""
import json
import os
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
sys.path.insert(0, str(HERE))
import host_memory as hm  # noqa: E402
import test_build_resume as tb  # noqa: E402
from test_build_resume import setUpModule, tearDownModule  # noqa: E402,F401  (module environment)

PHYS = 64 * 1024                      # a 64 GB host, in MB


def sample(app_gb=4, pressure=1, swap_gb=0.0, **extra):
    return dict(pressure=pressure, swap_used_mb=swap_gb * 1024, swap_total_mb=8192, physical_mb=PHYS,
                apps={"Adobe Premiere Pro": app_gb * 1024}, **extra)


class Feed:
    """A sampler returning the given samples in order, the last one repeating."""

    def __init__(self, *rows):
        self.rows, self.i = list(rows), 0

    def __call__(self):
        row = self.rows[min(self.i, len(self.rows) - 1)]
        self.i += 1
        return dict(row, t=float(self.i))


class Parsing(unittest.TestCase):
    def test_swapusage(self):
        self.assertEqual(hm.parse_swapusage("total = 4096.00M  used = 1500.25M  free = 2595.75M  (encrypted)"),
                         (4096.0, 1500.25))
        self.assertEqual(hm.parse_swapusage("total = 2.00G  used = 0.50G"), (2048.0, 512.0))
        self.assertEqual(hm.parse_swapusage(""), (None, None))

    def test_process_table_sums_helpers_per_application(self):
        text = ("  2097152 /Applications/Adobe Premiere Pro 2026/Adobe Premiere Pro 2026.app/Contents/MacOS/Adobe Premiere Pro\n"
                "  1048576 /Applications/Adobe Premiere Pro 2026/Adobe Premiere Pro 2026.app/Contents/Frameworks/Adobe Premiere Pro Helper\n"
                "   512000 /usr/bin/other\n bad line\n")
        got = hm.parse_ps(text)
        self.assertEqual(list(got), ["Adobe Premiere Pro"])
        self.assertAlmostEqual(got["Adobe Premiere Pro"], 3072.0)

    def test_an_unreadable_host_is_unknown_not_zero(self):
        s = hm.sample_host(run=lambda cmd, timeout=5: "")
        self.assertIsNone(s["pressure"])
        self.assertIsNone(s["swap_used_mb"])
        self.assertEqual(s["apps"], {})


class GatePolicy(unittest.TestCase):
    def gate(self, *rows, **policy):
        return hm.MemoryGate(hm.Policy(**policy), Feed(*rows))

    def test_a_healthy_host_passes(self):
        v = self.gate(sample()).observe(0)
        self.assertEqual((v.level, v.reasons), ("ok", []))

    def test_critical_pressure_stops_even_with_a_small_footprint(self):
        v = self.gate(sample(app_gb=2, pressure=4)).observe(0)
        self.assertEqual(v.level, "stop")
        self.assertIn("critical", v.reasons[0])

    def test_warning_pressure_warns_but_does_not_stop(self):
        v = self.gate(sample(pressure=2)).observe(0)
        self.assertEqual(v.level, "warn")
        self.assertTrue(v.ok)

    def test_residual_swap_alone_does_not_stop_but_an_explicit_ceiling_still_can(self):
        self.assertEqual(self.gate(sample(swap_gb=12)).observe(0).level, "ok")
        self.assertEqual(self.gate(sample(swap_gb=5), swap_stop_mb=4096).observe(0).level, "stop")

    def test_active_swap_out_stops_and_moderate_paging_warns(self):
        pg = 16384
        g = self.gate(sample(swap_gb=12, t=100, page_size=pg, swapouts=0),
                      sample(swap_gb=12, t=101, page_size=pg, swapouts=640),        # 10 MB/s: calm
                      sample(swap_gb=12, t=102, page_size=pg, swapouts=640 + 1600),  # 25 MB/s: warn
                      sample(swap_gb=12, t=103, page_size=pg, swapouts=2240 + 8000)) # 125 MB/s: stop
        self.assertEqual(g.observe(0).level, "ok")
        self.assertEqual(g.observe(1).level, "ok")
        v = g.observe(2)
        self.assertEqual(v.level, "warn")
        self.assertIn("swapping out", v.reasons[0])
        v = g.observe(3)
        self.assertEqual(v.level, "stop")
        self.assertIn("actively swapping out", v.reasons[0])

    def test_swap_growth_during_the_run_stops(self):
        g = self.gate(sample(swap_gb=0.5), sample(swap_gb=3.0))
        self.assertTrue(g.observe(0).ok)
        v = g.observe(10)
        self.assertEqual(v.level, "stop")
        self.assertIn("grew", v.reasons[0])

    def test_footprint_ceiling_is_a_fraction_of_physical_memory(self):
        g = self.gate(sample(app_gb=30), sample(app_gb=37))
        self.assertEqual(g.observe(0).level, "warn")                 # 0.35 * 64 GB = 22.4 GB
        v = g.observe(5)                                             # 0.55 * 64 GB = 35.2 GB
        self.assertEqual(v.level, "stop")
        self.assertIn("resident size", v.reasons[0])

    def test_growth_per_operation_stops_before_any_ceiling_and_projects_the_ceiling(self):
        g = self.gate(sample(app_gb=2), sample(app_gb=3), sample(app_gb=4), growth_mb_per_op=1000)
        g.observe(0)
        v = g.observe(1)
        self.assertEqual(v.level, "stop")                            # 1024 MB per operation >= 1000
        slow = self.gate(sample(app_gb=2), sample(app_gb=3), growth_mb_per_op=None)
        slow.observe(0)
        v = slow.observe(100)
        self.assertEqual(v.level, "ok")
        self.assertGreater(v.trend["ops_to_ceiling"], 0)

    def test_one_unreadable_signal_warns_and_an_unobservable_host_stops(self):
        v = self.gate(dict(pressure=None, swap_used_mb=0, physical_mb=PHYS, apps={})).observe(0)
        self.assertEqual(v.level, "warn")
        v = self.gate(dict(pressure=None, swap_used_mb=None, physical_mb=PHYS, apps={})).observe(0)
        self.assertEqual(v.level, "stop")
        self.assertIn("cannot be observed", v.reasons[0])

    def test_canned_samples_are_honoured_only_under_the_test_boundary(self):
        import os
        from unittest import mock
        path = HERE / "fixtures" / "memory-healthy.jsonl"
        with mock.patch.dict(os.environ, {hm.SAMPLER_ENV: str(path), "SPLICE87_APP_BOUNDARY": "real"}):
            self.assertNotIsInstance(hm.default_sampler(), hm.FileSampler)
        with mock.patch.dict(os.environ, {hm.SAMPLER_ENV: str(path), "SPLICE87_APP_BOUNDARY": "fake"}):
            self.assertIsInstance(hm.default_sampler(), hm.FileSampler)

    def test_recycle_needs_authorization_lease_project_and_a_saved_verified_checkpoint(self):
        good = {"verified": True, "saved": True}
        self.assertEqual(hm.recycle_blockers(True, True, True, good), [])
        self.assertEqual(len(hm.recycle_blockers(False, False, False, None)), 4)
        self.assertIn("not saved", hm.recycle_blockers(True, True, True, {"verified": True, "saved": False})[0])
        self.assertIn("not verified", hm.recycle_blockers(True, True, True, {"verified": False, "saved": True})[0])


class NativeBuildPauses(tb.Base):
    def feed(self, *rows):
        path = self.tmp / f"memory{len(list(self.tmp.glob('memory*.jsonl')))}.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return {"FILM_EDITOR_MEMORY_SAMPLES": str(path)}

    def clean(self):
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        return self.timeline("Test v01")

    def events(self, kind, name="Test v01"):
        return [r for r in self.journal(name) if r["ev"] == kind]

    def test_growing_footprint_pauses_the_build_and_resume_finishes_it_on_a_healthy_host(self):
        want = self.clean()
        self.tearDown()
        self.setUp()
        rising = [sample(app_gb=gb) for gb in (4, 12, 20, 28, 36, 44)]
        rc, out, err = self.build("--checkpoint-every", "3", **self.feed(*rising))
        self.assertEqual(rc, 8, out + err)
        self.assertIn("paused (memory)", err)
        self.assertIn("--resume", err)
        self.assertEqual(self.events("pause")[-1]["reason"], "memory")
        self.assertTrue(self.events("memory"), "the trend is on the journal")
        sent = len(self.mutations())
        self.assertLess(sent, self.fake()["mutations"] + 1)
        rc, out, err = self.build("--resume", **self.feed(sample()))
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.timeline("Test v01"), want, "no duplicate and no missing clip after the resume")
        names = [v["name"] for v in self.fake()["items"].values() if v["type"] != "sequence"]
        self.assertEqual(len(names), len(set(names)), names)

    def test_pressure_at_the_start_sends_no_import_and_no_placement(self):
        rc, out, err = self.build(**self.feed(sample(pressure=4)))
        self.assertEqual(rc, 8, out + err)
        names = [r["name"] for r in self.mutations()]
        self.assertNotIn("import_media", names)
        self.assertNotIn("overwrite_clip", names)

    def test_a_host_that_is_still_unsafe_pauses_the_resume_again_without_sending_work(self):
        rc, *_ = self.build(**self.feed(sample(), sample(pressure=4)))
        self.assertEqual(rc, 8)
        rc, out, err = self.build("--resume", **self.feed(sample(pressure=4)))
        self.assertEqual(rc, 8, out + err)
        self.assertEqual([r["name"] for r in self.mutations() if r["name"] not in ("create_bin", "set_active_sequence")], [],
                         "a resume on an unsafe host must send no native work")

    def test_bounded_batches_checkpoint_verified_and_converge_to_the_same_timeline(self):
        want = self.clean()
        self.tearDown()
        self.setUp()
        runs, rc = 0, 8
        extra = ()
        while rc == 8 and runs < 30:
            runs += 1
            rc, out, err = self.build("--max-ops", "6", "--checkpoint-every", "4", *extra)
            extra = ("--resume",)
            if rc == 8:
                self.assertIn("paused (operation bound)", err)
        self.assertEqual(rc, 0, out + err)
        self.assertGreater(runs, 2, "the bound must have split the build into several batches")
        self.assertEqual(self.timeline("Test v01"), want)
        names = [v["name"] for v in self.fake()["items"].values() if v["type"] != "sequence"]
        self.assertEqual(len(names), len(set(names)), names)
        cps = self.events("checkpoint")
        self.assertTrue(cps)
        self.assertTrue(all(c["verified"] for c in cps))
        self.assertEqual([c["placed"] for c in cps], sorted(c["placed"] for c in cps), "checkpoints only advance")

    def test_checkpoints_save_only_when_the_run_may_save(self):
        rc, out, err = self.build("--max-ops", "14", "--checkpoint-every", "3")
        self.assertEqual(rc, 8, out + err)
        self.assertFalse([c for c in self.events("checkpoint") if c["saved"]])
        self.assertNotIn("save_project", [r["name"] for r in self.mutations()])
        self.tearDown()
        self.setUp()
        rc, out, err = self.build("--max-ops", "14", "--checkpoint-every", "3", "--save")
        self.assertEqual(rc, 8, out + err)
        checkpoints = self.events("checkpoint")
        self.assertGreaterEqual(len(checkpoints), 2)
        previous = 0
        for cp in checkpoints:
            self.assertTrue(cp["saved"])
            self.assertEqual(cp["ops"], cp["before_save_ops"] + 1)
            self.assertEqual(cp["interval_ops"], cp["ops"] - previous)
            previous = cp["ops"]
        self.assertIn("save_project", [r["name"] for r in self.mutations()])

    def test_a_timeline_older_than_the_last_checkpoint_stops_the_resume(self):
        rc, out, err = self.build("--max-ops", "16", "--checkpoint-every", "4")
        self.assertEqual(rc, 8, out + err)
        cp = self.events("checkpoint")[-1]
        self.assertTrue(cp["clipIds"])
        state = self.fake()
        seq = next(q for q in state["sequences"] if q["name"] == "Test v01")
        seq["clips"] = [c for c in seq["clips"] if c["clipId"] != cp["clipIds"][0]]      # Premiere reopened older state
        self.state.write_text(json.dumps(state))
        before = self.timeline("Test v01")
        rc, out, err = self.build("--resume")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("checkpoint mismatch", err)
        self.assertEqual(self.timeline("Test v01"), before, "a mismatch leaves the timeline as it was")
        self.assertFalse([r for r in self.mutations() if r["name"] in ("overwrite_clip", "remove_clip", "unlink_clip")])
        self.assertIn("build a new version", err)

    def test_a_failed_checkpoint_readback_stops_with_the_readback_exit_code(self):
        rc, out, err = self.build("--max-ops", "16", "--checkpoint-every", "4")
        self.assertEqual(rc, 8)
        state = self.fake()
        seq = next(q for q in state["sequences"] if q["name"] == "Test v01")
        cp = self.events("checkpoint")[-1]
        victim = next(c for c in seq["clips"] if str(c["clipId"]) == cp["clipIds"][0])
        victim["end"] = victim["end"] - 1                                           # a shortened end, found by readback
        self.state.write_text(json.dumps(state))
        rc, out, err = self.build("--resume", "--checkpoint-every", "1")
        self.assertIn(rc, (2, 6), out + err)
        self.assertNotEqual(rc, 0)



class Durability(tb.Base):
    """A production build saves and verifies at bounded intervals whether or not --save was given."""

    def prod(self, *extra, **env):
        return self.build("--force-production", *extra, **env)

    def cps(self):
        return [r for r in self.journal("Test v01") if r["ev"] == "checkpoint"]

    def test_storage_loss_in_flight_preserves_checkpoint_and_refuses_uncertain_replay(self):
        rc, out, err = self.prod(FAKE_DETACH_PROJECT_ON="overwrite_clip")
        self.assertEqual(rc, 8, out + err)
        self.assertIn("storage unavailable", err)
        self.assertIn("pending request as unconfirmed", err)
        self.assertEqual(self.requests()[-1]["name"], "overwrite_clip")
        self.assertEqual(list(self.project.iterdir()), [])
        self.assertFalse(list(self.tmp.glob("build_*.json")))

        # the directory at the production's path is not the production: nothing is written into it
        self.assertIn("not reachable as it was at start", err)
        marker = next((self.home / "storage-pauses").glob("*.json"))
        self.assertTrue(json.loads(marker.read_text())["pending_without_receipt"])

        detached = self.project.with_name(self.project.name + ".detached")
        self.assertTrue((detached / "Sandbox.prproj").stat().st_size)
        self.project.rmdir()
        detached.rename(self.project)
        pre_resume = self.journal("Test v01")
        self.assertTrue(self.cps()[-1]["saved"])
        self.assertEqual(pre_resume[-1]["ev"], "intent")
        partial = self.timeline("Test v01")
        rc, out, err = self.prod("--resume")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("storage pause is recorded", err)
        self.assertEqual(self.requests(), [], "a recorded pause refuses before anything is sent")
        rc, out, err = self.prod("--resume", "--storage-verified")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("storage verified", err)
        self.assertFalse(marker.exists())
        self.assertIn("has no connector receipt", err)
        self.assertFalse([call for call in self.mutations() if call["name"] != "set_active_sequence"])
        self.assertEqual(self.timeline("Test v01"), partial)

        # Model a deliberate reopening of the earlier verified save in the disposable fixture.
        state = self.fake()
        state["sequences"] = json.loads((self.project / "Sandbox.prproj").read_text())
        self.state.write_text(json.dumps(state))
        saved_timeline = self.timeline("Test v01")
        rc, out, err = self.prod(name="Test v02")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.timeline("Test v01"), saved_timeline)
        self.assertEqual(sum(c[0] == "A001.mov" and c[1] == "video" for c in self.timeline("Test v02")), 1)
        self.assertTrue([r for r in self.journal("Test v02") if r["ev"] == "checkpoint"][-1]["saved"])

    def test_a_production_build_saves_at_every_checkpoint_without_save(self):
        rc, out, err = self.prod("--checkpoint-every", "6")
        self.assertEqual(rc, 0, out + err)
        cps = self.cps()
        self.assertGreater(len(cps), 2)
        self.assertEqual(cps[0]["placed"], 0, "the imports are saved before the first placement")
        self.assertTrue(all(c["saved"] and c["save"]["bytes"] > 0 for c in cps), cps)
        self.assertEqual(self.fake()["saves"], len(cps) + 1, "one save per checkpoint plus the final one")
        self.assertTrue(report(out)["saved"])
        self.assertEqual(report(out)["last_verified_save"]["path"], str(self.project / "Sandbox.prproj"))

    def test_a_disposable_build_needs_its_marker_and_then_saves_only_on_request(self):
        rc, out, err = self.build("--disposable", "--checkpoint-every", "10")
        self.assertEqual(rc, 1, out + err)
        self.assertIn("DISPOSABLE", err)
        (self.project / ".film-editor").mkdir(exist_ok=True)
        (self.project / ".film-editor" / "DISPOSABLE").write_text("")
        rc, out, err = self.build("--disposable", "--checkpoint-every", "10")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.fake().get("saves", 0), 0)

    def test_production_refuses_to_run_unbounded_between_saves(self):
        for bad in ("0", "500"):
            rc, out, err = self.prod("--checkpoint-every", bad)
            self.assertEqual(rc, 1, out + err)
            self.assertIn("--checkpoint-every must be 1–", err)      # the cap now follows the production and host
        self.assertEqual(self.requests(), [])

    def test_a_save_that_did_not_reach_the_disk_stops_the_build(self):
        stale = self.project / "Sandbox.prproj"
        stale.write_text("old")
        os.utime(stale, (time.time() - 3600, time.time() - 3600))
        rc, out, err = self.prod("--checkpoint-every", "10", FAKE_SAVE_NOOP="1")
        self.assertIn(rc, (2, 6), out + err)
        self.assertIn("not written by the save", err)
        self.assertFalse([r for r in self.mutations() if r["name"] == "overwrite_clip"],
                         "the first save is verified before anything is placed")

    def test_an_empty_project_file_after_a_save_stops_the_build(self):
        rc, out, err = self.prod("--checkpoint-every", "10", FAKE_SAVE_EMPTY="1")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("is empty", err)

    def test_a_journal_that_disagrees_with_the_run_stops_the_build(self):
        import native_build as nb
        j = nb.Journal(self.tmp / "j.jsonl")
        j.intent("k")
        b = nb.Builder(None, {}, 30.0, [], [], tb.argparse.Namespace(), journal=j)
        b.check_journal_on_disk()
        with open(j.path, "a") as f:
            f.write(json.dumps({"ev": "done", "key": "other"}) + "\n")        # another writer
        with self.assertRaises(nb.BuildError) as cm:
            b.check_journal_on_disk()
        self.assertIn("does not match", str(cm.exception))


def report(out):
    return json.loads(out[out.index("\n{\n") + 1:])


class Repair(tb.Base):
    """One damaged or missing placed item is repaired in place; nothing else is touched, and nothing foreign is overwritten."""

    def setUp(self):
        tb.Base.setUp(self)          # shared by MiddleSlotRepair
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        self.want = self.timeline("Test v01")

    def edit(self, fn):
        state = self.fake()
        seq = next(q for q in state["sequences"] if q["name"] == "Test v01")
        fn(seq)
        self.state.write_text(json.dumps(state))

    def clip(self, seq, name, kind="video"):
        return next(c for c in seq["clips"] if c["name"] == name and c["trackType"] == kind)

    def test_a_missing_item_is_repaired_without_a_new_version_or_a_rebuild(self):
        self.edit(lambda seq: seq["clips"].remove(self.clip(seq, "B002.mov")))
        rc, out, err = self.build("--resume")
        self.assertEqual(rc, 2, "without --repair a vanished journaled clip still stops the resume: " + out + err)
        rc, out, err = self.build("--resume", "--repair")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.timeline("Test v01"), self.want)
        self.assertEqual(len([r for r in self.mutations() if r["name"] == "overwrite_clip"]), 1,
                         "exactly the damaged item is placed again")
        self.assertEqual([r["item"] for r in report(out)["repaired"]], ["b"])

    def test_a_shortened_clip_is_replaced_and_its_neighbours_stay_byte_identical(self):
        def shorten(seq):
            self.clip(seq, "B002.mov")["end"] -= 1
        self.edit(shorten)
        before = {c["clipId"]: dict(c) for c in self.fake()["sequences"][0]["clips"] if c["name"] != "B002.mov"}
        rc, out, err = self.build("--resume", "--repair")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.timeline("Test v01"), self.want)
        after = {c["clipId"]: c for c in self.fake()["sequences"][0]["clips"]}
        for cid, c in before.items():
            if c["trackType"] == "video" or c["name"] != "song.wav":
                self.assertEqual(after[cid], c, "an unrelated clip changed")

    def test_repair_refuses_a_later_neighbour_before_removing_the_damaged_clip(self):
        self.edit(lambda seq: self.clip(seq, "A001.mov").update(end=3.0))
        before = self.fake()["sequences"][0]["clips"]
        rc, out, err = self.build("--resume", "--repair", "--save", FAKE_LONG="A001.mov")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("could be overwritten", err)
        self.assertEqual(self.fake()["sequences"][0]["clips"], before)
        self.assertFalse(any(r["name"] in ("overwrite_clip", "remove_clip") for r in self.mutations()))

    def test_a_slot_taken_by_another_edit_is_refused_and_nothing_is_overwritten(self):
        def swap(seq):
            gone = self.clip(seq, "B002.mov")
            seq["clips"].remove(gone)
            seq["clips"].append(dict(gone, clipId="hand-edit", name="g9.png", projectItemId="n99"))
        self.edit(swap)
        snapshot = self.fake()["sequences"][0]["clips"]
        rc, out, err = self.build("--resume", "--repair")
        self.assertIn(rc, (2, 6), out + err)
        self.assertIn("did not place", err)
        self.assertEqual(self.fake()["sequences"][0]["clips"], snapshot)
        self.assertEqual([r for r in self.mutations() if r["name"] in ("overwrite_clip", "remove_clip")], [])

    def test_repair_needs_resume(self):
        rc, out, err = self.build("--repair", name="Other v01")
        self.assertEqual(rc, 1, out + err)
        self.assertIn("--resume", err)

    def test_an_unrelated_foreign_clip_survives_a_repair(self):
        def extra(seq):
            seq["clips"].append({"clipId": "foreign", "name": "keep-me.mov", "trackType": "video", "trackIndex": 3,
                                 "start": 0.0, "end": 1.0, "sourceIn": 0.0, "projectItemId": "n77"})
            seq["videoTracks"] = max(seq["videoTracks"], 4)
            seq["clips"].remove(self.clip(seq, "B002.mov"))
        self.edit(extra)
        rc, out, err = self.build("--resume", "--repair")
        self.assertIn(rc, (0, 6), out + err)       # the final count check may flag the extra clip; it must still be there
        self.assertIn("foreign", [c["clipId"] for c in self.fake()["sequences"][0]["clips"]])


class MiddleSlotRepair(tb.Base):
    """#53: the guarded middle-slot repair. A missing or mismatched clip with later same-lane neighbours is placed again
    only with --middle-slot, after a verified save, and only while a full read proves every neighbour kept its ID and
    bounds and the sequence kept its duration. Fake connector only: native acceptance stays with the operator."""

    setUp, edit, clip = Repair.setUp, Repair.edit, Repair.clip

    def others(self, skip):
        return {c["clipId"]: dict(c) for c in self.fake()["sequences"][0]["clips"] if c["name"] != skip}

    def saves(self):
        return self.fake().get("saves", 0)

    def test_a_missing_middle_graphic_is_placed_again_between_its_neighbours(self):
        self.edit(lambda seq: seq["clips"].remove(self.clip(seq, "g2.png")))
        rc, out, err = self.build("--resume", "--repair", "--save")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("could be overwritten", err, "without --middle-slot a middle slot stays fenced")
        before = self.others("g2.png")
        rc, out, err = self.build("--resume", "--repair", "--middle-slot", "--save")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.timeline("Test v01"), self.want)
        after = {c["clipId"]: c for c in self.fake()["sequences"][0]["clips"]}
        for cid, c in before.items():
            if c["trackType"] == "video":
                self.assertEqual(after.get(cid), c, "a neighbour changed")
        self.assertEqual(len([r for r in self.mutations() if r["name"] == "overwrite_clip"]), 1)
        rep = report(out)["repaired"]
        self.assertEqual([r["item"] for r in rep], ["g2"])
        self.assertTrue(rep[0]["middle_slot"])
        repair = [r for r in self.journal("Test v01") if r.get("ev") == "repair"][-1]
        self.assertTrue(repair["middle_slot"])
        self.assertTrue(repair["neighbours"], "the later neighbours are journaled before anything is sent")
        self.assertTrue(repair["restore"], "the verified save to return to is journaled")

    def test_a_mismatched_clip_before_a_neighbour_is_removed_without_ripple_and_placed_again(self):
        self.edit(lambda seq: self.clip(seq, "A001.mov").update(end=3.0))
        before = self.others("A001.mov")
        rc, out, err = self.build("--resume", "--repair", "--middle-slot", "--save")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.timeline("Test v01"), self.want)
        removals = [r["arguments"] for r in self.mutations() if r["name"] == "remove_clip"]
        self.assertTrue(removals)
        self.assertIs(removals[0]["ripple"], False, "the removal is explicitly no-ripple")
        after = {c["clipId"]: c for c in self.fake()["sequences"][0]["clips"]}
        b002 = next(c for c in before.values() if c["name"] == "B002.mov" and c["trackType"] == "video")
        self.assertEqual(after[b002["clipId"]], b002, "the later neighbour keeps its ID, bounds and source")
        names = [r["name"] for r in self.mutations()]
        self.assertLess(names.index("save_project"), names.index("remove_clip"), "a verified save comes first")

    def test_a_shortened_sequence_duration_stops_the_repair_without_saving(self):
        self.edit(lambda seq: seq["clips"].remove(self.clip(seq, "g2.png")))
        saves = self.saves()
        rc, out, err = self.build("--resume", "--repair", "--middle-slot", "--save", FAKE_DURATION_DROP="g2.png")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("sequence duration changed", err)
        self.assertIn("Nothing was saved", err)
        self.assertEqual(self.saves() - saves, 1, "only the verified save before the repair; none after the failure")
        names = [r["name"] for r in self.mutations()]
        self.assertNotIn("save_project", names[names.index("overwrite_clip"):])
        failed = [r for r in self.journal("Test v01") if r.get("ev") == "middle-slot-failed"]
        self.assertEqual(failed[-1]["stage"], "placement")
        self.assertTrue(failed[-1]["restore"])

    def test_source_handles_that_overrun_the_slot_stop_the_repair_and_name_the_save(self):
        self.edit(lambda seq: self.clip(seq, "A001.mov").update(end=3.0))
        saves = self.saves()
        rc, out, err = self.build("--resume", "--repair", "--middle-slot", "--save", FAKE_LONG="A001.mov")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("middle-slot repair stopped", err)
        self.assertIn("reopen the verified save", err)
        self.assertEqual(self.saves() - saves, 1)
        names = [r["name"] for r in self.mutations()]
        self.assertNotIn("save_project", names[names.index("overwrite_clip"):])

    def test_without_a_verified_save_nothing_is_sent(self):
        self.edit(lambda seq: seq["clips"].remove(self.clip(seq, "g2.png")))
        snapshot = self.fake()["sequences"][0]["clips"]
        rc, out, err = self.build("--resume", "--repair", "--middle-slot")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("needs a verified save", err)
        self.assertEqual(self.fake()["sequences"][0]["clips"], snapshot)
        self.assertFalse(any(r["name"] in ("overwrite_clip", "remove_clip", "save_project") for r in self.mutations()))

    def test_a_later_neighbour_this_build_did_not_place_is_refused(self):
        def foreign(seq):
            seq["clips"].remove(self.clip(seq, "g2.png"))
            g3 = self.clip(seq, "g3.png")
            seq["clips"].remove(g3)
            seq["clips"].append(dict(g3, clipId="hand-edit", name="g9.png", projectItemId="n99"))
        self.edit(foreign)
        snapshot = self.fake()["sequences"][0]["clips"]
        rc, out, err = self.build("--resume", "--repair", "--middle-slot", "--save")
        self.assertIn(rc, (2, 6), out + err)
        self.assertEqual(self.fake()["sequences"][0]["clips"], snapshot)
        self.assertFalse(any(r["name"] in ("overwrite_clip", "remove_clip") for r in self.mutations()))

    def test_an_unreported_sequence_duration_is_refused_before_anything_is_sent(self):
        self.edit(lambda seq: seq["clips"].remove(self.clip(seq, "g2.png")))
        snapshot = self.fake()["sequences"][0]["clips"]
        rc, out, err = self.build("--resume", "--repair", "--middle-slot", "--save", FAKE_NO_DURATION="yes")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("does not report the sequence duration", err)
        self.assertEqual(self.fake()["sequences"][0]["clips"], snapshot)
        self.assertFalse(any(r["name"] in ("overwrite_clip", "remove_clip", "save_project") for r in self.mutations()))

    def test_repeated_clip_ids_are_refused_before_anything_is_sent(self):
        def duplicate(seq):
            seq["clips"].remove(self.clip(seq, "g2.png"))
            seq["clips"].append(dict(self.clip(seq, "g3.png"), trackIndex=5, start=0.0, end=1.0))
            seq["videoTracks"] = max(seq["videoTracks"], 6)
        self.edit(duplicate)
        snapshot = self.fake()["sequences"][0]["clips"]
        rc, out, err = self.build("--resume", "--repair", "--middle-slot", "--save")
        self.assertIn(rc, (2, 6), out + err)
        self.assertEqual(self.fake()["sequences"][0]["clips"], snapshot)
        self.assertFalse(any(r["name"] in ("overwrite_clip", "remove_clip") for r in self.mutations()))

    def test_middle_slot_needs_repair(self):
        rc, out, err = self.build("--resume", "--middle-slot")
        self.assertEqual(rc, 1, out + err)
        self.assertIn("--repair", err)



def report(out):
    return json.loads(out[out.index("\n{\n") + 1:])


class ProgressReporting(tb.Base):
    def test_updates_are_rate_limited_but_phase_changes_and_blockers_always_print(self):
        import io
        import native_build as nb
        now = [0.0]
        out = io.StringIO()
        p = nb.Progress(None, 100, every=30, stream=out, clock=lambda: now[0])
        host = {"sample": {"pressure": 2, "swap_used_mb": 1536}, "swap_growth_gb": 0.5}
        save = {"ops": 40, "placed": 12, "t": "t"}
        for i in range(1, 60):
            now[0] += 1
            p.update(done=i, ops=i * 3, last_save=save, host=host)
        self.assertEqual(len(out.getvalue().splitlines()), 2, out.getvalue())           # first, then one at 30 s
        p.update(phase="final readback", done=59)
        p.update(done=60, blocker="memory: swap grew 2.1 GB")
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 4)
        self.assertIn("final readback 59/100", lines[2])
        self.assertIn("BLOCKED: memory: swap grew", lines[3])
        for want in ("save @12 items", "/min", "pressure 2", "swap 1.5 GB", "(+0.5)"):
            self.assertIn(want, lines[1])

    def test_a_paused_build_leaves_a_progress_record_a_harness_can_poll(self):
        rows = [sample(app_gb=4), sample(app_gb=4), sample(app_gb=4, swap_gb=0.5), sample(pressure=4, swap_gb=3.0)]
        path = self.tmp / "m.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        rc, out, err = self.build("--checkpoint-every", "4", FILM_EDITOR_MEMORY_SAMPLES=str(path))
        self.assertEqual(rc, 8, out + err)
        rec = json.loads((self.project / ".film-editor" / "builds" / "Test v01.progress.json").read_text())
        self.assertIn("critical", rec["blocker"])
        self.assertEqual(rec["items_total"], 6)
        self.assertEqual(rec["memory_pressure"], 4)
        self.assertAlmostEqual(rec["swap_growth_gb"], 3.0, delta=0.6)
        self.assertIn("BLOCKED", err)
        self.assertLess(len([l for l in err.splitlines() if l.startswith("[build]")]), 12, "output stays concise")


def bare_builder(responses, **over):
    """A Builder over a scripted connector: responses maps a tool name to a callable or a value."""
    import argparse
    import native_build as nb
    calls = []

    def call_json(tool, **kw):
        calls.append((tool, kw))
        r = responses.get(tool, {})
        return r(**kw) if callable(r) else r

    client = type("C", (), {"call_json": staticmethod(call_json)})()
    args = argparse.Namespace(expect_project="P.prproj", gfx_bin="g", stills_bin="s", media_root=None, plan="p",
                              limiter_ceiling=None, lease_every=1000, **over)
    b = nb.Builder(client, {"size": [1, 1]}, 30.0, [], [], args)
    b.seqname, b.seqid = "S v01", "seq-1"
    return b, calls


def rec(cid, start=0.0, end=2.0, track=0, kind="video", **extra):
    return dict(clipId=cid, projectItemId="n1", trackType=kind, trackIndex=track, start=start, end=end,
                sourceIn=0.0, sourceOut=end - start, name="A.mov", enabled=True, disabled=False, **extra)


class RequestOptimization(tb.Base):
    def plan_of(self, n):
        video = [{"kind": "clip", "id": f"c{i}", "src": "A001.mov", "t0": i * 2, "t1": i * 2 + 2,
                  "sourceIn": i * 2, "sourceOut": i * 2 + 2} for i in range(n)]
        return self.write_plan(f"n{n}.json", video=video, audio=[], markers=[])

    def cost(self, *extra, **env):
        rc, out, err = self.build(*extra, plan=self.plan_of(60), name="Big v01", **env)
        return rc, out, err

    def test_linked_placement_finishes_before_threshold_pause_and_resumes_once(self):
        plan = self.plan_of(11)
        rc, out, err = self.build("--save", "--max-ops", "25", "--checkpoint-every", "25", plan=plan)
        self.assertEqual(rc, 8, out + err)
        paused = report(out)
        trace = [r["name"] for r in self.mutations()]
        self.assertEqual(trace[24:], ["overwrite_clip", "unlink_clip", "remove_clip", "save_project"])
        self.assertEqual(trace.count("overwrite_clip"), 8)
        counts = paused["mutation_accounting"]
        self.assertEqual((counts["max_ops"], counts["checkpoint_every"], counts["attempted_mutations"]), (25, 25, len(trace)))
        cp = counts["last_checkpoint"]
        self.assertEqual((cp["before_save_ops"], cp["ops"], cp["interval_ops"]), (27, 28, 28))
        self.assertEqual((cp["why"], cp["placed"], cp["verified"], cp["saved"]), ("periodic", 8, True, True))
        self.assertEqual(paused["paused"]["checkpoint"]["ops"], cp["ops"])
        retained = {c["clipId"] for c in self.fake()["sequences"][0]["clips"]}
        self.assertEqual(len(retained), 8)

        rc, out, err = self.build("--resume", "--save", "--checkpoint-every", "25", plan=plan)
        self.assertEqual(rc, 0, out + err)
        completed = report(out)
        remaining = self.mutations()
        placements = [r["arguments"]["time"] for r in remaining if r["name"] == "overwrite_clip"]
        self.assertEqual(placements, [16, 18, 20])
        self.assertEqual(completed["readback_problems"], [])
        self.assertEqual(completed["mutation_accounting"]["attempted_mutations"], len(remaining))
        self.assertIsNone(completed["mutation_accounting"]["last_checkpoint"])
        final = self.fake()["sequences"][0]["clips"]
        self.assertEqual(len(final), 11)
        self.assertTrue(retained <= {c["clipId"] for c in final})

    def test_lean_reads_return_far_fewer_clip_records_and_build_the_same_timeline(self):
        rc, out, err = self.cost("--full-reads")
        self.assertEqual(rc, 0, out + err)
        slow, slow_clips = report(out)["native_cost"], self.timeline("Big v01")
        self.tearDown()
        self.setUp()
        rc, out, err = self.cost()
        self.assertEqual(rc, 0, out + err)
        fast = report(out)["native_cost"]
        self.assertEqual(self.timeline("Big v01"), slow_clips)
        self.assertLess(fast["clip_records_returned"] * 5, slow["clip_records_returned"], (fast, slow))
        self.assertLess(fast["response_bytes"] * 2, slow["response_bytes"])
        self.assertLessEqual(fast["by_tool"]["get_timeline_clips"], 2 + fast["operations"] // 50 + 1,
                             "full timeline reads happen only at the bounded interval")
        checks = fast["by_tool"].get("get_active_sequence", 0) + fast["by_tool"].get("get_project_info", 0)
        self.assertLess(checks * 2, fast["operations"], "fewer active-sequence checks than half the mutations")

    def test_lean_reads_catch_every_placement_fault_the_full_reads_caught(self):
        for fault, item in (("FAKE_SHORT", "A001.mov"), ("FAKE_SHIFT", "A001.mov"), ("FAKE_SLIP", "A001.mov"),
                            ("FAKE_LONG", "A001.mov"), ("FAKE_WRONG_ITEM", "A001.mov")):
            for mode in ((), ("--full-reads",)):
                with self.subTest(fault=fault, mode=mode):
                    self.tearDown()
                    self.setUp()
                    rc, out, err = self.build(*mode, **{fault: item})
                    self.assertNotEqual(rc, 0, f"{fault} went undetected {mode}: {out}{err}")

    def test_the_bounded_full_read_finds_an_edit_the_lean_placements_could_not_see(self):
        b, calls = bare_builder({"get_timeline_clips": lambda **kw: {"sequence": "S v01", "clips": [
            rec("c1"), rec("c2", 2, 4, end=None) if False else dict(rec("c2", 2.0, 4.0), end=3.0)]}})
        b.model = {"c1": rec("c1"), "c2": rec("c2", 2.0, 4.0)}
        with self.assertRaises(tb.nb.BuildError) as cm:
            b.resync_check("bounded verification")
        self.assertEqual(cm.exception.code, 6)
        self.assertIn("c2", str(cm.exception))
        self.assertTrue([r for r in b.j.records if r["ev"] == "drift"])

    def test_missing_and_unexpected_clips_are_drift_too(self):
        b, _ = bare_builder({})
        b.model = {"c1": rec("c1"), "c2": rec("c2", 2.0, 4.0)}
        found = b.drift([rec("c1"), rec("c9", 8.0, 9.0)])
        self.assertTrue(any("c2 is missing" in f for f in found))
        self.assertTrue(any("unexpected clip c9" in f for f in found))
        self.assertEqual(b.drift([rec("c1"), rec("c2", 2.0, 4.0)]), [])

    def test_a_connector_whose_clip_record_lacks_a_compared_field_falls_back_to_full_reads(self):
        full = [rec("c1")]
        b, calls = bare_builder({"get_clip_info": {"clipId": "c2", "trackType": "video"},
                                 "get_timeline_clips": {"sequence": "S v01", "clips": full}})
        b.model = {"c1": rec("c1")}
        got = b.lean_arrivals({"placed": [{"clipId": "c2"}]}, list(b.model.values()))
        self.assertFalse(b.lean)
        self.assertEqual(got, full)
        self.assertEqual([r["ev"] for r in b.j.records], ["lean-off"])

    def test_position_targeted_calls_always_recheck_the_active_sequence_and_id_targeted_ones_are_bounded(self):
        info = {"name": "P.prproj", "activeSequence": "S v01"}
        b, calls = bare_builder({"get_project_info": info}, active_every=4)
        for _ in range(6):
            b.call("overwrite_clip", nodeId="n")
        self.assertEqual(len([c for c in calls if c[0] == "get_project_info"]), 6)
        calls.clear()
        for _ in range(12):
            b.call("set_clip_transform", clipId="c1")
        self.assertEqual(len([c for c in calls if c[0] == "get_project_info"]), 3, "once per 4 ID-targeted calls")

    def test_interval_one_rechecks_before_each_id_targeted_mutation(self):
        info = {"name": "P.prproj", "activeSequence": "S v01"}
        b, calls = bare_builder({"get_project_info": info}, active_every=1)
        b.call("set_clip_transform", clipId="c1")
        info["activeSequence"] = "Other"
        with self.assertRaisesRegex(tb.nb.BuildError, "active sequence or project changed"):
            b.call("set_clip_transform", clipId="c1")
        self.assertEqual([tool for tool, _ in calls], ["get_project_info", "set_clip_transform", "get_project_info"])

    def test_the_routine_check_still_stops_on_a_switched_sequence_or_project(self):
        for info in ({"name": "P.prproj", "activeSequence": "Other"}, {"name": "Elsewhere.prproj", "activeSequence": "S v01"}):
            b, calls = bare_builder({"get_project_info": info})
            with self.assertRaises(tb.nb.BuildError):
                b.call("overwrite_clip", nodeId="n")
            self.assertNotIn("overwrite_clip", [c[0] for c in calls])
            with self.assertRaises(tb.nb.BuildError):
                b.call("get_sequences")                      # nothing more is sent once halted

    def test_a_matching_project_and_sequence_name_cannot_hide_a_different_project_path(self):
        info = {"name": "P.prproj", "path": "/other/P.prproj", "activeSequence": "S v01"}
        b, calls = bare_builder({"get_project_info": info})
        b.project_path = "/verified/P.prproj"
        with self.assertRaisesRegex(tb.nb.BuildError, "active project changed"):
            b.call("overwrite_clip", nodeId="n")
        self.assertEqual([tool for tool, _ in calls], ["get_project_info"])



class StorageVolumes(Durability):
    """native_build in this process with a simulated mount table: a fake volumes folder (SPLICE87_VOLUMES_DIR) holds
    a 'drive' whose mount state and UUID the test controls. The connector is the fake server, a child process."""

    def setUp(self):
        super().setUp()
        self.vols = self.tmp / "Volumes"
        self.vol = self.vols / "Source SSD"
        self.media = self.vol / "media"
        self.media.mkdir(parents=True)
        for n in ("g1.png", "g2.png", "g3.png", "g4.png"):
            (self.media / n).write_bytes(tb.PNG)
        self.plan = self.write_plan("vplan.json")
        self.uuid_answers = None                  # None: always "uuid-1"; else a list consumed per identity read

    def identity(self, probe, path):
        if self.uuid_answers:
            return {"mount_point": str(self.vol), "volume_uuid": self.uuid_answers.pop(0)}
        return {"mount_point": str(self.vol), "volume_uuid": "uuid-1"}

    def inproc(self, *extra, name="Test v01", **env):
        import contextlib
        import io
        from unittest import mock
        PR = tb.nb.production_storage
        self.runs += 1
        self.last_log = self.tmp / f"requests{self.runs}.jsonl"
        ismount = os.path.ismount
        environ = {**self.env, "FAKE_LOG": str(self.last_log), "SPLICE87_VOLUMES_DIR": str(self.vols), **env}
        out, err = io.StringIO(), io.StringIO()
        test = self
        with mock.patch.dict(os.environ, environ, clear=True), \
                mock.patch.object(PR.os.path, "ismount", side_effect=lambda p: Path(p) == self.vol or ismount(p)), \
                mock.patch.object(PR.Probe, "volume_info", lambda probe, path: {}), \
                mock.patch.object(PR.Probe, "is_internal", lambda probe, path: Path(path) != self.vol), \
                mock.patch.object(PR.Probe, "identity", lambda probe, path: test.identity(probe, path)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = tb.nb.main(["--plan", str(self.plan), "--name", name, "--project", str(self.project),
                             "--expect-project", "Sandbox.prproj", "--timeout", "20", "--assume-lease",
                             "--force-production", *extra])
        return rc, out.getvalue(), err.getvalue()

    def progress(self):
        return json.loads((self.project / ".film-editor" / "builds" / "Test v01.progress.json").read_text())

    def test_source_volume_lost_production_intact_pause_refuse_verify_resume(self):
        rc, out, err = self.inproc(FAKE_DETACH_PROJECT_ON="get_track_info", FAKE_DETACH_PATH=str(self.vol))
        self.assertEqual(rc, 8, out + err)
        self.assertIn("paused (storage unavailable)", err)
        self.assertIn("recorded in the production", err)
        self.assertIn("Never press Locate", err)
        self.assertEqual(self.requests()[-1]["name"], "get_track_info", "nothing was sent after the loss")
        names = [r["name"] for r in self.requests()]
        self.assertIn("save_project", names, "the earlier verified save stands")
        self.assertLess(names.index("save_project"), names.index("get_track_info"),
                        "no save after the loss: the last verified save stays the recovery point")
        marker = self.project / ".film-editor" / "storage-pause.json"
        self.assertEqual(json.loads(marker.read_text())["sequence"], "Test v01")
        self.assertEqual(self.journal("Test v01")[-1]["ev"], "storage-pause")
        self.assertEqual(self.progress()["phase"], "paused-storage")
        self.assertTrue(self.progress()["last_verified_save"])
        self.assertGreater(self.progress()["operations"], 0)
        self.assertTrue(self.cps()[-1]["saved"])

        # the drive comes back at its path
        self.vol.rmdir()
        self.vol.with_name(self.vol.name + ".detached").rename(self.vol)
        rc, out, err = self.inproc("--resume")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("storage pause is recorded", err)
        for must in ("Cancel", "Never press Locate", "never relink by file name alone", "app_lifecycle.py quit",
                     "--storage-verified", "production_roots.py list"):
            self.assertIn(must, err)
        self.assertEqual(self.requests(), [])
        self.assertTrue(marker.exists())

        (self.media / "g2.png").unlink()                           # a file that did not come back
        rc, out, err = self.inproc("--resume", "--storage-verified")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("g2.png: missing at its original path", err)
        self.assertTrue(marker.exists())
        self.assertEqual(self.requests(), [])

        (self.media / "g2.png").write_bytes(tb.PNG)
        rc, out, err = self.inproc("--resume", "--storage-verified")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("storage verified", err)
        self.assertFalse(marker.exists())
        self.assertTrue(list((self.project / ".film-editor").glob("storage-pause.*.verified.json")))
        self.assertEqual(sum(c[0] == "g1.png" for c in self.timeline("Test v01")), 1)

    def test_original_mount_must_match_and_unrelated_manifest_entries_do_not_block(self):
        rc, out, err = self.inproc(FAKE_DETACH_PROJECT_ON="get_track_info", FAKE_DETACH_PATH=str(self.vol))
        self.assertEqual(rc, 8, out + err)
        self.vol.rmdir()
        self.vol.with_name(self.vol.name + ".detached").rename(self.vol)
        self.uuid_answers = ["uuid-2"] * 20
        rc, out, err = self.inproc("--resume", "--storage-verified")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("original volume UUID", err)
        self.assertEqual(self.requests(), [])
        self.uuid_answers = None
        (self.project / ".film-editor" / "portable-manifest.json").write_text(json.dumps(
            {"files": [{"path": "archived.wav", "bytes": 20}]}))
        rc, out, err = self.inproc("--resume", "--storage-verified")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("identity unverified", err)

    def test_a_manifest_mismatch_keeps_the_pause(self):
        rc, out, err = self.inproc(FAKE_DETACH_PROJECT_ON="get_track_info", FAKE_DETACH_PATH=str(self.vol))
        self.assertEqual(rc, 8, out + err)
        self.vol.rmdir()
        self.vol.with_name(self.vol.name + ".detached").rename(self.vol)
        rel = os.path.relpath(self.media / "g1.png", self.project)
        (self.project / ".film-editor" / "portable-manifest.json").write_text(json.dumps(
            {"root": str(self.project), "files": [{"path": rel, "bytes": len(tb.PNG), "sha256": "0" * 64}]}))
        rc, out, err = self.inproc("--resume", "--storage-verified")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("SHA-256 differs from the portable manifest", err)
        self.assertTrue((self.project / ".film-editor" / "storage-pause.json").exists())

    def test_a_different_drive_at_the_same_path_stops_before_the_save(self):
        self.uuid_answers = ["uuid-1"] + ["uuid-2"] * 50      # verified at start, then another drive answers
        rc, out, err = self.inproc()
        self.assertEqual(rc, 8, out + err)
        self.assertIn("UUID is now uuid-2, not uuid-1", err)
        self.assertNotIn("save_project", [r["name"] for r in self.requests()],
                         "the forced re-read before save_project stopped it")
        self.assertTrue((self.project / ".film-editor" / "storage-pause.json").exists())

    def test_a_startup_refusal_is_not_a_pause(self):
        self.vol.rename(self.vols / "elsewhere")
        (self.vol / "media").mkdir(parents=True)                  # a stray folder where the drive was
        (self.vols / "elsewhere").rename(self.tmp / "drive-offline")
        ismount_vol = self.vol
        self.vol = self.tmp / "nothing-mounted"                   # the simulated mount table no longer has it
        rc, out, err = self.inproc()
        self.vol = ismount_vol
        self.assertEqual(rc, 2, out + err)
        self.assertIn("storage refused before any Premiere request was sent", err)
        self.assertIn("not a mount point", err)
        self.assertNotIn("paused", err)
        self.assertEqual(self.requests(), [])
        self.assertFalse((self.project / ".film-editor" / "storage-pause.json").exists())

    def test_a_malformed_roots_file_fails_with_an_actionable_message(self):
        (self.home / "storage-roots.json").write_text("{not json")
        rc, out, err = self.inproc()
        self.assertEqual(rc, 1, out + err)
        self.assertIn("Nothing was sent to Premiere", err)
        self.assertIn("production_roots.py list", err)
        self.assertEqual(self.requests(), [])

if __name__ == "__main__":
    unittest.main()
