#!/usr/bin/env python3
"""Structure, safety and installation tests for the SPLICE87 skill. Standard library only.

Runs anywhere (CI included): needs no harness session, no Premiere and no ffmpeg. Every write goes
to a temporary folder; nothing in the real HOME, FILM_EDITOR_HOME or any project is touched.

    python3 tests/test_skill.py            # all cases
    python3 tests/test_skill.py -k install # cases whose name contains "install"

Optional, local only: a private denylist adds one case-insensitive term per line (names, places, project
titles, volume names) to the publication scan. It is read from SPLICE87_PRIVATE_DENYLIST, else
FILM_EDITOR_PRIVATE_DENYLIST, else ~/.splice87/private-denylist.txt when that file exists (so it runs on the
owner's machine without setup and is skipped elsewhere). Keep that file out of the repo; the shape, with made-up
terms only, is assets/templates/private-denylist.example.txt.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fe_testkit import cases_testcase  # noqa: E402

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


class Skip(Exception):
    pass


def run(*cmd, env=None, cwd=None):
    p = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, cwd=cwd,
                       env={**os.environ, **(env or {})}, timeout=120)
    return p.returncode, p.stdout + p.stderr


def frontmatter_text():
    return (ROOT / "SKILL.md").read_text().split("---\n", 2)[1]


def frontmatter():
    text = (ROOT / "SKILL.md").read_text()
    assert text.startswith("---\n"), "SKILL.md must start with YAML frontmatter"
    raw = text.split("---\n", 2)[1]
    fields, current = {}, None
    for line in raw.splitlines():
        if not line.strip():
            continue
        if line.startswith((" ", "\t")):            # nested map (metadata)
            assert current, f"indented line without a parent key: {line!r}"
            k, _, v = line.strip().partition(":")
            fields[current][k.strip()] = v.strip().strip('"')
            continue
        k, _, v = line.partition(":")
        current = k.strip()
        fields[current] = v.strip().strip('"') if v.strip() else {}
    return fields, text.split("---\n", 2)[2]


# ---------------------------------------------------------------- Agent Skills specification

@case
def spec_frontmatter_fields_and_limits():
    """Mirrors the agentskills.io specification and the skills-ref validator's checks."""
    f, body = frontmatter()
    allowed = {"name", "description", "license", "allowed-tools", "metadata", "compatibility"}
    # plain (unquoted) YAML scalars may not contain ": " or " #" (skills-ref parses strict YAML; CI failed on this once)
    for line in frontmatter_text().splitlines():
        key, sep, val = line.partition(": ")
        if sep and key in ("description", "compatibility") and not val.startswith(("'", '"')):
            assert ": " not in val and " #" not in val, f"{key}: unquoted value contains ': ' or ' #' (invalid YAML)"
    assert set(f) <= allowed, f"fields outside the specification: {set(f) - allowed}"
    name = unicodedata.normalize("NFKC", f["name"])
    assert 1 <= len(name) <= 64 and re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name), f"bad name {name!r}"
    # the installed folder must carry the skill's name (install.sh and CI check out into splice87/); a checkout
    # under another folder name (a worktree, the pre-rename clone) still checks the name itself
    assert name == "splice87", f"name {name!r} must be 'splice87'"
    expected_dir = os.environ.get("SPLICE87_EXPECT_DIR")
    if expected_dir or ROOT.name == "splice87":
        assert name == (expected_dir or ROOT.name), f"name {name!r} must match the folder name {expected_dir or ROOT.name!r}"
    assert 1 <= len(f["description"]) <= 1024, f"description is {len(f['description'])} chars"
    assert len(f.get("compatibility", "x")) <= 500
    assert isinstance(f.get("metadata", {}), dict)
    assert len(body.splitlines()) < 500, "keep SKILL.md under 500 lines"


@case
def spec_official_validator_if_installed():
    exe = shutil.which("skills-ref")
    if not exe:
        raise Skip("skills-ref not installed (CI installs it from agentskills/agentskills)")
    with tempfile.TemporaryDirectory() as t:     # validate a copy named after the skill, wherever the repo is cloned
        copy = Path(t) / "splice87"
        shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git"))
        rc, out = run(exe, "validate", copy)
        assert rc == 0, out
        rc, out = run(exe, "validate", copy / "compat" / "film-editor")
        assert rc == 0, out
        rc, out = run(exe, "validate", copy / "compat" / "splice")
        assert rc == 0, out
        rc, out = run(exe, "validate", copy / "compat" / "voice-lab")
        assert rc == 0, out
        rc, out = run(exe, "validate", copy / "compat" / "distribution-studio")
    assert rc == 0, out


