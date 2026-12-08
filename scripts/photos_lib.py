#!/usr/bin/env python3
"""Shared Apple Photos plumbing for SPLICE 87: the PhotoKit helper, its private index, matching and export.

One subsystem, three users:
  photos_verify.py   status / index / match / verify (byte-identity evidence, never a copy)
  photos_import.py   osxphotos ingest of a selection; consults the cached index (present_in_project)
  media_catalog.py   discover --source photos (from this index; osxphotos optional for people, albums, keywords)
                     and fetch (export_original: photos_kit export of originals as read-only managed copies)

The helper is scripts/photos_kit.swift, compiled once per source version by swift_tools.py into
<data home>/cache/bin/. SPLICE87_PHOTOKIT points at another binary (tests use a fake). Its exit-code contract:
0 ok; 1 error (network, iCloud unavailable, throttled, cancelled, timeout: retry later, never "missing");
2 asset or resource of that size not found; 3 no Photos access; 64 usage or refused destination.

The index (<data home>/cache/photos/index.json) holds identifiers, file names and dates: private (0600), never
committed. Nothing here ever writes inside a .photoslibrary package or asks for Photos access (a permission dialog
cannot be answered unattended).

  photos_lib.py --help      this text (a library; the commands live in photos_verify.py and media_catalog.py)
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from splice_home import data_home  # noqa: E402
import swift_tools  # noqa: E402

SCHEMA = 1
AUTH = {0: "not-determined", 1: "restricted", 2: "denied", 3: "authorized", 4: "limited"}
DEFAULT_LIBRARY = Path.home() / "Pictures" / "Photos Library.photoslibrary"
# PHAssetResourceType raw values (photos_kit index "type"); 1 photo and 2 video are the unedited originals
RES_PHOTO, RES_VIDEO, RES_ALT_PHOTO, RES_FULL_PHOTO, RES_FULL_VIDEO = 1, 2, 4, 5, 6
MEDIA_VIDEO = 2                                   # PHAssetMediaType.video
EXIT_OK, EXIT_ERROR, EXIT_NOT_FOUND, EXIT_NO_ACCESS, EXIT_USAGE = 0, 1, 2, 3, 64


class NoAccess(Exception):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


# ---------------------------------------------------------------- private files, never inside a Photos library

def inside_photos_library(path):
    return any(part.casefold().endswith(".photoslibrary") for part in Path(path).expanduser().resolve().parts)


def refuse_photos_library(path):
    """Never write inside a Photos library package (the bundle belongs to Photos)."""
    p = Path(path).expanduser().resolve()
    if inside_photos_library(p):
        raise SystemExit(f"REFUSING: {p} is inside a Photos library package")
    return p


def private_dir(path):
    path = refuse_photos_library(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def write_private_json(path, doc):
    path = refuse_photos_library(path)
    private_dir(path.parent)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(doc, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def append_private(path, record):
    path = refuse_photos_library(path)
    private_dir(path.parent)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, (json.dumps({"at": now(), **record}, ensure_ascii=False, sort_keys=True) + "\n").encode())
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
                continue                      # a torn last line from an interrupted run
    return out


# ---------------------------------------------------------------- the PhotoKit helper

def photokit_bin(explicit=None, run=None):
    """The photos_kit binary: --photokit / SPLICE87_PHOTOKIT, else scripts/photos_kit.swift compiled and cached."""
    exe = explicit or os.environ.get("SPLICE87_PHOTOKIT")
    if exe:
        return str(Path(exe).expanduser())
    return swift_tools.compiled("photos_kit", "Apple Photos access (PhotoKit)", run=run)


def photokit_available(explicit=None):
    """True when a helper is configured or can be compiled (no compilation happens here)."""
    if explicit or os.environ.get("SPLICE87_PHOTOKIT"):
        return True
    import shutil
    return sys.platform == "darwin" and bool(shutil.which("swiftc"))


def authorization(exe, run=None):
    r = (run or subprocess.run)([exe, "status"], capture_output=True, text=True, timeout=60)
    try:
        doc = json.loads(r.stdout)
    except ValueError:
        raise SystemExit(f"photos_kit status failed ({r.returncode}): {(r.stdout + r.stderr).strip()[-400:]}")
    code = int(doc.get("status", -1))
    return {"status": code, "name": doc.get("name") or AUTH.get(code, "unknown"), "access": code in (3, 4),
            "limited": code == 4}


def auth_message(a):
    if not a["access"]:
        return (f"no Photos access ({a['name']}). Grant it to the app running this tool in System Settings > "
                "Privacy & Security > Photos (this tool never asks: a prompt cannot be answered unattended).")
    if a["limited"]:
        return "limited Photos access: assets not shared with this app are hidden, so results are incomplete."
    return "full Photos access."


# ---------------------------------------------------------------- the index

def cache_dir():
    return data_home() / "cache" / "photos"


def index_path():
    return cache_dir() / "index.json"


def library_path():
    return Path(os.environ.get("SPLICE87_PHOTOS_LIBRARY") or DEFAULT_LIBRARY)


def library_hash(path=None):
    """The 10-hex prefix of stable catalogue ids (photos:<hash>:<uuid>): SHA-1 of the library's real path."""
    return hashlib.sha1(os.path.realpath(str(path or library_path())).encode()).hexdigest()[:10]


