#!/usr/bin/env python3
"""Automatic superseded-version retention: the latest validated version plus a reliable rollback, nothing more.

This is a thin command line over ONE engine, storage_plan.py (retention_report, make_plan, apply_hold, restore_held,
purge). Every keep/hold decision is storage_plan's: it reads cleanup's protected set (film-level approved/final/keep,
lifecycle deliverables, delivery.json, hard links, Premiere references of this and other productions, inputs of
retained versions), the validated.sha256 evidence of versions.json (a master is only evidence while it exists and
still matches), the 15-minute recency rule, and only ever releases cleanup's derived categories (never music, photos,
graphics sources, .prproj or originals). `splice.py status` reads the same report, so status and `gate` agree.

    retention.py status   --project ROOT [--film F]                 every version's role (current, rollback, approved,
                                                                    unverified, in-flight, superseded) and the candidates
    retention.py validate --project ROOT --version v04 --master FILE [--film F] [--by WHO]
                                                                    record that v04's master is good (ffprobe + sha256)
    retention.py validate-tree --project ROOT --master FILE [--by WHO]
                                                                    the same for the sequence native_finish exported
                                                                    (read from FILE.qa.json) and for every versioned
                                                                    sequence it nests in the saved project, each under
                                                                    its own film key (created from the name if absent)
    retention.py plan     --project ROOT [--film F] [--out FILE]    dry run; writes the plan and prints its id
    retention.py hold     --project ROOT --plan ID --yes            move that plan's files into the one reversible store
    retention.py restore  --project ROOT                            put held files back (the one recovery path)
    retention.py purge    --project ROOT --plan ID --archive-root DIR --yes
                                                                    delete that plan's held files an independent copy holds
    retention.py gate     --project ROOT [--film F]                 exit 2 while candidates still occupy the project

The store is `<project>/.film-editor/retention-hold` (storage_plan.hold / restore, manifest-backed). cleanup.py's own
quarantine belongs to its approval-token flow and is recovered with `cleanup.py recover`; this tool never writes there.
Automatic: with `"retention": {"auto": "hold"}` in versions.json, `validate` plans and holds in the same step (reversible;
a refusal, for example another session's lease or an unmounted volume, leaves the validation in place). Nothing is ever
deleted automatically. Exit 0, 2 refused.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cleanup as C  # noqa: E402
import storage_plan as SP  # noqa: E402

Refused = SP.Refused
HOLDING = SP.HOLDING
guard = SP.guard
configured_archive = SP.configured_archive


def load(root):
    doc = C.load_versions(Path(root).resolve())
    if doc is None:
        raise Refused(f"{root} has no .film-editor/versions.json: nothing records its versions, so nothing is superseded")
    return doc


def status(root, film=None):
    """The engine's report: versions with roles, candidates, retained."""
    load(root)
    try:
        return SP.retention_report(root, film=film)
    except ValueError as e:
        raise Refused(str(e))


def make_plan(root, film=None, now=None, also_scan=()):
    load(root)
    return SP.make_plan(root, film=film, now=now, also_scan=also_scan)


def gate(root, film=None):
    rep = status(root, film)
    cands = rep["candidates"]
    held = SP.held_entries(root)
    return dict(ok=not cands, outstanding_files=len(cands), outstanding_bytes=sum(c["bytes"] for c in cands),
                unattributed=sum(1 for r in rep["retained"] if "cannot be attributed" in r["reason"]),
                held_files=len(held), held_plans=sorted({e.get("plan_id") or "" for e in held}), report=rep)


versions_locked = C.versions_locked        # one lock for every writer of versions.json


