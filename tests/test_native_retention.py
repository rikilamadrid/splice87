#!/usr/bin/env python3
"""Tests for scripts/native_retention.py against the fake MCP server. No Premiere, no real data home, no lease.

    python3 tests/test_native_retention.py

Each regression below fails on a naive implementation (one that deletes by version number alone, without the
per-film/per-format policy, the identity checks, the protections, the journal, the lease re-check or the readback).
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import cleanup as C  # noqa: E402
import native_retention as NR  # noqa: E402
import premiere_client as prc  # noqa: E402
import production_roots  # noqa: E402
import retention as R  # noqa: E402
import storage_plan as SP  # noqa: E402
from fe_testkit import ModuleEnv, permissive_storage_policy  # noqa: E402

DELIVERY_V01 = {"kind": "film-editor/delivery-package", "master": "exports/Alpha v01.mp4",
                "exports": [{"file": "exports/Alpha v01.mp4"}], "premiere_project": "Sandbox.prproj",
                "creative_review": {"file": "editing/review-notes.md"}}
ENV = ModuleEnv(FILM_EDITOR_STORAGE_POLICY=None)
ENV.install(globals())
SCRIPT = SKILL / "scripts" / "native_retention.py"
FAKE = SKILL / "tests" / "fake_premiere_mcp.py"


class Identity(unittest.TestCase):
    def test_names_parse_to_film_format_version(self):
        for name, film, fmt, ver in (("Alpha v03", "alpha", "unlabelled", 3), ("Alpha v03 16x9", "alpha", "16x9", 3),
                                     ("Alpha 9x16 v03", "alpha", "9x16", 3), ("Alpha 1080x1920 v3", "alpha", "9x16", 3),
                                     ("Alpha 1920x1080 v03", "alpha", "16x9", 3), ("Nobody Home 4:5 v10", "nobody home", "4x5", 10)):
            i = NR.parse_identity(name)
            self.assertEqual((i["kind"], i["film"], i["format"], i["version"]), ("version", film, fmt, ver), name)

    def test_unparseable_names_are_flagged_not_guessed(self):
        for name in ("Alpha rough cut", "v03", "Alpha v02 v03", "Alpha 16x9 9x16 v03"):
            self.assertEqual(NR.parse_identity(name)["kind"], "unparseable", name)

    def test_connector_checkpoint_copies_are_recognised(self):
        i = NR.parse_identity("Alpha v03 · before apply_effect 10:11:12")
        self.assertEqual((i["kind"], i["base"], i["format"]), ("checkpoint-copy", "Alpha v03", "unlabelled"))

    def test_film_keys_match_at_word_boundaries(self):
        self.assertEqual(NR.match_film_key("Alpha v01", ["Alpha", "Beta"])[0], "Alpha")
        self.assertIsNone(NR.match_film_key("Alphabet v01", ["Alpha"])[0])
        self.assertEqual(NR.match_film_key("Alpha Beta v01", ["Alpha", "Alpha Beta"])[0], "Alpha Beta")
        self.assertIsNone(NR.match_film_key("Gamma v01", ["Alpha", "*"])[0])      # "*" answers only when it is the one key
        self.assertEqual(NR.match_film_key("Gamma v01", ["*"])[0], "*")


class Fake(unittest.TestCase):
    """A production folder, a seeded fake project and the CLI run as the user would, with real exit codes."""
    NAME = "Film"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-nr-")).resolve()
        home = self.tmp / "home"
        home.mkdir()
        (home / "connector.json").write_text(json.dumps({"node": sys.executable, "server": str(FAKE)}))
        self.project = self.tmp / self.NAME
        (self.project / ".claude").mkdir(parents=True)
        (self.project / "CLAUDE.md").write_text("# test\n")
        shutil.copy(SKILL / "assets" / "harness" / "claude-settings.json", self.project / ".claude" / "settings.json")
        self.media = self.tmp / "media"
        self.media.mkdir()
        self.clip = self.media / "A001.mov"
        self.clip.write_bytes(b"clip")
        self.state, self.log = self.tmp / "fake.json", self.tmp / "requests.jsonl"
        self.prproj = self.project / "Sandbox.prproj"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("FAKE_", "FILM_EDITOR_CONNECTOR_"))}
        self.env.update(FILM_EDITOR_HOME=str(home), FAKE_LOG=str(self.log), FAKE_STATE=str(self.state),
                        FAKE_PROJECT_PATH=str(self.prproj), FILM_EDITOR_STORAGE_POLICY=permissive_storage_policy())
        self.seqs = []

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- the fixture
    def seed(self, specs, active=None):
        """specs: names, or (name, media list, nests list). Ids are s0, s1... in order. Writes the fake's state and saves
        its project file (the saved file is what the retention plan reads)."""
        self.seqs = []
        for i, spec in enumerate(specs):
            name, media, nests = (spec, None, []) if isinstance(spec, str) else (*spec, *([[]] * (3 - len(spec))))[:3]
            fmt = NR.parse_identity(name)["format"]
            width, height = (int(value) * 120 for value in fmt.split("x")) if fmt != "unlabelled" else (1920, 1080)
            self.seqs.append(dict(id=f"s{i}", name=name, videoTracks=3, audioTracks=4, clips=[], width=width, height=height,
                                  media=[str(self.clip)] if media is None else [str(m) for m in media], nests=nests))
        self.state.write_text(json.dumps(dict(locked=[], bins=[], volumes={}, media={}, sequences=self.seqs, active=active)))
        self.fake_call("save_project")
        doc = json.loads(self.state.read_text())
        doc["mutations"] = 0                                   # the fixture's own save is not part of the run under test
        self.state.write_text(json.dumps(doc))
        if self.log.exists():
            self.log.unlink()
        old = time.time() - 60
        os.utime(self.prproj, (old, old))                      # the next save must visibly rewrite it

    def fake_call(self, tool, **args):
        lines = [dict(jsonrpc="2.0", id=1, method="initialize", params={}),
                 dict(jsonrpc="2.0", id=2, method="tools/call", params=dict(name=tool, arguments=args))]
        subprocess.run([sys.executable, str(FAKE)], input="\n".join(json.dumps(x) for x in lines) + "\n", text=True,
                       capture_output=True, env=self.env, timeout=60, check=True)

    def versions(self, films, **retention):
        """films: {key: {"validated": [n...], other film fields}}: each validated version gets a real master and sha256."""
        doc = {"schema": 1, "kind": "film-editor/versions", "films": {}}
        for key, spec in films.items():
            spec = dict(spec)
            recs = {}
            bind_editions = spec.pop("bind_editions", False)
            for n in spec.pop("validated", []):
                master = self.project / "exports" / f"{key} v{n:02d}.mp4".replace("*", "x")
                master.parent.mkdir(parents=True, exist_ok=True)
                master.write_bytes(f"{key}{n}".encode())
                recs[f"v{n:02d}"] = {"validated": {"at": "2026-01-01T00:00:00", "by": "test", "master": str(master),
                                                    "sha256": hashlib.sha256(master.read_bytes()).hexdigest()},
                                     "artifacts": [str(master)]}
                if bind_editions:
                    rec = recs[f"v{n:02d}"]
                    rec["native_editions"] = {}
                    for seq in self.seqs:
                        ident = NR.parse_identity(seq["name"])
                        if ident["version"] == n and ident["film"] == NR.words(key) and ident["kind"] == "version":
                            rec["native_editions"][NR.native_format(seq)] = {
                                **rec["validated"], "sequence_id": seq["id"], "name": seq["name"], "project": "Sandbox.prproj"}
            doc["films"][key] = dict(spec, versions=recs)
        if retention:
            doc["retention"] = retention
        path = self.project / ".film-editor" / "versions.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc))

    # ---- the run
    def cli(self, cmd, *extra, env=None, lease_file=None):
        run = [sys.executable, str(SCRIPT), cmd, "--project", str(self.project), "--expect-project", "Sandbox.prproj",
               "--assume-lease", *([str(lease_file)] if lease_file else []), "--timeout", "20", "--json", *extra]
        p = subprocess.run(run, capture_output=True, text=True, env={**self.env, **(env or {})}, timeout=120)
        try:
            rep = json.loads(p.stdout)
        except ValueError:
            rep = None
        return p.returncode, rep, p.stderr

    def calls(self, tool):
        msgs = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return [m["params"].get("arguments") or {} for m in msgs if m.get("method") == "tools/call" and m["params"]["name"] == tool]

    def deleted(self):
        return [self.name_of(a["sequenceId"]) for a in self.calls(NR.GUARDED_DELETE)]

    def name_of(self, sid):
        return next(s["name"] for s in self.seqs if s["id"] == sid)

    def remaining(self):
        return sorted(q["name"] for q in json.loads(self.state.read_text())["sequences"])

    def kept(self, rep):
        return {k["name"]: k["reason"] for k in rep["keep"]}


class Policy(Fake):
    def test_legacy_connector_reports_candidates_and_refuses_apply_before_save(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 4)])
        self.versions({"Alpha": {"validated": [1, 2, 3]}})
        legacy = {"FAKE_LEGACY_DELETE_ONLY": "1"}
        rc, planned, err = self.cli("plan", env=legacy)
        self.assertEqual(rc, 0, err)
        self.assertEqual([r["name"] for r in planned["remove"]], ["Alpha v01"])
        rc, applied, err = self.cli("apply", env=legacy)
        self.assertEqual(rc, 2, err)
        self.assertIn("report-only", applied["error"])
        self.assertEqual(applied["remove"], planned["remove"])
        self.assertEqual((self.calls("save_project"), self.calls("delete_sequence"), self.calls(NR.GUARDED_DELETE)),
                         ([], [], []))

    def test_legacy_and_guarded_project_denials_refuse_before_checkpoint_save(self):
        names = [f"Alpha v0{n}" for n in range(1, 4)]
        self.seed(names)
        self.versions({"Alpha": {"validated": [1, 2, 3]}})
        for rule in ("delete_sequence", NR.GUARDED_DELETE, "delete_*"):
            with self.subTest(rule=rule):
                settings = {"permissions": {"deny": [f"mcp__premiere-connector__{rule}"]}}
                (self.project / ".claude" / "settings.json").write_text(json.dumps(settings))
                rc, rep, err = self.cli("apply")
                self.assertEqual(rc, 2, err)
                self.assertIn("deny sequence deletion", rep["error"])
                self.assertEqual(self.remaining(), names)
                self.assertEqual((self.calls("save_project"), self.calls("delete_sequence"), self.calls(NR.GUARDED_DELETE)),
                                 ([], [], []))

    def test_candidate_activated_inside_guarded_request_survives(self):
        names = [f"Alpha v0{n}" for n in range(1, 4)]
        self.seed(names, active=names[-1])
        self.versions({"Alpha": {"validated": [1, 2, 3]}})
        rc, rep, err = self.cli("apply", env={"FAKE_ACTIVATE_AT_DELETE": names[0]})
        self.assertNotEqual(rc, 0, err)
        self.assertIn("active sequence", rep["error"])
        self.assertEqual(self.remaining(), names)
        self.assertEqual(self.calls(NR.GUARDED_DELETE), [
            {"projectPath": str(self.prproj), "sequenceId": "s0", "sequenceName": names[0]}])
        self.assertEqual(self.calls("delete_sequence"), [])

    def test_multi_film_only_each_films_own_superseded_go(self):
        # Alpha has validated v01-v04 (current v04, rollback v03); Beta only v01-v03 (v04 is in flight)
        self.seed([f"{f} v0{n}" for f in ("Alpha", "Beta") for n in range(1, 5)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4]}, "Beta": {"validated": [1, 2, 3]}})
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(self.deleted()), ["Alpha v01", "Alpha v02", "Beta v01"])
        self.assertEqual(self.remaining(), ["Alpha v03", "Alpha v04", "Beta v02", "Beta v03", "Beta v04"])
        self.assertTrue(rep["readback"]["ok"])

    def test_repeated_version_numbers_across_formats_are_separate_editions(self):
        self.seed([f"Alpha v0{n} 16x9" for n in (1, 2, 3, 4)] + [f"Alpha v0{n} 9x16" for n in (1, 2, 3)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4], "bind_editions": True}})
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        # 16x9 keeps v04 + v03. 9x16's newest is v03: it keeps v03 + v02 even though the film-wide authority calls v02 superseded
        self.assertEqual(sorted(self.deleted()), ["Alpha v01 16x9", "Alpha v01 9x16", "Alpha v02 16x9"])
        self.assertIn("Alpha v02 9x16", self.remaining())
        self.assertIn("latest plus rollback per format", self.kept(rep)["Alpha v02 9x16"])

    def test_landscape_masters_do_not_prove_a_portrait_rollback(self):
        self.seed([f"Alpha {ratio} v0{n}" for ratio in ("16x9", "9x16") for n in range(1, 5)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4]}})
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.deleted(), [])
        self.assertIn("insufficient verified versions", self.kept(rep)["Alpha 9x16 v01"])

    def test_checkpoint_copies_follow_only_their_removed_base(self):
        cp = " · before apply_effect 10:00:00"
        self.seed(["Alpha v01", "Alpha v01" + cp, "Alpha v02", "Alpha v03", "Alpha v03" + cp, "Alpha v04", "Alpha v09" + cp])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4]}})
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(self.deleted()), ["Alpha v01", "Alpha v01" + cp, "Alpha v02"])
        self.assertIn("Alpha v03" + cp, self.remaining())
        self.assertIn("Alpha v09" + cp, self.remaining())          # its base is not a sequence of the project: kept

    def test_unrelated_sequences_are_untouched(self):
        unrelated = ["Interview selects v01", "B-roll v02", "Titles test", "Gamma v01"]
        self.seed(["Alpha v01", "Alpha v02", "Alpha v03", "Alpha v04"] + unrelated)
        self.versions({"Alpha": {"validated": [1, 2, 3, 4]}})
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(self.deleted()), ["Alpha v01", "Alpha v02"])
        for name in unrelated:
            self.assertIn(name, self.remaining())

    def test_a_shared_film_word_does_not_establish_ownership(self):
        names = [f"Alpha Interview v0{n}" for n in range(1, 5)]
        self.seed([f"Alpha v0{n}" for n in range(1, 5)] + names)
        self.versions({"Alpha": {"validated": [1, 2, 3, 4]}})
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.deleted(), ["Alpha v01", "Alpha v02"])
        self.assertTrue(set(names).issubset(self.remaining()))

    def test_unvalidated_edits_cannot_displace_a_verified_edition_rollback(self):
        self.seed([f"Alpha 16x9 v0{n}" for n in range(1, 6)] + [f"Alpha 9x16 v0{n}" for n in (1, 2, 6, 7)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5], "bind_editions": True}})
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertTrue({"Alpha 9x16 v01", "Alpha 9x16 v02"}.issubset(self.remaining()))
        self.assertEqual(self.deleted(), [f"Alpha 16x9 v0{n}" for n in (1, 2, 3)])

    def test_catch_all_film_needs_ownership_evidence(self):
        # one "*" record: only the production's own sequences (named like the production) may go, never "Interview selects v01"
        self.seed(["Film v01", "Film v02", "Film v03", "Film v04"] + [f"Interview selects v0{n}" for n in range(1, 5)])
        self.versions({"*": {"validated": [1, 2, 3, 4]}})
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(self.deleted()), ["Film v01", "Film v02"])
        self.assertIn("no ownership evidence", self.kept(rep)["Interview selects v01"])

    def test_approved_delivered_and_reviewed_versions_are_kept(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 7)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5, 6], "approved": "v02"}})
        ex = self.project / "exports"
        (self.project / "editing").mkdir()
        (self.project / "editing" / "review-notes.md").write_text("The director signed off the opening study in Alpha v03.\n")
        (ex / "delivery.json").write_text(json.dumps(DELIVERY_V01))
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.deleted(), ["Alpha v04"])            # v01 delivered, v02 approved, v03 named by the review notes
        self.assertEqual(self.remaining(), ["Alpha v01", "Alpha v02", "Alpha v03", "Alpha v05", "Alpha v06"])

    def test_named_approved_and_pinned_sequences_are_kept(self):
        self.seed(["Alpha v01", "Alpha v02 APPROVED", "Alpha v03", "Alpha v04", "Alpha v05"])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5], "protect_sequences": ["Alpha v03"]}})
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.deleted(), ["Alpha v01"])

    def test_the_active_sequence_is_kept(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 6)], active="Alpha v02")
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        rc, rep, err = self.cli("apply", "--protect", "Alpha v03")
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(self.deleted()), ["Alpha v01"])
        self.assertIn("active or explicitly protected", self.kept(rep)["Alpha v02"])
        self.assertIn("active or explicitly protected", self.kept(rep)["Alpha v03"])

    def test_a_sequence_that_became_active_is_not_removed(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        # after the 2nd mutation (the first deletion) the director clicks another sequence tab
        rc, rep, err = self.cli("apply", env={"FAKE_SWITCH_AT": "2"})
        self.assertEqual(rc, 6, err)
        self.assertEqual(self.deleted(), ["Alpha v01"])
        self.assertFalse(rep["readback"]["ok"])


class DirectorAuthorization(Fake):
    """Incomplete builds that never produced a verified master can never be a rollback; the rollback rule keeps them
    forever. A director's `remove-sequences` authorization (lifecycle.py authorize) releases exactly those names."""

    def authorize(self, names):
        cmd = [sys.executable, str(SKILL / "scripts" / "lifecycle.py"), "authorize", "--project", str(self.project),
               "--operation", "remove-sequences", "--approved-by", "director", "--basis", "I authorize removal.",
               "--by", "test"] + [x for n in names for x in ("--subject", n)]
        p = subprocess.run(cmd, capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def auths(self):
        return json.loads((self.project / ".film-editor" / "lifecycle.json").read_text())["authorizations"]

    def test_without_an_authorization_failed_builds_are_kept(self):
        self.seed([f"Film v0{n}" for n in range(1, 9)])
        self.versions({"*": {"validated": [8]}})
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.deleted(), [])
        self.assertIn("insufficient verified versions", self.kept(rep)["Film v03"])

    def test_authorized_failed_builds_are_removed_and_the_authorization_consumed(self):
        self.seed([f"Film v0{n}" for n in range(1, 9)], active="s7")
        self.versions({"*": {"validated": [8]}})
        names = [f"Film v0{n}" for n in range(1, 8)]
        self.authorize(names)
        rc, rep, err = self.cli("plan")
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(r["name"] for r in rep["remove"]), names)
        self.assertTrue(all(r["authorization"] == self.auths()[0]["id"] for r in rep["remove"]))
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(self.deleted()), names)
        self.assertEqual(self.remaining(), ["Film v08"])
        self.assertEqual(self.auths()[0]["status"], "consumed")
        self.assertEqual(rep["authorizations_consumed"], [self.auths()[0]["id"]])

    def test_an_authorization_never_releases_other_protections(self):
        self.seed(["Film v01", "Film v02", "Film v03", ("Film v04", None, ["Film v02"]), "Film v05"], active="s3")
        self.versions({"*": {"validated": [4]}})
        self.authorize(["Film v01", "Film v02", "Film v05"])      # v02 is nested in v04; v05 is newer than v04
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.deleted(), ["Film v01"])            # v03 was not named: the rollback rule keeps it
        kept = self.kept(rep)
        self.assertIn("nested in a kept sequence", kept["Film v02"])
        self.assertIn("insufficient verified versions", kept["Film v05"])
        self.assertIn("insufficient verified versions", kept["Film v03"])
        self.assertEqual(self.auths()[0]["status"], "consumed")   # used once: a rebuilt v05 never inherits it

    def test_an_authorization_none_of_whose_sequences_qualified_is_still_used_up(self):
        self.seed(["Film v01", "Film v02", "Film v03"], active="s1")
        self.versions({"*": {"validated": [1]}})
        self.authorize(["Film v03"])                              # newer than the newest verified: never eligible
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.deleted(), [])
        self.assertEqual(self.auths()[0]["status"], "consumed")   # a later rebuilt v03 is not what the director saw

    def test_an_authorization_never_releases_a_verified_or_unverified_version(self):
        self.seed([f"Film v0{n}" for n in range(1, 9)], active="s8")
        self.versions({"*": {"validated": [6, 7, 8]}})
        self.authorize(["Film v06", "Film v01"])                  # v06 is a verified rollback-capable version
        rc, rep, err = self.cli("plan")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("Film v06", [r["name"] for r in rep["remove"]])


