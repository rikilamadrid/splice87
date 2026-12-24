#!/usr/bin/env python3
"""SPLICE87 Studio Experience: one router from "I want to make a film" to the existing studio scripts.

Standard library only. It orchestrates nothing itself: status, phases, leases, storage and lifecycle come from
session.py, lifecycle.py, storage.py, storage_plan.py, production_roots.py, app_lifecycle.py, install_currency.py,
web_render.py and creative_styles.py, which it calls read-only. See references/studio-experience.md.

  splice.py help [VERB]                          the invocation syntax for this host, and every verb
  splice.py doctor [--json] [--deep]             what this machine can do, what is missing and what that means
  splice.py start [WORDS ...] [--project ROOT] [--mode autopilot|director|expert] [--json]
                                                 create or continue the production brief: prints the NEXT question
  splice.py answer KEY [--] VALUE [--project ROOT]   record the director's answer (-- before a value starting '-')
  splice.py skip KEY [--force] [--project ROOT]  take the default (recorded as a default, never as their answer);
                                                 refused over the director's own answer unless --force
  splice.py brief show [--project ROOT] [--json]
  splice.py status [--project ROOT] [--json]     production, phase, done work, exports, open decisions, blockers,
                                                 resources and ONE next action
  splice.py resume [--project ROOT] [--json]     what is skipped because it is done, and the next step
  splice.py run [--backend fablecut|kdenlive-mlt] [--style ID] [--archive-to DIR] [--conform-spec FILE] [--dry-run]
                [--max-phases N] [--project ROOT]
                                                 the hand-off: the brief drives preflight, discovery, creative direction, plan,
                                                 build, review, revision, export QA, delivery and archive (handoff.py); stops
                                                 at the mode's approval points, a person's step or a blocker
  splice.py approve POINT --by NAME --basis "their words" [--confirm FINGERPRINT] [--project ROOT]   record an approval, bound
                                                 to its artifact (the fingerprint is printed at the stop)
  splice.py revise --none|--note TEXT --by NAME --basis "their words" [--project ROOT]   the director's decision on the master
  splice.py inspire [--project ROOT]             a reasoned style menu from the brief (creative_styles suggest)
  splice.py housekeeping [audit|recents|quarantine|restore]   studio housekeeping (housekeeping.py; audit by default)
  splice.py update                               install currency and the update command (never runs it)
  splice.py import|edit|review|export|archive    not automated here: prints the plain-language request and the
                                                 existing scripts the agent uses for it

The brief lives in <root>/editing/brief.json (schema 1, the source of truth) and is rendered to
<root>/editing/brief.md (the human view, shaped like assets/templates/brief.md). Its `protagonists` and
`experiences` keys are the brief_check.py inputs, filled only from the director's own answers.
Modes set approval points and question depth; every mode keeps the same safety, factual-integrity and QA gates.
ROOT is the director's production folder (default: the current folder), never the skill checkout. The brief is
updated under session.locked with a revision check; an unreadable brief is never overwritten. First use is recorded
by `start` (studio-experience.json in the data home); doctor only reads: it also counts the skill checkout's git
worktrees that are prunable or sit in a temporary folder and prints the commands to review them, never pruning. Phases count as done on real checks
(creative_direction.py check READY, delivery.py check ok, filled files rather than templates, a review export),
never by inference from a later phase.
Environment: SPLICE87_HOST=claude-code|codex|unknown overrides host detection (tests); SPLICE87_VOLUMES_DIR
replaces /Volumes when proposing storage (tests). Exit codes: 0 ok (doctor and status always), 1 usage error.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import re
import shutil
import sys
import tempfile
import threading
import unicodedata
from pathlib import Path
from uuid import uuid4

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
sys.path.insert(0, str(HERE))
from splice_home import data_home  # noqa: E402
import handoff  # noqa: E402

SCHEMA, KIND = 1, "splice87/production-brief"
MARKER = "studio-experience.json"
MODES = ("autopilot", "director", "expert")
DEPTH = {"autopilot": {"essential"}, "director": {"essential", "standard"},
         "expert": {"essential", "standard", "expert"}}
APPROVALS = {"autopilot": ["the final film"],
             "director": ["the creative direction", "the rough cut", "the final film"],
             "expert": ["the brief", "the creative direction", "the treatment", "the music", "the paper edit",
                        "the rough cut", "the fine cut", "colour and sound", "platform versions", "the final film"]}
# Never relaxed by a mode (SKILL.md "Non-negotiable rules"; tests assert they are identical in every mode).
SAFETY_GATES = ("originals stay read-only", "storage preflight before imports and renders",
                "Premiere startup check and exclusive lease before any timeline work",
                "factual integrity: stamps, dates, places and song titles match the media under them",
                "privacy: exclusions and people kept out stay out",
                "technical QA and a verified export before delivery",
                "audio QA, with listening left to the director",
                "nothing is deleted without an approved plan")
HOSTS = ("claude-code", "codex", "unknown")

# ---------------------------------------------------------------- questions (no jargon; skip = recorded default)
Q = [
    {"key": "what", "depth": "essential", "ask": "What would you like to make, and for whom?",
     "example": "a short film of our summer trip for the family", "default": "a short personal film from this material",
     "why": "It sets the length, the tone and who the film is for."},
    {"key": "mode", "depth": "essential", "ask": "How involved would you like to be? autopilot (I decide and show "
     "you the finished film), director (you approve the look, a first cut and the final) or expert (you decide "
     "every step).", "default": "director",
     "why": "It decides when I stop to ask you. Safety and fact checks run the same in every mode."},
    {"key": "sources", "depth": "essential", "ask": "Where are the photos and videos?",
     "example": "the Portugal folder and the 'Summer' album in Photos", "default": "the material found in this folder",
     "why": "I only use what you point me to, and I never change the originals."},
    {"key": "story", "depth": "standard", "ask": "In a sentence or two: what happened, and how should people feel "
     "at the end?", "default": "I find the story in the material and propose it to you",
     "why": "A film with a point of view is remembered; a sequence of clips is not."},
    {"key": "people", "depth": "standard", "ask": "Who matters most in it, and how are they related to you?",
     "example": "Ana, my sister; Leo, our son", "default": "no one named yet; I propose people from the material "
     "and you confirm them", "why": "So the right people carry the film, named correctly."},
    {"key": "events", "depth": "standard", "ask": "Which moments must be in it?",
     "example": "the boat trip, Leo's first swim", "default": "I choose the strongest moments and show you",
     "why": "The moments you care about are never cut for time."},
    {"key": "exclusions", "depth": "essential", "ask": "Is there anything or anyone that must stay out?",
     "example": "no faces of the neighbours' children; nothing from the hospital", "default": "nothing excluded",
     "why": "Privacy: what you exclude never appears, in any version."},
    {"key": "direction", "depth": "standard", "ask": "How should it look and sound? Describe it, name a film or "
     "video you love, or say 'propose it'.", "default": "propose it",
     "why": "Every film gets its own look; 'propose it' gives you a short menu with reasons."},
    {"key": "platforms", "depth": "standard", "ask": "Where will people watch it?",
     "example": "YouTube and an Instagram version", "default": "YouTube (landscape) and an Instagram vertical version",
     "why": "Each screen gets its own version, framed and paced for it."},
    {"key": "length", "depth": "expert", "ask": "Roughly how long should it be?",
     "default": "decided by the material, usually 3 to 8 minutes", "why": "Length shapes the pace of every scene."},
    {"key": "music", "depth": "expert", "ask": "Any music you want or want to avoid, and will the film earn money?",
     "default": "music chosen to fit, cleared for personal YouTube use",
     "why": "Music rights differ between personal, monetised and Instagram use."},
]
QK = {q["key"]: q for q in Q}
PROPOSE = {"propose it", "propose", "you choose", "surprise me", "propose one"}
YES = {"yes", "y", "ok", "use them", "use these", "those", "that"}

VIDEO = {".mov", ".mp4", ".m4v", ".mts", ".avi", ".mxf", ".3gp", ".mkv"}
PHOTO = {".jpg", ".jpeg", ".heic", ".png", ".dng", ".tif", ".tiff", ".cr2", ".cr3", ".nef", ".arw", ".raf"}
ARCHIVE = {".zip", ".tgz", ".tar"}
SKIP_DIRS = {".film-editor", "editing", "exports", "graphics", "node_modules", "__pycache__"}


def now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def write_atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------- host and first run

def detect_host(environ=None, ancestor=None):
    """(host, basis). Reuses session.py's harness detection: process ancestry first, then the same environment rule."""
    environ = os.environ if environ is None else environ
    if environ.get("SPLICE87_HOST") in HOSTS:
        return environ["SPLICE87_HOST"], "SPLICE87_HOST"
    if ancestor is None:
        try:
            import session
            ancestor = session.harness_ancestor(os.getppid()) or False
        except Exception:                                    # noqa: BLE001 - detection must never break help
            ancestor = False
    if ancestor:
        return ancestor[2], "process ancestry"
    if environ.get("CLAUDECODE"):
        return "claude-code", "environment"
    if any(k.startswith("CODEX_") for k in environ):
        return "codex", "environment"
    return "unknown", "neither Claude Code nor Codex was found"


def skill_dirs(host):
    """Where this host looks for skills, or None."""
    if host == "claude-code":
        return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser() / "skills"
    if host == "codex":
        return Path.home() / ".agents" / "skills"
    return None


def linked(host, name):
    """Is skill `name` linked for this host to THIS checkout (resolved paths compared; a foreign skill is not ours)?"""
    base, ours = skill_dirs(host), {"splice87": SKILL, "splice": SKILL / "compat" / "splice"}[name]
    if base is None:
        return False
    try:
        return (base / name).resolve() == ours.resolve() and (base / name / "SKILL.md").is_file()
    except OSError:
        return False


def alias_installed(host):
    return linked(host, "splice")


def syntax(host, alias=None, primary=None):
    """The explicit command forms this host really has: only skills linked to this checkout, never a slash command
    where there is none."""
    alias = alias_installed(host) if alias is None else alias
    primary = linked(host, "splice87") if primary is None else primary
    sigil = {"claude-code": "/", "codex": "$"}.get(host)
    if not sigil:
        return []
    return ([f"{sigil}splice <verb>"] if alias else []) + ([f"{sigil}splice87 <verb>"] if primary else [])


