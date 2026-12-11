"""Publish a finished file under its final name without ever replacing what is already there, on every volume.

The usual route is a hard link (exclusive by nature). A volume without hard links falls back to the OS's no-replace
rename. macOS exFAT has neither (both fail with ENOTSUP, errno 45; native acceptance 2026-12-11), so the last
fallback claims the final name with an EMPTY O_EXCL placeholder and renames a complete, fsynced file in the same
directory over it. The final name therefore never holds a partial file: after a crash it holds either nothing, an
empty placeholder, or the whole file. Any failure removes the placeholder and the temporary copy this call made,
never a file it did not create.

    publish(src, out)        move SRC (a complete file) to OUT; SRC is consumed
    publish_copy(src, out)   copy SRC to OUT; SRC is kept

Both raise FileExistsError when OUT exists. Standard library only.
"""
import ctypes
import errno
import os
import shutil
import sys
import tempfile
from pathlib import Path

MiB = 1024 ** 2
NO_LINK = (errno.EXDEV, errno.ENOTSUP, errno.EPERM, errno.ENOSYS, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP))
NO_EXCLUSIVE_RENAME = (errno.ENOTSUP, errno.EINVAL, errno.ENOSYS, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP))


def rename_exclusive(src, out):
    """Use the OS's no-replace rename when a filesystem has no hard links."""
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        result = libc.renamex_np(os.fsencode(src), os.fsencode(out), 4)  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, os.fsencode(src), -100, os.fsencode(out), 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise OSError(errno.ENOTSUP, "exclusive rename is unavailable", os.fspath(out))
    if result != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), os.fspath(out))


def _staged_copy(src, directory):
    """A complete, fsynced copy of SRC in DIRECTORY (same volume as the destination)."""
    fd, tmp = tempfile.mkstemp(prefix=".publish-", dir=directory)
    try:
        with open(src, "rb") as source, os.fdopen(fd, "wb") as target:
            shutil.copyfileobj(source, target, MiB)
            target.flush()
            os.fsync(target.fileno())
        shutil.copystat(src, tmp)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return Path(tmp)


def claim_and_replace(src, out, keep_src=False):
    """Claim OUT with an empty O_EXCL placeholder, then rename a complete file over it: SRC itself when it is on the
    same volume and may be consumed, else a staged copy in OUT's directory. FileExistsError if OUT exists."""
    out = Path(out)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    placeholder = os.fstat(fd)
    os.close(fd)
    staged = None
    try:
        same_volume = os.stat(src).st_dev == placeholder.st_dev
        if keep_src or not same_volume:
            staged = _staged_copy(src, out.parent)
        os.replace(staged or src, out)
    except BaseException:
        if staged is not None:
            staged.unlink(missing_ok=True)
        try:
            if os.path.samestat(placeholder, out.lstat()):
                out.unlink()                 # only our own empty placeholder, never a file that replaced it
        except FileNotFoundError:
            pass
        raise
    if staged is not None and not keep_src:
        os.unlink(src)


def publish(src, out):
    """Move SRC to OUT without replacing anything at OUT (SRC is consumed)."""
    try:
        os.link(src, out)
    except FileExistsError:
        raise
    except OSError as e:
        if e.errno not in NO_LINK:
            raise
        try:
            rename_exclusive(src, out)
            return
        except FileExistsError:
            raise
        except OSError as r:
            if r.errno not in NO_EXCLUSIVE_RENAME + (errno.EXDEV,):
                raise
        claim_and_replace(src, out)
        return
    os.unlink(src)


def publish_copy(src, out):
    """Copy SRC to OUT without replacing anything at OUT (SRC is kept)."""
    claim_and_replace(src, out, keep_src=True)
