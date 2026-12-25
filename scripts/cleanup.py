#!/usr/bin/env python3
"""Safe production cleanup: Inventory -> Plan -> Approve -> Apply -> Verify -> Recover.

Standard library only. Harness-neutral. Built on storage.py (policy, retention hints), vault.py (Premiere
reference scan, keyed plan tokens, the volume's Trash), lifecycle.py (states, protected productions, sequence graph
walk) and session.py (leases). See references/cleanup.md.

  cleanup.py inventory       --project ROOT [--json]                 read-only: what takes up space (alias: space)
  cleanup.py approve-version --project ROOT --version v04 [--keep v02 ...] [--film TEXT] [--by WHO]
  cleanup.py closeout        --project ROOT [--profile final-products|final-cut|full|playback] [--version v04] ...
                             (default final-products: keep final films, covers, extras, provenance)
  cleanup.py apply           --project ROOT --plan ID --confirm TOKEN [--exclude PATH ...] [--quarantine DIR]
                             [--remove-editable-project]   (the second confirmation when the plan removes editable
                                                            project material: final-products, playback)
  cleanup.py archive-products --project ROOT (--to DIR | --vault) [--collection C] [--film F] [--extra REL] [--apply]
  cleanup.py migration-proposal (--envelope DIR | --archive VAULT_RELATIVE)      read-only report
  cleanup.py record-copy     --project ROOT --path REL --copy /other/volume/file   second-independent-copy evidence
  cleanup.py reclaim         --project ROOT [--products-archive REL | --products-folder DIR]   (Local cleanup only)
                             plan: remove local files the verified final-products archive covers; then apply
  cleanup.py verify          --project ROOT --plan ID
  cleanup.py recover         --project ROOT --plan ID [--path REL ...]
  cleanup.py checkpoint      --project ROOT --plan ID                copies the .prproj before Premiere consolidation
  cleanup.py status | list   --project ROOT [--plan ID]

Planning writes only <project>/.film-editor/cleanup/<plan_id>/ (plan.json, summary.md) and a per-plan key in
FILM_EDITOR_HOME/cleanup-keys/. A file is proposed for removal only when it is (1) of a derived, regenerable kind,
(2) attributed by metadata to a version that is not retained (build plans, graphics specs, export sidecars,
versions.json; a name token alone never counts) or is a skill-managed cache, and (3) referenced by nothing retained:
no .prproj of this production or of any other production under the storage policy's production_roots, no
retained build plan or graphics spec, not the delivery package. Unknown files are kept. Sources, camera originals
and archives (.zip, ...) are never proposed, except by the final-products profile when a copy elsewhere is verified
(the production's verified vault envelope, or a recorded second independent copy re-hashed); Apple Photos evidence
alone never suffices.

Apply fails closed: keyed token, leases, the projects and build plans unchanged since the plan, a fresh
classification that still finds every candidate redundant, the vault archive re-verified when the plan relied on
it, every file re-stated and re-hashed right before it moves. Files are moved (never deleted) into
"SPLICE 87 cleanup <plan_id>" in the volume's Trash, or --quarantine DIR on the same volume, or
<project>/.film-editor/quarantine/<plan_id>/. Every move is journalled, so an interrupted apply resumes, and
`recover` moves files back. Premiere sequences are never removed offline: the plan lists them as premiere_actions.

Exit codes: 0 ok, 2 refused or verification problems, 1 usage error.
"""
import argparse
import contextlib
import copy
import datetime as dt
import errno
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lifecycle as L  # noqa: E402
import photos_verify as PV  # noqa: E402
import storage as S  # noqa: E402
import vault as V  # noqa: E402

SCHEMA = 1
PLAN_KIND = "film-editor/cleanup-plan"
VERSIONS_KIND = "film-editor/versions"
VERSIONS_FILE = ".film-editor/versions.json"
CLEANUP_DIR = ".film-editor/cleanup"
QUARANTINE_DIR = ".film-editor/quarantine"
BUCKET = "SPLICE 87 cleanup {plan_id}"
PRUNE = {CLEANUP_DIR, QUARANTINE_DIR}
RETENTION_DIR = ".film-editor/retention"        # native_retention.py: journal, last run and the pre-retention project copies
INDEPENDENT_DIR = ".film-editor/independent"

# classes
ORIGINAL, REQUIRED, DELIVERABLE = "protected-original", "required-final-dependency", "approved-deliverable"
RECORD, CONTRIBUTION, REDUNDANT, UNKNOWN = "retained-record", "reusable-contribution", "redundant", "unknown"
CLASSES = [ORIGINAL, REQUIRED, DELIVERABLE, RECORD, CONTRIBUTION, REDUNDANT, UNKNOWN]

CATEGORIES = {
    "superseded-export": "Older exports of superseded versions",
    "superseded-build": "Superseded build folders, timeline XML and plans",
    "experiment": "Experiment renders tied only to superseded versions",
    "graphics-render": "Outdated motion-graphic renders (specs kept)",
    "audio-intermediate": "Redundant audio intermediates",
    "superseded-composition": "Superseded photo compositions",
    "superseded-render": "Other superseded renders",
    "cache-temp": "Caches, temporary previews and scratch renders",
    "discovery": "Discovery artifacts and scratchpads (regenerable analysis)",
    "project-backup": "Obsolete Premiere auto-saves and project backups (newest kept)",
    "editable-project": "The editable Premiere project and its auto-saves (final-products and playback profiles)",
    "project-dependency": "Project-specific working media and build plans (final-products and playback profiles)",
    "delivery-working": "Thumbnail and cover options and their editable sources (final-products profile)",
    "preserved-original": "Originals with a verified copy elsewhere (vault envelope or second independent copy)",
    "archived-identical": "Byte-identical to the verified final-products archive (reclaim)",
    "left-out": "Left out of the archive by the applied final-products closeout (reclaim)",
}
RECLAIM_KINDS = {"archived": "archived-identical", "preserved": "preserved-original", "left-out-by-closeout": "left-out"}
VERSION_CATS = {"superseded-export", "superseded-build", "experiment", "graphics-render", "audio-intermediate",
                "superseded-composition", "superseded-render"}
PROFILE_CATS = {
    "approve-version": VERSION_CATS | {"cache-temp"},
    "full": {"cache-temp"},
    "final-cut": VERSION_CATS | {"cache-temp", "discovery", "project-backup"},
    "playback": VERSION_CATS | {"cache-temp", "discovery", "project-backup", "editable-project", "project-dependency"},
    "final-products": VERSION_CATS | {"cache-temp", "discovery", "project-backup", "editable-project",
                                      "project-dependency", "delivery-working", "preserved-original"},
}
PROFILES = ("final-products", "final-cut", "full", "playback")
DEFAULT_PROFILE = "final-products"
# removing any of these ends timeline re-editing: apply needs --remove-editable-project
EDITABLE_CATS = {"editable-project", "project-dependency", "delivery-working"}
ENDS_EDITING = ("this ends timeline re-editing: the film can be played, published and archived, but its timeline can "
                "no longer be re-edited")

# preservation evidence for originals (final-products profile)
VAULT_COPY, SECOND_COPY = "vault-envelope", "second-independent-copy"
PRESERVATION_FILE = ".film-editor/preservation.json"
PRESERVATION_KIND = "splice87/preservation"
PRODUCTS_RECORD = ".film-editor/final-products.json"
PRODUCTS_RECORD_KIND = "splice87/final-products-record"
PROVENANCE_PARTS = {"rights", "license", "licenses", "licence", "licences", "provenance", "credits", "permissions",
                    "releases", "clearances"}

VIDEO = {".mp4", ".mov", ".m4v", ".mxf", ".webm", ".mkv", ".avi", ".mts", ".m2ts"}
AUDIO = {".wav", ".aif", ".aiff", ".mp3", ".m4a", ".aac", ".flac", ".caf"}
STILL = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".gif", ".exr", ".dpx", ".webp", ".bmp"}
CAMERA = {".heic", ".heif", ".dng", ".cr2", ".cr3", ".arw", ".nef", ".raf", ".orf", ".rw2", ".raw", ".srw", ".pef",
          ".insv", ".insp", ".braw", ".r3d"}
ARCHIVES = {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".dmg", ".sparseimage", ".sparsebundle"}
TEXT = {".md", ".txt", ".json", ".jsonl", ".csv", ".srt", ".vtt", ".yaml", ".yml", ".toml"}
PROVENANCE_EXT = TEXT | {".pdf", ".rtf", ".html", ".htm"}
DERIVED_SUFFIX = ".splice87.json"
EDITABLE_EXT = {".aep", ".aepx", ".psd", ".psb", ".ai", ".indd", ".mogrt", ".prproj", ".drp", ".blend", ".c4d",
                ".motn", ".fcpbundle", ".xd", ".fig", ".sketch", ".afphoto", ".afdesign", ".kra", ".xcf"}
DERIVED_KIND = "splice87/derived-asset"
BUILD_OUTPUTS = (".plan.json", ".native.json", ".edl.md", ".xml")
PLAN_OUTPUT_KEYS = ("outputs", "produced", "renders", "stills")
SOURCE_PARTS = {"footage", "originals", "original", "source", "sources", "camera", "raw", "takeout"}
SKILL_CACHES = {"tmp", "temp", "cache", "caches", "frames", "previews", "thumbs", "sheets", "contact", "proof"}
PREMIERE_PREVIEWS = {"adobe premiere pro video previews", "adobe premiere pro audio previews"}
AUTOSAVE_PARTS = {"adobe premiere pro auto-save", "auto-save", "autosave", "backups", "backup", "project backups"}
CONTRIB_HINTS = ("motion", "art-direction", "art direction", "technique", "spec", "titles", "creative-continuity",
                 "look", "style", "treatment")
CONTRIB_MAX = 256 * 1024
VERSION_TOKEN = re.compile(r"(?<![A-Za-z0-9])v(\d{1,4})(?![0-9])", re.I)
ABS_PATH = re.compile(r"(?:file://)?(?:~|/(?:Users|Volumes|private|var|tmp|home|Library|opt|mnt|media|srv))"
                      r"/[^\s\"'<>|]*")

AFTER_MOVE = None        # test hook: called with the candidate after each move (simulates a crash)


class Refused(Exception):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def posix(path):
    return Path(path).as_posix()


def version_num(text):
    if text is None:
        return None
    if isinstance(text, int):
        return text
    found = VERSION_TOKEN.findall(str(text))
    return int(found[-1]) if found else None


def vlabel(n):
    return None if n is None else f"v{n:02d}"


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", str(name).casefold()).strip("-") or "production"


def keys_of(path):
    """Comparison keys for a path: as given (normalised) and resolved, NFC case-folded (vault.reference_key)."""
    out = {V.reference_key(os.path.normpath(str(path)))}
    try:
        out.add(V.reference_key(os.path.realpath(path)))
    except (OSError, RuntimeError):
        pass
    return out


def free_bytes(path):
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


def ffprobe_ok(path):
    if not shutil.which("ffprobe"):
        return None
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True)
    return r.returncode == 0 and not r.stderr.strip()


def append_jsonl(path, record):
    import fcntl
    path = Path(path)
    if path.is_symlink():
        raise Refused(f"refusing a symlink journal: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps({"at": now(), **record}, ensure_ascii=False, sort_keys=True) + "\n").encode()
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, line)
        os.fsync(fd)
    finally:
        os.close(fd)


def read_jsonl(path):
    out = []
    if Path(path).is_file():
        for line in Path(path).read_text(errors="replace").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue          # a torn last line from a crash is ignored, never repaired in place
    return out


# ---------------------------------------------------------------- the production and its facts

def production_root(project, pol, inside_channel=False):
    """The production folder itself. inside_channel also accepts a film kept inside a channel folder, by its own
    lifecycle record: only for copy-only commands, since other_productions() does not read its sibling films."""
    p = Path(project).expanduser()
    if p.is_symlink():
        raise Refused(f"{p} is a symlink: name the production folder itself")
    try:
        root = p.resolve(strict=True)
    except (OSError, RuntimeError):
        raise Refused(f"production folder not found: {p}")
    if not root.is_dir():
        raise Refused(f"not a folder: {root}")
    prod = L.production_of(root, pol)
    if inside_channel and prod is not None:
        prod = L.recorded_inside(root, prod) or prod
    if prod is None or Path(L.resolved(prod)) != root:
        raise Refused(f"{root} is not a production folder (no .prproj, CLAUDE.md or .film-editor/, or it lies inside "
                      f"{prod}): name the production folder itself")
    return root


def _walk_error(error):
    raise Refused(f"cannot read a folder of the production ({error}); nothing is planned")


def fold(path):
    return V.reference_key(os.path.normpath(str(path)))


def scan_files(root):
    """Every regular file and symlink under the production, symlinks never followed. This tool's plan and
    quarantine folders are skipped (compared case-insensitively and NFC-normalised, as APFS does). Nothing else is
    pruned: a user quarantine can never be inside a production, so no journal or folder name may hide files
    (or a .prproj's references) from the scan."""
    files, links = {}, []
    real_root = os.path.realpath(root)
    prune = {fold(x) for x in PRUNE}
    for folder, dirs, names in os.walk(root, followlinks=False, onerror=_walk_error):
        f = Path(folder)
        rel_f = "" if f == root else posix(f.relative_to(root))
        keep = []
        for d in dirs:
            rel = f"{rel_f}/{d}" if rel_f else d
            if fold(rel) in prune:
                continue
            if (f / d).is_symlink():
                links.append(_link(f / d, rel, real_root))
                continue
            keep.append(d)
        dirs[:] = keep
        for n in names:
            p = f / n
            rel = f"{rel_f}/{n}" if rel_f else n
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                links.append(_link(p, rel, real_root))
            elif stat.S_ISREG(st.st_mode):
                files[rel] = {"path": rel, "size": st.st_size, "allocated": st.st_blocks * 512, "nlink": st.st_nlink,
                              "inode": st.st_ino, "device": st.st_dev, "mtime_ns": st.st_mtime_ns,
                              "ctime_ns": st.st_ctime_ns}
    return files, links


def _link(p, rel, real_root):
    target = os.readlink(p)
    real = os.path.realpath(p)
    inside = real == real_root or real.startswith(real_root + os.sep)
    return {"path": rel, "target": target, "inside": inside, "resolved": real}


def signature(info):
    return [info["size"], info["mtime_ns"], info["ctime_ns"], info["inode"], info["device"]]


def in_retention(rel):
    """Is REL (production-relative, any case or Unicode form) under native retention's own folder? Its project copies are
    the only way back for a removed sequence: never auto-saves to age out, never main projects, never candidates."""
    return fold(rel).startswith(fold(RETENTION_DIR) + "/")


# One AppleDouble filter (name plus magic), kept in storage.py beside prproj_files, which applies it too.
APPLEDOUBLE_MAGIC = S.APPLEDOUBLE_MAGIC
is_appledouble = S.is_appledouble


def project_classes(files, root=None):
    """(all projects, main projects, auto-saves and backups, retention copies) among the production-relative paths FILES:
    the one classification Context uses, shared with native_retention so that "which .prproj is a main project" has one
    answer. Auto-saves and backups are cleanup's own (is_autosave); native retention's copies are neither. With ROOT,
    AppleDouble companions (`._<name>.prproj`, is_appledouble) are not projects."""
    projects = sorted(r for r in files if r.lower().endswith(".prproj")
                      and not (root is not None and is_appledouble(Path(root) / r)))
    copies = {r for r in projects if in_retention(r)}
    return (projects, [r for r in projects if not is_autosave(r) and r not in copies],
            [r for r in projects if is_autosave(r) and r not in copies], copies)


def is_autosave(rel):
    parts = [x.casefold() for x in Path(rel).parts[:-1]]
    name = Path(rel).name.casefold()
    return any(p in AUTOSAVE_PARTS for p in parts) or re.search(r"(backup|auto-?save)", name) is not None


def project_refs(prproj):
    """Absolute keys of every path a .prproj references: tag-based (vault.dependencies: FilePath, PathURL, relative
    paths) plus any absolute path in the text (over-matching only protects more). (keys, parsed, error)."""
    keys = set()
    rep = V.dependencies(prproj)
    error = None
    for item in rep["projects"]:
        if item["errors"]:
            error = "; ".join(item["errors"])
        for d in item["dependencies"]:
            kind, local = V._decode_reference(d["stored_path"])
            if local and kind != "relative":
                keys |= keys_of(local)
            if d.get("resolved_path"):
                keys |= keys_of(d["resolved_path"])
    for raw in S.prproj_refs(prproj):
        keys |= keys_of(raw)
    try:
        text = S.prproj_text(prproj)
    except OSError:
        text = ""
    for m in re.finditer(r"(/[^<>\"\r\n]+?\.[A-Za-z0-9]{1,8})(?=[<\"])", text or ""):
        raw = (m.group(1).replace("&apos;", "'").replace("&quot;", '"').replace("&lt;", "<")
               .replace("&gt;", ">").replace("&amp;", "&"))
        keys |= keys_of(raw)
    return keys, error is None, error


