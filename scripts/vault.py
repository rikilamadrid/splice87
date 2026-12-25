#!/usr/bin/env python3
"""Copy-first offline Film Vault storage. Originals are never overwritten or silently removed.

Commands: register VAULT; status; archive SOURCE --destination RELATIVE;
verify RELATIVE; restore RELATIVE --destination PATH; dependencies SOURCE --output JSON;
relink PRPROJ_COPY --from OLD_ROOT --to NEW_ROOT --output NEW_PRPROJ (offline path rewrite of a copy);
relink-mount --from OLD_MOUNT --to NEW_MOUNT [--apply] (after renaming the vault volume: config, policy, vault
manifests and lifecycle records, production symlinks; dry run by default, logged to vault-relink-mount.jsonl);
reclaim-plan SOURCE --archive RELATIVE --output PLAN.json (read-only proposal);
reclaim-apply PLAN.json --confirm TOKEN [--permanent] (re-verified, journalled, Trash by default);
ops [--all] (unfinished operations from the journal).
Use --config FILE after the command (default FILM_EDITOR_HOME/vault.json).
A mounted volume UUID and vault marker must match before every vault operation; a disconnected
or swapped drive fails closed and no substitute directory is ever created at its mount point.
Archives are versioned by the destination name chosen by the caller; conflicting
content is refused rather than replaced. Premiere dependency scans are read-only.
"""
import argparse
import contextlib
import datetime as dt
import errno
import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import plistlib
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import unicodedata
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
sys.path.insert(0, str(Path(__file__).resolve().parent))
from splice_home import data_home  # noqa: E402
import exclusive_publish  # noqa: E402

SCHEMA = 1
MARKER = '.film-editor-vault.json'
JOURNAL = 'vault-operations.jsonl'
STAGING = '.vault-staging'
PATH_TAGS = {'filepath', 'actualmediafilepath', 'relativepath', 'proxyfilepath', 'pathurl', 'mediafilepath'}
APFS_CAVEAT = ('Logical bytes are exact for the listed files. Physical recovery on APFS is not guaranteed: clones, '
               'shared extents, hard links, compression and snapshots can keep blocks allocated. Items moved to the '
               'Trash free no space until the Trash is emptied. Measure free space after removal.')


class VaultError(ValueError):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


HASH_CHUNK = 4 * 1024 * 1024
F_NOCACHE = 48                                  # macOS fcntl: read around the unified buffer cache


def sha256(path):
    """Streaming SHA-256 in bounded memory (one 4 MiB buffer). On macOS the read bypasses the buffer cache
    (F_NOCACHE), so verifying hundreds of gigabytes does not evict the working set of other jobs."""
    h = hashlib.sha256()
    buf = bytearray(HASH_CHUNK)
    view = memoryview(buf)
    with Path(path).open('rb', buffering=0) as f:
        if sys.platform == 'darwin':
            with contextlib.suppress(OSError):
                import fcntl
                fcntl.fcntl(f.fileno(), F_NOCACHE, 1)
        while True:
            n = f.readinto(buf)
            if not n:
                break
            h.update(view[:n])
    return h.hexdigest()


# Filesystems whose status-change time moves by itself on every write. exFAT and FAT have none (macOS shows the
# modification time instead, which any copy tool can set back), and a network share answers for a server.
CHANGE_TIME_FILESYSTEMS = {'apfs', 'hfs', 'ext2', 'ext3', 'ext4', 'xfs', 'btrfs', 'zfs', 'f2fs', 'tmpfs', 'overlay'}
_filesystems = {}


def filesystem_type(path):
    """Filesystem type of the mount that holds PATH ('apfs', 'exfat'...), or None when it cannot be told."""
    mount = Path(path).resolve()
    device = mount.stat().st_dev
    if device not in _filesystems:
        while not os.path.ismount(mount):
            mount = mount.parent
        try:
            listing = subprocess.run(['mount'], capture_output=True, text=True, timeout=30).stdout
        except (OSError, subprocess.SubprocessError):
            listing = ''
        kinds = [m[1] for line in listing.splitlines()
                 if (m := re.search(rf' on {re.escape(str(mount))} (?:type (?=\S+ \()|\()(\w+)', line))]
        if not kinds:
            return None                          # not remembered: the next file asks again
        _filesystems[device] = kinds[-1].lower()
    return _filesystems[device]


class HashJournal:
    """A resumable record of digests computed by one long verification (JSON lines, appended and fsynced).

    A digest is reused only for the same file (device and inode) whose size, modification and status-change times
    are unchanged and which was hashed within `max_age_s`; anything else is hashed again. The status-change time
    (st_ctime_ns) moves on every write, truncation, rename or attribute change, so a changed file is never trusted.
    Where the filesystem keeps no such time (exFAT: CHANGE_TIME_FILESYSTEMS), nothing is reused: every file is read.
    `reused` and `hashed` count what happened, for the evidence record."""

    def __init__(self, path, max_age_s=24 * 3600, now=None):
        self.path = Path(path).expanduser()
        self.max_age_s = max_age_s
        self._now = now or (lambda: dt.datetime.now(dt.timezone.utc).timestamp())
        self.reused = self.hashed = 0
        self.entries = {}
        if self.path.is_file():
            with self.path.open(encoding='utf-8') as f:
                for line in f:
                    try:
                        e = json.loads(line)
                        self.entries[e['path']] = e
                    except (ValueError, KeyError, TypeError):
                        continue                 # a torn last line after an interruption: ignored
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def fingerprint(st):
        return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]

    def __call__(self, path):
        p = str(Path(path).resolve())
        st = os.stat(p)
        e = self.entries.get(p)
        if (e and e.get('fp') == self.fingerprint(st) and isinstance(e.get('sha256'), str)
                and 0 <= self._now() - e.get('at', 0) <= self.max_age_s
                and filesystem_type(p) in CHANGE_TIME_FILESYSTEMS):
            self.reused += 1
            return e['sha256']
        digest = sha256(p)
        after = os.stat(p)
        if self.fingerprint(after) != self.fingerprint(st):
            raise VaultError(f'{p} changed while it was being hashed')
        e = {'path': p, 'fp': self.fingerprint(st), 'sha256': digest, 'at': self._now()}
        with self.path.open('a', encoding='utf-8') as f:
            f.write(json.dumps(e) + '\n')
            f.flush()
            os.fsync(f.fileno())
        self.entries[p] = e
        self.hashed += 1
        return digest

    @classmethod
    def for_archive(cls, relative, max_age_s=24 * 3600):
        """The one journal every step of an archive's closeout shares (archive, lifecycle, reclaim), so a file whose
        bytes were read and matched today is not read again by the next step while it has not changed."""
        name = hashlib.sha256(unicodedata.normalize('NFC', str(relative)).encode()).hexdigest()[:16]
        return cls(data_home() / 'state' / 'hash-journals' / f'{name}.jsonl', max_age_s=max_age_s)

    def report(self):
        return {'journal': str(self.path), 'reused': self.reused, 'hashed': self.hashed, 'max_age_s': self.max_age_s}


class IdentityTimeout(VaultError):
    """diskutil or findmnt did not answer in time (a busy USB drive can keep diskutil waiting): retry, do not
    conclude the drive is gone."""


def volume_identity(path, timeout=30):
    """Inspect a real OS mount. Unknown UUIDs are blocked, never approximated by disk names."""
    path = Path(path).resolve(strict=True)
    try:
        if sys.platform == 'darwin':
            p = subprocess.run(['diskutil', 'info', '-plist', str(path)], capture_output=True, timeout=timeout)
            if p.returncode:
                raise VaultError('diskutil could not inspect the volume')
            data = plistlib.loads(p.stdout)
            mount, ident = data.get('MountPoint'), data.get('VolumeUUID')
        elif sys.platform.startswith('linux'):
            p = subprocess.run(['findmnt', '--json', '--target', str(path), '--output', 'TARGET,UUID'],
                               capture_output=True, text=True, timeout=timeout)
            if p.returncode:
                raise VaultError('findmnt could not inspect the volume')
            data = json.loads(p.stdout)['filesystems'][0]
            mount, ident = data.get('target'), data.get('uuid')
        else:
            raise VaultError('volume identity inspection supports macOS and Linux only')
        if not mount or not ident:
            raise VaultError('volume UUID or mount point unavailable; refusing vault access')
        mounted = Path(mount).resolve(strict=True)
        if not os.path.ismount(mounted) or not path.is_relative_to(mounted):
            raise VaultError('volume is not mounted at its reported mount point')
        return {'mount_point': str(mounted), 'volume_uuid': str(ident).lower()}
    except subprocess.TimeoutExpired as e:
        raise IdentityTimeout(f'cannot establish volume identity: {e}') from e
    except (OSError, KeyError, IndexError, ValueError) as e:
        if isinstance(e, VaultError):
            raise
        raise VaultError(f'cannot establish volume identity: {e}') from e


_LOCATE_CACHE = {}
LOCATE_TTL = 5.0


def locate_volume(volume_uuid):
    """Cached for a few seconds per process: `diskutil` is slow and one command asks several times."""
    import time
    key = str(volume_uuid or '').lower()
    hit = _LOCATE_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < LOCATE_TTL:
        return hit[1]
    where = _locate_volume(volume_uuid)
    _LOCATE_CACHE[key] = (time.monotonic(), where)
    return where


def _locate_volume(volume_uuid):
    """The current mount point of a volume UUID, or None when it is not mounted. A renamed volume keeps its UUID,
    so this finds it under its new name (macOS: diskutil info -plist UUID; Linux: findmnt)."""
    if not volume_uuid:
        return None
    try:
        if sys.platform == 'darwin':
            p = subprocess.run(['diskutil', 'info', '-plist', str(volume_uuid)], capture_output=True, timeout=30)
            if p.returncode:
                return None
            data = plistlib.loads(p.stdout)
            if str(data.get('VolumeUUID', '')).lower() != str(volume_uuid).lower():
                return None
            return data.get('MountPoint') or None
        if sys.platform.startswith('linux'):
            p = subprocess.run(['findmnt', '--json', '--output', 'TARGET,UUID'], capture_output=True, text=True, timeout=30)
            if p.returncode:
                return None
            stack = list(json.loads(p.stdout).get('filesystems', []))
            while stack:
                fs = stack.pop()
                if str(fs.get('uuid') or '').lower() == str(volume_uuid).lower():
                    return fs.get('target')
                stack.extend(fs.get('children', []))
    except (OSError, ValueError, plistlib.InvalidFileException, subprocess.TimeoutExpired):
        return None
    return None


