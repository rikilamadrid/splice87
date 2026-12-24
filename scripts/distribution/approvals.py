"""Release approvals. A passing check never grants permission; only a named person's recorded decision does.

Each decision is bound to the exact bytes or text that was reviewed, so any later change reopens it. Technical QC and the
SPLICE87 `final` review gate are measured from their own records and cannot be approved by hand.
"""
from __future__ import annotations

import json
import subprocess as sp
import sys
from pathlib import Path

from . import content, control, core
from .core import Stop

GATES = {"creative": "Creative approval", "audio": "Headphone listening", "facts": "Fact and source sign-off",
         "metadata": "Caption and metadata approval"}
QC = {"Short": "reel", "Reel": "reel", "Story": "reel", "Video": "youtube"}
VERIFY = Path(__file__).resolve().parents[1] / "verify_export.py"


def file_sha(book, path):
    st = path.stat()
    stamp, known = [st.st_size, st.st_mtime_ns], book.state("sha:" + str(path))
    if known and known["stamp"] == stamp:
        return known["sha256"]
    value = core.sha(path)
    book.state("sha:" + str(path), {"stamp": stamp, "sha256": value})
    return value


def media(brand, book, item):
    """{role: (path, sha256)} and what is wrong with the files."""
    found, problems = {}, []
    for role, ref in content.roles(item):
        try:
            path = brand.media(ref)
        except Stop as exc:
            problems.append(str(exc))
            continue
        if not path.is_file():
            problems.append(f"The {role} file is missing or its drive is not connected: {path.name}")
            continue
        found[role] = (path, file_sha(book, path))
        if found[role][1] != item.get("hashes", {}).get(role):
            problems.append(f"The {role} file changed since it was imported: import the collection again")
    if not found and not problems:
        problems.append("There is no media")
    return found, problems


def technical(brand, book, path, digest, platform, run=False):
    """verify_export.py, once per file, platform and declaration. A frame rate or intended blacks count only when the
    final review gate passed with them on exactly these bytes."""
    declared = declarations(brand, path, digest)
    key = f"qc:{digest}:{platform}" + (":" + core.digest(declared)[:12] if declared else "")
    known = book.state(key)
    if known or not run:
        return known or {"verdict": "NOT RUN", "fails": []}
    import resource_broker
    out = brand.output / "qc" / digest[:12] / platform         # one folder each: never another platform's verdict
    out.mkdir(parents=True, exist_ok=True)
    report = out / (path.stem + ".qa.json")
    report.unlink(missing_ok=True)
    with resource_broker.reservation(f"distribution-qc-{digest[:16]}-{platform}", "light"):
        proc = sp.run(["nice", "-n", "10", sys.executable, str(VERIFY), str(path), str(out), "--platform", platform, *declared],
                      capture_output=True, text=True, timeout=3600)
    if not report.is_file():
        return {"verdict": "ERROR", "fails": ["verify_export.py did not finish: " + core.clean(proc.stderr[-160:])]}
    doc = json.loads(report.read_text())
    if (proc.returncode == 0) != doc["verdict"].startswith("PASS"):
        return {"verdict": "ERROR", "fails": ["verify_export.py's exit status and verdict disagree"]}
    result = {"verdict": doc["verdict"], "fails": [f"{r['check']}: {r['detail']}" for r in doc["results"] if r["level"] == "FAIL"]}
    book.state(key, result)
    return result


def declarations(brand, path, digest):
    """verify_export.py options the passing final gate recorded for these bytes."""
    doc = gate_record(brand, path, digest)
    if not doc or doc["verdict"] != "PASS" or doc["_kind"] != "final":
        return []
    d = doc.get("declared") or {}
    return (["--fps", f"{d['fps']:g}"] if d.get("fps") else []) + [x for r in d.get("black_ok") or [] for x in ("--black-ok", r)]


def review_gate(brand, path, digest):
    """The verdict SPLICE87's review gate recorded for exactly these bytes."""
    doc = gate_record(brand, path, digest)
    return f"{doc['_kind']} {doc['verdict']}" if doc else "none"


def gate_record(brand, path, digest):
    """The review gate's record for exactly these bytes, found by walking up to the production."""
    roots = [Path(r).resolve() for r in (*brand.config["content"]["roots"], brand.output)]
    for parent in path.resolve().parents:
        folder = parent / ".film-editor" / "review-gate"
        for kind in ("final", "cut", "proof"):
            record = folder / f"{digest[:12]}.{kind}.json"
            if record.is_file():
                doc = json.loads(record.read_text())
                if doc.get("sha256") == digest:
                    return {**doc, "_kind": kind}
        if parent in roots:
            break
    return None


