#!/usr/bin/env python3
"""SPLICE87 storage guard: disk tiers, estimates, asset classification and safe housekeeping.

Standard library plus ffprobe/ffmpeg. Harness-neutral (Claude Code, Codex). No daemon:
it runs only when called, as part of normal SPLICE87 steps (session start, before
imports and renders, after export + QA, at handoff). See references/storage.md.

  storage.py preflight --project ROOT [--production ROOT ...] [--minutes M] [--json]   mandatory at production start
  storage.py gate     --job export|render|package|import|extract|download|scratch --target PATH [--need-gb N] [--override]
  storage.py watch    --project ROOT [--need-gb N]   between steps of a long job: the production's root still usable
  storage.py inventory --project ROOT [--project ROOT ...] [--min-mb N] [--json]
  storage.py duplicates --project ROOT [--project ROOT ...] [--vault] [--min-mb N] [--json]
  storage.py hygiene  [--older-than-days N] [--remove --yes]   stale browser code-sign clones, agent scratch folders
  storage.py archive-dirs --dest VAULT_FOLDER DIR [DIR ...] --yes   stale agent scratch to the vault, verified
  storage.py relocate-plan  --project ROOT [--project ROOT ...] [--out FILE]   vault-first placement (storage_relocate.py)
  storage.py relocate-apply --plan FILE --yes [--limit N]
  storage.py status   --project ROOT [--need-gb N]
  storage.py authorise-override --project ROOT --basis "the owner's words" [--by NAME] [--ledger-id R42]
                      [--scope internal-reserve] [--expires YYYY-MM-DD]     record the owner's storage authorisation
  storage.py revoke-override --project ROOT --reason "..." [--by NAME]     the owner lifted it (kept in history)
  storage.py show-override   --project ROOT [--json]                      the record, free space and the OS floor
  storage.py estimate --project ROOT --minutes M --res 1920x1080|1080x1920 [--prores [hq|422|4444]] [--copies N]
  storage.py audit    --project ROOT [--extra PATH ...] [--json]
  storage.py verify-export MASTER EXPORT
  storage.py plan     --project ROOT [--extra PATH ...] [--out FILE] [--json] [--no-decode] [--older-than-days N]
  storage.py apply    --plan FILE --yes

Safety rules (enforced, not advisory):
- Nothing is deleted without a saved plan file; `apply` re-checks every entry
  (still exists, not a symlink, same size, still inside an allowed root, still
  unreferenced by every .prproj, not in a protected class) before removing it.
- Never deletes: source folders (footage/photography/music), anything referenced
  by a .prproj, .prproj files and Premiere auto-saves, anything in exports/,
  anything outside the project and its registered temp roots, anything modified
  in the last 60 minutes (may be in use), harness task transcripts.
- Symlinks are never followed or deleted.

Policy: FILM_EDITOR_STORAGE_POLICY, else FILM_EDITOR_HOME/storage-policy.json, else the defaults in DEFAULT_POLICY.
A policy that names "host_policy" (the workstation's storage-policy.json) takes its free-space floor from there: one
number, one place; the tiers below are raised to it, never lowered
(tiers healthy >= 80 GB, warning < 60, restricted < 40, critical < 25 GB free on the internal volume; disk-intensive
jobs are refused at restricted and critical unless --override is given). Free space is read with statvfs (what the
filesystem can allocate), never summed with du.

Owner-authorised override (references/storage.md, "Owner-authorised storage override"): when the owner explicitly
authorises a production to continue below the internal reserve, `authorise-override` writes
<production>/.film-editor/storage-override.json (cross-referenced to a hard `other` requirement in the production's
ledger, editing/brief.json). From then on `gate`, `gate_or_exit`, `watch`, `preflight` and every tool built on them
apply it automatically to any job whose target, project or $SPLICE87_PRODUCTION lies in that production and report
OVERRIDE (authorised by ...), never BLOCKED. The OS floor (`os_floor_gb`, default 30 GB internal) is never
overridable: any override is refused below it, or when the job's estimated need exceeds free space minus the floor.
Productions without a record behave exactly as before.

Exit codes: 0 ok, 2 refused (tier, gate, vault identity, plan/apply), 1 usage/internal error.
"""
import argparse
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from splice_home import data_home  # noqa: E402

GB = 1024 ** 3
DEFAULT_POLICY = {
    "tiers_gb": {"healthy": 80, "warning": 60, "restricted": 40, "critical": 25},   # free GB on the internal volume
    "refuse_at": ["restricted", "critical"],          # tiers at which disk-intensive jobs are refused
    "external_min_free_gb": 25,                       # an external target must keep this much after the job
    "estimate_multipliers": {"intermediates": 1.0, "graphics": 0.5, "exports": 0.3},   # x source media bytes
    "production_roots": [],                           # folders whose subfolders are productions (duplicates, hygiene)
    "protected_productions": [],                      # production folder names relocation never touches
    "vault_destinations": {},                         # production folder name -> vault-relative destination
    "vault_default_destination": "Productions/{production}",
    "relocate": {
        "min_mb": 20, "recent_minutes": 15,
        "select": ["exports/", "editing/experiments/", ".film-editor/experiments/", ".film-editor/renders/",
                   ".film-editor/art/", "editing/handoff/approved/", "proxies/", "transcodes/"],
        # originals (sources, Takeout ZIPs and their byte-identical media) never move unless the director adds
        # their folder to `select` AND to `originals_allowed`; see references/storage.md
        "originals_allowed": [],
        "never": ["/.film-editor/staging/", "/Adobe Premiere Pro Auto-Save/", "/Adobe Premiere Pro Video Previews/",
                  "/Adobe Premiere Pro Audio Previews/"],
    },
    "paths": {"media_cache": None, "scratch": None, "staging": None},   # where policy wants them (prefixes)
    "intermediate_max_age_days": 14,
    "hygiene_age_days": 1,
    "job_scratch_root": None,                         # scratch.py job folders; None: $TMPDIR/splice87-jobs
    "per_device_io_jobs": 1,                          # adopted I/O-intensive jobs sharing one filesystem device
    "os_floor_gb": 30,                                # internal free space no override ever goes below (OS safeguard)
}
DISK_JOBS = {"export", "render", "package", "import", "extract", "download", "scratch"}   # scratch: scratch.py job dirs
IN_USE_SECONDS = 3600
QA_CACHE_BUDGET_GB = 0.2  # keep at most ~200 MB of frames/sheets per project
SUPERSEDED_KEEP = 2       # keep at most this many superseded exports per film (newest)
CLASSES = ["permanent-source", "project-dependency", "final-deliverable", "creative-version",
           "recoverable-intermediate", "temporary-render", "cache", "failed-artifact"]
PROTECTED = {"permanent-source", "project-dependency", "final-deliverable", "creative-version"}
MEDIA_EXT = {".mp4", ".mov", ".m4v", ".mxf", ".wav", ".aif", ".aiff", ".mp3", ".m4a", ".png", ".jpg",
             ".jpeg", ".tif", ".tiff", ".heic", ".exr", ".dpx", ".gif", ".webm", ".mkv"}
SOURCE_DIR_RE = re.compile(r"^\d+\s*-\s*(footage|photo|photograph|photography|music|audio|source)", re.I)
CACHE_PARTS = {"frames", "sheet", "sheets", "contact", "contacts", "proof", "__pycache__", "tmp", "temp", "thumbs"}


# ---------------------------------------------------------------- disk + tiers
def home_dir():
    return data_home()


def policy_path():
    env = os.environ.get("FILM_EDITOR_STORAGE_POLICY")
    return Path(env).expanduser() if env else home_dir() / "storage-policy.json"


def apply_host_policy(pol):
    """One numeric source for the internal free-space floor. When the policy names a workstation policy file
    (`"host_policy": "~/.nomad87/storage-policy.json"`), its `permanent_minimum_free_gib` (else
    `thresholds_gib.critical`) is the least free space at which disk-intensive jobs are still admitted: the
    refusing tier can be raised by it, never lowered. Its maintenance and warning levels raise `healthy` and
    `warning` the same way. A named host policy that cannot be read is an error, never silently ignored: the floor
    it carries is the director's minimum. Records where the numbers came from in pol["host_floor"]."""
    ref = pol.get("host_policy")
    if not ref:
        return pol
    f = Path(os.path.expanduser(str(ref)))
    try:
        host = json.loads(f.read_text())
    except (OSError, ValueError) as e:
        raise SystemExit(f"storage policy names host policy {f}, which cannot be read: {e}")
    th = host.get("thresholds_gib") or {}
    floor = host.get("permanent_minimum_free_gib", th.get("critical"))
    if not isinstance(floor, (int, float)) or floor < 0:
        raise SystemExit(f"host policy {f} has no usable permanent_minimum_free_gib or thresholds_gib.critical")
    t = pol["tiers_gb"]
    refusing = [k for k in ("restricted", "critical") if k in pol["refuse_at"]] or ["restricted"]
    top = refusing[0] if "restricted" in refusing else refusing[-1]
    t[top] = max(t[top], floor)
    if top == "critical":
        t["restricted"] = max(t["restricted"], t["critical"])
    for key, host_key in (("warning", "warning"), ("healthy", "maintenance")):
        if isinstance(th.get(host_key), (int, float)):
            t[key] = max(t[key], th[host_key])
    t["warning"] = max(t["warning"], t["restricted"])
    t["healthy"] = max(t["healthy"], t["warning"])
    pol["host_floor"] = {"gib": floor, "source": str(f), "refusing_tier": top}
    return pol


def load_policy(path=None):
    """The storage policy: DEFAULT_POLICY with the policy file's keys merged one level deep. An unreadable policy
    file is an error, never silently the defaults."""
    pol = json.loads(json.dumps(DEFAULT_POLICY))
    f = Path(path) if path else policy_path()
    if f.is_file():
        try:
            user = json.loads(f.read_text())
        except ValueError as e:
            raise SystemExit(f"storage policy {f} is not valid JSON: {e}")
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(pol.get(k), dict):
                pol[k].update(v)
            else:
                pol[k] = v
    apply_host_policy(pol)
    t = pol["tiers_gb"]
    if not (t["healthy"] >= t["warning"] >= t["restricted"] >= t["critical"] >= 0):
        raise SystemExit(f"storage policy tiers must satisfy healthy >= warning >= restricted >= critical >= 0: {t}")
    import production_roots as PR      # configured production storage roots (storage-roots.json) are production roots too
    try:
        extra = PR.active_paths()
    except PR.RootsError as e:
        raise SystemExit(str(e))
    known = {os.path.abspath(os.path.expanduser(x)) for x in pol["production_roots"]}
    pol["production_roots"] = list(pol["production_roots"]) + [x for x in extra if x not in known]
    return pol


def disk(path):
    """Free space as the filesystem reports it (statvfs: blocks available to this user x fragment size). This is
    what a write can allocate; summing file sizes with du is not (clones and shared extents)."""
    st = os.statvfs(path)
    total, free = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
    return {"total_gb": total / GB, "free_gb": free / GB, "used_gb": (total - st.f_bfree * st.f_frsize) / GB,
            "device": os.stat(path).st_dev}


def tiers(total_gb=None, policy=None):
    return dict((policy or load_policy())["tiers_gb"])


def tier_of(free_gb, t):
    if free_gb < t["critical"]:
        return "critical"
    if free_gb < t["restricted"]:
        return "restricted"
    if free_gb < t["warning"]:
        return "warning"
    if free_gb < t["healthy"]:
        return "ok"
    return "healthy"


def internal_volume():
    """The internal (system) volume: the one holding the user's home folder."""
    return Path.home()


def is_internal(path, internal=None):
    p = Path(path)
    while not p.exists():
        p = p.parent
    return os.stat(p).st_dev == os.stat(internal or internal_volume()).st_dev


class StorageRefused(Exception):
    pass


