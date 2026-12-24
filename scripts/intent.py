"""Director intent that survives revisions: a requirements ledger in the production brief, enforced on real plans.

The director's instructions (objectives, who the film is about, what must never return, what must be in it, sound,
tone, humour, pacing, geography, formats, approved treatments) live in <root>/editing/brief.json under
`requirements`, beside the answers `splice.py start` collected. The brief is the production's source of truth, so the
ledger survives compaction, context resets, harness transfers, delegation, restarts, backend changes and reopening:
every session reads the same file. Writes go through splice.update_brief (session lock plus revision check).

    intent.py add --project ROOT --kind exclusion --hard --text "no more of the beach clip"
                  [--media FILE] [--range 12.0-31.5] [--said-by director] [--source "review of v03"]
                  [--scope film|opening|edition:portrait] [--supersedes R3] [--person P2]
    For a hard format cap, give --max-duration SECONDS with film, edition:youtube or edition:instagram scope.
    intent.py supersede --project ROOT ID --text "..." [...]   newer explicit feedback replaces ID (kept in history)
    intent.py withdraw --project ROOT ID --reason "..."          the director lifted it (kept in history)
    intent.py redirect --project ROOT --film NAME --basis "their words" [--keep R44 ...] [--drop R46 ...] [--apply]
        the creative direction of ONE film changed: its earlier hard creative instructions stop applying to it, except
        exclusions, runtime caps and those kept. Other films sharing the ledger keep every one of them.
    intent.py carried --before OLD.json --after NEW.json       sources the rebuild leaves out
    intent.py list --project ROOT [--all] [--json]
    intent.py participant --project ROOT --id P2 --label "aunt" [--confirmed-by director] [--reference FILE@SECONDS]
    intent.py lineage --project ROOT --derived FILE --source FILE [--range A-B] [--tool T --parameters JSON]
                                                                    record what a derived asset contains
    intent.py check --project ROOT (--plan PLAN.json | --production production.json) [--readback TIMELINE.json]
                    [--render RESULT.json] [--review REVIEW.json --export FILE] [--json] [--out REPORT.json]

Kinds: objective, protagonist, participant, treatment, exclusion, inclusion, sound, tone, humour, pacing, geography,
format, other. Strength: --hard (a requirement: violating it fails acceptance) or the default preference (guides
judgement and is reviewed, never mechanically enforced). A requirement is never deleted: supersede and withdraw keep
it, with who said what and when, in its history.

Media identity is size plus SHA-256 (cached per path, size and mtime), so a renamed or copied file is still the same
source. A derived asset (a freeze frame, a rendered composition, a Motion Kit render, a proxy) carries its sources
through lineage: Motion Kit manifests, native freeze frames, proxy maps and `intent.py lineage` records. A used
file that looks derived but has no lineage is reported as UNVERIFIED, never as clean.

`check` reports each active requirement as violated, satisfied, unverified or advisory, with the timeline location,
the evidence level (planned or verified against the editor's saved timeline) and what remains uncertain. A build
receipt can corroborate the render step. The exported picture and sound require separate review. Hard violations exit 2.
Private participant data stays in the production (.film-editor/participants.json), never in the skill repository.
Original media is never deleted or moved because it was excluded.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import sys
import unicodedata
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

KINDS = ("objective", "protagonist", "participant", "treatment", "exclusion", "inclusion", "sound", "tone",
         "humour", "pacing", "geography", "format", "other")
MEDIA_KINDS = ("exclusion", "inclusion")
DERIVED_DIRS = ("stills", "graphics", "renders", "proxies", "proxy", "composites", "freeze", "exports",
                "working-copies")
IMAGE = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".heic", ".webp", ".psd"}


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def meta_dir(root):
    d = Path(root) / ".film-editor"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------- media identity

class Hashes:
    """size + SHA-256 per file, cached by (path, size, mtime) in the production's .film-editor."""

    def __init__(self, root):
        self.path = meta_dir(root) / "media-identity.json"
        try:
            self.cache = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.cache = {}
        self.dirty = False

    def identity(self, file):
        p = Path(file)
        try:
            key = str(p.resolve())
            with p.open("rb") as stream:
                st = os.fstat(stream.fileno())
                stamp = [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]
                hit = self.cache.get(key)
                if hit and hit.get("stamp") == stamp:
                    return {"sha256": hit["sha256"], "size": st.st_size}
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
                after = os.fstat(stream.fileno())
                if (st.st_size, st.st_mtime_ns, st.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    return None
        except (OSError, RuntimeError):
            return None
        self.cache[key] = {"sha256": digest, "stamp": stamp}
        self.dirty = True
        return {"sha256": digest, "size": st.st_size}

    def save(self):
        if self.dirty:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.cache, indent=0))
            os.replace(tmp, self.path)


# ---------------------------------------------------------------- ledger

def _splice():
    import splice
    return splice


def ledger(doc):
    """The ledger container, repaired in place when hand-edited: a bare list becomes {items}, and an entry that is
    not an object is kept as a hard item to review (its words preserved), never dropped."""
    req = doc.get("requirements")
    if isinstance(req, list):
        req = {"items": req}
    if not isinstance(req, dict):
        req = {}
    doc["requirements"] = req
    items = req.get("items") if isinstance(req.get("items"), list) else []
    req["items"] = [i if isinstance(i, dict) else {"id": f"R?{n}", "kind": "other", "strength": "hard",
                                                     "status": "active", "text": str(i), "malformed": True}
                    for n, i in enumerate(items, 1)]
    return req


def _next_id(items):
    nums = [int(str(i.get("id", ""))[1:]) for i in items if str(i.get("id", ""))[1:].isdigit()]
    return f"R{max(nums or [0]) + 1}"


def film_key(name):
    return " ".join(unicodedata.normalize("NFC", str(name or "")).split()).casefold()