@case
def compat_stub_defers_to_the_root_skill():
    """The legacy /film-editor stub carries no instructions of its own: it names the old skill and points at the root."""
    text = (ROOT / "compat" / "film-editor" / "SKILL.md").read_text()
    raw = text.split("---\n", 2)[1]
    assert re.search(r"^name: film-editor$", raw, re.M) and "ormer name of SPLICE87" in raw
    body = text.split("---\n", 2)[2]
    assert "../../SKILL.md" in body and len(body.splitlines()) < 25, "the stub must stay a pointer"
    assert (ROOT / "compat" / "film-editor" / ".." / ".." / "SKILL.md").resolve() == ROOT / "SKILL.md"
    alias = (ROOT / "compat" / "splice" / "SKILL.md").read_text()
    assert re.search(r"^name: splice$", alias.split("---\n", 2)[1], re.M), "the /splice command alias"
    body = alias.split("---\n", 2)[2]
    assert "scripts/splice.py" in body and "../../SKILL.md" in body and len(body.splitlines()) < 25
    voice = (ROOT / "compat" / "voice-lab" / "SKILL.md").read_text()
    assert re.search(r"^name: voice-lab$", voice.split("---\n", 2)[1], re.M), "the voice-lab skill"
    body = voice.split("---\n", 2)[2]
    assert "scripts/voice_lab.py" in body and "references/voice-lab.md" in body and len(body.splitlines()) < 25
    assert all((ROOT / rel).exists() for rel in ("scripts/voice_lab.py", "references/voice-lab.md",
                                                 "references/voice-lab-recording-kit.md"))
    dist = (ROOT / "compat" / "distribution-studio" / "SKILL.md").read_text()
    assert re.search(r"^name: distribution-studio$", dist.split("---\n", 2)[1], re.M), "the distribution-studio skill"
    body = dist.split("---\n", 2)[2]
    assert "scripts/distribution_studio.py" in body and "references/distribution-studio.md" in body and len(body.splitlines()) < 30


# ---------------------------------------------------------------- references and progressive disclosure

PATH_RE = re.compile(r"`((?:references|scripts|assets|tests)/[A-Za-z0-9_./-]+)")


@case
def references_every_cited_skill_path_exists():
    missing = []
    for doc in [ROOT / "SKILL.md", *sorted((ROOT / "references").glob("*.md")), ROOT / "README.md"]:
        if not doc.exists():
            continue
        for n, line in enumerate(doc.read_text().splitlines(), 1):
            for rel in PATH_RE.findall(line):
                rel = rel.rstrip(".")
                if "to be added" in line or "*" in rel or "<" in rel:
                    continue
                if not (ROOT / rel).exists():
                    missing.append(f"{doc.relative_to(ROOT)}:{n}: {rel}")
    assert not missing, "cited but missing:\n  " + "\n  ".join(missing)


@case
def references_all_reachable_from_skill_md():
    skill = (ROOT / "SKILL.md").read_text()
    orphans = [p.name for p in (ROOT / "references").glob("*.md") if f"references/{p.name}" not in skill]
    assert not orphans, f"reference files SKILL.md never routes to: {orphans}"


@case
def docs_relative_links_resolve():
    """Every relative Markdown link and image in human-facing docs points at a file that exists."""
    docs = [ROOT / n for n in ("README.md", "CONTRIBUTING.md", "SECURITY.md", "CHANGELOG.md")]
    docs += sorted((ROOT / "docs").rglob("*.md")) + sorted((ROOT / "examples").rglob("*.md"))
    bad = []
    for doc in docs:
        if not doc.exists():
            continue
        text = re.sub(r"```.*?```", "", doc.read_text(), flags=re.S)
        targets = re.findall(r"\]\(([^)\s]+)\)", text) + re.findall(r'(?:src|href)="([^"]+)"', text)
        for t in targets:
            if re.match(r"^(https?:|mailto:|#)", t):
                continue
            path = (doc.parent / t.split("#")[0]).resolve()
            if not path.exists():
                bad.append(f"{doc.relative_to(ROOT)} -> {t}")
    assert not bad, "broken links:\n  " + "\n  ".join(bad)


@case
def version_is_consistent():
    f, _ = frontmatter()
    version = f.get("metadata", {}).get("version")
    assert re.fullmatch(r"\d+\.\d+\.\d+", version or ""), f"metadata.version {version!r} is not MAJOR.MINOR.PATCH"
    released = re.findall(r"^## \[?(\d+\.\d+\.\d+)\]?", (ROOT / "CHANGELOG.md").read_text(), re.M)
    assert released and released[0] == version, f"SKILL.md says {version}, CHANGELOG's latest release is {released[:1]}"


# ---------------------------------------------------------------- scripts

