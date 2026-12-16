#!/usr/bin/env python3
"""SPLICE87 production storage roots: where productions live, and whether each place is usable right now.

Standard library only. Read-only except `perf`, which writes and removes a bounded hidden test folder inside the root
it is asked to measure (never run implicitly). See references/storage.md, "Production storage roots".

  production_roots.py list    [--json]                   every configured root: mounted? UUID? free space? writable?
  production_roots.py resolve NAME [--json]              where production NAME lives (refuses ambiguous duplicates)
  production_roots.py default [--json]                   the first available active root with enough free space
  production_roots.py watch   PATH [--json]              is the root holding PATH still usable (long jobs, between steps)
  production_roots.py perf    ROOT [--size-mib N] [--small-files N] [--json]   bounded write/read + small-file test

Configuration: FILM_EDITOR_HOME/storage-roots.json (or the file named by SPLICE87_STORAGE_ROOTS); an example with
placeholder paths is assets/templates/storage-roots.example.json. Roots in priority order, each:
  name          a short label
  path          absolute folder whose sub-folders are productions
  kind          internal | external
  volume_uuid   optional; the volume must carry this UUID (diskutil / findmnt), so a swapped drive is refused
  min_free_gib  optional floor (default 0); below it the root is not chosen by `default` and long jobs are warned
  role          active-productions | archive | scratch (job scratch for scratch.py; the first scratch root is used,
                and a scratch root that is unavailable refuses the job rather than falling back to the internal disk)
  allow_fallback  internal roots only: true lets `default` choose this root while an external active root is unusable
                  (otherwise production never falls back to the internal disk silently)
Without the file, the storage policy's `production_roots` are the roots (kind measured, role active-productions),
so existing setups behave exactly as before. Every active-productions root is also a storage-policy production root
(storage.load_policy merges them), so lifecycle, cleanup, relocation and preflight accept productions under any of
them.

A root on an external drive that is not mounted is never replaced by a folder of the same name on the internal disk:
the root is `unavailable`, startup refuses Premiere work in it, and `watch` fails so a render or export stops
between steps. A volume name with a twin mounted ("/Volumes/X" and "/Volumes/X 1", which macOS creates when a stale
folder sits on the mount path) is ambiguous: resolve refuses it unless the configured UUID settles it.

Exit codes: 0 ok, 2 refused or unavailable, 1 usage or configuration error.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from splice_home import data_home  # noqa: E402

GIB = 1024 ** 3
MIB = 1024 ** 2
KINDS = ("internal", "external")
ROLES = ("active-productions", "archive", "scratch")
CONFIG_FILE = "storage-roots.json"
PERF_FILE = "storage-roots-perf.json"
PERF_MAX_MIB = 4096
PERF_PREFIX = ".splice87-perf-"


class RootsError(ValueError):
    """The roots configuration is invalid (a usage error, exit 1)."""


class Unavailable(Exception):
    """A root, or a production in it, cannot be used now (exit 2)."""


# ---------------------------------------------------------------- configuration

def config_path():
    env = os.environ.get("SPLICE87_STORAGE_ROOTS")
    return Path(env).expanduser() if env else data_home() / CONFIG_FILE


def validate(doc):
    """A list of problems with a roots document (empty when valid)."""
    errs = []
    roots = doc.get("roots") if isinstance(doc, dict) else None
    if not isinstance(roots, list):
        return ["`roots` must be a list"]
    names = set()
    for i, r in enumerate(roots):
        where = f"roots[{i}]"
        if not isinstance(r, dict):
            errs.append(f"{where} must be an object")
            continue
        path = r.get("path")
        if not isinstance(path, str) or not os.path.isabs(os.path.expanduser(path)):
            errs.append(f"{where}.path must be an absolute path")
        if r.get("kind") not in KINDS:
            errs.append(f"{where}.kind must be one of {', '.join(KINDS)}")
        if r.get("role", "active-productions") not in ROLES:
            errs.append(f"{where}.role must be one of {', '.join(ROLES)}")
        mf = r.get("min_free_gib", 0)
        if not isinstance(mf, (int, float)) or isinstance(mf, bool) or mf < 0:
            errs.append(f"{where}.min_free_gib must be a number >= 0")
        if r.get("volume_uuid") is not None and not isinstance(r.get("volume_uuid"), str):
            errs.append(f"{where}.volume_uuid must be a string")
        if r.get("volume_uuid") and r.get("kind") == "internal":
            pass                                      # allowed: pins the internal volume too
        name = r.get("name") or (Path(path).name if isinstance(path, str) else None)
        if name in names:
            errs.append(f"{where}.name {name!r} is used twice")
        names.add(name)
    return errs


def normalise(r, source):
    path = os.path.abspath(os.path.expanduser(r["path"]))
    return {"name": r.get("name") or Path(path).name, "path": path, "kind": r["kind"],
            "volume_uuid": (r.get("volume_uuid") or "").lower() or None,
            "min_free_gib": float(r.get("min_free_gib", 0)), "role": r.get("role", "active-productions"),
            "allow_fallback": r.get("allow_fallback") is True, "source": source}


def configured(path=None):
    """The roots of the configuration file, in priority order ([] when there is no file). Invalid: RootsError."""
    f = Path(path) if path else config_path()
    if not f.is_file():
        return []
    try:
        doc = json.loads(f.read_text())
    except (OSError, ValueError) as e:
        raise RootsError(f"storage roots {f} is not readable JSON: {e}")
    errs = validate(doc)
    if errs:
        raise RootsError(f"storage roots {f}: " + "; ".join(errs))
    return [normalise(r, str(f)) for r in doc["roots"]]


def active_paths(path=None):
    """The configured active-productions root paths (what storage.load_policy adds to production_roots)."""
    return [r["path"] for r in configured(path) if r["role"] == "active-productions"]


def scratch_roots(path=None):
    """The configured scratch-role roots, in priority order (scratch.py uses the first)."""
    return [r for r in configured(path) if r["role"] == "scratch"]


def roots(pol=None, path=None, probe=None):
    """Configured roots, else the storage policy's production_roots (kind measured, role active-productions)."""
    rs = configured(path)
    if rs:
        return rs
    if pol is None:
        import storage as S
        pol = S.load_policy()
    probe = probe or Probe()
    out = []
    for p in pol.get("production_roots") or []:
        ap = os.path.abspath(os.path.expanduser(p))
        out.append({"name": Path(ap).name, "path": ap, "kind": "internal" if probe.is_internal(ap) else "external",
                    "volume_uuid": None, "min_free_gib": 0.0, "role": "active-productions", "source": "storage-policy"})
    return out