def applies_to(item, film):
    """Whether a requirement holds for `film`. Several films may share one ledger: `films` limits a requirement to the
    films it names, `obsolete_for` records the ones whose direction has moved on. No film named: it holds."""
    if not film:
        return True
    films = item.get("films")
    if isinstance(films, list) and films and film_key(film) not in {film_key(x) for x in films}:
        return False
    gone = item.get("obsolete_for")
    return not (isinstance(gone, list) and any(isinstance(x, dict) and film_key(x.get("film")) == film_key(film) for x in gone))


def valid_source_range(value):
    return (isinstance(value, (tuple, list)) and len(value) == 2
            and all(isinstance(t, (int, float)) and not isinstance(t, bool) for t in value)
            and 0 <= value[0] < value[1] < float("inf"))


def _parse_range(text):
    if not text:
        return None
    a, _, b = text.partition("-")
    try:
        lo, hi = float(a), float(b)
    except ValueError:
        raise SystemExit(f"--range takes START-END in source seconds (for example 12.0-31.5), not {text!r}")
    if not valid_source_range([lo, hi]):
        raise SystemExit(f"--range {text}: expected finite source seconds with 0 <= start < end")
    return [lo, hi]


def duration_scope(scope):
    return scope in ("film", "edition:youtube", "edition:instagram")


def duration_cap(item):
    target = item.get("target")
    return isinstance(target, dict) and "max_duration_seconds" in target


def _target(a, root):
    t = {}
    if getattr(a, "media", None):
        p = Path(a.media).expanduser()
        ident = Hashes(root)
        got = ident.identity(p)
        ident.save()
        if got is None:
            raise SystemExit(f"--media {p}: not readable here; give a file this machine can read, so its identity "
                             "(size + SHA-256) is recorded and survives renames")
        t["media"] = {"path": str(p.resolve()), "name": p.name, **got}
    if getattr(a, "range", None):
        if "media" not in t:
            raise SystemExit("--range needs --media (a range of which source?)")
        t["range"] = _parse_range(a.range)
    if getattr(a, "person", None):
        t["person"] = a.person
    maximum = getattr(a, "max_duration", None)
    if maximum is not None:
        if a.kind != "format" or not a.hard or t or not duration_scope(a.scope or "film"):
            raise SystemExit("--max-duration requires --kind format --hard and scope film, edition:youtube or edition:instagram")
        if not 0 < maximum < float("inf"):
            raise SystemExit("--max-duration needs a positive finite number of seconds")
        t["max_duration_seconds"] = maximum
    return t or None


def _item(a, root, items):
    if a.kind not in KINDS:
        raise SystemExit(f"--kind must be one of {', '.join(KINDS)}")
    it = {"id": _next_id(items), "kind": a.kind, "strength": "hard" if a.hard else "preference", "text": a.text,
          "scope": a.scope or "film", "status": "active",
          "provenance": {"said_by": a.said_by, "at": now(), "source": a.source or ""}, "history": []}
    if getattr(a, "film", None):
        it["films"] = list(a.film)
    tgt = _target(a, root)
    if tgt:
        it["target"] = tgt
    if a.kind in MEDIA_KINDS and it["strength"] == "hard" and not tgt:
        it["note"] = "no media target: enforced only by review, not by identity (add --media to enforce)"
    return it


def cmd_add(a, supersedes=None):
    sp = _splice()
    root = Path(a.project).resolve()
    out = {}

    def change(doc):
        items = ledger(doc)["items"]
        it = _item(a, root, items)
        old_id = supersedes or a.supersedes
        if old_id:
            old = next((x for x in items if x["id"] == old_id), None)
            if old is None:
                raise SystemExit(f"{old_id}: no such requirement")
            if old["status"] != "active":
                raise SystemExit(f"{old_id} is already {old['status']}")
            if duration_cap(old):
                if not duration_cap(it):
                    raise SystemExit(f"{old_id} is a runtime cap. Supply the new --max-duration.")
                if a.scope is None:
                    it["scope"] = old.get("scope") or "film"
            named = {film_key(f) for f in it.get("films", [])}
            if named and not {film_key(f) for f in old.get("films") or [None]} <= named:
                for f in it["films"]:             # new words for one film: the others keep the old ones
                    old.setdefault("obsolete_for", []).append({"film": f, "at": now(), "basis": it["text"], "said_by": a.said_by})
                old["history"].append({"at": now(), "event": "obsolete", "film": ", ".join(it["films"]), "by": it["id"],
                                       "said_by": a.said_by})
                it["replaces_here"] = old_id
            else:
                old["status"] = "superseded"
                old["superseded_by"] = it["id"]
                old["history"].append({"at": now(), "event": "superseded", "by": it["id"], "said_by": a.said_by})
                it["supersedes"] = old_id
            for k in ("target",) if named else ("target", "films", "obsolete_for"):   # a newer wording keeps its scope
                if k not in it and k in old:
                    it[k] = old[k]
        items.append(it)
        out.update(it)

    sp.update_brief(root, change)
    print(f"{out['id']} ({out['strength']} {out['kind']}): {out['text']}"
          + (f"  [supersedes {out['supersedes']}]" if out.get("supersedes") else "")
          + (f"  [replaces {out['replaces_here']} for {', '.join(out['films'])} only]" if out.get("replaces_here") else "")
          + (f"\n  note: {out['note']}" if out.get("note") else ""))
    return 0


def cmd_withdraw(a):
    sp = _splice()

    def change(doc):
        it = next((x for x in ledger(doc)["items"] if x["id"] == a.id), None)
        if it is None:
            raise SystemExit(f"{a.id}: no such requirement")
        it["status"] = "withdrawn"
        it["history"].append({"at": now(), "event": "withdrawn", "reason": a.reason, "said_by": a.said_by})

    sp.update_brief(Path(a.project).resolve(), change)
    print(f"{a.id} withdrawn (kept in history)")
    return 0


