#!/usr/bin/env python3
"""SPLICE87 production migration: move a production to another storage root safely, copy-first and verified.

Standard library only. The source is never modified, moved or removed by this tool. See references/storage.md,
"Moving a production to another root".

  production_migrate.py plan    SRC DEST_ROOT [--as NAME] [--json]     read-only: sizes, space, absolute paths, leases
  production_migrate.py copy    SRC DEST_ROOT [--as NAME] [--checkpointed]   SHA-256 verified copy + manifest; resumable
  production_migrate.py rewrite SRC DEST_ROOT [--as NAME]              SRC paths -> DEST in the COPY only (.pre-migrate backups)
  production_migrate.py verify  SRC DEST_ROOT [--as NAME] [--allow-external PREFIX ...] [--quick] [--json]
  production_migrate.py report  SRC DEST_ROOT [--as NAME]              the last verification, in plain words

SRC is the production folder; the copy is DEST_ROOT/NAME (NAME defaults to SRC's folder name). DEST_ROOT must exist
(it is never created: a missing mount is not an empty folder) and, when it is a configured storage root
(production_roots.py), be available. Migration records live in DEST/.film-editor/migration/.

- plan: file count, logical and allocated bytes, free space on the destination against its floor, symlinks (inside,
  outside, broken), and every absolute path that points inside SRC: in .prproj files (gzip XML media paths, through
  vault.py's reader), build plans, graphics specs, journals and call logs (editing/build/**), graphics INDEX.json,
  scripts, manifests, .film-editor/** JSON and any other text file (raw, JSON-escaped, URL-encoded, XML-escaped and
  NFC/NFD forms). Leases: a project or Premiere lease held by a live process refuses the copy unless the director
  confirms the project is saved and checkpointed (--checkpointed).
- copy: every file to `<dest>.partial`, fsync, SHA-256 of source and copy compared, renamed into place, recorded in
  manifest.json; a rerun skips files already verified and unchanged, so an interrupted copy resumes. Symlinks are
  copied as links (their targets unchanged at this step). The destination root is re-checked between files, so an
  unplugged drive stops the copy. The project lease is not copied (see rewrite).
- rewrite: in the copy only, absolute SRC paths become DEST paths: text files by exact prefix replacement on a path
  boundary, .prproj files through vault.py's offline relink (then any remaining SRC string in the XML), and links
  whose absolute target lies inside SRC are retargeted (links pointing outside the production are kept as they are).
  Each rewritten file keeps `<file>.pre-migrate`. The project lease is re-issued at DEST: no lease is carried over,
  the generation counter continues from SRC's, and a `migrated` event is logged, so the next `session.py claim` at
  DEST starts a fresh, higher generation.
- verify: every copied file is present and hashes as recorded (or as rewritten); every media path of every migrated
  .prproj, and every absolute media path in build plans and graphics specs, exists under DEST or is an allowed
  external path (`--allow-external`, configured storage roots, the Film Vault); nothing still points into SRC; and
  SRC is unchanged since the copy (otherwise copy again).

What this does not prove: that Premiere opens, edits, renders and exports the migrated project. That test is still
required and is done by the root operator in Premiere after `session.py startup` at DEST, never by this tool.
Removing SRC is never done here: after that test, the director decides, through cleanup.py's plan / approval /
apply flow (references/cleanup.md).

Exit codes: 0 ok, 2 refused or verification failed, 1 usage error.
"""
import argparse
import datetime as dt
import gzip
import hashlib
import html
import json
import os
import re
import shutil
import sys
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

sys.path.insert(0, str(Path(__file__).resolve().parent))
from splice_home import data_home  # noqa: E402

MIGRATION_DIR = ".film-editor/migration"
BACKUP_SUFFIX = ".pre-migrate"
TEXT_EXT = {".json", ".jsonl", ".journal", ".md", ".txt", ".py", ".sh", ".command", ".zsh", ".csv", ".tsv", ".xml",
            ".fcpxml", ".yaml", ".yml", ".toml", ".js", ".mjs", ".swift", ".srt", ".vtt", ".edl", ".html", ".log",
            ".cfg", ".ini", ".plist", ".spec"}
TEXT_MAX = 64 * 1024 * 1024
SKIP_COPY = {".film-editor/lease.json", ".film-editor/lease.json.lock"}   # the lease is re-issued, never carried
MEDIA_EXT = {".mp4", ".mov", ".m4v", ".mxf", ".wav", ".aif", ".aiff", ".mp3", ".m4a", ".png", ".jpg", ".jpeg", ".tif",
             ".tiff", ".heic", ".exr", ".dpx", ".gif", ".webm", ".mkv", ".psd", ".aep", ".mogrt", ".prproj", ".srt"}
CHECK_EVERY = 64          # re-check the destination root after this many files
GIB = 1024 ** 3


class Refused(Exception):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def sha256(path, bs=8 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(bs), b""):
            h.update(b)
    return h.hexdigest()


def write_json(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, ensure_ascii=False))
    os.replace(tmp, path)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


# ---------------------------------------------------------------- places