LOCAL = ({p.stem for p in SCRIPTS.glob("*.py")} | {p.parent.name for p in SCRIPTS.glob("*/__init__.py")}
         | {p.stem for p in (ROOT / "tests").glob("*.py")}   # tests share fe_testkit
         | {p.stem for p in (ROOT / "tests" / "native").glob("*.py")}
         | {p.stem for p in (ROOT / "tools").glob("*.py")}   # maintainer tools (release gate)
         | {p.stem for p in (ROOT / "tools" / "independence").glob("*.py")})   # stdlib-only generators the adapters use


@case
def scripts_compile_and_import_only_stdlib():
    bad = []
    packages = [source for init in SCRIPTS.glob("*/__init__.py") for source in init.parent.rglob("*.py")]
    for p in sorted([*SCRIPTS.glob("*.py"), *packages, *(ROOT / "tests").glob("*.py")]):
        compile(p.read_text(), str(p), "exec")
        for m in re.finditer(r"^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w., ]+))", p.read_text(), re.M):
            names = [m.group(1)] if m.group(1) else [x.strip().split(" ")[0] for x in m.group(2).split(",")]
            for name in names:
                top = name.split(".")[0]
                if top and top not in sys.stdlib_module_names and top not in LOCAL:
                    bad.append(f"{p.name}: {top}")
    assert not bad, f"non-stdlib imports: {bad}"


IMPORT_TIME_HOME_OK = {"session.py"}   # a CLI only (one process per command, tests run it as a subprocess)


@case
def libraries_read_the_environment_at_call_time():
    """A module-level FILM_EDITOR_HOME/FILM_EDITOR_STORAGE_POLICY capture freezes whichever value the first importer
    had; in one process (unittest discover, an agent importing two scripts) every later caller gets the wrong home."""
    import ast
    bad = []
    for p in sorted(SCRIPTS.glob("*.py")):
        if p.name in IMPORT_TIME_HOME_OK:
            continue
        src = p.read_text()
        for node in ast.parse(src).body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and re.search(
                    r"FILM_EDITOR_(HOME|STORAGE_POLICY)", ast.get_source_segment(src, node) or ""):
                bad.append(f"{p.name}:{node.lineno}")
    assert not bad, f"FILM_EDITOR_HOME read at import (use a function): {bad}"


@case
def test_modules_set_no_environment_or_argv_at_import():
    """Discovery imports every test module before running any: environment set at import leaks into all of them,
    and argv belongs to the unittest runner. Use fe_testkit.ModuleEnv (applied in setUpModule)."""
    import ast
    bad = []
    for p in sorted((ROOT / "tests").glob("test_*.py")):
        src = p.read_text()
        for node in ast.parse(src).body:
            if not isinstance(node, (ast.Assign, ast.AugAssign, ast.Expr)):
                continue
            seg = ast.get_source_segment(src, node) or ""
            if re.search(r"environ\s*(\[[^\]]+\]\s*=(?!=)|\.(setdefault|pop|update|clear)\()", seg):
                bad.append(f"{p.name}:{node.lineno}")
            if re.search(r"\.parse(_known)?_args\(", seg):
                bad.append(f"{p.name}:{node.lineno} (argv parsed at import)")
    assert not bad, f"module-level environment or argv handling in tests: {bad}"


@case
def scripts_help_runs():
    for p in sorted(SCRIPTS.glob("*.py")):
        rc, out = run(sys.executable, p, "--help")
        assert rc == 0, f"{p.name} --help failed:\n{out[-600:]}"


@case
def swift_scripts_parse():
    swiftc = shutil.which("swiftc")
    if not swiftc or sys.platform != "darwin":
        raise Skip("swiftc on macOS needed")
    for p in SCRIPTS.glob("*.swift"):
        rc, out = run(swiftc, "-parse", p)
        assert rc == 0, f"{p.name}: {out[-600:]}"


@case
def dependency_missing_ffmpeg_is_reported_cleanly():
    with tempfile.TemporaryDirectory() as t:
        empty_bin = Path(t) / "bin"
        empty_bin.mkdir()
        (Path(t) / "a.mp4").write_bytes(b"")
        for name in ("verify_export.py", "audio_profile.py", "music_analysis.py", "reference_fingerprint.py",
                     "edit_build.py", "render_match.py", "frame_sample.py"):
            rc, out = run(sys.executable, SCRIPTS / name, Path(t) / "a.mp4", Path(t) / "o",
                          env={"PATH": str(empty_bin)})
            assert rc != 0 and "missing dependency" in out and "Traceback" not in out, f"{name}: {out[-400:]}"


# ---------------------------------------------------------------- connector and project adapters

def project(t):
    p = Path(t) / "My Film"
    p.mkdir()
    (p / "CLAUDE.md").write_text("# test film\n")
    return p


def session(*args, home, env=None):
    return run(sys.executable, SCRIPTS / "session.py", *args,
               env={"FILM_EDITOR_HOME": str(home), "FILM_EDITOR_CONNECTOR_NODE": "",
                    "FILM_EDITOR_CONNECTOR_SERVER": "", **(env or {})})