class Dependencies(Fake):
    def test_shared_and_nested_sequences_used_by_kept_ones_are_kept(self):
        gone = self.media / "missing.mov"                           # never created: offline
        self.seed([("Alpha v01", [self.clip], []), ("Alpha v02", [self.clip], ["Alpha v01"]),
                   ("Alpha v03", [gone], []), ("Alpha v04", [self.clip], []), ("Alpha v05", [self.clip], []),
                   ("Alpha v06", [self.clip], ["Alpha v02"])])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5, 6]}})
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        # v06 nests v02, v02 nests v01 (transitively kept); v03 alone references offline media; only v04 is free to go
        self.assertEqual(self.deleted(), ["Alpha v04"])
        self.assertIn("nested in a kept sequence", self.kept(rep)["Alpha v02"])
        self.assertIn("nested in a kept sequence", self.kept(rep)["Alpha v01"])
        self.assertIn("offline media", self.kept(rep)["Alpha v03"])

    def test_a_protected_checkpoint_keeps_the_sequence_it_depends_on(self):
        checkpoint = "Alpha v03 · before apply_effect 10:00:00"
        self.seed(["Alpha v01", "Alpha v02", "Alpha v03", "Alpha v04", "Alpha v05",
                   (checkpoint, [self.clip], ["Alpha v01"])])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        rc, rep, err = self.cli("apply", "--protect", checkpoint)
        self.assertEqual(rc, 0, err)
        self.assertIn("nested in a kept sequence", self.kept(rep)["Alpha v01"])
        self.assertIn(checkpoint, self.remaining())

    def test_bounded_pass_removes_a_parent_before_its_nested_child(self):
        self.seed(["Alpha v01", ("Alpha v02", [self.clip], ["Alpha v01"]), "Alpha v03", "Alpha v04"])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4]}})
        rc, rep, err = self.cli("apply", "--max-ops", "1")
        self.assertEqual(rc, 8, err)
        self.assertEqual(self.deleted(), ["Alpha v02"])
        self.assertTrue(rep["readback"]["ok"])
        self.assertIn("Alpha v01", self.remaining())

    def test_a_sequence_missing_from_the_saved_project_has_unknown_dependencies(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        for n in (1, 2, 3):                                           # in Premiere, not in the saved file
            self.fake_call("create_sequence", name=f"Alpha v0{n} 16x9")
        rc, rep, err = self.cli("plan")
        self.assertEqual(rc, 0, err)
        self.assertEqual(rep["remove"], [])
        self.assertIn("ambiguous", self.kept(rep)["Alpha v01 16x9"])

    def test_an_unreadable_saved_project_removes_nothing(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        self.prproj.write_bytes(b"not a project")
        rc, rep, err = self.cli("plan")
        self.assertEqual((rc, rep["remove"]), (0, []))
        self.assertTrue(any("cannot be read" in b for b in rep["blockers"]))


class Identity2(Fake):
    def test_ambiguous_and_unparseable_names_are_kept_and_reported(self):
        self.seed(["Alpha v01", "Alpha v02", "Alpha v02", "Alpha rough cut", "Alpha v03 v04", "Alpha v05",
                   "Alpha v06 16x9", "Alpha 16x9 v06", "Alpha v07", "Alpha v08"])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5, 6, 7, 8, 9]}})
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        kept = self.kept(rep)
        self.assertEqual(self.deleted(), ["Alpha v01", "Alpha v05"])  # the only unambiguous superseded ones
        self.assertIn("ambiguous: 2 sequences are named", kept["Alpha v02"])
        self.assertIn("unparseable", kept["Alpha rough cut"])
        self.assertIn("unparseable", kept["Alpha v03 v04"])
        self.assertIn("ambiguous", kept["Alpha v06 16x9"])
        self.assertIn("ambiguous", kept["Alpha 16x9 v06"])
        self.assertEqual(sorted(k["name"] for k in rep["keep"] if k["ambiguous"]).count("Alpha v02"), 2)

    def test_connector_name_id_collision_refuses_before_mutation(self):
        self.seed(["s1", "Alpha v01", "Alpha v02", "Alpha v03"])
        self.versions({"Alpha": {"validated": [1, 2, 3]}})
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 2, err)
        self.assertIn("collides", rep["error"])
        self.assertEqual(self.calls(NR.GUARDED_DELETE), [])

    def test_a_sequence_the_authority_does_not_know_is_kept(self):
        self.seed(["Alpha v01", "Alpha v02", "Alpha v03", "Alpha v10"])
        self.versions({"Alpha": {"validated": [2, 3]}})
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.deleted(), [])                                      # v01 and v10 are not in versions.json
        self.assertIn("not recorded in versions.json", self.kept(rep)["Alpha v01"])
        self.assertIn("not recorded in versions.json", self.kept(rep)["Alpha v10"])


