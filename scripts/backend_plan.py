#!/usr/bin/env python3
"""Backend discovery and planning (SPLICE87). Standard library only; launches nothing.

Discovery, `plan` and `select` execute no program at all: they use shutil.which and path checks. Versions are run
only on request (`discover --versions`, `splice.py doctor --deep`), cached per resolved path, and never through the
macOS /usr/bin Command Line Tools shims (running one can open the installer).

  backend_plan.py discover [--json] [--versions]             which backends are installed (paths; --versions runs `--version`)
  backend_plan.py plan --production EDIT.json [--prefer ID] [--change-backend REASON] [--project ROOT]
                       [--assume ID,ID] [--min-validation STATUS] [--json]
  backend_plan.py select ID [--project ROOT] [--production EDIT.json] [--change-backend REASON]
  backend_plan.py show [--project ROOT]                      the production's recorded backend

Capability negotiation, not a lowest common denominator: the primary backend (an editor or compositor) takes every
element it can realise itself; the rest go to the best available engine (kit-swift, web-render, ffmpeg-composite)
as an overlay the primary places; whatever nobody can do is refused with a reason. Capabilities come from
references/backends/*.json and an element is only offered at or above --min-validation (default `implemented`;
`researched` means nothing was ever run).

Only an editor (role `editor`) can be the primary or recorded backend. Engines (kit-swift, web-render), the
compositor (ffmpeg-composite) and the manual import target (resolve-import) only take the elements an editor hands off.
An element's own `backend` is honoured, or refused with a reason when that backend cannot do it. A status below
synthetic-tested resolves (ok stays true) with a warning.

Nothing here ever changes a production's recorded backend. `plan` is read-only; only `select` writes
<project>/editing/backend.json, and a different recorded backend needs --change-backend REASON.

Exit codes: 0 ok; 3 refused (conflicting or unusable backend); 4 plan has elements nobody can realise; 2 usage.
"""
import argparse
import datetime
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import fcntl
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
sys.path.insert(0, str(HERE))
import production_model as pm  # noqa: E402
from backends import (ROLES, ROUTES, STATUS, TECHNICAL_STATUS, StatusError, check_status,  # noqa: E402
                      normalize_capabilities, normalize_record, safety_problems, stamp, status_of, weakest,
                      LOWEST, SAFETY_PARTS)

MANIFESTS = SKILL / "references" / "backends"
SCHEMA = "splice87.backend/1"
CHOICE_SCHEMA = "splice87.backend-choice/1"
VALIDATION = TECHNICAL_STATUS
VRANK = {v: i for i, v in enumerate(VALIDATION)}
KINDS = ("editor", "compositor", "creative-engine", "exporter")
ROLE_OF_KIND = {"editor": "editor", "creative-engine": "engine", "compositor": "compositor", "exporter": "import"}
PRIMARY_ROLES = ("editor",)                     # only an editor can be the production's backend
ENGINE_ROLES = ("engine", "compositor")
WARN_BELOW = VRANK["synthetic-tested"]
METADATA_OPS = ("marker",)                      # not rendered: an unsupported marker is skipped, not refused
VERSION_TIMEOUT = 3

WHY = {   # plain words for doctor
    "premiere-native": "an editable Premiere timeline",
    "fablecut": "a free, editable timeline in your browser",
    "kdenlive-mlt": "a free editor project and a headless render (editing in its window is not reliable yet)",
    "web-render": "graphics drawn as web pages, such as kinetic type",
    "kit-swift": "the built-in titles, maps and photo collages",
    "ffmpeg-composite": "rendered transitions, previews and sound effects",
    "resolve-import": "a place to open a finished timeline by hand (SPLICE87 does not drive it)",
}


class PlanError(Exception):
    """A refusal with a reason: a conflicting, unknown or unusable backend."""


# ---------------------------------------------------------------- manifests
def load_manifests(folder=None):
    out = {}
    for p in sorted(Path(folder or MANIFESTS).glob("*.json")):
        m = json.loads(p.read_text(encoding="utf-8"))
        out[m["id"]] = m
    return out