@case
def connector_missing_is_reported_not_guessed():
    with tempfile.TemporaryDirectory() as t:
        home = Path(t) / "fe"
        rc, out = session("connector", "--check", home=home)
        assert rc == 3 and "not configured" in out, out
        proj = project(t)
        rc, out = session("link", "--project", proj, home=home)
        assert rc == 3 and "NOT SET" in out, out
        assert not (proj / ".mcp.json").exists() and not (proj / ".codex" / "config.toml").exists()
        assert (proj / ".claude" / "settings.json").is_file()            # the deny list is written regardless
        assert (proj / ".claude" / "skills" / "splice87").resolve() == ROOT


@case
def connector_recorded_and_adapters_rendered():
    with tempfile.TemporaryDirectory() as t:
        home, bins = Path(t) / "fe", Path(t) / "tools dir"
        bins.mkdir()
        node, server = bins / "node", bins / "server.js"
        node.write_text(""), server.write_text("")
        rc, out = session("connector", "--node", node, "--server", server, home=home)
        assert rc == 0, out
        rc, out = session("connector", "--check", home=home)
        assert rc == 0 and "files present" in out, out
        proj = project(t)
        rc, out = session("link", "--project", proj, home=home)
        assert rc == 0, out
        mcp = json.loads((proj / ".mcp.json").read_text())["mcpServers"]["premiere-connector"]
        assert mcp["command"] == str(node.resolve()) and mcp["args"] == [str(server.resolve())]
        codex = tomllib.loads((proj / ".codex" / "config.toml").read_text())["mcp_servers"]["premiere-connector"]
        assert codex["command"] == str(node.resolve()) and "execute_extendscript" in codex["disabled_tools"]
        deny = json.loads((proj / ".claude" / "settings.json").read_text())["permissions"]["deny"]
        assert len(deny) == len(codex["disabled_tools"]) == 11
        rc, out = session("link", "--project", proj, "--check", home=home)
        assert rc == 0 and "differs" not in out, out
        rc, out = session("link", "--project", proj, home=home)          # idempotent
        assert rc == 0 and "copied" not in out and "linked" not in out, out


@case
def adapters_never_overwrite_a_differing_file():
    with tempfile.TemporaryDirectory() as t:
        proj = project(t)
        (proj / ".claude").mkdir()
        (proj / ".claude" / "settings.json").write_text('{"mine": true}')
        rc, out = session("link", "--project", proj, home=Path(t) / "fe")
        assert rc == 2 and "SKIPPED" in out, out
        assert (proj / ".claude" / "settings.json").read_text() == '{"mine": true}'


@case
def project_paths_refused_unless_film_project_root():
    with tempfile.TemporaryDirectory() as t:
        plain = Path(t) / "plain"
        plain.mkdir()
        footage = Path(t) / "01 - Footage"
        footage.mkdir()
        (footage / "CLAUDE.md").write_text("x")
        for bad in (plain, footage, Path(t) / "absent"):
            rc, out = session("link", "--project", bad, home=Path(t) / "fe")
            assert rc != 0 and not (bad / ".mcp.json").exists(), out
        assert not (footage / ".claude").exists()


@case
def analysis_cache_refused_inside_footage():
    with tempfile.TemporaryDirectory() as t:
        footage = Path(t) / "footage"
        footage.mkdir()
        rc, out = run(sys.executable, SCRIPTS / "analyze_footage.py", footage, footage / "cache")
        assert rc != 0 and "REFUSING" in out, out
        assert not (footage / "cache").exists()


# ---------------------------------------------------------------- installer

def install(home, *args, env=None):
    return run("sh", ROOT / "install.sh", *args,
               env={"HOME": str(home), "FILM_EDITOR_HOME": str(Path(home) / ".film-editor"), **(env or {})})


COMPAT = ROOT / "compat" / "film-editor"


