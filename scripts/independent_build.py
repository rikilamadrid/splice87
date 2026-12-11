#!/usr/bin/env python3
"""Build a production on an independent backend (FableCut or Kdenlive/MLT) from the canonical production model.

  independent_build.py import --production P.json --result RESULT.json --out REVISED.json
      read the saved FableCut project back into a canonical revision: only mapped fields (clip timing and trims,
      title text/position/size/colour/timing, SFX timing and gain) on the frame grid; anything else refuses it.
  independent_build.py check --production P.json --sources DIR [--backend B] [--variant V]
      capability negotiation only: which elements the backend represents natively, which it refuses and why.
      Runs no program.
  independent_build.py build --production P.json --sources DIR --project PROJ --artifacts DIR [--backend B]
                             [--variant V] [--name N] [--render] [--fablecut-app DIR] [--melt PATH]
                             [--proxies DIR [--proxy-height H] [--proxy-gop N]]
                             [--master [--destination youtube|reel|square|none] [--target LUFS] [--tp dBTP]
                              [--short-term-max LUFS] [--limiter] [--bitrate 192k]]
      construct the editable project (FableCut: import, save, restart, reopen, read back; MLT: write the
      .kdenlive project and read it back), then optionally render it. Each step runs as its own measured
      process with a build receipt (build_receipt /2). The result record goes to ARTIFACTS/<name>.result.json
      and a pointer to PROJ/.film-editor/independent/<name>.json.

The backend is never chosen silently: --backend, or the choice recorded by `backend_plan.py select`. When both
are given they must agree (a migration is a `backend_plan.py select --change-reason` decision). Elements the
backend cannot represent stop the build before anything is written; nothing is dropped.

Source conform (source_conform.py) runs by default on every video clip before anything is written: exact picture
boundaries come from the decoded stream (stream origins, VFR, mixed rates, trims between pictures), an ambiguous or
retimed range is refused with its evidence, and a clip whose source needs it is built from a conformed constant-rate
segment instead of the raw file. After --render the export is read back: the first and last intended picture of every clip
and the audio offset are checked against the source, and a mismatch fails the build. --conform off records that none of
this ran; --conform-spec FILE carries confirmed shots, intentional cross-shot excerpts (with their reason) and explicit
between-pictures choices per clip. Drafts from --proxies are not conformed (recorded as such).

--proxies DIR (FableCut only) stages the editor with constant-frame-rate proxies of the camera video (made by
proxies.py, kept in DIR keyed by source sha256) so editing and draft exports are practical. The canonical
production is unchanged and the result record says "media": "proxy" with the source->proxy mapping. A proxy is
never a master: the MLT path refuses --proxies, and final renders read the original media.

--master (Kdenlive/MLT with --render only) adds the final audio step after the render check, as its own measured
process (audio_master.py): one static gain to the destination's loudness target, reduced rather than limited when
true peak would pass the ceiling (--limiter opts in to a reported limiter), video copied bit-exact, the delivered
file measured again. The unmastered render stays as <name>.unmastered.mp4; the mastered <name>.mp4 is the deliverable
and <name>.master.json its record. Exit codes: 0 ok, 1 build or verification failed, 2 usage, 3 unsupported (with
the reason), 6 mastered and delivered but the measured loudness or true peak is outside the destination's range."""

import argparse
import math
import hashlib
import json
import os
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import build_receipt  # noqa: E402
import production_model as pm  # noqa: E402
import source_conform  # noqa: E402
import backend_plan  # noqa: E402
from backend_plan import PlanError, read_choice  # noqa: E402
import backends  # noqa: E402
import licences  # noqa: E402
from backends import Unsupported, safety  # noqa: E402

BACKENDS = ("fablecut", "kdenlive-mlt")
NATIVE = (None, "native", "native-parametric")
# Renderer detection lives in build_receipt so every gated entrypoint uses the same workload identities.
RENDER_GATE = {"min_free_pct": 15, "timeout_s": 600, "poll_s": 5.0}


def adapter(backend):
    if backend == "fablecut":
        from backends import fablecut as mod
    else:
        from backends import kdenlive_mlt as mod
    return mod


def resolve_backend(requested, project, rendering=False):
    """(backend, None) or (None, reason). Explicit choices only; a disagreement is refused, never migrated.
    A production that already has Premiere work counts as Premiere's even before anything is recorded.
    The recorded editor's listed renderers (FableCut's: Kdenlive/MLT) may build it when `rendering`."""
    try:
        recorded = read_choice(project) if project else None
        if recorded is None and project:
            recorded = backend_plan.implied_choice(project)
    except PlanError as e:
        return None, str(e)
    backend = requested or (recorded or {}).get("backend")
    if backend is None:
        return None, ("no backend chosen: pass --backend fablecut|kdenlive-mlt, or record one with "
                      "`backend_plan.py select`")
    if requested and recorded:
        why = backend_plan.refusal(recorded, requested, rendering)
        if why:
            return None, why
    if backend not in BACKENDS:
        return None, f"{backend} is not an independent backend (this command builds {', '.join(BACKENDS)})"
    return backend, None


# What each outcome of this command proves, in the one status vocabulary (backends.TECHNICAL_STATUS). `outcome`
# keeps the words this command always printed. A draft from proxies is not a validated master, so it earns only
# the staging word; a failed run is capped at "implemented".
OUTCOME_STATUS = {"synthetic-tested": "synthetic-tested", "draft-validated": "synthetic-tested",
                  "render-validated": "render-validated", "failed": backends.FAILED_CEILING}


def run_status(outcome, backend, manifests=None):
    """The status of a build record: what the run proved, never more than the backend's own capability record
    supports. -> (status, basis)."""
    manifests = manifests if manifests is not None else backend_plan.load_manifests()
    evidence = OUTCOME_STATUS[outcome]
    ceiling = backend_plan._overall(manifests[backend]) if backend in manifests else backends.LOWEST
    return backends.weakest(evidence, ceiling), "run-evidence"


