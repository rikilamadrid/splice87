#!/usr/bin/env python3
"""Orchestration hand-off (Studio Experience, issue #63 increment 04): from the brief to the archive through the
existing scripts, one phase at a time, with the session task ledger as the record.

    preflight -> discovery -> creative direction -> plan -> build -> review -> revision -> export QA -> delivery -> archive

This module orchestrates and verifies; it re-implements nothing. Each phase is done by an existing script
(analyze_footage.py, creative_styles.py and creative_direction.py, production_model.py and independent_build.py,
story_review.py, verify_export.py and audio_qa.py, delivery.py, lifecycle.py, cleanup.py archive-products,
retention.py), who does what comes from orchestrate_plan.py, and every phase is recorded in the session task ledger
(`session.py task`) with the evidence it was accepted on. Called through `splice.py run`, `approve`, `revise`, `status`
and `resume`; it has no command line of its own.

THE RULES
* A phase is done only on LIVE evidence, recomputed from the files each time: a catalogue that exists, a creative
  direction that `creative_direction.py check` calls READY, a build record whose production hash is the current
  production's, a review record bound to the current master's SHA-256, a delivery package `delivery.py check` accepts,
  an archive re-hashed against its manifest. Nothing is inferred from a later phase, from a file merely existing, or
  from an earlier "done": change the production and the build, review and everything after it are open again.
* Every phase is a task in the session ledger whose criteria are the phase's real output (the catalogue, the paper edit,
  the master, the review record, the QA record, the delivery package, the archive record: `ledger_output`), so the
  session ledger refuses a completion whose output is missing or empty. Its freshness check (output older than the phase)
  is the one the hand-off waives, by itself and not at the director's word, when the output was already there and
  unchanged (a paper edit the director wrote, a review someone else filled, a phase recorded after the fact): it passes the
  session's --reuse-evidence, and says so in the ledger note and in its own record (`reused_existing_evidence`). The hand-off's own record of what a phase was accepted on is
  under .film-editor/handoff/evidence/ (for the director; it is the ledger criterion only for the preflight).
* Modes set the approval points only. Autopilot has one approval point, the final film, but still stops where a person
  or an agent must act (the independent review, the director's decision on the master, the delivery package, the
  archive folder); Director also stops at the creative direction and the rough cut, Expert at every point in
  `splice.APPROVALS`. An approval is the director's recorded word
  (`splice.py approve POINT --by NAME --basis "..."`), bound to the exact artifact it covers: it is stale the moment that
  artifact changes. The safety, factual-integrity and QA gates are the existing scripts' and apply in every mode.
* Creative work is not invented. What a script can derive (a style from the style library, a first assembly of the
  discovered clips) is drafted, labelled as a draft and approved at the mode's approval point; what needs a person or an
  agent (an independent review, the director's notes, the publication assets) is reported as the one next action, never
  filled in. The native Build phase accepts verified producer reports from the Premiere operator.
* Pause and resume come from the ledger: a phase left running by a session that is gone is reclaimed (`session.py task
  reclaim`) and finished; finished phases are never repeated. An independent build interrupted mid-way left only a
  folder of artifacts and receipts under .film-editor/independent/artifacts: it is recorded as interrupted and rebuilt
  into a new folder (the originals are read-only and nothing is deleted).
"""
import contextlib
import functools
import datetime as dt
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
sys.path.insert(0, str(HERE))

SCHEMA, KIND = 1, "splice87/handoff"
DIR = ".film-editor/handoff"
EVIDENCE_DIR = f"{DIR}/evidence"
LEDGER_PREFIX = "handoff-"
INDEPENDENT = ("fablecut", "kdenlive-mlt")
NATIVE_BACKEND = "premiere-native"
NATIVE_DIR = f"{DIR}/native"

CHAIN = (("preflight", "Preflight"), ("discovery", "Discovery"), ("direction", "Creative direction"),
         ("plan", "Plan"), ("build", "Build"), ("review", "Review"), ("revision", "Revision"),
         ("export-qa", "Export QA"), ("delivery", "Delivery"), ("archive", "Archive"))
KEYS = tuple(k for k, _ in CHAIN)
LABEL = dict(CHAIN)
# What orchestrate_plan classifies each phase as; its routing decides model and effort, never the director.
KIND_OF = {"preflight": "mechanical", "discovery": "mechanical", "direction": "research", "plan": "implement",
           "build": "implement", "review": "review", "revision": "implement", "export-qa": "test",
           "delivery": "docs", "archive": "mechanical"}
# The approval points of splice.APPROVALS (by label) and the phase each one gates: the phase may be done, the next
# one does not start until the point is approved.
POINTS = {"the brief": ("brief", "preflight"), "the creative direction": ("direction", "direction"),
          "the treatment": ("treatment", "direction"), "the music": ("music", "direction"),
          "the paper edit": ("paper-edit", "plan"), "the rough cut": ("rough-cut", "build"),
          "the fine cut": ("fine-cut", "revision"), "colour and sound": ("colour-sound", "export-qa"),
          "platform versions": ("platform-versions", "delivery"), "the final film": ("final", "delivery")}
POINT_LABEL = {p: label for label, (p, _) in POINTS.items()}
POINT_IDS = tuple(POINT_LABEL)

SP = None                                   # the splice module, bound by splice.py (never imported twice)


def bind(module):
    global SP
    SP = module