class Interrupted(Fake):
    def build_journal(self, name, records):
        path = self.project / ".film-editor" / "builds" / (name.replace(" ", " ") + ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in records))

    def test_the_checkpoint_of_an_interrupted_build_is_protected(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 7)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5, 6]}})
        # v03: a step was journaled and never confirmed; v02: an update cloned it into the in-flight v03... and v04's build
        # stopped (halt) after its last finished state
        self.build_journal("Alpha v03", [{"ev": "start", "name": "Alpha v03"},
                                         {"ev": "intent", "key": "a:1", "name": "Alpha v03"}])
        self.build_journal("Alpha v04", [{"ev": "start"}, {"ev": "state", "name": "Alpha v04"}, {"ev": "halt", "code": 4}])
        self.build_journal("Alpha v05", [{"ev": "update", "source": "Alpha v02", "target": "Alpha v05"}])
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(self.deleted()), ["Alpha v01"])
        self.assertIn("interrupted build", self.kept(rep)["Alpha v03"])
        self.assertIn("interrupted build", self.kept(rep)["Alpha v04"])
        self.assertIn("interrupted build", self.kept(rep)["Alpha v02"])      # the source an in-flight update cloned from

    def test_a_finished_build_journal_does_not_protect(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        self.build_journal("Alpha v01", [{"ev": "start"}, {"ev": "intent", "key": "a:1"}, {"ev": "done", "key": "a:1"},
                                         {"ev": "state", "name": "Alpha v01"}])
        rc, rep, err = self.cli("apply")
        self.assertEqual((rc, sorted(self.deleted())), (0, ["Alpha v01", "Alpha v02", "Alpha v03"]))

    def test_appledouble_companions_of_build_journals_are_not_journals(self):
        # exFAT, FAT and network volumes: macOS writes `._<name>.jsonl` beside each journal (native acceptance,
        # 2026-12-11: every sequence was kept as an interrupted build because the companion is not UTF-8)
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        self.build_journal("Alpha v01", [{"ev": "start"}, {"ev": "state", "name": "Alpha v01"}])
        builds = self.project / ".film-editor" / "builds"
        (builds / "._Alpha v01.jsonl").write_bytes(b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X        " + b"\xb0" * 64)
        rc, rep, err = self.cli("apply")
        self.assertEqual((rc, sorted(self.deleted())), (0, ["Alpha v01", "Alpha v02", "Alpha v03"]), err)

    def test_an_unreadable_dot_underscore_journal_that_is_not_appledouble_still_keeps_everything(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        builds = self.project / ".film-editor" / "builds"
        builds.mkdir(parents=True, exist_ok=True)
        (builds / "._Alpha v01.jsonl").write_bytes(b"\xff\xfe not a journal")
        rc, rep, err = self.cli("apply")
        self.assertEqual((rc, self.deleted()), (0, []), err)
        self.assertIn("cannot be read", self.kept(rep)["Alpha v01"])

    def test_a_deletion_that_timed_out_is_reconciled_not_repeated(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        # mutation 1 is the save, 2 the first deletion: applied by Premiere, never answered
        rc, rep, err = self.cli("apply", "--timeout", "3", env={"FAKE_HANG_AT": "2"})
        self.assertEqual(rc, 4, err)
        self.assertEqual((rep["exit"], rep["removed"]), (4, []))
        self.assertEqual(self.remaining(), ["Alpha v02", "Alpha v03", "Alpha v04", "Alpha v05"])
        journal = [json.loads(line) for line in (self.project / ".film-editor" / "retention" / "native.jsonl").read_text().splitlines()]
        self.assertEqual([r["ev"] for r in journal if r.get("key") == "rm:s0"], ["intent"])       # an intent with no done
        before = len(self.deleted())
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(rep["interrupted_intents"], ["rm:s0"])
        self.assertEqual(self.deleted()[before:], ["Alpha v02", "Alpha v03"])
        self.assertNotIn("Alpha v01", self.deleted()[before:])                   # not deleted a second time
        self.assertEqual(self.remaining(), ["Alpha v04", "Alpha v05"])
        journal = [json.loads(line) for line in (self.project / ".film-editor" / "retention" / "native.jsonl").read_text().splitlines()]
        self.assertEqual([r["ev"] for r in journal if r.get("key") == "rm:s0"], ["intent", "done"])
        rc, rep, err = self.cli("apply")                                          # a third run: nothing left, nothing sent
        n = len(self.deleted())
        self.assertEqual((rc, rep["remove"], len(self.deleted())), (0, [], n))

    def test_an_open_intent_for_a_sequence_now_protected_is_abandoned_not_deleted(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        rc, rep, err = self.cli("apply", env={"FAKE_DELETE_FAIL": "Alpha v01"})
        self.assertEqual(rc, 2, err)
        path = self.project / ".film-editor" / "retention" / "native.jsonl"
        attempted = len(self.deleted())
        rc, rep, err = self.cli("apply", "--protect", "Alpha v01")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("Alpha v01", self.deleted()[attempted:])
        self.assertIn("Alpha v01", self.remaining())
        self.assertIn("abandoned", path.read_text())

    def test_collateral_loss_is_not_saved_by_recovery(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 6)] + ["Unrelated"])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        rc, rep, err = self.cli("apply", env={"FAKE_DELETE_COLLATERAL": "Alpha v01=Unrelated"})
        self.assertEqual(rc, 6, err)
        before = self.prproj.read_bytes()
        saves = len(self.calls("save_project"))
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 6, err)
        self.assertEqual(len(self.calls("save_project")), saves)
        self.assertEqual(self.prproj.read_bytes(), before)

    def test_update_journal_protects_source_even_before_target_exists(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        self.build_journal("Alpha v06", [{"ev": "update", "source": "Alpha v01", "sourceId": "s0", "target": "Alpha v06"}])
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertIn("interrupted build", self.kept(rep)["Alpha v01"])
        self.assertIn("Alpha v01", self.remaining())

    def test_max_ops_pauses_with_exit_8_and_resumes(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 8)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5, 6, 7]}})
        rc, rep, err = self.cli("apply", "--max-ops", "2")
        self.assertEqual(rc, 8, err)
        self.assertEqual(len(self.deleted()), 2)
        self.assertTrue(rep["readback"]["ok"])                                    # saved and proven at the pause
        rc, rep, err = self.cli("apply", "--max-ops", "2")
        self.assertEqual((rc, len(self.deleted())), (8, 4))
        rc, rep, err = self.cli("apply", "--max-ops", "2")
        self.assertEqual((rc, len(self.deleted())), (0, 5))
        self.assertEqual(self.remaining(), ["Alpha v06", "Alpha v07"])