# ---------------------------------------------------------------- owner-authorised override (per production)
OVERRIDE_FILE = "storage-override.json"
OVERRIDE_SCOPES = ("internal-reserve",)     # what an owner's authorisation lifts: the internal reserve, nothing else
PRODUCTION_ENV = "SPLICE87_PRODUCTION"      # the production a worker acts for (heavy_queue sets it for its jobs)
DEFAULT_OS_FLOOR_GB = 30.0
_POSITIVE = re.compile(r"\b(authori[sz]e[sd]?|authori[sz]ation|override|overrid(e|ing)|continu(e|ing)|proceed|go ahead|"
                       r"carry on|keep going|resume|allow(ed)?|approve[sd]?|permission|you (may|can)|ok to|okay to|"
                       r"fine to|sigue|continúa|continua|adelante|autorizo|autoriza)\b", re.I)
_STORAGE = re.compile(r"\b(reserve|storage|disk|disc|space|free|gib|gb|ssd|internal|almacenamiento|espacio|disco|"
                      r"reserva)\b", re.I)
_NEGATED = re.compile(r"\b(do not|don't|dont|never|not|no)\s+(\w+\s+){0,2}(authori[sz]e|override|continue|proceed|"
                      r"go ahead|resume|allow)\b|\bno\s+(continúes|sigas)\b", re.I)


def os_floor_gb(pol=None):
    """The internal free space below which nothing is ever overridden (the operating system needs it)."""
    try:
        return max(0.0, float((pol or {}).get("os_floor_gb", DEFAULT_OS_FLOOR_GB)))
    except (TypeError, ValueError):
        return DEFAULT_OS_FLOOR_GB


def recognise_authorisation(text):
    """Does TEXT read as the owner's explicit authorisation to continue below the storage reserve? Returns
    {'explicit': bool, 'why': str}. It needs an authorising word and a storage word, and no negation of the
    authorisation ("do not continue"). A heuristic for recording, never a substitute for the owner's words."""
    t = " ".join(str(text or "").split())
    if len(t) < 8:
        return {"explicit": False, "why": "no words quoted"}
    if _NEGATED.search(t):
        return {"explicit": False, "why": f"the words negate the authorisation ({_NEGATED.search(t).group(0)!r})"}
    pos, sto = _POSITIVE.search(t), _STORAGE.search(t)
    if not pos:
        return {"explicit": False, "why": "no authorising word (authorise, override, continue, proceed, go ahead ...)"}
    if not sto:
        return {"explicit": False, "why": "the words do not mention storage (reserve, disk, space, GiB ...)"}
    return {"explicit": True, "why": f"authorises ({pos.group(0)!r}) and names storage ({sto.group(0)!r})"}


def production_of(path):
    """The production folder holding PATH: the nearest existing ancestor with a real `.film-editor` folder (never
    the home folder, whose ~/.film-editor is the data home). None outside every production."""
    if not path:
        return None
    try:
        p = Path(path).expanduser().absolute()
    except (OSError, RuntimeError):
        return None
    home = Path.home()
    for cand in [p, *p.parents]:
        if cand == home or cand == cand.parent:
            continue
        meta = cand / ".film-editor"
        try:
            if meta.is_dir() and not meta.is_symlink():
                return cand
        except OSError:
            continue
    return None


def override_path(root):
    return Path(root) / ".film-editor" / OVERRIDE_FILE


def _expiry(value):
    """ISO date (valid through the end of that day, local time) or ISO datetime -> aware datetime."""
    if value in (None, ""):
        return None
    s = str(value).strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            d = dt.date.fromisoformat(s)
            return dt.datetime.combine(d, dt.time(23, 59, 59)).astimezone()
        x = dt.datetime.fromisoformat(s)
        return x if x.tzinfo else x.astimezone()
    except ValueError:
        raise ValueError(f"expiry {value!r} is not an ISO date (YYYY-MM-DD) or datetime")


def read_override(root, now=None):
    """The production's override record with its state: active | revoked | expired | invalid | absent."""
    root = Path(root)
    f = override_path(root)
    if not f.is_file():
        return {"state": "absent", "path": str(f)}
    try:
        rec = json.loads(f.read_text())
        if not isinstance(rec, dict):
            raise ValueError("not an object")
    except (OSError, ValueError) as e:
        return {"state": "invalid", "path": str(f), "why": f"unreadable ({e})"}
    out = dict(rec, path=str(f))
    problems = []
    if rec.get("kind") != "storage-override":
        problems.append("kind is not storage-override")
    if rec.get("scope") not in OVERRIDE_SCOPES:
        problems.append(f"scope {rec.get('scope')!r} is not one of {', '.join(OVERRIDE_SCOPES)}")
    if not str(rec.get("authorised_by") or "").strip() or not str(rec.get("basis") or "").strip():
        problems.append("authorised_by and basis (the owner's words) are required")
    try:
        same = os.path.realpath(str(rec.get("production") or "")) == os.path.realpath(root)
    except (OSError, ValueError):
        same = False
    if not same:
        problems.append(f"recorded for {rec.get('production')!r}, not this production (a copied record is not valid)")
    if problems:
        out.update(state="invalid", why="; ".join(problems))
        return out
    if rec.get("status") == "revoked":
        out["state"] = "revoked"
        return out
    try:
        exp = _expiry(rec.get("expires"))
    except ValueError as e:
        out.update(state="invalid", why=str(e))
        return out
    if exp and (now or dt.datetime.now().astimezone()) > exp:
        out.update(state="expired", why=f"expired {rec.get('expires')}")
        return out
    out["state"] = "active" if rec.get("status", "active") == "active" else "invalid"
    if out["state"] == "invalid":
        out["why"] = f"status {rec.get('status')!r}"
    elif rec.get("ledger_id"):
        item = _ledger_item(root, rec["ledger_id"])
        if item is False:
            out.update(state="withdrawn", why=f"its ledger entry {rec['ledger_id']} is no longer in the ledger")
        elif item is not None and str(item.get("status") or "active").lower() != "active":
            out.update(state="withdrawn", why=f"its ledger entry {rec['ledger_id']} is {item.get('status')}")
    return out


def _ledger_item(root, item_id):
    """The production ledger's entry ITEM_ID; False when the readable ledger no longer has it; None when the brief
    cannot be read (an unreadable brief never silently ends the owner's authorisation)."""
    try:
        doc = json.loads((Path(root) / "editing" / "brief.json").read_text())
        items = (doc.get("requirements") or {}).get("items") if isinstance(doc, dict) else None
        items = items if isinstance(items, list) else (doc.get("requirements") if isinstance(doc.get("requirements"), list) else [])
        return next((i for i in items if isinstance(i, dict) and i.get("id") == item_id), False)
    except (OSError, ValueError, AttributeError):
        return None


def override_label(rec):
    """'OVERRIDE (authorised by <owner>, 2026-12-16, ledger R42)'."""
    bits = [str(rec.get("authorised_by") or "the owner"), str(rec.get("at") or "")[:10]]
    if rec.get("ledger_id"):
        bits.append(f"ledger {rec['ledger_id']}")
    if rec.get("expires"):
        bits.append(f"until {rec['expires']}")
    return "OVERRIDE (authorised by " + ", ".join(b for b in bits if b) + ")"


def override_for(target=None, project=None, env=None):
    """The active owner override that applies to a job, or None. A target inside a production is ruled by that
    production alone (another production's record never leaks onto it); a target outside every production (job
    scratch, caches, a staging folder) takes the record of the job's project, else of $SPLICE87_PRODUCTION."""
    env = os.environ if env is None else env
    owner = production_of(target) if target else None
    if owner is None and project:        # the job names its production: that production alone decides
        owner = production_of(project) or Path(project)
    if owner is None and env.get(PRODUCTION_ENV):
        owner = production_of(env[PRODUCTION_ENV]) or Path(env[PRODUCTION_ENV])
    if owner is None:
        return None
    rec = read_override(owner)
    return rec if rec["state"] == "active" else None


def floor_problem(free_gb, need_gb, floor_gb):
    """Why the OS floor refuses (never overridable), or None."""
    if free_gb < floor_gb:
        return (f"the internal volume has {free_gb:.1f} GiB free, below the OS floor ({floor_gb:g} GiB): the operating "
                "system needs it")
    if need_gb and need_gb > free_gb - floor_gb:
        return (f"the job needs {need_gb:.1f} GiB but only {max(0.0, free_gb - floor_gb):.1f} GiB is free above the OS "
                f"floor ({free_gb:.1f} GiB free, floor {floor_gb:g} GiB)")
    return None


def override_state(root, pol=None, internal_free_gb=None):
    """For status lines: {'active', 'record', 'label', 'internal_free_gb', 'floor_gb', 'above_floor'}."""
    pol = pol or load_policy()
    rec = read_override(root) if root else {"state": "absent"}
    free = internal_free_gb if internal_free_gb is not None else disk(internal_volume())["free_gb"]
    floor = os_floor_gb(pol)
    return {"active": rec["state"] == "active", "state": rec["state"], "record": rec,
            "label": override_label(rec) if rec["state"] == "active" else None,
            "internal_free_gb": round(free, 1), "floor_gb": floor, "above_floor": free >= floor}


def gate(target, job, need_gb=0.0, override=False, policy=None, internal=None, quiet=False, project=None):
    """Refuse a disk-intensive job (export, render, package, import, extract, download) that would write to a
    volume in a refused tier, or leave it below critical. Returns the measurement; raises StorageRefused.
    `override` (the director's explicit word) lets the job run and says so. An active owner record for the job's
    production (override_for: the target's production, else `project`, else $SPLICE87_PRODUCTION) lifts the
    internal reserve the same way, without a flag. No override ever goes below the OS floor (os_floor_gb)."""
    if job not in DISK_JOBS:
        raise ValueError(f"unknown job {job!r}; one of {sorted(DISK_JOBS)}")
    pol = policy or load_policy()
    import production_roots as PR      # a configured root whose drive is gone is never replaced by the internal disk
    configured = PR.configured()
    w = PR.watch(target, configured) if configured else {"root": None}
    if w["root"] is not None and not w["root"]["available"]:
        raise StorageRefused(f"storage: REFUSED — {job} to {target}: its production root {w['root']['name']} is "
                             f"unavailable ({'; '.join(w['root']['problems'])}). Reconnect the drive; never write "
                             "to a stand-in folder (not overridable)")
    p = Path(target).expanduser()
    while not p.exists():
        p = p.parent
    d = disk(p)
    internal_target = is_internal(p, internal)
    t = pol["tiers_gb"]
    tier = tier_of(d["free_gb"], t) if internal_target else "external"
    after = d["free_gb"] - (need_gb or 0)
    why, reserve = None, False
    if internal_target and tier in pol["refuse_at"]:
        why, reserve = (f"the internal volume is {tier.upper()} ({d['free_gb']:.1f} GB free; {tier} < "
                        f"{t[tier]} GB): no {job} until space is recovered"), True
    elif internal_target and need_gb and after < t["critical"]:
        why, reserve = (f"{job} needs {need_gb:.1f} GB and would leave {after:.1f} GB, below critical "
                        f"({t['critical']} GB)"), True
    elif w["root"] is not None and need_gb and after < w["root"]["min_free_gib"]:
        why = (f"{job} needs {need_gb:.1f} GB on {p} and would leave {after:.1f} GB, below the production root's "
               f"floor ({w['root']['min_free_gib']:g} GiB)")
    elif not internal_target and need_gb and after < pol["external_min_free_gb"]:
        why = (f"{job} needs {need_gb:.1f} GB on {p} and would leave {after:.1f} GB, below the external minimum "
               f"({pol['external_min_free_gb']} GB)")
    root_floor = w["root"]["min_free_gib"] if w["root"] is not None else 0
    floor = max(root_floor, t["critical"] if internal_target else pol["external_min_free_gb"])
    os_floor = os_floor_gb(pol)
    record = override_for(p, project) if (why and reserve and not override) else None
    res = {"floor_gib": floor, "job": job, "target": str(p), "device": d["device"], "internal": internal_target, "tier": tier, "free_gb": round(d["free_gb"], 1),
           "need_gb": need_gb or 0, "refused": bool(why), "why": why, "override": bool(why and (override or record)),
           "os_floor_gib": os_floor, "authorised_by": None, "override_record": None}
    if why and not (override or record):
        raise StorageRefused(f"storage: REFUSED — {why}. Recover space (`storage.py relocate-plan`, `plan`, "
                             "`hygiene`), or, when the owner explicitly authorises this production to continue below "
                             "the reserve, record it once with `storage.py authorise-override` (or pass "
                             "--storage-override for this one job).")
    if why and internal_target:              # the OS floor: never overridable, by a flag or by the owner's record
        hard = floor_problem(d["free_gb"], need_gb or 0, os_floor)
        if hard:
            raise StorageRefused(f"storage: REFUSED — {hard}. Not overridable, even with the owner's authorisation: "
                                 "recover space (`storage.py relocate-plan`, `plan`, `hygiene`).")
        res["floor_gib"] = max(root_floor, os_floor)      # what the shared ledger must still keep free
    if record and w["root"] is not None and need_gb and after < w["root"]["min_free_gib"]:
        raise StorageRefused(f"storage: REFUSED — {job} needs {need_gb:.1f} GB on {p} and would leave {after:.1f} GB, "
                             f"below the production root's floor ({w['root']['min_free_gib']:g} GiB); the owner's "
                             "override lifts only the internal reserve")
    if record:
        res.update(authorised_by=record.get("authorised_by"), override_record=record["path"],
                   label=override_label(record))
        if not quiet:
            print(f"storage: {override_label(record)} — {why}; running under the owner's authorisation for "
                  f"{Path(record['path']).parents[1].name}; OS floor {os_floor:g} GiB kept "
                  f"({d['free_gb']:.1f} GiB free)", file=sys.stderr)
    elif why and not quiet:
        print(f"storage: OVERRIDE — {why}; running because the override was given", file=sys.stderr)
    return res