def safe_relative(value):
    s = str(value)
    p = PurePosixPath(s)
    if (not s or s in ('.', '..') or p.is_absolute() or '..' in p.parts or '\\' in s
            or re.match(r'^[A-Za-z]:', s) or any(ord(c) < 32 for c in s)):
        raise VaultError(f'expected a safe relative path: {s!r}')
    return p


def safe_under(root, relative):
    p = root / safe_relative(relative)
    if not p.resolve().is_relative_to(root):
        raise VaultError(f'path escapes root: {relative}')
    cursor = p
    while cursor != root:
        if cursor.is_symlink():
            raise VaultError(f'symlink path is not accepted: {cursor}')
        cursor = cursor.parent
    return p


def write_json(path, doc, exclusive=False):
    path = Path(path)
    if path.is_symlink():
        raise VaultError('refusing a symlink JSON destination')
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.vault-json-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as out:
            json.dump(doc, out, indent=2, ensure_ascii=False)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
        if exclusive:
            exclusive_publish.publish(tmp, path)   # never replaces; also on exFAT, never a partial file
        else:
            os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_json(path):
    if Path(path).is_symlink():
        raise VaultError('refusing a symlink JSON source')
    return json.loads(Path(path).read_text())


def home_dir():
    return data_home()


class Journal:
    """Append-only JSON-lines record of vault operations; survives crashes and harness restarts."""

    def __init__(self, path=None):
        self.path = Path(path) if path else home_dir() / JOURNAL

    def append(self, record):
        import fcntl
        if self.path.is_symlink():
            raise VaultError('refusing a symlink operations journal')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = (json.dumps(record, ensure_ascii=False, sort_keys=True) + '\n').encode()
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            os.write(fd, line)
            os.fsync(fd)
        finally:
            os.close(fd)

    def records(self):
        if not self.path.is_file():
            return []
        out = []
        for line in self.path.read_text(errors='replace').splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue  # a torn final line from a crash is ignored, never repaired in place
            if isinstance(item, dict) and item.get('op_id'):
                out.append(item)
        return out

    @contextlib.contextmanager
    def operation(self, name, args, resume=None):
        op = {'op_id': str(uuid.uuid4()), 'operation': name}
        self.append(dict(op, event='started', at=now(), pid=os.getpid(), host=socket.gethostname(),
                         args=args, resume=resume))
        context = {'op_id': op['op_id'], 'result': None,
                   'action': lambda **fields: self.append(dict(op, event='action', at=now(), **fields))}
        try:
            yield context
        except BaseException as e:
            kind = 'interrupted' if isinstance(e, KeyboardInterrupt) else 'failed'
            self.append(dict(op, event=kind, at=now(), error=f'{type(e).__name__}: {e}'))
            raise
        if context.get('failed'):
            self.append(dict(op, event='failed', at=now(), error=str(context['failed']), result=context['result']))
        else:
            self.append(dict(op, event='finished', at=now(), result=context['result']))

    def unfinished(self, include_all=False):
        ops = {}
        for r in self.records():
            item = ops.setdefault(r['op_id'], {'op_id': r['op_id'], 'operation': r.get('operation'), 'actions': 0})
            if r.get('event') == 'started':
                item.update({k: r.get(k) for k in ('args', 'resume', 'pid', 'host')}, started_at=r.get('at'), state='started')
            elif r.get('event') == 'action':
                item['actions'] += 1
            else:
                item.update(state=r.get('event'), ended_at=r.get('at'), error=r.get('error'))
        latest = {}
        for item in ops.values():
            if 'started_at' not in item:
                continue
            key = (item['operation'], json.dumps(item.get('args'), sort_keys=True))
            if key not in latest or item['started_at'] >= latest[key]['started_at']:
                latest[key] = item
        out = []
        for item in (ops.values() if include_all else latest.values()):
            if 'started_at' not in item or (item['state'] == 'finished' and not include_all):
                continue
            if item['state'] == 'started':
                alive = item.get('host') == socket.gethostname() and pid_alive(item.get('pid'))
                item['state'] = 'running' if alive else 'interrupted'
            out.append(item)
        return sorted(out, key=lambda i: i['started_at'])


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except (OSError, TypeError, ValueError):
        return False


def walk_error(error):
    raise VaultError(f'unreadable directory during traversal: {error}')


HARNESS_SKILL_LINK = re.compile(r'\.(claude|agents|codex)/skills/[^/]+')


def inventory(source, exclude=(), hasher=None):
    source = Path(source).expanduser()
    if source.is_symlink():
        raise VaultError('source symlinks are not accepted')
    source = source.resolve(strict=True)
    if not source.is_file() and not source.is_dir():
        raise VaultError('source must be a regular file or directory')
    base = source if source.is_dir() else source.parent
    exclusions = {str(safe_relative(e)) for e in exclude}
    paths, directories, links, skipped = [], [], [], []
    if source.is_file():
        paths = [source]
    else:
        for folder, dirs, files in os.walk(source, followlinks=False, onerror=walk_error):
            for name in list(dirs) + list(files):
                p = Path(folder) / name
                rel = str(p.relative_to(base))
                if rel in exclusions:
                    skipped.append({'path': rel, 'reason': 'explicit exclusion',
                                    'type': 'symlink' if p.is_symlink() else 'directory' if p.is_dir() else 'file',
                                    'target': os.readlink(p) if p.is_symlink() else None})
                    if name in dirs:
                        dirs.remove(name)
                    if name in files:
                        files.remove(name)
                    continue
                if p.is_symlink():
                    target = os.readlink(p)
                    if HARNESS_SKILL_LINK.fullmatch(rel) and Path(target).is_absolute():
                        # a pointer to the installed skill, not production material (it may already dangle)
                        skipped.append({'path': rel, 'reason': 'installed skill link', 'type': 'symlink', 'target': target})
                        (dirs if name in dirs else files).remove(name)
                        continue
                    try:
                        resolved_target = p.resolve(strict=True)
                    except (OSError, RuntimeError) as e:
                        raise VaultError(f'dangling or cyclic source symlink: {rel}') from e
                    if resolved_target.is_dir() and (p.parent == resolved_target or p.parent.is_relative_to(resolved_target)):
                        raise VaultError(f'cyclic directory source symlink: {rel}')
                    if Path(target).is_absolute() or not resolved_target.is_relative_to(base):
                        raise VaultError(f'external source symlink requires explicit --exclude: {rel}')
                    links.append({'path': rel, 'target': target})
                    if name in dirs:
                        dirs.remove(name)
                    if name in files:
                        files.remove(name)
                    continue
                if not p.is_dir() and not p.is_file():
                    raise VaultError(f'source contains non-regular file: {rel}')
            directories.extend(str((Path(folder) / d).relative_to(base)) for d in dirs)
            paths.extend(Path(folder) / f for f in files)
        unmatched = exclusions - {e['path'] for e in skipped}
        if unmatched:
            raise VaultError(f'explicit exclusion not found: {sorted(unmatched)}')
    # Retained links must remain valid after explicit exclusions are applied. Check
    # both the literal link path (including intermediate link names) and final target.
    for link in links:
        literal = Path(os.path.normpath(str(base / link['path'] / '..' / link['target'])))
        resolved = (base / link['path']).resolve(strict=True)
        for target in (literal, resolved):
            if not target.is_relative_to(base):
                raise VaultError(f'link target escapes source: {link["path"]}')
            relative = str(target.relative_to(base))
            if any(relative == ex or relative.startswith(ex + '/') for ex in exclusions):
                raise VaultError(f'retained symlink has an excluded target: {link["path"]}')
    entries = []
    for path in sorted(paths):
        before = path.stat()
        checksum = (hasher or sha256)(path)
        after = path.stat()
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise VaultError(f'source changed while hashing: {path}')
        entries.append({'path': str(path.relative_to(base)), 'size': before.st_size,
                        'sha256': checksum, 'mtime_ns': before.st_mtime_ns,
                        'mode': stat.S_IMODE(before.st_mode)})
    return source, base, entries, sorted(directories), links, skipped


def validate_manifest(doc):
    if doc.get('schema_version') != SCHEMA or not isinstance(doc.get('entries'), list):
        raise VaultError('unsupported or invalid archive manifest')
    names = set()
    for e in doc['entries']:
        name = str(safe_relative(e['path']))
        if name in names or not re.fullmatch(r'[a-f0-9]{64}', e.get('sha256', '')) or not isinstance(e.get('size'), int) or e['size'] < 0:
            raise VaultError('invalid or duplicate archive entry')
        names.add(name)
    for link in doc.get('symlinks', []):
        name = str(safe_relative(link['path']))
        if name in names or Path(link['target']).is_absolute():
            raise VaultError('invalid or overlapping symlink entry')
        names.add(name)
    for d in doc.get('directories', []):
        safe_relative(d)
    if doc.get('file_count') != len(doc['entries']) or doc.get('total_bytes') != sum(e['size'] for e in doc['entries']):
        raise VaultError('archive manifest totals do not match entries')


PRODUCTS_SIDECAR = '.provenance'
PRODUCTS_KIND = 'splice87/final-products-archive'
PRODUCTS_STAGING = '.staging'
PRODUCTS_RECORD = 'lifecycle.json'      # the lifecycle record kept in the sidecar (not a product)


