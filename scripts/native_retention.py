#!/usr/bin/env python3
"""Native Premiere sequence retention: obsolete version sequences leave the project, safely and provably.

Standard library only. Run only by the single Premiere operator, holding the Premiere lease (a connector contact of any
kind, a read included, checks it first). Drives Premiere through scripts/premiere_client.py, so the deny list applies.

  native_retention.py plan   --project ROOT --expect-project "Film.prproj" [--film F] [--keep N] [--json]
  native_retention.py apply  --project ROOT --expect-project "Film.prproj" [--film F] [--keep N] [--max-ops N]
  native_retention.py status --project ROOT                                 the last run, no Premiere

  native_retention.py recover --project ROOT [--run ID]                    verify a pre-retention copy, no Premiere
  native_retention.py conclude --project ROOT --by NAME --director-confirmed [--director-note TEXT] [--run ID]
                                                                           record that an interrupted run was inspected
  native_retention.py prune    --project ROOT [--older-than 30] [--yes]    the only deletion of old pre-retention copies

`plan` is the default and changes nothing. `apply` (or `native_build.py --retention apply`, or the automatic checkpoint path
in Autopilot) removes sequences. `recover` is read-only: it verifies the pre-retention project copy and says which removed
sequences it holds and whether the live saved project has them (again) with the media the copy gives them.

POLICY. ONE version authority: `storage_plan.retention_kept` (latest validated version plus one verified rollback per film,
approved/final/keep/delivered versions, in-flight versions). A sequence is removed only when its version is in ITS film's
`superseded`. On top of that, per deliverable format: the sequences of one (film, format) edition (16x9 and 9x16 are
separate editions; a name with no ratio is the "unlabelled" edition) keep their newest `--keep` versions whatever the
authority says (a format whose newest version is older than the film's current one is never emptied).

ROLLBACK. `--keep` defaults to 2 (the latest plus one rollback sequence per edition) and may not go lower, unless
versions.json opts the production into the PROJECT-BACKUP rollback policy (`"retention": {"rollback": "project-backup"}`,
storage_plan.project_backup_rollback). Then the default and the minimum are 1: each edition keeps only its newest
verified version, the authority calls every older version superseded, and the way back is the verified pre-retention
copy of the saved project that every apply writes before its first deletion (`recover`). Every protection below still
applies.

IDENTITY. A sequence is the connector's id plus a name parsed as <film> [<ratio>] v<NN> (ratios 16x9, 9x16, 1080x1920,
4:5 are reduced to lowest terms; the last vNN is the version). Its film is matched to a versions.json film key by exact parsed name (with only the catch-all key "*" a sequence also needs ownership evidence: a build journal,
or the production's own name). Two sequences claiming the same (film, format, version), a repeated name, two different
version or ratio tokens, a name with no version or no film are AMBIGUOUS: kept and reported, never guessed. Names such as
`X v03 . before <tool> HH:MM:SS` are connector checkpoint copies: removed only with the one superseded sequence they copy.
TEMPORARY build sequences are identified by ownership, never by name: a sequence is one only when exactly one build
journal at rest (.film-editor/builds/<its build sequence>.jsonl, last state saved, nothing in flight) recorded it with a
`temp-sequence` record naming its connector id and name and the build's own sequence (`of`, `ofName`), and the live id and
name still match. It is removed only together with that build sequence, when the build sequence is itself removed, and
before it. A sequence a user made or another build owns is never one: unrecorded, recorded under another id or name,
claimed by two journals, a journal's own build sequence, a name that claims a version, or a journal in flight: kept and
reported.

PROTECTED (kept and reported): the active sequence and every `--protect NAME`; approved or delivered versions (roles from
the authority, exports/delivery.json, lifecycle deliverables, anything the creative review record or notes of
delivery.json name, `protect_sequences` pins in versions.json, a name carrying APPROVED or FINAL); sequences of a build
whose journal has a started step never confirmed (or stopped after its last finished state) and the sequence an update
cloned from; sequences nested in anything kept (transitively); sequences whose media cannot be decoded or that alone
reference offline media; any sequence missing from the saved project file (dependencies unknown); every sequence when the
saved project cannot be read.

EXECUTION (apply, under the lease): verified save (native_build.save_and_verify) -> plan from the SAVED project -> a verified
copy of the saved project (.film-editor/retention/backups/<run>/, the recovery path) -> `delete_sequence` per sequence, each
journaled intent/done (.film-editor/retention/native.jsonl; a re-run reconciles an intent without done against Premiere and
never deletes twice), the lease re-checked for each deletion, the host memory gate and --max-ops between them ->
verified save -> readback: the removed are gone, every other sequence is present with the same id, and the kept sequences
reference exactly the media they did before. Any failure stops with the backup in place and the reason in the report.
Media files are NOT touched here. At an automatic checkpoint (`at_checkpoint`) the same trigger then runs the FILE side
through the one existing engine (retention.checkpoint: storage_plan plan + hold, reversible with `retention.py restore`), only
when the native step ended clean (no blocker, no pause, exit 0), bounded to 100 files, and in the same journal record.

STORAGE. A recorded storage pause (`.film-editor/storage-pause.json`), an unusable configured production root, or a drive
that is not mounted as registered refuses the run before any deletion; a drive lost mid-run stops it with exit 8 before the
next request (an intent already journaled is reconciled by the next run, never repeated). EVERY run, report and no-op
included, appends one `audit` record to `.film-editor/retention/native.jsonl`.

Exit codes (as native_build): 0 done or nothing to remove, 1 usage, 2 refused or a tool failed, 3 connector not configured,
4 Premiere timeout, 5 server/panel failure, 6 readback mismatch, 7 lease or project check failed, 8 paused (bound or host).
"""
import argparse
from contextlib import nullcontext
import glob
import hashlib
import json
import os
import re
import shutil
import sys
import time
import unicodedata
import uuid
from math import gcd
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cleanup as C  # noqa: E402
import host_memory  # noqa: E402
import lifecycle as L  # noqa: E402
import native_build as nb  # noqa: E402
import premiere_client as prc  # noqa: E402
import production_roots as production_storage  # noqa: E402
import storage  # noqa: E402
import storage_plan as SP  # noqa: E402

BuildError = nb.BuildError
RETENTION_DIR = ".film-editor/retention"
JOURNAL = "native.jsonl"
LAST = "native-last.json"
GUARDED_DELETE = "delete_inactive_sequence"
CHECKPOINT = re.compile(r"^(?P<base>.+?)\s*[·•]\s*(?P<what>(?:before|replaced)\b.*)$", re.I)
RATIO = re.compile(r"(?<![0-9A-Za-z.])(\d{1,4})\s*[x×:]\s*(\d{1,4})(?![0-9A-Za-z])", re.I)
APPROVAL_MARK = re.compile(r"\b(APPROVED|FINAL)\b", re.I)
MODES = ("off", "report", "apply")


def fold(text):
    return unicodedata.normalize("NFC", str(text)).casefold()


def words(text):
    return " ".join(re.findall(r"[^\W_]+", fold(text)))


# ------------------------------------------------------------------ identity

def parse_identity(name):
    """What a sequence name says: kind ('version', 'checkpoint-copy' or 'unparseable'), film (normalised words), format
    ('16x9', '9x16'... or 'unlabelled'), version (int), base (the copied sequence's name, checkpoint copies) and the
    problems that make it ambiguous. Never guesses: any problem means the sequence is kept."""
    out = dict(name=name, kind="version", film=None, format="unlabelled", version=None, base=None, problems=[])
    text = (name or "").strip()
    m = CHECKPOINT.match(text)
    if m:
        out.update(kind="checkpoint-copy", base=m["base"].strip())
        text = out["base"]
    versions = {int(x) for x in C.VERSION_TOKEN.findall(text)}
    if not versions:
        out["problems"].append("no version (vNN) in the name")
    elif len(versions) > 1:
        out["problems"].append("two different version tokens in the name")
    else:
        out["version"] = versions.pop()
    ratios = set()
    for a, b in RATIO.findall(text):
        a, b = int(a), int(b)
        if a and b:
            ratios.add(f"{a // gcd(a, b)}x{b // gcd(a, b)}")
    if len(ratios) > 1:
        out["problems"].append("two different format ratios in the name")
    elif ratios:
        out["format"] = ratios.pop()
    stripped = C.VERSION_TOKEN.sub(" ", text)
    stripped = RATIO.sub(" ", stripped)
    out["film"] = words(stripped)
    if not out["film"]:
        out["problems"].append("no film name besides the version")
    if out["problems"] and out["kind"] == "version":
        out["kind"] = "unparseable"
    return out


def match_film_key(name, fkeys):
    """Match the parsed film name to its ownership record. A shared word is insufficient."""
    film = parse_identity(name)["film"]
    hits = [k for k in fkeys if k != "*" and words(k) == film]
    if hits:
        return (hits[0], None) if len(hits) == 1 else (None, "ambiguous film records: " + ", ".join(hits))
    if list(fkeys) == ["*"]:
        return "*", None
    return None, "no versions.json film record names this sequence's film"


# ------------------------------------------------------------------ evidence read from the production

def build_journals(directory):
    """The build journals in DIRECTORY, without AppleDouble companions (`._<name>.jsonl`, cleanup.is_appledouble). Any
    other unreadable journal still counts, and still keeps every sequence."""
    return [p for p in sorted(Path(directory).glob("*.jsonl")) if not C.is_appledouble(p)]


