#!/usr/bin/env python3
"""LICENSES/registry.json: every backend, backend dependency and shipped asset has a licence and provenance entry, the
check fails when one does not, nothing unverified is dressed up as known, and a build receipt carries the source,
licence and provenance of the assets it used. No application, no network (the registry is read, never refreshed).

    python3 tests/test_licences.py
"""
import copy
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
sys.path.insert(0, str(SKILL / "tests"))
from fe_testkit import ModuleEnv  # noqa: E402
import backend_plan as bp  # noqa: E402
import build_receipt as br  # noqa: E402
import independent_build as ib  # noqa: E402
import licences as L  # noqa: E402
import model_provenance as MP  # noqa: E402
import whisper_local  # noqa: E402

ENV = ModuleEnv.temp_home(prefix="fe-licences-home-")
ENV.install(globals())
# Entries whose licence is not known. This set may only shrink: verifying one means updating it here, and adding an
# unverified entry is a deliberate act that shows up in review.
UNVERIFIED = {"whisper-models", "local-vlm-server", "system-fonts"}


def registry():
    return copy.deepcopy(L.load_registry())


def manifests():
    return {m["id"]: m for m in bp.load_manifests().values()}


class TheRegistry(unittest.TestCase):
    def test_the_shipped_registry_passes_its_own_check(self):
        self.assertEqual(L.check(), [])
        r = subprocess.run([sys.executable, str(SKILL / "scripts" / "licences.py"), "check"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_every_backend_and_every_dependency_of_every_backend_has_an_entry(self):
        reg = registry()
        entries = {e["id"]: e for e in reg["entries"]}
        self.assertEqual(set(reg["backends"]), set(manifests()))
        for bid, m in manifests().items():
            names = {n for ref in reg["backends"][bid]["uses"] for n in entries[ref].get("dependency_names", [])}
            self.assertTrue(reg["backends"][bid]["uses"], bid)
            for dep in m["dependencies"]:
                self.assertIn(dep["name"], names, (bid, dep["name"]))

    def test_the_unverified_entries_are_exactly_the_known_gaps_and_none_pretends_otherwise(self):
        got = {e["id"] for e in registry()["entries"] if e["licence_status"] == "unverified"}
        self.assertEqual(got, UNVERIFIED)
        for e in registry()["entries"]:
            if e["licence_status"] == "unverified":
                self.assertEqual(e["licence"], "unverified", e["id"])
                self.assertTrue(e["note"].strip(), e["id"])
            else:
                self.assertNotEqual(e["licence"], "unverified", e["id"])
                self.assertTrue(e["evidence"], e["id"])
        self.assertEqual({r["id"] for r in L.unverified()}, UNVERIFIED)

    def test_the_engines_named_in_this_work_have_the_licences_their_upstream_files_state(self):
        by_id = {e["id"]: e for e in registry()["entries"]}
        for eid, spdx in (("fablecut-app", "MIT"), ("kdenlive", "GPL-2.0-only AND GPL-3.0-only AND GPL-3.0-or-later"),
                          ("mlt", "LGPL-2.1-or-later"),
                          ("natural-earth", None), ("font-barlow", "OFL-1.1"), ("font-ibm-plex-mono", "OFL-1.1")):
            self.assertEqual(by_id[eid]["licence_status"], "verified", eid)
            if spdx:
                self.assertEqual(by_id[eid]["spdx"], spdx, eid)
        self.assertEqual(by_id["adobe-premiere-pro"]["licence_status"], "documented")
        self.assertIn("not bundled", by_id["adobe-premiere-pro"]["licence"])

    def test_verified_external_licences_do_not_make_vendor_software_or_osm_bundleable(self):
        by_id = {e["id"]: e for e in registry()["entries"]}
        for eid in ("adobe-after-effects", "adobe-illustrator", "adobe-media-encoder", "adobe-photoshop",
                    "apple-system-frameworks", "openstreetmap-data"):
            with self.subTest(entry=eid):
                entry = by_id[eid]
                self.assertEqual(entry["licence_status"], "verified")
                self.assertEqual(entry["distribution"], "not-bundled")
                self.assertTrue(L.entry_problems(dict(entry, distribution="bundled")))
        self.assertEqual(by_id["openstreetmap-data"]["spdx"], "ODbL-1.0")

    def test_upstream_model_defaults_and_llama_cpp_are_individually_recorded(self):
        by_id = {e["id"]: e for e in registry()["entries"]}
        for eid in ("llama-cpp", "whisper-large-v3-turbo-ggml", "silero-vad-v5.1.2-ggml"):
            with self.subTest(entry=eid):
                entry = by_id[eid]
                self.assertEqual((entry["licence_status"], entry["spdx"], entry["distribution"]),
                                 ("verified", "MIT", "user-supplied"))
        self.assertIn(Path(whisper_local.DEFAULT_MODEL).name, by_id["whisper-large-v3-turbo-ggml"]["name"])
        self.assertIn(Path(whisper_local.DEFAULT_VAD_MODEL).name, by_id["silero-vad-v5.1.2-ggml"]["name"])

    def test_kdenlive_is_per_file_gpl_and_mlt_is_lgpl_or_later_with_some_gpl_modules(self):
        by_id = {e["id"]: e for e in registry()["entries"]}
        self.assertEqual(by_id["kdenlive"]["licence"],
                         "GPL (per-file, REUSE: GPL-2.0-only/GPL-3.0-only/GPL-3.0-or-later)")
        self.assertEqual(by_id["mlt"]["licence"], "LGPL-2.1-or-later; some modules GPL")
        for eid in ("kdenlive", "mlt"):
            self.assertEqual(by_id[eid]["distribution"], "not-bundled", "copyleft stays on the user's machine")
        manifest = (SKILL / "references" / "backends" / "kdenlive-mlt.json").read_text()
        self.assertIn("LGPL-2.1-or-later; some modules GPL", manifest)
        self.assertIn("GPL-2.0-only/GPL-3.0-only/GPL-3.0-or-later", manifest)

    def test_every_bundled_entry_is_known_and_on_the_redistributable_list(self):
        bundled = [e for e in registry()["entries"] if e["distribution"] == "bundled"]
        self.assertTrue(bundled)
        for e in bundled:
            self.assertIn(e["licence_status"], ("verified", "documented"), e["id"])
            self.assertTrue(set(L.spdx_ids(e["spdx"])) <= L.REDISTRIBUTABLE_SPDX, e["id"])
            self.assertEqual(L.bundled_problems(e, e["id"]), [], e["id"])

    def test_the_kdenlive_manifest_no_longer_says_its_licence_is_unknown(self):
        text = (SKILL / "references" / "backends" / "kdenlive-mlt.json").read_text()
        self.assertNotIn("unverified here", text)
        self.assertNotIn("was not read in the wave reports", text)

    def test_every_shipped_font_and_image_and_asset_is_covered_exactly_once(self):
        reg = registry()
        entries = reg["entries"]
        shipped = L.shipped_files()
        fonts = [f for f in shipped if Path(f).suffix.lower() in (".ttf", ".otf", ".woff", ".woff2")]
        self.assertTrue(fonts)
        for rel in shipped:
            if L._is_asset(rel, reg["bundled_roots"]):
                self.assertEqual(len([e for e in entries if L._covers(e, rel)]), 1, rel)
        for f in fonts:
            self.assertEqual([e["id"] for e in entries if L._covers(e, f)][0].startswith("font-"), True, f)

    def test_adapted_third_party_styles_keep_their_notice(self):
        reg = registry()
        lemo = next(e for e in reg["entries"] if e["id"] == "lemo-opuscar-styles")
        self.assertEqual(len(lemo["covers"]), 11)
        for rel in lemo["covers"]:
            self.assertTrue((SKILL / rel).is_file(), rel)
        self.assertIn("Lemo-Opuscar", (SKILL / "LICENSES" / "THIRD-PARTY.md").read_text())
        for original in ("map-explainer", "double-exposure", "vintage-collage"):
            rel = f"references/creative-lab/styles/{original}.json"
            self.assertEqual([e["id"] for e in reg["entries"] if L._covers(e, rel)], ["splice87-original"])


class TheCheckFails(unittest.TestCase):
    """Each way the skill could stop being independently distributable is caught by name."""

    def problems(self, reg=None, ms=None, files=None):
        return L.check(reg if reg is not None else registry(), ms if ms is not None else manifests(),
                       files if files is not None else [], root=SKILL)

    def test_a_backend_without_an_entry_fails(self):
        reg = registry()
        del reg["backends"]["fablecut"]
        self.assertTrue(any("backend fablecut: no licence entries" in p for p in self.problems(reg)))

    def test_a_new_backend_manifest_fails_until_it_is_registered(self):
        ms = manifests()
        ms["new-engine"] = {"id": "new-engine", "dependencies": []}
        self.assertTrue(any("backend new-engine" in p for p in self.problems(ms=ms)))

    def test_a_dependency_nobody_covers_fails(self):
        ms = manifests()
        ms["fablecut"] = copy.deepcopy(ms["fablecut"])
        ms["fablecut"]["dependencies"].append({"name": "mystery-codec", "required": False, "detect": {}, "licence": "?"})
        self.assertTrue(any("mystery-codec" in p for p in self.problems(ms=ms)))

    def test_a_backend_that_names_a_missing_entry_fails(self):
        reg = registry()
        reg["backends"]["kdenlive-mlt"]["uses"].append("nope")
        self.assertTrue(any("'nope', which has no registry entry" in p for p in self.problems(reg)))

    def test_a_registered_backend_with_no_manifest_fails(self):
        reg = registry()
        reg["backends"]["ghost"] = {"uses": ["ffmpeg"]}
        self.assertTrue(any("ghost" in p and "no manifest" in p for p in self.problems(reg)))

    def test_an_uncovered_asset_fails_wherever_it_is(self):
        files = ["docs/branding/new-logo.png", "scripts/stray-font.ttf", "references/beep.wav", "scripts/ok.py",
                 "assets/studio/studio.css"]
        got = self.problems(files=files)
        self.assertEqual(sorted(p.split()[1].rstrip(":") for p in got if p.startswith("asset ")), ["references/beep.wav",
                                                                                        "scripts/stray-font.ttf"])
        reg = registry()
        reg["bundled_roots"].append("references/new-pack")
        self.assertTrue(any("references/new-pack/whatever.json" in p
                            for p in self.problems(reg, files=["references/new-pack/whatever.json"])))

    def test_an_asset_covered_twice_fails(self):
        reg = registry()
        next(e for e in reg["entries"] if e["id"] == "font-barlow")["covers"].append("assets/**")
        self.assertTrue(any("covered by more than one entry" in p
                            for p in self.problems(reg, files=["assets/studio/studio.css"])))

    def test_entries_cannot_claim_what_they_do_not_know(self):
        for edit, needle in (
            (lambda e: e.update(licence="MIT"), "must be 'unverified'"),
            (lambda e: e.pop("note"), "needs a note"),
            (lambda e: e.update(licence_status="maybe"), "licence_status must be one of"),
        ):
            reg = registry()
            edit(next(e for e in reg["entries"] if e["id"] == "whisper-models"))
            self.assertTrue(any(needle in p for p in self.problems(reg)), needle)
        reg = registry()
        entry = next(e for e in reg["entries"] if e["id"] == "node")
        entry["evidence"] = []
        self.assertTrue(any("evidence" in p for p in self.problems(reg)))
        reg = registry()
        next(e for e in reg["entries"] if e["id"] == "node")["licence"] = "unverified"
        self.assertTrue(any("contradicts" in p for p in self.problems(reg)))

    def bundled(self, **edit):
        reg = registry()
        entry = next(e for e in reg["entries"] if e["id"] == "lemo-opuscar-styles")
        entry.update(edit)
        return self.problems(reg)

    def test_a_bundled_entry_with_an_unverified_licence_is_refused(self):
        probs = self.bundled(licence="unverified", licence_status="unverified", note="not known")
        self.assertTrue(any("only a verified or documented licence may ship" in p for p in probs), probs)

    def test_a_bundled_entry_must_use_a_redistributable_licence(self):
        for licence, spdx in (("GPL-3.0", "GPL-3.0-only"), ("AGPL-3.0", "AGPL-3.0-only"), ("CC-BY-NC-4.0", "CC-BY-NC-4.0"),
                              ("proprietary, all rights reserved", "LicenseRef-proprietary"),
                              ("LGPL-2.1", "LGPL-2.1-only")):
            probs = self.bundled(licence=licence, spdx=spdx)
            self.assertTrue(any("not on the redistributable list" in p for p in probs), (licence, probs))
        probs = self.bundled(licence="MIT, or GPL-3.0 at your option", spdx="MIT")
        self.assertTrue(any("may not be redistributed" in p for p in probs), probs)
        probs = self.bundled(spdx=None)
        self.assertTrue(any("names no SPDX identifier" in p for p in probs), probs)
        probs = self.bundled(spdx="MIT AND GPL-2.0-only")
        self.assertTrue(any("GPL-2.0-only" in p and "redistributable" in p for p in probs), probs)

    def test_the_permissive_font_cc0_public_domain_and_cc_by_licences_are_accepted(self):
        for licence, spdx in (("MIT", "MIT"), ("Apache-2.0", "Apache-2.0"), ("BSD-3-Clause", "BSD-3-Clause"),
                              ("SIL Open Font License 1.1", "OFL-1.1"), ("CC0-1.0", "CC0-1.0"),
                              ("public domain", "public-domain")):
            self.assertEqual([p for p in self.bundled(licence=licence, spdx=spdx) if "lemo-opuscar" in p], [], licence)

    def test_cc_by_is_accepted_only_with_its_attribution(self):
        without = self.bundled(licence="CC-BY-4.0", spdx="CC-BY-4.0", attribution="")
        self.assertTrue(any("needs its attribution" in p for p in without), without)
        ok = self.bundled(licence="CC-BY-4.0", spdx="CC-BY-4.0", attribution="Photo by A. Author, CC BY 4.0")
        self.assertEqual([p for p in ok if "lemo-opuscar" in p], [])

    def test_a_non_bundled_entry_is_not_held_to_the_list_but_may_not_cover_a_shipped_asset(self):
        reg = registry()
        kdenlive = next(e for e in reg["entries"] if e["id"] == "kdenlive")
        self.assertEqual(L.entry_problems(kdenlive), [], "copyleft is fine when the user installs it")
        kdenlive["covers"] = ["assets/**/*.png"]
        reg["entries"] = [e for e in reg["entries"] if e["id"] != "splice87-original"] + [
            {**next(e for e in registry()["entries"] if e["id"] == "splice87-original"), "exclude": ["assets/**/*.png"]}]
        probs = self.problems(reg, files=["assets/adobe/x/icon.png"])
        self.assertTrue(any("not bundled" in p and "kdenlive" in p for p in probs), probs)

    def test_a_bundled_font_needs_its_licence_file_and_the_file_must_exist(self):
        reg = registry()
        barlow = next(e for e in reg["entries"] if e["id"] == "font-barlow")
        del barlow["licence_files"]
        self.assertTrue(any("keeps its licence file" in p for p in self.problems(reg)))
        barlow["licence_files"] = ["docs/branding/fonts/barlow/MISSING.txt"]
        self.assertTrue(any("MISSING.txt is missing" in p for p in self.problems(reg)))

    def test_a_duplicate_id_and_a_missing_notice_fail(self):
        reg = registry()
        reg["entries"].append(copy.deepcopy(reg["entries"][0]))
        self.assertTrue(any("listed twice" in p for p in self.problems(reg)))
        reg = registry()
        next(e for e in reg["entries"] if e["id"] == "lemo-opuscar-styles")["notice_contains"] = "Not In The Notice"
        self.assertTrue(any("does not carry its notice" in p for p in self.problems(reg)))

    def test_the_command_exits_one_on_a_broken_registry(self):
        d = Path(tempfile.mkdtemp(prefix="fe-lic-"))
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        reg = registry()
        del reg["backends"]["fablecut"]
        (d / "registry.json").write_text(json.dumps(reg))
        with mock.patch.object(L, "REGISTRY", d / "registry.json"), mock.patch.object(sys, "stdout"):
            self.assertEqual(L.main(["check"]), 1)
        (d / "registry.json").write_text("{not json")
        with mock.patch.object(L, "REGISTRY", d / "registry.json"), mock.patch.object(sys, "stderr"):
            self.assertEqual(L.main(["check"]), 2)

    def test_globs_cross_folders_only_with_two_stars(self):
        self.assertTrue(L._glob("assets/**").match("assets/a/b/c.png"))
        self.assertTrue(L._glob("assets/*.css").match("assets/x.css"))
        self.assertFalse(L._glob("assets/*.css").match("assets/sub/x.css"))
        self.assertTrue(L._glob("a/**/c").match("a/c"))
        self.assertTrue(L._glob("a/**/c").match("a/b/b2/c"))
        self.assertFalse(L._glob("assets/**").match("assetsx/a"))


PRODUCTION = {
    "width": 640, "height": 360, "rate": {"numerator": 30, "denominator": 1},
    "tracks": [{"id": "V1", "kind": "video"}, {"id": "V2", "kind": "video"}, {"id": "A1", "kind": "audio"}],
    "media": [
        {"id": "camera", "file": "source.mov", "kind": "video", "sha256": sha256(b"").hexdigest(),
         "provenance": {"class": "original", "source": "the director's camera, 2026-11", "licence": "all rights the director's"}},
        {"id": "music", "file": "music.wav", "kind": "audio", "sha256": sha256(b"m").hexdigest(),
         "provenance": {"class": "adapted"}},
        {"id": "unused", "file": "x.png", "kind": "image", "sha256": sha256(b"x").hexdigest()},
    ],
    "clips": [{"id": "first", "track": "V1", "media": "camera", "start_frame": 0, "duration_frames": 30}],
    "titles": [{"id": "t1", "track": "V2", "text": "Hello", "start_frame": 0, "duration_frames": 30, "font": "Barlow",
                "entrance": {"type": "fade", "duration": 0.3}, "exit": {"type": "fade", "duration": 0.3}},
               {"id": "t2", "track": "V2", "text": "Bye", "start_frame": 30, "duration_frames": 30, "font": "Mystery Sans",
                "entrance": {"type": "fade", "duration": 0.3}, "exit": {"type": "fade", "duration": 0.3}}],
    "music": {"id": "song", "track": "A1", "media": "music", "start_frame": 0, "duration_frames": 30},
}


class PerProduction(unittest.TestCase):
    def test_only_the_assets_a_build_uses_are_recorded_with_what_the_production_said(self):
        rows = {a["id"]: a for a in L.asset_records(PRODUCTION)}
        self.assertEqual(set(rows), {"camera", "music"}, "an unused asset is not a build input")
        cam = rows["camera"]
        self.assertEqual((cam["source"], cam["licence"], cam["provenance_class"], cam["status"]),
                         ("the director's camera, 2026-11", "all rights the director's", "original", "recorded"))
        self.assertEqual(cam["sha256"], sha256(b"").hexdigest())
        song = rows["music"]
        self.assertEqual((song["source"], song["licence"], song["status"]), ("unverified", "unverified", "unverified"))
        self.assertEqual(song["missing"], ["source", "licence"])
        self.assertEqual(song["provenance_class"], "adapted")

    def test_nothing_is_filled_in_for_an_asset_that_recorded_nothing(self):
        doc = copy.deepcopy(PRODUCTION)
        doc["media"][0].pop("provenance")
        got = {a["id"]: a for a in L.asset_records(doc)}["camera"]
        self.assertEqual((got["source"], got["licence"], got["provenance_class"], got["status"]),
                         ("unverified",) * 4)
        self.assertEqual(got["missing"], ["class", "source", "licence"])

    def test_fonts_say_bundled_or_system_and_a_system_font_is_unverified(self):
        got = {f["family"]: f for f in L.font_records(PRODUCTION)}
        self.assertEqual((got["Barlow"]["source"], got["Barlow"]["licence_status"]), ("bundled", "verified"))
        self.assertEqual(got["Barlow"]["licence"], "SIL Open Font License 1.1")
        self.assertEqual((got["Mystery Sans"]["source"], got["Mystery Sans"]["licence"]), ("system", "unverified"))

    def test_the_build_provenance_block_names_engines_assets_fonts_and_the_registry_digest(self):
        block = L.build_provenance(PRODUCTION, "kdenlive-mlt")
        self.assertEqual(block["schema"], L.PROVENANCE_SCHEMA)
        self.assertEqual({e["id"] for e in block["engines"]}, {"kdenlive", "mlt", "ffmpeg"})
        self.assertEqual(block["registry"]["sha256"], sha256((SKILL / "LICENSES" / "registry.json").read_bytes()).hexdigest())
        self.assertEqual(block["summary"], {"assets": 2, "assets_unverified": 1, "engines_unverified": 0,
                                            "fonts_unverified": 1, "models": 0, "models_unverified": 0,
                                            "models_unrecorded": 0})
        self.assertEqual(block["models"], [], "without the production root no analysis model is claimed")
        self.assertTrue(any("1 of 2 assets" in w for w in L.provenance_warnings(block)))
        self.assertEqual(len(L.provenance_refusals(block)), 1)
        self.assertIn("asset music", L.provenance_refusals(block)[0])

    def test_an_engine_whose_licence_is_unverified_is_reported_and_refuses_when_required(self):
        block = L.build_provenance(PRODUCTION, "premiere-native")
        self.assertEqual(block["summary"]["engines_unverified"], 0)
        reg = registry()
        reg["backends"]["fablecut"]["uses"].append("local-vlm-server")
        block = L.build_provenance(PRODUCTION, "fablecut", registry=reg)
        self.assertEqual(block["summary"]["engines_unverified"], 1)
        self.assertTrue(any("User-selected vision-language model and server" in r for r in L.provenance_refusals(block)))

    def test_an_unknown_backend_is_an_unverified_engine_not_a_crash(self):
        block = L.build_provenance(PRODUCTION, "somewhere-else")
        self.assertEqual(block["summary"]["engines_unverified"], 1)

    def test_the_command_lists_assets_and_exits_zero(self):
        d = Path(tempfile.mkdtemp(prefix="fe-lic-prod-"))
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        (d / "p.json").write_text(json.dumps(PRODUCTION))
        r = subprocess.run([sys.executable, str(SKILL / "scripts" / "licences.py"), "assets", "--production",
                            str(d / "p.json"), "--backend", "fablecut", "--json"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual({a["id"] for a in json.loads(r.stdout)["assets"]}, {"camera", "music"})

    def test_a_receipt_keeps_the_provenance_block_it_is_given(self):
        block = L.build_provenance(PRODUCTION, "fablecut")
        r = br.run([sys.executable, "-c", "pass"], "fablecut", interval=0.05, sample=lambda: {},
                   tree=lambda pid: None, free_pct=lambda: None, group=lambda pid: [], provenance=block)
        self.assertEqual(r["provenance"], block)
        plain = br.run([sys.executable, "-c", "pass"], "fablecut", interval=0.05, sample=lambda: {},
                       tree=lambda pid: None, free_pct=lambda: None, group=lambda pid: [])
        self.assertNotIn("provenance", plain)

    def test_the_premiere_adapter_records_provenance_and_an_unreadable_registry_is_said_not_hidden(self):
        from backends import premiere_native as pn
        self.assertEqual(pn._provenance(PRODUCTION, "default")["summary"]["assets"], 2)
        with mock.patch.object(L, "REGISTRY", Path("/nonexistent/registry.json")):
            got = pn._provenance(PRODUCTION, "default")
        self.assertIn("error", got)
        self.assertNotIn("summary", got)


def synthetic_model(folder, name="ggml-synthetic.bin", data=b"synthetic ggml bytes", declared=None):
    path = Path(folder) / name
    path.write_bytes(data)
    if declared is not None:
        Path(str(path) + ".provenance.json").write_text(json.dumps(declared))
    return path


def transcript(project, name, model, sha=None):
    folder = Path(project) / ".film-editor" / "transcripts"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps({"_model": model, **({"_model_sha256": sha} if sha else {}),
                                                     "transcription": []}))


class ModelProvenance(unittest.TestCase):
    """Whisper/ggml models and local VLM endpoints: recorded per production like system fonts, never verified."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-lic-models-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.project = self.tmp / "film"
        self.project.mkdir()

    def test_a_model_record_has_name_size_and_sha256_and_no_machine_path(self):
        data = b"synthetic ggml bytes"
        rec = MP.model_record(synthetic_model(self.tmp, data=data))
        self.assertEqual((rec["file"], rec["size"], rec["sha256"]), ("ggml-synthetic.bin", len(data),
                                                                    sha256(data).hexdigest()))
        self.assertEqual((rec["source"], rec["licence"], rec["licence_status"], rec["status"]),
                         ("user-supplied, unverified", "unverified", "unverified", "recorded"))
        self.assertEqual(rec["registry_entry"], "whisper-models")
        self.assertNotIn(str(self.tmp), json.dumps(rec))

    def test_a_declared_source_and_licence_is_kept_and_still_unverified(self):
        path = synthetic_model(self.tmp, declared={"source": "a named release page", "licence": "MIT (as declared)"})
        rec = MP.model_record(path)
        self.assertEqual((rec["source"], rec["licence"], rec["declared"]), ("a named release page", "MIT (as declared)", True))
        self.assertEqual(rec["licence_status"], "unverified", "a declaration is not a verification")

    def test_a_missing_model_file_is_unrecorded_not_invented(self):
        rec = MP.model_record(self.tmp / "absent.bin")
        self.assertEqual(rec["status"], "unrecorded")
        self.assertEqual(rec["missing"], ["size", "sha256"])

    def test_the_hash_is_reused_while_the_file_is_unchanged(self):
        path = synthetic_model(self.tmp)
        MP.note(self.project, MP.model_record(path, project=self.project), "transcribe")
        with mock.patch.object(MP, "_sha256", side_effect=AssertionError("re-hashed")):
            self.assertEqual(MP.model_record(path, project=self.project)["sha256"], sha256(path.read_bytes()).hexdigest())

    def test_an_endpoint_record_keeps_only_scheme_host_and_port(self):
        self.assertEqual(MP.endpoint_identity("http://user:secret-token@127.0.0.1:8080/v1/chat?api_key=k#x"),
                         "http://127.0.0.1:8080")
        self.assertEqual(MP.endpoint_identity("https://LOCALHOST/v1"), "https://localhost:443")
        self.assertEqual(MP.endpoint_identity("127.0.0.1:9000"), "http://127.0.0.1:9000")
        rec = MP.endpoint_record("http://user:secret-token@127.0.0.1:8080/?token=t", "/private/models/vlm-q4.gguf")
        self.assertNotIn("secret", json.dumps(rec))
        self.assertNotIn("token", json.dumps(rec))
        self.assertEqual((rec["endpoint"], rec["model"], rec["source"], rec["status"]),
                         ("http://127.0.0.1:8080", "vlm-q4.gguf", "user-supplied, unverified", "recorded"))
        self.assertEqual(MP.endpoint_record("http://127.0.0.1:8080", "org/vision-7b")["model"], "org/vision-7b")
        unreported = MP.endpoint_record("http://127.0.0.1:8080")
        self.assertEqual((unreported["model"], unreported["model_reported"]), (None, False))

    def test_the_ledger_keeps_a_declaration_across_later_uses(self):
        path = synthetic_model(self.tmp)
        rec = MP.note(self.project, MP.model_record(path), "transcribe")
        MP.declare(self.project, rec["id"], source="the director's download", licence="as stated upstream")
        again = MP.note(self.project, MP.model_record(path), "song_manifest")
        self.assertEqual((again["source"], again["licence"], again["declared"]),
                         ("the director's download", "as stated upstream", True))
        self.assertEqual(again["used_by"], ["transcribe", "song_manifest"])
        self.assertEqual(len(MP.load(self.project)["entries"]), 1)

    def test_the_build_provenance_block_carries_the_models_the_production_used(self):
        path = synthetic_model(self.tmp)
        rec = MP.note(self.project, MP.model_record(path), "transcribe")
        MP.note(self.project, MP.endpoint_record("http://127.0.0.1:8080", "vision-7b"), "vlm_client")
        transcript(self.project, "a", path.name, rec["sha256"])
        block = L.build_provenance(PRODUCTION, "kdenlive-mlt", project=self.project)
        self.assertEqual({m["kind"] for m in block["models"]}, {"whisper-model", "vlm-endpoint"})
        self.assertTrue(all("mtime_ns" not in m for m in block["models"]))
        self.assertEqual((block["summary"]["models"], block["summary"]["models_unverified"],
                          block["summary"]["models_unrecorded"]), (2, 2, 0))
        # recorded but unverified: a warning, like a system font, never a refusal
        self.assertTrue(any("2 analysis model(s)" in w for w in L.provenance_warnings(block)))
        self.assertFalse(any("whisper-model" in r or "vlm-endpoint" in r for r in L.provenance_refusals(block)))

    def test_a_transcript_whose_model_was_never_recorded_refuses_when_required(self):
        transcript(self.project, "legacy", "ggml-old.bin")
        block = L.build_provenance(PRODUCTION, "kdenlive-mlt", project=self.project)
        self.assertEqual(block["summary"]["models_unrecorded"], 1)
        self.assertTrue(any("whisper-model ggml-old.bin" in r and "not recorded" in r
                            for r in L.provenance_refusals(block)))
        self.assertTrue(any("no provenance record" in w for w in L.provenance_warnings(block)))
        # a transcript made by a recorded model (same hash) is covered
        path = synthetic_model(self.tmp)
        rec = MP.note(self.project, MP.model_record(path), "transcribe")
        transcript(self.project, "new", "renamed.bin", rec["sha256"])
        block = L.build_provenance(PRODUCTION, "kdenlive-mlt", project=self.project)
        self.assertEqual(block["summary"]["models_unrecorded"], 1, "only the legacy transcript is unrecorded")

    def test_a_cached_only_legacy_production_is_cleared_by_declaring_its_model(self):
        # transcripts made before recording existed: no ledger at all, the model name only
        transcript(self.project, "a", "ggml-legacy.bin")
        transcript(self.project, "b", "ggml-legacy.bin")
        block = L.build_provenance(PRODUCTION, "kdenlive-mlt", project=self.project)
        self.assertEqual(block["summary"]["models_unrecorded"], 1)
        with self.assertRaises(ValueError):
            MP.declare(self.project, "whisper-model:nothing-here", source="s")
        with self.assertRaises(ValueError):
            MP.declare(self.project, file="ggml-legacy.bin", sha256="not-a-hash", source="s")
        # by name and hash, when the file is no longer at hand
        digest = sha256(b"legacy weights").hexdigest()
        e = MP.declare(self.project, file="ggml-legacy.bin", sha256=digest, source="the director's download")
        self.assertEqual((e["file"], e["sha256"], e["status"], e["source"], e["licence_status"]),
                         ("ggml-legacy.bin", digest, "recorded", "the director's download", "unverified"))
        block = L.build_provenance(PRODUCTION, "kdenlive-mlt", project=self.project)
        self.assertEqual(block["summary"]["models_unrecorded"], 0)
        self.assertFalse(any("whisper-model" in r for r in L.provenance_refusals(block)))

    def test_declare_by_model_path_creates_the_entry_from_the_file(self):
        path = synthetic_model(self.tmp, name="ggml-legacy.bin", data=b"legacy weights")
        transcript(self.project, "a", "ggml-legacy.bin")
        r = subprocess.run([sys.executable, str(SKILL / "scripts" / "model_provenance.py"), "declare", "--project",
                            str(self.project), "--model", str(path), "--licence", "as the release page states"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        e = json.loads(r.stdout)
        self.assertEqual((e["size"], e["sha256"], e["licence"], e["declared"], e["used_by"]),
                         (len(b"legacy weights"), sha256(b"legacy weights").hexdigest(), "as the release page states",
                          True, ["declare"]))
        self.assertEqual(L.build_provenance(PRODUCTION, "kdenlive-mlt", project=self.project)
                         ["summary"]["models_unrecorded"], 0)
        with self.assertRaises(ValueError):
            MP.declare(self.project, model=self.tmp / "absent.bin", source="s")

    def test_an_unreadable_ledger_is_named_and_the_rest_of_the_block_is_kept(self):
        (self.project / ".film-editor").mkdir()
        (self.project / ".film-editor" / "model_provenance.json").write_text("{not json")
        block = L.build_provenance(PRODUCTION, "kdenlive-mlt", project=self.project)
        self.assertEqual(block["summary"]["assets"], 2, "assets, engines and fonts are still recorded")
        self.assertEqual({e["id"] for e in block["engines"]}, {"kdenlive", "mlt", "ffmpeg"})
        self.assertEqual(block["models"], [])
        self.assertIn("model provenance ledger unreadable", block["models_error"])
        self.assertTrue(any("model provenance ledger unreadable" in w for w in L.provenance_warnings(block)))
        self.assertFalse(any("licence registry" in w for w in L.provenance_warnings(block)))
        self.assertTrue(any("model provenance ledger unreadable" in r for r in L.provenance_refusals(block)))
        got, warns, refusals = ib.provenance_of(PRODUCTION, "kdenlive-mlt", "default", self.project)
        self.assertIsNotNone(got)
        self.assertTrue(any("model provenance ledger unreadable" in w for w in warns))

    def test_the_command_lists_the_models_with_a_project(self):
        MP.note(self.project, MP.endpoint_record("http://127.0.0.1:8080", "vision-7b"), "vlm_client")
        (self.tmp / "p.json").write_text(json.dumps(PRODUCTION))
        r = subprocess.run([sys.executable, str(SKILL / "scripts" / "licences.py"), "assets", "--production",
                            str(self.tmp / "p.json"), "--project", str(self.project), "--json"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([m["endpoint"] for m in json.loads(r.stdout)["models"]], ["http://127.0.0.1:8080"])
        r = subprocess.run([sys.executable, str(SKILL / "scripts" / "model_provenance.py"), "show", "--project",
                            str(self.project)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("user-supplied, unverified", r.stdout)


class BuildReceipts(unittest.TestCase):
    """cmd_build / cmd_check end to end with the measured steps replaced: provenance reaches the receipts."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-lic-build-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.src, self.project, self.out = self.tmp / "src", self.tmp / "film", self.tmp / "out"
        for d in (self.src, self.project, self.out):
            d.mkdir()
        (self.src / "source.mov").touch()
        self.doc = {
            "width": 640, "height": 360, "rate": {"numerator": 30, "denominator": 1},
            "tracks": [{"id": "V1", "kind": "video"}, {"id": "V2", "kind": "video"}],
            "media": [{"id": "camera", "file": "source.mov", "kind": "video", "sha256": sha256(b"").hexdigest()}],
            "clips": [{"id": "first", "track": "V1", "media": "camera", "start_frame": 0, "duration_frames": 30}]}
        self.production = self.tmp / "production.json"

    def write(self, provenance=None):
        doc = copy.deepcopy(self.doc)
        if provenance:
            doc["media"][0]["provenance"] = provenance
        self.production.write_text(json.dumps(doc))

    @staticmethod
    def measured(cmd, backend, label, folder, outputs=(), gate=None, version=None):
        path = folder / f"{label}.receipt.json"
        if label == "stage":
            Path(cmd[cmd.index("--out") + 1]).write_text(json.dumps(
                {"ok": True, "artifacts": [str(folder / "timeline.kdenlive")], "media": "original"}))
        receipt = br.run([sys.executable, "-c", "pass"], backend, label=label, interval=0.05, sample=lambda: {},
                         tree=lambda pid: None, free_pct=lambda: None, group=lambda pid: [])
        br.write_atomic(path, receipt)
        return receipt, path

    def run_cli(self, verb, *extra):
        melt = self.tmp / "melt"
        melt.touch()
        argv = [verb, "--production", str(self.production), "--sources", str(self.src), "--backend", "kdenlive-mlt",
                "--project", str(self.project), "--conform", "off", *extra]     # conform has its own tests
        if verb == "build":
            argv += ["--artifacts", str(self.out), "--melt", str(melt)]
        with mock.patch.object(ib, "measured", self.measured), \
                mock.patch.object(ib, "find_melt", return_value=str(melt)), \
                mock.patch.object(ib, "melt_versions", return_value=("26.08.3", "7.43.0")), \
                mock.patch.object(ib, "intent_refusals", return_value=([], [])), \
                mock.patch.object(sys, "stderr"), mock.patch.object(sys, "stdout"):
            return ib.main(argv)

    def result(self):
        return json.loads(sorted(self.out.glob("*/*.result.json"))[-1].read_text())

    def test_a_build_receipt_lists_each_asset_with_source_licence_and_provenance(self):
        self.write({"class": "original", "source": "the director's camera", "licence": "all rights the director's"})
        self.assertEqual(self.run_cli("build"), 0)
        block = self.result()["provenance"]
        self.assertEqual([(a["id"], a["source"], a["licence"], a["provenance_class"]) for a in block["assets"]],
                         [("camera", "the director's camera", "all rights the director's", "original")])
        self.assertEqual({e["id"] for e in block["engines"]}, {"kdenlive", "mlt", "ffmpeg"})
        stage = json.loads(sorted(self.out.glob("*/stage.receipt.json"))[-1].read_text())
        self.assertEqual(stage["provenance"], block, "the measured stage receipt carries the same record")
        self.assertEqual(block["summary"]["assets_unverified"], 0)

    def test_an_asset_with_no_record_is_listed_unverified_and_the_build_still_runs(self):
        self.write()
        self.assertEqual(self.run_cli("build"), 0)
        block = self.result()["provenance"]
        self.assertEqual(block["assets"][0]["status"], "unverified")
        self.assertEqual(block["summary"]["assets_unverified"], 1)

    def test_require_provenance_refuses_before_anything_is_written(self):
        self.write()
        self.assertEqual(self.run_cli("build", "--require-provenance"), 3)
        self.assertEqual(list(self.out.iterdir()), [])
        self.assertFalse((self.project / "editing" / "backend.json").exists(), "not even the backend choice")
        self.write({"class": "original", "source": "s", "licence": "l"})
        self.assertEqual(self.run_cli("build", "--require-provenance"), 0)

    def test_check_reports_the_same_and_refuses_the_same_way(self):
        self.write()
        self.assertEqual(self.run_cli("check"), 0)
        self.assertEqual(self.run_cli("check", "--require-provenance"), 3)

    def test_models_reach_the_receipt_and_an_unrecorded_one_refuses_only_when_required(self):
        self.write({"class": "original", "source": "s", "licence": "l"})
        MP.note(self.project, MP.endpoint_record("http://127.0.0.1:8080", "vision-7b"), "vlm_client")
        self.assertEqual(self.run_cli("build", "--require-provenance"), 0,
                         "a recorded, unverified endpoint does not refuse (system-font policy)")
        self.assertEqual([m["endpoint"] for m in self.result()["provenance"]["models"]], ["http://127.0.0.1:8080"])
        transcript(self.project, "legacy", "ggml-old.bin")
        self.assertEqual(self.run_cli("build", "--name", "draft"), 0, "a build without the strict flag only warns")
        draft = json.loads(next(self.out.glob("*/draft.result.json")).read_text())
        self.assertEqual(draft["provenance"]["summary"]["models_unrecorded"], 1)
        before = sorted(self.out.iterdir())
        self.assertEqual(self.run_cli("build", "--require-provenance", "--name", "strict"), 3)
        self.assertEqual(sorted(self.out.iterdir()), before, "refused before anything is written")
        self.assertEqual(self.run_cli("check", "--require-provenance"), 3)
        self.assertEqual(self.run_cli("check"), 0, "an unrecorded model warns by default, like a system font")

    def test_an_unreadable_registry_is_reported_and_refuses_when_required(self):
        self.write({"class": "original", "source": "s", "licence": "l"})
        with mock.patch.object(L, "REGISTRY", Path("/nonexistent/registry.json")):
            self.assertEqual(self.run_cli("build"), 0)
            self.assertIsNone(self.result()["provenance"])
            self.assertEqual(self.run_cli("build", "--require-provenance", "--name", "second"), 3)


if __name__ == "__main__":
    unittest.main()