# ---------------------------------------------------------------- the machine (injectable for tests)

class Probe:
    """What the operating system says. Tests replace it; nothing here writes."""

    def identity(self, path, timeout=None):
        """{'mount_point', 'volume_uuid'} of the volume holding an existing path (vault.py's check)."""
        import vault as V
        where = self.mount_point(path) if sys.platform == "darwin" else path
        return V.volume_identity(where) if timeout is None else V.volume_identity(where, timeout=timeout)

    def is_internal(self, path):
        p = Path(path)
        while not p.exists() and p != p.parent:
            p = p.parent
        try:
            return os.stat(p).st_dev == os.stat(Path.home()).st_dev
        except OSError:
            return False

    def free_gib(self, path):
        st = os.statvfs(path)
        return st.f_bavail * st.f_frsize / GIB

    def writable(self, path):
        return os.access(path, os.W_OK | os.X_OK)

    def volume_info(self, path):
        """Read-only facts about the volume holding PATH from `diskutil info -plist` (macOS; bounded at 10 s):
        {'internal', 'removable', 'ejectable', 'volume_uuid', 'mount_point'}. {} elsewhere or when it cannot say."""
        if sys.platform != "darwin":
            return {}
        try:
            p = subprocess.run(["diskutil", "info", "-plist", str(path)], capture_output=True, timeout=10)
            if p.returncode:
                return {}
            d = plistlib.loads(p.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired, plistlib.InvalidFileException):
            return {}
        return {"internal": d.get("Internal"), "removable": bool(d.get("Removable") or d.get("RemovableMedia")),
                "ejectable": bool(d.get("Ejectable")), "volume_uuid": (d.get("VolumeUUID") or "").lower() or None,
                "mount_point": d.get("MountPoint")}

    def mount_point(self, path):
        """The mount point of the filesystem that really holds PATH. The path is resolved first (symlinks and
        `..` followed, as the kernel would), so an alias such as /Volumes/<internal disk> -> / answers /, not the
        alias; a path that does not exist yet resolves as far as it can and its nearest existing parent decides."""
        p = Path(path).resolve()
        while not os.path.ismount(p) and p != p.parent:
            p = p.parent
        return p

    def volumes(self):
        try:
            return sorted(os.listdir("/Volumes"))
        except OSError:
            return []


def volume_name(path):
    """('X', '/Volumes/X') for a path under /Volumes, else (None, None)."""
    parts = Path(os.path.abspath(path)).parts
    if len(parts) >= 3 and parts[1] == "Volumes":
        return parts[2], f"/Volumes/{parts[2]}"
    return None, None


def twins(path, probe):
    """Other mounted volumes that differ from this path's volume only by a ' N' suffix (Finder/diskarbitration
    duplicates such as '/Volumes/X 1')."""
    name, _ = volume_name(path)
    if not name:
        return []
    base = re.sub(r" \d+$", "", name)
    return [f"/Volumes/{v}" for v in probe.volumes() if v != name and re.fullmatch(re.escape(base) + r"( \d+)?", v)]