def build_evidence(root, sequences):
    """{sequence id: {'journal': 'finished'|'in-flight'|None, 'why': ..}} from <root>/.film-editor/builds, plus the ids a
    journal in flight names as source or target. Never raises: an unreadable journal counts as in flight."""
    by_name, by_path = {}, {}
    out = {s["id"]: {"journal": None, "why": None} for s in sequences}
    for seq in sequences:
        by_name.setdefault(fold(seq["name"]), []).append(seq["id"])
        by_path.setdefault(nb.journal_path(root, seq["name"]), []).append(seq["id"])
    dirs = {path.parent for path in by_path}
    for directory in dirs:
        for path in build_journals(directory):
            ids = by_path.get(path, [])
            try:
                j = nb.Journal(path)
                why = in_flight(j)
            except (OSError, ValueError, AttributeError) as exc:
                why = f"the build journal cannot be read ({type(exc).__name__})"
                for record in out.values():
                    record.update(journal="in-flight", why=why)
                continue
            identity = j.last("state")
            for sid in ids:
                reason = why
                if identity and identity.get("sequenceId") and identity["sequenceId"] != sid:
                    reason = "the journal records a different native sequence ID"
                if out[sid]["journal"] != "in-flight":
                    out[sid].update(journal="in-flight" if reason else "finished", why=reason)
            if why:
                for rec in j.records:
                    linked = {rec[field] for field in ("sourceId", "sequenceId", "targetId")
                              if isinstance(rec.get(field), str) and rec[field] in out}
                    for field in ("name", "source", "target"):
                        val = rec.get(field)
                        if isinstance(val, str):
                            linked.update(by_name.get(fold(val), []))
                    for sid in linked:
                        out[sid].update(journal="in-flight", why=f"named by the in-flight build journal {path.name!r}")
    for path, ids in by_path.items():
        if not path.is_file() and any(path.parent.glob(glob.escape(path.stem) + ".*.old")):
            for sid in ids:
                out[sid].update(journal="in-flight", why="only a rotated journal survives; identity is unverified")
    return out

def temporary_claims(root, sequences):
    """{live sequence id: claim} for the temporary build sequences build journals recorded (`temp-sequence` records). A
    claim is {owner, owner_name, journal, problem}; `problem` (None when ownership is proven) says why the sequence must be
    kept. Only current journals count (a rotated .old journal proves nothing about the live project). Never raises: an
    unreadable journal records nothing, and build_evidence already blocks on it."""
    live = {s["id"]: s["name"] for s in sequences}
    found, own = {}, {}
    directory = Path(root) / ".film-editor" / "builds"
    for path in build_journals(directory) if directory.is_dir() else []:
        try:
            j = nb.Journal(path)
            why = in_flight(j)
        except (OSError, ValueError, AttributeError):
            continue
        state = j.last("state") or {}
        if isinstance(state.get("sequenceId"), str):
            own.setdefault(state["sequenceId"], []).append(path.name)
        for rec in j.records:
            if rec.get("ev") != "temp-sequence" or not isinstance(rec.get("id"), str):
                continue
            problem = None
            if why:
                problem = f"its build journal {path.name!r} is not at rest ({why})"
            elif not isinstance(rec.get("of"), str) or state.get("sequenceId") != rec["of"]:
                problem = f"its build journal {path.name!r} finished a different build sequence than the one recorded"
            elif nb.journal_path(root, str(rec.get("ofName"))).name != path.name:
                problem = f"it is recorded in {path.name!r}, which is not its build sequence's journal"
            elif rec.get("id") in live and live[rec["id"]] != rec.get("name"):
                problem = "its name changed since its build recorded it: identity is not proven"
            found.setdefault(rec["id"], []).append(dict(owner=rec.get("of"), owner_name=rec.get("ofName"),
                                                        journal=path.name, problem=problem))
    out = {}
    for sid, claims in found.items():
        if sid not in live:
            continue
        journals = sorted({c["journal"] for c in claims})
        if len(journals) > 1:
            out[sid] = dict(claims[0], problem=f"claimed by {len(journals)} build journals ({', '.join(journals)})")
        elif sid in own:
            out[sid] = dict(claims[0], problem="it is a build's own sequence, not a temporary one")
        else:
            out[sid] = next((c for c in claims if c["problem"]), claims[-1])
    return out


def in_flight(j):
    """Why a build journal is not at rest (None when it is): a started step with no done, no finished state at all, or a
    halt / pause after the last finished state."""
    open_ = [k for k, v in j.state.items() if "intent" in v and "done" not in v]
    if open_:
        return f"{len(open_)} journaled step(s) started and never confirmed (first: {open_[0]})"
    evs = [r.get("ev") for r in j.records]
    last_state = max((i for i, e in enumerate(evs) if e == "state"), default=None)
    if last_state is None:
        return "the build never recorded a finished state"
    state = j.records[last_state]
    if state.get("readback_problems"):
        return "the build recorded readback problems"
    if state.get("sequenceId") and not state.get("saved"):
        return "the build did not record a verified saved state"
    if any(e in ("halt", "pause") for e in evs[last_state + 1:]):
        return "the build stopped (halt or pause) after its last finished state"
    return None


def named_protection(root, authority, versions):
    """(exact, blobs, problems): folded names that are protected outright and folded texts any sequence name occurring in
    them protects: lifecycle deliverables, the kept versions' records, delivery.json, the creative review record and notes
    it names, and the explicit `protect_sequences` pins of versions.json. `problems` lists every record that exists but
    cannot be read (a corrupt, oversized, symlinked or unknown-format delivery package, an unreadable lifecycle record or
    review file): an unreadable record names nothing, so each is a blocker, never an empty record."""
    exact, blobs, problems = set(), [], []

    def take(strings, as_exact=False):
        for s in strings:
            if isinstance(s, str) and s.strip():
                (exact.add(fold(s.strip())) if as_exact else blobs.append(fold(s)))
    try:
        take(L.load(root).get("deliverables") or [], as_exact=True)
    except Exception as e:  # noqa: BLE001 - an unreadable lifecycle record protects nothing it cannot name: a blocker
        problems.append(f"the lifecycle record cannot be read ({type(e).__name__}): its deliverables are unknown")
    take((versions.get("retention") or {}).get("protect_sequences") or [], as_exact=True)
    for fkey, fdoc in (versions.get("films") or {}).items():
        if not isinstance(fdoc, dict):
            continue
        take(fdoc.get("protect_sequences") or [], as_exact=True)
        roles = (authority.get(fkey) or {}).get("roles") or {}
        for key, rec in (fdoc.get("versions") or {}).items():
            n = C.version_num(key)
            if not isinstance(rec, dict) or roles.get(n) == "superseded":
                continue
            take(C._json_strings(rec))
    package = Path(root) / "exports" / "delivery.json"
    if os.path.lexists(package):
        why = SP.delivery_problem(root)           # the one validation retention_report uses for the same file
        if why:
            problems.append(f"exports/delivery.json: {why}: what it delivers is unknown")
        else:
            doc = C._load_json(package)
            take(C._json_strings(doc))
            review = doc.get("creative_review")
            for ref in (C._json_strings(review) if review else []):
                if not ref.lower().endswith((".md", ".json", ".txt")):
                    continue
                p = Path(root) / ref if not ref.startswith("/") else Path(ref)
                try:
                    if p.is_symlink() or not p.is_file():
                        raise OSError("missing, not a regular file or a symlink")
                    blobs.append(fold(p.read_text(errors="replace")[:1_000_000]))
                except OSError as e:
                    problems.append(f"the creative review record {ref!r} cannot be read ({e}): approved studies are unknown")
    return exact, blobs, problems


# ------------------------------------------------------------------ the decision (pure: no Premiere)

def native_format(sequence):
    width, height = sequence.get("width"), sequence.get("height")
    if type(width) is int and type(height) is int and min(width, height) > 0:
        divisor = gcd(width, height)
        return f"{width // divisor}x{height // divisor}"
    return None


def verified_edition(root, project_file, sequence, record, only_format):
    """Use a bound master for mixed editions; retain the old single-edition record format."""
    editions = record.get("native_editions", {})
    if not isinstance(editions, dict):
        return False
    saved = editions.get(sequence["ident"]["format"])
    if saved is not None:
        if not isinstance(saved, dict) or not project_file:
            return False
        return (saved.get("sequence_id") == sequence["id"] and saved.get("name") == sequence["name"]
                and saved.get("project") == Path(project_file).resolve().relative_to(root).as_posix()
                and SP._verify_master(root, {"validated": saved})[0] is True)
    return only_format and not editions and SP._verify_master(root, record)[0] is True


