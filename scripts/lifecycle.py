#!/usr/bin/env python3
"""SPLICE87 production lifecycle: Active -> Editing -> Review -> Approved -> Local cleanup -> Archived.

Standard library only. Harness-neutral. A production's state lives in <production>/.film-editor/lifecycle.json
(schema-validated); a machine index in FILM_EDITOR_HOME/productions.json keeps the state of productions whose
local folder is gone. See references/lifecycle.md.

  lifecycle.py status   [--project ROOT ...] [--json]          every production in storage-policy production_roots
  lifecycle.py show     --project ROOT [--json]
  lifecycle.py set      STATE --project ROOT --by WHO [--note TEXT] [--approved-by NAME] [--deliverable SEQ ...]
                        [--archive VAULT_RELATIVE] [--vault-config FILE]
  lifecycle.py verify   --project ROOT [--archive VAULT_RELATIVE] [--vault-config FILE] [--json]   read-only guard run
  lifecycle.py exception --project ROOT --reason TEXT --approved-by NAME --keep PATH [--keep PATH ...]
  lifecycle.py validate FILE

Rules (enforced):
- Only the transitions in TRANSITIONS are allowed; anything else is refused with the allowed next states.
- review -> approved needs --approved-by (the director) and at least one deliverable sequence name.
- approved -> local-cleanup needs the vault project copy verified: the archive envelope on the connected,
  identity-checked Film Vault is intact (every file re-hashed against its manifest), it holds a .prproj, every
  media file the deliverable sequences reference resolves on the vault with matching size and SHA-256, and a full
  local<->vault comparison finds zero local files without an identical vault copy. Only then may local copies be
  removed (vault.py reclaim-plan / reclaim-apply, with the director's approval; this tool deletes no media).
- Alternatively (the default policy, final products only): --products-archive REL (vault) or --products-folder DIR
  names a final-products archive (cleanup.py archive-products); its .provenance/manifest.json is re-verified and
  every local file must be archived and identical, an original verifiably preserved (vault envelope or second
  independent copy; never Apple Photos alone), excepted, or left out by the applied final-products closeout (its
  editability confirmation recorded). The record says which kind (archive_kind).
- local-cleanup -> archived re-runs that verification on what is left and needs the local cleanup completed (no
  local files but this state file) or an explicit recorded exception (`exception`, with reason and approver)
  covering every file kept. Archiving writes the record beside the vault envelope and into the machine index, then
  removes only the local state file and empty folders, so the production root holds active productions only.
- Productions listed in storage-policy `protected_productions` are never touched: every command but `status`
  refuses them, and `status` does not read inside them.

Exit codes: 0 ok, 2 refused (guard, protected, invalid state), 1 usage/internal error.
"""
import argparse
import datetime as dt
import gzip
import json
import os
import re
import sys
import tempfile
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))
import storage as S  # noqa: E402
import vault as V  # noqa: E402

SCHEMA = 1
KIND = "film-editor/production-lifecycle"
STATE_FILE = ".film-editor/lifecycle.json"
INDEX_FILE = "productions.json"
STATES = ["active", "editing", "review", "approved", "local-cleanup", "archived"]
LABELS = {"active": "Active", "editing": "Editing", "review": "Review", "approved": "Approved",
          "local-cleanup": "Local cleanup", "archived": "Archived"}
TRANSITIONS = {
    "active": {"editing"},
    "editing": {"review"},
    "review": {"editing", "approved"},
    "approved": {"editing", "local-cleanup"},       # back to editing reopens the cut
    "local-cleanup": {"approved", "archived"},      # back to approved abandons cleanup (nothing is restored)
    "archived": {"active"},                         # restored from the vault for a new cut
}
WORKING = {"active", "editing", "review"}          # what a production root (the production roots) should hold
IGNORED_NAMES = {".DS_Store"}
MEDIA_TAGS = {"filepath", "actualmediafilepath", "pathurl", "mediafilepath"}


class Refused(Exception):
    pass


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------- state file + schema

def validate(doc):
    """Problems with a lifecycle document (empty list when valid). Hand-written: the skill is stdlib only."""
    errs = []
    if not isinstance(doc, dict):
        return ["not a JSON object"]
    if doc.get("schema") != SCHEMA:
        errs.append(f"schema must be {SCHEMA}")
    if doc.get("kind") != KIND:
        errs.append(f"kind must be {KIND!r}")
    if not isinstance(doc.get("production"), str) or not doc.get("production"):
        errs.append("production must be a non-empty string")
    if doc.get("state") not in STATES:
        errs.append(f"state must be one of {STATES}")
    for key in ("deliverables",):
        v = doc.get(key, [])
        if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
            errs.append(f"{key} must be a list of non-empty strings")
    if "archive" in doc and doc["archive"] is not None:
        try:
            V.safe_relative(doc["archive"])
        except V.VaultError as e:
            errs.append(f"archive: {e}")
    if doc.get("archive_kind") not in (None, "envelope", "final-products"):
        errs.append("archive_kind must be envelope or final-products")
    if doc.get("products_archive") is not None:
        try:
            V.safe_relative(doc["products_archive"])
        except V.VaultError as e:
            errs.append(f"products_archive: {e}")
    for key in ("records_archives",):
        ra = doc.get(key)
        if ra is not None and (not isinstance(ra, list) or not all(isinstance(x, str) and x for x in ra)):
            errs.append(f"{key} must be a list of vault-relative paths")
    au = doc.get("authorizations")
    if au is not None:
        if not isinstance(au, list):
            errs.append("authorizations must be a list")
        else:
            for a in au:
                if not isinstance(a, dict) or not all(isinstance(a.get(k), str) and a.get(k) for k in AUTH_REQUIRED) \
                        or a.get("status") not in AUTH_STATUSES or not isinstance(a.get("subjects"), list) \
                        or not all(isinstance(x, str) and x for x in a["subjects"]) \
                        or not isinstance(a.get("bindings", {}), dict) \
                        or not all(isinstance(v, dict) and isinstance(v.get("sha256"), str) and isinstance(v.get("path"), str)
                                   for v in (a.get("bindings") or {}).values()):
                    errs.append(f"authorization {a.get('id') if isinstance(a, dict) else a!r} is malformed")
            ids = [a.get("id") for a in au if isinstance(a, dict)]
            if len(ids) != len(set(ids)):
                errs.append("authorization ids must be unique")
    oa = doc.get("originals_archives")
    if oa is not None:
        if not isinstance(oa, list) or not all(isinstance(x, str) and x for x in oa):
            errs.append("originals_archives must be a list of vault-relative paths")
        else:
            for x in oa:
                try:
                    V.safe_relative(x)
                except V.VaultError as e:
                    errs.append(f"originals_archives: {e}")
    pf = doc.get("products_folder")
    if pf is not None and not (isinstance(pf, str) and pf.startswith("/")):
        errs.append("products_folder must be an absolute path")
    rel = doc.get("relocated", {})
    if not isinstance(rel, dict) or not all(isinstance(k, str) and isinstance(v, str) and v.startswith("/")
                                            for k, v in rel.items()):
        errs.append("relocated must map relative paths to absolute vault paths")
    ex = doc.get("cleanup_exception")
    if ex is not None:
        if not isinstance(ex, dict) or not all(isinstance(ex.get(k), str) and ex.get(k).strip()
                                               for k in ("reason", "approved_by", "at")):
            errs.append("cleanup_exception needs non-empty reason, approved_by and at")
        elif not isinstance(ex.get("keep"), list) or not ex["keep"] or not all(isinstance(k, str) and k for k in ex["keep"]):
            errs.append("cleanup_exception.keep must be a non-empty list of relative paths")
    hist = doc.get("history")
    if not isinstance(hist, list):
        errs.append("history must be a list")
    else:
        prev = "active"                     # every production starts Active; the chain starts there
        for i, h in enumerate(hist):
            if not isinstance(h, dict) or h.get("to") not in STATES or not h.get("at") or not h.get("by"):
                errs.append(f"history[{i}] needs at, by and a valid to")
                continue
            if h.get("from") not in STATES:
                errs.append(f"history[{i}].from is not a state")
            elif h["to"] not in TRANSITIONS[h["from"]]:
                errs.append(f"history[{i}] {h['from']} -> {h['to']} is not an allowed transition")
            if h.get("from") != prev:
                errs.append(f"history[{i}] starts from {h.get('from')} but the previous entry ended at {prev}")
            prev = h["to"]
        if hist and isinstance(hist[-1], dict) and doc.get("state") in STATES and hist[-1].get("to") != doc["state"]:
            errs.append("state differs from the last history entry")
        if not hist and doc.get("state") not in (None, "active"):
            errs.append("a production with no history is Active")
    return errs


def fresh(production):
    return {"schema": SCHEMA, "kind": KIND, "production": production, "state": "active", "deliverables": [],
            "history": []}


def state_path(prod):
    return Path(prod) / STATE_FILE


def load(prod):
    """The production's lifecycle document; an unrecorded production is Active. An invalid file is refused,
    never silently reset."""
    p = state_path(prod)
    if not p.is_file():
        doc = fresh(Path(prod).name)
        doc["unrecorded"] = True
        return doc
    try:
        doc = json.loads(p.read_text())
    except ValueError as e:
        raise Refused(f"{p} is not valid JSON: {e}")
    errs = validate(doc)
    if errs:
        raise Refused(f"{p} is invalid: " + "; ".join(errs))
    return doc