def marker_path():
    return data_home() / MARKER


def first_run():
    return not marker_path().is_file()


def mark_seen(what):
    p = marker_path()
    doc = json.loads(p.read_text()) if p.is_file() else {"first_seen": now()}
    doc.setdefault("done", {})[what] = now()
    write_atomic(p, json.dumps(doc, indent=1) + "\n")


def welcome():
    if first_run():
        print("Welcome to SPLICE87. This looks like the first time here: `splice.py doctor` checks what this "
              "machine can do, and `splice.py start` begins a film.\n")


# ---------------------------------------------------------------- verbs

def py(script, *args):
    return " ".join(["python3", f"scripts/{script}", *args])


VERBS = {
    "start": ("start a new film, or continue its brief", "Start a new film", None),
    "resume": ("continue where the production stopped", "Resume", None),
    "status": ("where are we, and what comes next", "Where are we?", None),
    "run": ("hand the brief to the studio: run the next phases until an approval", "Make the film from my brief", None),
    "approve": ("record the director's approval at an approval point", "I approve the creative direction", None),
    "revise": ("record the director's decision or notes on the current cut", "No more changes / change this", None),
    "recover": ("inspect or recover production ownership", "Recover an interrupted production", None),
    "checkpoint": ("save or recover a private session checkpoint", "Resume a harness checkpoint", None),
    "doctor": ("check this machine: apps, tools, storage", "Check my setup", None),
    "housekeeping": ("what is cluttering the studio, and tidy it reversibly", "Tidy up the studio", None),
    "inspire": ("a short menu of looks for this film, with reasons", "Propose a look for this film", None),
    "update": ("is this install current, and how to update it", "Is SPLICE87 up to date?", None),
    "help": ("these commands", "What can you do?", None),
    "import": ("bring photos and videos in", "Bring in my photos and videos from <folder or Photos album>",
               [py("photos_import.py", "inspect") + " (Apple Photos), then import and verify",
                py("photo_ingest.py") + " (photo folders and ZIPs, with duplicates removed)",
                py("takeout_import.py", "inspect") + " (Google Takeout)",
                py("media_catalog.py") + " (a large library that grows over time)",
                "references/footage-analysis.md and references/media-sources.md"]),
    "edit": ("build or change the cut in Premiere", "Make the first cut / tighten the opening",
             [py("session.py", "startup", "--project ROOT", '--expect-project "<Film>.prproj"') + " (always first)",
              py("native_build.py") + " (resumable plan builds)",
              py("music_composition.py", "render") + " (beat-driven independent camera and graphic studies)",
              "SKILL.md stages 6 to 10 and references/workflow.md"]),
    "review": ("review the latest export", "Review the latest version",
               [py("verify_export.py") + " (technical checks)", py("story_review.py") + " (plan and story QA)",
                "references/creative-review.md (the independent creative review)"]),
    "export": ("platform versions and the delivery package", "Export it for YouTube and Instagram",
               [py("delivery.py", "check", "--project ROOT") + " (the delivery package)",
                py("verify_export.py") + " (every export measured)",
                "references/delivery-qa.md and references/publication.md"]),
    "archive": ("approve, archive and free space", "This is the final cut; archive it",
                [py("splice.py", "run", "--project ROOT", "--archive-to DIR") + " (the hand-off archives an approved delivery)",
                 py("lifecycle.py", "show", "--project ROOT"), py("cleanup.py", "archive-products"),
                 py("vault.py") + " (the Film Vault)", "references/lifecycle.md and references/cleanup.md"]),
}


def cmd_help(a):
    host, basis = detect_host()
    forms = syntax(host)
    welcome()
    print(f"host: {host} ({basis})")
    if host == "unknown":
        print("unknown host: use plain language (\"start a new film\", \"where are we?\", \"resume\").")
    elif not forms:
        print(f"no SPLICE87 skill from this checkout is linked for {host}: use plain language "
              "(./install.sh links the skill and its short alias)")
    else:
        print("commands: " + "  or  ".join(forms) + "   - and plain language always works")
        if not alias_installed(host):
            print("  (the short `splice` form needs the alias skill from this checkout: ./install.sh links it)")
    verbs = [a.verb] if getattr(a, "verb", None) in VERBS else list(VERBS)
    print()
    for v in verbs:
        summary, plain, route = VERBS[v]
        say = f"{forms[0].replace('<verb>', v)}" if forms else f"\"{plain}\""
        print(f"  {v:<8} {summary}\n           say: {say}" + (f"  or \"{plain}\"" if forms else "")
              + ("" if route is None else "  (guided by the agent; not automated by splice.py)"))
    return 0


def cmd_fallback(a):
    summary, plain, route = VERBS[a.verb]
    print(f"`{a.verb}` ({summary}) is not automated by splice.py yet. Ask in plain language: \"{plain}\".")
    print("The agent does it with the existing tools (run from the skill folder):")
    for r in route:
        print(f"  - {r}")
    print("Then `splice.py status` shows the result and the next step.")
    return 0


# ---------------------------------------------------------------- doctor

MEANING = {
    "premiere": "without Premiere I can plan, analyse your material and render graphics, but not cut a timeline",
    "after-effects": "without After Effects there are no editable AE compositions; graphics come from the built-in "
                     "motion kit instead",
    "illustrator": "without Illustrator I can prepare vector recipes offline, but cannot save and reopen editable AI files",
    "photoshop": "without Photoshop there are no layered PSD collages; cut-outs use the built-in Apple Vision route",
    "media-encoder": "without Media Encoder, exports run from Premiere itself, one at a time",
    "ffmpeg": "without ffmpeg I cannot analyse footage, measure sound or verify exports",
    "ffprobe": "without ffprobe I cannot read your media's technical details",
    "swiftc": "without Swift the built-in motion graphics, on-screen text reading and Apple Vision analysis are off",
    "python": "SPLICE87's scripts need Python 3.11 or newer",
    "web_render": "the optional web graphics backend is off; every other feature works without it",
    "storage": "no production storage is configured yet; productions stay in the folder you open me in",
}


def tool_versions():
    out = {"python": {"ok": sys.version_info >= (3, 11), "version": platform.python_version()}}
    for t in ("ffmpeg", "ffprobe", "swiftc", "node"):
        out[t] = {"ok": bool(shutil.which(t)), "path": shutil.which(t)}
    return out


def lease_of(app, env, deep=True):
    """free | mine | held | stale for an Adobe application lease (read-only; session.lease_state)."""
    import session
    path = data_home() / ("premiere-lease.json" if app == "premiere" else f"leases/{app}.json")
    if deep:
        state, lease = session.lease_state(path, env)
    else:                                   # no ps: a live pid is "held" (its start time is only checked with --deep)
        lease = session.load(path)
        holder = (lease or {}).get("holder") or {}
        state = ("free" if not lease else "stale" if not (holder.get("pid") and session.exists(holder["pid"]))
                 else "mine" if env.get("pid") and holder.get("pid") == env["pid"] else "held")
    holder = (lease or {}).get("holder") or {}
    return state, (f"{holder.get('harness')} pid {holder.get('pid')}" if state == "held" else None)


def adobe_report(deep=False):
    """deep=False runs no program: whether an app is running is unknown (None) and the session is taken to be the
    parent process; --deep asks pgrep and walks the process tree with ps."""
    import app_lifecycle as al
    env = {"pid": None}
    try:
        import session
        if deep:
            env = session.environment()
    except Exception:                                        # noqa: BLE001
        pass
    found, out = al.discover(), {}
    for app in al.APPS:
        rec = found.get(app)
        row = {"installed": bool(rec), "version": (rec or {}).get("version"), "running": False}
        if rec:
            try:
                row["running"] = bool(al.running(rec)) if deep else None
            except Exception:                                # noqa: BLE001 - no pgrep: unknown, not an error
                row["running"] = None
        try:
            row["lease"], row["held_by"] = lease_of(app, env, deep)
            if deep and row["lease"] == "held":              # a live holder silent past the threshold: report, never take
                row["idle"] = session.diagnose_app(app, env).get("idle")
        except Exception as e:                               # noqa: BLE001
            row["lease"], row["held_by"] = f"unreadable ({e.__class__.__name__})", None
        out[app] = row
    return out


def bounded(fn, timeout=8.0):
    """(result, None) or (None, reason): a probe that touches mounted volumes runs in a daemon thread, so a stale
    network mount (statvfs/access that never return) cannot hang doctor."""
    box = {}

    def run():
        try:
            box["value"] = fn()
        except Exception as e:                               # noqa: BLE001
            box["error"] = f"{e.__class__.__name__}: {e}"
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        return None, f"no answer within {timeout:g} s (a network drive not responding?)"
    return box.get("value"), box.get("error")


def volume_candidates():
    """Mounted external volumes with free space (names come from the machine, never from this file)."""
    import production_roots as pr
    probe, base = pr.Probe(), Path(os.environ.get("SPLICE87_VOLUMES_DIR") or "/Volumes")
    out = []
    for name in sorted(os.listdir(base)) if base.is_dir() else []:
        p = base / name
        if not p.is_dir() or p.is_symlink() or name.startswith("."):
            continue
        try:
            if probe.is_internal(p) or not probe.writable(p):
                continue
            out.append({"path": str(p), "free_gib": round(probe.free_gib(p), 1)})
        except OSError:
            continue
    return sorted(out, key=lambda v: -v["free_gib"])


def scratch_report(probe=None, deep=True):
    """Where job scratch goes (scratch.py), whether that is the internal disk, and why a configured scratch root
    cannot be used now. Read-only. Without `deep` a root's volume UUID is not read (that runs diskutil): it is
    reported as not checked, never as a reason the root is unavailable. scratch.py itself always checks it."""
    import production_roots as pr
    import scratch as SC
    c = SC.scratch_choice()
    uuid_note = None
    if not deep and c["root"] is not None and c["root"].get("volume_uuid"):
        c = dict(c, root=dict(c["root"], volume_uuid=None))
        uuid_note = "volume UUID not checked (run doctor --deep)"
    problems = SC.scratch_problems(c, probe)
    internal = None if problems else pr.Probe().is_internal(c["path"])
    warning = None
    if internal:
        warning = (f"job scratch is on the internal disk ({c['path']}, from {c['source']}); add a `scratch` role root "
                   "on an external drive to storage-roots.json (assets/templates/storage-roots.example.json)")
    return {"path": str(c["path"]), "source": c["source"], "internal": internal, "problems": problems,
            "warning": warning, "uuid": uuid_note}