# ---------------------------------------------------------------- volume identity under load
# `diskutil info` can take tens of seconds to answer for a USB drive that is busy (a render reading it). A slow answer
# is not a missing drive: retry with backoff, then confirm the volume by its mount instead of refusing.
IDENTITY_TIMEOUTS_S = (15, 30)          # per attempt
IDENTITY_BACKOFF_S = 2.0                # sleep before attempt n+1: n x this
IDENTITY_CACHE = "volume-identity.json"   # in FILM_EDITOR_HOME/state: fingerprints of volumes whose UUID was read
_IDENTITY_MEMO = {}


def _identity_cache_path():
    return data_home() / "state" / IDENTITY_CACHE


def is_identity_timeout(exc):
    import vault as V
    return isinstance(exc, (subprocess.TimeoutExpired, V.IdentityTimeout))


def mount_fingerprint(path, probe=None):
    """statvfs and mount-point facts that identify one mounted volume without diskutil: the mount point that really
    holds PATH, its device number (new at every mount), its size, and the filesystem ID where Python exposes it."""
    probe = probe or Probe()
    mp = Path(probe.mount_point(path))
    st, sv = os.stat(mp), os.statvfs(mp)
    return {"mount_point": str(mp), "st_dev": st.st_dev, "total_bytes": sv.f_blocks * sv.f_frsize,
            "fsid": getattr(sv, "f_fsid", None), "is_mount": os.path.ismount(mp),
            "root_ino": st.st_ino, "root_birthtime": getattr(st, "st_birthtime", None)}   # differ between drives


def remember_identity(uuid, fingerprint):
    """After diskutil confirmed UUID: keep the mount's fingerprint (in memory, and best effort on disk)."""
    rec = dict(fingerprint, volume_uuid=uuid.lower(), verified_at=dt.datetime.now().astimezone().isoformat(timespec="seconds"))
    _IDENTITY_MEMO[uuid.lower()] = rec
    try:
        f = _identity_cache_path()
        data = json.loads(f.read_text()) if f.is_file() else {}
        data = data if isinstance(data, dict) else {}
        data[uuid.lower()] = rec
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=1))
        os.replace(tmp, f)
    except (OSError, ValueError):
        pass                                     # a read-only home only loses the cache across processes


def recall_identity(uuid):
    hit = _IDENTITY_MEMO.get(uuid.lower())
    if hit:
        return hit
    try:
        data = json.loads(_identity_cache_path().read_text())
        return data.get(uuid.lower()) if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _ask_identity(probe, path, timeout):
    import inspect
    try:
        takes_timeout = "timeout" in inspect.signature(probe.identity).parameters
    except (TypeError, ValueError):
        takes_timeout = False
    return probe.identity(path, timeout=timeout) if takes_timeout else probe.identity(path)


def verified_identity(path, want, probe=None, sleep=time.sleep, expected_mount=None):
    """(identity, note): the volume UUID of PATH, read with retries and backoff when diskutil times out. When every
    attempt times out, the volume is confirmed without diskutil: by the fingerprint recorded the last time its UUID
    was read (same mount point, same device number, same size), or, with no such record, by its mount alone (a real
    mount at the configured mount point, not the internal disk, no same-name twin). `note` says which. Any other
    failure, and a timeout that no fallback can settle, raises as before."""
    probe = probe or Probe()
    want = (want or "").lower()
    last = None
    for n, timeout in enumerate(IDENTITY_TIMEOUTS_S):
        try:
            ident = _ask_identity(probe, path, timeout)
        except Exception as e:                  # noqa: BLE001 - only a timeout is retried
            if not is_identity_timeout(e):
                raise
            last = e
            if n + 1 < len(IDENTITY_TIMEOUTS_S):
                sleep(IDENTITY_BACKOFF_S * (n + 1))
            continue
        if want and (ident.get("volume_uuid") or "").lower() == want:
            try:
                remember_identity(want, mount_fingerprint(path, probe))
            except OSError:
                pass
        return ident, None
    tries = len(IDENTITY_TIMEOUTS_S)
    try:
        fp = mount_fingerprint(path, probe)
    except OSError:
        raise last
    if not fp["is_mount"] or probe.is_internal(fp["mount_point"]) or twins(path, probe):
        raise last
    if expected_mount and os.path.abspath(expected_mount) != fp["mount_point"]:
        raise last
    seen = recall_identity(want) if want else None
    if seen:
        same = (seen.get("mount_point") == fp["mount_point"] and seen.get("st_dev") == fp["st_dev"]
                and seen.get("total_bytes") == fp["total_bytes"]
                and all(seen.get(k) is None or fp[k] is None or seen.get(k) == fp[k]
                        for k in ("fsid", "root_ino", "root_birthtime")))
        if not same:
            raise last                          # remounted or another drive since the UUID was read: need diskutil
        return ({"volume_uuid": want, "mount_point": fp["mount_point"], "fallback": "fingerprint"},
                f"diskutil timed out {tries} times (drive busy); identity confirmed by the mount fingerprint recorded "
                f"when UUID {want} was read at {seen.get('verified_at')}")
    # no verified fingerprint: the UUID is NOT confirmed (never invented); callers decide what an unverified mount may do
    return ({"volume_uuid": None, "mount_point": fp["mount_point"], "fallback": "mount-point"},
            f"diskutil timed out {tries} times (drive busy); UUID unverified — the volume at {fp['mount_point']} is a "
            "real mount (statvfs readable, not the internal disk, no same-name twin); its UUID is re-read when "
            "diskutil answers")