def write_atomic(path, doc):
    path = Path(path)
    if path.is_symlink():
        raise Refused(f"refusing a symlink state file: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".lifecycle-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(doc, f, indent=1, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def final_products_kind(doc):
    return (doc or {}).get("archive_kind") == "final-products"


def record_path(doc, vault_config=None, inspector=None):
    """Where the lifecycle record is kept outside the production: beside the envelope's manifest (outside data/),
    or, for a final-products archive, in its .provenance/ sidecar (on the vault or in the named local folder)."""
    if final_products_kind(doc):
        if doc.get("products_archive"):
            vroot, _ = vault_root(vault_config, inspector)
            return V.safe_under(vroot, doc["products_archive"]) / V.PRODUCTS_SIDECAR / V.PRODUCTS_RECORD
        return Path(doc["products_folder"]) / V.PRODUCTS_SIDECAR / V.PRODUCTS_RECORD
    vroot, _ = vault_root(vault_config, inspector)
    return V.safe_under(vroot, doc["archive"]) / "lifecycle.json"


def stored_record(rec, vault_config=None, inspector=None):
    """The lifecycle record an index entry points to (envelope or final-products archive), or None."""
    if final_products_kind(rec):
        try:
            p = record_path(rec, vault_config, inspector)
            if not p.is_file():
                return None
            doc = V.read_json(p)
        except (V.VaultError, OSError, ValueError) as e:
            raise Refused(f"cannot read the final-products lifecycle record: {e}")
        errs = validate(doc)
        if errs:
            raise Refused(f"{p} is invalid: " + "; ".join(errs))
        return doc
    return vault_record(rec["archive"], vault_config, inspector)


def _has_archive(rec):
    return bool(rec and (rec.get("archive") or rec.get("products_archive") or rec.get("products_folder")))


def vault_record(archive, vault_config=None, inspector=None):
    """The lifecycle record kept beside a vault archive envelope (outside data/), or None."""
    vroot, _ = vault_root(vault_config, inspector)
    try:
        p = V.safe_under(vroot, archive) / "lifecycle.json"
        if not p.is_file():
            return None
        doc = V.read_json(p)
    except (V.VaultError, OSError, ValueError) as e:
        raise Refused(f"cannot read the vault lifecycle record for {archive}: {e}")
    errs = validate(doc)
    if errs:
        raise Refused(f"{p} is invalid: " + "; ".join(errs))
    return doc


def load_any(prod, vault_config=None, inspector=None):
    """The local record; when local cleanup removed it (or the whole folder), the copy beside the vault archive
    that the index names."""
    rec = load_index()["productions"].get(index_key(prod))
    if state_path(prod).is_file():
        local = load(prod)
        if _has_archive(rec) and rec.get("state") in ("local-cleanup", "archived"):
            try:                     # a production restored from the vault brings back the state it was archived with
                newer = stored_record(rec, vault_config, inspector)
            except Refused:
                newer = None         # vault unplugged: the local record stands
            if newer and len(newer["history"]) > len(local["history"]) and \
                    newer["history"][:len(local["history"])] == local["history"]:
                return newer
        return local
    if _has_archive(rec) and rec.get("state") in ("local-cleanup", "archived"):
        doc = stored_record(rec, vault_config, inspector)
        if doc is not None:
            return doc
        where = rec.get("archive") or rec.get("products_archive") or rec.get("products_folder")
        raise Refused(f"{Path(prod).name}: the index says {rec['state']} at {where}, but no lifecycle record is "
                      "kept there")
    if not Path(prod).is_dir():
        raise Refused(f"production folder not found: {prod}")
    return load(prod)


def save(prod, doc):
    doc = {k: v for k, v in doc.items() if k != "unrecorded"}
    errs = validate(doc)
    if errs:
        raise Refused("refusing to write an invalid lifecycle document: " + "; ".join(errs))
    write_atomic(state_path(prod), doc)
    return doc


def index_path():
    return S.home_dir() / INDEX_FILE


def load_index():
    p = index_path()
    if not p.is_file():
        return {"schema": SCHEMA, "productions": {}}
    try:
        doc = json.loads(p.read_text())
    except ValueError as e:
        raise Refused(f"{p} is not valid JSON: {e}")
    if doc.get("schema") != SCHEMA or not isinstance(doc.get("productions"), dict):
        raise Refused(f"{p} is not a lifecycle index")
    return doc


def update_index(prod, doc, local_present=True):
    idx = load_index()
    idx["productions"][index_key(prod)] = {"production": doc["production"], "path": resolved(prod), "state": doc["state"],
                                          "archive": doc.get("archive"), "archive_kind": doc.get("archive_kind"),
                                          "products_archive": doc.get("products_archive"),
                                          "products_folder": doc.get("products_folder"), "local_present": local_present,
                                          "updated_at": now()}
    write_atomic(index_path(), idx)


def _name_key(name):
    return unicodedata.normalize("NFC", str(name)).casefold()


def is_protected(prod, pol):
    """True when the path is, or is inside, a production named in protected_productions. Compared on the path as
    given and as resolved (`..`, `.`, symlink aliases), NFC-normalized and case-folded (APFS is usually
    case-insensitive and stores either Unicode form)."""
    names = {_name_key(n) for n in pol.get("protected_productions") or []}
    if not names:
        return False
    p = Path(prod).expanduser()
    candidates = [Path(os.path.abspath(p))]
    try:
        candidates.append(p.resolve())
    except (OSError, RuntimeError):
        pass
    return any(_name_key(part) in names for c in candidates for part in c.parts)


def resolved(prod):
    try:
        return str(Path(prod).expanduser().resolve())
    except (OSError, RuntimeError):
        return os.path.abspath(Path(prod).expanduser())


def index_key(prod):
    """The index key of a production: its resolved path, NFC-normalized and case-folded (APFS is usually
    case-insensitive and stores either Unicode form). The record keeps the path itself."""
    return unicodedata.normalize("NFC", resolved(prod)).casefold()


# ---------------------------------------------------------------- the archival gate other commands call

ARCHIVAL_STATES = ("approved", "local-cleanup", "archived")      # vault archive copy, relocation to the vault
CLEANUP_STATES = ("local-cleanup",)                              # removal of local copies (vault.py reclaim)


def production_of(path, pol):
    """The production folder a path belongs to: the child of a policy production root that holds it, else the
    nearest folder at or above it (below the home folder) with a .film-editor/ folder, a CLAUDE.md or a .prproj.
    None when the path is no production's."""
    p = Path(path).expanduser()
    try:
        p = p.resolve()
    except (OSError, RuntimeError):
        p = Path(os.path.abspath(p))
    for r in pol.get("production_roots") or []:
        try:
            r = Path(r).expanduser().resolve()
        except (OSError, RuntimeError):
            continue
        if p != r and p.is_relative_to(r):
            return r / p.relative_to(r).parts[0]
    for c in [p, *p.parents]:
        if c == Path.home() or c == Path(c.anchor):
            break
        if (c / ".film-editor").is_dir() or (c / "CLAUDE.md").is_file() or \
                (c.is_dir() and any(is_project_file(x) for x in c.iterdir() if x.is_file())):
            return c
    # no marker at or above the path: a project kept in a sub-folder (Prod/Premiere/a.prproj) still makes the
    # nearest ancestor holding one, within SHALLOW levels, the production. The path's own subtree is left to
    # productions_within (a folder of productions is refused there). Fail closed if it cannot be read.
    temp_roots = _temp_roots()
    for c in p.parents:
        if c == Path.home() or c == Path(c.anchor) or c in temp_roots:
            break  # a shared temp folder is never a production, whatever other sessions left in it
        try:
            if c.is_dir() and _marker_below(c, SHALLOW):
                return c
        except OSError as e:
            raise Refused(f"cannot check whether {c} holds a production ({e}); refusing") from e
    return None


SHALLOW = 1


def _temp_roots():
    """The shared temp folders (resolved): a stray project file left there by another session must not make the
    whole folder read as one production, or every test and tool working in a temp subfolder is refused."""
    roots = set()
    for r in (tempfile.gettempdir(), "/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp"):
        try:
            roots.add(Path(r).resolve())
        except (OSError, RuntimeError):
            pass
    return roots


def is_project_file(path):
    """A Premiere project: a .prproj that is not an AppleDouble companion (`._name.prproj`, macOS metadata written on
    exFAT and other non-Apple volumes; storage.is_appledouble checks the name and the magic, so a real project that
    merely starts with `._` still counts)."""
    path = Path(path)
    return path.name.endswith(".prproj") and not S.is_appledouble(path)


def _marker_below(c, depth):
    """A Premiere project (.prproj) in a folder up to `depth` levels below c (hidden folders and links not followed)."""
    for x in c.iterdir():
        if x.is_symlink() or not x.is_dir() or x.name.startswith("."):
            continue
        if _has_project(x) or (depth > 1 and _marker_below(x, depth - 1)):
            return True
    return False


def _has_project(c):
    try:
        return any(is_project_file(x) and x.is_file() for x in c.iterdir())
    except PermissionError:      # a sibling folder this user cannot read is not this path's production
        return False


def _is_production_dir(c):
    try:
        return (c / ".film-editor").is_dir() or (c / "CLAUDE.md").is_file() or \
            any(is_project_file(x) and x.is_file() for x in c.iterdir())
    except OSError:
        return False


def productions_within(path, pol, depth=4):
    """Productions at or below a path that belongs to no single production: every policy production root at or
    under it, and every folder (to `depth` levels, links not followed) that looks like a production."""
    p = Path(os.path.abspath(Path(path).expanduser()))
    try:
        p = p.resolve()
    except (OSError, RuntimeError):
        pass
    found = []
    for r in pol.get("production_roots") or []:
        try:
            r = Path(r).expanduser().resolve()
        except (OSError, RuntimeError):
            continue
        if r == p or r.is_relative_to(p):
            found.append(r)
    if p.is_dir():
        base = len(p.parts)
        for d, dirs, _ in os.walk(p, followlinks=False):
            if len(Path(d).parts) - base >= depth:
                dirs[:] = []
            dirs[:] = [x for x in dirs if not x.startswith(".") and not os.path.islink(os.path.join(d, x))]
            if Path(d) != p and _is_production_dir(Path(d)):
                found.append(Path(d))
                dirs[:] = []
    return found


def recorded_inside(path, top):
    """The film a path belongs to when `top` (a child of a production root) is only a folder of productions, such as
    a channel: the direct child of `top` holding `path`, if it has its own lifecycle record (a real file, not a link)
    and its own CLAUDE.md or project file. `top` itself must be no production (no .film-editor/, CLAUDE.md or project
    file directly in it). Otherwise None, so a stray record deeper inside never answers for a production.
    Only copy-only commands may use the answer: the reclaim and cleanup scans do not read sibling films."""
    top = Path(top)
    if (top / ".film-editor").exists() or (top / "CLAUDE.md").exists() or not top.is_dir() or \
            any(is_project_file(x) for x in top.iterdir() if x.is_file()):
        return None
    p = Path(path).expanduser().resolve()
    if p == top or not p.is_relative_to(top):
        return None
    film = top / p.relative_to(top).parts[0]
    record = state_path(film)
    if not record.is_file() or record.is_symlink() or record.parent.is_symlink():
        return None
    return film if (film / "CLAUDE.md").is_file() or _has_project(film) else None


def gate(path, allowed, action, pol=None, channel_films=False):
    """Refuse an archival, cleanup or relocation command on a production that is protected or not in an allowed
    state. A path that is a production root, or holds productions without being inside one (a folder of
    productions, an ancestor), is refused outright: name one production at a time. A path that belongs to no
    production and holds none (a Takeout folder, scratch) passes. Returns the production's state (or None).
    Closing a project in Premiere never changes the state: only lifecycle.py set does.
    channel_films lets a film inside a channel folder answer with its own record; pass it only where nothing is
    removed or moved."""
    pol = pol if pol is not None else S.load_policy()
    if is_protected(path, pol):
        raise Refused(f"{action} refused: {Path(index_key(path)).name} is a protected production (never touched)")
    prod = production_of(path, pol)
    if prod is None:
        inner = productions_within(path, pol)
        if inner:
            names = ", ".join(sorted({x.name for x in inner})[:5])
            raise Refused(f"{action} refused: {path} holds productions ({names}{' ...' if len(inner) > 5 else ''}); "
                          "name one production at a time, so each is checked against its lifecycle")
        return None
    if is_protected(prod, pol):
        raise Refused(f"{action} refused: {prod.name} is a protected production (never touched)")
    if not prod.is_dir():
        raise Refused(f"{action} refused: the production folder {prod} is missing, so its lifecycle cannot be checked")
    if channel_films:
        prod = recorded_inside(path, prod) or prod
    if is_protected(prod, pol):
        raise Refused(f"{action} refused: {prod.name} is a protected production (never touched)")
    doc = load(prod)
    if doc["state"] not in allowed:
        need = " or ".join(LABELS[s] for s in allowed)
        raise Refused(f"{action} refused: {prod.name} is {LABELS[doc['state']]}"
                      + (" (no lifecycle recorded: Active)" if doc.get("unrecorded") else "")
                      + f"; it must be {need} (lifecycle.py set approved, with the director's approval)")
    return doc["state"]


# ---------------------------------------------------------------- Premiere project: deliverable sequence media

def _read_prproj(path):
    raw = Path(path).read_bytes()
    try:
        raw = gzip.decompress(raw)
    except OSError:
        pass
    return ET.fromstring(raw)


def _local(tag):
    return tag.split("}")[-1]


def _decode(raw):
    raw = raw.strip()
    if raw.lower().startswith("file:"):
        u = urllib.parse.urlsplit(raw)
        if u.netloc and u.netloc != "localhost":
            return None
        return urllib.parse.unquote(u.path)
    return raw if raw.startswith("/") else None


def sequence_media(prproj, names):
    """{sequence name: [{"paths": [absolute path, ...], "undecodable": [raw, ...]} per Media object]} for the named
    sequences. Every sequence carrying a name counts (duplicates are all checked). Walks the project's object graph
    (ObjectRef / ObjectURef to ObjectID / ObjectUID) from each Sequence, so nested sequences, subclips and
    multicam sources count. Over-inclusion only makes the guard stricter. A Media object with no path field at all
    (generated media) is left out; one whose path fields do not decode to absolute paths is reported as
    undecodable. Missing names are omitted."""
    root = _read_prproj(prproj)
    by_id = {}
    for el in root.iter():
        for attr in ("ObjectID", "ObjectUID"):
            if el.get(attr):
                by_id[el.get(attr)] = el
    out = {}
    for seq in (el for el in root.iter() if _local(el.tag) == "Sequence"):
        name = next((c.text.strip() for c in seq if _local(c.tag) == "Name" and c.text), None)
        if name not in names:
            continue
        seen, stack, media = set(), [seq], []
        while stack:
            el = stack.pop()
            if id(el) in seen:
                continue
            seen.add(id(el))
            if _local(el.tag) == "Media":
                raws = [c.text.strip() for c in el.iter() if _local(c.tag).lower() in MEDIA_TAGS and c.text and c.text.strip()]
                if raws:
                    decoded = [(r, _decode(r)) for r in raws]
                    media.append({"paths": list(dict.fromkeys(d for _, d in decoded if d)),
                                  "undecodable": [r for r, d in decoded if not d]})
            for d in el.iter():
                for attr in ("ObjectRef", "ObjectURef"):
                    target = by_id.get(d.get(attr)) if d.get(attr) else None
                    if target is not None and id(target) not in seen:
                        stack.append(target)
        out.setdefault(name, []).extend(media)
    return out


def sequence_nesting(prproj):
    """({sequence name: sorted names of the OTHER sequences reachable from it}, [every sequence name in the file]).
    Same object-graph walk as sequence_media (ObjectRef / ObjectURef), so a nested sequence, a sequence inside a
    subclip or a multicam counts, transitively. Over-inclusion only makes a guard stricter. Duplicated names merge."""
    root = _read_prproj(prproj)
    by_id = {}
    for el in root.iter():
        for attr in ("ObjectID", "ObjectUID"):
            if el.get(attr):
                by_id[el.get(attr)] = el

    def name_of(seq):
        return next((c.text.strip() for c in seq if _local(c.tag) == "Name" and c.text), None)
    nested, names = {}, []
    for seq in (el for el in root.iter() if _local(el.tag) == "Sequence"):
        name = name_of(seq)
        if name is None:
            continue
        names.append(name)
        seen, stack, found = set(), [seq], set()
        while stack:
            el = stack.pop()
            if id(el) in seen:
                continue
            seen.add(id(el))
            if _local(el.tag) == "Sequence" and el is not seq and name_of(el):
                found.add(name_of(el))
            for d in el.iter():
                for attr in ("ObjectRef", "ObjectURef"):
                    target = by_id.get(d.get(attr)) if d.get(attr) else None
                    if target is not None and id(target) not in seen:
                        stack.append(target)
        nested.setdefault(name, set()).update(found - {name})
    return {n: sorted(v) for n, v in nested.items()}, list(dict.fromkeys(names))


# ---------------------------------------------------------------- vault verification

def vault_root(vault_config=None, inspector=None):
    """(root, Vault) for the registered, mounted, identity-checked Film Vault, or Refused."""
    cfg = Path(vault_config) if vault_config else S.home_dir() / "vault.json"
    vault = V.Vault(cfg, inspector=inspector)
    try:
        root, _ = vault.connected()
    except V.VaultError as e:
        raise Refused(f"Film Vault not usable: {e}")
    return root, vault


def _envelope_of(path, vroot):
    """(envelope folder, manifest) for a vault file inside some archive envelope's data/, else (None, None)."""
    cur = Path(path).parent
    while cur != vroot and cur.is_relative_to(vroot):
        if cur.name == "data" and (cur.parent / "manifest.json").is_file():
            try:
                doc = V.read_json(cur.parent / "manifest.json")
                V.validate_manifest(doc)
                return cur.parent, doc
            except (V.VaultError, OSError, ValueError, KeyError):
                return None, None
        cur = cur.parent
    return None, None


def _originals_index(vroot, archives, problems):
    """{(size, sha256): vault path} over verified originals envelopes (vault.py archive of camera originals kept
    outside the production). A missing, unreadable or unverified envelope is a problem, never silently skipped."""
    index = {}
    for rel in archives:
        try:
            folder = V.safe_under(vroot, rel)
            m = V.read_json(folder / "manifest.json")
            V.validate_manifest(m)
        except (V.VaultError, OSError, ValueError, KeyError) as e:
            problems.append(f"originals archive {rel}: no valid manifest ({e})")
            continue
        if m.get("status") != "verified":
            problems.append(f"originals archive {rel} is not verified (status {m.get('status')!r})")
            continue
        for e in m["entries"]:
            index.setdefault((e["size"], e["sha256"]), folder / "data" / e["path"])
    return index


RECORDS_DIR = ".film-editor"
RECORDS_SUFFIX = " — Lifecycle Records"


def snapshot_records(prod, doc, vault):
    """Copy the production's mutable lifecycle records (.film-editor/, without the state file) into a new, immutable,
    verified vault envelope `<archive> — Lifecycle Records/<UTC time>` and record it. The editable-project envelope
    stays immutable; records written after it (cleanup plans, journals, hand-offs) are preserved here, each snapshot
    with its own manifest, instead of invalidating the archive."""
    src = Path(prod) / RECORDS_DIR
    if src.is_symlink() or not src.is_dir() or not doc.get("archive"):
        return None
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    rel = f"{doc['archive']}{RECORDS_SUFFIX}/{stamp}"
    skip = [n for n in os.listdir(src) if n == Path(STATE_FILE).name or n.startswith(".lifecycle-")]
    vault.archive(src, rel, exclude=skip)
    doc["records_archives"] = [*(doc.get("records_archives") or []), rel]
    return rel


def _records_index(vroot, doc, problems):
    """{path relative to .film-editor: entry} of the latest records snapshot, or {} (a problem when unreadable)."""
    rels = doc.get("records_archives") or []
    if not rels:
        return {}
    try:
        m = V.read_json(V.safe_under(vroot, rels[-1]) / "manifest.json")
        V.validate_manifest(m)
    except (V.VaultError, OSError, ValueError, KeyError) as e:
        problems.append(f"records archive {rels[-1]}: no valid manifest ({e})")
        return {}
    if m.get("status") != "verified":
        problems.append(f"records archive {rels[-1]} is not verified (status {m.get('status')!r})")
        return {}
    return {e["path"]: e for e in m["entries"]}


def verify_vault_copy(prod, doc, vroot, archive=None, hasher=None, vault=None, originals=None):
    """The guard for leaving Approved. Returns a report with `ok` and `problems`.

    `originals` (default: the doc's `originals_archives`) names vault envelopes holding camera originals that the
    deliverables reference from outside the production. Such a reference passes only when the local file's bytes
    (size and SHA-256) equal a file recorded in one of them, and that vault file re-hashes to its manifest."""
    hasher = hasher or V.sha256
    prod = Path(prod)
    archive = archive or doc.get("archive")
    originals = list(originals if originals is not None else doc.get("originals_archives") or [])
    problems = []
    rep = {"archive": archive, "deliverables": list(doc.get("deliverables") or []), "problems": problems,
           "media_checked": 0, "local_files": 0, "local_matched": 0, "local_relocated": 0, "unique_local": [],
           "originals_archives": originals, "external_matched": 0, "local_records": 0,
           "records_archive": (doc.get("records_archives") or [None])[-1]}
    if prod.is_symlink():
        problems.append(f"{prod} is a symlink: name the production folder itself")
        rep["ok"] = False
        return rep
    if not archive:
        problems.append("no vault archive recorded: pass --archive VAULT_RELATIVE (the vault.py archive destination)")
        rep["ok"] = False
        return rep
    try:
        folder = V.safe_under(vroot, archive)
        mpath = folder / "manifest.json"
        manifest = V.read_json(mpath)
        V.validate_manifest(manifest)
    except (V.VaultError, OSError, ValueError, KeyError) as e:
        problems.append(f"vault archive {archive}: no valid manifest ({e})")
        rep["ok"] = False
        return rep
    if manifest.get("status") != "verified":
        problems.append(f"vault archive {archive} is not verified (status {manifest.get('status')!r}): rerun vault.py archive")
    data = folder / "data"
    if vault is not None:                              # re-hash every archived file against its manifest
        try:
            vault.verify_files(folder, manifest, hasher=hasher)
        except V.VaultError as e:
            problems.append(f"vault archive {archive} integrity: {e}")
    else:
        problems.append("vault integrity not checked (no connected Vault given)")
    entries = {e["path"]: e for e in manifest["entries"]}
    by_content = {(e["size"], e["sha256"]) for e in manifest["entries"]}
    source_root = Path(manifest.get("source_root") or prod)
    external = _originals_index(vroot, originals, problems)
    records = _records_index(vroot, doc, problems)
    external_sizes = {s for s, _ in external}

    # 1. a project copy on the vault, and every deliverable sequence's media on the vault
    projects = [p for p in entries if is_project_file(data / p) and not S.is_backup_project("/" + p, "/")]
    rep["vault_projects"] = projects
    if not projects:
        problems.append(f"vault archive {archive} holds no Premiere project (.prproj)")
    if not rep["deliverables"]:
        problems.append("no deliverable sequences recorded (set them when approving: --deliverable NAME)")
    found = {}
    for rel in projects:
        try:
            for name, media in sequence_media(data / rel, set(rep["deliverables"])).items():
                found.setdefault(name, []).extend(media)
        except (OSError, ET.ParseError, EOFError) as e:
            problems.append(f"{rel}: cannot read the vault project copy ({e})")
    for name in rep["deliverables"]:
        if name not in found:
            problems.append(f"deliverable sequence {name!r} not found in the vault project copy")
    cache = {}

    def on_vault(p, shown):
        """None when vault file p is a regular file recorded in an archive manifest with matching size and SHA-256."""
        p = Path(os.path.normpath(p))
        if not p.is_relative_to(vroot):
            return f"{shown}: outside the production and the vault"
        if p.is_symlink() or not p.is_file():
            return f"{shown}: not on the vault ({p})"
        env, mdoc = (folder, manifest) if p.is_relative_to(data) else _envelope_of(p, vroot)
        if env is None:
            return f"{shown}: on the vault but in no archive manifest, so no recorded checksum"
        rel = str(p.relative_to(env / "data"))
        e = entries.get(rel) if env == folder else {x["path"]: x for x in mdoc["entries"]}.get(rel)
        if e is None:
            return f"{shown}: not recorded in the manifest of {env.relative_to(vroot)}"
        if p.stat().st_size != e["size"]:
            return f"{shown}: size {p.stat().st_size} differs from the manifest ({e['size']})"
        if str(p) not in cache:
            cache[str(p)] = hasher(p)
        if cache[str(p)] != e["sha256"]:
            return f"{shown}: SHA-256 differs from the manifest"
        return None

    # relocation links (storage_relocate.py): recorded at Local cleanup, plus any still present locally
    relocated = dict(doc.get("relocated") or {})
    for fp in walk(prod):
        if fp.is_symlink():
            try:
                target = fp.resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            if target.is_relative_to(vroot):
                relocated[str(fp.relative_to(prod))] = str(target)
    rep["relocated"] = relocated

    def reference(path):
        """None when a project reference resolves on the vault, verified."""
        p = Path(os.path.normpath(path))
        if p.is_relative_to(vroot):
            return on_vault(p, path)
        if p.is_relative_to(source_root):
            rel = str(p.relative_to(source_root))
            if rel in relocated:                      # the local file was relocated into another envelope
                return on_vault(relocated[rel], path)
            if p.is_symlink():
                return f"{path}: a local link that does not lead to a verified vault file"
            return on_vault(data / rel, path)         # a reference to the original location: its archived copy
        if external:                                  # an original kept outside the production: an identical copy
            if p.is_symlink() or not p.is_file():
                return f"{path}: outside the production and the vault, and not readable here to compare"
            if p.stat().st_size in external_sizes:
                if str(p) not in cache:
                    cache[str(p)] = hasher(p)
                copy = external.get((p.stat().st_size, cache[str(p)]))
                if copy is not None:
                    why = on_vault(copy, path)
                    if why is None:
                        rep["external_matched"] += 1
                    return why
            return f"{path}: outside the production and the vault; no identical copy in the originals archives"
        return f"{path}: outside the production and the vault"

    for name in rep["deliverables"]:
        media = found.get(name)
        if media is None:
            continue
        if not media:
            problems.append(f"{name}: the deliverable sequence references no media with a file path; nothing could be verified")
        for m in media:
            rep["media_checked"] += 1
            if m["undecodable"] or not m["paths"]:
                problems.append(f"{name}: a media object has no usable absolute path ({(m['undecodable'] or ['?'])[0]})")
                continue
            why = [w for w in (reference(x) for x in m["paths"]) if w]
            if why:                                   # every path of the media object (ActualMediaFilePath too)
                problems.append(f"{name}: {why[0]}")

    # 2. full local <-> vault comparison: zero local files without an identical vault copy
    # links the archive preserves, plus the pointer to the installed skill; any other excluded link may lead to
    # material that was never archived, so it still needs a decision
    recorded_links = {x["path"]: x["target"] for x in manifest.get("symlinks", [])}
    recorded_links.update({x["path"]: x["target"] for x in manifest.get("exclusions", [])
                           if x.get("type") == "symlink" and V.HARNESS_SKILL_LINK.fullmatch(x["path"])})
    for fp in walk(prod):
        rel = str(fp.relative_to(prod))
        if rel == STATE_FILE or fp.name in IGNORED_NAMES:
            continue
        rep["local_files"] += 1
        if records and rel.startswith(RECORDS_DIR + "/") and not fp.is_symlink():
            e = records.get(rel[len(RECORDS_DIR) + 1:])         # mutable records: the latest records snapshot
            if e is not None and e["size"] == fp.stat().st_size and hasher(fp) == e["sha256"]:
                rep["local_records"] += 1
                continue
        if fp.is_symlink():
            if rel in relocated and on_vault(relocated[rel], rel) is None:
                rep["local_relocated"] += 1           # moved to the vault, link left behind, target verified
            elif rel not in relocated and recorded_links.get(rel) == os.readlink(fp):
                rep["local_matched"] += 1             # same link in the archive; its target is checked as a file
            else:
                rep["unique_local"].append(f"{rel} (link without a verified vault target)")
            continue
        st = fp.stat()
        e = entries.get(rel)
        if e is not None and e["size"] == st.st_size:
            h = hasher(fp)
            if h == e["sha256"]:
                rep["local_matched"] += 1
                continue
            if (st.st_size, h) in by_content:
                rep["local_matched"] += 1
                continue
            rep["unique_local"].append(f"{rel} (differs from the vault copy)")
            continue
        if any(s == st.st_size for s, _ in by_content) and (st.st_size, hasher(fp)) in by_content:
            rep["local_matched"] += 1
            continue
        rep["unique_local"].append(rel if e is None else f"{rel} (differs from the vault copy)")
    if rep["unique_local"]:
        problems.append(f"{len(rep['unique_local'])} local files have no identical vault copy: "
                        + ", ".join(rep["unique_local"][:10]) + (" ..." if len(rep["unique_local"]) > 10 else ""))
    rep["ok"] = not problems
    return rep


def verify_final_products(prod, doc, pol=None, vault_config=None, inspector=None, hasher=None, rehash_archive=True):
    """The guard for leaving Approved with a final-products archive (the default policy) instead of a full
    envelope. The archive's .provenance/manifest.json is re-verified (every listed file re-hashed; on the vault
    through its identity checks, or in the named local folder), and the final-products closeout must have been
    applied (its editability confirmation recorded). Then every local file outside .film-editor/ must be:
    identical to an archived file (an original only when the archive is independent: the vault, or another volume
    per the record-copy rules); an original verifiably preserved now (vault envelope or recorded second
    independent copy; never Apple Photos alone); exactly a file the applied closeout listed and moved (same bytes);
    or covered by the recorded exception. Files another production uses, new files, unknown files and links are
    not covered (rep["not_covered"]). rep["files"] says why each covered file is covered (cleanup.py reclaim
    removes exactly those). rehash_archive=False reads the manifest without re-hashing the archive (reclaim apply
    re-hashes each archived copy right before its local file moves)."""
    import cleanup as C
    hasher = hasher or V.sha256
    prod = Path(prod)
    problems = []
    rep = {"archive_kind": "final-products", "products_archive": doc.get("products_archive"),
           "products_folder": doc.get("products_folder"), "problems": problems, "manifest_sha256": None,
           "archived_files": 0, "local_files": 0, "local_matched": 0, "local_preserved": 0, "local_by_plan": 0,
           "closeout_plan": None, "unique_local": [], "not_covered": [], "files": {}, "folder": None}

    def done():
        rep["ok"] = not problems
        return rep
    if prod.is_symlink():
        problems.append(f"{prod} is a symlink: name the production folder itself")
        return done()
    try:
        if doc.get("products_archive"):
            vroot, vault = vault_root(vault_config, inspector)
            folder, check = V.safe_under(vroot, doc["products_archive"]), vault.connected
        elif doc.get("products_folder"):
            folder, check = Path(doc["products_folder"]), None
            if folder.is_symlink() or not folder.is_dir():
                raise V.VaultError(f"{folder} is not a folder")
        else:
            problems.append("no final-products archive recorded: pass --products-archive REL or --products-folder DIR")
            return done()
        mpath = folder / V.PRODUCTS_SIDECAR / "manifest.json"
        if rehash_archive:
            result = V.verify_products(folder, check=check)
        else:
            if mpath.is_symlink() or not mpath.is_file():
                raise V.VaultError(f"no final-products manifest in {folder}")
            V._products_entries(V.read_json(mpath))
            result = {"manifest_sha256": V.sha256(mpath), "file_count": len(V.read_json(mpath)["entries"])}
        manifest = V.read_json(mpath)
        if manifest.get("status") != "verified":
            raise V.VaultError("the final-products archive is not marked verified")
    except (V.VaultError, OSError, ValueError, KeyError) as e:
        problems.append(f"final-products archive not verified: {e}")
        return done()
    rep["folder"] = str(folder)
    rep["manifest_sha256"], rep["archived_files"] = result["manifest_sha256"], result["file_count"]
    if manifest.get("production") != doc.get("production") and manifest.get("production") != prod.name:
        problems.append(f"the final-products archive belongs to {manifest.get('production')!r}, not {doc.get('production')!r}")
        return done()
    if not prod.is_dir():
        return done()                         # archived from the record: nothing local is left to check
    by_content = {(e["size"], e["sha256"]): e["path"] for e in manifest["entries"]}
    sizes = {e["size"] for e in manifest["entries"]}
    keep = [k.rstrip("/") for k in ((doc.get("cleanup_exception") or {}).get("keep") or [])]
    closeout = C.applied_final_products_plan(prod)
    rep["closeout_plan"] = closeout["plan_id"] if closeout else None
    try:
        versions = C.load_versions(prod.resolve())
        approved, keeps, _, _ = C.resolve_versions(prod.resolve(), "closeout", None, (), None, doc, versions)
        vstate, vdoc = C.vault_check(doc, vault_config, inspector)
        ctx = C.Context(prod.resolve(), pol if pol is not None else S.load_policy(), "closeout", "final-products", approved,
                        keeps, None, doc, versions, preservation=C.preservation_for(prod, "final-products", vstate, vdoc))
        classes = ctx.classify_all()
    except C.Refused as e:
        problems.append(f"cannot classify the local files: {e}")
        return done()
    photos = C.PV.evidence_map(prod)
    moved = closeout["moved_files"] if closeout else {}
    if closeout is None:
        problems.append("no final-products closeout was applied (with --remove-editable-project when it removed "
                        "editable material): run cleanup.py closeout and apply it first")
    independent_archive = bool(doc.get("products_archive"))      # on the verified, identity-checked vault

    def uncovered(rel, why):
        rep["unique_local"].append(f"{rel} ({why})")
        rep["not_covered"].append(rel)
    for fp in walk(prod):
        rel = str(fp.relative_to(prod))
        if rel == STATE_FILE or fp.name in IGNORED_NAMES or any(rel == k or rel.startswith(k + "/") for k in keep):
            continue
        if any(C._under(rel, x) for x in C.PRUNE) or C._under(rel, ".film-editor"):
            continue                          # the production's own records stay with its lifecycle state
        rep["local_files"] += 1
        if fp.is_symlink() or not fp.is_file():
            uncovered(rel, "a link: not archived")
            continue
        c = classes.get(rel)
        if c is None:
            uncovered(rel, "unclassified")
            continue
        shared = ctx.referenced(rel)
        if shared:
            uncovered(rel, "used by " + ", ".join(shared[:3]))
            continue
        original = c["class"] == C.ORIGINAL or c["category"] == "preserved-original"
        st = fp.stat()
        h = hasher(fp) if st.st_size in sizes else None
        if h is not None and (st.st_size, h) in by_content:
            copy = folder / by_content[(st.st_size, h)]
            # an original counts as archived only when the archive is an independent copy (the verified vault,
            # or another volume, outside the production, not a hard link); a same-volume folder covers deliverables
            if not original or independent_archive or C.independence_problem(prod, fp, copy) is None:
                rep["local_matched"] += 1
                rep["files"][rel] = {"kind": "archived", "archive_path": by_content[(st.st_size, h)], "sha256": h}
                continue
        if c["category"] == "preserved-original":
            rep["local_preserved"] += 1
            rep["files"][rel] = {"kind": "preserved", "evidence": ctx.preservation.found.get(rel)}
        elif c["class"] == C.ORIGINAL:
            why = " (Apple Photos evidence alone is not enough)" if rel in photos else ""
            uncovered(rel, f"original without verified preservation{why}")
        elif c["class"] == C.UNKNOWN:
            uncovered(rel, f"unknown: {c['reason']}")
        elif rel in ctx.final_set and c["class"] == C.DELIVERABLE:
            uncovered(rel, "final product not identical in the archive")
        elif rel in moved and moved[rel] == (h or hasher(fp)):
            rep["local_by_plan"] += 1         # exactly what the applied closeout listed and moved (same bytes)
            rep["files"][rel] = {"kind": "left-out-by-closeout", "plan_id": closeout["plan_id"]}
        else:
            uncovered(rel, "kept locally, not archived and not removed by the closeout: record an exception to keep it")
    if rep["unique_local"]:
        problems.append(f"{len(rep['unique_local'])} local files are neither archived, verifiably preserved nor "
                        "removed by the applied closeout: " + ", ".join(rep["unique_local"][:10])
                        + (" ..." if len(rep["unique_local"]) > 10 else ""))
    return done()


def walk(root):
    """Every file and symlink under root, links not followed."""
    for d, dirs, files in os.walk(root, followlinks=False):
        for n in sorted(dirs):
            if os.path.islink(os.path.join(d, n)):
                yield Path(d, n)
        dirs[:] = sorted(n for n in dirs if not os.path.islink(os.path.join(d, n)))
        for n in sorted(files):
            yield Path(d, n)


def remaining_local(prod, doc):
    """Local files other than the state file: (not covered by the cleanup exception, covered). With a
    final-products archive, cleanup.py's plans and journals (and its in-production quarantine) are kept records:
    they are what `cleanup.py recover` needs until the Trash is emptied."""
    keep = [k.rstrip("/") for k in ((doc.get("cleanup_exception") or {}).get("keep") or [])]
    if final_products_kind(doc):
        keep += [".film-editor"]              # the production's records (cleanup journals for recover, versions...)
    snap = not final_products_kind(doc) and bool(doc.get("records_archives"))
    left, kept = [], []
    if not Path(prod).is_dir():
        return left, kept
    for fp in walk(prod):
        rel = str(fp.relative_to(prod))
        if rel == STATE_FILE or fp.name in IGNORED_NAMES:
            continue
        if snap and rel.startswith(RECORDS_DIR + "/"):
            continue                          # preserved in the records snapshot; archive_record moves them out
        (kept if any(rel == k or rel.startswith(k + "/") for k in keep) else left).append(rel)
    return left, kept


def records_changed(prod, doc, vroot):
    """Local lifecycle records that differ from (or are missing in) the latest records snapshot; problems included."""
    problems = []
    records = _records_index(vroot, doc, problems)
    src = Path(prod) / RECORDS_DIR
    out = list(problems)
    if not src.is_dir() or src.is_symlink():
        return out
    for fp in walk(src):
        rel = str(fp.relative_to(src))
        if rel == Path(STATE_FILE).name or rel.startswith(".lifecycle-") or fp.is_symlink():
            continue
        e = records.get(rel)
        if e is None or e["size"] != fp.stat().st_size or V.sha256(fp) != e["sha256"]:
            out.append(f"{RECORDS_DIR}/{rel}")
    return out


def _records_ready(prod, doc, vault_config=None, inspector=None):
    """The records snapshot index and the production volume's Trash, or Refused. Checked before the Archived record
    is written, so a refusal never leaves the vault saying Archived while the local state says otherwise."""
    vroot, _ = vault_root(vault_config, inspector)
    problems = []
    records = _records_index(vroot, doc, problems)
    if problems:
        raise Refused("Archived refused — " + "; ".join(problems))
    trash = V.default_trash(Path(prod) / RECORDS_DIR)
    if trash is None or not trash.is_dir():
        raise Refused("Archived refused — no Trash folder on the production volume for the lifecycle records "
                      "(open the volume in Finder and move any file to the Trash once to create it)")
    return records, trash


def retire_records(prod, doc, vault_config=None, inspector=None):
    """After the Archived record is written: move the local lifecycle records, each identical to the latest records
    snapshot on the vault, to the production volume's Trash (recoverable). Anything that differs stays and is
    reported; the state file is handled by archive_record."""
    src = Path(prod) / RECORDS_DIR
    if not doc.get("records_archives") or src.is_symlink() or not src.is_dir():
        return [], []
    records, trash = _records_ready(prod, doc, vault_config, inspector)
    bucket = Path(trash) / f"SPLICE 87 lifecycle records {Path(doc['records_archives'][-1]).name}"
    moved, differ = [], []
    for fp in list(walk(src)):
        rel = str(fp.relative_to(src))
        if Path(rel).as_posix() == Path(STATE_FILE).name or fp.is_symlink():
            continue
        e = records.get(rel)
        if e is None or e["size"] != fp.stat().st_size or V.sha256(fp) != e["sha256"]:
            differ.append(f"{RECORDS_DIR}/{rel}")
            continue
        dest = bucket / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.rename(fp, dest)
        moved.append(str(dest))
    return moved, differ


# ---------------------------------------------------------------- director authorizations
#
# A scoped, auditable record of what the director authorized, kept in the production's lifecycle document (and with
# it beside the vault archive), so every harness reads the same answer and nobody asks again. An authorization names
# one operation, its exact subjects and, optionally, files it is bound to by SHA-256: when a bound file changes (the
# operation changed materially) the authorization no longer applies. It is consumed when the operation completes.

AUTH_REQUIRED = ("id", "operation", "approved_by", "basis", "recorded_by", "at", "status")
AUTH_STATUSES = ("active", "consumed", "revoked")


def _auth_id(operation, subjects, bindings):
    import hashlib
    key = json.dumps([operation, sorted(subjects), sorted(bindings.items())], ensure_ascii=False)
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def _bind(files):
    out = {}
    for f in files:
        label, _, path = f.partition("=") if "=" in f else (Path(f).name, "=", f)
        path = Path(path).expanduser()
        if path.is_symlink() or not path.is_file():
            raise Refused(f"cannot bind the authorization to {path}: not a regular file")
        out[label] = {"path": str(path), "sha256": V.sha256(path)}
    return out


def authorize(prod, operation, subjects, approved_by, basis, by, scope=None, bind=(), vault_config=None,
              inspector=None):
    """Record the director's authorization for OPERATION on SUBJECTS (idempotent: the same operation, subjects and
    bindings is the same authorization)."""
    if not (operation and approved_by and basis and by):
        raise Refused("an authorization needs --operation, --approved-by, --basis (the director's words) and --by")
    prod = Path(prod).expanduser()
    doc = load_any(prod, vault_config, inspector)
    subjects = list(dict.fromkeys(subjects))
    bindings = _bind(bind)
    aid = _auth_id(operation, subjects, {k: v["sha256"] for k, v in bindings.items()})
    auths = doc.setdefault("authorizations", [])
    old = next((a for a in auths if a["id"] == aid and a["status"] == "active"), None)
    if old:
        return doc, old
    ids = {a["id"] for a in auths}
    if aid in ids:                     # the same answer again after the first was used or revoked: a new record
        aid = next(f"{aid}-{n}" for n in range(2, 10 ** 6) if f"{aid}-{n}" not in ids)
    entry = {"id": aid, "operation": operation, "subjects": subjects, "scope": scope or "", "bindings": bindings,
             "approved_by": approved_by, "basis": basis, "recorded_by": by, "at": now(), "status": "active"}
    auths.append(entry)
    doc.pop("unrecorded", None)
    if not state_path(prod).is_file() and doc.get("state") in ("local-cleanup", "archived"):
        V.write_json(record_path(doc, vault_config, inspector), doc)      # the folder is gone: the vault record is authoritative
        update_index(prod, doc, local_present=False)
        return doc, entry
    doc = save(prod, doc)
    update_index(prod, doc, local_present=True)
    return doc, entry


def authorization_status(entry):
    """active | consumed | revoked | invalidated: <why>."""
    if entry["status"] != "active":
        return entry["status"]
    for label, b in (entry.get("bindings") or {}).items():
        path = Path(b["path"])
        try:
            if path.is_symlink() or not path.is_file() or V.sha256(path) != b["sha256"]:
                return f"invalidated: {label} changed since it was authorized"
        except OSError as e:
            return f"invalidated: {label} unreadable ({e})"
    return "active"


def find_authorization(doc, operation, subjects=()):
    """The active, still-valid authorization of OPERATION that covers every one of SUBJECTS, else None."""
    want = set(subjects)
    for a in reversed(doc.get("authorizations") or []):
        if a["operation"] == operation and want <= set(a["subjects"]) and authorization_status(a) == "active":
            return a
    return None


CLOSEOUT_OPERATIONS = ("archive-records", "local-reclaim", "mark-archived")


def _consume(doc, ids, by, note=None):
    hit = False
    for a in doc.get("authorizations") or []:
        if a["id"] in ids and a["status"] == "active":
            a.update(status="consumed", consumed_at=now(), consumed_by=by, **({"consumed_note": note} if note else {}))
            hit = True
    return hit


def consume_authorization(prod, aid, by, note=None, vault_config=None, inspector=None):
    """Mark an authorization consumed: in the local record, or (production folder gone after Archived) in the
    record beside the vault archive."""
    if state_path(prod).is_file():
        doc = load(prod)
        if _consume(doc, {aid}, by, note):
            doc.pop("unrecorded", None)
            doc = save(prod, doc)
        return doc
    doc = load_any(prod, vault_config, inspector)
    if _consume(doc, {aid}, by, note):
        V.write_json(record_path(doc, vault_config, inspector), doc)
        update_index(prod, doc, local_present=False)
    return doc


# ---------------------------------------------------------------- transitions

def delivery_check(prod):
    """The delivery package (exports/delivery.json) verified by scripts/delivery.py."""
    import delivery as D
    return D.check(prod)


def transition(prod, to, by, pol, note=None, approved_by=None, deliverables=(), archive=None, vault_config=None,
               inspector=None, hasher=None, delivery=None, products_archive=None, products_folder=None,
               originals_archives=None):
    prod = Path(prod).expanduser()
    if is_protected(prod, pol):
        raise Refused(f"{Path(index_key(prod)).name} is a protected production (storage-policy protected_productions): never touched")
    if prod.is_symlink():
        raise Refused(f"{prod} is a symlink: name the production folder itself")
    if to not in STATES:
        raise Refused(f"unknown state {to!r}; states: {', '.join(STATES)}")
    if not by or not by.strip():
        raise Refused("--by is required (who records this transition)")
    doc = load_any(prod, vault_config, inspector)
    if not prod.is_dir() and to != "archived":
        raise Refused(f"production folder not found: {prod}")
    cur = doc["state"]
    if to not in TRANSITIONS[cur]:
        raise Refused(f"{LABELS[cur]} -> {LABELS[to]} is not allowed; from {LABELS[cur]}: "
                      + ", ".join(LABELS[s] for s in STATES if s in TRANSITIONS[cur]))
    entry = {"at": now(), "from": cur, "to": to, "by": by.strip()}
    if note:
        entry["note"] = note
    if deliverables:
        doc["deliverables"] = list(dict.fromkeys(deliverables))
    if archive:
        V.safe_relative(archive)
        doc["archive"] = archive
    if originals_archives:
        for rel in originals_archives:
            V.safe_relative(rel)
        doc["originals_archives"] = list(dict.fromkeys([*(doc.get("originals_archives") or []), *originals_archives]))
    if products_archive and products_folder:
        raise Refused("name one final-products archive: --products-archive (vault) or --products-folder (local)")
    if products_archive or products_folder:
        if products_archive:
            V.safe_relative(products_archive)
        if products_folder and not Path(products_folder).is_absolute():
            raise Refused("--products-folder must be an absolute path")
        doc["products_archive"] = products_archive or None
        doc["products_folder"] = str(products_folder) if products_folder else None
        doc["archive_kind"] = "final-products"
    elif archive:
        doc["archive_kind"] = "envelope"
    if to == "approved" and cur == "review":     # back from Local cleanup keeps the recorded approval
        if not approved_by or not approved_by.strip():
            raise Refused("Approved needs --approved-by (the director's approval, recorded)")
        if not doc.get("deliverables"):
            raise Refused("Approved needs the deliverable sequences: --deliverable NAME (repeatable)")
        entry["approved_by"] = approved_by.strip()
        # delivered means exports AND publication assets complete and verified (the director's rule)
        d = (delivery or delivery_check)(prod)
        if not d["ok"]:
            raise Refused("Approved refused — the delivery package is not complete (delivery.py check):\n  "
                          + "\n  ".join(d["problems"]))
        if d.get("stage", "definitive") != "definitive":
            raise Refused("Approved refused — the delivery package is an intermediate review export "
                          '("stage": "review"); approval needs a definitive delivery')
        entry["evidence"] = {"delivery": {"package": d.get("package"), "verified": d.get("verified", []),
                                          "stage": d.get("stage", "definitive"), "exceptions": d.get("exceptions", []),
                                          "verified_at": now()}}
        # the four facts stay separate: technical validation passed; factual and creative findings the director did
        # not resolve are carried as open findings under his creative approval and archival authorization
        if d.get("director_acceptance"):
            entry["evidence"]["delivery"]["director_acceptance"] = d["director_acceptance"]
        if d.get("accepted_exceptions"):              # closed by the director's bound approval: accepted, not passed
            entry["evidence"]["delivery"]["accepted_exceptions"] = d["accepted_exceptions"]
        if d.get("open_findings"):
            entry["evidence"]["delivery"]["open_findings"] = d["open_findings"]
        if d.get("facets"):
            entry["evidence"]["delivery"]["facets"] = d["facets"]
    if to in ("local-cleanup", "archived") and final_products_kind(doc):
        rep = verify_final_products(prod, doc, pol, vault_config, inspector, hasher)
        if not rep["ok"]:
            raise Refused(f"{LABELS[to]} refused — the final-products archive does not cover the production:\n  "
                          + "\n  ".join(rep["problems"]))
        entry["evidence"] = {k: rep[k] for k in ("archive_kind", "products_archive", "products_folder",
                                                 "manifest_sha256", "archived_files", "local_files", "local_matched",
                                                 "local_preserved", "local_by_plan", "closeout_plan")}
        entry["evidence"]["verified_at"] = now()
    elif to in ("local-cleanup", "archived"):
        vroot, vault = vault_root(vault_config, inspector)
        if Path(prod).is_dir():
            snapshot_records(prod, doc, vault)       # records written since the archive: their own envelope
        rep = verify_vault_copy(prod, doc, vroot, hasher=hasher, vault=vault)
        if not rep["ok"]:
            raise Refused(f"{LABELS[to]} refused — the vault copy is not verified:\n  " + "\n  ".join(rep["problems"]))
        entry["evidence"] = {k: rep[k] for k in ("archive", "media_checked", "local_files", "local_matched",
                                                 "local_relocated")}
        if rep.get("records_archive"):
            entry["evidence"]["records_archive"] = rep["records_archive"]
            entry["evidence"]["local_records"] = rep["local_records"]
        if rep.get("originals_archives"):
            entry["evidence"]["originals_archives"] = rep["originals_archives"]
            entry["evidence"]["external_matched"] = rep["external_matched"]
        if isinstance(hasher, V.HashJournal):          # a resumed verification says how many digests it reused
            entry["evidence"]["hash_journal"] = hasher.report()
        entry["evidence"]["archive_kind"] = "envelope"
        entry["evidence"]["verified_at"] = now()
        if rep.get("relocated"):
            doc["relocated"] = rep["relocated"]      # survives the cleanup that removes the local links
    if to == "archived":
        _consume(doc, {a["id"] for a in doc.get("authorizations") or [] if a["operation"] in CLOSEOUT_OPERATIONS},
                 by, "the production was archived")
        left, kept = remaining_local(prod, doc)
        if left:
            raise Refused(f"Archived refused — local cleanup is not complete: {len(left)} files remain "
                          f"({', '.join(left[:8])}{' ...' if len(left) > 8 else ''}). Remove them with vault.py "
                          "reclaim-plan / reclaim-apply (director approval), or record an exception with "
                          "`lifecycle.py exception`.")
        entry["evidence"]["kept_by_exception"] = len(kept)
    if to == "active" and cur == "archived":
        if not note:
            raise Refused("reopening an archived production needs --note (why, e.g. a new director's cut)")
        doc.pop("cleanup_exception", None)
    if to == "editing" and cur == "approved" and not note:
        raise Refused("reopening an approved cut needs --note (what changes)")
    doc["state"] = to
    doc["history"].append(entry)
    doc["updated_at"] = entry["at"]
    if to != "archived":
        doc = save(prod, doc)
        if to == "local-cleanup":                 # survives the cleanup that may remove the local folder
            V.write_json(record_path(doc, vault_config, inspector), doc)
        update_index(prod, doc)
        return doc, []
    return archive_record(prod, doc, vault_config, inspector)


def release_leases_first(prod):
    """Cleanup order: session leases are released before the project's metadata is removed (session.py)."""
    import session
    try:
        return session.release_before_cleanup(prod)
    except session.CleanupBlocked as e:
        raise Refused(f"Archived refused — {e}")


def archive_record(prod, doc, vault_config=None, inspector=None):
    """Write the Archived record beside the vault envelope and into the index; then remove the local state file
    and empty folders unless an exception keeps files there."""
    doc = {k: v for k, v in doc.items() if k != "unrecorded"}
    errs = validate(doc)
    if errs:
        raise Refused("invalid lifecycle document: " + "; ".join(errs))
    target = record_path(doc, vault_config, inspector)
    left, kept = remaining_local(prod, doc)
    if left:                                   # files appeared after the transition's check: nothing is recorded
        raise Refused(f"Archived refused — {len(left)} local files appeared during archiving: {', '.join(left[:8])}")
    if doc.get("records_archives") and not final_products_kind(doc) and Path(prod).is_dir():
        changed = records_changed(prod, doc, vault_root(vault_config, inspector)[0])
        if changed:
            raise Refused("Archived refused — lifecycle records changed after their snapshot: " + ", ".join(changed[:8]))
        _records_ready(prod, doc, vault_config, inspector)   # every refusal retire_records could raise, before writing
    V.write_json(target, doc)          # beside manifest.json, outside data/ (or in .provenance/): the archive verifies
    removed = []
    if kept:
        save(prod, doc)
        update_index(prod, doc, local_present=True)
        return doc, removed
    if not Path(prod).is_dir():
        update_index(prod, doc, local_present=False)
        return doc, removed
    release_leases_first(prod)                 # before any of the project's metadata goes
    moved, differ = retire_records(prod, doc, vault_config, inspector)
    removed.extend(moved)
    if differ:                                 # written between the check and now: keep the folder, say so
        save(prod, doc)
        update_index(prod, doc, local_present=True)
        return doc, removed
    sp = state_path(prod)
    if sp.is_file() and not sp.is_symlink():
        sp.unlink()
        removed.append(str(sp))
    for d, dirs, files in os.walk(prod, topdown=False, followlinks=False):
        names = [n for n in files if n not in IGNORED_NAMES]
        if not names and not any(os.path.exists(os.path.join(d, x)) for x in dirs):
            for n in files:                                    # only .DS_Store
                os.unlink(os.path.join(d, n))
            try:
                os.rmdir(d)
                removed.append(d)
            except OSError:
                pass
    update_index(prod, doc, local_present=Path(prod).exists())
    return doc, removed


def record_exception(prod, pol, reason, approved_by, keep):
    prod = Path(prod).expanduser()
    if is_protected(prod, pol):
        raise Refused(f"{Path(index_key(prod)).name} is a protected production: never touched")
    if prod.is_symlink():
        raise Refused(f"{prod} is a symlink: name the production folder itself")
    if not (reason or "").strip() or not (approved_by or "").strip() or not keep:
        raise Refused("an exception needs --reason, --approved-by and at least one --keep PATH")
    doc = load(prod)
    if doc["state"] not in ("approved", "local-cleanup"):
        raise Refused(f"cleanup exceptions are recorded in Approved or Local cleanup, not {LABELS[doc['state']]}")
    for k in keep:
        V.safe_relative(k)
        if not (prod / k).exists():
            raise Refused(f"--keep {k}: not found in {prod}")
    doc["cleanup_exception"] = {"reason": reason.strip(), "approved_by": approved_by.strip(), "at": now(),
                                "keep": sorted(set(k.rstrip("/") for k in keep))}
    return save(prod, doc)


# ---------------------------------------------------------------- status across production roots

def production_status(prod, pol, internal=None, measure=True):
    prod = Path(prod)
    row = {"production": prod.name, "path": str(prod), "protected": is_protected(prod, pol), "warnings": []}
    if row["protected"]:
        row["state"] = None
        return row
    try:
        doc = load(prod)
    except Refused as e:
        row["state"] = "invalid"
        row["warnings"].append(str(e))
        return row
    row["state"], row["recorded"] = doc["state"], not doc.get("unrecorded")
    row["internal"] = S.is_internal(prod, internal)
    size = S.dir_allocated(prod) if measure and doc["state"] not in WORKING else None
    row["allocated_gb"] = None if size is None else round(size / S.GB, 2)
    where = "internal storage" if row["internal"] else "the production root"
    gb = f" ({row['allocated_gb']:.1f} GB)" if row.get("allocated_gb") else ""
    if doc["state"] in ("approved", "local-cleanup"):
        row["warnings"].append(f"{prod.name} is {LABELS[doc['state']]} and still occupies {where}{gb}: verify the vault "
                               "copy and finish local cleanup (lifecycle.py verify / set local-cleanup / set archived)")
    elif doc["state"] == "archived":
        ex = doc.get("cleanup_exception") or {}
        row["warnings"].append(f"{prod.name} is Archived but still in {where}{gb}"
                               + (f" by exception ({ex.get('reason')}, approved by {ex.get('approved_by')})" if ex else ""))
    return row


def status(pol, extra=(), internal=None, measure=True):
    rows = [production_status(p, pol, internal, measure)
            for p in S.productions(list(extra), pol.get("production_roots") or [])]
    try:
        idx = load_index()["productions"]
    except Refused as e:
        idx, rows = {}, rows + [{"production": INDEX_FILE, "state": "invalid", "warnings": [str(e)], "protected": False}]
    local = {index_key(r["path"]) for r in rows if r.get("path")}
    offline = unavailable_roots()
    for st in offline:
        rows.append({"production": f"[root] {st['name']}", "path": st["path"], "state": "unavailable",
                     "protected": False, "root": True, "warnings": [f"production root {st['name']} ({st['path']}) is "
                                                                    f"unavailable: {'; '.join(st['problems'])}"]})
    for key, rec in sorted(idx.items()):
        path = rec.get("path") or key
        if key not in local and not Path(path).exists():
            on = next((st for st in offline if index_key(path).startswith(index_key(st["path"]).rstrip("/") + "/")), None)
            rows.append({"production": rec["production"], "path": path, "state": rec["state"], "protected": False,
                         "local_present": None if on else False, "archive": rec.get("archive"),
                         "warnings": [f"{rec['production']} is on {on['name']}, which is unavailable"] if on else []})
    return rows


def unavailable_roots():
    """Configured production roots that cannot be used now (a drive not mounted, swapped, below nothing else):
    productions there are not 'gone', their drive is."""
    try:
        import production_roots as PR
        return [st for st in PR.check_all(PR.configured()) if not st["available"]]
    except Exception as e:      # noqa: BLE001 - status must still print
        return [{"name": "storage-roots.json", "path": "", "problems": [f"{e.__class__.__name__}: {e}"]}]


def warnings(pol, extra=(), internal=None):
    """Lifecycle warnings for preflight/startup: finished productions still occupying local storage."""
    out = []
    for r in status(pol, extra, internal):
        if not r.get("root"):                  # unavailable roots are reported by the storage preflight itself
            out.extend(r.get("warnings") or [])
    return out


# ---------------------------------------------------------------- CLI

def _print_rows(rows):
    for r in rows:
        if r.get("protected"):
            print(f"{r['production']:<32} protected — not managed")
            continue
        state = LABELS.get(r["state"], r["state"])
        where = ("root" if r.get("root") else "vault only" if r.get("local_present") is False else
                 "drive off" if "local_present" in r and r["local_present"] is None else
                 ("internal" if r.get("internal") else "external"))
        size = f"{r['allocated_gb']:.1f} GB" if r.get("allocated_gb") is not None else ""
        rec = "" if r.get("recorded", True) else " (unrecorded: Active by default)"
        print(f"{r['production']:<32} {state:<14} {where:<10} {size:>9}{rec}")
        for w in r.get("warnings") or []:
            print(f"  WARN: {w}")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status", help="every production in the policy's production_roots, plus --project")
    s.add_argument("--project", action="append", default=[])
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("show")
    s.add_argument("--project", required=True)
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("set", help="move a production to STATE (guarded)")
    s.add_argument("state", choices=STATES)
    s.add_argument("--project", required=True)
    s.add_argument("--by", required=True, help="who records it (agent or person)")
    s.add_argument("--note")
    s.add_argument("--approved-by", help="the director, for Approved")
    s.add_argument("--deliverable", action="append", default=[], help="deliverable sequence name (repeatable)")
    s.add_argument("--archive", help="vault-relative archive destination (vault.py archive --destination)")
    s.add_argument("--products-archive", help="vault-relative final-products archive (cleanup.py archive-products --vault)")
    s.add_argument("--products-folder", help="local final-products folder (cleanup.py archive-products --to)")
    s.add_argument("--originals-archive", action="append", default=[],
                   help="vault-relative envelope (vault.py archive) of camera originals the deliverables reference "
                        "from outside the production; recorded, and matched by size and SHA-256 (repeatable)")
    s.add_argument("--vault-config")
    s.add_argument("--hash-journal", help="where digests are recorded (default: the archive's own journal, which "
                   "vault.py archive fills); only digests of files unchanged since (device, inode, size, mtime, ctime) "
                   "and hashed within --journal-max-age hours are reused, and the evidence says how many")
    s.add_argument("--full-rehash", action="store_true", help="read every byte again, whatever was verified today")
    s.add_argument("--journal-max-age", type=float, default=24.0, help="hours a journalled digest stays usable (24)")
    s = sub.add_parser("verify", help="run the vault guard read-only")
    s.add_argument("--project", required=True)
    s.add_argument("--archive")
    s.add_argument("--originals-archive", action="append", default=[])
    s.add_argument("--products-archive")
    s.add_argument("--products-folder")
    s.add_argument("--vault-config")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("exception", help="record an explicit local-cleanup exception")
    s.add_argument("--project", required=True)
    s.add_argument("--reason", required=True)
    s.add_argument("--approved-by", required=True)
    s.add_argument("--keep", action="append", default=[], required=True)
    s = sub.add_parser("authorize", help="record a director's scoped authorization (no need to ask again)")
    s.add_argument("--project", required=True)
    s.add_argument("--operation", required=True, help="e.g. local-reclaim, remove-sequences, archive-records")
    s.add_argument("--subject", action="append", default=[], help="exact subject (repeatable), e.g. a sequence name")
    s.add_argument("--bind", action="append", default=[], help="LABEL=FILE: invalid once FILE's SHA-256 changes")
    s.add_argument("--scope", help="what it covers, in plain words")
    s.add_argument("--approved-by", required=True)
    s.add_argument("--basis", required=True, help="the director's words")
    s.add_argument("--by", required=True, help="who records it")
    s.add_argument("--vault-config")
    s = sub.add_parser("consume", help="mark an authorization used (operations that do not do it themselves)")
    s.add_argument("--project", required=True)
    s.add_argument("--id", required=True)
    s.add_argument("--by", required=True)
    s.add_argument("--note")
    s.add_argument("--vault-config")
    s = sub.add_parser("authorizations", help="list recorded authorizations and whether each still applies")
    s.add_argument("--project", required=True)
    s.add_argument("--vault-config")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("validate")
    s.add_argument("file")
    a = p.parse_args(argv)
    pol = S.load_policy()
    try:
        if a.cmd == "status":
            rows = status(pol, [Path(x).expanduser() for x in a.project])
            print(json.dumps(rows, indent=1)) if a.json else _print_rows(rows)
            return 0
        if a.cmd == "validate":
            errs = validate(json.loads(Path(a.file).read_text()))
            print("valid" if not errs else "INVALID: " + "; ".join(errs))
            return 0 if not errs else 2
        prod = Path(a.project).expanduser()
        if is_protected(prod, pol):
            raise Refused(f"{Path(index_key(prod)).name} is a protected production (storage-policy protected_productions): never touched")
        if a.cmd == "show":
            doc = load_any(prod)
            if a.json:
                print(json.dumps(doc, indent=1))
            else:
                print(f"{doc['production']}: {LABELS[doc['state']]}" + (" (unrecorded)" if doc.get("unrecorded") else ""))
                print(f"next        : {', '.join(LABELS[s] for s in STATES if s in TRANSITIONS[doc['state']])}")
                for h in doc["history"][-5:]:
                    print(f"  {h['at']}  {h.get('from') or '-'} -> {h['to']}  by {h['by']}" + (f" — {h['note']}" if h.get("note") else ""))
            return 0
        if a.cmd == "verify":
            doc = load_any(prod, a.vault_config)
            if a.products_archive or a.products_folder or (final_products_kind(doc) and not a.archive):
                if a.products_archive or a.products_folder:
                    doc = dict(doc, archive_kind="final-products", products_archive=a.products_archive,
                               products_folder=str(Path(a.products_folder).expanduser().resolve())
                               if a.products_folder else None)
                rep = verify_final_products(prod, doc, pol, a.vault_config)
                print(json.dumps(rep, indent=1, ensure_ascii=False))
                return 0 if rep["ok"] else 2
            vroot, vault = vault_root(a.vault_config)
            rep = verify_vault_copy(prod, doc, vroot, archive=a.archive, vault=vault,
                                    originals=a.originals_archive or None)
            if a.json:
                print(json.dumps(rep, indent=1))
            else:
                print(f"archive     : {rep['archive']}")
                print(f"deliverables: {', '.join(rep['deliverables']) or 'none recorded'} — {rep['media_checked']} media checked")
                print(f"local       : {rep['local_files']} files, {rep['local_matched']} identical on the vault, "
                      f"{rep['local_relocated']} relocated links, {len(rep['unique_local'])} unique")
                for pr in rep["problems"]:
                    print(f"PROBLEM: {pr}")
                print("vault copy  : " + ("VERIFIED" if rep["ok"] else "NOT VERIFIED"))
            return 0 if rep["ok"] else 2
        if a.cmd == "authorize":
            doc, e = authorize(prod, a.operation, a.subject, a.approved_by, a.basis, a.by, a.scope, a.bind,
                               a.vault_config)
            print(f"authorization {e['id']}: {e['operation']} ({len(e['subjects'])} subjects) — {authorization_status(e)}")
            return 0
        if a.cmd == "consume":
            doc = consume_authorization(prod, a.id, a.by, a.note, a.vault_config)
            print(f"authorization {a.id}: " + next((x["status"] for x in doc.get("authorizations") or []
                                                     if x["id"] == a.id), "not found"))
            return 0
        if a.cmd == "authorizations":
            doc = load_any(prod, a.vault_config)
            rows = [dict(x, effective=authorization_status(x)) for x in doc.get("authorizations") or []]
            if a.json:
                print(json.dumps(rows, indent=1, ensure_ascii=False))
            for r in ([] if a.json else rows):
                print(f"{r['id']}  {r['operation']:<18} {r['effective']:<10} by {r['approved_by']} {r['at']}"
                      + (f" — {r['scope']}" if r.get("scope") else ""))
                for subj in r["subjects"]:
                    print(f"    · {subj}")
            return 0
        if a.cmd == "exception":
            doc = record_exception(prod, pol, a.reason, a.approved_by, a.keep)
            print(f"exception recorded: keep {', '.join(doc['cleanup_exception']['keep'])}")
            return 0
        if a.cmd == "set":
            envelope = a.archive or (load_any(prod, a.vault_config).get("archive") if a.state == "archived" else None)
            hasher = None if a.full_rehash else (
                V.HashJournal(a.hash_journal, max_age_s=a.journal_max_age * 3600) if a.hash_journal
                else V.HashJournal.for_archive(envelope, max_age_s=a.journal_max_age * 3600)
                if envelope and a.state in ("local-cleanup", "archived") else None)
            doc, removed = transition(prod, a.state, a.by, pol, a.note, a.approved_by, a.deliverable, a.archive,
                                      a.vault_config, hasher=hasher, products_archive=a.products_archive,
                                      products_folder=str(Path(a.products_folder).expanduser().resolve())
                                      if a.products_folder else None, originals_archives=a.originals_archive)
            print(f"{doc['production']}: {LABELS[doc['history'][-1]['from']]} -> {LABELS[doc['state']]}")
            if removed:
                print(f"local stub removed ({len(removed)} paths); the vault record is authoritative")
            return 0
    except Refused as e:
        print(f"REFUSED: {e}")
        return 2
    except (V.VaultError, OSError, ValueError) as e:
        print(f"lifecycle: {e}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