def storage_report(deep=False):
    import production_roots as pr
    import storage as S
    import storage_plan as SP
    internal = S.disk(Path.home())
    tier = S.tier_of(internal["free_gb"], S.tiers(policy=S.load_policy()))
    class FilesystemProbe(pr.Probe):
        def identity(self, path):
            raise pr.Unavailable("run doctor --deep to verify the configured volume identity")

    checked, err = bounded(lambda: pr.check_all(probe=pr.Probe() if deep else FilesystemProbe()))
    roots = ([{"name": r["name"], "path": r["path"], "available": r["available"], "free_gib": r["free_gib"],
               "problems": r["problems"]} for r in checked] if err is None
             else [{"name": "storage roots", "path": None, "available": False, "free_gib": None, "problems": [err]}])
    scratch, serr = bounded(lambda: scratch_report(pr.Probe(), deep=deep))
    if serr:
        scratch = {"path": None, "source": None, "internal": None, "problems": [serr], "warning": None, "uuid": None}
    import vault as V
    paths, perr = bounded(lambda: S.configured_path_findings(locate=V.locate_volume if deep else None),
                          timeout=40 if deep else 8)
    if perr:
        paths = [{"source": "storage configuration", "key": None, "path": None, "state": "unchecked", "hint": perr}]
    render = SP.estimate("prores422hq", seconds=600)
    need_gib = round(SP.required_free(render) / SP.GiB, 1)
    proposal = None
    if not roots:
        found, _ = bounded(volume_candidates)
        vols = [v for v in found or [] if v["free_gib"] >= need_gib]
        if vols:
            proposal = {"production_root": str(Path(vols[0]["path"]) / "Productions"), "kind": "external",
                        "why": f"the external drive with the most free space ({vols[0]['free_gib']:.0f} GiB)"}
        else:
            proposal = {"production_root": str(Path.home() / "Movies" / "Productions"), "kind": "internal",
                        "why": "no external drive with enough free space is connected; the internal disk works for "
                               "small films"}
        proposal["how"] = ("record it in the data home's storage-roots.json (example: "
                           "assets/templates/storage-roots.example.json) once you agree")
    return {"internal": {"free_gb": round(internal["free_gb"], 1), "total_gb": round(internal["total_gb"]),
                         "tier": tier, "advice": S.ACTIONS[tier]},
            "roots": roots, "configured_volumes": SP.volumes(), "scratch": scratch, "configured_paths": paths,
            "render_need_gib": need_gib, "render_need_basis": "a 10-minute 1080p ProRes 422 HQ render (storage_plan)",
            "proposal": proposal}


def temp_prefixes(paths=None):
    """Temporary folders a worktree should not live in (as given and resolved: /tmp is /private/tmp on macOS)."""
    out = set()
    for p in paths if paths is not None else ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders",
                                              tempfile.gettempdir(), os.environ.get("TMPDIR")):
        if p:
            p = str(p)
            out.update({os.path.abspath(p).rstrip("/"), os.path.realpath(p).rstrip("/")})
    return sorted(out)


def worktree_report(checkout=None, prefixes=None):
    """Linked git worktrees of the skill checkout that are prunable (their folder is gone) or live in a temporary
    folder. Reads the checkout's .git files only (no git process) and never prunes or removes anything; claiming
    and retiring worktrees belongs to the workflow that made them (Pathfinder claims), not to SPLICE87."""
    if checkout is None:
        import install_currency as ic
        checkout = ic.skill_dir_default()
    checkout = Path(checkout)
    dotgit = checkout / ".git"
    try:
        if dotgit.is_dir():
            common = dotgit
        elif dotgit.is_file():
            gd = Path(dotgit.read_text().split("gitdir:", 1)[1].strip())
            gd = gd if gd.is_absolute() else (checkout / gd)
            cd = gd / "commondir"
            common = (gd / cd.read_text().strip()).resolve() if cd.is_file() else gd
        else:
            return {"checkout": None, "total": 0, "prunable": [], "temp": [], "advice": []}
    except (OSError, IndexError):
        return {"checkout": None, "total": 0, "prunable": [], "temp": [], "advice": []}
    top = common.parent if common.name == ".git" else common
    prefixes = temp_prefixes(prefixes)
    total, prunable, temp = 0, [], []
    for meta in sorted((common / "worktrees").iterdir()) if (common / "worktrees").is_dir() else []:
        try:
            gitdir = Path((meta / "gitdir").read_text().strip())
            # worktree.useRelativePaths records the path relative to this admin folder (.git/worktrees/<name>)
            wt = Path(os.path.normpath(gitdir if gitdir.is_absolute() else meta / gitdir)).parent
        except OSError:
            continue
        total += 1
        row = {"path": str(wt), "locked": (meta / "locked").exists()}
        if not wt.exists():
            prunable.append(row)
        elif any(str(wt) == p or str(wt).startswith(p + "/") for p in prefixes):
            temp.append(row)
    advice = []
    if prunable:
        advice.append(f"{len(prunable)} worktree records point at folders that are gone: review with "
                      f"`git -C \"{top}\" worktree prune --dry-run --verbose`, then `git -C \"{top}\" worktree prune`"
                      + (f" ({sum(r['locked'] for r in prunable)} locked: unlock them first if they are really gone)"
                         if any(r["locked"] for r in prunable) else ""))
    if temp:
        advice.append(f"{len(temp)} worktrees live in a temporary folder: review each (`git -C \"{top}\" worktree "
                      "list`) and remove one only when no session or claim still uses it (`git worktree remove PATH`)")
    try:
        budget = int(os.environ.get("SPLICE87_WORKTREE_BUDGET", "20"))
    except ValueError:
        budget = 20
    if total > budget:
        advice.append(f"{total} linked worktrees exceed the budget of {budget} (SPLICE87_WORKTREE_BUDGET): list them with "
                      f"`python3 \"{top}/tools/worktrees.py\" list` and retire finished ones with "
                      "`tools/worktrees.py retire --all-retireable` (dry run first, then --apply)")
    return {"checkout": str(top), "total": total, "prunable": prunable, "temp": temp, "advice": advice,
            "budget": budget}


def install_report(deep=True):
    try:
        import install_currency as ic
        if not deep:
            version, _ = ic.frontmatter(ic.skill_dir_default())
            cached = ic.read_cache()
            release = f"; cached release {cached['latest']}" if cached else ""
            return {"version": version, "verdict": "unknown", "update_command": None,
                    "lines": [f"installed {version or 'unknown'}{release}; run splice.py update to verify currency"],
                    "cached_release": cached["latest"] if cached else None}
        r = ic.check()
        return {"version": r["version"], "verdict": r["verdict"], "update_command": r["update_command"],
                "lines": ic.summary_lines(r)}
    except Exception as e:                                   # noqa: BLE001 - never breaks doctor
        return {"version": None, "verdict": "unknown", "update_command": None, "lines": [f"unavailable ({e})"]}


def doctor(deep=False):
    host, basis = detect_host(ancestor=None if deep else False)     # process ancestry needs ps: only with --deep
    tools, adobe = tool_versions(), adobe_report(deep)
    try:
        import web_render
        web = web_render.check_env(launch=deep, run=deep)
        web["probed_browser"] = deep
    except Exception as e:                                   # noqa: BLE001
        web = {"ok": False, "problems": [str(e)]}
    store = storage_report(deep)
    try:
        import optional_extras                               # never imports the extras themselves
        extras = optional_extras.report()
    except Exception as e:                                   # noqa: BLE001 - never breaks doctor
        extras = {"optional": True, "ready": False, "packages": {}, "problems": [str(e)]}
    try:
        import backend_plan
        plan_backends = backend_plan.strategy(backend_plan.discover(versions=deep))   # no program runs unless --deep
    except Exception as e:                                   # noqa: BLE001 - never breaks doctor
        plan_backends = {"ready": [], "missing": [], "recommended": f"unavailable ({e})"}
    missing = [{"what": t, "meaning": MEANING[t]} for t in ("python", "ffmpeg", "ffprobe", "swiftc")
               if not tools[t]["ok"]]
    missing += [{"what": app, "meaning": MEANING[app]} for app, row in adobe.items() if not row["installed"]]
    if not web.get("ok"):
        missing.append({"what": "web_render", "meaning": MEANING["web_render"]})
    if not store["roots"]:
        missing.append({"what": "storage", "meaning": MEANING["storage"]})
    blockers = [f"{app} is held by another session ({row['held_by']}): work read-only on it until it is released"
                + ("" if deep else "; its process was not checked (`doctor --deep` or `session.py recover` tells a "
                   "gone session apart)")
                for app, row in adobe.items() if row["lease"] == "held"]
    try:
        worktrees = worktree_report()
    except Exception as e:                                   # noqa: BLE001 - never breaks doctor
        worktrees = {"checkout": None, "total": 0, "prunable": [], "temp": [], "advice": [f"unavailable ({e})"]}
    stale = [f"the {app} lease was left by a session that is gone; startup takes it over by itself "
             f"(`session.py recover` shows why)" for app, row in adobe.items() if row["lease"] == "stale"]
    stale += [f"idle holder of the {app} lease: {row['idle']['advice']}: {row['idle']['command']}"
              for app, row in adobe.items() if row.get("idle")]
    return {"first_run": first_run(), "host": {"name": host, "basis": basis, "commands": syntax(host)}, "stale_leases": stale,
            "skill": install_report(deep), "tools": tools, "adobe": adobe, "backends": {"web_render": web},
            "optional_extras": extras,
            "editing_backends": plan_backends, "storage": store, "missing": missing, "blockers": blockers,
            "worktrees": worktrees}