def sp():
    global SP
    if SP is None:
        import splice as SP                 # noqa: F811
    return SP


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def jload(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def jsave(path, doc):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp{os.getpid()}")
    tmp.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def rel(root, path):
    return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()


# ---------------------------------------------------------------- the hand-off's own state and approvals

def state_path(root):
    return Path(root) / DIR / "state.json"


def approvals_path(root):
    return Path(root) / DIR / "approvals.json"


def evidence_path(root, key):
    return Path(root) / EVIDENCE_DIR / f"{key}.json"


def active(root):
    return state_path(root).is_file()


def load_state(root):
    doc = jload(state_path(root))
    if not isinstance(doc, dict) or doc.get("kind") != KIND:
        return {"schema": SCHEMA, "kind": KIND, "started_at": None, "backend": None, "style": None, "archive_to": None,
                "versions": [], "building": None, "interrupted": [], "history": []}
    doc.setdefault("versions", [])
    doc.setdefault("interrupted", [])
    doc.setdefault("history", [])
    return doc


def update_state(root, change):
    import session
    path = state_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with session.locked(path):
        doc = load_state(root)
        if not doc.get("started_at"):
            doc["started_at"] = now()
        change(doc)
        jsave(path, doc)
    return doc


def load_approvals(root):
    doc = jload(approvals_path(root), {"approvals": []})
    return doc if isinstance(doc, dict) and isinstance(doc.get("approvals"), list) else {"approvals": []}


def mode_of(doc):
    return (doc or {}).get("mode") or "director"


def points_of(mode):
    """{phase: [point ids]} the mode stops at (splice.APPROVALS), in order."""
    out = {}
    for label in sp().APPROVALS[mode]:
        point, phase = POINTS[label]
        out.setdefault(phase, []).append(point)
    return out


# ---------------------------------------------------------------- context and live evidence

def context(root, doc=None, opts=None):
    root = Path(root).resolve()
    s = sp()
    if doc is None:
        try:
            doc = s.load_brief(root)
        except s.BriefUnreadable:
            doc = None
    state = load_state(root)
    backend = state.get("backend")
    if backend is None:
        try:
            import backend_plan
            backend = ((backend_plan.read_choice(root) or {}).get("backend"))
        except Exception:                                             # noqa: BLE001  reported by preflight
            backend = None
    route = None if backend is None else ("independent" if backend in INDEPENDENT else "native")
    mode, held = effective_mode(root, doc, state)
    return SimpleNamespace(root=root, doc=doc, state=state, mode=mode, mode_held=held, backend=backend, route=route,
                           opts=opts or SimpleNamespace(), name=root.name)


MODE_RANK = {"autopilot": 0, "director": 1, "expert": 2}


def effective_mode(root, doc, state):
    """(mode, held): the mode whose approval points apply. A brief answer that lowers the mode mid-production
    (`splice.py answer mode autopilot`) would silently drop the stops the director had; the hand-off keeps the strictest
    mode it has run under until the director records the lower one as an approval of the brief (`splice.py approve brief`,
    bound to the brief as it now stands). `held` is the mode the brief asks for when it is not the one applied."""
    asked = mode_of(doc)
    strict = state.get("strictest_mode")
    if strict in MODE_RANK and asked in MODE_RANK and MODE_RANK[strict] > MODE_RANK[asked]:
        digest = brief_approval_digest(doc) if doc else None
        if not any(a.get("point") == "brief" and a.get("subject_sha256") == digest for a in load_approvals(root)["approvals"]):
            return strict, asked
    return asked, None


def brief_digest(doc):
    return sha_text(json.dumps({"answers": doc.get("answers"), "mode": doc.get("mode")}, sort_keys=True))


def brief_approval_digest(doc):
    from brief_check import requirements
    fields = requirements(sp().structured_brief(doc))
    digest = brief_digest(doc)
    return sha_text(digest + json.dumps(fields, sort_keys=True)) if fields else digest


def production_path(ctx):
    return ctx.root / "editing" / "production.json"


def current_version(ctx):
    v = ctx.state.get("versions") or []
    return v[-1] if v else None


def master_path(ctx):
    v = current_version(ctx)
    return (ctx.root / v["master"]) if v else None


def master_ok(ctx):
    """(version, path) when the recorded master still is the file it was recorded as, else (None, None)."""
    v, p = current_version(ctx), master_path(ctx)
    if ctx.backend == NATIVE_BACKEND:
        live, _ = native_evidence(ctx, v["n"]) if v and ctx.doc else (None, None)
        return (v, p) if live and live == v else (None, None)
    if not (v and p and p.is_file() and not p.is_symlink()):
        return None, None
    st = p.stat()
    if (st.st_size, st.st_mtime_ns) == (v.get("size"), v.get("mtime_ns")):      # unchanged since it was recorded: no re-hash
        return v, p
    return (v, p) if sha_file(p) == v["sha256"] else (None, None)


def ev_preflight(ctx):
    rec = jload(evidence_path(ctx.root, "preflight"))
    if not ctx.doc or not ctx.doc.get("complete"):
        return None, "the brief is not complete", None
    if not rec or not rec.get("ok"):
        return None, (ctx.state.get("last_preflight") or {}).get("note"), None
    if rec.get("brief_digest") != brief_digest(ctx.doc):
        return None, "the brief changed since the preflight: run it again", None
    return f"preflight record ({len(rec.get('checks', []))} checks passed)", None, rec["brief_digest"]


def ev_discovery(ctx):
    got, _ = sp().evidence(ctx.root, "discovery", ctx.doc)
    if not got:
        return None, None, None
    p = ctx.root / got
    return got, None, sha_file(p) if p.is_file() else None


def ev_direction(ctx):
    got, note = sp().evidence(ctx.root, "direction", ctx.doc)
    if not got:
        return None, note, None
    art = ctx.root / "editing" / "art-direction.json"
    return got, None, sha_text(
        sha_file(ctx.root / "editing" / "creative-direction.md") + (sha_file(art) if art.is_file() else ""))


def production_problems(ctx):
    import production_model as pm
    p = production_path(ctx)
    if not p.is_file():
        return ["editing/production.json is missing"]
    try:
        res = pm.check(pm.read_json(p))
    except pm.ProductionError as e:
        return [str(e)]
    return list(res["errors"])


def brief_check_inputs(ctx):
    import brief_check
    requirements = brief_check.requirements(sp().structured_brief(ctx.doc))
    if not requirements:
        return requirements, None, None, None
    plan = production_path(ctx) if ctx.route == "independent" else ctx.root / "editing" / "plan.json"
    inventory = ctx.root / "editing" / "source-inventory.json"
    if not inventory.exists() and not inventory.is_symlink():
        inventory = None
    if not plan.is_file():
        raise ValueError(f"{plan.relative_to(ctx.root)} is needed to check the brief")
    digest = sha_text(json.dumps({"route": ctx.route, "requirements": requirements, "plan": sha_file(plan),
                                  "inventory": sha_file(inventory) if inventory else None}, sort_keys=True))
    return requirements, plan, inventory, digest


def brief_check_message(report):
    failures = [row["message"] for row in report.get("findings", []) if row["severity"] == "fail"]
    return ("brief check failed: " + " | ".join(failures[:3]) +
            ". See .film-editor/handoff/evidence/brief-check.json, then correct the plan or record the director's updated brief")


def check_plan_brief(ctx):
    import brief_check
    try:
        requirements, plan, inventory_path, digest = brief_check_inputs(ctx)
        if not requirements:
            return None
        inventory = None
        if inventory_path:
            inventory = jload(inventory_path)
            if not isinstance(inventory, dict) or not isinstance(inventory.get("sources"), list) or not all(
                    isinstance(row, dict) and isinstance(row.get("src"), str) for row in inventory["sources"]):
                raise ValueError("editing/source-inventory.json needs a sources list with a src path for every item")
        document = jload(plan)
        if not isinstance(document, dict):
            raise ValueError(f"{plan.relative_to(ctx.root)} is not a JSON object")
        if ctx.route == "independent":
            document = brief_check.production_plan(document, inventory)
        elif not isinstance(document.get("video"), list) or ("audio" in document and not isinstance(document["audio"], list)):
            raise ValueError("editing/plan.json needs a video list and an optional audio list")
        report = brief_check.check(requirements, document, inventory)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as e:
        return f"brief check could not read its inputs: {e}"
    jsave(evidence_path(ctx.root, "brief-check"), dict(report, input_sha256=digest, at=now()))
    return None if report["ok"] else brief_check_message(report)


def ev_plan(ctx):
    """The paper edit is filled and, on the independent route, the production the backend accepted is still the one
    `act_plan` negotiated (its hash is in the plan evidence): a changed production is a plan to check again."""
    got, _ = sp().evidence(ctx.root, "planning", ctx.doc)
    if not got:
        return None, None, None
    pe = ctx.root / "editing" / "paper-edit.md"
    paper_sha = sha_file(pe)
    try:
        _, _, _, brief_sha = brief_check_inputs(ctx)
    except (ValueError, OSError) as e:
        return None, f"brief check could not read its inputs: {e}", None
    note = None
    if brief_sha:
        check = jload(evidence_path(ctx.root, "brief-check"))
        if not isinstance(check, dict) or check.get("input_sha256") != brief_sha:
            return None, "the current brief, plan and source inventory need a brief check: splice.py run", None
        if check.get("ok") is not True:
            return None, brief_check_message(check), None
        warnings = sum(row["severity"] == "warn" for row in check["findings"])
        if warnings or check["skipped"]:
            note = f"brief check: {warnings} warning(s), {len(check['skipped'])} skipped; see .film-editor/handoff/evidence/brief-check.json"
        got += "; brief check passed"
    if ctx.route != "independent":
        if ctx.backend == NATIVE_BACKEND:
            plan = ctx.root / "editing" / "plan.json"
            inventory = ctx.root / "editing" / "source-inventory.json"
            try:
                plan_sha = artifact_sha(plan)
                inventory_sha = artifact_sha(inventory) if inventory.exists() or inventory.is_symlink() else None
            except (OSError, ValueError) as e:
                return None, f"prepare the native builder plan and its optional source inventory: {e}", None
            subject = [plan_sha, paper_sha, brief_approval_digest(ctx.doc), inventory_sha, brief_sha]
            return got, note, sha_text(json.dumps(subject))
        return got, note, sha_text(paper_sha + brief_sha) if brief_sha else paper_sha
    rec = jload(evidence_path(ctx.root, "plan-check")) or jload(evidence_path(ctx.root, "plan"))
    prod = production_path(ctx)
    if not prod.is_file():
        return None, "editing/production.json is missing", None
    if not rec or rec.get("production_sha256") != sha_file(prod) or rec.get("paper_edit_sha256") != paper_sha:
        return None, ("the production or the paper edit changed since the plan was checked: `splice.py run` checks it again"
                      if rec else None), None
    label = rec.get("evidence") or got
    if brief_sha and rec.get("evidence"):
        label += "; brief check passed"
    return label, note, sha_text(rec["production_sha256"] + paper_sha + (brief_sha or ""))


NATIVE_BUILD = "the build needs the native operator's saved Premiere build and finish reports"


def native_paths(ctx, n):
    sequence = f"{ctx.name} v{n:02d}"
    return SimpleNamespace(sequence=sequence, plan=ctx.root / "editing" / "plan.json",
                           project=ctx.root / f"{ctx.name}.prproj", export=ctx.root / "exports" / f"{sequence}.mp4",
                           report=ctx.root / NATIVE_DIR / f"v{n:02d}.build.json")


def file_identity(path):
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


@functools.lru_cache(maxsize=32)
def hash_artifact(path, identity):
    digest = sha_file(path)
    if file_identity(path) != identity:
        raise ValueError(f"{path.name} changed while it was read")
    return digest


def artifact_sha(path):
    if path.resolve() != path or not path.is_file() or not (identity := file_identity(path))[2]:
        raise ValueError(f"{path.name} is missing, empty, or linked outside its expected path")
    return hash_artifact(path, identity)


def receipt(path):
    digest = artifact_sha(path)
    record = jload(path)
    if not isinstance(record, dict) or artifact_sha(path) != digest:
        raise ValueError(f"{path.name} is unreadable or changed while it was read")
    return record, digest


def native_build_receipt(ctx, paths):
    _, note, plan_subject = ev_plan(ctx)
    if not plan_subject:
        raise ValueError(note or "the live native plan has not passed planning")
    build, build_sha = receipt(paths.report)
    guided = build.get("guided")
    if (build.get("saved") is not True or build.get("readback_problems") != [] or build.get("paused")
            or build.get("sequence") != paths.sequence or build.get("plan") != str(paths.plan)
            or not isinstance(guided, dict) or not isinstance(build.get("last_verified_save"), dict)
            or build["last_verified_save"].get("path") != str(paths.project)):
        raise ValueError("the build report lacks a verified save and clean readback for the expected plan and edition")
    if guided.get("evidence_level") != "native":
        raise ValueError("the build report lacks live native evidence")
    if (guided.get("project") != str(paths.project) or guided.get("export") != str(paths.export)
            or guided.get("plan_subject_sha256") != plan_subject or guided.get("plan_sha256") != artifact_sha(paths.plan)):
        raise ValueError("the build report covers a different live plan, expected Premiere project or edition")
    sequence_id = guided.get("sequence_id")
    if not isinstance(sequence_id, str) or not sequence_id.strip() or any(
        not re.fullmatch(r"[0-9a-f]{64}", str(guided.get(key))) for key in ("project_sha256", "timeline_sha256")
    ):
        raise ValueError("the build report lacks the saved-project hash, verified sequence ID or timeline readback")
    return guided, build_sha


def native_evidence(ctx, n):
    """Verify the operator's two producer receipts and the live plan, Premiere save, and exact export."""
    paths = native_paths(ctx, n)
    finish_path = Path(f"{paths.export}.qa.json")
    try:
        guided, build_sha = native_build_receipt(ctx, paths)
        qa, qa_sha = receipt(finish_path)
        if qa.get("evidence_level") != "native":
            raise ValueError("the finish report lacks live native evidence")
        native = qa.get("native_sequence")
        if (qa.get("guided_build_sha256") != build_sha or not isinstance(native, dict)
                or str(native.get("sequence_id") or "") != guided["sequence_id"] or native.get("project") != str(paths.project)
                or native.get("name") != paths.sequence or qa.get("sequence") != paths.sequence
                or qa.get("file") != str(paths.export)):
            raise ValueError("the finish report covers a different build report, Premiere project, sequence ID or edition")
        if qa.get("saved_project_sha256") != artifact_sha(paths.project):
            raise ValueError("the expected Premiere project changed since the verified finish save")
        if qa.get("loudness_ok") is not True or qa.get("true_peak_ok") is not True:
            raise ValueError("the finish report lacks passing measured loudness and true peak")
        digest = artifact_sha(paths.export)
        if qa.get("sha256") != digest:
            raise ValueError("the exact export changed since native_finish.py measured it")
    except (OSError, ValueError) as e:
        return None, str(e)
    return {"n": n, "master": rel(ctx.root, paths.export), "sha256": digest, "backend": NATIVE_BACKEND,
            "premiere_project": rel(ctx.root, paths.project), "build_report": rel(ctx.root, paths.report),
            "native_subject": sha_text(build_sha + qa_sha + digest)}, None


def native_adoption_hint(ctx, paths):
    project = ["--project", str(ctx.root)]
    adopt = shlex.join(["python3", str(HERE / "splice.py"), "run", *project])
    quit_cmd = shlex.join(["python3", str(HERE / "app_lifecycle.py"), "quit", *project,
                           "--saved-project", str(paths.project), "--saved-sha256", "SAVED_SHA256"])
    release = shlex.join(["python3", str(HERE / "session.py"), "release", *project])
    status = shlex.join(["python3", str(HERE / "splice.py"), "status", *project])
    return (f"With Premiere still open and both leases held, run `{adopt}` to accept the finished edition. "
            f"If quitting Premiere, use `saved_project_sha256` from `{paths.export}.qa.json` for `SAVED_SHA256` in "
            f"`{quit_cmd}`. After the verified quit, release both leases with `{release}` and confirm Build with `{status}`.")


def native_commands(ctx, n):
    paths = native_paths(ctx, n)
    _, note, subject = ev_plan(ctx)
    if not subject:
        return note or "complete the native plan and run splice.py run"
    if paths.export.exists() or paths.export.is_symlink() or Path(f"{paths.export}.qa.json").exists():
        return (f"Inspect the existing {paths.sequence} export and its reports with the native operator. Preserve the "
                "edition and restore matching verified artifacts before resuming the guided hand-off")
    has_build = paths.report.exists() or paths.report.is_symlink()
    if has_build:
        try:
            guided, _ = native_build_receipt(ctx, paths)
            if guided["project_sha256"] != artifact_sha(paths.project):
                raise ValueError("the project file differs from the verified native build save")
        except (OSError, ValueError) as e:
            return f"Inspect the existing {paths.sequence} build report with the native operator ({e}). Preserve it and restore the matching saved build"
    project = ["--project", str(ctx.root), "--expect-project", paths.project.name]
    startup = ["python3", str(HERE / "session.py"), "startup", *project]
    build = ["python3", str(HERE / "native_build.py"), *project, "--plan", str(paths.plan), "--name", paths.sequence,
             "--report", str(paths.report), "--guided-plan-subject", subject, "--save", "--retention", "report"]
    finish = ["python3", str(HERE / "native_finish.py"), *project, "--sequence", paths.sequence, "--out", str(paths.export),
              "--plan", str(paths.plan), "--guided-build-report", str(paths.report), "--save", "--retention", "report"]
    build_step = "" if has_build else f"`{shlex.join(build)}` (add `--resume` if the build was interrupted), then "
    return (f"With the director's authorization to save, have the native operator acquire both leases and run "
            f"`{shlex.join(startup)}`, then {build_step}`{shlex.join(finish)} --target LUFS` with the approved loudness target. "
            f"{native_adoption_hint(ctx, paths)}")


def guided_native_build(root, subject, name, plan, report, project_name):
    """Native builder preflight for an operator-supplied command from the current approved hand-off stop."""
    snap = snapshot(root)
    ctx = snap["ctx"]
    step = snap["open"]
    if ctx.backend != NATIVE_BACKEND or not step or step["key"] != "build" or step["evidence"]:
        raise ValueError("the guided production is not waiting at Build; run splice.py status for the current gate")
    paths = native_paths(ctx, len(ctx.state["versions"]) + 1)
    _, _, live_subject = ev_plan(ctx)
    if (subject != live_subject or name != paths.sequence or project_name != paths.project.name
            or Path(plan).absolute() != paths.plan or Path(report).absolute() != paths.report):
        raise ValueError("the current approved plan or expected edition changed; get the current native command from splice.py status")
    data = paths.plan.read_bytes()
    plan_sha = hashlib.sha256(data).hexdigest()
    if any(path.resolve() != path for path in (paths.project, paths.report, paths.export)):
        raise ValueError("a guided project, report or export path crosses a symlink")
    if plan_sha != artifact_sha(paths.plan) or subject != ev_plan(ctx)[2]:
        raise ValueError("the plan changed while it was read; recheck it in splice.py run")
    return paths, data, plan_sha


def ev_build(ctx):
    if ctx.route == "independent":
        v, p = master_ok(ctx)
        if not v:
            return None, None, None
        prod = production_path(ctx)
        if not prod.is_file() or sha_file(prod) != v["production_sha256"]:
            return None, "the production changed after the build: build again", None
        result = jload(v.get("result") or "") if v.get("result") else None
        if not (result and outcome_of(result) == "render-validated" and result.get("ok")):
            return None, not_validated_note(result), None
        capped = capped_note(result)
        return (f"{v['master']} (v{v['n']:02d}, {result.get('backend')}, render-validated"
                + (f"; {capped}" if capped else "") + ")"), None, v["sha256"]
    if ctx.backend == NATIVE_BACKEND:
        v, _ = master_ok(ctx)
        if v:
            return f"{v['master']} (v{v['n']:02d}, saved Premiere build and measured finish)", None, v["native_subject"]
        current = current_version(ctx)
        n = len(ctx.state["versions"]) + 1
        _, problem = native_evidence(ctx, current["n"] if current else n)
        if not problem:
            problem = (f"v{current['n']:02d} no longer matches the accepted evidence" if current
                       else f"v{n:02d} is ready for guided acceptance")
        return None, problem, None
    return None, "the native build is not handled by the hand-off for this backend; record premiere-native", None


def review_record(ctx):
    return ctx.root / "editing" / "review-record.json"


def ev_review(ctx):
    v, p = master_ok(ctx)
    if not v:
        return None, None, None
    rec_path = review_record(ctx)
    if not rec_path.is_file():
        return None, None, None
    import story_review
    rec = jload(rec_path)
    problems = story_review.review_check(rec, p)
    if v.get("native_subject") and isinstance(rec, dict) and rec.get("export") != p.name:
        problems.append("review covers another named edition")
    if problems:
        return None, "review record: " + "; ".join(problems[:3]), None
    return (f"editing/review-record.json bound to {v['master']} (reviewer {rec['reviewer']}, author {rec['author']})", None,
            v["sha256"])


def revision_doc(ctx):
    return jload(ctx.root / "editing" / "revision.json", {"rounds": []})


def ev_revision(ctx):
    v, p = master_ok(ctx)
    if not v:
        return None, None, None
    rounds = (revision_doc(ctx) or {}).get("rounds") or []
    mine = [r for r in rounds if r.get("master_sha256") == v["sha256"]
            and (not v.get("native_subject") or r.get("version") == v["n"])]
    if not mine:
        return None, None, None
    last = mine[-1]
    if last.get("outcome") != "none-requested":
        plan = "editing/plan.json" if v.get("native_subject") else "editing/production.json"
        return None, f"the director asked for changes to v{v['n']:02d}: apply them to {plan} and build again", None
    return (f"the director asked for no further changes to v{v['n']:02d} ({last['by']})", None,
            v.get("native_subject", v["sha256"]))


def qa_path(ctx, master):
    return ctx.root / "exports" / "qa" / f"{Path(master).stem}.qa.json"


def export_qa_problem(qa, digest):
    """Validate a verify_export report before treating it as live evidence."""
    if not isinstance(qa, dict):
        return "missing or unreadable QA record"
    if qa.get("sha256") != digest:
        return "the QA record was measured on another file: run the export QA again"
    rows = qa.get("results")
    if not isinstance(rows, list) or not rows or any(
        not isinstance(row, dict) or not isinstance(row.get("check"), str) or not row["check"]
        or row.get("level") not in ("PASS", "INFO", "WARN", "FAIL") for row in rows
    ):
        return "the QA record has no complete check results"
    failures = [row["check"] for row in rows if row["level"] == "FAIL"]
    if failures:
        return "export QA fails: " + ", ".join(failures)
    if not any(row["check"] == "decode" and row["level"] == "PASS" for row in rows):
        return "the QA record has no successful full decode"
    verdict = "PASS with warnings" if any(row["level"] == "WARN" for row in rows) else "PASS"
    return None if qa.get("verdict") == verdict else "the QA verdict does not match the check results"


def ev_export_qa(ctx):
    v, p = master_ok(ctx)
    if not v:
        return None, None, None
    q = qa_path(ctx, p)
    qa = jload(q)
    if not isinstance(qa, dict):
        return None, None, None
    if problem := export_qa_problem(qa, v["sha256"]):
        return None, problem, None
    return f"{rel(ctx.root, q)}: no failure ({qa.get('verdict')})", None, v.get("native_subject", v["sha256"])


def ev_delivery(ctx):
    v, p = master_ok(ctx)
    pkg_file = ctx.root / "exports" / "delivery.json"
    if not v or not pkg_file.is_file():
        return None, None, None
    import delivery
    rep = delivery.check(ctx.root)
    if not rep.get("ok"):
        return None, f"exports/delivery.json is not complete ({len(rep.get('problems') or [])} problems)", None
    if rep.get("stage", "definitive") != "definitive":
        return None, "the delivery package is an intermediate review export: a definitive delivery is needed", None
    pkg = jload(pkg_file, {})
    named = ctx.root / pkg.get("master", "")
    if v.get("premiere_project") and (pkg.get("premiere_project") != v["premiere_project"] or named != p):
        return None, "delivery must name the exact finished master and verified Premiere project", None
    if not named.is_file() or sha_file(named) != v["sha256"]:
        return None, "the delivery package's master is not the current build's master", None
    return "delivery.py check: ok, definitive, master is the current build", None, sha_text(v["sha256"] + package_digest(ctx.root))


def archive_record(ctx, full=False):
    """The newest final-products archive entry that covers the current master. `full` re-hashes every archived file against
    its manifest (`vault.verify_products`: only the archive phase does that, once); otherwise the manifest alone, a small
    file, is read and compared with the sha256 the archive recorded, so `status`, `resume` and `run` never walk an archive
    that may sit on an external drive."""
    v, p = master_ok(ctx)
    if not v:
        return None, "no current master"
    import cleanup
    import vault
    status = cleanup.products_status(ctx.root)
    if not status.get("archived"):
        return None, None
    folder = Path(status["destination"])
    if status.get("location") != "local":
        return None, "the recorded archive is not a local folder"
    manifest_path = folder / vault.PRODUCTS_SIDECAR / "manifest.json"
    try:
        manifest, manifest_sha = receipt(manifest_path)
        files = status.get("file_count")
        if full:
            verified = vault.verify_products(folder)
            if verified["manifest_sha256"] != manifest_sha:
                return None, "the archive manifest changed during verification"
            files = verified["file_count"]
    except (vault.VaultError, OSError, ValueError) as e:
        return None, f"the archive no longer verifies ({e})"
    if manifest_sha != status.get("manifest_sha256"):
        return None, "the archive's manifest is not the one recorded when it was made"
    production = manifest.get("production")
    edition = manifest.get("approved_version")
    collection = manifest.get("collection")
    modern = v.get("native_subject") or manifest.get("layout") == "final-products/1"
    if (modern or production is not None) and production != ctx.name:
        return None, "the archive manifest names another production"
    if (modern or edition is not None) and edition != f"v{v['n']:02d}":
        return None, (f"the archive manifest does not cover approved edition v{v['n']:02d}. Choose a new local parent "
                      "for this edition with `splice.py run --archive-to DIR`")
    if collection is not None and (not isinstance(collection, str) or cleanup.safe_name(collection) != folder.parent.name):
        return None, "the archive manifest names a different collection"
    if manifest.get("film") is not None and manifest["film"] != folder.name:
        return None, "the archive manifest names a different film folder"
    entries = manifest.get("entries")
    if not isinstance(entries, list):
        return None, "the archive manifest has no film entries"
    master = v["master"]
    if modern and not v.get("native_subject"):
        # Independent packages already allow an identical delivery copy under another relative path.
        package = jload(ctx.root / "exports" / "delivery.json", {})
        if isinstance(package, dict) and isinstance(package.get("master"), str):
            master = os.path.normpath(package["master"])
    if not any(isinstance(e, dict) and e.get("sha256") == v["sha256"] and (
            (e.get("kind") == "film" and isinstance(e.get("roles"), list) and "master" in e["roles"]
             and isinstance(e.get("sources"), list) and master in e["sources"])
            or (not modern and "sources" not in e and e.get("path") == Path(master).name)
    ) for e in entries):
        return None, "the archive does not hold the exact current master and its production-relative source"
    return dict(folder=str(folder), manifest_sha256=manifest_sha, files=files), None


def ev_archive(ctx, full=False):
    rec, note = archive_record(ctx, full)
    if not rec:
        return None, note, None
    if full:
        return f"{rec['files']} final-product file(s) archived and re-verified in {rec['folder']}", None, rec["manifest_sha256"]
    return (f"{rec['files']} final-product file(s) archived in {rec['folder']}; its manifest matches the one recorded at "
            "archive time (the files are not re-hashed now)"), None, rec["manifest_sha256"]


EVIDENCE = {"preflight": ev_preflight, "discovery": ev_discovery, "direction": ev_direction, "plan": ev_plan,
            "build": ev_build, "review": ev_review, "revision": ev_revision, "export-qa": ev_export_qa,
            "delivery": ev_delivery, "archive": ev_archive}


# ---------------------------------------------------------------- approvals (the director's recorded word)

def package_files(root):
    """{relative path: sha256} of exports/delivery.json and every file it names (exports, QA records, thumbnails and
    their sidecars, metadata, review record, editable project, the master), so an approval covers what ships."""
    root = Path(root).resolve()
    d = root / "exports" / "delivery.json"
    if not d.is_file():
        return None
    files = {"exports/delivery.json": sha_file(d)}
    pkg = jload(d, {})

    def add(path):
        try:
            path = path.resolve()
            relp = path.relative_to(root).as_posix()
        except (OSError, ValueError):
            return
        if path.is_file():
            files[relp] = sha_file(path)
            side = path.with_name(path.name + ".json")             # a thumbnail's safe-area sidecar
            if side.is_file():
                files[side.relative_to(root).as_posix()] = sha_file(side)
        elif path.is_dir():
            for f in sorted(path.rglob("*")):
                if f.is_file() and not f.is_symlink():
                    files[f.relative_to(root).as_posix()] = sha_file(f)

    def walk(node):
        if isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
        elif isinstance(node, str) and node and len(node) < 400 and "\n" not in node:
            for base in (root, root / "exports"):
                cand = Path(node) if os.path.isabs(node) else base / node
                if cand.exists():
                    add(cand)
                    break

    walk(pkg)
    return files


def package_digest(root):
    files = package_files(root)
    return sha_text(json.dumps(files, sort_keys=True)) if files else None


def subject_of(ctx, point):
    """(digest, what) of the artifact an approval covers, or (None, why) when there is nothing to approve yet."""
    root = ctx.root
    v = current_version(ctx)
    if point == "brief":
        return (brief_approval_digest(ctx.doc), "the brief's answers and requirements") if ctx.doc and ctx.doc.get("complete") else (None, "the brief is not complete")
    if point in ("direction", "treatment", "music"):
        cd, art = root / "editing" / "creative-direction.md", root / "editing" / "art-direction.json"
        if not (cd.is_file() and art.is_file()):
            return None, "there is no creative direction yet"
        return sha_text(sha_file(cd) + sha_file(art)), "editing/creative-direction.md and art-direction.json"
    if point == "paper-edit":
        pe = root / "editing" / "paper-edit.md"
        if ctx.backend == NATIVE_BACKEND:
            _, note, digest = ev_plan(ctx)
            return digest, "the paper edit and its checked Premiere plan" if digest else (note or "the plan is not ready")
        if ctx.doc:
            from brief_check import requirements
            if requirements(sp().structured_brief(ctx.doc)):
                _, note, digest = ev_plan(ctx)
                return digest, "the paper edit and its checked plan" if digest else (note or "the plan is not ready")
        return (sha_file(pe), "editing/paper-edit.md") if pe.is_file() else (None, "there is no paper edit yet")
    if point in ("rough-cut", "fine-cut", "colour-sound"):
        mv, p = master_ok(ctx)
        return (mv.get("native_subject", mv["sha256"]), f"the master {mv['master']}") if p else (None, "there is no built master yet")
    if point == "platform-versions":
        if ctx.backend == NATIVE_BACKEND and not ev_delivery(ctx)[0]:
            return None, "there is no definitive delivery of the current native master"
        pkg = package_digest(root)
        return (pkg, "exports/delivery.json and every file it names") if pkg else (None, "there is no delivery package yet")
    if point == "final":
        mv, p = master_ok(ctx)
        pkg = package_digest(root)
        if not (p and pkg):
            return None, "there is no delivered master yet"
        if mv.get("native_subject") and not ev_delivery(ctx)[0]:
            return None, "there is no definitive delivery of the current native master"
        return sha_text(mv.get("native_subject", mv["sha256"]) + pkg), f"the master {mv['master']} and every file of its delivery package"
    return None, f"unknown approval point {point!r}"


def approval_valid(ctx, point):
    """(record, None) for the newest approval of `point` that still covers its artifact, else (None, why)."""
    rows = [a for a in load_approvals(ctx.root)["approvals"] if a.get("point") == point]
    if not rows:
        return None, "not approved yet"
    digest, what = subject_of(ctx, point)
    if digest is None:
        return None, what
    for a in reversed(rows):
        if point == "rough-cut":                           # once approved, later fine cuts of this production are not re-asked
            if a.get("subject_sha256") in {x.get("native_subject", x["sha256"]) for x in ctx.state.get("versions", [])}:
                return a, None
        elif a.get("subject_sha256") == digest:
            return a, None
    return None, f"{what} changed since it was approved: approve it again"


def fingerprint(ctx, point):
    """The first 12 characters of the digest an approval of `point` would be bound to, or None: printed at the stop so the
    director's `approve --confirm` binds the approval to what they were shown."""
    digest, _ = subject_of(ctx, point)
    return digest[:12] if digest else None


def record_approval(root, point, by, basis, confirm=None):
    """The director's decision, recorded. The caller says who and quotes the words; this stores them with the exact
    artifact they cover. Not proof of who spoke: a record for the director to audit."""
    import session
    if point not in POINT_LABEL:
        raise SystemExit(f"unknown approval point {point!r}; points: {', '.join(POINT_IDS)}")
    if not (by or "").strip():
        raise SystemExit("--by NAME: who approved (the director)")
    if len((basis or "").strip()) < 8:
        raise SystemExit("--basis must quote what the director said, in their words")
    ctx = context(root)
    digest, what = subject_of(ctx, point)
    if digest is None:
        raise SystemExit(f"nothing to approve yet: {what}")
    if confirm is not None:
        want = confirm.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{12}", want):
            raise SystemExit("--confirm takes the 12-character fingerprint printed at the stop (hex digits), nothing shorter")
    if confirm is not None and not digest.startswith(want):
        raise SystemExit(f"not recorded: {what} is no longer the artifact you were shown (fingerprint {digest[:12]}, not "
                         f"{confirm.strip()}); look at it again, then approve with the new fingerprint")
    path = approvals_path(root)
    with session.locked(path):
        doc = load_approvals(root)
        doc["approvals"].append({"point": point, "label": POINT_LABEL[point], "by": by.strip(), "basis": basis.strip(),
                                 "at": now(), "mode": ctx.mode, "subject": what, "subject_sha256": digest})
        jsave(path, doc)
    return doc["approvals"][-1]


# ---------------------------------------------------------------- the session task ledger

def _session(*argv, harness=None):
    import session
    buf, old = io.StringIO(), sys.argv
    sys.argv = ["session.py", *argv]
    try:
        with contextlib.redirect_stdout(buf):
            code = session.main(list(argv))
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 2
    finally:
        sys.argv = old
    return code or 0, buf.getvalue().strip()


def ledger_tasks(root):
    import session
    return (session.load(session.tasks_path(root), {}) or {}).get("tasks", {})


def open_ledger(root):
    """[(task, label, why)] for hand-off phases not done: running in a live session, abandoned or left behind."""
    import session
    env = session.environment()
    out = []
    for t in ledger_tasks(root).values():
        if isinstance(t, dict) and str(t.get("id", "")).startswith(LEDGER_PREFIX) and t.get("status") != "done":
            label, why = session.task_view(t, env, root)
            out.append((t, label, why))
    return out


def key_of_task(task_id):
    key = task_id[len(LEDGER_PREFIX):]
    return re.sub(r"-\d+$", "", key)


def ensure_lease(root):
    """(ok, message): the project lease is mine, or taken now (free or stale only, through session.py claim)."""
    import session
    env = session.environment()
    state, lease = session.lease_state(session.lease_path(root), env)
    if state == "mine":
        return True, "the project lease is held by this session"
    if state in ("free", "stale"):
        code, out = _session("claim", "--project", str(root), "--note", "splice.py run")
        return code == 0, out.splitlines()[-1] if out else f"claim exited {code}"
    h = (lease or {}).get("holder") or {}
    return False, (f"the project is held by another session ({h.get('harness')} pid {h.get('pid')}); "
                   f"`python3 scripts/session.py recover --project {root}` explains it. Nothing was taken")


class Run:
    """One ledger phase around one piece of work: open (or reclaim) it, close it with its evidence."""

    def __init__(self, root, key, phase_id, plan, existing):
        self.root, self.key, self.phase_id, self.plan, self.existing = root, key, phase_id, plan, existing


def build_name(ctx, n):
    return f"{ctx.name}-v{n:02d}".replace(" ", "-")


def ledger_output(root, key):
    """The real output a phase is recorded on in the session ledger (its criteria): the file the phase produces, which
    `session.py task done` refuses to close without (missing, empty, or older than the phase). Only the preflight, whose
    product is a record, is recorded on that record."""
    root = Path(root).resolve()
    ctx = context(root)
    v = current_version(ctx)
    n = len(ctx.state.get("versions") or []) + 1
    if key == "preflight":
        return rel(root, evidence_path(root, "preflight"))
    if key == "discovery":
        return ".film-editor/analysis/catalogue.md"
    if key == "direction":
        return "editing/creative-direction.md"
    if key == "plan":
        return "editing/paper-edit.md"
    if key == "build":
        if ctx.backend == NATIVE_BACKEND:
            live, _ = master_ok(ctx)
            return rel(root, native_paths(ctx, live["n"] if live else n).report)
        if ctx.backend == "kdenlive-mlt":                         # its render is always <name>.mp4
            return f"exports/{ctx.name} v{n:02d}.mp4"
        return f".film-editor/independent/{build_name(ctx, n)}.json"   # FableCut may export .mp4, .mov or .m4v: the build's own record
    if key == "review":
        return "editing/review-record.json"
    if key == "revision":
        return "editing/revision.json"
    if key == "export-qa":
        return rel(root, qa_path(ctx, master_path(ctx))) if v else rel(root, evidence_path(root, key))
    if key == "delivery":
        return "exports/delivery.json"
    if key == "archive":
        return ".film-editor/final-products.json"
    return rel(root, evidence_path(root, key))


def begin(root, key):
    import orchestrate_plan as op
    root = Path(root).resolve()
    out_rel = ledger_output(root, key)
    mine = [t for t in ledger_tasks(root).values() if isinstance(t, dict)
            and re.fullmatch(re.escape(LEDGER_PREFIX + key) + r"(-\d+)?", str(t.get("id")))]
    pending = [t for t in mine if t.get("status") != "done"]
    if pending:
        task = pending[-1]
        pid = task["id"]
        label = _task_label(root, task)
        if label.startswith(("abandoned — reclaimable", "abandoned (yours)", "running (yours)")):
            code, out = op.session_task(root, "reclaim", "--id", pid)
            if code:
                raise PlanBlocked(f"could not reclaim {pid}: {out}")
        elif label.startswith("running (owner cannot"):
            raise PlanBlocked(f"{pid} is running under a session that cannot be checked from here: "
                              f"`python3 scripts/session.py recover --project {root}`")
        else:
            raise PlanBlocked(f"{pid} is {label}: another session is working on it")
        path = op.plan_file_default(root, pid)
        plan = op.load_plan(path) if path.is_file() else None
        if plan is None:
            raise PlanBlocked(f"{pid} has no saved plan; restart the phase with a new id")
        existing = True
    else:
        pid = LEDGER_PREFIX + key + (f"-{len(mine) + 1}" if mine else "")
        tasks = [{"id": key, "title": LABEL[key], "kind": KIND_OF[key], "output": out_rel}]
        plan = op.dispatch(tasks, host="auto", phase=pid)
        plan.update(project=str(root), phase=pid, routing=None, model=None, effort=None)
        op.begin_phase(plan, 1)
        op.save_plan(op.plan_file_default(root, pid), plan)
        existing = False
    state = op.live(plan)
    item = state["items"][key]
    if item["status"] == "pending":
        op.start_item(plan, key, inline=True)
    elif item["status"] == "failed":
        op.start_item(plan, key, retry=True, inline=True)
    return Run(root, key, pid, plan, existing)


class PlanBlocked(Exception):
    pass


def _task_label(root, task):
    import session
    return session.task_view(task, session.environment(), root)[0]


def finish(run, summary, facts, reuse=False):
    """Close the run and the phase in the ledger on the phase's real output (`ledger_output`). The session ledger refuses
    a completion whose output is missing or empty. Its freshness check (output older than the phase) is waived by the
    hand-off itself, not by the director, when the output was there before and unchanged (a paper edit the director wrote,
    a review someone else filled, a phase recorded after the fact): that passes the session's --reuse-evidence, with a
    ledger note, and `reused_existing_evidence` in the hand-off's record, which is written first, for the director."""
    import orchestrate_plan as op
    path = evidence_path(run.root, run.key)
    doc = dict(facts, key=run.key, phase=run.phase_id, at=now(), summary=summary, ledger_output=ledger_criteria(run))
    jsave(path, doc)
    reused = reuse
    try:
        op.finish_item(run.plan, run.key, "done", summary, reuse=reuse)
    except op.PlanError as e:
        if reuse or "predates" not in str(e):
            raise PlanBlocked(f"the ledger refused to close {run.phase_id}: {e}")
        reused = True
        op.finish_item(run.plan, run.key, "done", summary, reuse=True)
    note = ["--note", "output predates the phase: reused as it stood (the hand-off waived the freshness check)"]
    code, out = op.session_task(run.root, "done", "--id", run.phase_id, *(["--reuse-evidence", *note] if reused else []))
    if code and not reused and "predates" in out:
        reused = True
        code, out = op.session_task(run.root, "done", "--id", run.phase_id, "--reuse-evidence", *note)
    if code:
        raise PlanBlocked(f"session refused to close {run.phase_id}: {out}")
    if reused and run.key != "preflight":
        jsave(path, dict(doc, reused_existing_evidence=True))


def ledger_criteria(run):
    item = (run.plan.get("items") or {}).get(run.key) or {}
    return item.get("output")


def fail(run, why):
    """The work did not produce its evidence: the run is failed in the ledger, the phase stays open for the next try."""
    import orchestrate_plan as op
    try:
        op.finish_item(run.plan, run.key, "failed", why[:480])
    except op.PlanError:
        pass


def record_posthoc(ctx, key, label, subject):
    """A phase finished by someone else (a reviewer, the director, an agent) whose live evidence is valid and not yet in
    the ledger: open and close it in one step on that evidence. Never called without a verified label."""
    run = begin(ctx.root, key)
    finish(run, label, {"subject_sha256": subject, "evidence": label, "recorded": "after the fact, on verified evidence"},
           reuse=True)
    return run.phase_id


def recorded(ctx, key, subject):
    rec = jload(evidence_path(ctx.root, key))
    return bool(rec and rec.get("subject_sha256") == subject)


# ---------------------------------------------------------------- lifecycle (lifecycle.py is the authority)

def lifecycle_to(ctx, target, **kw):
    """Walk the production's lifecycle to `target` through lifecycle.transition (its own guards decide)."""
    import lifecycle as L
    import storage as S
    pol = S.load_policy()
    order = {"active": ["editing"], "editing": ["review"], "review": ["approved"]}
    back = {"review": "editing", "approved": "editing"}
    doc = L.load(ctx.root)
    while doc["state"] != target:
        cur = doc["state"]
        if target == "editing" and cur in back:
            step = back[cur]
        elif cur in order and (target in ("review", "approved") or cur == "active"):
            step = order[cur][0]
        else:
            raise L.Refused(f"cannot walk the lifecycle from {cur} to {target}")
        extra = kw if step == target else {}
        if step == "editing" and cur == "approved":
            extra = dict(extra, note="reopened by splice.py run (changes requested)")
        doc, _ = L.transition(ctx.root, step, "splice.py run", pol, **extra)
    return doc["state"]


# ---------------------------------------------------------------- acts: the work of each phase

class Act:
    """What running a phase did: kind done | agent | decision | blocked, and a message."""

    def __init__(self, kind, message, **facts):
        self.kind, self.message, self.facts = kind, message, facts


def run_tool(root, script, *args, timeout=900, env=None):
    cmd = [sys.executable, str(HERE / script), *map(str, args)]
    p = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
                       env=dict(os.environ, **(env or {})))
    return p.returncode, p.stdout, p.stderr


