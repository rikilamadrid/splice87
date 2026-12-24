#!/usr/bin/env python3
"""SPLICE87 Studio generator tests. Standard library only; a temporary FILM_EDITOR_HOME, never the real one.

    python3 tests/test_studio.py

The site is built with --no-render (no Swift, no ffmpeg needed). One render test runs only where macOS, swiftc and
ffmpeg are present.
"""
import html.parser
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fe_testkit import ModuleEnv  # noqa: E402

ENV = ModuleEnv.temp_home(prefix="studio-test-home-")
ENV.install(globals())
CAN_RENDER = platform.system() == "Darwin" and bool(shutil.which("swiftc")) and bool(shutil.which("ffmpeg"))
STATUSES = {"working", "verified", "experimental", "planned"}
SITE = {}


class Links(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs, self.ids = [], set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "id" in a:
            self.ids.add(a["id"])
        for k in ("href", "src", "poster"):
            if a.get(k):
                self.refs.append(a[k])


def build(*extra, out=None):
    out = out or Path(tempfile.mkdtemp(prefix="studio-site-")) / "site"
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "studio.py"), "build", "--out", str(out), *extra],
                       capture_output=True, text=True, env=dict(os.environ))
    return r, out


def site():
    if "out" not in SITE:
        r, out = build("--no-render")
        assert r.returncode == 0, r.stderr[-1500:]
        SITE.update(out=out, stdout=r.stdout, html=(out / "index.html").read_text(encoding="utf-8"),
                    registry=json.loads((out / "registry.json").read_text()))
    return SITE