def redirect_plan(items, film, keep=(), drop=()):
    """(obsolete, kept) for one film when its creative direction changes. What was excluded stays excluded and format
    caps stay measured unless the director drops them by ID; everything else hard was written for the old direction."""
    unknown = sorted({*keep, *drop} - {i["id"] for i in items})
    if unknown:
        raise SystemExit(f"no active requirement for {film}: {', '.join(unknown)}")
    obsolete, kept = [], []
    for i in items:
        override = isinstance(i.get("target"), dict) and "storage_override" in i["target"]
        stays = i["id"] in keep or override or (i["id"] not in drop and (
            i["strength"] != "hard" or i["kind"] == "exclusion" or duration_cap(i)))
        (kept if stays else obsolete).append(i)
    return obsolete, kept


def cmd_redirect(a):
    root = Path(a.project).resolve()
    items = [i for i in load_items(root, film=a.film)]
    obsolete, kept = redirect_plan(items, a.film, a.keep, a.drop)
    asked = [i for i in obsolete if i["kind"] == "inclusion"]
    if asked:
        print(f"{len(asked)} thing(s) the director asked to see would leave with the old direction. A new start is not a "
              f"reason to lose them: keep the ones that still belong (--keep {' '.join(i['id'] for i in asked)})")
    for label, rows in (("no longer applies", obsolete), ("still applies", [i for i in kept if i["strength"] == "hard"])):
        for i in rows:
            print(f"{label:<18} {i['id']:<5} {i['kind']:<10} {i['text'][:110]}")
    if not a.apply:
        print(f"dry run: {len(obsolete)} requirement(s) would stop applying to {a.film}; other films keep them. Add --apply")
        return 0
    gone = {i["id"] for i in obsolete}

    def change(doc):
        for it in ledger(doc)["items"]:
            if it.get("id") in gone:
                it.setdefault("obsolete_for", []).append({"film": a.film, "at": now(), "basis": a.basis, "said_by": a.said_by})
                it.setdefault("history", []).append({"at": now(), "event": "obsolete", "film": a.film, "said_by": a.said_by})

    if gone:
        _splice().update_brief(root, change)
    print(f"{len(gone)} requirement(s) no longer apply to {a.film}. Record the new direction with intent.py add --film")
    return 0


def cmd_carried(a):
    """What an earlier plan showed and a later one does not. A rebuild once dropped scenes the director had praised."""
    seen = []
    for plan in (a.before, a.after):
        path = Path(plan).resolve()
        found = {}
        for u in uses_from_plan(json.loads(path.read_text()), path.parent, a.media_root):
            found.setdefault(Path(u["path"]).name, []).append(u)
        seen.append(found)
    before, after = seen
    lost = sorted(set(before) - set(after))
    for name in lost:
        print(f"not in the new plan: {name} ({len(before[name])} use(s))")
    print(f"{len(before) - len(lost)} of {len(before)} sources carried over, {len(lost)} left out: name any the director "
          "liked, or say who asked for the change (matched by file name; check trimmed ranges by eye)")
    return 0


def record_storage_override(root, basis, by, scope, floor_gb, record, expires=None):
    """The ledger side of an owner-authorised storage override (storage.py authorise-override): a hard `other`
    requirement whose target names the override record. Returns its ID. `check` treats it as operational."""
    sp = _splice()
    out = {}

    def change(doc):
        items = ledger(doc)["items"]
        it = {"id": _next_id(items), "kind": "other", "strength": "hard", "scope": "film", "status": "active",
              "text": (f"Storage override (owner-authorised): continue this production below the internal storage "
                       f"reserve; the OS floor ({floor_gb:g} GiB) stays. Basis: \u201c{basis}\u201d"
                       + (f" Until {expires}." if expires else "")),
              "target": {"storage_override": {"scope": scope, "record": record}},
              "provenance": {"said_by": by, "at": now(), "source": "storage.py authorise-override"}, "history": []}
        items.append(it)
        out.update(it)

    sp.update_brief(Path(root).resolve(), change)
    return out["id"]


def withdraw_item(root, item_id, reason, said_by="director"):
    """Withdraw one active requirement (kept in history); a no-op when it is already withdrawn or superseded."""
    sp = _splice()

    def change(doc):
        it = next((x for x in ledger(doc)["items"] if x.get("id") == item_id), None)
        if it is None:
            raise SystemExit(f"{item_id}: no such requirement")
        if it.get("status", "active") != "active":
            return
        it["status"] = "withdrawn"
        it.setdefault("history", []).append({"at": now(), "event": "withdrawn", "reason": reason, "said_by": said_by})

    sp.update_brief(Path(root).resolve(), change)


def storage_override_ids(root):
    """Ledger IDs that record an owner storage override (by target, or named by the production's override record):
    operational authorisations, never something to find in the picture."""
    try:
        import storage
        rec = storage.read_override(root)
    except Exception:                       # noqa: BLE001 - an unreadable record only loses the cross-reference
        return set()
    return {rec["ledger_id"]} if rec.get("ledger_id") and rec.get("state") == "active" else set()


def load_items(root, include_all=False, film=None):
    sp = _splice()
    doc = sp.load_brief(root) or {}
    items = [normalise(i) for i in ledger(dict(doc))["items"]]
    return items if include_all else [i for i in items if i["status"] == "active" and applies_to(i, film)]


def instruction_digest(item):
    record = {key: item.get(key) for key in ("id", "kind", "text", "scope", "strength", "target", "provenance")}
    return hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()