def cmd_doctor(a):
    rep = doctor(a.deep)
    if a.json:
        print(json.dumps(rep, indent=1, default=str))
    else:
        welcome()
        sk = rep["skill"]
        print(f"SPLICE87 {sk['version'] or '?'} - install: {sk['lines'][0]}")
        print(f"host: {rep['host']['name']} ({rep['host']['basis']})")
        t = rep["tools"]
        print("tools: " + ", ".join(f"{k} {'ok' if v['ok'] else 'missing'}" for k, v in t.items())
              + f" (Python {t['python']['version']})")
        for app, row in rep["adobe"].items():
            state = (f"{row['version']}, {'running' if row['running'] else 'not running' if row['running'] is False else 'running state unknown (doctor --deep checks)'}" if row["installed"]
                     else "not installed")
            lease = f"; held by another session ({row['held_by']})" if row["lease"] == "held" else ""
            print(f"{app}: {state}{lease}")
        web = rep["backends"]["web_render"]
        print("web graphics backend: " + ("ready" if web.get("ok") else "off (" + "; ".join(web.get("problems") or []) + ")"))
        ox = rep["optional_extras"]
        if ox.get("packages"):
            import optional_extras
            print(optional_extras.summary(ox) + " (optional; reported for this Python)")
        eb = rep["editing_backends"]
        print("where your film can be built:")
        print("  ready: " + (", ".join(eb["ready"]) or "none"))
        for m in eb["missing"]:
            print(f"  not installed: {m['id']} ({m['why']}); needs {', '.join(m['needs'])}")
        print("  recommended: " + eb["recommended"])
        for w in eb.get("warnings", []):
            print(f"  WARNING: {w}")
        for n in eb.get("notes", []):
            print(f"  NOTE: {n}")
        st = rep["storage"]
        print(f"storage: internal disk {st['internal']['free_gb']:.0f} GB free ({st['internal']['tier']}: "
              f"{st['internal']['advice']}); a long render needs about {st['render_need_gib']:.0f} GiB free")
        for r in st["roots"]:
            print(f"  root {r['name']}: " + (f"available, {r['free_gib']} GiB free" if r["available"]
                                              else "unavailable: " + "; ".join(r["problems"])))
        sc = st["scratch"]
        if sc["problems"]:
            print(f"  scratch {sc['path']} ({sc['source']}): unavailable, scratch jobs are refused: "
                  + "; ".join(sc["problems"]))
        elif sc["warning"]:
            print(f"  WARNING: {sc['warning']}")
        else:
            print(f"  scratch {sc['path']} ({sc['source']})" + (f"; {sc['uuid']}" if sc.get("uuid") else ""))
        for f in st["configured_paths"]:
            if f["state"] == "renamed":
                print(f"  {f['source']} {f['key']}: {f['path']} is missing, but volume {f['volume_uuid']} is mounted at "
                      f"{f['mounted_at']} (renamed?): update it to {f['suggest']} yourself (never changed automatically)")
            elif f["state"] == "missing":
                print(f"  {f['source']} {f['key']}: {f['path']} is missing" + (f" ({f['hint']})" if f.get("hint") else ""))
            else:
                print(f"  {f['source']}: not checked ({f.get('hint')})")
        if st["proposal"]:
            p = st["proposal"]
            print(f"  proposal: keep productions in {p['production_root']} ({p['why']}); {p['how']}")
        wt = rep["worktrees"]
        if wt["checkout"] and wt["total"]:
            print(f"worktrees of the skill checkout: {wt['total']}, {len(wt['prunable'])} prunable, "
                  f"{len(wt['temp'])} in a temporary folder (read-only check; nothing is pruned)")
        for line in wt["advice"]:
            print(f"  {line}")
        for m in rep["missing"]:
            print(f"- {m['meaning']}")
        for n in rep.get("stale_leases", []):
            print(f"note: {n}")
        for b in rep["blockers"]:
            print(f"BLOCKED: {b}")
        if not rep["missing"] and not rep["blockers"]:
            print("Everything SPLICE87 can use is here.")
    return 0


# ---------------------------------------------------------------- the brief

def brief_path(root):
    return Path(root) / "editing" / "brief.json"


def new_brief(root, mode=None):
    return {"schema": SCHEMA, "kind": KIND, "production": Path(root).resolve().name, "created_at": now(),
            "production_id": uuid4().hex, "updated_at": now(), "mode": mode or "director", "answers": {},
            "discovered": {}}


class BriefUnreadable(Exception):
    pass


def load_brief(root):
    """The brief, None when there is none, BriefUnreadable when the file is corrupt, foreign or newer."""
    p = brief_path(root)
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise BriefUnreadable(f"{p} is not readable JSON ({e})")
    if not isinstance(doc, dict) or doc.get("kind") != KIND or not isinstance(doc.get("schema"), int):
        raise BriefUnreadable(f"{p} is not a SPLICE87 brief")
    if doc["schema"] > SCHEMA:
        raise BriefUnreadable(f"{p} uses brief schema {doc['schema']}, newer than this skill ({SCHEMA}): update SPLICE87")
    answers = doc.get("answers")
    if (not isinstance(answers, dict) or doc.get("mode") not in MODES or not all(
            isinstance(a, dict) and isinstance(a.get("value"), str) and isinstance(a.get("source"), str)
            for a in answers.values())):
        raise BriefUnreadable(f"{p} does not have the brief's shape (answers, mode)")
    doc.setdefault("discovered", {})
    doc.setdefault("revision", 0)
    return doc


def brief_production_id(root, ensure=False):
    """Read the portable brief identity. Assign one to a legacy brief only when preparing evidence."""
    doc = load_brief(root) or {}
    if ensure and "production_id" not in doc:
        doc = update_brief(root, lambda current: current.setdefault("production_id", uuid4().hex))
    production_id = doc.get("production_id")
    if isinstance(production_id, str) and re.fullmatch(r"[a-f0-9]{32}", production_id):
        return production_id
    if ensure:
        raise ValueError("the brief's production_id is invalid")
    return None


def load_or_refuse(root):
    """load_brief for commands that write: an unreadable brief is never overwritten; a copy is kept beside it."""
    try:
        return load_brief(root)
    except BriefUnreadable as e:
        p = brief_path(root)
        backup = p.with_name(f"brief.json.unreadable-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(p, backup)
        raise SystemExit(f"{e}. Nothing was overwritten; a copy is at {backup}. Fix the file, or move it aside "
                         "to start a new brief.")


def update_brief(root, change, create=None):
    """Read-modify-write under session.locked, with a revision check against writers that skip the lock."""
    import session
    bp = brief_path(root)
    bp.parent.mkdir(parents=True, exist_ok=True)
    with session.locked(bp):
        doc = load_or_refuse(root)
        if doc is None:
            if create is None:
                raise SystemExit(f"no brief in {bp.parent}: run `splice.py start --project {root}` first")
            doc = create()
        rev = doc.get("revision", 0)
        change(doc)
        try:
            disk = load_brief(root)
        except BriefUnreadable:
            disk = None
        if (disk or {}).get("revision", 0) != rev and bp.is_file():
            raise SystemExit(f"{bp} changed while it was being updated (revision {rev} -> "
                             f"{(disk or {}).get('revision')}); nothing written, run the command again")
        doc["revision"] = rev + 1
        save_brief(root, doc)
    return doc


def discover_sources(root, max_files=50000):
    """Folders under the project holding photos, videos or archives. Apple Photos is never listed or opened here:
    the director names an album when they want one."""
    root, groups, seen = Path(root).resolve(), {}, 0
    for dirpath, dirs, files in os.walk(root):
        rel = Path(dirpath).relative_to(root)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS
                         and not d.endswith(".photoslibrary") and len(rel.parts) < 3)
        for f in files:
            seen += 1
            ext = Path(f).suffix.lower()
            kind = "videos" if ext in VIDEO else "photos" if ext in PHOTO else "archives" if ext in ARCHIVE else None
            if kind:
                g = groups.setdefault(rel.as_posix(), {"path": rel.as_posix(), "videos": 0, "photos": 0, "archives": 0})
                g[kind] += 1
        if seen > max_files:
            break
    return {"folders": sorted(groups.values(), key=lambda g: g["path"])}


def describe_found(found):
    parts = []
    for g in found.get("folders", []):
        what = ", ".join(f"{g[k]} {k}" for k in ("videos", "photos", "archives") if g[k])
        parts.append(f"{'this folder' if g['path'] == '.' else g['path'] + '/'} ({what})")
    return "; ".join(parts)


def film_type(text):
    t = (text or "").lower()
    for kind, words in (("travel", ("trip", "travel", "journey", "holiday", "vacation", "road")),
                        ("music", ("concert", "band", "music video", "gig", "festival")),
                        ("reel", ("reel", "instagram", "tiktok", "short vertical")),
                        ("family", ("family", "birthday", "wedding", "kids", "son", "daughter", "baby")),
                        ("documentary", ("documentary", "interview", "history", "portrait of"))):
        if any(w in t for w in words):
            return kind
    return "other"


def has_media(doc):
    has = set()
    for g in doc.get("discovered", {}).get("folders", []):
        has |= {"footage"} if g["videos"] else set()
        has |= {"photos"} if g["photos"] else set()
        has |= {"archive"} if g["archives"] else set()
    return sorted(has)


def propose_styles(doc, limit=3):
    import creative_styles as cs
    what = answer_value(doc, "what")
    return cs.suggest(cs.load_all(), film_type=film_type(what), has=has_media(doc), limit=limit)


def answer_value(doc, key):
    a = doc["answers"].get(key)
    return a["value"] if a and a["source"] != "default" else None


def asked(doc):
    """The questions this mode asks, in order."""
    depth = DEPTH[doc.get("mode") or "director"]
    out = [q for q in Q if q["depth"] in depth]
    if doc.get("mode") == "autopilot" and doc.get("discovered", {}).get("folders"):
        out = [q for q in out if q["key"] != "sources"]          # found material is used; the dashboard shows it
    return out


def next_question(doc):
    return next((q for q in asked(doc) if q["key"] not in doc["answers"]), None)


def effective(doc, key):
    """(value, source): the director's answer, a recorded default or discovery, or the default of an unasked question."""
    a = doc["answers"].get(key)
    if a:
        return a["value"], a["source"]
    if key == "sources" and doc.get("discovered", {}).get("folders"):
        return describe_found(doc["discovered"]), "discovered"
    return QK[key]["default"], "default"


def gates(mode):
    return {"mode": mode, "approvals": list(APPROVALS[mode]), "question_depth": sorted(DEPTH[mode]),
            "safety": list(SAFETY_GATES)}


def slug(s):
    """A stable id in any script (\\w is Unicode-aware); a hash when nothing word-like is left."""
    t = re.sub(r"[^\w]+", "-", unicodedata.normalize("NFKC", s).casefold()).strip("-_")[:40]
    return t or "item-" + hashlib.sha1(s.encode("utf-8")).hexdigest()[:8]