def places(src, dest_root, name=None):
    """(SRC, DEST_ROOT, DEST) as absolute paths, refusing unsafe combinations."""
    src = Path(os.path.abspath(os.path.expanduser(src)))
    dest_root = Path(os.path.abspath(os.path.expanduser(dest_root)))
    if src.is_symlink():
        raise Refused(f"{src} is a symlink; name the production folder itself")
    if not src.is_dir():
        raise Refused(f"{src} is not a folder")
    import lifecycle as L
    if not L._is_production_dir(src):
        raise Refused(f"{src} is not a production (no .film-editor/, CLAUDE.md or .prproj); name one production")
    if not dest_root.is_dir():
        raise Refused(f"{dest_root} does not exist; it is never created (a missing mount is not an empty folder)")
    dest = dest_root / (name or src.name)
    rs, rd = src.resolve(), dest.resolve()
    if rd == rs or rd.is_relative_to(rs) or rs.is_relative_to(rd):
        raise Refused("the destination and the source overlap")
    pol = _policy()
    if L.is_protected(src, pol):
        raise Refused(f"{src.name} is a protected production (never touched)")
    return src, dest_root, dest


def _policy():
    import storage as S
    return S.load_policy()


def dest_root_check(dest_root):
    """Problems with the destination root if it is (inside) a configured storage root, else []."""
    import production_roots as PR
    rs = PR.configured()
    if not rs:
        return [], None
    w = PR.watch(dest_root, rs)
    return (w["problems"] if w["root"] else []), w["root"]


def mig_dir(dest):
    return Path(dest) / MIGRATION_DIR


def rel_of(path, base):
    return Path(path).relative_to(base).as_posix()


def skip_rel(rel):
    return rel in SKIP_COPY or rel == MIGRATION_DIR or rel.startswith(MIGRATION_DIR + "/") or rel.endswith(BACKUP_SUFFIX)


def walk(root):
    """(files, dirs, links) relative paths below root; links are not followed."""
    files, dirs, links = [], [], []
    for d, ds, fs in os.walk(root, followlinks=False):
        base = Path(d)
        for x in list(ds):
            p = base / x
            if p.is_symlink():
                links.append(rel_of(p, root))
                ds.remove(x)
            else:
                dirs.append(rel_of(p, root))
        for x in fs:
            p = base / x
            (links if p.is_symlink() else files).append(rel_of(p, root))
    keep = lambda xs: sorted(x for x in xs if not skip_rel(x))  # noqa: E731
    return keep(files), keep(dirs), keep(links)


# ---------------------------------------------------------------- absolute path forms

def forms(src, dest):
    """[(needle, replacement)] for every stored form of the source prefix, longest needle first."""
    pairs = []
    bases = {(str(src), str(dest))}
    try:
        rs = str(Path(src).resolve())
        if rs != str(src):
            bases.add((rs, str(dest)))
    except OSError:
        pass
    for s, d in bases:
        for norm in ("NFC", "NFD"):
            s2, d2 = unicodedata.normalize(norm, s), unicodedata.normalize(norm, d)
            for f in (lambda x: x, lambda x: json.dumps(x)[1:-1], lambda x: urllib.parse.quote(x),
                      lambda x: xml_escape(x), lambda x: json.dumps(x, ensure_ascii=False)[1:-1]):
                pairs.append((f(s2), f(d2)))
    seen, out = set(), []
    for n, r in sorted(pairs, key=lambda x: -len(x[0])):
        if n not in seen:
            seen.add(n)
            out.append((n, r))
    return out


BOUNDARY = r'(?=$|[/"\'<\n\r\t,;)\]}|]|\\[/"\\nrt])'


def pattern(src, dest):
    fs = forms(src, dest)
    rx = re.compile("(" + "|".join(re.escape(n) for n, _ in fs) + ")" + BOUNDARY)
    return rx, dict(fs)


def count_in(text, rx):
    return len(rx.findall(text))


def is_text_candidate(rel):
    p = Path(rel)
    return p.suffix.lower() in TEXT_EXT or p.name in {"CLAUDE.md", "AGENTS.md"}


def read_text(path):
    try:
        if os.path.getsize(path) > TEXT_MAX:
            return None
        raw = Path(path).read_bytes()
    except OSError:
        return None
    if b"\0" in raw[:8192]:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def prproj_text(path):
    raw = Path(path).read_bytes()
    gz = raw[:2] == b"\x1f\x8b"
    return (gzip.decompress(raw) if gz else raw).decode("utf-8", errors="replace"), gz


def prproj_refs(path):
    """[(stored, local path or None)] media references of a .prproj (vault.py's reader)."""
    import vault as V
    rep = V.dependencies(path)
    out = []
    for proj in rep["projects"]:
        for d in proj["dependencies"]:
            kind, local = V._decode_reference(d["stored_path"].strip())
            out.append((d["stored_path"], local if kind in ("absolute", "url") else None, d.get("field")))
    return out


def under(path, prefix):
    a = unicodedata.normalize("NFC", str(path))
    b = unicodedata.normalize("NFC", str(prefix)).rstrip("/")
    return a == b or a.startswith(b + "/")


