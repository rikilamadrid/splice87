#!/usr/bin/env python3
"""SPLICE87 Studio: a local, interactive catalogue of what the skill really does. Standard library only.

  studio.py build [--out DIR] [--quick] [--no-render] [--families a,b] [--catalog DIR]
  studio.py open [--out DIR]
  studio.py registry [--json] [--catalog DIR]

`build` writes a static site (no server, no network resources; fonts and tokens copied from docs/branding) into
FILM_EDITOR_HOME/studio by default and prints the index path. Sections: visual families, motion and titles, maps,
sound and transitions, editorial techniques, plan a film, roadmap.

Previews are rendered with the existing scripts (motion_kit.py through motion_render.swift, sfx_synth.py, sfx_cues.py)
and cached in FILM_EDITOR_HOME/cache/studio, keyed by component, family, seed, content and the source hash of the
scripts that make them, so a rebuild renders only what changed. Each intermediate ProRes render is deleted as soon as
its H.264 preview exists. Renders run one at a time. --quick renders one family; --no-render renders nothing new
(cached previews are still used).

Capabilities are registered one file each in assets/studio/registry/<id>.json (id, section, title, app, status
working|verified|experimental|planned, summary, requires, command, evidence, preview {kind, generate, path},
editable_source); a preview command (preview.generate_argv, or a legacy preview.generate shell string) runs at build
time in a sandboxed throwaway directory with $OUT set, and a failure shows "preview unavailable" without breaking
the build. Section data (demo content, when-not-to, planner hints) lives in
assets/studio/catalog/*.json. --catalog DIR adds DIR/*.json and DIR/registry/*.json. See references/studio.md.
"""
import argparse
import datetime
import hashlib
import html
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from splice_home import data_home  # noqa: E402
import technique_search  # noqa: E402
import creative_direction  # noqa: E402

ASSETS = ROOT / "assets" / "studio"
CATALOG = ASSETS / "catalog"
REGISTRY = ASSETS / "registry"
REG_SECTIONS = ("motion", "maps", "titles", "sound", "editorial", "delivery", "families", "planned")
REG_PLACE = {"motion": "motion", "titles": "motion", "maps": "maps", "sound": "sound", "editorial": "sound",
             "families": "families", "delivery": "roadmap", "planned": "roadmap"}
REG_APPS = ("after-effects", "photoshop", "media-encoder", "illustrator", "premiere", "none")
BRAND = ROOT / "docs" / "branding"
REFS = ROOT / "references"
STATUSES = ("verified", "working", "experimental", "planned")
STATUS_LABEL = {"verified": "Verified", "working": "Working", "experimental": "Experimental", "planned": "Planned"}
MARKER = ".splice87-studio"

RENDER_V = "1"                  # bump when the preview recipe below changes
RENDER_SIZE = (960, 540)
FPS = 24
PREVIEW_W, PREVIEW_H = 640, 360
AUDITION_GAIN_DB = 14           # SFX stems sit near -30 LUFS for the mix; raised for listening here
COMPARE = ("title", "location", "photo_card", "route_map", "photo_stack")
QUICK_FAMILY = "night-atlas"
GEO_COMPONENTS = {"route_map", "globe_zoom", "region_highlight", "map_window"}
DEMO_PALETTE_CUES = [
    {"t": 0.3, "id": "title", "type": "title", "event": "reveal-start", "x": 0.5},
    {"t": 1.6, "id": "m1", "type": "marker", "event": "marker", "x": 0.3},
    {"t": 2.4, "id": "m2", "type": "marker", "event": "marker", "x": 0.55},
    {"t": 3.2, "id": "route", "type": "path", "event": "draw-start", "x": 0.45},
    {"t": 5.6, "id": "route", "type": "path", "event": "draw-end", "x": 0.6},
    {"t": 6.4, "id": "p1", "type": "photo", "event": "land", "x": 0.4},
    {"t": 7.5, "id": "cap", "type": "caption", "event": "land", "x": 0.5},
    {"t": 8.2, "id": "cam", "type": "camera", "event": "camera-move-start", "x": 0.5},
    {"t": 10.0, "id": "cam", "type": "camera", "event": "camera-move-end", "x": 0.5},
]
DEMO_PALETTE_S = 11.0


class StudioError(Exception):
    pass


def esc(s):
    return html.escape(str(s if s is not None else ""), quote=True)


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")[:60] or "x"


def default_out():
    return data_home() / "studio"


def cache_root():
    return data_home() / "cache" / "studio"


def sanitize(text):
    """Error text without personal absolute paths."""
    s = str(text)
    for p, label in ((str(data_home()), "<data home>"), (str(ROOT), "<skill>"), (str(Path.home()), "~"),
                     (tempfile.gettempdir(), "<tmp>")):
        if p and p not in ("/", "."):
            s = s.replace(p, label)
    s = re.sub(r"(?<![\w<])/(?:Users|home|private|var)/[^\s'\"]+", "<path>", s)
    return s[-600:]


def sha(*parts):
    h = hashlib.sha256()
    for p in parts:
        h.update(p if isinstance(p, bytes) else json.dumps(p, sort_keys=True).encode())
        h.update(b"\0")
    return h.hexdigest()


def source_hash(*names):
    return sha(*[(HERE / n).read_bytes() for n in names])[:16]


def kit_hash():
    return source_hash("motion_kit.py", "motion_render.swift", "geodata.py", "sfx_cues.py", "sfx_synth.py")


def sfx_hash():
    return source_hash("sfx_synth.py", "sfx_cues.py")


# ====================================================================== registry
def load_catalog(extra=None):
    """{section: {"about": str, "entries": [...], **other keys}} from assets/studio/catalog/*.json (+ extra dirs)."""
    out = {}
    dirs = [CATALOG] + [Path(d) for d in (extra or [])]
    for d in dirs:
        for p in sorted(Path(d).glob("*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except ValueError as e:
                raise StudioError(f"catalog {p.name}: {e}")
            sec = data.get("section") or p.stem
            cur = out.setdefault(sec, {"about": "", "entries": []})
            for k, v in data.items():
                if k == "entries":
                    cur["entries"] += [dict(e, section=sec, source=p.name) for e in v]
                elif k != "section" and (k not in cur or not cur[k]):
                    cur[k] = v
    for sec in out.values():
        for e in sec["entries"]:
            if e.get("status") not in STATUSES:
                raise StudioError(f"registry entry {e.get('id')!r} ({e.get('source')}): status must be one of {', '.join(STATUSES)}")
            if not e.get("id"):
                raise StudioError(f"a registry entry in {e.get('source')} has no id")
    return out


def load_registry(extra=None, problems=None):
    """Capability files (one per capability): assets/studio/registry/<id>.json plus <dir>/registry/*.json of --catalog.
    Fields: id, section, title, app, status, summary, requires, command, evidence, preview {kind, generate, path},
    editable_source. A malformed file is skipped and recorded in `problems` (never fatal); a working or verified
    entry for an Adobe application without evidence is downgraded to experimental. Registry files arrive through
    reviewed pull requests: they are trusted code, not user input."""
    problems = problems if problems is not None else []
    dirs = [REGISTRY] + [Path(d) / "registry" for d in (extra or [])]
    out, seen = [], set()

    def flag(name, msg):
        problems.append(f"{name}: {msg}")

    for d in dirs:
        for p in sorted(Path(d).glob("*.json")):
            try:
                e = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError) as err:
                flag(p.name, f"not valid JSON ({sanitize(err)[:120]}); skipped")
                continue
            if not isinstance(e, dict):
                flag(p.name, "not a JSON object; skipped")
                continue
            eid = e.get("id")
            if not isinstance(eid, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}", eid):
                flag(p.name, "missing or invalid id; skipped")
                continue
            if eid in seen:
                flag(p.name, f"duplicate id {eid!r}; the first file wins, this one is skipped")
                continue
            if e.get("status") not in STATUSES:
                flag(p.name, f"status must be one of {', '.join(STATUSES)}; skipped")
                continue
            if e.get("section") not in REG_SECTIONS:
                flag(p.name, f"section must be one of {', '.join(REG_SECTIONS)}; skipped")
                continue
            app = e.get("app") or "none"
            if app not in REG_APPS:
                flag(p.name, f"app must be one of {', '.join(REG_APPS)}; skipped")
                continue
            bad = [k for k in ("title", "summary", "command", "evidence", "editable_source")
                   if e.get(k) is not None and not isinstance(e.get(k), str)]
            if bad:
                flag(p.name, f"field(s) {', '.join(bad)} must be text; skipped")
                continue
            if not (e.get("summary") or "").strip():
                flag(p.name, "summary is required; skipped")
                continue
            req = e.get("requires")
            req = [req] if isinstance(req, str) else [str(x) for x in req] if isinstance(req, list) else []
            pv = e.get("preview") if isinstance(e.get("preview"), dict) else {"kind": "none"}
            if "preview" in e and not isinstance(e.get("preview"), (dict, type(None))):
                flag(p.name, "preview must be an object; preview ignored")
            if pv.get("kind", "none") not in ("video", "image", "audio", "none"):
                flag(p.name, "preview.kind must be video, image, audio or none; preview ignored")
                pv = {"kind": "none"}
            argv = pv.get("generate_argv")
            pv = {k: (pv.get(k) if isinstance(pv.get(k), str) else "") for k in ("kind", "generate", "path")}
            pv["kind"] = pv["kind"] or "none"
            if argv is not None:
                pv["generate_argv"] = argv
            why = generate_problem(pv) if pv["kind"] != "none" else ""
            if why:
                flag(p.name, f"{why}; preview not generated")
                pv = dict(pv, generate="", generate_argv=[], blocked=why)
            status = e["status"]
            if status in ("working", "verified") and not (e.get("evidence") or "").strip():
                if app not in ("premiere", "none"):
                    flag(p.name, f"{app} marked {status} without evidence; shown as experimental")
                    status = "experimental"
                else:
                    flag(p.name, f"{status} needs evidence; skipped")
                    continue
            seen.add(eid)
            out.append(dict(e, id=eid, app=app, status=status, requires=req, preview=pv, title=e.get("title") or eid,
                            registry_section=e["section"], section=REG_PLACE[e["section"]], file=p.name))
    return out


def _confined(path, root):
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------------- preview.generate sandbox
# Known tools a preview command may run, besides repository scripts (scripts/...). Shell strings may also use a few
# builtins that cannot reach outside the process on their own.
GEN_TOOLS = ("ffmpeg", "ffprobe", "python3", "swift", "swiftc")
GEN_BUILTINS = ("[", "test", "printf", "echo", "cd", "pwd", "exit", "true", "false", ":")
GEN_TIMEOUT = 300               # seconds of wall clock per preview command
GEN_CPU_S = 300                 # seconds of CPU
GEN_FILE_MB = 64                # largest single file the command may write
GEN_TOTAL_MB = 128              # everything the command leaves in its throwaway directory
SANDBOX_EXEC = "/usr/bin/sandbox-exec" if platform.system() == "Darwin" and Path("/usr/bin/sandbox-exec").is_file() else None


def _gen_word_ok(word):
    if word in GEN_TOOLS or word in GEN_BUILTINS:
        return True
    p = Path(word)
    if p.parts[:1] == ("scripts",) and ".." not in p.parts and len(p.parts) >= 2:
        f = ROOT / p
        return f.is_file() and _confined(f, ROOT / "scripts")
    return False


def _shell_words(cmd):
    """Command words of a shell string (also inside $(...)), or raise ValueError on what cannot be checked."""
    import shlex
    if "`" in cmd or "<<" in cmd:
        raise ValueError("backticks and here-documents are not allowed")
    subs = []

    def take(m):
        subs.append(m.group(1))
        return "SUBST"
    flat = cmd
    for _ in range(4):                              # $(...) without nesting, innermost first
        nxt = re.sub(r"\$\(([^()]*)\)", take, flat)
        if nxt == flat:
            break
        flat = nxt
    if "$(" in flat:
        raise ValueError("nested or unbalanced $( ) is not allowed")
    words = []
    for part in [flat] + subs:
        lex = shlex.shlex(part, posix=True, punctuation_chars=";&|()<>")
        lex.whitespace_split = True
        at_cmd, after_redirect = True, False
        for tok in lex:
            if tok and set(tok) <= set(";&|()"):
                at_cmd, after_redirect = True, False
                continue
            if tok and set(tok) <= set("<>&"):
                after_redirect = True
                continue
            if after_redirect:
                after_redirect = False
                continue
            if at_cmd:
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tok):
                    raise ValueError(f"variable assignment {tok.split('=')[0]}= is not allowed")
                words.append(tok)
                at_cmd = False
    return words