def split_list(v):
    return [x.strip() for x in re.split(r"[;\n]|,(?![^()]*\))", v or "") if x.strip()]


def split_semis(v):
    """Exclusions split only on ';' and new lines: one exclusion may contain commas."""
    return [x.strip() for x in re.split(r"[;\n]", v or "") if x.strip()]


NOTHING = {"nothing", "none", "no", "nothing excluded"}


def brief_tags(doc):
    """Derive checkable editorial tags from recorded answers, preserving matching participant confirmations."""
    raw = answer_value(doc, "people") or ""
    people = [p.strip() for p in re.split(r"[;\n]" if re.search(r"[;\n]", raw) else ",", raw) if p.strip()]
    events = split_list(answer_value(doc, "events"))
    excl = [e for e in split_semis(answer_value(doc, "exclusions")) if e.casefold() not in NOTHING]
    old_people = doc.get("protagonists")
    previous = {}
    if isinstance(old_people, list):
        previous = {p["name"]: p for p in old_people if isinstance(p, dict) and isinstance(p.get("name"), str)}
    names = [re.split(r"\s*[,(:]\s*|\s+-\s+", p)[0] for p in people]
    protagonists = [dict({"name": name, "required": True, "confirmed_by": "", "reference": ""},
                         **previous.get(name, {})) for name in names]
    experiences = {"include": [{"id": slug(e), "label": e} for e in events], "exclude": [slug(e) for e in excl]}
    return protagonists, experiences, excl


def structured_brief(doc):
    """A read-only check view for older briefs whose answers precede the derived fields."""
    if "protagonists" in doc and "experiences" in doc:
        return doc
    people, experiences, _ = brief_tags(doc)
    return {"protagonists": people, "experiences": experiences, **doc}


def derive(doc):
    """brief_check.py inputs, from the director's own answers only (never from defaults)."""
    doc["protagonists"], doc["experiences"], excl = brief_tags(doc)
    doc["exclusions"] = [{"id": slug(e), "label": e} for e in excl]
    doc["gates"] = gates(doc["mode"])
    doc["film_type"] = {"value": film_type(answer_value(doc, "what") or ""), "source": "inferred from 'what'"}
    doc["complete"] = next_question(doc) is None


def render_md(doc):
    def v(key):
        val, src = effective(doc, key)
        return f"{val}" + {"user": "", "discovered": " (found)", "default": " (default)",
                           "proposed": " (proposal)"}.get(src, f" ({src})")
    def items(key, split):
        val, src = effective(doc, key)
        return [f"- {x}" for x in split(val)] if src == "user" else [f"- {v(key)}"]
    d = doc.get("answers", {}).get("direction") or {}
    looks = "".join(f"\n  - {p['name']} (`{p['id']}`): {', '.join(p['why']) or 'a fit'}" for p in d.get("proposals", []))
    g = doc["gates"]
    lines = [f"# Creative brief: {doc['production']}", "",
             "<!-- Generated from editing/brief.json (the source of truth) by scripts/splice.py; edit with "
             "`splice.py answer KEY VALUE`. (default) and (found) mark what the director has not said. -->", "",
             f"- **Working title:** {doc['production']}", f"- **One-sentence story:** {v('story')}",
             f"- **What we are making:** {v('what')}", f"- **Audience:** {v('platforms')}",
             f"- **People:** {v('people')}", "", "## Must-have moments", "", *items("events", split_list), "",
             "## Avoid", "", *items("exclusions", split_semis), "", "## Music direction", "", f"- **Character:** {v('music')}",
             "", "## Look and sound", "", f"- **Direction:** {v('direction')}{looks}", "", "## Sources", "",
             f"- {v('sources')}", "", "## Deliverables", "",
             "| Deliverable | Frame | fps | Colour | Target length | Platform notes |", "|---|---|---|---|---|---|",
             f"| main film |  |  |  | {effective(doc, 'length')[0]} | {effective(doc, 'platforms')[0]} |", "",
             "## Constraints", "", f"- **Involvement:** {doc['mode']}: approves {', '.join(g['approvals'])}",
             "- **Always on, in every mode:** " + "; ".join(g["safety"]), "",
             f"**Approved:** {'yes' if doc.get('approved') else 'no'}", ""]
    import intent
    reqs = [r for r in (intent.normalise(x) for x in intent.ledger(dict(doc))["items"]) if r["status"] == "active"]
    if reqs:
        lines += ["## Director's requirements (managed by `scripts/intent.py`; hard ones block acceptance)", ""]
        for r in reqs:
            lines.append(f"- **{r['id']}** {'HARD' if r['strength'] == 'hard' else 'preference'} {r['kind']}: {r['text']}"
                         f" ({r['provenance']['said_by'] or '?'}, {(r['provenance']['at'] or '?')[:10]})")
        lines.append("")
    return "\n".join(lines)


def save_brief(root, doc):
    doc["updated_at"] = now()
    derive(doc)
    write_atomic(brief_path(root), json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    write_atomic(Path(root) / "editing" / "brief.md", render_md(doc))


def print_question(doc, as_json=False):
    q = next_question(doc)
    total = asked(doc)
    if as_json:
        print(json.dumps({"complete": q is None, "mode": doc["mode"],
                          "progress": f"{len(total) - sum(1 for x in total if x['key'] not in doc['answers'])}/{len(total)}",
                          "next": q, "found": doc.get("discovered")}, indent=1))
        return
    if not q:
        print(f"The brief for {doc['production']} is complete ({doc['mode']} mode). It is in editing/brief.json "
              "(human view: editing/brief.md).")
        print("Next: `splice.py resume` shows the next step.")
        return
    n = [x["key"] for x in total].index(q["key"]) + 1
    print(f"Question {n} of {len(total)} - {q['ask']}")
    if q["key"] == "sources":
        found = describe_found(doc.get("discovered", {}))
        print(f"  I found: {found}. Answer 'yes' to use these, or name other folders or a Photos album." if found
              else "  I found no photos or videos in this folder; name folders or a Photos album.")
    if q.get("example"):
        print(f"  For example: {q['example']}")
    print(f"  Why it matters: {q['why']}")
    print(f"  Record: splice.py answer {q['key']} -- \"...\"   Skip: splice.py skip {q['key']} "
          f"(default: {q['default']}; recorded as a default, not as the director's words)")


def root_of(a):
    """The production folder. Never the skill checkout: a brief there would be written into the skill and the
    repository scanned as material."""
    root = Path(a.project or os.getcwd()).resolve()
    if root == SKILL.resolve() or root.is_relative_to(SKILL.resolve()) or (root / "scripts" / "splice.py").exists():
        raise SystemExit(f"{root} is a SPLICE87 skill checkout, not a production: pass the director's production "
                         "folder with --project")
    return root


def cmd_start(a):
    root = root_of(a)
    if "footage" in root.name.lower():
        raise SystemExit(f"{root} looks like a footage folder; start in the production folder that holds it")
    if load_or_refuse(root) is None:
        welcome()

    def create():
        return dict(new_brief(root, a.mode), discovered=discover_sources(root))

    def change(doc):
        if a.mode:
            doc["mode"] = a.mode
            doc["answers"]["mode"] = {"value": a.mode, "source": "user", "at": now()}
        if a.words and "what" not in doc["answers"]:
            doc["answers"]["what"] = {"value": " ".join(a.words), "source": "user", "at": now()}
    doc = update_brief(root, change, create)
    mark_seen("start")
    print_question(doc, a.json)
    return 0


def cmd_answer(a, skip=False):
    root = root_of(a)
    if a.key not in QK:
        raise SystemExit(f"unknown question {a.key!r}; questions: {', '.join(QK)}")
    value = "" if skip else " ".join(a.value).strip()
    if not skip and not value:
        raise SystemExit("give the answer in the director's words, or use `skip`")
    if a.key == "mode" and not skip and value.lower() not in MODES:
        raise SystemExit(f"mode is one of {', '.join(MODES)}")
    out = {}

    def change(doc):
        old = doc["answers"].get(a.key)
        if skip:
            if old and old["source"] == "user" and not a.force:
                raise SystemExit(f"{a.key} is the director's own answer ({old['value']}); a skip would replace it "
                                 "with the default. Use --force only if they asked for that.")
            rec = {"value": QK[a.key]["default"], "source": "default", "at": now()}
            if a.key == "sources" and doc["discovered"].get("folders"):
                rec["value"] = describe_found(doc["discovered"])
        else:
            rec = {"value": value.lower() if a.key == "mode" else value, "source": "user", "at": now()}
            if a.key == "sources" and value.lower() in YES and doc["discovered"].get("folders"):
                rec["value"] = describe_found(doc["discovered"])
                rec["confirmed"] = [g["path"] for g in doc["discovered"]["folders"]]
        if a.key == "direction" and rec["value"].lower() in PROPOSE:
            rec["proposals"] = propose_styles(doc)
        if a.key == "mode":
            doc["mode"] = rec["value"]
        if a.key == "people" and (not old or (old["value"], old["source"]) != (rec["value"], rec["source"])):
            doc.pop("protagonists", None)
        doc["answers"][a.key] = out["rec"] = rec
    doc = update_brief(root, change)
    rec = out["rec"]
    print(f"recorded {a.key}: {rec['value']}" + (" (default)" if skip else ""))
    for p in rec.get("proposals", []):
        print(f"  proposal {p['id']}: {p['name']} - {', '.join(p['why']) or 'a general fit'}")
    print_question(doc)
    return 0


def cmd_brief(a):
    root = root_of(a)
    doc = load_or_refuse(root)
    if doc is None:
        print(f"no brief in {root}/editing yet: `splice.py start` begins one")
        return 0
    if a.json:
        print(json.dumps(doc, indent=1, ensure_ascii=False))
    else:
        print(render_md(doc))
    return 0


def cmd_inspire(a):
    root = root_of(a)
    doc = load_or_refuse(root) or new_brief(root)
    if not doc.get("discovered"):
        doc["discovered"] = discover_sources(root)
    picks = propose_styles(doc, limit=5)
    print(f"Looks that could suit this {film_type(answer_value(doc, 'what') or '')} film (a menu, not a verdict):")
    for p in picks:
        print(f"  {p['id']}: {p['name']} - {', '.join(p['why']) or 'a general fit'}; avoid when: {p['avoid']}")
    print("Preview one cheaply: " + py("creative_styles.py", "frames", "--style ID", "--out editing/style-frames"))
    return 0


def cmd_update(a):
    r = install_report()
    for line in r["lines"]:
        print(line)
    if r["verdict"] == "outdated":
        print(f"To update, between productions (never mid-session): {r['update_command']}")
    else:
        print("No update needed now." if r["verdict"] in ("current", "ahead") else "Release information is unavailable.")
    return 0


# ---------------------------------------------------------------- status and resume

# Phase -> (label, what to do next). Evidence is a real check, never the mere presence of a file: a template copied
# into editing/ (creative_direction.py init, handover.md, a `delivery.py template`) is not work done.
PHASES = [
    ("brief", "Brief", "finish the brief: splice.py start --project ROOT"),
    ("discovery", "Discovery and analysis",
     "catalogue the material (stages 2-3): " + py("analyze_footage.py", "FOOTAGE_DIR", "ROOT/.film-editor/analysis")),
    ("direction", "Creative direction",
     "fill the creative direction until " + py("creative_direction.py", "check", "--project ROOT") + " says READY"
     + " (start it with creative_direction.py init --project ROOT --film-type TYPE)"),
    ("planning", "Story plan (paper edit)", "write the paper edit (stage 6, references/workflow.md)"),
    ("cut", "Cut in Premiere",
     "build the rough cut: " + py("session.py", "startup", "--project ROOT", '--expect-project "<Film>.prproj"')),
    ("delivery", "Delivery", "finish QA and the delivery package until "
     + py("delivery.py", "check", "--project ROOT") + " is ok"),
]
TEMPLATES = SKILL / "assets" / "templates"
COMMENT = re.compile(r"<!--.*?-->", re.S)


def filled(root, rel, template=None):
    """rel holds content beyond its template (template lines, with {PLACEHOLDERS} as wildcards, do not count)."""
    p = Path(root) / rel
    if not p.is_file() or not p.stat().st_size:
        return False
    lines = [x.strip() for x in COMMENT.sub("", p.read_text(errors="replace")).splitlines() if x.strip()]
    if template is None:
        return bool(lines)
    pats = [re.compile(re.sub(r"\\\{[A-Z_]+\\\}", ".*", re.escape(x.strip())))
            for x in COMMENT.sub("", (TEMPLATES / template).read_text()).splitlines() if x.strip()]
    return any(not any(r.fullmatch(x) for r in pats) for x in lines)


def evidence(root, key, doc):
    """(evidence or None, note or None) for one phase."""
    if key == "brief":
        return ("editing/brief.json complete" if doc and doc.get("complete") else None), None
    if key == "discovery":
        for rel, tpl in ((".film-editor/analysis/catalogue.md", None), ("editing/footage-catalogue.md", "footage-catalogue.md")):
            if filled(root, rel, tpl):
                return rel, None
        return None, None
    if key == "direction":
        if not (root / "editing" / "creative-direction.md").is_file():
            return None, None
        try:
            import creative_direction
            problems, _ = creative_direction.check(root)
        except Exception as e:                               # noqa: BLE001
            return None, f"creative_direction.py check failed ({e.__class__.__name__})"
        return (("creative_direction.py check: READY", None) if not problems
                else (None, f"editing/creative-direction.md is not READY yet ({len(problems)} open points)"))
    if key == "planning":
        return ("editing/paper-edit.md", None) if filled(root, "editing/paper-edit.md", "paper-edit.md") else (None, None)
    if key == "cut":
        ex = exports_of(root, 1)
        return (f"review export exports/{ex[0]}", None) if ex else (None, None)
    if key == "delivery":
        if not (root / "exports" / "delivery.json").is_file():
            return None, None
        try:
            import delivery
            rep = delivery.check(root)
        except Exception as e:                               # noqa: BLE001
            return None, f"delivery.py check failed ({e.__class__.__name__})"
        return (("delivery.py check: ok", None) if rep.get("ok")
                else (None, f"exports/delivery.json is not complete ({len(rep.get('problems') or [])} problems)"))
    return None, None


def is_production(root):
    return any((root / p).exists() for p in ("editing", ".film-editor")) or any(root.glob("*.prproj"))


def phase_state(root, doc):
    """[(key, label, evidence or None, note, next)]: real checks, plus `done` tasks named after a phase in the
    session task ledger."""
    tasks = {}
    try:
        import session
        tasks = (session.load(session.tasks_path(root), {}) or {}).get("tasks", {})
    except Exception:                                        # noqa: BLE001
        pass
    out = []
    for key, label, nxt in PHASES:
        done, note = evidence(root, key, doc)
        t = tasks.get(key)
        if not done and isinstance(t, dict) and t.get("status") == "done":
            done = f"task ledger: {key} done"
        out.append((key, label, done, note, nxt.replace("ROOT", str(root))))
    return out


def current_stage(root):
    p = root / "editing" / "state.md"
    if p.is_file():
        m = re.search(r"\*\*Current stage:\*\*\s*(.+)", p.read_text(errors="replace"))
        if m and "<name>" not in m.group(1):
            return m.group(1).strip()
    return None


def exports_of(root, n=3):
    import storage                                      # `._` AppleDouble companions on exFAT are not exports
    ex = root / "exports"
    files = [p for p in ex.glob("*") if p.suffix.lower() in VIDEO and not storage.is_appledouble(p)] \
        if ex.is_dir() else []
    return [p.name for p in sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:n]]