# ---------------------------------------------------------------- availability

def check(root, probe=None, *, require_writable=True):
    """Availability of one root: exists, mounted (external), UUID, writable, free space against its floor."""
    probe = probe or Probe()
    p = root["path"]
    st = dict(root, exists=os.path.isdir(p), mounted=None, uuid_ok=None, writable=None, free_gib=None,
              floor_ok=None, available=False, problems=[], warnings=[], mount_point=None, ambiguous=[])
    if root["kind"] == "external":
        name, mp = volume_name(p)
        st["mount_point"] = mp
        if mp and not os.path.ismount(mp):
            st["mounted"] = False
            st["problems"].append(f"the external volume {mp} is not mounted (drive disconnected?)"
                                  + (" — a folder of that name exists on the internal disk; never use it" if os.path.isdir(mp) else ""))
        elif st["exists"] and probe.is_internal(p):
            st["mounted"] = False
            st["problems"].append(f"{p} is on the internal volume although the root is external: the drive is not "
                                  "mounted and this is a stray folder; never write there")
        else:
            st["mounted"] = st["exists"] or bool(mp and os.path.ismount(mp))
        st["ambiguous"] = twins(p, probe)
        if st["ambiguous"]:
            msg = f"another volume with the same name is mounted ({', '.join(st['ambiguous'])})"
            (st["warnings"] if root.get("volume_uuid") else st["problems"]).append(
                msg + ("; the configured UUID decides which is the root" if root.get("volume_uuid")
                       else "; ambiguous without a volume_uuid: eject the duplicate or record the UUID"))
    if not st["exists"]:
        if root["kind"] == "external" and st["mounted"]:
            st["problems"].append(f"{p} does not exist on the mounted volume (never created by this tool)")
        elif not st["problems"]:
            st["problems"].append(f"{p} does not exist" + (" (the drive is not mounted?)" if root["kind"] == "external" else ""))
        return st
    if root.get("volume_uuid") and not st["problems"]:
        try:
            ident, note = verified_identity(p, root["volume_uuid"], probe, expected_mount=st["mount_point"])
            if note:
                st["warnings"].append(note)
                st["identity_fallback"] = ident.get("fallback")
            if ident.get("fallback") == "mount-point":
                st["uuid_ok"] = None
                if root.get("role") != "scratch":   # only disposable, self-deleting job scratch may use it unverified
                    st["problems"].append("cannot establish the volume UUID (diskutil timed out and no verified "
                                          "fingerprint is recorded); refusing until diskutil answers")
            else:
                st["uuid_ok"] = (ident.get("volume_uuid") or "").lower() == root["volume_uuid"]
            if st["uuid_ok"] is False:
                st["problems"].append(f"volume UUID {ident.get('volume_uuid')} is not the configured "
                                      f"{root['volume_uuid']} (another drive with the same name?)")
        except Exception as e:                      # noqa: BLE001 - no identity, no access
            st["uuid_ok"] = False
            st["problems"].append(f"cannot establish the volume UUID ({e}); refusing")
    st["writable"] = probe.writable(p)
    if require_writable and not st["writable"]:
        st["problems"].append(f"{p} is not writable")
    try:
        st["free_gib"] = round(probe.free_gib(p), 1)
        st["floor_ok"] = st["free_gib"] >= root["min_free_gib"]
        if not st["floor_ok"]:
            st["warnings"].append(f"{st['free_gib']:.1f} GiB free, below the floor of {root['min_free_gib']:g} GiB")
    except OSError as e:
        st["problems"].append(f"free space unreadable: {e}")
    st["available"] = not st["problems"]
    return st


def check_all(rs=None, probe=None):
    probe = probe or Probe()
    return [check(r, probe) for r in (rs if rs is not None else roots(probe=probe))]


def _key(p):
    return unicodedata.normalize("NFC", os.path.abspath(os.path.expanduser(str(p)))).casefold()