def decide(root, sequences, *, active=(), project_file=None, keep=2, film=None, protect=(), evidence=None,
           temporaries=None, authorized=None):
    """{'remove': [...], 'keep': [...], 'blockers': [...]} for the sequences the connector lists. Every sequence gets a
    decision with its reason; `remove` holds only what passed every guard. Reads versions.json and the saved project.

    `authorized` ({folded name: authorization id}, from the director's `remove-sequences` authorizations in the
    lifecycle record) waives exactly two recoverability guards for exactly those sequences, when the sequence is
    unverified and older than its edition's newest verified version: the rollback-sufficiency rule (failed builds
    are never a rollback) and the interrupted-build hold (the director has seen it; the lease is this run's). Every
    other protection still applies."""
    authorized = authorized or {}
    root = Path(root).resolve()
    blockers, notes = [], []
    decisions = {s["id"]: dict(id=s["id"], name=s["name"], action="keep", reason=None, ident=parse_identity(s["name"]))
                 for s in sequences}

    def keep_(d, why):
        if d["action"] == "keep" and d["reason"] is None:
            d["reason"] = why

    versions, authority = None, {}
    try:
        versions = C.load_versions(root)
        authority = SP.retention_kept(root, keep, film) if versions else {}
    except (C.Refused, SP.Refused, ValueError, OSError) as e:
        blockers.append(f"the version authority is unavailable ({e}): nothing is removed")
    if versions is None and not blockers:
        blockers.append("no .film-editor/versions.json: nothing records which versions are superseded")
    if blockers:
        for d in decisions.values():
            keep_(d, blockers[0])
        return _result(decisions, blockers, notes)
    evidence = evidence if evidence is not None else build_evidence(root, sequences)
    temporaries = temporaries if temporaries is not None else temporary_claims(root, sequences)
    exact, blobs, problems = named_protection(root, authority, versions)
    if active is None:
        problems.append("the active sequence cannot be determined (the connector reports it nowhere): nothing is removed")
    projects = main_projects(root)
    if len(projects) > 1:
        problems.append("the production holds %d main Premiere projects (%s): sequences in the others are not examined, so "
                        "their dependencies are unknown" % (len(projects), ", ".join(projects[:8])
                                                            + (" ..." if len(projects) > 8 else "")))
    if problems:
        blockers.extend(problems)
        for d in decisions.values():
            keep_(d, problems[0])
        return _result(decisions, blockers, notes)
    pins = {fold(x) for x in protect} | {fold(x) for x in active}
    prod_words = words(root.name)

    # identity. A temporary build sequence is known by its build journal's record, never by its name.
    for seq in sequences:
        claim = temporaries.get(seq["id"])
        if not claim:
            continue
        d, i = decisions[seq["id"]], decisions[seq["id"]]["ident"]
        d["temporary"] = claim
        if i["kind"] == "version":
            keep_(d, "ambiguous: a build journal records it as temporary but its name claims a version")
            d["ambiguous"] = True
        elif claim["problem"]:
            keep_(d, "temporary build sequence, kept: " + claim["problem"])
        else:
            i.update(kind="temporary", base=claim["owner_name"], problems=[])
    claims = {}
    for seq in sequences:
        d = decisions[seq["id"]]
        i = d["ident"]
        d["fkey"] = None
        fmt = native_format(seq)
        if fmt is None or i["format"] not in ("unlabelled", fmt):
            keep_(d, "native dimensions are unavailable or disagree with the edition label")
        elif i["format"] == "unlabelled":
            i["format"] = fmt
        if i["kind"] == "version":
            fkey, why = match_film_key(d["name"], list(authority))
            d["fkey"], d["fkey_why"] = fkey, why
            claims.setdefault((fkey, i["film"], i["format"], i["version"]), []).append(d)
        else:
            d["fkey"] = None
    names = {}
    for d in decisions.values():
        names.setdefault(fold(d["name"]), []).append(d)
    for d in decisions.values():
        i = d["ident"]
        if i["kind"] == "unparseable":
            keep_(d, "unparseable name, kept: " + "; ".join(i["problems"]))
        elif len(names[fold(d["name"])]) > 1:
            keep_(d, "ambiguous: %d sequences are named %r" % (len(names[fold(d["name"])]), d["name"]))
        elif i["kind"] == "version":
            same = claims[(d["fkey"], i["film"], i["format"], i["version"])]
            if len(same) > 1:
                keep_(d, "ambiguous: %d sequences claim %s %s v%02d (%s)"
                      % (len(same), i["film"], i["format"], i["version"], ", ".join(repr(x["name"]) for x in same)))
        if d["reason"]:
            d["ambiguous"] = True

    # policy
    groups = {}
    for d in decisions.values():
        i = d["ident"]
        if d["reason"] or i["kind"] != "version":
            continue
        if d["fkey"] is None:
            keep_(d, d["fkey_why"])
            continue
        groups.setdefault((d["fkey"], i["film"], i["format"]), []).append(d)
    formats_by_film = {}
    for d in decisions.values():
        if d["fkey"] is not None:
            formats_by_film.setdefault(d["fkey"], set()).add(d["ident"]["format"])
    for (fkey, ffilm, fmt), members in groups.items():
        auth = authority[fkey]
        only_format = len(formats_by_film[fkey]) == 1
        # Two unvalidated edits must not displace the last known recoverable versions of an edition.
        records = {C.version_num(key): rec for key, rec in versions["films"][fkey]["versions"].items()
                   if isinstance(rec, dict)}
        top = set()
        for member in sorted(members, key=lambda row: row["ident"]["version"], reverse=True):
            n = member["ident"]["version"]
            if verified_edition(root, project_file, member, records.get(n, {}), only_format):
                top.add(n)
            if len(top) >= keep:
                break
        newest = max(top) if top else None
        # Waived: only named sequences that are older than the newest verified version and are not verified
        # themselves (a verified older version is a rollback, whatever `top` stopped at).
        waived = {d["id"] for d in members if fold(d["name"]) in authorized and newest is not None
                  and d["ident"]["version"] < newest and d["ident"]["version"] not in top
                  and not verified_edition(root, project_file, d, records.get(d["ident"]["version"], {}), only_format)}
        for d in members:
            if d["id"] in waived:
                d["authorization"] = authorized[fold(d["name"])]
        if len(top) < keep:
            for d in members:
                if d["id"] not in waived:
                    keep_(d, "edition has insufficient verified versions for rollback")
            continue
        owned_by_film_key = fkey != "*"
        for d in members:
            n = d["ident"]["version"]
            ev = evidence.get(d["id"]) or {}
            d["role"] = auth["roles"].get(n)
            if d.get("authorization"):
                # The authorization releases superseded versions and failed builds (never recorded in
                # versions.json); any other role the version authority gives (current, approved, in-flight,
                # rollback, unverified) still keeps the sequence.
                if not (n in auth["superseded"] or d["role"] is None):
                    keep_(d, "kept by the version authority (%s) despite the authorization" % d["role"])
                continue
            if n not in auth["superseded"]:
                keep_(d, "kept by the version authority (%s)" % (d["role"] or "version not recorded in versions.json"))
            elif n in top:
                keep_(d, "one of the newest %d %s versions of its edition (%s): latest plus rollback per format"
                      % (keep, fmt, ffilm))
            elif not (owned_by_film_key or ev.get("journal") or ffilm == prod_words):
                keep_(d, "no ownership evidence (no build journal, film not named by the production): not ours")

    # protections
    for d in decisions.values():
        if d["reason"]:
            continue
        ev = evidence.get(d["id"]) or {}
        f = fold(d["name"])
        if f in pins or fold(d["id"]) in pins:
            keep_(d, "the active or explicitly protected sequence")
        elif ev.get("journal") == "in-flight" and not d.get("authorization"):
            keep_(d, "interrupted build, kept until recovered: " + (ev.get("why") or ""))
        elif APPROVAL_MARK.search(d["name"]):
            keep_(d, "named APPROVED or FINAL")
        elif f in exact or any(f in b for b in blobs):
            keep_(d, "approved, delivered or pinned: named by a lifecycle, versions, delivery or creative review record")

    # Checkpoint copies are candidates only with an unambiguously superseded base.
    for d in decisions.values():
        i = d["ident"]
        if i["kind"] != "checkpoint-copy" or d["reason"]:
            continue
        base = names.get(fold(i["base"]), [])
        if i["problems"]:
            keep_(d, "unparseable checkpoint copy, kept: " + "; ".join(i["problems"]))
        elif len(base) != 1 or base[0]["reason"]:
            keep_(d, "checkpoint copy of a sequence that is kept or not identified: kept with it")
        else:
            d["checkpoint_of"] = base[0]["id"]

    # Temporary build sequences go only with their own build sequence, when that one is removed.
    for d in decisions.values():
        if d["ident"]["kind"] != "temporary" or d["reason"]:
            continue
        owner = decisions.get(d["temporary"]["owner"])
        if owner is None or owner["name"] != d["temporary"]["owner_name"]:
            keep_(d, "temporary build sequence whose build sequence is not in the project under its recorded identity")
        elif owner["reason"]:
            keep_(d, "temporary build sequence of a kept build sequence: kept with it")
        else:
            d["checkpoint_of"] = owner["id"]

    # Every protection can introduce a new kept dependency root. Resolve the graph
    # only after the media, active, approval and interrupted-build guards have run.
    if not project_file:
        blockers.append("the saved project file is unknown: dependencies unknown, nothing is removed")
    else:
        try:
            nested, in_file = L.sequence_nesting(project_file)
            media = L.sequence_media(project_file, {d["name"] for d in decisions.values()})
        except (OSError, ValueError, SyntaxError) as e:
            blockers.append(f"the saved project cannot be read ({type(e).__name__}: {e}): dependencies unknown")
    if blockers:
        for d in decisions.values():
            keep_(d, blockers[-1])
        return _result(decisions, blockers, notes)

    for d in decisions.values():
        name = d["name"]
        if name not in in_file:
            keep_(d, "not in the saved project file: its dependencies are unknown")
        for item in media.get(name, []):
            if item["undecodable"]:
                keep_(d, "references media whose path cannot be decoded (status unknown)")
            if any(not os.path.exists(path) for path in item["paths"]):
                keep_(d, "references offline media (status unknown)")

    while True:
        candidates = [d for d in decisions.values() if not d["reason"]]
        kept_names = set(in_file) - {d["name"] for d in candidates}
        for d in candidates:
            users = sorted(name for name in kept_names if d["name"] in nested.get(name, []))
            if users:
                keep_(d, "nested in a kept sequence (%s)" % ", ".join(repr(u) for u in users[:3]))
            base_id = d.get("checkpoint_of")
            if base_id and decisions[base_id]["reason"]:
                keep_(d, "temporary build sequence of a kept build sequence: kept with it" if d["ident"]["kind"] == "temporary"
                      else "checkpoint copy of a sequence that is kept: kept with it")
        if all(not d["reason"] for d in candidates):
            break

    # Delete a parent before any nested child. A bounded or interrupted pass
    # therefore never leaves a surviving parent with a removed dependency.
    ordered = []
    remaining = {d["name"]: d for d in candidates}
    while remaining:
        used = {child for name in remaining for child in nested.get(name, [])}
        # a temporary build sequence goes before its build sequence: an interrupted pass never strands it
        ready = sorted((name for name in remaining if name not in used),
                       key=lambda name: remaining[name]["ident"]["kind"] != "temporary")
        if not ready:
            for d in remaining.values():
                keep_(d, "unresolved cycle in nested sequence dependencies")
            break
        ordered.extend(remaining.pop(name) for name in ready)
    decisions = {d["id"]: d for d in [*ordered, *(d for d in decisions.values() if d["reason"])]}
    return _result(decisions, blockers, notes)