def generate_problem(pv):
    """Why a preview command may not run (text), or "" when it may. argv form: preview.generate_argv, a list whose
    first item is a repository script (scripts/...) or a known tool; a legacy shell string (preview.generate) may use
    only those and a few builtins."""
    argv = pv.get("generate_argv")
    if argv:
        if not isinstance(argv, list) or not all(isinstance(x, str) and x for x in argv):
            return "preview.generate_argv must be a list of non-empty strings"
        if not _gen_word_ok(argv[0]) or argv[0] in GEN_BUILTINS:
            return f"preview.generate_argv runs {argv[0]!r}; only scripts/... and {', '.join(GEN_TOOLS)} are allowed"
        return ""
    cmd = pv.get("generate") or ""
    if not cmd:
        return ""
    try:
        words = _shell_words(cmd)
    except ValueError as err:
        return f"preview.generate: {err}"
    bad = [w for w in words if not _gen_word_ok(w)]
    if bad:
        return (f"preview.generate runs {', '.join(sorted(set(bad)))}; only scripts/..., {', '.join(GEN_TOOLS)} "
                "and simple builtins are allowed (prefer preview.generate_argv)")
    return ""


def _sandbox_profile(work):
    w = str(Path(work).resolve()).replace("\\", "\\\\").replace('"', '\\"')
    t = re.escape(str(Path(tempfile.gettempdir()).resolve())).replace('"', '\\"')
    return ("(version 1)(allow default)(deny network*)(deny file-write*)"
            f'(allow file-write* (subpath "{w}") (literal "/dev/null") (literal "/dev/zero") (literal "/dev/tty")'
            ' (literal "/dev/dtracehelper") (regex #"^/dev/fd/")'
            f' (regex #"^{t}/xcrun_db"))')         # xcrun's lookup cache, which swift writes outside TMPDIR


def _tree_state(root, skip=None, depth=None):
    """{relative path: (size, mtime_ns, mode)} for root (recursively, or `depth` levels), leaving out `skip`."""
    state = {}
    root = Path(root)
    if not root.is_dir():
        return state
    skip = Path(skip).resolve() if skip else None
    base = len(root.parts)
    for d, dirs, files in os.walk(root, followlinks=False):
        dp = Path(d)
        if skip is not None and (dp.resolve() == skip):
            dirs[:] = []
            continue
        names = dirs + files
        if depth is not None and len(dp.parts) - base >= depth - 1:
            dirs[:] = []
        for name in names:
            p = dp / name
            if skip is not None and p.resolve() == skip:
                continue
            try:
                st = p.lstat()
            except OSError:
                continue
            state[p.relative_to(root).as_posix()] = (st.st_size if not p.is_dir() else 0,
                                                     st.st_mtime_ns if not p.is_dir() else 0, st.st_mode)
    return state


def _snapshot(watch, work):
    return {str(r): _tree_state(r, skip=work, depth=dep) for r, dep in watch}


def _snapshot_diff(before, after):
    changed = []
    for root in before:
        a, b = before[root], after.get(root, {})
        for k in sorted(set(a) | set(b)):
            if a.get(k) != b.get(k):
                changed.append(sanitize(str(Path(root) / k)))
    return changed


def _limits():
    import resource
    resource.setrlimit(resource.RLIMIT_FSIZE, (GEN_FILE_MB << 20, GEN_FILE_MB << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (GEN_CPU_S, GEN_CPU_S))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def run_generate(pv, out_root=None, log=print):
    """Run one preview command in a throwaway directory and return (work_out_dir, workdir) or raise StudioError.
    The command runs with cwd = $OUT = <work>/out, a read-only empty HOME, TMPDIR inside the work directory, a minimal
    environment, time, CPU and file-size limits, in its own process group. On macOS it runs under sandbox-exec, which
    denies all network access and every write outside the work directory. Elsewhere a snapshot of the repository,
    the Studio output folder, HOME and the temporary folder is compared after the run, and any change fails it."""
    problem = generate_problem(pv)
    if problem:
        raise StudioError(problem, "violation")
    work = Path(tempfile.mkdtemp(prefix="studio-gen-")).resolve()
    wout, home, tmp = work / "out", work / "home", work / "tmp"
    for d in (wout, home, tmp):
        d.mkdir()
    home.chmod(0o555)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "TMPDIR": str(tmp) + "/",
           "XDG_CACHE_HOME": str(tmp / "cache"), "OUT": str(wout), "SPLICE87": str(ROOT), "LANG": "C.UTF-8",
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"}
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        env[k] = "http://127.0.0.1:9"                   # tools that honour proxies fail fast; sandbox-exec enforces
    if pv.get("generate_argv"):
        argv = [a.replace("$OUT", str(wout)).replace("$SPLICE87", str(ROOT)) for a in pv["generate_argv"]]
        if argv[0].startswith("scripts/"):
            script = str(ROOT / argv[0])
            argv = [shutil.which("python3", path=env["PATH"]) or sys.executable, script, *argv[1:]] \
                if script.endswith(".py") else [script, *argv[1:]]
        else:
            exe = shutil.which(argv[0], path=env["PATH"])
            if not exe:
                shutil.rmtree(work, ignore_errors=True)
                raise StudioError(f"{argv[0]} is not installed")
            argv = [exe, *argv[1:]]
    else:
        argv = ["/bin/sh", "-c", pv["generate"]]
    watch = []
    if not SANDBOX_EXEC:
        watch = [(ROOT, None), (Path(tempfile.gettempdir()), 1), (Path.home(), 1)]
        if out_root is not None:
            watch.append((Path(out_root), None))
        before = _snapshot(watch, work)
    else:
        argv = [SANDBOX_EXEC, "-p", _sandbox_profile(work), *argv]
    try:
        p = subprocess.Popen(argv, cwd=wout, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, start_new_session=True, preexec_fn=_limits)
        try:
            so, se = p.communicate(timeout=GEN_TIMEOUT)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, 9)
            except OSError:
                pass
            p.communicate()
            raise StudioError(f"preview.generate timed out ({GEN_TIMEOUT} s)")
        if not SANDBOX_EXEC:
            changed = _snapshot_diff(before, _snapshot(watch, work))
            if changed:
                raise StudioError("preview.generate changed files outside its directory: " + ", ".join(changed[:5]),
                                  "violation")
        denied = "operation not permitted" in (se or "").lower()
        if p.returncode or denied:
            text = (se or so or "").strip()
            msg = sanitize(text[-300:] or f"exit {p.returncode}")
            raise StudioError(("blocked by the preview sandbox (write outside $OUT or network): " if denied else "") + msg,
                              *(["violation"] if denied else []))
        total = sum(f.lstat().st_size for f in work.rglob("*") if f.is_file() and not f.is_symlink())
        if total > GEN_TOTAL_MB << 20:
            raise StudioError(f"preview.generate wrote more than {GEN_TOTAL_MB} MB", "violation")
        return wout, work
    except BaseException:
        home.chmod(0o755)
        shutil.rmtree(work, ignore_errors=True)
        raise


def registry_preview(e, out, log):
    """Run an entry's preview command (preview.generate_argv, or a legacy preview.generate shell string) through
    run_generate and keep what it wrote in $OUT; return {kind, src} or {error[, violation]}. Never raises.
    preview.path must be relative and inside assets/studio/ (a committed small file) or inside $OUT."""
    pv = e.get("preview") or {}
    kind = pv.get("kind", "none")
    if kind == "none":
        return {}
    dest = out / "media" / "registry" / slug(e["id"])
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)
    try:
        rel = pv.get("path") or ""
        if rel and (Path(rel).is_absolute() or ".." in Path(rel).parts):
            return {"error": "preview.path must be relative, without '..'"}
        if pv.get("blocked"):
            return {"error": pv["blocked"], "violation": True}
        if pv.get("generate") or pv.get("generate_argv"):
            log(f"[registry] {e['id']} preview")
            try:
                wout, work = run_generate(pv, out_root=out, log=log)
            except StudioError as err:
                r = {"error": sanitize(err.args[0])}
                if "violation" in err.args[1:]:
                    r["violation"] = True
                return r
            try:
                for f in sorted(wout.rglob("*")):
                    if f.is_file() and not f.is_symlink() and _confined(f, wout):
                        t = dest / f.relative_to(wout)
                        t.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(f, t)
            finally:
                (work / "home").chmod(0o755)
                shutil.rmtree(work, ignore_errors=True)
        cand = None
        if rel:
            for base in (dest, ASSETS):
                f = base / rel
                if f.is_file() and _confined(f, base):
                    cand = f
                    break
            if cand is None:
                return {"error": "preview.path not found inside $OUT or assets/studio/"}
        else:
            files = sorted(f for f in dest.rglob("*") if f.is_file() and not f.is_symlink() and _confined(f, dest))
            cand = files[0] if files else None
        if cand is None:
            return {"error": "no preview file was written into $OUT"}
        if cand.stat().st_size > 2_000_000:
            return {"error": "preview larger than 2 MB"}
        if not _confined(cand, dest):
            target = dest / cand.name
            shutil.copy2(cand, target)
            cand = target
        return {"kind": kind, "src": cand.relative_to(out).as_posix()}
    except subprocess.TimeoutExpired:
        return {"error": "preview.generate timed out (300 s)"}
    except Exception as err:
        return {"error": sanitize(f"{type(err).__name__}: {err}")}


def registry_block(entries, previews):
    """Cards for C1 registry entries placed in one section."""
    if not entries:
        return ""
    h = []
    for e in entries:
        pv = previews.get(e["id"]) or {}
        if pv.get("src") and pv["kind"] == "video":
            media = f'<video class="pv" src="{esc(pv["src"])}" muted loop playsinline preload="none" controls aria-label="{esc(e.get("title", ""))}"></video>'
        elif pv.get("src") and pv["kind"] == "image":
            media = f'<img class="pv" src="{esc(pv["src"])}" alt="{esc(e.get("title", ""))}" loading="lazy">'
        elif pv.get("src") and pv["kind"] == "audio":
            media = f'<audio controls preload="none" src="{esc(pv["src"])}" aria-label="{esc(e.get("title", ""))}"></audio>'
        elif pv.get("error"):
            media = '<div class="ph"><span>Preview unavailable</span></div>'
        else:
            media = ""
        planned = e["status"] == "planned"
        app = e.get("app") or "none"
        h.append(f'<article class="{"planned" if planned else "regentry"}" data-entry="{esc(e["id"])}" data-status="{e["status"]}">'
                 f'<h3>{esc(e.get("title", e["id"]))} {badge(e["status"])}</h3>'
                 + (f'<p class="mono dim small">{esc(app)}{" · not available yet" if planned else ""}</p>' if app != "none" else "")
                 + media + f'<p>{inline(e.get("summary", ""))}</p>'
                 + (f'<p class="small dim">{"Would require" if planned else "Requires"}: {esc(", ".join(e.get("requires", [])))}</p>' if e.get("requires") else "")
                 + (f'<p class="small dim">Editable source: <code>{esc(e["editable_source"])}</code></p>' if e.get("editable_source") else "")
                 + f'<p class="evidence small"><strong>Evidence:</strong> {inline(e.get("evidence", ""))}</p>'
                 + (cmd_block(e["command"]) if e.get("command") and not planned else "") + "</article>")
    return "".join(h)


def matrix_status(raw):
    """Capability-matrix status text -> studio status."""
    r = re.sub(r"[*`]", "", raw or "").strip()
    low = r.lower()
    if re.match(r"^d\b", low) or low.startswith(("demonstrated", "verified")):
        return "verified"
    if re.match(r"^s\b", low) or low.startswith(("supported", "tested", "implemented", "generated", "documented", "manifest")):
        return "working"
    if re.match(r"^a\b", low) or low.startswith(("unavailable", "not implemented", "separate work")):
        return "planned"
    return "experimental"


# ====================================================================== markdown helpers
def inline(s):
    s = html.escape(s, quote=False)
    s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1", s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<![*\w])\*(?![\s*])(.+?)(?<![\s*])\*(?![*\w])", r"<em>\1</em>", s)
    s = re.sub(r"\[(meas|obs|inf)\]", r'<span class="ev ev-\1">\1</span>', s)
    return re.sub(r"https?://", "", s)