def root_of(path, rs=None):
    """The configured root holding a path (the longest matching root path; as given and resolved), or None."""
    rs = rs if rs is not None else roots()
    cands = {_key(path)}
    try:
        cands.add(_key(Path(path).expanduser().resolve()))
    except (OSError, RuntimeError):
        pass
    best = None
    for r in rs:
        rk = _key(r["path"])
        if any(c == rk or c.startswith(rk.rstrip("/") + "/") for c in cands):
            if best is None or len(r["path"]) > len(best["path"]):
                best = r
    return best


def resolve(name, rs=None, probe=None):
    """Where production NAME lives: {'path', 'root'}. Refuses (Unavailable) when it is found in more than one
    place, when its root is ambiguous, or when it is not found while a root that could hold it is unavailable."""
    probe = probe or Probe()
    sts = check_all(rs, probe)
    want = unicodedata.normalize("NFC", name).casefold()
    found, offline = [], []
    for st in sts:
        if st["role"] == "scratch":
            continue                                  # job scratch folders are never productions
        if not st["available"]:
            offline.append(st)
            continue
        for d in sorted(os.listdir(st["path"])):
            if d.startswith("."):
                continue
            base = re.sub(r" \d+$", "", unicodedata.normalize("NFC", d)).casefold()
            if (unicodedata.normalize("NFC", d).casefold() == want or base == want) and os.path.isdir(os.path.join(st["path"], d)):
                found.append({"path": os.path.join(st["path"], d), "root": st["name"],
                              "exact": unicodedata.normalize("NFC", d).casefold() == want})
    if len(found) > 1:
        raise Unavailable(f"{name!r} is ambiguous: " + ", ".join(f["path"] for f in found)
                          + " — duplicates (a copy, or a 'NAME 1' folder) must be resolved by the director first")
    if not found:
        why = ("; unavailable roots that might hold it: " + ", ".join(f"{o['name']} ({o['problems'][0]})" for o in offline)
               if offline else "")
        raise Unavailable(f"{name!r} was not found in any available production root{why}")
    hit = found[0]
    if not hit["exact"]:
        raise Unavailable(f"only {hit['path']} matches {name!r} (a numbered duplicate); refusing to guess")
    return {"path": hit["path"], "root": hit["root"]}


def default(rs=None, probe=None):
    """The first available active-productions root with free space at or above its floor; Unavailable if none."""
    sts = check_all(rs, probe)
    # external first: when an external active root is configured but unusable, an internal root is never chosen in
    # its place unless that internal root says `"allow_fallback": true` (a decision recorded in the configuration)
    external_down = [s for s in sts if s["role"] == "active-productions" and s["kind"] == "external"
                     and not (s["available"] and s["floor_ok"])]
    for st in sts:
        if st["role"] == "active-productions" and st["available"] and st["floor_ok"]:
            if st["kind"] == "internal" and external_down and not st.get("allow_fallback"):
                names = ", ".join(f"{s['name']} ({(s['problems'] or s['warnings'] or ['unusable'])[0]})" for s in external_down)
                raise Unavailable(f"the external production root is unusable: {names}. Production does not fall back to "
                                  f"the internal disk {st['name']!r}; reconnect the drive or set allow_fallback on that "
                                  "root to accept internal storage")
            return st
    reasons = "; ".join(f"{s['name']}: {(s['problems'] or s['warnings'] or ['archive role'])[0]}" for s in sts)
    raise Unavailable("no active production root is available with enough free space" + (f" ({reasons})" if reasons else ""))


def watch(path, rs=None, probe=None):
    """For long jobs between steps (and startup): is the root holding PATH still usable? {'ok', 'root', 'problems',
    'warnings'}; ok with root None when PATH is under no configured root (nothing to watch beyond the path itself)."""
    probe = probe or Probe()
    rs = rs if rs is not None else roots(probe=probe)
    r = root_of(path, rs)
    if r is None:
        exists = os.path.exists(os.path.expanduser(str(path)))
        return {"ok": exists, "root": None, "problems": [] if exists else [f"{path} does not exist"], "warnings": []}
    st = check(r, probe)
    problems = list(st["problems"])
    if st["available"] and not os.path.exists(os.path.expanduser(str(path))):
        problems.append(f"{path} does not exist")
    return {"ok": not problems, "root": st, "problems": problems, "warnings": st["warnings"]}


def guard(path, probe=None):
    """Problems that stop Premiere work on a production at PATH because its configured root is unusable (a drive
    disconnected, swapped or ambiguous). [] when fine or when PATH is under no configured root."""
    try:
        rs = configured()
    except RootsError as e:
        return [str(e)]
    if not rs:
        return []
    w = watch(path, rs, probe)
    return [] if w["root"] is None else w["problems"]