def native_edition(root, master, digest, version, film):
    """Read exact export QA from native_finish and bind it to a saved native edition."""
    from math import gcd
    from native_retention import parse_identity, words

    sidecar = Path(f"{master}.qa.json")
    if sidecar.is_symlink() or not sidecar.is_file():
        return None
    try:
        qa = json.loads(sidecar.read_text())
        info = qa["native_sequence"]
        if qa["sha256"] != digest or qa.get("loudness_ok") is not True or qa.get("true_peak_ok") is not True:
            return None
        if not isinstance(info["sequence_id"], str) or not info["sequence_id"]:
            return None
        ident = parse_identity(info["name"])
        if ident["kind"] != "version" or ident["version"] != version or film not in (None, "*") and ident["film"] != words(film):
            return None
        project = Path(info["project"]).resolve(strict=True)
        project_rel = project.relative_to(root).as_posix()
        if info["name"] not in C.sequences_of(project):
            return None
        width, height = info["width"], info["height"]
        if type(width) is not int or type(height) is not int or min(width, height) <= 0:
            return None
        divisor = gcd(width, height)
        ratio = f"{width // divisor}x{height // divisor}"
        if ident["format"] not in ("unlabelled", ratio):
            return None
        probe = qa["probe"]
        if not any(s.get("codec_type") == "video" and (s.get("width"), s.get("height")) == (width, height)
                   for s in probe["streams"]):
            return None
        duration, fps = float(info["duration"]), float(info["fps"])
        if not duration > 0 or not fps > 0 or not abs(float(probe["duration"]) - duration) <= 1 / fps + 0.001:
            return None
    except (OSError, ValueError, TypeError, KeyError, AttributeError, SyntaxError):
        return None
    return ratio, {"project": project_rel, "sequence_id": info["sequence_id"], "name": info["name"]}


def validate(root, film, version, master, by, now=None, *, auto_hold=True, digest=None):
    root = Path(root).resolve()
    master = Path(master)
    if not master.is_file() or master.is_symlink() or master.stat().st_size == 0:
        raise Refused(f"{master} is not a readable master")
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(master)],
                           capture_output=True, text=True)
    if probe.returncode != 0:
        raise Refused(f"{master} cannot be probed: not a valid media file")
    n = SP._number(version)
    if n is None:
        raise Refused(f"{version!r} is not a version (v04)")
    digest = digest or SP.digest_file(master)
    native = native_edition(root, master, digest, n, film)
    p = root / C.VERSIONS_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    with versions_locked(root):                     # read-modify-write: two validations never lose each other's record
        doc = C.load_versions(root) or {"schema": C.SCHEMA, "kind": C.VERSIONS_KIND, "films": {}}
        fdoc = doc["films"].setdefault(film or "*", {"versions": {}})
        rec = fdoc.setdefault("versions", {}).setdefault(f"v{n:02d}", {})
        rec["validated"] = dict(at=time.strftime("%Y-%m-%dT%H:%M:%S"), by=by or "", master=str(master), sha256=digest)
        if native is not None:
            ratio, identity = native
            rec.setdefault("native_editions", {})[ratio] = {**rec["validated"], **identity}
        arts = rec.setdefault("artifacts", [])
        if str(master) not in arts:
            arts.append(str(master))
        fd, tmp = tempfile.mkstemp(prefix=".versions-", suffix=".tmp", dir=p.parent)
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(doc, indent=1))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    rec = dict(rec, auto=None)
    if auto_hold and (doc.get("retention") or {}).get("auto") == "hold":
        rec["auto"] = hold_superseded(root, film, now)
    return rec


def film_key_for(versions, name):
    """(versions.json film key, None) for the sequence NAME, or (None, why). An existing key whose words equal the name's
    parsed film wins (native_retention.match_film_key); otherwise the key is the name without its version token, which
    match_film_key then finds. The catch-all key "*" is never used: a tree validation records named films only."""
    from native_retention import match_film_key, parse_identity, words

    ident = parse_identity(name)
    if ident["kind"] != "version":
        return None, "no film and version in the name (" + "; ".join(ident["problems"]) + ")"
    keys = [k for k in ((versions or {}).get("films") or {}) if k != "*"]
    key, why = match_film_key(name, keys) if keys else (None, None)
    if key:
        return key, None
    if why and why.startswith("ambiguous"):
        return None, why
    derived = " ".join(C.VERSION_TOKEN.sub(" ", name).split()).strip(" -_·•")
    if words(derived) != ident["film"]:
        return None, f"no film key can be derived from {name!r}"
    return derived, None