def copy_verified(original, target, e, stage, check=None):
    """Copy-first publication of one file: stream into a temporary file in `stage` (same volume as the target)
    while hashing, fsync, hash the written bytes again, then publish exclusively with exclusive_publish (never replaces
    anything). e carries path, size, sha256 and optionally mode and mtime_ns."""
    check = check or (lambda: None)
    target.parent.mkdir(parents=True, exist_ok=True)
    Path(stage).mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.vault-copy-', dir=stage)
    try:
        h = hashlib.sha256()
        with os.fdopen(fd, 'wb') as out, Path(original).open('rb') as inp:
            for data in iter(lambda: inp.read(1024 * 1024), b''):
                h.update(data)
                out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if h.hexdigest() != e['sha256'] or Path(temporary).stat().st_size != e['size']:
            raise VaultError(f'source changed during copy: {e["path"]}')
        if sha256(temporary) != e['sha256']:
            raise VaultError(f'copied bytes failed verification: {e["path"]}')
        check()
        os.chmod(temporary, e.get('mode', 0o644) & 0o777)
        exclusive_publish.publish(temporary, target)  # exclusive publication (also on exFAT), never replaces
        os.utime(target, ns=(e.get('mtime_ns', 0), e.get('mtime_ns', 0)))
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _products_entries(doc):
    if doc.get('kind') != PRODUCTS_KIND or doc.get('schema_version') != SCHEMA or not isinstance(doc.get('entries'), list):
        raise VaultError('not a final-products archive manifest')
    seen = set()
    for e in doc['entries']:
        name = str(safe_relative(e['path']))
        key = unicodedata.normalize('NFC', name).casefold()
        if key in seen or not re.fullmatch(r'[a-f0-9]{64}', e.get('sha256', '')) or not isinstance(e.get('size'), int):
            raise VaultError('invalid or duplicate final-products entry')
        if name in (f'{PRODUCTS_SIDECAR}/manifest.json', f'{PRODUCTS_SIDECAR}/{PRODUCTS_RECORD}'):
            raise VaultError('an entry uses the reserved manifest path')
        seen.add(key)
    if doc.get('file_count') != len(doc['entries']) or doc.get('total_bytes') != sum(e['size'] for e in doc['entries']):
        raise VaultError('final-products manifest totals do not match entries')
    return doc['entries']


def write_products(folder, files, doc, check=None):
    """Create or resume a final-products film folder: every file of `files` (path in the folder, source, size,
    sha256) copied first and checksum-verified, then the manifest in <folder>/.provenance/manifest.json marked
    verified. A folder holding anything else, or a manifest for different content, is refused."""
    check = check or (lambda: None)
    folder = Path(folder)
    if folder.is_symlink():
        raise VaultError('the final-products destination must not be a symlink')
    _products_entries(doc)
    by_path = {f['path']: f for f in files}
    if [(e['path'], e['size'], e['sha256']) for e in doc['entries']] != \
            [(f['path'], f['size'], f['sha256']) for f in files]:
        raise VaultError('manifest entries and files to copy disagree')
    manifest = folder / PRODUCTS_SIDECAR / 'manifest.json'
    if manifest.exists() or manifest.is_symlink():
        old = read_json(manifest)
        _products_entries(old)
        if [(e['path'], e['size'], e['sha256']) for e in old['entries']] != \
                [(e['path'], e['size'], e['sha256']) for e in doc['entries']]:
            raise VaultError('the destination holds a different final-products archive; choose a new name')
        doc = old
    elif folder.exists() and any(folder.iterdir()):
        raise VaultError(f'{folder} is not empty and holds no final-products manifest; refusing unrelated data')
    needed = 0
    for e in doc['entries']:
        target = safe_under(folder, e['path']) if folder.exists() else folder / safe_relative(e['path'])
        if target.exists() or target.is_symlink():
            if not target.is_file() or target.is_symlink() or target.stat().st_size != e['size'] \
                    or sha256(target) != e['sha256']:
                raise VaultError(f'destination conflict; refusing overwrite: {e["path"]}')
        else:
            needed += e['size']
    parent = folder
    while not parent.exists():
        parent = parent.parent
    if needed + 64 * 1024 ** 2 > shutil.disk_usage(parent).free:
        raise VaultError('insufficient destination space, including safety reserve')
    check()
    folder.mkdir(parents=True, exist_ok=True)
    if not manifest.exists():
        write_json(manifest, dict(doc, status='copying'), exclusive=True)
    stage = folder / PRODUCTS_SIDECAR / PRODUCTS_STAGING
    for e in doc['entries']:
        check()
        target = safe_under(folder, e['path'])
        if target.exists():
            continue
        copy_verified(Path(by_path[e['path']]['source']), target, dict(e, mode=by_path[e['path']].get('mode', 0o644),
                                                                       mtime_ns=by_path[e['path']].get('mtime_ns', 0)),
                      stage, check=check)
    with contextlib.suppress(OSError):
        stage.rmdir()
    result = verify_products(folder, check=check, pending=True)
    doc = dict(doc, status='verified', verified_at=now())
    check()
    write_json(manifest, doc)
    return {'status': 'archived', 'folder': str(folder), 'manifest': str(manifest), **result, 'originals_retained': True}


def verify_products(folder, check=None, pending=False):
    """Re-hash every file of a final-products folder against its manifest; the folder must hold exactly the
    manifest's files (no symlinks, nothing unrecorded)."""
    check = check or (lambda: None)
    folder = Path(folder)
    manifest = folder / PRODUCTS_SIDECAR / 'manifest.json'
    if not manifest.is_file() or manifest.is_symlink():
        raise VaultError(f'no final-products manifest in {folder}')
    doc = read_json(manifest)
    entries = _products_entries(doc)
    if not pending and doc.get('status') != 'verified':
        raise VaultError('the final-products archive is not marked verified')
    expected = {e['path'] for e in entries} | {f'{PRODUCTS_SIDECAR}/manifest.json'}
    record = folder / PRODUCTS_SIDECAR / PRODUCTS_RECORD
    if record.is_file() and not record.is_symlink():
        expected.add(f'{PRODUCTS_SIDECAR}/{PRODUCTS_RECORD}')
    actual = set()
    for d, dirs, names in os.walk(folder, followlinks=False, onerror=walk_error):
        for n in dirs + names:
            if (Path(d) / n).is_symlink():
                raise VaultError(f'unexpected symlink in the final-products archive: {n}')
        actual.update(str((Path(d) / n).relative_to(folder)) for n in names)
    if actual != expected:
        extra, missing = sorted(actual - expected), sorted(expected - actual)
        raise VaultError(f'final-products layout differs from its manifest (unexpected {extra[:3]}, missing {missing[:3]})')
    for e in entries:
        check()
        p = safe_under(folder, e['path'])
        if p.stat().st_size != e['size'] or sha256(p) != e['sha256']:
            raise VaultError(f'final-products integrity failed: {e["path"]}')
    return {'status': 'verified', 'file_count': doc['file_count'], 'total_bytes': doc['total_bytes'],
            'manifest_sha256': sha256(manifest)}