def is_original(rel):
    """Files in a source folder (`01 - Footage`, `00 - Source`, ...) are originals: copied byte for byte, never
    rewritten, even in the copy (their own paths are provenance)."""
    import storage as S
    return bool(S.SOURCE_DIR_RE.match(rel.split("/")[0]))


def kind_of(rel):
    if rel.lower().endswith(".prproj"):
        return "prproj"
    parts = rel.split("/")
    name = parts[-1]
    if parts[:2] == ["editing", "build"] and (name in ("plan.json", "gfx.json", "calls.jsonl") or name.endswith(".journal")):
        return "build"
    if parts[0] == "graphics" and name == "INDEX.json":
        return "graphics-index"
    if parts[0] == ".film-editor":
        return "film-editor"
    if "manifest" in name.lower():
        return "manifest"
    if Path(name).suffix in {".py", ".sh", ".command", ".zsh", ".swift", ".js", ".mjs"}:
        return "script"
    return "text"


# ---------------------------------------------------------------- leases

def lease_holders(src):
    """Live holders of this production's project lease, or of the machine's Premiere lease for it."""
    import session as SS
    found = []
    for name, path in (("project lease", src / ".film-editor" / "lease.json"),
                       ("premiere lease", data_home() / "premiere-lease.json")):
        lease = read_json(path)
        if not lease:
            continue
        if name == "premiere lease" and Path(lease.get("project") or "/nonexistent").resolve() != src.resolve():
            continue
        if SS.alive(lease.get("holder")):
            h = lease.get("holder") or {}
            found.append(f"{name} held by {h.get('harness')} pid {h.get('pid')} (generation {lease.get('generation')})")
    return found


# ---------------------------------------------------------------- plan

def plan(src, dest_root, name=None):
    src, dest_root, dest = places(src, dest_root, name)
    files, dirs, links = walk(src)
    logical = allocated = 0
    for rel in files:
        st = os.lstat(src / rel)
        logical += st.st_size
        allocated += getattr(st, "st_blocks", 0) * 512
    rx, _ = pattern(src, dest)
    paths, prproj = [], []
    for rel in files:
        k = kind_of(rel)
        if k == "prproj":
            try:
                refs = prproj_refs(src / rel)
                text, _ = prproj_text(src / rel)
            except Exception as e:   # noqa: BLE001 - reported, never fatal to a read-only plan
                prproj.append({"file": rel, "error": str(e)})
                continue
            inside = [r for r in refs if r[1] and under(r[1], src)]
            outside = [r for r in refs if r[1] and not under(r[1], src)]
            prproj.append({"file": rel, "media_refs": len(refs), "inside_src": len(inside),
                           "external": sorted({r[1] for r in outside}),
                           "external_missing": sorted({r[1] for r in outside if not os.path.exists(r[1])}),
                           "src_strings": count_in(text, rx)})
        elif is_text_candidate(rel):
            text = read_text(src / rel)
            n = count_in(text, rx) if text else 0
            if n:
                paths.append({"file": rel, "kind": "original (kept as is)" if is_original(rel) else k, "occurrences": n})
    link_info = []
    for rel in links:
        t = os.readlink(src / rel)
        absolute = os.path.isabs(t)
        target = t if absolute else os.path.normpath(os.path.join(os.path.dirname(src / rel), t))
        inside = under(target, src) or under(target, src.resolve())
        link_info.append({"link": rel, "target": t, "inside": inside, "absolute": absolute,
                          "action": "retarget to DEST" if inside and absolute else "keep unchanged",
                          "broken": not os.path.exists(target)})
    import storage as S
    probe = dest if dest.exists() else dest_root
    free = S.disk(probe)["free_gb"]
    problems, root = dest_root_check(dest_root)
    floor = (root or {}).get("min_free_gib", 0) or 0
    done = read_json(mig_dir(dest) / "manifest.json", {}) or {}
    already = sum(f.get("size", 0) for f in (done.get("files") or {}).values())
    need = max(0, logical - already) / GIB
    blockers = list(problems)
    clash = sorted(rel_of(Path(d) / x, src) for d, _ds, fs in os.walk(src, followlinks=False) for x in fs
                   if x.endswith(BACKUP_SUFFIX))
    if clash:
        blockers.append(f"the source holds {len(clash)} file(s) named *{BACKUP_SUFFIX} (e.g. {clash[0]}); that suffix is "
                        "reserved for this tool's backups and such files would be skipped silently. Rename them first")
    if dest.exists() and not mig_dir(dest).is_dir():
        blockers.append(f"{dest} exists and is not a migration of this tool; choose another --as name")
    if done and done.get("source") and done["source"] != str(src):
        blockers.append(f"{dest} is a migration of {done['source']}, not {src}")
    if need + floor > free:
        blockers.append(f"the destination has {free:.1f} GiB free; the copy needs {need:.1f} GiB more"
                        + (f" and the root keeps a {floor:g} GiB floor" if floor else ""))
    leases = lease_holders(src)
    return {"source": str(src), "dest_root": str(dest_root), "dest": str(dest), "files": len(files),
            "dirs": len(dirs), "logical_gib": round(logical / GIB, 3), "allocated_gib": round(allocated / GIB, 3),
            "dest_free_gib": round(free, 1), "dest_floor_gib": floor, "dest_root_configured": (root or {}).get("name"),
            "already_copied_gib": round(already / GIB, 3), "absolute_paths": paths, "prproj": prproj,
            "symlinks": link_info, "leases_held": leases, "blockers": blockers,
            "resumable": bool(done), "ready": not blockers}