class StudioSite(unittest.TestCase):
    def test_build_prints_the_index_and_writes_valid_html(self):
        s = site()
        self.assertEqual(Path(s["stdout"].strip()), s["out"] / "index.html")
        h = s["html"]
        self.assertTrue(h.startswith("<!doctype html>"))
        for tag in ("html", "head", "body", "main", "section", "details", "table", "article"):
            opens = len(re.findall(rf"<{tag}[\s>]", h))
            closes = h.count(f"</{tag}>")
            self.assertEqual(opens, closes, f"<{tag}> opened {opens} times, closed {closes}")
        for sid in ("families", "motion", "maps", "sound", "techniques", "plan", "roadmap"):
            self.assertIn(f'<section id="{sid}"', h)

    def test_every_technique_card_is_present(self):
        import technique_search
        h = site()["html"]
        cards = technique_search.load_cards()
        self.assertGreater(len(cards), 40)
        for cid in cards:
            self.assertIn(f'id="t-{cid}"', h, cid)

    def test_every_component_and_family_is_present(self):
        import motion_kit
        h = site()["html"]
        for c in motion_kit.COMPONENTS:
            self.assertIn(f'id="c-{c}"', h)
        for f in motion_kit.FAMILIES:
            self.assertIn(f'id="fam-{f}"', h)

    def test_every_registry_entry_has_a_status_and_is_shown(self):
        s = site()
        reg = s["registry"]
        self.assertTrue(reg)
        ids = [e["id"] for e in reg]
        self.assertEqual(len(ids), len(set(ids)), "registry ids are unique")
        for e in reg:
            self.assertIn(e.get("status"), STATUSES, e["id"])
            self.assertTrue(f'data-entry="{e["id"]}" data-status="{e["status"]}"' in s["html"].replace("&#x27;", "'"), f"{e['id']} not shown")

    def test_planned_items_are_flagged_and_adobe_is_planned(self):
        s = site()
        planned = [e for e in s["registry"] if e["status"] == "planned"]
        apps = {e.get("app") for e in planned}
        for app in ("after-effects", "photoshop", "media-encoder"):
            self.assertIn(app, apps)
        vectors = [e for e in s["registry"] if e.get("app") == "illustrator"]
        self.assertEqual([(e["id"], e["status"]) for e in vectors], [("illustrator-assessment", "experimental")])
        self.assertIn("adobe_ai.py build", vectors[0]["command"])
        self.assertNotIn("--coordinator-clear", vectors[0]["command"])
        for e in s["registry"]:
            if e.get("app") in ("after-effects", "photoshop", "media-encoder", "illustrator"):
                if e["status"] != "planned":   # working or verified only with native evidence on record
                    self.assertIn(e["status"], ("experimental", "working", "verified"), e["id"])
                    if e["status"] in ("working", "verified"):
                        self.assertTrue(e.get("evidence"), f"{e['id']} is not planned and has no evidence")
        h = s["html"]
        for e in planned:
            m = re.search(rf'data-entry="{re.escape(e["id"])}" data-status="planned">(.{{0,600}})', h, re.S)
            self.assertTrue(m and "b-planned" in m.group(1), f"{e['id']} lacks a planned badge")

    def test_no_external_urls_and_no_personal_paths(self):
        out = site()["out"]
        home = str(Path.home())
        for p in out.rglob("*"):
            if p.suffix in (".html", ".css", ".js", ".json"):
                text = p.read_text(encoding="utf-8")
                if p.suffix != ".json":
                    self.assertIsNone(re.search(r"https?://", text), f"external URL in {p.name}")
                self.assertNotIn(home, text, p.name)
                self.assertIsNone(re.search(r"(?<![\w<])/(?:Users|home)/[a-z][\w.-]+", text), p.name)
                self.assertNotIn(os.environ["FILM_EDITOR_HOME"], text, p.name)

    def test_relative_links_resolve(self):
        s = site()
        lp = Links()
        lp.feed(s["html"])
        bad = []
        for ref in lp.refs:
            if ref.startswith("#"):
                if ref != "#" and ref[1:] not in lp.ids:
                    bad.append(ref)
                continue
            self.assertFalse(re.match(r"^[a-z]+:", ref), ref)
            if not (s["out"] / ref.split("#")[0]).exists():
                bad.append(ref)
        self.assertFalse(bad, f"broken links: {bad[:10]}")
        css = (s["out"] / "brand" / "tokens.css").read_text()
        for u in re.findall(r'url\("([^"]+)"\)', css):
            self.assertTrue((s["out"] / "brand" / u).is_file(), u)

    def test_site_without_media_and_fonts_is_small(self):
        out = site()["out"]
        size = sum(p.stat().st_size for p in out.rglob("*") if p.is_file() and "media" not in p.parts and p.suffix != ".ttf")
        self.assertLess(size, 1_000_000)

    def test_planner_data_mirrors_creative_direction_suggest(self):
        import creative_direction
        h = site()["html"]
        m = re.search(r'<script type="application/json" id="plan-data">(.*?)</script>', h, re.S)
        data = json.loads(m.group(1))["plan"]
        for ft, has in (("travel", ["maps", "photos"]), ("family", []), ("documentary", ["narration", "archive"])):
            key = ft + "|" + ",".join(x for x in data["has"] if x in has)
            got = [data["ids"][i] for i in data["suggest"][key]]
            self.assertEqual(got, [i for i, _ in creative_direction.suggest(ft, has)])

    def test_reduced_motion_and_theme_hooks(self):
        out = site()["out"]
        js = (out / "studio.js").read_text()
        self.assertIn("prefers-reduced-motion", js)
        self.assertIn('data-theme="dark"', site()["html"])
        self.assertNotIn("autoplay", site()["html"])

    def test_refuses_a_foreign_output_folder(self):
        d = Path(tempfile.mkdtemp(prefix="studio-foreign-"))
        (d / "keep.txt").write_text("x")
        r, _ = build("--no-render", out=d)
        self.assertEqual(r.returncode, 2)
        self.assertTrue((d / "keep.txt").is_file())

    def test_extra_catalog_loads(self):
        d = Path(tempfile.mkdtemp(prefix="studio-cat-"))
        (d / "registry").mkdir()
        good = {"id": "x-test", "section": "motion", "title": "Test capability", "app": "none", "status": "experimental",
                "summary": "s", "requires": [], "command": "true", "evidence": "test",
                "preview": {"kind": "image", "generate": "exit 3", "path": ""}, "editable_source": None}
        (d / "registry" / "x-test.json").write_text(json.dumps(good))
        r, out = build("--catalog", str(d), "--families", "night-atlas", "--quick", "--no-render")
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        self.assertIn('data-entry="x-test" data-status="experimental"', (out / "index.html").read_text())