class TemporaryBuildSequences(Fake):
    """#67: temporary build sequences are removed strictly by build-journal ownership, only with their own removed build
    sequence; a user's or another build's sequence is never one. Fake connector only."""
    CP = " · before surgical update"

    def build_journal(self, name, records):
        path = self.project / ".film-editor" / "builds" / f"{name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in records))

    def owned(self, owner, owner_id, *temps, finished=True):
        """A build journal at rest for OWNER that recorded TEMPS [(id, name)] as its temporary sequences."""
        records = [{"ev": "start", "name": owner}]
        records += [{"ev": "temp-sequence", "key": "u:checkpoint", "id": sid, "name": name, "of": owner_id,
                     "ofName": owner} for sid, name in temps]
        if finished:
            records.append({"ev": "state", "name": owner, "sequenceId": owner_id, "saved": True, "readback_problems": 0})
        else:
            records.append({"ev": "intent", "key": "v:1"})
        self.build_journal(owner, records)

    def seed_alpha(self, *extra):
        self.seed([f"Alpha v0{n}" for n in range(1, 5)] + list(extra))          # s0..s3, then s4...
        self.versions({"Alpha": {"validated": [1, 2, 3, 4]}})

    def test_a_recorded_temporary_goes_only_with_its_removed_build_sequence_and_before_it(self):
        self.seed_alpha("Alpha scratch 7f3a", "Alpha v03" + self.CP, "Scratch notes")
        self.owned("Alpha v01", "s0", ("s4", "Alpha scratch 7f3a"))
        self.owned("Alpha v03", "s2", ("s5", "Alpha v03" + self.CP))
        rc, planned, err = self.cli("plan")
        self.assertEqual(rc, 0, err)
        rows = {r["name"]: r for r in planned["remove"]}
        self.assertEqual(rows["Alpha scratch 7f3a"]["kind"], "temporary")
        self.assertEqual(rows["Alpha scratch 7f3a"]["temporary_of"]["id"], "s0")
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.deleted(), ["Alpha scratch 7f3a", "Alpha v01", "Alpha v02"],
                         "the temporary goes first, then its build sequence")
        self.assertIn("kept build sequence", self.kept(rep)["Alpha v03" + self.CP])
        self.assertIn("Scratch notes", self.remaining(), "an unrecorded sequence is the director's")
        self.assertTrue(rep["readback"]["ok"])

    def test_sequences_a_journal_cannot_prove_it_owns_are_kept(self):
        self.seed_alpha("Alpha scratch a", "Alpha scratch b", "Alpha scratch c", "Alpha scratch d", "Alpha scratch e")
        # s4: recorded under another name; s5: claimed by two journals; s6: its journal is in flight;
        # s7: recorded in a journal that is not its build sequence's; s8: recorded as temporary of a kept sequence
        self.owned("Alpha v01", "s0", ("s4", "Alpha scratch renamed"), ("s5", "Alpha scratch b"))
        self.owned("Alpha v02", "s1", ("s5", "Alpha scratch b"))
        self.owned("Alpha v03", "s2", ("s6", "Alpha scratch c"), finished=False)
        self.build_journal("Alpha v04", [{"ev": "temp-sequence", "id": "s7", "name": "Alpha scratch d", "of": "s0",
                                          "ofName": "Alpha v01"},
                                         {"ev": "temp-sequence", "id": "s8", "name": "Alpha scratch e", "of": "s3",
                                          "ofName": "Alpha v04"},
                                         {"ev": "state", "name": "Alpha v04", "sequenceId": "s3", "saved": True}])
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        kept = self.kept(rep)
        self.assertIn("name changed", kept["Alpha scratch a"])
        self.assertIn("claimed by 2 build journals", kept["Alpha scratch b"])
        self.assertIn("not at rest", kept["Alpha scratch c"])
        self.assertIn("finished a different build sequence", kept["Alpha scratch d"])
        self.assertIn("kept build sequence", kept["Alpha scratch e"])
        self.assertFalse(any(n.startswith("Alpha scratch") for n in self.deleted()))

    def test_a_journal_never_makes_a_version_or_another_builds_sequence_temporary(self):
        self.seed_alpha()
        self.owned("Alpha v03", "s2", ("s0", "Alpha v01"))
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertIn("ambiguous", self.kept(rep)["Alpha v01"])
        self.assertNotIn("Alpha v01", self.deleted())
        self.owned("Alpha v01", "s0")
        claims = NR.temporary_claims(self.project, [dict(id="s0", name="Alpha v01"), dict(id="s2", name="Alpha v03")])
        self.assertIn("a build's own sequence", claims["s0"]["problem"])

    def test_without_the_atomic_inactive_sequence_guard_temporaries_are_only_reported(self):
        self.seed_alpha("Alpha scratch 7f3a")
        self.owned("Alpha v01", "s0", ("s4", "Alpha scratch 7f3a"))
        legacy = {"FAKE_LEGACY_DELETE_ONLY": "1"}
        rc, planned, err = self.cli("plan", env=legacy)
        self.assertEqual(rc, 0, err)
        self.assertIn("Alpha scratch 7f3a", [r["name"] for r in planned["remove"]])
        before = self.prproj.read_bytes()
        rc, applied, err = self.cli("apply", env=legacy)
        self.assertEqual(rc, 2, err)
        self.assertIn(f"lacks {NR.GUARDED_DELETE}", applied["error"])
        self.assertIn("report-only", applied["error"])
        self.assertEqual(applied["remove"], planned["remove"])
        self.assertEqual((self.calls("save_project"), self.calls("delete_sequence"), self.calls(NR.GUARDED_DELETE)),
                         ([], [], []))
        self.assertIn("Alpha scratch 7f3a", self.remaining())
        self.assertEqual(self.prproj.read_bytes(), before)


class Stops(Fake):
    def setUp(self):
        super().setUp()
        self.seed([f"Alpha v0{n}" for n in range(1, 7)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5, 6]}})

    def test_lease_lost_mid_run_stops_with_exit_7_and_nothing_more_is_sent(self):
        lease = self.tmp / "lease.txt"
        # mutation 1 = the save, 2 = first deletion, 3 = second deletion; after the 3rd the fake says the lease is lost
        rc, rep, err = self.cli("apply", lease_file=lease, env={"FAKE_LEASE_FILE": str(lease), "FAKE_LEASE_LOSE_AFTER": "3"})
        self.assertEqual(rc, 7, err)
        self.assertEqual(self.deleted(), ["Alpha v01", "Alpha v02"])
        self.assertEqual(len(self.calls("save_project")), 1)                      # no save, no readback after the loss
        self.assertTrue(Path(rep["backup"]).is_file())                           # the rollback coverage stays
        self.assertIn("lease was lost", rep["error"])
        journal = (self.project / ".film-editor" / "retention" / "native.jsonl").read_text()
        self.assertNotIn("rm:s2", journal)

    def test_readback_mismatch_stops_and_reports(self):
        rc, rep, err = self.cli("apply", env={"FAKE_DELETE_NOOP": "Alpha v02"})
        self.assertEqual(rc, 6, err)
        self.assertFalse(rep["readback"]["ok"])
        self.assertTrue(any("'Alpha v02'" in p and "still in the project" in p for p in rep["readback"]["problems"]))
        self.assertTrue(Path(rep["backup"]).is_file())
        self.assertEqual(self.deleted(), ["Alpha v01", "Alpha v02"])

    def test_a_kept_sequence_lost_in_the_run_is_a_readback_failure(self):
        rc, rep, err = self.cli("apply", env={"FAKE_DELETE_COLLATERAL": "Alpha v01=Alpha v06"})
        self.assertEqual(rc, 6, err)
        self.assertTrue(any("kept sequence 'Alpha v06'" in p and "missing" in p for p in rep["readback"]["problems"]))
        self.assertEqual(self.deleted(), ["Alpha v01"])

    def test_a_failing_deletion_stops_without_going_on(self):
        rc, rep, err = self.cli("apply", env={"FAKE_DELETE_FAIL": "Alpha v02"})
        self.assertEqual(rc, 2, err)
        self.assertEqual(self.deleted(), ["Alpha v01", "Alpha v02"])             # the failure ended the run
        self.assertEqual(self.remaining(), ["Alpha v02", "Alpha v03", "Alpha v04", "Alpha v05", "Alpha v06"])
        self.assertTrue(Path(rep["backup"]).is_file())

    def test_an_unverified_save_refuses_before_anything_is_removed(self):
        rc, rep, err = self.cli("apply", env={"FAKE_SAVE_NOOP": "1"})
        self.assertEqual(rc, 2, err)
        self.assertIn("save could not be verified", rep["error"])
        self.assertEqual(self.deleted(), [])
        self.assertFalse((self.project / ".film-editor" / "retention" / "backups").exists())

    def test_the_default_is_a_dry_run(self):
        rc, rep, err = self.cli("plan")
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(r["name"] for r in rep["remove"]), ["Alpha v01", "Alpha v02", "Alpha v03", "Alpha v04"])
        self.assertEqual((self.calls(NR.GUARDED_DELETE), self.calls("save_project")), ([], []))
        self.assertEqual(len(self.remaining()), 6)
        last = json.loads((self.project / ".film-editor" / "retention" / "native-last.json").read_text())
        self.assertEqual((last["mode"], last["planned_removals"], last["removed"]), ("report", 4, 0))

    def test_nothing_to_remove_changes_nothing(self):
        self.seed(["Alpha v05", "Alpha v06"])
        rc, rep, err = self.cli("apply")
        self.assertEqual((rc, rep["remove"], self.calls(NR.GUARDED_DELETE)), (0, [], []))
        self.assertIsNone(rep["backup"])


class AtTheBuildCheckpoint(Fake):
    """native_build.py reaches a verified, saved working version: retention is report-only unless asked to apply."""
    NAME = "Film"

    def build(self, *extra, name="Test v05", **env):
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps({"size": [1920, 1080], "fps": 30, "audio": [],
                                    "video": [{"kind": "clip", "src": "A001.mov", "t0": 0, "t1": 4, "sourceIn": 10, "sourceOut": 14}]}))
        p = subprocess.run([sys.executable, str(SKILL / "scripts" / "native_build.py"), "--plan", str(plan), "--name", name,
                            "--project", str(self.project), "--expect-project", "Sandbox.prproj", "--assume-lease", "--save",
                            "--timeout", "20", *extra], capture_output=True, text=True, env={**self.env, **env}, timeout=180)
        report = self.tmp / f"build_{name.replace(' ', '_')}.json"
        return p.returncode, json.loads(report.read_text()) if report.exists() else None, p.stdout + p.stderr

    def setUp(self):
        super().setUp()
        self.seed([f"Test v0{n}" for n in range(1, 5)])
        self.versions({"Test": {"validated": [1, 2, 3, 4, 5]}})

    def test_default_reports_and_removes_nothing(self):
        rc, report, out = self.build()
        self.assertEqual(rc, 0, out)
        self.assertEqual((report["retention"]["mode"], report["retention"]["planned_removals"], report["retention"]["removed"]),
                         ("report", 3, 0))
        self.assertEqual(self.calls(NR.GUARDED_DELETE), [])
        self.assertIn("Test v05", [q["name"] for q in json.loads(self.state.read_text())["sequences"]])

    def test_opt_in_apply_removes_the_obsolete_versions_and_never_the_new_build(self):
        rc, report, out = self.build("--retention", "apply")
        self.assertEqual(rc, 0, out)
        self.assertEqual((report["retention"]["mode"], report["retention"]["removed"]), ("apply", 3))
        self.assertEqual(self.remaining(), ["Test v04", "Test v05"])

    def test_off_does_not_touch_the_connector_for_retention(self):
        rc, report, out = self.build("--retention", "off")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("retention", report)
        self.assertFalse((self.project / ".film-editor" / "retention").exists())

    def test_a_failed_apply_is_reported_and_the_build_exit_code_stays_the_builds(self):
        rc, report, out = self.build("--retention", "apply", FAKE_DELETE_FAIL="Test v02")
        self.assertEqual((rc, report["retention"]["exit"], report["retention"]["outcome"]), (0, 2, "failed"))
        self.assertIn("retention did not finish", out)


class AtTheReviewExport(Fake):
    """native_finish.py delivers a review export within target: the same report-first retention step follows."""

    def finish(self, *extra, name="Film_v05.wav"):
        out = self.tmp / "exports" / name
        p = subprocess.run([sys.executable, str(SKILL / "scripts" / "native_finish.py"), "--project", str(self.project),
                            "--expect-project", "Sandbox.prproj", "--sequence", "Film v05", "--out", str(out),
                            "--gate", "none", "--target", "-16.5", "--assume-lease", "--timeout", "60", *extra],
                           capture_output=True, text=True, env=self.env, timeout=180)
        return p.returncode, p.stdout + p.stderr

    def setUp(self):
        super().setUp()
        self.seed([f"Film v0{n}" for n in range(1, 6)])
        self.versions({"Film": {"validated": [1, 2, 3, 4, 5]}})

    def test_report_then_opt_in_apply_after_a_verified_export(self):
        rc, out = self.finish()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.calls(NR.GUARDED_DELETE), [])
        self.assertIn('"planned_removals": 3', out)
        rc, out = self.finish("--retention", "apply", "--save", name="Film_v05b.wav")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.remaining(), ["Film v04", "Film v05"])