def validate_manifest(m):
    """-> problems (empty when the manifest honours the contract)."""
    probs = []
    if m.get("schema") != SCHEMA:
        probs.append(f"schema must be {SCHEMA}")
    if m.get("kind") not in KINDS:
        probs.append(f"kind must be one of {', '.join(KINDS)}")
    if m.get("role") not in ROLES:
        probs.append(f"role must be one of {', '.join(ROLES)}")
    elif m.get("kind") in ROLE_OF_KIND and ROLE_OF_KIND[m["kind"]] != m["role"]:
        probs.append(f"role {m['role']} does not match kind {m['kind']} (expected {ROLE_OF_KIND[m['kind']]})")
    if "editable_workflow" in m and (m.get("role") != "editor" or not isinstance(m["editable_workflow"], bool)):
        probs.append("editable_workflow must be a boolean on an editor manifest")
    for k in ("id", "name", "summary"):
        if not isinstance(m.get(k), str) or not m[k]:
            probs.append(f"{k} must be a non-empty string")
    for k in ("evidence_basis", "dependencies", "native_editing", "rendering", "manual_interventions", "licence_notes"):
        if not isinstance(m.get(k), list):
            probs.append(f"{k} must be a list")
    for k in ("resources", "portability", "validation"):
        if not isinstance(m.get(k), dict):
            probs.append(f"{k} must be an object")
    ops = m.get("ops") or {}
    seen = set()
    for o in ops.get("supported", []):
        if o.get("op") in seen:
            probs.append(f"op {o.get('op')} listed twice")
        seen.add(o.get("op"))
        if o.get("editability") not in pm.EDITABILITY:
            probs.append(f"{o.get('op')}: editability must be one of {', '.join(pm.EDITABILITY)}")
        probs += _status_problems(o, f"{o.get('op')}")
        evidence = o.get("evidence")
        if not isinstance(evidence, list) or not evidence or not all(isinstance(item, str) and item for item in evidence):
            probs.append(f"{o.get('op')}: a status needs its evidence")
        if "route" in o and o["route"] not in ROUTES[:-1]:
            probs.append(f"{o.get('op')}: route must describe a supported execution method")
        if "approval" in o:
            approval = o["approval"]
            if not isinstance(approval, dict) or approval.get("status") != STATUS[-1] or not approval.get("evidence"):
                probs.append(f"{o.get('op')}: director-approved status requires its own evidence")
    for o in ops.get("unsupported", []):
        if not o.get("reason"):
            probs.append(f"unsupported {o.get('op')}: needs a reason")
        if o.get("op") in seen:
            probs.append(f"{o.get('op')} is both supported and unsupported")
        if o.get("route", "unavailable") != "unavailable":
            probs.append(f"{o.get('op')}: unsupported operations have an unavailable route")
        if "alternatives" in o and (not isinstance(o["alternatives"], list)
                                    or not all(isinstance(option, str) and option for option in o["alternatives"])):
            probs.append(f"{o.get('op')}: alternatives must be a list of non-empty strings")
    for d in m.get("dependencies", []):
        if not (d.get("name") and isinstance(d.get("detect"), dict) and "required" in d and d.get("licence")):
            probs.append(f"dependency {d.get('name')}: needs name, required, detect and licence")
        probs += _versions_problems(d)
    for sec in ("native_editing", "rendering"):
        for c in m.get(sec, []):
            probs += _status_problems(c, f"{sec} {c.get('capability')}")
    if (m.get("validation") or {}).get("overall") not in VRANK:
        probs.append("validation.overall must be one of the status words")
    if "status" in m and m["status"] != (m.get("validation") or {}).get("overall"):
        probs.append("status must equal validation.overall (one overall status per backend)")
    probs += safety_problems(m.get("safety"), m.get("role"), (m.get("validation") or {}).get("overall"))
    return probs


def _status_problems(record, where):
    """The capability record's status word: `status` or its older spelling `validation`, never two that disagree."""
    probs = []
    if "status" in record and "validation" in record and record["status"] != record["validation"]:
        probs.append(f"{where}: status and validation disagree (they are one field)")
    try:
        check_status(record.get("status", record.get("validation")), where)
    except StatusError as e:
        probs.append(f"{e}")
    return probs


def _st(record):
    """The status word of a capability record (explicit `status`, else the manifest's `validation`)."""
    return status_of(record)[0]


def _overall(m):
    return status_of(m)[0]


# ---------------------------------------------------------------- discovery
def _app_dirs(env):
    if env.get("SPLICE87_APP_DIRS"):
        return [d for d in env["SPLICE87_APP_DIRS"].split(os.pathsep) if d]
    return ["/Applications", str(Path(env.get("HOME") or "~").expanduser() / "Applications")]


_VERSION_CACHE = {}
SHIM_DIRS = ("/usr/bin/",)          # macOS Command Line Tools shims: running one can open the installer GUI


def _version(path, args, env):
    """First line of `path ARGS`, bounded, never through a shell, cached per resolved path. Only for command line
    binaries, and never a /usr/bin shim. Called only when versions were asked for."""
    real = os.path.realpath(str(path))
    key = (real, tuple(args))
    if key in _VERSION_CACHE:
        return _VERSION_CACHE[key]
    if any(str(path).startswith(d) or real.startswith(d) for d in SHIM_DIRS):
        return None
    _VERSION_CACHE[key] = ver = _run_version(path, args, env)
    return ver