def tail(text, n=6):
    return " | ".join([x for x in text.strip().splitlines() if x.strip()][-n:])


def select_backend(ctx, want):
    import backend_plan
    try:
        disc = backend_plan.discover()
        backend_plan.select(ctx.root, want, disc, backend_plan.load_manifests(),
                            reason="chosen with `splice.py run --backend`; recorded as the production's backend")
    except backend_plan.PlanError as e:
        return str(e)
    update_state(ctx.root, lambda d: d.update(backend=want))
    ctx.backend = want
    ctx.route = "independent" if want in INDEPENDENT else "native"
    return None


def act_preflight(ctx):
    s = sp()
    checks, problems = [], []

    def add(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})
        if not ok:
            problems.append(f"{name}: {detail}")

    doc = ctx.doc
    add("brief", doc and doc.get("complete"), "complete" if doc and doc.get("complete") else "not complete")
    tools = {t: shutil.which(t) for t in ("ffmpeg", "ffprobe")}
    add("tools", all(tools.values()), "ffmpeg and ffprobe found" if all(tools.values())
        else "missing " + ", ".join(t for t, p in tools.items() if not p))
    res = s.resources_of(ctx.root)
    add("storage", not res.get("blocks"), f"{res.get('free_gb', '?')} GB free ({res['tier']})"
        + (f"; {res['override']}" if res.get("override") else ""))
    held = [b for b in s.blockers_of(ctx.root) if "held by another session" in b]
    add("leases", not held, "no other session holds this production" if not held else held[0])
    want = getattr(ctx.opts, "backend", None)
    if want and ctx.backend != want:
        why = select_backend(ctx, want)
        add("backend", why is None, f"{want} recorded as the production's backend" if why is None else why)
    elif ctx.backend:
        import backend_plan
        row = backend_plan.discover().get(ctx.backend)
        usable = ctx.route != "independent" or bool(row and row["status"] == "available")
        add("backend", usable, f"{ctx.backend} recorded" + ("" if usable else f"; not installed here ({', '.join((row or {}).get('missing') or ['it'])})"))
    else:
        add("backend", False, "no backend chosen: `splice.py run --backend fablecut|kdenlive-mlt` records the choice "
                              "(`python3 scripts/backend_plan.py plan` shows what is installed); the hand-off never picks "
                              "an editor silently")
    folders = [g for g in (doc or {}).get("discovered", {}).get("folders", []) if g.get("videos")]
    add("sources", bool(folders), f"{len(folders)} folder(s) with video found" if folders
        else "no video found in the production folder: name the folders with `splice.py answer sources`")
    note = "; ".join(problems)
    if problems:
        update_state(ctx.root, lambda d: d.update(last_preflight={"at": now(), "note": note}))
        return Act("blocked", "the preflight found: " + note, checks=checks, note=note)
    update_state(ctx.root, lambda d: d.update(last_preflight=None))
    facts = dict(ok=True, checks=checks, brief_digest=brief_digest(doc), route=ctx.route, backend=ctx.backend)
    jsave(evidence_path(ctx.root, "preflight"), dict(facts, key="preflight", at=now()))       # the record the phase is read back from
    return Act("done", "preflight passed", **facts)


