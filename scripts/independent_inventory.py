#!/usr/bin/env python3
"""Media inventory of independent editor projects: MLT, Kdenlive and FableCut.

Read-only. Lists every media path a saved project references, so that retention and cleanup can protect that media
instead of refusing because the project's dependencies are unknown.

  independent_inventory.py PROJECT [--json]      PROJECT: a .mlt, a .kdenlive, a FableCut editor/project.json or
                                                 editor/projects/index.json

What counts as a reference (over-matching only protects more):
  * MLT and Kdenlive: the `resource` of every producer and chain (a timewarp `speed:` prefix removed),
    `warp_resource`, proxies and original URLs (`kdenlive:proxy`, `kdenlive:originalurl`), luma files, and any other
    property or attribute whose value is an absolute path or file URL. A nested .mlt or .kdenlive that a producer
    plays is read too, and its media count as the outer project's. Relative paths resolve against the document's
    `root` attribute, else the project file's folder.
  * FableCut: every media `src` (the editor serves `/media/NAME` from the `media` folder next to the project),
    `proxyOf`, and any other path-like string field. Relative paths resolve against the editor data folder.
A project that cannot be read, or whose nested project cannot be read, is an error: its references are unknown and
the caller must keep everything.
"""

import argparse
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote, urlparse

LIMIT = 64 * 1024 * 1024            # a larger project file is refused as unreadable, never half-read
MLT_SUFFIXES = {".mlt", ".kdenlive"}
MLT_PATH_PROPERTIES = {"resource", "warp_resource", "kdenlive:proxy", "kdenlive:originalurl", "luma",
                       "luma.resource", "composite.luma", "av.file", "filename", "kdenlive:clip_url"}
# producer resources that are services or colours, not files
MLT_NON_PATHS = re.compile(r"^(black|white|transparent|colou?r:.*|#[0-9a-f]{6,8}|0x[0-9a-f]{6,8}|<\w+>|-1?|"
                           r"[0-9a-f]{8})$", re.IGNORECASE)
TIMEWARP = re.compile(r"^-?\d+(\.\d+)?:(?=.)")
FABLECUT_PATH_KEYS = {"src", "proxyof", "file", "path", "url", "resource", "poster", "thumbnail", "waveform",
                      "filmstrip", "source"}
FABLECUT_MEDIA_PREFIX = "/media/"


class InventoryError(ValueError):
    """The project cannot be read: its references are unknown."""


def kind_of(path):
    """'mlt' for .mlt and .kdenlive, 'fablecut' for a FableCut editor project or project index, else None."""
    path = Path(path)
    if path.suffix.casefold() in MLT_SUFFIXES:
        return "mlt"
    parts = [p.casefold() for p in path.parts]
    if parts[-2:] == ["editor", "project.json"] or parts[-3:] == ["editor", "projects", "index.json"]:
        return "fablecut"
    return None


def _read(path):
    path = Path(path)
    if path.is_symlink():
        raise InventoryError(f"{path} is a symlink")
    if not path.is_file():
        raise InventoryError(f"{path} is not a regular file")
    if path.stat().st_size > LIMIT:
        raise InventoryError(f"{path} is larger than {LIMIT // (1024 * 1024)} MiB")
    return path.read_bytes()


def _file_url(value):
    if value.casefold().startswith("file://"):
        return unquote(urlparse(value).path)
    return value


def _looks_like_path(value):
    if not value or len(value) > 4096 or "\n" in value or "\x00" in value:
        return False
    if re.match(r"^[a-z][a-z0-9+.-]*://", value, re.IGNORECASE) and not value.casefold().startswith("file://"):
        return False                                                  # http(s), data and other remote URLs
    value = _file_url(value)
    return value.startswith(("/", "~")) or "/" in value or bool(Path(value).suffix)


def _resolve(value, base):
    value = os.path.expanduser(_file_url(value))
    return os.path.normpath(value if os.path.isabs(value) else os.path.join(base, value))