def validate_tree(root, master, by=None, now=None):
    """Validate the exported master for the sequence it was exported from and for every versioned sequence that sequence
    nests in the saved project. The exported sequence is read from native_finish's QA sidecar (FILE.qa.json), which must
    match the master's sha256 and record loudness and true peak within target. Each sequence is recorded under its own
    film key with this master as its evidence (the exported one also binds its native edition when the sidecar allows).
    A nested sequence's version is validated by the master that contains it: that is what passed QA. Names without a
    version are reported, never guessed. Returns {master, sequence, recorded, skipped, auto}."""
    import lifecycle as L

    root = Path(root).resolve()
    master = Path(master)
    sidecar = Path(f"{master}.qa.json")
    if sidecar.is_symlink() or not sidecar.is_file():
        raise Refused(f"{sidecar} is missing: validate-tree needs native_finish's QA record of the export")
    try:
        qa = json.loads(sidecar.read_text())
        info = qa["native_sequence"]
        name, project = info["name"], Path(info["project"]).resolve(strict=True)
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Refused(f"{sidecar} does not record the exported native sequence ({type(e).__name__})")
    if qa.get("loudness_ok") is not True or qa.get("true_peak_ok") is not True:
        raise Refused(f"{sidecar} does not record loudness and true peak within target: not validated")
    try:
        project.relative_to(root)
    except ValueError:
        raise Refused(f"the exported sequence's project {project} is not inside {root}")
    digest = SP.digest_file(master) if master.is_file() and not master.is_symlink() else None
    if digest is None or qa.get("sha256") != digest:
        raise Refused(f"{master} does not match the sha256 its QA record holds: not validated")
    try:
        nested, in_file = L.sequence_nesting(project)
    except (OSError, ValueError, SyntaxError) as e:
        raise Refused(f"the saved project {project} cannot be read ({type(e).__name__}): its nested sequences are unknown")
    if name not in in_file:
        raise Refused(f"{name!r} is not in the saved project {project}: save the project, then validate")
    from native_retention import parse_identity

    recorded, skipped = [], []
    for seq in [name, *sorted(nested.get(name, []))]:
        key, why = film_key_for(C.load_versions(root), seq)
        if key is None:
            skipped.append(dict(sequence=seq, why=why))
            continue
        n = parse_identity(seq)["version"]
        rec = validate(root, key, f"v{n:02d}", master, by, now, auto_hold=False, digest=digest)
        recorded.append(dict(sequence=seq, film=key, version=f"v{n:02d}", native_edition=bool(rec.get("native_editions"))))
    if not recorded or recorded[0]["sequence"] != name:
        raise Refused(f"the exported sequence {name!r} could not be recorded: " + "; ".join(s["why"] for s in skipped[:1]))
    auto = None
    if ((C.load_versions(root) or {}).get("retention") or {}).get("auto") == "hold":
        auto = hold_superseded(root, None, now)
    return dict(master=str(master), sequence=name, recorded=recorded, skipped=skipped, auto=auto)


def hold_superseded(root, film=None, now=None, limit=None, only=None):
    """Plan and hold what the engine releases, in one step: the automatic path of `validate` and of the native
    checkpoint. Reversible (`restore`); never deletes. `limit` bounds the files moved in one run (the rest waits for
    the next checkpoint). `only` ({path: sha256}) narrows the hold to files a caller's proof checked, by path and
    digest: anything else the engine would release now stays. A refusal, for example another session's lease or an
    unmounted volume, holds nothing and is returned, not raised."""
    try:
        plan = SP.make_plan(root, film=film, now=now)
        if only is not None:
            plan["hold"] = [h for h in plan["hold"] if only.get(h["path"]) == h["sha256"]]
            plan["bytes"] = sum(h["bytes"] for h in plan["hold"])
        if limit and len(plan["hold"]) > limit:
            plan["hold"] = plan["hold"][:limit]
            plan["bytes"] = sum(h["bytes"] for h in plan["hold"])
        if not plan["hold"]:
            return dict(held=0, blockers=plan["blockers"])
        SP.write_plan(plan)
        return SP.apply_hold(root, plan["plan_id"], yes=True, now=now)
    except (Refused, ValueError, OSError) as e:
        return dict(held=0, refused=str(e))