def act_discovery(ctx):
    folders = [g for g in ctx.doc.get("discovered", {}).get("folders", []) if g.get("videos")]
    confirmed = (ctx.doc["answers"].get("sources") or {}).get("confirmed")
    if confirmed:
        folders = [g for g in folders if g["path"] in confirmed]
    if not folders:
        return Act("blocked", "no folder with video to analyse: name the footage with `splice.py answer sources`")
    out = ctx.root / ".film-editor" / "analysis"
    ran, tables = [], []
    for g in folders:
        src = ctx.root / g["path"]
        dest = out if len(folders) == 1 else out / sp().slug(g["path"])
        code, o, e = run_tool(ctx.root, "analyze_footage.py", src, dest)
        if code:
            return Act("blocked", f"analyze_footage.py failed on {g['path']} (exit {code}): {tail(o + e)}")
        ran.append(g["path"])
        tables.append((g["path"], dest / "catalogue.md"))
    if len(folders) > 1:                                  # the one catalogue the status check reads
        text = "\n\n".join(f"## {p}\n\n{t.read_text()}" for p, t in tables if t.is_file())
        (out / "catalogue.md").write_text(text or "")
    return Act("done", f"analysed {len(ran)} folder(s)", folders=ran)


def choose_style(ctx):
    """(id, source, why): the director's own words, a proposal already in the brief, or the library's top suggestion."""
    import creative_styles as cs
    styles = cs.load_all()
    want = getattr(ctx.opts, "style", None)
    if want:
        cs.get(styles, want)
        return want, "chosen with --style", "the director's explicit choice"
    d = ctx.doc["answers"].get("direction") or {}
    text = (d.get("value") or "").casefold() if d.get("source") == "user" else ""
    for sid, st in styles.items():
        if text and (sid in text or st["name"].casefold() in text):
            return sid, "named by the director", f"'{st['name']}' appears in the director's answer"
    props = d.get("proposals") or sp().propose_styles(ctx.doc)
    top = props[0]
    return top["id"], ("a proposal in the brief" if d.get("proposals") else "the library's top suggestion"), \
        ", ".join(top.get("why") or []) or "a general fit"