def md(text):
    """Small Markdown subset: paragraphs, nested - / 1. lists, inline code, bold, italics."""
    out, stack, para = [], [], []

    def flush():
        if para:
            out.append("<p>" + inline(" ".join(para)) + "</p>")
            para.clear()
    for raw in text.splitlines():
        if raw.startswith("#") or raw.startswith("|"):
            continue
        m = re.match(r"^(\s*)([-*]|\d+\.)\s+(.*)$", raw)
        if m:
            flush()
            ind, tag = len(m.group(1)), "ol" if m.group(2)[0].isdigit() else "ul"
            while stack and stack[-1][0] > ind:
                out.append(f"</li></{stack.pop()[1]}>")
            if stack and stack[-1][0] == ind:
                out.append("</li>")
            else:
                out.append(f"<{tag}>")
                stack.append((ind, tag))
            out.append("<li>" + inline(m.group(3)))
        elif not raw.strip():
            continue
        elif stack:
            out.append(" " + inline(raw.strip()))
        else:
            para.append(raw.strip())
    flush()
    while stack:
        out.append(f"</li></{stack.pop()[1]}>")
    return "".join(out)


def md_sections(path):
    """[(heading, level, body)] for ## and ### headings."""
    secs, cur, buf = [], None, []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        m = re.match(r"^(#{2,3}) (.+?)\s*$", line)
        if m:
            if cur:
                secs.append((cur[0], cur[1], "\n".join(buf)))
            cur, buf = (m.group(2), len(m.group(1))), []
        elif cur:
            buf.append(line)
    if cur:
        secs.append((cur[0], cur[1], "\n".join(buf)))
    return secs


def md_section(path, startswith):
    for h, _, body in md_sections(path):
        if h.startswith(startswith):
            return body
    return ""


def md_tables(text):
    """[(header cells, [row cells])] for every pipe table in text (raw cell Markdown)."""
    tables, cur = [], None
    for line in text.splitlines():
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if cur is None:
                cur = (cells, [])
            elif all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                continue
            else:
                cur[1].append(cells)
        elif cur is not None:
            tables.append(cur)
            cur = None
    if cur is not None:
        tables.append(cur)
    return tables


# ====================================================================== data collection
FIELD_RE = re.compile(r"^- \*\*(.+?):\*\*\s*(.*)$")


def card_fields(text):
    fields, cur = {}, None
    for line in text.splitlines()[1:]:
        m = FIELD_RE.match(line)
        if m:
            cur = m.group(1)
            fields[cur] = m.group(2)
        elif cur and line.strip():
            fields[cur] += " " + line.strip().lstrip("-").strip()
    return fields


def collect_techniques():
    cards = technique_search.load_cards()
    type_tags = creative_direction.TYPE_TAGS
    out = []
    for c in cards.values():
        text = c.get("text", "")
        f = card_fields(text)
        body = "\n".join(text.splitlines()[1:])
        build = f.get("Build", "")
        routes = set()
        for grp in re.findall(r"\b([KRNSAM](?:\s*(?:or|and|\+|/|,)\s*[KRNSAM])*)\s*:", build):
            routes |= set(re.findall(r"[KRNSAM]", grp))
        leave = next((v for k, v in f.items() if k.lower().startswith("leave out")), "")
        if not leave:
            m = re.search(r"\*\*A map decorates \(leave it out\) when:\*\*", body)
            leave = "see below" if m else ""
        out.append({"id": c["id"], "name": c["name"], "file": c["file"].replace(".md", ""), "tags": c["tags"],
                    "types": [t for t, tags in type_tags.items() if any(x in c["tags"] for x in tags)],
                    "what": f.get("What") or f.get("Job") or "", "job": f.get("Job", ""),
                    "use": f.get("Use when", ""), "leave": leave, "routes": sorted(routes),
                    "evidence": sorted(set(re.findall(r"\[(meas|obs|inf)\]", text))), "body": md(body)})
    return out


def plan_data(catalog):
    has = list(creative_direction.HAS_TAGS)
    ids = list(technique_search.load_cards())
    pos = {i: n for n, i in enumerate(ids)}
    combos = {}
    for ft in creative_direction.FILM_TYPES:
        for mask in range(1 << len(has)):
            sel = [h for i, h in enumerate(has) if mask >> i & 1]
            combos[ft + "|" + ",".join(sel)] = [pos[i] for i, _ in creative_direction.suggest(ft, sel)]
    plan = catalog.get("plan", {})
    return {"film_types": creative_direction.FILM_TYPES, "has": has, "ids": ids, "suggest": combos,
            "families": plan.get("families_by_film_type", {}), "components": plan.get("components_by_material", {}),
            "notes": plan.get("material_notes", {})}


def families_data():
    import motion_kit as mk
    fams = []
    for name, fam in mk.FAMILIES.items():
        st = mk.make_style(name, 0)
        seeds = []
        for s in range(1, 6):
            v = mk.make_style(name, s)
            seeds.append({"seed": s, "palette": {k: v["palette"][k] for k in ("ground", "ink", "subject", "counter", "accent")},
                          "display": v["type"]["display"]["font"], "reveal": v["kit"]["title_reveal"],
                          "stack": v["kit"]["stack_layout"], "marker": v["kit"]["marker"], "route": v["kit"]["route_style"]})
        fams.append({"name": name, "about": fam["about"], "palette": st["palette"],
                     "type": {k: st["type"][k]["font"] for k in ("display", "editorial", "label", "hand", "mono")},
                     "kit": st["kit"], "motion": {k: st["motion"][k] for k in ("tempo", "hold", "settle")},
                     "texture": st["texture"], "photo": st["photo"], "sound": st["sound"]["palette"],
                     "contrast": round(mk.contrast(st["palette"]["ink"], st["palette"]["ground"]), 1), "seeds": seeds})
    return fams


def roadmap_items():
    """Bullets from docs/roadmap.md sections that describe work not available today."""
    want = ("Next", "In development", "Planned", "Experimental", "After ", "Future exploration")
    items = []
    for head, _, body in md_sections(ROOT / "docs" / "roadmap.md"):
        if not head.startswith(want):
            continue
        cur = None
        for line in body.splitlines():
            if line.startswith("- "):
                cur = line[2:].strip()
                items.append([head, cur])
            elif cur is not None and line.startswith("  ") and line.strip():
                items[-1][1] += " " + line.strip()
        cur = None
    out = []
    for head, text in items:
        status = "planned"
        if head.startswith("Experimental") and not re.search(r"\bplanned\b|does not|not yet", text, re.I):
            status = "experimental"
        out.append({"id": "roadmap." + slug(head)[:24] + "." + slug(re.sub(r"[*`]", "", text))[:40], "title": text,
                    "group": head, "status": status, "requires": [], "evidence": "docs/roadmap.md: " + head, "command": ""})
    return out


def matrix_entries():
    """Capability-matrix rows as registry entries, grouped by matrix section."""
    groups = []
    for head, _, body in md_sections(REFS / "capability-matrix.md"):
        for header, rows in md_tables(body):
            low = [h.lower() for h in header]
            if "status" in low:
                si = low.index("status")
            elif "level" in low:
                si = low.index("level")
            else:
                continue
            ents = []
            for r in rows:
                if len(r) <= si:
                    continue
                name = r[0] if si != 0 else r[1]
                raw = r[si]
                rest = " ".join(c for i, c in enumerate(r) if i not in (0, si))
                if si == 0:
                    name, rest = r[1], ""
                ents.append({"id": "matrix." + slug(head)[:20] + "." + slug(re.sub(r"[*`]", "", name))[:40],
                             "title": name, "status": matrix_status(raw), "raw": re.sub(r"[*]", "", raw),
                             "evidence": rest, "requires": ["Premiere (prmcp)"] if head.startswith(("Editing", "Photography", "Colour", "Typography", "Audit")) else [],
                             "command": "", "group": head})
            if ents:
                groups.append({"head": head, "header": header, "entries": ents, "level_table": si == 0})
    return groups


def sfx_vocab():
    rows = {}
    for header, tab in md_tables(md_section(REFS / "sfx-vocabulary.md", "1.")):
        for r in tab:
            for name in re.findall(r"`([a-z-]+)`", r[0]):
                rows[name] = {"job": r[1] if len(r) > 1 else "", "leave": r[2] if len(r) > 2 else ""}
    return rows


# ====================================================================== rendering
def have(binary):
    return bool(shutil.which(binary))


def can_render_motion():
    if not have("ffmpeg"):
        return False, "ffmpeg is not installed"
    if os.environ.get("FE_MOTION_BIN"):
        return True, ""
    if platform.system() != "Darwin" or not have("swiftc"):
        return False, "the motion renderer needs macOS with swiftc (Xcode command-line tools)"
    return True, ""


def geodata_ready():
    try:
        import geodata
        rows = geodata.status()
    except Exception:
        return False
    need = [r for r in rows if not geodata.ASSETS[r["key"]].get("optional")]
    return all(r["present"] and r.get("extracted", True) for r in need)


def ff(*args):
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], capture_output=True, text=True)
    if r.returncode:
        raise StudioError("ffmpeg: " + sanitize(r.stderr.strip()[-400:]))


def demo_images(cache):
    """Generated stand-ins for photographs and a scanned page (no real media)."""
    d = cache / "demo-assets-v1"
    if (d / "doc.png").is_file():
        return d
    d.mkdir(parents=True, exist_ok=True)
    for i, (w, h) in enumerate(((640, 427), (427, 640), (640, 480), (600, 450))):
        ff("-f", "lavfi", "-i", f"gradients=s={w}x{h}:c0=0x2b4a5a:c1=0xd9b27c:x0=0:y0=0:x1={w}:y1={h}:seed={i + 3}",
           "-frames:v", "1", d / f"p{i + 1}.jpg")
    chain = ["drawbox=x=60:y=70:w=300:h=20:c=0x2a2018@0.9:t=fill"] + [
        f"drawbox=x=60:y={130 + 34 * i}:w={380 + (i * 37) % 120}:h=9:c=0x2a2018@0.75:t=fill" for i in range(18)]
    ff("-f", "lavfi", "-i", "color=c=0xf1e9d2:s=560x760", "-vf", ",".join(chain), "-frames:v", "1", d / "doc.png")
    return d


IMG_COMPONENTS = {"photo_card", "photo_stack", "document", "map_window"}
IMG_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"}
DOC_WORDS = re.compile(r"\b(document|letter|page|newspaper|manuscript|scan|text|map|chart|plan|engraving)\b", re.I)
SAMPLES_MAX = 6
SAMPLE_EDGE = 1600
CAPTION_MAX = 60


def licence_ok(lic):
    """(allowed, needs_attribution) for a licence string: public domain / CC0, or CC BY without SA, NC or ND."""
    low = (lic or "").lower().replace("-", " ").replace("_", " ")
    if re.search(r"public domain|\bpd\b|\bpdm\b|cc0|cc zero|no known copyright", low):
        return True, False
    if re.search(r"\bcc by\b|creative commons attribution", low) and not re.search(r"\b(sa|nc|nd)\b|sharealike|share alike|noncommercial|noderiv", low):
        return True, True
    return False, False


def _prov_items(data):
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for k in ("items", "files", "sources", "assets", "images", "entries"):
            if isinstance(data.get(k), list):
                return [x for x in data[k] if isinstance(x, dict)]
        rows = []
        for k, v in data.items():
            if isinstance(v, dict):
                rows.append(dict(v, file=v.get("file") or k))
        return rows
    return []


def _first(d, *keys):
    for k in keys:
        v = d.get(k)
        if isinstance(v, (str, int, float)) and str(v).strip():
            return str(v).strip()
        if isinstance(v, dict):
            for kk in ("name", "id", "spdx", "title", "url"):
                if isinstance(v.get(kk), str) and v[kk].strip():
                    return v[kk].strip()
        if isinstance(v, list) and v and isinstance(v[0], str):
            return ", ".join(v)
    return ""


def _date_of(raw):
    """A year if the date text holds one, else the bounded text."""
    m = re.search(r"\b(1[0-9]{3}|20[0-9]{2})\b", raw or "")
    return m.group(1) if m else clean_text(raw, 24)


def clean_text(s, limit=CAPTION_MAX):
    """Plain text for an on-screen label: control characters dropped, whitespace collapsed, length bounded (HTML
    escaping happens where the page is written)."""
    t = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", str(s or "")).split())
    if len(t) > limit:
        t = t[:limit - 1].rstrip(" ,;:-") + "\u2026"
    return t


