#!/usr/bin/env python3
"""Synthetic safety gaps of the Studio Evolution acceptance audit: a sequence switch during assembly, operation bounds in
the removal loop of a surgical update, and picture presence for background items. Fake connector, no Adobe application.

    python3 tests/test_acceptance_gaps.py
"""
import json
import shlex
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import native_integrity_fixture as evidence  # noqa: E402
import test_build_resume as tb  # noqa: E402
from test_build_resume import setUpModule, tearDownModule  # noqa: E402,F401


class SequenceSwitch(tb.Base):
    def test_a_switch_to_another_sequence_halts_the_build_and_the_other_sequence_is_never_touched(self):
        for n, at in enumerate((5, 8, 12)):
            with self.subTest(switch_after=at):
                if n:                                    # a fresh project and fake server for each switch point
                    self.tearDown()
                    self.setUp()
                rc, out, err = self.build("--active-every", "1", FAKE_SWITCH_AT=str(at))
                self.assertNotEqual(rc, 0, out + err)
                self.assertRegex(out + err, "Other \\(switched to\\)|active sequence")
                other = next((q for q in self.fake()["sequences"] if q["name"] == "Other (switched to)"), None)
                self.assertIsNotNone(other)
                self.assertEqual(other["clips"], [], "nothing was written to the sequence the director switched to")

    def test_with_the_default_interval_no_mutation_lands_on_the_switched_sequence(self):
        rc, out, err = self.build(FAKE_SWITCH_AT="8")
        other = next(q for q in self.fake()["sequences"] if q["name"] == "Other (switched to)")
        self.assertEqual(other["clips"], [], out + err)
        self.assertNotEqual(rc, 0)


class RemovalLoopBounds(tb.Base):
    def test_a_surgical_update_with_many_removals_honours_the_operation_bound(self):
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        small = self.write_plan("plan2.json", video=[
            {"kind": "clip", "id": "a", "src": "A001.mov", "t0": 0, "t1": 4, "sourceIn": 10, "sourceOut": 14}])
        rc, out, err = self.build("--update", "--max-ops", "2", plan=small)
        self.assertEqual(rc, 8, out + err)
        self.assertIn("operation bound", out + err)
        sent = [m for m in self.mutations() if m["name"] == "remove_clip"]
        self.assertLessEqual(len(sent), 3, "the bound stops the removal loop instead of removing everything first")
        rc, out, err = self.build("--update", "--resume", plan=small)
        self.assertEqual(rc, 0, out + err)


def response(tool, payload):
    return {"tool": tool, "text": json.dumps(payload), "is_error": False}


class ReadbackEvidence(unittest.TestCase):
    def setUp(self):
        self.project = "/disposable/Synthetic.prproj"
        self.sequence = {"name": "Fixture v01", "id": "seq-1"}
        self.clip = dict(clipId="c1", projectItemId="n1", name="A001.mov", trackType="video",
                         trackIndex=0, start=0, end=1.0333, sourceIn=2, sourceOut=3.0333)
        project = response("get_project_info", dict(path=self.project, activeSequence=self.sequence))
        active = response("get_active_sequence", self.sequence)
        inventory = response("get_timeline_clips", dict(sequence=self.sequence["name"], clips=[self.clip]))
        detail = response("get_clip_info", dict(self.clip, linked=[], mediaStatus="online"))
        self.rows = [project, active, inventory, detail, inventory, active, project]

    def compare(self):
        raw = json.dumps(self.rows).encode()
        return evidence.compare_readback(raw, self.project, self.sequence["name"], self.sequence["id"])

    def test_exact_parity_keeps_raw_field_visibility_separate(self):
        result = self.compare()
        self.assertTrue(result["matched"], result)
        self.assertEqual(result["clips"], 1)
        self.assertEqual(result["max_absolute_delta_seconds"]["end"], "0")
        self.assertNotIn("linked", result["observed_fields"]["inventory"])
        self.assertIn("linked", result["observed_fields"]["individual"])

    def test_rounding_difference_and_sequence_change_do_not_pass(self):
        self.rows[3] = response("get_clip_info", dict(self.clip, end=1.03333, projectItemId="n2"))
        self.rows[-2] = response("get_active_sequence", dict(self.sequence, id="seq-2"))
        result = self.compare()
        self.assertFalse(result["matched"])
        self.assertEqual(result["max_absolute_delta_seconds"]["end"], "0.00003")
        self.assertEqual(len(result["problems"]), 3)
        self.assertTrue(any("get_active_sequence name or ID" in p for p in result["problems"]))

    def test_incomplete_coverage_or_timeline_change_do_not_pass(self):
        extra = dict(self.clip, clipId="c2")
        self.rows[2] = response("get_timeline_clips", dict(sequence=self.sequence["name"], clips=[self.clip, extra]))
        result = self.compare()
        self.assertFalse(result["matched"])
        self.assertEqual(result["problems"], [
            "individual readback: missing clip ID 'c2'",
            "closing inventory: missing clip ID 'c2'",
        ])

    def test_repeated_id_and_incomplete_capture_are_refused(self):
        self.rows.insert(4, self.rows[3])
        with self.assertRaisesRegex(ValueError, "repeated clip ID"):
            self.compare()
        self.rows.pop()
        with self.assertRaisesRegex(ValueError, "bracket"):
            self.compare()

    def test_capture_command_uses_only_read_calls_and_quotes_clip_ids_as_data(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            seed = root / "seed.json"
            sample_id = "fixture's clip 1"
            inventory = dict(sequence=self.sequence["name"], clips=[dict(self.clip, clipId=sample_id)])
            seed.write_text(json.dumps([response("get_timeline_clips", inventory)]))
            command = shlex.split(evidence.readback_command(seed, root, root / "capture raw.json"))
        self.assertIn(str(root / "capture raw.json"), command)
        self.assertEqual(command[command.index("call") + 1:], [
            "get_project_info", "get_active_sequence", "get_timeline_clips", '{"trackType": "all"}',
            "get_clip_info", json.dumps({"clipId": sample_id}), "get_timeline_clips", '{"trackType": "all"}',
            "get_active_sequence", "get_project_info",
        ])


if __name__ == "__main__":
    unittest.main()