def creative_direction_draft(ctx, style, film_type):
    import creative_direction as cd
    import creative_styles as cs
    s = sp()
    st = cs.load_all()[style]
    val = lambda k: s.effective(ctx.doc, k)[0]                      # noqa: E731
    has = s.has_media(ctx.doc)
    menu = cd.suggest(film_type, has=has)
    chosen, left = menu[:3], menu[3:5]
    clips = clip_rows(ctx)
    first = clips[0]["file"] if clips else "the first clip"
    last = clips[-1]["file"] if clips else "the last clip"
    lines = [f"# Creative direction: {ctx.name}", "", f"Film type: {film_type}", "Narration: no", "",
             "<!-- Draft written by `splice.py run` from the brief and the style library (see "
             f"{DIR}/evidence/direction.json). It is a draft: the director approves or edits it. -->", ""]
    sections = {
        "Intention": f"{val('what')}. The protagonist: {val('people')}.",
        "Story spine": f"{val('story')}.",
        "Visual identity": f"editing/art-direction.json, style '{st['name']}' ({st['category']}): {st['summary']}",
        "Musical identity": f"{val('music')}.\n- Never: music that is not cleared for the stated use, or that covers camera sound that carries the story",
        "Sound strategy": "Camera sound is kept (included) unless a recorded decision says otherwise; "
                          f"character of the style: {st['sound'].get('character') or 'natural'}.",
        "Photography opportunities": "none: the first assembly uses the video found" if "photos" not in has
        else "photographs found in the material are held for the beats the footage cannot carry",
        "Motion-graphics opportunities": "none: no graphics in the first assembly; titles follow the approved direction",
        "Geography": "none: no map until a place claim has evidence",
        "Historical context": "none: a personal film makes no historical claim",
        "Editorial rhythm": f"clips in the order discovered, each taken from its start for at most eight seconds (no selection of the strongest moments yet: that is the director's note to give); the style's motion tone is {st['motion']['tone']}",
        "Opening": f"The film opens on {first}.",
        "Ending": f"The film ends on {last}, held.",
        "Platforms": f"{val('platforms')}",
    }
    for name in cd.SECTIONS:
        if name in sections:
            lines += [f"## {name}", sections[name], ""]
    lines += ["## Techniques chosen"] + [f"- {i}: suggested for a {film_type} film by the technique library; used only where the cut earns it"
                                         for i, _ in chosen] + [""]
    lines += ["## Techniques left out"] + [f"- {i}: not used in the first assembly; the material does not call for it"
                                           for i, _ in (left or menu[-1:])] + [""]
    return "\n".join(lines)


def act_direction(ctx):
    import creative_direction as cd
    root = ctx.root
    cdp, art = root / "editing" / "creative-direction.md", root / "editing" / "art-direction.json"
    facts = {}
    if not cdp.is_file():
        film_type = sp().film_type(sp().answer_value(ctx.doc, "what") or "")
        if art.is_file():                      # a style the director (or an earlier run) composed is never overwritten
            style = (jload(art, {}) or {}).get("style")
            sid = (style.get("id") if isinstance(style, dict) else style) or "the director's own"
            source, why = "the existing editing/art-direction.json", "kept as it was; only the written direction is drafted"
        else:
            sid, source, why = choose_style(ctx)
            code, o, e = run_tool(root, "creative_styles.py", "compose", "--style", sid, "--name", ctx.name, "--out", art)
            if code:
                return Act("blocked", f"creative_styles.py compose failed (exit {code}): {tail(o + e)}")
        cdp.parent.mkdir(parents=True, exist_ok=True)
        cdp.write_text(creative_direction_draft(ctx, sid, film_type), encoding="utf-8")
        facts = dict(style=sid, style_source=source, style_why=why, drafted=True)
        update_state(root, lambda d: d.update(style={"id": sid, "source": source, "why": why, "at": now()}))
    problems, info = cd.check(root)
    if problems:
        return Act("agent", "the creative direction is not READY: " + "; ".join(problems[:4]) + ". Edit "
                   "editing/creative-direction.md (never overwritten), then `splice.py run`", problems=problems)
    return Act("done", "creative direction READY", info=info, **facts)


def exact_rate(probe):
    """The clip's frame rate as the exact fraction ffprobe reported (30000/1001, never 30), or None."""
    from fractions import Fraction
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            f = Fraction(str(probe.get(key) or "0/1"))
        except (ValueError, ZeroDivisionError):
            continue
        if f > 0:
            return f
    return None


def clip_rows(ctx):
    """The video clips discovery found, from the catalogue: [{file, path, seconds, fps, size}] in discovery order."""
    base = ctx.root / ".film-editor" / "analysis"
    cats = [base / "catalogue.json"] + sorted(base.glob("*/catalogue.json"))
    rows = []
    for c in cats:
        doc = jload(c)
        if not isinstance(doc, dict):
            continue
        folder = ctx.doc.get("discovered", {}).get("folders", [])
        for clip in doc.get("clips", []):
            probe = clip.get("probe") or {}
            rows.append({"file": clip["file"], "seconds": float(probe.get("duration") or 0), "fps": probe.get("fps"),
                         "rate": exact_rate(probe),
                         "size": probe.get("display_size") or probe.get("coded_size"), "has_audio": bool(probe.get("audio")),
                         "catalogue": c.parent, "folders": folder})
    return rows


def locate(ctx, row):
    """The clip's file under the production, from its discovered folders."""
    for g in row["folders"]:
        p = ctx.root / g["path"] / row["file"]
        if p.is_file():
            return p
    hits = [p for p in ctx.root.rglob(row["file"]) if ".film-editor" not in p.parts]
    return hits[0] if hits else None


def first_assembly(ctx, per_clip=8.0, cap=480.0):
    """A first assembly of the discovered clips in discovery order, each trimmed to at most `per_clip` seconds, as a
    canonical production. A starting point for the director's notes, not an edit with a point of view."""
    rows = clip_rows(ctx)
    clips = [(r, locate(ctx, r)) for r in rows if r["seconds"] > 0]
    clips = [(r, p) for r, p in clips if p]
    if not clips:
        raise ValueError("discovery found no readable video clip")
    from fractions import Fraction
    rates = [r["rate"] or Fraction(25) for r, _ in clips]
    rate = max(set(rates), key=lambda f: (rates.count(f), f))          # the most common exact rate, 29.97 stays 30000/1001
    fps = float(rate)
    width, height = clips[0][0]["size"]
    media, items, frame, total = [], [], 0, 0.0
    for i, (r, p) in enumerate(clips, 1):
        if total >= cap:
            break
        seconds = min(r["seconds"], per_clip, cap - total)
        n = int(seconds * fps)
        if n < 1:
            continue
        mid = f"m{i}"
        media.append({"id": mid, "file": rel(ctx.root, p), "kind": "video", "sha256": sha_file(p)})
        items.append({"id": f"c{i}", "track": "V1", "media": mid, "start_frame": frame, "duration_frames": n,
                      "in_frame": 0, "out_frame": n})                      # frames, not seconds: exact at 30000/1001
        frame += n
        total += n / fps
    return {"name": ctx.name, "width": int(width), "height": int(height), "rate": {"numerator": rate.numerator, "denominator": rate.denominator},
            "tracks": [{"id": "V1", "kind": "video"}, {"id": "V2", "kind": "video"}], "media": media, "clips": items}


def paper_edit_text(ctx, production):
    fps = production["rate"]["numerator"] / production["rate"]["denominator"]
    lines = [f"# Paper edit: {ctx.name}", "",
             "A first assembly written by `splice.py run` from the discovered clips, in the order discovery listed them. "
             "A draft for the director's notes, not a finished story.", ""]
    for n, c in enumerate(production["clips"], 1):
        file = next(m["file"] for m in production["media"] if m["id"] == c["media"])
        t0, t1 = c["start_frame"] / fps, (c["start_frame"] + c["duration_frames"]) / fps
        lines.append(f"{n}. {file}, {t0:.1f}-{t1:.1f} s: camera sound kept")
    return "\n".join(lines) + "\n"


def plan_refusal_message(ctx, report):
    """What `independent_build.py check` refused (backend capability, director requirements, source conform), with each
    reason and the alternatives it offers, so the problem surfaces at plan time and not at the render."""
    rows = []
    for r in report.get("refused", [])[:4]:
        alt = r.get("alternatives")
        rows.append(f"{r['key']}: {r['reason']}" + (f" (alternatives: {'; '.join(map(str, alt))})" if alt else ""))
    return (f"{ctx.backend} or the source conform refuses part of the production: " + " | ".join(rows)
            + ". Change editing/production.json (never overwritten) or give a --conform-spec, then `splice.py run`")


def act_plan(ctx):
    import production_model as pm
    root = ctx.root
    prod = production_path(ctx)
    made = []
    if ctx.route == "independent":
        if not prod.is_file():
            try:
                doc = first_assembly(ctx)
            except ValueError as e:
                return Act("blocked", str(e))
            jsave(prod, doc)
            made.append("editing/production.json")
        problems = production_problems(ctx)
        if problems:
            return Act("agent", "editing/production.json is not valid: " + "; ".join(problems[:4]) + ". Fix it (never "
                       "overwritten), then `splice.py run`", problems=problems)
    pe = root / "editing" / "paper-edit.md"
    if not pe.is_file() and ctx.route == "independent":
        pe.write_text(paper_edit_text(ctx, pm.read_json(prod)), encoding="utf-8")
        made.append("editing/paper-edit.md")
    if not sp().filled(root, "editing/paper-edit.md", "paper-edit.md"):
        return Act("agent", "write the paper edit (stage 6, references/workflow.md): editing/paper-edit.md",
                   made=made)
    if ctx.backend == NATIVE_BACKEND:
        plan = root / "editing" / "plan.json"
        doc = jload(plan)
        if not isinstance(doc, dict) or not isinstance(doc.get("video"), list) or not doc["video"]:
            return Act("agent", "prepare editing/plan.json with the planned native video items, then run splice.py run")
    if problem := check_plan_brief(ctx):
        return Act("agent", problem, made=made)
    if ctx.route == "independent":
        cargs = ["check", "--production", prod, "--sources", root, "--project", root, "--backend", ctx.backend, "--json"]
        if ctx.state.get("conform_spec"):
            cargs += ["--conform-spec", ctx.state["conform_spec"]]
        code, o, e = run_tool(root, "independent_build.py", *cargs)
        try:
            report = json.loads(o)
        except ValueError:
            return Act("agent", f"independent_build.py check could not judge the production (exit {code}): {tail(o + e)}")
        if not report.get("ok"):
            return Act("agent", plan_refusal_message(ctx, report))
        facts = dict(production_sha256=sha_file(prod), paper_edit_sha256=sha_file(pe),
                     evidence=f"paper edit and a production {ctx.backend} accepts ({report['native']} native elements; source conform: "
                             f"{(report.get('conform') or {}).get('needs_conform', 0)} clip(s) conformed)")
        jsave(evidence_path(root, "plan-check"), dict(facts, at=now()))
        return Act("done", "plan ready", made=made, **facts)
    return Act("done", "plan ready", made=made)