def independent_project_artifact(rel):
    """Detect known project files and stores whose references this engine cannot enumerate."""
    path = fold(rel)
    return (path == INDEPENDENT_DIR or Path(path).suffix in {".kdenlive", ".mlt"}
            or f"/{path}".endswith(("/native/editor/project.json", "/native/editor/projects/index.json")))


def unknown_independent_dependencies(production=None):
    location = f" in {production}" if production else ""
    return f"independent editor project dependencies are unverified{location}"


def _unverified(blockers, production, detail):
    """The unverified-dependencies blocker once per production, then the reason for each unreadable project."""
    for line in (unknown_independent_dependencies(production), f"cannot inventory independent media: {detail}"):
        if line not in blockers:
            blockers.append(line)


def independent_refs(project):
    """Keys of every media path an MLT, Kdenlive or FableCut project references (independent_inventory), like
    project_refs for a .prproj: (keys, parsed, error, missing). The independent store folder itself is no project: a
    real folder is walked like any other, a symlinked or unreadable one is an error. A project that cannot be read
    leaves its references unknown (parsed False)."""
    import independent_inventory as II

    project = Path(project)
    try:
        if project.name.casefold() == Path(INDEPENDENT_DIR).name and project.parent.name.casefold() == ".film-editor":
            reports = [II.inventory(p) for p in II.store_projects(project)]   # every project its builds point at
        else:
            reports = [II.inventory(project)]
    except (II.InventoryError, OSError) as error:
        return set(), False, str(error), []
    keys, missing = set(), []
    for report in reports:
        for ref in report["references"]:
            keys |= keys_of(ref["path"])
        missing += [m for m in report["missing"] if m not in missing]
    return keys, True, None, missing


def commission_reference_keys(root):
    """Keys of every path a delegated-work commission under this root relies on (commission.references: briefs,
    pinned dependencies, revision inputs, committed artifacts, deliveries). Raises commission.Refused when a commission
    record cannot be read, so the caller keeps everything."""
    import commission
    keys = set()
    for rel in commission.references(root):
        keys |= keys_of(Path(root) / rel)
    return keys


def project_files(folder, *, include_unverified_projects=False):
    """Find Premiere projects and independent artifacts without following links.

    A caller requiring complete dependency evidence can also see unverified .prproj entries.
    """
    for d, dirs, names in os.walk(folder, followlinks=False, onerror=_walk_error):
        for name in dirs:
            path = Path(d) / name
            if (independent_project_artifact(path.relative_to(folder))
                    or (include_unverified_projects and path.suffix.casefold() == ".prproj")):
                yield path
        dirs[:] = [x for x in dirs if not os.path.islink(os.path.join(d, x))]
        for n in names:
            path = Path(d) / n
            if is_appledouble(path):
                continue
            if (independent_project_artifact(path.relative_to(folder))
                    or (path.suffix.lower() == ".prproj" and (include_unverified_projects or not path.is_symlink()))):
                yield path


def other_productions(root, pol, also_scan=()):
    out = []
    for r in pol.get("production_roots") or []:
        r = Path(r).expanduser()
        if not r.is_dir():
            continue
        for child in sorted(r.iterdir()):
            # a symlinked production is read too (read-only): it may share this production's media
            real = child.resolve()
            if child.is_dir() and not real.is_relative_to(root) and not root.is_relative_to(real):
                out.append(real)
    for extra in also_scan:
        e = Path(extra).expanduser().resolve()
        if e.is_dir() and e != root and not root.is_relative_to(e):
            out.append(e)
    return list(dict.fromkeys(out))


def _json_strings(doc):
    if isinstance(doc, str):
        yield doc
    elif isinstance(doc, dict):
        for v in doc.values():
            yield from _json_strings(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from _json_strings(v)


def _load_json(path, limit=8 * 1024 * 1024):
    try:
        if path.stat().st_size > limit:
            return None
        return json.loads(path.read_text())
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def _resolve_ref(s, base, root):
    """Paths a JSON string may name: absolute, relative to the JSON's folder, or to the production root."""
    if not isinstance(s, str) or not s or len(s) > 1024 or "\n" in s:
        return []
    if s.lower().startswith("file://"):
        s = V._decode_reference(s)[1] or ""
    out = []
    cands = [Path(s)] if s.startswith("/") else [base / s, root / s] if ("/" in s or "." in s) else []
    for c in cands:
        if os.path.lexists(c):
            out.append(Path(os.path.normpath(c)))
    return out


def _rel_in(root, p):
    try:
        return posix(Path(os.path.normpath(p)).relative_to(root))
    except ValueError:
        return None


def _spec_outputs(doc):
    """File names a graphics package spec says it produced."""
    out = []
    for key in ("graphics_layers", "photos", "renders", "outputs"):
        for item in doc.get(key) or []:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, dict):
                out.extend(v for k, v in item.items() if k in ("file", "output", "render", "path") and isinstance(v, str))
    return out


def load_versions(root):
    p = root / VERSIONS_FILE
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text())
    except ValueError as e:
        raise Refused(f"{p} is not valid JSON ({e}); fix it or move it aside")
    if doc.get("kind") != VERSIONS_KIND or not isinstance(doc.get("films"), dict):
        raise Refused(f"{p} is not a versions record (kind {VERSIONS_KIND!r} expected)")
    return doc


def metadata_records(root, files, film=None, versions=None):
    """What the production's own metadata says about versions. Each record: source, version, film text, outputs
    (rels it attributes to that version), inputs (path keys it depends on), folders (whole build folders)."""
    records = []
    for rel in sorted(files):
        low = rel.casefold()
        if not low.endswith(".json") or low.startswith(CLEANUP_DIR):
            continue
        p = root / rel
        base = p.parent
        name = Path(rel).name
        if name.casefold().endswith(".plan.json"):
            doc = _load_json(p)
            if not isinstance(doc, dict):
                continue
            stem = name[:-len(".plan.json")]
            ver = version_num(doc.get("version")) or version_num(doc.get("name")) or version_num(stem)
            rec = {"source": rel, "kind": "build plan", "version": ver, "film": f"{doc.get('name', '')} {stem}",
                   "outputs": set(), "inputs": set(), "folders": set()}
            # outputs are only what the plan declares it produced: edit_build.py's own files (<name>.xml,
            # .edl.md, .native.json beside <name>.plan.json) and paths listed under outputs/produced/renders/stills.
            # Everything else a plan names is an input (a dependency), never an output; a folder's name counts for
            # nothing.
            for suffix in BUILD_OUTPUTS:
                sib = _rel_in(root, base / (stem + suffix))
                if sib in files:
                    rec["outputs"].add(sib)
            produced = set()
            for key in PLAN_OUTPUT_KEYS:
                for s in _json_strings(doc.get(key) or []):
                    for q in _resolve_ref(s, base, root):
                        r = _rel_in(root, q)
                        if r in files:
                            rec["outputs"].add(r)
                            produced |= keys_of(q)
            for s in _json_strings({k: v for k, v in doc.items() if k not in PLAN_OUTPUT_KEYS}):
                for q in _resolve_ref(s, base, root):
                    rec["inputs"] |= keys_of(q)
            for o in list(rec["outputs"]):          # a path the plan also uses as an input is a dependency
                if keys_of(root / o) & rec["inputs"] and o != rel:
                    rec["outputs"].discard(o)
            records.append(rec)
            continue
        if name.casefold().endswith(DERIVED_SUFFIX):
            doc = _load_json(p)
            if not isinstance(doc, dict) or doc.get("kind") != DERIVED_KIND:
                continue
            # an Adobe-generated asset (After Effects, Photoshop, ...): <output>.splice87.json. Its version comes
            # from `version`; outputs follow their deliverable; editable_sources and inputs are editable material.
            rec = {"source": rel, "kind": "derived asset", "version": version_num(doc.get("version")),
                   "film": f"{doc.get('film', '')} {doc.get('name', '')}", "outputs": set(), "inputs": set(),
                   "folders": set(), "editable": set(), "editable_inputs": set(), "app": doc.get("app")}
            own = _rel_in(root, base / name[:-len(DERIVED_SUFFIX)])
            outs = list(doc.get("outputs") or []) + ([own] if own else [])
            for s_ in outs:
                for q in _resolve_ref(s_, root, root):
                    r = _rel_in(root, q)
                    if r in files:
                        rec["outputs"].add(r)
            for key, field in (("editable_sources", "editable"), ("inputs", "editable_inputs")):
                for s_ in _json_strings(doc.get(key) or []):
                    for q in _resolve_ref(s_, root, root):
                        rec["inputs"] |= keys_of(q)
                        r = _rel_in(root, q)
                        if r is not None:
                            rec[field].add(r)
            rec["outputs"] -= rec["editable"] | rec["editable_inputs"]
            records.append(rec)
            continue
        doc = None
        if name.casefold() == "package.json" or name.casefold().endswith(".spec.json"):
            doc = _load_json(p)
        if isinstance(doc, dict) and any(k in doc for k in ("graphics_layers", "photos", "renders", "outputs")):
            ver = (version_num(doc.get("version")) or version_num(doc.get("for_version"))
                   or version_num(doc.get("sequence")) or version_num(doc.get("name")))
            rec = {"source": rel, "kind": "graphics spec", "version": ver,
                   "film": f"{doc.get('name', '')} {doc.get('sequence', '')} {doc.get('film', '')}",
                   "outputs": set(), "inputs": set(), "folders": set()}
            produced = set()
            for s in _spec_outputs(doc):
                for q in _resolve_ref(s, base, root):
                    produced |= keys_of(q)
                    r = _rel_in(root, q)
                    if r in files:
                        rec["outputs"].add(r)
            for s in _json_strings(doc):
                for q in _resolve_ref(s, base, root):
                    if not (keys_of(q) & produced):
                        rec["inputs"] |= keys_of(q)
            records.append(rec)
    # export sidecars: <file>.json, <stem>.json, <stem>.qa.json beside the file or in its qa/ folder
    for rel in sorted(files):
        ext = Path(rel).suffix.lower()
        if ext not in VIDEO | AUDIO | STILL:
            continue
        p = root / rel
        for side in (p.parent / (p.name + ".json"), p.parent / (p.stem + ".json"), p.parent / (p.stem + ".qa.json"),
                     p.parent / "qa" / (p.stem + ".qa.json")):
            srel = _rel_in(root, side)
            if srel not in files:
                continue
            doc = _load_json(side)
            if not isinstance(doc, dict):
                continue
            ver = None
            for k in ("version", "sequence", "source_sequence", "film_version", "name"):
                ver = ver or version_num(doc.get(k))
            if ver is None:
                continue
            records.append({"source": srel, "kind": "sidecar", "version": ver,
                            "film": " ".join(str(doc.get(k, "")) for k in ("sequence", "name", "film", "title")),
                            "outputs": {rel}, "inputs": set(), "folders": set()})
    # versions.json: explicit artifacts per version
    for fkey, fdoc in ((versions or {}).get("films") or {}).items():
        for vkey, vdoc in ((fdoc or {}).get("versions") or {}).items():
            ver = version_num(vkey)
            rec = {"source": VERSIONS_FILE, "kind": "versions record", "version": ver,
                   "film": "" if fkey == "*" else fkey, "outputs": set(), "inputs": set(), "folders": set()}
            for a in (vdoc or {}).get("artifacts") or []:
                for q in _resolve_ref(a, root, root):
                    r = _rel_in(root, q)
                    if r is None:
                        continue
                    if q.is_dir() and not q.is_symlink():
                        rec["folders"].add(r)
                    elif r in files:
                        rec["outputs"].add(r)
            records.append(rec)
    return records


def delivery_paths(root, files):
    """Everything the delivery package names (files, and whole folders it names), as rels and keys."""
    p = root / "exports" / "delivery.json"
    rels, folders = set(), set()
    if not p.is_file():
        return rels, folders, False
    rels.add("exports/delivery.json")
    doc = _load_json(p)
    for s in _json_strings(doc or {}):
        for q in _resolve_ref(s, p.parent, root):
            r = _rel_in(root, q)
            if r is None:
                continue
            if q.is_dir() and not q.is_symlink():
                folders.add(r)
            else:
                rels.add(r)
    return rels, folders, doc is not None


def product_items(doc, rels, extras=()):
    """What a final-products archive holds, read from a delivery package: [{kind, roles, rel}] with kind film
    (platform exports, master), cover (the approved YouTube thumbnail and Instagram cover), extra (explicitly
    approved deliverables: the package's `extras` and --extra) or provenance (publication texts, credits, rights and
    licences, QA records, the package itself). Thumbnail options and editable sources are not final products.
    Paths are relative to the production root; `rels` are the files that exist. Returns (items, problems)."""
    items, problems = {}, []

    def add(kind, role, rel):
        if not isinstance(rel, str) or not rel.strip():
            return
        rel = posix(os.path.normpath(rel.strip()))
        if rel not in rels:
            problems.append(f"{role}: {rel} is named but missing")
            return
        it = items.setdefault(rel, {"kind": kind, "roles": [], "rel": rel})
        if role not in it["roles"]:
            it["roles"].append(role)
    for e in doc.get("exports") or []:
        if isinstance(e, dict):
            add("film", f"{e.get('platform') or 'platform'} export", e.get("file"))
            add("provenance", "QA record", e.get("qa"))
    add("film", "master", doc.get("master"))
    for key, role in (("youtube_thumbnail", "YouTube thumbnail"), ("reel_cover", "Instagram cover")):
        v = doc.get(key)
        if isinstance(v, dict):
            add("cover", role, v.get("file"))
    for k, v in sorted((doc.get("metadata") or {}).items()):
        add("provenance", f"publication {k}", v)
    for key in ("rights", "licenses", "licences", "credits", "provenance"):
        for v in _json_strings(doc.get(key) or []):
            add("provenance", key, v)
    for x in list(doc.get("extras") or []) + list(extras):
        rel = x if isinstance(x, str) else (x or {}).get("file")
        role = "approved extra" if isinstance(x, str) else (x or {}).get("role") or "approved extra"
        add("provenance" if Path(str(rel)).suffix.lower() in PROVENANCE_EXT else "extra", role, rel)
    add("provenance", "delivery package", "exports/delivery.json")
    for rel in sorted(rels):
        parts = [x.casefold() for x in Path(rel).parts]
        if parts[0] == ".film-editor" or rel in items:
            continue
        if Path(rel).suffix.lower() in PROVENANCE_EXT and any(x in PROVENANCE_PARTS for x in parts[:-1]):
            add("provenance", "rights or provenance record", rel)
    return list(items.values()), problems


def safe_name(name):
    name = re.sub(r"[/\\:\x00-\x1f]+", " ", str(name)).strip().lstrip(".").strip()
    return name or "Film"


def safe_collection(collection):
    """A collection may be nested ("01 - Film Library/Travel"): each segment is made safe on its own, so the slash
    keeps its meaning instead of being flattened into one folder name; empty, "." and ".." segments are dropped."""
    parts = [safe_name(s) for s in re.split(r"[/\\]+", str(collection)) if s.strip() not in ("", ".", "..")]
    return "/".join(parts) or "Films"


def products_layout(items, digest, size):
    """One canonical film folder: films, covers and extras at the top (original file names), provenance and
    licensing in a hidden `.provenance/records/` sidecar beside the manifest. Identical bytes are stored once (the
    entry lists every role and source). No data/ wrapper, no history. digest(rel) and size(rel) read the source."""
    order = {"film": 0, "cover": 1, "extra": 2, "provenance": 3}
    entries, by_sha, names = [], {}, set()
    collapsed = []
    for it in sorted(items, key=lambda i: (order[i["kind"]], i["rel"])):
        h = digest(it["rel"])
        if h in by_sha:
            e = by_sha[h]
            e["roles"] += [r for r in it["roles"] if r not in e["roles"]]
            e["sources"].append(it["rel"])
            collapsed.append({"source": it["rel"], "same_as": e["path"]})
            continue
        if it["kind"] == "provenance":
            dest = f"{V.PRODUCTS_SIDECAR}/records/{it['rel']}"
        else:
            base = Path(it["rel"]).name
            dest, n = base, 2
            while dest.casefold() in names:
                dest = f"{Path(base).stem} ({n}){Path(base).suffix}"
                n += 1
        names.add(dest.casefold())
        e = {"path": dest, "size": size(it["rel"]), "sha256": h, "kind": it["kind"], "roles": list(it["roles"]),
             "sources": [it["rel"]]}
        by_sha[h] = e
        entries.append(e)
    return entries, collapsed


def approval_facts(ldoc):
    approved = [h for h in ldoc.get("history") or [] if h.get("to") == "approved"]
    last = approved[-1] if approved else {}
    return {"approved_by": last.get("approved_by"), "approved_at": last.get("at"),
            "deliverable_sequences": list(ldoc.get("deliverables") or [])}


def _under(rel, folder):
    return rel == folder or rel.startswith(folder.rstrip("/") + "/")


def sequences_of(prproj):
    root = L._read_prproj(prproj)
    names = []
    for seq in (el for el in root.iter() if L._local(el.tag) == "Sequence"):
        name = next((c.text.strip() for c in seq if L._local(c.tag) == "Name" and c.text), None)
        if name:
            names.append(name)
    return list(dict.fromkeys(names))


# ---------------------------------------------------------------- classification