def volumes_dir():
    """The folder where macOS mounts volumes. SPLICE87_VOLUMES_DIR replaces it (tests build a fake one)."""
    return Path(os.environ.get("SPLICE87_VOLUMES_DIR") or "/Volumes")


def _volume_entry(path, vols):
    """VOLS/<name> when PATH lies lexically under VOLS, else None."""
    try:
        rel = Path(path).relative_to(vols)
    except ValueError:
        return None
    return vols / rel.parts[0] if rel.parts else None


def storage_pause_files(project):
    """Project and data-home markers for the same canonical project path."""
    root = Path(project).expanduser().resolve()
    key = hashlib.sha256(os.fsencode(root)).hexdigest()[:16]
    return root / ".film-editor" / "storage-pause.json", data_home() / "storage-pauses" / f"{key}.json"


def storage_pauses(project):
    markers = []
    for path in storage_pause_files(project):
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        markers.append(path)
    return markers



class MountedStorage:
    """Pin a production directory and the removable volumes a running operation reads or writes.

    At startup: every registered external root the operation touches must pass `check` (mounted, its registered
    UUID, not a stray folder). Every path is resolved first, then the real mount point holding it is classified by
    filesystem identity, not by its path: diskutil's Internal/Removable/Ejectable where available, else whether the
    mount sits under the volumes folder on another device than the home folder. A removable mount is pinned (it must
    stay a mount, with the same device and root inode) and its volume UUID is recorded. An entry under the volumes
    folder that is a symlink to the internal disk (macOS's "Macintosh HD" alias of /) is followed, never pinned as a
    drive; an entry that is a plain folder and not a mount is a stray folder left by a disconnected drive and refused.

    `check(level)` compares the pinned identities (stat only, cheap: called every second while a reply is awaited).
    With level "send" (before a connector request) it also re-reads the pinned volume UUIDs, at most every
    `uuid_every` seconds; with level "save" (before save_project) it always re-reads them. So a different drive
    mounted at the same path (an APFS volume root is always inode 2) is detected at the next request. Detection is
    not instantaneous: a change is seen at the next check, up to about a second while a reply is awaited, and a
    request already sent can still take effect. A detected loss is sticky: only a fresh invocation, which verifies
    everything again, can accept a remount.
    """

    UUID_EVERY = 5.0

    def __init__(self, project, paths=(), *, rs=None, probe=None, clock=time.monotonic, uuid_every=None):
        self.probe = probe or Probe()
        self.clock = clock
        self.uuid_every = self.UUID_EVERY if uuid_every is None else uuid_every
        self.failure = self.failed_path = None
        self.project = Path(project).expanduser().absolute()
        self.directories = {self.project: False}      # path -> must be a mount point
        self.uuids = {}                                # path to ask -> the UUID verified at startup
        rs = configured() if rs is None else rs
        vols = volumes_dir()
        try:
            vols_real = vols.resolve()
        except (OSError, RuntimeError):
            vols_real = vols
        checked = set()
        for raw in (project, *paths):
            path = Path(raw).expanduser().absolute()
            root = root_of(path, rs)
            if root and root["kind"] == "external" and root["path"] not in checked:
                state = check(root, self.probe, require_writable=False)
                if not state["available"]:
                    raise Unavailable("; ".join(state["problems"]))
                checked.add(root["path"])
                self.directories.setdefault(Path(root["path"]), False)
                mount = Path(self.probe.mount_point(root["path"]))
                if mount != Path(mount.anchor):
                    self.directories[mount] = True
                if root.get("volume_uuid"):
                    self.uuids[Path(root["path"])] = root["volume_uuid"]
            self._pin_volume_of(path, vols, vols_real)
        self.identities = {path: self._identity(path, mounted) for path, mounted in self.directories.items()}
        self.mount_uuids = {str(p): self.uuids.get(p) for p, mounted in self.directories.items() if mounted}
        for path, uuid in self.uuids.items():
            mount = str(self.probe.mount_point(path))
            if mount in self.mount_uuids:
                self.mount_uuids[mount] = uuid
        self.last_uuid = self.clock()

    def _pin_volume_of(self, path, vols, vols_real):
        entry = _volume_entry(path, vols)
        if entry is not None and not entry.is_symlink():
            if not os.path.lexists(entry):
                raise Unavailable(f"{entry}: the volume is not mounted (drive disconnected?)")
            if not os.path.ismount(entry):
                raise Unavailable(f"{entry} is a folder in {vols} but not a mount point: the drive it stood for is "
                                  "not mounted and this is a stray folder on the internal disk; never use it")
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError) as exc:
            raise Unavailable(f"{path}: {exc}") from exc
        mount = Path(self.probe.mount_point(resolved))
        if mount in self.directories or not self._removable(mount, vols_real):
            return
        self.directories[mount] = True
        try:
            uuid = (self.probe.identity(mount).get("volume_uuid") or "").lower() or None
        except Exception:                               # noqa: BLE001 - an unregistered volume without a UUID
            uuid = None
        if uuid:
            self.uuids.setdefault(mount, uuid)

    def _removable(self, mount, vols_real):
        """Is the volume mounted at MOUNT a drive that can go away? Decided by what the system says about it."""
        if mount == Path(mount.anchor):
            return False                                # the root filesystem
        info = self.probe.volume_info(mount)
        if info:
            if info.get("internal") and not info.get("removable") and not info.get("ejectable"):
                return False
            if info.get("internal") is False or info.get("removable") or info.get("ejectable"):
                return True
        under = mount != vols_real and mount.is_relative_to(vols_real)
        return under and not self.probe.is_internal(mount)

    @staticmethod
    def _identity(path, mounted):
        try:
            if mounted and not os.path.ismount(path):
                raise OSError("the external volume is not mounted here")
            info = path.stat()
            if not stat.S_ISDIR(info.st_mode):
                raise OSError("not a directory")
            return info.st_dev, info.st_ino
        except OSError as exc:
            raise Unavailable(f"{path}: {exc}") from exc

    def _verify_uuid(self, path, want):
        try:                                            # a busy drive: retried, then confirmed by its mount
            got = (verified_identity(path, want, self.probe)[0].get("volume_uuid") or "").lower()
        except Exception as exc:                        # noqa: BLE001 - no identity: the volume is not there
            raise Unavailable(f"{path}: cannot re-read the volume UUID ({exc})") from exc
        if got != want:
            raise Unavailable(f"{path}: the volume UUID is now {got or 'unknown'}, not {want} verified at start "
                              "(another drive at the same path?)")

    def check(self, level=None):
        """Raise Unavailable when a pinned directory or volume changed. level None: identities only; "send": also
        the volume UUIDs when `uuid_every` seconds have passed since the last read; "save": the UUIDs always."""
        if self.failure is None:
            path = None
            try:
                for path, mounted in self.directories.items():
                    if self._identity(path, mounted) != self.identities[path]:
                        raise Unavailable(f"{path}: filesystem or directory identity changed")
                path = None
                if self.uuids and level in ("send", "save"):
                    now = self.clock()
                    if level == "save" or now - self.last_uuid >= self.uuid_every:
                        for path, want in self.uuids.items():
                            self._verify_uuid(path, want)
                        path = None
                        self.last_uuid = now
            except Unavailable as exc:
                self.failure, self.failed_path = str(exc), path
        if self.failure is not None:
            raise Unavailable(self.failure)

    def project_intact(self):
        """After a stop: is the production directory itself still the one pinned at start (same device and inode,
        and not on the volume that failed)? Only then may a pause record be written into it."""
        failed = self.failed_path
        if failed is not None and (failed == self.project or failed in self.project.parents):
            return False
        try:
            return self._identity(self.project, False) == self.identities[self.project]
        except Unavailable:
            return False