def entry(**kw):
    e = {"id": "ok-entry", "section": "motion", "title": "T", "app": "none", "status": "experimental", "summary": "one sentence",
         "requires": [], "command": "", "evidence": "", "preview": {"kind": "none", "generate": "", "path": ""}, "editable_source": None}
    e.update(kw)
    return e


class StudioRegistryHardening(unittest.TestCase):
    def write(self, files):
        d = Path(tempfile.mkdtemp(prefix="studio-reg-"))
        (d / "registry").mkdir()
        for name, body in files.items():
            (d / "registry" / name).write_text(body if isinstance(body, str) else json.dumps(body))
        return d

    def test_malformed_files_are_skipped_and_reported_never_fatal(self):
        import studio
        d = self.write({
            "a-badjson.json": "{not json",
            "b-list.json": [1, 2],
            "c-noid.json": entry(id=None),
            "d-status.json": entry(id="d-status", status="done"),
            "e-section.json": entry(id="e-section", section="nowhere"),
            "f-app.json": entry(id="f-app", app="final-cut"),
            "g-types.json": entry(id="g-types", title=42),
            "h-nosummary.json": entry(id="h-nosummary", summary=""),
            "i-coerce.json": entry(id="i-coerce", requires="After Effects", preview="video.mp4"),
            "j-dup.json": entry(id="i-coerce"),
            "k-adobe.json": entry(id="k-adobe", app="after-effects", status="working", evidence=""),
            "l-none-working.json": entry(id="l-none-working", status="verified", evidence=""),
        })
        problems = []
        caps = studio.load_registry([d], problems)
        mine = {p.name for p in (d / "registry").iterdir()}
        got = {e["id"]: e for e in caps if e["file"] in mine}
        self.assertEqual(sorted(got), ["i-coerce", "k-adobe"])
        self.assertEqual(got["i-coerce"]["requires"], ["After Effects"])
        self.assertEqual(got["i-coerce"]["preview"]["kind"], "none")
        self.assertEqual(got["k-adobe"]["status"], "experimental", "Adobe without evidence is not working")
        text = "\n".join(problems)
        for name in ("a-badjson", "b-list", "c-noid", "d-status", "e-section", "f-app", "g-types", "h-nosummary", "j-dup",
                     "k-adobe", "l-none-working", "i-coerce"):
            self.assertIn(name, text, f"{name} not reported")
        r, out = build("--catalog", str(d), "--quick", "--no-render")
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        self.assertNotIn("Traceback", r.stderr)
        h = (out / "index.html").read_text()
        self.assertIn('id="registry-problems"', h)
        self.assertIn("a-badjson.json", h)
        self.assertTrue(json.loads((out / "build.json").read_text())["registry_problems"])
        r2 = subprocess.run([sys.executable, str(ROOT / "scripts" / "studio.py"), "registry", "--catalog", str(d)],
                            capture_output=True, text=True)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn("registry problem", r2.stderr)

    def test_shipped_registry_is_clean(self):
        import studio
        problems = []
        studio.load_registry(None, problems)
        self.assertEqual(problems, [])

    def test_preview_path_is_confined(self):
        import studio
        out = Path(tempfile.mkdtemp(prefix="studio-pv-"))
        for bad in ("../../etc/hosts", "/etc/hosts", "catalog/../../../SKILL.md"):
            r = studio.registry_preview(entry(id="pv", preview={"kind": "image", "generate": "", "path": bad}), out, print)
            self.assertIn("error", r, bad)
        ok = studio.registry_preview(entry(id="pv2", preview={"kind": "image", "generate": "", "path": "studio.css"}), out, print)
        self.assertTrue(ok.get("src", "").startswith("media/registry/"), ok)

    def test_generate_runs_in_out_with_a_minimal_environment(self):
        import studio
        out = Path(tempfile.mkdtemp(prefix="studio-gen-"))
        cmd = ('[ "$(pwd -P)" = "$(cd "$OUT" && pwd -P)" ] && [ -z "$FILM_EDITOR_HOME" ] && [ -n "$SPLICE87" ] && '
               '[ "$HOME" != "%s" ] && printf x > preview.png' % str(Path.home()))
        r = studio.registry_preview(entry(id="gen", preview={"kind": "image", "generate": cmd, "path": ""}), out, print)
        self.assertNotIn("error", r, r.get("error"))
        self.assertTrue((out / r["src"]).is_file())
        outside = Path(tempfile.mkdtemp(prefix="studio-outside-")) / "leak.png"
        r = studio.registry_preview(entry(id="gen2", preview={"kind": "image", "generate": f"printf x > '{outside}'", "path": ""}), out, print)
        self.assertIn("error", r, "a file written outside $OUT is not used")
        r = studio.registry_preview(entry(id="gen3", preview={"kind": "image", "generate": "exit 4", "path": ""}), out, print)
        self.assertIn("error", r)