def load_result(path):
    """A persisted build result with an explicit status. An older record that has none loads at the lowest status
    (never upgraded) and one that used the old `draft-validated` word loads as the staging word."""
    record = json.loads(Path(path).read_text())
    outcome = record.get("outcome") or record.get("status")
    if outcome in OUTCOME_STATUS and "outcome" not in record:
        record["outcome"] = outcome
    return backends.normalize_record(record, str(path))


def negotiate(production, backend, variant="default", sources=None):
    """Per element: native (the backend represents it as an editable element), or refused with its reason.
    Elements marked as rendered overlays (editability other than native) are counted apart, never as native."""
    mod = adapter(backend)
    rows = pm.elements(production, variant)
    native, overlays, refused, skipped = [], [], [], []
    for row in rows:
        if row["section"] == "sections":
            continue
        decision = mod.plan(row)
        if isinstance(decision, Unsupported):
            refused.append({"key": row["key"], "reason": decision.reason, "alternatives": list(decision.alternatives)})
        elif decision.get("skipped"):
            skipped.append({"key": row["key"], "reason": decision["skipped"]})
        elif row["element"].get("editability") in NATIVE:
            native.append(row["key"])
        else:
            overlays.append(row["key"])
    if sources is not None and not refused:      # whole-plan checks: media kinds, digests, source windows
        compiled = mod.compile_plan(production, sources, variant)
        if isinstance(compiled, Unsupported):
            key, _, reason = compiled.reason.partition(": ")
            refused.append({"key": key if reason else None, "reason": reason or compiled.reason,
                            "alternatives": list(compiled.alternatives)})
    fonts = sorted({r["element"]["font"] for r in rows if isinstance(r["element"].get("font"), str)})
    missing = [f for f in fonts if not font_installed(f)]
    warnings = [f"font {f!r} is not installed: the renderer substitutes another face" for f in missing]
    return {"backend": backend, "variant": variant,
            "elements": len(native) + len(overlays) + len(refused) + len(skipped), "native": len(native),
            "overlays": overlays, "refused": refused, "skipped": skipped, "warnings": warnings, "ok": not refused}


FONT_DIRS = (Path("/System/Library/Fonts"), Path("/Library/Fonts"), Path.home() / "Library/Fonts",
             Path("/usr/share/fonts"), Path.home() / ".local/share/fonts")


def font_installed(family):
    """A font file whose name carries the family (file names only; runs no program). Unknown is reported missing."""
    key = family.lower().replace(" ", "")
    for folder in FONT_DIRS:
        if folder.is_dir():
            for f in folder.rglob("*"):
                stem = f.stem.lower().replace(" ", "")
                if f.suffix.lower() in (".ttf", ".otf", ".ttc", ".dfont") and stem.startswith(key):
                    rest = stem[len(key):].lstrip("-_")
                    if not rest or not rest[0].isalpha() or rest.startswith(STYLE_WORDS):
                        return True
    return False


STYLE_WORDS = ("regular", "bold", "italic", "light", "medium", "semibold", "black", "thin", "heavy", "variable",
               "display", "condensed", "text", "mt", "pro", "std")


def expected_output(production, variant="default"):
    scope = production if variant == "default" else production["variants"][variant]
    rate = pm.scope_rate(scope, production)
    end = 0
    for row in pm.elements(production, variant):
        f = row["frames"]
        if f.get("start_frame") is not None and f.get("duration_frames") is not None:
            end = max(end, f["start_frame"] + f["duration_frames"])
    return {"width": scope["width"], "height": scope["height"], "frames": end, "rate": rate}


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height:format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True, timeout=60)
    if out.returncode:
        return None
    doc = json.loads(out.stdout)
    stream = (doc.get("streams") or [{}])[0]
    return {"width": stream.get("width"), "height": stream.get("height"),
            "duration": float(doc.get("format", {}).get("duration") or 0)}


def check_render(path, expected):
    """Picture size and duration of the delivered file against the production (two frames of tolerance)."""
    got = probe(path) if Path(path).is_file() else None
    if not got:
        return {"ok": False, "reason": "no readable output"}
    want = float(expected["frames"] / expected["rate"])
    tol = float(2 / expected["rate"])
    problems = []
    if (got["width"], got["height"]) != (expected["width"], expected["height"]):
        problems.append(f"size {got['width']}x{got['height']}, expected {expected['width']}x{expected['height']}")
    if abs(got["duration"] - want) > tol:
        problems.append(f"duration {got['duration']:.3f}s, expected {want:.3f}s")
    return {"ok": not problems, "measured": got, "expected_duration": round(want, 3), "problems": problems}


def find_melt(explicit=None):
    candidates = [explicit, os.environ.get("SPLICE87_MELT")]
    for apps in (Path.home() / "Applications", Path("/Applications")):
        candidates += [str(a / "Contents/MacOS/melt") for a in sorted(apps.glob("Kdenlive*.app"))]
    candidates.append(shutil.which("melt"))
    return next((c for c in candidates if c and Path(c).is_file()), None)


def melt_versions(melt):
    """(kdenlive, mlt) versions: the app bundle's Info.plist and `melt --version`."""
    kdenlive = None
    plist = Path(melt).parent.parent / "Info.plist"
    if plist.is_file():
        kdenlive = plistlib.loads(plist.read_bytes()).get("CFBundleShortVersionString")
    out = subprocess.run([melt, "--version"], capture_output=True, text=True, timeout=30)
    words = (out.stdout + out.stderr).split()
    mlt = next((w for w in words if w[:1].isdigit() and w.count(".") == 2), None)
    return kdenlive, mlt


def measured(cmd, backend, label, folder, outputs=(), gate=None, version=None):
    receipt = build_receipt.run(cmd, backend, label=label, watch=[str(folder)], outputs=[str(o) for o in outputs],
                                gate=gate, version=version)
    path = folder / f"{label}.receipt.json"
    build_receipt.write_atomic(path, receipt)
    return receipt, path