def creative_approval_keys(root, shared=()):
    """Use one dependency set for this production and the others already scanned."""
    from story_review import approval_inventory

    keys, problems = {}, []
    for project in (root, *shared):
        approvals, blocked = approval_inventory(project)
        problems.extend(f"{project.name}: {problem}" for problem in blocked)
        for record in approvals:
            for path in (record["record"], *(asset["path"] for asset in record["assets"])):
                for key in keys_of(project / path):
                    keys[key] = record["record"]
    return keys, problems

class Context:
    """Everything one classification needs; built fresh at plan time and again at apply time."""

    def __init__(self, root, pol, operation, profile, approved, keep, film, lifecycle_doc, versions, also_scan=(),
                 preservation=None):
        self.root, self.pol, self.operation, self.profile = root, pol, operation, profile
        self.preservation = preservation
        self.approved = set(approved)
        self.keep = set(keep)
        self.film = film.casefold() if film else None
        self.lifecycle = lifecycle_doc
        self.versions = versions
        self.cats = PROFILE_CATS["approve-version" if operation == "approve-version" else profile] if operation else set()
        self.blockers, self.uncertainties = [], []
        self.files, self.links = scan_files(root)
        related = list(other_productions(root, pol, also_scan))
        self.approved_artifacts, approval_problems = creative_approval_keys(root, related)
        self.blockers.extend(approval_problems)
        self.real_root = os.path.realpath(root)
        self.permanent = {x.casefold() for x in S.config(root).get("permanent_dirs") or []}
        self.refs = {}       # references from every project that stays, here and in every other production
        # independent editor projects (MLT, Kdenlive, FableCut): their media inventory protects what they reference;
        # one that cannot be read (or a symlinked project or store) leaves its dependencies unknown and blocks
        self.independent_projects, self.independent_missing = [], {}
        if os.path.lexists(root / INDEPENDENT_DIR):          # the build store: every project its pointers reach
            keys, parsed, err, missing = independent_refs(root / INDEPENDENT_DIR)
            if not parsed:
                _unverified(self.blockers, None, err)
            if missing:
                self.independent_missing[INDEPENDENT_DIR] = missing
            for k in keys:
                self.refs.setdefault(k, set()).add(INDEPENDENT_DIR)
        for link in self.links:
            if independent_project_artifact(link["path"]):
                _unverified(self.blockers, None, f"{link['path']} is a symlink")
        for rel in sorted(r for r in self.files if independent_project_artifact(r) and fold(r) != INDEPENDENT_DIR):
            keys, parsed, err, missing = independent_refs(root / rel)
            if not parsed:
                _unverified(self.blockers, None, err)
                continue
            self.independent_projects.append(rel)
            if missing:
                self.independent_missing[rel] = missing
            for k in keys:
                self.refs.setdefault(k, set()).add(rel)
        if os.path.lexists(root / ".film-editor" / "commissions"):   # delegated animation work (commission.py)
            import commission
            try:
                for k in commission_reference_keys(root):
                    self.refs.setdefault(k, set()).add("commission records")
            except (commission.Refused, OSError, KeyError, TypeError) as e:
                self.blockers.append(f"cannot read the commission records: {e}")
        # Premiere projects of this production: main projects and auto-saves/backups
        self.projects, self.main_projects, self.backups, self.retention_copies = project_classes(self.files, self.root)
        newest = max(self.backups, key=lambda r: self.files[r]["mtime_ns"], default=None)
        self.candidate_projects = set()
        if "project-backup" in self.cats:
            self.candidate_projects |= {r for r in self.backups if r != newest}
        if "editable-project" in self.cats:
            self.candidate_projects |= set(self.projects) - self.retention_copies
        self.newest_backup = newest
        for rel in self.projects:
            if rel in self.candidate_projects:
                continue
            keys, parsed, err = project_refs(self.root / rel)
            if not parsed:
                self.blockers.append(f"cannot read the Premiere project {rel} ({err}): its references are unknown")
            for k in keys:
                self.refs.setdefault(k, set()).add(rel)
        self.other_projects = []
        for prod in related:
            try:
                found = list(project_files(prod))
            except Refused as e:
                self.blockers.append(f"cannot scan {prod.name} for shared media: {e}")
                continue
            for pj in found:
                if independent_project_artifact(pj.relative_to(prod)):
                    keys, parsed, err, _ = independent_refs(pj)
                    if not parsed:
                        _unverified(self.blockers, prod.name, err)
                    for k in keys:
                        self.refs.setdefault(k, set()).add(f"{prod.name}: {pj.name}")
                    continue
                keys, parsed, err = project_refs(pj)
                st = pj.stat()
                self.other_projects.append({"path": str(pj), "mtime_ns": st.st_mtime_ns, "size": st.st_size})
                if not parsed and not keys:
                    self.blockers.append(f"cannot read {pj} (another production) to check shared media ({err})")
                for k in keys:
                    self.refs.setdefault(k, set()).add(f"{prod.name}: {pj.name}")
        for link in self.links:                 # a link inside the production keeps its target
            if link["inside"]:
                for k in keys_of(link["resolved"]):
                    self.refs.setdefault(k, set()).add(f"symlink {link['path']}")
        self.delivery, self.delivery_folders, self.has_delivery = delivery_paths(root, self.files)
        # what the final-products profile keeps: the delivery package's final films, covers, extras, provenance
        self.final_items, self.final_problems = [], []
        if self.has_delivery:
            ddoc = _load_json(root / "exports" / "delivery.json")
            if isinstance(ddoc, dict):
                self.final_items, self.final_problems = product_items(ddoc, set(self.files))
        self.final_set = {i["rel"] for i in self.final_items}
        self.records = metadata_records(root, self.files, film, versions)
        self._bind_records()

    def _bind_records(self):
        """Everything derived from the records AND the approved/keep sets (what is retained, attribution, editable
        material). Separate so one scan can serve several approved sets (`for_approved`)."""
        root = self.root
        self.retained_keys, self.retained_inputs = {}, {}
        for rec in self.records:
            rec["retained"] = self.record_retained(rec)
            if rec["retained"]:
                for k in rec["inputs"]:
                    self.retained_keys.setdefault(k, set()).add(rec["source"])
                    self.retained_inputs.setdefault(k, set()).add(rec["source"])
                for o in rec["outputs"]:
                    for k in keys_of(root / o):
                        self.retained_keys.setdefault(k, set()).add(rec["source"])
        self.attrib = {}
        for rec in self.records:
            for o in rec["outputs"]:
                self.attrib.setdefault(o, []).append(rec)
        self.folder_records = [(f, rec) for rec in self.records for f in rec["folders"]]
        # editable sources (.aep, .psd, ...) of Adobe-generated assets and their derived inputs, every version.
        # Only a recognised editable format named by a sidecar whose output exists, or an input that metadata itself
        # attributes as a derived output, counts; anything else a sidecar names keeps its own classification (an
        # original stays an original).
        self.adobe_editable = {}
        for rec in self.records:
            if rec.get("kind") != "derived asset" or not rec["outputs"]:
                continue
            for r in rec.get("editable", ()):
                if Path(r).suffix.lower() in EDITABLE_EXT:
                    self.adobe_editable.setdefault(r, f"editable source of {rec['source']}")
            for r in rec.get("editable_inputs", ()):
                if r in self.attrib:
                    self.adobe_editable.setdefault(r, f"derived input of {rec['source']}")

    def for_approved(self, approved, keep=(), operation=None):
        """The same scan (files, project references, other productions, records parsed once) judged against another
        approved/keep set: records are copied, then retention and attribution are bound again. Same decisions as a
        Context built from scratch with these sets."""
        c = copy.copy(self)
        c.approved, c.keep = set(approved), set(keep)
        if operation is not None:
            c.operation = operation
            c.cats = PROFILE_CATS["approve-version" if operation == "approve-version" else self.profile]
        c.blockers, c.uncertainties = list(self.blockers), list(self.uncertainties)
        c.records = [dict(r) for r in self.records]
        c._bind_records()
        return c

    # -- versions
    def film_matches(self, text):
        return self.film is None or self.film in str(text or "").casefold()

    def version_retained(self, v):
        if v is None:
            return True
        if v in self.approved or v in self.keep:
            return True
        if self.operation == "approve-version":
            return v > max(self.approved)          # newer work in progress is never superseded by an approval
        return not self.approved                   # no recorded approval: nothing is superseded

    def record_retained(self, rec):
        if not self.film_matches(rec["film"]) and rec["source"] != VERSIONS_FILE:
            return True                            # another film's record
        return self.version_retained(rec["version"])

    # -- per file
    def referenced(self, rel):
        keys = keys_of(self.root / rel)
        by = set()
        for k in keys:
            by |= self.refs.get(k, set())
        return sorted(by)

    def retained_ref(self, rel, inputs_only=False):
        keys = keys_of(self.root / rel)
        table = self.retained_inputs if inputs_only else self.retained_keys
        by = set()
        for k in keys:
            by |= table.get(k, set())
        return sorted(by)

    def attribution(self, rel):
        recs = list(self.attrib.get(rel, []))
        recs += [rec for f, rec in self.folder_records if _under(rel, f)]
        if not recs:
            return None, [], None
        versions = {r["version"] for r in recs}
        sources = sorted({r["source"] for r in recs})
        if len(versions) != 1 or None in versions:
            return None, sources, f"metadata disagrees about its version ({', '.join(sorted(map(str, versions)))})"
        v = versions.pop()
        token = version_num(Path(rel).name)
        if token is not None and token != v:
            return None, sources, f"its name says {vlabel(token)} but its metadata says {vlabel(v)}"
        if any(r["retained"] for r in recs):
            return v, sources, "retained"
        return v, sources, None

    def is_source(self, rel):
        parts = Path(rel).parts
        top = parts[0]
        if S.SOURCE_DIR_RE.match(top) or top.casefold() in self.permanent:
            return True
        return any(p.casefold() in SOURCE_PARTS for p in parts[:-1])

    def classify(self, rel):
        """(class, category or None, reason, version)."""
        info = self.files[rel]
        p = Path(rel)
        ext = p.suffix.lower()
        low = rel.casefold()
        parts = [x.casefold() for x in p.parts]
        if in_retention(rel):
            return RECORD, None, "native retention record or pre-retention project copy (removed only by native_retention.py prune)", None
        if self.approved_artifacts:
            records = sorted(self.approved_artifacts[key] for key in keys_of(self.root / rel)
                             if key in self.approved_artifacts)
            if records:
                return REQUIRED, None, f"exact creative approval recorded in {records[0]}", None
        if ext in ARCHIVES or low.endswith(".tar.gz"):
            return self.original(rel, "archive file")
        if ext in CAMERA:
            return self.original(rel, "camera original")
        if self.is_source(rel):
            return self.original(rel, "in a source folder")
        if ext == ".prproj":
            if rel in self.candidate_projects:
                if is_autosave(rel) and "delivery-working" in self.cats:
                    return REDUNDANT, "editable-project", "Premiere auto-save or backup (final products only)", None
                if is_autosave(rel):
                    return REDUNDANT, "project-backup", "older Premiere auto-save or backup (the newest is kept)", None
                return REDUNDANT, "editable-project", "editable project: removed only by the playback profile", None
            if is_autosave(rel):
                return RECORD, None, "Premiere auto-save or backup", None
            return REQUIRED, None, "the editable Premiere project", None
        working = "delivery-working" in self.cats and rel not in self.final_set and ext not in PROVENANCE_EXT
        if rel in self.delivery or any(_under(rel, f) for f in self.delivery_folders):
            if working:
                return REDUNDANT, "delivery-working", "thumbnail or cover option or editable source: not a final product", None
            if rel in self.final_set:
                return DELIVERABLE, None, "final product named by the delivery package (exports/delivery.json)", None
            return DELIVERABLE, None, "named by the delivery package (exports/delivery.json)", None
        if parts[0] == "exports" and len(parts) > 1 and parts[1] in ("publication", "thumbnails", "qa"):
            if working and parts[1] == "thumbnails":
                return REDUNDANT, "delivery-working", "thumbnail or cover option not named as final: not a final product", None
            return DELIVERABLE, None, "publication asset or QA record", None
        by = self.referenced(rel)
        if by:
            other = [b for b in by if ":" in b and not b.startswith("symlink")]
            why = ("used by another production (shared media): " if other else "referenced by ") + ", ".join(by[:3])
            return REQUIRED, None, why, None
        if rel in self.adobe_editable:
            # originals were classified above (an original input stays unless verifiably preserved)
            if "editable-project" in self.cats:
                return REDUNDANT, "editable-project", \
                    f"{self.adobe_editable[rel]} (Adobe editable material): removing it ends re-editing", None
            return REQUIRED, None, f"{self.adobe_editable[rel]}: editable material, kept by this profile", None
        playback = "project-dependency" in self.cats
        # playback removes the retained version's own outputs, never what its plans and specs use
        kept_by = self.retained_ref(rel, inputs_only=playback)
        if kept_by:
            return REQUIRED, None, "used by retained metadata: " + ", ".join(kept_by[:3]), None
        if parts[0] == ".film-editor":
            if len(parts) > 2 and parts[1] in SKILL_CACHES:
                return REDUNDANT, "cache-temp", f"skill cache (.film-editor/{parts[1]}), regenerable", None
            if len(parts) > 2 and parts[1] == "analysis" and "discovery" in self.cats:
                return REDUNDANT, "discovery", "footage analysis, regenerable with analyze_footage.py", None
            return RECORD, None, "production metadata, QA or provenance record", None
        if "__pycache__" in parts or any(x in PREMIERE_PREVIEWS for x in parts[:-1]):
            return REDUNDANT, "cache-temp", "regenerable cache or Premiere render preview", None
        if len(parts) > 2 and parts[0] == "editing" and parts[1] in ("scratch", "scratchpad", "tmp") \
                and "discovery" in self.cats and ext not in TEXT:
            return REDUNDANT, "discovery", "editing scratchpad render", None
        v, sources, note = self.attribution(rel)
        text = ext in TEXT and not low.endswith(BUILD_OUTPUTS)
        if note and note != "retained":
            return UNKNOWN, None, note, None
        if v is not None and note == "retained" and not self.approved:
            return RECORD, None, f"belongs to {vlabel(v)} ({sources[0]}); no approved version recorded yet", v
        if v is not None and note == "retained":
            if playback and not text and parts[0] != "exports" and \
                    (ext in VIDEO | AUDIO | STILL or low.endswith(BUILD_OUTPUTS)):
                return REDUNDANT, "project-dependency", \
                    f"working media of retained {vlabel(v)}: the playback profile keeps only deliverables", v
            if parts[0] == "exports":
                return DELIVERABLE, None, f"export of retained version {vlabel(v)} ({sources[0]})", v
            return REQUIRED, None, f"belongs to retained version {vlabel(v)} ({sources[0]})", v
        if v is not None:
            if text:
                return self.text_class(rel, f"record of superseded {vlabel(v)}, kept (text)"), None, \
                    f"record of superseded {vlabel(v)}, kept (text)", v
            if ext in VIDEO | AUDIO | STILL or low.endswith(BUILD_OUTPUTS):
                return REDUNDANT, category_of(rel), f"{vlabel(v)} is superseded ({', '.join(sources[:2])})", v
            return UNKNOWN, None, f"attributed to {vlabel(v)} but not a regenerable kind", v
        if text:
            return self.text_class(rel, "document or record"), None, "document or record", None
        token = version_num(p.name)
        hint = f" (its name suggests {vlabel(token)}, but no metadata says so)" if token is not None else ""
        if ext in STILL | AUDIO | VIDEO and parts[0] != "exports":
            return self.original(rel, "media without derivation metadata: treated as an original" + hint)
        return UNKNOWN, None, "no metadata attributes it to a version" + hint, None

    def original(self, rel, what):
        """An irreplaceable original stays unless the final-products profile finds its preservation elsewhere
        VERIFIED now: a verified vault envelope copy, or a recorded second independent copy re-hashed. Apple Photos
        evidence is never enough alone."""
        if "preserved-original" in self.cats and self.preservation is not None and rel not in self.final_set:
            ev = self.preservation.evidence(rel, self.files[rel])
            if ev:
                by = self.referenced(rel)
                if by:
                    return ORIGINAL, None, f"{what}: has a verified copy but is still used by {', '.join(by[:3])}", None
                return REDUNDANT, "preserved-original", f"{what}: verified copy elsewhere ({ev['evidence']})", None
        return ORIGINAL, None, f"{what}: never removed" if ":" not in what else what, None

    def text_class(self, rel, _why):
        low = rel.casefold()
        if Path(rel).suffix.lower() in TEXT and (self.files[rel]["size"] <= CONTRIB_MAX) and \
                (low.startswith(("editing/experiments/", "graphics/", "editing/motion", "editing/art"))
                 or any(h in Path(low).name for h in CONTRIB_HINTS)):
            return CONTRIBUTION
        return RECORD

    def classify_all(self):
        out = {}
        for rel in sorted(self.files):
            cls, cat, why, v = self.classify(rel)
            if cls == REDUNDANT and cat not in self.cats:
                cls = REQUIRED if cat in ("editable-project", "project-dependency") else RECORD
                why, cat = f"{why}; not removed by this profile", None
            out[rel] = {"class": cls, "category": cat, "reason": why, "version": vlabel(v)}
        return out