def normalise(i):
    """A hand-edited or partial item is kept and checked conservatively, never dropped: no strength means hard."""
    i = dict(i)
    i["status"] = str(i.get("status") or "active").strip().lower()
    if i["status"] not in ("active", "superseded", "withdrawn"):
        i["status"], i["malformed"] = "active", True     # unknown status: kept in force and flagged
    if i.get("strength") not in ("hard", "preference"):
        i["strength"] = "hard"
    i.setdefault("id", "R?")
    i.setdefault("kind", "other")
    i.setdefault("text", "")
    i["provenance"] = {"said_by": "", "at": "", "source": "", **(i.get("provenance") or {})}
    return i


def cmd_list(a):
    items = load_items(Path(a.project).resolve(), a.all, a.film)
    if a.json:
        print(json.dumps(items, indent=1))
        return 0
    if not items:
        print("no director requirements recorded")
    for i in items:
        tgt = i.get("target") or {}
        where = ""
        if "media" in tgt:
            where = f" [{tgt['media'].get('name', '?')}" + (f" {tgt['range'][0]}-{tgt['range'][1]} s" if "range" in tgt else "") + "]"
        if "person" in tgt:
            where += f" [person {tgt['person']}]"
        print(f"{i['id']} {i['status']:<10} {i['strength']:<10} {i['kind']:<11} {i['text']}{where}"
              f"  ({i['provenance']['said_by'] or '?'}, {(i['provenance']['at'] or '?')[:10]}"
              f"{', ' + i['provenance']['source'] if i['provenance']['source'] else ''})")
    return 0


# ---------------------------------------------------------------- participants and lineage (private, per production)

def _jload(p, default):
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return default


def _jsave(p, data):
    tmp = Path(p).with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    os.replace(tmp, p)


def cmd_participant(a):
    root = Path(a.project).resolve()
    path = meta_dir(root) / "participants.json"
    data = _jload(path, {"participants": {}})
    rec = data["participants"].get(a.id, {"history": []})
    rec.update({"label": a.label or rec.get("label", ""), "confirmed_by": a.confirmed_by or rec.get("confirmed_by", "")})
    if a.reference:
        rec.setdefault("references", []).append(a.reference)
    rec["history"].append({"at": now(), "label": rec["label"], "confirmed_by": rec["confirmed_by"]})
    data["participants"][a.id] = rec
    _jsave(path, data)
    state = f"confirmed by {rec['confirmed_by']}" if rec["confirmed_by"] else "UNCONFIRMED (a proposal: never a named introduction or hero shot)"
    print(f"{a.id} ({rec['label']}): {state}")
    return 0


def record_lineage(root, derived, source, *, range_=None, tool=None, parameters=None, hashes=None):
    """Record that `derived` contains `source` (both identified by size and SHA-256) in the production's lineage.
    `tool` and `parameters` say how it was made (a working-copy conversion, for example). Recording the same source
    again for the same derived bytes is idempotent. Returns the source entry, or None when a file is unreadable."""
    root = Path(root).resolve()
    own = hashes is None
    hashes = hashes or Hashes(root)
    d, s = hashes.identity(derived), hashes.identity(source)
    if own:
        hashes.save()
    if d is None or s is None:
        return None
    path = meta_dir(root) / "lineage.json"
    data = _jload(path, {"derived": {}})
    entry = {"sha256": s["sha256"], "size": s["size"], "path": str(Path(source).resolve())}
    if range_:
        entry["range"] = list(range_)
    if tool:
        entry["tool"] = tool
    if parameters:
        entry["parameters"] = parameters
    record = data["derived"].setdefault(d["sha256"], {"path": str(Path(derived).resolve()), "sources": []})
    record["size"] = d["size"]
    if entry not in record["sources"]:
        record["sources"].append(entry)
        _jsave(path, data)
    return entry


def cmd_lineage(a):
    try:
        params = json.loads(a.parameters) if a.parameters else None
    except ValueError as e:
        raise SystemExit(f"--parameters must be JSON ({e})")
    entry = record_lineage(a.project, a.derived, a.source, range_=_parse_range(a.range) if a.range else None,
                           tool=a.tool, parameters=params)
    if entry is None:
        raise SystemExit("both --derived and --source must be readable files")
    print(f"{Path(a.derived).name} contains {Path(a.source).name}" + (f" {a.range} s" if a.range else "")
          + (f" (made by {a.tool})" if a.tool else ""))
    return 0


def _lineage_path(src, manifest_dir, root):
    """A Motion Kit source as written: absolute, relative to its manifest, or relative to the production root."""
    p = Path(src)
    if p.is_absolute():
        return p
    candidates = {(base / p).resolve() for base in (manifest_dir, Path(root)) if (base / p).is_file()}
    return next(iter(candidates)) if len(candidates) == 1 else None


def harvest_lineage(root, hashes, derived_files=None):
    """Use only the render named by Motion Kit's manifest and explicit lineage records."""
    out = {}
    for sha, rec in _jload(meta_dir(root) / "lineage.json", {"derived": {}})["derived"].items():
        out.setdefault(sha, []).extend(rec["sources"])
        if derived_files is not None and rec.get("path"):
            derived_files[Path(rec["path"]).resolve()] = rec.get("size")
    for man in Path(root).glob("graphics/**/manifest.json"):
        m = _jload(man, {})
        movie, assets = m.get("movie"), m.get("assets")
        if not isinstance(movie, str) or not movie or not isinstance(assets, list):
            continue
        render = (man.parent / movie).resolve()
        if not render.is_relative_to(man.parent.resolve()):
            continue
        got = hashes.identity(render)
        if not got:
            continue
        if derived_files is not None:
            derived_files[render] = got["size"]
        sources = out.setdefault(got["sha256"], [])
        bound = m.get("movie_sha256") == got["sha256"]
        if not bound:
            sources.append({})                        # legacy or replaced render: no verified binding
            if m.get("movie_sha256"):
                continue
        footage = m.get("footage") or []
        ranged = {row["frames_dir"] for row in footage if isinstance(row, dict) and row.get("frames_dir")}
        for row in [*assets, *footage]:
            if isinstance(row, dict) and row.get("kind") == "video frames" and row.get("copy") in ranged:
                continue
            source = row.get("source") if isinstance(row, dict) else None
            if source == "generated":
                continue
            path = _lineage_path(source, man.parent, root) if isinstance(source, str) and source else None
            entry = {"verified": False, **({"path": str(path)} if path else {})}
            if isinstance(row, dict) and isinstance(row.get("source_sha256"), str):
                entry.update(sha256=row["source_sha256"], verified=bound)
            if isinstance(row, dict) and row.get("in") is not None:
                start = float(row["in"])
                entry["range"] = [start, float(row["out"]) if row.get("out") is not None else start + 1e-3]
            sources.append(entry)
    return out