class Vault:
    def __init__(self, config, inspector=None, locator=None):
        self.config_path = Path(config).expanduser()
        self.inspector = inspector or volume_identity
        # with an injected inspector (tests), never ask the real system where a UUID is mounted
        self.locator = locator or (locate_volume if inspector is None else (lambda uuid: None))
        self.moved = None
        self._active_identity = None
        self.journal = Journal(self.config_path.parent / JOURNAL)

    def register(self, root):
        root = Path(root).expanduser()
        if not root.is_dir() or root.is_symlink():
            raise VaultError('vault directory must already exist on a mounted volume; no mount path is created')
        root = root.resolve(strict=True)
        ident = self.inspector(root)
        self._validate_identity(root, ident)
        marker = safe_under(root, MARKER)
        if marker.exists():
            sentinel = read_json(marker)
            if sentinel.get('volume_uuid') != ident['volume_uuid'] or not sentinel.get('vault_id'):
                raise VaultError('existing vault marker does not match this volume')
        else:
            sentinel = {'schema_version': SCHEMA, 'vault_id': str(uuid.uuid4()),
                        'volume_uuid': ident['volume_uuid'], 'created_at': now()}
        config = {'schema_version': SCHEMA, 'root': str(root), **ident, 'vault_id': sentinel['vault_id']}
        if self.config_path.exists() and read_json(self.config_path) != config:
            raise VaultError('configuration already registers another vault; use a distinct config file')
        if not marker.exists():
            write_json(marker, sentinel, exclusive=True)
        if not self.config_path.exists():
            write_json(self.config_path, config, exclusive=True)
        return {'status': 'registered', **config}

    @staticmethod
    def _validate_identity(root, ident):
        if not ident.get('volume_uuid') or not ident.get('mount_point'):
            raise VaultError('volume identity is incomplete')
        mount = Path(ident['mount_point'])
        if not mount.is_absolute() or not root.is_relative_to(mount):
            raise VaultError('vault is outside the reported mount point')

    def registered_root(self):
        """The configured vault path, without touching the volume (for overlap checks only)."""
        try:
            return Path(read_json(self.config_path)['root'])
        except (OSError, ValueError, KeyError):
            return None

    def connected(self, force=False):
        if not self.config_path.is_file():
            raise VaultError(f'no Film Vault registered in {self.config_path}; connect the drive and run register')
        config = read_json(self.config_path)
        if config.get('schema_version') != SCHEMA:
            raise VaultError('unsupported vault configuration')
        root = Path(config['root'])
        self.moved = None
        if not root.exists() and not root.is_symlink():
            # resolved by volume UUID, not by name: a renamed volume is found at its new mount point
            where = self.locator(config.get('volume_uuid'))
            old_mount = config.get('mount_point')
            if where and old_mount and Path(where) != Path(old_mount) and root.is_relative_to(old_mount):
                new_root = Path(where) / root.relative_to(old_mount)
                self.moved = {'from': str(old_mount), 'to': str(where), 'configured_root': str(root),
                              'root': str(new_root)}
                root = new_root
                config = dict(config, root=str(new_root), mount_point=str(where))
            else:
                raise VaultError(f'Film Vault disconnected: {root} is not present and volume '
                                 f'{config.get("volume_uuid")} is not mounted anywhere. Connect the drive and rerun; '
                                 'no substitute folder is created.')
        if not root.is_dir() or root.is_symlink():
            raise VaultError('vault disconnected: registered directory is absent or a symlink')
        if config.get('mount_point') and not os.path.ismount(config['mount_point']):
            raise VaultError(f'Film Vault disconnected: {config["mount_point"]} is not a mounted volume; '
                             'a plain folder at that path is never used as the vault.')
        if self._active_identity and not force:
            remembered, device = self._active_identity
            mount = Path(remembered['mount_point'])
            if not os.path.ismount(mount) or root.stat().st_dev != device or mount.stat().st_dev != device:
                raise VaultError('vault disconnected or device changed during operation')
            current = {k: remembered[k] for k in ('mount_point', 'volume_uuid')}
        else:
            current = self.inspector(root)
        self._validate_identity(root, current)
        if any(current.get(k) != config.get(k) for k in ('volume_uuid', 'mount_point')):
            raise VaultError('vault disconnected or swapped: volume identity differs')
        marker = safe_under(root, MARKER)
        if not marker.is_file():
            raise VaultError('vault swapped or reformatted: the vault marker is missing on the mounted volume')
        sentinel = read_json(marker)
        if sentinel.get('vault_id') != config.get('vault_id') or sentinel.get('volume_uuid') != config.get('volume_uuid'):
            raise VaultError('vault marker does not match registration')
        if self.moved:
            config = dict(config, moved=self.moved)
        return root, config

    @contextlib.contextmanager
    def locked(self):
        import fcntl
        root, _ = self.connected()
        lock = safe_under(root, '.vault-operation.lock')
        with lock.open('a') as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as e:
                raise VaultError('another vault operation holds the lock') from e
            _, checked = self.connected(force=True)
            self._active_identity = (checked, root.stat().st_dev)
            try:
                yield root
            except OSError as e:
                # An I/O error is reported as a disconnect when the drive vanished mid-operation.
                try:
                    self.connected(force=True)
                except VaultError as gone:
                    raise VaultError(f'{gone} The operation stopped; rerun the same command to resume.') from e
                raise
            else:
                self.connected(force=True)
            finally:
                self._active_identity = None

    @contextlib.contextmanager
    def identity_held(self):
        """One full identity check (diskutil or findmnt) before and one after a read-only pass over many files; in
        between, `connected()` checks the mount and the device, not the disk utility again. Asking it per file cost
        about 70 ms each: 21 minutes for an 18,000-file archive."""
        if self._active_identity:
            yield
            return
        root, checked = self.connected(force=True)
        self._active_identity = (checked, root.stat().st_dev)
        try:
            yield
            self.connected(force=True)
        finally:
            self._active_identity = None

    def status(self):
        root, config = self.connected()
        usage = shutil.disk_usage(root)
        return {'status': 'connected', **config, 'free_bytes': usage.free, 'total_bytes': usage.total}

    @staticmethod
    def refuse_nested(root, folder):
        """An envelope may not sit inside another envelope (for example in its immutable data/), nor inside a
        final-products film folder."""
        cursor = folder.parent
        while cursor != root and cursor.is_relative_to(root):
            if (cursor / 'manifest.json').is_file() or (cursor / PRODUCTS_SIDECAR / 'manifest.json').is_file():
                raise VaultError(f'destination is inside another archive envelope ({cursor.relative_to(root)}); choose a separate path')
            cursor = cursor.parent

    def archive_path(self, root, relative):
        return safe_under(root, relative)

    def load_manifest(self, root, relative):
        folder = self.archive_path(root, relative)
        manifest = safe_under(folder, 'manifest.json')
        if not manifest.is_file():
            raise VaultError(f'no archive manifest at {relative}; check the vault-relative archive path')
        doc = read_json(manifest)
        validate_manifest(doc)
        return folder, doc

    @staticmethod
    def link_path(root, relative):
        rel = safe_relative(relative)
        parent = root if str(rel.parent) == '.' else safe_under(root, str(rel.parent))
        return parent / rel.name

    @staticmethod
    def valid_link_target(link, root):
        try:
            target = link.resolve(strict=True)
            return target.is_relative_to(root) and not (target.is_dir() and link.parent.is_relative_to(target))
        except (OSError, RuntimeError):
            return False

    def verify_files(self, folder, doc, check_identity=True, hasher=None):
        with self.identity_held() if check_identity else contextlib.nullcontext():
            return self._verify_files(folder, doc, check_identity, hasher)

    def _verify_files(self, folder, doc, check_identity, hasher):
        data = safe_under(folder, 'data')
        expected = {e['path'] for e in doc['entries']}
        links = {e['path']: e['target'] for e in doc.get('symlinks', [])}
        actual, actual_dirs = set(), set()
        if not data.is_dir():
            raise VaultError('archive data directory is missing')
        for d, dirs, files in os.walk(data, followlinks=False, onerror=walk_error):
            actual_dirs.update(str((Path(d) / n).relative_to(data)) for n in dirs if not (Path(d) / n).is_symlink())
            for name in dirs + files:
                p = Path(d) / name
                if p.is_symlink():
                    rel = str(p.relative_to(data))
                    if rel not in links or os.readlink(p) != links[rel] or not self.valid_link_target(p, data):
                        raise VaultError('archive contains an unrecorded or escaping symlink')
            actual.update(str((Path(d) / n).relative_to(data)) for n in files if not (Path(d) / n).is_symlink())
        for relative, target in links.items():
            link = self.link_path(data, relative)
            if not link.is_symlink() or os.readlink(link) != target or not self.valid_link_target(link, data):
                raise VaultError('archive symlink differs from manifest')
        if actual_dirs != set(doc.get('directories', [])):
            raise VaultError('archive directory layout differs from manifest')
        if actual != expected:
            raise VaultError('archive file count or paths differ from manifest')
        for e in doc['entries']:
            if check_identity:
                self.connected()
            p = safe_under(data, e['path'])
            if not p.is_file() or p.stat().st_size != e['size'] or (hasher or sha256)(p) != e['sha256']:
                raise VaultError(f'archive integrity failed: {e["path"]}')
        return {'status': 'verified', 'file_count': doc['file_count'], 'total_bytes': doc['total_bytes']}

    def verify(self, relative):
        with self.journal.operation('verify', {'archive': str(relative)}, resume=f'vault.py verify "{relative}"') as op:
            op['result'] = self._verify(relative)
            return op['result']

    def _verify(self, relative):
        with self.locked() as root:
            folder, doc = self.load_manifest(root, relative)
            return self.verify_files(folder, doc)

    def copy_entries(self, source, destination, entries, directories, symlinks=(), staging=None):
        # Preflight all conflicts before adding any data. Equal bytes are a valid resume.
        for link in symlinks:
            target = self.link_path(destination, link['path'])
            if Path(link['target']).is_absolute() or not (target.parent / link['target']).resolve().is_relative_to(destination):
                raise VaultError('symlink target escapes destination')
            if target.exists() or target.is_symlink():
                if not target.is_symlink() or os.readlink(target) != link['target']:
                    raise VaultError(f'destination symlink conflict: {link["path"]}')
        needed = 0
        for e in entries:
            target = safe_under(destination, e['path'])
            if target.exists():
                if not target.is_file() or target.stat().st_size != e['size'] or sha256(target) != e['sha256']:
                    raise VaultError(f'destination conflict; refusing overwrite: {e["path"]}')
            else:
                needed += e['size']
        existing_parent = destination
        while not existing_parent.exists():
            existing_parent = existing_parent.parent
        usage = shutil.disk_usage(existing_parent)
        if needed + 64 * 1024 ** 2 > usage.free:
            raise VaultError('insufficient destination space, including safety reserve')
        self.connected()
        destination.mkdir(parents=True, exist_ok=True)
        stage = Path(staging) if staging else destination.parent
        stage.mkdir(exist_ok=True)
        for d in directories:
            safe_under(destination, d).mkdir(parents=True, exist_ok=True)
        for e in entries:
            self.connected()
            original = safe_under(source, e['path'])
            target = safe_under(destination, e['path'])
            if target.exists():
                continue
            copy_verified(original, target, e, stage, check=self.connected)

        for link in symlinks:
            self.connected()
            target = self.link_path(destination, link['path'])
            if not target.is_symlink():
                target.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(link['target'], target)

    def archive(self, source, relative, exclude=()):
        args = {'source': str(Path(source).expanduser()), 'archive': str(relative), 'exclude': list(exclude)}
        resume = f'vault.py archive "{args["source"]}" --destination "{relative}"' + ''.join(f' --exclude "{e}"' for e in exclude)
        with self.journal.operation('archive', args, resume=resume) as op:
            op['result'] = self._archive(source, relative, exclude)
            return op['result']

    def _archive(self, source, relative, exclude=()):
        lifecycle_gate(source, 'ARCHIVAL_STATES', 'vault archive', channel_films=True)  # copy-only
        with self.locked() as root:
            given = Path(source).expanduser().resolve(strict=True)
            if given.is_relative_to(root) or root.is_relative_to(given):
                raise VaultError('source and vault must not overlap')
            digests = HashJournal.for_archive(relative)      # later closeout steps reuse what is read here
            original, base, entries, dirs, links, skipped = inventory(source, exclude, hasher=digests)
            folder = self.archive_path(root, relative)
            self.refuse_nested(root, folder)
            manifest = safe_under(folder, 'manifest.json')
            doc = {'schema_version': SCHEMA, 'source_root': str(original), 'source_kind': 'directory' if original.is_dir() else 'file',
                   'entries': entries, 'directories': dirs, 'symlinks': links, 'exclusions': skipped,
                   'symlink_count': len(links), 'file_count': len(entries),
                   'total_bytes': sum(e['size'] for e in entries), 'status': 'copying', 'created_at': now()}
            if manifest.exists():
                old = read_json(manifest)
                validate_manifest(old)
                if any(old.get(k) != doc.get(k) for k in ('source_root', 'source_kind', 'entries', 'directories', 'symlinks', 'exclusions')):
                    raise VaultError('archive destination belongs to different or changed source; choose a new name')
                doc = old
            elif folder.exists() and any(folder.iterdir()):
                raise VaultError('archive destination is nonempty without a manifest; refusing unrelated data')
            else:
                self.connected()
                write_json(manifest, doc, exclusive=True)
            data = safe_under(folder, 'data')
            self.copy_entries(base, data, entries, dirs, links)
            self.verify_files(folder, doc, hasher=digests)
            self.connected()
            doc['status'], doc['verified_at'] = 'verified', now()
            write_json(manifest, doc)
            return {'status': 'archived', 'archive': relative, 'manifest': str(manifest),
                    'file_count': doc['file_count'], 'total_bytes': doc['total_bytes'], 'originals_retained': True}

    def restore(self, relative, destination):
        args = {'archive': str(relative), 'destination': str(Path(destination).expanduser())}
        with self.journal.operation('restore', args, resume=f'vault.py restore "{relative}" --destination "{args["destination"]}"') as op:
            op['result'] = self._restore(relative, destination)
            return op['result']

    def _restore(self, relative, destination):
        with self.locked() as root:
            folder, doc = self.load_manifest(root, relative)
            self.verify_files(folder, doc)
            destination = Path(destination).expanduser()
            if destination.is_symlink():
                raise VaultError('restore destination must not be a symlink')
            destination = destination.resolve()
            if destination.is_relative_to(root) or root.is_relative_to(destination):
                raise VaultError('restore destination and vault must not overlap')
            if STAGING in {PurePosixPath(e['path']).parts[0] for e in doc['entries']}:
                raise VaultError('archive contains a reserved staging folder name')
            staging = destination / STAGING  # inside the destination: works at a volume root, same device
            self.copy_entries(safe_under(folder, 'data'), destination, doc['entries'], doc.get('directories', []),
                              doc.get('symlinks', []), staging=staging)
            with contextlib.suppress(OSError):
                staging.rmdir()  # only when empty; crash leftovers stay visible
            for e in doc['entries']:
                if sha256(safe_under(destination, e['path'])) != e['sha256']:
                    raise VaultError(f'restored bytes failed verification: {e["path"]}')
            return {'status': 'restored', 'destination': str(destination), 'file_count': doc['file_count'],
                    'total_bytes': doc['total_bytes'], 'vault_copy_retained': True}

    def archive_products(self, relative, files, doc):
        """A final-products archive (<Collection>/<Film>/ with films, covers and a .provenance/ sidecar holding the
        manifest): copy-first and checksum-verified, like archive, but without a data/ wrapper. The lifecycle gate
        is the caller's (cleanup.py archive-products)."""
        args = {'archive': str(relative), 'files': len(files)}
        with self.journal.operation('archive-products', args, resume='cleanup.py archive-products ... --vault --apply') as op:
            with self.locked() as root:
                folder = self.archive_path(root, relative)
                self.refuse_nested(root, folder)
                for f in files:
                    src = Path(f['source']).resolve()
                    if src.is_relative_to(root):
                        raise VaultError('a final product already lies inside the vault; nothing copied')
                op['result'] = write_products(folder, files, doc, check=self.connected)
                op['result']['archive'] = str(relative)
                return op['result']

    def verify_products(self, relative):
        with self.locked() as root:
            return verify_products(self.archive_path(root, relative), check=self.connected)

    @property
    def keys(self):
        return self.config_path.parent / 'reclaim-keys'

    def reclaim_plan(self, source, relative, output, only=(), include_project_media=False, project_roots=(), hasher=None):
        args = {'source': str(Path(source).expanduser()), 'archive': str(relative), 'output': str(Path(output).expanduser()),
                'include_project_media': bool(include_project_media), 'project_roots': [str(r) for r in project_roots],
                'hash_journal': str(hasher.path) if isinstance(hasher, HashJournal) else None}
        with self.journal.operation('reclaim-plan', args) as op:
            op['result'] = _reclaim_plan(self, source, relative, output, only, include_project_media, project_roots,
                                         hasher=hasher)
            return op['result']

    def reclaim_apply(self, plan_path, confirm, permanent=False, trash_dir=None, hasher=None):
        args = {'plan': str(Path(plan_path).expanduser()), 'permanent': bool(permanent),
                'trash_dir': str(trash_dir) if trash_dir else None,
                'hash_journal': str(hasher.path) if isinstance(hasher, HashJournal) else None}
        with self.journal.operation('reclaim-apply', args,
                                    resume=f'vault.py reclaim-apply "{args["plan"]}" --confirm TOKEN') as op:
            op['result'] = _reclaim_apply(self, plan_path, confirm, permanent, trash_dir, op, hasher=hasher)
            return op['result']

    def relink(self, project, old_root, new_root, output):
        args = {'project': str(project), 'from': str(old_root), 'to': str(new_root), 'output': str(output)}
        with self.journal.operation('relink', args) as op:
            op['result'] = relink(project, old_root, new_root, output, self.registered_root())
            return {k: v for k, v in op['result'].items()}