def _mlt(path, refs, seen):
    real = os.path.realpath(path)
    if real in seen:
        return
    seen.add(real)
    try:
        doc = ET.fromstring(_read(path))
    except ET.ParseError as error:
        raise InventoryError(f"{path} is not readable MLT XML ({error})") from error
    if doc.tag != "mlt":
        raise InventoryError(f"{path} has no MLT project root")
    root_attr = doc.get("root") or ""
    base = root_attr if os.path.isabs(root_attr) else os.path.join(os.path.dirname(path), root_attr)
    for element in doc.iter():
        service = next((p.text for p in element.findall("property") if p.get("name") == "mlt_service"), None)
        candidates = [(name, value) for name, value in element.attrib.items() if name in MLT_PATH_PROPERTIES]
        candidates += [(p.get("name") or "", (p.text or "").strip()) for p in element.findall("property")]
        for name, value in candidates:
            if not value:
                continue
            bare = name
            values = [value]
            if bare == "resource" and TIMEWARP.match(value):        # timewarp "speed:path"; both kept if ambiguous
                values = [TIMEWARP.sub("", value)] + ([] if service == "timewarp" else [value])
            known = bare in MLT_PATH_PROPERTIES
            role = "proxy" if bare == "kdenlive:proxy" else ("original" if bare == "kdenlive:originalurl" else bare)
            for value in values:
                if known and (MLT_NON_PATHS.match(value) or not _looks_like_path(value)):
                    continue
                if not known and not (value.startswith("/") or value.casefold().startswith("file://")):
                    continue
                if not _looks_like_path(value):
                    continue
                resolved = _resolve(value, base)
                refs.append({"path": resolved, "raw": value, "role": role, "project": str(path)})
                if Path(resolved).suffix.casefold() in MLT_SUFFIXES and os.path.lexists(resolved):
                    _mlt(resolved, refs, seen)                        # a nested sequence: its media count too


def _strings(doc, key=None):
    if isinstance(doc, str):
        yield key, doc
    elif isinstance(doc, dict):
        for k, v in doc.items():
            yield from _strings(v, str(k))
    elif isinstance(doc, list):
        for v in doc:
            yield from _strings(v, key)


def _fablecut_document(path, data, refs):
    try:
        doc = json.loads(_read(path))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise InventoryError(f"{path} is not readable JSON ({error})") from error
    for key, value in _strings(doc):
        name = (key or "").casefold()
        if name not in FABLECUT_PATH_KEYS and not (value.startswith("/") and Path(value).suffix):
            continue
        if value.startswith(FABLECUT_MEDIA_PREFIX):
            resolved = os.path.normpath(os.path.join(data, "media", unquote(value[len(FABLECUT_MEDIA_PREFIX):])))
        elif value.startswith("/api/") or not _looks_like_path(value):
            continue
        else:
            resolved = _resolve(value, data)
        role = "proxy-of" if name == "proxyof" else (name or "path")
        refs.append({"path": resolved, "raw": value, "role": role, "project": str(path)})


def _fablecut(path, refs):
    path = Path(path)
    if path.name.casefold() == "index.json":
        data = path.parent.parent
        _fablecut_document(path, data, refs)
        for document in sorted(path.parent.rglob("*.json")):
            if document != path:
                _fablecut_document(document, data, refs)
    else:
        _fablecut_document(path, path.parent, refs)


def inventory(path):
    """{project, kind, references: [{path, raw, role, project, exists}], missing: [path]}.

    Raises InventoryError when the project, or a nested project it plays, cannot be read."""
    path = Path(path)
    kind = kind_of(path)
    refs = []
    try:
        if kind == "mlt":
            _mlt(path, refs, set())
        elif kind == "fablecut":
            _fablecut(path, refs)
        else:
            raise InventoryError(f"{path} is not an MLT, Kdenlive or FableCut project")
    except OSError as error:
        raise InventoryError(f"cannot read {path} ({error.strerror or error})") from error
    unique = {}
    for ref in refs:
        unique.setdefault((ref["path"], ref["role"], ref["project"]), ref)
    references = []
    for ref in unique.values():
        ref["exists"] = os.path.lexists(ref["path"])
        references.append(ref)
    missing = sorted({r["path"] for r in references if not r["exists"]})
    return {"project": str(path), "kind": kind, "references": references, "missing": missing}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("project")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = inventory(args.project)
    except InventoryError as error:
        print(f"unverified: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"{report['project']} ({report['kind']}): {len(report['references'])} references, "
              f"{len(report['missing'])} missing")
        for ref in report["references"]:
            print(f"  {'MISSING ' if not ref['exists'] else ''}{ref['role']}: {ref['path']}")
    return 1 if report["missing"] else 0


if __name__ == "__main__":
    sys.exit(main())