def restamp(receipt, path, status, basis, **extra):
    """Raise or lower a measured step's status once its output has been checked (the check runs after the step),
    and attach the record the check produced (for example the provenance block)."""
    backends.stamp(receipt, status, basis)
    receipt.update(extra)
    build_receipt.write_atomic(path, receipt)


def provenance_of(production, backend, variant, project=None):
    """(block or None, warnings, refusals): the licence and provenance record of what this build would use. A
    registry that cannot be read leaves the block out and says so, and refuses when provenance is required."""
    try:
        block = licences.build_provenance(production, backend, variant, project=project)
    except (licences.RegistryError, pm.ProductionError, OSError) as e:
        return None, [f"licence registry unreadable ({e}): the build receipt carries no provenance"], \
            [f"licence registry unreadable ({e})"]
    return block, licences.provenance_warnings(block), licences.provenance_refusals(block)


# ------------------------------------------------------------------ steps run as their own measured processes

def step_stage(a):
    production = json.loads(Path(a.production).read_text())
    mod = adapter(a.backend)
    kwargs = dict(sources=a.sources, project=a.project, artifacts=a.folder, variant=a.variant)
    if a.backend == "fablecut":
        kwargs["app"] = a.fablecut_app
        if a.proxy_map:
            kwargs["proxies"] = json.loads(Path(a.proxy_map).read_text())
    else:
        kwargs["kdenlive_version"], kwargs["mlt_version"] = a.kdenlive_version, a.mlt_version
        kwargs["rendering"] = bool(a.rendering)
    result = mod.build(production, **kwargs)
    if isinstance(result, Unsupported):
        result = backends.stamp({"ok": False, "unsupported": result.reason, "alternatives": list(result.alternatives)},
                                backends.FAILED_CEILING, "run-evidence")
    Path(a.out).write_text(json.dumps(result, indent=2, default=str) + "\n")
    return 0 if result.get("ok") else 1


def step_proxies(a):
    import proxies
    production = json.loads(Path(a.production).read_text())
    try:
        mapping = proxies.build_map(production, a.sources, a.proxies, a.variant, height=int(a.proxy_height),
                                    gop=int(a.proxy_gop))
    except (proxies.ProxyError, pm.ProductionError, OSError) as e:
        print(e, file=sys.stderr)
        return 1
    Path(a.out).write_text(json.dumps(mapping, indent=2) + "\n")
    return 0


def step_fablecut_render(a):
    sys.path.insert(0, str(SCRIPTS.parent / "tools" / "independence"))
    import fablecut_driver as driver
    data = Path(a.data)
    before = set((data / "exports").glob("**/*")) if (data / "exports").is_dir() else set()
    with driver.local_server(a.fablecut_app, data, Path(a.out).with_suffix(".server.log")) as base:
        status, opened = driver.rest("POST", base + "/api/projects", {"action": "open", "id": a.project_id}, timeout=30)
        if status != 200 or not isinstance(opened, dict) or opened.get("id") != a.project_id:
            print(f"could not open FableCut project {a.project_id} ({status})", file=sys.stderr)
            return 1
        driver.export_job(base, {"where": "headless", "name": Path(a.out).stem})
    made = [p for p in set((data / "exports").glob("**/*")) - before
            if p.is_file() and not p.name.startswith("._") and p.suffix.lower() in (".mp4", ".mov", ".m4v")]
    if len(made) != 1:
        print(f"expected one new export, found {len(made)}", file=sys.stderr)
        return 1
    os.replace(made[0], a.out)
    return 0


def conform_plan(production, sources, variant, spec):
    """Per-clip conform analysis (ffprobe only). Returns {clips, refused} or raises ConformRefused-free dict."""
    result = source_conform.analyze_production(production, sources, variant, spec)
    result.pop("tables", None)
    return result


def conform_summary(analysis):
    rows = [{"clip": cid, "action": "conformed" if ev["needs_conform"] else "passthrough", "reasons": ev["reasons"],
             "first_pts": ev["first"]["pts"], "last_pts": ev["last"]["pts"], "cadence": ev["cadence"]["kind"],
             "intentional_cross_shot": ev["cross_shot"]["intentional"]}
            for cid, ev in analysis["clips"].items()]
    return {"clips": rows, "needs_conform": sum(r["action"] == "conformed" for r in rows),
            "refused": [{"key": r["key"], "reason": r["reason"]} for r in analysis["refused"]]}


def step_conform(a):
    production = json.loads(Path(a.production).read_text())
    spec = json.loads(Path(a.spec).read_text()) if a.spec else None
    if a.tables:
        source_conform.import_tables(a.tables)
    try:
        derived, media_root, record = source_conform.conform_production(production, a.sources, Path(a.folder), a.variant, spec)
    except (source_conform.ConformRefused, OSError, ValueError, KeyError) as error:
        record, derived, media_root = {"ok": False, "refused": [{"key": None, "reason": str(error)}]}, None, None
    out = {"ok": bool(derived), "record": record, "media_root": media_root}
    if derived is not None:
        derived_path = Path(a.folder) / "production.conformed.json"
        derived_path.write_text(json.dumps(derived, indent=1) + "\n")
        out["production"] = str(derived_path)
    Path(a.out).write_text(json.dumps(out, indent=2, default=str) + "\n")
    return 0 if out["ok"] else 1


# ------------------------------------------------------------------ commands