VAULT_FIRST_JOBS = {"extract", "download"}        # never onto the internal SSD while a vault is registered


def vault_first(target, job, override=False, internal=None):
    """Takeout downloads and archive extraction go to the vault: with a Film Vault registered, an internal target
    is refused (override: the director's explicit word)."""
    if job not in VAULT_FIRST_JOBS or not (home_dir() / "vault.json").is_file() or not is_internal(target, internal):
        return None
    why = (f"{job} onto the internal volume while a Film Vault is registered: stage it on the vault instead "
           "(e.g. takeout_batch.py --vault-envelope), or pass --storage-override if the director says so")
    if not override:
        raise StorageRefused(f"storage: REFUSED — {why}")
    print(f"storage: OVERRIDE — {why}", file=sys.stderr)
    return why


def gate_or_exit(target, job, need_gb=0.0, override=False, project=None):
    """For entry points: the tier gate (and vault-first placement for extraction and downloads); a refusal is
    printed and exits 2. `project` names the production the job works for when the target lies outside it, so the
    owner's override record (if any) applies."""
    try:
        vault_first(target, job, override)
        return gate(target, job, need_gb, override, project=project)
    except StorageRefused as e:
        print(str(e), file=sys.stderr)
        sys.exit(2)


def add_override(parser):
    parser.add_argument("--storage-override", action="store_true",
                        help="run this one job although the storage gate refuses (only on the director's explicit "
                             "word; a standing owner authorisation is `storage.py authorise-override`); never below "
                             "the OS floor")


ACTIONS = {
    "healthy": "no action needed",
    "ok": "fine for normal work; run post-export housekeeping as usual",
    "warning": "keep renders lean (proxies, no duplicate full-resolution copies); plan relocation to the vault",
    "restricted": "disk-intensive jobs are refused; relocate to the vault (`relocate-plan`) and run `plan` now",
    "critical": "disk-intensive jobs are refused; relocate and clean up now, and tell the director",
}


def cmd_status(a):
    root = project_root(a.project)
    d = disk(root)
    t = tiers(d["total_gb"])
    tr = tier_of(d["free_gb"], t)
    print(f"volume      : {d['free_gb']:.1f} GB free of {d['total_gb']:.0f} GB ({100 * d['used_gb'] / d['total_gb']:.0f}% used)")
    print(f"tiers (GB)  : healthy ≥{t['healthy']} · warning <{t['warning']} · restricted <{t['restricted']} · critical <{t['critical']}")
    pol = load_policy()
    ov = override_state(root, pol)
    refused = tr in pol["refuse_at"]
    if refused and ov["active"] and ov["above_floor"]:
        print(f"storage tier: {tr.upper()} — {ov['label']}: the owner authorised this production below the reserve; "
              f"OS floor {ov['floor_gb']:g} GiB kept ({ov['internal_free_gb']:.1f} GiB free internally)")
        refused = False
    else:
        print(f"storage tier: {tr.upper()} — {ACTIONS[tr]}")
    rc = 2 if refused else 0
    if a.need_gb:
        after = d["free_gb"] - a.need_gb
        if ov["active"] and is_internal(root):
            hard = floor_problem(d["free_gb"], a.need_gb, ov["floor_gb"])
            ok = hard is None
            print(f"render gate : need {a.need_gb:.1f} GB → {after:.1f} GB left → "
                  + ("OK (owner override; OS floor kept)" if ok else f"REFUSE ({hard})"))
        else:
            ok = after >= t["critical"]
            print(f"render gate : need {a.need_gb:.1f} GB → {after:.1f} GB left → {'OK' if ok else 'REFUSE (would end below critical)'}")
        rc = max(rc, 0 if ok else 2)
    return rc


# ---------------------------------------------------------------- estimates
RATES_MBPS = {"h264": 20, "prores-422": 147, "prores-hq": 220, "prores-4444": 330}


def estimate_gb(minutes, res, codec="h264", copies=2):
    w, h = (int(x) for x in res.lower().split("x"))
    scale = (w * h) / (1920 * 1080)
    mbps = RATES_MBPS[codec] * scale + 0.32  # + 320 kb/s audio
    return minutes * 60 * mbps / 8 / 1024 * copies


def cmd_estimate(a):
    codec = "h264" if not a.prores else {"hq": "prores-hq", "422": "prores-422", "4444": "prores-4444"}[a.prores]
    need = estimate_gb(a.minutes, a.res, codec, a.copies)
    print(f"estimate    : {need:.2f} GB for {a.minutes:g} min {a.res} {codec} × {a.copies} cop{'y' if a.copies == 1 else 'ies'}")
    a.need_gb = need
    return cmd_status(a)


# ---------------------------------------------------------------- project model
def project_root(p):
    r = Path(p).expanduser().resolve()
    if not r.is_dir():
        sys.exit(f"error: project folder not found: {r}")
    return r


def config(root):
    c = {"temp_globs": [], "permanent_dirs": [], "extra_roots": []}
    f = root / ".film-editor" / "storage.json"
    if f.exists():
        try:
            c.update(json.loads(f.read_text()))
        except Exception:
            pass
    slug = re.split(r"[\s_-]+", root.name.strip())[0].lower()
    if slug:
        c["temp_globs"] = list(c["temp_globs"]) + [f"/private/tmp/{slug}-*", f"/tmp/{slug}-*"]
    return c


def temp_roots(root, extra):
    c = config(root)
    roots = set()
    for g in c["temp_globs"]:
        base, pat = os.path.split(g)
        if os.path.isdir(base):
            for n in os.listdir(base):
                if Path(n).match(pat):
                    p = Path(base, n)
                    if p.is_dir() and not p.is_symlink():
                        roots.add(p.resolve())
    for e in list(c["extra_roots"]) + list(extra or []):
        p = Path(e).expanduser()
        if p.is_dir() and not p.is_symlink():
            roots.add(p.resolve())
    return sorted(roots)


APPLEDOUBLE_MAGIC = b"\x00\x05\x16\x07"


def is_appledouble(path):
    """Is PATH the AppleDouble companion (`._<name>`) macOS writes beside a file on exFAT, FAT and network volumes?
    Both the name and the AppleDouble magic must match: anything else named `._*` is still a file of the production,
    and still blocks when it cannot be read."""
    path = Path(path)
    if not path.name.startswith("._"):
        return False
    try:
        with path.open("rb") as stream:
            return stream.read(4) == APPLEDOUBLE_MAGIC
    except OSError:
        return False


def prproj_files(root):
    """Every Premiere project under ROOT (symlinked folders are not followed). AppleDouble companions
    (`._<name>.prproj`, is_appledouble: name and magic) are not projects and are skipped; any other `._*.prproj`
    is still listed."""
    out = []
    for dp, dn, fn in os.walk(root, followlinks=False):
        dn[:] = [d for d in dn if not os.path.islink(os.path.join(dp, d))]
        for f in fn:
            if f.endswith(".prproj") and not is_appledouble(Path(dp, f)):
                out.append(Path(dp, f))
    return out


PATH_RE = re.compile(r"(/(?:Users|Volumes|private|tmp)/[^<>\"\r\n]+?\.[A-Za-z0-9]{2,5})(?=[<\"])")


def norm(p):
    return unicodedata.normalize("NFC", os.path.normpath(str(p)))


def prproj_refs(pj):
    """Absolute media paths one .prproj references (gzip or plain XML), entity-decoded, in file order."""
    try:
        raw = Path(pj).read_bytes()
        try:
            raw = gzip.decompress(raw)
        except OSError:
            pass
        text = raw.decode("utf-8", "replace")
    except OSError:
        return []
    out = []
    for m in PATH_RE.finditer(text):
        out.append(m.group(1).replace("&apos;", "'").replace("&quot;", '"').replace("&lt;", "<")
                   .replace("&gt;", ">").replace("&amp;", "&"))
    return list(dict.fromkeys(out))


def is_backup_project(pj, root):
    rel = os.path.relpath(pj, root).lower()
    return any(k in rel for k in ("auto-save", "autosave", "backup", "backups", "/old/", "superseded"))


def missing_references(root):
    """Per main .prproj: referenced media that is not on disk, kept apart from backups and auto-saves. Offline
    references can be deliberate (files cleaned on purpose), so this is a report, never an error. A relocated
    file whose vault is not mounted is reported as such."""
    main, backups = [], {"projects": 0, "missing": 0}
    for pj in prproj_files(root):
        refs = prproj_refs(pj)
        missing = [r for r in refs if not os.path.exists(r)]
        if is_backup_project(pj, root):
            backups["projects"] += 1
            backups["missing"] += len(missing)
            continue
        main.append({"prproj": os.path.relpath(pj, root), "references": len(refs), "missing": len(missing),
                     "relocated_unmounted": sum(1 for r in missing if os.path.islink(r)),
                     "examples": [os.path.basename(r) for r in missing[:5]]})
    return {"main": main, "backups_and_autosaves": backups}


def referenced_paths(root):
    refs = set()
    for pj in prproj_files(root):
        try:
            raw = pj.read_bytes()
            try:
                raw = gzip.decompress(raw)
            except OSError:
                pass
            text = raw.decode("utf-8", "replace")
        except Exception:
            continue
        for m in PATH_RE.finditer(text):
            p = (m.group(1).replace("&apos;", "'").replace("&quot;", '"').replace("&lt;", "<")
                 .replace("&gt;", ">").replace("&amp;", "&"))
            refs.add(norm(p))
            try:
                refs.add(norm(os.path.realpath(p)))
            except Exception:
                pass
    return refs


def classify(path, root, refs, in_temp_root):
    p = str(path)
    rel = os.path.relpath(p, root) if p.startswith(str(root) + os.sep) else None
    parts = [x.lower() for x in Path(rel).parts] if rel else [x.lower() for x in Path(p).parts]
    name = path.name.lower()
    if rel:
        top = Path(rel).parts[0]
        if SOURCE_DIR_RE.match(top) or top in config(root)["permanent_dirs"]:
            return "permanent-source"
    if norm(p) in refs:
        return "project-dependency"
    if name.endswith(".prproj") or "adobe premiere pro auto-save" in parts or "adobe premiere pro audio previews" in parts:
        return "project-dependency"
    if rel and parts[0] == "exports":
        return "final-deliverable"
    if "superseded" in parts:
        return "failed-artifact"
    if "_premiere_master" in name:
        return "recoverable-intermediate"
    if in_temp_root or any(x in CACHE_PARTS or x.endswith("-cache") or x.endswith("_cache") for x in parts[:-1]):
        return "cache"
    if rel and parts[0] == ".film-editor":
        if parts[1:2] == ["qa"] and path.suffix.lower() in {".jpg", ".jpeg", ".png"}:
            return "cache"
        return "creative-version" if path.suffix.lower() in {".json", ".md", ".txt", ".jsonl"} else "recoverable-intermediate"
    if path.suffix.lower() in {".mp4", ".mov"} and (name.startswith("reference") or "reference-" in name):
        return "temporary-render"
    if rel and parts[0] == "editing" and "production" in parts and path.suffix.lower() in MEDIA_EXT:
        return "recoverable-intermediate"  # unreferenced package media; rebuildable by its build script
    return "creative-version"