class Storage(Fake):
    """The storage pause and mount guards of main apply to native deletion: nothing is removed on a recorded pause, a stray
    volume folder or a drive lost before a request; the next run reconciles and never repeats a deletion."""

    def setUp(self):
        super().setUp()
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})

    def test_a_recorded_storage_pause_refuses_before_any_request(self):
        marker = self.project / ".film-editor" / "storage-pause.json"
        marker.write_text("{}")
        for cmd in ("plan", "apply"):
            rc, rep, err = self.cli(cmd)
            self.assertEqual(rc, 2, err)
            self.assertIn("storage pause", rep["error"])
        self.assertEqual((self.calls(NR.GUARDED_DELETE), self.calls("save_project")), ([], []))
        self.assertEqual(len(self.remaining()), 5)
        marker.unlink()
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)

    def test_a_stray_volume_folder_is_refused_not_used(self):
        # the production sits in a plain folder under the volumes folder: the drive it stands for is not mounted
        rc, rep, err = self.cli("apply", env={"SPLICE87_VOLUMES_DIR": str(self.tmp)})
        self.assertEqual(rc, 2, err)
        self.assertIn("not mounted as registered", rep["error"])
        self.assertEqual((self.calls(NR.GUARDED_DELETE), self.calls("save_project")), ([], []))
        # nothing is recorded in a folder that may be a stray one at a mount path
        self.assertFalse((self.project / ".film-editor" / "retention").exists())

    def test_a_drive_lost_before_a_request_pauses_and_the_resume_never_repeats(self):
        class Lost:
            """Volumes that fail the pre-request check from the second deletion on."""
            sends = 0

            def check(self, level=None):
                if level == "send":
                    Lost.sends += 1
                    if Lost.sends > 1:
                        raise production_roots.Unavailable("the registered drive is gone")
        ns = argparse.Namespace(project=str(self.project), expect_project="Sandbox.prproj", apply=True, keep=2, film=None,
                                protect=[], max_ops=0, lease_every=1, lease=None, storage_override=False, gate=None)
        with mock.patch.dict(os.environ, self.env), mock.patch.object(NR, "storage_guard", return_value=Lost()), \
                warnings.catch_warnings():
            warnings.simplefilter("ignore", ResourceWarning)
            with prc.open_client(str(self.project), 20) as client:
                rep = NR.run(NR.Conn(client), ns)
        self.assertEqual((rep["exit"], rep["paused"]["reason"]), (8, "storage"))
        self.assertEqual(self.deleted(), ["Alpha v01"])                     # the second request was never sent
        retention = self.project / ".film-editor" / "retention"
        self.assertFalse((retention / "native-last.json").exists())         # no record written once the storage is gone
        self.assertNotIn('"ev": "audit"', (retention / "native.jsonl").read_text())
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(rep["interrupted_intents"], ["rm:s1"])             # journaled before the check, reconciled now
        self.assertEqual(self.deleted(), ["Alpha v01", "Alpha v02", "Alpha v03"])
        self.assertEqual(self.remaining(), ["Alpha v04", "Alpha v05"])


class Audit(Fake):
    def test_every_run_is_journaled_reports_no_ops_and_refusals_included(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        marker = self.project / ".film-editor" / "storage-pause.json"
        self.cli("plan")
        self.cli("apply")
        self.cli("apply")                                                   # nothing left: a no-op
        marker.write_text("{}")
        self.cli("apply")                                                   # refused
        records = [json.loads(line) for line in (self.project / ".film-editor" / "retention" / "native.jsonl").read_text().splitlines()]
        audit = [r for r in records if r["ev"] == "audit"]
        self.assertEqual([(r["mode"], r["planned"], r["removed"], r["exit"]) for r in audit],
                         [("report", 3, 0, 0), ("apply", 3, 3, 0), ("apply", 0, 0, 0), ("apply", 0, 0, 2)])
        self.assertTrue(all(r["trigger"] == "manual" and r["t"] for r in audit))
        self.assertIn("storage pause", audit[-1]["error"])

    def test_a_folder_the_scan_refuses_to_read_is_a_refused_run_with_an_audit_record(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        locked = self.project / "locked-folder"
        locked.mkdir()
        locked.chmod(0)
        try:
            rc, rep, err = self.cli("plan")
            self.assertEqual((rc, rep["remove"]), (2, []), err)
            self.assertIn("cannot read a folder of the production", rep["error"])
            self.assertEqual(self.calls(NR.GUARDED_DELETE), [])
            rc, rep, err = self.cli("apply")
            self.assertEqual(rc, 2, err)
        finally:
            locked.chmod(0o700)
        base = self.project / ".film-editor" / "retention"
        audit = [json.loads(line) for line in (base / "native.jsonl").read_text().splitlines() if '"audit"' in line]
        self.assertEqual([r["outcome"] for r in audit], ["refused", "refused"])
        self.assertEqual(json.loads((base / "native-last.json").read_text())["outcome"], "refused")
        self.assertEqual(len(self.remaining()), 5)

    def test_a_checkpoint_that_is_refused_is_reported_without_failing_the_caller(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        locked = self.project / "locked-folder"
        locked.mkdir()
        locked.chmod(0)
        try:
            with mock.patch.dict(os.environ, self.env), prc.open_client(str(self.project), 20) as client:
                client.status(wait=15)
                out = NR.at_checkpoint(client, self.project, "Sandbox.prproj", "report", lease=None)
        finally:
            locked.chmod(0o700)
        self.assertEqual((out["outcome"], out["exit"]), ("refused", 0))


class FilesAtTheCheckpoint(Fake):
    """The same trigger moves superseded FILES through the one existing reversible store, only after a clean native step."""
    build = AtTheBuildCheckpoint.build

    def setUp(self):
        super().setUp()
        self.seed([f"Test v0{n}" for n in range(1, 5)])
        self.versions({"Test": {"validated": [1, 2, 3, 4, 5]}})
        old = time.time() - 3 * 3600
        for f in (self.project / "exports").iterdir():
            os.utime(f, (old, old))

    def autopilot(self):
        p = subprocess.run([sys.executable, str(SKILL / "scripts" / "splice.py"), "start", "--project", str(self.project),
                            "--mode", "autopilot", "a", "trip"], capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(json.loads((self.project / "editing" / "brief.json").read_text())["mode"], "autopilot")

    def superseded(self):
        return [self.project / "exports" / f"Test v0{n}.mp4" for n in (1, 2, 3)]

    def test_autopilot_holds_the_superseded_files_and_restore_returns_them(self):
        self.autopilot()
        before = {f.name: f.read_bytes() for f in self.superseded()}
        rc, report, out = self.build()
        self.assertEqual(rc, 0, out)
        r = report["retention"]
        self.assertEqual((r["mode"], r["removed"], r["trigger"]), ("apply", 3, "build"))
        self.assertEqual((r["files"]["mode"], r["files"]["candidates"], r["files"]["held"]), ("apply", 3, 3))
        self.assertFalse(any(f.exists() for f in self.superseded()))
        self.assertTrue((self.project / "exports" / "Test v04.mp4").exists())             # the rollback stays
        with mock.patch.dict(os.environ, self.env):
            self.assertEqual(SP.restore_held(self.project), {"restored": 3, "blocked": 0})
        self.assertEqual({f.name: f.read_bytes() for f in self.superseded()}, before)
        last = json.loads((self.project / ".film-editor" / "retention" / "native-last.json").read_text())
        self.assertEqual((last["trigger"], last["files"]["held"]), ("build", 3))

    def test_director_mode_only_reports_and_every_file_stays(self):
        rc, report, out = self.build()
        self.assertEqual(rc, 0, out)
        files = report["retention"]["files"]
        self.assertEqual((files["mode"], files["candidates"], files["held"]), ("report", 3, 0))
        self.assertTrue(all(f.exists() for f in self.superseded()))
        self.assertFalse((self.project / SP.HOLDING).exists())

    def test_a_failed_native_step_touches_no_file(self):
        self.autopilot()
        rc, report, out = self.build(FAKE_DELETE_FAIL="Test v02")
        self.assertEqual((rc, report["retention"]["exit"]), (0, 2), out)
        self.assertIn("no file was touched", report["retention"]["files"]["skipped"])
        self.assertTrue(all(f.exists() for f in self.superseded()))

    def test_nothing_to_remove_is_a_no_op(self):
        self.autopilot()
        self.seed(["Test v04"])
        self.versions({"Test": {"validated": [4, 5]}})
        rc, report, out = self.build()
        self.assertEqual(rc, 0, out)
        r = report["retention"]
        self.assertEqual((r["planned_removals"], r["removed"], r["files"]["candidates"], r["files"]["held"]), (0, 0, 0, 0))
        self.assertFalse((self.project / SP.HOLDING).exists())
        self.assertFalse((self.project / ".film-editor" / "retention" / "backups").exists())

    def test_the_review_export_trigger_applies_the_same_way(self):
        self.autopilot()
        self.seed([f"Film v0{n}" for n in range(1, 6)])
        self.versions({"Film": {"validated": [1, 2, 3, 4, 5]}})
        old = time.time() - 3 * 3600
        for f in (self.project / "exports").iterdir():
            os.utime(f, (old, old))
        out = self.tmp / "exports2" / "Film_v05.wav"
        p = subprocess.run([sys.executable, str(SKILL / "scripts" / "native_finish.py"), "--project", str(self.project),
                            "--expect-project", "Sandbox.prproj", "--sequence", "Film v05", "--out", str(out), "--gate", "none", "--target", "-16.5",
                            "--assume-lease", "--save", "--timeout", "60"], capture_output=True, text=True, env=self.env, timeout=180)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.remaining(), ["Film v04", "Film v05"])
        last = json.loads((self.project / ".film-editor" / "retention" / "native-last.json").read_text())
        self.assertEqual((last["trigger"], last["files"]["held"]), ("review-export", 3))


class Recovery(Fake):
    """Recovery from the pre-retention project copy: verified, named, and provable once the operator has restored."""

    def run_apply(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        return rep

    def test_the_copy_is_verified_and_holds_every_removed_sequence_with_its_media(self):
        rep = self.run_apply()
        self.assertEqual(self.remaining(), ["Alpha v04", "Alpha v05"])
        rc, rec, err = self.cli("recover")
        self.assertEqual(rc, 0, err)
        self.assertTrue(rec["ok"])
        self.assertEqual(rec["copy"], rep["backup"])
        self.assertEqual(rec["sha256"], SP.digest_file(rep["backup"]))
        self.assertEqual(sorted(set(C.sequences_of(rec["copy"]))), [f"Alpha v0{n}" for n in range(1, 6)])
        rows = {r["name"]: r for r in rec["sequences"]}
        self.assertEqual(sorted(rows), ["Alpha v01", "Alpha v02", "Alpha v03"])
        for row in rows.values():
            self.assertEqual((row["in_copy"], row["in_live"], row["restored"], row["media_online"]), (True, False, False, True))
            self.assertEqual(row["media"], [str(self.clip)])
        self.assertEqual(len(rec["steps"]), 3)

    def test_restoration_is_proved_by_the_live_saved_project_and_never_by_the_copy_alone(self):
        rep = self.run_apply()
        # Stand-in for the operator's step (copy the sequences back in Premiere and save): the saved live project
        # file now holds them again. The report must then read restored: true, and not before.
        shutil.copy(rep["backup"], self.prproj)
        rc, rec, err = self.cli("recover")
        self.assertEqual(rc, 0, err)
        self.assertEqual([r["restored"] for r in rec["sequences"]], [True, True, True])

    def test_a_changed_copy_is_not_offered_for_recovery(self):
        rep = self.run_apply()
        with open(rep["backup"], "ab") as f:
            f.write(b"x")
        rc, rec, err = self.cli("recover")
        self.assertEqual((rc, rec["ok"]), (2, False))
        self.assertIn("differs from its manifest", "; ".join(rec["problems"]))

    def test_recover_without_a_run_says_so_and_changes_nothing(self):
        self.seed(["Alpha v01"])
        rc, rec, err = self.cli("recover")
        self.assertEqual((rc, rec["ok"]), (2, False))
        self.assertEqual((self.calls(NR.GUARDED_DELETE), self.calls("save_project")), ([], []))


class UnreadableRecords(Fake):
    """An existing record that cannot be read names nothing: it is a blocker, never an empty record (review item 1)."""

    PACKAGE = {"kind": "film-editor/delivery-package", "master": "exports/Alpha v02.mp4", "exports": [{"file": "exports/Alpha v02.mp4"}]}

    def setUp(self):
        super().setUp()
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        self.package = self.project / "exports" / "delivery.json"

    def assert_nothing_removed(self, why):
        rc, rep, err = self.cli("plan")
        self.assertEqual((rc, rep["remove"]), (0, []), err)
        self.assertTrue(any(why in b for b in rep["blockers"]), rep["blockers"])
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 2, err)
        self.assertEqual((self.calls(NR.GUARDED_DELETE), self.calls("save_project")), ([], []))
        self.assertEqual(len(self.remaining()), 5)

    def test_a_valid_package_protects_the_delivered_version(self):
        self.package.write_text(json.dumps(self.PACKAGE))
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.deleted(), ["Alpha v01", "Alpha v03"])               # v02 is delivered

    def test_a_truncated_package_is_a_blocker_and_the_file_engine_agrees(self):
        self.package.write_text(json.dumps(self.PACKAGE)[:40])
        self.assert_nothing_removed("exports/delivery.json")
        with mock.patch.dict(os.environ, self.env):
            self.assertEqual(SP.delivery_problem(self.project), SP.DELIVERY_UNREADABLE)
            self.assertIn(SP.DELIVERY_UNREADABLE, SP.retention_report(self.project)["dependency_blockers"])

    def test_an_oversized_package_is_a_blocker(self):
        self.package.write_text(json.dumps(dict(self.PACKAGE, pad="x" * (9 * 1024 * 1024))))
        self.assert_nothing_removed("exports/delivery.json")

    def test_a_symlinked_package_is_a_blocker(self):
        real = self.tmp / "elsewhere.json"
        real.write_text(json.dumps(self.PACKAGE))
        self.package.symlink_to(real)
        self.assert_nothing_removed("exports/delivery.json")

    def test_a_package_of_an_unknown_format_is_a_blocker(self):
        self.package.write_text(json.dumps({"master": "exports/Alpha v02.mp4"}))
        self.assert_nothing_removed("exports/delivery.json")

    def test_an_unreadable_creative_review_reference_is_a_blocker(self):
        self.package.write_text(json.dumps(dict(self.PACKAGE, creative_review={"file": "editing/missing-notes.md"})))
        self.assert_nothing_removed("creative review record")


class ActiveSequenceUnknown(Fake):
    """Active-sequence protection fails closed (review item 2): unknown is not none."""

    def setUp(self):
        super().setUp()
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})

    def test_a_connector_that_reports_the_active_sequence_nowhere_blocks_planning_and_apply(self):
        rc, rep, err = self.cli("plan", env={"FAKE_ACTIVE_UNKNOWN_AFTER": "0"})
        self.assertEqual((rc, rep["remove"], rep["active"]), (0, [], None), err)
        self.assertTrue(any("active sequence cannot be determined" in b for b in rep["blockers"]))
        rc, rep, err = self.cli("apply", env={"FAKE_ACTIVE_UNKNOWN_AFTER": "0"})
        self.assertEqual(rc, 2, err)
        self.assertEqual((self.calls(NR.GUARDED_DELETE), self.calls("save_project")), ([], []))

    def test_unknown_at_the_point_of_mutation_stops_before_the_next_deletion(self):
        # the save is mutation 1 and the first deletion mutation 2: from then on the connector tells nothing
        rc, rep, err = self.cli("apply", env={"FAKE_ACTIVE_UNKNOWN_AFTER": "2"})
        self.assertEqual(rc, 2, err)
        self.assertIn("point of the deletion", rep["error"])
        self.assertEqual(self.deleted(), ["Alpha v01"])

    def test_an_explicit_none_is_not_unknown(self):
        rc, rep, err = self.cli("plan")
        self.assertEqual((rc, rep["active"], rep["blockers"]), (0, [], []), err)

    def test_unmatched_reported_active_identity_blocks_apply(self):
        state = json.loads(self.state.read_text())
        state["active"] = "Sequence outside the inventory"
        self.state.write_text(json.dumps(state))
        rc, rep, err = self.cli("apply")
        self.assertEqual((rc, rep["active"], rep["remove"]), (2, None, []), err)
        self.assertEqual((self.calls(NR.GUARDED_DELETE), self.calls("save_project")), ([], []))

    def test_nullable_inventory_flags_do_not_prove_no_active_sequence(self):
        seqs = [dict(id="s0", name="Alpha v02", active=None)]

        def call(tool, **args):
            if tool == "get_active_sequence":
                raise prc.ClientError("no", 2)
            return seqs

        with mock.patch.object(NR.nb, "check_open_project", return_value={"path": "/p/x.prproj"}):
            self.assertIsNone(NR.snapshot(call, "x.prproj", "/p")[1])

    def test_the_active_sequence_call_is_the_fallback_when_the_light_sources_are_silent(self):
        seqs = [dict(id="s0", name="Alpha v02"), dict(id="s1", name="Alpha v03")]
        calls = []

        def call(tool, **args):
            calls.append(tool)
            return {"get_sequences": seqs, "get_active_sequence": {"id": "s0", "name": "Alpha v02"}}[tool]
        with mock.patch.object(NR.nb, "check_open_project", return_value={"path": "/p/x.prproj"}):
            self.assertEqual(NR.snapshot(call, "x.prproj", "/p")[1], ["Alpha v02", "s0"])
            self.assertIn("get_active_sequence", calls)

            def silent(tool, **args):
                if tool == "get_active_sequence":
                    raise prc.ClientError("no", 2)
                return seqs
            self.assertIsNone(NR.snapshot(silent, "x.prproj", "/p")[1])