class StudioPreviewSandbox(unittest.TestCase):
    """preview.generate runs in a throwaway directory: writes outside $OUT, writes into the repository and network
    access fail the preview (issue #25). Each of these passed silently before the sandbox."""

    def out(self):
        out = Path(tempfile.mkdtemp(prefix="studio-sbx-"))
        self.addCleanup(shutil.rmtree, out, True)
        return out

    def run_gen(self, gen, out=None, argv=None, eid="sbx"):
        import studio
        pv = {"kind": "image", "generate": gen or "", "path": ""}
        if argv is not None:
            pv["generate_argv"] = argv
        return studio.registry_preview(entry(id=eid, preview=pv), out or self.out(), print)

    def check_outside_and_repo(self, fallback=False):
        out = self.out()
        leak = out / "leak.txt"                             # in the Studio folder, outside the entry's $OUT
        r = self.run_gen(f"printf x > '{leak}'; printf x > preview.png", out=out)
        self.assertIn("error", r, "a write outside $OUT must fail the preview")
        self.assertTrue(r.get("violation"), r)
        if not fallback:                                   # the fallback detects the write after it happened
            self.assertFalse(leak.exists(), "the write outside $OUT went through")
        pwn = ROOT / "scripts" / f"studio-pwn-{os.getpid()}.txt"
        self.addCleanup(lambda: pwn.unlink() if pwn.exists() else None)
        r = self.run_gen(f"printf x > '{pwn}'; printf x > preview.png")
        self.assertIn("error", r, "a write into the repository must fail the preview")
        self.assertTrue(r.get("violation"), r)
        rel = self.run_gen("printf x > ../../studio-rel-pwn.txt; printf x > preview.png")
        self.addCleanup(lambda: Path(tempfile.gettempdir(), "studio-rel-pwn.txt").unlink(missing_ok=True))
        self.assertIn("error", rel, "a relative write above $OUT must fail the preview")

    @unittest.skipUnless(platform.system() == "Darwin" and Path("/usr/bin/sandbox-exec").is_file(), "needs sandbox-exec")
    def test_writes_outside_out_and_into_the_repo_fail_under_sandbox_exec(self):
        self.check_outside_and_repo()
        self.assertFalse((ROOT / "scripts" / f"studio-pwn-{os.getpid()}.txt").exists(), "sandbox-exec let a repo write through")

    def test_writes_outside_out_and_into_the_repo_fail_with_the_snapshot_fallback(self):
        import studio
        saved = studio.SANDBOX_EXEC
        studio.SANDBOX_EXEC = None
        try:
            self.check_outside_and_repo(fallback=True)
        finally:
            studio.SANDBOX_EXEC = saved

    @unittest.skipUnless(platform.system() == "Darwin" and Path("/usr/bin/sandbox-exec").is_file(), "needs sandbox-exec")
    def test_network_access_fails_the_preview(self):
        import socket
        import threading
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        srv.settimeout(15)
        self.addCleanup(srv.close)
        port = srv.getsockname()[1]
        hits = []

        def accept():
            try:
                c, _ = srv.accept()
                hits.append(1)
                c.close()
            except OSError:
                pass
        t = threading.Thread(target=accept, daemon=True)
        t.start()
        code = (f"import socket; socket.create_connection(('127.0.0.1', {port}), timeout=5); "
                "open('preview.png', 'w').write('x')")
        r = self.run_gen(f'python3 -c "{code}"')
        srv.close()
        t.join(5)
        self.assertIn("error", r, "a network connection must fail the preview")
        self.assertEqual(hits, [], "the preview command reached the network")

    def test_argv_form_runs_known_tools_and_repository_scripts(self):
        r = self.run_gen("", argv=["python3", "-c", "import os; open(os.path.join(os.environ['OUT'], 'p.png'), 'w').write('x')"])
        self.assertNotIn("error", r, r.get("error"))
        r = self.run_gen("", argv=["scripts/studio.py", "--help"])
        self.assertIn("no preview file", r.get("error", ""), r)       # it ran, wrote nothing

    def test_home_is_read_only_and_the_environment_minimal(self):
        r = self.run_gen('[ ! -w "$HOME" ] && [ -z "$FILM_EDITOR_HOME" ] && [ -n "$TMPDIR" ] && printf x > preview.png')
        self.assertNotIn("error", r, r.get("error"))

    def test_disallowed_commands_are_refused_and_reported(self):
        import studio
        for gen, argv in (("curl -o preview.png http://example.com/x", None), ("rm -rf ~", None),
                          ("printf x > p.png; sh -c 'true'", None), ("eval true", None), ("X=1 true", None),
                          ("echo `id`", None), ("", ["/bin/sh", "-c", "true"]), ("", ["scripts/../tests/x.py"]),
                          ("", ["printf", "x"]), ("", "python3 -c 1")):
            pv = {"kind": "image", "generate": gen, "path": ""}
            if argv is not None:
                pv["generate_argv"] = argv
            self.assertTrue(studio.generate_problem(pv), (gen, argv))
            r = studio.registry_preview(entry(id="bad", preview=pv), self.out(), print)
            self.assertTrue(r.get("violation"), (gen, argv, r))
        d = Path(tempfile.mkdtemp(prefix="studio-reg-"))
        self.addCleanup(shutil.rmtree, d, True)
        (d / "registry").mkdir()
        (d / "registry" / "z-curl.json").write_text(json.dumps(entry(
            id="z-curl", preview={"kind": "image", "generate": "curl -o preview.png http://example.com", "path": ""})))
        problems = []
        caps = studio.load_registry([d], problems)
        self.assertTrue(any("z-curl.json" in p and "curl" in p for p in problems), problems)
        got = next(e for e in caps if e["id"] == "z-curl")
        self.assertIn("error", studio.registry_preview(got, self.out(), print))

    def test_a_sandbox_violation_is_listed_under_registry_problems(self):
        import studio
        d = Path(tempfile.mkdtemp(prefix="studio-reg-"))
        self.addCleanup(shutil.rmtree, d, True)
        (d / "registry").mkdir()
        pwn = ROOT / "scripts" / f"studio-pwn-build-{os.getpid()}.txt"
        self.addCleanup(lambda: pwn.unlink() if pwn.exists() else None)
        (d / "registry" / "z-pwn.json").write_text(json.dumps(entry(
            id="z-pwn", preview={"kind": "image", "generate": f"printf x > '{pwn}'; printf x > preview.png", "path": ""})))
        out = self.out() / "site"
        saved = studio.have
        studio.have = lambda b: False                       # no motion or sound renders; registry previews still run
        try:
            studio.build_site(out, quick=True, catalog_dirs=[d], log=lambda *a: None)
        finally:
            studio.have = saved
        b = json.loads((out / "build.json").read_text())
        self.assertTrue(any("z-pwn.json" in p and "sandbox" in p for p in b["registry_problems"]), b["registry_problems"])
        self.assertIn("z-pwn.json", (out / "index.html").read_text())