def _run_version(path, args, env):
    try:
        r = subprocess.run([str(path), *args], capture_output=True, text=True, timeout=VERSION_TIMEOUT,
                           stdin=subprocess.DEVNULL, env={"PATH": env.get("PATH", ""), "HOME": env.get("HOME", ""),
                                                          "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return None
    lines = (r.stdout or r.stderr or "").strip().splitlines()
    return lines[0][:120] if lines else None


def detect(spec, env, versions=False):
    """-> {"found": bool, "path": str|None, "version": str|None}. Launches no application."""
    t, hit = spec.get("type"), None
    if t == "binary":
        for n in spec.get("names", []):
            hit = shutil.which(n, path=env.get("PATH", ""))
            if hit:
                break
        ver = _version(hit, spec["version_args"], env) if hit and versions and spec.get("version_args") else None
        return {"found": bool(hit), "path": hit, "version": ver}
    if t == "app":
        for d in _app_dirs(env):
            for g in spec.get("globs", []):
                for m in sorted(glob.glob(os.path.join(d, g))):
                    hit = m
                    break
                if hit:
                    break
            if hit:
                break
        ver = None
        if hit and spec.get("binary"):
            exe = Path(hit) / spec["binary"]                   # a bundled command line tool, not the GUI executable
            if exe.is_file() and os.access(exe, os.X_OK) and versions and spec.get("version_args"):
                ver = _version(exe, spec["version_args"], env)
        return {"found": bool(hit), "path": hit, "version": ver}
    if t == "env":
        val = env.get(spec["name"])
        if val and spec.get("contains") and not (Path(val) / spec["contains"]).exists():
            val = None
        return {"found": bool(val), "path": val or None, "version": None}
    if t == "path":
        base = SKILL if spec.get("relative_to") == "skill" else Path("/")
        for p in spec.get("paths", []):
            if (base / p).exists():
                return {"found": True, "path": str(base / p), "version": None}
        return {"found": False, "path": None, "version": None}
    if t == "any":
        for sub in spec.get("of", []):
            r = detect(sub, env, versions)
            if r["found"]:
                return r
        return {"found": False, "path": None, "version": None}
    return {"found": False, "path": None, "version": None}


def version_tuple(text):
    """The first dotted version number in `text` ("melt 7.43.0" -> (7, 43, 0)), None when there is none."""
    for word in (text or "").replace(",", " ").split():
        parts = word.strip("v()").split(".")
        if len(parts) >= 2 and all(p.isdigit() for p in parts):
            return tuple(int(p) for p in parts)
    return None


def version_findings(dep, version):
    """Warnings for a detected version against the dependency's `versions` record: older than `minimum`, or listed in
    `known_bad` (a version that breaks the generated project or its render). Nothing is said when the version is
    unknown (doctor without --deep runs no program)."""
    spec, found = dep.get("versions"), version_tuple(version)
    if not spec or found is None:
        return []
    label = spec.get("of", dep["name"])
    shown = ".".join(map(str, found))
    out = []
    minimum = version_tuple(spec.get("minimum"))
    if minimum and found < minimum:
        out.append(f"{dep['name']}: {label} {shown} is older than the minimum tested {spec['minimum']}")
    for bad in spec.get("known_bad", []):
        if any(version_tuple(v) == found for v in bad["versions"]):
            out.append(f"{dep['name']}: {label} {shown} is a known-bad version ({bad['scope']}): {bad['problem']}. "
                       f"{bad['advice']}")
    return out


def version_notes(dep, version):
    """Notes for a detected version: `caveats` are scoped limits of a working version (for example a GUI action to
    avoid), shown as a NOTE, never a warning."""
    spec, found = dep.get("versions"), version_tuple(version)
    if not spec or found is None:
        return []
    label = spec.get("of", dep["name"])
    return [f"{dep['name']}: {label} {'.'.join(map(str, found))}, {c['scope']}: {c['note']}"
            for c in spec.get("caveats", []) if any(version_tuple(v) == found for v in c["versions"])]


def _versions_problems(d):
    spec = d.get("versions")
    if spec is None:
        return []
    where = f"dependency {d.get('name')}: versions"
    if not isinstance(spec, dict):
        return [f"{where} must be an object"]
    probs = []
    if "minimum" in spec and version_tuple(spec["minimum"]) is None:
        probs.append(f"{where}.minimum must be a version number")
    if not all(version_tuple(v) for v in spec.get("tested", [])):
        probs.append(f"{where}.tested must list version numbers")
    for bad in spec.get("known_bad", []):
        if not (isinstance(bad, dict) and bad.get("versions") and all(version_tuple(v) for v in bad["versions"])
                and all(bad.get(k) for k in ("scope", "problem", "advice", "evidence"))):
            probs.append(f"{where}.known_bad entries need versions, scope, problem, advice and evidence")
    for cav in spec.get("caveats", []):
        if not (isinstance(cav, dict) and cav.get("versions") and all(version_tuple(v) for v in cav["versions"])
                and all(cav.get(k) for k in ("scope", "note", "evidence"))):
            probs.append(f"{where}.caveats entries need versions, scope, note and evidence")
    return probs


def discover(env=None, manifests=None, versions=False):
    """Installed state of every backend. Reads PATH, the application folders and the environment; runs no program
    unless versions=True (then only `--version` of a command line binary)."""
    env = dict(os.environ if env is None else env)
    out = {}
    for bid, m in (manifests or load_manifests()).items():
        deps, missing, warnings, notes = [], [], [], []
        for d in m["dependencies"]:
            r = detect(d["detect"], env, versions)
            found = version_findings(d, r["version"]) if r["found"] else []
            noted = version_notes(d, r["version"]) if r["found"] else []
            deps.append({"name": d["name"], "required": d["required"], **r, "note": d.get("note", ""),
                         "warnings": found, "notes": noted})
            warnings += found
            notes += noted
            if d["required"] and not r["found"]:
                missing.append(d["name"])
        required = [d for d in deps if d["required"]]
        if required:
            status = "available" if not missing else ("missing" if len(missing) == len(required) else "partial")
        else:
            status = "available" if any(d["found"] for d in deps) else "missing"
        out[bid] = {"id": bid, "name": m["name"], "kind": m["kind"], "status": status, "missing": missing,
                    "dependencies": deps, "warnings": warnings, "notes": notes, "overall_validation": _overall(m), "evidence_status": _overall(m)}
    return out


def available(disc, assume=()):
    return {b for b, r in disc.items() if r["status"] == "available"} | set(assume)


def strategy(disc):
    """-> {"ready": [...], "missing": [...], "recommended": str}: plain words for doctor."""
    ready = [b for b, r in disc.items() if r["status"] == "available"]
    miss = [{"id": b, "name": r["name"], "why": WHY.get(b, ""), "needs": r["missing"] or ["the application"]}
            for b, r in disc.items() if r["status"] != "available"]
    engines = [b for b in ("kit-swift", "web-render", "ffmpeg-composite") if b in ready]
    eng = (" Graphics, joins and sound effects come from " + ", ".join(engines) + ".") if engines else ""
    if "premiere-native" in ready:
        rec = "Build the editable timeline in Premiere (the proven path)." + eng
    elif "fablecut" in ready:
        rec = ("Build the timeline in FableCut: free, editable titles, shapes, mattes and audio, render-validated on the "
               "benchmark." + eng)
    elif "kdenlive-mlt" in ready:
        rec = ("Use Kdenlive as a render recipe: it renders a film headlessly; the project opens in Kdenlive, but "
               "saving it there drops camera sound." + eng)
    elif engines:
        rec = ("No editor is installed. SPLICE87 can still make finished graphics, joins and sound clips"
               f" ({', '.join(engines)}), but not an editable timeline.")
    else:
        rec = "Nothing to build with yet: install ffmpeg first (it also verifies exports)."
    warnings = [w for b, r in disc.items() if r["status"] == "available" for w in r.get("warnings", [])]
    notes = [n for b, r in disc.items() if r["status"] == "available" for n in r.get("notes", [])]
    return {"ready": ready, "missing": miss, "recommended": rec, "warnings": warnings, "notes": notes}


# ---------------------------------------------------------------- the production's own choice
def choice_path(root):
    return Path(root) / "editing" / "backend.json"


def read_choice(root):
    """The recorded choice, None when there is none; PlanError when the file is unreadable."""
    p = choice_path(root)
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise PlanError(f"{p} is not readable JSON ({e}); fix it or move it aside, it is never overwritten silently")
    if not (isinstance(doc, dict) and isinstance(doc.get("backend"), str)):
        raise PlanError(f"{p} has no backend field; fix it or move it aside")
    if "renderers" in doc and not (isinstance(doc["renderers"], list) and all(isinstance(r, str) for r in doc["renderers"])):
        raise PlanError(f"{p} has a renderers field that is not a list of backend ids; fix it or move it aside")
    try:        # a record from before the status vocabulary loads at the lowest status; an unknown word is refused
        doc = normalize_record(doc, str(p))
        doc["history"] = [normalize_record(h, f"{p} history") for h in doc.get("history", [])]
    except StatusError as e:
        raise PlanError(f"{e}; fix it or move it aside, it is never overwritten silently")
    return doc


IMPLIED_BACKEND = "premiere-native"

# The documented hybrid workflow edits in FableCut and renders the master with Kdenlive/MLT from the original media.
# The recorded backend stays the editor; the renderers it lists may build the same production as a renderer (never as
# a second editable project). A record may list its own `renderers`; one that does not gets this table's default.
DEFAULT_RENDERERS = {"fablecut": ["kdenlive-mlt"]}


def is_renderer(backend):
    """A backend that some editor lists as its renderer: building it with --render is a render of someone else's
    editor project, and says nothing about which editor the production uses."""
    return any(backend in listed for listed in DEFAULT_RENDERERS.values())


def renderers_of(choice):
    declared = choice.get("renderers")
    return list(declared) if isinstance(declared, list) else list(DEFAULT_RENDERERS.get(choice["backend"], []))


def admits(choice, backend, rendering=False):
    """Whether `backend` may build the production `choice` belongs to: its own backend always; one of its renderers
    only when it is rendering. Anything else is a migration and needs --change-backend."""
    return backend == choice["backend"] or (rendering and backend in renderers_of(choice))


def refusal(choice, backend, rendering=False):
    """The reason `backend` may not build this production, or None."""
    if admits(choice, backend, rendering):
        return None
    held = choice["backend"]
    why = (f"this production already has {held} work" if choice.get("implied") else f"this production records {held}")
    if backend in renderers_of(choice):
        return (f"{why} as its editor; {backend} may only render it (pass --render): a second editable project "
                "would be a migration")
    return (f"{why}; changing it is a decision (`backend_plan.py select ID --change-backend \"reason\"`), "
            "not a build option")


def implied_choice(root):
    """A production with Premiere work but no `editing/backend.json` already belongs to Premiere: a project file or
    a native build journal is evidence enough that moving it to another backend would be a migration. Returns a
    choice-shaped dict (never written to disk) or None. A recorded choice always wins; see `effective_choice`."""
    root = Path(root)
    found = [str(p.relative_to(root)) for pattern in ("*.prproj", "editing/*.prproj", ".film-editor/builds/*.jsonl")
             for p in sorted(root.glob(pattern)) if p.is_file()]
    if not found:
        return None
    return stamp({"schema": CHOICE_SCHEMA, "backend": IMPLIED_BACKEND, "implied": True, "selected_at": None,
                  "reason": "implied by existing Premiere work: " + ", ".join(found[:3]), "evidence": found,
                  "history": []}, "researched", "legacy-default")


def effective_choice(root):
    """The recorded choice, else the one implied by existing Premiere work, else None."""
    return read_choice(root) or implied_choice(root)


def _now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _need_editor(bid, m):
    if m["role"] not in PRIMARY_ROLES:
        raise PlanError(f"{bid} is a {m['role']}, not an editor: it cannot be the primary or recorded backend; "
                        + ("it is a manual import target only" if m["role"] == "import"
                           else "it is used automatically for the elements an editor cannot do itself"))


def select(root, backend, disc, manifests, reason=None, change_reason=None, production=None):
    """Record `backend` as the production's. The only writer. Refuses a different recorded backend without a reason."""
    root = Path(root)
    if not root.is_dir():
        raise PlanError(f"{root} is not a folder")
    m = manifests.get(backend)
    if m is None:
        raise PlanError(f"unknown backend {backend!r} (known: {', '.join(manifests)})")
    _need_editor(backend, m)
    row = disc.get(backend)
    if not row or row["status"] != "available":
        raise PlanError(f"{backend} is not usable here: missing " + ", ".join((row or {}).get("missing") or ["it"]))
    p = choice_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.parent / ".backend.lock", "a") as lock:          # held across the whole read-check-write
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        cur = effective_choice(root)
        _AFTER_READ()                                             # test hook: a competing writer would run here
        hist = list(cur.get("history", [])) if cur else []
        if cur and cur["backend"] != backend:
            if not (change_reason or "").strip():
                since = ("implied by existing Premiere work" if cur.get("implied")
                         else f"since {cur.get('selected_at', '?')}")
                raise PlanError(f"this production already records {cur['backend']} ({since}): "
                                f"refusing to switch to {backend} without --change-backend \"reason\"")
            hist.append({"backend": cur["backend"], "selected_at": cur.get("selected_at"), "reason": cur.get("reason"),
                         "status": cur["status"], "status_basis": cur["status_basis"],
                         "replaced_at": _now(), "change_reason": change_reason})
        if cur and cur["backend"] == backend and not cur.get("implied"):
            return cur, False
        doc = {"schema": CHOICE_SCHEMA, "backend": backend, "selected_at": _now(),
               "reason": change_reason or reason or "selected", "production": production,
               "renderers": list(DEFAULT_RENDERERS.get(backend, [])), "history": hist}
        # the evidence the backend's own capability record supports when it was chosen; nothing here raises it
        stamp(doc, _overall(m), "manifest")
        _write_atomic(p, doc)
    return doc, True


def _AFTER_READ():
    pass


def _write_atomic(p, doc):
    """Temp file in the same folder, fsync, replace, mode 0644; the temp is removed on any error."""
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".backend-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            os.fchmod(f.fileno(), 0o644)
            json.dump(doc, f, indent=1)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        dfd = os.open(p.parent, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


# ---------------------------------------------------------------- planning
def _entry(m, op):
    for o in m["ops"]["supported"]:
        if o["op"] == op:
            return o
    return None


def _why_not(m, op):
    for o in m["ops"]["unsupported"]:
        if o["op"] == op:
            return o["reason"]
    return "does not declare it (untested)"


def _eligible(manifest, op, min_rank, floor_rank):
    """-> (entry or None, reason). An entry is eligible when validated enough and not less editable than recorded."""
    e = _entry(manifest, op)
    if not e:
        return None, _why_not(manifest, op)
    if VRANK[_st(e)] < min_rank:
        return None, f"only {_st(e)} (needs {VALIDATION[min_rank]}): {e.get('note') or e['evidence'][0]}"
    if floor_rank is not None and pm.EDITABILITY_RANK[e["editability"]] > floor_rank:
        return None, f"would reduce the recorded editability to {e['editability']}"
    return e, ""


def _best(cands):
    """Most editable, then best validated, then id."""
    return min(cands, key=lambda c: (pm.EDITABILITY_RANK[c[1]["editability"]], -VRANK[_st(c[1])], c[0]))


def _warn(e):
    return (f"only {_st(e)}: " + (e.get("note") or e["evidence"][0])) if VRANK[_st(e)] < WARN_BELOW else None


def resolve(rows, manifests, avail, primary, min_validation="implemented"):
    min_rank = VRANK[min_validation]
    engines = [b for b in sorted(avail) if manifests[b]["role"] in ENGINE_ROLES and b != primary]
    pm_m = manifests[primary]
    places = _entry(pm_m, "clip") is not None
    res, refused, skipped = [], [], []

    def done(base, backend, placed_by, e, note):
        res.append({**base, "backend": backend, "placed_by": placed_by, "editability": e["editability"],
                    "status": _st(e), "validation": _st(e),    # `validation`: deprecated alias of `status`, kept one release
                    "route": e.get("route"), "note": note, "warning": _warn(e)})

    for r in rows:
        floor = pm.EDITABILITY_RANK.get(r["editability"]) if r["editability"] else None
        base = {"id": r["id"], "scope": r["scope"], "op": r["op"]}
        want = r.get("backend")
        if want and want != primary and want not in engines:
            why = ("is not a known backend" if want not in manifests else
                   "is not available here" if want not in avail else
                   f"is a {manifests[want]['role']}, not an engine: only the primary editor ({primary}) or an engine can take an element")
            refused.append({**base, "reason": f"element asks for backend {want}, which {why}",
                            "tried": {want: why}})
            continue
        e, why = _eligible(pm_m, r["op"], min_rank, floor)
        if e and want in (None, primary):
            done(base, primary, None, e, e.get("note", ""))
            continue
        reasons = {primary: why}
        cands = []
        for b in ([want] if want and want != primary else engines):
            ee, w = _eligible(manifests[b], r["op"], min_rank, floor)
            if ee:
                cands.append((b, ee))
            else:
                reasons[b] = w
        if want == primary:
            refused.append({**base, "reason": f"element asks for backend {primary}, which cannot: {why}", "tried": reasons})
        elif cands and places:
            b, ee = _best(cands)
            note = ee.get("note", "") + ("; " if ee.get("note") else "") + (
                "keep the editable_source with the overlay" if ee["editability"] == "rendered-overlay" else "")
            done(base, b, primary, ee, note)
        elif cands:
            reasons[primary] += f"; {primary} cannot place the overlay an engine would render"
            refused.append({**base, "reason": reasons[primary], "tried": reasons})
        elif want:
            refused.append({**base, "reason": f"element asks for backend {want}, which cannot: {reasons[want]}",
                            "tried": reasons})
        elif r["op"] in METADATA_OPS:
            skipped.append({**base, "reason": f"{primary} has no native {r['op']}: dropped, not a picture or sound element"})
        else:
            refused.append({**base, "reason": f"{primary}: {why}", "tried": reasons})
    return res, refused, skipped


def _score(rows, manifests, avail, primary, min_validation):
    res, refused, _ = resolve(rows, manifests, avail, primary, min_validation)
    native = sum(1 for x in res if x["placed_by"] is None)
    return (-len(refused), native, -sum(pm.EDITABILITY_RANK[x["editability"]] for x in res),
            sum(VRANK[x["status"]] for x in res))


def production_safety(manifests, used):
    """What each backend a plan uses needs and offers for production safety, side by side. Negotiated, not reduced
    to a common denominator: every backend keeps its own lease, checkpoint, readback and retention, and the plan
    only lists the leases the whole run needs and the weakest part, so the director sees the real floor."""
    rows, leases = [], []
    for b in used:
        sf = manifests[b].get("safety")
        if not sf:                      # a manifest without the block is refused by validate_manifest; say so here too
            rows.append({"backend": b, "declared": False, "status": LOWEST})
            continue
        rows.append({"backend": b, "declared": True, "status": weakest(*[sf[part]["status"] for part in SAFETY_PARTS]),
                     "lease": {k: sf["lease"].get(k) for k in ("project", "application", "recovery", "status")},
                     "checkpoint": {"kind": sf["checkpoint"]["kind"], "resume": sf["checkpoint"].get("resume"),
                                    "status": sf["checkpoint"]["status"]},
                     "readback": {"mechanism": sf["readback"]["mechanism"], "status": sf["readback"]["status"]},
                     "retention": {"keeps": sf["retention"]["keeps"], "status": sf["retention"]["status"]}})
        for key in (["project"] if sf["lease"].get("project") else []) + (
                [sf["lease"]["application"]] if sf["lease"].get("application") else []):
            entry = next((x for x in leases if x["lease"] == key), None)
            if entry is None:
                entry = {"lease": key, "required_by": []}
                leases.append(entry)
            entry["required_by"].append(b)
    return {"backends": rows, "leases": leases, "weakest": weakest(*[r["status"] for r in rows]) if rows else None}


def plan(doc, disc, manifests, prefer=None, recorded=None, change_reason=None, assume=(), min_validation="implemented"):
    """Resolve every element of a production to a backend or a reason. Never changes the recorded backend."""
    if min_validation not in VRANK:
        raise PlanError(f"--min-validation must be one of {', '.join(VALIDATION)}")
    probs = pm.validate(doc)
    if probs:
        raise PlanError("the production is not valid: " + "; ".join(probs[:3]) + " (run production_model.py validate)")
    unknown = sorted(set(assume) - set(manifests))
    if unknown:
        raise PlanError(f"--assume names unknown backend(s) {', '.join(unknown)} (known: {', '.join(manifests)})")
    avail = available(disc, assume)
    rec = recorded["backend"] if recorded else None
    if prefer and rec and prefer != rec and not (change_reason or "").strip():
        raise PlanError(f"this production records {rec}: refusing to plan with {prefer} without "
                        f"--change-backend \"reason\" (plan never writes; select does)")
    rows = pm.all_ops(doc)
    if prefer or rec:
        primary, source = prefer or rec, ("--prefer" if prefer else "recorded in editing/backend.json")
        if recorded and recorded.get("implied") and not prefer:
            source = "implied by existing Premiere work (nothing recorded; `select` records it)"
        if prefer and rec and prefer != rec:
            source += f" (change from {rec}: {change_reason})"
        m = manifests.get(primary)
        if m is None:
            raise PlanError(f"unknown backend {primary!r} (known: {', '.join(manifests)})")
        _need_editor(primary, m)
        if primary not in avail:
            row = disc.get(primary) or {}
            raise PlanError(f"{primary} is not available here (missing: {', '.join(row.get('missing') or ['it'])}); "
                            "plan will not fall back to another backend on its own")
    else:
        editors = [b for b in sorted(avail) if manifests[b]["role"] in PRIMARY_ROLES]
        cands = [b for b in editors if manifests[b].get("editable_workflow", True)]
        if not cands:
            if editors:
                options = ", ".join(f"--prefer {backend}" for backend in editors)
                raise PlanError(f"no editor with a usable editable workflow is available. For a render, choose {options} explicitly")
            raise PlanError("no editor is available (run discover): engines and compositors only take the elements an "
                            "editor hands off, they are never the production's backend")
        primary = max(cands, key=lambda b: _score(rows, manifests, avail, b, min_validation))
        source = "auto (best coverage; nothing recorded)"
    res, refused, skipped = resolve(rows, manifests, avail, primary, min_validation)
    used = sorted({x["backend"] for x in res} | {primary})
    manual = [dict(backend=b, **mi) for b in used for mi in manifests[b]["manual_interventions"]]
    by_ed = {}
    for x in res:
        by_ed[x["editability"]] = by_ed.get(x["editability"], 0) + 1
    by_b = {}
    for x in res:
        by_b[x["backend"]] = by_b.get(x["backend"], 0) + 1
    wgroups = {}
    for x in res:
        if x.get("warning"):
            wgroups.setdefault((x["backend"], x["op"], x["warning"]), []).append(x["id"])
    warnings = [{"backend": b, "op": op, "count": len(ids), "ids": ids, "warning": w}
                for (b, op, w), ids in sorted(wgroups.items())]
    mode = "edit" if manifests[primary].get("editable_workflow", True) else "render"
    safety = production_safety(manifests, used)
    return {"production": doc.get("name"), "warnings": warnings, "safety": safety,
            "primary": {"backend": primary, "source": source, "mode": mode,
                        "status": _overall(manifests[primary]),
                        "validation": _overall(manifests[primary])},     # deprecated alias of `status`, one release
            "assumed": sorted(set(assume)), "min_validation": min_validation, "elements": res, "refused": refused,
            "skipped": skipped, "manual_interventions": manual,
            "summary": {"resolved": len(res), "refused": len(refused), "skipped": len(skipped),
                        "by_backend": by_b, "by_editability": by_ed},
            "ok": not refused}


# ---------------------------------------------------------------- command line
def default_project(production):
    p = Path(production).resolve().parent
    return p.parent if p.name == "editing" else p


def _print_plan(p):
    pr = p["primary"]
    print(f"primary backend: {pr['backend']} ({pr['source']}; {pr['mode']} mode; overall status {pr['status']})")
    if p["assumed"]:
        print("ASSUMED available (not installed): " + ", ".join(p["assumed"]))
    s = p["summary"]
    print(f"{s['resolved']} operation(s) resolved, {s['refused']} refused, {s['skipped']} skipped")
    print("by backend: " + ", ".join(f"{k} {v}" for k, v in sorted(s["by_backend"].items())))
    print("by editability: " + ", ".join(f"{k} {v}" for k, v in sorted(s["by_editability"].items())))
    groups = {}
    for r in p["refused"]:
        groups.setdefault((r["op"], r["reason"]), []).append(f"{r['id']}" + (f"@{r['scope']}" if r["scope"] != "default" else ""))
    for (op, why), ids in sorted(groups.items()):
        print(f"REFUSED {op} x{len(ids)} ({', '.join(ids[:4])}{'...' if len(ids) > 4 else ''}): {why}")
    for w in p.get("warnings", []):
        print(f"WARNING {w['backend']} {w['op']} x{w['count']} ({', '.join(map(str, w['ids'][:4]))}"
              f"{'...' if w['count'] > 4 else ''}): {w['warning']}")
    for r in p["skipped"][:1]:
        print(f"skipped {r['op']} x{len(p['skipped'])}: {r['reason']}")
    for m in p["manual_interventions"]:
        print(f"manual ({m['backend']}): {m['op']} by {m['who']}")
    sf = p.get("safety")
    if sf and sf["backends"]:
        print("leases: " + (", ".join(f"{x['lease']} ({', '.join(x['required_by'])})" for x in sf["leases"]) or "none")
              + f"; weakest production-safety status {sf['weakest']}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="SPLICE87 backend discovery and planning (references/backends.md)")
    sub = ap.add_subparsers(dest="verb", required=True)
    d = sub.add_parser("discover")
    d.add_argument("--json", action="store_true")
    d.add_argument("--versions", action="store_true", help="also run `--version` of command line tools (never a /usr/bin shim)")
    p = sub.add_parser("plan")
    p.add_argument("--production", required=True)
    p.add_argument("--prefer")
    p.add_argument("--change-backend", metavar="REASON")
    p.add_argument("--project")
    p.add_argument("--assume", default="", help="comma list of backend ids to treat as installed (what-if)")
    p.add_argument("--min-validation", default="implemented")
    p.add_argument("--json", action="store_true")
    s = sub.add_parser("select")
    s.add_argument("backend")
    s.add_argument("--project")
    s.add_argument("--production")
    s.add_argument("--reason")
    s.add_argument("--change-backend", metavar="REASON")
    sh = sub.add_parser("show")
    sh.add_argument("--project")
    a = ap.parse_args(argv)
    try:
        manifests = load_manifests()
        if a.verb == "discover":
            disc = discover(versions=a.versions)
            if a.json:
                print(json.dumps({"backends": disc, "strategy": strategy(disc)}, indent=1))
                return 0
            for b, r in disc.items():
                found = [x for x in r["dependencies"] if x["found"]]
                print(f"{b}: {r['status']}" + (f" (missing: {', '.join(r['missing'])})" if r["missing"] else ""))
                for x in found:
                    print(f"    {x['name']}: {x['path']}" + (f"  [{x['version']}]" if x["version"] else ""))
                    for w in x.get("warnings", []):
                        print(f"    WARNING: {w}")
                    for n in x.get("notes", []):
                        print(f"    NOTE: {n}")
            print("recommended: " + strategy(disc)["recommended"])
            return 0
        if a.verb == "show":
            root = Path(a.project or os.getcwd()).resolve()
            c = read_choice(root)
            print(json.dumps(c, indent=1) if c else f"no backend recorded in {choice_path(root)}")
            return 0
        if a.verb == "plan":
            doc = pm.read_json(a.production)
            root = Path(a.project).resolve() if a.project else default_project(a.production)
            result = plan(doc, discover(), manifests, a.prefer, effective_choice(root), a.change_backend,
                          [x for x in a.assume.split(",") if x], a.min_validation)
            if a.json:
                print(json.dumps(result, indent=1))
            else:
                _print_plan(result)
            return 0 if result["ok"] else 4
        root = Path(a.project or os.getcwd()).resolve()
        doc, wrote = select(root, a.backend, discover(), manifests, a.reason, a.change_backend,
                            Path(a.production).name if a.production else None)
        print((f"recorded {doc['backend']} in {choice_path(root)}" if wrote
              else f"{doc['backend']} is already recorded; nothing changed"))
        return 0
    except (PlanError, pm.ProductionError) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