def category_of(rel):
    p = Path(rel)
    parts = [x.casefold() for x in p.parts]
    ext = p.suffix.lower()
    if parts[0] == "exports":
        return "superseded-export"
    if rel.casefold().endswith(BUILD_OUTPUTS) or any(x.startswith("build") for x in parts[:-1]):
        return "superseded-build"
    if any(x in ("experiments", "experiment") for x in parts[:-1]):
        return "experiment"
    if any(x in ("graphics", "motion", "renders") for x in parts[:-1]) and ext in VIDEO | STILL:
        return "graphics-render"
    if ext in AUDIO:
        return "audio-intermediate"
    if ext in STILL:
        return "superseded-composition"
    return "superseded-render"


# ---------------------------------------------------------------- versions record

def resolve_versions(root, operation, version, keep, film, ldoc, versions):
    """(approved version numbers, keep numbers, film key, notes)."""
    fkey = film or "*"
    fdoc = ((versions or {}).get("films") or {}).get(fkey) or {}
    notes = []
    approved = set()
    if version:
        n = version_num(version)
        if n is None:
            raise Refused(f"--version {version!r} is not a version (v04)")
        approved.add(n)
    elif operation == "closeout":
        n = version_num(fdoc.get("final")) or version_num(fdoc.get("approved"))
        if n is not None:
            approved.add(n)
            notes.append(f"approved version from {VERSIONS_FILE}: {vlabel(n)}")
        else:
            for seq in ldoc.get("deliverables") or []:
                if film and film.casefold() not in seq.casefold():
                    continue
                n = version_num(seq)
                if n is not None:
                    approved.add(n)
            if approved:
                notes.append("approved versions from the lifecycle deliverables: "
                             + ", ".join(vlabel(n) for n in sorted(approved)))
    else:
        raise Refused("approve-version needs --version (the version the director approved, e.g. v04)")
    keeps = {version_num(k) for k in keep}
    if None in keeps:
        raise Refused("--keep takes versions such as v02")
    keeps |= {version_num(k) for k in fdoc.get("keep") or [] if version_num(k) is not None}
    return approved, keeps, fkey, notes


@contextlib.contextmanager
def versions_locked(root):
    """Exclusive lock for every read-modify-write of versions.json (an approval here, a validation in retention.py)."""
    import fcntl
    d = Path(root) / ".film-editor"
    d.mkdir(parents=True, exist_ok=True)
    fd = os.open(d, os.O_RDONLY)                    # the folder is the lock: no stray file
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def record_versions(root, plan):
    with versions_locked(root):
        _record_versions(root, plan)


def _record_versions(root, plan):
    p = root / VERSIONS_FILE
    doc = load_versions(root) or {"schema": SCHEMA, "kind": VERSIONS_KIND, "films": {}}
    fdoc = doc["films"].setdefault(plan["film_key"], {})
    entry = {"at": now(), "operation": plan["operation"], "plan_id": plan["plan_id"], "by": plan.get("by"),
             "version": plan["approved_version"], "keep": plan["keep"], "profile": plan.get("profile")}
    if plan["operation"] == "approve-version":
        fdoc["approved"] = plan["approved_version"]
    else:
        fdoc["final"] = plan["approved_version"]
    fdoc["keep"] = sorted(set(fdoc.get("keep") or []) | set(plan["keep"]))
    hist = fdoc.setdefault("history", [])
    if not any(h.get("plan_id") == plan["plan_id"] for h in hist):
        hist.append(entry)
    L.write_atomic(p, doc)


# ---------------------------------------------------------------- vault (only when configured)

def vault_check(ldoc, vault_config=None, inspector=None):
    """(state, manifest doc or None): the production's recorded vault envelope, every file re-hashed now."""
    cfg = Path(vault_config) if vault_config else S.home_dir() / "vault.json"
    if not cfg.is_file():
        return {"configured": False, "used": False, "status": "no Film Vault configured (not needed)"}, None
    archive = ldoc.get("archive")
    if not archive:
        return {"configured": True, "used": False, "status": "no vault archive recorded for this production"}, None
    try:
        vault = V.Vault(cfg, inspector=inspector)
        vroot, _ = vault.connected()
        folder, doc = vault.load_manifest(vroot, archive)
        if doc.get("status") != "verified":
            raise V.VaultError("the archive is not marked verified")
        vault.verify_files(folder, doc)
        return {"configured": True, "used": True, "status": "verified", "archive": archive,
                "manifest_sha256": V.sha256(folder / "manifest.json"), "file_count": doc.get("file_count"),
                "verified_at": now()}, doc
    except (V.VaultError, OSError, ValueError, KeyError) as e:
        return {"configured": True, "used": False, "archive": archive, "status": f"not verified: {e}"}, None


def vault_state(ldoc, vault_config=None, inspector=None):
    return vault_check(ldoc, vault_config, inspector)[0]


# ---------------------------------------------------------------- preservation of originals (final-products)

def device_of(path):
    """The device a path lives on (a hook: tests simulate a second volume)."""
    return os.stat(path).st_dev


def load_preservation(root):
    p = root / PRESERVATION_FILE
    if not p.is_file() or p.is_symlink():
        return {}
    doc = _load_json(p)
    if not isinstance(doc, dict) or doc.get("kind") != PRESERVATION_KIND or not isinstance(doc.get("copies"), dict):
        raise Refused(f"{p} is not a preservation record (kind {PRESERVATION_KIND!r}); fix it or move it aside")
    return doc["copies"]


class Preservation:
    """Where an original is verifiably preserved elsewhere. Only two kinds count: a copy in the production's
    verified vault envelope (same path or same content; the envelope was re-hashed when this was built), or a
    recorded second independent copy on another volume, re-hashed now. Apple Photos evidence never counts."""

    def __init__(self, root, vault_doc=None, vault_archive=None, copies=None):
        self.root, self.vault_archive = root, vault_archive
        self.by_path, self.by_sha, self.sizes = {}, set(), set()
        for e in (vault_doc or {}).get("entries") or []:
            self.by_path[e["path"]] = e
            self.by_sha.add(e["sha256"])
            self.sizes.add(e["size"])
        self.copies = copies or {}
        self.hashes, self.found = {}, {}

    def digest(self, rel):
        if rel not in self.hashes:
            self.hashes[rel] = V.sha256(self.root / rel)
        return self.hashes[rel]

    def evidence(self, rel, info):
        if rel in self.found:
            return self.found[rel]
        ev = None
        if info["size"] in self.sizes:
            h = self.digest(rel)
            e = self.by_path.get(rel)
            if e and e["sha256"] == h and e["size"] == info["size"]:
                ev = {"evidence": VAULT_COPY, "where": f"{self.vault_archive}: data/{rel}", "sha256": h}
            elif h in self.by_sha:
                ev = {"evidence": VAULT_COPY, "where": f"{self.vault_archive} (same content)", "sha256": h}
        if ev is None and rel in self.copies:
            ev = self.second_copy(rel, info)
        self.found[rel] = ev
        return ev

    def second_copy(self, rel, info):
        rec = self.copies.get(rel) or {}
        try:
            copy = Path(rec.get("copy") or "")
            if not copy.is_absolute() or copy.is_symlink() or not copy.is_file():
                return None
            if independence_problem(self.root, self.root / rel, copy):
                return None
            if copy.stat().st_size != info["size"]:
                return None
            h = self.digest(rel)
            if rec.get("sha256") != h or V.sha256(copy) != h:
                return None
        except OSError:
            return None
        return {"evidence": SECOND_COPY, "where": str(copy), "sha256": h, "recorded_at": rec.get("recorded_at")}


def independence_problem(root, original, copy):
    """Why `copy` is not an independent copy of `original`, or None."""
    real = fold(os.path.realpath(copy))
    if real == fold(os.path.realpath(root)) or real.startswith(fold(os.path.realpath(root)) + "/"):
        return "the copy lies inside the production"
    a, b = os.stat(original), os.stat(copy)
    if (a.st_ino, a.st_dev) == (b.st_ino, b.st_dev):
        return "the copy is the same file (a hard link)"
    if device_of(copy) == device_of(original):
        return "the copy is on the same volume as the original (not independent)"
    return None


def record_copy(project, rel, copy, by=None, pol=None):
    """Record a second independent copy of one original (evidence `second-independent-copy`): both files are
    hashed now and must match; the copy must be on another volume, outside the production. The final-products
    closeout re-hashes the copy at plan and at apply."""
    pol = pol if pol is not None else S.load_policy()
    root = production_root(project, pol)
    rel = posix(rel)
    try:
        V.safe_relative(rel)
    except V.VaultError as e:
        raise Refused(str(e))
    src = root / rel
    if has_symlink_component(root, rel) or not src.is_file():
        raise Refused(f"{rel} is not a regular file of the production")
    copy = Path(copy).expanduser()
    if not copy.is_absolute() or copy.is_symlink() or not copy.is_file():
        raise Refused(f"--copy {copy} must be an existing regular file, given as an absolute path (not a symlink)")
    why = independence_problem(root, src, copy)
    if why:
        raise Refused(f"not recorded: {why}")
    h = V.sha256(src)
    if copy.stat().st_size != src.stat().st_size or V.sha256(copy) != h:
        raise Refused(f"not recorded: {copy} differs from {rel} (size or SHA-256)")
    p = root / PRESERVATION_FILE
    doc = _load_json(p) if p.is_file() else None
    if not isinstance(doc, dict) or doc.get("kind") != PRESERVATION_KIND:
        if p.exists():
            raise Refused(f"{p} is not a preservation record; fix it or move it aside")
        doc = {"schema": SCHEMA, "kind": PRESERVATION_KIND, "copies": {}}
    doc["copies"][rel] = {"evidence": SECOND_COPY, "copy": str(copy), "sha256": h, "size": src.stat().st_size,
                          "recorded_at": now(), "by": by}
    L.write_atomic(p, doc)
    return {"recorded": rel, "evidence": SECOND_COPY, "copy": str(copy), "sha256": h}


def preservation_for(root, profile, vstate, vdoc):
    if profile != "final-products":
        return None
    return Preservation(root, vdoc if vstate.get("used") else None, vstate.get("archive"), load_preservation(root))


# ---------------------------------------------------------------- plan

def plan_dir(root, plan_id):
    if not re.fullmatch(r"[0-9TZ]+-[0-9a-f]{6}", str(plan_id)):
        raise Refused(f"not a plan id: {plan_id!r}")
    return root / CLEANUP_DIR / plan_id


def keys_dir():
    return S.home_dir() / "cleanup-keys"


def lifecycle_doc(root):
    try:
        return L.load(root)
    except L.Refused as e:
        raise Refused(str(e))


def tracked_state(ctx):
    """What must not change between plan and apply: this production's projects and build plans, the delivery
    package, and every project of the other productions scanned."""
    watch = [r for r in ctx.files if r.lower().endswith((".prproj", ".plan.json"))] + \
        [r for r in ("exports/delivery.json",) if r in ctx.files]
    return {"files": {r: [ctx.files[r]["size"], ctx.files[r]["mtime_ns"], ctx.files[r]["inode"]] for r in sorted(watch)},
            "other_projects": {o["path"]: [o["size"], o["mtime_ns"]] for o in ctx.other_projects}}


def make_plan(project, operation, version=None, keep=(), film=None, profile=DEFAULT_PROFILE, by=None, pol=None,
              vault_config=None, inspector=None, also_scan=()):
    """Inventory and classify; write plan.json and summary.md. Changes nothing else."""
    pol = pol if pol is not None else S.load_policy()
    started_ns = time.time_ns()
    root = production_root(project, pol)
    if operation == "approve-version":
        allowed, profile = ("active", "editing", "review", "approved"), None
    elif operation == "closeout":
        if profile not in PROFILES:
            raise Refused(f"unknown profile {profile!r}; profiles: {', '.join(PROFILES)}")
        allowed = ("approved", "local-cleanup")
    else:
        raise Refused(f"unknown operation {operation!r}")
    try:
        L.gate(root, allowed, f"cleanup {operation}", pol)
    except L.Refused as e:
        raise Refused(str(e))
    ldoc = lifecycle_doc(root)
    versions = load_versions(root)
    approved, keeps, fkey, notes = resolve_versions(root, operation, version, keep, film, ldoc, versions)
    vstate, vdoc = vault_check(ldoc, vault_config, inspector) if operation == "closeout" else \
        ({"configured": None, "used": False, "status": "not used by version cleanup"}, None)
    ctx = Context(root, pol, operation, profile, approved, keeps, film, ldoc, versions, also_scan,
                  preservation=preservation_for(root, profile, vstate, vdoc))
    ctx.uncertainties += notes
    if operation == "closeout" and not approved:
        ctx.blockers.append("no approved version is recorded (versions.json or lifecycle deliverables): pass --version")
    if profile == "final-products" and operation == "closeout":
        if not ctx.has_delivery:
            ctx.blockers.append("no delivery package (exports/delivery.json): the final products cannot be identified")
        elif not any(i["kind"] == "film" for i in ctx.final_items):
            ctx.blockers.append("the delivery package names no final film (exports[].file or master)")
        ctx.blockers += [f"delivery package: {x}" for x in ctx.final_problems]
    classes = ctx.classify_all()
    candidates = []
    for rel, c in classes.items():
        if c["class"] != REDUNDANT:
            continue
        info = ctx.files[rel]
        digest = (ctx.preservation.hashes.get(rel) if ctx.preservation else None) or V.sha256(root / rel)
        st = os.lstat(root / rel)
        if [st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino, st.st_dev] != signature(info):
            ctx.uncertainties.append(f"{rel} changed while it was being read; not proposed")
            continue
        cand = {**info, "category": c["category"], "reason": c["reason"], "version": c["version"], "sha256": digest}
        if c["category"] == "preserved-original":
            cand["preserved_by"] = ctx.preservation.found.get(rel)
        candidates.append(cand)
    protected = {}
    for rel, c in classes.items():
        if c["class"] == REDUNDANT:
            continue
        b = protected.setdefault(c["class"], {"count": 0, "bytes": 0})
        b["count"] += 1
        b["bytes"] += ctx.files[rel]["size"]
    unknown = [{"path": r, "reason": c["reason"]} for r, c in classes.items() if c["class"] == UNKNOWN]
    # Premiere consolidation: sequences of non-retained versions (never removed offline)
    premiere_actions, retained_sequences, offline_before, exclusive = [], {}, [], {"files": 0, "bytes": 0}
    if operation == "approve-version" or profile == "final-cut":
        for rel in ctx.main_projects:
            try:
                names = sequences_of(root / rel)
            except Exception as e:  # noqa: BLE001 - any parse failure blocks the plan
                ctx.blockers.append(f"cannot list the sequences of {rel} ({type(e).__name__}: {e})")
                continue
            keep_names, drop = [], []
            deliverables = set(ldoc.get("deliverables") or [])
            for n in names:
                v = version_num(n)
                if n in deliverables or ("APPROVED" in n and operation == "approve-version") or v is None \
                        or not ctx.film_matches(n) or ctx.version_retained(v):
                    keep_names.append(n)
                    if v is None and n not in deliverables:
                        ctx.uncertainties.append(f"sequence {n!r} in {rel} has no version in its name: kept")
                else:
                    drop.append(n)
            retained_sequences[rel] = keep_names
            for n in drop:
                premiere_actions.append({"action": "remove_sequence", "project": rel, "sequence": n,
                                         "version": vlabel(version_num(n))})
            if drop:
                kept_media = {p for items in L.sequence_media(root / rel, set(keep_names)).values()
                              for m in items for p in m["paths"]}
                drop_media = {p for items in L.sequence_media(root / rel, set(drop)).values()
                              for m in items for p in m["paths"]}
                for p in sorted(drop_media - kept_media):
                    r = _rel_in(root, Path(os.path.realpath(p)))
                    if r in classes and classes[r]["class"] not in (ORIGINAL, DELIVERABLE):
                        exclusive["files"] += 1
                        exclusive["bytes"] += ctx.files[r]["size"]
            for items in L.sequence_media(root / rel, set(keep_names)).values():
                for m in items:
                    offline_before += [p for p in m["paths"] if not os.path.exists(p)]
    elif profile == "full":
        for rel in ctx.main_projects:
            try:
                retained_sequences[rel] = sequences_of(root / rel)
                for items in L.sequence_media(root / rel, set(retained_sequences[rel])).values():
                    for m in items:
                        offline_before += [p for p in m["paths"] if not os.path.exists(p)]
            except Exception as e:  # noqa: BLE001
                ctx.blockers.append(f"cannot list the sequences of {rel} ({type(e).__name__}: {e})")
    deliverables = []
    for rel, c in classes.items():
        if c["class"] == DELIVERABLE and Path(rel).suffix.lower() in VIDEO | AUDIO | STILL | {".json", ".md", ".txt"}:
            deliverables.append({"path": rel, "size": ctx.files[rel]["size"], "sha256": V.sha256(root / rel)})
    contributions = []
    if operation == "closeout" and profile in ("final-cut", "playback", "final-products"):
        contributions = [{"path": r, "size": ctx.files[r]["size"]} for r, c in classes.items() if c["class"] == CONTRIBUTION]
    if operation == "closeout" and vstate["configured"] and not vstate["used"]:
        ctx.uncertainties.append(f"vault: {vstate['status']}; originals stay local")
    editable = [c for c in candidates if c["category"] in EDITABLE_CATS or c["path"].lower().endswith(".prproj")]
    second = profile == "playback" or (profile == "final-products" and bool(editable))
    final_products = None
    if profile == "final-products" and operation == "closeout":
        final_products = {"kept": [{"path": i["rel"], "kind": i["kind"], "roles": i["roles"]} for i in ctx.final_items],
                          "archive": products_status(root),
                          "preserved_originals": {
                              "count": sum(1 for c in candidates if c["category"] == "preserved-original"),
                              "bytes": sum(c["size"] for c in candidates if c["category"] == "preserved-original"),
                              "by_evidence": sorted({(c.get("preserved_by") or {}).get("evidence") for c in candidates
                                                     if c["category"] == "preserved-original"} - {None})},
                          "editable_count": len(editable), "editable_bytes": sum(c["size"] for c in editable)}
    links_out = [l for l in ctx.links if not l["inside"]]
    plan_id = new_plan_id()
    recovery = recovery_location(root, plan_id)
    estimate, by_cat = estimate_of(candidates)
    plan = {"schema": SCHEMA, "kind": PLAN_KIND, "plan_id": plan_id, "created_at": now(), "created_ns": started_ns,
            "operation": operation, "profile": profile, "project": str(root), "production": root.name,
            "film_key": fkey, "film": film, "by": by,
            "approved_version": vlabel(max(approved)) if approved else None,
            "approved_versions": [vlabel(n) for n in sorted(approved)], "keep": [vlabel(n) for n in sorted(keeps)],
            "lifecycle_state": ldoc.get("state"), "lifecycle_recorded": not ldoc.get("unrecorded"),
            "versions_recorded": versions is not None,
            "requires_second_confirmation": second, "final_products": final_products,
            "candidates": sorted(candidates, key=move_order), "by_category": by_cat,
            "also_scan": [str(Path(x).expanduser().resolve()) for x in also_scan],
            "protected": protected, "unknown": unknown[:200], "unknown_count": len(unknown),
            "symlinks": {"count": len(ctx.links), "pointing_outside": len(links_out),
                         "note": "symlinks are never followed, never proposed, and their targets never touched"},
            "premiere_actions": premiere_actions, "after_consolidation": exclusive,
            "retained_sequences": retained_sequences, "offline_before": sorted(set(offline_before)),
            "retained_deliverables": sorted(deliverables, key=lambda d: d["path"]),
            "contributions": contributions, "vault": vstate, "estimate": estimate,
            "recovery_location": recovery, "tracked": tracked_state(ctx),
            "blockers": ctx.blockers, "uncertainties": ctx.uncertainties,
            "delivery_package": ctx.has_delivery,
            "photos_evidence": photos_annotation(root, classes, {r: i["size"] for r, i in ctx.files.items()}),
            "note": "Proposal only. Nothing was moved. Apply needs the director's approval and the token."}
    return store_plan(root, plan)