def walk_files(roots):
    seen = set()
    for r in roots:
        for dp, dn, fn in os.walk(r, followlinks=False):
            dn[:] = [d for d in dn if not os.path.islink(os.path.join(dp, d))]
            for f in fn:
                fp = Path(dp, f)
                try:
                    st = fp.lstat()
                except OSError:
                    continue
                if fp.is_symlink():
                    continue
                key = (st.st_dev, st.st_ino)
                yield fp, st, key in seen
                seen.add(key)


def build_inventory(root, extra):
    refs = referenced_paths(root)
    troots = temp_roots(root, extra)
    items = []
    for fp, st, dup in walk_files([root] + troots):
        in_tr = any(str(fp).startswith(str(t) + os.sep) for t in troots)
        items.append({"path": str(fp), "bytes": 0 if dup else st.st_blocks * 512, "mtime": st.st_mtime,
                      "size": st.st_size, "class": classify(fp, root, refs, in_tr), "temp_root": in_tr,
                      "hardlink_dup": dup})
    return items, refs, troots


def cmd_audit(a):
    root = project_root(a.project)
    items, refs, troots = build_inventory(root, a.extra)
    tot = {c: 0 for c in CLASSES}
    for i in items:
        tot[i["class"]] += i["bytes"]
    big = sorted(items, key=lambda i: -i["bytes"])[:15]
    if a.json:
        print(json.dumps({"project": str(root), "temp_roots": [str(t) for t in troots], "totals_gb": {k: v / GB for k, v in tot.items()},
                          "largest": big, "referenced_count": len(refs)}, indent=1))
        return 0
    print(f"project     : {root}")
    for t in troots:
        print(f"temp root   : {t}")
    print(f"prproj refs : {len(refs)} media paths referenced by .prproj files")
    for c in CLASSES:
        print(f"  {c:<26}{tot[c] / GB:8.2f} GB")
    print(f"  {'TOTAL':<26}{sum(tot.values()) / GB:8.2f} GB")
    print("largest items:")
    for i in big:
        print(f"  {i['bytes'] / GB:6.2f} GB  {i['class']:<24} {i['path']}")
    return 0


# ---------------------------------------------------------------- verification
def video_md5(path):
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0", "-c", "copy", "-f", "md5", "-"],
                       capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration:format=duration",
                        "-of", "json", str(path)], capture_output=True, text=True)
    if r.returncode:
        return None
    return json.loads(r.stdout)


def decodes(path):
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "null", "-"], capture_output=True, text=True)
    return r.returncode == 0 and not r.stderr.strip()


def verify_export(master, export, decode=True, md5_cache=None):
    md5_cache = md5_cache if md5_cache is not None else {}
    res = {"master": str(master), "export": str(export), "ok": False, "checks": {}}
    if not Path(export).is_file():
        res["checks"]["exists"] = False
        return res
    pe, pm = probe(export), probe(master)
    if not pe or not pm:
        res["checks"]["probe"] = False
        return res
    types = [s.get("codec_type") for s in pe.get("streams", [])]
    res["checks"]["has_video"] = "video" in types
    res["checks"]["has_audio"] = "audio" in types
    de, dm = float(pe["format"].get("duration", 0)), float(pm["format"].get("duration", 0))
    res["checks"]["duration_match"] = abs(de - dm) <= 0.1
    for p in (master, export):
        if str(p) not in md5_cache:
            md5_cache[str(p)] = video_md5(p)
    res["checks"]["video_identical"] = md5_cache[str(master)] is not None and md5_cache[str(master)] == md5_cache[str(export)]
    if decode and all(res["checks"].values()):
        res["checks"]["decodes"] = decodes(export)
    res["ok"] = all(res["checks"].values())
    return res


def cmd_verify(a):
    r = verify_export(a.master, a.export)
    print(json.dumps(r, indent=1))
    return 0 if r["ok"] else 2


# ---------------------------------------------------------------- plan + apply
def film_key(name):
    n = re.sub(r"\.(mp4|mov)$", "", name, flags=re.I)
    n = re.sub(r"\s+v\d+.*$|[ _-]+v\d+[a-z]?.*$", "", n, flags=re.I)
    return n.strip().lower()


def make_plan(root, extra, decode=True):
    items, refs, troots = build_inventory(root, extra)
    now = time.time()
    exports = [i for i in items if i["class"] == "final-deliverable" and i["path"].lower().endswith((".mp4", ".mov"))]
    newest_export = max((i["mtime"] for i in exports), default=0)
    superseded = [i for i in items if i["class"] == "failed-artifact" and i["path"].lower().endswith((".mp4", ".mov"))]
    entries, kept, unsafe = [], [], []
    md5c = {}

    def add(i, reason, extra_info=None):
        e = {"path": i["path"], "bytes": i["bytes"], "size": i["size"], "class": i["class"], "reason": reason,
             "referenced_by_prproj": False}
        if extra_info:
            e.update(extra_info)
        entries.append(e)

    for i in items:
        p = i["path"]
        if i["class"] in PROTECTED:
            continue
        if norm(p) in refs:
            unsafe.append({"path": p, "why": "referenced by a .prproj"})
            continue
        if now - i["mtime"] < IN_USE_SECONDS:
            kept.append({"path": p, "why": "modified in the last hour (may be in use)"})
            continue
        if "/tasks/" in p or p.endswith(".output") or p.endswith(".jsonl") and i["temp_root"]:
            kept.append({"path": p, "why": "harness task/transcript file"})
            continue
        if i["class"] == "recoverable-intermediate" and "_premiere_master" in Path(p).name.lower():
            cands = [e for e in exports + superseded]
            match = None
            for c in cands:
                pm, pc = probe(p), probe(c["path"])
                if not pm or not pc:
                    continue
                if abs(float(pm["format"].get("duration", 0)) - float(pc["format"].get("duration", 0))) > 0.1:
                    continue
                v = verify_export(p, c["path"], decode=decode, md5_cache=md5c)
                if v["ok"]:
                    match = v
                    break
            if match:
                add(i, f"pre-normalisation master; video stream identical to verified export {match['export']}",
                    {"verified_export": match["export"], "checks": match["checks"]})
            else:
                kept.append({"path": p, "why": "master with no verified matching export — keep"})
            continue
        if i["class"] == "failed-artifact":
            continue  # handled below with bounded retention
        if i["class"] == "temporary-render":
            if i["mtime"] < newest_export:
                add(i, "temporary references/preview render older than the newest final export")
            else:
                kept.append({"path": p, "why": "temporary render newer than the last export"})
            continue
        if i["class"] == "cache":
            if i["temp_root"]:
                add(i, "film-editor temp cache outside the project (reproducible)")
            continue  # in-project caches handled by budget below
    # failed artifacts: deletable when a newer final export of the same film exists; never more than SUPERSEDED_KEEP kept
    by_film = {}
    for s in superseded:
        by_film.setdefault(film_key(Path(s["path"]).name), []).append(s)
    for film, lst in by_film.items():
        succ = [e for e in exports if film_key(Path(e["path"]).name).startswith(film[:20])]
        lst.sort(key=lambda s: -s["mtime"])
        for n, s in enumerate(lst):
            if norm(s["path"]) in refs or now - s["mtime"] < IN_USE_SECONDS:
                continue
            if succ:
                add(s, f"failed/superseded export; newer final export exists ({Path(succ[0]['path']).name})")
            elif n >= SUPERSEDED_KEEP:
                add(s, f"superseded beyond the newest {SUPERSEDED_KEEP} for this film")
    # in-project caches above the QA budget: oldest first
    caches = sorted([i for i in items if i["class"] == "cache" and not i["temp_root"]
                     and now - i["mtime"] >= IN_USE_SECONDS and norm(i["path"]) not in refs],
                    key=lambda i: i["mtime"])
    total = sum(i["bytes"] for i in caches)
    budget = QA_CACHE_BUDGET_GB * GB
    for i in caches:
        if total <= budget:
            break
        add(i, f"in-project QA cache above the {int(QA_CACHE_BUDGET_GB * 1000)} MB budget (oldest first)")
        total -= i["bytes"]
    totals = {}
    for e in entries:
        totals[e["class"]] = totals.get(e["class"], 0) + e["bytes"]
    return {"format": 1, "created": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "project": str(root), "allowed_roots": [str(root)] + [str(t) for t in troots],
            "entries": entries, "totals_gb": {k: round(v / GB, 3) for k, v in totals.items()},
            "total_gb": round(sum(e["bytes"] for e in entries) / GB, 3),
            "kept": kept[:200], "kept_count": len(kept), "unsafe": unsafe, "disk": disk(root)}


def only_older(plan, days, now=None):
    """Keep only plan entries untouched for `days` (the periodic cleanup of reproducible intermediates)."""
    now = now or time.time()
    keep = []
    for e in plan["entries"]:
        try:
            age = (now - Path(e["path"]).stat().st_mtime) / 86400
        except OSError:
            continue
        if age >= days:
            keep.append(dict(e, age_days=round(age, 1)))
    totals = {}
    for e in keep:
        totals[e["class"]] = totals.get(e["class"], 0) + e["bytes"]
    return dict(plan, entries=keep, totals_gb={k: round(v / GB, 3) for k, v in totals.items()},
                total_gb=round(sum(e["bytes"] for e in keep) / GB, 3), older_than_days=days)


def cmd_relocate_plan(a):
    import storage_relocate as R
    return R.cmd_plan(a)


def cmd_relocate_apply(a):
    import storage_relocate as R
    return R.cmd_apply(a)


def cmd_plan(a):
    root = project_root(a.project)
    plan = make_plan(root, a.extra, decode=not a.no_decode)
    if a.older_than_days is not None:
        plan = only_older(plan, a.older_than_days)
    out = Path(a.out) if a.out else root / ".film-editor" / f"housekeeping-plan-{dt.date.today():%Y%m%d}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(plan, indent=1))
    if a.json:
        print(json.dumps(plan, indent=1))
        return 0
    print(f"plan        : {out}")
    for k, v in sorted(plan["totals_gb"].items()):
        print(f"  {k:<26}{v:8.2f} GB")
    print(f"  {'TOTAL':<26}{plan['total_gb']:8.2f} GB in {len(plan['entries'])} files")
    print(f"kept        : {plan['kept_count']} candidates kept (in use, unverified, harness files)")
    print(f"unsafe      : {len(plan['unsafe'])} skipped because referenced by a .prproj")
    print("apply with  : storage.py apply --plan " + str(out) + " --yes   (after the director approves the plan)")
    return 0


def cmd_apply(a):
    if not a.yes:
        sys.exit("refused: pass --yes after the plan has been reviewed")
    plan = json.loads(Path(a.plan).read_text())
    root = Path(plan["project"])
    allowed = [Path(r) for r in plan["allowed_roots"]]
    refs = referenced_paths(root)
    log = root / ".film-editor" / "housekeeping.jsonl"
    done, skipped, freed = 0, 0, 0
    for e in plan["entries"]:
        p = Path(e["path"])
        why = None
        if e["class"] in PROTECTED:
            why = "protected class"
        elif p.is_symlink() or not p.is_file():
            why = "missing or symlink"
        elif p.stat().st_size != e["size"]:
            why = "size changed since plan"
        elif not any(str(p.resolve()).startswith(str(r) + os.sep) for r in allowed):
            why = "outside allowed roots"
        elif norm(p) in refs:
            why = "now referenced by a .prproj"
        elif time.time() - p.stat().st_mtime < IN_USE_SECONDS:
            why = "modified in the last hour"
        elif SOURCE_DIR_RE.match(os.path.relpath(str(p), root).split(os.sep)[0]) or os.path.relpath(str(p), root).startswith("exports" + os.sep):
            why = "source or exports folder"
        rec = {"at": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "path": str(p), "bytes": e["bytes"],
               "class": e["class"], "reason": e["reason"]}
        if why:
            rec.update(action="skipped", why=why)
            skipped += 1
        else:
            p.unlink()
            rec["action"] = "deleted"
            done += 1
            freed += e["bytes"]
        with log.open("a") as fh:
            fh.write(json.dumps(rec) + "\n")
    print(f"deleted {done} files ({freed / GB:.2f} GB), skipped {skipped}; log: {log}")
    d = disk(root)
    print(f"now {d['free_gb']:.1f} GB free")
    return 0