def blockers_of(root):
    out = []
    try:
        import session
        env = session.environment()
        for name, path in (("Premiere", data_home() / "premiere-lease.json"),
                           ("this production", session.lease_path(root))):
            state, lease = session.lease_state(path, env)
            if state == "held":
                h = (lease or {}).get("holder") or {}
                out.append(f"{name} is held by another session ({h.get('harness')} pid {h.get('pid')}): "
                           "work read-only until it is released")
    except Exception as e:                                   # noqa: BLE001
        out.append(f"leases could not be read ({e.__class__.__name__}); check `session.py status`")
    return out


def resources_of(root):
    try:
        import storage as S
        pol = S.load_policy()
        d = S.disk(root)
        tier = S.tier_of(d["free_gb"], S.tiers(policy=pol))
        out = {"free_gb": round(d["free_gb"], 1), "tier": tier, "advice": S.ACTIONS[tier],
               "blocks": tier in ("restricted", "critical")}
        if out["blocks"]:                    # the owner's standing authorisation for this production (OS floor kept)
            ov = S.override_state(root, pol)
            if ov["active"] and ov["above_floor"]:
                out.update(blocks=False, override=ov["label"],
                           advice=(f"{ov['label']}: continue below the reserve; OS floor {ov['floor_gb']:g} GiB "
                                   f"kept ({ov['internal_free_gb']:.1f} GiB free internally)"))
            elif ov["active"]:
                out["advice"] = (f"below the OS floor ({ov['internal_free_gb']:.1f} GiB free, floor {ov['floor_gb']:g} "
                                 "GiB): not overridable, even with the owner's authorisation")
        return out
    except Exception as e:                                   # noqa: BLE001
        return {"tier": "unknown", "advice": str(e), "blocks": False}


def lifecycle_of(root):
    try:
        import lifecycle as L
        doc = L.load(root)
        return doc["state"] + (" (not recorded yet)" if doc.get("unrecorded") else "")
    except Exception as e:                                   # noqa: BLE001
        return f"unreadable ({e})"


def open_decisions(doc):
    out = []
    q = next_question(doc)
    if q:
        out.append(f"brief question: {q['ask']}")
    for k, a in doc["answers"].items():          # exclusions and sources resurface in every mode, autopilot included
        if a["source"] == "default" and (doc["mode"] != "autopilot" or k in ("exclusions", "sources")):
            out.append(f"{k}: default in use ({a['value']}), confirm or change")
    if "sources" not in doc["answers"] and doc["discovered"].get("folders"):
        out.append(f"sources: using the material found ({describe_found(doc['discovered'])}), confirm")
    d = doc["answers"].get("direction") or {}
    if d.get("proposals"):
        out.append("choose a look: " + ", ".join(p["id"] for p in d["proposals"]))
    return out


def decisions_of(doc, chain):
    """open_decisions, minus the look once the hand-off has the director's recorded approval of the creative direction."""
    out = open_decisions(doc) if doc else []
    if chain:
        direction = next((r for r in chain["phases"] if r["key"] == "direction"), None)
        if direction and direction["done"]:
            out = [x for x in out if not x.startswith("choose a look")]
    return out


def native_retention_of(root):
    """The last native sequence retention run (native_retention.py: report or apply), read from its record; never runs one."""
    try:
        import native_retention
        last = native_retention.last_run(root)
    except Exception:                                   # noqa: BLE001  status must never fail on retention
        return None
    if not last:
        return None
    out = {k: last.get(k) for k in ("at", "mode", "trigger", "planned_removals", "removed", "kept", "ambiguous", "blockers",
                                    "backup", "exit", "error", "next", "files", "outcome")}
    # a run that failed after it removed something, or whose readback did not prove the kept sequences: loud, with the way back
    if last.get("outcome") == "failed" and (last.get("removed") or last.get("readback_ok") is False):
        out["blocked"] = (f"native sequence retention failed after removing {last.get('removed') or 0} sequence(s) "
                          f"(exit {last.get('exit')}): {last.get('error')}. Restore: python3 scripts/native_retention.py recover "
                          f"--project {root}" + (f" (verified copy: {last['backup']})" if last.get("backup") else ""))
    return out


def files_retention_of(root):
    """The last file-retention checkpoint of the independent route (handoff.retention_checkpoint), from its record."""
    rec = handoff.jload(Path(root) / ".film-editor" / "retention" / "files-last.json")
    return rec if isinstance(rec, dict) else None


def retention_of(root):
    """Superseded editions the existing retention plan (storage_plan.py retention, latest validated + one rollback per
    format) would release, plus the last native sequence run (native_retention.py). Read-only dry run. Never raises."""
    native = native_retention_of(root)
    files = files_retention_of(root)
    try:
        import storage_plan
        rep = storage_plan.retention_report(root)
    except Exception as e:                              # noqa: BLE001  status must never fail on retention
        return {"available": False, "note": f"retention not evaluated ({type(e).__name__})", "native": native,
                "files_last": files}
    cands = rep.get("candidates") or []
    return {"available": True, "candidates": len(cands), "bytes": sum(int(c.get("bytes") or 0) for c in cands),
            "blockers": list(rep.get("dependency_blockers") or []),
            "command": f"python3 scripts/storage_plan.py retention {root} --report", "native": native,
            "files_last": files}


