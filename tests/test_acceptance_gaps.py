#!/usr/bin/env python3
"""Synthetic safety gaps of the Studio Evolution acceptance audit: a sequence switch during assembly, operation bounds in
the removal loop of a surgical update, and picture presence for background items. Fake connector, no Adobe application.

    python3 tests/test_acceptance_gaps.py
"""
import errno
import json
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, call, patch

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
        project = response("get_project_info", dict(path=self.project, activeSequence=self.sequence,
                                                    openProjects=[{"path": self.project}]))
        active = response("get_active_sequence", self.sequence)
        inventory = response("get_timeline_clips", dict(sequence=self.sequence["name"], clips=[self.clip]))
        detail = response("get_clip_info", dict(self.clip, linked=[], mediaStatus="online"))
        self.rows = [project, active, inventory, detail, inventory, project, active]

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
        self.rows[-1] = response("get_active_sequence", dict(self.sequence, id="seq-2"))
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

    def test_another_open_project_blocks_parity_even_with_the_expected_active_path(self):
        project = dict(path=self.project, activeSequence=self.sequence,
                       openProjects=[{"path": self.project}, {"path": "/elsewhere/Synthetic.prproj"}])
        self.rows[-2] = response("get_project_info", project)
        result = self.compare()
        self.assertFalse(result["matched"])
        self.assertEqual(result["problems"],
                         ["after: get_project_info.openProjects does not name only the expected project"])

    def test_failed_or_malformed_reads_cannot_claim_field_parity(self):
        for field, value in (("trackIndex", True), ("trackType", []), ("projectItemId", ""), ("start", "0")):
            with self.subTest(field=field):
                clip = dict(self.clip, **{field: value})
                inv = response("get_timeline_clips", dict(sequence=self.sequence["name"], clips=[clip]))
                self.rows[2:5] = [inv, response("get_clip_info", clip), inv]
                with self.assertRaisesRegex(ValueError, f"invalid {field}"):
                    self.compare()
        self.rows[3]["tool"] = []
        with self.assertRaisesRegex(ValueError, "malformed"):
            self.compare()

    def test_repeated_id_and_incomplete_capture_are_refused(self):
        self.rows.insert(4, self.rows[3])
        with self.assertRaisesRegex(ValueError, "repeated clip ID"):
            self.compare()
        self.rows.pop()
        with self.assertRaisesRegex(ValueError, "bracket"):
            self.compare()

    def test_capture_command_dispatches_through_the_guarded_fixture_entry(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            seed = root / "seed's inventory.json"
            sample_id = "fixture's clip 1"
            inventory = dict(sequence=self.sequence["name"], clips=[dict(self.clip, clipId=sample_id)])
            seed.write_text(json.dumps([response("get_timeline_clips", inventory)]))
            command = shlex.split(evidence.readback_command(seed, root, root / "capture raw.json",
                                                           self.project, self.sequence["name"], self.sequence["id"]))
            self.assertEqual(evidence.seed_ids(seed), [sample_id])
        self.assertIn(str(root / "capture raw.json"), command)
        self.assertEqual(command[2:], [
            "capture-readback", "--project", str(root), "--log", str(root / "capture raw.json"), "--seed", str(seed),
            "--expect-project", self.project, "--expect-sequence", self.sequence["name"],
            "--expect-sequence-id", self.sequence["id"],
        ])

    def test_capture_checks_native_guard_before_opening_a_client_or_creating_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            project = root / "Fixture.prproj"
            project.touch()
            folder = root / ".film-editor" / "native-acceptance" / "field-parity-test"
            folder.mkdir(parents=True)
            log = folder / "seed.json"
            with patch("native_guard.require", side_effect=SystemExit("no lease")) as guard, \
                    patch("premiere_client.open_client") as open_client:
                with self.assertRaisesRegex(SystemExit, "no lease"):
                    evidence.capture_readback(root, log, project, self.sequence["name"], self.sequence["id"])
                guard.assert_called_once_with(root)
                open_client.assert_not_called()
                self.assertFalse(log.exists())

    def test_explicit_report_folder_preserves_containment_and_native_guard(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            production, evidence_dir = root / "production", root / "private evidence"
            production.mkdir()
            evidence_dir.mkdir()
            project = production / "Fixture.prproj"
            project.touch()
            seq = (self.sequence["name"], self.sequence["id"])
            with patch("native_guard.require", side_effect=SystemExit("no lease")) as guard, \
                    patch("premiere_client.open_client") as open_client:
                with self.assertRaisesRegex(ValueError, "evidence folder"):
                    evidence.capture_readback(production, root / "unrelated.json", project, *seq,
                                              evidence_dir=evidence_dir)
                guard.assert_not_called()
                with self.assertRaisesRegex(SystemExit, "no lease"):
                    evidence.capture_readback(production, evidence_dir / "seed.json", project, *seq,
                                              evidence_dir=evidence_dir)
                guard.assert_called_once_with(production)
                open_client.assert_not_called()
                self.assertEqual(list(evidence_dir.iterdir()), [])

    def test_capture_reads_only_verified_identity_and_keeps_a_fresh_evidence_path(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            project = root / "Fixture.prproj"
            project.touch()
            folder = root / ".film-editor" / "native-acceptance" / "field-parity-test"
            folder.mkdir(parents=True)
            log = folder / "seed.json"
            capture_args = (root, log, project, self.sequence["name"], self.sequence["id"])
            client = MagicMock()
            client.__enter__.return_value = client
            client.status.return_value = (True, "")
            client.call.side_effect = [response("get_project_info", dict(path="/elsewhere/Fixture.prproj"))]
            with patch("native_guard.require"), patch("premiere_client.open_client", return_value=client):
                with self.assertRaisesRegex(ValueError, "project path disagrees"):
                    evidence.capture_readback(*capture_args)
            self.assertEqual(client.call.call_args_list, [call("get_project_info", {})])
            self.assertFalse(log.exists())
            good_project = response("get_project_info", dict(name=project.name, path=str(project),
                                                             activeSequence=self.sequence))
            active = self.rows[1]
            inventory = self.rows[2]
            client.call.reset_mock()
            client.call.side_effect = [good_project, response("get_active_sequence", dict(self.sequence, id="other"))]
            with patch("native_guard.require"), patch("premiere_client.open_client", return_value=client):
                with self.assertRaisesRegex(ValueError, "get_active_sequence name or ID"):
                    evidence.capture_readback(*capture_args)
            self.assertEqual(client.call.call_args_list, [call("get_project_info", {}), call("get_active_sequence", {})])
            self.assertFalse(log.exists())
            client.call.reset_mock()
            client.call.side_effect = [good_project, active, inventory, good_project, active]
            with patch("native_guard.require"), patch("premiere_client.open_client", return_value=client) as open_client:
                self.assertEqual(evidence.capture_readback(*capture_args), 0)
                self.assertEqual(json.loads(log.read_bytes()), [inventory])
                with self.assertRaises(FileExistsError):
                    evidence.capture_readback(*capture_args)
                open_client.assert_called_once_with(root)
            self.assertEqual(client.call.call_args_list, [
                call("get_project_info", {}), call("get_active_sequence", {}), call("get_timeline_clips", {"trackType": "all"}),
                call("get_project_info", {}), call("get_active_sequence", {}),
            ])

    def test_partial_write_can_retry_and_publication_never_replaces_existing_evidence(self):
        def partial_write(_rows, stream, **_options):
            stream.write("[")
            stream.flush()
            raise OSError(errno.ENOSPC, "disk full")

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            log = root / "raw.json"
            with patch.object(evidence.json, "dump", side_effect=partial_write):
                with self.assertRaises(OSError) as failure:
                    evidence.publish_capture(log, self.rows)
                self.assertEqual(failure.exception.errno, errno.ENOSPC)
                self.assertEqual(list(root.iterdir()), [])
            evidence.publish_capture(log, self.rows)
            previous = log.read_bytes()
            self.assertEqual(json.loads(previous), self.rows)
            with self.assertRaises(FileExistsError):
                evidence.publish_capture(log, [])
            self.assertEqual(log.read_bytes(), previous)
            self.assertEqual(list(root.iterdir()), [log])

    def test_bracketed_capture_compares_successfully_and_drops_an_unexpected_clip_id(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            project = root / "Fixture.prproj"
            project.touch()
            folder = root / ".film-editor" / "native-acceptance" / "field-parity-test"
            folder.mkdir(parents=True)
            log = folder / "raw.json"
            seed = folder / "seed.json"
            seed.write_text(json.dumps([self.rows[2]]))
            client = MagicMock()
            client.__enter__.return_value = client
            client.status.return_value = (True, "")
            known_project = response("get_project_info", dict(name=project.name, path=str(project),
                                                              activeSequence=self.sequence))
            wrong_clip = response("get_clip_info", dict(self.clip, clipId="other"))
            client.call.side_effect = [known_project, self.rows[1], self.rows[2], wrong_clip]
            with patch("native_guard.require"), patch("premiere_client.open_client", return_value=client):
                with self.assertRaisesRegex(ValueError, "different clip ID"):
                    evidence.capture_readback(root, log, project, self.sequence["name"], self.sequence["id"], seed)
            self.assertFalse(log.exists())
            captured = [known_project, self.rows[1], self.rows[2], self.rows[3], self.rows[4], known_project, self.rows[-1]]
            client.call.side_effect = captured
            with patch("native_guard.require"), patch("premiere_client.open_client", return_value=client):
                self.assertEqual(evidence.capture_readback(root, log, project, self.sequence["name"], self.sequence["id"], seed), 0)
            self.assertEqual(json.loads(log.read_bytes()), captured)
            self.assertTrue(evidence.compare_readback(log.read_bytes(), str(project),
                                                      self.sequence["name"], self.sequence["id"])["matched"])


if __name__ == "__main__":
    unittest.main()
