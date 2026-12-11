#!/usr/bin/env python3
"""Disk space and application-cache monitoring. Read-only: it measures and reports; it never deletes or moves.

Adobe applications keep large caches (Premiere media cache and peak files, After Effects disk cache, Photoshop
scratch) that grow silently on the internal disk. Clearing them is the application's job (its own preferences), done
by the designated operator; this tells you when it is time and where the space went.

    cache_watch.py report [--json]            free space on the internal volume and on each production root, plus
                                              the size of every known application cache that exists
    cache_watch.py gate [--min-free-gb N] [--cache-warn-gb N] [--cache-stop-gb N]
                                              exit 0 ok, 8 paused (same code as the memory gate) when free space is
                                              below the floor or one cache is above its stop size

Defaults: internal floor 60 GiB free (the storage policy's long-standing floor), caches warn at 20 GiB, stop at 60 GiB.
Cache locations are data (CACHES, plus the Premiere caches under the storage policy's paths.media_cache), measured with a bounded walk (at most 200000 entries; larger reports as a lower bound).
A production root on a disconnected drive is reported unavailable and is never replaced by the internal disk.
"""
import argparse
import json
import os
import shutil
import sys
from pathlib import Path

GIB = 1024 ** 3
WALK_LIMIT = 200_000
EXIT_PAUSED = 8
HOME = Path.home()
CACHES = {
    "premiere-media-cache": HOME / "Library/Application Support/Adobe/Common/Media Cache Files",
    "premiere-media-cache-db": HOME / "Library/Application Support/Adobe/Common/Media Cache",
    "premiere-peak-files": HOME / "Library/Application Support/Adobe/Common/Peak Files",
    "after-effects-disk-cache": HOME / "Library/Caches/Adobe/After Effects",
    "adobe-app-caches": HOME / "Library/Caches/Adobe",
    "photoshop-temp": HOME / "Library/Application Support/Adobe/Adobe Photoshop 2026/Temp",
    "premiere-metadata-cache": HOME / "Library/Application Support/Adobe/Common/Metadata Cache",
}


def configured_caches(policy=None):
    """The Premiere caches under the storage policy's `paths.media_cache`, the location the director moved them to
    (for example an external scratch drive). Premiere keeps `Media Cache`, `Media Cache Files` and `Peak Files` side
    by side in that folder; the policy may name the folder or its `Media Cache` child. {} when nothing is configured
    or the policy cannot be read (the defaults above are still measured)."""
    try:
        if policy is None:
            import storage
            policy = storage.load_policy()
        want = ((policy or {}).get("paths") or {}).get("media_cache")
    except Exception:  # noqa: BLE001 - a report never fails on the policy; storage.py reports it
        return {}
    if not want:
        return {}
    base = Path(want).expanduser()
    base = base.parent if base.name.casefold() == "media cache" else base
    return {"premiere-media-cache (configured)": base / "Media Cache Files",
            "premiere-media-cache-db (configured)": base / "Media Cache",
            "premiere-peak-files (configured)": base / "Peak Files"}


def tree_size(path, limit=WALK_LIMIT):
    """(bytes, exact): a bounded walk that does not follow symlinks."""
    total, seen = 0, 0
    for dp, dn, fn in os.walk(path, followlinks=False):
        for n in fn:
            seen += 1
            if seen > limit:
                return total, False
            try:
                total += os.lstat(os.path.join(dp, n)).st_size
            except OSError:
                pass
    return total, True


def volume(path):
    try:
        u = shutil.disk_usage(path)
    except OSError as e:
        return dict(path=str(path), available=False, problem=str(e))
    return dict(path=str(path), available=True, free_gb=round(u.free / GIB, 1), total_gb=round(u.total / GIB, 1))


def production_roots():
    try:
        import production_roots as pr
        return [dict(name=s["name"], available=s["available"], problems=s["problems"],
                     free_gib=s.get("free_gib"))
                for s in pr.check_all()]
    except Exception as e:
        return [dict(name="(production roots)", available=False, problems=[f"cannot read: {e}"])]


def report(caches=None, internal=None):
    caches = {**CACHES, **configured_caches()} if caches is None else caches
    rows, seen = [], set()
    for name, p in caches.items():
        if Path(p).is_dir():
            real = os.path.realpath(p)        # a cache moved elsewhere is often left behind as a symlink: measure once,
            if real in seen:                  # and say where it really is
                continue
            seen.add(real)
            size, exact = tree_size(real)
            row = dict(name=name, path=str(p), gb=round(size / GIB, 2), exact=exact)
            if real != str(p):
                row["resolved"] = real
            rows.append(row)
    return dict(internal=volume(internal or HOME), caches=rows, roots=production_roots())


def gate(rep, min_free_gb=60.0, warn_gb=20.0, stop_gb=60.0):
    stops, warns = [], []
    v = rep["internal"]
    if not v["available"]:
        stops.append(f"the internal volume cannot be read ({v.get('problem')})")
    elif v["free_gb"] < min_free_gb:
        stops.append(f"internal free space {v['free_gb']} GB is below {min_free_gb} GB")
    for c in rep["caches"]:
        if c["gb"] >= stop_gb:
            stops.append(f"{c['name']} is {c['gb']} GB (stop at {stop_gb} GB): clear it from the application")
        elif c["gb"] >= warn_gb:
            warns.append(f"{c['name']} is {c['gb']} GB (warn at {warn_gb} GB)")
    for r in rep["roots"]:
        if not r["available"]:
            warns.append(f"production root {r['name']} is unavailable: {(r.get('problems') or ['?'])[0]} "
                         "(work there waits; nothing falls back to the internal disk)")
    return dict(ok=not stops, stops=stops, warns=warns)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("report")
    r.add_argument("--json", action="store_true")
    g = sub.add_parser("gate")
    g.add_argument("--min-free-gb", type=float, default=60.0)
    g.add_argument("--cache-warn-gb", type=float, default=20.0)
    g.add_argument("--cache-stop-gb", type=float, default=60.0)
    a = ap.parse_args(argv)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    rep = report()
    if a.cmd == "report":
        print(json.dumps(rep, indent=1))
        return 0
    res = gate(rep, a.min_free_gb, a.cache_warn_gb, a.cache_stop_gb)
    for s in res["stops"]:
        print("STOP", s)
    for w in res["warns"]:
        print("WARN", w)
    print("cache watch: " + ("ok" if res["ok"] else "paused"))
    return 0 if res["ok"] else EXIT_PAUSED


if __name__ == "__main__":
    sys.exit(main())