# ---------------------------------------------------------------- performance (explicit only)

def perf_cache():
    return data_home() / PERF_FILE


def perf(target, size_mib=256, small_files=200, probe=None):
    """Bounded sequential write/read and small-file test in a hidden temporary folder inside the root, removed
    afterwards (also on failure). Results are cached in FILM_EDITOR_HOME/storage-roots-perf.json."""
    probe = probe or Probe()
    size_mib = int(size_mib)
    if not 1 <= size_mib <= PERF_MAX_MIB:
        raise RootsError(f"--size-mib must be 1..{PERF_MAX_MIB}")
    if not 0 <= int(small_files) <= 5000:
        raise RootsError("--small-files must be 0..5000")
    rs = roots(probe=probe)
    r = next((x for x in rs if x["name"] == target), None) or root_of(target, rs) or \
        {"name": Path(target).name, "path": os.path.abspath(target), "kind": "internal" if probe.is_internal(target) else "external",
         "volume_uuid": None, "min_free_gib": 0.0, "role": "active-productions", "source": "argument"}
    st = check(r, probe)
    if not st["available"]:
        raise Unavailable(f"{r['path']}: " + "; ".join(st["problems"]))
    need = size_mib / 1024 * 1.1 + 0.1
    if st["free_gib"] - need < max(r["min_free_gib"], 1.0):
        raise Unavailable(f"{r['path']}: {st['free_gib']:.1f} GiB free; a {size_mib} MiB test would go below the floor")
    work = Path(tempfile.mkdtemp(prefix=PERF_PREFIX, dir=r["path"]))
    res = {"root": r["name"], "path": r["path"], "size_mib": size_mib, "small_files": int(small_files),
           "at": dt.datetime.now(dt.timezone.utc).isoformat()}
    try:
        f = work / "seq.bin"
        block = os.urandom(MIB)
        t0 = time.perf_counter()
        with open(f, "wb") as out:
            for _ in range(size_mib):
                out.write(block)
            out.flush()
            os.fsync(out.fileno())
        res["write_mib_s"] = round(size_mib / max(time.perf_counter() - t0, 1e-6), 1)
        t0 = time.perf_counter()
        with open(f, "rb") as inp:
            try:
                import fcntl
                fcntl.fcntl(inp.fileno(), getattr(fcntl, "F_NOCACHE", 48), 1)   # macOS: read past the page cache
            except (ImportError, OSError, AttributeError):
                res["read_cached"] = True                                       # elsewhere the cache may serve it
            while inp.read(8 * MIB):
                pass
        res["read_mib_s"] = round(size_mib / max(time.perf_counter() - t0, 1e-6), 1)
        f.unlink()
        if small_files:
            small = work / "small"
            small.mkdir()
            payload = os.urandom(4096)
            t0 = time.perf_counter()
            for i in range(int(small_files)):
                with open(small / f"{i:05d}.bin", "wb") as out:
                    out.write(payload)
                    out.flush()
                    os.fsync(out.fileno())
            res["small_files_per_s"] = round(int(small_files) / max(time.perf_counter() - t0, 1e-6), 1)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    res["cleaned"] = not work.exists()
    try:
        cache = json.loads(perf_cache().read_text()) if perf_cache().is_file() else {}
    except (OSError, ValueError):
        cache = {}
    cache[r["path"]] = res
    try:
        perf_cache().parent.mkdir(parents=True, exist_ok=True)
        perf_cache().write_text(json.dumps(cache, indent=1))
    except OSError:
        pass
    return res