def _journal_hasher(args):
    if args.hash_journal:
        return HashJournal(args.hash_journal, max_age_s=args.journal_max_age * 3600)
    archive = getattr(args, 'archive', None)             # reclaim-plan names it; reclaim-apply re-reads every file
    return HashJournal.for_archive(archive, max_age_s=args.journal_max_age * 3600) if archive else None


def dependencies(source):
    """Read Premiere's gzip/XML paths without opening Premiere or modifying projects."""
    source = Path(source).expanduser().resolve(strict=True)
    projects = [source] if source.is_file() else sorted(source.rglob('*.prproj'))
    report = {'schema_version': SCHEMA, 'scanned_at': now(), 'source': str(source), 'projects': [],
              'limitations': ['Offline path references only; dynamic links, plugins, fonts and generated media may require manual review.',
                              'No relinking or project modification is performed.']}
    for project in projects:
        item = {'project': str(project), 'dependencies': [], 'errors': []}
        try:
            with project.open('rb') as f:
                signature = f.read(2)
            opener = gzip.open if signature == b'\x1f\x8b' else open
            with opener(project, 'rb') as f:
                tree = ET.parse(f)
            paths = {}
            for node in tree.iter():
                tag = node.tag.split('}')[-1].lower()
                if tag not in {'filepath', 'actualmediafilepath', 'relativepath', 'proxyfilepath', 'pathurl', 'mediafilepath'} or not node.text:
                    continue
                raw = node.text.strip()
                if raw.lower().startswith('file:'):
                    u = urllib.parse.urlsplit(raw)
                    decoded = urllib.parse.unquote(u.path)
                    if u.netloc and u.netloc != 'localhost':
                        decoded = '//' + u.netloc + decoded
                else:
                    decoded = raw
                windows = bool(re.match(r'^[A-Za-z]:[\\/]', decoded)) or decoded.startswith('\\\\')
                resolved = None if windows and os.name != 'nt' else (Path(decoded) if Path(decoded).is_absolute() else project.parent / decoded).resolve()
                paths.setdefault(raw, {'stored_path': raw, 'resolved_path': str(resolved) if resolved else None,
                                       'exists': resolved.is_file() if resolved else False,
                                       'status': 'found' if resolved and resolved.is_file() else 'missing', 'field': tag})
            item['dependencies'] = list(paths.values())
        except (OSError, ET.ParseError, EOFError) as e:
            item['errors'].append(str(e))
        report['projects'].append(item)
    report['dependency_count'] = sum(len(p['dependencies']) for p in report['projects'])
    report['missing_count'] = sum(d['status'] == 'missing' for p in report['projects'] for d in p['dependencies'])
    return report


def _decode_reference(raw):
    """Return (kind, local path or None) for a stored Premiere reference."""
    if raw.lower().startswith('file:'):
        u = urllib.parse.urlsplit(raw)
        if u.netloc and u.netloc != 'localhost':
            return 'url', None
        return 'url', urllib.parse.unquote(u.path)
    if re.match(r'^[A-Za-z]:[\\/]', raw) or raw.startswith('\\\\'):
        return 'windows', None
    return ('absolute' if raw.startswith('/') else 'relative'), raw


def reference_key(path):
    """Comparison key for project references: macOS volumes are usually case-insensitive and may store
    either Unicode normalization, so fold both. Over-matching only protects more files from reclamation."""
    return unicodedata.normalize('NFC', str(path)).casefold()


def _under(path, prefix):
    return path == prefix or path.startswith(prefix.rstrip('/') + '/')


