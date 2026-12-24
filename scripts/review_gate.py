#!/usr/bin/env python3
"""Review gate: nothing reaches the director's review until it was measured, LISTENED to and checked against the
studio's lessons, and no full cut is built before a short proof was approved. Standard library + ffmpeg.

Why (2026-12-20 studio retrospective, 18 productions): the measuring tools and the creative rules already existed, yet
the median approved film took 8–10 full rounds. Rules lived in eight prose files nobody re-read at delivery, the proof
gate was waived in one sentence, measurements were presented as listening ("success was measured, not heard"), and the
director was the first real reviewer. This gate orchestrates the existing checks (verify_export.py, audio_qa.py, picture_qa.py); it
re-implements none of them. It adds three things they could not enforce on their own:

  1. PROOF BEFORE PRODUCTION. A cut or final is refused until an approved proof covers the hook, the story
     (one human scene and the last image), the music and the visual identity, and the scope (title, editions, length) is written down. The director may waive the proof, but a
     waiver still names a short proof file: the cheap alternative is always on the table.
  2. MEASURED IS NOT HEARD. Every high-severity audio flag needs a listening note citing its time, and every lesson
     that a meter cannot judge needs an attestation with timestamps, bound to the exact export (SHA-256). Change one
     frame and the attestations are gone.
  3. LESSONS THAT COMPOUND. Corrections go into one machine-readable register (FILM_EDITOR_HOME/lessons.json), not
     into prose. A correction that matches an existing lesson is recorded as a RECURRENCE, so "documented but not
     working" becomes a number. A production's taste note stays scoped to that production until a second film earns
     it a studio-wide place (`lessons promote` refuses before that): success must not become a template.

    review_gate.py check --project ROOT --export FILE --kind proof|cut|final [--platform youtube|reel|none]
                         [--fps 25] [--black-ok START-END ...]   (declared, recorded; every black still needs a look)
                         [--proof-max 90] [--skip-measure REASON] [--json]
    review_gate.py attest --project ROOT --export FILE (--lesson ID | --flag SECONDS) --evidence "..." [--by NAME]
    review_gate.py approve-proof --project ROOT --export FILE --by NAME --basis "their words"
                         --covers hook,story,music,identity --scope "title; editions; target lengths"
    review_gate.py waive-proof --project ROOT --by NAME --reason "..." --proof FILE --scope "..."
    review_gate.py exempt --project ROOT --lesson ID --by NAME --reason "..."    (the director lifts one lesson here)
    review_gate.py status --project ROOT [--json]
    review_gate.py lessons init|list|add|recur|promote|retire|stats [...]

Exit codes: 0 pass, 2 refused (the report says exactly what is missing), 1 usage or tool error.
Records: <root>/.film-editor/review-gate/ (attestations.jsonl, proofs.json, <sha12>.<kind>.json + .md) and a
studio event log FILM_EDITOR_HOME/review-gate-events.jsonl that `lessons stats` turns into the studio's learning
curve. Nothing here deletes or moves media.
"""
import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
sys.path.insert(0, str(HERE))
from splice_home import data_home  # noqa: E402

SCHEMA = 1
KINDS = ("proof", "cut", "final")
COVERS = ("hook", "story", "music", "identity")      # story: one human scene and the last image, so the premise is judged
SINCE_STORY = 2                 # proofs approved before `story` was asked for (no "asked") keep covering what they did
CHECKS = ("attest", "verify_export", "audio_qa", "picture_qa")
SEVERITIES = ("hard", "advisory")
GATE_DIR = ".film-editor/review-gate"
TIMESTAMP = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?\b|\b\d+(?:\.\d+)?\s?s\b")
MIN_EVIDENCE = 25
FLAG_TOLERANCE_S = 2.0
LOOK_TOLERANCE_S = 0.5
SEED = SKILL / "assets" / "templates" / "lessons.example.json"


class Refused(Exception):
    pass


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def write_atomic(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def append_jsonl(path, rec):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def read_jsonl(path):
    try:
        return [json.loads(l) for l in Path(path).read_text().splitlines() if l.strip()]
    except OSError:
        return []


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def duration(path):
    try:
        p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True, timeout=60)
        return float(p.stdout.strip())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def fmt_t(seconds):
    m, s = divmod(float(seconds), 60)
    return f"{int(m)}:{s:04.1f}"


# ---------------------------------------------------------------- the lesson register (studio level)

def register_path():
    return data_home() / "lessons.json"


@contextlib.contextmanager
def locked_register():
    path = register_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path) + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        reg = load_register()
        yield reg
        validate_register(reg)
        write_atomic(path, json.dumps(reg, indent=1, ensure_ascii=False) + "\n")