def _caption(title, date):
    date = clean_text(date, 24)
    if date and date not in str(title):
        return f"{clean_text(title, max(CAPTION_MAX - len(date) - 2, 12))}, {date}"
    return clean_text(title, CAPTION_MAX)


def localize_demo(component, demo, imgs):
    """Demo content with the first sample photograph's own caption (and place) when real images are in use;
    otherwise DEMO unchanged. Deterministic: depends only on the credits."""
    if not demo or not imgs or imgs.get("generated"):
        return demo
    first = next((c for c in imgs.get("credits") or [] if c.get("used_as") == "photograph"), None)
    if not first:
        return demo
    if component == "photo_card" and first.get("caption"):
        return dict(demo, caption=first["caption"])
    if component == "location" and first.get("place"):
        out = {k: v for k, v in demo.items() if k not in ("coord", "locator")}
        out["place"] = first["place"]
        out["date"] = first.get("date") or out.get("date")
        return out
    return demo


def sample_images(src, cache, log=print):
    """Read-only: pick up to six public-domain / CC0 / CC BY images listed in SRC/PROVENANCE.json and write small
    derivatives (<= 1600 px) into the cache. Returns an image set, or None (the generated stand-ins are used)."""
    src = Path(src).expanduser()
    prov = src / "PROVENANCE.json"
    if not prov.is_file():
        log(f"sample images: no PROVENANCE.json in {sanitize(src)}; using generated images")
        return None
    try:
        items = _prov_items(json.loads(prov.read_text(encoding="utf-8")))
    except (OSError, ValueError) as e:
        log(f"sample images: cannot read PROVENANCE.json ({sanitize(e)}); using generated images")
        return None
    picked = []
    for it in items:
        rel = _first(it, "file", "path", "filename", "local", "local_path", "name")
        lic = _first(it, "licence", "license", "rights", "license_short", "licence_short")
        ok, attrib = licence_ok(lic)
        if not ok or not rel or Path(rel).suffix.lower() not in IMG_EXT:
            continue
        f = (prov.parent / rel)
        if not f.is_file():
            hits = [h for h in src.rglob(Path(rel).name) if h.is_file()]
            f = hits[0] if hits else None
        if f is None:
            continue
        kind = " ".join(_first(it, k) for k in ("kind", "type", "category", "tags", "title", "description"))
        picked.append({"path": f, "title": _first(it, "title", "name") or Path(rel).stem, "source": _first(it, "source", "source_url", "url", "page", "institution", "collection"),
                       "author": _first(it, "author", "creator", "artist", "photographer"), "licence": lic,
                       "date": _date_of(_first(it, "date", "date_created", "created", "year", "dated", "date_taken")),
                       "place": clean_text(_first(it, "place", "location", "city", "where"), 40), "attribution": attrib,
                       "doc": bool(DOC_WORDS.search(kind))})
    if not picked:
        log("sample images: no public-domain, CC0 or CC BY images listed; using generated images")
        return None
    docs = [x for x in picked if x["doc"]][:1]
    photos = [x for x in picked if not x["doc"]][:SAMPLES_MAX - len(docs)]
    chosen = photos + docs
    key = sha({"v": "samples-2", "edge": SAMPLE_EDGE, "files": [(x["title"], x["date"], x["place"], x["path"].name, x["path"].stat().st_size, int(x["path"].stat().st_mtime)) for x in chosen]})[:16]
    d = cache / "samples" / key
    if not (d / "set.json").is_file():
        part = cache / "samples" / (key + ".part")
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir(parents=True)
        gen = demo_images(cache)
        scale = f"scale='min({SAMPLE_EDGE},iw)':'min({SAMPLE_EDGE},ih)':force_original_aspect_ratio=decrease"
        names = []
        for i, x in enumerate(photos):
            name = f"p{i + 1}.jpg" if i < 4 else f"extra{i - 3}.jpg"
            ff("-i", x["path"], "-vf", scale, "-frames:v", "1", "-q:v", "3", part / name)     # reads the original, writes only into the cache
            names.append(name)
        for i in range(len(photos), 4):                 # fewer than four photographs: repeat, so a stack still has four
            if photos:
                shutil.copy2(part / names[i % len(photos)], part / f"p{i + 1}.jpg")
        if docs:
            ff("-i", docs[0]["path"], "-vf", scale, "-frames:v", "1", part / "doc.png")
        else:
            shutil.copy2(gen / "doc.png", part / "doc.png")
        if photos:
            shutil.copy2(part / "p1.jpg", part / "backdrop.jpg")
        credits = [{"title": x["title"], "source": x["source"], "author": x["author"], "licence": x["licence"],
                    "attribution": x["attribution"], "used_as": "document" if x["doc"] else "photograph",
                    "date": x["date"], "place": x["place"], "caption": _caption(x["title"], x["date"])} for x in chosen]
        (part / "set.json").write_text(json.dumps({"credits": credits}, indent=1, ensure_ascii=False))
        shutil.rmtree(d, ignore_errors=True)
        part.rename(d)
    h = sha(*[(d / n).read_bytes() for n in ("p1.jpg", "p2.jpg", "p3.jpg", "p4.jpg", "doc.png")])[:16]
    meta = json.loads((d / "set.json").read_text())
    return {"dir": d, "hash": h, "credits": meta["credits"], "backdrop": d / "backdrop.jpg" if (d / "backdrop.jpg").is_file() else None,
            "generated": False}


def generated_images(cache):
    return {"dir": None, "hash": "generated-v1", "credits": [], "backdrop": None, "generated": True, "cache": cache}


def images_dir(imgs, cache):
    return imgs["dir"] if imgs and imgs.get("dir") else demo_images(cache)


def motion_key(component, family, seed, content_tpl, imgs=None):
    k = {"v": RENDER_V, "c": component, "f": family, "s": seed, "content": content_tpl, "kit": kit_hash(),
         "size": RENDER_SIZE, "fps": FPS, "w": PREVIEW_W}
    if component in IMG_COMPONENTS and imgs and not imgs.get("generated"):
        k["images"] = imgs["hash"]                      # real photographs change the picture: a new key
    return sha(k)[:20]


def fill(obj, img):
    if isinstance(obj, str):
        return obj.replace("{img}", str(img))
    if isinstance(obj, list):
        return [fill(x, img) for x in obj]
    if isinstance(obj, dict):
        return {k: fill(v, img) for k, v in obj.items()}
    return obj


def shown_content(obj):
    """Content as shown to a reader: image placeholders become project-relative paths."""
    return json.loads(json.dumps(obj).replace("{img}/", "photos/"))


def to_preview(mov, wav, dur, dest_mp4, dest_jpg, still_t, backdrop=None):
    g = f"gradients=s={PREVIEW_W}x{PREVIEW_H}:c0=0x2e3b44:c1=0x8b7b66:x0=0:y0=0:x1={PREVIEW_W}:y1={PREVIEW_H}:seed=3"
    args = ["-f", "lavfi", "-i", g, "-i", mov]
    if backdrop:                                  # a photograph stands in for the footage under a map window
        args = ["-loop", "1", "-framerate", str(FPS), "-i", backdrop, "-i", mov]
    amap = []
    if wav and Path(wav).is_file():
        args += ["-i", wav]
        amap = ["-map", "2:a", "-af", f"volume={AUDITION_GAIN_DB}dB,alimiter=limit=0.89", "-c:a", "aac", "-b:a", "64k"]
    ff(*args, "-filter_complex", f"[0:v]scale={PREVIEW_W}:{PREVIEW_H}:force_original_aspect_ratio=increase,crop={PREVIEW_W}:{PREVIEW_H},setsar=1[b];[1:v]scale={PREVIEW_W}:-2:flags=lanczos[g];[b][g]overlay=shortest=1,format=yuv420p[v]",
       "-map", "[v]", *amap, "-t", f"{dur:.3f}", "-c:v", "libx264", "-preset", "slow", "-crf", "27", "-pix_fmt", "yuv420p",
       "-movflags", "+faststart", dest_mp4)
    ff("-ss", f"{max(0.0, min(still_t, dur - 0.1)):.3f}", "-i", dest_mp4, "-frames:v", "1", "-q:v", "5", dest_jpg)


def render_motion(component, family, seed, content_tpl, cache, log, imgs=None):
    """Cached preview of one component in one family: {mp4, jpg, duration_s, ...} or {error}."""
    import motion_kit as mk
    key = motion_key(component, family, seed, content_tpl, imgs)
    d = cache / "motion" / key
    if (d / "meta.json").is_file():
        return dict(json.loads((d / "meta.json").read_text()), dir=d, cached=True)
    t0 = time.time()
    tmp_root = cache / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="render-", dir=tmp_root))
    try:
        img = images_dir(imgs, cache)
        (tmp / "style.json").write_text(json.dumps(mk.make_style(family, seed, "SPLICE87 Studio")))
        (tmp / "content.json").write_text(json.dumps(fill(content_tpl, img)))
        out = tmp / f"{component}_{family}_v01"
        mk.render_component(component, tmp / "style.json", tmp / "content.json", out, size=RENDER_SIZE, fps=FPS, sfx=True,
                            do_preview=False, log=lambda *a, **k: None)
        man = json.loads((out / "manifest.json").read_text())
        dur = float(man["duration_s"])
        part = cache / "motion" / (key + ".part")
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir(parents=True)
        pts = man.get("preview_t") or []
        still_t = pts[3] if len(pts) > 3 else dur * 0.6
        backdrop = imgs.get("backdrop") if imgs and component == "map_window" else None
        to_preview(out / man["movie"], out / "sfx.wav", dur, part / "preview.mp4", part / "still.jpg", still_t, backdrop)
        meta = {"component": component, "family": family, "seed": seed, "duration_s": round(dur, 2),
                "kit_version": man.get("kit_version"), "style_hash": (man.get("style") or {}).get("hash", "")[:12],
                "honesty": man.get("honesty") or {}, "geodata": bool(man.get("geodata_sources")),
                "attribution": man.get("attribution"), "warnings": [sanitize(w) for w in man.get("warnings") or []],
                "sfx": {k: v for k, v in (man.get("sfx") or {}).items() if k in ("palette", "events", "dropped")},
                "render_s": round(time.time() - t0, 1), "rendered": datetime.date.today().isoformat()}
        (part / "meta.json").write_text(json.dumps(meta, indent=1))
        shutil.rmtree(d, ignore_errors=True)
        part.rename(d)
        return dict(meta, dir=d, cached=False)
    except Exception as e:  # a failed render is reported in the site, never fatal
        return {"error": sanitize(f"{type(e).__name__}: {e}")}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)     # the ProRes intermediate goes as soon as the preview exists


def render_sfx(cat, cache):
    import sfx_synth as syn
    key = sha({"v": RENDER_V, "cat": cat, "src": sfx_hash()})[:20]
    d = cache / "sfx" / key
    if (d / "meta.json").is_file():
        return dict(json.loads((d / "meta.json").read_text()), dir=d)
    try:
        dur = {"pen-draw": 1.6, "circle-scribble": 1.2}.get(cat, 6.0 if cat in syn.LOOPS else None)
        xs = syn.render(cat, syn.category_seed(cat, 0), duration=dur)
        part = cache / "sfx" / (key + ".part")
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir(parents=True)
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td) / "a.wav"
            syn.write_wav(wav, xs)
            ff("-i", wav, "-c:a", "aac", "-b:a", "96k", part / "sound.m4a")
        meta = {"category": cat, "duration_s": round(len(xs) / syn.SR, 2), "peak_dbfs": round(syn.db(syn.peak_of(xs)), 1)}
        (part / "meta.json").write_text(json.dumps(meta))
        shutil.rmtree(d, ignore_errors=True)
        part.rename(d)
        return dict(meta, dir=d)
    except Exception as e:
        return {"error": sanitize(f"{type(e).__name__}: {e}")}