@case
def install_reinstall_uninstall_roundtrip():
    # Status words can appear in the generated paths as well as in the status column.
    with tempfile.TemporaryDirectory(prefix="install-ok-linked-") as t:
        home = Path(t)
        rc, out = install(home)
        assert rc == 0, out
        agents, claude = home / ".agents/skills/splice87", home / ".claude/skills/splice87"
        lagents, lclaude = home / ".agents/skills/film-editor", home / ".claude/skills/film-editor"
        assert agents.is_symlink() and agents.resolve() == ROOT and (agents / "SKILL.md").is_file()
        assert claude.is_symlink() and claude.resolve() == ROOT
        assert (claude / "scripts" / "session.py").is_file()           # scripts resolve through the link
        assert not lagents.is_symlink() and not lclaude.is_symlink()
        rc, out = install(home)
        statuses = [line.split(maxsplit=1)[0] for line in out.splitlines() if line.strip()]
        assert rc == 0 and statuses == ["ok"] * 8, out
        alias = home / ".claude/skills/splice"
        assert alias.resolve() == ROOT / "compat" / "splice" and (home / ".agents/skills/splice").resolve() == alias.resolve()
        voice = home / ".claude/skills/voice-lab"
        assert voice.resolve() == ROOT / "compat" / "voice-lab" and (home / ".agents/skills/voice-lab").resolve() == voice.resolve()
        dist = home / ".claude/skills/distribution-studio"
        assert dist.resolve() == ROOT / "compat" / "distribution-studio" and (home / ".agents/skills/distribution-studio").resolve() == dist.resolve()
        rc, out = install(home, "--legacy")
        assert rc == 0 and lagents.resolve() == lclaude.resolve() == COMPAT, out
        alt = home / ".claude-alt/skills"
        rc, out = install(home, "--claude-dir", home / ".claude-alt")
        assert rc == 0 and (alt / "splice87").resolve() == ROOT and not (alt / "film-editor").is_symlink(), out
        assert lagents.resolve() == lclaude.resolve() == COMPAT, out
        rc, out = install(home, "--legacy", "--claude-dir", home / ".claude-alt")
        assert rc == 0 and (alt / "film-editor").resolve() == COMPAT, out
        rc, out = install(home, "status", "--claude-dir", home / ".claude-alt")
        assert "splice87" in out and "film-editor" in out, out
        rc, out = install(home, "uninstall", "--claude-dir", home / ".claude", "--claude-dir", home / ".claude-alt")
        assert rc == 0, out
        assert not any(p.exists() or p.is_symlink() for p in (agents, claude, lagents, lclaude, alt / "splice87", alt / "film-editor",
                                                              alias, alt / "splice", voice, alt / "voice-lab",
                                                              home / ".agents/skills/voice-lab", dist, alt / "distribution-studio",
                                                              home / ".agents/skills/distribution-studio"))


@case
def install_no_legacy_skips_compat_links():
    with tempfile.TemporaryDirectory() as t:
        home = Path(t)
        rc, out = install(home, "--no-legacy")
        assert rc == 0 and (home / ".claude/skills/splice87").resolve() == ROOT, out
        assert not (home / ".agents/skills/film-editor").is_symlink() and not (home / ".claude/skills/film-editor").is_symlink()


@case
def install_migrates_an_old_style_install():
    """A film-editor link that resolves to this repository (the pre-rename layout) is retargeted to the stub."""
    with tempfile.TemporaryDirectory() as t:
        home = Path(t)
        (home / ".agents/skills").mkdir(parents=True)
        (home / ".claude/skills").mkdir(parents=True)
        (home / ".agents/skills/film-editor").symlink_to(ROOT)
        (home / ".claude/skills/film-editor").symlink_to(home / ".agents/skills/film-editor")
        rc, out = install(home)
        assert rc == 0 and "IN THE WAY" not in out and out.count("migrated") >= 1, out
        assert (home / ".agents/skills/film-editor").resolve() == COMPAT
        assert (home / ".claude/skills/film-editor").resolve() == COMPAT
        assert (home / ".agents/skills/splice87").resolve() == ROOT and (home / ".claude/skills/splice87").resolve() == ROOT
        rc, out = install(home)
        assert rc == 0 and "migrated" not in out and "linked" not in out, out        # idempotent afterwards


@case
def install_keeps_claude_only_legacy_without_adding_a_shared_alias():
    with tempfile.TemporaryDirectory() as t:
        home = Path(t)
        compat = home / ".claude/skills/film-editor"
        compat.parent.mkdir(parents=True)
        compat.symlink_to(ROOT)
        rc, out = install(home)
        assert rc == 0 and compat.resolve() == COMPAT, out
        assert not (home / ".agents/skills/film-editor").is_symlink(), out


@case
def install_repairs_links_that_reach_the_repository_through_an_old_path():
    """After the checkout moves (the old folder left as a link to the new one), links are re-pointed at the
    canonical path instead of being reported ok through the old one."""
    with tempfile.TemporaryDirectory() as t:
        home = Path(t)
        old = home / "old-checkout"
        old.symlink_to(ROOT)
        (home / ".agents/skills").mkdir(parents=True)
        (home / ".agents/skills/splice87").symlink_to(old)
        rc, out = install(home)
        assert rc == 0 and "repaired" in out, out
        assert os.readlink(home / ".agents/skills/splice87") == str(ROOT)
        rc, out = install(home)
        assert rc == 0 and "repaired" not in out and "linked" not in out, out


