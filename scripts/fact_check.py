#!/usr/bin/env python3
"""Factual integrity: what the film says must agree with what the media can show.

A caption, a map, a date card or a chapter title is a claim. This checks the claims a plan makes against the
EVIDENCE the source files carry (capture time, GPS, provenance) and against what the people involved confirmed. It
never guesses: a claim without evidence is reported as unsupported, not as wrong, and a place given only by name is
reported as unresolved, not matched.

    python3 scripts/fact_check.py scan FILE... [--catalog CATALOG | --project ROOT] [--out INVENTORY.json]
                                                     capture time and GPS (see "Evidence" below)
    python3 scripts/fact_check.py check --plan PLAN.json --inventory INVENTORY.json [--json]

PLAN items may carry (all optional):
  claims       [{kind: "date"|"place"|"person"|"count"|"text", value, lat, lon, radius_km, of: SRC, id}]
               what the item asserts; `of` names the source file the claim is about (default: the item's own src)
  place {lat, lon, name, radius_km}, `shot_on` (the date the item is presented as), `illustrative: true`
               (the item is generic cover for the idea, not the event), `provenance` ("captured" by default,
               otherwise "stock", "generated", "archive", "reenactment")
  people       names shown, `disclosed: true` when a provenance other than captured is labelled on screen
PLAN may carry `chronological: true`; an item that deliberately jumps back is marked `flashback`.
INVENTORY sources: {src, captured_at (ISO), lat, lon, people_confirmed: [names], provenance}.

Evidence. For a still, `scan` reads the media catalogue's record of that file (media_catalog.py; --project uses
<ROOT>/.film-editor/catalog/catalog.sqlite): the photo library's capture time and location for a Photos asset, the
still's own EXIF (meta.exif) for a catalogued folder. A file the catalogue lacks falls back to its own EXIF (JPEG),
then to ffprobe container tags; a video always uses ffprobe. A working copy (working_copy.py) is read through its
original, whose EXIF it does not carry. Each source names its `evidence` basis; a missing field stays missing.

Every finding has a class: contradiction, unresolved, illustrative or exception (a per-item `fact_exceptions`
entry {code, reason, approved_by, at} waives one finding, and is listed as an exception, never as a pass). `--stage
definitive` also fails unresolved evidence.

Findings (severity fail|warn): claim-unsupported, date-contradicted, place-contradicted, place-unresolved,
person-unconfirmed, provenance-undisclosed, context-mismatch (media presented as the event but captured elsewhere or
at another time), chronology-broken. Exit 0 (warnings allowed) or 2.
"""
import argparse
import datetime
import json
import math
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

DEFAULT_RADIUS_KM = 25.0
DATE_TOLERANCE_DAYS = 1                 # capture times near midnight and time zones: one day either side
CAPTURED = ("captured", None)


def f(code, severity, message, **extra):
    return dict(code=code, severity=severity, message=message, **extra)


def parse_when(value):
    """A date or ISO timestamp -> datetime.date, or None."""
    if isinstance(value, datetime.date):
        return value if not isinstance(value, datetime.datetime) else value.date()
    try:
        return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return datetime.date.fromisoformat(str(value)[:10])
        except ValueError:
            return None


def km(a, b):
    """Great-circle distance in km between (lat, lon) pairs."""
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def coords(d):
    try:
        lat, lon = float(d["lat"]), float(d["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


# ---- evidence from files ----
def iso6709(text):
    """'+38.7223-009.1393/' -> (lat, lon)."""
    m = re.match(r"^([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)", (text or "").strip())
    return (float(m.group(1)), float(m.group(2))) if m else None


def scan_file(path):
    """{src, captured_at, lat, lon} from ffprobe container tags; missing fields stay missing (never guessed)."""
    out = {"src": Path(path).name, "path": str(path)}
    if not shutil.which("ffprobe"):
        out["unscanned"] = "ffprobe is not installed"
        return out
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "json", str(path)],
                           capture_output=True, text=True, timeout=30)
        tags = {k.lower(): v for k, v in (json.loads(r.stdout or "{}").get("format", {}).get("tags") or {}).items()}
    except (OSError, subprocess.SubprocessError, ValueError):
        out["unscanned"] = "ffprobe could not read the file"
        return out
    if tags.get("creation_time"):
        out["captured_at"] = tags["creation_time"]
    loc = iso6709(tags.get("location") or tags.get("com.apple.quicktime.location.iso6709"))
    if loc:
        out["lat"], out["lon"] = loc
    return out