def ancestors(digest, lineage, hashes, parents=(), verified=True):
    if digest in parents:
        return [{}]                             # a cycle cannot verify source lineage
    found = []
    for row in lineage.get(digest, []):
        src = dict(row, verified=verified and row.get("verified", True))
        path = src.get("path")
        actual = hashes.identity(path) if path else None
        recorded = src.get("sha256")
        if actual and recorded and actual["sha256"] != recorded.lower():
            found.append(src)                   # only the recorded bytes could be in the render
            found.append({})
            continue
        sha = actual["sha256"] if actual else recorded
        src["sha256"] = sha.lower() if isinstance(sha, str) else None
        found.append(src)
        if sha:
            if path and looks_derived(path) and sha.lower() not in lineage:
                found.append({})
            found.extend(ancestors(sha.lower(), lineage, hashes, (*parents, digest), src["verified"]))
    return found


# ---------------------------------------------------------------- usage extraction

def _audio_use(v):
    """source_audio as written in a plan ("included") or a production ({"use": "included", "reason": ...})."""
    return v.get("use") if isinstance(v, dict) else v


def _overlap(a, b):
    return a[0] < b[1] and b[0] < a[1]


def uses_from_plan(plan, plan_dir, media_root=None):
    """native-builder plan (video[], audio[]): every placed source with its timeline span and source range."""
    out = []
    base = Path(media_root) if media_root else plan_dir
    for lane in ("video", "audio"):
        for it in plan.get(lane, []):
            src = it.get("path") or it.get("src")
            if not src:
                continue
            p = Path(src) if Path(src).is_absolute() else base / src
            try:
                t0, t1 = float(it["t0"]), float(it["t1"])
            except (KeyError, TypeError, ValueError):
                raise ValueError(f"{lane} item {it.get('id') or src}: needs numeric t0 and t1") from None
            if it.get("freeze_at") is not None:
                rng, how = [float(it["freeze_at"]), float(it["freeze_at"]) + 1e-3], "freeze frame"
            else:
                s_in = float(it.get("sourceIn") or 0)
                rng, how = [s_in, s_in + (t1 - t0) * float(it.get("speed") or 1)], lane
            digest = it.get("source_sha256") if lane == "video" and not it.get("still") else None
            out.append({"path": str(p), "item": it.get("id") or it.get("src"), "lane": lane, "timeline": [t0, t1],
                        "sha256": digest.lower() if isinstance(digest, str) else None,
                        "range": rng, "how": how, "people": it.get("people") or [], "role": it.get("role"),
                        "kind": it.get("kind"), "source_audio": _audio_use(it.get("source_audio"))})
    return out


def uses_from_production(doc, prod_dir):
    import production_model as pm
    media = {m["id"]: m for m in doc.get("media", [])}
    out = []
    for variant in ["default", *sorted((doc.get("variants") or {}).keys())]:
        try:
            rows = pm.elements(doc, variant)
        except Exception as e:  # noqa: BLE001 - a broken production is reported, not hidden
            raise SystemExit(f"the production does not validate ({e}); fix it before checking intent")
        rate = pm.scope_rate(doc if variant == "default" else doc["variants"][variant], doc)
        for row in rows:
            el = row["element"]
            if el.get("media") not in media:
                continue
            m = media[el["media"]]
            fr = row.get("frames") or {}
            start = fr["start_frame"] / rate if "start_frame" in fr else el.get("start", 0)
            dur = fr["duration_frames"] / rate if "duration_frames" in fr else el.get("duration", 0)
            src_rate = pm.rate(m["rate"]) if "rate" in m else rate
            s_in = fr["in_frame"] / src_rate if "in_frame" in fr else el.get("in", 0)
            digest = m.get("sha256")
            out.append({"path": str((prod_dir / m["file"]) if not Path(m["file"]).is_absolute() else m["file"]),
                        "sha256": digest.lower() if isinstance(digest, str) else None,
                        "heard": row["section"] == "clips" and pm.clip_sound(el, m.get("kind", "video")), "item": el.get("id"), "lane": row["section"],
                        "timeline": [float(start), float(start + dur)], "range": [float(s_in), float(s_in + dur)],
                        "how": row["section"], "people": el.get("people") or [], "role": el.get("role"),
                        "kind": m.get("kind"), "source_audio": _audio_use(el.get("source_audio")),
                        "variant": variant})
    return out


def valid_digest(value):
    return isinstance(value, str) and len(value) == 64 and all(char in "0123456789abcdefABCDEF" for char in value)


def looks_derived(path):
    p = Path(path)
    return any(part.lower() in DERIVED_DIRS for part in p.parts[-4:-1]) or "_f" in p.stem and p.suffix.lower() in IMAGE


# ---------------------------------------------------------------- check

def blocks_build(requirement):
    return requirement["strength"] == "hard" and (requirement["status"] == "violated" or (
        requirement["status"] == "unverified" and requirement["kind"] == "exclusion"
        and not requirement.get("requires_creative_review")))