def age_copy(case, backup, days):
    """Make a pre-retention copy `days` old the way it is dated in reality: by its run id (and the manifest's `at`), never by
    file times. The folder, its manifest, the journal and the last-run summary all follow the new run id; returns the
    new copy path."""
    backup = Path(backup)
    old_run = backup.parent.name
    stamp = time.strftime("%Y%m%dT%H%M%S", time.localtime(time.time() - days * 86400))
    new_run = stamp + old_run[15:]
    folder = backup.parent.parent / new_run
    backup.parent.rename(folder)
    retention = case.project / ".film-editor" / "retention"
    manifest = folder / "manifest.json"
    doc = json.loads(manifest.read_text().replace(old_run, new_run))
    doc["at"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - days * 86400))
    manifest.write_text(json.dumps(doc))
    for f in (retention / "native.jsonl", retention / "native-last.json"):
        if f.exists():
            f.write_text(f.read_text().replace(old_run, new_run))
    old = time.time() - days * 86400
    for part in folder.iterdir():
        os.utime(part, (old, old))
    return folder / backup.name


class InterruptedRunIsNotAPermanentRefusal(Fake):
    """One interrupted apply must not block every later run (review item 3), and a refusal that is real has an exit."""

    def interrupted(self, kept_media=None):
        names = [f"Alpha v0{n}" for n in range(1, 6)]
        self.seed(names)
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        rc, rep, err = self.cli("apply", env={"FAKE_DELETE_FAIL": "Alpha v01"})
        self.assertEqual(rc, 2, err)
        specs = [(n, [str(kept_media)] if kept_media and n == "Alpha v05" else None) for n in names] + ["Alpha v06"]
        self.seed(specs)
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5, 6]}})

    def test_a_new_build_after_an_interrupted_run_is_not_collateral_damage(self):
        self.interrupted()
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.remaining(), ["Alpha v05", "Alpha v06"])
        rc, rep, err = self.cli("apply")                                        # and nothing is stuck afterwards
        self.assertEqual((rc, rep["remove"]), (0, []), err)

    def test_a_kept_sequence_that_really_changed_is_refused_before_any_save_until_the_operator_concludes(self):
        other = self.media / "B002.mov"
        other.write_bytes(b"other clip")
        self.interrupted(kept_media=other)
        saves = len(self.calls("save_project"))
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 6, err)
        self.assertIn("already differs from the pre-retention copy", rep["error"])
        self.assertEqual((len(self.calls("save_project")), self.deleted()), (saves, []))            # nothing was saved or removed
        rc, out, err = self.cli("conclude")                                      # --by is the operator's word, required
        self.assertEqual(rc, 1, err)
        rc, out, err = self.cli("conclude", "--by", "operator")                  # and so is the director's confirmation
        self.assertEqual(rc, 1, err)
        self.assertIn("--director-confirmed", err)
        rc, out, err = self.cli("conclude", "--by", "operator", "--director-confirmed")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["closed_intents"], ["rm:s0"])
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.remaining(), ["Alpha v05", "Alpha v06"])
        journal = (self.project / ".film-editor" / "retention" / "native.jsonl").read_text()
        self.assertIn("concluded_by", journal)

    def test_a_deletion_outside_the_journal_is_still_refused(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 6)] + ["Unrelated"])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        rc, rep, err = self.cli("apply", env={"FAKE_DELETE_FAIL": "Alpha v01"})
        self.assertEqual(rc, 2, err)
        state = json.loads(self.state.read_text())
        state["sequences"] = [q for q in state["sequences"] if q["name"] != "Unrelated"]
        self.state.write_text(json.dumps(state))
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 6, err)
        self.assertIn("outside its journaled deletions", rep["error"])