def load_register():
    """The studio register; before `lessons init` the shipped seed floors apply (read, never written here), so a
    fresh install is gated by the same studio lessons instead of an empty register that always passes."""
    path = register_path()
    if not path.is_file():
        try:
            return validate_register(json.loads(SEED.read_text()))
        except (OSError, ValueError) as e:
            raise SystemExit(f"no lesson register at {path} and the shipped seed {SEED} cannot be read: {e}")
    try:
        reg = json.loads(path.read_text())
    except ValueError as e:
        raise SystemExit(f"{path} is not valid JSON: {e}")
    validate_register(reg)
    return reg


def validate_register(reg):
    ids = set()
    for l in reg.get("lessons", []):
        for k in ("id", "title", "rule", "category", "severity", "scope", "check", "applies_to"):
            if k not in l:
                raise SystemExit(f"lesson {l.get('id', '?')} lacks {k!r}")
        if l["id"] in ids:
            raise SystemExit(f"duplicate lesson id {l['id']}")
        ids.add(l["id"])
        if l["severity"] not in SEVERITIES or l["check"] not in CHECKS:
            raise SystemExit(f"lesson {l['id']}: severity must be {SEVERITIES}, check one of {CHECKS}")
        if not set(l["applies_to"]) <= set(KINDS):
            raise SystemExit(f"lesson {l['id']}: applies_to must be within {KINDS}")
        if l["scope"] != "studio" and not l.get("productions"):
            raise SystemExit(f"lesson {l['id']}: a production-scoped lesson names its productions")
    return reg


def productions_with_evidence(lesson):
    return {e.get("production") for e in lesson.get("origin", []) + lesson.get("recurrences", []) if e.get("production")}


def applicable(reg, production, kind):
    out = []
    for l in reg.get("lessons", []):
        if l.get("status", "active") != "active" or kind not in l["applies_to"]:
            continue
        if l["scope"] == "studio" or production in l.get("productions", []):
            out.append(l)
    return out


def next_id(reg):
    n = [int(m.group(1)) for l in reg["lessons"] if (m := re.fullmatch(r"L(\d+)", l["id"]))]
    return f"L{(max(n) if n else 0) + 1:02d}"


def find_lesson(reg, lid):
    for l in reg["lessons"]:
        if l["id"] == lid:
            return l
    raise SystemExit(f"no lesson {lid} (review_gate.py lessons list)")


# ---------------------------------------------------------------- production records

def production_name(root):
    try:
        return json.loads((Path(root) / "editing" / "brief.json").read_text()).get("production") or Path(root).name
    except (OSError, ValueError):
        return Path(root).name


def gate_dir(root):
    return Path(root) / GATE_DIR


def proofs(root):
    try:
        return json.loads((gate_dir(root) / "proofs.json").read_text())
    except (OSError, ValueError):
        return {"approvals": [], "waivers": []}


def save_proofs(root, doc):
    write_atomic(gate_dir(root) / "proofs.json", json.dumps(doc, indent=1, ensure_ascii=False) + "\n")


def exemptions(root):
    return {e["lesson"]: e for e in read_jsonl(gate_dir(root) / "exemptions.jsonl") if e.get("active", True)}


def attestations(root, digest):
    return [a for a in read_jsonl(gate_dir(root) / "attestations.jsonl") if a.get("sha256") == digest]


def gate_record_path(root, digest, kind):
    return gate_dir(root) / f"{digest[:12]}.{kind}.json"


def check_evidence(text):
    text = (text or "").strip()
    if len(text) < MIN_EVIDENCE:
        raise Refused(f"evidence is too thin ({len(text)} characters): say what you heard or saw, and where")
    if not TIMESTAMP.search(text):
        raise Refused("evidence must cite at least one time in the export (e.g. 0:41 or 41.5 s): "
                      "'checked' is not evidence")
    return text


# ---------------------------------------------------------------- measurements (existing tools)

def run_tool(args, timeout):
    try:
        p = subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, f"timed out after {timeout} s"
    return p.returncode, (p.stdout + p.stderr)[-2000:]