def products_ref(ldoc, products_archive=None, products_folder=None):
    """The final-products archive a reclaim works against: the lifecycle record's, or the one named (which must
    agree with the record when it has one)."""
    given = {"products_archive": products_archive or None,
             "products_folder": str(Path(products_folder).expanduser().resolve()) if products_folder else None}
    recorded = {k: ldoc.get(k) for k in given}
    if products_archive and products_folder:
        raise Refused("name one final-products archive: --products-archive or --products-folder")
    if any(given.values()):
        if any(recorded.values()) and recorded != given:
            raise Refused(f"the lifecycle record names another final-products archive ({recorded}); use that one")
        return {"archive_kind": "final-products", **given}
    if not any(recorded.values()):
        raise Refused("no final-products archive recorded: pass --products-archive REL or --products-folder DIR")
    return {"archive_kind": "final-products", **recorded}


def make_reclaim_plan(project, products_archive=None, products_folder=None, by=None, pol=None, vault_config=None,
                      inspector=None):
    """Plan the removal of every local file the final-products archive covers (lifecycle Local cleanup only):
    byte-identical to the verified archive, originals whose preservation is verified (vault envelope or recorded
    second independent copy; never Apple Photos alone), and what the applied final-products closeout left out of
    the archive. Exception-kept files, the lifecycle state and the cleanup records stay. Writes only the plan."""
    pol = pol if pol is not None else S.load_policy()
    started_ns = time.time_ns()
    root = production_root(project, pol)
    try:
        L.gate(root, L.CLEANUP_STATES, "cleanup reclaim", pol)
    except L.Refused as e:
        raise Refused(str(e))
    ldoc = lifecycle_doc(root)
    products = products_ref(ldoc, products_archive, products_folder)
    rep = L.verify_final_products(root, dict(ldoc, **products), pol, vault_config, inspector)   # archive re-hashed
    files, links = scan_files(root)
    approval_keys, approval_problems = creative_approval_keys(root, other_productions(root, pol))
    protected = {}
    candidates = []
    for rel, f in sorted(rep["files"].items()):
        info = files.get(rel)
        if info is None:
            continue
        if approval_keys and approval_keys.keys() & keys_of(root / rel):
            protected[rel] = "named by creative approval evidence"
            continue
        cat = RECLAIM_KINDS[f["kind"]]
        reason = {"archived": f"identical to {f.get('archive_path')} in the final-products archive",
                  "preserved": f"original preserved elsewhere, verified ({(f.get('evidence') or {}).get('evidence')})",
                  "left-out-by-closeout": f"left out of the archive by closeout {f.get('plan_id')}"}[f["kind"]]
        candidates.append({**info, "category": cat, "reason": reason, "version": None,
                           "sha256": f.get("sha256") or V.sha256(root / rel), "reclaim_kind": f["kind"],
                           "archive_path": f.get("archive_path"), "preserved_by": f.get("evidence")})
    plan_id = new_plan_id()
    estimate, by_cat = estimate_of(candidates)
    plan = {"schema": SCHEMA, "kind": PLAN_KIND, "plan_id": plan_id, "created_at": now(), "created_ns": started_ns,
            "operation": "reclaim", "profile": None, "project": str(root), "production": root.name,
            "film_key": "*", "film": None, "by": by, "approved_version": None, "approved_versions": [], "keep": [],
            "lifecycle_state": ldoc.get("state"), "lifecycle_recorded": not ldoc.get("unrecorded"),
            "versions_recorded": False, "requires_second_confirmation": False, "final_products": None,
            "products": {**products, "manifest_sha256": rep["manifest_sha256"], "folder": rep["folder"],
                         "archived_files": rep["archived_files"], "closeout_plan": rep["closeout_plan"]},
            "candidates": sorted(candidates, key=move_order), "by_category": by_cat, "also_scan": [],
            "protected": protected, "unknown": [{"path": u, "reason": "not covered"} for u in rep["unique_local"][:200]],
            "unknown_count": len(rep["unique_local"]),
            "symlinks": {"count": len(links), "pointing_outside": sum(1 for l in links if not l["inside"]),
                         "note": "symlinks are never followed, never proposed, and their targets never touched"},
            "premiere_actions": [], "after_consolidation": {"files": 0, "bytes": 0}, "retained_sequences": {},
            "offline_before": [], "retained_deliverables": [], "contributions": [],
            "vault": {"configured": None, "used": False, "status": "final-products archive (see products)"},
            "estimate": estimate, "recovery_location": recovery_location(root, plan_id),
            "tracked": {"files": {}, "other_projects": {}}, "blockers": [*rep["problems"], *approval_problems], "uncertainties": [],
            "delivery_package": None, "photos_evidence": None,
            "note": "Proposal only. Nothing was moved. Apply needs the director's approval and the token."}
    return store_plan(root, plan)


def reclaim_summary(plan):
    e, pr = plan["estimate"], plan["products"]
    where = pr.get("products_archive") and f"vault: {pr['products_archive']}" or pr.get("products_folder")
    lines = [f"# Reclaim: {plan['production']}", "",
             f"Plan `{plan['plan_id']}`, made {plan['created_at']}. Final-products archive {where}, re-verified now "
             f"({pr['archived_files']} files). Lifecycle: {plan['lifecycle_state']}.", "",
             "Every local file the archive covers is moved to the Trash (recoverable): after it the production folder "
             "holds only its lifecycle state and the cleanup records, and `lifecycle.py set archived` can follow. "
             "Each archived copy is re-hashed again right before its local file moves; a damaged copy keeps that file.",
             "", "## Proposed for removal", ""]
    if plan["by_category"]:
        lines += ["| Category | Files | Size |", "|---|---:|---:|"]
        for cat, b in sorted(plan["by_category"].items(), key=lambda kv: -kv[1]["bytes"]):
            lines.append(f"| {b['label']} | {b['count']} | {gb(b['bytes'])} |")
        lines.append("")
    lines += [f"Logical size {gb(e['logical_bytes'])}; recoverable estimate {gb(e['recoverable_estimate_bytes'])}. "
              + e["trash_note"], "", f"_{e['apfs_caveat']}_", ""]
    if plan["unknown_count"]:
        lines += [f"{plan['unknown_count']} local files are not covered and stay:", ""]
        lines += [f"- `{u['path']}`" for u in plan["unknown"][:10]] + [""]
    if plan["blockers"]:
        lines += ["## Blockers (apply is refused)", ""] + [f"- {b}" for b in plan["blockers"]] + [""]
    lines += ["## Next", "", f"Recovery location: `{plan['recovery_location']}`.", "",
              f"Approve: `cleanup.py apply --project \"{plan['project']}\" --plan {plan['plan_id']} --confirm "
              f"{plan['token']}`. To cancel, do nothing.", ""]
    return "\n".join(lines)


def reclaim_pending(root, plan, pol, js, is_excluded, vault_config=None, inspector=None, also_scan=()):
    """Fresh reclaim checks at apply: the archive manifest unchanged, every pending file still covered the same
    way (originals' preservation re-verified now), unchanged since the plan. Returns (pending, item checks): each
    archived file's archive copy is re-hashed right before the local file moves."""
    ldoc = lifecycle_doc(root)
    products = {k: plan["products"].get(k) for k in ("archive_kind", "products_archive", "products_folder")}
    rep = L.verify_final_products(root, dict(ldoc, **products), pol, vault_config, inspector, rehash_archive=False)
    if rep["folder"] is None or rep["manifest_sha256"] != plan["products"]["manifest_sha256"]:
        raise Refused("the final-products archive changed or is unreadable since the plan; nothing moved:\n  "
                      + "\n  ".join(rep["problems"][:5]))
    check = None
    if products.get("products_archive"):
        _, vault = L.vault_root(vault_config, inspector)
        check = vault.connected
    approval_keys, approval_problems = creative_approval_keys(root, other_productions(root, pol, also_scan))
    if approval_problems:
        raise Refused("creative approval evidence is unavailable: " + "; ".join(approval_problems))
    folder = Path(rep["folder"])
    pending, changed, item_check = [], [], {}
    for c in plan["candidates"]:
        if is_excluded(c["path"]) or c["path"] in js["moved"] or not os.path.lexists(root / c["path"]):
            continue
        if approval_keys and approval_keys.keys() & keys_of(root / c["path"]):
            changed.append(f"{c['path']}: now protected by creative approval")
            continue
        if has_symlink_component(root, c["path"]):
            changed.append(f"{c['path']}: its path now goes through a symlink")
            continue
        f = rep["files"].get(c["path"])
        if not f or f["kind"] != c["reclaim_kind"]:
            changed.append(f"{c['path']}: no longer covered as {c['reclaim_kind']}")
            continue
        st = os.lstat(root / c["path"])
        if not stat.S_ISREG(st.st_mode) or [st.st_size, st.st_mtime_ns, st.st_ino, st.st_dev] != [c["size"], c["mtime_ns"], c["inode"], c["device"]]:
            changed.append(f"{c['path']}: changed since the plan")
            continue
        pending.append(c)
        if c["reclaim_kind"] == "archived":
            def verify_copy(c=c):
                try:
                    if check:
                        check()
                    copy = V.safe_under(folder, c["archive_path"])
                    if copy.is_symlink() or not copy.is_file() or copy.stat().st_size != c["size"] \
                            or V.sha256(copy) != c["sha256"]:
                        return f"the archived copy {c['archive_path']} no longer matches (re-hashed now)"
                except (V.VaultError, OSError) as e:
                    return f"the archived copy cannot be verified ({e})"
                return None
            item_check[c["path"]] = verify_copy
    if changed:
        raise Refused("the production changed since the plan; make a new plan. Nothing moved:\n  " + "\n  ".join(changed[:10]))
    return pending, item_check


def new_plan_id():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]


def recovery_location(root, plan_id):
    try:
        trash = V.default_trash(root)
    except OSError:
        trash = None
    return str(trash / BUCKET.format(plan_id=plan_id)) if trash else str(root / QUARANTINE_DIR / plan_id)


def store_plan(root, plan):
    """The per-plan key, the HMAC token, plan.json and summary.md: the only things planning writes."""
    plan_id = plan["plan_id"]
    key = os.urandom(32)
    kd = keys_dir()
    kd.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(kd / f"{plan_id}.key", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(key)
    plan["token"] = V.plan_token(plan, key)
    d = plan_dir(root, plan_id)
    d.mkdir(parents=True)
    V.write_json(d / "plan.json", plan, exclusive=True)
    (d / "summary.md").write_text(summary_md(plan))
    return plan, d


def estimate_of(candidates):
    linked = [c for c in candidates if c["nlink"] > 1]
    estimate = {"logical_bytes": sum(c["size"] for c in candidates),
                "allocated_bytes": sum(c["allocated"] for c in candidates),
                "hard_linked_count": len(linked), "hard_linked_bytes": sum(c["size"] for c in linked),
                "recoverable_estimate_bytes": sum(c["allocated"] for c in candidates if c["nlink"] == 1),
                "trash_note": "Files are moved to the Trash or a quarantine folder on the same volume: no space is "
                              "freed until the director empties it. Hard-linked files free nothing while another "
                              "link remains.",
                "apfs_caveat": V.APFS_CAVEAT}
    by_cat = {}
    for c in candidates:
        b = by_cat.setdefault(c["category"], {"count": 0, "bytes": 0, "label": CATEGORIES[c["category"]]})
        b["count"] += 1
        b["bytes"] += c["size"]
    return estimate, by_cat


def photos_annotation(root, classes, sizes):
    """Protected originals that also have photos-verified evidence (photos_verify.py results, file unchanged since).
    Evidence only: it never makes an original removable (Apple Photos is not an independent backup)."""
    cache = PV.evidence_map(root)
    files = {}
    for rel, c in classes.items():
        if c["class"] == ORIGINAL and rel in cache:
            ev = PV.photos_evidence(root, rel, _cache=cache)
            if ev:
                files[rel] = {"verified_at": ev["verified_at"], "sha256": ev["sha256"], "checked": ev["checked"]}
    return {"evidence": PV.EVIDENCE, "count": len(files), "bytes": sum(sizes[r] for r in files), "files": files,
            "note": "also verified byte for byte in Apple Photos: " + PV.EVIDENCE_NOTE + ". Originals stay protected."}


def photos_line(ev):
    return (f"{ev['count']} originals also verified in Apple Photos (not an independent backup), "
            f"{gb(ev['bytes'])}." if ev and ev["count"] else None)


def move_order(c):
    """Build plans move last: they attribute their siblings, so an interrupted apply still classifies the rest."""
    return (c["path"].casefold().endswith(".plan.json"), c["path"])


def gb(n):
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.2f} GB"
    if n >= 1024 ** 2:
        return f"{n / 1024 ** 2:.1f} MB"
    return f"{n / 1024:.1f} KB" if n >= 1024 else f"{n} B"