class Conclude(Fake):
    """`conclude` is gated like a deletion and records what the copy now holds alone (round-2 review item 2)."""
    autopilot = FilesAtTheCheckpoint.autopilot
    interrupted_run = InterruptedRunIsNotAPermanentRefusal.interrupted

    def journal(self):
        return [json.loads(line) for line in (self.project / ".film-editor" / "retention" / "native.jsonl").read_text().splitlines()]

    def test_a_lost_lease_refuses_before_anything_is_recorded(self):
        self.interrupted_run()
        before = len(self.journal())
        lost = self.tmp / "lease-lost"
        lost.write_text("lost")
        rc, out, err = self.cli("conclude", "--by", "operator", "--director-confirmed", lease_file=lost)
        self.assertEqual(rc, 7, err)
        self.assertEqual(len(self.journal()), before)

    def test_without_a_lease_outside_the_fake_boundary_it_refuses(self):
        self.interrupted_run()
        with mock.patch.dict(os.environ, {"SPLICE87_APP_BOUNDARY": ""}):
            with self.assertRaises(NR.BuildError) as raised:
                NR.conclude(self.project, "operator", director_confirmed=True)
        self.assertEqual(raised.exception.code, 7)

    def test_autopilot_cannot_conclude_on_its_own_word(self):
        self.interrupted_run()
        self.autopilot()
        rc, out, err = self.cli("conclude", "--by", "operator", "--director-confirmed")
        self.assertEqual(rc, 1, err)
        self.assertIn("--director-note", err)
        rc, out, err = self.cli("conclude", "--by", "operator", "--director-confirmed", "--director-note",
                                "Director: leave v05 as edited, the old versions can stay in the copy")
        self.assertEqual(rc, 0, err)
        record = [r for r in self.journal() if r.get("concluded_by")][-1]
        self.assertEqual((record["director_confirmed"], record["concluded_by"]), (True, "operator"))
        self.assertIn("leave v05 as edited", record["director_note"])

    def test_what_the_saved_project_no_longer_has_is_recorded_as_held_by_the_copy_and_prune_keeps_that_copy(self):
        self.interrupted_run()
        # the saved project lost Alpha v04 (an inventory sequence of the run, not one the run tried to remove) since the run
        self.seed(["Alpha v01", "Alpha v02", "Alpha v03", "Alpha v05", "Alpha v06"])
        rc, out, err = self.cli("conclude", "--by", "operator", "--director-confirmed")
        self.assertEqual(rc, 0, err)
        held = {h["name"] for h in out["held_by_copy"]}
        self.assertIn("Alpha v04", held)                                          # missing at conclusion
        self.assertIn("Alpha v01", held)                                          # the removal that was interrupted
        self.assertNotIn("Alpha v05", held)
        concluding = [r for r in self.journal() if r.get("concluded_by")][-1]
        self.assertEqual({h["name"] for h in concluding["held_by_copy"]}, held)
        first = out["backup"]
        # a later run supersedes the copy for every sequence it removed, but Alpha v04 is in no manifest of a later run
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        second = rep["backup"]
        self.assertNotEqual(first, second)
        first = age_copy(self, first, 40)
        rc, pruned, err = self.cli("prune", "--yes")
        rows = {r["run"]: r for r in pruned["runs"]}
        self.assertFalse(rows[Path(first).parent.name]["prune"], rows)
        self.assertIn("Alpha v04", rows[Path(first).parent.name]["kept_because"])
        self.assertTrue(Path(first).exists())



class BuildExitCodeStaysTheBuilds(Fake):
    """Retention never changes the exit code of the build or the export it follows (review items 4 and 9)."""
    build = AtTheBuildCheckpoint.build
    autopilot = FilesAtTheCheckpoint.autopilot

    def setUp(self):
        super().setUp()
        self.seed([f"Test v0{n}" for n in range(1, 5)])
        self.versions({"Test": {"validated": [1, 2, 3, 4, 5]}})

    def test_an_autopilot_build_with_no_version_records_is_a_reported_no_op(self):
        self.autopilot()
        (self.project / ".film-editor" / "versions.json").unlink()
        rc, report, out = self.build()
        self.assertEqual(rc, 0, out)
        r = report["retention"]
        self.assertEqual((r["outcome"], r["exit"], r["removed"]), ("blocked", 0, 0))
        self.assertTrue(any("versions.json" in b for b in r["blockers"]))
        self.assertEqual(self.calls(NR.GUARDED_DELETE), [])

    def test_a_bounded_pass_pauses_retention_but_the_finished_build_exits_zero(self):
        self.autopilot()
        self.seed([f"Test v{n:02d}" for n in range(1, 31)])
        self.versions({"Test": {"validated": list(range(1, 32))}})
        rc, report, out = self.build(name="Test v31")
        self.assertEqual(rc, 0, out)
        r = report["retention"]
        self.assertEqual((r["outcome"], r["exit"], r["removed"]), ("paused", 8, 25))
        self.assertEqual(len(self.deleted()), 25)
        self.assertIn("did not finish", out)

    def test_a_storage_pause_is_reported_by_the_checkpoint_not_raised(self):
        (self.project / ".film-editor" / "storage-pause.json").write_text("{}")
        with mock.patch.dict(os.environ, self.env), warnings.catch_warnings():
            warnings.simplefilter("ignore", ResourceWarning)
            with prc.open_client(str(self.project), 20) as client:
                out = NR.at_checkpoint(client, self.project, "Sandbox.prproj", "apply", lease=None, trigger="build")
        self.assertEqual((out["outcome"], out["exit"]), ("failed", 2))
        self.assertIn("storage pause", out["error"])
        self.assertEqual(self.calls(NR.GUARDED_DELETE), [])

    def test_the_checkpoint_uses_the_limits_of_the_build_and_has_no_unused_knob(self):
        import inspect
        gate = NR._gate(7, 3, 12)
        self.assertEqual((gate.policy.swap_stop_mb, gate.policy.app_stop_mb, gate.policy.growth_mb_per_op), (7168, 3072, 12))
        params = inspect.signature(NR.at_checkpoint).parameters
        self.assertNotIn("lease_every", params)
        self.assertTrue({"swap_stop_gb", "memory_stop_gb", "growth_mb_per_op"} <= set(params))
        self.assertIn("a.swap_stop_gb", (SKILL / "scripts" / "native_build.py").read_text())

    def test_apply_at_a_review_export_needs_save_and_sends_nothing_without_it(self):
        self.seed([f"Film v0{n}" for n in range(1, 6)])
        out = self.tmp / "exports3" / "Film_v05.wav"
        p = subprocess.run([sys.executable, str(SKILL / "scripts" / "native_finish.py"), "--project", str(self.project),
                            "--expect-project", "Sandbox.prproj", "--sequence", "Film v05", "--out", str(out), "--gate", "none", "--target", "-16.5",
                            "--assume-lease", "--retention", "apply", "--timeout", "30"], capture_output=True, text=True,
                           env=self.env, timeout=120)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("--retention apply needs --save", p.stderr)
        self.assertEqual((self.calls("export_sequence"), self.calls("save_project"), self.calls(NR.GUARDED_DELETE)), ([], [], []))

    def test_a_second_client_that_cannot_connect_does_not_fail_the_delivered_export(self):
        self.seed([f"Film v0{n}" for n in range(1, 6)])
        self.versions({"Film": {"validated": [1, 2, 3, 4, 5]}})
        out = self.tmp / "exports4" / "Film_v05.wav"
        p = subprocess.run([sys.executable, str(SKILL / "scripts" / "native_finish.py"), "--project", str(self.project),
                            "--expect-project", "Sandbox.prproj", "--sequence", "Film v05", "--out", str(out), "--gate", "none", "--target", "-16.5",
                            "--assume-lease", "--timeout", "60", "--retention", "report"], capture_output=True, text=True,
                           env={**self.env, "FAKE_PANEL_GONE_AFTER": "1"}, timeout=180)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue(out.exists())
        self.assertIn("not connected", p.stdout)


class MoreThanOneProject(Fake):
    def test_a_second_main_project_makes_every_dependency_unknown(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        # not main projects: an auto-save, this tool's own copies, anything under .film-editor
        (self.project / "Adobe Premiere Pro Auto-Save").mkdir()
        (self.project / "Adobe Premiere Pro Auto-Save" / "Sandbox-2026.prproj").write_bytes(b"x")
        (self.project / ".film-editor" / "retention" / "backups" / "r1").mkdir(parents=True)
        (self.project / ".film-editor" / "retention" / "backups" / "r1" / "Sandbox.prproj").write_bytes(b"x")
        rc, rep, err = self.cli("plan")
        self.assertEqual((rc, len(rep["remove"]), rep["blockers"]), (0, 3, []), err)
        (self.project / "Other cut.prproj").write_bytes(b"x")
        rc, rep, err = self.cli("plan")
        self.assertEqual((rc, rep["remove"]), (0, []), err)
        self.assertTrue(any("2 main Premiere projects" in b for b in rep["blockers"]))
        self.assertTrue(any("Other cut.prproj" in b and "Sandbox.prproj" in b for b in rep["blockers"]), rep["blockers"])
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 2, err)
        self.assertEqual(self.calls(NR.GUARDED_DELETE), [])