def measure(export, out, platform, timeout=3600, fps=None, black_ok=()):
    """verify_export.py (technical FAILs), audio_qa.py (high-severity candidates for a human ear) and picture_qa.py
    (high-severity candidates for an eye)."""
    out.mkdir(parents=True, exist_ok=True)
    res = {"verify_export": None, "audio_qa": None, "picture_qa": None, "flags": []}
    vplat = platform if platform in ("youtube", "reel", "square") else "none"
    qa = out / "verify" / f"{Path(export).stem}.qa.json"
    aq = out / "audio" / f"{Path(export).stem}.audio-qa.json"
    for stale in (qa, aq):          # an earlier run (other platform) must not stand in for a tool that failed now
        stale.unlink(missing_ok=True)
    declared = (["--fps", f"{fps:g}"] if fps else []) + [x for r in black_ok for x in ("--black-ok", r)]
    rc, log = run_tool([HERE / "verify_export.py", export, out / "verify", "--platform", vplat, *declared], timeout)
    try:
        doc = json.loads(qa.read_text())
        fails = [f"{r['check']}: {r['detail']}" for r in doc.get("results", []) if r.get("level") == "FAIL"]
        res["verify_export"] = {"verdict": doc.get("verdict"), "fails": fails, "report": str(qa)}
        res["blacks"] = [[float(x) for x in m.groups()] for r in doc.get("results", [])
                         if r.get("check") == "black frames" and "inside an intentional range" in r["detail"]
                         and (m := re.match(r"([\d.]+)–([\d.]+)s", r["detail"]))]
        res["edges"] = [r["detail"].split(":")[0] for r in doc.get("results", [])
                        if r.get("check") == "black frames" and r.get("level") == "WARN"]
    except (OSError, ValueError):
        res["verify_export"] = {"verdict": "ERROR", "fails": [f"verify_export.py exit {rc}: {log[-400:]}"]}
    aplat = platform if platform in ("youtube", "reel") else "none"
    rc, log = run_tool([HERE / "audio_qa.py", export, "--out", out / "audio", "--platform", aplat], timeout)
    try:
        doc = json.loads(aq.read_text())
        res["flags"] = [{"t": round(float(p["t"]), 2), "t_end": round(float(p.get("t_end", p["t"])), 2),
                         "kind": p.get("kind"), "detail": p.get("detail")}
                        for p in doc.get("problems", []) if p.get("severity") == "high"]
        whole = [f"{w['kind']}: {w['detail']}" for w in doc.get("whole_file", []) if w.get("severity") == "high"]
        res["audio_qa"] = {"summary": doc.get("summary"), "whole_file_high": whole, "report": str(aq)}
    except (OSError, ValueError, KeyError, TypeError):
        res["audio_qa"] = {"error": f"audio_qa.py exit {rc}: {log[-400:]}"}
    pq = out / "picture" / f"{Path(export).stem}.picture-qa.json"
    pq.unlink(missing_ok=True)
    rc, log = run_tool([HERE / "picture_qa.py", export, "--out", out / "picture"], timeout)
    try:
        doc = json.loads(pq.read_text())
        res["flags"] += [{"t": f["t"], "t_end": f["t_end"], "kind": f["kind"], "detail": f["detail"], "sense": "look"}
                         for f in doc["findings"] if f["level"] == "high"]
        res["picture_qa"] = {"notes": sum(f["level"] == "note" for f in doc["findings"]), "report": str(pq),
                             "vision": doc["vision_samples"] > 0, "not_judged": doc["not_judged"]}
    except (OSError, ValueError, KeyError, TypeError):
        res["picture_qa"] = {"error": f"picture_qa.py exit {rc}: {log[-400:]}"}
    return res


# ---------------------------------------------------------------- the gate

def black_range(text):
    """START-END in seconds, as verify_export.py reads it."""
    s, _, e = str(text).partition("-")
    try:
        s, e = float(s), float(e)
    except ValueError:
        raise SystemExit(f"--black-ok takes a range START-END in seconds (for example 0-2.6), not {text!r}") from None
    if not 0 <= s < e < float("inf"):
        raise SystemExit(f"--black-ok {text}: a finite end after the start is needed")
    return s, e