def summary_md(plan):
    if plan["operation"] == "reclaim":
        return reclaim_summary(plan)
    op = "Version cleanup" if plan["operation"] == "approve-version" else f"Closeout ({plan['profile']} profile)"
    e = plan["estimate"]
    lines = [f"# {op}: {plan['production']}", "",
             f"Plan `{plan['plan_id']}`, made {plan['created_at']}. Approved version: "
             f"{plan['approved_version'] or 'none recorded'}" + (f"; also kept: {', '.join(plan['keep'])}" if plan["keep"] else "")
             + f". Lifecycle: {plan['lifecycle_state']}" + ("" if plan["lifecycle_recorded"] else " (not recorded)") + ".", ""]
    if plan["profile"] == "playback":
        lines += ["**This plan removes the editable Premiere project and its project-specific working media. After it, "
                  "the film can be played and published but its timeline can no longer be re-edited.** Applying "
                  "needs a second, separate confirmation (`--remove-editable-project`). Source media is never removed.", ""]
    fp = plan.get("final_products")
    if fp:
        kinds = {}
        for k in fp["kept"]:
            kinds.setdefault(k["kind"], []).append(k)
        lines += ["Final products only: this closeout keeps the final films (" +
                  ", ".join(r for k in kinds.get("film", []) for r in k["roles"]) + "), the approved covers (" +
                  ", ".join(r for k in kinds.get("cover", []) for r in k["roles"]) + ")" +
                  (f", approved extras ({len(kinds['extra'])})" if kinds.get("extra") else "") +
                  f" and {len(kinds.get('provenance', []))} provenance and licensing records (they go to the "
                  "archive's hidden `.provenance/` sidecar and are not deleted here).", ""]
        if plan["requires_second_confirmation"]:
            lines += [f"**This plan removes the editable project material ({fp['editable_count']} files, "
                      f"{gb(fp['editable_bytes'])}: the Premiere project, auto-saves, build plans, graphics and "
                      f"thumbnail sources, intermediates): {ENDS_EDITING}.** Choosing this profile is not that "
                      "permission: applying needs the separate confirmation `--remove-editable-project`.", ""]
        po = fp["preserved_originals"]
        if po["count"]:
            lines += [f"{po['count']} originals ({gb(po['bytes'])}) have a verified copy elsewhere "
                      f"({', '.join(po['by_evidence'])}) and are proposed; the copy is re-verified at apply.", ""]
        lines += [f"Archive: {fp['archive']['status']}.", ""]
    lines += ["## Proposed for removal (moved to the Trash, recoverable)", ""]
    if plan["by_category"]:
        lines += ["| Category | Files | Size |", "|---|---:|---:|"]
        for cat, b in sorted(plan["by_category"].items(), key=lambda kv: -kv[1]["bytes"]):
            lines.append(f"| {b['label']} | {b['count']} | {gb(b['bytes'])} |")
        lines.append("")
    else:
        lines += ["Nothing is redundant under this plan's rules.", ""]
    lines += [f"Logical size {gb(e['logical_bytes'])}; recoverable estimate {gb(e['recoverable_estimate_bytes'])} "
              f"once the Trash is emptied ({e['hard_linked_count']} hard-linked files excluded from the estimate). "
              + e["trash_note"], "", f"_{e['apfs_caveat']}_", "", "## Kept", "",
              "| Class | Files | Size |", "|---|---:|---:|"]
    for cls in CLASSES:
        if cls in plan["protected"]:
            lines.append(f"| {cls} | {plan['protected'][cls]['count']} | {gb(plan['protected'][cls]['bytes'])} |")
    lines.append("")
    if photos_line(plan.get("photos_evidence")):
        lines += [photos_line(plan["photos_evidence"]) + " This is evidence only: those originals stay.", ""]
    if plan["unknown_count"]:
        lines += [f"{plan['unknown_count']} files are **unknown** and kept (no metadata says what they are), for example:", ""]
        lines += [f"- `{u['path']}`: {u['reason']}" for u in plan["unknown"][:8]] + [""]
    if plan["premiere_actions"]:
        a = plan["after_consolidation"]
        lines += ["## Premiere consolidation (done in Premiere, never offline)", "",
                  "Run `cleanup.py checkpoint` first, then remove these sequences through the Premiere connector and "
                  "make a new plan: files used only by them stay until then "
                  f"({a['files']} files, {gb(a['bytes'])}).", ""]
        lines += [f"- {x['project']}: `{x['sequence']}`" for x in plan["premiere_actions"]] + [""]
    if plan["contributions"]:
        lines += [f"## Reusable creative contributions ({len(plan['contributions'])})", "",
                  "Copied (text only, private paths removed) to FILM_EDITOR_HOME/contributions/ before anything moves:", ""]
        lines += [f"- `{c['path']}`" for c in plan["contributions"][:20]] + [""]
    lines += ["## Vault", "", f"{plan['vault']['status']}", ""]
    if plan["blockers"]:
        lines += ["## Blockers (apply is refused)", ""] + [f"- {b}" for b in plan["blockers"]] + [""]
    if plan["uncertainties"]:
        lines += ["## Uncertainties", ""] + [f"- {u}" for u in plan["uncertainties"][:30]] + [""]
    lines += ["## Next", "", f"Recovery location: `{plan['recovery_location']}`.", "",
              f"Approve: `cleanup.py apply --project \"{plan['project']}\" --plan {plan['plan_id']} --confirm {plan['token']}`"
              + (" --remove-editable-project" if plan["requires_second_confirmation"] else "")
              + " (add `--exclude PATH` to keep something). To cancel, do nothing.", ""]
    return "\n".join(lines)


def load_plan(root, plan_id):
    d = plan_dir(root, plan_id)
    p = d / "plan.json"
    if not p.is_file() or p.is_symlink():
        raise Refused(f"no cleanup plan {plan_id} in {root}")
    plan = json.loads(p.read_text())
    if plan.get("kind") != PLAN_KIND or plan.get("schema") != SCHEMA or plan.get("plan_id") != plan_id:
        raise Refused("not a current cleanup plan; make a new one")
    key = keys_dir() / f"{plan_id}.key"
    if not key.is_file():
        raise Refused("this plan was not made with this FILM_EDITOR_HOME (key missing); make a new plan")
    if V.plan_token(plan, key.read_bytes()) != plan.get("token"):
        raise Refused("the plan was edited after it was made; make a new plan")
    if Path(plan["project"]) != root:
        raise Refused("the plan belongs to another production")
    return plan, d


def bucket_mac(plan_id, bucket):
    """Binds the bucket an apply parks files in to the plan's private key: a journal line naming another folder
    (edited, or written by someone without FILM_EDITOR_HOME) is never trusted."""
    import hmac
    key = keys_dir() / f"{plan_id}.key"
    if not key.is_file():
        return None
    return hmac.new(key.read_bytes(), f"{plan_id}\0{bucket}".encode(), hashlib.sha256).hexdigest()[:32]


def journal_state(d):
    """The journal, trusted only as far as it can be: the bucket must carry the keyed mark written when apply
    started, and each moved file must be a safe relative path parked at exactly <bucket>/<path>. Anything else
    is listed under `invalid` and never acted on."""
    plan_id = d.name
    events = read_jsonl(d / "journal.jsonl")
    buckets = []
    for e in events:
        if e.get("event") == "apply-started" and e.get("bucket"):
            mac = bucket_mac(plan_id, e["bucket"])
            if mac and e.get("bucket_mac") == mac and e["bucket"] not in buckets:
                buckets.append(e["bucket"])
    invalid = []
    bucket = buckets[0] if len(buckets) == 1 else None
    if len(buckets) > 1:
        invalid.append("the journal names more than one bucket")
    moved, recovered = {}, set()
    for e in events:
        if e.get("event") not in ("moved", "recovered"):
            continue
        rel = e.get("path")
        try:
            V.safe_relative(rel)
        except (V.VaultError, TypeError):
            invalid.append(f"unsafe path in the journal: {rel!r}")
            continue
        if e["event"] == "moved":
            if bucket is None or e.get("parked") != str(Path(bucket) / rel):
                invalid.append(f"{rel}: parked outside the plan's recorded bucket ({e.get('parked')})")
                continue
            moved[rel] = e
            recovered.discard(rel)
        else:
            recovered.add(rel)
    completed = any(e.get("event") == "completed" for e in events)
    return {"events": events, "moved": {k: v for k, v in moved.items() if k not in recovered},
            "recovered": recovered, "completed": completed, "bucket": bucket, "invalid": invalid}


# ---------------------------------------------------------------- apply

def lease_blockers(root):
    """Leases of this project held by another live session (session.py), without changing anything."""
    import session
    env = session.environment()
    out = []
    for name, path in (("Premiere lease", S.home_dir() / "premiere-lease.json"), ("project lease", session.lease_path(root))):
        lease = session.load(path)
        if not lease or (name == "Premiere lease" and lease.get("project") != str(root)):
            continue
        state, lease = session.lease_state(path, env)
        if state == "held":
            out.append(f"the {name} of {root.name} is held by another live session "
                       f"({session.describe(lease.get('holder'))})")
    if session.live_holds(session.lease_path(root)):      # a build of this very session still runs under it
        out.append(f"a build is still running under the project lease of {root.name}")
    return out


def has_symlink_component(root, rel):
    cur = root
    for part in Path(rel).parts:
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


def choose_bucket(root, plan, quarantine, previous, pol):
    if quarantine:
        q = Path(quarantine).expanduser()
        if not q.is_dir() or q.is_symlink():
            raise Refused(f"--quarantine {q} must be an existing folder (not a symlink)")
        q = Path(os.path.realpath(q))
        fq = fold(q)
        for prod in [root, *other_productions(root, pol, plan.get("also_scan") or [])]:
            fp = fold(os.path.realpath(prod))
            if fq == fp or fq.startswith(fp + "/"):
                raise Refused(f"--quarantine {q} is inside the production {prod.name}: parked files would be scanned "
                              "and proposed again. Choose a folder outside every production")
        bucket = q / BUCKET.format(plan_id=plan["plan_id"])
    else:
        try:
            trash = V.default_trash(root)
        except OSError:
            trash = None
        bucket = (trash.resolve() / BUCKET.format(plan_id=plan["plan_id"])) if trash else root / QUARANTINE_DIR / plan["plan_id"]
    if previous and Path(previous) != bucket:
        if quarantine:
            raise Refused(f"this plan was already partly applied into {previous}; resume without --quarantine or with "
                          "the same folder")
        bucket = Path(previous)
    parent = bucket.parent
    while not parent.exists():
        parent = parent.parent
    if parent.stat().st_dev != root.stat().st_dev:
        raise Refused(f"{bucket} is on another volume: moving would copy. Choose a folder on the production's volume")
    return bucket