def _result(decisions, blockers, notes):
    rows = []
    for d in decisions.values():
        i = d["ident"]
        action = "keep" if d["reason"] else "remove"
        rows.append(dict(id=d["id"], name=d["name"], action=action, reason=d["reason"] or
                         ("authorized by the director (authorization %s): an unverified build older than the newest "
                          "verified version of its edition" % d["authorization"] if d.get("authorization") else
                          "superseded: older than the kept versions of its edition" if i["kind"] == "version"
                          else "temporary build sequence recorded by the build journal of a removed sequence"
                          if i["kind"] == "temporary" else "checkpoint copy of a removed sequence"),
                         film=i["film"], format=i["format"], version=i["version"], kind=i["kind"],
                         ambiguous=bool(d.get("ambiguous")), **({"authorization": d["authorization"]}
                                                                 if d.get("authorization") and not d["reason"] else {})))
        if d.get("temporary"):
            rows[-1]["temporary_of"] = dict(id=d["temporary"]["owner"], name=d["temporary"]["owner_name"],
                                            journal=d["temporary"]["journal"])
    plan_id = hashlib.sha1(json.dumps(sorted((r["id"], r["name"]) for r in rows if r["action"] == "remove")).encode()).hexdigest()[:12]
    return dict(plan_id=plan_id, remove=[r for r in rows if r["action"] == "remove"],
                keep=[r for r in rows if r["action"] == "keep"], blockers=blockers, notes=notes)


# ------------------------------------------------------------------ running it against Premiere

def retention_dir(root):
    return Path(root) / RETENTION_DIR


def write_json(path, doc):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, default=str) + "\n")
    os.replace(tmp, path)


def media_of(project_file, names):
    found = L.sequence_media(project_file, set(names))
    return {n: sorted({p for m in found.get(n, []) for p in m["paths"]}) for n in names}


def backup_project(root, project_file, run_id, plan, override=False):
    """A verified copy of the SAVED project: the recovery path of every sequence this run removes."""
    src = Path(project_file)
    size = src.stat().st_size
    try:
        storage.gate(retention_dir(root), "package", need_gb=size / 1e9, override=override)
    except storage.StorageRefused as e:
        raise BuildError(f"no room for the pre-retention project copy: {e}", 2)
    dest = retention_dir(root) / "backups" / run_id / src.name
    SP.clone(src, dest)
    want, got = SP.digest_file(src), SP.digest_file(dest)
    if want != got:
        raise BuildError(f"the pre-retention project copy {dest} does not match the saved project (sha256): not removing "
                         "anything", 2)
    write_json(dest.parent / "manifest.json", dict(
        kind="splice87/native-retention-backup", run=run_id, source=str(src), copy=str(dest), sha256=got, bytes=size,
        at=time.strftime("%Y-%m-%dT%H:%M:%S"), removes=[dict(id=r["id"], name=r["name"]) for r in plan["remove"]],
        recover="open the copy in Premiere and copy the sequence back into the live project; the live project is never replaced"))
    return str(dest)


class Conn:
    """The connector as the retention step uses it: JSON calls, nothing cached."""

    def __init__(self, client):
        self.client = client

    def deletion_denied(self):
        return prc.is_denied(GUARDED_DELETE, self.client.denied | prc.denied_tools(self.client.project))

    def __call__(self, tool, **args):
        if tool in ("save_project", GUARDED_DELETE) and self.deletion_denied():
            raise BuildError("project rules deny sequence deletion; native retention is report-only", 2)
        return self.client.call_json(tool, **args)


def sequence_inventory(call):
    seqs = call("get_sequences")
    if not isinstance(seqs, list) or not all(isinstance(s, dict) and all(isinstance(s.get(k), str) and s[k] for k in ("id", "name")) for s in seqs):
        raise BuildError("get_sequences did not return sequences with an id and a name: nothing is removed", 2)
    ids = {s["id"] for s in seqs}
    if len(ids) != len(seqs):
        raise BuildError("duplicate sequence IDs: the native identity is ambiguous", 2)
    if any(s["name"] in ids - {s["id"]} for s in seqs):
        raise BuildError("a sequence name collides with another sequence ID: connector identity is ambiguous", 2)
    return seqs


def main_projects(root):
    """Production-relative paths of the main Premiere projects, by cleanup's own classification (`cleanup.project_classes`
    over `cleanup.scan_files`): auto-saves and backups, and this tool's recovery copies, are not main projects. Raises
    cleanup.Refused when a folder of the production cannot be read."""
    return C.project_classes(C.scan_files(Path(root))[0], root)[1]


def snapshot(call, expect_project, root):
    """(sequences, active, project info). `active` lists every name and id the connector reports as active, or is None
    when it is UNKNOWN (the connector reports it nowhere): the caller must treat None as a blocker. Light sources first
    (a flag on every sequence, get_project_info), then get_active_sequence as native_build.verify_active does. An empty
    list means the connector said, explicitly, that no sequence is active."""
    seqs = sequence_inventory(call)
    info = nb.check_open_project(call, expect_project, root)
    known = bool(seqs) and all(type(s.get("active")) is bool for s in seqs)
    names = [s["name"] for s in seqs if s.get("active") is True]
    identities = {s[k] for s in seqs for k in ("id", "name")}

    def active_tokens(record):
        return [record[k] for k in ("id", "name") if k in record and record[k] is not None]

    act = info.get("activeSequence") if isinstance(info, dict) else None
    reported = []
    if isinstance(act, dict):
        reported = active_tokens(act)
    elif act is not None:
        reported = [act]
    known = known or bool(reported)
    if not known:
        try:
            strong = call("get_active_sequence")
        except (prc.ClientError, OSError, ValueError):
            strong = None
        if isinstance(strong, dict) and "name" in strong:        # a name or an explicit null: the connector answered
            known = True
            reported = active_tokens(strong)
    if any(not isinstance(token, str) or token not in identities for token in reported):
        return seqs, None, info                        # stale or malformed identity must block removals
    return seqs, (sorted(set(names + reported)) if known else None), info


def director_authorized(root):
    """{folded sequence name: authorization id} from the active, still-valid `remove-sequences` authorizations in the
    production's lifecycle record (lifecycle.py authorize)."""
    try:
        doc = L.load(root)
    except L.Refused:
        return {}
    out = {}
    for x in doc.get("authorizations") or []:
        if x["operation"] == "remove-sequences" and L.authorization_status(x) == "active":
            for name in x["subjects"]:
                out[fold(name)] = x["id"]
    return out


def consume_authorizations(root, rep, names_before):
    """An authorization is consumed by the first completed apply that acted on it, even if some named sequences
    stayed protected: the director saw those sequences as they were then, so a later rebuild under the same name
    must never inherit the authorization. A paused or failed apply consumes nothing (its resume needs it)."""
    if rep.get("paused") or rep.get("error"):
        return []
    used = {r.get("authorization") for r in rep["remove"] if r.get("authorization")}
    present = {fold(n) for n in names_before}
    done = []
    for x in (L.load(root).get("authorizations") or []):
        # also one that this apply evaluated but could not act on (e.g. every named sequence was still newer than the
        # newest verified version): a later rebuild under the same name was never seen by the director
        seen = x["operation"] == "remove-sequences" and any(fold(n) in present for n in x["subjects"])
        if (x["id"] in used or seen) and x["status"] == "active":
            L.consume_authorization(root, x["id"], "native_retention.py apply", f"run {rep.get('plan_id')}")
            done.append(x["id"])
    return done