def destination_of(ctx):
    text = " ".join(str(sp().effective(ctx.doc, "platforms")[0]).casefold().split())
    return "youtube" if "youtube" in text else "reel" if ("instagram" in text or "reel" in text) else "none"


def outcome_of(record):
    """What a build run did (render-validated, synthetic-tested, draft-validated, failed). `status` is the claim, capped by
    the backend's capability record; a record from before the split has only `status`, which then was the outcome."""
    record = record or {}
    return record.get("outcome") or record.get("status")


def capped_note(record):
    """Why the claim (`status`) is lower than what the run proved, or None: the backend's capability record caps it."""
    import independent_build as ib
    record = record or {}
    proved = ib.OUTCOME_STATUS.get(outcome_of(record))
    status = record.get("status")
    if proved and status and "outcome" in record and status != proved:
        return (f"status {status}, capped by the backend's capability record (the run itself proved {proved})")
    return None


def not_validated_note(result):
    """Why a build record is not a render-validated master, in the run's own words: its outcome, the unverified boundaries
    when that is the reason, the backend's cap when it is only the claim that is lower."""
    if not result:
        return "the build record is missing"
    outcome = outcome_of(result)
    count, first = unverified_note(result)
    why = f"the build's outcome is {outcome}, not render-validated"
    if count:
        why += f": {count} boundary(ies) unverified against the source"
    elif outcome == "render-validated" and not result.get("ok"):
        why += " (the record is not ok)"
    return why


def unverified_note(result):
    """(count, first few 'clip: what') of the picture and sound boundaries the export readback could not prove against the
    source, from a build result; (0, []) when there are none."""
    check = ((result or {}).get("render") or {}).get("conform_check") or {}
    rows = check.get("unverified") or []
    return int(check.get("unverified_count") or len(rows)), [f"{r.get('clip')}: {r.get('what')}" for r in rows[:4]]


def unverified_message(result, name):
    count, first = unverified_note(result)
    head = f"{name} rendered, but independent_build.py's outcome is synthetic-tested, not render-validated: "
    if not count:
        return (head + "no unverified boundary is recorded, so look at its result record for the reason; nothing downstream "
                "may treat it as a master")
    return (head + f"{count} boundary(ies) could not be proved against the source" + (f" ({'; '.join(first)})" if first else "")
            + ". Nothing downstream may treat it as a master. Look at those boundaries; `--conform-spec FILE` (splice.py run "
              "--conform-spec) confirms shots, intentional cross-shot excerpts and between-pictures choices; then `splice.py run`")


def act_build(ctx):
    root = ctx.root
    if ctx.backend == NATIVE_BACKEND:
        n = len(ctx.state["versions"]) + 1
        version, problem = native_evidence(ctx, n)
        if not version:
            return Act("blocked", problem)
        try:
            lifecycle_to(ctx, "editing")
        except Exception as e:                                      # noqa: BLE001  lifecycle.Refused carries the reason
            return Act("blocked", f"the lifecycle refused: {e}")
        update_state(root, lambda d: d["versions"].append(version))
        return Act("done", f"accepted v{n:02d} from the native operator", version=version)
    if ctx.route != "independent":
        return Act("blocked", "the native build is not handled by the hand-off for this backend; record premiere-native")
    prod = production_path(ctx)
    try:
        lifecycle_to(ctx, "editing")
    except Exception as e:                                           # noqa: BLE001  lifecycle.Refused: its reason is the message
        return Act("blocked", f"the lifecycle refused: {e}")
    artifacts = root / ".film-editor" / "independent" / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    before = {p.name for p in artifacts.iterdir()}
    stale = ctx.state.get("building")
    if stale:                                                        # an earlier build was interrupted: keep its folder, build anew
        update_state(root, lambda d: (d["interrupted"].append(dict(stale, found_at=now())), d.update(building=None)))
    update_state(root, lambda d: d.update(building={"started_at": now(), "production_sha256": sha_file(prod),
                                                   "known_folders": sorted(before)}))
    n = len(ctx.state.get("versions", [])) + 1
    name = build_name(ctx, n)
    while (artifacts / f"{name}-{time.strftime('%Y%m%dT%H%M%S')}").exists():   # an earlier try keeps its folder (named to the
        time.sleep(0.25)                                                      # second): a retry in that second waits for the next
    args = ["build", "--production", prod, "--sources", root, "--project", root, "--artifacts", artifacts, "--backend",
            ctx.backend, "--name", name, "--render"]
    if ctx.backend == "kdenlive-mlt":
        args += ["--master", "--destination", destination_of(ctx)]
    if ctx.state.get("conform_spec"):
        args += ["--conform-spec", ctx.state["conform_spec"]]
    code, o, e = run_tool(root, "independent_build.py", *args, timeout=3600)
    update_state(root, lambda d: d.update(building=None))
    pointer = jload(root / ".film-editor" / "independent" / f"{name}.json")
    done_as = outcome_of(pointer)                     # what the run did; pointer["status"] is only the capped claim
    if code == 0 and pointer and done_as == "synthetic-tested":
        return Act("blocked", unverified_message(jload(pointer.get("result") or "", {}), name))
    if code not in (0,) or not pointer or done_as != "render-validated":
        return Act("blocked", f"independent_build.py did not deliver a render-validated build (exit {code}): {tail(o + e)}")
    result_path = Path(pointer["result"])
    result = jload(result_path, {})
    out = Path((result.get("render") or {}).get("output") or "")
    if not out.is_file():
        return Act("blocked", "the build record names no render file")
    master = root / "exports" / f"{ctx.name} v{n:02d}{out.suffix}"
    master.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(out, master)
    editable = editable_project_of((result.get("stage") or {}).get("artifacts") or [])
    stat = master.stat()
    version = {"n": n, "master": rel(root, master), "sha256": sha_file(master), "production_sha256": sha_file(prod),
               "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
               "result": str(result_path), "editable_project": editable, "backend": ctx.backend,
               "built_at": now(), "master_audio": (result.get("render") or {}).get("master_audio", {}).get("status")}
    update_state(root, lambda d: d["versions"].append(version))
    ctx.state = load_state(root)
    capped = capped_note(result)
    return Act("done", f"built v{n:02d}: {version['master']}" + (f" ({capped})" if capped else ""), version=version,
               build_status=result.get("status"), build_outcome=outcome_of(result))


def no_master(ctx, what):
    """A blocked Act when no build is recorded, so no act touches the lifecycle or a file for a master that is not there."""
    v, p = master_ok(ctx)
    if v:
        return None
    why = ((ev_build(ctx)[1] or NATIVE_BUILD) if ctx.route != "independent"
           else "no recorded master is in place (the hand-off builds one first)")
    return Act("blocked", f"{what} needs a built master: {why}")


def act_review(ctx):
    root = ctx.root
    if (blocked := no_master(ctx, "the review")):
        return blocked
    v, p = master_ok(ctx)
    try:
        lifecycle_to(ctx, "review")
    except Exception as e:                                           # noqa: BLE001
        return Act("blocked", f"the lifecycle refused: {e}")
    rec = review_record(ctx)
    import story_review
    old = jload(rec, {}) if rec.is_file() else None
    if rec.is_file() and (not isinstance(old, dict) or old.get("export_sha256") != v["sha256"]
                          or (v.get("native_subject") and old.get("export") != p.name)):
        history = root / "editing" / "review-history"      # a review of an older master is kept, never overwritten
        history.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now().strftime("%Y%m%dT%H%M%S")
        base = f"review-record-{str((old or {}).get('export_sha256', 'unknown'))[:12]}-{stamp}"
        target, k = history / f"{base}.json", 1
        while target.exists():
            k += 1
            target = history / f"{base}-{k}.json"
        shutil.move(str(rec), target)
    if not rec.is_file():
        author = "splice.py run (the editing session)"
        doc = story_review.review_init(p, "", author, project=root)
        jsave(rec, doc)
    return Act("agent", f"an independent review of {v['master']} is needed: a reviewer who is not the author fills "
               "editing/review-record.json (reviewer name, a status and at least one timecode looked at for each of story, "
               f"framing, pacing, title_lifecycle and sound), then `python3 scripts/story_review.py review-check "
               f"editing/review-record.json --export \"{v['master']}\"`; the director's own notes go through `splice.py revise`",
               record=rel(root, rec))


def act_revision(ctx):
    if (blocked := no_master(ctx, "the director's decision")):
        return blocked
    v, _ = master_ok(ctx)
    return Act("decision", f"the director's decision on v{v['n']:02d} is needed: `splice.py revise --none --by NAME --basis "
               "\"their words\"` when there is nothing more to change, or `splice.py revise --note \"what to change\" "
               "--by NAME --basis \"their words\"` to record the notes (they join the requirements ledger), then apply "
               f"them to {'editing/plan.json' if ctx.backend == NATIVE_BACKEND else 'editing/production.json'} "
               "and resume the next Build")


def act_export_qa(ctx):
    root = ctx.root
    if (blocked := no_master(ctx, "the export QA")):
        return blocked
    v, p = master_ok(ctx)
    prod = jload(production_path(ctx), {}) if ctx.route == "independent" else {}
    qa_dir = root / "exports" / "qa"
    qa_dir.mkdir(parents=True, exist_ok=True)
    plat = destination_of(ctx)
    args = ["--platform", plat, "--edition-format", "Guided master", "--edition-version", v["n"]]
    if prod:
        rate = prod["rate"]["numerator"] / prod["rate"]["denominator"]
        frames = max(c["start_frame"] + c["duration_frames"] for c in prod["clips"])
        args += ["--width", prod["width"], "--height", prod["height"], "--fps", f"{rate:.6f}",
                 "--duration", f"{frames / rate:.3f}"]
    q = qa_path(ctx, p)
    # A failed subprocess can leave no report. A private output folder ensures we only inspect this attempt.
    # verify_export binds its own measurements to the input digest before and after the checks.
    with tempfile.TemporaryDirectory(prefix=".export-qa-", dir=qa_dir) as folder:
        staging = Path(folder)
        code, o, e = run_tool(root, "verify_export.py", p, staging, *args)
        qa = jload(staging / q.name)
        problem = export_qa_problem(qa, v["sha256"])
        measured_failure = isinstance(qa, dict) and qa.get("verdict") == "FAIL" and qa.get("sha256") == v["sha256"]
        if (code or problem) and not measured_failure:
            detail = ". ".join(part for part in (problem, tail(o + e)) if part)
            return Act("blocked", f"verify_export.py did not validate the current master (exit {code}): {detail}")
        # Keep measured failures and their sidecars available for diagnosis as well.
        for sidecar in list(staging.iterdir()):
            # On exFAT macOS keeps a file's extended attributes in an AppleDouble "._" companion that moves with
            # the file, so the listed companion is gone by the time its turn comes.
            if sidecar.name != q.name and not sidecar.name.startswith("._"):
                os.replace(sidecar, qa_dir / sidecar.name)
        # The guided retention checkpoint records editions separately. Use the verifier's binding only.
        qa.pop("edition", None)
        qa["measured_by"] = "verify_export.py, run by splice.py run"
        jsave(q, qa)
        if code or problem:
            return Act("blocked", f"{problem or f'export QA failed (exit {code})'}. See {rel(root, q)}")
    ac, ao, ae = run_tool(root, "audio_qa.py", p, "--out", qa_dir, "--platform", plat if plat != "none" else "none")
    # audio_qa.py's findings are advisory here (the loudness and true-peak gate is verify_export's, above; listening is the
    # director's): a non-zero exit is reported with the phase, never a reason to block it
    audio = {"exit": ac, "report": rel(root, qa_dir / f"{Path(p).stem}.audio-qa.json")} if ac == 0 else {"exit": ac, "note": tail(ao + ae)}
    retention = retention_checkpoint(ctx, v, p)
    advice = "" if ac == 0 else f"; audio_qa.py exited {ac} (advisory, for the director's listening): {audio['note'][:200]}"
    return Act("done", f"export QA passed ({qa.get('verdict')}){advice}", qa=rel(root, q), audio_qa=audio, retention=retention)


def editable_project_of(artifacts):
    """The editable project among a build's stage artifacts: the first file independent_inventory.py reads (a .kdenlive
    or .mlt, a FableCut editor/project.json or editor/projects/index.json, also found inside an `editor` folder the
    FableCut adapter lists), else the first artifact as before."""
    import independent_inventory as II
    for a in artifacts:
        path = Path(str(a))
        for cand in (path, path / "project.json", path / "projects" / "index.json"):
            if II.kind_of(cand) and cand.is_file():
                return str(cand)
    return next(iter(artifacts), None)


def version_editable_project(v):
    """A guided edition's editable project, re-derived from its build receipt when the recorded one is not a project the
    inventory reads (editions built before FableCut's editor project was recorded named its plan.json)."""
    import independent_inventory as II
    editable = v.get("editable_project")
    if editable and II.kind_of(editable):
        return editable
    receipt = jload(v.get("result") or "", None) if v.get("result") else None
    derived = editable_project_of(((receipt or {}).get("stage") or {}).get("artifacts") or []) if isinstance(receipt, dict) else None
    return derived if derived and II.kind_of(derived) else editable


