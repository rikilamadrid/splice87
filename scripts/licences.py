#!/usr/bin/env python3
"""Licence and provenance registry check (SPLICE87). Standard library only; runs and launches nothing.

  licences.py check [--json]                       exit 0 when every backend, backend dependency and shipped asset is
                                                   covered by LICENSES/registry.json, 1 with the problems listed
  licences.py unverified [--json]                  the entries whose licence is not verified or documented
  licences.py show ID                              one entry
  licences.py assets --production EDIT.json [--variant V] [--backend ID] [--project ROOT] [--json]
                                                   the source, licence and provenance of every asset a build would use

`LICENSES/registry.json` is the one machine-readable record of every third-party engine, tool, data set, font and
asset the skill can use. licence_status says how well each licence is known: `verified` (the upstream licence or
agreement was read; the evidence says how), `documented` (the repository states it, the upstream terms were not re-read) or
`unverified` (no licence fact is recorded, and none is invented). The check keeps the skill independently
distributable: a backend manifest, a manifest dependency or a shipped asset without an entry fails it.

Per production, `build_provenance()` produces the record a build receipt carries: the engines used with their
licences, and every media asset the built scope uses with its source, licence and provenance class (taken from the
production's own `provenance`, and `unverified` when the production did not record them), plus the fonts the titles
name, and (given the production root) the user-supplied analysis models and VLM endpoints it used
(model_provenance.py: file name, size, SHA-256 or endpoint identity, declared source and licence). Like system fonts
they stay `unverified`; one that was used but has no record refuses a build that insists on provenance. Exit codes: 0 ok, 1 problems found, 2 usage or unreadable input.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
sys.path.insert(0, str(HERE))

REGISTRY = SKILL / "LICENSES" / "registry.json"
MANIFESTS = SKILL / "references" / "backends"
SCHEMA = "splice87.licences/1"
PROVENANCE_SCHEMA = "splice87.provenance/1"
LICENCE_STATUS = ("verified", "documented", "unverified")
KINDS = ("application", "engine", "tool", "library", "data", "font", "style", "media", "generated", "original",
         "user-media")
DISTRIBUTION = ("bundled", "not-bundled", "downloaded-on-demand", "generated", "user-supplied", "user-supplied checkout")
UNVERIFIED = "unverified"
# What may ship inside the skill. A `bundled` entry needs a known licence (verified or documented) whose SPDX
# identifiers are all on this list: permissive licences, the SIL Open Font License for fonts, CC0, public domain, and
# CC-BY (which also needs its attribution recorded). Copyleft, proprietary, non-commercial and unknown licences are
# not distributable with the skill; such tools stay `not-bundled` (the user installs them).
REDISTRIBUTABLE_SPDX = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "0BSD", "Zlib", "BSL-1.0",
                        "Unlicense", "OFL-1.1", "CC0-1.0", "public-domain", "CC-BY-2.0", "CC-BY-3.0", "CC-BY-4.0"}
ATTRIBUTION_REQUIRED = re.compile(r"CC-BY-")
NOT_REDISTRIBUTABLE = re.compile(r"(?<![A-Za-z])L?A?GPL|proprietary|commercial|non-?commercial|\bNC\b|\bND\b|"
                                 r"freeware|unverified|all rights reserved", re.IGNORECASE)
# Anything with one of these extensions that ships with the skill is an asset and needs an entry, wherever it is.
ASSET_SUFFIXES = {".ttf", ".otf", ".woff", ".woff2", ".eot", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico",
                  ".icns", ".tif", ".tiff", ".heic", ".mp3", ".wav", ".aif", ".aiff", ".m4a", ".flac", ".ogg", ".mp4",
                  ".mov", ".m4v", ".mkv", ".psd", ".ai", ".mogrt", ".zxp", ".ccx"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache"}


class RegistryError(Exception):
    """The registry or a production could not be read as the contract requires."""


def load_registry(path=None):
    try:
        doc = json.loads(Path(path or REGISTRY).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise RegistryError(f"{path or REGISTRY} is not readable JSON ({e})")
    if not (isinstance(doc, dict) and doc.get("schema") == SCHEMA):
        raise RegistryError(f"the registry schema must be {SCHEMA}")
    return doc


def _glob(pattern):
    """A relative-path glob: `**` crosses folders, `*` and `?` do not."""
    out, i = [], 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("".join(out) + r"\Z")


def _covers(entry, rel):
    return (any(_glob(p).match(rel) for p in entry.get("covers", []))
            and not any(_glob(p).match(rel) for p in entry.get("exclude", [])))


def shipped_files(root=SKILL):
    """Relative posix paths of the files that ship: tracked files when the folder is a git checkout, else a walk."""
    root = Path(root)
    if (root / ".git").exists():
        r = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, timeout=60)
        if r.returncode == 0:
            return sorted(p for p in r.stdout.decode("utf-8", "surrogateescape").split("\0") if p
                          and (root / p).is_file())
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*")
                  if p.is_file() and not (SKIP_DIRS & set(p.relative_to(root).parts)))


def _is_asset(rel, roots):
    return any(rel == r or rel.startswith(r.rstrip("/") + "/") for r in roots) or Path(rel).suffix.lower() in ASSET_SUFFIXES


def entry_problems(e):
    probs, where = [], f"entry {e.get('id')!r}"
    for k in ("id", "name", "use", "provenance"):
        if not isinstance(e.get(k), str) or not e[k].strip():
            probs.append(f"{where}: {k} must be a non-empty string")
    if e.get("kind") not in KINDS:
        probs.append(f"{where}: kind must be one of {', '.join(KINDS)}")
    if e.get("distribution") not in DISTRIBUTION:
        probs.append(f"{where}: distribution must be one of {', '.join(DISTRIBUTION)}")
    status = e.get("licence_status")
    if status not in LICENCE_STATUS:
        probs.append(f"{where}: licence_status must be one of {', '.join(LICENCE_STATUS)}")
    if not isinstance(e.get("licence"), str) or not e["licence"].strip():
        probs.append(f"{where}: licence must be a non-empty string ('{UNVERIFIED}' when none is recorded)")
    ev = e.get("evidence")
    if not (isinstance(ev, list) and ev and all(isinstance(x, str) and x for x in ev)):
        probs.append(f"{where}: evidence must list where the licence statement comes from")
    if status == "unverified":
        if e.get("licence") != UNVERIFIED:
            probs.append(f"{where}: an unverified entry's licence must be '{UNVERIFIED}', not a guess")
        if not (isinstance(e.get("note"), str) and e["note"].strip()):
            probs.append(f"{where}: an unverified entry needs a note saying what is and is not known")
    elif status in ("verified", "documented") and e.get("licence") == UNVERIFIED:
        probs.append(f"{where}: licence_status {status} contradicts a licence of '{UNVERIFIED}'")
    if e.get("kind") == "font" and e.get("distribution") == "bundled" and not e.get("licence_files"):
        probs.append(f"{where}: a bundled font keeps its licence file next to it (licence_files)")
    if e.get("distribution") == "bundled":
        probs += bundled_problems(e, where)
    for k in ("covers", "exclude", "licence_files", "uses", "dependency_names", "families"):
        if k in e and not (isinstance(e[k], list) and all(isinstance(x, str) and x for x in e[k])):
            probs.append(f"{where}: {k} must be a list of non-empty strings")
    return probs


def spdx_ids(expression):
    return [t for t in re.split(r"\s+(?:AND|OR|WITH)\s+|[()]|\s*,\s*", str(expression or "")) if t.strip()]


def bundled_problems(e, where):
    """Whether an entry may ship inside the skill: a known licence, on the redistributable list."""
    probs = []
    if e.get("licence_status") not in ("verified", "documented"):
        probs.append(f"{where}: bundled, but its licence is {e.get('licence_status')!r}: only a verified or documented "
                     "licence may ship with the skill")
    ids = [i.strip() for i in spdx_ids(e.get("spdx"))]
    if not ids:
        probs.append(f"{where}: bundled, but it names no SPDX identifier (spdx) to check against the redistributable list")
    for i in ids:
        if i not in REDISTRIBUTABLE_SPDX:
            probs.append(f"{where}: bundled under {i}, which is not on the redistributable list "
                         f"({', '.join(sorted(REDISTRIBUTABLE_SPDX))})")
    if NOT_REDISTRIBUTABLE.search(str(e.get("licence") or "")):
        probs.append(f"{where}: bundled, but its licence text ({e.get('licence')!r}) names a licence that may not be "
                     "redistributed with the skill")
    if any(ATTRIBUTION_REQUIRED.match(i) for i in ids) and not (isinstance(e.get("attribution"), str) and e["attribution"].strip()):
        probs.append(f"{where}: a CC-BY licence needs its attribution recorded (attribution)")
    return probs


def check(registry=None, manifests=None, files=None, root=SKILL):
    """-> problems (empty when the registry covers every backend, dependency and shipped asset)."""
    reg = registry if registry is not None else load_registry()
    if manifests is None:
        manifests = {}
        for p in sorted(MANIFESTS.glob("*.json")):
            m = json.loads(p.read_text(encoding="utf-8"))
            manifests[m["id"]] = m
    root = Path(root)
    probs, entries = [], {}
    for e in reg.get("entries", []):
        probs += entry_problems(e)
        if e.get("id") in entries:
            probs.append(f"entry {e['id']!r} is listed twice")
        entries[e.get("id")] = e
    # every backend: an entry for what it uses, and for every dependency it names
    backends = reg.get("backends", {})
    for bid, m in sorted(manifests.items()):
        row = backends.get(bid)
        if not row or not row.get("uses"):
            probs.append(f"backend {bid}: no licence entries (registry backends.{bid}.uses)")
            continue
        for ref in row["uses"]:
            if ref not in entries:
                probs.append(f"backend {bid}: uses {ref!r}, which has no registry entry")
        names = {n for ref in row["uses"] for n in (entries.get(ref) or {}).get("dependency_names", [])}
        for dep in m.get("dependencies", []):
            if dep["name"] not in names:
                probs.append(f"backend {bid}: dependency {dep['name']!r} is not covered by any registry entry it uses")
    for bid in backends:
        if bid not in manifests:
            probs.append(f"registry names backend {bid!r}, which has no manifest")
    # every shipped asset: exactly one entry covers it
    roots = reg.get("bundled_roots", [])
    for rel in (files if files is not None else shipped_files(root)):
        if not _is_asset(rel, roots):
            continue
        hits = sorted(e["id"] for e in entries.values() if _covers(e, rel))
        if not hits:
            probs.append(f"asset {rel}: no registry entry covers it (add its licence and provenance)")
        elif len(hits) > 1:
            probs.append(f"asset {rel}: covered by more than one entry ({', '.join(hits)})")
        elif entries[hits[0]].get("distribution") != "bundled":
            probs.append(f"asset {rel}: ships with the skill, but {hits[0]} says it is "
                         f"{entries[hits[0]].get('distribution')!r}, not bundled")
    # a licence file or notice an entry points at must exist and say what it should
    for e in entries.values():
        for lf in e.get("licence_files", []):
            if not (root / lf).is_file():
                probs.append(f"entry {e['id']!r}: licence file {lf} is missing")
        if e.get("notice"):
            notice = root / e["notice"]
            if not notice.is_file() or e.get("notice_contains", e["name"]) not in notice.read_text(encoding="utf-8"):
                probs.append(f"entry {e['id']!r}: {e['notice']} does not carry its notice")
    return probs


def unverified(registry=None):
    reg = registry if registry is not None else load_registry()
    return [{"id": e["id"], "name": e["name"], "note": e.get("note", "")}
            for e in reg["entries"] if e.get("licence_status") == "unverified"]


# ------------------------------------------------------------------ per production
def _entry_row(e):
    return {"id": e["id"], "name": e["name"], "licence": e["licence"], "licence_status": e["licence_status"],
            "distribution": e["distribution"], "source": e.get("source")}


def engines_record(backend, registry=None, manifests=None):
    """The registry entries behind a backend, as the build receipt records them."""
    reg = registry if registry is not None else load_registry()
    by_id = {e["id"]: e for e in reg["entries"]}
    row = reg.get("backends", {}).get(backend)
    if not row:
        return [{"id": None, "name": backend, "licence": UNVERIFIED, "licence_status": "unverified",
                 "distribution": None, "source": None, "note": "no registry entry for this backend"}]
    return [_entry_row(by_id[r]) for r in row["uses"] if r in by_id]


def _media_used(production, variant):
    import production_model as pm
    counts = {}
    for row in pm.elements(production, variant):
        media = (row.get("element") or {}).get("media")
        if isinstance(media, str):
            counts[media] = counts.get(media, 0) + 1
    return counts


def asset_records(production, variant="default"):
    """Every media asset the built scope uses, with source, licence and provenance. What the production did not
    record is `unverified`, never filled in."""
    used = _media_used(production, variant)
    out = []
    for m in production.get("media", []):
        if m.get("id") not in used:
            continue
        pv = m.get("provenance") if isinstance(m.get("provenance"), dict) else {}
        missing = [k for k, v in (("class", pv.get("class")), ("source", pv.get("source")),
                                  ("licence", pv.get("licence"))) if not (isinstance(v, str) and v.strip())]
        out.append({"id": m["id"], "file": m.get("file"), "kind": m.get("kind"), "sha256": m.get("sha256"),
                    "elements": used[m["id"]], "source": pv.get("source") or UNVERIFIED,
                    "licence": pv.get("licence") or UNVERIFIED, "provenance_class": pv.get("class") or UNVERIFIED,
                    "status": "recorded" if not missing else UNVERIFIED, "missing": missing})
    return out


def font_records(production, variant="default", registry=None):
    import production_model as pm
    reg = registry if registry is not None else load_registry()
    bundled = {fam: e for e in reg["entries"] if e.get("distribution") == "bundled" for fam in e.get("families", [])}
    families = sorted({r["element"]["font"] for r in pm.elements(production, variant)
                       if isinstance(r["element"].get("font"), str)})
    out = []
    for fam in families:
        e = bundled.get(fam)
        out.append({"family": fam, "source": "bundled" if e else "system",
                    "licence": e["licence"] if e else UNVERIFIED,
                    "licence_status": e["licence_status"] if e else "unverified", "entry": e["id"] if e else "system-fonts"})
    return out


def model_records(project):
    """The analysis models and VLM endpoints the production used (model_provenance.py), [] without a root."""
    import model_provenance
    return model_provenance.records(project)


def build_provenance(production, backend, variant="default", registry=None, registry_path=None, project=None):
    """The licence and provenance block of a build receipt (see the module docstring)."""
    reg = registry if registry is not None else load_registry(registry_path)
    path = Path(registry_path or REGISTRY)
    import hashlib
    digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    engines = engines_record(backend, reg)
    assets = asset_records(production, variant)
    fonts = font_records(production, variant, reg)
    try:
        models, models_error = model_records(project), None
    except (OSError, ValueError) as e:            # the ledger, not the registry: keep the rest of the block
        models, models_error = [], f"model provenance ledger unreadable ({e})"
    return {"schema": PROVENANCE_SCHEMA, "registry": {"path": "LICENSES/registry.json", "sha256": digest,
                                                      "checked_on": reg.get("checked_on")},
            "backend": backend, "variant": variant, "engines": engines, "assets": assets, "fonts": fonts,
            "models": models, **({"models_error": models_error} if models_error else {}),
            "summary": {"assets": len(assets), "assets_unverified": sum(1 for a in assets if a["status"] != "recorded"),
                        "engines_unverified": sum(1 for e in engines if e["licence_status"] == "unverified"),
                        "fonts_unverified": sum(1 for f in fonts if f["licence_status"] == "unverified"),
                        "models": len(models),
                        "models_unverified": sum(1 for m in models if m["licence_status"] == "unverified"),
                        "models_unrecorded": sum(1 for m in models if m["status"] != "recorded")}}


def provenance_refusals(block):
    """Reasons a build that insists on provenance must refuse: an asset or engine whose licence is not recorded."""
    out = [f"asset {a['id']} ({a['file']}): no recorded {', '.join(a['missing'])}"
           for a in block["assets"] if a["status"] != "recorded"]
    out += [f"engine {e['name']}: licence is unverified ({e.get('note') or 'see LICENSES/registry.json'})"
            for e in block["engines"] if e["licence_status"] == "unverified"]
    out += [f"{m['kind']} {m.get('file') or m.get('endpoint')}: used by this production but its provenance is not "
            f"recorded (missing {', '.join(m['missing'])})" for m in block.get("models", []) if m["status"] != "recorded"]
    if block.get("models_error"):
        out.append(block["models_error"])
    return out


def provenance_warnings(block):
    s = block["summary"]
    out = []
    if s["assets_unverified"]:
        out.append(f"{s['assets_unverified']} of {s['assets']} assets have no recorded source, licence or provenance "
                   "class: the build receipt lists them as unverified")
    if s["engines_unverified"]:
        out.append(f"{s['engines_unverified']} engine(s) used have an unverified licence (LICENSES/registry.json)")
    if s["fonts_unverified"]:
        out.append(f"{s['fonts_unverified']} title font(s) are system fonts with no recorded licence")
    if block.get("models_error"):
        out.append(f"{block['models_error']}: the build receipt lists no analysis models")
    if s.get("models_unrecorded"):
        out.append(f"{s['models_unrecorded']} analysis model(s) or endpoint(s) were used with no provenance record "
                   "(model_provenance.py)")
    if s.get("models_unverified"):
        out.append(f"{s['models_unverified']} analysis model(s) or endpoint(s) are user-supplied with no verified "
                   "licence: the build receipt records them")
    return out


# ------------------------------------------------------------------ command line
def main(argv=None):
    ap = argparse.ArgumentParser(description="SPLICE87 licence and provenance registry (LICENSES/registry.json)")
    sub = ap.add_subparsers(dest="verb", required=True)
    c = sub.add_parser("check")
    c.add_argument("--json", action="store_true")
    u = sub.add_parser("unverified")
    u.add_argument("--json", action="store_true")
    s = sub.add_parser("show")
    s.add_argument("id")
    a = sub.add_parser("assets")
    a.add_argument("--production", required=True)
    a.add_argument("--variant", default="default")
    a.add_argument("--backend", default="fablecut")
    a.add_argument("--project", help="production root: include the analysis models and endpoints it used")
    a.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        reg = load_registry()
        if args.verb == "check":
            probs = check(reg)
            if args.json:
                print(json.dumps({"ok": not probs, "problems": probs, "unverified": unverified(reg)}, indent=1))
            else:
                for p in probs:
                    print("PROBLEM " + p)
                n = len(unverified(reg))
                print(f"{len(reg['entries'])} entries, {n} unverified, {len(probs)} problem(s)")
            return 1 if probs else 0
        if args.verb == "unverified":
            rows = unverified(reg)
            print(json.dumps(rows, indent=1) if args.json else "\n".join(f"{r['id']}: {r['note']}" for r in rows))
            return 0
        if args.verb == "show":
            hit = next((e for e in reg["entries"] if e["id"] == args.id), None)
            if not hit:
                print(f"no entry {args.id!r}", file=sys.stderr)
                return 2
            print(json.dumps(hit, indent=1))
            return 0
        production = json.loads(Path(args.production).read_text(encoding="utf-8"))
        block = build_provenance(production, args.backend, args.variant, reg, project=args.project)
        if args.json:
            print(json.dumps(block, indent=1))
        else:
            for x in block["assets"]:
                print(f"{x['id']}: {x['licence']} | {x['source']} | {x['provenance_class']} [{x['status']}]")
            for w in provenance_warnings(block):
                print("WARNING " + w)
        return 0
    except (RegistryError, OSError, ValueError) as e:
        print(f"licences: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