def required(brand, item):
    rules, out = brand.config["approvals"], ["creative"]
    if rules["audio"]["required"] and item["media"].get("video"):
        out.append("audio")
    if rules["facts"]["required"] and item["facts"]["status"] != "not-applicable":
        out.append("facts")
    return out + ["metadata"]


def bound(gate, p, item, found):
    """What a decision is tied to."""
    if gate == "metadata":
        return core.digest({k: p[k] for k in ("network", "format", "title", "text", "flags", "tags", "alt", "playlist", "manual")}
                           | {"captions": found.get("captions", ("", ""))[1], "music": item["music"], "facts": item["facts"]["status"]})
    if gate == "facts":
        return core.digest(item["facts"])
    if gate == "audio":
        return found["video"][1]
    return core.digest([found[r][1] for r in ("video", "cover", *sorted(x for x in found if x.startswith("image"))) if r in found])


def decide(brand, book, gate, target, by, words):
    """Record a person's decision. Refused while the thing being approved has a known problem."""
    if gate not in GATES:
        raise Stop("Gate must be one of " + ", ".join(GATES))
    control.named(by, words)
    p = content.piece(brand, target) if gate == "metadata" else None
    item = p["item"] if p else content.item(brand, target)
    found, problems = media(brand, book, item)
    if gate == "metadata":
        problems += content.lint(brand, p)
    if gate == "facts" and item["facts"]["status"] != "sourced":
        problems += ["Open question: " + x for x in item["facts"]["open"] or ["the facts are not marked as sourced"]]
    if gate == "audio" and "video" not in found:
        problems.append("There is nothing to listen to")
    if problems:
        raise Stop(f"{target} cannot be approved yet. {problems[0]}")
    book.verify()
    book.event(target, "Gate", {"gate": gate, "ok": True, "by": by.strip(), "words": words.strip(), "bound": bound(gate, p, item, found)})


def withdraw(book, gate, target, by):
    book.event(target, "Gate", {"gate": gate, "ok": False, "by": by, "words": "", "bound": ""})


def bounds(brand, book, p):
    """The decisions a piece is sent under."""
    latest = decisions(book)
    return {g: latest[(g, p["id"] if g == "metadata" else p["item"]["id"])]["bound"] for g in required(brand, p["item"])}


def superseded(brand, book, p):
    """Why an uploaded piece no longer has its approvals: taken back, or given since to a different cut or text."""
    latest, sent = decisions(book), book.state("bounds:" + p["id"]) or {}
    for gate in required(brand, p["item"]):
        e = latest.get((gate, p["id"] if gate == "metadata" else p["item"]["id"]))
        if not e or not e["ok"]:
            return GATES[gate] + " was withdrawn"
        if e["bound"] != sent.get(gate):
            return f"{GATES[gate]} now belongs to a newer version than the one uploaded"
    return None


def decisions(book):
    return {(e["gate"], e["item"]): e for e in book.events("Gate")}


def inspect(brand, book, p, *, latest=None, run_qc=False):
    """problems need fixing, waiting needs a decision. Both empty means the piece may go out once launched and due."""
    item, latest = p["item"], decisions(book) if latest is None else latest
    found, problems = media(brand, book, item)
    waiting, words = [], {}
    if p["format"] in QC and "video" in found:
        path, digest = found["video"]
        qa = technical(brand, book, path, digest, QC[p["format"]], run=run_qc)
        if qa["verdict"] == "NOT RUN":
            waiting.append("Technical QC has not run on this file")
        elif not qa["verdict"].startswith("PASS"):
            problems.append("Technical QC failed: " + "; ".join(qa["fails"][:2]))
        gate = review_gate(brand, path, digest)
        if gate != "final PASS":
            waiting.append(f"SPLICE87's final review gate has not passed this file (now: {gate})")
    elif p["format"] in ("Reel", "Short", "Video"):
        problems.append("There is no video file")
    if item["facts"]["status"] == "open" and brand.config["approvals"]["facts"]["required"]:
        problems += ["Open question: " + x for x in item["facts"]["open"] or ["sources are not recorded"]]
    problems += content.lint(brand, p)
    for gate in required(brand, item):
        e = latest.get((gate, p["id"] if gate == "metadata" else item["id"]))
        ok = bool(e and e["ok"])
        stale = ok and ((gate == "audio" and "video" not in found) or e["bound"] != bound(gate, p, item, found))
        if ok and not stale:
            words[gate] = f"{e['by']}: {e['words']}"
        else:
            waiting.append(GATES[gate] + (" again: it changed since it was approved" if stale else ""))
    seal = core.digest({"files": {r: h for r, (_, h) in found.items()}, "metadata": bound("metadata", p, item, found), "facts": item["facts"]})
    return {"problems": problems, "waiting": waiting, "words": words, "media": found, "seal": seal}