def relink(project, old_root, new_root, output, vault_root=None):
    """Rewrite absolute media path prefixes in a COPY of a Premiere project. Offline only.

    The input is never modified and the output must be a new file. Projects inside the vault are
    refused: restore first, then relink the restored working copy.
    """
    import html
    from xml.sax.saxutils import escape
    project = Path(project).expanduser()
    if project.is_symlink():
        raise VaultError('relink input must not be a symlink')
    project = project.resolve(strict=True)
    output = Path(output).expanduser()
    if output.is_symlink() or output.exists():
        raise VaultError('relink output already exists; choose a new versioned .prproj filename')
    output = output.resolve()
    if project.suffix.lower() != '.prproj' or output.suffix.lower() != '.prproj':
        raise VaultError('relink reads and writes .prproj files only')
    if output == project:
        raise VaultError('relink never edits a project in place')
    if not output.parent.is_dir():
        raise VaultError('relink output folder does not exist')
    if vault_root:
        vault_root = Path(vault_root).resolve()
        for item in (project, output):
            if item.is_relative_to(vault_root):
                raise VaultError('relink never reads or writes projects inside the vault; restore a working copy first')
    old = str(old_root).rstrip('/') or '/'
    new = str(new_root).rstrip('/') or '/'
    if not old.startswith('/') or not new.startswith('/'):
        raise VaultError('--from and --to must be absolute POSIX path prefixes')
    old, new = os.path.normpath(old), os.path.normpath(new)
    destination = Path(new).resolve()
    if vault_root and destination.is_relative_to(Path(vault_root).resolve()):
        raise VaultError('--to points into the vault; relink a working project to restored local media, never to archived data')
    before = sha256(project)
    raw = project.read_bytes()
    compressed = raw[:2] == b'\x1f\x8b'
    try:
        text = (gzip.decompress(raw) if compressed else raw).decode('utf-8')
    except (OSError, EOFError, UnicodeDecodeError) as e:
        raise VaultError(f'project is not readable gzip/XML text: {e}') from e
    pattern = re.compile(r'<(?P<tag>(?:[\w.-]+:)?(?P<local>' + '|'.join(sorted(PATH_TAGS)) +
                         r'))(?P<attrs>(?:\s[^>]*)?)>(?P<value>[^<]*)</(?P=tag)>', re.I)
    rewritten, unmatched, relative = {}, {}, {}

    def replace(m):
        stored = html.unescape(m.group('value'))  # all XML named and numeric entities
        value = stored.strip()
        field = m.group('local').lower()
        kind, local = _decode_reference(value)
        if kind == 'relative':
            relative.setdefault(value, {'stored': value, 'field': field, 'occurrences': 0})['occurrences'] += 1
            return m.group(0)
        if local is None or not _under(local, old):
            unmatched.setdefault(value, {'stored': value, 'field': field, 'kind': kind, 'occurrences': 0})['occurrences'] += 1
            return m.group(0)
        normalized = os.path.normpath(local)
        if not _under(normalized, old):
            raise VaultError(f'relink reference escapes its original root: {value}')
        candidate = Path(new) / os.path.relpath(normalized, old)
        resolved = candidate.resolve()
        if not resolved.is_relative_to(destination) or (vault_root and resolved.is_relative_to(vault_root)):
            raise VaultError(f'relink reference escapes the restore root: {value}')
        target = str(candidate)
        if kind == 'url':
            u = urllib.parse.urlsplit(value)
            path_part = urllib.parse.quote(target, safe='/')
            replacement = urllib.parse.urlunsplit((u.scheme, u.netloc, path_part, u.query, u.fragment))
        else:
            replacement = target
        entry = rewritten.setdefault(value, {'field': field, 'kind': kind, 'old': value, 'new': replacement,
                                             'target_exists': Path(target).is_file(), 'occurrences': 0})
        entry['occurrences'] += 1
        new_value = stored.replace(value, replacement, 1)
        return f'<{m.group("tag")}{m.group("attrs")}>{escape(new_value)}</{m.group("tag")}>'

    result_text = pattern.sub(replace, text)
    try:
        ET.fromstring(result_text.encode('utf-8'))
    except ET.ParseError as e:
        raise VaultError(f'rewritten project would not be well-formed XML; nothing written: {e}') from e
    data = result_text.encode('utf-8')
    if compressed:
        data = gzip.compress(data)
    fd, tmp = tempfile.mkstemp(prefix='.relink-', suffix='.prproj', dir=output.parent)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if sha256(project) != before:
            raise VaultError('input project changed during relink; no output was published')
        exclusive_publish.publish(tmp, output)  # exclusive publication, never replacing a project, also on exFAT
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    missing = [r for r in rewritten.values() if not r['target_exists']]
    return {'status': 'relinked_offline', 'verification': 'offline',
            'limitations': ['XML path prefixes rewritten in a new copy only; the project has not been reopened in Premiere.',
                            'Relative, Windows, network and unmatched references are reported, not changed.',
                            'Open the new copy in Premiere and confirm media before editing; keep the original copy.'],
            'source_project': str(project), 'source_unchanged': True, 'output': str(output),
            'gzip': compressed, 'from': old, 'to': new,
            'rewritten_count': sum(r['occurrences'] for r in rewritten.values()), 'rewritten': list(rewritten.values()),
            'unmatched_count': sum(r['occurrences'] for r in unmatched.values()), 'unmatched': list(unmatched.values()),
            'relative': list(relative.values()), 'missing_after_rewrite': [r['new'] for r in missing]}


def lifecycle_gate(path, allowed, action, channel_films=False):
    """SPLICE87 production lifecycle: archival, cleanup and relocation only for productions in an allowed state,
    never for protected ones (lifecycle.gate). Paths outside every production pass."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import lifecycle as L
    try:
        L.gate(path, getattr(L, allowed), action, channel_films=channel_films)
    except L.Refused as e:
        raise VaultError(str(e)) from e


RELINK_MOUNT_LOG = 'vault-relink-mount.jsonl'
RELINK_MOUNT_JSON = ('manifest.json', 'lifecycle.json')    # vault-side files whose paths may name the mount


def _under_prefix(value, prefix):
    return isinstance(value, str) and (value == prefix or value.startswith(prefix.rstrip('/') + '/'))


def _rewrite(value, old, new):
    """(new value, number of strings changed): every string equal to or under `old` gets the `new` prefix."""
    if isinstance(value, str):
        return (new + value[len(old.rstrip('/')):], 1) if _under_prefix(value, old) else (value, 0)
    if isinstance(value, list):
        out, n = [], 0
        for v in value:
            v2, k = _rewrite(v, old, new)
            out.append(v2)
            n += k
        return out, n
    if isinstance(value, dict):
        out, n = {}, 0
        for k, v in value.items():
            v2, c = _rewrite(v, old, new)
            out[k] = v2
            n += c
        return out, n
    return value, 0


def _protected_checker():
    try:
        import lifecycle as L
        pol = L.S.load_policy()
        return lambda path: L.is_protected(path, pol)
    except Exception:       # no policy readable: nothing is declared protected
        return lambda path: False


def relink_mount(config_path, old, new, apply=False, scan=(), json_files=(), inspector=None, vault_files=True):
    """After a volume rename: rewrite the vault config, the storage policy, other given JSON files, the vault's own
    manifests and lifecycle records, and symlinks under `scan` from the `old` mount prefix to `new`. Dry run unless
    apply. Refuses unless `new` is the registered volume (UUID and marker) and `old` no longer exists."""
    old, new = str(Path(old)), str(Path(new))
    config_path = Path(config_path).expanduser()
    config = read_json(config_path)
    if config.get('schema_version') != SCHEMA:
        raise VaultError('unsupported vault configuration')
    if Path(old).exists() or Path(old).is_symlink():
        stale = Path(old).is_dir() and not Path(old).is_symlink() and not os.path.ismount(old) and not any(Path(old).iterdir())
        if not stale:      # an empty, unmounted leftover folder from the rename is not the volume; it is left alone
            raise VaultError(f'{old} still exists: relink-mount is for a renamed volume whose old path is gone')
    if _under_prefix(config.get('root'), old):
        new_root = Path(new + config['root'][len(old.rstrip('/')):])
    elif _under_prefix(config.get('root'), new):
        new_root = Path(config['root'])          # the config was already relinked: only leftovers are rewritten
    else:
        raise VaultError(f'the registered vault root {config.get("root")} is under neither {old} nor {new}')
    ident = (inspector or volume_identity)(new_root)
    if str(ident.get('volume_uuid', '')).lower() != str(config.get('volume_uuid', '')).lower():
        raise VaultError(f'{new} is not the registered volume (UUID {ident.get("volume_uuid")} != {config.get("volume_uuid")})')
    if Path(ident['mount_point']) != Path(new) and not _under_prefix(str(new_root), ident['mount_point']):
        raise VaultError(f'{new_root} is not on the mounted volume {ident["mount_point"]}')
    marker = new_root / MARKER
    if not marker.is_file() or read_json(marker).get('vault_id') != config.get('vault_id'):
        raise VaultError(f'the vault marker at {new_root} does not match the registration')
    changes = []
    files = [config_path, *[Path(f).expanduser() for f in json_files]]
    if vault_files:
        for d, dirs, names in os.walk(new_root, followlinks=False):
            dirs[:] = [x for x in dirs if x != 'data']           # envelope payloads are media, never rewritten
            files.extend(Path(d) / n for n in names if n in RELINK_MOUNT_JSON)
    for f in dict.fromkeys(files):
        if not f.is_file() or f.is_symlink():
            continue
        try:
            doc = json.loads(f.read_text())
        except ValueError as e:
            raise VaultError(f'{f} is not valid JSON; nothing was changed: {e}')
        doc2, n = _rewrite(doc, old, new)
        if n:
            changes.append({'kind': 'json', 'path': str(f), 'strings': n, 'doc': doc2})
    skipped = []
    protected = _protected_checker()
    for root in scan:
        for d, dirs, names in os.walk(Path(root).expanduser(), followlinks=False):
            for n in dirs + names:
                link = Path(d) / n
                if not link.is_symlink():
                    continue
                if protected(link):
                    skipped.append(str(link))      # a protected production is never touched, links included
                    continue
                target = os.readlink(link)
                if _under_prefix(target, old):
                    to = new + target[len(old):]
                    changes.append({'kind': 'symlink', 'path': str(link), 'from': target, 'to': to,
                                    'target_exists': os.path.lexists(to)})
    missing = [c for c in changes if c['kind'] == 'symlink' and not c['target_exists']]
    report = {'from': old, 'to': new, 'applied': False, 'volume_uuid': config.get('volume_uuid'),
              'json_files': sum(c['kind'] == 'json' for c in changes),
              'symlinks': sum(c['kind'] == 'symlink' for c in changes), 'missing_targets': [c['path'] for c in missing], 'protected_skipped': skipped,
              'changes': [{k: v for k, v in c.items() if k != 'doc'} for c in changes]}
    if not apply:
        return report
    if missing:
        raise VaultError(f'{len(missing)} links would point at files missing on {new}; nothing was changed: '
                         + ', '.join(c['path'] for c in missing[:5]))
    log = Journal(config_path.parent / RELINK_MOUNT_LOG)
    stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    for c in changes:
        if c['kind'] == 'json':
            path = Path(c['path'])
            if path.parent == config_path.parent or path in [Path(f).expanduser() for f in json_files]:
                shutil.copy2(path, path.with_name(f'{path.name}.pre-relink-mount.{stamp}'))   # small local configs
            write_json(path, c['doc'])
        else:
            link = Path(c['path'])
            tmp = link.with_name(f'.{link.name}.relink-{uuid.uuid4().hex[:8]}')
            os.symlink(c['to'], tmp)
            os.replace(tmp, link)
            if os.readlink(link) != c['to']:
                raise VaultError(f'symlink {link} did not take its new target')
        log.append({'at': now(), 'operation': 'relink-mount', 'from': old, 'to': new,
                    **{k: v for k, v in c.items() if k != 'doc'}})
    report['applied'] = True
    return report


def plan_token(plan, key):
    """HMAC over the whole plan (except the token) with a per-plan secret kept in FILM_EDITOR_HOME.

    Detects any edit by someone without access to that private folder; it is not a signature."""
    import hmac
    core = {k: v for k, v in plan.items() if k != 'token'}
    body = json.dumps(core, sort_keys=True, ensure_ascii=False).encode()
    return hmac.new(key, body, hashlib.sha256).hexdigest()[:20]


def _device(path):
    return Path(path).stat().st_dev


def mount_of(path):
    path = Path(path).resolve()
    while not os.path.ismount(path) and path != path.parent:
        path = path.parent
    return path


def default_trash(source):
    """The Trash on the source's own volume: ~/.Trash on the home volume, else <mount>/.Trashes/<uid>."""
    home = Path.home()
    if sys.platform == 'darwin':
        if (home / '.Trash').is_dir() and _device(home / '.Trash') == _device(source):
            return home / '.Trash'
        mount = mount_of(source)
        trashes = mount / '.Trashes'
        if not trashes.exists():
            return None  # Finder creates it with special ownership; do not invent it here
        mine = trashes / str(os.getuid())
        if not mine.exists():
            try:
                mine.mkdir(mode=0o700)
            except OSError:
                return None
        return mine
    trash = Path(os.environ.get('XDG_DATA_HOME', home / '.local/share')) / 'Trash/files'
    return trash if trash.is_dir() and _device(trash) == _device(source) else None