def leases_of(root):
    """Read-only lease picture of a production for status, resume and doctor: [{lease, verdict, ...}] from
    session.diagnose (process state, identity, start time, heartbeat, unconfirmed native operations). A holder that is
    an exited zombie, a vanished process or a reused pid is `recoverable`: startup takes it over by itself, nothing is
    stopped. A live holder is `blocked`. Never writes."""
    try:
        import session
        env = session.environment()
        rows = [session.diagnose("project lease", session.lease_path(root), env, root)]
        if (session.PREMIERE_LEASE).is_file():
            rows.append(session.diagnose("premiere lease", session.PREMIERE_LEASE, env, root))
        return [r for r in rows if r["verdict"] != "free"]
    except Exception as e:                                   # noqa: BLE001
        return [{"lease": "leases", "verdict": "unreadable", "detail": f"{e.__class__.__name__}: {e}"}]


def lease_advice(rows, root):
    """(blockers, notes, next_step) from leases_of."""
    blockers, notes, nxt = [], [], None
    for r in rows:
        if r["verdict"] == "blocked":
            blockers.append(f"the {r['lease']} is held by a live session ({r.get('holder')}): nothing is taken from it and "
                            f"no process is stopped; `{py('session.py', 'recover', '--project', str(root))}` explains it")
            if r.get("idle"):
                notes.append(f"idle holder of the {r['lease']}: {r['idle']['advice']}: {r['idle']['command']}")
        elif r["verdict"] == "recoverable":
            flight = r.get("inflight") or []
            notes.append(f"the {r['lease']} was left by a session that is gone ({r['why']}); startup takes it over by itself"
                         + (f"; {len(flight)} native operation(s) were left unconfirmed" if flight else ""))
            if flight and not nxt:
                nxt = ("resume the interrupted native build after startup: native_build.py --resume (it reads Premiere's "
                       "real state before sending anything)")
    return blockers, notes, nxt


def orchestration_of(root):
    """Show actual run availability from the existing orchestration ledger in status and resume."""
    import orchestrate_plan as orchestration
    import session

    tasks = (session.load(session.tasks_path(root), {}) or {}).get("tasks", {})
    rows = []
    for phase, task in tasks.items():
        if task.get("status") == "done" or not task.get("phase") or phase.startswith(handoff.LEDGER_PREFIX):
            continue                                    # the hand-off's own phases are shown as the chain, not as a run
        path = orchestration.plan_file_default(root, phase)
        if not path.is_file():
            continue
        try:
            plan = orchestration.load_plan(path)
            if plan.get("project") != str(root) or plan.get("phase") != phase:
                raise orchestration.PlanError("plan identity does not match the project ledger")
            state = orchestration.status(orchestration.live(plan))
            if not state["complete"]:
                rows.append(dict(state, plan_file=str(path)))
        except (orchestration.PlanError, OSError, ValueError, KeyError) as err:
            rows.append(dict(phase=phase, action=f"inspect project ledger and plan ({err})", plan_file=str(path)))
    return rows


def print_orchestration(rows):
    for row in rows:
        print(f"orchestration {row['phase']}: {row['action']}")
        if row.get("inspect"):
            for run in row["inspect"]:
                print(f"  {run['id']}: {run['reason']}")


def requirements_of(doc):
    """The director's active requirements (intent.py ledger), so a resumed session starts from the director's word."""
    if not doc:
        return []
    import intent
    items = [intent.normalise(x) for x in intent.ledger(dict(doc))["items"]]
    return [{"id": i["id"], "strength": i["strength"], "kind": i["kind"], "text": i["text"]}
            for i in items if i["status"] == "active"]


def dashboard(root):
    root = Path(root).resolve()
    if not is_production(root):
        return {"production": None, "root": str(root),
                "next": f"start a film here: splice.py start --project {root}  (or say \"start a new film\")"}
    res, blockers = resources_of(root), blockers_of(root)
    try:
        import backend_plan
        backend = backend_plan.read_choice(root)
    except Exception as e:                                   # noqa: BLE001 - a bad file is a blocker, not a crash
        backend = None
        blockers.append(f"editing/backend.json: {e}")
    try:
        doc = load_brief(root)
    except BriefUnreadable as e:
        doc = None
        blockers.insert(0, f"brief unreadable: {e}; fix it or move it aside (start keeps a copy and never overwrites it)")
    chain = handoff.snapshot(root, doc) if (doc and handoff.active(root)) else None
    phases = phase_state(root, doc)
    pending = next((p for p in phases if not p[2]), None)
    last_done = max((i for i, p in enumerate(phases) if p[2]), default=-1)
    gaps = [p for p in phases[:last_done] if not p[2]]
    if chain:                                       # a production handed to `splice.py run`: its chain is the picture
        phases, pending, gaps = [], None, []
    if res["blocks"]:
        blockers.append(f"storage is {res['tier']}: {res['advice']}")
    leases = leases_of(root)
    lease_blockers, lease_notes, lease_next = lease_advice(leases, root)
    blockers += lease_blockers
    if blockers:
        nxt = blockers[0]
    elif doc is None:
        nxt = f"begin the brief: splice.py start --project {root}"
    elif next_question(doc):
        nxt = f"answer the next brief question: splice.py start --project {root}"
    elif chain:
        nxt = handoff.next_action(chain, root)
    elif pending:
        nxt = (f"confirm {pending[1].lower()} (no evidence yet, although later work exists): " if pending in gaps
               else "") + pending[4]
    else:
        nxt = "every phase has its evidence: approve and archive (splice.py archive explains how)"
    if lease_next and not blockers:
        nxt = lease_next
    tasks_running = []
    try:
        import session
        tasks_running = [t["id"] for t in ((session.load(session.tasks_path(root), {}) or {}).get("tasks", {})
                                           .values()) if isinstance(t, dict) and t.get("status") == "running"]
    except Exception:                                        # noqa: BLE001
        pass
    orchestration = orchestration_of(root)
    if not blockers and not lease_next and not chain:
        ready_inline = next((row for row in orchestration if row.get("productive_inline") or row.get("inline_fallback")), None)
        if ready_inline:
            nxt = ready_inline["action"]
    return {"production": root.name, "root": str(root), "mode": (doc or {}).get("mode"),
            "lifecycle": lifecycle_of(root), "stage": current_stage(root),
            "phases": ([{k: row[k] for k in ("key", "label", "done", "evidence", "note", "awaiting")}
                        for row in chain["phases"]] if chain else
                       [{"key": k, "label": lb, "done": bool(d), "evidence": d, "note": n}
                        for k, lb, d, n, _ in phases]),
            "handoff": ({"route": chain["ctx"].route, "backend": chain["ctx"].backend, "mode": chain["ctx"].mode,
                         "interrupted": chain["interrupted"], "versions": len(chain["ctx"].state.get("versions", [])),
                         "style": chain["ctx"].state.get("style"), "mode_held": chain["ctx"].mode_held} if chain else None),
            "to_confirm": [p[1] for p in gaps],
            "tasks_running": tasks_running, "orchestration": orchestration, "exports": exports_of(root),
            "decisions": decisions_of(doc, chain), "requirements": requirements_of(doc),
            "resources": res, "retention": retention_of(root),
            "leases": leases, "lease_notes": lease_notes, "blockers": blockers, "backend": backend, "next": nxt}


def print_handoff(h):
    if not h:
        return
    print(f"hand-off: {h['mode']} mode, {h['route'] or 'no editor chosen yet'}"
          + (f" ({h['backend']})" if h.get("backend") else "") + (f", {h['versions']} version(s) built" if h["versions"] else "")
          + (f", look: {h['style']['id']} ({h['style']['source']})" if h.get("style") else ""))
    if h.get("mode_held"):
        print(f"note: the brief now says {h['mode_held']}, but this production ran under {h['mode']} and keeps its approval "
              f"points until the director records the lower mode: `splice.py approve brief --by NAME --basis \"their words\"`")
    for i in h.get("interrupted", []):
        print(f"interrupted: {i['id']} ({i['state']}" + (f"; {i['why']}" if i.get("why") else "") + ")")


def print_requirements(reqs):
    if reqs:
        hard = [r for r in reqs if r["strength"] == "hard"]
        print(f"director's requirements: {len(hard)} hard, {len(reqs) - len(hard)} preference(s) (intent.py list)")
        for r in hard:
            print(f"  - {r['id']} [{r['kind']}] {r['text']}")