def check(root, uses, items, hashes, participants, level="planned"):
    lineage = harvest_lineage(root, hashes)
    for u in uses:
        declared = u.get("sha256")
        got = hashes.identity(u["path"])           # the bytes win over a declared digest whenever they are readable
        u["sha256"] = got["sha256"] if got else None
        u["declared"] = declared if got and declared and declared != got["sha256"] else None
        u["sources"] = ancestors(u["sha256"], lineage, hashes)
    camera = {u["sha256"] for u in uses if u["lane"] in ("video", "clips") and u["sha256"]
              and u.get("kind") in (None, "video", "mov")}
    for u in uses:                         # whose camera sound is actually in the cut (never music, SFX or VO)
        if "heard" not in u:
            if u["lane"] == "audio":
                u["heard"] = bool(u["sha256"] and u["sha256"] in camera) or u.get("source_audio") in ("included", "ducked")
            else:
                u["heard"] = u.get("source_audio") in ("included", "ducked")
    results = []
    operational = storage_override_ids(root)
    for it in items:
        r = {"id": it["id"], "kind": it["kind"], "strength": it["strength"], "text": it["text"], "level": level,
             "locations": [], "uncertain": []}
        tgt = it.get("target") if isinstance(it.get("target"), dict) else {}
        if isinstance(tgt.get("storage_override"), dict) or (it["id"] in operational and it["kind"] == "other"):
            r.update(status="satisfied", operational="storage-override")
            r["uncertain"].append("an operational storage authorisation (storage.py show-override), not judged in "
                                  "the film")
            results.append(r)
            continue
        malformed_target = (
            ("target" in it and not isinstance(it["target"], dict))
            or ("media" in tgt and not isinstance(tgt["media"], dict))
            or ("range" in tgt and not valid_source_range(tgt["range"]))
        )
        if it.get("malformed") or malformed_target:
            r["status"], r["damaged"] = "unverified", True
            r["uncertain"].append("this ledger entry was hand-edited into a shape intent.py cannot check: "
                                  "re-record it with intent.py add or supersede")
        elif duration_cap(it):
            r["status"] = "unverified"
            r["uncertain"].append("measure the exact applicable media files with delivery.py check")
        elif it["kind"] in MEDIA_KINDS and "media" in tgt and not valid_digest(tgt["media"].get("sha256")):
            r["status"], r["damaged"] = "unverified" if it["kind"] == "exclusion" else "violated", True
            r["uncertain"].append("the requirement's media has no recorded identity (size + SHA-256): re-record it "
                                  "with intent.py supersede --media FILE")
        elif it["kind"] in MEDIA_KINDS and "media" in tgt:
            want = tgt["media"]["sha256"].lower()
            want_name = tgt["media"].get("name")
            rng = tgt.get("range")
            hits = []
            for u in uses:
                if want == u["sha256"] and (rng is None or _overlap(u["range"], rng)):
                    hits.append({**_loc(u), "via": u["how"]})
                if u.get("declared"):
                    r["uncertain"].append(f"{Path(u['path']).name}: the declared SHA-256 does not match the file")
                for s in u["sources"]:
                    if (s.get("sha256") == want and (s.get("verified") or it["kind"] == "exclusion")
                            and (rng is None or "range" not in s or _overlap(s["range"], rng))):
                        hits.append({**_loc(u), "via": f"derived asset {Path(u['path']).name}"})
                if u["sha256"] is None:
                    if want_name and Path(u["path"]).name == want_name and (rng is None or _overlap(u["range"], rng)):
                        hits.append({**_loc(u), "via": "the rejected file's name only: its bytes are not readable here, so "
                                                       "it may be a different file with the same name"})
                    r["uncertain"].append(f"{Path(u['path']).name} is not readable here: its identity is unknown")
                elif any(s.get("sha256") is None or not s.get("verified") for s in u["sources"]):
                    r["uncertain"].append(f"{Path(u['path']).name}: source lineage could not be verified")
                elif u["sha256"] not in lineage and looks_derived(u["path"]):
                    r["uncertain"].append(f"{Path(u['path']).name} looks derived but has no lineage record")
            r["locations"] = hits
            if it["kind"] == "exclusion":
                r["status"] = "violated" if hits else ("unverified" if r["uncertain"] else "satisfied")
            else:
                r["status"] = "satisfied" if hits else "violated"
        elif it["kind"] in ("protagonist", "participant") and "person" in tgt:
            pid = tgt["person"]
            seen = [u for u in uses if pid in u["people"]]
            rec = participants.get(pid, {})
            r["locations"] = [_loc(u) for u in seen]
            if not rec.get("confirmed_by"):
                featured = [u for u in seen if u.get("role") in ("introduction", "hero", "title")]
                r["status"] = "violated" if featured else "unverified"
                r["uncertain"].append(f"{pid} is not confirmed by anyone: never a named introduction or hero shot")
            else:
                r["status"] = "satisfied" if seen else ("violated" if it["strength"] == "hard" else "advisory")
        elif it["kind"] == "sound" and (tgt.get("audio") == "source" or "source" in it["text"].lower()
                                        or "camera" in it["text"].lower()):
            vids = [u for u in uses if u["lane"] in ("video", "clips") and (u.get("kind") in (None, "video", "mov"))]
            accounted = [u for u in vids if u.get("source_audio")]
            heard = [u for u in uses if u.get("heard")]
            unexplained = [u for u in vids if not u.get("source_audio") and not u.get("heard")]
            r["locations"] = [_loc(u) for u in heard]
            r["detail"] = {"video_items": len(vids), "with_source_audio_decision": len(accounted),
                           "source_audio_heard": len(heard)}
            if heard:
                r["status"] = "satisfied"
            elif it["strength"] == "hard":
                r["status"] = "violated"
                r["uncertain"].append(f"no original camera sound is used, and {len(unexplained)} video item(s) carry "
                                      "no source_audio decision (included | ducked | suppressed | replaced | removed)")
            else:
                r["status"] = "advisory"
        elif it["strength"] == "hard":
            r["status"] = "unverified"
            r["requires_creative_review"] = True
            r["uncertain"].append("requires a timecoded observation of this instruction in the exact export")
        else:
            r["status"] = "advisory"
            r["uncertain"].append("judged in creative review against the finished film, not checked mechanically")
        if level == "planned" and r["status"] == "satisfied":
            r["uncertain"].append("planned only: confirm against the editor's readback or the render")
        results.append(r)
    hashes.save()
    return results