def render_palette(pal, cache):
    import sfx_cues
    key = sha({"v": RENDER_V, "pal": pal, "cues": DEMO_PALETTE_CUES, "src": sfx_hash()})[:20]
    d = cache / "palette" / key
    if (d / "meta.json").is_file():
        return dict(json.loads((d / "meta.json").read_text()), dir=d)
    try:
        part = cache / "palette" / (key + ".part")
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir(parents=True)
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td) / "stem.wav"
            rep, _ = sfx_cues.run({"palette": pal, "fps": 30, "duration": DEMO_PALETTE_S, "out": str(wav), "seed": 0,
                                   "width": 1920, "report": str(Path(td) / "r.json")}, DEMO_PALETTE_CUES)
            audible = bool(rep["events"])
            if audible:
                ff("-i", wav, "-af", f"volume={AUDITION_GAIN_DB}dB,alimiter=limit=0.89", "-c:a", "aac", "-b:a", "96k",
                   part / "stem.m4a")
        meta = {"palette": pal, "audible": audible,
                "events": [{"t": e["t"], "event": e.get("event"), "cat": e.get("cat")} for e in rep["events"]],
                "dropped": [{"t": round(float(x.get("t", 0)), 2), "event": x.get("event"), "why": x.get("reason") or x.get("why")}
                            for x in rep.get("dropped", [])],
                "short_term_max_lufs": rep["loudness"].get("short_term_max_lufs")}
        (part / "meta.json").write_text(json.dumps(meta))
        shutil.rmtree(d, ignore_errors=True)
        part.rename(d)
        return dict(meta, dir=d)
    except Exception as e:
        return {"error": sanitize(f"{type(e).__name__}: {e}")}


def seed_fallback(family, component):
    p = data_home() / "contributions" / "studio-seed" / "kit-gallery-1.1" / "previews" / family / component / "horizontal" / "preview.jpg"
    return p if p.is_file() else None


# ====================================================================== site
class Media:
    """Links cached files into OUT/media (hard link when possible) and returns site-relative paths."""

    def __init__(self, out):
        self.out = out
        self.bytes = 0

    def put(self, src, rel):
        dest = self.out / "media" / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            dest.unlink()
        try:
            os.link(src, dest)
        except OSError:
            shutil.copy2(src, dest)
        self.bytes += dest.stat().st_size
        return "media/" + rel


def badge(status, raw=None):
    label = STATUS_LABEL[status]
    extra = f' title="{esc(raw)}"' if raw else ""
    return f'<span class="badge b-{status}"{extra}>{label}{(" · " + esc(raw)) if raw and raw != label else ""}</span>'


def cmd_block(cmd, label="Copy"):
    return (f'<div class="cmd"><pre><code>{esc(cmd)}</code></pre>'
            f'<button type="button" class="copy" aria-label="Copy command">{label}</button></div>')


def swatches(pal, keys=None):
    keys = keys or [k for k in pal]
    return '<ul class="sw" role="list">' + "".join(
        f'<li><span class="chip" style="background:{esc(pal[k])}"></span><span class="mono">{esc(k)}</span>'
        f'<span class="mono dim">{esc(pal[k])}</span></li>' for k in keys) + "</ul>"


def video_block(m, alt, poster_only=False):
    if not m:
        return '<div class="ph"><span>Not rendered in this build</span></div>'
    if m.get("mp4") and not poster_only:
        return (f'<video class="pv" src="{esc(m["mp4"])}" poster="{esc(m["jpg"])}" muted loop playsinline preload="none" controls '
                f'aria-label="{esc(alt)}"></video>')
    if m.get("jpg"):
        return f'<img class="pv" src="{esc(m["jpg"])}" alt="{esc(alt)}" loading="lazy">'
    if m.get("fallback"):
        return (f'<figure class="fb"><img src="{esc(m["fallback"])}" alt="{esc(alt)} (earlier gallery contact sheet)" loading="lazy">'
                '<figcaption>Earlier gallery (kit 1.1.0 contact sheet), not rendered by this build.</figcaption></figure>')
    if m.get("error"):
        return f'<div class="ph err"><span>Render failed</span><code>{esc(m["error"][-240:])}</code></div>'
    if m.get("note"):
        return f'<div class="ph"><span>{inline(m["note"])}</span></div>'
    return '<div class="ph"><span>Not rendered in this build</span></div>'


def build_site(out, quick=False, no_render=False, families=None, catalog_dirs=None, log=print, samples=None):
    import motion_kit as mk
    import sfx_synth as syn
    import sfx_cues
    t_start = time.time()
    out = Path(out).expanduser()
    if out.exists() and any(out.iterdir()) and not (out / MARKER).is_file():
        raise StudioError(f"{sanitize(out)} exists and is not a Studio folder; choose an empty or new --out")
    out.mkdir(parents=True, exist_ok=True)
    (out / MARKER).write_text("SPLICE87 Studio output; safe to delete and rebuild\n")
    shutil.rmtree(out / "media", ignore_errors=True)
    cache = cache_root()
    cache.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(cache / "tmp", ignore_errors=True)

    catalog = load_catalog(catalog_dirs)
    reg_problems = []
    caps = load_registry(catalog_dirs, reg_problems)
    for rp in reg_problems:
        log(f"registry problem: {rp}")
    samples = samples or os.environ.get("SPLICE87_STUDIO_SAMPLES")
    imgs = None
    if samples and have("ffmpeg"):
        try:
            imgs = sample_images(samples, cache, log)
        except Exception as e:                       # never fatal: the generated stand-ins are used
            log(f"sample images: {sanitize(e)}; using generated images")
            imgs = None
    imgs = imgs or generated_images(cache)
    all_fams = list(mk.FAMILIES)
    bad = [f for f in (families or []) if f not in mk.FAMILIES]
    fams = [f for f in (families or ([QUICK_FAMILY] if quick else all_fams)) if f in mk.FAMILIES]
    if quick:
        fams = fams[:1]
    if bad or not fams:
        raise StudioError(f"--families: one or more of {', '.join(all_fams)}")
    featured = fams[0]
    can, why_not = can_render_motion()
    geo = geodata_ready()
    render = can and not no_render
    media = Media(out)
    notes = []
    if no_render:
        notes.append("Built with --no-render: only previews already in the cache are shown.")
    elif not can:
        notes.append(f"Motion previews not rendered: {why_not}.")
    if not geo:
        notes.append("Natural Earth data is missing: maps need `python3 scripts/geodata.py fetch`.")
    if quick:
        notes.append(f"Quick build: motion previews for {featured} only.")

    # ---------------------------------------------------------------- motion renders (serial)
    motion_cat = {e["component"]: e for e in catalog.get("motion", {}).get("entries", []) if e.get("component")}
    previews = {}     # (family, component) -> media dict
    failures = []
    jobs = [(f, c) for f in fams for c in mk.COMPONENTS]
    jobs.sort(key=lambda j: (j[0] != featured,))
    for n, (fam, comp) in enumerate(jobs, 1):
        ent = motion_cat.get(comp, {})
        content = ent.get("demo") if geo else (ent.get("demo_no_geodata") or ent.get("demo"))
        if content is None:
            continue
        if comp in GEO_COMPONENTS and not geo:
            previews[(fam, comp)] = {"note": "Needs Natural Earth data: run `python3 scripts/geodata.py fetch`."}
            continue
        content = localize_demo(comp, content, imgs)
        key_probe = motion_key(comp, fam, 0, content, imgs)
        cached = (cache / "motion" / key_probe / "meta.json").is_file()
        if not render and not cached:
            fb = seed_fallback(fam, comp)
            previews[(fam, comp)] = {"fallback": media.put(fb, f"seed/{fam}/{comp}.jpg")} if fb else {}
            continue
        log(f"[{n}/{len(jobs)}] {comp} · {fam}{' (cached)' if cached else ''}")
        r = render_motion(comp, fam, 0, content, cache, log, imgs)
        if r.get("error"):
            failures.append(f"{comp} · {fam}: {r['error'][-200:]}")
            log(f"  failed: {r['error'][-300:]}")
            previews[(fam, comp)] = {"error": r["error"]}
            continue
        d = r.pop("dir")
        r["mp4"] = media.put(d / "preview.mp4", f"motion/{fam}/{comp}.mp4")
        r["jpg"] = media.put(d / "still.jpg", f"motion/{fam}/{comp}.jpg")
        previews[(fam, comp)] = r
    # the actual-route demo for the maps section
    maps_cat = catalog.get("maps", {}).get("entries", [])
    map_media = {}
    for e in maps_cat:
        if e.get("from_motion"):
            map_media[e["id"]] = previews.get((featured, e["from_motion"]))
        elif e.get("demo") and e.get("component"):
            if not geo:
                map_media[e["id"]] = {"note": "Needs Natural Earth data: run `python3 scripts/geodata.py fetch`."}
                continue
            key_probe = motion_key(e["component"], featured, 0, e["demo"], imgs)
            if not render and not (cache / "motion" / key_probe / "meta.json").is_file():
                map_media[e["id"]] = {}
                continue
            log(f"[maps] {e['id']} · {featured}")
            r = render_motion(e["component"], featured, 0, e["demo"], cache, log, imgs)
            if r.get("error"):
                failures.append(f"{e['id']}: {r['error'][-200:]}")
                map_media[e["id"]] = {"error": r["error"]}
                continue
            d = r.pop("dir")
            r["mp4"] = media.put(d / "preview.mp4", f"maps/{slug(e['id'])}.mp4")
            r["jpg"] = media.put(d / "still.jpg", f"maps/{slug(e['id'])}.jpg")
            map_media[e["id"]] = r

    # ---------------------------------------------------------------- sound renders
    sounds, palettes = {}, {}
    for cat in syn.CATEGORIES:
        key_probe = sha({"v": RENDER_V, "cat": cat, "src": sfx_hash()})[:20]
        if no_render and not (cache / "sfx" / key_probe / "meta.json").is_file():
            continue
        if not have("ffmpeg"):
            break
        log(f"[sfx] {cat}")
        r = render_sfx(cat, cache)
        if r.get("error"):
            failures.append(f"sfx {cat}: {r['error'][-200:]}")
            sounds[cat] = r
            continue
        d = r.pop("dir")
        r["m4a"] = media.put(d / "sound.m4a", f"sfx/{cat}.m4a")
        sounds[cat] = r
    for pal in sfx_cues.PALETTES:
        key_probe = sha({"v": RENDER_V, "pal": pal, "cues": DEMO_PALETTE_CUES, "src": sfx_hash()})[:20]
        if (no_render and not (cache / "palette" / key_probe / "meta.json").is_file()) or not have("ffmpeg"):
            continue
        log(f"[palette] {pal}")
        r = render_palette(pal, cache)
        if r.get("error"):
            failures.append(f"palette {pal}: {r['error'][-200:]}")
            palettes[pal] = r
            continue
        d = r.pop("dir")
        if r.get("audible"):
            r["m4a"] = media.put(d / "stem.m4a", f"sfx/palette-{pal}.m4a")
        palettes[pal] = r

    # ---------------------------------------------------------------- registry capability previews
    cap_previews = {}
    for e in caps:
        if e["status"] == "planned" or no_render:
            continue
        r = registry_preview(e, out, log)
        if r.get("error"):
            failures.append(f"registry {e['id']}: preview unavailable ({r['error'][-160:]})")
            if r.get("violation") and not e["preview"].get("blocked"):
                reg_problems.append(f"{e['file']}: preview.generate violated the preview sandbox ({r['error'][-200:]}); "
                                    "preview unavailable")
                log(f"registry problem: {reg_problems[-1]}")
        cap_previews[e["id"]] = r

    # ---------------------------------------------------------------- data + registry
    techniques = collect_techniques()
    fam_data = families_data()
    plan = plan_data(catalog)
    matrix = matrix_entries()
    road = roadmap_items()
    vocab = sfx_vocab()
    registry = []
    for f in fam_data:
        registry.append({"id": f"family.{f['name']}", "section": "families", "title": f["name"], "status": "working",
                         "requires": ["swiftc", "ffmpeg"], "evidence": "K: kit tests; seed variation inside the family",
                         "command": f"python3 scripts/motion_kit.py style --family {f['name']} --seed 0 --name \"My film\" --out editing/art-direction.json"})
    for sec in ("motion", "maps", "sound", "plan", "recipes", "roadmap"):
        registry += catalog.get(sec, {}).get("entries", [])
    for cat in syn.CATEGORIES:
        registry.append({"id": f"sfx.{cat}", "section": "sound", "title": cat, "status": "working", "requires": ["python3"],
                         "evidence": "tests/test_audio.py; generated, licence-free",
                         "command": f"python3 scripts/sfx_synth.py build --out sfx-library --only {cat}"})
    for pal, p in sfx_cues.PALETTES.items():
        registry.append({"id": f"palette.{pal}", "section": "sound", "title": pal, "status": "working", "requires": ["python3"],
                         "evidence": "tests/test_audio.py", "command": f"python3 scripts/sfx_cues.py --cues cues.json --duration 11 --out stem.wav --palette {pal}"})
    for g in matrix:
        for e in g["entries"]:
            registry.append(dict(e, section="matrix"))
    for e in road:
        registry.append(dict(e, section="roadmap"))
    for e in caps:
        registry.append({k: v for k, v in e.items() if k != "file"})
    seen = set()
    for e in registry:
        if e["status"] not in STATUSES:
            raise StudioError(f"registry entry {e['id']}: bad status {e['status']!r}")
        base, i = e["id"], 2
        while e["id"] in seen:
            e["id"] = f"{base}-{i}"
            i += 1
        seen.add(e["id"])
    for k in ("source",):
        for e in registry:
            e.pop(k, None)

    # ---------------------------------------------------------------- static files
    (out / "brand" / "fonts").mkdir(parents=True, exist_ok=True)
    shutil.copy2(BRAND / "tokens.css", out / "brand" / "tokens.css")
    shutil.copytree(BRAND / "fonts", out / "brand" / "fonts", dirs_exist_ok=True)
    for n in ("symbol.svg", "symbol-small.svg", "wordmark.svg", "wordmark-dark.svg"):
        shutil.copy2(BRAND / n, out / "brand" / n)
    shutil.copy2(ASSETS / "studio.css", out / "studio.css")
    shutil.copy2(ASSETS / "studio.js", out / "studio.js")
    (out / "registry.json").write_text(json.dumps(registry, ensure_ascii=False, separators=(",", ":")) + "\n")

    ctx = {"catalog": catalog, "families": fam_data, "fams": fams, "featured": featured, "previews": previews,
           "map_media": map_media, "sounds": sounds, "palettes": palettes, "techniques": techniques, "plan": plan,
           "matrix": matrix, "road": road, "vocab": vocab, "notes": notes, "registry": registry, "mk": mk, "geo": geo, "reg_problems": reg_problems,
           "pal_defs": sfx_cues.PALETTES, "syn": syn,
           "caps": caps, "cap_previews": cap_previews, "imgs": imgs}
    page = render_page(ctx, build_s=None)
    (out / "index.html").write_text(page, encoding="utf-8")
    elapsed = time.time() - t_start
    media_mb = media.bytes / 1e6
    site_kb = sum(p.stat().st_size for p in out.rglob("*") if p.is_file() and "media" not in p.relative_to(out).parts) / 1e3
    summary = {"index": str(out / "index.html"), "build_s": round(elapsed, 1), "media_mb": round(media_mb, 1),
               "site_kb": round(site_kb, 1), "failures": failures, "families": fams, "notes": notes, "registry_problems": reg_problems,
               "registry": {s: sum(1 for e in registry if e["status"] == s) for s in STATUSES}}
    (out / "build.json").write_text(json.dumps(dict(summary, index="index.html", failures=failures), indent=1) + "\n")
    return summary