def park(src, dst, dev):
    """Move one file within the volume, never replacing anything at the destination."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.parent.stat().st_dev != dev:
        raise Refused(f"{dst.parent} is on another device; nothing moved")
    try:
        os.link(src, dst)                       # exclusive: fails if anything is there
        os.unlink(src)
    except OSError as e:
        if e.errno in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP) and not os.path.lexists(dst):
            os.rename(src, dst)                 # a filesystem without hard links
        else:
            raise


def scrub(text, root):
    text = text.replace(str(root), "<production>")
    text = text.replace(str(Path.home()), "~")
    return ABS_PATH.sub("<path>", text)


def copy_contributions(root, plan, journal):
    """Text specs and notes worth reusing, with private paths removed, into FILM_EDITOR_HOME/contributions/."""
    out = S.home_dir() / "contributions" / slug(plan["production"])
    index_path = out / "index.json"
    index = _load_json(index_path) if index_path.is_file() else None
    index = index if isinstance(index, dict) else {"schema": SCHEMA, "kind": "film-editor/contributions",
                                                   "production": slug(plan["production"]), "items": []}
    have = {i["source"] for i in index["items"]}
    copied = 0
    for c in plan["contributions"]:
        if c["path"] in have:
            continue
        src = root / c["path"]
        if src.is_symlink() or not src.is_file() or has_symlink_component(root, c["path"]):
            continue
        try:
            text = src.read_text()
        except (OSError, UnicodeDecodeError):
            continue
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", c["path"].replace("/", "__"))
        out.mkdir(parents=True, exist_ok=True)
        body = scrub(text, root)
        (out / name).write_text(body)
        index["items"].append({"file": name, "source": c["path"], "plan_id": plan["plan_id"], "at": now(),
                               "sha256": hashlib.sha256(body.encode()).hexdigest()})
        copied += 1
    if copied:
        L.write_atomic(index_path, index)
        append_jsonl(journal, {"event": "contributions", "copied": copied, "folder": str(out)})
    return copied


def apply_plan(project, plan_id, confirm, exclude=(), quarantine=None, remove_editable_project=False, pol=None,
               vault_config=None, inspector=None, also_scan=()):
    pol = pol if pol is not None else S.load_policy()
    root = production_root(project, pol)
    with versions_locked(root):
        return _apply_plan(root, plan_id, confirm, exclude, quarantine, remove_editable_project,
                           pol, vault_config, inspector, also_scan)


def _apply_plan(root, plan_id, confirm, exclude, quarantine, remove_editable_project,
                pol, vault_config, inspector, also_scan):
    plan, d = load_plan(root, plan_id)
    if confirm != plan["token"]:
        raise Refused("the confirmation token does not match this plan; nothing moved")
    journal = d / "journal.jsonl"
    js = journal_state(d)
    if js["completed"]:
        return {"status": "already-done", "plan_id": plan_id, "moved": len(js["moved"]),
                "note": "this plan was applied completely before; nothing to do"}
    if plan["blockers"]:
        raise Refused("the plan has blockers; resolve them and make a new plan:\n  " + "\n  ".join(plan["blockers"]))
    if plan["requires_second_confirmation"] and not remove_editable_project:
        raise Refused(f"this {plan['profile']} plan removes the editable project material ({ENDS_EDITING}): apply needs "
                      "the second, separate confirmation --remove-editable-project. Nothing moved")
    allowed = ("active", "editing", "review", "approved") if plan["operation"] == "approve-version" else \
        L.CLEANUP_STATES if plan["operation"] == "reclaim" else ("approved", "local-cleanup")
    try:
        L.gate(root, allowed, f"cleanup {plan['operation']} apply", pol)
    except L.Refused as e:
        raise Refused(str(e))
    excluded = set()
    real_root = fold(os.path.realpath(root))
    for x in exclude:
        x = Path(x).expanduser()
        if x.is_absolute():
            fx = fold(os.path.realpath(x))
            if not fx.startswith(real_root + "/"):
                raise Refused(f"--exclude {x} is outside the production; nothing moved")
            rel = fx[len(real_root) + 1:]
        else:
            rel = fold(posix(x))
        excluded.add(rel.rstrip("/"))

    def is_excluded(rel):          # compared like references: NFC, case-folded (APFS is case-insensitive)
        return any(_under(fold(rel), x) for x in excluded)
    unmatched = sorted(x for x in excluded if not any(_under(fold(c["path"]), x) for c in plan["candidates"]))
    if unmatched:
        raise Refused("--exclude names nothing the plan would move (check the spelling); nothing moved:\n  "
                      + "\n  ".join(unmatched))

    item_check = {}
    if plan["operation"] == "reclaim":
        pending, item_check = reclaim_pending(root, plan, pol, js, is_excluded, vault_config, inspector, also_scan)
    else:
        # 1. the projects, build plans and delivery package are as the plan saw them
        ldoc = lifecycle_doc(root)
        approved = {version_num(v) for v in plan["approved_versions"]}
        keeps = {version_num(v) for v in plan["keep"]}
        # the vault archive the plan relied on is still verified (every file re-hashed now), before anything else
        now_v, vdoc = ({"used": False}, None)
        if plan["vault"].get("used"):
            now_v, vdoc = vault_check(ldoc, vault_config, inspector)
            if not now_v.get("used") or now_v.get("manifest_sha256") != plan["vault"].get("manifest_sha256"):
                raise Refused(f"the vault archive {plan['vault'].get('archive')} no longer verifies as it did when the plan "
                              f"was made ({now_v['status']}); nothing moved")
        ctx = Context(root, pol, plan["operation"], plan["profile"], approved, keeps, plan.get("film"), ldoc,
                      load_versions(root), list(plan.get("also_scan") or []) + list(also_scan),
                      preservation=preservation_for(root, plan["profile"], dict(now_v, archive=plan["vault"].get("archive")),
                                                    vdoc))
        now_state = tracked_state(ctx)
        planned = {c["path"] for c in plan["candidates"]}
        stale = []
        for rel, sig in now_state["files"].items():
            if plan["tracked"]["files"].get(rel) != sig:
                stale.append(f"{rel} is new or changed since the plan")
        for rel in plan["tracked"]["files"]:
            if rel not in now_state["files"] and rel not in planned:     # a planned file moved by an earlier run is fine
                stale.append(f"{rel} is gone since the plan")
        for path, sig in now_state["other_projects"].items():
            if sig[1] > plan["created_ns"] or plan["tracked"]["other_projects"].get(path) != sig:
                stale.append(f"{path} (another production) is new or changed since the plan")
        for rel, sig in now_state["files"].items():
            if sig[1] > plan["created_ns"] and f"{rel} is new or changed since the plan" not in stale:
                stale.append(f"{rel} was saved after the plan")
        if stale:
            raise Refused("the plan is stale; the project was opened or changed after it was made. Make a new plan. "
                          "Nothing moved:\n  " + "\n  ".join(stale[:10]))
        if ctx.blockers:
            raise Refused("refused at apply time:\n  " + "\n  ".join(ctx.blockers))
        # 2. a fresh classification still finds every pending candidate redundant (references read again now)
        fresh = ctx.classify_all()
        pending, changed = [], []
        for c in plan["candidates"]:
            if is_excluded(c["path"]) or c["path"] in js["moved"]:
                continue
            p = root / c["path"]
            if not os.path.lexists(p):
                continue                                  # handled below (already parked, or gone)
            f = fresh.get(c["path"])
            if not f or f["class"] != REDUNDANT:
                changed.append(f"{c['path']}: now {f['class'] if f else 'not a regular file'}"
                               + (f" ({f['reason']})" if f else ""))
                continue
            if has_symlink_component(root, c["path"]) or not os.path.realpath(p).startswith(ctx.real_root + os.sep):
                changed.append(f"{c['path']}: its path now goes through a symlink or leaves the production")
                continue
            st = os.lstat(p)
            sig = [st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino, st.st_dev]
            half = Path(js["bucket"]) / c["path"] if js["bucket"] else None
            if half is not None and os.path.lexists(half) and \
                    (os.lstat(half).st_ino, os.lstat(half).st_dev) == (st.st_ino, st.st_dev):
                sig[2] = c["ctime_ns"]          # interrupted between link and unlink: the new link changed only ctime
            if not stat.S_ISREG(st.st_mode) or sig != signature(c):
                changed.append(f"{c['path']}: changed since the plan")
                continue
            pending.append(c)
        if changed:
            raise Refused("the production changed since the plan; make a new plan. Nothing moved:\n  " + "\n  ".join(changed[:10]))
        # 3. (the vault archive was re-verified above, and preserved originals re-checked by the fresh classification)
    # 4. nothing pending is open
    busy = S.open_paths([root / c["path"] for c in pending]) if pending else set()
    warnings = []
    if busy is None:
        warnings.append("open files could not be checked (lsof unavailable)")
    elif busy:
        names = [c["path"] for c in pending if str(root / c["path"]) in busy or os.path.realpath(root / c["path"]) in busy]
        if names:
            raise Refused("files are open in another program; close them and apply again. Nothing moved:\n  "
                          + "\n  ".join(names[:10]))
    # 5. leases: another live session's project or Premiere lease refuses; at closeout our own are released first
    held = lease_blockers(root)
    if held:
        raise Refused("; ".join(held) + ": nothing of the project is moved")
    released = []
    if plan["operation"] in ("closeout", "reclaim"):
        import session
        try:
            released = session.release_before_cleanup(root)
        except session.CleanupBlocked as e:
            raise Refused(f"{e}")
    if js["invalid"]:
        raise Refused("the plan's journal does not verify; nothing moved:\n  " + "\n  ".join(js["invalid"][:10]))
    bucket = choose_bucket(root, plan, quarantine, js["bucket"], pol)
    dev = root.stat().st_dev
    append_jsonl(journal, {"event": "apply-started", "bucket": str(bucket),
                           "bucket_mac": bucket_mac(plan["plan_id"], str(bucket)), "free_bytes": free_bytes(root),
                           "excluded": sorted(excluded), "released": released, "pid": os.getpid(),
                           "remove_editable_project": bool(remove_editable_project)})
    contributed = copy_contributions(root, plan, journal) if plan["contributions"] else 0
    counts = {"moved": 0, "already_done": 0, "missing": 0, "excluded": 0, "refused_items": 0}
    refused = []
    moved_bytes = 0
    stopped = None
    for c in plan["candidates"]:
        rel = c["path"]
        if is_excluded(rel):
            counts["excluded"] += 1
            continue
        src, dst = root / rel, bucket / rel
        if rel in js["moved"]:
            counts["already_done"] += 1
            continue
        try:        # any OSError (unreadable, vanished, a failed unlink on resume) stops the run, journalled
            if not os.path.lexists(src):
                if dst.is_file() and V.sha256(dst) == c["sha256"]:
                    append_jsonl(journal, {"event": "moved", "path": rel, "parked": str(dst), "sha256": c["sha256"],
                                           "size": c["size"], "resumed": True})
                    counts["already_done"] += 1
                else:
                    append_jsonl(journal, {"event": "skipped", "path": rel, "reason": "missing; nothing to move"})
                    counts["missing"] += 1
                continue
            if os.path.lexists(dst):
                a, b = os.lstat(src), os.lstat(dst)
                if (a.st_ino, a.st_dev) == (b.st_ino, b.st_dev):      # interrupted between link and unlink
                    os.unlink(src)
                    append_jsonl(journal, {"event": "moved", "path": rel, "parked": str(dst), "sha256": c["sha256"],
                                           "size": c["size"], "resumed": True})
                    counts["moved"] += 1
                    moved_bytes += c["size"]
                    continue
                stopped = f"{rel}: something else is already at {dst}"
                break
            before = os.lstat(src)
            if [before.st_size, before.st_mtime_ns, before.st_ctime_ns, before.st_ino, before.st_dev] != signature(c) \
                    or V.sha256(src) != c["sha256"] or os.lstat(src).st_mtime_ns != before.st_mtime_ns:
                stopped = f"{rel} changed right before it was moved"
                break
            if rel in item_check:
                why = item_check[rel]()
                if why:                      # that file stays; the others go on
                    append_jsonl(journal, {"event": "refused", "path": rel, "reason": why})
                    counts["refused_items"] += 1
                    refused.append(f"{rel}: {why}")
                    continue
            append_jsonl(journal, {"event": "moving", "path": rel, "parked": str(dst)})
            try:
                park(src, dst, dev)
            except (OSError, Refused) as e:
                stopped = f"{rel}: {e}"
                break
            append_jsonl(journal, {"event": "moved", "path": rel, "parked": str(dst), "sha256": c["sha256"], "size": c["size"]})
            counts["moved"] += 1
            moved_bytes += c["size"]
            if AFTER_MOVE:
                AFTER_MOVE(c)
        except OSError as e:
            stopped = f"{rel}: {e}"
            break
    free_after = free_bytes(root)
    if stopped:
        append_jsonl(journal, {"event": "stopped", "reason": stopped, "free_bytes": free_after})
        raise Refused(f"apply stopped (nothing further moved): {stopped}. {counts['moved']} files were moved and are "
                      f"recoverable with `cleanup.py recover`; apply again after a new plan")
    if plan["operation"] == "approve-version" or plan["approved_version"]:
        _record_versions(root, plan)
    append_jsonl(journal, {"event": "completed", "free_bytes": free_after, **counts})
    first = next(e for e in read_jsonl(journal) if e.get("event") == "apply-started")
    return {"status": "applied" if not refused else "applied, some files kept", "plan_id": plan_id, **counts,
            "refused": refused, "contributions_copied": contributed,
            "bucket": str(bucket), "logical_bytes_moved": moved_bytes,
            "estimate": plan["estimate"], "measured_free_change_bytes": free_after - first["free_bytes"],
            "warnings": warnings, "released_leases": released,
            "note": "moved, not deleted: space is freed only when the Trash (or quarantine folder) is emptied"}


# ---------------------------------------------------------------- verify, recover, checkpoint

def verify_plan(project, plan_id, pol=None, vault_config=None, inspector=None):
    pol = pol if pol is not None else S.load_policy()
    root = production_root(project, pol)
    plan, d = load_plan(root, plan_id)
    js = journal_state(d)
    problems, notes = [], []
    for item in plan["retained_deliverables"]:
        p = root / item["path"]
        if not p.is_file():
            problems.append(f"deliverable missing: {item['path']}")
            continue
        if p.stat().st_size != item["size"] or V.sha256(p) != item["sha256"]:
            problems.append(f"deliverable changed: {item['path']}")
            continue
        if p.suffix.lower() in VIDEO | AUDIO | STILL:
            ok = ffprobe_ok(p)
            if ok is False:
                problems.append(f"deliverable does not decode: {item['path']}")
            elif ok is None:
                notes.append("ffprobe not available: deliverables checked by size and SHA-256")
    projects_checked = 0
    for rel, names in plan["retained_sequences"].items():
        p = root / rel
        if not p.is_file():
            if plan["profile"] == "playback":
                notes.append(f"{rel} was removed by the approved playback plan (no timeline re-editing)")
                continue
            problems.append(f"Premiere project missing: {rel}")
            continue
        try:
            media = L.sequence_media(p, set(names))
        except Exception as e:  # noqa: BLE001
            problems.append(f"Premiere project does not parse: {rel} ({type(e).__name__}: {e})")
            continue
        projects_checked += 1
        before = set(plan["offline_before"])
        for seq, items in media.items():
            for m in items:
                for path in m["paths"]:
                    if not os.path.exists(path) and path not in before:
                        problems.append(f"{seq}: media no longer resolves: {path}")
    if plan["vault"].get("used"):
        v = vault_state(lifecycle_doc(root), vault_config, inspector)
        if not v.get("used"):
            problems.append(f"vault archive: {v['status']}")
    remaining = None
    if plan["operation"] == "reclaim":
        pr = plan["products"]
        try:
            if pr.get("products_archive"):
                vroot, vault = L.vault_root(vault_config, inspector)
                V.verify_products(V.safe_under(vroot, pr["products_archive"]), check=vault.connected)
            else:
                V.verify_products(Path(pr["products_folder"]))
        except (V.VaultError, L.Refused, OSError) as e:
            problems.append(f"final-products archive: {e}")
        left, _ = L.remaining_local(root, lifecycle_doc(root))
        remaining = len(left)
        if not left:
            notes.append("only the lifecycle state and cleanup records remain: `lifecycle.py set archived` can follow")
    recovery = []
    in_bucket = 0
    for rel, e in sorted(js["moved"].items()):
        parked = Path(e["parked"])
        present = parked.is_file()
        in_bucket += e["size"] if present else 0
        recovery.append({"original": str(root / rel), "parked": str(parked), "sha256": e["sha256"], "size": e["size"],
                         "in_bucket": present})
    L.write_atomic(d / "recovery.json", {"schema": SCHEMA, "kind": "film-editor/cleanup-recovery", "plan_id": plan_id,
                                         "written_at": now(), "items": recovery})
    runs = [e for e in js["events"] if e.get("event") in ("apply-started", "completed", "stopped")]
    measured, start = 0, None
    for e in runs:
        if e["event"] == "apply-started":
            start = e.get("free_bytes")
        elif start is not None and e.get("free_bytes") is not None:
            measured += e["free_bytes"] - start
            start = None
    return {"ok": not problems, "plan_id": plan_id, "problems": problems, "notes": sorted(set(notes)),
            "deliverables_checked": len(plan["retained_deliverables"]), "projects_checked": projects_checked,
            "moved": len(js["moved"]), "recovery_manifest": str(d / "recovery.json"), "remaining_local": remaining,
            "estimated_recoverable_bytes": plan["estimate"]["recoverable_estimate_bytes"],
            "logical_bytes_in_trash": in_bucket, "measured_free_change_bytes": measured,
            "note": "space is freed only when the Trash or quarantine is emptied; the measured change is statvfs "
                    "free space across the apply runs"}


def recover(project, plan_id, paths=(), pol=None):
    pol = pol if pol is not None else S.load_policy()
    root = production_root(project, pol)
    plan, d = load_plan(root, plan_id)
    js = journal_state(d)
    wanted = [posix(p).rstrip("/") for p in paths]
    done, refused = [], list(js["invalid"])
    planned = {c["path"] for c in plan["candidates"]}
    real_root = os.path.realpath(root)
    for rel, e in sorted(js["moved"].items()):
        if wanted and not any(_under(rel, w) for w in wanted):
            continue
        if rel not in planned:
            refused.append(f"{rel}: not a candidate of this plan; left in place")
            continue
        try:
            src = V.safe_under(Path(js["bucket"]), rel)      # no symlink between the bucket and the parked file
        except V.VaultError as err:
            refused.append(f"{rel}: {err}; left in place")
            continue
        dst = root / rel
        if has_symlink_component(root, rel) or \
                not os.path.realpath(dst.parent).startswith(real_root + os.sep) and dst.parent != root:
            refused.append(f"{rel}: its folder is now a symlink or outside the production; left in the Trash")
            continue
        if os.path.lexists(dst):
            refused.append(f"{rel}: something is already at the original path; left in the Trash")
            continue
        if not src.is_file() or src.is_symlink():
            refused.append(f"{rel}: no longer in {src.parent} (emptied?)")
            continue
        if V.sha256(src) != e["sha256"]:
            refused.append(f"{rel}: the parked copy's SHA-256 differs from the journal; left in place")
            continue
        park(src, dst, root.stat().st_dev)
        if V.sha256(dst) != e["sha256"]:
            refused.append(f"{rel}: restored bytes differ from the journal")
            continue
        append_jsonl(d / "journal.jsonl", {"event": "recovered", "path": rel, "from": str(src), "sha256": e["sha256"]})
        done.append(rel)
    if wanted and not done and not refused:
        refused.append("no moved file matches " + ", ".join(wanted))
    return {"recovered": done, "refused": refused, "plan_id": plan_id}


def checkpoint(project, plan_id, pol=None):
    """Copy the production's main .prproj files into the plan folder before sequences are removed in Premiere."""
    pol = pol if pol is not None else S.load_policy()
    root = production_root(project, pol)
    plan, d = load_plan(root, plan_id)
    out = d / "checkpoint"
    out.mkdir(exist_ok=True)
    saved = []
    for rel in plan["retained_sequences"]:
        src = root / rel
        if not src.is_file() or src.is_symlink():
            continue
        dst = out / rel.replace("/", "__")
        if dst.exists():
            dst = out / f"{dst.stem} {dt.datetime.now().strftime('%Y%m%d-%H%M%S')}{dst.suffix}"
        shutil.copy2(src, dst)
        saved.append({"project": rel, "copy": str(dst), "sha256": V.sha256(dst)})
    append_jsonl(d / "journal.jsonl", {"event": "checkpoint", "copies": saved})
    return {"plan_id": plan_id, "checkpoint": saved, "premiere_actions": plan["premiere_actions"],
            "next": "remove the listed sequences through the Premiere connector, save, then make a new plan"}


def applied_final_products_plan(root):
    """The newest final-products closeout of this production that was applied completely, its key and token
    valid, with the editability confirmation recorded when the plan needed it; None otherwise (lifecycle.py)."""
    root = Path(root).resolve()
    base = root / CLEANUP_DIR
    found = None
    for d in sorted(base.iterdir()) if base.is_dir() else []:
        try:
            plan, d = load_plan(root, d.name)
        except (Refused, ValueError, OSError):
            continue
        if plan.get("operation") != "closeout" or plan.get("profile") != "final-products":
            continue
        js = journal_state(d)
        if not js["completed"] or js["invalid"]:
            continue
        starts = [e for e in js["events"] if e.get("event") == "apply-started"]
        if plan.get("requires_second_confirmation") and not any(e.get("remove_editable_project") for e in starts):
            continue
        found = {"plan_id": plan["plan_id"], "moved": len(js["moved"]),
                 "moved_files": {rel: e.get("sha256") for rel, e in js["moved"].items()},
                 "editable_confirmed": any(e.get("remove_editable_project") for e in starts)}
    return found


def plan_list(project, pol=None):
    pol = pol if pol is not None else S.load_policy()
    root = production_root(project, pol)
    out = []
    base = root / CLEANUP_DIR
    for d in sorted(base.iterdir()) if base.is_dir() else []:
        p = d / "plan.json"
        if not p.is_file():
            continue
        try:
            plan = json.loads(p.read_text())
        except ValueError:
            continue
        js = journal_state(d)
        state = "applied" if js["completed"] else "partly applied" if js["moved"] else "planned"
        if js["recovered"]:
            state += f", {len(js['recovered'])} recovered"
        out.append({"plan_id": plan.get("plan_id"), "operation": plan.get("operation"), "profile": plan.get("profile"),
                    "approved_version": plan.get("approved_version"), "created_at": plan.get("created_at"),
                    "candidates": len(plan.get("candidates") or []), "logical_bytes": plan.get("estimate", {}).get("logical_bytes"),
                    "moved": len(js["moved"]), "state": state})
    return out


def inventory(project, pol=None, also_scan=()):
    """Read-only: what takes up space, by class and by category, under the recorded approval if there is one."""
    pol = pol if pol is not None else S.load_policy()
    root = production_root(project, pol)
    try:
        ldoc = L.load(root)
    except L.Refused as e:
        raise Refused(str(e))
    versions = load_versions(root)
    fdoc = ((versions or {}).get("films") or {}).get("*") or {}
    approved = {version_num(fdoc.get("final") or fdoc.get("approved"))} - {None}
    keeps = {version_num(k) for k in fdoc.get("keep") or []} - {None}
    ctx = Context(root, pol, "approve-version" if approved else None, None, approved, keeps, None, ldoc, versions, also_scan)
    if not approved:
        ctx.cats = {"cache-temp"}
    classes = ctx.classify_all()
    by_class, by_cat, total, alloc = {}, {}, 0, 0
    for rel, c in classes.items():
        info = ctx.files[rel]
        total += info["size"]
        alloc += info["allocated"]
        b = by_class.setdefault(c["class"], {"count": 0, "bytes": 0})
        b["count"] += 1
        b["bytes"] += info["size"]
        if c["category"]:
            k = by_cat.setdefault(c["category"], {"count": 0, "bytes": 0, "label": CATEGORIES[c["category"]]})
            k["count"] += 1
            k["bytes"] += info["size"]
    parked = 0
    q = root / QUARANTINE_DIR
    if q.is_dir():
        for dp, _, fn in os.walk(q, followlinks=False):
            parked += sum(os.lstat(os.path.join(dp, f)).st_size for f in fn)
    largest = sorted(ctx.files.values(), key=lambda i: -i["size"])[:10]
    return {"production": root.name, "project": str(root), "files": len(ctx.files), "logical_bytes": total,
            "allocated_bytes": alloc, "by_class": by_class, "reclaimable_by_category": by_cat,
            "approved_version": vlabel(max(approved)) if approved else None,
            "largest": [{"path": i["path"], "bytes": i["size"], "class": classes[i["path"]]["class"]} for i in largest],
            "quarantined_bytes": parked, "symlinks": len(ctx.links), "blockers": ctx.blockers,
            "photos_evidence": photos_annotation(root, classes, {r: i["size"] for r, i in ctx.files.items()}),
            "note": "read-only. Reclaimable here assumes the recorded approval; make a plan to see exactly. "
                    + V.APFS_CAVEAT}


