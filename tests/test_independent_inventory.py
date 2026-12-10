#!/usr/bin/env python3
"""Media inventory of independent editor projects (MLT, Kdenlive, FableCut) on tiny synthetic project files, and the
cleanup protection built on it. Temp folders only; no editor application.

    python3 tests/test_independent_inventory.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "scripts" / "independent_inventory.py"
sys.path.insert(0, str(HERE.parent / "scripts"))
import cleanup as C  # noqa: E402
import independent_inventory as II  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-inv-")).resolve()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def file(self, rel, data=b"x"):
        p = self.tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
        return p

    def paths(self, report, role=None):
        return {r["path"] for r in report["references"] if role is None or r["role"] == role}


class Mlt(Base):
    def test_producers_chains_proxies_and_lumas_resolve_against_the_project_folder(self):
        self.file("media/a.mov")
        self.file("media/b.wav")
        self.file("proxy/a.mp4")
        project = self.file("edit/cut.kdenlive", '''<mlt LC_NUMERIC="C"><profile width="64" height="36"/>
          <chain id="c1"><property name="resource">../media/a.mov</property>
            <property name="kdenlive:proxy">../proxy/a.mp4</property>
            <property name="kdenlive:originalurl">../media/a.mov</property></chain>
          <producer id="p2"><property name="resource">../media/b.wav</property></producer>
          <producer id="black"><property name="resource">black</property></producer>
          <producer id="col"><property name="mlt_service">color</property><property name="resource">0xff0000ff</property></producer>
          <producer id="nop"><property name="kdenlive:proxy">-</property></producer>
          <transition id="t"><property name="luma">../media/wipe.pgm</property></transition>
          <tractor id="tr"><track producer="c1"/></tractor></mlt>''')
        report = II.inventory(project)
        media = self.tmp / "media"
        self.assertEqual(report["kind"], "mlt")
        self.assertEqual(self.paths(report), {str(media / "a.mov"), str(media / "b.wav"), str(self.tmp / "proxy/a.mp4"),
                                              str(media / "wipe.pgm")})
        self.assertEqual(self.paths(report, "proxy"), {str(self.tmp / "proxy/a.mp4")})
        self.assertEqual(report["missing"], [str(media / "wipe.pgm")])

    def test_the_document_root_attribute_and_file_urls_and_timewarp(self):
        self.file("lib/clip one.mov")
        project = self.file("edit/cut.mlt", f'''<mlt root="{self.tmp / "lib"}">
          <producer id="a"><property name="resource">clip one.mov</property></producer>
          <producer id="w"><property name="mlt_service">timewarp</property>
            <property name="resource">0.5:clip one.mov</property>
            <property name="warp_resource">file://{self.tmp / "lib" / "clip%20one.mov"}</property></producer>
          <filter id="f"><property name="av.filter">x</property><property name="note">{self.tmp}/lib/still.png</property>
          </filter></mlt>''')
        report = II.inventory(project)
        self.assertEqual(self.paths(report), {str(self.tmp / "lib/clip one.mov"), str(self.tmp / "lib/still.png")})
        self.assertEqual(report["missing"], [str(self.tmp / "lib/still.png")])

    def test_a_nested_sequence_contributes_its_media_and_cycles_end(self):
        self.file("media/inner.mov")
        self.file("edit/inner.mlt", '''<mlt><producer id="i"><property name="resource">../media/inner.mov</property>
          </producer><producer id="back"><property name="resource">outer.mlt</property></producer></mlt>''')
        outer = self.file("edit/outer.mlt", '''<mlt><producer id="n"><property name="resource">inner.mlt</property>
          </producer></mlt>''')
        report = II.inventory(outer)
        self.assertEqual(self.paths(report), {str(self.tmp / "edit/inner.mlt"), str(self.tmp / "media/inner.mov"),
                                              str(self.tmp / "edit/outer.mlt")})
        self.assertFalse(report["missing"])

    def test_an_unreadable_project_or_nested_project_is_an_error(self):
        broken = self.file("edit/broken.mlt", "<mlt><producer>")
        with self.assertRaises(II.InventoryError):
            II.inventory(broken)
        with self.assertRaises(II.InventoryError):
            II.inventory(self.file("edit/other.mlt", "<project/>"))
        outer = self.file("edit/outer.mlt", '<mlt><producer id="n"><property name="resource">broken.mlt</property>'
                                            '</producer></mlt>')
        with self.assertRaises(II.InventoryError):
            II.inventory(outer)
        link = self.tmp / "edit" / "link.kdenlive"
        link.symlink_to(outer)
        with self.assertRaises(II.InventoryError):
            II.inventory(link)
        with self.assertRaises(II.InventoryError):
            II.inventory(self.tmp / "edit" / "absent.mlt")


class ImageSequences(Base):
    def test_every_frame_of_a_printf_or_all_sequence_is_referenced(self):
        frames = [self.file(f"seq/shot_{n:05d}.png") for n in (1, 2, 3)]
        self.file("seq/shot_notes.txt")
        stills = [self.file(f"stills/{n}.JPG") for n in ("a", "b")]
        self.file("stills/c.png")
        project = self.file("edit/cut.kdenlive", '''<mlt>
          <producer id="s"><property name="resource">../seq/shot_%05d.png?begin=2</property></producer>
          <producer id="t"><property name="resource">../seq/shot_%d.png</property></producer>
          <producer id="u"><property name="resource">../stills/.all.jpg</property></producer>
          <producer id="g"><property name="resource">../gone/img_%04d.png</property></producer></mlt>''')
        report = II.inventory(project)
        self.assertEqual(self.paths(report), {str(f) for f in frames + stills} | {str(self.tmp / "gone/img_%04d.png")})
        self.assertEqual(report["missing"], [str(self.tmp / "gone/img_%04d.png")])
        keys, parsed, _, _ = C.independent_refs(project)
        self.assertTrue(parsed)
        for f in frames + stills:
            self.assertTrue(C.keys_of(f) & keys, f)


class FableCut(Base):
    def test_media_sources_resolve_inside_the_editor_media_folder(self):
        self.file("native/editor/media/clip%one.mp4".replace("%", " "))
        project = self.file("native/editor/project.json", json.dumps({
            "media": [{"id": "m_a", "src": "/media/clip%20one.mp4"},
                      {"id": "m_b", "src": "/media/proxies/b.mp4", "proxyOf": "sources/b.mov"},
                      {"id": "m_c", "src": "https://example.invalid/remote.mp4"}],
            "clips": [{"id": "c", "mediaId": "m_a", "name": "clip one"}], "api": "/api/project"}))
        report = II.inventory(project)
        editor = self.tmp / "native" / "editor"
        self.assertEqual(report["kind"], "fablecut")
        self.assertEqual(self.paths(report), {str(editor / "media/clip one.mp4"), str(editor / "media/proxies/b.mp4"),
                                              str(editor / "sources/b.mov")})
        self.assertEqual(self.paths(report, "proxy-of"), {str(editor / "sources/b.mov")})
        self.assertEqual(report["missing"], sorted([str(editor / "media/proxies/b.mp4"), str(editor / "sources/b.mov")]))

    def test_a_project_index_reads_every_saved_project(self):
        index = self.file("native/editor/projects/index.json", json.dumps({"projects": [{"id": "p1"}]}))
        self.file("native/editor/projects/p1.json", json.dumps({"media": [{"src": "/media/a.mp4"}]}))
        self.file("native/editor/projects/sub/p2.json", json.dumps({"media": [{"src": f"{self.tmp}/elsewhere.mov"}]}))
        report = II.inventory(index)
        self.assertEqual(self.paths(report), {str(self.tmp / "native/editor/media/a.mp4"), str(self.tmp / "elsewhere.mov")})
        self.file("native/editor/projects/p3.json", "{not json")
        with self.assertRaises(II.InventoryError):
            II.inventory(index)


class Cli(Base):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True)

    def test_exit_status_reports_missing_media_and_unreadable_projects(self):
        self.file("media/a.mov")
        ok = self.file("ok.mlt", '<mlt><producer id="a"><property name="resource">media/a.mov</property></producer></mlt>')
        out = self.run_cli(ok, "--json")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout)["missing"], [])
        gap = self.file("gap.mlt", '<mlt><producer id="a"><property name="resource">media/gone.mov</property></producer></mlt>')
        out = self.run_cli(gap)
        self.assertEqual(out.returncode, 1)
        self.assertIn("MISSING", out.stdout)
        out = self.run_cli(self.file("bad.mlt", "<mlt>"))
        self.assertEqual(out.returncode, 2)
        self.assertIn("unverified", out.stderr)


class CleanupProtection(Base):
    def test_independent_refs_keys_match_the_referenced_media(self):
        media = self.file("Film/media/a.mov")
        project = self.file("Film/edit/cut.kdenlive", '<mlt><chain id="a"><property name="resource">../media/a.mov'
                                                      '</property></chain></mlt>')
        keys, parsed, error, missing = C.independent_refs(project)
        self.assertTrue(parsed, error)
        self.assertTrue(C.keys_of(media) & keys)
        self.assertEqual(missing, [])
        keys, parsed, error, _ = C.independent_refs(self.file("Film/edit/bad.kdenlive", "<mlt"))
        self.assertFalse(parsed)
        self.assertFalse(keys)

    def test_the_independent_store_is_unverified_only_when_it_is_not_a_real_folder(self):
        store = self.tmp / "Film" / ".film-editor" / "independent"
        store.mkdir(parents=True)
        self.assertTrue(C.independent_refs(store)[1])
        other = self.tmp / "Other" / ".film-editor" / "independent"
        other.parent.mkdir(parents=True)
        other.symlink_to(self.tmp / "missing", target_is_directory=True)
        self.assertFalse(C.independent_refs(other)[1])

    def build(self, artifacts, name="cut_v01"):
        """A build store pointer -> record -> build folder holding a Kdenlive project, as independent_build writes."""
        folder = artifacts / f"{name}-20261210T000000"
        project = folder / "timeline.kdenlive"
        project.parent.mkdir(parents=True, exist_ok=True)
        project.write_text('<mlt><chain id="c"><property name="resource">'
                           f'{self.tmp / "Film" / "media" / "a.mov"}</property></chain></mlt>')
        result = folder / f"{name}.result.json"
        result.write_text(json.dumps({"stage": {"artifacts": [str(project)]}}))
        store = self.tmp / "Film" / ".film-editor" / "independent"
        store.mkdir(parents=True, exist_ok=True)
        (store / f"{name}.json").write_text(json.dumps({"result": str(result), "status": "render-validated"}))
        return store, project

    def test_a_build_store_follows_its_pointers_to_an_out_of_tree_artifacts_folder(self):
        media = self.file("Film/media/a.mov")
        store, project = self.build(self.tmp / "elsewhere" / "artifacts")
        self.assertEqual(II.store_projects(store), [project])
        keys, parsed, error, _ = C.independent_refs(store)
        self.assertTrue(parsed, error)
        self.assertTrue(C.keys_of(media) & keys)
        ctx = C.Context(self.tmp / "Film", {"production_roots": []}, None, None, (), (), None, {}, {})
        self.assertFalse(ctx.blockers)
        self.assertEqual(ctx.referenced("media/a.mov"), [C.INDEPENDENT_DIR])

    def test_a_build_store_blocks_on_unreadable_pointers_records_and_missing_artifacts(self):
        store, project = self.build(self.tmp / "elsewhere" / "artifacts")
        (store / "zz.json").write_text("{not json")
        self.assertFalse(C.independent_refs(store)[1])
        (store / "zz.json").write_text(json.dumps({"result": str(self.tmp / "nowhere" / "x.result.json")}))
        self.assertFalse(C.independent_refs(store)[1])
        (store / "zz.json").write_text(json.dumps({"stage": "building"}))   # no build record yet: still blocks
        keys, parsed, error, _ = C.independent_refs(store)
        self.assertFalse(parsed)
        self.assertIn("no build record yet", error)
        (store / "zz.json").unlink()
        project.write_text("<mlt><chain>")
        self.assertFalse(C.independent_refs(store)[1])
        shutil.rmtree(project.parent)              # an unmounted or removed artifacts folder still blocks
        self.assertFalse(C.independent_refs(store)[1])

    def test_a_build_store_blocks_on_a_symlinked_artifacts_folder(self):
        real = self.tmp / "elsewhere" / "artifacts"
        store, _ = self.build(real)
        (store / "artifacts").symlink_to(real, target_is_directory=True)
        keys, parsed, error, _ = C.independent_refs(store)
        self.assertFalse(parsed)
        self.assertIn("symlink", error)
        (store / "artifacts").unlink()
        self.assertTrue(C.independent_refs(store)[1])
        linked = self.tmp / "linked"
        linked.symlink_to(real.parent, target_is_directory=True)
        self.build(linked / "artifacts", name="cut_v02")        # a build folder reached through a symlink
        self.assertFalse(C.independent_refs(store)[1])

    @unittest.skipIf(os.name == "nt", "posix paths")
    def test_a_referenced_file_in_a_classification_is_protected_by_the_project(self):
        root = self.tmp / "Film"
        self.file("Film/exports/superseded/Film v01.mp4")
        self.file("Film/edit/cut.mlt", '<mlt><producer id="a"><property name="resource">'
                                       '../exports/superseded/Film v01.mp4</property></producer></mlt>')
        ctx = C.Context(root, {"production_roots": []}, None, None, (), (), None, {}, {})
        self.assertFalse(ctx.blockers)
        self.assertEqual(ctx.independent_projects, ["edit/cut.mlt"])
        self.assertEqual(ctx.referenced("exports/superseded/Film v01.mp4"), ["edit/cut.mlt"])


if __name__ == "__main__":
    unittest.main()