def evaluate(root, export, kind, platform="none", proof_max=90.0, skip_measure=None, measured=None, fps=None,
             black_ok=()):
    """Everything the gate decides, as data. `measured` lets a caller (or a test) supply the measurement result."""
    root, export = Path(root), Path(export)
    if not export.is_file():
        raise SystemExit(f"no such export: {export}")
    ranges = [black_range(r) for r in black_ok]          # a typing error is told before the long measurement
    if fps is not None and not 1 <= fps <= 240:
        raise SystemExit(f"--fps {fps:g}: give the film's frame rate")
    production = production_name(root)
    digest = sha256(export)
    length = duration(export)
    for s, e in ranges:
        if length is not None and e > length + 0.5:
            raise SystemExit(f"--black-ok {s:g}-{e:g}: the film ends at {length:.2f} s")
    missing, open_items, notes = [], [], []

    # 1. stage: proof before production
    p = proofs(root)
    if kind == "proof":
        if length is None:
            missing.append("a proof is short, but this file's duration could not be read (ffprobe missing or the "
                           "file is not media): install ffmpeg or re-export the proof")
        elif length > proof_max:
            missing.append(f"a proof is short: this one is {length:.0f} s (limit {proof_max:.0f} s). Cut the hook, "
                           f"one music passage and the identity into a proof, or gate it as --kind cut")
    else:
        covered = {c for a in p["approvals"] for c in a.get("covers", [])}
        waiver = p["waivers"][-1] if p["waivers"] else None
        if waiver:
            notes.append(f"PROOF WAIVED by {waiver['by']} ({waiver['at'][:10]}): {waiver['reason']} "
                         f"— proof on file: {Path(waiver['proof']).name}")
        elif lacking := [c for c in COVERS if c not in covered and not (c == "story" and {"hook", "music", "identity"} <= {
                x for a in p["approvals"] if a.get("asked", 1) < SINCE_STORY for x in a.get("covers", [])})]:
            lacking = ", ".join(lacking)
            missing.append(f"no approved proof covers: {lacking}. Gate a short proof (--kind proof), show it, and "
                           f"record the director's word with approve-proof (or waive-proof, which still names a proof)")
        if not (p["approvals"] or p["waivers"]) or not any(a.get("scope") for a in p["approvals"] + p["waivers"]):
            missing.append("scope is not frozen: approve-proof/waive-proof --scope 'title; editions; lengths'")

    # 2. measurements
    if skip_measure:
        missing.append(f"not measured ({skip_measure}): the gate cannot pass on an unmeasured export")
        m = {"verify_export": None, "audio_qa": None, "flags": []}
    else:
        m = measured if measured is not None else measure(export, gate_dir(root) / "measure" / digest[:12], platform,
                                                             fps=fps, black_ok=black_ok)
        ve = m.get("verify_export") or {}
        for f in ve.get("fails", []):
            missing.append(f"technical: {f}")
        aq = m.get("audio_qa") or {}
        if aq.get("error"):
            missing.append(f"audio not measured: {aq['error']}")
        pq = m.get("picture_qa") or {}
        if pq.get("error"):
            missing.append(f"picture not examined: {pq['error']}")
        elif pq.get("notes"):
            notes.append(f"{pq['notes']} smaller picture notes (text size and time, cut faces, repeats): {pq['report']}")
        if pq.get("vision") is False:
            notes.append("NOT CHECKED here: text over faces, reading time, text size and cut faces (no Apple Vision)")
        for w in aq.get("whole_file_high", []):
            open_items.append(f"audio (whole file): {w}")

    att = attestations(root, digest)
    heard = [a for a in att if a.get("flag") is not None]
    for fl in m.get("flags", []):
        look = fl.get("sense") == "look"          # having listened there says nothing about the picture, nor the reverse
        near = LOOK_TOLERANCE_S if look else FLAG_TOLERANCE_S
        if not any(abs(float(a["flag"]) - fl["t"]) <= near and (a.get("sense") == "look") == look for a in heard):
            verb, sensed = ("look", "saw") if look else ("listen", "heard")
            missing.append(f"{verb} at {fmt_t(fl['t'])}: {fl['kind']} — {fl['detail']} "
                           f"(attest --{'look' if look else 'flag'} {fl['t']} --evidence 'what you {sensed}')")

    # A declared black is only a claim until somebody looked at every black it covers, in this very export. The words
    # stay "technical:" so that delivery cannot settle an unseen gap as a matter of taste.
    if fps:
        notes.append(f"frame rate declared for this film: {fps:g} fps")
    notes += [f"black {x}: not checked by this gate, look at it" for x in m.get("edges", [])]
    blacks = m.get("blacks", []) if ranges else []
    for s, e in ranges:
        if not skip_measure and not any(b[0] >= s - 0.11 and b[1] <= e + 0.11 for b in blacks):
            missing.append(f"technical: declared black {s:g}-{e:g} s matches no black in this export: remove it")
    for s, e in blacks:
        seen = [a for a in heard if a.get("sense") == "look" and s - 0.1 <= float(a["flag"]) <= e + 0.1]
        if seen:
            notes.append(f"intended black {s:.2f}-{e:.2f} s, looked at by {seen[-1].get('by')}: {seen[-1]['evidence']}")
        else:
            missing.append(f"technical: declared black {s:.2f}-{e:.2f} s not looked at "
                           f"(attest --look {s:.2f} --evidence 'what you saw')")

    # 3. lessons
    reg = load_register()
    ex = exemptions(root)
    lessons = []
    for l in applicable(reg, production, kind):
        state = {"id": l["id"], "title": l["title"], "severity": l["severity"], "check": l["check"]}
        if l["id"] in ex:
            state["state"] = "exempt"
            notes.append(f"{l['id']} exempt here by {ex[l['id']]['by']}: {ex[l['id']]['reason']}")
        elif l["check"] == "attest":
            got = [a for a in att if a.get("lesson") == l["id"]]
            state["state"] = "attested" if got else "missing"
            if got:
                state["evidence"] = got[-1]["evidence"]
            elif l["severity"] == "hard":
                missing.append(f"{l['id']} {l['title']}: {l.get('ask') or l['rule']}")
            else:
                open_items.append(f"{l['id']} {l['title']} (advisory): {l.get('ask') or l['rule']}")
        else:
            tool_ok = (not skip_measure and
                       (not (m.get(l["check"]) or {}).get("fails")) and
                       not (m.get(l["check"]) or {}).get("error"))
            state["state"] = "measured-ok" if tool_ok else "measured-fail"
        lessons.append(state)

    verdict = "PASS" if not missing else "REFUSED"
    return {"schema": SCHEMA, "kind": "splice87/review-gate", "gate": kind, "verdict": verdict, "at": now(),
            "production": production, "export": str(export), "sha256": digest, "duration_s": length,
            "platform": platform, "declared": {"fps": fps, "black_ok": list(black_ok)}, "missing": missing, "open": open_items, "notes": notes, "lessons": lessons,
            "measurement": {k: v for k, v in m.items() if k != "flags"}, "audio_flags": m.get("flags", []),
            "attestations": len(att)}