@case
def migrate_home_moves_the_data_folder_and_leaves_a_link():
    if not shutil.which("lsof"):
        raise Skip("lsof not available (migrate-home refuses without it)")
    with tempfile.TemporaryDirectory() as t:
        home = Path(t)
        old, new = home / ".film-editor", home / ".splice87"
        (old / "contributions").mkdir(parents=True)
        (old / "vault.json").write_text('{"x": 1}')
        env = {"FILM_EDITOR_HOME": ""}
        rc, out = install(home, "migrate-home", "--dry-run", env=env)
        assert rc == 0 and old.is_dir() and not old.is_symlink() and not new.exists(), out
        rc, out = install(home, "migrate-home", env=env)
        assert rc == 0 and "migrated" in out, out
        assert new.is_dir() and not new.is_symlink() and (new / "vault.json").read_text() == '{"x": 1}'
        assert old.is_symlink() and old.resolve() == new.resolve() and (old / "contributions").is_dir()
        rc, out = install(home, "migrate-home", env=env)
        assert rc == 0 and "already migrated" in out, out
        rc, out = install(home, "status", env=env)
        assert "data home" in out and ".splice87" in out, out


@case
def migrate_home_refuses_when_both_exist_or_a_lease_is_held():
    with tempfile.TemporaryDirectory() as t:
        home = Path(t)
        old, new = home / ".film-editor", home / ".splice87"
        old.mkdir(); new.mkdir()
        rc, out = install(home, "migrate-home", env={"FILM_EDITOR_HOME": ""})
        assert rc == 2 and "REFUSED" in out and old.is_dir() and not old.is_symlink(), out
        new.rmdir()
        if not shutil.which("lsof"):
            return
        (old / "premiere-lease.json").write_text("{}")
        rc, out = install(home, "migrate-home", env={"FILM_EDITOR_HOME": ""})
        assert rc == 2 and "Premiere lease" in out and not new.exists(), out


@case
def migrate_home_refuses_while_a_file_is_open():
    if not shutil.which("lsof"):
        raise Skip("lsof not available")
    with tempfile.TemporaryDirectory() as t:
        home = Path(t)
        old = home / ".film-editor"
        old.mkdir()
        f = old / "journal.jsonl"
        f.write_text("")
        holder = subprocess.Popen([sys.executable, "-c", "import sys,time; f=open(sys.argv[1],'a'); time.sleep(30)", str(f)])
        try:
            time.sleep(0.5)
            rc, out = install(home, "migrate-home", env={"FILM_EDITOR_HOME": ""})
            assert rc == 2 and "open by" in out and not (home / ".splice87").exists(), out
        finally:
            holder.kill(); holder.wait()


@case
def data_home_resolution():
    sys.path.insert(0, str(SCRIPTS))
    import splice_home as H
    with tempfile.TemporaryDirectory() as t:
        home = Path(t)
        assert H.default_home(home) == home / ".splice87"                    # fresh machine: the new name
        (home / ".film-editor").mkdir()
        assert H.default_home(home) == home / ".film-editor"                 # not migrated yet: unchanged
        (home / ".splice87").mkdir()
        assert H.default_home(home) == home / ".splice87"
    saved = {k: os.environ.get(k) for k in ("FILM_EDITOR_HOME", "SPLICE87_HOME")}
    try:
        os.environ["FILM_EDITOR_HOME"], os.environ["SPLICE87_HOME"] = "/tmp/a", "/tmp/b"
        assert str(H.data_home()) == "/tmp/a"                                # the stable variable wins
        del os.environ["FILM_EDITOR_HOME"]
        assert str(H.data_home()) == "/tmp/b"
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@case
def install_status_reports_the_active_data_home_override():
    with tempfile.TemporaryDirectory() as t:
        home = Path(t)
        default = home / ".splice87"
        default.mkdir()
        (home / ".film-editor").symlink_to(default)
        override = home / "production-preferences"
        rc, out = install(home, "status", env={"FILM_EDITOR_HOME": str(override)})
        assert rc == 0 and f"data home {override}" in out, out


@case
def install_dry_run_changes_nothing():
    with tempfile.TemporaryDirectory() as t:
        home = Path(t)
        rc, out = install(home, "--dry-run")
        assert rc == 0 and "would:" in out and not (home / ".agents").exists() and not (home / ".claude").exists(), out


@case
def install_preserves_existing_real_folder():
    with tempfile.TemporaryDirectory() as t:
        home = Path(t)
        old = home / ".agents/skills/film-editor"
        old.mkdir(parents=True)
        (old / "SKILL.md").write_text("old copy")
        rc, out = install(home, "--no-claude")
        assert rc == 0 and (old / "SKILL.md").read_text() == "old copy", out
        rc, out = install(home, "--no-claude", "--legacy")
        assert rc == 2 and "IN THE WAY" in out and (old / "SKILL.md").read_text() == "old copy", out
        assert (home / ".agents/skills/splice87").resolve() == ROOT          # the primary link is still made
        rc, out = install(home, "--no-claude", "--legacy", "--replace-existing")
        assert rc == 0 and old.resolve() == COMPAT, out
        moved = list((home / ".film-editor" / "backups").glob("film-editor-skill-*"))
        assert len(moved) == 1 and (moved[0] / "SKILL.md").read_text() == "old copy"
        assert not list((home / ".agents/skills").glob("film-editor?*")), "backups must not sit in a skills folder"


