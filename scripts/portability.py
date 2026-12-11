#!/usr/bin/env python3
"""Portable productions, reliable relinking and independently executable fallbacks. Read-only except `manifest`
(which writes one JSON file inside the production). Never drives an Adobe application.

    portability.py audit      --project ROOT [--json]       which media each Premiere project references, and which of
                                                            those references would not survive a move or a restore
    portability.py manifest   --project ROOT [--no-hash]    .film-editor/portable-manifest.json: relative path, size,
                                                            SHA-256 of every referenced file inside the production
    portability.py relink-plan --project ROOT --new-root DIR [--old-root DIR]
                                                            where each missing reference now lives under DIR: matched by
                                                            the path relative to the old root, else by name and size
                                                            from the manifest. Unique matches only: an ambiguous or
                                                            absent file is listed, never guessed
    portability.py capabilities [--json]                    which stages of a production can run on this machine right
                                                            now, and the independent fallback for each that cannot

A relink plan with one old-to-new prefix is applied with `vault.py relink PRPROJ --from OLD --to NEW --output NEW.prproj`
(a copy; the original is never modified), then checked with `relink-plan` again: zero missing means the paths resolve. A
passing check is not a Premiere reopening test.
Exit 0, 2 when something is missing, ambiguous or unavailable.
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import storage as S  # noqa: E402

MANIFEST = ".film-editor/portable-manifest.json"


def sha256(path, block=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(block), b""):
            h.update(chunk)
    return h.hexdigest()


# Premiere's own regenerable caches, which a .prproj also names (PeakFilePath, ConformedAudioPath): never media, never
# moved with a production, rebuilt by Premiere when absent. Counting them made every production non-portable.
CACHE_SUFFIXES = (".pek", ".cfa")
CACHE_FOLDERS = ("Peak Files", "Media Cache Files", "Media Cache")


def is_cache_ref(path):
    p = Path(path)
    return p.suffix.lower() in CACHE_SUFFIXES or any(part in CACHE_FOLDERS for part in p.parts[:-1])


def media_refs(pj):
    """The media a project references: S.prproj_refs without Premiere's cache files."""
    return [r for r in S.prproj_refs(pj) if not is_cache_ref(r)]


def main_projects(root):
    return [p for p in S.prproj_files(root) if not S.is_backup_project(p, root)]


def audit(root):
    root = Path(root).resolve()
    out = dict(project=str(root), projects=[], inside=0, outside=0, missing=0, volume_bound=0)
    for pj in main_projects(root):
        refs = media_refs(pj)
        caches = sum(1 for r in S.prproj_refs(pj) if is_cache_ref(r))
        rows = []
        for r in refs:
            p = Path(r)
            inside = False
            try:
                inside = p.resolve().is_relative_to(root) if p.exists() else p.is_relative_to(root)
            except OSError:
                pass
            row = dict(path=r, exists=p.exists(), inside=inside, volume_bound=r.startswith("/Volumes/"),
                       symlink=p.is_symlink())
            rows.append(row)
        out["projects"].append(dict(prproj=str(pj.relative_to(root)), references=rows, cache_references=caches))
        out["inside"] += sum(1 for r in rows if r["inside"])
        out["outside"] += sum(1 for r in rows if not r["inside"])
        out["missing"] += sum(1 for r in rows if not r["exists"])
        out["volume_bound"] += sum(1 for r in rows if r["volume_bound"] and not r["inside"])
    out["portable"] = out["outside"] == 0 and out["missing"] == 0
    return out


def manifest(root, hash_files=True):
    root = Path(root).resolve()
    files = {}
    for pj in main_projects(root):
        for r in media_refs(pj):
            p = Path(r)
            if p.is_file() and p.resolve().is_relative_to(root):
                rel = p.resolve().relative_to(root).as_posix()
                files[rel] = dict(path=rel, bytes=p.stat().st_size, sha256=sha256(p) if hash_files else None)
    doc = dict(root=str(root), files=sorted(files.values(), key=lambda f: f["path"]))
    from story_review import approval_inventory

    approvals, problems = approval_inventory(root)
    if approvals or problems:
        doc["creative_approvals"] = [
            {**approval, "record_sha256": sha256(root / approval["record"]) if hash_files else None,
             "external_assets": [asset["path"] for asset in approval["assets"]
                                 if not (root / asset["path"]).resolve().is_relative_to(root)]}
            for approval in approvals
        ]
        doc["creative_approval_problems"] = problems
    target = root / MANIFEST
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=1))
    os.replace(tmp, target)
    return doc


