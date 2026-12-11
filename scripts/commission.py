#!/usr/bin/env python3
"""Local commission boundary for delegated animation work (issue #102, phases 5 and 6). Standard library only.

A commission is a versioned manifest on the registered production root: an immutable brief revision and digest,
root-relative dependencies with digests, criteria, deliverable types, a resource budget and the authorized operations.
A local authority record says who may review, whether a stalled job may be taken over (`retry.allow_takeover` and
`retry.stall_seconds`: no heartbeat or claim for that long), where delivery may go and
whether status may be published. Everything lives under <root>/.film-editor/commissions/<id>/ and every write is
atomic under one lock per commission. This module records and verifies; it renders nothing and approves nothing.

  commission.py init-root  --root R                         write the root identity (.splice87-root.json) once
  commission.py create     --root R --manifest M.json --authority A.json
  commission.py claim      --root R --id C --worker W [--takeover]
  commission.py heartbeat  --root R --id C --revision N --worker W   the claimant is alive (resets the stall clock)
  commission.py commit     --root R --id C --revision N --worker W --type T --artifact FILE [--input PATH ...]
  commission.py publish    --root R --id C [--revision N]   publish each revision's current state once (replay-safe)
  commission.py review     --root R --id C --revision N --reviewer X --decision approve|revise --basis "..."
  commission.py revise     --root R --id C --revision N --worker W   open revision N+1 (parent N) after a revise decision
  commission.py deliver    --root R --id C --revision N --to REL    copy the approved artifacts, verified by digest
  commission.py status     --root R --id C                    jobs, published versions, setup seconds, reopen check
  commission.py references --root R                           every path any commission relies on (for cleanup)

THE RULES
* One job per revision. A replayed claim, commit, publish, revise or delivery returns what was already recorded.
* The root is confirmed at claim, commit, publish and delivery: a missing or replaced .splice87-root.json is root loss.
* A claim refuses a brief or dependency whose bytes no longer match the manifest. A commit refuses an input the manifest
  does not declare, a deliverable type it does not list and an artifact beyond the budget. A committed artifact is
  immutable: a change is a new revision with its parent recorded.
* Status entries carry an idempotency key (commission, revision, state, artifact digests) and a monotonic version.
  An interruption between an artifact commit and its status publication is recovered by publishing again: the
  committed state is published once.
* An approval binds the reviewer and decision to the revision, its artifact digests and the brief digest. Delivery
  refuses a stale approval (an artifact or the brief changed), a reviewer the authority does not name or who did the
  work, and a destination beyond the authorized scope. Delivered files are verified by digest.
* Engineering validation is not the director's approval: a commission review records a reviewer's decision on a
  delegated artifact; SPLICE87 approval of a film stays with `splice.py approve`.

Exit 0 ok, 2 refused.
"""
import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

MANIFEST_SCHEMA = "splice87.commission/1"
AUTHORITY_SCHEMA = "splice87.commission-authority/1"
ROOT_FILE = ".splice87-root.json"
DIR = ".film-editor/commissions"
OPERATIONS = {"render", "review", "revise", "deliver", "publish"}
DECISIONS = {"approve", "revise"}
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")


class Refused(Exception):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha_text(text):
    return hashlib.sha256(text.encode()).hexdigest()