def run(conn, a):
    """One retention run. `a`: project, expect_project, apply, keep, film, protect, max_ops, lease (callable
    or None), gate (MemoryGate or None), storage_override. Returns the report; report['exit'] is the exit code."""
    root = Path(a.project).resolve()
    rep = dict(kind="splice87/native-retention", mode="apply" if a.apply else "report", at=time.strftime("%Y-%m-%dT%H:%M:%S"),
               project=str(root), plan_id=None, remove=[], keep=[], removed=[], blockers=[], backup=None, saved=None,
               readback=None, paused=None, error=None, exit=0, journal=None)
    lease = getattr(a, "lease", None)
    try:
        if lease:
            lease()
        elif os.environ.get("SPLICE87_APP_BOUNDARY") != "fake":
            raise BuildError("native retention requires verified project and Premiere leases", 7)
        if a.keep is None:
            a.keep = default_keep(root)
        if a.keep < min_keep(root):
            raise BuildError("native retention needs the latest version and at least one rollback (or the project-backup "
                             "rollback policy in versions.json, which allows --keep 1)", 1)
        volumes = storage_guard(a.project)
        a.volumes = volumes
        # Approval and validation writers use this same versions.json lock.
        # Hold it through a bounded apply so the chosen keep set cannot change.
        with C.versions_locked(root) if a.apply else nullcontext():
            seqs, active, info = snapshot(conn, a.expect_project, a.project)
            project_file = info["path"]
            jpath = retention_dir(root) / JOURNAL
            rep["journal"] = str(jpath)
            j = nb.Journal(jpath, storage_check=volumes.check)
            open_ = sorted(k for k, v in j.state.items() if "intent" in v and "done" not in v)
            rep["interrupted_intents"] = open_
            previous = verify_previous_run(root, project_file, seqs, j, open_) if a.apply else None
            authorized = director_authorized(root)
            names_before = [x["name"] for x in seqs]
            plan = decide(root, seqs, active=active, project_file=project_file, keep=a.keep, film=a.film, protect=a.protect,
                          authorized=authorized)
            if a.apply and conn.deletion_denied():
                plan["blockers"].append("project rules deny sequence deletion; native retention is report-only")
            elif a.apply and GUARDED_DELETE not in conn.client.list_tools():
                plan["blockers"].append(f"the connector lacks {GUARDED_DELETE}; native retention is report-only")
            if a.apply and not plan["blockers"] and (plan["remove"] or open_ or previous):
                if previous:                            # media of the kept sequences against the copy, BEFORE anything is saved
                    precheck_previous(project_file, seqs, previous)
                try:
                    volumes.check("save")
                    rep["saved"] = nb.save_and_verify(conn, a.expect_project, a.project, before=lease, require_write=True)
                except nb.SaveUnverified as e:
                    raise BuildError(f"refused: the project save could not be verified ({e.why}): nothing was removed", 2)
                seqs, active, info = snapshot(conn, a.expect_project, a.project)
                if info["path"] != project_file or project_file != rep["saved"]["path"]:
                    raise BuildError("the open project path changed after the verified save", 7)
                if previous:
                    recover_previous(conn, project_file, seqs, j, previous, rep)
                plan = decide(root, seqs, active=active, project_file=project_file,
                              keep=a.keep, film=a.film, protect=a.protect, authorized=authorized)
            rep.update(plan_id=plan["plan_id"], remove=plan["remove"], keep=plan["keep"], blockers=plan["blockers"],
                       project_file=project_file, sequences=len(seqs), active=active)
            if a.apply and plan["blockers"]:
                raise BuildError("; ".join(plan["blockers"]), 2)
            if a.apply and (plan["remove"] or open_):
                _apply(conn, a, root, rep, j, plan, seqs, project_file, open_)
            if a.apply and authorized:
                rep["authorizations_consumed"] = consume_authorizations(root, rep, names_before)
    except production_storage.Unavailable as e:
        rep["paused"] = dict(reason="storage", detail=str(e))
        rep["error"], rep["exit"] = ("storage became unavailable: " + str(e) + ". Nothing further was sent; a deletion already "
                                     "requested is reconciled from the journal by the next run, never repeated"), 8
    except (C.Refused, SP.Refused, L.Refused) as e:             # a record or folder the engines refuse to read: kept, audited
        rep["error"], rep["exit"], rep["refused"] = f"refused: {e}", 2, True
    except (BuildError, prc.ClientError, OSError, ValueError, KeyError, TypeError) as e:
        rep["error"], rep["exit"] = str(e), getattr(e, "code", 2)
        rep["unwritable"] = bool(getattr(e, "unwritable", False))
    rep["exit"] = rep["exit"] or (8 if rep["paused"] else 0)
    after = getattr(a, "after", None)
    if after and not rep["exit"] and not rep["blockers"] and not rep["paused"]:
        try:                                                     # the file side of the same checkpoint, only after a clean native step
            rep["files"] = after(rep)
        except Exception as e:  # noqa: BLE001 - a file step never fails the checkpoint it follows
            rep["files"] = dict(refused=f"file retention failed: {type(e).__name__}: {e}")
    elif after:
        rep["files"] = dict(skipped="the native step did not end clean: no file was touched")
    finish(root, rep, getattr(a, "trigger", "manual"), getattr(a, "volumes", None))
    return rep


class StorageRefused(BuildError):
    """A storage refusal. `unwritable`: the production's own folder cannot be trusted either, so nothing is recorded in it."""

    def __init__(self, message, unwritable):
        super().__init__(message, 2)
        self.unwritable = unwritable


def storage_guard(project):
    """Refuse before any request when the production's storage cannot be trusted: a recorded pause, an unusable configured
    root, a drive that is not the registered one. Returns the pinned volumes the run re-checks before each request."""
    root = Path(project).resolve()
    pauses = production_storage.storage_pauses(project)
    if pauses:
        raise StorageRefused("a storage pause is recorded for this production (" + ", ".join(map(str, pauses)) + "): nothing is "
                             "removed. Verify the storage and clear the pause first (references/storage.md)", False)
    problems = production_storage.guard(str(project))
    if problems:
        raise StorageRefused("the production's storage is not usable: " + "; ".join(problems) + ". Nothing is removed", True)
    try:
        return production_storage.MountedStorage(project, [root, retention_dir(root)])
    except production_storage.Unavailable as e:
        raise StorageRefused(f"the production's storage is not mounted as registered ({e}): nothing is removed", True)


def finish(root, rep, trigger, volumes=None):
    """The one record of the run: native-last.json for `splice.py status`, and an `audit` line in the journal (every run,
    report and no-op included). Best effort: a record that cannot be written never turns a clean run into a failure.
    When the storage is not trustworthy (refused as unusable, or lost during the run) nothing is written: a write there
    could create a stray folder at a mount path."""
    if rep.get("unwritable") or rep["paused"] and rep["paused"].get("reason") == "storage":
        return
    if volumes is not None:
        try:
            volumes.check()
        except production_storage.Unavailable:
            return
    doc = dict(summary(rep), trigger=trigger, files=rep.get("files"))
    try:
        write_json(retention_dir(root) / LAST, doc)
        nb.Journal(retention_dir(root) / JOURNAL).append_unchecked(
            ev="audit", outcome=outcome_of(rep), trigger=trigger, mode=rep["mode"], plan=rep["plan_id"], planned=len(rep["remove"]),
            removed=len(rep["removed"]), kept=len(rep["keep"]), blockers=rep["blockers"][:5], exit=rep["exit"],
            error=rep["error"], backup=rep["backup"], paused=rep["paused"], files=rep.get("files"))
    except OSError:
        pass


def verify_previous_run(root, project_file, seqs, journal, pending):
    """Refuse to save collateral damage or an unrelated project after an interrupted pass."""
    prior = journal.last("run")
    if prior is None:
        if pending:
            raise BuildError("an unfinished retention intent has no verified pre-run inventory; inspect its backup", 2)
        return
    concluded = journal.last("readback")
    if concluded and concluded.get("run") == prior.get("run") and concluded.get("ok") and not pending:
        return
    inventory = prior.get("inventory")
    if not isinstance(inventory, dict) or prior.get("project") != project_file:
        raise BuildError("the interrupted retention run lacks a matching project and saved inventory", 2)
    backup = Path(prior.get("backup") or "").resolve()
    if not backup.is_relative_to(retention_dir(root).resolve()) or not backup.is_file():
        raise BuildError("the interrupted retention run has no verified project copy", 2)
    copy_manifest = json.loads((backup.parent / "manifest.json").read_text())
    if SP.digest_file(backup) != copy_manifest.get("sha256"):
        raise BuildError("the interrupted retention backup changed; verify recovery before saving", 2)
    intended = {r["id"] for r in journal.records if r.get("run") == prior["run"] and r.get("ev") == "intent"}
    now = {seq["id"]: seq["name"] for seq in seqs}
    # Only the sequences the interrupted run knew are judged: each is still there under its name, or is one of its
    # journaled deletions. A sequence created since (a new build) is not the run's business.
    damaged = [name for sid, name in inventory.items() if (sid in now and now[sid] != name) or (sid not in now and sid not in intended)]
    if damaged:
        raise BuildError("the interrupted run changed sequences outside its journaled deletions (" + ", ".join(map(repr, damaged[:3]))
                         + "); recover from the backup, then record the inspection with `native_retention.py conclude`", 6)
    return prior


def precheck_previous(project_file, seqs, prior):
    """Before an interrupted run's recovery saves anything: the kept sequences' media in the project file ON DISK still
    match the pre-retention copy (the live state is only readable after a save; a disk file that already differs is
    collateral damage a save must not make permanent)."""
    live = {seq["id"] for seq in seqs}
    kept = [name for sid, name in prior["inventory"].items() if sid in live]
    problems = [n for n, paths in media_of(prior["backup"], kept).items() if media_of(project_file, [n])[n] != paths]
    if problems:
        raise BuildError("the saved project already differs from the pre-retention copy for " + ", ".join(map(repr, problems[:3]))
                         + ": nothing was saved; inspect it, then record the inspection with `native_retention.py conclude`", 6)


def recover_previous(call, project, seqs, journal, prior, rep):
    """Verify a saved interruption against the pre-run recovery copy."""
    before = [{"id": sid, "name": name} for sid, name in prior["inventory"].items()]
    live = {seq["id"] for seq in seqs}
    gone = [seq for seq in before if seq["id"] not in live]
    pre_media = media_of(prior["backup"], [seq["name"] for seq in before])
    result = readback(call, before, gone, project, pre_media)
    rep.update(backup=prior["backup"], readback=result)
    journal.append(ev="readback", run=prior["run"], ok=result["ok"], problems=result["problems"][:20])
    if not result["ok"]:
        raise BuildError("the recovered save differs from its pre-retention copy: " + "; ".join(result["problems"]), 6)