# ---------------------------------------------------------------- final-products archive

def products_record(root):
    p = root / PRODUCTS_RECORD
    doc = _load_json(p) if p.is_file() and not p.is_symlink() else None
    return doc if isinstance(doc, dict) and doc.get("kind") == PRODUCTS_RECORD_KIND else None


def products_status(root):
    rec = products_record(root)
    if not rec or not rec.get("archives"):
        return {"archived": False, "status": "final products not archived yet: `cleanup.py archive-products` makes "
                                             "the archive (copy-first, checksum-verified) before anything is removed"}
    last = rec["archives"][-1]
    return {"archived": True, **last,
            "status": f"final products archived ({last['location']}: {last['destination']}), verified {last['verified_at']}"}


def archive_products(project, to=None, vault=False, collection=None, film=None, extras=(), apply=False, pol=None,
                     vault_config=None, inspector=None):
    """The final-products archive of an approved production: <Collection>/<Film>/ with the final films, approved
    covers and extras, and a hidden .provenance/ sidecar (manifest.json and records/: credits, rights, licences,
    publication texts, QA). Copy-first and checksum-verified, through the vault code path (--vault) or into a local
    folder the director names (--to). Without apply it only reports the layout. Never removes or changes anything
    in the production except recording the archive in .film-editor/final-products.json."""
    pol = pol if pol is not None else S.load_policy()
    root = production_root(project, pol, inside_channel=bool(vault))
    try:
        L.gate(root, L.ARCHIVAL_STATES, "final-products archive", pol, channel_films=bool(vault))
    except L.Refused as e:
        raise Refused(str(e))
    if bool(vault) == bool(to):
        raise Refused("name exactly one destination: --to DIR (a local folder) or --vault (the configured Film Vault)")
    files, _ = scan_files(root)
    ddoc = _load_json(root / "exports" / "delivery.json")
    if not isinstance(ddoc, dict):
        raise Refused("no readable delivery package (exports/delivery.json): the final products cannot be identified")
    extras = [posix(x) for x in extras]
    items, problems = product_items(ddoc, set(files), extras)
    if problems:
        raise Refused("the delivery package names files that are missing; nothing copied:\n  " + "\n  ".join(problems))
    if not any(i["kind"] == "film" for i in items):
        raise Refused("the delivery package names no final film (exports[].file or master); nothing copied")
    for i in items:
        if has_symlink_component(root, i["rel"]):
            raise Refused(f"{i['rel']} is reached through a symlink; nothing copied")
    entries, collapsed = products_layout(items, lambda r: V.sha256(root / r), lambda r: files[r]["size"])
    film_name = safe_name(film or ddoc.get("production") or root.name)
    ldoc = lifecycle_doc(root)
    versions = load_versions(root)
    final = ((versions or {}).get("films") or {}).get("*", {}).get("final")
    doc = {"schema_version": V.SCHEMA, "kind": V.PRODUCTS_KIND, "layout": "final-products/1", "film": film_name,
           "collection": collection, "production": root.name, "approved_version": final,
           **approval_facts(ldoc), "entries": [dict(e) for e in entries], "file_count": len(entries),
           "total_bytes": sum(e["size"] for e in entries), "duplicates_collapsed": collapsed,
           "created_at": now(), "status": "copying",
           "note": "Final products only: the editable project and production history are not part of this archive."}
    spec = [{"path": e["path"], "source": str(root / e["sources"][0]), "size": e["size"], "sha256": e["sha256"],
             "mode": 0o644, "mtime_ns": files[e["sources"][0]]["mtime_ns"]} for e in entries]
    if vault:
        cfg = Path(vault_config) if vault_config else S.home_dir() / "vault.json"
        relative = f"{safe_collection(collection or 'Films')}/{film_name}"
        destination, location = relative, "vault"
    else:
        base = Path(to).expanduser()
        if not base.is_dir() or base.is_symlink():
            raise Refused(f"--to {base} must be an existing folder (not a symlink): the director names it")
        base = Path(os.path.realpath(base))
        for prod in [root, *other_productions(root, pol)]:
            fp = fold(os.path.realpath(prod))
            if fold(base) == fp or fold(base).startswith(fp + "/"):
                raise Refused(f"--to {base} is inside the production {prod.name}; choose a folder outside it")
        cfg = Path(vault_config) if vault_config else S.home_dir() / "vault.json"
        if cfg.is_file():
            vr = V.Vault(cfg, inspector=inspector).registered_root()
            if vr and (base == vr or base.is_relative_to(vr)):
                raise Refused("--to is inside the Film Vault: use --vault so the vault's identity checks apply")
        folder = base / safe_collection(collection) / film_name if collection else base / film_name
        destination, location = str(folder), "local"
    report = {"production": root.name, "location": location, "destination": destination,
              "layout": [{"path": e["path"], "kind": e["kind"], "roles": e["roles"], "sources": e["sources"],
                          "size": e["size"]} for e in entries],
              "duplicates_collapsed": collapsed, "file_count": len(entries), "total_bytes": doc["total_bytes"]}
    if not apply:
        return {"status": "planned", **report, "note": "dry run: nothing was copied. Add --apply to copy and verify."}
    try:
        if vault:
            r = V.Vault(cfg, inspector=inspector).archive_products(relative, spec, doc)
        else:
            r = V.write_products(folder, spec, doc)
        manifest_sha = V.sha256(Path(r["manifest"]))
    except (V.VaultError, OSError) as e:
        raise Refused(f"final-products archive stopped: {e}. The production is unchanged; rerun to resume")
    rec = products_record(root) or {"schema": SCHEMA, "kind": PRODUCTS_RECORD_KIND, "archives": []}
    entry = {"location": location, "destination": destination, "manifest_sha256": manifest_sha,
             "file_count": len(entries), "total_bytes": doc["total_bytes"], "verified_at": now()}
    rec["archives"] = [a for a in rec["archives"] if a.get("destination") != destination] + [entry]
    L.write_atomic(root / PRODUCTS_RECORD, rec)
    return {"status": "archived", **report, "manifest_sha256": manifest_sha, "verified": r.get("status") in ("archived", "verified"),
            "originals_retained": True}


def migration_proposal(envelope=None, archive=None, vault_config=None, inspector=None, collection=None, film=None):
    """Read-only: how an existing envelope (manifest.json + data/) would map to the final-products layout. Reads
    the manifest and the archived delivery package only; writes nothing anywhere, restructures nothing."""
    if bool(envelope) == bool(archive):
        raise Refused("name exactly one envelope: --envelope DIR or --archive VAULT_RELATIVE")
    try:
        if archive:
            vault = V.Vault(Path(vault_config) if vault_config else S.home_dir() / "vault.json", inspector=inspector)
            vroot, _ = vault.connected()                         # identity check only: no lock, no journal
            folder, doc = vault.load_manifest(vroot, archive)
            where = f"vault: {archive}"
        else:
            folder = Path(envelope).expanduser()
            if folder.is_symlink() or not (folder / "manifest.json").is_file():
                if (folder / V.PRODUCTS_SIDECAR / "manifest.json").is_file():
                    return {"read_only": True, "envelope": str(folder), "status": "already final-products layout"}
                raise Refused(f"no envelope manifest in {folder}")
            doc = V.read_json(folder / "manifest.json")
            V.validate_manifest(doc)
            where = str(folder)
    except (V.VaultError, OSError, ValueError) as e:
        raise Refused(str(e))
    entries = {e["path"]: e for e in doc["entries"]}
    out = {"read_only": True, "envelope": where, "envelope_files": len(entries),
           "envelope_bytes": doc.get("total_bytes"), "problems": [],
           "note": "Proposal only: nothing was written, moved or restructured. The envelope stays readable as it is. "
                   "To adopt the layout, make a new final-products archive with `cleanup.py archive-products` from the "
                   "production (or a restored copy) and keep the envelope until the new archive verifies."}
    dpath = "exports/delivery.json"
    if dpath not in entries:
        out["problems"].append("no delivery package in the envelope: the final products cannot be identified")
        return out
    try:
        ddoc = json.loads(V.safe_under(folder / "data", dpath).read_text())
    except (V.VaultError, OSError, ValueError) as e:
        out["problems"].append(f"the archived delivery package cannot be read ({e})")
        return out
    items, problems = product_items(ddoc, set(entries))
    out["problems"] += problems
    layout, collapsed = products_layout(items, lambda r: entries[r]["sha256"], lambda r: entries[r]["size"])
    film_name = safe_name(film or ddoc.get("production") or Path(str(doc.get("source_root", "Film"))).name)
    used = {s_ for e in layout for s_ in e["sources"]}
    left = {"editable project": [0, 0], "originals": [0, 0], "production history and working files": [0, 0]}
    for rel, e in entries.items():
        if rel in used:
            continue
        low, ext = rel.casefold(), Path(rel).suffix.lower()
        key = "editable project" if low.endswith(".prproj") or is_autosave(rel) else \
            "originals" if ext in ARCHIVES | CAMERA or S.SOURCE_DIR_RE.match(Path(rel).parts[0]) else \
            "production history and working files"
        left[key][0] += 1
        left[key][1] += e["size"]
    out.update({"proposed_destination": f"{safe_collection(collection or 'Films')}/{film_name}",
                "layout": [{"path": e["path"], "kind": e["kind"], "roles": e["roles"], "from": [f"data/{x}" for x in e["sources"]],
                            "size": e["size"]} for e in layout],
                "duplicates_collapsed": collapsed,
                "not_in_final_products": {k: {"files": v[0], "bytes": v[1]} for k, v in left.items()}})
    return out


# ---------------------------------------------------------------- CLI

def print_inventory(r):
    print(f"{r['production']}: {r['files']} files, {gb(r['logical_bytes'])} logical, {gb(r['allocated_bytes'])} allocated")
    for cls in CLASSES:
        if cls in r["by_class"]:
            print(f"  {cls:28} {r['by_class'][cls]['count']:6}  {gb(r['by_class'][cls]['bytes'])}")
    if r["reclaimable_by_category"]:
        print(f"reclaimable (approved {r['approved_version'] or 'none'}):")
        for cat, b in r["reclaimable_by_category"].items():
            print(f"  {b['label']:58} {b['count']:5}  {gb(b['bytes'])}")
    print("largest:")
    for i in r["largest"][:5]:
        print(f"  {gb(i['bytes']):>10}  {i['path']}  [{i['class']}]")
    if photos_line(r.get("photos_evidence")):
        print(photos_line(r["photos_evidence"]))
    if r["quarantined_bytes"]:
        print(f"already parked in {QUARANTINE_DIR}: {gb(r['quarantined_bytes'])}")
    for b in r["blockers"]:
        print(f"BLOCKER: {b}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("inventory", "space", "approve-version", "closeout", "apply", "verify", "recover", "checkpoint",
                 "status", "list"):
        c = sub.add_parser(name)
        c.add_argument("--project", required=True)
        c.add_argument("--json", action="store_true")
        c.add_argument("--also-scan", action="append", default=[],
                       help="another folder whose .prproj files may share this production's media")
        if name in ("approve-version", "closeout"):
            c.add_argument("--version")
            c.add_argument("--keep", action="append", default=[])
            c.add_argument("--film", help="limit to one film's sequences and artifacts (text in their names)")
            c.add_argument("--by", help="who asked (recorded)")
            c.add_argument("--vault-config")
        if name == "closeout":
            c.add_argument("--profile", choices=PROFILES, default=DEFAULT_PROFILE)
        if name in ("apply", "verify", "recover", "checkpoint", "status"):
            c.add_argument("--plan", required=name != "status")
        if name == "apply":
            c.add_argument("--confirm", required=True, help="the token printed with the plan")
            c.add_argument("--exclude", action="append", default=[], help="keep this file or folder (repeatable)")
            c.add_argument("--quarantine", help="park files here instead of the Trash (same volume)")
            c.add_argument("--remove-editable-project", action="store_true",
                           help="the second confirmation that the plan may remove the editable project material "
                                "(final-products, playback): the timeline can no longer be re-edited")
            c.add_argument("--vault-config")
        if name == "verify":
            c.add_argument("--vault-config")
        if name == "recover":
            c.add_argument("--path", action="append", default=[])
    c = sub.add_parser("reclaim", help="plan the removal of local files the final-products archive covers")
    c.add_argument("--project", required=True)
    c.add_argument("--products-archive", help="vault-relative final-products archive")
    c.add_argument("--products-folder", help="local final-products folder")
    c.add_argument("--by")
    c.add_argument("--vault-config")
    c.add_argument("--json", action="store_true")
    c = sub.add_parser("archive-products", help="the final-products archive: <Collection>/<Film>/ + .provenance/")
    c.add_argument("--project", required=True)
    c.add_argument("--to", help="a local folder the director names (works without a vault)")
    c.add_argument("--vault", action="store_true", help="into the configured Film Vault (identity-checked)")
    c.add_argument("--collection", help="collection folder (vault default: Films)")
    c.add_argument("--film", help="film folder name (default: the delivery package's production)")
    c.add_argument("--extra", action="append", default=[], help="another explicitly approved deliverable (repeatable)")
    c.add_argument("--apply", action="store_true", help="copy and verify (default: report the layout only)")
    c.add_argument("--vault-config")
    c = sub.add_parser("migration-proposal", help="read-only: how an existing envelope maps to the new layout")
    c.add_argument("--envelope", help="an envelope folder (manifest.json + data/)")
    c.add_argument("--archive", help="a vault-relative envelope (read-only)")
    c.add_argument("--collection")
    c.add_argument("--film")
    c.add_argument("--vault-config")
    c = sub.add_parser("record-copy", help="record a verified second independent copy of one original")
    c.add_argument("--project", required=True)
    c.add_argument("--path", required=True, help="the original, relative to the production")
    c.add_argument("--copy", required=True, help="absolute path of the copy on another volume")
    c.add_argument("--by")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "reclaim":
            plan, d = make_reclaim_plan(a.project, a.products_archive, a.products_folder, by=a.by,
                                        vault_config=a.vault_config)
            if a.json:
                print(json.dumps({"plan_id": plan["plan_id"], "token": plan["token"], "plan": str(d / "plan.json"),
                                  "summary": str(d / "summary.md"), "blockers": plan["blockers"]}, indent=1))
            else:
                print((d / "summary.md").read_text())
            return 2 if plan["blockers"] else 0
        if a.cmd in ("archive-products", "migration-proposal", "record-copy"):
            if a.cmd == "archive-products":
                r = archive_products(a.project, to=a.to, vault=a.vault, collection=a.collection, film=a.film,
                                     extras=a.extra, apply=a.apply, vault_config=a.vault_config)
            elif a.cmd == "migration-proposal":
                r = migration_proposal(envelope=a.envelope, archive=a.archive, vault_config=a.vault_config,
                                       collection=a.collection, film=a.film)
            else:
                r = record_copy(a.project, a.path, a.copy, by=a.by)
            print(json.dumps(r, indent=1, ensure_ascii=False))
            return 0
        if a.cmd in ("inventory", "space"):
            r = inventory(a.project, also_scan=a.also_scan)
            print(json.dumps(r, indent=1)) if a.json else print_inventory(r)
            return 0
        if a.cmd in ("approve-version", "closeout"):
            plan, d = make_plan(a.project, a.cmd, version=a.version, keep=a.keep, film=a.film,
                                profile=getattr(a, "profile", None) or DEFAULT_PROFILE, by=a.by,
                                vault_config=a.vault_config, also_scan=a.also_scan)
            if a.json:
                print(json.dumps({"plan_id": plan["plan_id"], "token": plan["token"], "plan": str(d / "plan.json"),
                                  "summary": str(d / "summary.md"), "blockers": plan["blockers"]}, indent=1))
            else:
                print((d / "summary.md").read_text())
                print(f"plan: {d / 'plan.json'}")
            return 2 if plan["blockers"] else 0
        if a.cmd == "apply":
            r = apply_plan(a.project, a.plan, a.confirm, a.exclude, a.quarantine, a.remove_editable_project,
                           vault_config=a.vault_config, also_scan=a.also_scan)
        elif a.cmd == "verify":
            r = verify_plan(a.project, a.plan, vault_config=a.vault_config)
            if r.get("ok"):
                print("next: `splice.py housekeeping` (read-only, across productions; references/housekeeping.md)", file=sys.stderr)
        elif a.cmd == "recover":
            r = recover(a.project, a.plan, a.path)
        elif a.cmd == "checkpoint":
            r = checkpoint(a.project, a.plan)
        else:
            r = plan_list(a.project)
            if getattr(a, "plan", None):
                r = [p for p in r if p["plan_id"] == a.plan]
        print(json.dumps(r, indent=1, ensure_ascii=False))
        if isinstance(r, dict) and (r.get("ok") is False or r.get("refused")):
            return 2
        return 0
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