def kept_version_numbers(ctx):
    """The guided editions retention must keep whole: the latest, one rollback, the director's final and the edition
    the delivery package names."""
    import cleanup
    versions = ctx.state.get("versions") or []
    numbers = sorted({v["n"] for v in versions if isinstance(v.get("n"), int)}, reverse=True)
    kept = set(numbers[:2])
    doc = cleanup.load_versions(ctx.root) or {}
    for fdoc in (doc.get("films") or {}).values():
        for value in [fdoc.get("final"), *(fdoc.get("approved") or [])] if isinstance(fdoc, dict) else []:
            m = re.fullmatch(r"v(\d+)", str(value or ""))
            if m:
                kept.add(int(m.group(1)))
    package = jload(ctx.root / "exports" / "delivery.json")
    named = package.get("master") if isinstance(package, dict) else None
    for v in versions:
        if named and v.get("master") == named:
            kept.add(v["n"])
    return kept


def independent_retention_proof(ctx):
    """Dependency proof for applying retention on the independent route, read-only. Retention may hold only edition
    renders: the proof fails closed unless the storage engine verified every project's dependencies with no missing
    media, every guided edition's editable project is inventoried (independent_inventory.py) with its build receipt on
    disk, no candidate is an editable project, editable source, build receipt or delivery reference, nothing a kept
    edition (latest, rollback, final, delivered) relies on is a candidate, and the reversible hold store is readable.
    Returns {ok, blockers, protected, candidates: {path: sha256}} where candidates are the only files a hold may move."""
    import cleanup
    import independent_inventory as II
    import storage_plan as SP
    root = ctx.root
    blockers, protected = [], {}

    def protect(path, why):
        for key in cleanup.keys_of(path):
            protected.setdefault(key, why)

    try:
        rep = SP.retention_report(root)
    except (SP.Refused, ValueError, OSError) as e:
        return dict(ok=False, blockers=[f"the storage engine could not report: {e}"], protected=0, candidates={})
    blockers += [f"storage engine: {b}" for b in rep.get("dependency_blockers") or []]
    for project, missing in sorted((rep.get("missing_media") or {}).items()):
        blockers.append(f"{project} references {len(missing)} missing file(s), first {missing[0]}")
    if not ctx.state.get("versions"):
        blockers.append("no guided edition is on record")
    kept = kept_version_numbers(ctx)
    for v in ctx.state.get("versions") or []:
        tag = f"v{v['n']:02d}"
        editable = version_editable_project(v)
        if not editable:
            blockers.append(f"{tag} has no editable project on record")
        else:
            try:
                report = II.inventory(editable)
            except (II.InventoryError, OSError) as e:
                blockers.append(f"{tag} editable project cannot be inventoried: {e}")
            else:
                protect(editable, f"{tag} editable project")
                for ref in report["references"]:
                    protect(ref["path"], f"{tag} editable source")
                if report["missing"]:
                    blockers.append(f"{tag} editable project references {len(report['missing'])} missing file(s), "
                                    f"first {report['missing'][0]}")
        receipt = Path(v.get("result") or "")
        if not v.get("result") or not receipt.is_file():
            blockers.append(f"{tag} build receipt is missing")
        else:
            protect(receipt, f"{tag} build receipt")
        if v["n"] in kept and v.get("master"):
            protect(root / v["master"], f"{tag} kept edition")
    prod = jload(production_path(ctx))
    for clip in (prod.get("clips") or []) if isinstance(prod, dict) else []:
        src = clip.get("src") if isinstance(clip, dict) else None
        if isinstance(src, str) and src:
            protect(Path(src) if Path(src).is_absolute() else root / src, "editable source")
    package = root / "exports" / "delivery.json"
    if package.exists():
        rels, folders, parsed = cleanup.delivery_paths(root, {})
        if not parsed:
            blockers.append("exports/delivery.json cannot be read: its references are unknown")
        for r in rels | folders:
            protect(root / r, "delivery reference")
    holding = root / SP.HOLDING
    if holding.is_symlink() or (holding.exists() and not holding.is_dir()):
        blockers.append(f"{SP.HOLDING} is not a real folder: holds would not be reversible")
    elif (holding / "manifest.json").exists():
        try:
            json.loads((holding / "manifest.json").read_text())
        except (OSError, ValueError) as e:
            blockers.append(f"the retention hold manifest cannot be read, so restore is unproven: {e}")
    candidates = {}
    for c in rep.get("candidates") or []:
        path = root / c["path"]
        hit = next((protected[k] for k in cleanup.keys_of(path) if k in protected), None)
        if hit:
            blockers.append(f"candidate {c['path']} is a {hit}")
        elif path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
            blockers.append(f"candidate {c['path']} is not a regular file inside the production")
        else:
            candidates[c["path"]] = SP.digest_file(path)
    return dict(ok=not blockers, blockers=blockers, protected=len(protected), candidates=candidates if not blockers else {})


def retention_checkpoint(ctx, v, master):
    """Record the validated edition and report retention candidates for guided backends. The independent route applies
    a requested hold only on a passing independent_retention_proof, and only to the candidates (path and digest) the
    proof checked; the native route stays report-only."""
    import native_retention
    import retention
    out = {"at": now(), "trigger": "export-qa", "version": v["n"]}
    try:
        mode = native_retention.resolve_mode(ctx.root, "apply" if getattr(ctx, "mode", None) == "autopilot"
                                             else "report" if getattr(ctx, "mode", None) else "auto")
        retention.validate(ctx.root, None, f"v{v['n']:02d}", master, "splice.py run", auto_hold=False)
        independent = getattr(ctx, "route", None) == "independent"
        native = getattr(ctx, "backend", None) == NATIVE_BACKEND
        proof = independent_retention_proof(ctx) if independent else None
        if independent:
            apply = mode == "apply" and proof["ok"]
            res = retention.checkpoint(ctx.root, apply, limit=100, only=proof["candidates"] if apply else None)
            out.update(res, mode="apply" if apply else "report", requested_mode=mode,
                       dependency_proof={"ok": proof["ok"], "protected": proof["protected"],
                                         "blockers": proof["blockers"][:20]})
            if not proof["ok"]:
                out["blockers"] = [f"independent retention requires verified project dependencies: {proof['blockers'][0]}",
                                   *out.get("blockers", [])]
        else:
            res = retention.checkpoint(ctx.root, mode == "apply" and not native, limit=100)
            out.update(res, mode="report" if native else mode)
        if native:
            out["blockers"] = ["guided Premiere retention is report-only", *out.get("blockers", [])]
    except Exception as e:                                           # noqa: BLE001  a checkpoint never ends the phase
        out.update(mode="report", refused=f"{type(e).__name__}: {e}", candidates=0, held=0)
    jsave(ctx.root / ".film-editor" / "retention" / "files-last.json", out)
    return out


def act_delivery(ctx):
    root = ctx.root
    if (blocked := no_master(ctx, "the delivery package")):
        return blocked
    v, _ = master_ok(ctx)
    editable = v.get("editable_project") if v.get("backend") == "kdenlive-mlt" else None   # delivery.py: Kdenlive only
    deliverable = (f'"premiere_project": "{v["premiere_project"]}"' if v.get("premiere_project") else
                   f'"editable_project": "{rel(root, editable)}"' if editable else None)
    return Act("agent", "assemble the delivery package for this master: `python3 scripts/delivery.py template --project "
               f"{root}` prints exports/delivery.json to fill in (platform exports with their QA records, thumbnail or "
               "cover with options and safe-area sidecars, title, description and credits, the independent creative review "
               f"record, factual integrity, \"stage\": \"definitive\"" + (f"; use {deliverable}" if deliverable else "") +
               f"), then `python3 scripts/delivery.py check --project {root}` until it is ok")


def record_final_version(root, n, by):
    """versions.json `final`: the approved version the archive manifest names (`approved_version`), recorded under the same
    lock every other writer of versions.json uses."""
    import cleanup
    with cleanup.versions_locked(root):
        doc = cleanup.load_versions(root) or {"schema": cleanup.SCHEMA, "kind": cleanup.VERSIONS_KIND, "films": {}}
        fdoc = doc["films"].setdefault("*", {})
        fdoc["final"] = f"v{n:02d}"
        fdoc.setdefault("history", []).append({"at": now(), "operation": "handoff-final", "version": f"v{n:02d}", "by": by})
        cleanup.L.write_atomic(root / cleanup.VERSIONS_FILE, doc)


def act_archive(ctx):
    import cleanup
    import lifecycle as L
    import storage as S
    root = ctx.root
    if (blocked := no_master(ctx, "the archive")):
        return blocked
    to = getattr(ctx.opts, "archive_to", None) or ctx.state.get("archive_to")
    if not to:
        return Act("decision", "name a local folder for the final-products archive: `splice.py run --archive-to DIR` "
                   "(a folder outside the production; the originals and the production stay where they are, nothing is "
                   "deleted, and no drive is chosen for you)")
    final, why = approval_valid(ctx, "final")
    if not final:
        return Act("blocked", f"the final film is not approved ({why})")
    pol = S.load_policy()
    try:
        if L.load(root)["state"] != "approved":
            lifecycle_to(ctx, "approved", approved_by=final["by"], deliverables=[ctx.name])
        record_final_version(root, master_ok(ctx)[0]["n"], final["by"])
        report = cleanup.archive_products(root, to=Path(to).expanduser(), apply=True, pol=pol)
    except (L.Refused, cleanup.Refused) as e:
        return Act("blocked", f"the archive was refused: {e}")
    update_state(root, lambda d: d.update(archive_to=str(Path(to).expanduser().resolve())))
    try:
        import creative_direction
        creative_direction.record(root, ctx.name)                # the style history, at delivery
        recorded = True
    except (SystemExit, Exception):                              # noqa: BLE001  a refusal here never undoes the archive
        recorded = False
    return Act("done", f"archived {report['file_count']} final-product file(s) in {report['destination']}",
               archive=dict(destination=report["destination"], files=report["file_count"], bytes=report["total_bytes"],
                            verified=report.get("verified")), style_history_recorded=recorded)


ACTS = {"preflight": act_preflight, "discovery": act_discovery, "direction": act_direction, "plan": act_plan,
        "build": act_build, "review": act_review, "revision": act_revision, "export-qa": act_export_qa,
        "delivery": act_delivery, "archive": act_archive}
def precheck(ctx, key):
    """A decision or prerequisite that only a person supplies, found before a ledger phase is opened for nothing."""
    if key == "preflight" and ctx.backend is None and not getattr(ctx.opts, "backend", None):
        return Act("decision", "choose the editor first: `splice.py run --backend kdenlive-mlt` (or fablecut) records it; "
                   "`python3 scripts/backend_plan.py plan` shows what is installed. The hand-off never picks an editor silently")
    if key == "build" and ctx.backend == NATIVE_BACKEND:
        n = len(ctx.state["versions"]) + 1
        version, problem = native_evidence(ctx, n)
        if not version:
            return Act("blocked", f"{NATIVE_BUILD}. {problem}. {native_commands(ctx, n)}")
    if key == "archive" and not (getattr(ctx.opts, "archive_to", None) or ctx.state.get("archive_to")):
        return Act("decision", "name a local folder for the final-products archive: `splice.py run --archive-to DIR` "
                   "(a folder outside the production; the originals and the production stay where they are, nothing is "
                   "deleted, and no drive is chosen for you)")
    return None


# The phases `splice.py run` does itself. The others (review, revision, delivery) are a person's or an agent's: run reports
# them as the one next action and records them on their evidence, and a native Premiere build is never run from here.
AUTO = {"preflight", "discovery", "direction", "plan", "build", "export-qa", "archive"}


# ---------------------------------------------------------------- the picture: phases, approvals, the one next action

def snapshot(root, doc=None, opts=None):
    """Every phase's live evidence and approvals, the interrupted ledger phases, and the one next action. Reads only."""
    ctx = context(root, doc, opts)
    gates = points_of(ctx.mode)
    phases, stop, first_open = [], None, None
    for key in KEYS:
        label, note, subject = EVIDENCE[key](ctx) if (ctx.doc or key == "preflight") else (None, None, None)
        awaiting = []
        if label:
            for pt in gates.get(key, []):
                ok, why = approval_valid(ctx, pt)
                if not ok:
                    awaiting.append({"point": pt, "label": POINT_LABEL[pt], "why": why})
        row = {"key": key, "label": LABEL[key], "done": bool(label) and not awaiting, "evidence": label, "note": note,
               "awaiting": awaiting, "subject": subject}
        if first_open is not None and row["done"]:        # the chain is in order: work after an open phase rests on it
            row["done"] = False
            row["note"] = row["note"] or f"waits for {first_open['label'].lower()}, which is not done"
        phases.append(row)
        if first_open is None and not row["done"]:
            first_open = row
    interrupted = []
    try:
        have = {r["key"] for r in phases if r["evidence"]}             # an open phase whose evidence is in place is complete and
        for t, view, why in open_ledger(ctx.root):                     # only waits for the director's approval: not interrupted
            if key_of_task(t["id"]) not in have:
                interrupted.append({"id": t["id"], "phase": key_of_task(t["id"]), "state": view, "why": why})
    except Exception:                                              # noqa: BLE001  status never fails on the ledger
        pass
    return dict(ctx=ctx, phases=phases, open=first_open, interrupted=interrupted)