# ---------------------------------------------------------------- page rendering
def section_head(sid, kicker, title, intro):
    return (f'<section id="{sid}" aria-labelledby="{sid}-h"><header class="sh"><p class="kicker">{esc(kicker)}</p>'
            f'<h2 id="{sid}-h">{esc(title)}</h2><p class="intro">{intro}</p></header>')


def credits_block(imgs):
    if not imgs or imgs.get("generated") or not imgs.get("credits"):
        return ('<div class="credits" id="sample-images"><h3 class="sub">Sample images</h3><p class="small dim">The photographs and the '
                'scanned page in these previews are generated stand-ins (gradients and drawn lines), not real media. Build with '
                '<code>--sample-images DIR</code> (a folder with a PROVENANCE.json) to use public-domain photographs.</p></div>')
    rows = "".join(f'<tr><td>{inline(x["title"])}</td><td>{inline(x.get("author") or "")}</td><td>{inline(x.get("source") or "")}</td>'
                   f'<td>{inline(x.get("licence") or "")}{" (attribution required)" if x.get("attribution") else ""}</td><td>{esc(x["used_as"])}</td></tr>'
                   for x in imgs["credits"])
    return ('<div class="credits" id="sample-images"><h3 class="sub">Sample images</h3><p class="small dim">The photo card, photo stack, '
            'document and map-window previews use these images (small derivatives in the local cache; the originals are only read). '
            'Licences as recorded in the source folder\'s PROVENANCE.json.</p><div class="tw" tabindex="0" role="region" aria-label="Sample image credits">'
            '<table class="params"><thead><tr><th scope="col">Title</th><th scope="col">Author</th><th scope="col">Source</th>'
            f'<th scope="col">Licence</th><th scope="col">Used as</th></tr></thead><tbody>{rows}</tbody></table></div></div>')


def recipes_section(c):
    rec = c["catalog"].get("recipes", {})
    p = [section_head("recipes", "Recipes", "Treatments you can reuse",
                      "Production recipes assembled from pieces that exist today: a structure, the components that carry it, the technique "
                      "cards, the sound approach, the deliverables and the commands in order. The storyboard uses this build's previews; "
                      "a text tile is a native edit with no graphic. Anything that would need an Adobe application is marked planned.")]
    cards = {t["id"]: t["name"] for t in c["techniques"]}
    for r in rec.get("entries", []):
        fam = r.get("family") if r.get("family") in c["fams"] else c["featured"]
        note = "" if fam == r.get("family") else f' <span class="small dim">(shown in {esc(fam)}; this build did not render {esc(r.get("family"))})</span>'
        tiles = []
        for n, st in enumerate(r["steps"], 1):
            m = c["previews"].get((fam, st.get("component"))) if st.get("component") else None
            if m and m.get("jpg"):
                vis = f'<img src="{esc(m["jpg"])}" alt="{esc(st["component"])} in {esc(fam)}" loading="lazy">'
            elif st.get("component"):
                vis = f'<div class="tile mono">{esc(st["component"])}</div>'
            else:
                vis = '<div class="tile mono">native edit (N)</div>'
            links = " ".join(f'<a class="mono" href="#t-{esc(i)}" title="{esc(cards.get(i, ""))}">{esc(i)}</a>' for i in st.get("cards", []))
            comp = f'<a class="mono small" href="#c-{esc(st["component"])}">{esc(st["component"])}</a>' if st.get("component") else ""
            tiles.append(f'<li><span class="stepn mono">{n:02d}</span>{vis}<span class="steplabel">{esc(st["label"])}</span>{comp}<span class="small">{links}</span></li>')
        all_cards = []
        for st in r["steps"]:
            for i in st.get("cards", []):
                if i not in all_cards:
                    all_cards.append(i)
        dl = "".join(f'<li>{badge(d["status"])} {inline(d["text"])}</li>' for d in r.get("deliverables", []))
        cmds = "".join(cmd_block(x) for x in r.get("commands", []))
        p.append(f'<article class="recipe" id="r-{slug(r["id"])}" data-entry="{esc(r["id"])}" data-status="{r["status"]}">'
                 f'<h3>{esc(r["title"])} {badge(r["status"])}</h3><p class="lede-s">{esc(r["intent"])}</p>'
                 f'<p class="mono dim small">family {esc(r.get("family"))} · film type {esc(r.get("film_type"))} · material {esc(", ".join(r.get("has", [])))}{note}</p>'
                 f'<ol class="board" aria-label="Storyboard: {esc(r["title"])}">{"".join(tiles)}</ol>'
                 '<div class="rgrid"><div><h4>Technique cards</h4><ul class="small">'
                 + "".join(f'<li><a class="mono" href="#t-{esc(i)}">{esc(i)}</a> {esc(cards.get(i, ""))}</li>' for i in all_cards)
                 + f'</ul></div><div><h4>Sound and music</h4><p class="small">{inline(r.get("sound", ""))}</p><h4>Deliverables</h4><ul class="small dl">{dl}</ul></div></div>'
                 f'<details><summary>Command sequence</summary>{cmds}</details>'
                 f'<p class="evidence small"><strong>Evidence:</strong> {inline(r.get("evidence", ""))}</p></article>')
    p.append("</section>")
    return "".join(p)