PROJECT_SIDE = re.compile(r'(^|/)(Adobe Premiere Pro Auto-Save|Auto-Save)(/|$)|\.prproj$', re.I)


def _reclaim_plan(vault, source, relative, output, only=(), include_project_media=False, project_roots=(), hasher=None):
    hasher = hasher or sha256       # a HashJournal reuses only digests of files unchanged since (dev, ino, size, mtime, ctime)
    lifecycle_gate(source, 'CLEANUP_STATES', 'reclaim-plan')
    source = Path(source).expanduser()
    if source.is_symlink():
        raise VaultError('reclaim source must not be a symlink')
    source = source.resolve(strict=True)
    if not source.is_dir():
        raise VaultError('reclaim source must be a directory')
    output = Path(output).expanduser()
    if output.exists() or output.is_symlink():
        raise VaultError('plan output already exists; choose a new filename')
    output = output.resolve()
    prefixes = [str(safe_relative(o)) for o in only]
    roots = [source] + [Path(r).expanduser().resolve(strict=True) for r in project_roots]
    with vault.locked() as root:
        _, config = vault.connected()
        if source.is_relative_to(root) or root.is_relative_to(source) or output.is_relative_to(root):
            raise VaultError('reclaim source and plan must be outside the vault')
        if any(r.is_relative_to(root) for r in roots[1:]):
            raise VaultError('project roots to scan must be outside the vault')
        folder, doc = vault.load_manifest(root, relative)
        if doc.get('status') != 'verified':
            raise VaultError('archive is not verified; no reclaim plan is possible')
        data = safe_under(folder, 'data')
        entries = {e['path']: e for e in doc['entries']}
        references, scanned = {}, []
        for scan in roots:
            report = dependencies(scan)
            for item in report['projects']:
                scanned.append(item['project'])
                for d in item['dependencies']:
                    if d.get('resolved_path'):
                        references.setdefault(reference_key(d['resolved_path']), set()).add(item['project'])
        candidates, excluded = [], []
        for folder_name, dirs, files in os.walk(source, followlinks=False, onerror=walk_error):
            for d in list(dirs):
                if (Path(folder_name) / d).is_symlink():
                    excluded.append({'path': str((Path(folder_name) / d).relative_to(source)), 'reason': 'symlink (never followed)'})
                    dirs.remove(d)
            for name in sorted(files):
                p = Path(folder_name) / name
                rel = str(p.relative_to(source))
                if prefixes and not any(rel == x or rel.startswith(x + '/') for x in prefixes):
                    continue
                if name.startswith('._'):
                    excluded.append({'path': rel, 'reason': 'AppleDouble metadata file (._*), not reclaimed'})
                    continue
                if p.is_symlink() or not p.is_file():
                    excluded.append({'path': rel, 'reason': 'not a regular file'})
                    continue
                entry = entries.get(rel)
                if entry is None:
                    excluded.append({'path': rel, 'reason': 'not in the verified archive manifest'})
                    continue
                refs = sorted(references.get(reference_key(p), ()))
                project_file = bool(PROJECT_SIDE.search(rel))
                if (refs or project_file) and not include_project_media:
                    excluded.append({'path': rel, 'reason': 'Premiere project or auto-save' if project_file else
                                     'referenced by a Premiere project (use --include-project-media)', 'referenced_by': refs})
                    continue
                st = p.stat()
                if st.st_size != entry['size']:
                    excluded.append({'path': rel, 'reason': 'changed since archiving (size differs)'})
                    continue
                checksum = hasher(p)
                after = p.stat()
                if (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    excluded.append({'path': rel, 'reason': 'changed while hashing'})
                    continue
                if checksum != entry['sha256']:
                    excluded.append({'path': rel, 'reason': 'changed since archiving (checksum differs)'})
                    continue
                vault.connected()
                copy = safe_under(data, rel)
                if not copy.is_file() or copy.stat().st_size != entry['size'] or hasher(copy) != checksum:
                    excluded.append({'path': rel, 'reason': 'vault copy missing or not byte-identical'})
                    continue
                candidates.append({'path': rel, 'size': st.st_size, 'sha256': checksum, 'mtime_ns': st.st_mtime_ns,
                                   'ctime_ns': st.st_ctime_ns, 'inode': st.st_ino, 'device': st.st_dev,
                                   'hard_links': st.st_nlink, 'vault_path': str(copy.relative_to(root)),
                                   'premiere_project': project_file, 'prproj_referenced_by': refs})
        candidates.sort(key=lambda c: c['path'])
        linked = [c for c in candidates if c['hard_links'] > 1]
        plan = {'schema_version': SCHEMA, 'kind': 'film-vault-reclaim-plan', 'plan_id': str(uuid.uuid4()),
                'created_at': now(), 'vault_id': config['vault_id'], 'volume_uuid': config['volume_uuid'],
                'archive': str(relative), 'archive_verified_at': doc.get('verified_at'), 'source': str(source),
                'source_matches_archive_source': str(source) == doc.get('source_root'), 'only': prefixes,
                'include_project_media': bool(include_project_media),
                'reference_scan': {'roots': [str(r) for r in roots], 'projects_scanned': len(scanned),
                                   'note': 'Only .prproj files under these roots were scanned for references.'},
                'candidates': candidates, 'excluded': excluded, 'file_count': len(candidates),
                'logical_bytes': sum(c['size'] for c in candidates),
                'hard_linked_count': len(linked), 'hard_linked_bytes': sum(c['size'] for c in linked),
                'prproj_referenced_count': sum(bool(c['prproj_referenced_by']) for c in candidates),
                'apfs_caveat': APFS_CAVEAT,
                'note': 'Proposal only. Nothing was removed. Applying needs the director\'s explicit approval and the token.'}
        key = os.urandom(32)
        vault.keys.mkdir(mode=0o700, parents=True, exist_ok=True)
        key_file = vault.keys / f'{plan["plan_id"]}.key'
        fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as out:
            out.write(key)
        plan['token'] = plan_token(plan, key)
        write_json(output, plan, exclusive=True)
    return {'status': 'planned', 'plan': str(output), 'token': plan['token'], 'file_count': plan['file_count'],
            'logical_bytes': plan['logical_bytes'], 'hard_linked_count': plan['hard_linked_count'],
            'excluded_count': len(excluded), 'prproj_referenced_count': plan['prproj_referenced_count'],
            'apfs_caveat': APFS_CAVEAT, 'apply_with': f'vault.py reclaim-apply "{output}" --confirm {plan["token"]}'}


def _signature(st):
    return (st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino, st.st_dev)


def _project_files(root):
    for folder, dirs, files in os.walk(root, followlinks=False, onerror=walk_error):
        dirs[:] = [d for d in dirs if not (Path(folder) / d).is_symlink()]
        for name in files:
            if name.lower().endswith('.prproj') and not (Path(folder) / name).is_symlink():
                yield Path(folder) / name


def _references_at_apply(plan, source):
    """Fresh Premiere references for reclaim-apply: {reference_key: {project, ...}}. Refuses the whole plan when a
    project under the scanned roots was saved or created after the plan, or cannot be read (fail closed)."""
    created = dt.datetime.fromisoformat(plan['created_at']).timestamp()
    roots = (plan.get('reference_scan') or {}).get('roots') or [str(source)]
    references = {}
    for scan in roots:
        scan = Path(scan)
        if not scan.is_dir():
            raise VaultError(f'reference scan root {scan} is missing; generate a new plan. Nothing removed')
        for project in _project_files(scan):
            if project.stat().st_mtime > created:
                raise VaultError(f'{project} was saved or created after the plan; generate a new plan. Nothing removed')
        report = dependencies(scan)
        for item in report['projects']:
            if item['errors']:
                raise VaultError(f'cannot read {item["project"]} to check its references; nothing removed')
            for d in item['dependencies']:
                if d.get('resolved_path'):
                    references.setdefault(reference_key(d['resolved_path']), set()).add(item['project'])
    return references


def _reclaim_apply(vault, plan_path, confirm, permanent, trash_dir, op, hasher=None):
    hasher = hasher or sha256
    plan = read_json(Path(plan_path).expanduser())
    if plan.get('kind') != 'film-vault-reclaim-plan' or plan.get('schema_version') != SCHEMA or not plan.get('plan_id'):
        raise VaultError('not a current Film Vault reclaim plan; generate a new plan')
    key_file = vault.keys / f'{safe_relative(plan["plan_id"]).name}.key'
    if not key_file.is_file():
        raise VaultError('this plan was not generated with this configuration (key missing); generate a new plan')
    if plan_token(plan, key_file.read_bytes()) != plan.get('token'):
        raise VaultError('plan was edited after it was generated; generate a new plan')
    if confirm != plan['token']:
        raise VaultError('confirmation token does not match this plan; nothing removed')
    lifecycle_gate(plan['source'], 'CLEANUP_STATES', 'reclaim-apply')
    source = Path(plan['source'])
    if source.is_symlink() or not source.is_dir():
        raise VaultError('plan source is missing or a symlink')
    # Premiere references are read again now, not taken from the plan: a project saved or created after the plan
    # was made may reference files the plan lists (issue #12). Checked before anything is released or moved.
    vault.connected()         # a disconnected vault is reported first
    referenced_now = {} if plan.get('include_project_media') else _references_at_apply(plan, source)
    bucket = None
    if not permanent:
        trash = Path(trash_dir).expanduser() if trash_dir else default_trash(source)
        if trash is None or not trash.is_dir() or trash.is_symlink():
            raise VaultError('no Trash folder found on the source volume; nothing removed. '
                             'Pass --trash-dir with a folder on the same volume as the source.')
        trash = trash.resolve()
        if _device(trash) != _device(source):
            raise VaultError('the Trash folder is on a different volume from the source; nothing removed. '
                             'Pass --trash-dir with a folder on the same volume.')
        bucket = trash / f'Film Vault reclaim {plan["token"]}'
    results = {'trashed': 0, 'removed': 0, 'skipped': 0, 'already_done': 0}
    removed_bytes = 0
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import session
    try:                      # cleanup order: leases first; `release` needs the markers this may remove
        session.release_before_cleanup(source)
    except session.CleanupBlocked as e:
        raise VaultError(f'{e}; nothing removed')
    with vault.locked() as root:
        _, config = vault.connected()
        if config.get('vault_id') != plan['vault_id']:
            raise VaultError('plan belongs to a different vault')
        if source.is_relative_to(root):
            raise VaultError('plan source is inside the vault')
        folder, doc = vault.load_manifest(root, plan['archive'])
        if doc.get('status') != 'verified':
            raise VaultError('archive is no longer verified; nothing removed')
        entries = {e['path']: e for e in doc['entries']}
        data = safe_under(folder, 'data')
        free_before = shutil.disk_usage(source).free
        for c in plan['candidates']:
            p = safe_under(source, c['path'])
            record = {'path': c['path'], 'size': c['size'], 'sha256': c['sha256']}
            parked = safe_under(bucket, c['path']) if bucket else None

            def skip(reason):
                results['skipped'] += 1
                op['action'](action='skipped', reason=reason, **record)

            if not p.exists() and not p.is_symlink():
                done = parked is not None and parked.is_file() and sha256(parked) == c['sha256']
                if done:
                    results['already_done'] += 1
                    op['action'](action='already_trashed', **record)
                else:
                    skip('file missing')
                continue
            st = p.lstat()
            entry = entries.get(c['path'])
            planned = (c['size'], c['mtime_ns'], c.get('ctime_ns', st.st_ctime_ns), c['inode'], c['device'])
            if p.is_symlink() or not p.is_file():
                skip('no longer a regular file')
                continue
            if referenced_now.get(reference_key(p)):
                skip('referenced by a Premiere project at apply time: '
                     + ', '.join(sorted(referenced_now[reference_key(p)])))
                continue
            if _signature(st) != planned:
                skip('changed since the plan')
                continue
            if not entry or entry['sha256'] != c['sha256'] or entry['size'] != c['size']:
                skip('archive manifest no longer matches the plan')
                continue
            # The slow vault hash comes first; the local hash and stat come last, right before removal.
            vault.connected()
            copy = safe_under(data, c['path'])
            if not copy.is_file() or copy.stat().st_size != c['size'] or hasher(copy) != c['sha256']:
                skip('vault copy failed re-verification')
                continue
            before = p.lstat()
            if _signature(before) != planned or hasher(p) != c['sha256'] or _signature(p.lstat()) != _signature(before):
                skip('local file changed during verification')
                continue
            vault.connected()
            try:
                if permanent:
                    quarantine = p.with_name(f'.vault-reclaim-{plan["token"]}-{p.name}')
                    # exclusive move, never a copy; fails rather than replacing anything
                    how = exclusive_publish.publish(p, quarantine, allow_copy=False)
                    q = quarantine.lstat()
                    # exFAT's checked rename may renumber the file (inode from its directory entry): size and mtime
                    if (q.st_size, q.st_mtime_ns) != (before.st_size, before.st_mtime_ns) or \
                            (how != 'checked-rename' and q.st_ino != before.st_ino):
                        exclusive_publish.publish(quarantine, p, allow_copy=False)
                        skip('local file changed at removal; restored in place')
                        continue
                    os.unlink(quarantine)
                    results['removed'] += 1
                    op['action'](action='removed', **record)
                else:
                    parked.parent.mkdir(parents=True, exist_ok=True)
                    if _device(parked.parent) != st.st_dev:
                        skip('file is on a different device from the Trash (nested mount); left in place')
                        continue
                    # exclusive move, never a copy: never replaces an item already in the Trash
                    exclusive_publish.publish(p, parked, allow_copy=False)
                    results['trashed'] += 1
                    op['action'](action='trashed', trash_path=str(parked), **record)
            except FileExistsError:
                skip('Trash or quarantine destination already exists')
                continue
            except OSError as e:
                if e.errno == errno.EXDEV:
                    skip('cross-device move refused (nested mount); left in place')
                    continue
                raise
            removed_bytes += c['size']
        free_after = shutil.disk_usage(source).free
    return {'status': 'applied', 'plan': str(plan_path), **results, 'logical_bytes_moved_or_removed': removed_bytes,
            'trash_folder': str(bucket) if bucket else None, 'measured_free_change_bytes': free_after - free_before,
            'apfs_caveat': APFS_CAVEAT, 'journal': str(vault.journal.path)}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='command', required=True)
    default = home_dir() / 'vault.json'
    commands = ('register', 'status', 'archive', 'verify', 'restore', 'dependencies', 'relink',
                'reclaim-plan', 'reclaim-apply', 'ops', 'relink-mount')
    for cmd in commands:
        c = sub.add_parser(cmd)
        c.add_argument('--config', type=Path, default=default)
        if cmd in ('register', 'archive', 'verify', 'restore', 'dependencies', 'relink', 'reclaim-plan', 'reclaim-apply'):
            c.add_argument('source')
        if cmd in ('archive', 'restore'):
            c.add_argument('--destination', required=True)
        if cmd == 'archive':
            c.add_argument('--exclude', action='append', default=[], help='explicit source-relative exclusion, logged in manifest')
        if cmd in ('dependencies', 'relink', 'reclaim-plan'):
            c.add_argument('--output', required=True, type=Path)
        if cmd == 'relink':
            c.add_argument('--from', dest='old_root', required=True)
            c.add_argument('--to', dest='new_root', required=True)
            c.add_argument('--report', type=Path, help='also write the relink report JSON to this new file')
        if cmd == 'reclaim-plan':
            c.add_argument('--archive', required=True, help='verified envelope, vault-relative')
            c.add_argument('--only', action='append', default=[], help='limit to a source-relative folder or file')
            c.add_argument('--include-project-media', action='store_true',
                           help='also list .prproj files, auto-saves and media referenced by scanned projects')
            c.add_argument('--project-root', action='append', default=[],
                           help='extra folder whose .prproj files are scanned for references (repeatable)')
        if cmd in ('reclaim-plan', 'reclaim-apply'):
            c.add_argument('--hash-journal', type=Path, help='reuse digests from this journal (lifecycle.py set '
                           '--hash-journal) only for files unchanged since (device, inode, size, mtime, ctime)')
            c.add_argument('--journal-max-age', type=float, default=24.0, help='hours a journalled digest stays usable')
        if cmd == 'reclaim-apply':
            c.add_argument('--confirm', required=True, help='token printed by reclaim-plan')
            c.add_argument('--permanent', action='store_true', help='delete instead of moving to the Trash')
            c.add_argument('--trash-dir', type=Path, help='Trash folder on the source volume (default: that volume\'s Trash)')
        if cmd == 'ops':
            c.add_argument('--all', action='store_true', help='include finished operations')
        if cmd == 'relink-mount':
            c.add_argument('--from', dest='old_mount', required=True, help='the old mount point, e.g. "/Volumes/Old Name"')
            c.add_argument('--to', dest='new_mount', required=True, help='where the same volume (UUID) is mounted now')
            c.add_argument('--scan', action='append', default=None,
                           help='folder whose symlinks are retargeted (default: storage-policy production_roots)')
            c.add_argument('--json', dest='json_files', action='append', default=[], help='another JSON file to rewrite')
            c.add_argument('--apply', action='store_true', help='make the changes (default: dry run)')
    args = p.parse_args(argv)
    try:
        vault = Vault(args.config)
        if args.command == 'dependencies':
            result = dependencies(args.source)
            output = args.output.expanduser().resolve()
            source = Path(args.source).expanduser().resolve()
            if output == source or output.suffix.lower() == '.prproj':
                raise VaultError('dependency report must not overwrite a Premiere project')
            if output.exists():
                raise VaultError('dependency report already exists; use a new output filename')
            write_json(output, result, exclusive=True)
        elif args.command == 'register':
            result = vault.register(args.source)
        elif args.command == 'status':
            result = vault.status()
        elif args.command == 'archive':
            result = vault.archive(args.source, args.destination, args.exclude)
        elif args.command == 'verify':
            result = vault.verify(args.source)
        elif args.command == 'relink':
            if args.report and (args.report.exists() or args.report.suffix.lower() == '.prproj'):
                raise VaultError('relink report must be a new non-.prproj file')
            result = vault.relink(args.source, args.old_root, args.new_root, args.output)
            if args.report:
                write_json(args.report.expanduser(), result, exclusive=True)
        elif args.command == 'reclaim-plan':
            result = vault.reclaim_plan(args.source, args.archive, args.output, args.only,
                                        args.include_project_media, args.project_root, hasher=_journal_hasher(args))
        elif args.command == 'reclaim-apply':
            result = vault.reclaim_apply(args.source, args.confirm, args.permanent, args.trash_dir,
                                         hasher=_journal_hasher(args))
        elif args.command == 'relink-mount':
            scan, extra = args.scan, list(args.json_files)
            policy = Path(os.environ.get('FILM_EDITOR_STORAGE_POLICY') or home_dir() / 'storage-policy.json').expanduser()
            if policy.is_file():
                extra.append(str(policy))
                if scan is None:
                    scan = (json.loads(policy.read_text()).get('production_roots') or [])
            for f in ('productions.json',):
                if (home_dir() / f).is_file():
                    extra.append(str(home_dir() / f))
            result = relink_mount(args.config, args.old_mount, args.new_mount, args.apply, scan or [], extra)
        elif args.command == 'ops':
            pending = vault.journal.unfinished(args.all)
            result = {'journal': str(vault.journal.path), 'unfinished': len([o for o in pending if o['state'] != 'finished']),
                      'operations': pending}
        else:
            result = vault.restore(args.source, args.destination)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    except (VaultError, OSError, ValueError, KeyError) as e:
        print(f'BLOCKED: {e}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