def next_action(snap, root):
    ctx = snap["ctx"]
    root = Path(root)
    step = snap["open"]
    if not ctx.doc or not ctx.doc.get("complete"):
        return f"answer the next brief question: splice.py start --project {root}"
    for i in snap["interrupted"]:
        if i["state"].startswith("running") and "yours" not in i["state"] and "cannot" not in i["state"]:
            return f"{i['id']} is running in another live session: wait for it, or `python3 scripts/session.py recover --project {root}`"
    if step is None:
        return f"every phase has its evidence and every approval is recorded: the film is delivered and archived"
    key = step["key"]
    if step["evidence"] and step["awaiting"]:
        a = step["awaiting"][0]
        what = f"the {step['label'].lower()} is done and waits for the director's approval of {a['label']}"
        fp = fingerprint(ctx, a["point"])
        return (f"{what}: record it with `splice.py approve {a['point']} --by NAME --basis \"their words\" "
                + (f"--confirm {fp} " if fp else "") + f"--project {root}` (" + a["why"] + ")")
    resume = [i for i in snap["interrupted"] if i["phase"] == key]
    if resume:
        return (f"resume the interrupted {step['label'].lower()} phase from the ledger: splice.py run --project {root}"
                + (f" ({step['note']})" if step["note"] else ""))
    if key == "preflight" and ctx.backend is None:
        return (f"choose the editor: `splice.py run --backend kdenlive-mlt --project {root}` (or fablecut; "
                f"`python3 scripts/backend_plan.py plan --production editing/production.json` shows what is installed)")
    if key in AUTO and not (key == "build" and ctx.route != "independent"):
        extra = " --archive-to DIR" if key == "archive" and not (ctx.state.get("archive_to")) else ""
        return f"{step['label'].lower()}: splice.py run --project {root}{extra}" + (f" ({step['note']})" if step["note"] else "")
    hint = ACT_HINT(ctx, key)
    return hint + (f" ({step['note']})" if step["note"] else "")


def ACT_HINT(ctx, key):
    """The instruction an agent-owned phase carries, without running anything."""
    if key == "review":
        return ("an independent reviewer (not the author) fills editing/review-record.json for the current master "
                "(`splice.py run` prepares it); then `splice.py run`")
    if key == "revision":
        return ("the director decides: `splice.py revise --none --by NAME --basis \"their words\"` when nothing more should "
                "change, or `splice.py revise --note \"...\" --by NAME --basis \"their words\"`")
    if key == "delivery":
        return ("assemble exports/delivery.json (`python3 scripts/delivery.py template --project ROOT`) until "
                "`python3 scripts/delivery.py check --project ROOT` is ok; then `splice.py run`")
    if key == "build":
        if ctx.backend == NATIVE_BACKEND:
            n = len(ctx.state["versions"]) + 1
            version, _ = native_evidence(ctx, n)
            if version:
                return native_adoption_hint(ctx, native_paths(ctx, n))
            return native_commands(ctx, n)
        return "record the supported `premiere-native` backend before guided Build"
    if key in ("direction", "plan"):
        return f"finish the {LABEL[key].lower()}, then `splice.py run`"
    return f"{LABEL[key].lower()}: splice.py run"


# ---------------------------------------------------------------- run

def run_lock_path(root):
    return Path(root) / DIR / "run.lock"


def acquire_run(root):
    """One `splice.py run` per production at a time. Two runs from one harness session are both "yours" to the ledger, so
    the second would reclaim the first's running phase and start another build: the run lock refuses it while its holder
    (recorded with pid and start time, checked the way session checks a lease holder) is alive. A holder that is gone
    (killed) is taken over. Returns (True, None) or (False, why)."""
    import session
    path = run_lock_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    me = os.getpid()
    with session.locked(path):
        held = jload(path)
        if isinstance(held, dict) and held.get("pid") not in (None, me) and session.alive(held):
            who = (f"started {held['pid_started']}" if held.get("pid_started")
                   else f"start time unknown, command line: {held.get('command') or 'not recorded'}")
            return False, (f"another `splice.py run` (pid {held['pid']}, {who}; took the lock {held.get('at')}) is working "
                           "on this production: wait for it to finish, or stop it, then run again. Two runs at once would "
                           "reclaim each other's phase and start a second build")
        info = session.proc(me) or (None, None, None)
        jsave(path, {"pid": me, "pid_started": info[1], "command": info[2] or " ".join(sys.argv), "at": now()})
    return True, None


def release_run(root):
    import session
    path = run_lock_path(root)
    with session.locked(path):
        held = jload(path)
        if isinstance(held, dict) and held.get("pid") == os.getpid():
            path.unlink(missing_ok=True)


def run(root, opts=None, dry_run=False, max_phases=None):
    """Advance the production through the chain (one run at a time: see acquire_run)."""
    root = Path(root).resolve()
    if dry_run:
        return _run(root, opts, dry_run, max_phases)
    ok, why = acquire_run(root)
    if not ok:
        return dict(steps=[], stopped="blocked", message=why, next=why, phases=[])
    try:
        return _run(root, opts, dry_run, max_phases)
    finally:
        release_run(root)


def _run(root, opts=None, dry_run=False, max_phases=None):
    """Advance the production through the chain until an approval, a person's step, a blocker or the end.
    Returns {steps, stopped, next, phases}: `steps` is what ran (each with its evidence), `stopped` why it stopped."""
    root = Path(root).resolve()
    s = sp()
    steps = []
    try:
        doc = s.load_or_refuse(root)
    except SystemExit as e:
        return dict(steps=steps, stopped="blocked", message=str(e), next=str(e), phases=[])
    if doc is None or not doc.get("complete"):
        snap = snapshot(root, doc, opts)
        return dict(steps=steps, stopped="brief", message="the brief is not complete: the brief drives the chain",
                    next=next_action(snap, root), phases=public(snap))
    if not dry_run:
        update_state(root, lambda d: None)
        ok, msg = ensure_lease(root)
        if not ok:
            snap = snapshot(root, doc, opts)
            return dict(steps=steps, stopped="blocked", message=msg, next=msg, phases=public(snap))
        if getattr(opts, "archive_to", None):
            update_state(root, lambda d: d.update(archive_to=str(Path(opts.archive_to).expanduser().resolve())))
        spec = getattr(opts, "conform_spec", None)
        if spec:
            spec_path = Path(spec).expanduser().resolve()
            if not spec_path.is_file():
                msg = f"--conform-spec {spec}: no such file"
                return dict(steps=steps, stopped="blocked", message=msg, next=msg, phases=[])
            update_state(root, lambda d: d.update(conform_spec=str(spec_path)))
        keep = context(root, doc, opts).mode
        update_state(root, lambda d: d.update(strictest_mode=keep))                 # the strictest mode this production ran under
    ran = 0
    while True:
        snap = snapshot(root, doc, opts)
        ctx = snap["ctx"]
        if not dry_run:                                               # phases finished by someone else enter the ledger on their evidence
            for row in snap["phases"]:                                # in order, and only phases that are done: evidence valid,
                if row["done"] and row["subject"] and not recorded(ctx, row["key"], row["subject"]) \
                        and row["key"] != "preflight":                    # every approval satisfied, every earlier phase done
                    try:
                        record_posthoc(ctx, row["key"], row["evidence"], row["subject"])
                        steps.append(dict(phase=row["key"], did="recorded in the ledger on its evidence", evidence=row["evidence"]))
                    except (PlanBlocked, Exception) as e:             # noqa: BLE001  reported, never hides the phase
                        steps.append(dict(phase=row["key"], did=f"could not be recorded in the ledger: {e}", evidence=row["evidence"]))
        step = snap["open"]
        if step is None:
            return finish_report(root, doc, opts, steps, "complete", "every phase is done and approved")
        if step["evidence"] and step["awaiting"]:
            return finish_report(root, doc, opts, steps, "approval",
                                 f"waiting for the director's approval of {step['awaiting'][0]['label']}")
        key = step["key"]
        interrupted = [i for i in snap["interrupted"] if i["phase"] == key]
        if dry_run:
            return finish_report(root, doc, opts, steps, "dry-run", f"next phase: {step['label']}")
        if key not in AUTO or (key == "build" and ctx.backend not in (*INDEPENDENT, NATIVE_BACKEND)):
            act = ACTS[key](ctx) if (key in ("review", "revision", "delivery") or key == "build") and ctx.doc \
                else Act("agent", ACT_HINT(ctx, key))
            return finish_report(root, doc, opts, steps, act.kind, act.message)
        if max_phases is not None and ran >= max_phases:
            return finish_report(root, doc, opts, steps, "limit", f"stopped after {ran} phase(s) as asked")
        pre = precheck(ctx, key)
        if pre:
            return finish_report(root, doc, opts, steps, pre.kind, pre.message)
        try:
            r = begin(root, key)
        except PlanBlocked as e:
            return finish_report(root, doc, opts, steps, "blocked", str(e))
        except Exception as e:                                        # noqa: BLE001  the ledger refused: say what it said
            return finish_report(root, doc, opts, steps, "blocked", f"the session ledger refused the {step['label']} phase: {e}")
        act = ACTS[key](ctx)
        ran += 1
        if act.kind != "done":
            fail(r, act.message)
            return finish_report(root, doc, opts, steps, act.kind, act.message)
        ctx2 = context(root, load_doc(root), opts)
        label, note, subject = ev_archive(ctx2, full=True) if key == "archive" else EVIDENCE[key](ctx2)
        if not label:                                                 # the script says it finished; the evidence says otherwise
            why = f"{step['label']} reported success but its evidence is not there ({note or 'nothing to read back'})"
            fail(r, why)
            return finish_report(root, doc, opts, steps, "blocked", why)
        owed = [pt for pt in points_of(ctx2.mode).get(key, []) if not approval_valid(ctx2, pt)[0]]
        if owed:                                                      # done, but not the director's yet: the ledger phase stays open
            steps.append(dict(phase=key, did=act.message, evidence=label, resumed=bool(interrupted),
                              awaiting=POINT_LABEL[owed[0]]))
            return finish_report(root, doc, opts, steps, "approval",
                                 f"waiting for the director's approval of {POINT_LABEL[owed[0]]}")
        try:
            finish(r, label, dict(act.facts, subject_sha256=subject, evidence=label, resumed=bool(interrupted)))
        except Exception as e:                                        # noqa: BLE001
            return finish_report(root, doc, opts, steps, "blocked", f"the ledger refused to close {step['label']}: {e}")
        steps.append(dict(phase=key, did=act.message, evidence=label, resumed=bool(interrupted)))
        doc = load_doc(root) or doc


def load_doc(root):
    try:
        return sp().load_brief(root)
    except sp().BriefUnreadable:
        return None


def public(snap):
    return [{k: row[k] for k in ("key", "label", "done", "evidence", "note", "awaiting")} for row in snap["phases"]]


def finish_report(root, doc, opts, steps, stopped, message):
    snap = snapshot(root, load_doc(root) or doc, opts)
    return dict(steps=steps, stopped=stopped, message=message, next=next_action(snap, root), phases=public(snap),
                mode=snap["ctx"].mode, route=snap["ctx"].route)


# ---------------------------------------------------------------- revise (the director's decision on the current master)

def revise(root, none, note, by, basis, kind="other"):
    """Record the director's decision on the current master: nothing more to change, or notes (added to the requirements
    ledger by intent.py, never deleted) that open a new round. Needs the master's independent review first."""
    root = Path(root).resolve()
    ctx = context(root)
    v, _ = master_ok(ctx)
    if not v:
        raise SystemExit("there is no current master to give notes on: `splice.py run` builds one")
    review, why, _ = ev_review(ctx)
    if not review:
        raise SystemExit(f"the independent review of v{v['n']:02d} comes first ({why or 'no valid review record yet'})")
    if bool(none) == bool(note):
        raise SystemExit("give exactly one of --none (nothing more to change) or --note TEXT (what to change)")
    if not (by or "").strip() or len((basis or "").strip()) < 8:
        raise SystemExit("--by NAME and --basis (the director's words) are required")
    doc = revision_doc(ctx) or {"rounds": []}
    rounds = doc.setdefault("rounds", [])
    entry = {"round": len(rounds) + 1, "master": v["master"], "master_sha256": v["sha256"], "version": v["n"], "by": by.strip(),
             "basis": basis.strip(), "at": now(), "outcome": "none-requested" if none else "changes-requested"}
    if note:
        code, o, e = run_tool(root, "intent.py", "add", "--project", root, "--kind", kind, "--text", note, "--said-by", by.strip(),
                              "--source", f"revision round {entry['round']} on v{v['n']:02d}")
        if code:
            raise SystemExit(f"intent.py refused the note (exit {code}): {tail(o + e)}")
        entry["note"] = note
        entry["recorded_in"] = "editing/brief.json requirements ledger"
    rounds.append(entry)
    jsave(root / "editing" / "revision.json", doc)
    return entry