@case
def uninstall_leaves_foreign_links_and_folders():
    with tempfile.TemporaryDirectory() as t:
        home = Path(t)
        other = home / "elsewhere"
        other.mkdir()
        (home / ".claude/skills").mkdir(parents=True)
        (home / ".claude/skills/film-editor").symlink_to(other)
        (home / ".claude/skills/splice87").symlink_to(other)
        rc, out = install(home, "uninstall")
        assert rc == 0 and (home / ".claude/skills/film-editor").is_symlink() and other.is_dir(), out
        assert (home / ".claude/skills/splice87").is_symlink(), out


# ---------------------------------------------------------------- publication safety

SECRET_PATTERNS = {
    "GitHub token": r"\bgh[pousr]_[A-Za-z0-9]{30,}",
    "AWS key": r"\bAKIA[0-9A-Z]{16}\b",
    "Anthropic/OpenAI key": r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}",
    "Slack token": r"\bxox[abprs]-[A-Za-z0-9-]{10,}",
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "absolute home path": r"(?<![\w<])/(?:Users|home)/(?!runner\b|<|USER\b|you\b|me\b|example\b)[a-z][\w.-]+",
    "email address": r"(?<![\w.+-])(?!noreply@github\.com\b)[\w.+-]+@(?!example\.(?:com|org)\b|users\.noreply\.github\.com\b|anthropic\.com\b)(?:[\w-]+\.)+[A-Za-z]{2,}\b",
}
# A hard-coded volume path names somebody's drive. Documentation and tests may use only generic placeholders:
# X, Y, NAME, Vault, Archive, Backup, Media, Studio SSD, Old/New (Name|Drive), Example..., "...", each optionally with
# macOS's " 1" twin suffix. A name with any other word (or a longer number, such as "Archive 2048") is refused.
VOLUME_PATH = re.compile(r"(?<![\w<])/Volumes/([A-Za-z0-9_.-]+(?: [A-Za-z0-9_.-]+)*)")
GENERIC_VOLUME = re.compile(r"(?:X|Y|Z|NAME|Name|Vault|Archive Drive|Archive|Backup|Media|Studio SSD|"
                            r"Old Drive|Old Name|Old|New Name|New|Example[\w-]*(?: [A-Z][\w-]*)*|\.\.\.)"
                            r"(?: \d)?(?![\w]| \d)")
MEDIA = {".mp4", ".mov", ".m4v", ".mxf", ".wav", ".aif", ".aiff", ".mp3", ".m4a", ".prproj", ".jpg", ".jpeg",
         ".png", ".heic", ".tif", ".tiff", ".psd", ".aep", ".mogrt", ".cube"}


def tracked_files():
    rc, out = run("git", "-C", ROOT, "ls-files", "-z")
    if rc == 0 and out:
        return [ROOT / f for f in out.split("\0") if f]
    return [p for p in ROOT.rglob("*") if p.is_file() and not {".git", "__pycache__"} & set(p.parts)]


def private_denylist_path(environ=None, home=None):
    """The local private denylist, or None: SPLICE87_PRIVATE_DENYLIST, FILM_EDITOR_PRIVATE_DENYLIST (a named file
    must exist), else ~/.splice87/private-denylist.txt when present."""
    environ = os.environ if environ is None else environ
    for var in ("SPLICE87_PRIVATE_DENYLIST", "FILM_EDITOR_PRIVATE_DENYLIST"):
        if environ.get(var):
            return Path(environ[var]).expanduser()
    default = Path(home or Path.home()) / ".splice87" / "private-denylist.txt"
    return default if default.is_file() else None


def load_denylist(path):
    """Terms of a denylist file: one per line, blank lines and # comments ignored."""
    if path is None:
        return []
    return [w.strip() for w in Path(path).read_text().splitlines() if w.strip() and not w.strip().startswith("#")]


def private_hits(text, deny):
    return [w for w in deny if re.search(rf"(?i)(?<!\w){re.escape(w)}(?!\w)", text)]


def volume_paths(text):
    """Hard-coded /Volumes/<Name> paths whose name is not a generic placeholder."""
    return [m.group(0) for m in VOLUME_PATH.finditer(text) if not GENERIC_VOLUME.match(m.group(1).rstrip("."))
            and m.group(1).rstrip(".")]