def render_md(rec):
    L = [f"# Review gate: {Path(rec['export']).name} ({rec['gate']})", "",
         f"**{rec['verdict']}** · {rec['production']} · sha256 {rec['sha256'][:12]} · {rec['at']}", ""]
    if rec["missing"]:
        L += ["## Missing before the director sees it", ""] + [f"- {x}" for x in rec["missing"]] + [""]
    if rec["open"]:
        L += ["## Open (does not block)", ""] + [f"- {x}" for x in rec["open"]] + [""]
    if rec["notes"]:
        L += ["## Notes", ""] + [f"- {x}" for x in rec["notes"]] + [""]
    heard = [l for l in rec["lessons"] if l.get("evidence")]
    if heard:
        L += ["## What was listened to and looked at (attested, timestamped)", ""]
        L += [f"- {l['id']} {l['title']}: {l['evidence']}" for l in heard] + [""]
    L += ["Measurements are not listening: every audio flag above was heard by whoever attested it."]
    return "\n".join(L) + "\n"


def cmd_check(a):
    rec = evaluate(a.project, a.export, a.kind, a.platform, a.proof_max, a.skip_measure,
                   fps=a.fps, black_ok=a.black_ok)
    path = gate_record_path(a.project, rec["sha256"], a.kind)
    write_atomic(path, json.dumps(rec, indent=1, ensure_ascii=False) + "\n")
    write_atomic(path.with_suffix(".md"), render_md(rec))
    append_jsonl(data_home() / "review-gate-events.jsonl",
                 {"at": rec["at"], "event": "gate", "production": rec["production"], "gate": a.kind,
                  "sha256": rec["sha256"], "verdict": rec["verdict"], "missing": len(rec["missing"]),
                  "lessons_missing": [l["id"] for l in rec["lessons"] if l.get("state") in ("missing", "measured-fail")],
                  "audio_flags": len(rec["audio_flags"])})
    if a.json:
        print(json.dumps(rec, indent=1, ensure_ascii=False))
    else:
        print(render_md(rec).rstrip())
        print(f"\nrecord: {path}")
    return 0 if rec["verdict"] == "PASS" else 2


def cmd_attest(a):
    export = Path(a.export)
    if not export.is_file():
        raise SystemExit(f"no such export: {export}")
    try:
        ev = check_evidence(a.evidence)
    except Refused as e:
        print(f"REFUSED: {e}")
        return 2
    rec = {"at": now(), "sha256": sha256(export), "export": export.name, "by": a.by, "evidence": ev}
    if a.lesson:
        reg = load_register()
        find_lesson(reg, a.lesson)
        rec["lesson"] = a.lesson
    elif a.look is not None:
        rec.update(flag=float(a.look), sense="look")
    else:
        rec["flag"] = float(a.flag)
    append_jsonl(gate_dir(a.project) / "attestations.jsonl", rec)
    print(f"attested {a.lesson or 'flag at ' + fmt_t(rec['flag'])} for {export.name} ({rec['sha256'][:12]})")
    return 0


def cmd_approve_proof(a):
    export = Path(a.export)
    if not export.is_file():
        raise SystemExit(f"no such proof: {export}")
    digest = sha256(export)
    covers = [c.strip() for c in a.covers.split(",") if c.strip()]
    bad = [c for c in covers if c not in COVERS]
    if bad or not covers:
        raise SystemExit(f"--covers takes {','.join(COVERS)}")
    gate = gate_record_path(a.project, digest, "proof")
    try:
        passed = json.loads(gate.read_text()).get("verdict") == "PASS"
    except (OSError, ValueError):
        passed = False
    if not passed:
        print("REFUSED: this proof has no passing gate record (review_gate.py check --kind proof): the director "
              "approves what was measured and listened to, not a draft")
        return 2
    doc = proofs(a.project)
    doc["approvals"].append({"at": now(), "export": str(export), "sha256": digest, "by": a.by, "basis": a.basis,
                             "covers": covers, "asked": SINCE_STORY, "scope": a.scope})
    save_proofs(a.project, doc)
    append_jsonl(data_home() / "review-gate-events.jsonl", {"at": now(), "event": "proof-approved",
                 "production": production_name(a.project), "sha256": digest, "covers": covers})
    print(f"proof approved by {a.by}: covers {', '.join(covers)}")
    return 0