def common_root(paths):
    parts = [Path(p).parts for p in paths]
    n = 0
    while parts and all(len(x) > n for x in parts) and len({x[n] for x in parts}) == 1:
        n += 1
    return Path(*parts[0][:n]) if parts and n else None


def _rel(path, base):
    try:
        return Path(path).relative_to(base)
    except ValueError:
        return None


def relink_plan(root, new_root, old_root=None, man=None):
    root, new_root = Path(root).resolve(), Path(new_root).resolve()
    man = man if man is not None else (json.loads((root / MANIFEST).read_text()) if (root / MANIFEST).is_file() else {"files": []})
    by_rel, by_name = {}, {}
    for f in man["files"]:
        by_rel[f["path"]] = f
        by_name.setdefault(Path(f["path"]).name, []).append(f)
    index = {}
    for dp, dn, fn in os.walk(new_root, followlinks=False):
        for n in fn:
            p = Path(dp, n)
            try:
                index.setdefault(n, []).append((p, p.stat().st_size))
            except OSError:
                pass
    missing = sorted({r for pj in main_projects(root) for r in media_refs(pj) if not os.path.exists(r)})
    old = Path(old_root) if old_root else common_root(missing)
    manifest_root = Path(man["root"]) if man.get("root") else Path(old_root) if old_root else root
    cache = {}

    def digest(p):                                          # streamed in chunks, once per candidate
        if p not in cache:
            cache[p] = sha256(p)
        return cache[p]

    def verify(cand, size, entries):
        """(ok, how): the manifest's size, and its sha256 when it has one, must both agree with the candidate."""
        entries = [e for e in entries if e["bytes"] == size]
        if not entries:
            return False, "size differs from the manifest"
        hashes = {e.get("sha256") for e in entries if e.get("sha256")}
        if not hashes:
            return True, "size only (manifest has no sha256: unverified by hash)"
        return (True, "sha256") if digest(cand) in hashes else (False, "sha256 differs from the manifest")

    matches, ambiguous, unresolved, rejected = [], [], [], []
    for ref in missing:
        found, why = [], None
        entries = by_name.get(Path(ref).name, [])
        rel = _rel(ref, manifest_root)
        if rel is not None and rel.as_posix() in by_rel:
            entries = [by_rel[rel.as_posix()]]
        if old:
            try:
                cand = new_root / Path(ref).relative_to(old)
                if cand.is_file():
                    if entries:
                        ok, how = verify(cand, cand.stat().st_size, entries)
                        if ok:
                            found = [(cand, how)]
                        else:
                            why = f"{cand}: {how}"
                    else:
                        found = [(cand, "path only (not in the manifest: unverified by hash)")]
            except (ValueError, OSError):
                pass
        if not found and why is None:
            for c, size in index.get(Path(ref).name, []):
                if entries:
                    ok, how = verify(c, size, entries)
                    if ok:
                        found.append((c, how))
                    elif how.startswith("sha256"):
                        why = f"{c}: {how}"
        if len(found) == 1:
            matches.append(dict(old=ref, new=str(found[0][0]), verified=found[0][1]))
        elif found:
            ambiguous.append(dict(old=ref, candidates=[str(c) for c, _ in found]))
        else:
            unresolved.append(ref)
            if why:
                rejected.append(dict(old=ref, reason=why))
    prefixes = set()
    if old and matches and all(_rel(m["old"], old) is not None and _rel(m["old"], old) == _rel(m["new"], new_root)
                               for m in matches):
        prefixes = {(str(old), str(new_root))}              # the stated roots explain every match: use them as given
    for m in ([] if prefixes else matches):
        o, n = Path(m["old"]), Path(m["new"])
        k = 0
        while k < min(len(o.parts), len(n.parts)) and o.parts[-1 - k] == n.parts[-1 - k]:
            k += 1
        prefixes.add((str(Path(*o.parts[:len(o.parts) - k])), str(Path(*n.parts[:len(n.parts) - k]))))
    single = next(iter(prefixes)) if len(prefixes) == 1 and matches else None
    return dict(old_root=str(old) if old else None, new_root=str(new_root), missing=len(missing), matched=matches,
                ambiguous=ambiguous, unresolved=unresolved, rejected=rejected,
                unverified_by_hash=sum(1 for m in matches if m["verified"] != "sha256"),
                prefix=dict(zip(("from", "to"), single)) if single else None,
                apply=("python3 scripts/vault.py relink PROJECT.prproj --from '%s' --to '%s' --output NEW.prproj" % single)
                if single and not ambiguous and not unresolved else
                "not applicable: " + ("matches span several prefixes; " if len(prefixes) > 1 else "")
                + (f"{len(ambiguous)} ambiguous, {len(unresolved)} unresolved" if ambiguous or unresolved else "nothing matched"))