# ---------------------------------------------------------------- copy

def _fsync_dir(d):
    try:
        fd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _copy_one(s, d):
    """Copy s to d via d.partial with fsync; returns (sha_src, sha_dest) with the copy re-read from disk."""
    part = d.with_name(d.name + ".partial")
    h = hashlib.sha256()
    try:
        with open(s, "rb") as fi, open(part, "wb") as fo:
            for b in iter(lambda: fi.read(8 << 20), b""):
                h.update(b)
                fo.write(b)
            fo.flush()
            try:
                import fcntl
                fcntl.fcntl(fo.fileno(), getattr(fcntl, "F_FULLFSYNC", 51))
            except (ImportError, OSError, AttributeError):
                os.fsync(fo.fileno())
        shutil.copystat(s, part, follow_symlinks=False)
        got = sha256(part)
        if got != h.hexdigest():
            raise Refused(f"{s}: the copy does not match the source (SHA-256); nothing kept")
        os.replace(part, d)
        _fsync_dir(d.parent)
        return h.hexdigest(), got
    finally:
        if part.exists():
            part.unlink()


def _no_destination_lease(dest):
    """A lease at DEST means a session is using it: neither copy nor rewrite may touch it."""
    lease = Path(dest) / ".film-editor" / "lease.json"
    if lease.exists() or lease.is_symlink():
        raise Refused(f"{lease} exists: a session holds or held the destination. Release it through its owner first; "
                      "this tool never clears a lease")


def _mounted_dev(dest_root):
    """st_dev of the destination root. A path under /Volumes must itself sit on a mounted volume."""
    root = Path(dest_root)
    if not root.is_dir():
        raise Refused(f"destination root {root} does not exist; it is never created")
    parts = root.resolve().parts
    if len(parts) > 2 and parts[1] == "Volumes" and not os.path.ismount(os.path.join("/", *parts[1:3])):
        raise Refused(f"/Volumes/{parts[2]} is not a mounted volume (a stand-in folder on the internal disk?)")
    return os.stat(root).st_dev


def _same_mount(dest_root, dev0):
    try:
        ok = Path(dest_root).is_dir() and os.stat(dest_root).st_dev == dev0
    except OSError:
        ok = False
    parts = Path(dest_root).resolve().parts if ok else ()
    if ok and len(parts) > 2 and parts[1] == "Volumes" and not os.path.ismount(os.path.join("/", *parts[1:3])):
        ok = False
    if not ok:
        raise Refused(f"destination root {dest_root} changed or disappeared mid-copy. Reconnect it and copy again (it resumes)")