def cmd_waive_proof(a):
    proof = Path(a.proof)
    if not proof.is_file():
        print("REFUSED: a waiver still names a short proof the director can watch (--proof FILE)")
        return 2
    length = duration(proof)
    if length is None:
        print(f"REFUSED: the duration of {proof.name} could not be read (ffprobe missing or not media); a waiver "
              f"names a proof of at most {a.proof_max:.0f} s")
        return 2
    if length > a.proof_max:
        print(f"REFUSED: {proof.name} is {length:.0f} s; a proof is at most {a.proof_max:.0f} s")
        return 2
    doc = proofs(a.project)
    doc["waivers"].append({"at": now(), "by": a.by, "reason": a.reason, "proof": str(proof),
                           "sha256": sha256(proof), "scope": a.scope})
    save_proofs(a.project, doc)
    append_jsonl(data_home() / "review-gate-events.jsonl", {"at": now(), "event": "proof-waived",
                 "production": production_name(a.project), "reason": a.reason})
    print(f"proof gate waived by {a.by}; the waiver and its proof are shown on every later gate report")
    return 0


def cmd_exempt(a):
    reg = load_register()
    find_lesson(reg, a.lesson)
    append_jsonl(gate_dir(a.project) / "exemptions.jsonl",
                 {"at": now(), "lesson": a.lesson, "by": a.by, "reason": a.reason, "active": True})
    print(f"{a.lesson} exempt in {production_name(a.project)}: {a.reason}")
    return 0


def cmd_status(a):
    root = Path(a.project)
    p = proofs(root)
    records = []
    for f in sorted(gate_dir(root).glob("*.json")):
        if f.name in ("proofs.json",):
            continue
        try:
            r = json.loads(f.read_text())
        except ValueError:
            continue
        if r.get("kind") == "splice87/review-gate":
            records.append({k: r[k] for k in ("at", "gate", "verdict", "export", "sha256")} |
                           {"missing": len(r["missing"])})
    records.sort(key=lambda r: r["at"])
    covered = sorted({c for x in p["approvals"] for c in x.get("covers", [])})
    out = {"production": production_name(root), "proof_covers": covered, "waivers": len(p["waivers"]),
           "gates": records}
    if a.json:
        print(json.dumps(out, indent=1, ensure_ascii=False))
        return 0
    print(f"{out['production']}: proof covers {', '.join(covered) or 'nothing yet'}"
          + (f"; {out['waivers']} waiver(s)" if out["waivers"] else ""))
    for r in records[-10:]:
        print(f"  {r['at'][:16]} {r['gate']:<5} {r['verdict']:<8} {Path(r['export']).name} "
              f"({r['missing']} missing)")
    if not records:
        print("  no gate runs yet: review_gate.py check --kind proof first")
    return 0


# ---------------------------------------------------------------- lessons CLI