# ---------------------------------------------------------------- production-start checks
def allocated(st):
    return st.st_blocks * 512


def source_bytes(root):
    """Allocated bytes of the production's source media (permanent-source folders), symlinks not followed."""
    total = 0
    for top in Path(root).iterdir() if Path(root).is_dir() else []:
        if top.is_dir() and not top.is_symlink() and (SOURCE_DIR_RE.match(top.name) or top.name in config(Path(root))["permanent_dirs"]):
            for fp, st, dup in walk_files([top]):
                if not dup and fp.suffix.lower() in MEDIA_EXT:
                    total += allocated(st)
    return total


def production_estimate(root, pol, minutes=None, res="1920x1080"):
    """Storage the production still needs: source media x the policy's multipliers (intermediates, graphics,
    exports), plus a delivery estimate when the film length is known. A planning number, not a measurement."""
    src = source_bytes(root) / GB
    m = pol["estimate_multipliers"]
    parts = {k: round(src * float(v), 2) for k, v in m.items()}
    if minutes:
        parts["exports"] = round(max(parts.get("exports", 0), estimate_gb(minutes, res, "h264", 2)), 2)
    return {"source_gb": round(src, 2), "parts_gb": parts, "total_gb": round(sum(parts.values()), 2)}


def vault_check(config_path=None, inspector=None, locator=None):
    """{'state': 'connected'|'not-registered'|'refused', ...}: the registered Film Vault must be mounted and its
    volume UUID and marker must match FILM_EDITOR_HOME/vault.json (vault.py's own identity check)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import vault as V
    cfg = Path(config_path) if config_path else home_dir() / "vault.json"
    if not cfg.is_file():
        return {"state": "not-registered", "config": str(cfg)}
    try:
        root, c = V.Vault(cfg, inspector=inspector, locator=locator).connected()
    except V.VaultError as e:
        msg = str(e).lower()
        swapped = any(k in msg for k in ("swapped", "identity", "marker", "reformatted", "device changed"))
        state = "disconnected" if ("disconnected" in msg or "not present" in msg) and not swapped else "refused"
        return {"state": state, "config": str(cfg), "why": str(e)}
    d = disk(root)
    out = {"state": "connected", "root": str(root), "volume_uuid": c.get("volume_uuid"),
           "free_gb": round(d["free_gb"], 1), "total_gb": round(d["total_gb"], 1)}
    if c.get("moved"):            # found by volume UUID under a new name: links and configs still name the old one
        m = c["moved"]
        out["moved"] = m
        out["why"] = (f"volume {c.get('volume_uuid')} is mounted at {m['to']}, but {cfg} names {m['from']} (renamed?). "
                      f"Using {m['root']}. Relocated links and configs still point at the old path: run "
                      f"`vault.py relink-mount --from \"{m['from']}\" --to \"{m['to']}\"` (dry run), then add --apply")
    return out


PREMIERE_PATH_TAGS = re.compile(r"<((?:[A-Za-z]*)(?:Capture|Preview|AutoSave|Scratch)[A-Za-z]*(?:Location|Path|Folder)\d*)>"
                                r"([^<]+)</\1>")
MEDIA_CACHE_DEFAULTS = ["Library/Application Support/Adobe/Common/Media Cache Files",
                        "Library/Application Support/Adobe/Common/Media Cache",
                        "Library/Caches/Adobe/Common/Media Cache Files"]


def prproj_text(pj):
    raw = Path(pj).read_bytes()
    try:
        raw = gzip.decompress(raw)
    except OSError:
        pass
    return raw.decode("utf-8", "replace")


def scratch_settings(root):
    """Scratch-disk and preview locations recorded in the project's .prproj files (read-only)."""
    out = []
    for pj in prproj_files(root):
        if "auto-save" in str(pj).lower():
            continue
        try:
            text = prproj_text(pj)
        except OSError:
            continue
        for tag, val in PREMIERE_PATH_TAGS.findall(text):
            out.append({"prproj": pj.name, "setting": tag, "value": val.strip()})
    return out


def dir_allocated(path, max_files=50000):
    """Allocated bytes of a folder, or None when it holds more than `max_files` files (too slow to sum here)."""
    total = 0
    for n, (_, st, dup) in enumerate(walk_files([path]) if Path(path).is_dir() else []):
        if n >= max_files:
            return None
        total += 0 if dup else allocated(st)
    return total


def paths_check(root, pol, home=None):
    """Are scratch, cache and staging where the policy wants them? Read-only: set_scratch_disks is denied, so
    this reports and instructs; the director changes Premiere's settings."""
    home = Path(home or Path.home())
    want = pol.get("paths") or {}
    findings = []
    for key in ("media_cache", "scratch", "staging"):
        if not want.get(key):
            findings.append({"path": key, "state": "not-configured",
                             "say": f"set paths.{key} in {policy_path()} (a folder on the vault or another external volume)"})
    caches = [home / c for c in MEDIA_CACHE_DEFAULTS if (home / c).is_dir()]
    for c in caches:
        size = dir_allocated(c)
        size = None if size is None else size / GB
        bad = bool(want.get("media_cache")) and not str(c).startswith(str(want["media_cache"]))
        findings.append({"path": "media_cache", "state": "internal-default" if bad or not want.get("media_cache") else "ok",
                         "location": str(c), "allocated_gb": None if size is None else round(size, 2),
                         "say": ("Premiere > Settings > Media Cache: move the cache to "
                                 f"{want['media_cache']} and turn on automatic deletion") if bad else None})
    for st in scratch_settings(root):
        v = st["value"]
        expected = want.get("scratch")
        same_as_project = v.lower().startswith("same as project") or v in ("0", "")
        bad = bool(expected) and (same_as_project or not v.startswith(str(expected)))
        findings.append({"path": "scratch", "setting": st["setting"], "value": v, "prproj": st["prproj"],
                         "state": "differs-from-policy" if bad else "ok",
                         "say": (f"Premiere > File > Project Settings > Scratch Disks: set {st['setting']} to {expected} "
                                 "(set_scratch_disks is denied to agents: the director changes it)") if bad else None})
    return findings


def productions(roots, production_roots=()):
    """Production folders: every given root, plus the subfolders of the policy's production_roots."""
    out = []
    expanded = [Path(x).expanduser() / n for x in production_roots if Path(x).expanduser().is_dir()
                for n in sorted(os.listdir(Path(x).expanduser())) if not n.startswith(".")]
    for r in list(roots) + expanded:
        r = Path(r).expanduser()
        if r.is_dir() and r not in out:
            out.append(r.resolve())
    return out


def find_duplicates(roots, min_bytes=100 * 1024 * 1024, vault_root=None, hasher=None):
    """Large duplicates: group regular files by size first, then by SHA-256 only within same-size groups. Hard
    links and APFS clones of one inode count once. Returns groups of >= 2 paths, largest waste first."""
    hasher = hasher or sha256_file
    by_size, seen = {}, set()
    for fp, st, dup in walk_files([Path(r) for r in roots]):
        if dup or st.st_size < min_bytes or (st.st_dev, st.st_ino) in seen:
            continue
        seen.add((st.st_dev, st.st_ino))
        by_size.setdefault(st.st_size, []).append(fp)
    if vault_root and by_size:      # the vault only matters where a production file has the same size: vault-only pairs are skipped
        for fp, st, dup in walk_files([Path(vault_root)]):
            if not dup and st.st_size in by_size and (st.st_dev, st.st_ino) not in seen:
                seen.add((st.st_dev, st.st_ino))
                by_size[st.st_size].append(fp)
    groups = []
    for size, files in by_size.items():
        if len(files) < 2:
            continue
        by_hash = {}
        for f in files:
            try:
                by_hash.setdefault(hasher(f), []).append(f)
            except OSError:
                continue
        for h, same in by_hash.items():
            if len(same) > 1:
                on_vault = [str(f) for f in same if vault_root and str(f).startswith(str(vault_root) + os.sep)]
                groups.append({"sha256": h, "size": size, "paths": [str(f) for f in same], "on_vault": on_vault,
                               "waste_gb": round(size * (len(same) - 1) / GB, 6)})
    return sorted(groups, key=lambda g: -g["waste_gb"])


def sha256_file(path, bs=8 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(bs), b""):
            h.update(b)
    return h.hexdigest()