def copy(src, dest_root, name=None, checkpointed=False, log=print, recopy=False):
    p = plan(src, dest_root, name)
    if p["blockers"]:
        raise Refused("; ".join(p["blockers"]))
    if p["leases_held"] and not checkpointed:
        raise Refused("; ".join(p["leases_held"]) + ". Hand off or release first, or pass --checkpointed once the "
                      "director confirms the project is saved and checkpointed (the copy is then of that state)")
    src, dest_root, dest = Path(p["source"]), Path(p["dest_root"]), Path(p["dest"])
    md = mig_dir(dest)
    mpath = md / "manifest.json"
    earlier = read_json(mpath)
    if earlier and earlier.get("status") in ("rewritten", "verified", "verified-quick", "failed-verification") and not recopy:
        raise Refused(f"this migration is already {earlier['status']}; copying again would overwrite any work done at "
                      "the destination since. Pass --recopy only if the destination has not been opened")
    _no_destination_lease(dest)
    dev0 = _mounted_dev(dest_root)
    md.mkdir(parents=True, exist_ok=True)
    man = read_json(mpath) or {"schema": 1, "kind": "splice87/production-migration", "source": str(src),
                               "dest": str(dest), "started_at": now(), "files": {}, "links": {}, "dirs": []}
    man.update(status="copying", checkpointed=bool(checkpointed) or man.get("checkpointed", False),
               leases_at_copy=p["leases_held"])
    files, dirs, links = walk(src)
    for rel in dirs:
        (dest / rel).mkdir(parents=True, exist_ok=True)
    man["dirs"] = dirs
    copied = skipped = 0
    for i, rel in enumerate(files):
        _same_mount(dest_root, dev0)            # every file: an unplugged drive must never become a folder on the internal disk
        if i % CHECK_EVERY == 0:
            problems, _ = dest_root_check(dest_root)
            if problems:
                write_json(mpath, man)
                raise Refused("destination root unavailable mid-copy: " + "; ".join(problems)
                              + ". Reconnect it and run copy again (it resumes)")
        s, d = src / rel, dest / rel
        st = os.stat(s)
        rec = man["files"].get(rel)
        if rec and d.is_file() and not d.is_symlink() and rec.get("size") == st.st_size == d.stat().st_size \
                and rec.get("src_mtime_ns") == st.st_mtime_ns:
            skipped += 1
            continue
        if not dest.is_dir():
            raise Refused(f"{dest} disappeared mid-copy; nothing was recreated. Reconnect the drive and copy again")
        d.parent.mkdir(parents=True, exist_ok=True)
        a, _ = _copy_one(s, d)
        stale_backup = d.with_name(d.name + BACKUP_SUFFIX)    # a backup of an earlier copy is not this file's original:
        if stale_backup.is_file() and not stale_backup.is_symlink():  # rewrite must start again from the new copy
            stale_backup.unlink()
        st2 = os.stat(s)
        if (st2.st_size, st2.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
            man["files"].pop(rel, None)
            write_json(mpath, man)
            raise Refused(f"{rel} changed while it was copied; the production is in use. Stop editing it and copy again")
        man["files"][rel] = {"size": st.st_size, "sha256": a, "src_mtime_ns": st.st_mtime_ns}
        copied += 1
        if copied % 25 == 0:
            write_json(mpath, man)
    for rel in links:
        t = os.readlink(src / rel)
        d = dest / rel
        if d.is_symlink() and os.readlink(d) in (t, (man["links"].get(rel) or {}).get("rewritten_to")):
            continue
        if d.exists() or d.is_symlink():
            raise Refused(f"{d} exists and is not the expected link; refusing to replace it")
        d.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(t, d)
        man["links"][rel] = {"target": t}
    stale = sorted(set(man["files"]) - set(files))
    for rel in stale:                                   # removed from SRC since an earlier run: no longer part of it
        man["files"].pop(rel)
    man.update(status="copied", copied_at=now(), file_count=len(files),
               bytes=sum(f["size"] for f in man["files"].values()))
    write_json(mpath, man)
    _journal(dest, {"event": "copy", "copied": copied, "skipped_verified": skipped, "files": len(files),
                    "links": len(links), "checkpointed": bool(checkpointed)})
    log(f"copy        : {copied} copied and verified, {skipped} already verified, {len(links)} links — {dest}")
    if stale:
        log(f"note        : {len(stale)} files recorded earlier no longer exist in SRC; left in the copy, not in the manifest")
    return man


def _journal(dest, ev):
    path = mig_dir(dest) / "journal.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps({"at": now(), **ev}, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- rewrite

def _backup(path):
    b = path.with_name(path.name + BACKUP_SUFFIX)
    if not b.exists():
        shutil.copy2(path, b)
    return b


def _atomic_write(path, data):
    tmp = path.with_name("." + path.name + ".migrate-tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    shutil.copystat(path, tmp)
    os.replace(tmp, path)


def _sub(text, rx, table):
    return rx.subn(lambda m: table[m.group(1)], text)


def rewrite_prproj(path, src, dest, rx, table):
    """Media paths through vault.relink (new file from the backup), then any remaining SRC string in the XML."""
    import vault as V
    backup = path.with_name(path.name + BACKUP_SUFFIX)
    if not backup.exists():
        tmp_backup = backup.with_name(backup.name + ".part")
        shutil.copy2(path, tmp_backup)                 # copy first: a crash never leaves the project missing
        os.replace(tmp_backup, backup)
    src_in = path.with_name("." + path.stem + ".migrate-in.prproj")
    out = path.with_name("." + path.stem + ".migrate-out.prproj")
    for x in (src_in, out):
        x.unlink(missing_ok=True)
    shutil.copy2(backup, src_in)
    try:
        r = V.relink(src_in, str(src), str(dest), out)
        text, gz = prproj_text(out)
        text, extra = _sub(text, rx, table)
        if extra:
            ET.fromstring(text.encode("utf-8"))        # still well-formed, or nothing is written
            data = text.encode("utf-8")
            out.write_bytes(gzip.compress(data) if gz else data)
        shutil.copystat(backup, out)
        os.replace(out, path)
    finally:
        for x in (src_in, out):
            x.unlink(missing_ok=True)
    return {"media_rewritten": r["rewritten_count"], "other_rewritten": extra, "unmatched": r["unmatched_count"]}


def reissue_lease(src, dest):
    """No lease is carried to DEST; its generation counter continues from SRC's, and the move is logged."""
    gen = 0
    for p in (src / ".film-editor" / "lease.json.generation", dest / ".film-editor" / "lease.json.generation"):
        try:
            gen = max(gen, int(p.read_text().strip() or 0))
        except (OSError, ValueError):
            pass
    lease = read_json(src / ".film-editor" / "lease.json") or {}
    gen = max(gen, int(lease.get("generation") or 0))
    fe = dest / ".film-editor"
    fe.mkdir(parents=True, exist_ok=True)
    (fe / "lease.json.generation").write_text(str(gen))
    with (fe / "handoffs.jsonl").open("a") as f:
        f.write(json.dumps({"at": now(), "event": "migrated", "lease": "lease.json",       # the source path is in
                            "record": f"{MIGRATION_DIR}/manifest.json", "to": str(dest),  # the manifest, not here
                            "generation_floor": gen, "note": "no lease carried over; the next claim here issues "
                                                             f"generation {gen + 1}"}) + "\n")
    return gen


def rewrite(src, dest_root, name=None, log=print):
    src, dest_root, dest = places(src, dest_root, name)
    mpath = mig_dir(dest) / "manifest.json"
    man = read_json(mpath)
    if not man or man.get("status") not in ("copied", "rewritten", "verified", "verified-quick", "failed-verification"):
        raise Refused("the copy is not complete; run copy first")
    _no_destination_lease(dest)
    rx, table = pattern(src, dest)
    done = read_json(mig_dir(dest) / "rewrite.json") or {"files": {}, "links": {}}
    files, _, links = walk(dest)
    n = 0
    for rel in files:
        p = dest / rel
        if rel.lower().endswith(".prproj"):
            try:
                text, _ = prproj_text(p)
            except (OSError, EOFError, UnicodeDecodeError) as e:
                log(f"WARN: {rel}: unreadable project, not rewritten ({e})")
                continue
            if not count_in(text, rx):
                continue
            res = rewrite_prproj(p, src, dest, rx, table)
        elif is_text_candidate(rel) and not is_original(rel):
            text = read_text(p)
            if not text or not count_in(text, rx):
                continue
            _backup(p)
            new, k = _sub(text, rx, table)
            _atomic_write(p, new.encode("utf-8"))
            res = {"occurrences": k}
        else:
            continue
        done["files"][rel] = dict(res, kind=kind_of(rel), backup=rel + BACKUP_SUFFIX, sha256=sha256(p), at=now())
        n += 1
    for rel in links:
        p = dest / rel
        t = os.readlink(p)
        if os.path.isabs(t) and (under(t, src) or under(t, src.resolve())):
            base = src if under(t, src) else src.resolve()
            new = str(dest) + t[len(str(base).rstrip("/")):]
            p.unlink()
            os.symlink(new, p)
            done["links"][rel] = {"from": t, "to": new}
            man["links"].setdefault(rel, {})["rewritten_to"] = new
    gen = reissue_lease(src, dest)
    for rel in (".film-editor/handoffs.jsonl", ".film-editor/lease.json.generation"):
        if (dest / rel).is_file():
            done["files"].setdefault(rel, {"kind": "lease", "at": now()})["sha256"] = sha256(dest / rel)
    done.update(source=str(src), dest=str(dest), at=now(), lease_generation_floor=gen)
    write_json(mig_dir(dest) / "rewrite.json", done)
    man["status"] = "rewritten"
    write_json(mpath, man)
    _journal(dest, {"event": "rewrite", "files": n, "links": len(done["links"]), "generation_floor": gen})
    log(f"rewrite     : {n} files and {len(done['links'])} links now point at {dest} (backups: *{BACKUP_SUFFIX}); "
        f"project lease re-issued at DEST (generation floor {gen})")
    return done


# ---------------------------------------------------------------- verify

def _allowed(path, allow):
    return any(under(path, a) for a in allow)


def _vault_root():
    try:
        import storage as S
        v = S.vault_check()
        return v.get("root") if v.get("state") == "connected" else None
    except Exception:          # noqa: BLE001 - no vault: nothing extra is allowed
        return None


def _json_paths(value, out):
    if isinstance(value, str):
        if value.startswith("/") and Path(value).suffix.lower() in MEDIA_EXT:
            out.add(value)
    elif isinstance(value, list):
        for v in value:
            _json_paths(v, out)
    elif isinstance(value, dict):
        for v in value.values():
            _json_paths(v, out)


def verify(src, dest_root, name=None, allow_external=(), quick=False):
    src, dest_root, dest = places(src, dest_root, name)
    man = read_json(mig_dir(dest) / "manifest.json")
    if not man:
        raise Refused("no migration manifest at the destination; run copy first")
    rw = read_json(mig_dir(dest) / "rewrite.json") or {"files": {}, "links": {}}
    failures, warnings = [], []
    if man.get("status") == "copying":
        failures.append("the copy did not finish; run copy again")
    if not rw.get("at") or man.get("status") == "copied":
        failures.append("rewrite has not run since the last copy; absolute paths in the copy still point into SRC")
    # 1. every copied file present and hashing as recorded (or as rewritten)
    checked = 0
    for rel, rec in man["files"].items():
        d = dest / rel
        if not d.is_file():
            failures.append(f"missing at DEST: {rel}")
            continue
        want = {rec["sha256"]} | ({rw["files"][rel]["sha256"]} if rel in rw["files"] else set())
        if quick:
            if rel not in rw["files"] and d.stat().st_size != rec["size"]:
                failures.append(f"size differs at DEST: {rel}")
        elif sha256(d) not in want:
            failures.append(f"content differs at DEST: {rel}")
        checked += 1
    # 2. SRC unchanged since the copy
    changed = []
    for rel, rec in man["files"].items():
        try:
            st = os.stat(src / rel)
            if (st.st_size, st.st_mtime_ns) != (rec["size"], rec["src_mtime_ns"]):
                changed.append(rel)
        except OSError:
            changed.append(rel)
    files_now, _, _ = walk(src)
    new_in_src = sorted(set(files_now) - set(man["files"]))
    if changed or new_in_src:
        failures.append(f"SRC changed since the copy ({len(changed)} changed, {len(new_in_src)} new"
                        + (f", e.g. {(changed + new_in_src)[0]}" if changed or new_in_src else "")
                        + "); run copy, rewrite and verify again")
    # 3. references: nothing into SRC; media under DEST exists; external only when allowed
    import production_roots as PR
    allow = [os.path.abspath(os.path.expanduser(a)) for a in allow_external]
    allow += [r["path"] for r in (PR.configured() or []) if not under(src, r["path"]) or under(dest, r["path"])]
    vr = _vault_root()
    if vr:
        allow.append(vr)
    rx, _ = pattern(src, dest)
    files, _, links = walk(dest)
    media_checked = 0
    for rel in files:
        p = dest / rel
        refs = []
        if rel.lower().endswith(".prproj"):
            try:
                text, _ = prproj_text(p)
                if count_in(text, rx):
                    failures.append(f"{rel}: still names SRC ({count_in(text, rx)} occurrences)")
                refs = [r[1] for r in prproj_refs(p) if r[1]]
            except Exception as e:   # noqa: BLE001
                failures.append(f"{rel}: unreadable project ({e})")
                continue
        elif is_text_candidate(rel):
            text = read_text(p)
            if text and count_in(text, rx):
                (warnings if is_original(rel) else failures).append(
                    f"{rel}: still names SRC ({count_in(text, rx)} occurrences)"
                    + (" — an original, kept byte for byte (provenance)" if is_original(rel) else ""))
            if kind_of(rel) in ("build", "graphics-index") and Path(rel).suffix == ".json" and text:
                found = set()
                try:
                    _json_paths(json.loads(text), found)
                except ValueError:
                    pass
                refs = sorted(found)
        for ref in refs:
            media_checked += 1
            if under(ref, src) or under(ref, src.resolve()):
                failures.append(f"{rel}: {ref} points into SRC")
            elif under(ref, dest):
                if not os.path.exists(ref):
                    was = str(src) + ref[len(str(dest)):]
                    (warnings if not os.path.exists(was) else failures).append(
                        f"{rel}: {ref} missing" + (" (already missing at SRC: pre-existing offline media)"
                                                   if not os.path.exists(was) else " under DEST"))
            elif not os.path.exists(ref):
                warnings.append(f"{rel}: external {ref} is missing (outside the production; was it offline before?)")
            elif not _allowed(ref, allow):
                failures.append(f"{rel}: external {ref} is outside DEST and not an allowed external path "
                                "(--allow-external PREFIX when it is meant to stay where it is)")
    for rel in links:
        t = os.readlink(dest / rel)
        if os.path.isabs(t) and (under(t, src) or under(t, src.resolve())):
            failures.append(f"link {rel} still points into SRC ({t})")
    if (dest / ".film-editor" / "lease.json").exists():
        lease = read_json(dest / ".film-editor" / "lease.json") or {}
        if lease.get("project") and Path(lease["project"]).resolve() == src.resolve():
            failures.append("DEST carries SRC's project lease; run rewrite (it re-issues the lease)")
    ok = not failures
    rep = {"source": str(src), "dest": str(dest), "at": now(), "ok": ok, "files_checked": checked,
           "hash_checked": not quick, "media_references_checked": media_checked, "failures": failures,
           "warnings": warnings, "allowed_external": allow,
           "premiere_test": "REQUIRED — open, edit, render and export the migrated project in Premiere; done by "
                            "the root operator after `session.py startup` at DEST, never by this tool",
           "source_removal": "never done by this tool: after the Premiere test, the director decides, through "
                             "cleanup.py's plan / approval / apply flow (references/cleanup.md)"}
    write_json(mig_dir(dest) / "verify.json", rep)
    man["status"] = ("verified-quick" if quick else "verified") if ok else "failed-verification"
    write_json(mig_dir(dest) / "manifest.json", man)
    (mig_dir(dest) / "report.md").write_text(report_text(rep, man, rw))
    _journal(dest, {"event": "verify", "ok": ok, "failures": len(failures), "warnings": len(warnings)})
    return rep


def report_text(rep, man, rw):
    lines = [f"# Migration report: {Path(rep['dest']).name}", "",
             f"- From: `{rep['source']}`", f"- To: `{rep['dest']}`", f"- Verified at: {rep['at']}",
             f"- Files: {len(man.get('files', {}))} copied with SHA-256 verification "
             f"({rep['files_checked']} re-checked{'' if rep['hash_checked'] else ' by size only'})",
             f"- Rewritten in the copy: {len(rw.get('files', {}))} files, {len(rw.get('links', {}))} links "
             f"(backups `*{BACKUP_SUFFIX}`)",
             f"- Media references checked: {rep['media_references_checked']}",
             f"- Offline verification: **{'PASSED' if rep['ok'] else 'FAILED'}**", ""]
    if rep["failures"]:
        lines += ["## Failures", ""] + [f"- {f}" for f in rep["failures"]] + [""]
    if rep["warnings"]:
        lines += ["## Warnings", ""] + [f"- {w}" for w in rep["warnings"]] + [""]
    lines += ["## Still required", "",
              "- **A Premiere test is still required.** This verification is offline. The root operator opens the "
              "migrated project in Premiere (after `session.py startup --project <DEST>`), confirms media is online, "
              "makes an edit, renders and exports. This tool never does that.",
              f"- **The source is untouched.** `{rep['source']}` is not removed by this tool. After the Premiere test "
              "passes, the director decides about it through cleanup.py's plan / approval / apply flow.", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- CLI

def _print_plan(p):
    print(f"source      : {p['source']}")
    print(f"destination : {p['dest']}" + (f" (root {p['dest_root_configured']})" if p["dest_root_configured"] else ""))
    print(f"size        : {p['files']} files, {p['logical_gib']:.2f} GiB logical, {p['allocated_gib']:.2f} GiB allocated"
          + (f"; {p['already_copied_gib']:.2f} GiB already copied (resumable)" if p["resumable"] else ""))
    print(f"dest space  : {p['dest_free_gib']:.1f} GiB free" + (f", floor {p['dest_floor_gib']:g} GiB" if p["dest_floor_gib"] else ""))
    for x in p["prproj"]:
        if "error" in x:
            print(f"project     : {x['file']} — unreadable ({x['error']})")
            continue
        print(f"project     : {x['file']} — {x['media_refs']} media paths, {x['inside_src']} inside SRC (rewritten), "
              f"{len(x['external'])} external ({len(x['external_missing'])} missing); {x['src_strings']} SRC strings in all")
    for x in p["absolute_paths"]:
        print(f"paths       : {x['file']} ({x['kind']}) — {x['occurrences']} SRC paths (rewritten in the copy)")
    for x in p["symlinks"]:
        print(f"link        : {x['link']} -> {x['target']} — {x['action']}" + (" (broken)" if x["broken"] else ""))
    for x in p["leases_held"]:
        print(f"LEASE       : {x} — copy needs a handoff/release, or --checkpointed on the director's word")
    for b in p["blockers"]:
        print(f"BLOCKED: {b}")
    print("plan        : " + ("ready" if p["ready"] else "blocked") + " (read-only; nothing was written)")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("plan", "copy", "rewrite", "verify", "report"):
        s = sub.add_parser(c)
        s.add_argument("src")
        s.add_argument("dest_root")
        s.add_argument("--as", dest="name", help="the production's folder name at the destination (default: SRC's)")
        if c in ("plan", "verify"):
            s.add_argument("--json", action="store_true")
        if c == "copy":
            s.add_argument("--checkpointed", action="store_true",
                           help="copy although a live session holds a lease: the director confirms the project is "
                                "saved and checkpointed")
        if c == "copy":
            s.add_argument("--recopy", action="store_true",
                           help="copy again over a migration that was already rewritten or verified (only if the "
                                "destination has not been opened)")
        if c == "verify":
            s.add_argument("--allow-external", action="append", default=[], metavar="PREFIX")
            s.add_argument("--quick", action="store_true", help="sizes instead of SHA-256 for unchanged files")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "plan":
            p = plan(a.src, a.dest_root, a.name)
            print(json.dumps(p, indent=1, ensure_ascii=False)) if a.json else _print_plan(p)
            return 0 if p["ready"] else 2
        if a.cmd == "copy":
            copy(a.src, a.dest_root, a.name, a.checkpointed, recopy=a.recopy)
            return 0
        if a.cmd == "rewrite":
            rewrite(a.src, a.dest_root, a.name)
            return 0
        if a.cmd == "verify":
            r = verify(a.src, a.dest_root, a.name, a.allow_external, a.quick)
            if a.json:
                print(json.dumps(r, indent=1, ensure_ascii=False))
            else:
                for f in r["failures"]:
                    print(f"FAIL: {f}")
                for w in r["warnings"]:
                    print(f"WARN: {w}")
                print(f"verify      : {'PASSED (offline)' if r['ok'] else 'FAILED'} — {r['files_checked']} files, "
                      f"{r['media_references_checked']} media references")
                print(f"premiere    : {r['premiere_test']}")
                print(f"source      : {r['source_removal']}")
                print(f"report      : {mig_dir(Path(r['dest'])) / 'report.md'}")
            return 0 if r["ok"] else 2
        if a.cmd == "report":
            _, _, dest = places(a.src, a.dest_root, a.name)
            f = mig_dir(dest) / "report.md"
            if not f.is_file():
                raise Refused("no report yet; run verify")
            print(f.read_text())
            return 0
    except Refused as e:
        print(f"REFUSED: {e}")
        return 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