def cmd_lessons(a):
    if a.lessons_cmd == "init":
        if register_path().is_file():
            print(f"{register_path()} already exists; nothing changed")
            return 0
        seed = json.loads(SEED.read_text())
        validate_register(seed)
        write_atomic(register_path(), json.dumps(seed, indent=1, ensure_ascii=False) + "\n")
        print(f"seeded {len(seed['lessons'])} studio lessons into {register_path()}")
        return 0
    if a.lessons_cmd == "list":
        reg = load_register()
        rows = [l for l in reg["lessons"] if a.all or l.get("status", "active") == "active"]
        if a.production:
            rows = [l for l in rows if l["scope"] == "studio" or a.production in l.get("productions", [])]
        if a.json:
            print(json.dumps(rows, indent=1, ensure_ascii=False))
            return 0
        for l in rows:
            scope = "studio" if l["scope"] == "studio" else "only " + ", ".join(l["productions"])
            print(f"{l['id']} [{l['severity']}/{l['check']}] {l['category']}: {l['title']} — {scope}; "
                  f"{len(l.get('recurrences', []))} recurrence(s)")
        return 0
    if a.lessons_cmd == "add":
        with locked_register() as reg:
            same = [l for l in reg["lessons"] if l["category"] == a.category and l.get("status", "active") == "active"]
            if same and not a.new_despite:
                print(f"REFUSED: active lesson(s) already cover {a.category}: "
                      + "; ".join(f"{l['id']} {l['title']}" for l in same)
                      + ". Record a recurrence (lessons recur ID), or pass --new-despite 'why it is different'")
                raise SystemExit(2)
            lesson = {"id": next_id(reg), "title": a.title, "rule": a.rule, "category": a.category,
                      "severity": a.severity, "check": a.check, "applies_to": a.applies_to.split(","),
                      "scope": "production", "productions": [a.production], "status": "active",
                      "origin": [{"production": a.production, "date": a.date or now()[:10], "source": a.source or "",
                                  "said": a.said or ""}], "recurrences": []}
            if a.ask:
                lesson["ask"] = a.ask
            reg["lessons"].append(lesson)
        print(f"{lesson['id']} added, scoped to {a.production} (promote it once a second film shows the same need)")
        return 0
    if a.lessons_cmd == "recur":
        with locked_register() as reg:
            l = find_lesson(reg, a.id)
            l.setdefault("recurrences", []).append({"production": a.production, "date": a.date or now()[:10],
                                                    "note": a.note, "source": a.source or ""})
            n = len(l["recurrences"])
        print(f"{a.id} recurred ({n} time(s) since it was written down). If the gate should have caught it, "
              f"tighten its 'ask' or make it hard; if it keeps recurring it is a mechanism problem, not a memory one")
        return 0
    if a.lessons_cmd == "promote":
        with locked_register() as reg:
            l = find_lesson(reg, a.id)
            films = productions_with_evidence(l)
            if len(films) < 2:
                print(f"REFUSED: {a.id} has evidence from {len(films)} production(s) ({', '.join(films) or 'none'}). "
                      "One film's taste is not a studio rule; a second production must show the same need")
                raise SystemExit(2)
            l["scope"] = "studio"
            l.setdefault("history", []).append({"at": now(), "event": "promoted", "by": a.by, "evidence": sorted(films)})
        print(f"{a.id} is now studio-wide (evidence: {', '.join(sorted(films))})")
        return 0
    if a.lessons_cmd == "retire":
        with locked_register() as reg:
            l = find_lesson(reg, a.id)
            l["status"] = "retired"
            l.setdefault("history", []).append({"at": now(), "event": "retired", "by": a.by, "reason": a.reason})
        print(f"{a.id} retired (kept in the register with its history)")
        return 0
    if a.lessons_cmd == "stats":
        return lesson_stats(a.json)
    raise SystemExit("lessons: init|list|add|recur|promote|retire|stats")


def lesson_stats(as_json=False):
    reg = load_register()
    events = read_jsonl(data_home() / "review-gate-events.jsonl")
    gates = [e for e in events if e.get("event") == "gate"]
    caught = {}
    for e in gates:
        for lid in e.get("lessons_missing", []):
            caught[lid] = caught.get(lid, 0) + 1
    rows = []
    for l in reg["lessons"]:
        first = min((o.get("date", "") for o in l.get("origin", [])), default="")
        later = [r for r in l.get("recurrences", []) if r.get("date", "") >= first]
        rows.append({"id": l["id"], "title": l["title"], "category": l["category"], "scope": l["scope"],
                     "written": first, "recurred_after_written": len(later),
                     "caught_by_gate": caught.get(l["id"], 0), "status": l.get("status", "active")})
    per_prod = {}
    for e in gates:
        p = per_prod.setdefault(e["production"], {"proof": 0, "cut": 0, "final": 0, "refused": 0, "passed": 0})
        p[e["gate"]] += 1
        p["refused" if e["verdict"] != "PASS" else "passed"] += 1
    for e in events:
        if e.get("event") == "export" and e.get("production"):
            p = per_prod.setdefault(e["production"], {"proof": 0, "cut": 0, "final": 0, "refused": 0, "passed": 0})
            p["finishes"] = p.get("finishes", 0) + 1
            p["full_exports"] = p.get("full_exports", 0) + e.get("full_exports", 0)
            p["export_minutes"] = round(p.get("export_minutes", 0) + e.get("seconds", 0) / 60, 1)
    out = {"lessons": rows, "productions": per_prod,
           "documented_but_recurring": sum(1 for r in rows if r["recurred_after_written"]),
           "gate_runs": len(gates), "refusals": sum(1 for e in gates if e["verdict"] != "PASS")}
    if as_json:
        print(json.dumps(out, indent=1, ensure_ascii=False))
        return 0
    print(f"{len(rows)} lessons; {out['documented_but_recurring']} recurred after being written down; "
          f"{out['gate_runs']} gate runs, {out['refusals']} refused before the director saw them")
    for r in sorted(rows, key=lambda r: (-r["recurred_after_written"], r["id"])):
        print(f"  {r['id']} {r['title'][:60]:<60} recurred {r['recurred_after_written']} · caught by gate "
              f"{r['caught_by_gate']}")
    for prod, p in sorted(per_prod.items()):
        print(f"  {prod}: proofs {p['proof']}, cuts {p['cut']}, finals {p['final']} "
              f"(refused {p['refused']}, passed {p['passed']})"
              + (f"; {p['full_exports']} full exports for {p['finishes']} finished files, {p['export_minutes']} min"
                 if p.get("finishes") else ""))
    return 0