def cached_perf(path):
    try:
        return json.loads(perf_cache().read_text()).get(os.path.abspath(path))
    except (OSError, ValueError, AttributeError):
        return None


# ---------------------------------------------------------------- CLI

def _row(st):
    state = "available" if st["available"] else "UNAVAILABLE"
    free = f"{st['free_gib']:.1f} GiB free" if st.get("free_gib") is not None else "free unknown"
    floor = f" (floor {st['min_free_gib']:g})" if st["min_free_gib"] else ""
    uuid = "" if not st.get("volume_uuid") else (" · UUID ok" if st.get("uuid_ok") else " · UUID not verified")
    pf = cached_perf(st["path"])
    perf_s = f" · perf {pf['write_mib_s']:.0f}/{pf['read_mib_s']:.0f} MiB/s w/r ({pf['at'][:10]})" if pf else ""
    return f"{st['name']:<18} {st['role']:<19} {st['kind']:<8} {state:<11} {free}{floor}{uuid}{perf_s} — {st['path']}"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("list")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("resolve")
    s.add_argument("name")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("default")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("watch")
    s.add_argument("path")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("perf")
    s.add_argument("root", help="a root name or path")
    s.add_argument("--size-mib", type=int, default=256)
    s.add_argument("--small-files", type=int, default=200)
    s.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "list":
            sts = check_all()
            if a.json:
                print(json.dumps(sts, indent=1))
            else:
                if not sts:
                    print("no production roots configured (storage-roots.json) or in the storage policy")
                for st in sts:
                    print(_row(st))
                    for p in st["problems"]:
                        print(f"  PROBLEM: {p}")
                    for w in st["warnings"]:
                        print(f"  WARN: {w}")
            return 0 if all(s["available"] for s in sts) else 2
        if a.cmd == "resolve":
            r = resolve(a.name)
            print(json.dumps(r) if a.json else r["path"])
            return 0
        if a.cmd == "default":
            st = default()
            print(json.dumps(st, indent=1) if a.json else st["path"])
            return 0
        if a.cmd == "watch":
            w = watch(a.path)
            if a.json:
                print(json.dumps(w, indent=1))
            else:
                for p in w["problems"]:
                    print(f"STOP: {p}")
                for x in w["warnings"]:
                    print(f"WARN: {x}")
                print("watch       : " + ("ok" if w["ok"] else "STOP — the production's storage is not usable; "
                                          "pause the job, reconnect the drive, then resume"))
            return 0 if w["ok"] else 2
        if a.cmd == "perf":
            r = perf(a.root, a.size_mib, a.small_files)
            print(json.dumps(r, indent=1) if a.json else
                  f"{r['path']}: write {r['write_mib_s']} MiB/s, read {r['read_mib_s']} MiB/s"
                  + (" (may be cached)" if r.get("read_cached") else "")
                  + (f", {r['small_files_per_s']} small files/s" if "small_files_per_s" in r else "")
                  + f"; test folder removed: {r['cleaned']}")
            return 0
    except RootsError as e:
        print(f"production_roots: {e}", file=sys.stderr)
        return 1
    except Unavailable as e:
        print(f"REFUSED: {e}")
        return 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
