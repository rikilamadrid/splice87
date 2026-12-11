"""Publish a finished file under its final name without ever replacing what is there, on every volume SPLICE87 uses.

The final name only ever appears holding the complete, verified file:

1. A copy (the source is on another volume, or must be kept) goes first to a hidden partial in the destination's own
   directory, `.splice87-partial-<pid>-<token>`, is fsynced and is checked against the source by size and SHA-256.
   A file that is already complete on the destination's volume is published as it is, without a copy.
2. The complete file is then published by the strongest no-replace primitive the volume has:
   a hard link (`link` fails if the name exists), else the OS's no-replace rename (`renamex_np(RENAME_EXCL)` on
   macOS, `renameat2(RENAME_NOREPLACE)` on Linux), else a checked rename (below).
3. The source is removed only after the final name holds the verified file.

macOS exFAT has neither hard links nor RENAME_EXCL (both fail with ENOTSUP, errno 45; native acceptance 2026-12-11),
and no other primitive publishes a whole file exclusively there. The checked rename takes a per-name lock file
(`.splice87-publish-<hash>.lock`, created O_EXCL), checks that the final name is still free and renames the complete
file onto it. Every SPLICE87 publisher takes the same lock, so they never replace each other. RESIDUAL RACE: a writer
outside SPLICE87 (Premiere, Finder, another tool) that creates the same final name in the instant between the check
and the rename would be replaced by the rename. No exFAT primitive closes that window; the alternative (claiming
the name first with an empty O_EXCL placeholder) would instead leave an empty file under the final name after a
crash, which downstream steps would take for a finished deliverable.

Interruption: an exception at any step removes the partial this call made and leaves the source and the final name
untouched. A crash (power loss, SIGKILL) leaves at worst a hidden partial or a stale lock, never a file under the
final name. Both carry the owner's pid; `sweep(directory)` removes those whose process is gone (or that are older
than a day), and runs before every copy into that directory. Partial names have no media extension, so media scans
ignore them. Stale detection uses local pids: a partial from another host on a shared volume is only removed by age,
and if removed early its publish fails rather than publishing anything.

    publish(src, out)             move SRC (a complete file) to OUT; SRC is consumed only after OUT is complete
    publish(src, out, allow_copy=False)   same, but refuse (EXDEV) instead of copying across volumes
    publish_copy(src, out)        copy SRC to OUT; SRC is kept

All raise FileExistsError when OUT exists and return how OUT was published. Standard library only.
"""
import contextlib
import ctypes
import errno
import hashlib
import os
import shutil
import sys
import time
import uuid
from pathlib import Path

MiB = 1024 ** 2
PARTIAL_PREFIX = '.splice87-partial-'
LOCK_PREFIX = '.splice87-publish-'
LOCK_SUFFIX = '.lock'
STALE_PARTIAL_S = 24 * 3600       # a live copy keeps writing; a day-old untouched partial is abandoned
STALE_LOCK_S = 600                # the lock is held only for a check and one rename
LOCK_WAIT_S = 10.0

_EOPNOTSUPP = getattr(errno, 'EOPNOTSUPP', errno.ENOTSUP)
NO_LINK = (errno.EXDEV, errno.ENOTSUP, _EOPNOTSUPP, errno.EPERM, errno.ENOSYS, errno.EINVAL)
NO_EXCLUSIVE_RENAME = (errno.ENOTSUP, _EOPNOTSUPP, errno.EINVAL, errno.ENOSYS)


def rename_exclusive(src, out):
    """The OS's no-replace rename (raises FileExistsError if OUT exists, ENOTSUP where there is none)."""
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == 'darwin' and hasattr(libc, 'renamex_np'):
        result = libc.renamex_np(os.fsencode(src), os.fsencode(out), 4)  # RENAME_EXCL
    elif sys.platform.startswith('linux') and hasattr(libc, 'renameat2'):
        result = libc.renameat2(-100, os.fsencode(src), -100, os.fsencode(out), 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise OSError(errno.ENOTSUP, 'exclusive rename is unavailable', os.fspath(out))
    if result != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), os.fspath(out))


def is_partial(name):
    """Is NAME a SPLICE87 publish partial or publish lock (never a finished file)?"""
    name = Path(name).name
    return name.startswith(PARTIAL_PREFIX) or (name.startswith(LOCK_PREFIX) and name.endswith(LOCK_SUFFIX))


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OverflowError, ValueError):
        return True
    return True


def _owner(path):
    """The pid that made a partial (from its name) or a lock (from its content), or None."""
    name = path.name
    try:
        if name.startswith(PARTIAL_PREFIX):
            return int(name[len(PARTIAL_PREFIX):].split('-', 1)[0])
        return int(path.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def _stale(path, max_age):
    """Abandoned: its owner process is gone, or it has not been touched for MAX_AGE (a recycled pid after a crash).
    Age counts from the later of mtime and ctime: a staged partial carries its source's old mtime after copystat,
    but utime cannot set ctime back, so a live publish's partial never looks old."""
    try:
        st = path.lstat()
    except FileNotFoundError:
        return False
    pid = _owner(path)
    if pid is not None and pid != os.getpid() and not _alive(pid):
        return True
    return time.time() - max(st.st_mtime, st.st_ctime) > max_age


def sweep(directory):
    """Remove abandoned partials and stale locks in DIRECTORY (only names this module makes). Returns their names."""
    removed = []
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return removed
    for entry in entries:
        if not is_partial(entry.name) or not entry.is_file(follow_symlinks=False):
            continue
        path = Path(entry.path)
        if _stale(path, STALE_PARTIAL_S if entry.name.startswith(PARTIAL_PREFIX) else STALE_LOCK_S):
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
                removed.append(entry.name)
    return removed


def _fsync_dir(directory):
    with contextlib.suppress(OSError):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(MiB), b''):
            h.update(block)
    return h.hexdigest()


