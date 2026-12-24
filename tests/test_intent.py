"""Director intent: the requirements ledger survives revisions and is enforced on real plans by media identity."""

import io
import argparse
import hashlib
import json
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import intent  # noqa: E402
import splice  # noqa: E402


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            code = intent.main(list(argv))
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
            err.write(str(e.code))
    return code, out.getvalue() + err.getvalue()


class Intent(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "film"
        (self.root / "editing").mkdir(parents=True)
        splice.save_brief(self.root, splice.new_brief(self.root, "director"))
        self.media = self.root / "media"
        self.media.mkdir()
        for name, data in (("beach.mov", b"beach" * 1000), ("market.mov", b"market" * 1000),
                           ("aunt.jpg", b"jpeg" * 500)):
            (self.media / name).write_bytes(data)

    def plan(self, video=(), audio=()):
        p = self.root / "editing" / "plan.json"
        p.write_text(json.dumps({"size": [1920, 1080], "fps": 30, "video": list(video), "audio": list(audio)}))
        return p

    def clip(self, src, t0, t1, s_in=0.0, **kw):
        return {"kind": "video", "src": str(src), "t0": t0, "t1": t1, "sourceIn": s_in, **kw}

    def add(self, *argv):
        code, out = run("add", "--project", str(self.root), *argv)
        self.assertEqual(code, 0, out)
        return out.split()[0]

    def check(self, plan, *extra):
        code, out = run("check", "--project", str(self.root), "--plan", str(plan), "--json", *extra)
        return code, json.loads(out[out.index("{"):]) if "{" in out else out

    def test_a_rejected_source_cannot_return_under_another_name(self):
        rid = self.add("--kind", "exclusion", "--hard", "--text", "no beach clip", "--media", str(self.media / "beach.mov"),
                       "--source", "review of v03")
        copy = self.root / "renamed" / "B0001.mov"
        copy.parent.mkdir()
        shutil.copy(self.media / "beach.mov", copy)
        code, rep = self.check(self.plan([self.clip(self.media / "market.mov", 0, 4), self.clip(copy, 4, 8, id="v2")]))
        self.assertEqual(code, 2)
        r = next(x for x in rep["requirements"] if x["id"] == rid)
        self.assertEqual(r["status"], "violated")
        self.assertEqual(r["locations"][0]["timeline"], [4.0, 8.0])
        self.assertEqual(rep["hard_violations"], [rid])

    def test_a_new_direction_for_one_film_leaves_the_others_and_the_exclusions_alone(self):
        old = self.add("--kind", "treatment", "--hard", "--text", "the long journey structure")
        kept = self.add("--kind", "other", "--hard", "--text", "text never covers a face")
        ban = self.add("--kind", "exclusion", "--hard", "--text", "the rejected title")
        cap = self.add("--kind", "format", "--hard", "--text", "cap", "--max-duration", "600")
        elsewhere = self.add("--kind", "treatment", "--hard", "--text", "the ferry", "--film", "Part Two")
        args = ("redirect", "--project", str(self.root), "--film", "Part One", "--basis", "start over", "--keep", kept)
        ids = lambda film=None: {i["id"] for i in intent.load_items(self.root, film=film)}  # noqa: E731
        everything = ids()
        code, out = run(*args)
        self.assertEqual((code, ids("part  one")), (0, everything - {elsewhere}), out)          # dry run: nothing changed
        run(*args, "--apply")
        self.assertEqual(ids("Part One"), {kept, ban, cap})
        self.assertEqual(ids("Part Two"), everything)
        self.assertEqual(ids(), everything)
        newer = self.add("--kind", "treatment", "--hard", "--text", "the journey, shorter", "--supersedes", old)
        self.assertNotIn(newer, ids("Part One"))                         # rewording it does not bring it back
        self.assertNotEqual(run("redirect", "--project", str(self.root), "--film", "Part One", "--basis", "x",
                                "--keep", "R99")[0], 0)

    def test_new_words_for_one_film_leave_the_old_ones_to_the_others(self):
        old = self.add("--kind", "treatment", "--hard", "--text", "open on the harbour")
        ids = lambda film: {i["id"] for i in intent.load_items(self.root, film=film)}  # noqa: E731
        new = self.add("--kind", "treatment", "--hard", "--text", "open on the lake", "--film", "Part One", "--supersedes", old)
        self.assertEqual((ids("Part One"), ids("Part Two")), ({new}, {old}))
        run("redirect", "--project", str(self.root), "--film", "Part One", "--basis", "again", "--apply")
        self.assertEqual(ids("Part One"), set())
        last = self.add("--kind", "treatment", "--hard", "--text", "open on the summit", "--film", "Part One", "--supersedes", new)
        self.assertEqual((ids("Part One"), ids("Part Two")), ({last}, {old}))

    def test_a_rebuild_names_the_sources_it_leaves_out(self):
        old = self.plan([self.clip(self.media / "beach.mov", 0, 4), self.clip(self.media / "market.mov", 4, 8)])
        new = old.with_name("new.json")
        new.write_text(json.dumps({"video": [self.clip(self.media / "market.mov", 0, 4)]}))
        code, out = run("carried", "--before", str(old), "--after", str(new))
        self.assertEqual(code, 0, out)
        self.assertIn("not in the new plan: beach.mov", out)
        self.assertIn("1 of 2 sources carried over", out)

    def test_a_range_exclusion_only_blocks_that_range(self):
        self.add("--kind", "exclusion", "--hard", "--text", "not the fall", "--media", str(self.media / "beach.mov"),
                 "--range", "10-20")
        code, _ = self.check(self.plan([self.clip(self.media / "beach.mov", 0, 4, s_in=2)]))
        self.assertEqual(code, 0)
        code, _ = self.check(self.plan([self.clip(self.media / "beach.mov", 0, 4, s_in=18)]))
        self.assertEqual(code, 2)
        code, _ = self.check(self.plan([self.clip(self.media / "beach.mov", 0, 2, freeze_at=15.0)]))
        self.assertEqual(code, 2)                                         # a freeze frame is still the source

    def test_invalid_source_ranges_cannot_disarm_a_hard_exclusion(self):
        src = self.media / "beach.mov"
        add = ("add", "--project", str(self.root), "--kind", "exclusion", "--hard", "--text", "no beach",
               "--media", str(src), "--range")
        for value in ("nan-1", "0-inf", "4-4"):
            with self.subTest(value=value):
                code, message = run(*add, value)
                self.assertNotEqual(code, 0)
                self.assertIn("expected finite source seconds", message)
        self.assertEqual(intent.load_items(self.root), [])

        self.assertEqual(run(*add, "0-1")[0], 0)
        plan = self.plan([self.clip(src, 0, 1)])
        for old in ([float("nan"), 1], [True, 2], [0, float("inf")]):
            with self.subTest(old=old):
                brief = splice.load_brief(self.root)
                brief["requirements"]["items"][0]["target"]["range"] = old
                splice.save_brief(self.root, brief)
                _, report = self.check(plan)
                self.assertEqual(report["hard_unverified"], ["R1"])
                self.assertTrue(intent.blocks_build(report["requirements"][0]))

    def test_a_rendered_composition_carries_its_sources(self):
        rid = self.add("--kind", "exclusion", "--hard", "--text", "no beach", "--media", str(self.media / "beach.mov"))
        g = self.root / "graphics" / "collage_v01"
        g.mkdir(parents=True)
        (g / "collage_v01.mov").write_bytes(b"render" * 100)
        (g / "manifest.json").write_text(json.dumps({"movie": "collage_v01.mov", "assets": [
            {"role": "clip", "source": str(self.media / "beach.mov"), "in": 3.0, "out": 5.0, "copy": "x"}]}))
        code, rep = self.check(self.plan([self.clip(g / "collage_v01.mov", 0, 3)]))
        self.assertEqual(code, 2)
        r = next(x for x in rep["requirements"] if x["id"] == rid)
        self.assertIn("derived asset collage_v01.mov", r["locations"][0]["via"])

    def test_a_derived_asset_without_lineage_is_unverified_not_clean(self):
        self.add("--kind", "exclusion", "--hard", "--text", "no beach", "--media", str(self.media / "beach.mov"))
        still = self.root / "editing" / "stills" / "beach_ab12_f3.000.png"
        still.parent.mkdir(parents=True)
        still.write_bytes(b"png" * 50)
        code, rep = self.check(self.plan([self.clip(still, 0, 2, kind="photo")]))
        self.assertEqual(code, 0)
        self.assertEqual(rep["requirements"][0]["status"], "unverified")
        code, _ = run("lineage", "--project", str(self.root), "--derived", str(still),
                      "--source", str(self.media / "beach.mov"), "--range", "3-3.04")
        self.assertEqual(code, 0)
        code, rep = self.check(self.plan([self.clip(still, 0, 2, kind="photo")]))
        self.assertEqual(code, 2)

    def test_lineage_records_the_tool_and_parameters_once(self):
        copy = self.root / ".film-editor" / "working-copies" / "ab" / "aunt.jpg"
        copy.parent.mkdir(parents=True)
        copy.write_bytes(b"baseline" * 50)
        argv = ("lineage", "--project", str(self.root), "--derived", str(copy), "--source", str(self.media / "aunt.jpg"),
                "--tool", "working_copy.py via ffmpeg", "--parameters", '{"format": "jpeg"}')
        for _ in range(2):
            code, out = run(*argv)
            self.assertEqual(code, 0, out)
        (rec,) = json.loads((self.root / ".film-editor" / "lineage.json").read_text())["derived"].values()
        (entry,) = rec["sources"]
        self.assertEqual((entry["tool"], entry["parameters"]), ("working_copy.py via ffmpeg", {"format": "jpeg"}))
        self.assertEqual(entry["sha256"], intent.Hashes(self.root).identity(self.media / "aunt.jpg")["sha256"])
        code, out = run(*argv[:-1], "{not json")
        self.assertNotEqual(code, 0)
        self.assertTrue(intent.looks_derived(copy), "a working copy without lineage is flagged like any derived file")

    def test_newer_feedback_supersedes_and_history_is_kept(self):
        rid = self.add("--kind", "exclusion", "--hard", "--text", "no beach", "--media", str(self.media / "beach.mov"))
        code, out = run("supersede", "--project", str(self.root), rid, "--kind", "exclusion", "--hard",
                        "--text", "only not the fall", "--media", str(self.media / "beach.mov"), "--range", "10-20")
        self.assertEqual(code, 0, out)
        doc = splice.load_brief(self.root)
        old, new = doc["requirements"]["items"]
        self.assertEqual((old["status"], old["superseded_by"], new["supersedes"]), ("superseded", new["id"], rid))
        code, _ = self.check(self.plan([self.clip(self.media / "beach.mov", 0, 4, s_in=2)]))
        self.assertEqual(code, 0)                                         # the old blanket rule no longer applies
        code, out = run("withdraw", "--project", str(self.root), new["id"], "--reason", "director changed mind")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(splice.load_brief(self.root)["requirements"]["items"]), 2)   # nothing is deleted
        self.assertIn("superseded", run("list", "--project", str(self.root), "--all")[1])

    def test_required_inclusions_must_reach_the_cut(self):
        self.add("--kind", "inclusion", "--hard", "--text", "the market", "--media", str(self.media / "market.mov"))
        code, _ = self.check(self.plan([self.clip(self.media / "beach.mov", 0, 4)]))
        self.assertEqual(code, 2)
        code, _ = self.check(self.plan([self.clip(self.media / "market.mov", 0, 4)]))
        self.assertEqual(code, 0)

    def test_an_unconfirmed_participant_is_never_a_hero_shot(self):
        run("participant", "--project", str(self.root), "--id", "P2", "--label", "possibly the aunt")
        self.add("--kind", "participant", "--text", "aunt appears", "--person", "P2")
        code, rep = self.check(self.plan([self.clip(self.media / "market.mov", 0, 4, people=["P2"], role="introduction")]))
        r = rep["requirements"][0]
        self.assertEqual(r["status"], "violated")
        run("participant", "--project", str(self.root), "--id", "P2", "--confirmed-by", "director")
        code, rep = self.check(self.plan([self.clip(self.media / "market.mov", 0, 4, people=["P2"], role="introduction")]))
        self.assertEqual(rep["requirements"][0]["status"], "satisfied")
        self.assertTrue((self.root / ".film-editor" / "participants.json").is_file())

    def test_requested_camera_sound_must_be_used_or_explained(self):
        self.add("--kind", "sound", "--hard", "--text", "let me hear the real camera sound")
        code, rep = self.check(self.plan([self.clip(self.media / "market.mov", 0, 4)]))
        self.assertEqual(code, 2)
        self.assertIn("no source_audio decision", " ".join(rep["requirements"][0]["uncertain"]))
        code, _ = self.check(self.plan([self.clip(self.media / "market.mov", 0, 4, source_audio="included")]))
        self.assertEqual(code, 0)

    def test_a_canonical_production_is_checked_by_digest(self):
        from hashlib import sha256
        self.add("--kind", "exclusion", "--hard", "--text", "no beach", "--media", str(self.media / "beach.mov"))
        digest = sha256((self.media / "beach.mov").read_bytes()).hexdigest()
        prod = {"width": 640, "height": 360, "rate": {"numerator": 30, "denominator": 1},
                "tracks": [{"id": "V1", "kind": "video"}],
                "media": [{"id": "b", "file": "media/beach.mov", "kind": "video", "sha256": digest}],
                "clips": [{"id": "c1", "track": "V1", "media": "b", "start_frame": 30, "duration_frames": 60,
                           "in_frame": 0}]}
        p = self.root / "editing" / "production.json"
        p.write_text(json.dumps(prod))
        code, out = run("check", "--project", str(self.root), "--production", str(p), "--sources", str(self.root), "--json")
        self.assertEqual(code, 2, out)
        rep = json.loads(out[out.index("{"):])
        self.assertEqual(rep["requirements"][0]["locations"][0]["timeline"], [1.0, 3.0])

    def test_matching_render_receipt_does_not_verify_director_compliance(self):
        self.add("--kind", "exclusion", "--hard", "--text", "no beach", "--media", str(self.media / "beach.mov"))
        prod = self.root / "editing" / "production.json"
        prod.write_text(json.dumps({
            "width": 640, "height": 360, "rate": {"numerator": 30, "denominator": 1},
            "tracks": [{"id": "V1", "kind": "video"}],
            "media": [{"id": "m", "file": "media/market.mov", "kind": "video",
                       "sha256": hashlib.sha256((self.media / "market.mov").read_bytes()).hexdigest()}],
            "clips": [{"id": "c1", "track": "V1", "media": "m", "start_frame": 0, "duration_frames": 60,
                       "in_frame": 0}],
        }))
        receipt = self.root / "editing" / "result.json"
        receipt.write_text(json.dumps({"production_sha256": hashlib.sha256(prod.read_bytes()).hexdigest(),
                                      "render": {"ok": True}}))
        argv = ("check", "--project", str(self.root), "--production", str(prod), "--sources", str(self.root),
                "--render", str(receipt), "--json")
        code, out = run(*argv)
        self.assertEqual(code, 0, out)
        planned = json.loads(out)
        self.assertIn("matches the production SHA-256", planned["render_note"])
        self.assertEqual(planned["level"], "planned")
        self.assertEqual(planned["requirements"][0]["level"], "planned")

        readback = self.plan([self.clip(self.media / "market.mov", 0, 2)])
        code, out = run(*argv, "--readback", str(readback))
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["level"], "readback-verified")

        doc = json.loads(prod.read_text())
        doc["media"][0].update(file="media/beach.mov",
                               sha256=hashlib.sha256((self.media / "beach.mov").read_bytes()).hexdigest())
        prod.write_text(json.dumps(doc))
        code, out = run(*argv)
        self.assertEqual(code, 2, out)
        changed = json.loads(out)
        self.assertEqual(changed["level"], "planned")
        self.assertIn("does not establish", changed["render_note"])
        self.assertEqual(changed["hard_violations"], ["R1"])

    def test_a_resumed_session_sees_the_hard_requirements(self):
        self.add("--kind", "exclusion", "--hard", "--text", "no beach", "--media", str(self.media / "beach.mov"))
        self.add("--kind", "tone", "--text", "warm")
        d = splice.dashboard(self.root)
        self.assertEqual([(r["id"], r["strength"]) for r in d["requirements"]], [("R1", "hard"), ("R2", "preference")])

    def test_preferences_are_reviewed_not_enforced(self):
        self.add("--kind", "humour", "--text", "dry, never childish")
        code, rep = self.check(self.plan([self.clip(self.media / "market.mov", 0, 4)]))
        self.assertEqual((code, rep["requirements"][0]["status"]), (0, "advisory"))

    def test_exact_export_review_can_report_a_hard_creative_requirement(self):
        import story_review

        self.add("--kind", "exclusion", "--hard", "--text", "avoid a rapid opening montage", "--scope", "opening")
        artifact = self.root / "film.mp4"
        artifact.write_bytes(b"synthetic film")
        plan = self.plan([self.clip(self.media / "market.mov", 0, 4)])
        code, report = self.check(plan)
        row = report["requirements"][0]
        self.assertEqual(code, 0)
        self.assertEqual(report["hard_unverified"], ["R1"])
        self.assertFalse(intent.blocks_build(row))

        legacy = splice.load_brief(self.root)
        legacy.pop("production_id")
        splice.save_brief(self.root, legacy)
        record = story_review.review_init(artifact, "Reviewer", "Editor", plan=plan, project=self.root)
        persisted = splice.brief_production_id(self.root)
        self.assertEqual(persisted, record["production_id"])
        self.assertNotEqual(persisted, splice.new_brief(self.root)["production_id"])
        relocated = self.root.parent / "restored"
        shutil.copytree(self.root / "editing", relocated / "editing")
        self.assertEqual(splice.brief_production_id(relocated), persisted)
        directive = record["director_requirements"]["R1"]
        self.assertEqual(directive["scope"], "opening")
        for observation in record["observations"].values():
            observation.update(status="pass", at=[0])
        directive.update(status="pass", basis="creative-review", at=["00:02"], notes="Held on one moving shot through the opening.")
        review_path = self.root / "review.json"
        review_path.write_text(json.dumps(record))
        with patch("delivery.probe", return_value={"format": {"duration": "4"}}):
            code, report = self.check(plan, "--review", str(review_path), "--export", str(artifact))
        self.assertEqual(code, 0)
        row = report["requirements"][0]
        self.assertEqual((row["status"], row["level"]), ("satisfied", "creatively-reviewed"))
        self.assertEqual(row["creative_review"]["at"], ["00:02"])
        self.assertEqual(row["creative_review"]["export_sha256"], record["export_sha256"])

        changed = self.add("--kind", "exclusion", "--hard", "--text", "exclude even a two-shot montage",
                           "--supersedes", "R1")
        with patch("delivery.probe", return_value={"format": {"duration": "4"}}):
            code, report = self.check(plan, "--review", str(review_path), "--export", str(artifact))
        self.assertEqual(code, 0)
        self.assertEqual(report["hard_unverified"], [changed])

    def test_both_builders_refuse_before_touching_an_editor(self):
        import native_build
        import independent_build
        from hashlib import sha256
        self.add("--kind", "exclusion", "--hard", "--text", "no beach", "--media", str(self.media / "beach.mov"))
        plan = self.plan([self.clip(self.media / "beach.mov", 0, 4, id="v1")])
        import native_build
        args = argparse.Namespace(project=str(self.root), plan=str(plan), media_root=None)
        with self.assertRaises(native_build.BuildError) as e:
            native_build.director_intent_preflight(args)
        self.assertIn("R1", str(e.exception))
        self.assertIn("nothing was built", str(e.exception))
        digest = sha256((self.media / "beach.mov").read_bytes()).hexdigest()
        prod = self.root / "editing" / "production.json"
        prod.write_text(json.dumps({"width": 640, "height": 360, "rate": {"numerator": 30, "denominator": 1},
                                    "tracks": [{"id": "V1", "kind": "video"}],
                                    "media": [{"id": "b", "file": "media/beach.mov", "kind": "video", "sha256": digest}],
                                    "clips": [{"id": "c1", "track": "V1", "media": "b", "start_frame": 0,
                                               "duration_frames": 30, "in_frame": 0}]}))
        refused, _ = independent_build.intent_refusals(str(prod), str(self.root), str(self.root))
        self.assertEqual([r["key"] for r in refused], ["intent:R1"])
        self.assertEqual(independent_build.intent_refusals(str(prod), str(self.media), str(self.root)), ([], []))

    # -- review regressions: each was a confirmed way past a hard requirement
    def test_a_rejected_clip_named_without_a_path_is_refused_by_the_native_preflight(self):
        import native_build
        self.add("--kind", "exclusion", "--hard", "--text", "no beach", "--media", str(self.media / "beach.mov"))
        plan = self.plan([{"kind": "video", "src": "beach.mov", "t0": 0, "t1": 3}])   # found by bin name in Premiere
        code, rep = self.check(plan)
        self.assertEqual((code, rep["requirements"][0]["status"]), (2, "violated"))
        plan = self.plan([{"kind": "video", "src": "B0001.mov", "t0": 0, "t1": 3}])   # unreadable, other name
        with self.assertRaises(native_build.BuildError) as e:
            native_build.director_intent_preflight(argparse.Namespace(project=str(self.root), plan=str(plan),
                                                                      media_root=None))
        self.assertIn("unverified", str(e.exception))

    def test_uppercase_digests_and_production_camera_sound_follow_the_model(self):
        from hashlib import sha256
        self.add("--kind", "exclusion", "--hard", "--text", "no beach", "--media", str(self.media / "beach.mov"))
        self.add("--kind", "sound", "--hard", "--text", "keep the camera sound")
        digest = sha256((self.media / "beach.mov").read_bytes()).hexdigest().upper()
        prod = {"width": 640, "height": 360, "rate": {"numerator": 30, "denominator": 1},
                "tracks": [{"id": "V1", "kind": "video"}],
                "media": [{"id": "b", "file": "media/beach.mov", "kind": "video", "sha256": digest}],
                "clips": [{"id": "c1", "track": "V1", "media": "b", "start_frame": 0, "duration_frames": 30}]}
        p = self.root / "editing" / "production.json"
        p.write_text(json.dumps(prod))
        code, out = run("check", "--project", str(self.root), "--production", str(p), "--sources", str(self.root), "--json")
        rep = json.loads(out[out.index("{"):])
        status = {r["id"]: r["status"] for r in rep["requirements"]}
        self.assertEqual(status, {"R1": "violated", "R2": "satisfied"})   # no flag: camera sound plays

    def test_music_alone_never_satisfies_a_camera_sound_requirement(self):
        self.add("--kind", "sound", "--hard", "--text", "keep the camera sound of the kids")
        song = self.root / "song.wav"
        song.write_bytes(b"riff" * 300)
        video = self.clip(self.media / "market.mov", 0, 4)
        code, rep = self.check(self.plan([video], [{"src": str(song), "t0": 0, "t1": 4}]))
        self.assertEqual((code, rep["requirements"][0]["status"]), (2, "violated"))
        linked = {"src": str(self.media / "market.mov"), "t0": 0, "t1": 4}   # the clip's own sound on an audio track
        code, rep = self.check(self.plan([video], [linked]))
        self.assertEqual((code, rep["requirements"][0]["status"]), (0, "satisfied"))

    def test_relative_motion_kit_sources_resolve_from_their_manifest(self):
        self.add("--kind", "exclusion", "--hard", "--text", "not the aunt photo", "--media", str(self.media / "aunt.jpg"))
        g = self.root / "graphics" / "album"
        g.mkdir(parents=True)
        (g / "album.mov").write_bytes(b"album" * 80)
        (g / "manifest.json").write_text(json.dumps({"movie": "album.mov", "assets": [{"role": "photo", "source": "../../media/aunt.jpg"}]}))
        code, rep = self.check(self.plan([self.clip(g / "album.mov", 0, 3)]))
        self.assertEqual((code, rep["requirements"][0]["status"]), (2, "violated"))

    def test_malformed_plans_and_ledger_items_are_reported_not_crashes(self):
        doc = splice.load_brief(self.root)
        doc.setdefault("requirements", {})["items"] = [{"id": "R9", "kind": "exclusion", "text": "hand-written",
                                                        "target": {"media": {"name": "beach.mov"}}}]
        splice.save_brief(self.root, doc)
        code, rep = self.check(self.plan([self.clip(self.media / "market.mov", 0, 4)]))
        r = rep["requirements"][0]
        self.assertEqual((r["strength"], r["status"]), ("hard", "unverified"))   # kept, conservative, never dropped
        bad = self.root / "editing" / "bad.json"
        bad.write_text(json.dumps({"video": [{"src": "x.mov"}]}))
        code, out = run("check", "--project", str(self.root), "--plan", str(bad))
        self.assertNotEqual(code, 0)
        self.assertIn("needs numeric t0 and t1", out)

    # -- second review round
    def test_a_package_substitution_cannot_hide_a_rejected_photo(self):
        import native_build
        self.add("--kind", "exclusion", "--hard", "--text", "not the aunt", "--media", str(self.media / "aunt.jpg"))
        plan = self.plan([self.clip(self.media / "aunt.jpg", 0, 3, kind="photo", id="v1")])
        card = self.root / "editing" / "packages" / "card01" / "aunt_card.png"
        card.parent.mkdir(parents=True)
        card.write_bytes(b"card" * 90)
        resolved = [dict(self.clip(card, 0, 3, kind="photo", id="v1"))]          # what load_plan placed instead
        with self.assertRaises(native_build.BuildError):
            native_build.director_intent_preflight(argparse.Namespace(project=str(self.root), plan=str(plan),
                                                                      media_root=None), resolved, [])

    def test_a_render_of_only_generated_assets_is_clean_lineage(self):
        self.add("--kind", "exclusion", "--hard", "--text", "no beach", "--media", str(self.media / "beach.mov"))
        g = self.root / "graphics" / "title_v01"
        g.mkdir(parents=True)
        (g / "title_v01.mov").write_bytes(b"title" * 70)
        (g / "manifest.json").write_text(json.dumps({"movie": "title_v01.mov", "movie_sha256": hashlib.sha256(b"title" * 70).hexdigest(),
                                             "assets": [{"role": "type", "source": "generated"}]}))
        code, rep = self.check(self.plan([self.clip(g / "title_v01.mov", 0, 3)]))
        self.assertEqual((code, rep["requirements"][0]["status"]), (0, "satisfied"))

    def test_a_generated_only_manifest_cannot_clear_a_sibling_render(self):
        self.add("--kind", "exclusion", "--hard", "--text", "no beach", "--media", str(self.media / "beach.mov"))
        g = self.root / "graphics" / "map"
        g.mkdir(parents=True)
        (g / "map.mov").write_bytes(b"map")
        stray = g / "untracked.mov"
        stray.write_bytes(b"composite")
        (g / "manifest.json").write_text(json.dumps({"movie": "map.mov", "movie_sha256": hashlib.sha256(b"map").hexdigest(),
                                             "assets": [{"source": "generated"}]}))
        plan = self.plan([self.clip(stray, 0, 3)])
        _, report = self.check(plan)
        self.assertEqual(report["requirements"][0]["status"], "unverified")
        import native_build
        args = argparse.Namespace(project=str(self.root), plan=str(plan), media_root=None)
        with self.assertRaisesRegex(native_build.BuildError, "no lineage record"):
            native_build.director_intent_preflight(args)

        import independent_build
        doc = {"width": 640, "height": 360, "rate": {"numerator": 30, "denominator": 1},
               "tracks": [{"id": "V1", "kind": "video"}],
               "media": [{"id": "derive", "file": str(stray.relative_to(self.root)), "kind": "video",
                          "sha256": hashlib.sha256(stray.read_bytes()).hexdigest()}],
               "clips": [{"id": "clip", "track": "V1", "media": "derive", "start_frame": 0,
                          "duration_frames": 30, "in_frame": 0}]}
        production = self.root / "editing" / "production.json"
        production.write_text(json.dumps(doc))
        refused, _ = independent_build.intent_refusals(production, self.root, self.root)
        self.assertIn("unverified", refused[0]["reason"])

    def test_a_motion_kit_source_relative_to_the_production_root(self):
        self.add("--kind", "exclusion", "--hard", "--text", "not the aunt", "--media", str(self.media / "aunt.jpg"))
        g = self.root / "graphics" / "album"
        g.mkdir(parents=True)
        (g / "album.mov").write_bytes(b"album" * 80)
        (g / "manifest.json").write_text(json.dumps({"movie": "album.mov", "assets": [{"role": "photo", "source": "media/aunt.jpg"}]}))
        code, rep = self.check(self.plan([self.clip(g / "album.mov", 0, 3)]))
        self.assertEqual((code, rep["requirements"][0]["status"]), (2, "violated"))

    def test_hand_edited_ledgers_are_kept_and_never_crash_a_write(self):
        doc = splice.load_brief(self.root)
        doc["requirements"] = [{"id": "R1", "kind": "humour", "text": "dry", "status": "Active"},
                               "never use the beach clip"]
        (self.root / "editing" / "brief.json").write_text(json.dumps(doc))
        rid = self.add("--kind", "tone", "--text", "warm")                       # used to crash in render_md
        self.assertEqual(rid, "R2")
        code, rep = self.check(self.plan([self.clip(self.media / "market.mov", 0, 4)]))
        status = {r["id"]: (r["strength"], r["status"]) for r in rep["requirements"]}
        self.assertEqual(status["R1"], ("hard", "unverified"))                    # "Active" still counts
        self.assertEqual(status["R?2"], ("hard", "unverified"))                   # a bare sentence is kept
        self.assertIn("never use the beach clip", (self.root / "editing" / "brief.md").read_text())

    def test_named_movie_carries_nested_lineage(self):
        self.add("--kind", "exclusion", "--hard", "--text", "no beach", "--media", str(self.media / "beach.mov"))
        root = self.root / "graphics"
        first, second = root / "first", root / "second"
        for folder in (first, second):
            folder.mkdir(parents=True)
        a, b = first / "inner.mov", second / "outer.mov"
        a.write_bytes(b"inner")
        b.write_bytes(b"outer")
        (first / "manifest.json").write_text(json.dumps({"movie": a.name, "assets": [],
            "footage": [{"source": str(self.media / "beach.mov"), "in": 0, "out": 1}]}))
        (second / "manifest.json").write_text(json.dumps({"movie": b.name, "assets": [{"source": str(a)}]}))
        code, report = self.check(self.plan([self.clip(b, 0, 3)]))
        self.assertEqual((code, report["requirements"][0]["status"]), (2, "violated"))

    def test_replaced_movie_cannot_satisfy_an_inclusion(self):
        source = self.media / "beach.mov"
        self.add("--kind", "inclusion", "--hard", "--text", "include the beach", "--media", str(source))
        g = self.root / "graphics" / "replacement"
        g.mkdir(parents=True)
        movie = g / "shot.mov"
        movie.write_bytes(b"replacement")
        (g / "manifest.json").write_text(json.dumps({"movie": movie.name, "movie_sha256": "0" * 64,
            "assets": [{"source": str(source), "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest()}]}))
        code, report = self.check(self.plan([self.clip(movie, 0, 3)]))
        self.assertEqual((code, report["requirements"][0]["status"]), (2, "violated"))

    def test_a_wrong_declared_digest_does_not_hide_the_file(self):
        self.add("--kind", "exclusion", "--hard", "--text", "no beach", "--media", str(self.media / "beach.mov"))
        code, rep = self.check(self.plan([self.clip(self.media / "beach.mov", 0, 3, source_sha256="0" * 64)]))
        self.assertEqual((code, rep["requirements"][0]["status"]), (2, "violated"))


if __name__ == "__main__":
    unittest.main()
