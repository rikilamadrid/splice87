#!/usr/bin/env python3
"""Reclaim only expired, SPLICE87-owned transient files. Default is a preview."""

import argparse
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import time

# The maintenance LaunchAgent can use this script before the next runtime is installed.
if not Path(__file__).with_name("storage.py").is_file():
    sys.path.insert(0, str(Path.home() / ".agents/skills/splice87/scripts"))
import scratch
import storage


EXPIRY = 48 * 3600
MAX_ENTRIES = 12
MAX_BYTES = 2 * 1024**3
RENDER_CACHE = re.compile(r"motion_render-[0-9a-f]{12}")


def expired_process(pid):
    if type(pid) is not int or pid < 2:
        return False
    try:
        os.kill(pid, 0)
    except OSError as exc:
        return exc.errno == errno.ESRCH
    return False


def measure(path, directory, cutoff, device):
    pending = [path]
    total = 0
    while pending:
        item = pending.pop()
        info = item.lstat()
        if info.st_dev != device or info.st_uid != os.getuid() or info.st_mtime >= cutoff:
            return None
        if stat.S_ISDIR(info.st_mode) and directory:
            pending.extend(item.iterdir())
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return None
        total += info.st_blocks * 512
        if total > MAX_BYTES:
            return None
    return total


def marked_orphan(path):
    try:
        marker = path / scratch.MARKER
        info = marker.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 8192:
            return False
        metadata = json.loads(marker.read_text())
        name = metadata.get("name")
        return (metadata.get("keep") is False and isinstance(name, str) and bool(name)
                and path.name.startswith(f"{name}-") and expired_process(metadata.get("pid")))
    except (OSError, ValueError, AttributeError):
        return False


def protected_renderers(home):
    runtime_dirs = (Path.home() / ".agents/skills/splice87", Path.home() / ".claude/skills/splice87")
    names = set()
    for runtime in (*runtime_dirs, *sorted((home / "runtime").glob("v*"))):
        renderer = runtime / "scripts/motion_render.swift"
        if renderer.is_file():
            digest = hashlib.sha256(renderer.read_bytes()).hexdigest()[:12]
            names.add(f"motion_render-{digest}")
    return names


def candidates(home, errors):
    cache = home / "cache"
    if cache.is_dir() and not cache.is_symlink():
        renderers = (path for path in cache.iterdir() if RENDER_CACHE.fullmatch(path.name)
                     and path.is_file() and not path.is_symlink())
        protected = protected_renderers(home)
        older = sorted(renderers, key=lambda p: p.stat().st_mtime, reverse=True)[2:]
        yield from ((path, False) for path in older if path.name not in protected)
    # The registered external root is handled only when its UUID and mount verify.
    roots = {Path(tempfile.gettempdir()).resolve() / "splice87-jobs"}
    try:
        choice = scratch.scratch_choice()
        if choice["source"] == "storage-roots" and not scratch.scratch_problems(choice):
            roots.add(choice["path"])
    except (OSError, ValueError, storage.StorageRefused) as exc:
        errors.append(f"registered scratch root skipped: {exc}")
    for root in sorted(roots):
        try:          # a root the LaunchAgent may not read must not hide what the others gave back
            jobs = ([path for path in sorted(root.iterdir()) if path.is_dir() and not path.is_symlink()]
                    if root.is_dir() and not root.is_symlink() and root.resolve() == root else [])
        except OSError as exc:
            errors.append(f"{root} skipped: {exc}")
            continue
        yield from ((path, True) for path in jobs if marked_orphan(path))


def reclaim(home, apply=False, now=None):
    cutoff = (time.time() if now is None else now) - EXPIRY
    report = {"applied": apply, "entries": [], "allocated_bytes": 0, "errors": []}
    for path, directory in candidates(home, report["errors"]):
        if len(report["entries"]) >= MAX_ENTRIES:
            break
        try:
            original = path.lstat()
            size = measure(path, directory, cutoff, original.st_dev)
            if size is None or size + report["allocated_bytes"] > MAX_BYTES:
                continue
            busy = storage.open_paths([path])
            if busy is None or storage.open_inside(busy, path):
                continue
            if (not os.path.samestat(original, path.lstat())
                    or measure(path, directory, cutoff, original.st_dev) != size
                    or directory and not marked_orphan(path)):
                continue
        except OSError:
            continue
        if apply:
            try:
                if directory:
                    shutil.rmtree(path)
                else:
                    path.unlink()
            except OSError as exc:
                report["errors"].append(f"{path} may be partly removed: {exc}")
                continue
        report["entries"].append(str(path))
        report["allocated_bytes"] += size
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    home = storage.home_dir().resolve()
    lock = home / "storage/studio-reclaim.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"skipped": "a reclamation run is already in progress"}))
            return
        print(json.dumps(reclaim(home, apply=args.apply)))


if __name__ == "__main__":
    main()