# ---------------------------------------------------------------- command line

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check", help="gate an export before the director reviews it")
    c.add_argument("--project", required=True); c.add_argument("--export", required=True)
    c.add_argument("--kind", choices=KINDS, required=True)
    c.add_argument("--platform", choices=("youtube", "reel", "square", "none"), default="none")
    c.add_argument("--fps", type=float, help="the film's own frame rate when it is not the platform default (30)")
    c.add_argument("--black-ok", action="append", default=[], metavar="START-END",
                   help="an intended black, seconds (repeatable); it still needs `attest --look` on this export")
    c.add_argument("--proof-max", type=float, default=90.0, help="longest a proof may be, seconds (default 90)")
    c.add_argument("--skip-measure", metavar="REASON", help="record why it was not measured; the gate then refuses")
    c.add_argument("--json", action="store_true")

    t = sub.add_parser("attest", help="record what was heard or seen, bound to the export's SHA-256")
    t.add_argument("--project", required=True); t.add_argument("--export", required=True)
    g = t.add_mutually_exclusive_group(required=True)
    g.add_argument("--lesson"); g.add_argument("--flag", type=float, help="time (s) of an audio flag you listened to")
    g.add_argument("--look", type=float, help="time (s) of a picture flag you looked at")
    t.add_argument("--evidence", required=True, help="what you heard/saw, with times (e.g. 'at 0:41 the wind...')")
    t.add_argument("--by", default="agent")

    p = sub.add_parser("approve-proof", help="record the director's approval of a gated proof")
    p.add_argument("--project", required=True); p.add_argument("--export", required=True)
    p.add_argument("--by", required=True); p.add_argument("--basis", required=True, help="the director's words")
    p.add_argument("--covers", required=True, help=f"comma list of {','.join(COVERS)}")
    p.add_argument("--scope", required=True, help="title; editions; target lengths (frozen before V01)")

    w = sub.add_parser("waive-proof", help="the director skips proof approval; a short proof is still named")
    w.add_argument("--project", required=True); w.add_argument("--by", required=True)
    w.add_argument("--reason", required=True); w.add_argument("--proof", required=True)
    w.add_argument("--scope", required=True); w.add_argument("--proof-max", type=float, default=90.0)

    e = sub.add_parser("exempt", help="the director lifts one lesson for this production")
    e.add_argument("--project", required=True); e.add_argument("--lesson", required=True)
    e.add_argument("--by", required=True); e.add_argument("--reason", required=True)

    s = sub.add_parser("status", help="proof coverage and gate history of a production")
    s.add_argument("--project", required=True); s.add_argument("--json", action="store_true")

    l = sub.add_parser("lessons", help="the studio lesson register")
    ls = l.add_subparsers(dest="lessons_cmd", required=True)
    ls.add_parser("init", help="seed the register from the shipped template (never overwrites)")
    li = ls.add_parser("list"); li.add_argument("--production"); li.add_argument("--all", action="store_true")
    li.add_argument("--json", action="store_true")
    la = ls.add_parser("add", help="a new lesson, scoped to the production it came from")
    la.add_argument("--production", required=True); la.add_argument("--title", required=True)
    la.add_argument("--rule", required=True); la.add_argument("--category", required=True)
    la.add_argument("--severity", choices=SEVERITIES, default="hard")
    la.add_argument("--check", choices=CHECKS, default="attest")
    la.add_argument("--applies-to", default="cut,final"); la.add_argument("--ask")
    la.add_argument("--said", help="the director's words"); la.add_argument("--source"); la.add_argument("--date")
    la.add_argument("--new-despite", metavar="WHY")
    lr = ls.add_parser("recur", help="a correction the register already had: count it")
    lr.add_argument("id"); lr.add_argument("--production", required=True); lr.add_argument("--note", required=True)
    lr.add_argument("--source"); lr.add_argument("--date")
    lp = ls.add_parser("promote", help="studio-wide, once two productions show the need")
    lp.add_argument("id"); lp.add_argument("--by", required=True)
    lt = ls.add_parser("retire"); lt.add_argument("id"); lt.add_argument("--by", required=True)
    lt.add_argument("--reason", required=True)
    st = ls.add_parser("stats", help="the learning curve: recurrences vs catches"); st.add_argument("--json", action="store_true")

    a = ap.parse_args(argv)
    return {"check": cmd_check, "attest": cmd_attest, "approve-proof": cmd_approve_proof,
            "waive-proof": cmd_waive_proof, "exempt": cmd_exempt, "status": cmd_status,
            "lessons": cmd_lessons}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