# ---- what can run without what ----
STAGES = [
    ("plan QA, story and brief checks, facts, delivery gate", [], None,
     "pure Python on the plan and the exports: always available"),
    ("media preflight and presence", ["ffmpeg", "ffprobe"], None, "install ffmpeg; the byte-level JPEG checks need nothing"),
    ("preview of a plan without Premiere", ["ffmpeg", "ffprobe"], "plan_preview.py", "plan_preview.py renders a labelled FFmpeg preview"),
    ("export verification and loudness", ["ffmpeg", "ffprobe"], "verify_export.py", "verify_export.py and audio_qa.py read files only"),
    ("native Premiere assembly", [], "connector", "no fallback for the live edit itself: hold the plan, the journal and the "
     "FFmpeg preview, and resume with `native_build.py --resume` when the connector returns"),
    ("Photoshop or After Effects renders", [], "app", "adobe_* scripts need the applications; the plan and specs stay portable"),
    ("vault archive and restore", [], "vault", "needs the registered vault volume mounted; never created or substituted"),
]


def capabilities(which=shutil.which, connector=lambda: Path(os.environ.get("FILM_EDITOR_HOME", Path.home() / ".splice87"), "connector.json").is_file(),
                 apps=lambda: [a for a in ("Adobe Photoshop", "Adobe After Effects") if any(Path("/Applications").glob(f"{a}*"))],
                 vault=lambda: False):
    rows = []
    for name, tools, special, fallback in STAGES:
        need = [t for t in tools if not which(t)]
        status = "available"
        if special == "connector" and not connector():
            need.append("Premiere connector configuration")
        if special == "app" and not apps():
            need.append("Photoshop or After Effects")
        if special == "vault" and not vault():
            need.append("a mounted vault volume")
        if need:
            status = "unavailable"
        rows.append(dict(stage=name, status=status, missing=need, fallback=fallback if need or special == "connector" else None))
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("audit", "manifest", "relink-plan"):
        s = sub.add_parser(n)
        s.add_argument("--project", required=True)
        s.add_argument("--json", action="store_true")
        if n == "manifest":
            s.add_argument("--no-hash", action="store_true")
        if n == "relink-plan":
            s.add_argument("--new-root", required=True)
            s.add_argument("--old-root")
    c = sub.add_parser("capabilities")
    c.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "capabilities":
        rows = capabilities()
        print(json.dumps(rows, indent=1) if a.json else "\n".join(
            f"{r['status']:11} {r['stage']}" + (f"  (needs {', '.join(r['missing'])}; fallback: {r['fallback']})" if r["missing"] else "") for r in rows))
        return 0
    if a.cmd == "audit":
        rep = audit(a.project)
        print(json.dumps(rep, indent=1) if a.json else
              f"{rep['inside']} inside, {rep['outside']} outside the production, {rep['missing']} missing, "
              f"{rep['volume_bound']} bound to a volume path: " + ("portable" if rep["portable"] else "NOT portable"))
        return 0 if rep["portable"] else 2
    if a.cmd == "manifest":
        doc = manifest(a.project, not a.no_hash)
        print(f"{len(doc['files'])} file(s) recorded in {MANIFEST}")
        return 0
    rep = relink_plan(a.project, a.new_root, a.old_root)
    print(json.dumps(rep, indent=1) if a.json else
          f"{rep['missing']} missing: {len(rep['matched'])} matched, {len(rep['ambiguous'])} ambiguous, "
          f"{len(rep['unresolved'])} unresolved\n{rep['apply']}")
    return 0 if rep["missing"] == len(rep["matched"]) else 2


if __name__ == "__main__":
    sys.exit(main())