class OneClassificationOfProjects(Fake):
    """The >1 main project blocker is cleanup's own classification, not a second filename rule (round-2 review item 5)."""

    def test_the_same_files_are_main_projects_for_cleanup_and_for_the_blocker(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        for rel in ("Other cut.prproj", "Audio/Mix.prproj", "Backups/Sandbox-backup.prproj", "Adobe Premiere Pro Auto-Save/Sandbox-auto.prproj"):
            (self.project / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.project / rel).write_bytes(b"x")
        files = C.scan_files(self.project)[0]
        expected = C.project_classes(files)[1]
        self.assertEqual(sorted(NR.main_projects(self.project)), sorted(expected))
        rc, rep, err = self.cli("plan")
        self.assertEqual(rep["remove"], [])
        named = " ".join(rep["blockers"])
        for rel in expected:
            self.assertIn(Path(rel).name, named, (rel, named))
        self.assertNotIn("Sandbox-auto.prproj", named)                      # an auto-save is not a main project
        self.assertNotIn("Sandbox-backup.prproj", named)


class MonotonicSequenceIds(Fake):
    """Sequence IDs are never reused after delete_sequence (round-2 review item 4): retention's stale-plan protection
    depends on it. The fake connector guarantees it; step 15 of the native acceptance plan asks the same of the real one."""
    autopilot = FilesAtTheCheckpoint.autopilot
    build = AtTheBuildCheckpoint.build

    def setUp(self):
        super().setUp()
        self.seed([f"Test v0{n}" for n in range(1, 5)])
        self.versions({"Test": {"validated": [1, 2, 3, 4, 5]}})

    def ids(self):
        return [q["id"] for q in json.loads(self.state.read_text())["sequences"]]

    def test_autopilot_build_then_retention_then_a_second_build_never_reuses_an_id(self):
        self.autopilot()
        seen = set(self.ids())
        rc, report, out = self.build(name="Test v05")
        self.assertEqual((rc, report["retention"]["mode"], report["retention"]["removed"]), (0, "apply", 3), out)
        built = next(q["id"] for q in json.loads(self.state.read_text())["sequences"] if q["name"] == "Test v05")
        self.assertNotIn(built, seen)
        seen |= {built}
        self.fake_call("delete_sequence", sequence=built)                    # the highest id is deleted: the case a max()+1 counter reuses
        self.versions({"Test": {"validated": [1, 2, 3, 4, 5, 6]}})
        rc, report, out = self.build(name="Test v06")
        self.assertEqual(rc, 0, out)
        again = next(q["id"] for q in json.loads(self.state.read_text())["sequences"] if q["name"] == "Test v06")
        self.assertNotIn(again, seen)
        self.assertEqual(len(self.ids()), len(set(self.ids())))


class CopiesLifetime(Fake):
    """The pre-retention copies are deleted only by `prune`, after their recovery window, keeping the newest copy of every
    removed sequence (review item 5; cleanup's own protection is in test_cleanup.py). Round 2: prune deletes the whole run
    folder, dates a copy by its run id and manifest (never file times), identifies sequences by ID and name, and skips a
    manifest that names another run."""

    def age(self, backup, days):
        return str(age_copy(self, backup, days))

    def two_runs(self):
        self.seed([f"Alpha v0{n}" for n in range(1, 6)])
        self.versions({"Alpha": {"validated": [1, 2, 3, 4, 5]}})
        first = self.cli("apply")[1]["backup"]
        self.seed(["Alpha v04", "Alpha v05", "Alpha v06", "Alpha v07", "Alpha v08"])      # ids s0.. are reused by other names
        self.versions({"Alpha": {"validated": [4, 5, 6, 7, 8]}})
        second = self.cli("apply")[1]["backup"]
        self.assertNotEqual(first, second)
        return first, second

    def test_the_window_the_newest_copy_and_the_dry_run_protect_every_copy(self):
        first, second = self.two_runs()
        rc, out, err = self.cli("prune")
        rows = {r["run"]: r for r in out["runs"]}
        self.assertEqual((rc, out["applied"], [r["prune"] for r in rows.values()]), (0, False, [False, False]))
        self.assertTrue(all("recovery window" in r["kept_because"] for r in rows.values()))
        first, second = self.age(first, 40), self.age(second, 40)
        # both copies removed sequences with the same ids (s0, s1, s2) but other names: matching by id alone would call the
        # first copy superseded and delete the only copy of Alpha v01-v03
        rc, out, err = self.cli("prune", "--yes")                               # window closed, but each is the newest holder
        self.assertEqual([r["prune"] for r in out["runs"]], [False, False])
        self.assertTrue(Path(first).exists() and Path(second).exists())

    def test_sole_copies_are_released_only_by_an_explicit_decision_and_the_latest_run_never(self):
        first, second = self.two_runs()
        first, second = self.age(first, 40), self.age(second, 40)
        rc, out, err = self.cli("prune", "--include-sole-copies", "--yes", "--director-confirmed")
        self.assertEqual(rc, 0, err)
        rows = {Path(r["run"]).name: r for r in out["runs"]}
        self.assertEqual(rows[Path(first).parent.name]["prune"], True)
        self.assertIn("latest journaled run", rows[Path(second).parent.name]["kept_because"])
        self.assertFalse(Path(first).parent.exists())                            # the whole run folder, not only the copy
        self.assertTrue(Path(second).exists())
        self.assertIn('"ev": "prune"', (self.project / ".film-editor" / "retention" / "native.jsonl").read_text())

    def test_file_times_are_not_the_age_of_a_copy(self):
        first, second = self.two_runs()
        old = time.time() - 400 * 86400
        for backup in (first, second):
            for part in Path(backup).parent.iterdir():
                os.utime(part, (old, old))                                       # a restore or copy of the folder renews or ages these
            os.utime(Path(backup).parent, (old, old))
        rc, out, err = self.cli("prune", "--include-sole-copies", "--yes", "--director-confirmed")
        self.assertTrue(all("recovery window" in r["kept_because"] for r in out["runs"]), out)
        self.assertTrue(Path(first).exists() and Path(second).exists())

    def test_a_manifest_that_names_another_run_is_skipped_and_nothing_is_deleted(self):
        first, second = self.two_runs()
        first, second = self.age(first, 40), self.age(second, 40)
        manifest = Path(first).parent / "manifest.json"
        doc = json.loads(manifest.read_text())
        victim = Path(second).parent.name
        doc["run"] = victim                                                      # points at the newest copy's run
        manifest.write_text(json.dumps(doc))
        rc, out, err = self.cli("prune", "--include-sole-copies", "--yes", "--director-confirmed")
        self.assertEqual(rc, 0, err)
        row = next(r for r in out["runs"] if r["run"] == Path(first).parent.name)
        self.assertFalse(row["prune"])
        self.assertIn("not its own folder", row["kept_because"])
        self.assertTrue(Path(first).exists() and Path(second).exists())          # neither folder was touched

    def test_releasing_sole_copies_needs_the_director_and_in_autopilot_their_words(self):
        first, second = self.two_runs()
        first, second = self.age(first, 40), self.age(second, 40)
        rc, out, err = self.cli("prune", "--include-sole-copies", "--yes")
        self.assertEqual(rc, 1, err)
        self.assertIn("--director-confirmed", err)
        self.assertTrue(Path(first).exists() and Path(second).exists())
        (self.project / "editing").mkdir(exist_ok=True)
        (self.project / "editing" / "brief.json").write_text(json.dumps({"mode": "autopilot"}))
        rc, out, err = self.cli("prune", "--include-sole-copies", "--yes", "--director-confirmed")
        self.assertEqual(rc, 1, err)
        self.assertIn("--director-note", err)
        self.assertTrue(Path(first).exists() and Path(second).exists())
        rc, out, err = self.cli("prune", "--include-sole-copies", "--yes", "--director-confirmed",
                                "--director-note", "Release the old Alpha copies.")
        self.assertEqual(rc, 0, err)
        self.assertFalse(Path(first).parent.exists())
        journal = (self.project / ".film-editor" / "retention" / "native.jsonl").read_text()
        self.assertIn("Release the old Alpha copies.", journal)

    def test_releasing_sole_copies_outside_the_fake_boundary_needs_real_leases(self):
        first, second = self.two_runs()
        first, second = self.age(first, 40), self.age(second, 40)
        env = {k: v for k, v in self.env.items() if k != "SPLICE87_APP_BOUNDARY"}
        p = subprocess.run([sys.executable, str(SCRIPT), "prune", "--project", str(self.project), "--include-sole-copies",
                            "--yes", "--director-confirmed", "--assume-lease"], capture_output=True, text=True, env=env,
                           timeout=60)
        self.assertEqual(p.returncode, 7, p.stderr)
        self.assertTrue(Path(first).exists())

    def test_a_window_shorter_than_a_week_is_refused(self):
        self.seed(["Alpha v01"])
        rc, out, err = self.cli("prune", "--older-than", "1")
        self.assertEqual(rc, 1, err)


class Mode(Fake):
    def test_autopilot_reports_outside_the_fake_boundary(self):
        (self.project / "editing").mkdir()
        (self.project / "editing" / "brief.json").write_text(json.dumps({"mode": "autopilot"}))
        with mock.patch.dict(os.environ, {"SPLICE87_APP_BOUNDARY": "native"}):
            self.assertEqual(NR.resolve_mode(self.project, "auto"), "report")
            self.assertEqual(NR.resolve_mode(self.project, "apply"), "apply")

    def test_auto_applies_in_autopilot_and_reports_in_director(self):
        self.versions({"Alpha": {"validated": [1]}})
        self.assertEqual(NR.resolve_mode(self.project, "auto"), "report")
        (self.project / "editing").mkdir()
        (self.project / "editing" / "brief.json").write_text(json.dumps({"mode": "autopilot"}))
        self.assertEqual(NR.resolve_mode(self.project, "auto"), "apply")
        (self.project / "editing" / "brief.json").write_text(json.dumps({"mode": "director"}))
        self.assertEqual(NR.resolve_mode(self.project, "auto"), "report")
        self.assertEqual(NR.resolve_mode(self.project, "off"), "off")



class ProjectBackupRollback(Fake):
    """The SPLICE87 production lifecycle policy: two editorial masters plus their nests stay; the superseded version
    leaves at the first validated revision; the verified pre-retention project copy is the rollback. Opt-in per
    production with `"retention": {"rollback": "project-backup"}` in versions.json."""

    SEQS = [("Show · opening v01", None, []), ("Show · YouTube master v02", None, ["Show · opening v01"]),
            ("Show · Instagram v01", None, []), ("Show · Instagram master v01", None, ["Show · Instagram v01"]),
            ("Show · Instagram v02", None, []), ("Show · Instagram master v02", None, ["Show · Instagram v02"]),
            ("Reel 02 • Your Move • V04", None, [])]
    FILMS = {"Show · YouTube master": {"validated": [2]}, "Show · opening": {"validated": [1]},
             "Show · Instagram master": {"validated": [1, 2]}, "Show · Instagram": {"validated": [1, 2]}}

    def test_the_superseded_version_and_its_nest_leave_at_the_first_revision(self):
        self.seed(self.SEQS, active="Show · YouTube master v02")
        self.versions(self.FILMS, rollback="project-backup")
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.deleted(), ["Show · Instagram master v01", "Show · Instagram v01"])   # parent first
        self.assertEqual(self.remaining(), sorted(n for n, *_ in self.SEQS if "v01" not in n or "opening" in n))
        self.assertTrue(rep["readback"]["ok"])
        self.assertTrue(Path(rep["backup"]).is_file(), "the verified project copy is the rollback")
        kept = self.kept(rep)
        self.assertIn("(current)", kept["Show · opening v01"])
        self.assertIn("no versions.json film record", kept["Reel 02 • Your Move • V04"])

    def test_without_the_policy_the_previous_version_stays_as_the_rollback(self):
        self.seed(self.SEQS, active="Show · YouTube master v02")
        self.versions(self.FILMS)
        rc, rep, err = self.cli("plan")
        self.assertEqual((rc, rep["remove"]), (0, []), err)
        self.assertIn("(rollback)", self.kept(rep)["Show · Instagram master v01"])
        rc, rep, err = self.cli("plan", "--keep", "1")
        self.assertEqual(rc, 1, err)
        self.assertIn("at least 2", err)

    def test_an_unverified_new_version_retires_nothing(self):
        self.seed(self.SEQS, active="Show · YouTube master v02")
        self.versions(dict(self.FILMS, **{"Show · Instagram master": {"validated": [1]},
                                          "Show · Instagram": {"validated": [1]}}), rollback="project-backup")
        rc, rep, err = self.cli("apply")
        self.assertEqual((rc, self.deleted()), (0, []), err)
        self.assertIn("version not recorded", self.kept(rep)["Show · Instagram master v02"])

    def test_approved_and_active_versions_still_stay(self):
        self.seed(self.SEQS, active="Show · YouTube master v02")
        self.versions(dict(self.FILMS, **{"Show · Instagram master": {"validated": [1, 2], "approved": "v01"}}),
                      rollback="project-backup")
        rc, rep, err = self.cli("apply")
        self.assertEqual((rc, self.deleted()), (0, []), err)
        kept = self.kept(rep)
        self.assertIn("approved", kept["Show · Instagram master v01"])
        self.assertIn("Show · Instagram v01", kept)          # its nest (and film-level approval names v01 for every film)

    def test_the_active_sequence_stays(self):
        self.seed(self.SEQS, active="Show · Instagram master v01")
        self.versions(self.FILMS, rollback="project-backup")
        rc, rep, err = self.cli("apply")
        self.assertEqual((rc, self.deleted()), (0, []), err)
        self.assertIn("active", self.kept(rep)["Show · Instagram master v01"])
        self.assertIn("nested in a kept sequence", self.kept(rep)["Show · Instagram v01"])

    def test_an_older_version_whose_master_is_gone_is_still_superseded(self):
        self.seed(self.SEQS, active="Show · YouTube master v02")
        self.versions(self.FILMS, rollback="project-backup")
        doc = json.loads((self.project / ".film-editor" / "versions.json").read_text())
        for key in ("Show · Instagram master", "Show · Instagram"):
            os.remove(doc["films"][key]["versions"]["v01"]["validated"]["master"])
        rc, rep, err = self.cli("apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.deleted(), ["Show · Instagram master v01", "Show · Instagram v01"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