def apply_creative_review(root, results, items, record, basis, duration):
    """Use observations for the active instruction, checked plan and exact export."""
    import story_review

    observations = record.get("director_requirements")
    if observations is None or observations == {}:
        return []
    if not isinstance(observations, dict):
        return ["Director requirement observations must be an object."]
    identity = _splice().brief_production_id(root)
    if not identity or record.get("production_id") != identity:
        return ["Director requirement observations belong to a different or unidentified production."]
    if record.get("plan_sha256") and hashlib.sha256(Path(basis).read_bytes()).hexdigest() != record["plan_sha256"]:
        return ["Director requirement observations refer to a different reviewed plan."]
    if not duration or not 0 < duration < float("inf"):
        return ["Director requirement observations need the measured export duration."]
    problems = []
    directives = {item["id"]: item for item in items if item["strength"] == "hard"}
    for result in results:
        item = directives.get(result["id"])
        observation = observations.get(result["id"])
        if item is None or not isinstance(observation, dict):
            continue
        decision = observation.get("status")
        if decision is None:
            continue
        if observation.get("instruction_sha256") != instruction_digest(item):
            problems.append(f"Director requirement {result['id']} changed since the observation.")
            continue
        notes = observation.get("notes")
        method = observation.get("basis")
        raw_times = observation.get("at")
        times = story_review.looked_at(raw_times, duration)
        if (decision not in ("pass", "fail") or method not in ("creative-review", "render-measurement")
                or not isinstance(notes, str) or not notes.strip() or not times or len(times) != len(raw_times)):
            problems.append(f"Director requirement {result['id']} needs a verdict, evidence basis, notes and timecodes inside the export.")
            continue
        if decision == "pass" and not (result.get("requires_creative_review") or result["status"] == "satisfied"):
            continue
        level = "creatively-reviewed" if method == "creative-review" else "render-verified"
        result.update(status="satisfied" if decision == "pass" else "violated", level=level,
                      creative_review={"export_sha256": record["export_sha256"], "reviewer": record["reviewer"],
                                       "basis": method, "notes": notes, "at": times})
        if decision == "pass":
            result["uncertain"] = []
    return problems


def _loc(u):
    return {"item": u.get("item"), "timeline": [round(x, 3) for x in u["timeline"]], "source": Path(u["path"]).name,
            "range": [round(x, 3) for x in u["range"]], **({"variant": u["variant"]} if u.get("variant") else {})}


def cmd_check(a):
    root = Path(a.project).resolve()
    items = load_items(root, film=a.film)
    hashes = Hashes(root)
    participants = _jload(meta_dir(root) / "participants.json", {"participants": {}})["participants"]
    level = "planned"
    try:
        return _check_inputs(a, root, items, hashes, participants, level)
    except ValueError as e:
        raise SystemExit(f"intent check: {e}") from None


def render_receipt_note(production, receipt):
    """Describe the build receipt without treating it as evidence about the picture or sound."""
    record = json.loads(Path(receipt).read_text())
    render = record.get("render") if isinstance(record, dict) else None
    if (production and isinstance(render, dict) and render.get("ok") is True
            and record.get("production_sha256") == hashlib.sha256(Path(production).read_bytes()).hexdigest()):
        check = render.get("conform_check")
        conform = record.get("conform")
        if isinstance(conform, dict) and conform.get("mode") == "off" and not isinstance(check, dict):
            return ("The render receipt matches the production SHA-256, but source conform was turned off "
                    "(--conform off): the pictures and sound at the clip boundaries were not checked against the "
                    "source, so this receipt does not establish them. Review the export for director compliance.")
        if isinstance(check, dict) and not check.get("fully_verified"):
            count = check.get("unverified_count")
            what = f"{count} boundary check(s)" if isinstance(count, int) and count else "boundary checks"
            return (f"The render receipt matches the production SHA-256, but the source-conform readback left {what} "
                    "unverified: it does not establish that the clip boundaries are the planned pictures and sound. "
                    "Review the export for director compliance.")
        return "The successful render receipt matches the production SHA-256. Review the export for director compliance."
    return "The render receipt does not establish a successful render of the checked production."