def cmd_status(a):
    d = dashboard(root_of(a))
    if a.json:
        print(json.dumps(d, indent=1))
        return 0
    welcome()
    if not d["production"]:
        print(f"No production in {d['root']}.\nNext: {d['next']}")
        return 0
    print(f"{d['production']} - {d['lifecycle']}" + (f", {d['mode']} mode" if d["mode"] else "")
          + (f", stage {d['stage']}" if d["stage"] else ""))
    done = [p["label"] for p in d["phases"] if p["done"]]
    print("done: " + (", ".join(done) or "nothing yet"))
    if d["tasks_running"]:
        print("in progress: " + ", ".join(d["tasks_running"]))
    print_orchestration(d.get("orchestration", []))
    print_handoff(d.get("handoff"))
    print("review exports: " + (", ".join(d["exports"]) or "none yet"))
    print("open decisions: " + ("; ".join(d["decisions"]) or "none"))
    print_requirements(d.get("requirements", []))
    r = d["resources"]
    if d.get("backend"):
        b = d["backend"]
        print(f"backend: {b['backend']} (selected {b.get('selected_at', '?')}: {b.get('reason', '')})")
    print(f"resources: {r.get('free_gb', '?')} GB free ({r['tier']})" + (f" — {r['advice']}" if r.get("override") else ""))
    ret = d.get("retention") or {}
    if ret.get("available") and ret["candidates"]:
        print(f"retention: {ret['candidates']} superseded edition(s), {ret['bytes'] / 1e9:.1f} GB, beyond the latest "
              f"validated version and one rollback per format (dry run: {ret['command']}; applied with the director's "
              "approval)")
    elif ret.get("blockers") and ret.get("files_last") and all("no Premiere project" in b for b in ret["blockers"]):
        print("retention: the storage engine requires verified project references; see the file checkpoint below")
    elif ret.get("blockers"):
        print("retention: kept everything (" + "; ".join(ret["blockers"][:2]) + ")")
    elif ret.get("available"):
        print("retention: no superseded edition beyond the latest validated version and one rollback per format")
    elif ret.get("note"):
        print(f"retention: {ret['note']}")
    fl = ret.get("files_last")
    if fl:
        print(f"file retention (last checkpoint: {fl.get('trigger')} v{fl.get('version', '?')}, {fl.get('at')}, "
              f"{fl.get('mode')}): {fl.get('candidates', 0)} candidate(s), {fl.get('held', 0)} held"
              + (f"; kept everything: {fl['refused']}" if fl.get("refused")
                 else f"; kept everything: {fl['blockers'][0]}" if fl.get("blockers") and not fl.get("held") else "")
              + ("; restore with retention.py restore" if fl.get("held") else "")
              + (f"; independent dependencies verified ({fl['dependency_proof'].get('protected', 0)} protected path key(s))"
                 if (fl.get("dependency_proof") or {}).get("ok") else ""))
    for n in d.get("lease_notes", []):
        print(f"note: {n}")
    nat = ret.get("native")
    if nat:
        print(f"native sequences ({nat['mode']}, {nat['at']}): {nat['planned_removals']} planned, {nat['removed']} removed, "
              f"{nat['kept']} kept" + (f", {len(nat['ambiguous'])} ambiguous kept" if nat.get("ambiguous") else "")
              + (f"; exit {nat['exit']}: {nat['error']}" if nat.get("exit") else "")
              + (f"; to apply: {nat['next']}" if nat.get("next") else ""))
        files = nat.get("files") or {}
        if files.get("candidates") or files.get("held") or files.get("refused") or files.get("skipped"):
            print(f"  files at that checkpoint: {files.get('held', 0)} held of {files.get('candidates', 0)} candidate(s)"
                  + (f"; {files['refused']}" if files.get("refused") else "") + (f"; {files['skipped']}" if files.get("skipped") else "")
                  + ("; restore with retention.py restore" if files.get("held") else ""))
    if nat and nat.get("blocked"):
        print(f"BLOCKED: {nat['blocked']}")
    for b in d["blockers"]:
        print(f"BLOCKED: {b}")
    print(f"Next: {d['next']}")
    return 0


def cmd_resume(a):
    d = dashboard(root_of(a))
    if a.json:
        print(json.dumps({"skip": [p for p in d.get("phases", []) if p["done"]], "next": d["next"],
                          "storage": d.get("resources"),
                          "requirements": d.get("requirements", []),
                          "production": d["production"], "orchestration": d.get("orchestration", [])}, indent=1))
        return 0
    if not d["production"]:
        print(f"Nothing to resume in {d['root']}.\nNext: {d['next']}")
        return 0
    print(f"Resuming {d['production']}" + (f" ({d['mode']} mode)" if d["mode"] else "") + ".")
    done = [p for p in d["phases"] if p["done"]]
    if done:
        print("Already done, not repeated:")
        for p in done:
            print(f"  - {p['label']} ({p['evidence']})")
    waiting = [p for p in d["phases"] if p.get("evidence") and not p["done"] and p.get("awaiting")]
    if waiting:
        print("Done and waiting for the director (not repeated):")
        for p in waiting:
            print(f"  - {p['label']} ({p['evidence']}): approve {', '.join(a['label'] for a in p['awaiting'])}")
    if d["to_confirm"]:
        print("To confirm (no evidence yet, although later work exists; not assumed done):")
        for g in d["to_confirm"]:
            print(f"  - {g}")
    print_orchestration(d.get("orchestration", []))
    print_handoff(d.get("handoff"))
    print_requirements(d.get("requirements", []))
    for p in d["phases"]:
        if p["note"]:
            print(f"  note: {p['note']}")
    for n in d.get("lease_notes", []):
        print(f"note: {n}")
    if (d.get("resources") or {}).get("override"):
        print(f"storage: {d['resources']['advice']}")
    for b in d["blockers"]:
        print(f"BLOCKED: {b}")
    print(f"Next: {d['next']}")
    return 0



# ---------------------------------------------------------------- hand-off: run, approve, revise

def cmd_run(a):
    """Advance the production through the chain (handoff.py) until an approval, a person's step, a blocker or the end."""
    root = root_of(a)
    if load_or_refuse(root) is None:
        raise SystemExit(f"no brief in {root}/editing: `splice.py start --project {root}` begins one; the brief drives the chain")
    rep = handoff.run(root, a, dry_run=a.dry_run, max_phases=a.max_phases)
    if a.json:
        print(json.dumps(rep, indent=1))
        return 0 if rep["stopped"] not in ("blocked",) else 1
    for st in rep["steps"]:
        print(f"{st['phase']}: {st['did']}" + (f" [{st['evidence']}]" if st.get("evidence") else "")
              + (" (resumed from the ledger)" if st.get("resumed") else ""))
    if rep.get("message"):
        print(f"{'BLOCKED' if rep['stopped'] == 'blocked' else 'stopped'}: {rep['message']}")
    print(f"Next: {rep['next']}")
    return 1 if rep["stopped"] == "blocked" else 0


def cmd_approve(a):
    root = root_of(a)
    if load_or_refuse(root) is None:
        raise SystemExit(f"no brief in {root}/editing yet")
    rec = handoff.record_approval(root, a.point, a.by, a.basis, confirm=a.confirm)
    print(f"recorded: {rec['label']} approved by {rec['by']} on {rec['at']} (covers {rec['subject']}); "
          "a record of the director's word, not proof of who said it. It lapses if that artifact changes.")
    print(f"Next: splice.py run --project {root}")
    return 0


def cmd_revise(a):
    root = root_of(a)
    if load_or_refuse(root) is None:
        raise SystemExit(f"no brief in {root}/editing yet")
    e = handoff.revise(root, a.none, a.note, a.by, a.basis, a.kind)
    print(f"recorded round {e['round']} on v{e['version']:02d}: "
          + ("the director wants nothing more changed" if e["outcome"] == "none-requested"
             else f"changes requested ({e['note']})"))
    print("Next: " + (f"splice.py run --project {root}" if e["outcome"] == "none-requested" else
                      f"apply the notes to editing/production.json (the requirements ledger holds them), then splice.py run --project {root}"))
    return 0


# ---------------------------------------------------------------- main

def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "recover":
        import session
        return session.main(args)
    if args and args[0] == "housekeeping":
        import housekeeping
        return housekeeping.main(args[1:])
    argv = args
    ap = argparse.ArgumentParser(description="SPLICE87 commands (see references/studio-experience.md)")
    sub = ap.add_subparsers(dest="verb")
    import session_checkpoint
    session_checkpoint.add_parser(sub.add_parser("checkpoint"))
    h = sub.add_parser("help")
    h.add_argument("verb", nargs="?")
    d = sub.add_parser("doctor")
    d.add_argument("--json", action="store_true")
    d.add_argument("--deep", action="store_true", help="also start the browser for the web backend probe")
    s = sub.add_parser("start")
    s.add_argument("words", nargs="*", help="what to make, in the director's words (optional)")
    s.add_argument("--mode", choices=MODES)
    for name in ("answer", "skip"):
        p = sub.add_parser(name)
        p.add_argument("key")
        if name == "answer":
            p.add_argument("value", nargs="+", help="the answer; put -- before an answer that starts with '-'")
        else:
            p.add_argument("--force", action="store_true", help="replace the director's own answer with the default")
    r = sub.add_parser("run")
    r.add_argument("--backend", help="the editor to record for this production: premiere-native, kdenlive-mlt, or fablecut")
    r.add_argument("--style", help="a style id from the style library (creative_styles.py list) instead of the proposal")
    r.add_argument("--archive-to", help="a local folder, outside the production, for the final-products archive")
    r.add_argument("--dry-run", action="store_true", help="say what runs next and write nothing")
    r.add_argument("--max-phases", type=int, help="run at most this many phases")
    r.add_argument("--conform-spec", help="independent_build.py --conform-spec FILE: confirmed shots, intentional cross-shot "
                                          "excerpts and between-pictures choices for the source conform (kept for the plan check and the build)")
    ap_ = sub.add_parser("approve")
    ap_.add_argument("point", help="one of: " + ", ".join(handoff.POINT_IDS))
    ap_.add_argument("--by", required=True, help="who approved (the director)")
    ap_.add_argument("--basis", required=True, help="the director's words")
    ap_.add_argument("--confirm", metavar="FINGERPRINT",
                     help="the fingerprint printed at the stop: refuse if the artifact is no longer the one the director saw")
    rv = sub.add_parser("revise")
    rv.add_argument("--none", action="store_true", help="the director wants nothing more changed in the current cut")
    rv.add_argument("--note", help="what the director wants changed (recorded in the requirements ledger)")
    rv.add_argument("--kind", default="other", help="the note's kind in the requirements ledger (intent.py kinds)")
    rv.add_argument("--by", required=True)
    rv.add_argument("--basis", required=True)
    b = sub.add_parser("brief")
    b.add_argument("action", choices=["show"])
    for name in ("status", "resume", "inspire", "update"):
        sub.add_parser(name)
    for name, (_, _, route) in VERBS.items():
        if route is not None:
            sub.add_parser(name).add_argument("rest", nargs=argparse.REMAINDER)
    for verb, p in sub.choices.items():
        if verb == "checkpoint":
            continue
        p.add_argument("--project", help="production folder (default: the current folder)")
        if not any(x.dest == "json" for x in p._actions):
            p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.verb == "checkpoint":
        return session_checkpoint.command(a)
    if not a.verb:
        return cmd_help(argparse.Namespace(verb=None))
    if VERBS.get(a.verb, (0, 0, None))[2] is not None:
        return cmd_fallback(a)
    return {"help": cmd_help, "doctor": cmd_doctor, "start": cmd_start, "answer": cmd_answer,
            "skip": lambda x: cmd_answer(x, skip=True), "brief": cmd_brief, "status": cmd_status,
            "resume": cmd_resume, "inspire": cmd_inspire, "update": cmd_update, "run": cmd_run, "approve": cmd_approve,
            "revise": cmd_revise}[a.verb](a)


handoff.bind(sys.modules[__name__])

if __name__ == "__main__":
    sys.exit(main())