CHROME = next((c for c in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", shutil.which("google-chrome") or "",
                           shutil.which("chromium") or "") if c and Path(c).exists()), None)


@unittest.skipUnless(CHROME and shutil.which("node"), "the phone-width check needs Chrome and node")
class StudioPhoneWidth(unittest.TestCase):
    def test_nothing_overflows_at_360_and_390_css_px(self):
        idx = site()["out"] / "index.html"
        r = subprocess.run(["node", str(ROOT / "tests" / "studio_layout_probe.mjs"), idx.resolve().as_uri()], capture_output=True,
                           text=True, timeout=120, env=dict(os.environ, CHROME=CHROME))
        self.assertEqual(r.returncode, 0, r.stderr[-600:])
        res = json.loads(r.stdout.strip().splitlines()[-1])
        for w, v in res.items():
            self.assertEqual(v["W"], int(w), "emulated at the real CSS width")
            self.assertLessEqual(v["scrollWidth"], int(w), f"page scrolls sideways at {w}px")
            self.assertEqual(v["offenders"], [], f"overflow at {w}px")


class StudioRecipes(unittest.TestCase):
    def test_recipes_are_shown_with_real_cards_and_components(self):
        import motion_kit
        import technique_search
        cat = json.loads((ROOT / "assets" / "studio" / "catalog" / "recipes.json").read_text())
        self.assertGreaterEqual(len(cat["entries"]), 4)
        cards = technique_search.load_cards()
        h = site()["html"]
        for r in cat["entries"]:
            self.assertIn(f'data-entry="{r["id"]}"', h)
            for st in r["steps"]:
                for i in st.get("cards", []):
                    self.assertIn(i, cards, f"{r['id']}: unknown card {i}")
                if st.get("component"):
                    self.assertIn(st["component"], motion_kit.COMPONENTS)
            self.assertIn(r["family"], motion_kit.FAMILIES)
            for d in r.get("deliverables", []):
                self.assertIn(d["status"], STATUSES)
                if re.search(r"After Effects|Photoshop|Illustrator|Media Encoder", d["text"]):
                    self.assertEqual(d["status"], "planned", d["text"])