@case
def publication_denylist_loader_and_volume_pattern_work():
    example = ROOT / "assets" / "templates" / "private-denylist.example.txt"
    deny = load_denylist(example)
    assert deny and "example-show" in deny and not any(w.startswith("#") for w in deny), deny
    assert private_hits("a cut of the Example-Show pilot", deny) == ["example-show"]
    assert private_hits("an example-shows list and a showcase", deny) == []     # whole words only
    assert private_hits("rendered to /Volumes/Example Disk/Jobs", deny) == ["/Volumes/Example Disk"]
    with tempfile.TemporaryDirectory() as t:
        home = Path(t)
        assert private_denylist_path({}, home) is None                          # skipped silently elsewhere
        (home / ".splice87").mkdir()
        (home / ".splice87" / "private-denylist.txt").write_text("x\n")
        assert private_denylist_path({}, home) == home / ".splice87" / "private-denylist.txt"
        assert private_denylist_path({"FILM_EDITOR_PRIVATE_DENYLIST": str(example)}, home) == example
        assert private_denylist_path({"SPLICE87_PRIVATE_DENYLIST": "/a", "FILM_EDITOR_PRIVATE_DENYLIST": "/b"},
                                     home) == Path("/a")
    for ok in ("/Volumes/X/Films", "/Volumes/X 1", "/Volumes/Studio SSD/Productions", "/Volumes/Old Name\" --to",
               "/Volumes/Example Studio SSD/P", "/Volumes/...", "/Volumes/Archive.", "/Volumes/<name>",
               "/Volumes/{v}", "under /Volumes/Vault/Jobs"):
        assert volume_paths(ok) == [], ok
    for bad in ("/Volumes/MyDrive2024/Films", "/Volumes/Archive 2048/Films", "/Volumes/Smith Family/x",
                "/Volumes/XDISK/a"):
        assert volume_paths(bad), bad
    rc, out = run("git", "-C", ROOT, "check-ignore", "-q", "--no-index", "private-denylist.txt")
    assert rc == 0, "an in-repo private-denylist.txt must be gitignored"
    rc, out = run("git", "-C", ROOT, "check-ignore", "-q", "--no-index", "assets/templates/private-denylist.example.txt")
    assert rc == 1, "the synthetic example must stay tracked"


@case
def publication_no_secrets_private_paths_or_media():
    found = []
    deny = load_denylist(private_denylist_path())
    for p in tracked_files():
        rel = p.relative_to(ROOT)
        if p.suffix.lower() in MEDIA:
            if rel.parts[:2] == ("docs", "branding") and p.suffix.lower() in {".png", ".jpg", ".jpeg"}:
                continue                               # original brand artwork, made for this repository
            if (rel.parts[:3] == ("assets", "adobe", "previews") and p.suffix.lower() in {".png", ".jpg", ".jpeg"}
                    and p.stat().st_size <= 300 * 1024):
                continue                               # C1 registry stills: synthetic or public-domain, at most 300 KB
            found.append(f"{rel}: media or project file")
            continue
        if rel.parts[:3] == ("docs", "branding", "fonts") and p.suffix.lower() in {".ttf", ".otf", ".woff2"}:
            continue                                   # SIL OFL brand typefaces, licence kept alongside
        try:
            text = p.read_text()
        except (UnicodeDecodeError, OSError):
            found.append(f"{rel}: binary file")
            continue
        if rel.as_posix() == "tests/test_skill.py":
            continue                                   # the patterns themselves
        for label, pat in SECRET_PATTERNS.items():
            for m in re.finditer(pat, text):
                found.append(f"{rel}: {label}: {m.group(0)[:40]}")
        for m in volume_paths(text):
            found.append(f"{rel}: hard-coded volume path: {m[:40]}")
        for _ in private_hits(text, deny):
            found.append(f"{rel}: private term from the local denylist")
    assert not found, "\n  ".join(["publication scan:"] + found)


def main():
    only = sys.argv[sys.argv.index("-k") + 1] if "-k" in sys.argv else ""
    passed = failed = skipped = 0
    for fn in CASES:
        if only not in fn.__name__:
            continue
        try:
            fn()
            print(f"PASS  {fn.__name__}")
            passed += 1
        except Skip as e:
            print(f"SKIP  {fn.__name__}: {e}")
            skipped += 1
        except Exception as e:                         # noqa: BLE001 - report every failure and continue
            print(f"FAIL  {fn.__name__}: {type(e).__name__}: {e}")
            failed += 1
    print(f"\n{passed} passed, {failed} failed, {skipped} skipped")
    return 1 if failed else 0


# the same cases under unittest discovery (python3 -m unittest discover -s tests)
Cases = cases_testcase(__name__, CASES, Skip)


if __name__ == "__main__":
    sys.exit(main())
