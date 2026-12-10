#!/usr/bin/env python3
"""Creative selection tests: transition selection (synthetic joins and synthetic camera pans) and the creative recipe
index (discovery, needs, variety, reference integrity). Standard library; ffmpeg only for the pan fixtures."""
import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import creative_recipes as cr  # noqa: E402
import transition_select as ts  # noqa: E402

PAN = {"kind": "video", "motion": {"dir": "right", "speed": 20, "type": "pan"}, "luma": 0.5, "audio": "ambience"}


def join(**kw):
    j = {"id": "j", "t": 10, "intent": "place-change", "tone": "energetic", "pace": "fast",
         "out": copy.deepcopy(PAN), "in": copy.deepcopy(PAN)}
    j.update(kw)
    return j


class Transitions(unittest.TestCase):
    def test_whip_needs_matched_fast_pans(self):
        self.assertEqual(ts.choose(join())["choice"], "whip")
        j = join()
        j["in"]["motion"]["dir"] = "left"
        r = ts.choose(j)
        self.assertNotEqual(r["choice"], "whip")
        whip = next(x for x in r["rejected"] if x["transition"] == "whip")
        self.assertTrue(any("same direction" in m for m in whip["missing"]))

    def test_tone_prefers_soft_joins(self):
        r = ts.choose(join(tone="nostalgic", pace="slow"))
        self.assertNotIn(r["choice"], ts.SHOWY)

    def test_cut_is_the_default_without_evidence(self):
        r = ts.choose({"intent": "place-change", "out": {"kind": "video"}, "in": {"kind": "video"}})
        self.assertEqual(r["choice"], "cut")
        self.assertTrue(any("nothing beats a cut" in w for w in r["why"]) or r["candidates"][0]["transition"] == "cut")

    def test_absent_evidence_never_satisfies(self):
        r = ts.choose({"intent": "time-jump", "out": {"kind": "video"}, "in": {"kind": "video"}})
        mg = next(x for x in r["rejected"] if x["transition"] == "match-graphic")
        self.assertTrue(mg["missing"])

    def test_map_only_with_verified_places(self):
        j = {"intent": "place-change", "tone": "neutral", "out": {"kind": "video", "place": "A"}, "in": {"kind": "video", "place": "B"}}
        self.assertNotEqual(ts.choose(j)["choice"], "map")
        j["map"] = {"places_verified": True}
        self.assertEqual(ts.choose(j)["choice"], "map")
        j["map"] = {"places_verified": "false", "route_verified": 1}
        self.assertNotEqual(ts.choose(j)["choice"], "map")

    def test_map_and_video_require_the_same_verified_place_in_either_direction(self):
        map_side = {"kind": "map", "place": "A"}
        video_side = {"kind": "video", "place": "A"}
        for out, incoming in ((map_side, video_side), (video_side, map_side)):
            j = {"intent": "place-change", "out": out, "in": incoming, "map": {"route_verified": True}}
            self.assertNotEqual(ts.choose(j)["choice"], "map")
            j["map"]["places_verified"] = True
            self.assertEqual(ts.choose(j)["choice"], "map")
            j["in"] = {**incoming, "place": "B"}
            self.assertNotEqual(ts.choose(j)["choice"], "map")

    def test_memory_photo_to_video(self):
        j = {"intent": "memory", "tone": "nostalgic", "out": {"kind": "photo", "place": "P", "subject": {"x": 0.4, "y": 0.5}},
             "in": {"kind": "video", "place": "P", "subject": {"x": 0.45, "y": 0.5}, "audio": "ambience"}}
        self.assertEqual(ts.choose(j)["choice"], "photo-video")

    def test_speed_ramp_refuses_dialogue(self):
        j = join(music={"downbeat_near": True})
        j["out"]["audio"] = "dialogue"
        r = ts.choose(j)
        ramp = next(x for x in r["rejected"] if x["transition"] == "speed-ramp")
        self.assertTrue(any("speech" in m for m in ramp["missing"]))

    def test_plan_limits_showy_joins(self):
        joins = [join(id=f"j{i}", t=10 + i * 8) for i in range(8)]
        res = ts.plan(joins)
        whips = [r for r in res["joins"] if r["choice"] == "whip"]
        self.assertLessEqual(len(whips), 2)
        self.assertLessEqual(res["summary"]["showy_share"], 0.3)

    def test_every_choice_has_sound_guidance(self):
        for j in (join(), join(tone="nostalgic", pace="slow")):
            self.assertTrue(ts.choose(j)["audio"])

    def test_bad_values_refused(self):
        with self.assertRaises(ts.JoinError):
            ts.choose({"intent": "dramatic", "out": {}, "in": {}})
        with self.assertRaises(ts.JoinError):
            ts.choose({"out": {}})

    def test_split_edits_need_sound_on_the_carrying_side(self):
        j = {"intent": "place-change", "tone": "neutral", "out": {"kind": "video", "audio": "ambience"},
             "in": {"kind": "photo", "audio": "silence"}}
        self.assertNotEqual(ts.choose(j)["choice"], "j-cut")
        j = {"intent": "emotion", "tone": "calm", "out": {"kind": "photo", "audio": "silence"},
             "in": {"kind": "video", "audio": "dialogue"}}
        self.assertNotEqual(ts.choose(j)["choice"], "l-cut")

    def test_wrong_types_are_refused_not_crashed(self):
        for bad in ({"subject": [0.5, 0.5]}, {"motion": {"speed": "fast"}}, {"luma": "dark"}):
            with self.assertRaises(ts.JoinError):
                ts.choose({"out": dict({"kind": "video"}, **bad), "in": {"kind": "video"}})
        with self.assertRaises(ts.JoinError):
            ts.choose({"t": "ten", "out": {}, "in": {}})

    def test_vocabulary_cards_exist(self):
        cards = cr._cards()
        for name, spec in ts.T.items():
            self.assertIn(spec["card"], cards, name)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class Features(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = Path(tempfile.mkdtemp())
        tex = cls.td / "tex.png"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "cellauto=s=1920x720:rule=110:r=1:seed=87,format=gray",
                        "-frames:v", "1", str(tex)], check=True)
        for name, x in (("right", "t*300"), ("left", "900-t*300"), ("still", "400")):
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-loop", "1", "-i", str(tex), "-t", "2", "-r", "30",
                            "-vf", f"crop=640:360:'{x}':180", "-pix_fmt", "yuv420p", str(cls.td / f"{name}.mp4")], check=True)

    def test_pan_direction_and_speed(self):
        r = ts.features(self.td / "right.mp4", "out")
        self.assertEqual(r["motion"]["dir"], "right")
        self.assertGreater(r["motion"]["speed"], 30)
        self.assertEqual(ts.features(self.td / "left.mp4", "in")["motion"]["dir"], "left")
        self.assertEqual(ts.features(self.td / "still.mp4", "out")["motion"]["dir"], "none")

    def test_measured_features_drive_a_whip(self):
        o = ts.features(self.td / "right.mp4", "out")
        i = ts.features(self.td / "right.mp4", "in")
        self.assertEqual(ts.choose({"intent": "place-change", "tone": "energetic", "pace": "fast", "out": o, "in": i})["choice"], "whip")


