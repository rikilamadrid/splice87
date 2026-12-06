"""Archive coverage: what the film has looked at, used and rejected, and where better material may still be."""

import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import archive_coverage as ac  # noqa: E402
import intent  # noqa: E402
import media_catalog as mc  # noqa: E402
import splice  # noqa: E402


def run(fn, *argv):
    out = io.StringIO()
    with redirect_stdout(out):
        code = fn(list(argv))
    return code, out.getvalue()


class Coverage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "film"
        (self.root / "editing").mkdir(parents=True)
        splice.save_brief(self.root, splice.new_brief(self.root, "director"))
        self.media = self.root / "originals"
        self.media.mkdir()
        self.cat = self.root / ".film-editor" / "catalog" / "catalog.sqlite"
        self.cat.parent.mkdir(parents=True)
        con = mc.db(self.cat)
        mc.ensure_columns(con)
        for aid, name, data, dur in (("fs:a", "beach.mov", b"beach" * 900, 60.0), ("fs:b", "market.mov", b"mkt" * 900, 40.0),
                                     ("fs:c", "boat.mov", b"boat" * 900, 30.0)):
            p = self.media / name
            p.write_bytes(data)
            con.execute("INSERT INTO assets(id, source, kind, original_filename, filesize, local_path, fetch_state, "
                        "duration, probe_state) VALUES (?,?,?,?,?,?,?,?,?)",
                        (aid, "fs", "video", name, len(data), str(p), "done", dur, "done"))
        con.execute("INSERT INTO visual(asset_id, t0, t1, note) VALUES ('fs:a', 0, 20, 'kids running on the beach')")
        con.execute("INSERT INTO visual(asset_id, t0, t1, note) VALUES ('fs:c', 5, 12, 'sunset over the harbour, boat')")
        con.execute("INSERT INTO moments(asset_id, t_in, t_out, tier, title) VALUES ('fs:a', 2, 8, 'A', 'the kids race')")
        con.execute("INSERT INTO moments(asset_id, t_in, t_out, tier, title) VALUES ('fs:b', 10, 16, 'B', 'market laugh')")
        con.commit()
        con.close()

    def test_record_report_and_unexplored(self):
        plan = self.root / "editing" / "v03.json"
        renamed = self.root / "renamed.mov"                     # a renamed copy is still the market clip
        shutil.copy(self.media / "market.mov", renamed)
        plan.write_text(json.dumps({"video": [{"src": str(renamed), "t0": 0, "t1": 4, "sourceIn": 10}]}))
        code, out = run(ac.main, "record", str(self.cat), "--project", str(self.root), "--plan", str(plan),
                        "--version", "v03")
        self.assertEqual(code, 0, out)
        self.assertIn("1 use(s)", out)
        rep = ac.coverage(ac.open_catalog(self.cat), str(self.root))
        self.assertEqual((rep["used_version"], rep["used_assets"]), ("v03", 1))
        beach = next(x for x in rep["assets"] if x["id"] == "fs:a")
        self.assertEqual(beach["unexplored"], [[20.0, 60.0]])
        self.assertIn("market.mov", [x["name"] for x in rep["assets"] if x["used"]])
        self.assertEqual(rep["candidates_unused"], 1)            # the kids race; the market moment is used

    def test_rediscovery_leaves_out_rejected_ranges_and_points_at_unexplored_seconds(self):
        self.assertEqual(intent.main(["add", "--project", str(self.root), "--kind", "exclusion", "--hard",
                                      "--text", "not the race", "--media", str(self.media / "beach.mov"),
                                      "--range", "0-10"]), 0)
        code, out = run(ac.main, "rediscover", str(self.cat), "--project", str(self.root), "--want", "kids beach",
                        "--json")
        self.assertEqual(code, 0)
        rep = json.loads(out)
        self.assertEqual(rep["skipped_rejected"][0]["excluded_by"], "R1")
        self.assertFalse(any(c["asset"] == "fs:a" and c["range"][0] < 10 for c in rep["candidates"]))
        self.assertTrue(any(u["asset"] == "fs:a" and u["range"] == [20.0, 60.0] for u in rep["unexplored"]))
        code, out = run(ac.main, "rediscover", str(self.cat), "--project", str(self.root), "--want", "sunset boat",
                        "--json")
        self.assertEqual(json.loads(out)["candidates"][0]["kind"], "noted")   # a note nobody selected yet

    def test_meaningful_camera_sound_is_heard_or_its_silence_explained(self):
        con = ac.open_catalog(self.cat)
        con.execute("UPDATE assets SET transcribe_state='done' WHERE id='fs:b'")
        con.execute("INSERT INTO segments(asset_id, t0, t1, kind, text, conf) VALUES ('fs:b', 11, 11, 'sound', 'Laughter', 0.8)")
        con.commit()
        plan = self.root / "editing" / "v04.json"

        def audit(decision):
            clip = {"id": "m1", "src": str(self.media / "market.mov"), "t0": 0, "t1": 4, "sourceIn": 10}
            if decision is not None:
                clip["source_audio"] = decision
            plan.write_text(json.dumps({"video": [clip]}))
            code, out = run(ac.main, "sound", str(self.cat), "--project", str(self.root), "--plan", str(plan), "--json")
            return code, json.loads(out)["clips"][0]

        code, row = audit(None)
        self.assertEqual((code, row["status"]), (2, "undecided"))         # laughter, and nobody decided
        code, row = audit({"use": "suppressed"})
        self.assertEqual((code, row["status"]), (2, "silenced-without-reason"))
        code, row = audit({"use": "replaced", "reason": "wind noise covers it"})
        self.assertEqual(code, 0)
        code, row = audit("included")
        self.assertEqual((code, row["status"]), (0, "heard"))
        self.assertEqual(row["detected"][0]["label"], "Laughter")

    def test_report_says_what_it_cannot_know(self):
        code, out = run(ac.main, "report", str(self.cat))
        self.assertEqual(code, 0)
        self.assertIn("explored: ", out)
        self.assertIn("rejections and derived lineage are not included", out)


if __name__ == "__main__":
    unittest.main()