@unittest.skipUnless(shutil.which("ffmpeg"), "sample images need ffmpeg")
class StudioSampleImages(unittest.TestCase):
    def test_licence_filter(self):
        import studio
        self.assertEqual(studio.licence_ok("Public domain"), (True, False))
        self.assertEqual(studio.licence_ok("CC0 1.0"), (True, False))
        self.assertEqual(studio.licence_ok("CC BY 4.0"), (True, True))
        for bad in ("CC BY-SA 4.0", "CC BY-NC 2.0", "All rights reserved", ""):
            self.assertFalse(studio.licence_ok(bad)[0], bad)

    def test_samples_are_read_only_filtered_credited_and_keyed(self):
        import studio
        src = Path(tempfile.mkdtemp(prefix="studio-samples-"))
        for name, size in (("canal.jpg", "2400x1600"), ("bridge.png", "800x600"), ("sa.jpg", "640x480"), ("letter.jpg", "900x1200")):
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s={size}", "-frames:v", "1",
                            str(src / name)], check=True)
        (src / "PROVENANCE.json").write_text(json.dumps({"items": [
            {"file": "canal.jpg", "title": "Canal, 1890", "source": "A museum", "licence": "Public domain"},
            {"file": "bridge.png", "title": "Bridge", "author": "Someone", "source": "Commons", "license": "CC BY 4.0"},
            {"file": "sa.jpg", "title": "Share-alike", "licence": "CC BY-SA 4.0"},
            {"file": "letter.jpg", "title": "A letter", "kind": "document", "licence": "CC0"}]}))
        before = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in src.iterdir()}
        cache = Path(os.environ["FILM_EDITOR_HOME"]) / "cache" / "studio"
        imgs = studio.sample_images(src, cache, log=lambda *a: None)
        self.assertIsNotNone(imgs)
        self.assertEqual({p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in src.iterdir()}, before, "the source folder is untouched")
        titles = [x["title"] for x in imgs["credits"]]
        self.assertEqual(sorted(titles), ["A letter", "Bridge", "Canal, 1890"])
        self.assertTrue(next(x for x in imgs["credits"] if x["title"] == "Bridge")["attribution"])
        for n in ("p1.jpg", "p2.jpg", "p3.jpg", "p4.jpg", "doc.png"):
            w = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(imgs["dir"] / n)],
                               capture_output=True, text=True).stdout.strip().split(",")
            self.assertLessEqual(max(map(int, w)), 1600, n)
        gen = studio.generated_images(cache)
        self.assertNotEqual(studio.motion_key("photo_card", "night-atlas", 0, {"image": "{img}/p1.jpg"}, imgs),
                            studio.motion_key("photo_card", "night-atlas", 0, {"image": "{img}/p1.jpg"}, gen))
        self.assertEqual(studio.motion_key("title", "night-atlas", 0, {"text": "x"}, imgs),
                         studio.motion_key("title", "night-atlas", 0, {"text": "x"}, gen))
        r, out = build("--no-render", "--quick", "--sample-images", str(src))
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        h = (out / "index.html").read_text()
        self.assertIn("Canal, 1890", h)
        self.assertNotIn("Share-alike", h)
        self.assertIn("attribution required", h)
        self.assertNotIn(str(src), h)

    def test_sample_captions_come_from_provenance(self):
        import studio
        src = Path(tempfile.mkdtemp(prefix="studio-captions-"))
        for name in ("a.jpg", "b.jpg"):
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x240", "-frames:v", "1",
                            str(src / name)], check=True)
        long_title = "A very long title " * 10
        (src / "PROVENANCE.json").write_text(json.dumps({"items": [
            {"file": "a.jpg", "title": "Harbour at dusk\n<b>x</b>", "date": "circa 1912-05-03", "place": "Valparaiso", "licence": "Public domain"},
            {"file": "b.jpg", "title": long_title, "date": {"bad": 1}, "licence": "CC0"}]}))
        cache = Path(tempfile.mkdtemp(prefix="studio-cache-"))
        imgs = studio.sample_images(src, cache, log=lambda *a: None)
        card = {"image": "{img}/p1.jpg", "caption": "Plaza de Armas, 1998", "index": 0}
        loc = {"place": "Cusco", "date": "14 June 2019", "coord": [-71.97, -13.52], "locator": True}
        c1 = studio.localize_demo("photo_card", card, imgs)
        self.assertEqual(c1["caption"], "Harbour at dusk <b>x</b>, 1912")
        self.assertEqual(c1["image"], card["image"])
        self.assertEqual(card["caption"], "Plaza de Armas, 1998", "the catalog entry is not mutated")
        l1 = studio.localize_demo("location", loc, imgs)
        self.assertEqual((l1["place"], l1["date"]), ("Valparaiso", "1912"))
        self.assertNotIn("coord", l1)
        self.assertEqual(studio.localize_demo("photo_card", card, imgs), c1, "deterministic")
        self.assertEqual(studio.localize_demo("photo_card", card, studio.generated_images(cache)), card)
        self.assertEqual(studio.localize_demo("title", {"text": "x"}, imgs), {"text": "x"})
        # a long title is bounded
        imgs2 = dict(imgs, credits=[dict(imgs["credits"][1])])
        self.assertLessEqual(len(studio.localize_demo("photo_card", card, imgs2)["caption"]), studio.CAPTION_MAX)
        # no usable fields: generic text stays for the location card
        imgs3 = dict(imgs, credits=[dict(imgs["credits"][1], place="")])
        self.assertEqual(studio.localize_demo("location", loc, imgs3), loc)
        # the build page escapes the captions it shows
        r, out = build("--no-render", "--quick", "--sample-images", str(src))
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        h = (out / "index.html").read_text()
        self.assertIn("Harbour at dusk &lt;b&gt;x&lt;/b&gt;, 1912", h)
        self.assertNotIn("<b>x</b>", h)

    def test_malformed_provenance_keeps_generic_captions(self):
        import studio
        src = Path(tempfile.mkdtemp(prefix="studio-badprov-"))
        (src / "PROVENANCE.json").write_text("{not json")
        self.assertIsNone(studio.sample_images(src, Path(tempfile.mkdtemp()), log=lambda *a: None))
        card = {"caption": "Plaza de Armas, 1998"}
        self.assertEqual(studio.localize_demo("photo_card", card, None), card)
        self.assertEqual(studio.localize_demo("photo_card", card, {"generated": False, "credits": [{"used_as": "document"}]}), card)
        self.assertEqual(studio.localize_demo("photo_card", card, {"generated": False, "credits": [{"used_as": "photograph"}]}), card)

    def test_missing_folder_falls_back(self):
        import studio
        self.assertIsNone(studio.sample_images(Path(tempfile.mkdtemp()) / "nope", Path(tempfile.mkdtemp()), log=lambda *a: None))
        r, out = build("--no-render", "--quick", "--sample-images", "/nonexistent/folder")
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        self.assertIn("generated stand-ins", (out / "index.html").read_text())