def _apply(call, a, root, rep, j, plan, seqs, project_file, open_):
    lease = getattr(a, "lease", None)
    run_id = time.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex
    want = {r["id"]: r for r in plan["remove"]}
    # an intent without a done is an interrupted deletion: reconcile it against Premiere, never repeat it blindly
    live = {s["id"]: s["name"] for s in seqs}
    for key in open_:
        sid = key.split(":", 1)[1] if key.startswith("rm:") else None
        intent = j.state[key]["intent"]
        if intent.get("project") and intent["project"] != project_file:
            raise BuildError("an unfinished retention intent belongs to a different project path", 7)
        if sid in live and intent.get("name") != live[sid]:
            raise BuildError("an unfinished retention intent refers to an ID with a different name", 2)
        if sid not in live:
            j.done(key, result="reconciled: the sequence is already gone", id=sid)
        elif sid not in want:
            j.done(key, result="abandoned: the sequence is now protected or no longer planned", id=sid)
    if not plan["remove"]:
        return
    pre = media_of(project_file, [s["name"] for s in seqs])
    rep["backup"] = backup_project(root, project_file, run_id, plan, a.storage_override)
    j.append(ev="run", run=run_id, plan=plan["plan_id"], remove=[dict(id=r["id"], name=r["name"]) for r in plan["remove"]],
             backup=rep["backup"], project=project_file, inventory={seq["id"]: seq["name"] for seq in seqs})
    live = {seq["id"]: seq["name"] for seq in seqs}
    for ops, r in enumerate(plan["remove"]):
        if a.max_ops and ops >= a.max_ops:
            rep["paused"] = dict(reason="operation bound", detail=f"{ops} deletions sent (bound {a.max_ops}); run again to continue")
            break
        if a.gate:
            v = a.gate.observe(ops)
            if not v.ok:
                rep["paused"] = dict(reason="memory", detail="; ".join(v.reasons))
                break
        if lease:
            lease()
        now_seqs, active, info = snapshot(call, a.expect_project, root)
        if info["path"] != project_file:
            raise BuildError("the open project path changed during retention", 7)
        if {seq["id"]: seq["name"] for seq in now_seqs} != live:
            raise BuildError("the live sequence inventory changed since the plan", 6)
        if active is None:
            raise BuildError("the active sequence cannot be determined at the point of the deletion: stopping", 2)
        if r["name"] in active or r["id"] in active:
            raise BuildError(f"{r['name']!r} became the active sequence since the plan: stopping", 2)
        key = f"rm:{r['id']}"
        j.intent(key, name=r["name"], id=r["id"], run=run_id, project=project_file)
        if a.volumes:
            a.volumes.check("send")                     # before the request: a lost or swapped drive sends nothing
        # A separate preflight request cannot guard a UI switch before the mutation.
        call(GUARDED_DELETE, projectPath=project_file, sequenceId=r["id"], sequenceName=r["name"])
        if lease:
            lease()
        after = {seq["id"]: seq["name"] for seq in sequence_inventory(call)}
        del live[r["id"]]
        if after != live:
            problems = []
            if r["id"] in after:
                problems.append(f"{r['name']!r} is still in the project after its removal")
            for sid, name in live.items():
                if after.get(sid) != name:
                    problems.append(f"kept sequence {name!r} ({sid}) is missing or renamed after the deletion")
            rep["readback"] = dict(ok=False, problems=problems or ["unexpected sequence after deletion"])
            raise BuildError("readback mismatch: " + "; ".join(rep["readback"]["problems"]), 6)
        j.done(key, name=r["name"], id=r["id"], run=run_id)
        rep["removed"].append(dict(id=r["id"], name=r["name"], how="deleted"))
    # Verify the durable state after a completed or intentionally bounded pass.
    stopped = None
    try:
        if lease:
            lease()
        if nb.check_open_project(call, a.expect_project, root)["path"] != project_file:
            raise BuildError("the open project path changed before the final save", 7)
        if a.volumes:
            a.volumes.check("save")
        rep["saved_after"] = nb.save_and_verify(call, a.expect_project, a.project, before=lease, require_write=True)
    except nb.SaveUnverified as e:
        stopped = BuildError(f"the save after the removals could not be verified ({e.why}); the pre-retention copy is "
                             f"{rep['backup']}", 2)
    rep["readback"] = readback(call, seqs, rep["removed"], (rep.get("saved_after") or {}).get("path") or project_file,
                               pre)
    j.append(ev="readback", run=run_id, ok=rep["readback"]["ok"] and not stopped,
             problems=rep["readback"]["problems"][:20])
    if stopped:
        raise stopped
    if not rep["readback"]["ok"]:
        raise BuildError("readback mismatch after the removals: " + "; ".join(rep["readback"]["problems"][:5])
                         + f". Nothing further was removed; the pre-retention copy is {rep['backup']}", 6)


def readback(call, before, removed, project_file, pre_media):
    """Prove the result: removed sequences gone, every other sequence present with its id and name, the kept sequences
    still referencing exactly the media they referenced before."""
    problems = []
    gone_ids = {r["id"] for r in removed}
    now = sequence_inventory(call)
    ids = {s["id"]: s for s in now}
    for sid in gone_ids:
        if sid in ids:
            problems.append(f"{ids[sid]['name']!r} ({sid}) is still in the project after its removal")
    kept = [s for s in before if s["id"] not in gone_ids]
    for s in kept:
        if s["id"] not in ids:
            problems.append(f"kept sequence {s['name']!r} ({s['id']}) is missing after the run")
        elif ids[s["id"]]["name"] != s["name"]:
            problems.append(f"kept sequence {s['name']!r} is now named {ids[s['id']]['name']!r}")
    try:
        in_file = set(C.sequences_of(project_file))
        after = media_of(project_file, [s["name"] for s in kept])
        for r in removed:
            if r["name"] in in_file and not any(s["name"] == r["name"] for s in kept):
                problems.append(f"{r['name']!r} is still in the saved project file")
        for s in kept:
            if s["name"] not in in_file:
                problems.append(f"kept sequence {s['name']!r} is missing from the saved project file")
            elif after.get(s["name"]) != pre_media.get(s["name"]):
                problems.append(f"kept sequence {s['name']!r} references different media than before the run")
    except Exception as e:  # noqa: BLE001 - what cannot be read back is not proven
        problems.append(f"the saved project cannot be read back ({type(e).__name__}: {e})")
    return dict(ok=not problems, problems=problems, sequences_after=len(now), kept_checked=len(kept))


def outcome_of(rep):
    """One word for what the run amounted to: removed, nothing to remove, blocked (a guard kept everything: reported, not a
    failure), paused or failed."""
    if rep.get("refused") and not rep["removed"]:
        return "refused"
    if rep["error"] and rep["blockers"] and not rep["removed"]:
        return "blocked"
    if rep["error"]:
        return "failed"
    if rep["paused"]:
        return "paused"
    return "removed" if rep["removed"] else ("planned" if rep["remove"] else "nothing to remove")


def summary(rep):
    return dict(kind=rep["kind"], outcome=outcome_of(rep), at=rep["at"], mode=rep["mode"], plan_id=rep["plan_id"], exit=rep["exit"],
                planned_removals=len(rep["remove"]), removed=len(rep["removed"]), kept=len(rep["keep"]),
                ambiguous=[k["name"] for k in rep["keep"] if k.get("ambiguous")], blockers=rep["blockers"],
                backup=rep["backup"], paused=rep["paused"], error=rep["error"],
                readback_ok=(rep["readback"] or {}).get("ok"), interrupted_intents=rep.get("interrupted_intents") or [],
                next=("python3 scripts/native_retention.py apply --project %s --expect-project NAME" % rep["project"])
                if rep["remove"] and rep["mode"] == "report" else None)


# ------------------------------------------------------------------ recovery from the pre-retention copy

def backups(root):
    """Manifests of the pre-retention project copies, oldest first (run ids sort by time)."""
    base = retention_dir(root) / "backups"
    return sorted(p for p in base.glob("*/manifest.json") if p.is_file() and not p.is_symlink()) if base.is_dir() else []


def recovery_report(root, run=None):
    """Verify a pre-retention project copy and say what recovering from it involves. Read-only, no Premiere. The copy is
    a project file: recovery is the operator opening it in Premiere (a second project, the live one stays open) and
    copying the removed sequence back; this report names what the copy holds and, run again afterwards on the saved live
    project, proves the sequence is back with the media the copy gives it. Returns {ok, run, copy, problems, sequences,
    steps}; never raises for a damaged copy (ok is False and says why)."""
    root = Path(root).resolve()
    rep = dict(ok=False, run=None, copy=None, sha256=None, live=None, problems=[], sequences=[], steps=[])
    found = backups(root)
    manifest = next((m for m in found if run and m.parent.name == run), None) if run else (found[-1] if found else None)
    if manifest is None:
        rep["problems"].append(f"no pre-retention copy{' for run ' + run if run else ''} under {retention_dir(root) / 'backups'}")
        return rep
    try:
        doc = json.loads(manifest.read_text())
        copy = Path(doc["copy"])
        rep.update(run=doc["run"], copy=str(copy), sha256=doc["sha256"], live=doc["source"])
        if doc.get("kind") != "splice87/native-retention-backup" or manifest.parent.name != doc["run"]:
            rep["problems"].append("the manifest is not a native retention backup record of this run")
        elif copy.parent != manifest.parent or copy.is_symlink() or not copy.is_file():
            rep["problems"].append(f"the copy {copy} is missing or not a regular file next to its manifest")
        elif not copy.resolve().is_relative_to(retention_dir(root).resolve()):
            rep["problems"].append("the copy is outside the retention folder")
        elif SP.digest_file(copy) != doc["sha256"]:
            rep["problems"].append("the copy's sha256 differs from its manifest: it changed since the run; do not use it")
        if rep["problems"]:
            return rep
        names = [r["name"] for r in doc.get("removes") or []]
        in_copy = set(C.sequences_of(copy))
        copy_media = media_of(copy, names)
        live = Path(doc["source"])
        try:
            in_live = set(C.sequences_of(live)) if live.is_file() else None
            live_media = media_of(live, [n for n in names if in_live and n in in_live]) if in_live else {}
        except Exception as e:  # noqa: BLE001 - an unreadable live project proves nothing
            in_live, live_media = None, {}
            rep["problems"].append(f"the live saved project cannot be read ({type(e).__name__})")
        for name in names:
            row = dict(name=name, in_copy=name in in_copy, media=copy_media.get(name, []),
                       media_online=all(os.path.exists(m) for m in copy_media.get(name, [])),
                       in_live=None if in_live is None else name in in_live)
            row["restored"] = bool(row["in_live"]) and live_media.get(name) == copy_media.get(name)
            rep["sequences"].append(row)
            if not row["in_copy"]:
                rep["problems"].append(f"{name!r} is not in the copy")
        rep["ok"] = not rep["problems"]
        rep["steps"] = [f"open the verified copy {copy} in Premiere as a second project (the live project stays as it is)",
                        "copy each sequence listed below back into the live project, with its media; save the live project",
                        "run `native_retention.py recover` again: each sequence must read restored: true"]
    except (OSError, ValueError, KeyError, TypeError, SyntaxError) as e:
        rep["problems"].append(f"the copy cannot be read ({type(e).__name__}: {e})")
    return rep