def lifecycle_findings(root, extra_productions, pol):
    """Finished productions (Approved, Local cleanup, Archived) still occupying a production root or internal
    storage (lifecycle.py). A note, never a blocker; an unreadable lifecycle is reported, not raised."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import lifecycle as L
        return L.warnings(pol, [root, *extra_productions])
    except Exception as e:      # noqa: BLE001 - the lifecycle report must never break the storage preflight
        return [f"lifecycle status unavailable ({e.__class__.__name__}: {e})"]


def configured_paths(home=None):
    """Every path the storage configuration names: [{'source', 'key', 'path', 'volume_uuid', 'mount_point'}] from
    storage-roots.json, vault.json and the storage policy file (its own keys, not the defaults). Read-only."""
    import production_roots as PR
    home = Path(home) if home else None
    out = []

    def add(source, key, path, uuid=None, mount=None):
        if isinstance(path, str) and path.strip():
            out.append({"source": source, "key": key, "path": os.path.abspath(os.path.expanduser(path)),
                        "volume_uuid": (uuid or "").lower() or None, "mount_point": mount})
    roots_file = home / PR.CONFIG_FILE if home else PR.config_path()
    try:
        for r in PR.configured(roots_file):
            add(roots_file.name, f"roots[{r['name']}].path", r["path"], r.get("volume_uuid"))
    except PR.RootsError:
        pass                                      # reported by the roots check itself
    vault_file = (home or home_dir()) / "vault.json"
    try:
        v = json.loads(vault_file.read_text()) if vault_file.is_file() else {}
    except (OSError, ValueError):
        v = {}
    if isinstance(v, dict):
        add(vault_file.name, "root", v.get("root"), v.get("volume_uuid"), v.get("mount_point"))
    pol_file = home / "storage-policy.json" if home else policy_path()
    try:
        pol = json.loads(pol_file.read_text()) if pol_file.is_file() else {}
    except (OSError, ValueError):
        pol = {}
    if isinstance(pol, dict):
        paths = pol.get("paths") if isinstance(pol.get("paths"), dict) else {}
        for k, p in paths.items():
            add(pol_file.name, f"paths.{k}", p)
        prods = pol.get("production_roots") if isinstance(pol.get("production_roots"), list) else []
        for i, p in enumerate(prods):
            add(pol_file.name, f"production_roots[{i}]", p)
        add(pol_file.name, "job_scratch_root", pol.get("job_scratch_root"))
    return out


def configured_path_findings(home=None, locate=None):
    """Configured storage paths that do not exist, and, with `locate` (volume UUID -> current mount point or None;
    `vault.locate_volume` runs diskutil, so doctor passes it only with --deep), a volume that was renamed but kept
    its UUID: the finding then suggests the path under the new mount. Read-only: configuration is never rewritten."""
    import production_roots as PR
    entries = configured_paths(home)
    moved = {}                                    # old mount point -> (new mount point, uuid)
    for e in entries:
        old = e["mount_point"] or PR.volume_name(e["path"])[1]
        if not (e["volume_uuid"] and old) or old in moved or os.path.ismount(old) or locate is None:
            continue
        try:
            new = locate(e["volume_uuid"])
        except Exception:                         # noqa: BLE001 - no answer: report the path as missing only
            new = None
        if new and os.path.abspath(new) != os.path.abspath(old):
            moved[old] = (os.path.abspath(new), e["volume_uuid"])
    findings = []
    for e in entries:
        if os.path.exists(e["path"]):
            continue
        vol = PR.volume_name(e["path"])[1]
        if e["key"] == "job_scratch_root" and not (vol and not os.path.ismount(vol)):
            continue                              # scratch.py creates its folder; only a missing volume matters
        f = {"source": e["source"], "key": e["key"], "path": e["path"], "state": "missing"}
        for old, (new, uuid) in moved.items():
            if e["path"] == old or e["path"].startswith(old.rstrip("/") + "/"):
                f.update(state="renamed", volume_uuid=uuid, mounted_at=new, suggest=new + e["path"][len(old.rstrip("/")):])
                break
        if f["state"] == "missing" and PR.volume_name(e["path"])[0] and locate is None:
            f["hint"] = "`splice.py doctor --deep` looks for a renamed volume by its UUID"
        findings.append(f)
    return findings


def production_root_findings(root, probe=None):
    """The configured production root holding this production (production_roots.py): an external root whose drive is
    not mounted, swapped or ambiguous is a problem; below its floor, a warning. Every other configured active root
    that is unavailable is a warning too (productions there cannot be reached)."""
    import production_roots as PR
    try:
        rs = PR.configured()
    except PR.RootsError as e:
        return {"root": None, "kind": None, "free_gib": None, "problems": [str(e)], "warnings": []}
    if not rs:
        return {"root": None, "kind": None, "free_gib": None, "problems": [], "warnings": []}
    w = PR.watch(root, rs, probe)
    warnings = list(w["warnings"])
    mine = (w["root"] or {}).get("path")
    for st in PR.check_all(rs, probe):
        if st["path"] != mine and st["role"] == "active-productions" and not st["available"]:
            warnings.append(f"{st['name']} ({st['path']}) unavailable: {st['problems'][0]}")
    return {"root": (w["root"] or {}).get("name"), "kind": (w["root"] or {}).get("kind"),
            "free_gib": (w["root"] or {}).get("free_gib"), "problems": w["problems"] if w["root"] else [],
            "warnings": warnings}


def preflight(root, pol, extra_productions=(), minutes=None, res="1920x1080", vault_config=None, inspector=None,
              dup_min_mb=100, home=None, locator=None, roots_probe=None, scan_duplicates=True):
    internal = disk(internal_volume())
    t = pol["tiers_gb"]
    tier = tier_of(internal["free_gb"], t)
    project_disk = disk(root)
    v = vault_check(vault_config, inspector, locator)
    est = production_estimate(root, pol, minutes, res)
    vroot = Path(v["root"]) if v["state"] == "connected" else None
    roots = productions([root, *extra_productions], pol.get("production_roots") or [])
    dups = find_duplicates(roots, dup_min_mb * 1024 * 1024, vroot) if scan_duplicates else []
    paths = paths_check(root, pol, home)
    offline = missing_references(root)
    blockers, notes = [], []
    for m in offline["main"]:
        if m["missing"]:
            notes.append(f"{m['prproj']}: {m['missing']} of {m['references']} references offline"
                         + (f" ({m['relocated_unmounted']} relocated to an unmounted vault)" if m["relocated_unmounted"] else "")
                         + " — fine when those files were cleaned deliberately; relink only what the edit still needs")
    ov = override_state(root, pol, internal["free_gb"])
    override = None
    if ov["state"] in ("invalid", "expired", "revoked"):
        notes.append(f"owner storage override {ov['state']}: {ov['record'].get('why') or ov['record']['path']} — "
                     "the default reserve applies")
    if tier in pol["refuse_at"] and ov["active"]:
        override = {"label": ov["label"], "authorised_by": ov["record"].get("authorised_by"),
                    "basis": ov["record"].get("basis"), "ledger_id": ov["record"].get("ledger_id"),
                    "record": ov["record"]["path"], "internal_free_gb": ov["internal_free_gb"],
                    "floor_gb": ov["floor_gb"], "above_floor": ov["above_floor"]}
        if ov["above_floor"]:
            notes.append(f"internal volume {tier.upper()} ({internal['free_gb']:.1f} GB free), below the reserve: "
                         f"{ov['label']} — production continues; the OS floor ({ov['floor_gb']:g} GiB) is still enforced")
        else:
            blockers.append(f"internal volume {internal['free_gb']:.1f} GiB free, below the OS floor ({ov['floor_gb']:g} "
                            "GiB): not overridable, even with the owner's authorisation — recover space")
    elif tier in pol["refuse_at"]:
        blockers.append(f"internal volume {tier.upper()}: {internal['free_gb']:.1f} GB free — renders, exports, graphics "
                        "packages, imports and archive extraction are refused until space is recovered")
    elif tier == "warning":
        notes.append(f"internal volume WARNING ({internal['free_gb']:.1f} GB free): plan relocation to the vault")
    if v.get("moved"):
        notes.append(f"Film Vault renamed: {v['why']}")
    if v["state"] == "refused":            # mounted but not the registered volume: swapped or reformatted
        blockers.append(f"Film Vault: {v['why']}")
    elif v["state"] == "disconnected":
        notes.append(f"Film Vault not connected ({v['why']}): connect it before relocation, extraction or downloads")
    elif v["state"] == "not-registered":
        notes.append("no Film Vault registered (vault.py register): vault-first placement is unavailable")
    above = "the OS floor" if override else "critical"
    target_free = v["free_gb"] if vroot else (internal["free_gb"] - (ov["floor_gb"] if override else t["critical"]))
    if est["total_gb"] > target_free:
        notes.append(f"estimated need {est['total_gb']:.1f} GB exceeds what {'the vault' if vroot else 'the internal volume above ' + above} "
                     f"can take ({target_free:.1f} GB)")
    for g in dups[:20]:
        notes.append(f"duplicate {g['waste_gb']:.2f} GB recoverable: " + " = ".join(g["paths"][:3]))
    for f in paths:
        if f.get("say"):
            notes.append(f["say"])
    lifecycle = lifecycle_findings(root, extra_productions, pol)
    notes.extend(f"lifecycle: {w}" for w in lifecycle)
    proot = production_root_findings(root, roots_probe)
    blockers.extend(f"production root: {x}" for x in proot["problems"])
    notes.extend(f"production root: {x}" for x in proot["warnings"])
    return {"production_root": proot,"internal": {"free_gb": round(internal["free_gb"], 1), "total_gb": round(internal["total_gb"], 1), "tier": tier},
            "project_volume": {"free_gb": round(project_disk["free_gb"], 1),
                               "internal": project_disk["device"] == internal["device"]},
            "tiers_gb": t, "vault": v, "estimate": est, "duplicates": dups, "duplicates_scanned": scan_duplicates, "paths": paths, "offline_references": offline,
            "lifecycle": lifecycle, "blockers": blockers, "notes": notes, "ready": not blockers,
            "override": override, "os_floor_gb": ov["floor_gb"]}


def cmd_preflight(a):
    root = project_root(a.project)
    pol = load_policy()
    r = preflight(root, pol, a.production, a.minutes, a.res, a.vault_config, dup_min_mb=a.dup_min_mb)
    if a.json:
        print(json.dumps(r, indent=1))
        return 0 if r["ready"] else 2
    i, t = r["internal"], r["tiers_gb"]
    print(f"internal    : {i['free_gb']:.1f} GB free of {i['total_gb']:.0f} GB (statvfs) — {i['tier'].upper()} "
          f"(healthy ≥{t['healthy']} · warning <{t['warning']} · restricted <{t['restricted']} · critical <{t['critical']})")
    print(f"project vol : {r['project_volume']['free_gb']:.1f} GB free ({'internal' if r['project_volume']['internal'] else 'external'})")
    pr = r["production_root"]
    if pr["root"]:
        print(f"prod. root  : {pr['root']} ({pr['kind']}, {pr['free_gib']} GiB free)" + (" — UNAVAILABLE" if pr["problems"] else ""))
    v = r["vault"]
    print("vault       : " + {"connected": lambda: f"connected, UUID {v['volume_uuid']} matches, {v['free_gb']:.1f} GB free",
                              "not-registered": lambda: "not registered",
                              "disconnected": lambda: f"not connected — {v['why']}",
                              "refused": lambda: f"REFUSED — {v['why']}"}[v["state"]]())
    e = r["estimate"]
    print(f"estimate    : sources {e['source_gb']:.1f} GB → still needed ~{e['total_gb']:.1f} GB "
          + " · ".join(f"{k} {x:.1f}" for k, x in e["parts_gb"].items()))
    print(f"duplicates  : {len(r['duplicates'])} groups, {sum(g['waste_gb'] for g in r['duplicates']):.2f} GB recoverable")
    o = r["offline_references"]
    for m in o["main"]:
        print(f"references  : {m['prproj']} — {m['missing']} of {m['references']} offline")
    if o["backups_and_autosaves"]["projects"]:
        b = o["backups_and_autosaves"]
        print(f"references  : backups and auto-saves — {b['projects']} projects, {b['missing']} offline (not checked further)")
    for f in r["paths"]:
        print(f"paths       : {f['path']} {f['state']}" + (f" — {f.get('location') or f.get('value')}" if f.get("location") or f.get("value") else ""))
    for n in r["notes"]:
        print(f"NOTE: {n}")
    for b in r["blockers"]:
        print(f"BLOCKED: {b}")
    o = r.get("override")
    if o and r["ready"]:
        print(f"storage     : {o['label'].replace('OVERRIDE (authorised', 'OVERRIDE (owner-authorised')} — internal "
              f"{o['internal_free_gb']:.1f} GiB, floor {o['floor_gb']:g} GiB")
    else:
        print("storage     : " + ("READY" if r["ready"] else "RESTRICTED — no disk-intensive jobs (see BLOCKED)"))
    return 0 if r["ready"] else 2


def cmd_watch(a):
    """Between the steps of a long job (render, export, copy): stop when the production's root is no longer usable."""
    import production_roots as PR
    try:
        w = PR.watch(a.project)
    except PR.RootsError as e:
        print(f"storage: {e}")
        return 1
    for x in w["problems"]:
        print(f"STOP: {x}")
    for x in w["warnings"]:
        print(f"WARN: {x}")
    if w["ok"] and a.need_gb:
        try:
            gate(a.project, "render", a.need_gb, quiet=True)
        except StorageRefused as e:
            print(str(e))
            return 2
    print("watch       : " + ("ok" if w["ok"] else "STOP — pause the job; reconnect the drive (never a stand-in "
                                                 "folder), then resume from the last verified step"))
    return 0 if w["ok"] else 2