def write_atomic(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w") as f:
        json.dump(doc, f, indent=1, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as e:
        raise Refused(f"{path} cannot be read: {e}")


def inside(root, rel, what):
    """An existing-or-future path strictly inside the root, given root-relative."""
    if not isinstance(rel, str) or not rel or os.path.isabs(rel) or ".." in Path(rel).parts:
        raise Refused(f"{what} {rel!r}: a root-relative path without '..' is required")
    path = (root / rel)
    if not path.resolve().is_relative_to(root.resolve()):
        raise Refused(f"{what} {rel!r} resolves outside the root")
    return path


# ------------------------------------------------------------------------------------------------ root identity

def init_root(root):
    root = Path(root).resolve()
    f = root / ROOT_FILE
    if f.exists():
        return read_json(f)["root_id"]
    rid = uuid.uuid4().hex
    write_atomic(f, {"root_id": rid, "created_at": now()})
    return rid


def root_identity(root):
    root = Path(root)
    if not root.is_dir():
        raise Refused(f"root lost: {root} is not available")
    doc = read_json(root / ROOT_FILE)
    if not isinstance(doc, dict) or not isinstance(doc.get("root_id"), str):
        raise Refused(f"root lost: {root} has no {ROOT_FILE} (an unregistered or replaced root)")
    return doc["root_id"]


# ------------------------------------------------------------------------------------------------ the commission

class Commission:
    def __init__(self, root, cid):
        if not isinstance(cid, str) or not ID.fullmatch(cid):
            raise Refused(f"commission id {cid!r}: letters, digits, '.', '_' or '-'")
        self.root = Path(root).resolve()
        self.cid = cid
        self.dir = self.root / DIR / cid

    @contextlib.contextmanager
    def locked(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.dir / ".lock", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    # records
    def doc(self, name, default=None):
        return read_json(self.dir / f"{name}.json", default)

    def save(self, name, doc):
        write_atomic(self.dir / f"{name}.json", doc)

    def record(self):
        rec = self.doc("commission")
        if not isinstance(rec, dict):
            raise Refused(f"commission {self.cid} does not exist under {self.root / DIR}")
        manifest = self.doc("manifest")
        if not isinstance(manifest, dict) or sha_text(json.dumps(manifest, sort_keys=True)) != rec["manifest_sha256"]:
            raise Refused(f"commission {self.cid}: the manifest changed since it was created")
        return rec, manifest, self.doc("authority") or {}

    def confirm_root(self, rec):
        if root_identity(self.root) != rec["root_id"]:
            raise Refused("root lost: the registered root was replaced since the commission was created")

    def jobs(self):
        return self.doc("jobs", {"revisions": {}})

    # the manifest's digests, checked live
    def stale_inputs(self, manifest):
        problems = []
        brief = manifest["brief"]
        path = inside(self.root, brief["path"], "brief")
        if not path.is_file() or sha256_file(path) != brief["sha256"]:
            problems.append(f"the brief {brief['path']} no longer matches revision {brief['revision']}")
        for dep in manifest["dependencies"]:
            path = inside(self.root, dep["path"], "dependency")
            if not path.is_file() or sha256_file(path) != dep["sha256"]:
                problems.append(f"dependency {dep['path']} is missing or changed")
        return problems


def validate_manifest(manifest, root):
    if not isinstance(manifest, dict) or manifest.get("schema") != MANIFEST_SCHEMA:
        raise Refused(f"manifest: schema {MANIFEST_SCHEMA} expected")
    for key in ("commission_id", "brief", "dependencies", "criteria", "deliverables", "budget", "operations"):
        if key not in manifest:
            raise Refused(f"manifest: {key} is required")
    brief = manifest["brief"]
    if not (isinstance(brief, dict) and type(brief.get("revision")) is int and isinstance(brief.get("sha256"), str)):
        raise Refused("manifest brief: path, an integer revision and sha256 are required")
    inside(root, brief.get("path"), "brief")
    paths = set()
    for dep in manifest["dependencies"]:
        if not (isinstance(dep, dict) and isinstance(dep.get("sha256"), str)):
            raise Refused(f"dependency {dep!r}: path and sha256 are required")
        inside(root, dep.get("path"), "dependency")
        paths.add(dep["path"])
    if len(paths) != len(manifest["dependencies"]):
        raise Refused("manifest: a dependency is listed twice")
    if not (isinstance(manifest["criteria"], list) and manifest["criteria"]):
        raise Refused("manifest criteria: at least one criterion is required")
    types = [d.get("type") for d in manifest["deliverables"] if isinstance(d, dict)]
    if not types or len(types) != len(manifest["deliverables"]) or len(set(types)) != len(types):
        raise Refused("manifest deliverables: unique types are required")
    budget = manifest["budget"]
    if not (isinstance(budget, dict) and type(budget.get("bytes")) is int and budget["bytes"] > 0
            and type(budget.get("seconds")) is int and budget["seconds"] > 0):
        raise Refused("manifest budget: positive integer seconds and bytes are required")
    ops = manifest["operations"]
    if not (isinstance(ops, list) and set(ops) <= OPERATIONS and "render" in ops):
        raise Refused(f"manifest operations: a list from {sorted(OPERATIONS)} including render")


def create(root, manifest, authority):
    root = Path(root).resolve()
    rid = root_identity(root)
    validate_manifest(manifest, root)
    if not (isinstance(authority, dict) and authority.get("schema") == AUTHORITY_SCHEMA
            and isinstance(authority.get("reviewers"), list)):
        raise Refused(f"authority: schema {AUTHORITY_SCHEMA} with a reviewers list is required")
    c = Commission(root, manifest["commission_id"])
    digest = sha_text(json.dumps(manifest, sort_keys=True))
    with c.locked():
        rec = c.doc("commission")
        if rec:
            if rec["manifest_sha256"] != digest:
                raise Refused(f"commission {c.cid} exists with another manifest: a changed brief is a new commission")
            return rec
        problems = c.stale_inputs(manifest)
        if problems:
            raise Refused("; ".join(problems))
        c.save("manifest", manifest)
        c.save("authority", authority)
        rec = {"commission_id": c.cid, "manifest_sha256": digest, "root_id": rid, "created_at": now()}
        c.save("jobs", {"revisions": {"1": {"revision": 1, "parent": None, "job_id": f"{c.cid}-r1",
                                            "state": "open", "opened_at": now()}}})
        c.save("commission", rec)
        return rec


def stalled_for(job, at=None):
    """Seconds since the claimant last showed life (its heartbeat, else its claim), or None when unknown."""
    seen = job.get("heartbeat_at") or job.get("claimed_at")
    try:
        last = dt.datetime.fromisoformat(seen)
    except (TypeError, ValueError):
        return None
    return ((at or dt.datetime.now(dt.timezone.utc)) - last).total_seconds()


def _job(jobs, revision):
    job = jobs["revisions"].get(str(revision))
    if not job:
        raise Refused(f"revision {revision} does not exist")
    return job


def claim(root, cid, worker, takeover=False):
    c = Commission(root, cid)
    with c.locked():
        rec, manifest, authority = c.record()
        c.confirm_root(rec)
        problems = c.stale_inputs(manifest)
        if problems:
            raise Refused("stale commission: " + "; ".join(problems))
        jobs = c.jobs()
        latest = max(map(int, jobs["revisions"]))
        job = jobs["revisions"][str(latest)]
        if job.get("claimed_by") == worker:
            return job                                                  # a replay: the same job
        if job.get("claimed_by"):
            if job["state"] != "claimed":
                raise Refused(f"revision {latest} is {job['state']}; open a new revision to change it")
            retry = authority.get("retry") or {}
            if not (takeover and retry.get("allow_takeover")):
                raise Refused(f"revision {latest} is claimed by {job['claimed_by']}; the authority must allow a takeover")
            limit, idle = retry.get("stall_seconds"), stalled_for(job)
            if type(limit) is not int or limit <= 0:
                raise Refused("the authority allows a takeover but sets no positive retry.stall_seconds")
            if idle is None or idle < limit:
                raise Refused(f"revision {latest} is not stalled: {job['claimed_by']} showed life "
                              f"{'at an unknown time' if idle is None else f'{idle:.0f} s ago'} (stall after {limit} s)")
            job.setdefault("previous_claims", []).append({"worker": job["claimed_by"], "at": job["claimed_at"]})
        job.update(state="claimed", claimed_by=worker, claimed_at=now())
        c.save("jobs", jobs)
        return job


def heartbeat(root, cid, revision, worker):
    c = Commission(root, cid)
    with c.locked():
        rec, _, _ = c.record()
        c.confirm_root(rec)
        jobs = c.jobs()
        job = _job(jobs, revision)
        if job.get("claimed_by") != worker or job["state"] != "claimed":
            raise Refused(f"revision {revision} is not an open claim of {worker}")
        job["heartbeat_at"] = now()
        c.save("jobs", jobs)
        return job


def commit(root, cid, revision, worker, kind, artifact, inputs=()):
    c = Commission(root, cid)
    artifact = Path(artifact)
    with c.locked():
        rec, manifest, _ = c.record()
        c.confirm_root(rec)
        jobs = c.jobs()
        job = _job(jobs, revision)
        if job.get("claimed_by") != worker:
            raise Refused(f"revision {revision} is not claimed by {worker}")
        deliverable = next((d for d in manifest["deliverables"] if d["type"] == kind), None)
        if not deliverable:
            raise Refused(f"deliverable type {kind!r} is beyond the commission's scope")
        suffixes = [s.casefold() for s in deliverable.get("suffixes") or []]
        if suffixes and artifact.suffix.casefold() not in suffixes:
            raise Refused(f"{artifact.name}: a {kind} must be one of {', '.join(suffixes)}")
        declared = {d["path"]: d["sha256"] for d in manifest["dependencies"]}
        undeclared = [i for i in inputs if i not in declared]
        if undeclared:
            raise Refused("undeclared input(s): " + ", ".join(undeclared))
        if not artifact.is_file() or artifact.is_symlink():
            raise Refused(f"{artifact} is not a regular file")
        digest = sha256_file(artifact)
        existing = (job.get("artifacts") or {}).get(kind)
        if existing:
            if existing["sha256"] == digest:
                return job                                              # a replay of the same commit
            raise Refused(f"revision {revision} already committed a different {kind}: open a new revision")
        if job["state"] not in ("claimed", "committed"):
            raise Refused(f"revision {revision} is {job['state']}")
        size = artifact.stat().st_size + sum(a["bytes"] for a in (job.get("artifacts") or {}).values())
        if size > manifest["budget"]["bytes"]:
            raise Refused(f"revision {revision} would use {size} bytes, beyond the budget of {manifest['budget']['bytes']}")
        dest = c.dir / "artifacts" / f"r{revision}" / f"{kind}{artifact.suffix}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".commit.")
        os.close(fd)
        shutil.copyfile(artifact, tmp)
        if sha256_file(tmp) != digest:
            os.unlink(tmp)
            raise Refused(f"{artifact} changed while it was committed")
        os.replace(tmp, dest)
        job.setdefault("artifacts", {})[kind] = {"path": dest.relative_to(c.root).as_posix(), "sha256": digest,
                                                 "bytes": dest.stat().st_size}
        job["inputs"] = sorted(set(job.get("inputs") or []) | set(inputs))
        job["input_sha256"] = {i: declared[i] for i in job["inputs"]}
        job.update(state="committed", committed_at=job.get("committed_at") or now())
        c.save("jobs", jobs)
        return job


def _state_key(cid, job):
    digests = sorted(f"{k}:{a['sha256']}" for k, a in (job.get("artifacts") or {}).items())
    return sha_text(json.dumps([cid, job["revision"], job["state"], digests]))


def publish(root, cid, revision=None):
    """Publish each revision's current state once. Returns the entries written now (empty on a replay)."""
    c = Commission(root, cid)
    with c.locked():
        rec, manifest, authority = c.record()
        c.confirm_root(rec)
        if "publish" not in manifest["operations"] or not (authority.get("publication") or {}).get("allowed"):
            raise Refused("status publication is not authorized for this commission")
        jobs = c.jobs()
        status = c.doc("status", {"version": 0, "entries": []})
        published = {e["key"] for e in status["entries"]}
        written = []
        for n in sorted(map(int, jobs["revisions"])):
            if revision is not None and n != revision:
                continue
            job = jobs["revisions"][str(n)]
            key = _state_key(cid, job)
            if key in published:
                continue
            status["version"] += 1
            entry = {"version": status["version"], "key": key, "revision": n, "state": job["state"], "at": now(),
                     "artifacts": {k: a["sha256"] for k, a in (job.get("artifacts") or {}).items()}}
            status["entries"].append(entry)
            written.append(entry)
        if written:
            c.save("status", status)
        return written


def review(root, cid, revision, reviewer, decision, basis):
    if decision not in DECISIONS:
        raise Refused(f"decision: one of {sorted(DECISIONS)}")
    if len((basis or "").strip()) < 8:
        raise Refused("--basis: the reviewer's words are required")
    c = Commission(root, cid)
    with c.locked():
        rec, manifest, authority = c.record()
        c.confirm_root(rec)
        if "review" not in manifest["operations"]:
            raise Refused("review is not an authorized operation")
        if reviewer not in authority.get("reviewers", []):
            raise Refused(f"{reviewer} is not a reviewer the authority names")
        jobs = c.jobs()
        job = _job(jobs, revision)
        if job["state"] not in ("committed", "approved", "revise-requested"):
            raise Refused(f"revision {revision} has nothing committed to review")
        if reviewer == job.get("claimed_by") or reviewer in [p["worker"] for p in job.get("previous_claims", [])]:
            raise Refused("the reviewer did the work: an independent reviewer is required")
        problems = c.stale_inputs(manifest)
        if problems:
            raise Refused("stale commission: " + "; ".join(problems))
        approvals = c.doc("approvals", {"approvals": []})
        entry = {"revision": revision, "reviewer": reviewer, "decision": decision, "basis": basis.strip(), "at": now(),
                 "artifacts": {k: a["sha256"] for k, a in job["artifacts"].items()},
                 "brief_sha256": manifest["brief"]["sha256"]}
        approvals["approvals"].append(entry)
        job["state"] = "approved" if decision == "approve" else "revise-requested"
        c.save("approvals", approvals)
        c.save("jobs", jobs)
        return entry


def revise(root, cid, revision, worker):
    c = Commission(root, cid)
    with c.locked():
        rec, manifest, _ = c.record()
        c.confirm_root(rec)
        if "revise" not in manifest["operations"]:
            raise Refused("revise is not an authorized operation")
        jobs = c.jobs()
        job = _job(jobs, revision)
        child = next((j for j in jobs["revisions"].values() if j.get("parent") == revision), None)
        if child:
            return child                                                # a replay: the revision already exists
        if job["state"] != "revise-requested":
            raise Refused(f"revision {revision} has no revise decision")
        n = max(map(int, jobs["revisions"])) + 1
        new = {"revision": n, "parent": revision, "job_id": f"{c.cid}-r{n}", "state": "claimed", "opened_at": now(),
               "claimed_by": worker, "claimed_at": now()}
        jobs["revisions"][str(n)] = new
        c.save("jobs", jobs)
        return new


def valid_approval(c, manifest, job):
    """The newest approval of the job that still matches its committed artifacts on disk and the live brief."""
    approvals = [a for a in c.doc("approvals", {"approvals": []})["approvals"] if a["revision"] == job["revision"]]
    if not approvals or approvals[-1]["decision"] != "approve":
        return None, f"revision {job['revision']} is not approved"
    a = approvals[-1]
    for kind, art in job["artifacts"].items():
        path = c.root / art["path"]
        if a["artifacts"].get(kind) != art["sha256"] or not path.is_file() or sha256_file(path) != art["sha256"]:
            return None, f"stale approval: the {kind} changed since it was approved"
    if a["brief_sha256"] != manifest["brief"]["sha256"] or c.stale_inputs(manifest):
        return None, "stale approval: the brief or a dependency changed since it was approved"
    return a, None


def deliver(root, cid, revision, to):
    c = Commission(root, cid)
    with c.locked():
        rec, manifest, authority = c.record()
        c.confirm_root(rec)
        delivery = authority.get("delivery") or {}
        if "deliver" not in manifest["operations"] or not delivery.get("allowed"):
            raise Refused("delivery is not authorized for this commission")
        dest = inside(c.root, to, "delivery destination")
        allowed = [inside(c.root, d, "authorized destination") for d in delivery.get("destinations") or []]
        if not any(dest.resolve() == d.resolve() or dest.resolve().is_relative_to(d.resolve()) for d in allowed):
            raise Refused(f"delivery to {to} is beyond the authorized scope")
        jobs = c.jobs()
        job = _job(jobs, revision)
        deliveries = c.doc("deliveries", {"deliveries": []})
        done = next((d for d in deliveries["deliveries"] if d["revision"] == revision and d["to"] == to), None)
        approval, why = valid_approval(c, manifest, job)
        if done and approval and all((c.root / f["path"]).is_file() and sha256_file(c.root / f["path"]) == f["sha256"]
                                     for f in done["files"]):
            return done                                                 # a replay: delivered and still verified
        if not approval:
            raise Refused(why)
        files = []
        dest.mkdir(parents=True, exist_ok=True)
        for kind, art in sorted(job["artifacts"].items()):
            src = c.root / art["path"]
            out = dest / f"{cid}-r{revision}-{Path(art['path']).name}"
            fd, tmp = tempfile.mkstemp(dir=dest, prefix=".deliver.")
            os.close(fd)
            shutil.copyfile(src, tmp)
            if sha256_file(tmp) != art["sha256"]:                     # never leave a bad copy at the destination
                os.unlink(tmp)
                raise Refused(f"{out.name} does not match the approved {kind} after copying; nothing was left there")
            os.replace(tmp, out)
            if sha256_file(out) != art["sha256"]:
                out.unlink()
                raise Refused(f"{out.name} does not match the approved {kind} after copying; the copy was removed")
            files.append({"type": kind, "path": out.relative_to(c.root).as_posix(), "sha256": art["sha256"]})
        entry = {"revision": revision, "to": to, "at": now(), "reviewer": approval["reviewer"], "files": files}
        deliveries["deliveries"].append(entry)
        job["state"] = "delivered"
        c.save("deliveries", deliveries)
        c.save("jobs", jobs)
        return entry


def reopen_check(c, jobs):
    """Every revision's recorded inputs and artifacts still exist with their recorded digests (old revisions reopen
    after an asset upgrade only if the pinned bytes are kept)."""
    problems = []
    for n in sorted(map(int, jobs["revisions"])):
        job = jobs["revisions"][str(n)]
        for path, digest in sorted((job.get("input_sha256") or {}).items()):
            p = c.root / path
            if not p.is_file() or sha256_file(p) != digest:
                problems.append(f"revision {n}: input {path} is missing or changed")
        for kind, art in sorted((job.get("artifacts") or {}).items()):
            p = c.root / art["path"]
            if not p.is_file() or sha256_file(p) != art["sha256"]:
                problems.append(f"revision {n}: committed {kind} is missing or changed")
    return problems


def _seconds(a, b):
    try:
        return (dt.datetime.fromisoformat(b) - dt.datetime.fromisoformat(a)).total_seconds()
    except (TypeError, ValueError):
        return None


def status(root, cid):
    c = Commission(root, cid)
    rec, manifest, _ = c.record()
    jobs = c.jobs()
    rows = []
    for n in sorted(map(int, jobs["revisions"])):
        j = jobs["revisions"][str(n)]
        rows.append({"revision": n, "parent": j.get("parent"), "job_id": j["job_id"], "state": j["state"],
                     "claimed_by": j.get("claimed_by"), "setup_seconds": _seconds(j.get("claimed_at"), j.get("committed_at"))})
    st = c.doc("status", {"version": 0, "entries": []})
    try:
        root_ok, root_note = root_identity(c.root) == rec["root_id"], None
    except Refused as e:
        root_ok, root_note = False, str(e)
    return {"commission_id": cid, "brief_revision": manifest["brief"]["revision"], "jobs": rows,
            "status_version": st["version"], "root_ok": root_ok, "root_note": root_note,
            "stale_inputs": c.stale_inputs(manifest), "reopen_problems": reopen_check(c, jobs)}


def references(root):
    """Root-relative paths every commission under the root relies on: briefs, dependencies, revision inputs, committed
    artifacts and deliveries. Raises Refused when a commission record cannot be read (its references are unknown)."""
    root = Path(root).resolve()
    out = set()
    base = root / DIR
    if not base.is_dir():
        return out
    for d in sorted(p for p in base.iterdir() if p.is_dir()):
        c = Commission(root, d.name)
        manifest = c.doc("manifest")
        jobs = c.doc("jobs")
        if not isinstance(manifest, dict) or not isinstance(jobs, dict):
            raise Refused(f"commission {d.name}: its records cannot be read")
        out.add(manifest["brief"]["path"])
        out |= {dep["path"] for dep in manifest["dependencies"]}
        for job in jobs["revisions"].values():
            out |= set(job.get("inputs") or [])
            out |= {a["path"] for a in (job.get("artifacts") or {}).values()}
        for entry in (c.doc("deliveries", {"deliveries": []}) or {}).get("deliveries", []):
            out |= {f["path"] for f in entry["files"]}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("init-root", "create", "claim", "heartbeat", "commit", "publish", "review", "revise", "deliver", "status", "references"):
        p = sub.add_parser(name)
        p.add_argument("--root", required=True)
        if name not in ("init-root", "create", "references"):
            p.add_argument("--id", required=True)
        if name in ("heartbeat", "commit", "review", "revise", "deliver"):
            p.add_argument("--revision", type=int, required=True)
        if name == "publish":
            p.add_argument("--revision", type=int)
        if name in ("claim", "heartbeat", "commit", "revise"):
            p.add_argument("--worker", required=True)
        if name == "claim":
            p.add_argument("--takeover", action="store_true")
        if name == "create":
            p.add_argument("--manifest", required=True)
            p.add_argument("--authority", required=True)
        if name == "commit":
            p.add_argument("--type", required=True)
            p.add_argument("--artifact", required=True)
            p.add_argument("--input", action="append", default=[])
        if name == "review":
            p.add_argument("--reviewer", required=True)
            p.add_argument("--decision", required=True)
            p.add_argument("--basis", required=True)
        if name == "deliver":
            p.add_argument("--to", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "init-root":
            out = {"root_id": init_root(a.root)}
        elif a.cmd == "create":
            out = create(a.root, read_json(a.manifest), read_json(a.authority))
        elif a.cmd == "claim":
            out = claim(a.root, a.id, a.worker, a.takeover)
        elif a.cmd == "heartbeat":
            out = heartbeat(a.root, a.id, a.revision, a.worker)
        elif a.cmd == "commit":
            out = commit(a.root, a.id, a.revision, a.worker, a.type, a.artifact, a.input)
        elif a.cmd == "publish":
            out = {"published": publish(a.root, a.id, a.revision)}
        elif a.cmd == "review":
            out = review(a.root, a.id, a.revision, a.reviewer, a.decision, a.basis)
        elif a.cmd == "revise":
            out = revise(a.root, a.id, a.revision, a.worker)
        elif a.cmd == "deliver":
            out = deliver(a.root, a.id, a.revision, a.to)
        elif a.cmd == "status":
            out = status(a.root, a.id)
        else:
            out = {"references": sorted(references(a.root))}
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    print(json.dumps(out, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