def brief_mode(root):
    """The brief's mode (autopilot, director, expert) or None."""
    try:
        return json.loads((Path(root) / "editing" / "brief.json").read_text()).get("mode")
    except (OSError, ValueError, AttributeError):
        return None


def conclude(project, by, director_confirmed=False, note=None, run=None, lease=None):
    """Record, after the operator has inspected the project against the pre-retention copy, that an interrupted or
    refused run is settled: its open intents are closed and a concluding readback is journaled, so the next run no longer
    re-judges that run (and its copy stays for recovery). This is the one way out of a recovery refusal that is not a
    mistake, for example a kept sequence edited on purpose since the interruption. It never talks to Premiere, and it
    is gated like a deletion: the project and Premiere leases must be this session's, the director's confirmation is
    explicit (`director_confirmed`), and in Autopilot the confirmation must also be recorded as the director's own words
    (`note`). Every sequence the run knew that the saved project no longer has, and every one it tried to remove, is
    recorded as held by this copy: `prune` then treats the copy as their sole copy."""
    if not by or not by.strip():
        raise BuildError("--by NAME is required: the inspection is the operator's word, recorded in the journal", 1)
    if not director_confirmed:
        raise BuildError("--director-confirmed is required: concluding leaves the project as it is and lets retention go on; "
                         "the director has to agree after the inspection", 1)
    if brief_mode(project) == "autopilot" and not (note or "").strip():
        raise BuildError("this production is in Autopilot: --director-note must quote the director's own confirmation, "
                         "which is recorded in the journal. Autopilot cannot conclude on its own word", 1)
    if lease:
        lease()
    elif os.environ.get("SPLICE87_APP_BOUNDARY") != "fake":
        raise BuildError("concluding a retention run requires verified project and Premiere leases", 7)
    storage_guard(project)
    root = Path(project).resolve()
    j = nb.Journal(retention_dir(root) / JOURNAL)
    prior = next((r for r in reversed(j.records) if r.get("ev") == "run" and (not run or r.get("run") == run)), None)
    if prior is None:
        raise BuildError("no journaled retention run" + (f" {run}" if run else "") + ": nothing to conclude", 2)
    try:
        in_file = set(C.sequences_of(prior["project"]))
    except Exception as e:  # noqa: BLE001 - what cannot be read cannot be concluded
        raise BuildError(f"the saved project {prior.get('project')} cannot be read ({type(e).__name__}): nothing is concluded", 2)
    tried = {r["id"] for r in j.records if r.get("run") == prior["run"] and r.get("ev") == "intent"}
    held = [dict(id=sid, name=name) for sid, name in (prior.get("inventory") or {}).items()
            if name not in in_file or sid in tried]
    closed = sorted(k for k, v in j.state.items() if "intent" in v and "done" not in v)
    for key in closed:
        j.done(key, result="concluded by the operator after inspection", by=by)
    j.append(ev="readback", run=prior["run"], ok=True, problems=[], concluded_by=by, director_confirmed=True,
             director_note=(note or "").strip() or None, held_by_copy=held,
             note="recorded by `native_retention.py conclude` after the operator inspected the project and its copy")
    return dict(run=prior["run"], closed_intents=closed, held_by_copy=held, backup=prior.get("backup"), by=by)


RECOVERY_WINDOW_DAYS = 30


def copy_time(run_id, at):
    """When a copy was made, from its run id (YYYYMMDDTHHMMSS-...) and the manifest's own `at`: the YOUNGER of the two that
    parse (never older than it claims), or None when neither does. File times are not evidence: a copy or a restore of
    the folder renews them."""
    stamps = []
    for text, fmt in ((str(run_id)[:15], "%Y%m%dT%H%M%S"), (str(at or ""), "%Y-%m-%dT%H:%M:%S")):
        try:
            stamps.append(time.mktime(time.strptime(text, fmt)))
        except ValueError:
            continue
    return max(stamps) if stamps else None


def prune_backups(project, older_than=RECOVERY_WINDOW_DAYS, yes=False, include_sole_copies=False,
                  director_confirmed=False, note=None, lease=None):
    """The only way a pre-retention copy is ever deleted (cleanup.py never touches `.film-editor/retention/`). A copy is
    prunable when its recovery window has closed (older than `older_than` days, at least 7, by its run id and manifest
    time) and it is not the newest copy of any sequence it removed (identified by sequence ID AND name; newer copies lack
    those sequences, so the newest holder is the only way back; a concluded run also holds the sequences it recorded as
    held by its copy) nor the copy of the latest journaled run. A manifest that names a different run than its own folder
    is skipped and reported, never acted on. `include_sole_copies` releases the newest holders too, once the window has
    closed: the director's explicit decision that those sequences are not coming back. Applying that release is gated like
    `conclude`: explicit `director_confirmed`, the director's own words in Autopilot (`note`) and this session's leases.
    Every applied prune passes the storage guard first. A dry run unless `yes`. Journaled."""
    if older_than < 7:
        raise BuildError("the recovery window is at least 7 days", 1)
    if yes and include_sole_copies:
        if not director_confirmed:
            raise BuildError("--include-sole-copies with --yes gives up the only copy of removed sequences: "
                             "--director-confirmed is required", 1)
        if brief_mode(project) == "autopilot" and not (note or "").strip():
            raise BuildError("this production is in Autopilot: --director-note must quote the director's own decision to "
                             "release the sole copies, which is recorded in the journal", 1)
        if lease:
            lease()
        elif os.environ.get("SPLICE87_APP_BOUNDARY") != "fake":
            raise BuildError("releasing sole pre-retention copies requires verified project and Premiere leases", 7)
    if yes:
        storage_guard(project)
    root = Path(project).resolve()
    j = nb.Journal(retention_dir(root) / JOURNAL)
    last = j.last("run")
    protected_run = Path((last or {}).get("backup") or "x").parent.name if last else None
    held = {}
    for r in j.records:
        if r.get("ev") == "readback" and r.get("held_by_copy"):
            held.setdefault(r.get("run"), set()).update((h.get("id"), h.get("name")) for h in r["held_by_copy"])
    docs, rows = [], []
    for m in backups(root):
        try:
            doc = json.loads(m.read_text())
            run_id, removes = doc["run"], doc.get("removes") or []
            keys = {(r.get("id"), r["name"]) for r in removes} | held.get(run_id, set())
        except (OSError, ValueError, KeyError, TypeError):
            rows.append(dict(run=m.parent.name, prune=False, kept_because="unreadable manifest: skipped", removes=[]))
            continue
        if run_id != m.parent.name:
            rows.append(dict(run=m.parent.name, prune=False, removes=[],
                             kept_because=f"its manifest names run {run_id!r}, not its own folder: skipped, never acted on"))
            continue
        docs.append((m, run_id, keys, copy_time(run_id, doc.get("at"))))
    docs.sort(key=lambda d: d[1])
    newest = {}
    for m, run_id, keys, _ in docs:
        for k in keys:
            newest[k] = run_id
    now = time.time()
    for m, run_id, keys, made in docs:
        why = None
        if made is None:
            why = "its age cannot be established from its run id or manifest"
        elif now - made < older_than * 86400:
            why = "inside its recovery window"
        elif run_id == protected_run:
            why = "the copy of the latest journaled run"
        elif not include_sole_copies and any(newest[k] == run_id for k in keys):
            why = "the newest copy of " + ", ".join(repr(n) for _, n in sorted((k for k in keys if newest[k] == run_id),
                                                                              key=str)[:3])
        rows.append(dict(run=run_id, prune=why is None, kept_because=why, removes=sorted(n for _, n in keys), folder=m.parent))
    if yes:
        base = (retention_dir(root) / "backups").resolve()
        for r in rows:
            folder = r.get("folder")
            if r["prune"] and folder is not None and folder.parent.resolve() == base and folder.name == r["run"] \
                    and folder.is_dir() and not folder.is_symlink():
                shutil.rmtree(folder)
                j.append(ev="prune", run=r["run"], removes=r["removes"], older_than=older_than,
                         sole_copies_released=include_sole_copies,
                         director_confirmed=bool(director_confirmed) if include_sole_copies else None,
                         director_note=(note or "").strip() or None)
    for r in rows:
        r.pop("folder", None)
    return dict(applied=bool(yes), older_than=older_than, runs=rows)


# ------------------------------------------------------------------ checkpoint integration