def checkpoint(root, apply, film=None, limit=100, only=None):
    """The file side of an automatic checkpoint (a build that passed readback and was saved, a review export that
    passed QA): `apply` holds the superseded files through the one reversible store, otherwise only counts what a
    hold would release. Never raises; any refusal or blocker leaves every file where it is."""
    out = dict(mode="apply" if apply else "report", candidates=0, bytes=0, held=0, plan_id=None, refused=None, blockers=[])
    try:
        rep = SP.retention_report(root, film=film)
    except (Refused, ValueError, OSError) as e:
        return dict(out, refused=f"retention not evaluated: {e}")
    cands = rep.get("candidates") or []
    out.update(candidates=len(cands), bytes=sum(int(c.get("bytes") or 0) for c in cands),
               blockers=list(rep.get("dependency_blockers") or []))
    if not apply or not cands:
        return out
    if out["blockers"]:
        return dict(out, refused="dependency blockers: nothing is held")
    held = hold_superseded(root, film, limit=limit, only=only)
    return dict(out, held=held.get("held", 0), plan_id=held.get("plan_id"), refused=held.get("refused"),
                bounded=bool(limit and len(cands) > limit))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("status", "plan", "gate", "restore", "hold", "purge", "validate", "validate-tree"):
        s = sub.add_parser(name)
        s.add_argument("--project", required=True)
        if name in ("status", "plan", "gate", "validate"):
            s.add_argument("--film")
        if name == "plan":
            s.add_argument("--out")
        if name in ("hold", "purge"):
            s.add_argument("--plan", required=True, help="the plan id printed by `plan`")
            s.add_argument("--yes", action="store_true")
        if name == "purge":
            s.add_argument("--archive-root", help="default: the configured archive-role storage root")
        if name == "validate":
            s.add_argument("--version", required=True)
            s.add_argument("--master", required=True)
            s.add_argument("--by")
        if name == "validate-tree":
            s.add_argument("--master", required=True, help="the delivered export; its .qa.json names the sequence")
            s.add_argument("--by")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "status":
            rep = status(a.project, a.film)
            for f, rows in rep["versions"].items():
                for r in rows:
                    print(f"{f} v{r['version']:02d}: {r['role']:10} {r['why']}")
            print(f"{len(rep['candidates'])} candidate(s), {sum(c['bytes'] for c in rep['candidates']) / 1e6:.1f} MB")
            return 0
        if a.cmd == "plan":
            plan = make_plan(a.project, a.film)
            path = SP.write_plan(plan)
            if a.out:
                Path(a.out).write_text(json.dumps(plan, indent=1))
            print(f"plan {plan['plan_id']}: would hold {len(plan['hold'])} file(s), {plan['bytes'] / 1e6:.1f} MB; "
                  f"{len(plan['protected'])} protected ({path})")
            for rel, why in plan["protected"].items():
                print(f"  kept {rel}: {why}")
            for b in plan["blockers"]:
                print(f"  blocker: {b}")
            return 0
        if a.cmd == "hold":
            print(json.dumps(SP.apply_hold(a.project, a.plan, a.yes)))
            return 0
        if a.cmd == "restore":
            print(json.dumps(SP.restore_held(a.project)))
            return 0
        if a.cmd == "purge":
            print(json.dumps(SP.purge(a.project, a.plan, a.archive_root, a.yes)))
            return 0
        if a.cmd == "validate":
            print(json.dumps(validate(a.project, a.film, a.version, a.master, a.by)["validated"]))
            return 0
        if a.cmd == "validate-tree":
            print(json.dumps(validate_tree(a.project, a.master, a.by), indent=1))
            return 0
        g = gate(a.project, a.film)
        print(f"retention: {'clean' if g['ok'] else str(g['outstanding_files']) + ' superseded file(s) outstanding'}"
              + (f"; {g['unattributed']} kept only because its film cannot be attributed" if g["unattributed"] else "")
              + (f"; {g['held_files']} held file(s) not yet purged (plans: {', '.join(g['held_plans'])})" if g["held_files"] else ""))
        return 0 if g["ok"] else 2
    except (Refused, C.Refused) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    except ValueError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
