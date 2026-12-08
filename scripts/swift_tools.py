#!/usr/bin/env python3
"""Compile a Swift helper from scripts/ once per source version and cache the binary (SPLICE87). macOS only.

  swift_tools.py NAME        compile scripts/NAME.swift if needed and print the cached binary's path

The cache is <data home>/cache/bin/NAME-<sha256 of the source, 12 hex> (data home: FILM_EDITOR_HOME, else
~/.splice87), so an edited source compiles again and nothing is written beside the scripts. A missing swiftc stops
with `missing dependency: swiftc ...` (SystemExit), never a traceback. Used by photos_verify.py, media_catalog.py
(photos_kit.swift) and triage_sheets.py / deep_sheets.py (contact_sheet.swift).
"""
import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from splice_home import data_home  # noqa: E402


def cache_bin():
    return data_home() / "cache" / "bin"


def compiled(name, purpose=None, run=None):
    """Path (str) of the cached binary for scripts/<name>.swift, compiling it on first use.
    run: injectable subprocess.run (tests)."""
    run = run or subprocess.run
    src = HERE / f"{name}.swift"
    if sys.platform != "darwin" or not shutil.which("swiftc"):
        raise SystemExit(f"missing dependency: swiftc not found ({purpose or name} needs macOS with the Xcode Command "
                         f"Line Tools: `xcode-select --install`, after the director agrees); the tool is "
                         f"scripts/{name}.swift")
    cache = cache_bin()
    exe = cache / f"{name}-{hashlib.sha256(src.read_bytes()).hexdigest()[:12]}"
    if exe.is_file() and os.access(exe, os.X_OK):
        return str(exe)
    cache.mkdir(parents=True, exist_ok=True)
    tmp = cache / f".{name}.{os.getpid()}"
    r = run(["swiftc", "-O", str(src), "-o", str(tmp)], capture_output=True, text=True)
    if r.returncode:
        tmp.unlink(missing_ok=True)
        raise SystemExit(f"{name}.swift failed to compile:\n{(r.stderr or '')[-800:]}")
    os.replace(tmp, exe)
    return str(exe)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name", help="a Swift tool in scripts/, without .swift (photos_kit, contact_sheet)")
    a = ap.parse_args(argv)
    if not (HERE / f"{a.name}.swift").is_file():
        ap.error(f"no scripts/{a.name}.swift")
    print(compiled(a.name))
    return 0


if __name__ == "__main__":
    sys.exit(main())