def library_mtime():
    """mtime of the library bundle (a stat of the folder only: nothing inside the bundle is read)."""
    try:
        return os.stat(library_path()).st_mtime
    except OSError:
        return None


def build_index(exe, progress=None, run=None):
    a = authorization(exe, run)
    if not a["access"]:
        raise NoAccess(auth_message(a))
    d = private_dir(cache_dir())
    raw = d / f".raw-{os.getpid()}.json"
    try:
        tail = []
        with subprocess.Popen([exe, "index", "--out", str(raw)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                              text=True) as p:
            for line in p.stderr:
                tail = (tail + [line])[-20:]
                if progress and line.startswith("progress"):
                    progress(line.strip())
        code, err = p.returncode, "".join(tail)
        if code == EXIT_NO_ACCESS:
            raise NoAccess(err.strip() or "no Photos access")
        if code:
            raise SystemExit(f"photos_kit index failed ({code}): {err.strip()[-400:]}")
        rows = json.loads(raw.read_text())
    finally:
        raw.unlink(missing_ok=True)
    resources = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict) or not r.get("id") or not r.get("name"):
            continue
        size = r.get("size")
        size = int(size) if isinstance(size, (int, float)) and size > 0 else None   # nil / -1: unknown
        local = r.get("local") if isinstance(r.get("local"), bool) else None
        resources.append({"id": r["id"], "name": str(r["name"]), "type": r.get("type"), "size": size, "local": local,
                          "date": r.get("date"), "media": r.get("media"), "dur": r.get("dur")})
    doc = {"schema": SCHEMA, "kind": "splice87/photos-index", "created_at": now(), "created_epoch": time.time(),
           "authorization": a, "library": {"path": str(library_path()), "mtime": library_mtime()},
           "count": {"resources": len(resources), "assets": len({r["id"] for r in resources}),
                     "unknown_size": sum(r["size"] is None for r in resources)},
           "resources": resources}
    write_private_json(index_path(), doc)
    return doc


def staleness(doc, max_age_hours=24.0):
    """Why the cached index may be out of date (empty list: fresh)."""
    why = []
    age = (time.time() - float(doc.get("created_epoch") or 0)) / 3600
    if age > max_age_hours:
        why.append(f"{age:.1f} h old (max {max_age_hours:g} h)")
    lib = (doc.get("library") or {}).get("mtime")
    cur = library_mtime()
    if lib is not None and cur is not None and abs(cur - lib) > 1:
        why.append("the Photos library changed since it was indexed")
    return why


def load_index(max_age_hours=24.0):
    p = index_path()
    if not p.is_file():
        return None, ["no index yet"]
    try:
        doc = json.loads(p.read_text())
    except ValueError:
        return None, ["the cached index is unreadable"]
    if doc.get("schema") != SCHEMA:
        return None, ["the cached index has another schema"]
    return doc, staleness(doc, max_age_hours)


def get_index(exe, refresh=False, max_age_hours=24.0, log=None, run=None):
    doc, why = (None, ["refresh requested"]) if refresh else load_index(max_age_hours)
    if doc is None:
        if log:
            log(f"indexing the Photos library ({why[0]}; metadata only, no download)")
        doc = build_index(exe, progress=log, run=run)
        why = []
    elif why and log:
        log(f"note: the Photos index is stale ({'; '.join(why)}); `photos_verify.py index --refresh` updates it")
    return doc, why


def by_asset(resources):
    """{asset uuid (the part of the local identifier before '/'): [resource rows]} in index order."""
    out = {}
    for r in resources:
        out.setdefault(r["id"].split("/")[0], []).append(r)
    return out