def _copy_blocks(source, target, digest):
    for block in iter(lambda: source.read(MiB), b''):
        digest.update(block)
        target.write(block)


def _stage_copy(src, directory, expected_sha256=None):
    """A complete, fsynced, verified copy of SRC as a hidden partial in DIRECTORY. Removed again on any failure."""
    sweep(directory)
    partial = Path(directory) / f'{PARTIAL_PREFIX}{os.getpid()}-{uuid.uuid4().hex[:12]}'
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        before = os.stat(src)
        digest = hashlib.sha256()
        with open(src, 'rb') as source, os.fdopen(fd, 'wb') as target:
            _copy_blocks(source, target, digest)
            target.flush()
            os.fsync(target.fileno())
        after = os.stat(src)
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise OSError(errno.EIO, 'source changed while it was copied; nothing published', os.fspath(src))
        if expected_sha256 is not None and digest.hexdigest() != expected_sha256:
            raise OSError(errno.EIO, 'source does not match its expected SHA-256; nothing published', os.fspath(src))
        if os.stat(partial).st_size != after.st_size or _sha256(partial) != digest.hexdigest():
            raise OSError(errno.EIO, 'copy does not match its source (size or SHA-256); nothing published',
                          os.fspath(partial))
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return partial


@contextlib.contextmanager
def _publish_lock(out):
    """Serialise SPLICE87 publishers of one final name (case-folded: exFAT and APFS are case-insensitive)."""
    key = hashlib.sha256(out.name.casefold().encode()).hexdigest()[:16]
    lock = out.parent / f'{LOCK_PREFIX}{key}{LOCK_SUFFIX}'
    deadline = time.monotonic() + LOCK_WAIT_S
    while True:
        try:
            fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            break
        except FileExistsError:
            if _stale(lock, STALE_LOCK_S):
                _break_stale_lock(lock)
                continue
            if time.monotonic() > deadline:
                raise OSError(errno.EBUSY, 'another publish of this name is in progress', os.fspath(out))
            time.sleep(0.05)
    token = f'{os.getpid()} {os.urandom(8).hex()}\n'
    try:
        os.write(fd, token.encode())
        os.close(fd)
        yield
    finally:
        with contextlib.suppress(OSError):
            if lock.read_text() == token:        # never remove a lock another publisher holds now
                lock.unlink()


def _break_stale_lock(lock):
    """Move a stale lock aside atomically, then confirm it was the stale one. If another publisher replaced it in
    between (we moved a live lock), put it back exclusively and let the caller wait."""
    aside = lock.with_name(f'{lock.name}.{os.getpid()}-{os.urandom(4).hex()}.broken')
    try:
        os.rename(lock, aside)
    except FileNotFoundError:
        return
    try:
        if _stale(aside, STALE_LOCK_S):
            return
        content = aside.read_bytes()
        with contextlib.suppress(FileExistsError):
            fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.write(fd, content)
            os.close(fd)
    finally:
        aside.unlink(missing_ok=True)


def _checked_rename(path, out):
    with _publish_lock(out):
        if os.path.lexists(out):
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), os.fspath(out))
        os.rename(path, out)      # residual race: see the module docstring


def _finalize(path, out, try_link=True):
    """Publish the complete file PATH (same volume as OUT) under OUT, never replacing OUT. PATH is consumed."""
    if try_link:
        try:
            os.link(path, out)
        except FileExistsError:
            raise
        except OSError as e:
            if e.errno not in NO_LINK:
                raise
        else:
            os.unlink(path)
            _fsync_dir(out.parent)
            return 'link'
    try:
        rename_exclusive(path, out)
        method = 'rename-exclusive'
    except FileExistsError:
        raise
    except OSError as e:
        if e.errno not in NO_EXCLUSIVE_RENAME:
            raise
        _checked_rename(path, out)
        method = 'checked-rename'
    _fsync_dir(out.parent)
    return method


def _same_volume(path, directory):
    return os.stat(path).st_dev == os.stat(directory).st_dev


def _refuse_existing(out):
    if os.path.lexists(out):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), os.fspath(out))


def _publish_copied(src, out, expected_sha256=None):
    _refuse_existing(out)                     # fail before copying a large file for nothing
    partial = _stage_copy(src, out.parent, expected_sha256)
    try:
        how = 'copy+' + _finalize(partial, out)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    with contextlib.suppress(OSError):
        shutil.copystat(src, out)        # mode and times, as a move would keep them; only once published, so a
    return how                           # partial in flight always has a fresh mtime and is never swept as stale


def publish(src, out, allow_copy=True):
    """Move the complete file SRC to OUT without replacing anything at OUT. SRC is removed only once OUT holds it.

    Across volumes the file is copied to a verified partial beside OUT first (allow_copy=False raises EXDEV instead).
    """
    src, out = Path(src), Path(out)
    try:
        os.link(src, out)
    except FileExistsError:
        raise
    except OSError as e:
        if e.errno not in NO_LINK or (e.errno == errno.EXDEV and not allow_copy):
            raise
    else:
        os.unlink(src)
        _fsync_dir(out.parent)
        return 'link'
    if not _same_volume(src, out.parent):
        if not allow_copy:
            raise OSError(errno.EXDEV, os.strerror(errno.EXDEV), os.fspath(out))
        method = _publish_copied(src, out)
        os.unlink(src)
        return method
    return _finalize(src, out, try_link=False)


def publish_copy(src, out, expected_sha256=None):
    """Copy SRC to OUT without replacing anything at OUT; SRC is kept. OUT appears only complete and verified."""
    return _publish_copied(Path(src), Path(out), expected_sha256)