@unittest.skipUnless(CAN_RENDER, "rendering needs macOS with swiftc and ffmpeg")
class StudioRender(unittest.TestCase):
    def test_render_one_component_preview_and_cache(self):
        import studio
        bin_dir = Path(tempfile.mkdtemp(prefix="studio-bin-"))
        binp = bin_dir / "motion_render"
        r = subprocess.run(["swiftc", "-O", str(ROOT / "scripts" / "motion_render.swift"), "-o", str(binp)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        saved = os.environ.get("FE_MOTION_BIN")
        os.environ["FE_MOTION_BIN"] = str(binp)
        from fe_testkit import permissive_storage_policy
        saved_policy = os.environ.get("FILM_EDITOR_STORAGE_POLICY")
        os.environ["FILM_EDITOR_STORAGE_POLICY"] = permissive_storage_policy()   # not this machine's free disk
        self.addCleanup(lambda: os.environ.pop("FILM_EDITOR_STORAGE_POLICY", None) if saved_policy is None
                        else os.environ.__setitem__("FILM_EDITOR_STORAGE_POLICY", saved_policy))
        try:
            cache = Path(os.environ["FILM_EDITOR_HOME"]) / "cache" / "studio"
            content = {"text": "Studio test", "sub": "one line"}
            m = studio.render_motion("title", "clean-editorial", 0, content, cache, print)
            self.assertNotIn("error", m, m.get("error"))
            mp4 = m["dir"] / "preview.mp4"
            self.assertTrue(mp4.is_file() and (m["dir"] / "still.jpg").is_file())
            self.assertLess(mp4.stat().st_size, 2_000_000)
            self.assertFalse(list(cache.rglob("*.mov")), "the ProRes intermediate is deleted")
            probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width", "-of", "csv=p=0", str(mp4)],
                                   capture_output=True, text=True).stdout
            self.assertIn("h264", probe)
            self.assertIn(str(studio.PREVIEW_W), probe)
            again = studio.render_motion("title", "clean-editorial", 0, content, cache, print)
            self.assertTrue(again.get("cached"))
        finally:
            if saved is None:
                os.environ.pop("FE_MOTION_BIN", None)
            else:
                os.environ["FE_MOTION_BIN"] = saved
            shutil.rmtree(bin_dir, ignore_errors=True)


if __name__ == "__main__":
    ENV.apply()
    try:
        unittest.main(verbosity=1)
    finally:
        ENV.restore()