def intent_refusals(production_path, project, sources):
    """The director's hard requirements (intent.py ledger in PROJ/editing/brief.json) refuse the build by name."""
    if not project or not (Path(project) / "editing" / "brief.json").is_file():
        return [], []
    import intent
    root = Path(project).resolve()
    items = intent.load_items(root)
    if not items:
        return [], []
    uses = intent.uses_from_production(json.loads(Path(production_path).read_text()),
                                       Path(sources or Path(production_path).parent).resolve())
    participants = intent._jload(intent.meta_dir(root) / "participants.json", {"participants": {}})["participants"]
    results = intent.check(root, uses, items, intent.Hashes(root), participants)
    refused = [{"key": f"intent:{r['id']}", "reason": f"director requirement {r['status']} ({r['kind']}): {r['text']}"
                + "".join(f"; {x['item']} at {x['timeline'][0]}-{x['timeline'][1]} s" for x in r["locations"][:3]),
                "alternatives": ["change the production", "or record newer director feedback with intent.py supersede"]}
               for r in results if intent.blocks_build(r)]
    warnings = [f"director requirement {r['id']} unverified: " + "; ".join(dict.fromkeys(r["uncertain"]))
                for r in results if r["strength"] == "hard" and r["status"] == "unverified"]
    return refused, warnings


def load_spec(path):
    return json.loads(Path(path).read_text()) if path else None


def cmd_check(a):
    production = json.loads(Path(a.production).read_text())
    backend, why = resolve_backend(a.backend, a.project, getattr(a, "render", False))
    if not backend:
        print(why, file=sys.stderr)
        return 3
    try:
        report = negotiate(production, backend, a.variant, a.sources)
        refused, cautions = intent_refusals(a.production, a.project, a.sources)
        report["refused"] += refused
        report["warnings"] += cautions
        if backend == "kdenlive-mlt" and a.project:
            from backends import kdenlive_mlt
            report["warnings"] += kdenlive_mlt.rebuild_warnings(a.project)
        block, p_warn, p_refuse = provenance_of(production, backend, a.variant, a.project)
        report["warnings"] += p_warn
        report["provenance"] = block and block["summary"]
        if getattr(a, "require_provenance", False):
            report["refused"] += [{"key": None, "reason": f"provenance required: {r}", "alternatives": []}
                                  for r in p_refuse]
        report["ok"] = report["ok"] and not refused and not (getattr(a, "require_provenance", False) and p_refuse)
        if report["ok"] and a.sources and a.conform == "auto":
            analysis = conform_plan(production, a.sources, a.variant, load_spec(a.conform_spec))
            report["conform"] = conform_summary(analysis)
            report["refused"] += [{"key": r["key"], "reason": r["reason"], "alternatives": r["alternatives"],
                                   "evidence": r["evidence"]}
                                  for r in analysis["refused"]]
            report["ok"] = not analysis["refused"]
    except pm.ProductionError as e:
        print(f"the production is not valid: {e}", file=sys.stderr)
        return 3
    print(json.dumps(report, indent=2) if a.json else
          f"{backend}: {report['native']} native, {len(report['overlays'])} rendered overlays, "
          f"{len(report['refused'])} refused, {len(report['skipped'])} skipped"
          + "".join(f"\n  skipped {r['key']}: {r['reason']}" for r in report["skipped"]) + "".join(f"\n  warning: {w}" for w in report["warnings"]) + "".join(f"\n  refused {r['key']}: {r['reason']}" for r in report["refused"]))
    return 0 if report["ok"] else 3


def cmd_build(a):
    if a.master and not a.render:
        print("--master masters the render: pass --render with it", file=sys.stderr)
        return 2
    if not a.master and (a.destination or a.target is not None or a.tp is not None
                         or a.short_term_max is not None or a.limiter):
        print("--destination, --target, --tp, --short-term-max and --limiter belong to --master", file=sys.stderr)
        return 2
    if a.short_term_max is not None and not math.isfinite(a.short_term_max):
        print("--short-term-max must be a finite LUFS value", file=sys.stderr)
        return 2
    production = json.loads(Path(a.production).read_text())
    backend, why = resolve_backend(a.backend, a.project, a.render)
    if not backend:
        print(why, file=sys.stderr)
        return 3
    try:
        report = negotiate(production, backend, a.variant, a.sources)
        refused, cautions = intent_refusals(a.production, a.project, a.sources)
        report["refused"] += refused
        report["warnings"] += cautions
        provenance, p_warn, p_refuse = provenance_of(production, backend, a.variant, a.project)
        report["warnings"] += p_warn
        if getattr(a, "require_provenance", False):
            report["refused"] += [{"key": None, "reason": f"provenance required: {r}", "alternatives": []}
                                  for r in p_refuse]
        report["ok"] = report["ok"] and not refused and not (getattr(a, "require_provenance", False) and p_refuse)
    except pm.ProductionError as e:
        print(f"the production is not valid: {e}", file=sys.stderr)
        return 3
    if not report["ok"]:
        print(json.dumps(report["refused"], indent=2), file=sys.stderr)
        return 3
    if a.master and (a.proxies or backend != "kdenlive-mlt"):
        print("--master is for the Kdenlive/MLT master from the original media: a FableCut export or a draft from "
              "proxies is never a master", file=sys.stderr)
        return 3
    if a.proxies and backend != "fablecut":
        print(f"--proxies is for the FableCut editing path only: {backend} renders masters, and a master is never "
              "made from proxies", file=sys.stderr)
        return 3
    spec = load_spec(a.conform_spec)
    analysis = None
    if a.conform == "auto" and not a.proxies:
        try:
            analysis = conform_plan(production, a.sources, a.variant, spec)
        except (source_conform.ConformRefused, OSError, ValueError, KeyError) as error:
            print(f"source conform could not read the sources: {error}", file=sys.stderr)
            return 3
        if analysis["refused"]:
            print(json.dumps([{k: r[k] for k in ("key", "reason", "alternatives", "evidence")} for r in analysis["refused"]],
                             indent=2), file=sys.stderr)
            return 3
    # The backend's own safety contract (its manifest) decides which leases the build holds: a project-only backend
    # holds the project lease; the Premiere application lease is the operator's and native_build's to keep.
    manifest = backend_plan.load_manifests()[backend]
    try:
        with safety.hold(manifest, a.project, note=f"independent build ({backend})") as held:
            return _execute(a, production, backend, report, provenance, held, spec, analysis)
    except safety.LeaseRefused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 3
    except safety.ContractMissing as e:
        print(f"refused: the backend's safety contract is not usable: {e}", file=sys.stderr)
        return 3