class Recipes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.recipes = cr.load()

    def test_index_is_valid(self):
        self.assertEqual(cr.check(self.recipes), [])

    def test_needs_are_respected(self):
        ids = {x["id"] for x in cr.find(self.recipes, "memory", "nostalgic", cr.parse_has("photo"), limit=50)}
        self.assertNotIn("photo.accumulate", ids)               # needs three photographs
        self.assertNotIn("photo.video-match", ids)              # needs video too
        ids = {x["id"] for x in cr.find(self.recipes, "memory", "nostalgic", cr.parse_has("photos=6,video,place"), limit=50)}
        self.assertTrue({"photo.accumulate", "photo.contact-sheet", "photo.video-match"} <= ids)

    def test_object_wipe_lookup_needs_both_picture_and_ready_matte(self):
        cases = [
            ("", "horizontal", False),
            ("video,subject", "horizontal", False),
            ("video,occluder=0", "horizontal", False),
            ("designed-matte", "vertical", False),
            ("video,occluder", "horizontal", True),
            ("graphics,designed-matte", "vertical", True),
            ("photo,designed-matte", "horizontal", True),
        ]
        for inventory, orientation, expected in cases:
            with self.subTest(inventory=inventory, orientation=orientation):
                matches = cr.find(self.recipes, "place-change", "neutral", cr.parse_has(inventory),
                                  fmt=orientation, limit=50)
                self.assertEqual("edit.object-wipe" in {recipe["id"] for recipe in matches}, expected)

    def test_use_lowers_rank(self):
        has = cr.parse_has("photos=6,video,place")
        first = cr.find(self.recipes, "memory", "nostalgic", has, limit=50)
        top = first[0]["id"]
        again = cr.find(self.recipes, "memory", "nostalgic", has, used=[top, top], limit=50)
        self.assertNotEqual(again[0]["id"], top)

    def test_tone_mismatch_ranks_lower(self):
        has = cr.parse_has("video")
        calm = {x["id"]: x["score"] for x in cr.find(self.recipes, "place-change", "calm", has, limit=50)}
        energetic = {x["id"]: x["score"] for x in cr.find(self.recipes, "place-change", "energetic", has, limit=50)}
        self.assertGreater(energetic["edit.whip"], calm["edit.whip"])

    def test_planned_never_offered(self):
        recipes = copy.deepcopy(self.recipes)
        recipes[0]["status"] = "planned"
        self.assertNotIn(recipes[0]["id"], {x["id"] for x in cr.find(recipes, limit=100)})

    def test_check_catches_broken_references(self):
        recipes = copy.deepcopy(self.recipes)
        recipes[0]["implements"].append("card:ZZ9")
        recipes[1]["status"] = "verified"
        recipes[1]["validation"] = "looked fine"
        probs = cr.check(recipes)
        self.assertTrue(any("ZZ9" in p for p in probs))
        self.assertTrue(any("verified needs" in p for p in probs))

    def test_cli_find_is_brief(self):
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "creative_recipes.py"), "find", "--intent", "introduce",
                            "--has", "subject,video,place"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertLessEqual(len(r.stdout.splitlines()), 5)


if __name__ == "__main__":
    unittest.main()