def min_keep(root):
    """The smallest --keep the production's rollback policy allows: 1 under the project-backup rollback policy (the
    verified pre-retention project copy is the rollback), 2 otherwise (the latest plus one rollback sequence). An
    unreadable versions.json raises cleanup.Refused, as every other reader of it does."""
    return 1 if SP.project_backup_rollback(C.load_versions(Path(root).resolve())) else 2


def default_keep(root):
    """Versions kept per edition when the caller does not say: the policy's minimum."""
    return min_keep(root)


def resolve_mode(root, flag="auto"):
    """Report at native checkpoints until the connector's delete-time protection passes acceptance."""
    if flag in MODES:
        return flag
    if os.environ.get("SPLICE87_APP_BOUNDARY") != "fake":
        return "report"
    try:
        brief = json.loads((Path(root) / "editing" / "brief.json").read_text())
        mode = brief.get("mode")
    except (OSError, ValueError, AttributeError):
        mode = None
    return "apply" if mode == "autopilot" else "report"


def at_checkpoint(client, project, expect_project, mode, lease=None, protect=(), keep=None, film=None, max_ops=25,
                  storage_override=False, trigger="checkpoint", max_files=100, swap_stop_gb=None, memory_stop_gb=None,
                  growth_mb_per_op=None, swap_growth_stop_gb=2.0):
    """The automatic step at a validated checkpoint (a build that passed readback and was saved, or a review export that
    passed QA), with a client the caller already holds. Native sequences first, then, only if that step ended clean, the
    superseded files (retention.checkpoint: the same mode, bounded to `max_files`). The caller's own result stays
    authoritative: this never raises, a guard that keeps everything (no version authority, an unreadable record, an
    unknown active sequence...) is a reported no-op (`outcome: blocked`, exit 0), and the memory limits of the build are
    the limits of this step. Returns the run's summary plus `exit` (nonzero only for a real failure or pause)."""
    import retention as R
    ns = argparse.Namespace(project=str(project), expect_project=expect_project, apply=(mode == "apply"), keep=keep,
                            film=film, protect=list(protect), max_ops=max_ops, lease=lease,
                            storage_override=storage_override, gate=_gate(swap_stop_gb, memory_stop_gb, growth_mb_per_op,
                                                                           swap_growth_stop_gb),
                            trigger=trigger,
                            after=lambda rep: R.checkpoint(Path(project).resolve(), mode == "apply", film=film, limit=max_files))
    try:
        rep = run(Conn(client), ns)
    except Exception as e:  # noqa: BLE001 - the checkpoint step must never take the build down with it
        return dict(mode=mode, exit=2, outcome="failed", error=f"retention step failed: {type(e).__name__}: {e}")
    out = dict(summary(rep), trigger=trigger, files=rep.get("files"), report=str(retention_dir(project) / LAST))
    if out["outcome"] in ("blocked", "refused"):
        out["exit"] = 0
    return out


def _gate(swap_stop_gb=None, memory_stop_gb=None, growth_mb_per_op=None, swap_growth_stop_gb=2.0):
    """The memory gate of this step, from the same limits as the build that triggers it. Residual swap is not a stop
    unless the caller sets an explicit ceiling."""
    return host_memory.MemoryGate(host_memory.Policy(
        app_stop_mb=memory_stop_gb * 1024 if memory_stop_gb else None,
        swap_stop_mb=swap_stop_gb * 1024 if swap_stop_gb else None,
        swap_growth_stop_mb=swap_growth_stop_gb * 1024 if swap_growth_stop_gb else None, growth_mb_per_op=growth_mb_per_op))


def last_run(root):
    """The last run's summary (native-last.json), for `splice.py status`; None when there is none."""
    try:
        return json.loads((retention_dir(root) / LAST).read_text())
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------ command line

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("plan", "apply", "status", "recover", "conclude", "prune"))
    ap.add_argument("--run", help="recover, conclude: the run id of the copy (default: the latest)")
    ap.add_argument("--by", help="conclude: who inspected the project against the copy")
    ap.add_argument("--director-confirmed", action="store_true",
                    help="conclude: the director agreed, after the inspection, to leave the project as it is")
    ap.add_argument("--director-note", help="conclude, prune --include-sole-copies --yes: the director's own words "
                                            "(required in Autopilot, journaled)")
    ap.add_argument("--older-than", type=int, default=RECOVERY_WINDOW_DAYS, metavar="DAYS",
                    help="prune: the recovery window in days (default 30, at least 7)")
    ap.add_argument("--include-sole-copies", action="store_true", help="prune: also release the newest copy of a removed sequence")
    ap.add_argument("--yes", action="store_true", help="prune: delete (otherwise a dry run)")
    ap.add_argument("--project", required=True)
    ap.add_argument("--expect-project", help="the open Premiere project's name, e.g. 'My Film.prproj'")
    ap.add_argument("--film", help="only this versions.json film key")
    ap.add_argument("--keep", type=int, default=None, help="versions kept per film and per format (default: 2, latest + "
                    "rollback; 1 under the project-backup rollback policy of versions.json)")
    ap.add_argument("--protect", action="append", default=[], metavar="NAME", help="a sequence never to remove (repeatable)")
    ap.add_argument("--max-ops", type=int, default=0, metavar="N", help="remove at most N sequences this run, then verify, "
                    "save and stop with exit 8; run again for the next batch (0 = all)")
    ap.add_argument("--swap-stop-gb", type=float, default=None,
                    help="optional absolute swap ceiling (off by default: residual swap is not memory pressure)")
    ap.add_argument("--timeout", type=float, help="seconds per connector call")
    ap.add_argument("--generation", type=int, help="project-lease generation printed by `session.py claim`")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--assume-lease", nargs="?", const=True, default=False, help=argparse.SUPPRESS)   # fake server tests only
    storage.add_override(ap)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "status":
            doc = last_run(a.project)
            print(json.dumps(doc, indent=1) if doc else "no native retention run recorded")
            return 0
        if a.cmd == "conclude":
            if a.assume_lease and os.environ.get("SPLICE87_APP_BOUNDARY") != "fake":
                raise BuildError("assumed retention leases require the isolated fake-connector test boundary", 7)
            generation = a.generation if a.generation is not None else nb.read_generation(a.project)
            lease = nb.assumed_lease(a.assume_lease) if a.assume_lease else (lambda: nb.check_lease(a.project, generation))
            print(json.dumps(conclude(a.project, a.by, a.director_confirmed, a.director_note, a.run, lease), indent=1))
            return 0
        if a.cmd == "prune":
            lease = None
            if a.yes and a.include_sole_copies:
                if a.assume_lease and os.environ.get("SPLICE87_APP_BOUNDARY") != "fake":
                    raise BuildError("assumed retention leases require the isolated fake-connector test boundary", 7)
                generation = a.generation if a.generation is not None else nb.read_generation(a.project)
                lease = nb.assumed_lease(a.assume_lease) if a.assume_lease else (lambda: nb.check_lease(a.project, generation))
            print(json.dumps(prune_backups(a.project, a.older_than, a.yes, a.include_sole_copies,
                                           a.director_confirmed, a.director_note, lease), indent=1))
            return 0
        if a.cmd == "recover":
            rep = recovery_report(a.project, a.run)
            if a.json:
                print(json.dumps(rep, indent=1))
            else:
                print(f"pre-retention copy {rep['copy']}: {'verified' if rep['ok'] else 'NOT usable'}")
                for row in rep["sequences"]:
                    print(f"  {row['name']!r}: in copy {row['in_copy']}, in live project {row['in_live']}, restored {row['restored']}")
                for x in rep["problems"]:
                    print(f"  problem: {x}")
                for i, x in enumerate(rep["steps"], 1):
                    print(f"  {i}. {x}")
            return 0 if rep["ok"] else 2
        if not a.expect_project:
            raise BuildError("--expect-project is required (the open project's name)", 1)
        if a.keep is None:
            a.keep = default_keep(a.project)
        if a.keep < min_keep(a.project):
            raise BuildError("--keep must be at least 2 (1 under the project-backup rollback policy of versions.json)", 1)
        if a.assume_lease and os.environ.get("SPLICE87_APP_BOUNDARY") != "fake":
            raise BuildError("assumed retention leases require the isolated fake-connector test boundary", 7)
        generation = a.generation if a.generation is not None else nb.read_generation(a.project)
        lease = nb.assumed_lease(a.assume_lease) if a.assume_lease else (lambda: nb.check_lease(a.project, generation))
        a.apply = a.cmd == "apply"
        a.lease, a.gate = lease, _gate(a.swap_stop_gb)
        if lease:
            lease()
        with prc.open_client(a.project, a.timeout) as client:
            connected, _ = client.status(wait=15)
            if not connected:
                raise prc.ClientError(prc.NOT_CONNECTED, 5)
            rep = run(Conn(client), a)
        if a.json:
            print(json.dumps(rep, indent=1, default=str))
        else:
            print(f"native retention ({rep['mode']}): {len(rep['remove'])} planned, {len(rep['removed'])} removed, "
                  f"{len(rep['keep'])} kept; plan {rep['plan_id']}")
            for r in rep["remove"]:
                print(f"  remove {r['name']!r}: {r['reason']}")
            for k in rep["keep"]:
                print(f"  keep   {k['name']!r}: {k['reason']}")
            for b in rep["blockers"]:
                print(f"  blocker: {b}")
            if rep["backup"]:
                print(f"  backup: {rep['backup']}")
            if rep["paused"]:
                print(f"  paused: {rep['paused']['reason']}: {rep['paused']['detail']}")
            if rep["error"]:
                print(f"native_retention: {rep['error']}", file=sys.stderr)
        return rep["exit"]
    except (BuildError, prc.ClientError) as e:
        print(f"native_retention: {e}", file=sys.stderr)
        return e.code
    except (C.Refused, SP.Refused, OSError, ValueError) as e:
        print(f"native_retention: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