def _execute(a, production, backend, report, provenance, held, spec, analysis):
    rendering_only = bool(a.render) and backend_plan.is_renderer(backend)
    name = a.name or f"{production.get('name') or 'production'}-{a.variant}".replace("/", "-")
    folder = Path(a.artifacts).resolve() / f"{name}-{time.strftime('%Y%m%dT%H%M%S')}"
    folder.mkdir(parents=True)
    os.environ["FC_CALLLOG"] = str(folder / "fablecut_calls.jsonl")   # call counts stay with the run, never in cwd
    stage_out = folder / "stage.json"
    cmd = [sys.executable, str(Path(__file__).resolve()), "_stage", "--backend", backend, "--production",
           str(Path(a.production).resolve()), "--sources", str(Path(a.sources).resolve()), "--project",
           str(Path(a.project).resolve()), "--folder", str(folder), "--variant", a.variant, "--out", str(stage_out)]
    version = None
    melt = None
    if backend == "fablecut":
        app = a.fablecut_app or os.environ.get("SPLICE87_FABLECUT_DIR")
        if not app or not (Path(app) / "server.js").is_file():
            print("FableCut checkout not found: pass --fablecut-app or set SPLICE87_FABLECUT_DIR", file=sys.stderr)
            return 3
        cmd += ["--fablecut-app", str(Path(app).resolve())]
    else:
        melt = find_melt(a.melt)
        if not melt:
            print("melt not found: install Kdenlive (it bundles melt), or pass --melt / set SPLICE87_MELT",
                  file=sys.stderr)
            return 3
        kv, mv = melt_versions(melt)
        version = f"kdenlive {kv} / mlt {mv}"
        cmd += ["--kdenlive-version", kv or "unknown", "--mlt-version", mv or "unknown"]
        if rendering_only:
            cmd.append("--rendering")
    for w in report["warnings"]:
        print(f"warning: {w}", file=sys.stderr)
    receipts = []
    if a.proxies:
        map_out = folder / "proxies.json"
        pcmd = [sys.executable, str(Path(__file__).resolve()), "_proxies", "--production",
                str(Path(a.production).resolve()), "--sources", str(Path(a.sources).resolve()), "--proxies",
                str(Path(a.proxies).resolve()), "--variant", a.variant, "--proxy-height", str(a.proxy_height),
                "--proxy-gop", str(a.proxy_gop), "--out", str(map_out)]
        proxy_receipt, proxy_receipt_path = measured(pcmd, backend, "proxies", folder)
        receipts.append(str(proxy_receipt_path))
        if proxy_receipt.get("exit_code") != 0 or not map_out.is_file():
            print("proxy generation failed; see " + str(proxy_receipt_path), file=sys.stderr)
            return 1
        cmd += ["--proxy-map", str(map_out)]
    conform = {"mode": a.conform, "applied": False}
    if a.proxies:
        conform["note"] = "drafts from proxies are not conformed; a master renders from the original media"
    if analysis is not None:
        conform.update(summary=conform_summary(analysis))
        if conform["summary"]["needs_conform"]:
            conform_out = folder / "conform.json"
            ccmd = [sys.executable, str(Path(__file__).resolve()), "_conform", "--production",
                    str(Path(a.production).resolve()), "--sources", str(Path(a.sources).resolve()), "--folder",
                    str(folder), "--variant", a.variant, "--out", str(conform_out)]
            if a.conform_spec:
                ccmd += ["--spec", str(Path(a.conform_spec).resolve())]
            source_conform.export_tables(folder / "tables")      # the subprocess reuses what this process probed
            ccmd += ["--tables", str(folder / "tables")]
            conform_receipt, conform_receipt_path = measured(ccmd, backend, "conform", folder, version=version)
            receipts.append(str(conform_receipt_path))
            made = json.loads(conform_out.read_text()) if conform_out.is_file() else {"ok": False}
            if conform_receipt.get("exit_code") != 0 or not made.get("ok"):
                print("source conform failed: " + json.dumps((made.get("record") or {}).get("refused") or
                      conform_receipt.get("error")), file=sys.stderr)
                return 1
            cmd[cmd.index("--production") + 1] = made["production"]
            cmd[cmd.index("--sources") + 1] = made["media_root"]
            conform["applied"] = True
            conform["media_root"] = made["media_root"]
            conform_record = made["record"]
        else:
            conform_record = {"schema": source_conform.SCHEMA, "variant": a.variant, "clips": analysis["clips"],
                              "refused": [], "applied": False, "ok": True}
        conform_record["clips"] = {cid: ev for cid, ev in conform_record["clips"].items()}
        evidence_path = folder / f"{name}.conform.json"
        evidence_path.write_text(json.dumps(conform_record, indent=2, default=str) + "\n")
        conform["evidence"] = str(evidence_path)
    stage_receipt, stage_receipt_path = measured(cmd, backend, "stage", folder, version=version)
    if stage_receipt.get("exit_code") == 0:        # the stage wrote and read back its project: the staging word
        restamp(stage_receipt, stage_receipt_path, *run_status("synthetic-tested", backend),
                **({"provenance": provenance} if provenance else {}))
    elif provenance:
        stage_receipt["provenance"] = provenance
        build_receipt.write_atomic(stage_receipt_path, stage_receipt)
    stage = json.loads(stage_out.read_text()) if stage_out.is_file() else backends.stamp(
        {"ok": False, "reason": "stage wrote nothing"}, backends.FAILED_CEILING, "run-evidence")
    # The backend choice is recorded only once the stage has written and read back its project: a build that
    # failed (or was refused part-way) leaves the production exactly as it was.
    if stage.get("ok"):
        try:
            choice = record_first_choice(a.project, backend, rendering=rendering_only)
        except PlanError as e:
            print(f"refused: {e}", file=sys.stderr)
            return 3
    else:
        choice = {"backend": backend, "recorded_by": None, "why": "not recorded: the stage did not succeed"}
    record = {"schema": "splice87.independent-build/1", "backend": backend, "variant": a.variant, "name": name,
              "negotiation": report, "stage": stage, "receipts": receipts + [str(stage_receipt_path)],
              "media": stage.get("media", "proxy" if a.proxies else "original"), "proxies": stage.get("proxies"),
              "production_sha256": hashlib.sha256(Path(a.production).read_bytes()).hexdigest(),
              "conform": conform,
              "outcome": "synthetic-tested" if stage.get("ok") else "failed", "render": None,
              "backend_choice": choice, "provenance": provenance,
              "safety": {"contract": manifest_safety(backend), "held": held}}
    if stage.get("ok") and a.render:
        output = folder / (f"{name}.unmastered.mp4" if a.master else f"{name}.mp4")
        if backend == "fablecut":
            rcmd = [sys.executable, str(Path(__file__).resolve()), "_fablecut-render", "--fablecut-app",
                    str(Path(app).resolve()), "--data", stage["editor_data"], "--project-id", stage["project_id"],
                    "--out", str(output)]
        else:
            rcmd = [melt, "-quiet", stage["artifacts"][0], "-consumer", f"avformat:{output}", "vcodec=libx264",
                    "crf=18", "preset=medium", "pix_fmt=yuv420p", "acodec=aac", "ab=192k"]
        render_receipt, render_receipt_path = measured(rcmd, backend, "render", folder, outputs=[output],
                                                       gate=RENDER_GATE, version=version)
        record["receipts"].append(str(render_receipt_path))
        check = check_render(output, expected_output(production, a.variant)) if render_receipt.get("exit_code") == 0 \
            else {"ok": False, "reason": render_receipt.get("error") or f"exit {render_receipt.get('exit_code')}"}
        record["render"] = {"output": str(output), **check}
        if render_receipt.get("exit_code") == 0:
            restamp(render_receipt, render_receipt_path, *run_status(
                ("draft-validated" if record["media"] == "proxy" else "render-validated") if check["ok"]
                else "synthetic-tested", backend))
        if record["media"] == "proxy":
            record["render"]["master"] = False      # a draft from proxies; a master renders from the originals
        # a draft from proxies is validated as a draft, never with the word a master earns
        record["outcome"] = ("draft-validated" if record["media"] == "proxy" else "render-validated") if check["ok"] \
            else "failed"
        if check["ok"] and conform.get("evidence") and a.render:
            readback = conform_readback(production, a, conform["evidence"], output, folder, name)
            record["render"]["conform_check"] = readback
            if not readback["ok"]:
                # the picture or sound at a clip boundary is not what was planned: this is not a successful render
                # (intent.render_receipt_note reads render.ok), and nothing downstream may master it
                record["outcome"] = "failed"
                restamp(render_receipt, render_receipt_path, *run_status("failed", backend))
                record["render"]["ok"] = False
                record["render"]["problems"] = record["render"].get("problems", []) + readback["problems"]
                check = {**check, "ok": False}
            elif readback["unverified_count"] and record["outcome"] == "render-validated":
                record["outcome"] = "synthetic-tested"     # something at a boundary could not be proved against the source
                restamp(render_receipt, render_receipt_path, *run_status("synthetic-tested", backend))
        if a.master and check["ok"]:
            master_audio = master_step(a, backend, folder, name, output, production, version)
            record["receipts"].append(master_audio.pop("receipt"))
            record["render"]["master_audio"] = master_audio
            if master_audio["delivered"]:
                record["render"]["unmastered"] = str(output)
                record["render"]["output"] = master_audio["output"]
            else:
                record["outcome"] = "failed"    # mastering was asked for and nothing was delivered
    record["master"] = record["media"] != "proxy" and bool(record["render"]) and record["outcome"] == "render-validated"
    record["ok"] = record["outcome"] != "failed"
    status, basis = run_status(record["outcome"], backend)
    backends.stamp(record, status, basis)
    master_audio = (record["render"] or {}).get("master_audio")
    (folder / f"{name}.result.json").write_text(json.dumps(record, indent=2, default=str) + "\n")
    pointer = Path(a.project) / ".film-editor" / "independent" / f"{name}.json"
    pointer.parent.mkdir(parents=True, exist_ok=True)
    pointer.write_text(json.dumps({"result": str(folder / f"{name}.result.json"), "status": record["status"],
                                   "outcome": record["outcome"], "status_basis": record["status_basis"], "media": record["media"], "master": record["master"], "backend": backend,
                                   "master_audio": master_audio and master_audio["status"],
                                   "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}, indent=2) + "\n")
    summary = f"{backend} {name}: {record['outcome']} (status {record['status']}); project {', '.join(stage.get('artifacts') or [])}"
    if record["render"]:
        summary += f"; render {record['render']['output']} " + ("ok" if record["render"]["ok"] else str(record["render"]))
    if master_audio:
        summary += "; master audio " + master_audio["status"]
        if master_audio.get("measured_after"):
            m = master_audio["measured_after"]
            summary += (f" (measured {m['integrated_lufs']} LUFS, LRA {m['lra_lu']} LU, TP {m['true_peak_dbtp']} dBTP)")
        summary += "".join(f"\n  {p}" for p in master_audio.get("problems") or [])
        summary += "".join(f"\n  advice: {x}" for x in master_audio.get("advice") or [])
    if not stage.get("ok"):
        summary += f"; {stage.get('unsupported') or stage.get('reason') or stage.get('readback')}"
    print(summary)
    if record["ok"] and master_audio and master_audio["status"] == "mastered-outside-target":
        return 6
    return 0 if record["ok"] else 1


def conform_readback(production, a, evidence_path, output, folder, name):
    """Read the actual export back against the conform evidence; the full report is kept beside the render."""
    try:
        report = source_conform.verify_export(json.loads(Path(evidence_path).read_text()), production, a.sources,
                                              output, a.variant)
    except (source_conform.ConformRefused, OSError, ValueError, KeyError) as error:
        report = {"ok": False, "problems": [f"export readback failed: {error}"], "clips": []}
    path = folder / f"{name}.conform-verify.json"
    path.write_text(json.dumps(report, indent=2, default=str) + "\n")
    statuses = [{"clip": c["clip"], "pictures": [x.get("status") for x in c["checks"]],
                 "audio": c["audio"]["status"]} for c in report.get("clips", [])]
    unverified = report.get("unverified", [])
    return {"ok": report["ok"], "report": str(path), "problems": report["problems"], "clips": statuses,
            "unverified_count": len(unverified), "unverified": unverified,
            "fully_verified": bool(report.get("fully_verified")),
            "audio_tolerance_ms": report.get("audio_tolerance_ms"),
            "evidence_level": report.get("evidence_level")}


def manifest_safety(backend):
    """The backend's declared checkpoint, readback and retention as the result records them (the contract it was
    negotiated under), beside what was actually held."""
    sf = backend_plan.load_manifests()[backend]["safety"]
    return {"lease": {k: sf["lease"].get(k) for k in ("project", "application", "recovery")},
            "checkpoint": sf["checkpoint"]["kind"], "readback": sf["readback"]["mechanism"],
            "retention": sf["retention"]["keeps"],
            "status": backends.weakest(*[sf[part]["status"] for part in backends.SAFETY_PARTS])}


def record_first_choice(project, backend, rendering=False):
    """The first explicit editing build on a production records its backend (through `backend_plan.select`, the only
    writer), so a later build with another backend is a refused change instead of a silent one. A production that
    already records this backend, or has Premiere work and so never reaches here, is left as it is. A render of
    another editor's project (`rendering`: Kdenlive/MLT with --render) records nothing when there is no record yet:
    the editor is only ever recorded by an editing build or by `backend_plan.py select`. -> the choice."""
    root = Path(project)
    root.mkdir(parents=True, exist_ok=True)       # the pointer written after the build creates it anyway
    current = read_choice(root)
    if current is not None:
        why = backend_plan.refusal(current, backend, rendering=rendering)
        if why:
            raise PlanError(why)
        out = {"backend": current["backend"], "recorded_by": "earlier selection"}
        if backend != current["backend"]:
            out["rendered_by"] = backend           # a listed renderer: the editor stays the production's backend
        return out
    if rendering:
        return {"backend": None, "recorded_by": None, "rendered_by": backend,
                "why": "not recorded: a render does not choose the production's editor (record one with an editing "
                       "build or `backend_plan.py select`)"}
    manifests = backend_plan.load_manifests()
    doc, wrote = backend_plan.select(root, backend, {backend: {"status": "available"}}, manifests,
                                     reason="first explicit build")
    return {"backend": doc["backend"], "recorded_by": "this build" if wrote else "earlier selection"}


def master_step(a, backend, folder, name, unmastered, production, version):
    """Run audio_master.py on the checked render as its own measured process; summarise its record."""
    final = folder / f"{name}.mp4"
    record_path = folder / f"{name}.master.json"
    mcmd = [sys.executable, str(SCRIPTS / "audio_master.py"), "master", str(unmastered), "--out", str(final),
            "--record", str(record_path), "--bitrate", a.bitrate]
    if a.destination:
        mcmd += ["--destination", a.destination]
    if a.target is not None:
        mcmd += ["--target", str(a.target)]
    if a.tp is not None:
        mcmd += ["--tp", str(a.tp)]
    if a.short_term_max is not None:
        mcmd += ["--short-term-max", str(a.short_term_max)]
    if a.limiter:
        mcmd.append("--limiter")
    receipt, receipt_path = measured(mcmd, backend, "master", folder, outputs=[final], version=version)
    rec = {}
    if record_path.is_file():
        try:
            rec = json.loads(record_path.read_text())
        except ValueError:
            rec = {}
    delivered = receipt.get("exit_code") in (0, 6) and final.is_file() and bool(rec.get("result"))
    status = rec.get("status") or "failed"
    out = {"status": status if delivered or status in ("refused", "rejected") else "failed",
           "delivered": delivered, "record": str(record_path), "receipt": str(receipt_path),
           "exit_code": receipt.get("exit_code"), "parameters": rec.get("parameters"),
           "problems": rec.get("problems") or ([] if rec else [receipt.get("error") or "audio_master wrote no record"]),
           "notes": rec.get("notes") or [], "advice": (rec.get("advice") or {}).get("advice", []),
           "note": rec.get("note")}
    before = ((rec.get("before") or {}).get("loudness") or {})
    out["measured_before"] = {k: before.get(k) for k in ("integrated_lufs", "lra_lu", "true_peak_dbtp",
                                                         "short_term_max_lufs")} if before else None
    out["measured_after"] = rec.get("result")
    out["video_bit_exact"] = (rec.get("checks") or {}).get("video_bit_exact")
    if delivered:
        out["output"] = str(final)
        out["output_sha256"] = rec["output"].get("sha256")
        check = check_render(final, expected_output(production, a.variant))
        out["render_check"] = check
        if not check["ok"]:
            out.update(delivered=False, status="failed", problems=out["problems"] + check.get("problems", []))
    return out


def saved_project_file(data, project_id):
    """FableCut keeps the ACTIVE project in DATA/project.json and writes projects/<id>/project.json only when it
    switches away; read the file that actually holds the latest save."""
    try:
        active = json.loads((data / "projects" / "index.json").read_text()).get("active")
    except (OSError, ValueError):
        return None                     # cannot tell which file is current: refuse rather than read a stale one
    return data / "project.json" if active == project_id else data / "projects" / project_id / "project.json"


def cmd_import(a):
    """Read a saved FableCut project back into a canonical revision (only mapped, verified fields)."""
    from backends import fablecut_import as fi
    production = json.loads(Path(a.production).read_text())
    record = load_result(a.result)
    stage = record.get("stage") or {}
    if record.get("backend") != "fablecut" or not stage.get("project_id") or not stage.get("ok"):
        print("the result is not a successfully staged FableCut build", file=sys.stderr)
        return 3
    digest = hashlib.sha256(Path(a.production).read_bytes()).hexdigest()
    if record.get("production_sha256") and record["production_sha256"] != digest:
        print("refused: --production is not the production this FableCut project was built from (it changed since "
              "the build); rebuild the editor project or pass the production it was built from", file=sys.stderr)
        return 3
    staged = json.loads(Path(stage["artifacts"][0]).read_text())
    saved_path = saved_project_file(Path(stage["editor_data"]), stage["project_id"])
    if saved_path is None:
        print("refused: FableCut's project index is missing or unreadable, so the current save cannot be told "
              "from a stale copy", file=sys.stderr)
        return 3
    saved = json.loads(saved_path.read_text())
    out = fi.import_changes(production, staged, saved, record.get("variant", "default"))
    if isinstance(out, fi.ImportRefused):
        print("refused, nothing written:\n  " + "\n  ".join(out.problems), file=sys.stderr)
        return 3
    revised, changes = out
    delta = pm.diff(production, revised)
    Path(a.out).write_text(json.dumps(revised, indent=1) + "\n")
    report = {"schema": "splice87.editor-import/1", "backend": "fablecut", "saved": str(saved_path),
              "changes": changes, "diff": {k: v for k, v in delta.items() if k != "unchanged"},
              "unchanged": len(delta.get("unchanged", []))}
    Path(a.out).with_suffix(".import.json").write_text(json.dumps(report, indent=2, default=str) + "\n")
    print(f"{len(changes)} editor change(s) imported into {a.out}: "
          + ", ".join(f"{c['element']}.{c['field']}" for c in changes) if changes else f"no editor changes; {a.out} equals the production")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("check", "build"):
        p = sub.add_parser(name)
        p.add_argument("--production", required=True)
        p.add_argument("--sources", required=True)
        p.add_argument("--backend", choices=BACKENDS)
        p.add_argument("--variant", default="default")
        p.add_argument("--project", required=(name == "build"))
        p.add_argument("--conform", choices=("auto", "off"), default="auto",
                       help="source conform (exact picture boundaries from the decoded stream); off is recorded")
        p.add_argument("--conform-spec", help="JSON: per clip confirmed shot, cross-shot reason, between-frames choice")
        p.add_argument("--require-provenance", action="store_true",
                       help="refuse when an asset has no recorded source, licence and provenance class, an engine's "
                            "licence is unverified, or an analysis model or VLM endpoint the production used has no "
                            "provenance record (default: warn, and list them in the build receipt)")
        p.set_defaults(f=cmd_check if name == "check" else cmd_build)
    sub.choices["check"].add_argument("--json", action="store_true")
    sub.choices["check"].add_argument("--render", action="store_true",
                                      help="check as the renderer of a production another editor owns (FableCut's "
                                           "master from Kdenlive/MLT)")
    b = sub.choices["build"]
    b.add_argument("--artifacts", required=True)
    b.add_argument("--name")
    b.add_argument("--render", action="store_true")
    b.add_argument("--fablecut-app")
    b.add_argument("--melt")
    b.add_argument("--proxies", help="FableCut only: directory of editing proxies (generated on demand)")
    b.add_argument("--proxy-height", type=int, default=1080)
    b.add_argument("--proxy-gop", type=int, default=15)
    b.add_argument("--master", action="store_true",
                   help="Kdenlive/MLT --render only: final audio master (audio_master.py) after the render check")
    b.add_argument("--destination", choices=("youtube", "reel", "square", "none"),
                   help="--master loudness preset (delivery-qa.md targets)")
    b.add_argument("--target", type=float, help="--master integrated LUFS (overrides --destination)")
    b.add_argument("--tp", type=float, help="--master true-peak ceiling, dBTP (default -2)")
    b.add_argument("--short-term-max", type=float, help="--master three-second loudness ceiling, LUFS")
    b.add_argument("--limiter", action="store_true", help="--master: opt in to a reported true-peak limiter")
    b.add_argument("--bitrate", default="192k", help="--master AAC bitrate")
    im = sub.add_parser("import", help="read a saved FableCut project back into a canonical revision")
    im.add_argument("--production", required=True)
    im.add_argument("--result", required=True, help="the build's <name>.result.json")
    im.add_argument("--out", required=True)
    im.set_defaults(f=cmd_import)
    s = sub.add_parser("_stage")
    for k in ("backend", "production", "sources", "project", "folder", "variant", "out", "fablecut-app",
              "kdenlive-version", "mlt-version", "proxy-map"):
        s.add_argument("--" + k)
    s.add_argument("--rendering", action="store_true", help="the MLT build is a render of another editor's project")
    s.set_defaults(f=step_stage)
    cf = sub.add_parser("_conform")
    for k in ("production", "sources", "folder", "variant", "out"):
        cf.add_argument("--" + k, required=True)
    cf.add_argument("--spec")
    cf.add_argument("--tables")
    cf.set_defaults(f=step_conform)
    pr = sub.add_parser("_proxies")
    for k in ("production", "sources", "proxies", "variant", "proxy-height", "proxy-gop", "out"):
        pr.add_argument("--" + k, required=True)
    pr.set_defaults(f=step_proxies)
    r = sub.add_parser("_fablecut-render")
    for k in ("fablecut-app", "data", "project-id", "out"):
        r.add_argument("--" + k, required=True)
    r.set_defaults(f=step_fablecut_render)
    a = ap.parse_args(argv)
    return a.f(a)


if __name__ == "__main__":
    sys.exit(main())