def _check_inputs(a, root, items, hashes, participants, level):
    if a.plan:
        uses = uses_from_plan(json.loads(Path(a.plan).read_text()), Path(a.plan).resolve().parent, a.media_root)
    elif a.production:
        uses = uses_from_production(json.loads(Path(a.production).read_text()), Path(a.sources or Path(a.production).parent).resolve())
    else:
        raise SystemExit("give --plan or --production")
    if a.readback:
        uses = uses_from_plan(json.loads(Path(a.readback).read_text()), Path(a.readback).resolve().parent, a.media_root)
        level = "readback-verified"
    render_note = render_receipt_note(a.production if not a.plan else None, a.render) if a.render else None
    results = check(root, uses, items, hashes, participants, level)
    if a.review or a.export:
        if not (a.review and a.export):
            raise ValueError("--review and --export must be supplied together")
        import delivery
        import story_review
        review = json.loads(Path(a.review).read_text())
        basis = a.plan or a.production
        problems = story_review.review_check(review, a.export, basis)
        if not problems and review.get("director_requirements"):
            try:
                duration = float(delivery.probe(a.export).get("format", {}).get("duration") or 0)
            except delivery.DeliveryError as exc:
                raise ValueError(f"cannot measure export duration ({exc})") from exc
            problems = apply_creative_review(root, results, items, review, basis, duration)
        if problems:
            raise ValueError("creative review cannot be used (" + ", ".join(problems) + ")")
    hard = [r for r in results if r["strength"] == "hard" and r["status"] == "violated"]
    report = {"schema": "splice87.intent-check/1", "at": now(), "level": level, "requirements": results,
              "hard_violations": [r["id"] for r in hard],
              "hard_unverified": [r["id"] for r in results if r["strength"] == "hard" and r["status"] == "unverified"],
              "ok": not hard}
    if render_note:
        report["render_note"] = render_note
    if a.out:
        Path(a.out).write_text(json.dumps(report, indent=1) + "\n")
    if a.json:
        print(json.dumps(report, indent=1))
    else:
        for r in results:
            where = "; ".join(f"{x['item']} at {x['timeline'][0]}-{x['timeline'][1]} s" + (f" via {x['via']}" if x.get("via") else "")
                              for x in r["locations"][:4]) + (" …" if len(r["locations"]) > 4 else "")
            review = r.get("creative_review")
            if review:
                stamps = ", ".join(str(t) for t in review["at"])
                where = f"{where}. " if where else ""
                where += f"verified against the export at {stamps}: {review['notes']}"
            print(f"{r['status'].upper():<10} {r['id']} {r['strength']:<10} {r['kind']:<11} {r['text']}"
                  + (f"\n           at: {where}" if where else "")
                  + "".join(f"\n           uncertain: {u}" for u in dict.fromkeys(r["uncertain"])))
        if render_note:
            print(render_note)
        print(f"evidence level: {level}; " + (f"HARD VIOLATIONS: {', '.join(report['hard_violations'])}" if hard
                                              else "no hard requirement is violated"))
    return 2 if hard else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, with_text=True):
        p.add_argument("--project", required=True)
        if with_text:
            p.add_argument("--text", required=True)
            p.add_argument("--kind", default="other")
            p.add_argument("--hard", action="store_true", help="a requirement; default is a preference")
            p.add_argument("--media")
            p.add_argument("--range")
            p.add_argument("--person")
            p.add_argument("--scope")
            p.add_argument("--max-duration", type=float, help="hard format runtime cap in seconds")
            p.add_argument("--said-by", default="director")
            p.add_argument("--source", help="where it was said (a review of v03, a message)")
            p.add_argument("--film", action="append", help="holds only for this film (repeatable); default every film here")

    p = sub.add_parser("add")
    common(p)
    p.add_argument("--supersedes")
    p.set_defaults(f=cmd_add)
    p = sub.add_parser("supersede")
    common(p)
    p.add_argument("id")
    p.set_defaults(f=lambda a: cmd_add(a, supersedes=a.id), supersedes=None)
    p = sub.add_parser("withdraw")
    p.add_argument("--project", required=True)
    p.add_argument("id")
    p.add_argument("--reason", required=True)
    p.add_argument("--said-by", default="director")
    p.set_defaults(f=cmd_withdraw)
    p = sub.add_parser("redirect", help="one film's direction changed: retire its older creative instructions")
    p.add_argument("--project", required=True)
    p.add_argument("--film", required=True)
    p.add_argument("--basis", required=True, help="the director's words")
    p.add_argument("--keep", nargs="*", default=[])
    p.add_argument("--drop", nargs="*", default=[])
    p.add_argument("--said-by", default="director")
    p.add_argument("--apply", action="store_true")
    p.set_defaults(f=cmd_redirect)
    p = sub.add_parser("carried", help="sources of an earlier plan that a rebuild leaves out")
    p.add_argument("--before", required=True)
    p.add_argument("--after", required=True)
    p.add_argument("--media-root")
    p.set_defaults(f=cmd_carried)
    p = sub.add_parser("list")
    p.add_argument("--project", required=True)
    p.add_argument("--all", action="store_true")
    p.add_argument("--film")
    p.add_argument("--json", action="store_true")
    p.set_defaults(f=cmd_list)
    p = sub.add_parser("participant")
    p.add_argument("--project", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--label")
    p.add_argument("--confirmed-by")
    p.add_argument("--reference")
    p.set_defaults(f=cmd_participant)
    p = sub.add_parser("lineage")
    p.add_argument("--project", required=True)
    p.add_argument("--derived", required=True)
    p.add_argument("--source", required=True)
    p.add_argument("--range")
    p.add_argument("--tool", help="what made the derived file (for example a working-copy conversion)")
    p.add_argument("--parameters", help="JSON: how it was made")
    p.set_defaults(f=cmd_lineage)
    p = sub.add_parser("check")
    p.add_argument("--film")
    p.add_argument("--project", required=True)
    p.add_argument("--plan")
    p.add_argument("--production")
    p.add_argument("--sources", help="media root of --production (default: its folder)")
    p.add_argument("--media-root", help="where relative plan sources live (default: the plan's folder)")
    p.add_argument("--readback", help="the editor's saved timeline in plan form (video[], audio[])")
    p.add_argument("--render", help="the build's <name>.result.json")
    p.add_argument("--review", help="independent, exact-export story_review.py record")
    p.add_argument("--export", help="export which the independent review examined")
    p.add_argument("--json", action="store_true")
    p.add_argument("--out")
    p.set_defaults(f=cmd_check)
    a = ap.parse_args(argv)
    return a.f(a)


if __name__ == "__main__":
    sys.exit(main())