STILL_EXT = {".jpg", ".jpeg", ".jpe", ".png", ".heic", ".heif", ".tif", ".tiff", ".webp", ".dng"}


def open_catalog(path):
    """A read-only connection to a media catalogue, or None when there is none."""
    import sqlite3
    if not path or not Path(path).is_file():
        return None
    con = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    have = {r[1] for r in con.execute("PRAGMA table_info(assets)")}
    if {"local_path", "source_path", "local_sha", "lat", "lon", "created"} <= have:
        return con
    con.close()
    return None


def catalog_evidence(con, path):
    """{captured_at, lat, lon, evidence} for a still from its catalogue record, or None when the catalogue has no record
    of it (by path, then by content hash) or the record holds no EXIF-derived evidence."""
    import hashlib
    rp = str(Path(path).resolve())
    meta_col = "meta" if "meta" in {r[1] for r in con.execute("PRAGMA table_info(assets)")} else "NULL"
    cols = f"id, source, kind, created, lat, lon, {meta_col}"
    row = con.execute(f"SELECT {cols} FROM assets WHERE local_path IN (?, ?) OR source_path IN (?, ?) LIMIT 1",
                      (rp, str(path), rp, str(path))).fetchone()
    if row is None:
        try:
            with open(path, "rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
        except OSError:
            return None
        row = con.execute(f"SELECT {cols} FROM assets WHERE local_sha=? LIMIT 1", (digest,)).fetchone()
    if row is None:
        return None
    aid, source, kind, created, lat, lon, meta = row
    if kind != "photo":
        return None
    try:
        meta = json.loads(meta) if meta else {}
    except ValueError:
        meta = {}
    out = {}
    if source == "photos":                         # Photos' own capture time and location for the asset
        basis = "photos library"
        if created:
            out["captured_at"] = created
        if lat is not None and lon is not None:
            out["lat"], out["lon"] = lat, lon
    else:                                          # a folder source: only the still's own EXIF, never its file time
        exif = meta.get("exif") if isinstance(meta, dict) else None
        if not isinstance(exif, dict):
            return None
        basis = "exif"
        if exif.get("captured_at"):
            out["captured_at"] = exif["captured_at"]
        if exif.get("lat") is not None and exif.get("lon") is not None:
            out["lat"], out["lon"] = exif["lat"], exif["lon"]
    out["evidence"] = {"basis": basis, "from": "media_catalog", "asset": aid}
    return out


def file_exif_evidence(path):
    """A still's own EXIF capture time and GPS (JPEG), or None when it carries none."""
    import media_catalog
    got = media_catalog.still_exif(path)
    if not got or not (got.get("captured_at") or "lat" in got):
        return None
    out = {k: got[k] for k in ("captured_at", "lat", "lon") if k in got}
    out["evidence"] = {"basis": "exif", "from": "file"}
    return out


def scan_source(path, catalog=None, project=None):
    """Evidence for one file: the catalogue record of a still, its own EXIF, then ffprobe container tags."""
    out = {"src": Path(path).name, "path": str(path)}
    read = path
    if project:
        import working_copy
        original = working_copy.original_of(project, path)
        if original:
            read, out["read_from_original"] = original, original
    if Path(read).suffix.lower() in STILL_EXT or Path(path).suffix.lower() in STILL_EXT:
        got = catalog_evidence(catalog, read) if catalog is not None else None
        got = got or file_exif_evidence(read)
        if got:
            return {**out, **got}
    got = scan_file(read)
    got.update(src=out["src"], path=out["path"])
    if "unscanned" not in got:
        got["evidence"] = {"basis": "container tags", "from": "ffprobe"}
    return {**out, **got}


# ---- checks ----
CLASSES = {"date-contradicted": "contradiction", "place-contradicted": "contradiction",
           "context-mismatch": "contradiction", "chronology-broken": "contradiction",
           "provenance-undisclosed": "contradiction", "claim-unsupported": "unresolved",
           "place-unresolved": "unresolved", "person-unconfirmed": "unresolved"}


def valid_exception(e):
    return isinstance(e, dict) and all(isinstance(e.get(k), str) and e[k].strip() for k in ("code", "reason", "approved_by", "at")) \
        and parse_when(e["at"]) is not None


def classify(plan, found, stage):
    """Every finding gets a class: contradiction (the film says something the evidence denies), unresolved (the
    evidence is missing or unconfirmed), illustrative (declared generic cover, listed not failed) or exception
    (waived by a named approver, listed not passed). In a definitive delivery unresolved evidence fails too."""
    by_item = {i.get("id"): i for i in plan.get("video", []) if isinstance(i, dict)}
    out = []
    for x in found:
        x["class"] = CLASSES.get(x["code"], "contradiction")
        item = by_item.get(x.get("item"))
        waivers = [e for e in (item or {}).get("fact_exceptions") or [] if isinstance(e, dict) and e.get("code") == x["code"]]
        if waivers:
            if any(valid_exception(e) for e in waivers):
                good = next(e for e in waivers if valid_exception(e))
                x.update({"class": "exception", "severity": "info", "waived": x["code"],
                          "approved_by": good["approved_by"], "reason": good["reason"], "at": good["at"]})
            else:
                out.append(f("exception-incomplete", "fail", f"{x.get('item')}: the exception for {x['code']} needs code, "
                             "reason, approved_by and a date (at)", item=x.get("item"), **{"class": "contradiction"}))
        elif stage == "definitive" and x["class"] == "unresolved" and x["severity"] == "warn":
            x["severity"] = "fail"
            x["message"] += " [definitive delivery: unresolved evidence must be resolved or excepted]"
        out.append(x)
    for it in by_item.values():
        if it.get("illustrative") and (it.get("place") or it.get("shot_on")):
            out.append(f("illustrative-material", "info", f"{it.get('src')} [{it.get('id')}] is declared illustrative: "
                         "generic cover, not evidence of the event", item=it.get("id"), **{"class": "illustrative"}))
    return out


def check(plan, inventory, stage="assembly"):
    found = _check(plan, inventory)
    found["findings"] = classify(plan, found["findings"], stage)
    found["ok"] = not any(x["severity"] == "fail" for x in found["findings"])
    found["stage"] = stage
    found["exceptions"] = [x for x in found["findings"] if x["class"] == "exception"]
    return found


def applies(plan):
    """Does this plan make claims or presentations that facts can be checked against?"""
    return bool(plan.get("chronological") or any(
        isinstance(i, dict) and (i.get("claims") or i.get("place") or i.get("shot_on") or i.get("provenance"))
        for i in plan.get("video", [])))


def _check(plan, inventory):
    out = []
    src = {s["src"]: s for s in (inventory or {}).get("sources", []) if isinstance(s, dict) and s.get("src")}
    items = [i for i in plan.get("video", []) if isinstance(i, dict)]

    def evidence_for(item, claim=None):
        return src.get((claim or {}).get("of") or item.get("src"))

    for it in items:
        label = f"{it.get('src')} {it.get('t0', 0)}–{it.get('t1', 0)}s" + (f" [{it['id']}]" if it.get("id") is not None else "")
        ev = src.get(it.get("src"))
        prov = it.get("provenance")
        have_prov = (ev or {}).get("provenance")
        if (prov not in CAPTURED or have_prov not in CAPTURED) and not it.get("disclosed"):
            out.append(f("provenance-undisclosed", "fail", f"{label}: {prov or have_prov} material is shown without a "
                         "disclosure on screen (`disclosed`)", item=it.get("id")))
        # media presented as an event: its own capture must agree with the place and day it is shown for
        presented_place = coords(it.get("place") or {}) if isinstance(it.get("place"), dict) else None
        if ev and not it.get("illustrative"):
            if presented_place and coords(ev):
                limit = float((it.get("place") or {}).get("radius_km") or DEFAULT_RADIUS_KM)
                d = km(presented_place, coords(ev))
                if d > limit:
                    out.append(f("context-mismatch", "fail", f"{label}: shown as {(it['place'].get('name') or 'that place')} "
                                 f"but captured {d:.0f} km away (limit {limit:.0f} km); mark it `illustrative` or move it",
                                 item=it.get("id")))
            elif presented_place and not coords(ev):
                out.append(f("claim-unsupported", "warn", f"{label}: placed at a location but the file carries no GPS",
                             item=it.get("id")))
            if it.get("shot_on") and ev.get("captured_at"):
                a, b = parse_when(it["shot_on"]), parse_when(ev["captured_at"])
                if a and b and abs((a - b).days) > DATE_TOLERANCE_DAYS:
                    out.append(f("context-mismatch", "fail", f"{label}: shown as {a} but captured {b}", item=it.get("id")))
        for c in it.get("claims") or []:
            kind, value = c.get("kind"), c.get("value")
            e = evidence_for(it, c)
            if kind == "date":
                want, got = parse_when(value), parse_when((e or {}).get("captured_at"))
                if want is None:
                    out.append(f("claim-unsupported", "fail", f"{label}: the date {value!r} is not a date", item=it.get("id")))
                elif got is None:
                    out.append(f("claim-unsupported", "warn", f"{label}: the date {value} has no capture time to back it"))
                elif abs((want - got).days) > DATE_TOLERANCE_DAYS:
                    out.append(f("date-contradicted", "fail", f"{label}: says {want}, the file was captured {got}", item=it.get("id")))
            elif kind == "place":
                want = coords(c)
                if want is None:
                    out.append(f("place-unresolved", "warn", f"{label}: the place {value!r} has no coordinates in the claim; "
                                 "it cannot be compared with the file's GPS", item=it.get("id")))
                elif not e or not coords(e):
                    out.append(f("claim-unsupported", "warn", f"{label}: the place {value!r} has no GPS evidence"))
                else:
                    limit = float(c.get("radius_km") or DEFAULT_RADIUS_KM)
                    d = km(want, coords(e))
                    if d > limit:
                        out.append(f("place-contradicted", "fail", f"{label}: says {value}, the file was captured {d:.0f} km "
                                     f"from it (limit {limit:.0f} km)", item=it.get("id")))
            elif kind == "person":
                if value not in ((e or {}).get("people_confirmed") or []):
                    out.append(f("person-unconfirmed", "fail", f"{label}: names {value!r}, but no one confirmed this person "
                                 "in that source", item=it.get("id")))
            elif kind in ("count", "text"):
                if not c.get("evidence"):
                    out.append(f("claim-unsupported", "fail", f"{label}: the {kind} claim {value!r} cites no evidence "
                                 "(`evidence`: where it comes from)", item=it.get("id")))
        for name in it.get("people") or []:
            if ev is not None and name not in (ev.get("people_confirmed") or []) and it.get("captioned"):
                out.append(f("person-unconfirmed", "fail", f"{label}: captions {name!r}, unconfirmed in the source"))

    # chronology: a film that presents itself as chronological must not run backwards in capture time
    if plan.get("chronological"):
        seen = [(i, parse_when((src.get(i.get("src")) or {}).get("captured_at"))) for i in
                sorted(items, key=lambda x: float(x.get("t0", 0))) if not i.get("flashback")]
        last = None
        for it, when in seen:
            if when is None:
                continue
            if last and when < last[1] - datetime.timedelta(days=DATE_TOLERANCE_DAYS):
                out.append(f("chronology-broken", "fail", f"{it.get('src')} at {it.get('t0')}s was captured {when}, before "
                             f"{last[0].get('src')} ({last[1]}) which comes earlier; mark a deliberate flashback `flashback`",
                             item=it.get("id")))
            last = (it, when) if not last or when >= last[1] else last
    return dict(ok=not any(x["severity"] == "fail" for x in out), findings=out, evidence_sources=len(src))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan")
    s.add_argument("files", nargs="+")
    s.add_argument("--out")
    s.add_argument("--catalog", help="media catalogue (media_catalog.py) to read stills' capture time and GPS from")
    s.add_argument("--project", help="production root: its catalogue and working copies")
    c = sub.add_parser("check")
    c.add_argument("--plan", required=True)
    c.add_argument("--inventory", required=True)
    c.add_argument("--json", action="store_true")
    c.add_argument("--stage", choices=("assembly", "definitive"), default="assembly")
    a = ap.parse_args(argv)
    if a.cmd == "scan":
        if a.catalog and not Path(a.catalog).is_file():
            print(f"fact_check: no catalogue at {a.catalog}", file=sys.stderr)
            return 2
        con = open_catalog(a.catalog or (Path(a.project) / ".film-editor" / "catalog" / "catalog.sqlite"
                                         if a.project else None))
        try:
            inv = {"sources": [scan_source(p, con, a.project) for p in a.files]}
        finally:
            if con is not None:
                con.close()
        text = json.dumps(inv, indent=1)
        Path(a.out).write_text(text) if a.out else print(text)
        return 0
    rep = check(json.loads(Path(a.plan).read_text()), json.loads(Path(a.inventory).read_text()), a.stage)
    if a.json:
        print(json.dumps(rep, indent=1))
    else:
        for x in rep["findings"]:
            print(f"{x['severity'].upper():4} [{x['class']}] {x['code']}: {x['message']}")
        print("factual integrity: " + ("passed" if rep["ok"] else "FAILED"))
    return 0 if rep["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