def render_page(c, build_s=None):
    mk = c["mk"]
    reg_by_id = {e["id"]: e for e in c["registry"]}
    counts = {s: sum(1 for e in c["registry"] if e["status"] == s) for s in STATUSES}
    parts = []
    nav = [("families", "Families"), ("motion", "Motion"), ("maps", "Maps"), ("sound", "Sound &amp; transitions"),
           ("techniques", "Techniques"), ("plan", "Plan a film"), ("recipes", "Recipes"), ("roadmap", "Roadmap")]
    parts.append('<!doctype html><html lang="en" data-theme="dark"><head><meta charset="utf-8">'
                 '<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">'
                 '<title>SPLICE87 Studio</title><link rel="icon" href="brand/symbol-small.svg" type="image/svg+xml">'
                 '<link rel="stylesheet" href="brand/tokens.css"><link rel="stylesheet" href="studio.css"></head><body>'
                 '<a class="skip" href="#main">Skip to content</a>'
                 '<header class="top"><a class="brand" href="#main" aria-label="SPLICE87 Studio, top">'
                 '<img class="wm wm-light" src="brand/wordmark.svg" alt="SPLICE87" width="150" height="38">'
                 '<img class="wm wm-dark" src="brand/wordmark-dark.svg" alt="SPLICE87" width="150" height="38">'
                 '<span class="studio">Studio</span></a><nav aria-label="Sections"><ul>'
                 + "".join(f'<li><a href="#{i}">{t}</a></li>' for i, t in nav) +
                 '</ul></nav><button type="button" id="theme" class="theme" aria-pressed="false">Light</button></header>'
                 '<main id="main" tabindex="-1">')
    today = datetime.date.today().isoformat()
    notes = "".join(f"<li>{inline(n)}</li>" for n in c["notes"])
    parts.append(
        '<section class="hero" aria-labelledby="hero-h"><p class="kicker">Cut from a different frame.</p>'
        '<h1 id="hero-h">What this studio can really make</h1>'
        '<p class="lede">Compare looks, pick components and techniques for a film, listen to the designed sounds and copy the '
        'exact command that makes each one. Everything shown as working was rendered by this build from the current code; '
        'planned work is marked as planned.</p>'
        '<dl class="legend"><div><dt>' + badge("verified") + '</dt><dd>proved in a production (capability matrix D)</dd></div>'
        '<div><dt>' + badge("working") + '</dt><dd>implemented and tested; production proof may be pending</dd></div>'
        '<div><dt>' + badge("experimental") + '</dt><dd>manual, partial or renderable but unused</dd></div>'
        '<div><dt>' + badge("planned") + '</dt><dd>not available today</dd></div></dl>'
        f'<p class="meta mono">Built {esc(today)} · kit {esc(mk.KIT_VERSION)} · registry: '
        + " · ".join(f"{counts[s]} {s}" for s in STATUSES) + '</p>'
        + (f'<ul class="notes">{notes}</ul>' if notes else "")
        + (('<div class="notice" id="registry-problems" role="status"><strong>Registry problems</strong> '
            f'({len(c["reg_problems"])}): these files were skipped or corrected.<ul class="small">'
            + "".join(f"<li><code>{esc(x)}</code></li>" for x in c["reg_problems"]) + "</ul></div>") if c.get("reg_problems") else "")
        + '</section>')

    # ---------------------------------------------------------------- families
    p = [section_head("families", "Visual families & art direction", "Six starting looks, never templates",
                      "A family is a seed: each film gets its own style file, and <code>--seed N</code> moves fonts, hues, "
                      "texture and layout inside the family. The same content is shown in every family so the looks can be compared.")]
    p.append('<div class="compare" role="region" aria-label="Family comparison" tabindex="0"><table><thead><tr><th scope="col">Family</th>'
             + "".join(f'<th scope="col">{esc(x)}</th>' for x in COMPARE) + '</tr></thead><tbody>')
    for f in c["families"]:
        p.append(f'<tr><th scope="row"><a href="#fam-{f["name"]}">{esc(f["name"])}</a></th>')
        for comp in COMPARE:
            m = c["previews"].get((f["name"], comp))
            p.append("<td>" + video_block(m, f"{comp} in {f['name']}", poster_only=True) + "</td>")
        p.append("</tr>")
    p.append("</tbody></table></div><div class=\"grid fams\">")
    for f in c["families"]:
        p.append(f'<article class="fam" id="fam-{f["name"]}" data-entry="family.{f["name"]}" data-status="working">'
                 f'<h3>{esc(f["name"])} {badge("working")}</h3><p>{esc(f["about"])}</p>'
                 + swatches(f["palette"]) +
                 '<dl class="kv">' + "".join(f'<div><dt>{esc(k)}</dt><dd class="mono">{esc(v)}</dd></div>' for k, v in f["type"].items())
                 + f'<div><dt>title</dt><dd class="mono">{esc(f["kit"]["title_align"])} / {esc(f["kit"]["title_reveal"])} / {esc(f["kit"]["title_ornament"])}</dd></div>'
                 f'<div><dt>map</dt><dd class="mono">{esc(f["kit"]["marker"])} / {esc(f["kit"]["route_style"])} / {esc(f["kit"]["camera"])}</dd></div>'
                 f'<div><dt>photos</dt><dd class="mono">{esc(f["photo"]["frame"])} · {esc(f["kit"]["stack_layout"])} · {esc(", ".join(f["kit"]["photo_from"]))}</dd></div>'
                 f'<div><dt>motion</dt><dd class="mono">tempo {f["motion"]["tempo"]} · hold {f["motion"]["hold"]} · {esc(f["motion"]["settle"])}</dd></div>'
                 f'<div><dt>sound</dt><dd class="mono">{esc(f["sound"])} palette</dd></div>'
                 f'<div><dt>ink/ground</dt><dd class="mono">{f["contrast"]}:1</dd></div></dl>'
                 '<details class="seeds"><summary>Seed variation (1–5)</summary><ol class="seedstrip">')
        for s in f["seeds"]:
            p.append(f'<li><span class="mono">seed {s["seed"]}</span>' + swatches(s["palette"])
                     + f'<span class="mono dim">{esc(s["display"])} · {esc(s["reveal"])} · {esc(s["stack"])} · {esc(s["marker"])} · {esc(s["route"])}</span></li>')
        p.append("</ol></details>" + cmd_block(f'python3 scripts/motion_kit.py style --family {f["name"]} --seed 0 --name "My film" --out editing/art-direction.json')
                 + "</article>")
    p.append(registry_block([e for e in c["caps"] if e["section"] == "families"], c["cap_previews"]))
    p.append("</div></section>")
    parts.append("".join(p))

    # ---------------------------------------------------------------- motion
    p = [section_head("motion", "Motion & titles", "Fourteen components, chosen by narrative job",
                      "Each preview is the real component rendered by <code>motion_kit.py</code> (ProRes 4444 with alpha, "
                      "converted to a small H.264 preview with its generated SFX stem raised for listening). Graphics with alpha play "
                      "over a neutral gradient standing in for footage. Unmute a preview to hear its sound.")]
    fam_tabs = c["fams"]
    p.append('<div class="famsel" role="group" aria-label="Family shown">' + "".join(
        f'<button type="button" data-fam="{esc(fm)}" aria-pressed="{"true" if fm == c["featured"] else "false"}">{esc(fm)}</button>'
        for fm in fam_tabs) + "</div><div class=\"grid comps\">")
    motion_cat = {e["component"]: e for e in c["catalog"].get("motion", {}).get("entries", []) if e.get("component")}
    for comp, spec in mk.COMPONENTS.items():
        ent = motion_cat.get(comp, {"id": f"motion.{comp}", "status": "working", "evidence": "", "requires": []})
        ent_reg = reg_by_id.get(ent["id"], ent)
        demo = shown_content(localize_demo(comp, ent.get("demo") or {}, c["imgs"]) or {})
        vids = []
        for fm in fam_tabs:
            m = c["previews"].get((fm, comp))
            hidden = "" if fm == c["featured"] else " hidden"
            vids.append(f'<div class="pvwrap" data-fam="{esc(fm)}"{hidden}>' + video_block(m, f"{comp} in {fm}")
                        + (f'<p class="mono dim small">{m["duration_s"]} s · {esc(fm)}'
                           + (f' · {m["sfx"].get("events", 0)} SFX events' if m.get("sfx") else "") + "</p>" if m and m.get("duration_s") else "")
                        + "</div>")
        params = "".join(f'<tr><th scope="row" class="mono">{esc(k)}</th><td>{esc(v)}</td></tr>' for k, v in spec["schema"].items())
        p.append(f'<article class="comp" id="c-{comp}" data-entry="{esc(ent["id"])}" data-status="{ent_reg["status"]}">'
                 f'<h3><span class="mono">{esc(comp)}</span> {badge(ent_reg["status"])}</h3>'
                 + "".join(vids) +
                 f'<p class="job"><strong>Job:</strong> {esc(spec["job"])}.</p>'
                 + (f'<p class="not"><strong>Not when:</strong> {esc(ent.get("when_not", ""))}</p>' if ent.get("when_not") else "")
                 + f'<p class="evidence small"><strong>Evidence:</strong> {inline(ent.get("evidence", ""))}</p>'
                 f'<p class="small dim">Requires: {esc(", ".join(ent.get("requires", [])))}</p>'
                 f'<details><summary>Parameters and content</summary><table class="params"><tbody>{params}</tbody></table>'
                 f'<p class="small">Example content (<code>{esc(comp)}.json</code>):</p>'
                 + cmd_block(json.dumps(demo, ensure_ascii=False)) + "</details>"
                 + cmd_block(f"python3 scripts/motion_kit.py render {comp} --style editing/art-direction.json --content {comp}.json --out graphics/{comp}_v01 --sfx")
                 + "</article>")
    p.append(registry_block([e for e in c["caps"] if e["section"] == "motion"], c["cap_previews"]))
    p.append("</div>" + credits_block(c["imgs"]) + "</section>")
    parts.append("".join(p))

    # ---------------------------------------------------------------- maps
    honesty = md_section(REFS / "motion-kit.md", "Honesty rules")
    p = [section_head("maps", "Maps & geographic storytelling", "Real geography, honest routes",
                      "Natural Earth data (public domain) graded per family. Every place needs coordinates in the content or a unique "
                      f"Natural Earth match. Shown in <strong>{esc(c['featured'])}</strong>.")]
    if not c["geo"]:
        p.append('<p class="notice">Natural Earth data is not in the data home: maps are listed but not rendered. Run '
                 '<code>python3 scripts/geodata.py fetch</code>, then rebuild.</p>')
    p.append('<div class="grid maps">')
    for e in c["catalog"].get("maps", {}).get("entries", []):
        m = c["map_media"].get(e["id"]) if (e.get("component")) else None
        demo = e.get("demo") or (motion_cat.get(e.get("from_motion"), {}).get("demo") if e.get("from_motion") else None)
        cmd = e.get("command") or (f"python3 scripts/motion_kit.py render {e['component']} --style editing/art-direction.json "
                                   f"--content {slug(e['id'])}.json --out graphics/{slug(e['id'])}_v01" if e.get("component") else "")
        p.append(f'<article class="map" data-entry="{esc(e["id"])}" data-status="{e["status"]}"><h3>{esc(e.get("title", e["id"]))} {badge(e["status"])}</h3>'
                 + (video_block(m, e.get("title", "")) if e.get("component") else "")
                 + f'<p>{inline(e.get("note", ""))}</p><p class="evidence small"><strong>Evidence:</strong> {inline(e.get("evidence", ""))}</p>'
                 + (f'<details><summary>Content</summary>{cmd_block(json.dumps(demo, ensure_ascii=False))}</details>' if demo else "")
                 + (cmd_block(cmd) if cmd else "") + "</article>")
    p.append(registry_block([e for e in c["caps"] if e["section"] == "maps"], c["cap_previews"]))
    p.append(f'</div><div class="rules"><h3>Honesty rules</h3>{md(honesty)}</div></section>')
    parts.append("".join(p))

    # ---------------------------------------------------------------- sound & transitions
    syn = c["syn"]
    p = [section_head("sound", "Sound design & transitions", "Designed sound with a job, and the joins between shots",
                      "Every sound here is generated by <code>sfx_synth.py</code>: original, licence-free, and never to be presented as "
                      "location audio. Silence is the default; a sound is used when a viewer could picture the physical act.")]
    p.append('<h3 class="sub">The seventeen categories</h3><div class="grid sfx">')
    for cat in syn.CATEGORIES:
        s = c["sounds"].get(cat) or {}
        v = c["vocab"].get(cat, {})
        audio = (f'<audio controls preload="none" src="{esc(s["m4a"])}" aria-label="{esc(cat)} sound"></audio>'
                 f'<p class="mono dim small">{s.get("duration_s", "")} s · peak {s.get("peak_dbfs", "")} dBFS</p>') if s.get("m4a") else \
            ('<p class="ph small">Render failed</p>' if s.get("error") else '<p class="ph small">Not rendered in this build</p>')
        p.append(f'<article class="snd" data-entry="sfx.{esc(cat)}" data-status="working"><h4 class="mono">{esc(cat)} {badge("working")}</h4>{audio}'
                 f'<p class="small">{esc(syn.description(cat))}</p>'
                 + (f'<p class="small"><strong>Use when:</strong> {inline(v["job"])}</p>' if v.get("job") else "")
                 + (f'<p class="small"><strong>Leave out when:</strong> {inline(v["leave"])}</p>' if v.get("leave") else "")
                 + "</article>")
    p.append('</div><h3 class="sub">Palettes: one cue sheet, three sounds</h3>'
             '<p>The same demo cue sheet (a title reveal, two map markers, a route drawn from 3.2 to 5.6 s, a photo and a caption landing, '
             'a 1.8 s camera move) mapped through each palette by <code>sfx_cues.py</code>. Stems sit near −30 LUFS for the mix; '
             f'the previews are raised {AUDITION_GAIN_DB} dB for listening.</p><div class="grid pals">')
    for pal, pdef in c["pal_defs"].items():
        r = c["palettes"].get(pal) or {}
        rows = "".join(f'<tr><td class="mono">{e["t"]:.2f}</td><td class="mono">{esc(e["event"])}</td><td class="mono">{esc(e["cat"])}</td></tr>'
                       for e in r.get("events", []))
        drop = "".join(f'<li class="small mono">{d["t"]:.2f} {esc(d["event"])}: {esc(d["why"])}</li>' for d in r.get("dropped", []))
        audio = (f'<audio controls preload="none" src="{esc(r["m4a"])}" aria-label="{esc(pal)} palette stem"></audio>' if r.get("m4a")
                 else ('<p class="small dim">Silence: this palette places no sounds.</p>' if r.get("audible") is False
                       else '<p class="ph small">Not rendered in this build</p>'))
        p.append(f'<article class="pal" data-entry="palette.{esc(pal)}" data-status="working"><h4>{esc(pal)} {badge("working")}</h4>'
                 f'<p class="small">{esc(pdef.get("note", ""))}</p>{audio}'
                 + (f'<table class="cues"><thead><tr><th scope="col">t (s)</th><th scope="col">event</th><th scope="col">sound</th></tr></thead><tbody>{rows}</tbody></table>' if rows else "")
                 + (f'<details><summary>Dropped by the density rules</summary><ul>{drop}</ul></details>' if drop else "")
                 + cmd_block(f"python3 scripts/sfx_cues.py --cues cues.json --duration 11 --out stem.wav --palette {pal}") + "</article>")
    p.append('</div><div class="explain"><h3 class="sub">From cue sheet to stem</h3>'
             + md(md_section(REFS / "sfx-vocabulary.md", "3. Cue workflow")) + md(md_section(REFS / "sfx-vocabulary.md", "4. Mixing"))
             + "</div>")
    for e in c["catalog"].get("sound", {}).get("entries", []):
        p.append(f'<div class="tool" data-entry="{esc(e["id"])}" data-status="{e["status"]}"><h4>{esc(e["title"])} {badge(e["status"])}</h4>'
                 f'<p class="small"><strong>Evidence:</strong> {inline(e.get("evidence", ""))}</p>{cmd_block(e["command"]) if e.get("command") else ""}</div>')
    # editorial vocabulary
    ev = REFS / "editorial-vocabulary.md"
    p.append('<h3 class="sub" id="transitions">Transitions and editorial vocabulary</h3>'
             '<p>Each technique has an emotional job; sometimes a simple cut is the best choice. Routes: N native Premiere, X FCP XML, '
             'R rendered locally, — unavailable here. Status per technique comes from the capability matrix below.</p>')
    for head, lvl, body in md_sections(ev):
        if not re.match(r"^\d\.", head):
            continue
        for header, rows in md_tables(body):
            opened = " open" if head.startswith(("1.", "5.")) else ""
            p.append(f'<details class="vocab"{opened}><summary>{esc(head)}</summary><div class="tw" tabindex="0" role="region" aria-label="{esc(head)}"><table><thead><tr>'
                     + "".join(f'<th scope="col">{inline(h)}</th>' for h in header) + "</tr></thead><tbody>"
                     + "".join("<tr>" + "".join(f"<td>{inline(x)}</td>" for x in r) + "</tr>" for r in rows) + "</tbody></table></div></details>")
    restraint = md_section(ev, "Restraint")
    if restraint.strip():
        p.append(f'<div class="rules"><h4>Restraint</h4>{md(restraint)}</div>')
    p.append('<h3 class="sub" id="capabilities">Premiere capability status</h3><p>From <code>references/capability-matrix.md</code>: '
             'D demonstrated → Verified, S supported → Working, M manual → Experimental, A additional method needed → Planned. '
             'A documented recipe alone never upgrades a status.</p>')
    for g in c["matrix"]:
        opened = " open" if g["head"].startswith(("Editing", "Audit")) else ""
        p.append(f'<details class="matrix"{opened}><summary>{esc(g["head"])}</summary><div class="tw" tabindex="0" role="region" aria-label="{esc(g["head"])}"><table><thead><tr>'
                 '<th scope="col">Technique or capability</th><th scope="col">Status</th><th scope="col">Evidence and limits</th></tr></thead><tbody>')
        for e in g["entries"]:
            p.append(f'<tr data-entry="{esc(e["id"])}" data-status="{e["status"]}"><td>{inline(e["title"])}</td><td>{badge(e["status"], e["raw"])}</td>'
                     f'<td class="small">{inline(e["evidence"])}</td></tr>')
        p.append("</tbody></table></div></details>")
    snd = registry_block([e for e in c["caps"] if e["section"] == "sound"], c["cap_previews"])
    if snd:
        p.append('<h3 class="sub">Also registered</h3><div class="grid">' + snd + "</div>")
    p.append("</section>")
    parts.append("".join(p))

    # ---------------------------------------------------------------- techniques
    techs = c["techniques"]
    files = sorted({t["file"] for t in techs})
    tags = sorted({x for t in techs for x in t["tags"]})
    p = [section_head("techniques", "Editorial techniques", f"{len(techs)} decision cards",
                      "Chosen by narrative job, never applied because they exist. Filter by family, tag, film type, build route or evidence; "
                      "open a card for the full text, including when to leave it out. Evidence labels: <span class=\"ev ev-meas\">meas</span> measured, "
                      "<span class=\"ev ev-obs\">obs</span> observed, <span class=\"ev ev-inf\">inf</span> inferred.")]
    opt = lambda vals, label: f'<option value="">{label}</option>' + "".join(f'<option value="{esc(v)}">{esc(v)}</option>' for v in vals)
    p.append('<form class="filters" id="tfilter" role="search" onsubmit="return false">'
             '<label>Search<input type="search" id="tq" placeholder="J-cut, archive, silence…" autocomplete="off"></label>'
             f'<label>Family<select id="tfile">{opt(files, "All families")}</select></label>'
             f'<label>Tag<select id="ttag">{opt(tags, "All tags")}</select></label>'
             f'<label>Film type<select id="ttype">{opt(creative_direction.FILM_TYPES, "Any film")}</select></label>'
             f'<label>Build route<select id="troute">{opt(list("KRNSAM"), "Any route")}</select></label>'
             f'<label>Evidence<select id="tev">{opt(["meas", "obs", "inf", "none"], "Any evidence")}</select></label>'
             '<button type="reset" class="quiet">Clear</button></form>'
             '<p class="small dim">Routes: K motion kit, R renderer spec, N native Premiere, S SFX cues, A audio routes, M manual. '
             '<span id="tcount" aria-live="polite"></span></p><div class="cards" id="tcards">')
    for t in techs:
        ev_html = "".join(f'<span class="ev ev-{e}">{e}</span>' for e in t["evidence"]) or '<span class="ev ev-none">no label</span>'
        p.append(f'<details class="card" id="t-{esc(t["id"])}" data-file="{esc(t["file"])}" data-tags="{esc(" ".join(t["tags"]))}" '
                 f'data-types="{esc(" ".join(t["types"]))}" data-routes="{esc(" ".join(t["routes"]))}" data-ev="{esc(" ".join(t["evidence"]) or "none")}">'
                 f'<summary><span class="cid mono">{esc(t["id"])}</span><span class="cname">{esc(t["name"])}</span>'
                 f'<span class="cmeta"><span class="mono dim">{esc(t["file"])}</span> {ev_html}</span>'
                 + (f'<span class="what">{inline(t["what"])}</span>' if t["what"] else "")
                 + (f'<span class="leave"><strong>Leave out when:</strong> {inline(t["leave"])}</span>' if t["leave"] and t["leave"] != "see below" else "")
                 + f'</summary><div class="cbody">{t["body"]}<p class="tags">' + "".join(f'<span class="tag">{esc(x)}</span>' for x in t["tags"]) + "</p>"
                 + cmd_block(f"python3 scripts/technique_search.py --ids {t['id']}") + "</div></details>")
    p.append('</div><p id="tnone" class="dim" hidden>No card matches. Clear a filter.</p></section>')
    parts.append("".join(p))

    # ---------------------------------------------------------------- plan a film
    plan = c["plan"]
    p = [section_head("plan", "Plan a film", "From film type and material to a shortlist",
                      "The technique cards are exactly what <code>creative_direction.py suggest</code> returns for these choices "
                      "(exported at build time). Family and component hints are a starting menu, never a rule. Pick, then copy the "
                      "commands and the shortlist.")]
    p.append('<form class="planner" id="planner" onsubmit="return false"><fieldset><legend>Film type</legend>'
             + "".join(f'<label><input type="radio" name="ft" value="{ft}"{" checked" if ft == "travel" else ""}> {ft}</label>' for ft in plan["film_types"])
             + '</fieldset><fieldset><legend>Available material</legend>'
             + "".join(f'<label><input type="checkbox" name="has" value="{h}"> {h}</label>' for h in plan["has"])
             + '</fieldset></form><div class="planout" id="planout" aria-live="polite"></div>')
    for e in c["catalog"].get("plan", {}).get("entries", []):
        p.append(f'<div class="tool" data-entry="{esc(e["id"])}" data-status="{e["status"]}"><h4>{esc(e["title"])} {badge(e["status"])}</h4>'
                 f'<p class="small"><strong>Evidence:</strong> {inline(e.get("evidence", ""))}</p>{cmd_block(e["command"]) if e.get("command") else ""}</div>')
    p.append('<script type="application/json" id="plan-data">' + json.dumps({
        "plan": plan, "cards": {t["id"]: t["name"] for t in techs},
        "families": {f["name"]: {"about": f["about"], "palette": {k: f["palette"][k] for k in ("ground", "ink", "subject", "counter", "accent")}} for f in c["families"]},
        "components": {k: v["job"] for k, v in mk.COMPONENTS.items()}}, ensure_ascii=True).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026") + "</script></section>")
    parts.append("".join(p))

    parts.append(recipes_section(c))

    # ---------------------------------------------------------------- roadmap
    p = [section_head("roadmap", "Roadmap / planned", "Not available today",
                      "Planned work is listed so nobody plans a film around it. An item moves out of this list only after a real "
                      "production, tests and documentation.")]
    p.append('<div class="grid road">')
    p.append(registry_block([e for e in c["caps"] if e["section"] == "roadmap"], c["cap_previews"]))
    for e in c["catalog"].get("roadmap", {}).get("entries", []):
        p.append(f'<article class="planned" data-entry="{esc(e["id"])}" data-status="{e["status"]}"><h3>{esc(e["title"])} {badge(e["status"])}</h3>'
                 f'<p>{inline(e.get("note", ""))}</p><p class="small dim">{inline(e.get("evidence", ""))}</p>'
                 f'<p class="small dim">Would require: {esc(", ".join(e.get("requires", [])))}</p></article>')
    p.append('</div><h3 class="sub">From docs/roadmap.md</h3><ul class="roadlist">')
    for e in c["road"]:
        p.append(f'<li data-entry="{esc(e["id"])}" data-status="{e["status"]}">{badge(e["status"])} <span class="mono dim small">{esc(e["group"])}</span> {inline(e["title"])}</li>')
    p.append('</ul><h3 class="sub">Unavailable through this workflow (capability matrix)</h3><ul class="roadlist">')
    for g in c["matrix"]:
        for e in g["entries"]:
            if e["status"] == "planned":
                p.append(f'<li>{badge("planned", e["raw"])} <span class="mono dim small">{esc(g["head"])}</span> {inline(e["title"])}</li>')
    p.append('</ul><div class="explain"><h3 class="sub">Register a capability</h3><p>Add a JSON file to <code>assets/studio/catalog/</code> '
             'with a <code>section</code> and <code>entries</code> (each with <code>id</code>, <code>title</code>, <code>status</code>, '
             '<code>requires</code>, <code>command</code>, <code>evidence</code>), then rebuild. A planned Adobe integration is registered with '
             '<code>status: planned</code> and moves to <code>working</code> only with evidence.</p>'
             + cmd_block("python3 scripts/studio.py registry") + cmd_block("python3 scripts/studio.py build && python3 scripts/studio.py open")
             + "</div></section>")
    parts.append("".join(p))
    parts.append('</main><footer class="foot"><img src="brand/symbol.svg" alt="" width="40" height="40">'
                 '<p>SPLICE87 Studio · a local, static page: no server, no network. Designed sounds are generated, not recordings. '
                 'Maps made with Natural Earth (public domain). Registry: <a href="registry.json">registry.json</a>.</p></footer>'
                 '<script src="studio.js"></script></body></html>')
    return "".join(parts)


# ====================================================================== CLI
def cmd_build(a):
    fams = [x.strip() for x in a.families.split(",")] if a.families else None
    try:
        s = build_site(a.out or default_out(), quick=a.quick, no_render=a.no_render, families=fams, catalog_dirs=a.catalog,
                       log=lambda m: print(m, file=sys.stderr, flush=True), samples=a.sample_images)
    except StudioError as e:
        print(f"studio: {e}", file=sys.stderr)
        return 2
    print(f"studio: {s['build_s']} s, media {s['media_mb']} MB, site {s['site_kb']} KB without media; "
          + ", ".join(f"{v} {k}" for k, v in s["registry"].items()), file=sys.stderr)
    for n in s["notes"]:
        print(f"  note: {n}", file=sys.stderr)
    for f in s["failures"]:
        print(f"  not rendered: {f}", file=sys.stderr)
    for f in s["registry_problems"]:
        print(f"  registry problem: {f}", file=sys.stderr)
    print(s["index"])
    return 0


def cmd_open(a):
    idx = Path(a.out or default_out()) / "index.html"
    if not idx.is_file():
        print(f"studio: no site at {sanitize(idx)}; run: studio.py build", file=sys.stderr)
        return 2
    if platform.system() == "Darwin":
        subprocess.run(["open", str(idx)], check=False)
    else:
        import webbrowser
        webbrowser.open(idx.resolve().as_uri())
    print(idx)
    return 0


def cmd_registry(a):
    try:
        cat = load_catalog(a.catalog)
        problems = []
        caps = load_registry(a.catalog, problems)
        for pr in problems:
            print(f"registry problem: {pr}", file=sys.stderr)
    except StudioError as e:
        print(f"studio: {e}", file=sys.stderr)
        return 2
    ents = [e for s in cat.values() for e in s["entries"]] + caps
    if a.json:
        print(json.dumps(ents, indent=1, ensure_ascii=False))
        return 0
    for e in ents:
        print(f"{e['status']:<13}{e['id']:<28}{e.get('title') or e.get('component', '')}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__.split("\n", 2)[2])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="generate the static site")
    b.add_argument("--out", help="output folder (default: FILM_EDITOR_HOME/studio)")
    b.add_argument("--quick", action="store_true", help=f"render one family ({QUICK_FAMILY}, or the first of --families)")
    b.add_argument("--no-render", action="store_true", help="render nothing new; use cached previews only")
    b.add_argument("--families", help="comma-separated families to render")
    b.add_argument("--catalog", action="append", help="an extra registry folder of *.json (repeatable)")
    b.add_argument("--sample-images", help="read-only folder with PROVENANCE.json: public-domain/CC0/CC BY photographs "
                                           "for the photo, document and map-window previews (env SPLICE87_STUDIO_SAMPLES)")
    b.set_defaults(fn=cmd_build)
    o = sub.add_parser("open", help="open the built site")
    o.add_argument("--out")
    o.set_defaults(fn=cmd_open)
    r = sub.add_parser("registry", help="list registry entries and their status")
    r.add_argument("--json", action="store_true")
    r.add_argument("--catalog", action="append")
    r.set_defaults(fn=cmd_registry)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