def primary_resource(rows):
    """The unedited original of an asset: the photo or video resource (never an edit or a Live Photo's movie)."""
    video = any(r.get("media") == MEDIA_VIDEO for r in rows)
    order = (RES_VIDEO, RES_FULL_VIDEO) if video else (RES_PHOTO, RES_ALT_PHOTO, RES_FULL_PHOTO)
    for t in order:
        for r in rows:
            if r.get("type") == t:
                return r
    return rows[0] if rows else None


class Matcher:
    def __init__(self, resources):
        self.by_key, self.by_size, self.by_name = {}, {}, {}
        for r in resources:
            name = r["name"].casefold()
            if r["size"]:
                self.by_key.setdefault((name, r["size"]), []).append(r)
                self.by_size.setdefault(r["size"], []).append(r)
            else:
                self.by_name.setdefault(name, []).append(r)

    def match(self, name, size):
        """('strong'|'weak'|'name-only'|'none', candidates). Locally available resources first (no download)."""
        order = lambda c: (c.get("local") is not True, c["id"])  # noqa: E731
        strong = self.by_key.get((name.casefold(), size))
        if strong:
            return "strong", sorted(strong, key=order)
        weak = self.by_size.get(size)
        if weak:
            return "weak", sorted(weak, key=order)
        if name.casefold() in self.by_name:
            return "name-only", self.by_name[name.casefold()]
        return "none", []


# ---------------------------------------------------------------- export (media_catalog.py fetch)

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def hash_original(exe, photos_id, size, timeout=0, run=None):
    """Stream ONE original from Photos into SHA-256 (photos_kit hash; network allowed, no file written).
    Returns ('ok', sha256, bytes) | ('error', reason) | ('not-found', reason) | ('no-access', reason)."""
    cmd = [exe, "hash", "--id", photos_id, "--size", str(int(size))]
    if timeout:
        cmd += ["--timeout", str(int(timeout))]
    try:
        r = (run or subprocess.run)(cmd, capture_output=True, text=True, timeout=(timeout + 60) if timeout else None)
    except subprocess.TimeoutExpired:
        return ("error", "timed out")
    msg = (r.stderr or r.stdout or "").strip()[-300:]
    if r.returncode == EXIT_OK:
        parts = (r.stdout or "").split()
        if len(parts) >= 2 and len(parts[0]) == 64 and parts[1].isdigit():
            return ("ok", parts[0].lower(), int(parts[1]))
        return ("error", f"unreadable output: {(r.stdout or '').strip()[:120]}")
    if r.returncode == EXIT_NOT_FOUND:
        return ("not-found", msg or "asset or resource of that size not found")
    if r.returncode == EXIT_NO_ACCESS:
        return ("no-access", msg or "no Photos access")
    return ("error", msg or f"exit {r.returncode}")


def export_original(exe, photos_id, size, out_dir, name, timeout=0, run=None, *, directory_stat=None):
    """Export ONE original resource through photos_kit (network allowed: iCloud-only originals are downloaded).
    The helper writes a temporary name, checks the size, makes the file read-only and publishes it exclusively
    by rename: an existing name is never replaced or accepted (an 'error'); verify it with hash_original.
    Returns ('ok', path, bytes) | ('error', reason) | ('not-found', reason) | ('no-access', reason)."""
    out_dir = refuse_photos_library(out_dir)
    cmd = [exe, "export", "--id", photos_id, "--size", str(int(size)), "--out", str(out_dir), "--name", name]
    if directory_stat is not None:
        cmd += ["--out-device", str(directory_stat.st_dev), "--out-inode", str(directory_stat.st_ino)]
    if timeout:
        cmd += ["--timeout", str(int(timeout))]
    try:
        r = (run or subprocess.run)(cmd, capture_output=True, text=True, timeout=(timeout + 60) if timeout else None)
    except subprocess.TimeoutExpired:
        return ("error", "timed out")
    msg = (r.stderr or r.stdout or "").strip()[-300:]
    if r.returncode == EXIT_OK:
        line = (r.stdout or "").strip().splitlines()[-1:] or [""]
        path, _, n = line[0].rpartition(" ")
        if path and n.isdigit():
            return ("ok", path, int(n))
        return ("error", f"unreadable output: {(r.stdout or '').strip()[:120]}")
    if r.returncode == EXIT_NOT_FOUND:
        return ("not-found", msg or "asset or resource of that size not found")
    if r.returncode == EXIT_NO_ACCESS:
        return ("no-access", msg or "no Photos access")
    if r.returncode == EXIT_USAGE:
        return ("refused", msg or "usage error")
    return ("error", msg or f"exit {r.returncode}")


def main(argv=None):
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    print("photos_lib.py is a library: use photos_verify.py, photos_import.py or media_catalog.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