def _write_json_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def authorise_override(root, basis, by="the owner", scope="internal-reserve", expires=None, ledger_id=None,
                       explicit=False, pol=None):
    """Record the owner's authorisation for this production (see the module notes). Writes the ledger entry (a hard
    `other` requirement in editing/brief.json, through intent.py) unless `ledger_id` names an existing active one,
    then <root>/.film-editor/storage-override.json cross-referenced to it. Returns the record."""
    root = Path(root).resolve()
    if scope not in OVERRIDE_SCOPES:
        raise StorageRefused(f"scope must be one of {', '.join(OVERRIDE_SCOPES)}")
    words = recognise_authorisation(basis)
    if not words["explicit"] and not explicit:
        raise StorageRefused(f"storage: not recorded — the quoted words do not read as an explicit authorisation "
                             f"({words['why']}). Quote the owner's own words; pass --explicit only if they do "
                             "authorise continuing below the reserve")
    exp = _expiry(expires)          # validates; kept as given
    if exp and exp < dt.datetime.now().astimezone():
        raise StorageRefused(f"storage: not recorded — the expiry {expires} is in the past")
    floor = os_floor_gb(pol or load_policy())
    rel = f".film-editor/{OVERRIDE_FILE}"
    import intent
    note = None
    if ledger_id:
        try:
            items = {i["id"]: i for i in intent.load_items(root, include_all=True)}
        except SystemExit as e:
            raise StorageRefused(f"storage: the production ledger cannot be read ({e})")
        if ledger_id not in items:
            raise StorageRefused(f"storage: {ledger_id} is not in this production's ledger (intent.py list)")
        if items[ledger_id]["status"] != "active":
            raise StorageRefused(f"storage: {ledger_id} is {items[ledger_id]['status']}, not active")
        it = items[ledger_id]
        tgt = it.get("target") if isinstance(it.get("target"), dict) else {}
        if not (it.get("kind") == "other" and it.get("strength") == "hard"
                and (isinstance(tgt.get("storage_override"), dict) or recognise_authorisation(it.get("text"))["explicit"])):
            raise StorageRefused(f"storage: {ledger_id} is not a storage authorisation (a hard `other` entry with "
                                 "the owner's storage words); it would be exempted from the film check")
    else:
        try:
            ledger_id = intent.record_storage_override(root, basis, by, scope, floor, rel, expires)
        except SystemExit as e:          # no brief yet: the record still holds; say where the ledger entry is missing
            ledger_id, note = None, f"ledger entry not written ({e}); add it with intent.py once the brief exists"
    old = read_override(root)
    history = list(old.get("history") or []) if old["state"] not in ("absent", "invalid") else []
    if old["state"] not in ("absent", "invalid"):
        history.append({"at": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "event": "replaced",
                        "previous": {k: old.get(k) for k in ("authorised_by", "basis", "at", "status", "ledger_id",
                                                              "expires")}})
    rec = {"format": 1, "kind": "storage-override", "scope": scope, "status": "active", "production": str(root),
           "authorised_by": by, "basis": basis, "at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
           "expires": expires or None, "ledger_id": ledger_id, "os_floor_gb": floor,
           "recognised": words, "applies_to": ["storage.py gate/gate_or_exit/watch/preflight/status", "scratch.py",
                                                "heavy_queue.py admission", "native_build.py", "native_finish.py",
                                                "orchestration worker briefs", "splice.py run/resume"],
           "history": history + [{"at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                                  "event": "authorised", "by": by, "basis": basis}]}
    if note:
        rec["note"] = note
    _write_json_atomic(override_path(root), rec)
    return rec


def revoke_override(root, reason, by="the owner"):
    """The owner lifted the authorisation: the record stays (status revoked, history kept) and its ledger entry is
    withdrawn. The default reserve applies again at once."""
    root = Path(root).resolve()
    rec = read_override(root)
    if rec["state"] == "absent":
        raise StorageRefused("storage: no owner override is recorded for this production")
    rec = {k: v for k, v in rec.items() if k not in ("state", "path", "why")}
    stamp = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    rec.update(status="revoked", revoked={"at": stamp, "by": by, "reason": reason})
    rec.setdefault("history", []).append({"at": stamp, "event": "revoked", "by": by, "reason": reason})
    if rec.get("ledger_id"):
        import intent
        try:
            intent.withdraw_item(root, rec["ledger_id"], f"storage override revoked: {reason}", by)
        except SystemExit as e:
            rec["note"] = f"ledger entry {rec['ledger_id']} not withdrawn ({e})"
    _write_json_atomic(override_path(root), rec)
    return rec


def cmd_authorise_override(a):
    root = project_root(a.project)
    try:
        rec = authorise_override(root, a.basis, a.by, a.scope, a.expires, a.ledger_id, a.explicit)
    except (StorageRefused, ValueError) as e:
        print(str(e))
        return 2
    print(f"storage: {override_label(rec)} recorded for {root.name}: “{rec['basis']}”")
    print(f"record      : {override_path(root)}" + (f" (ledger {rec['ledger_id']})" if rec.get("ledger_id") else ""))
    if rec.get("note"):
        print(f"NOTE: {rec['note']}")
    print(f"applies     : every gate, preflight, scratch job, heavy_queue admission, native build/finish and worker "
          f"brief for this production, automatically; OS floor {rec['os_floor_gb']:g} GiB still enforced")
    print("next        : resume production now; do not ask again, wait for storage recovery or start watchers")
    return 0


def cmd_revoke_override(a):
    root = project_root(a.project)
    try:
        rec = revoke_override(root, a.reason, a.by)
    except StorageRefused as e:
        print(str(e))
        return 2
    print(f"storage: owner override for {root.name} revoked by {rec['revoked']['by']} ({a.reason}); the default "
          "reserve applies again" + (f"; ledger {rec['ledger_id']} withdrawn" if rec.get("ledger_id") else ""))
    if rec.get("note"):
        print(f"NOTE: {rec['note']}")
    return 0


def cmd_show_override(a):
    root = project_root(a.project)
    ov = override_state(root)
    if a.json:
        print(json.dumps(ov, indent=1, default=str))
        return 0
    rec = ov["record"]
    if ov["active"]:
        print(f"storage     : {ov['label']} — “{rec.get('basis')}”")
    else:
        print(f"storage     : no active owner override ({ov['state']}"
              + (f": {rec.get('why')}" if rec.get("why") else "") + ") — the default reserve applies")
    print(f"internal    : {ov['internal_free_gb']:.1f} GiB free; OS floor {ov['floor_gb']:g} GiB (never overridable)"
          + ("" if ov["above_floor"] else " — BELOW THE FLOOR: refused even with the owner's authorisation"))
    return 0


def cmd_gate(a):
    try:
        r = gate(a.target, a.job, a.need_gb or 0, a.override, project=a.project, quiet=True)
    except StorageRefused as e:
        print(str(e))
        return 2
    state = r.get("label") or ("OVERRIDE" if r["override"] else "OK")
    print(f"storage: {state} — {a.job} to {r['target']} "
          f"({'internal ' + r['tier'] if r['internal'] else 'external'}, {r['free_gb']:.1f} GB free"
          + (f", OS floor {r['os_floor_gib']:g} GiB kept" if r["override"] and r["internal"] else "") + ")")
    return 0


# ---------------------------------------------------------------- periodic hygiene
INVENTORY_KINDS = [
    ("takeout", re.compile(r"(^|/)(takeout)(/|$)", re.I)),
    ("source", re.compile(r"^\d+\s*-\s*(footage|photo|photograph|photography|music|audio|source)", re.I)),
    ("export", re.compile(r"^exports(/|$)")),
    ("experiment", re.compile(r"(^|/)experiments?(/|$)", re.I)),
    ("graphics-package", re.compile(r"(^|/)(handoff/approved|art|graphics|packages?)(/|$)", re.I)),
    ("proxy-transcode", re.compile(r"(^|/)(proxies|proxy|transcodes?)(/|$)", re.I)),
    ("intermediate-render", re.compile(r"(^|/)(renders?|tmp|qa|stills|plates)(/|$)", re.I)),
    ("premiere", re.compile(r"(^|/)Adobe Premiere Pro ", re.I)),
]


def kind_of(rel):
    for k, rx in INVENTORY_KINDS:
        if rx.search(rel):
            return k
    return "other"


def inventory(roots, min_bytes):
    out = {"productions": [], "total_gb": 0.0, "relocated_links": 0}
    for r in roots:
        kinds, big, links = {}, [], 0
        for dp, dn, fn in os.walk(r, followlinks=False):
            for f in fn:
                fp = Path(dp, f)
                try:
                    st = fp.lstat()
                except OSError:
                    continue
                if fp.is_symlink():
                    links += 1
                    continue
                rel = os.path.relpath(fp, r)
                k = kind_of(rel)
                kinds[k] = kinds.get(k, 0) + allocated(st)
                if st.st_size >= min_bytes:
                    big.append({"path": rel, "kind": k, "allocated_gb": round(allocated(st) / GB, 3),
                                "age_days": round((time.time() - st.st_mtime) / 86400, 1)})
        tot = sum(kinds.values()) / GB
        out["productions"].append({"production": str(r), "allocated_gb": round(tot, 2), "relocated_links": links,
                                   "by_kind_gb": {k: round(v / GB, 2) for k, v in sorted(kinds.items(), key=lambda x: -x[1])},
                                   "largest": sorted(big, key=lambda b: -b["allocated_gb"])[:25]})
        out["total_gb"] += tot
        out["relocated_links"] += links
    out["total_gb"] = round(out["total_gb"], 2)
    return out


def cmd_inventory(a):
    pol = load_policy()
    roots = productions(a.project or [], [] if a.project else pol["production_roots"])
    inv = inventory(roots, a.min_mb * 1024 * 1024)
    if a.json:
        print(json.dumps(inv, indent=1))
        return 0
    for pr in inv["productions"]:
        print(f"{pr['allocated_gb']:8.2f} GB  {pr['production']}  ({pr['relocated_links']} relocated links)")
        for k, v in pr["by_kind_gb"].items():
            if v >= 0.01:
                print(f"           {v:8.2f} GB  {k}")
    print(f"{inv['total_gb']:8.2f} GB  total allocated")
    return 0


def cmd_duplicates(a):
    pol = load_policy()
    v = vault_check() if a.vault else {"state": "skipped"}
    if a.vault and v["state"] != "connected":
        print(f"vault       : {v['state']}" + (f" — {v.get('why')}" if v.get("why") else ""))
        return 2
    groups = find_duplicates(productions(a.project), a.min_mb * 1024 * 1024, Path(v["root"]) if a.vault else None)
    if a.json:
        print(json.dumps(groups, indent=1))
        return 0
    for g in groups:
        print(f"{g['waste_gb']:8.3f} GB  {g['sha256'][:12]}  " + "  =  ".join(g["paths"]))
    print(f"{len(groups)} groups, {sum(g['waste_gb'] for g in groups):.2f} GB recoverable (nothing removed)")
    return 0


CHROME_CLONE_GLOB = "/private/var/folders/*/*/X/com.google.Chrome.code_sign_clone"


def open_paths(paths):
    """Open paths among `paths`, as lsof names them. A folder is searched recursively (`lsof +D`: asking lsof about
    a folder alone reports only the folder itself, not the files open inside it). Each path is also returned in
    its realpath form. None when lsof cannot be run (fail closed)."""
    files = [str(p) for p in paths if not Path(p).is_dir()]
    dirs = [str(p) for p in paths if Path(p).is_dir()]
    out = set()
    try:
        cmds = ([["lsof", "-Fn", "--", *files]] if files else []) + [["lsof", "-Fn", "+D", d] for d in dirs]
        for cmd in cmds:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            if r.returncode not in (0, 1):            # 1: nothing open
                return None
            out |= {l[1:] for l in r.stdout.splitlines() if l.startswith("n")}
    except (OSError, subprocess.SubprocessError):
        return None
    return out | {os.path.realpath(x) for x in out}


def open_inside(busy, folder):
    f, r = str(folder), os.path.realpath(folder)
    return any(b in (f, r) or b.startswith(f + os.sep) or b.startswith(r + os.sep) for b in busy)


def process_running(name):
    try:
        r = subprocess.run(["pgrep", "-x", name], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.returncode == 0


def hygiene_candidates(age_days, clone_glob=CHROME_CLONE_GLOB, scratch_glob="/private/tmp/claude-*/*",
                       now=None, chrome_running=None):
    """Stale browser code-sign clones and agent scratch folders older than `age_days` (newest file inside)."""
    import glob
    now = now or time.time()
    out = []
    for kind, pattern in (("chrome-code-sign-clone", clone_glob + "/*"), ("agent-scratch", scratch_glob)):
        for d in sorted(glob.glob(pattern)):
            p = Path(d)
            if not p.is_dir() or p.is_symlink():
                continue
            newest, alloc, apparent = 0.0, 0, 0
            if kind == "chrome-code-sign-clone":
                # a clone is a copy-on-write copy of the browser app: walking it is slow and its sizes mislead
                # (they count shared extents); its age is the folder's own
                newest, alloc, apparent = p.stat().st_mtime, None, None
            else:
                for fp, st, dup in walk_files([p]):
                    newest = max(newest, st.st_mtime)
                    apparent += st.st_size
                    alloc += 0 if dup else allocated(st)
            newest = newest or p.stat().st_mtime
            age = (now - newest) / 86400
            if age >= age_days:
                out.append({"kind": kind, "path": str(p), "age_days": round(age, 1),
                            "apparent_gb": None if apparent is None else round(apparent / GB, 3),
                            "allocated_gb": None if alloc is None else round(alloc / GB, 3)})
    if chrome_running is None:
        chrome_running = process_running("Google Chrome")
    for c in out:
        if c["kind"] == "chrome-code-sign-clone" and chrome_running is not False:
            c["blocked"] = "Chrome is running (or cannot be checked): clones may be in use"
    return out


def _release_leases_first(folder):
    """Release this session's leases on any project inside `folder` before the folder is removed."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import session
    folder = Path(folder)
    roots = [folder] + [p.parent for p in folder.rglob(".film-editor") if p.is_dir() and not p.is_symlink()]
    try:
        for root in dict.fromkeys(roots):
            session.release_before_cleanup(root)
    except session.CleanupBlocked as e:
        raise StorageRefused(str(e))


def archive_dirs(dirs, dest_root, recent_hours=12, open_files=None, hasher=None, now=None, base=None):
    """Archive whole folders (stale agent scratch) to `dest_root` on the vault: refuse a folder with an open file
    or a write in the last `recent_hours`; copy every file, compare SHA-256 per file, stop on a mismatch; remove
    the local folder only when every file verified. Symlinks are recreated, never followed."""
    hasher = hasher or sha256_file
    now = now or time.time()
    results = []
    for d in dirs:
        d = Path(d).resolve()
        files = [fp for fp, st, dup in walk_files([d])]
        links = [Path(dp, f) for dp, dn, fn in os.walk(d) for f in fn + dn if Path(dp, f).is_symlink()]
        busy = (open_files or open_paths)([d])
        if busy is None:
            results.append({"dir": str(d), "state": "refused", "why": "open files cannot be checked"})
            continue
        if open_inside(busy, d):
            results.append({"dir": str(d), "state": "skipped", "why": "open files"})
            continue
        if any(now - os.lstat(f).st_mtime < recent_hours * 3600 for f in files):
            results.append({"dir": str(d), "state": "skipped", "why": f"writes in the last {recent_hours:g} h"})
            continue
        special = [Path(dp, f) for dp, dn, fn in os.walk(d) for f in fn
                   if not Path(dp, f).is_symlink() and not Path(dp, f).is_file()]
        if special:
            results.append({"dir": str(d), "state": "skipped", "why": f"{len(special)} special files (sockets, fifos)"})
            continue
        dst = Path(dest_root) / os.path.relpath(d, base or d.parent)
        if os.path.lexists(dst):
            results.append({"dir": str(d), "state": "skipped", "why": f"{dst} already exists on the vault"})
            continue
        n = b = 0
        try:
            for f in files:
                t = dst / os.path.relpath(f, d)
                t.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, t)
                if hasher(f) != hasher(t):
                    raise StorageRefused(f"SHA-256 mismatch archiving {f}: stopped, {d} untouched")
                n += 1
                b += f.stat().st_size
        except (StorageRefused, OSError) as e:
            shutil.rmtree(dst, ignore_errors=True)            # this run's partial copy; the local folder is intact
            raise e if isinstance(e, StorageRefused) else StorageRefused(f"copy of {d} failed ({e}): stopped, untouched")
        for l in links:
            t = dst / os.path.relpath(l, d)
            t.parent.mkdir(parents=True, exist_ok=True)
            if not os.path.lexists(t):
                os.symlink(os.readlink(l), t)
        try:
            _release_leases_first(d)                          # leases first: `release` needs the folder's metadata
        except StorageRefused as e:
            shutil.rmtree(dst, ignore_errors=True)
            results.append({"dir": str(d), "state": "refused", "why": str(e)})
            continue
        shutil.rmtree(d)
        rec = {"at": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "op": "archived-dir",
               "src": str(d), "dest": str(dst), "files": n, "bytes": b}
        with (home_dir() / "storage-relocations.jsonl").open("a") as fh:
            fh.write(json.dumps(rec) + "\n")
        results.append({"dir": str(d), "state": "archived", "dest": str(dst), "files": n, "bytes": b})
    return results


def cmd_archive_dirs(a):
    if not a.yes:
        print("refused: archiving removes the local folders after verification; pass --yes")
        return 2
    v = vault_check()
    if v["state"] != "connected":
        print(f"vault       : {v['state']}" + (f" — {v.get('why')}" if v.get("why") else ""))
        return 2
    if Path(a.dest).is_absolute() or ".." in Path(a.dest).parts:
        print("refused: --dest is a folder relative to the vault root")
        return 2
    dest = Path(v["root"]) / a.dest
    before = disk(internal_volume())["free_gb"]
    try:
        res = archive_dirs(a.dirs, dest)
    except StorageRefused as e:
        print(f"archive     : STOPPED — {e}")
        return 2
    for r in res:
        print(f"{r['state']:<9} {r['dir']}" + (f" -> {r['dest']} ({r['files']} files)" if r["state"] == "archived" else f" ({r['why']})"))
    print(f"internal free space: {before:.2f} -> {disk(internal_volume())['free_gb']:.2f} GB (statvfs)")
    return 0


def cmd_hygiene(a):
    pol = load_policy()
    cands = hygiene_candidates(a.older_than_days if a.older_than_days is not None else pol["hygiene_age_days"])
    busy = open_paths([c["path"] for c in cands]) if cands and a.remove else set()   # +D per folder: only to remove
    removed = 0
    before = disk(internal_volume())["free_gb"]
    for c in cands:
        if busy is None:
            c["blocked"] = c.get("blocked") or "open files cannot be checked (lsof unavailable)"
        elif open_inside(busy, c["path"]):
            c["blocked"] = "a process holds files open inside it"
        size = ("   shared (copy-on-write)          " if c["apparent_gb"] is None else
                f"{c['apparent_gb']:8.2f} GB apparent {c['allocated_gb']:8.2f} GB allocated")
        print(f"{c['kind']:<24}{size}  {c['age_days']:6.1f} d  {c['path']}"
              + (f"  [kept: {c['blocked']}]" if c.get("blocked") else ""))
        if a.remove and a.yes and not c.get("blocked"):
            shutil.rmtree(c["path"])
            removed += 1
    clones = sum(1 for c in cands if c["kind"] == "chrome-code-sign-clone")
    alloc = sum(c["allocated_gb"] or 0 for c in cands)
    print(f"{len(cands)} stale folders ({clones} browser code-sign clones, mostly copy-on-write: they inflate du "
          f"but cost little; agent scratch {alloc:.2f} GB allocated). Free space comes from statvfs.")
    if a.remove and not a.yes:
        print("nothing removed: pass --remove --yes")
    elif a.remove:
        print(f"removed {removed}; internal free space {before:.2f} -> {disk(internal_volume())['free_gb']:.2f} GB "
              "(statvfs: what was really freed, unlike du)")
    if any(c["kind"] == "agent-scratch" for c in cands):
        print("agent scratch worth keeping: `storage.py archive-dirs --dest <vault folder> DIR ... --yes` "
              "(per-file SHA-256, refuses open folders and writes in the last 12 h)")
    return 0



def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status"); s.add_argument("--project", required=True); s.add_argument("--need-gb", type=float)
    s = sub.add_parser("estimate"); s.add_argument("--project", required=True); s.add_argument("--minutes", type=float, required=True)
    s.add_argument("--res", default="1920x1080"); s.add_argument("--prores", nargs="?", const="hq", choices=["hq", "422", "4444"])
    s.add_argument("--copies", type=int, default=2)
    for name in ("audit", "plan"):
        s = sub.add_parser(name); s.add_argument("--project", required=True); s.add_argument("--extra", nargs="*", default=[])
        s.add_argument("--json", action="store_true")
        if name == "plan":
            s.add_argument("--out"); s.add_argument("--no-decode", action="store_true")
            s.add_argument("--older-than-days", type=float,
                           help="only reproducible intermediates, renders and caches older than N days")
    s = sub.add_parser("verify-export"); s.add_argument("master"); s.add_argument("export")
    s = sub.add_parser("preflight", help="mandatory at production start")
    s.add_argument("--project", required=True); s.add_argument("--production", action="append", default=[],
                                                               help="another production to include in the duplicate scan")
    s.add_argument("--minutes", type=float); s.add_argument("--res", default="1920x1080")
    s.add_argument("--vault-config", help="default FILM_EDITOR_HOME/vault.json")
    s.add_argument("--dup-min-mb", type=float, default=100); s.add_argument("--json", action="store_true")
    s = sub.add_parser("watch", help="for long jobs between steps: is the production's storage root still usable")
    s.add_argument("--project", required=True, help="the production (or the path the job writes)")
    s.add_argument("--need-gb", type=float, help="also check this much room is left (the render gate)")
    s = sub.add_parser("gate", help="refuse a disk-intensive job at a refused tier")
    s.add_argument("--job", required=True, choices=sorted(DISK_JOBS)); s.add_argument("--target", required=True)
    s.add_argument("--need-gb", type=float); s.add_argument("--override", "--storage-override", action="store_true")
    s.add_argument("--project", help="the production the job works for (its owner override applies)")
    s = sub.add_parser("authorise-override", aliases=["authorize-override"],
                       help="record the owner's explicit authorisation to continue below the internal reserve")
    s.add_argument("--project", required=True); s.add_argument("--basis", required=True, help="the owner's words, quoted")
    s.add_argument("--by", default="the owner", help="who authorised it (the owner)")
    s.add_argument("--scope", default="internal-reserve", choices=OVERRIDE_SCOPES)
    s.add_argument("--expires", help="YYYY-MM-DD (through that day) or an ISO datetime; default: until revoked")
    s.add_argument("--ledger-id", help="an existing active ledger entry (e.g. R42) instead of a new one")
    s.add_argument("--explicit", action="store_true", help="the words authorise it although the recogniser is unsure")
    s = sub.add_parser("revoke-override", help="the owner lifted the authorisation (history kept)")
    s.add_argument("--project", required=True); s.add_argument("--reason", required=True)
    s.add_argument("--by", default="the owner")
    s = sub.add_parser("show-override", help="the production's owner override, free space and the OS floor")
    s.add_argument("--project", required=True); s.add_argument("--json", action="store_true")
    s = sub.add_parser("inventory"); s.add_argument("--project", action="append")
    s.add_argument("--min-mb", type=float, default=200); s.add_argument("--json", action="store_true")
    s = sub.add_parser("duplicates"); s.add_argument("--project", action="append", required=True)
    s.add_argument("--vault", action="store_true"); s.add_argument("--min-mb", type=float, default=100)
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("hygiene"); s.add_argument("--older-than-days", type=float)
    s.add_argument("--remove", action="store_true"); s.add_argument("--yes", action="store_true")
    s = sub.add_parser("archive-dirs", help="archive stale agent scratch folders to the vault, verified")
    s.add_argument("dirs", nargs="+"); s.add_argument("--dest", required=True, help="vault-relative folder")
    s.add_argument("--yes", action="store_true")
    s = sub.add_parser("relocate-plan"); s.add_argument("--project", action="append", required=True)
    s.add_argument("--out"); s.add_argument("--vault-config")
    s = sub.add_parser("relocate-apply"); s.add_argument("--plan", required=True); s.add_argument("--yes", action="store_true")
    s.add_argument("--limit", type=int, default=0); s.add_argument("--vault-config")
    s = sub.add_parser("apply"); s.add_argument("--plan", required=True); s.add_argument("--yes", action="store_true")
    a = p.parse_args()
    fn = {"status": cmd_status, "estimate": cmd_estimate, "audit": cmd_audit, "plan": cmd_plan,
          "verify-export": cmd_verify, "apply": cmd_apply, "preflight": cmd_preflight, "gate": cmd_gate,
          "inventory": cmd_inventory, "duplicates": cmd_duplicates, "hygiene": cmd_hygiene,
          "relocate-plan": cmd_relocate_plan, "archive-dirs": cmd_archive_dirs, "relocate-apply": cmd_relocate_apply,
          "watch": cmd_watch, "authorise-override": cmd_authorise_override,
          "authorize-override": cmd_authorise_override, "revoke-override": cmd_revoke_override,
          "show-override": cmd_show_override}[a.cmd]
    sys.exit(fn(a))


if __name__ == "__main__":
    main()
