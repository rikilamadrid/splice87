"""Build an isolated FableCut project from the shared production representation."""

import json
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

import production_model as pm
import backend_plan
from backend_plan import read_choice
import backends
from backends import Unsupported, audio
from brief_check import EDITORIAL_TAGS
from storage_plan import digest_file

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools" / "independence"
sys.path.insert(0, str(TOOLS))
import fablecut_driver as driver  # noqa: E402
import fablecut_project as mapper  # noqa: E402

BACKEND_ID = "fablecut"
SECTIONS = ("clips", "titles", "transitions", "music", "sfx", "markers")
FIELDS = {
    "clips": {"media", "in", "out", "fit", "audio", "keyframes"},
    "titles": {"text", "font", "size", "color", "pos", "entrance", "exit"},
    "transitions": {"from", "to", "type"},
    "music": {"media", "in", "out", "gain_db", "fade_in", "fade_out", "duck"},
    "sfx": {"media", "in", "gain_db", "cue", "anchor_t", "anchor_event", "relation", "offset_ms"},
    "markers": {"t", "label", "color"},
}
METADATA = {"id", "track", "provenance", "backend", "editability", "role", "editable_source", "source_audio"} | EDITORIAL_TAGS
TIMING = {"start", "duration", "start_frame", "duration_frames", "in_frame", "out_frame", "fade_in_frames",
          "fade_out_frames", "time_frame"}
SUPPORTED_OPS = {"clip", "clip.move", "title", "transition.crossfade", "audio.music", "audio.fade", "audio.duck",
                 "audio.sfx", "marker"}


def capabilities():
    path = ROOT / "references" / "backends" / f"{BACKEND_ID}.json"
    manifest = json.loads(path.read_text())
    candidates = manifest["ops"]["supported"]
    manifest["ops"]["supported"] = [op for op in candidates if op["op"] in SUPPORTED_OPS]
    manifest["ops"]["unsupported"] += [
        {"op": op["op"], "reason": "requires a creative route outside the direct production executor"}
        for op in candidates if op["op"] not in SUPPORTED_OPS
    ]
    return backends.normalize_capabilities(manifest)


def plan(element):
    section, row = element["section"], element["element"]
    if row.get("backend") not in (None, BACKEND_ID):
        return Unsupported("the element requests a different backend")
    if section == "sections":
        return {"metadata": True}
    if row.get("editability") not in (None, "native", "native-parametric") and not (
            row.get("editability") == "rendered-overlay" and section == "clips"):
        return Unsupported("this route requires native FableCut elements", ("route a source-bound overlay",))
    if section not in SECTIONS:
        return Unsupported(f"{section} requires another declared creative route", ("route a source-bound overlay",))
    unmapped = row.keys() - FIELDS[section] - METADATA - TIMING
    if unmapped:
        return Unsupported("unmapped settings: " + ", ".join(sorted(unmapped)))
    if section == "clips" and row.get("keyframes", {}).keys() - {"scale", "pan_x", "pan_y"}:
        return Unsupported("a transform channel has no direct FableCut mapping")
    if section == "titles" and any(
        row[key].get("type") not in mapper.TRANS for key in ("entrance", "exit") if row.get(key)
    ):
        return Unsupported("a title entrance or exit has no direct FableCut mapping")
    if section == "transitions" and row.get("type") not in mapper.TRANS:
        return Unsupported("the transition has no direct FableCut mapping")
    frames = element["frames"]
    required = {"transitions": ("duration_frames",), "markers": ("time_frame",)}.get(
        section, ("start_frame", "duration_frames"))
    if any(frames.get(key) is None for key in required):
        return Unsupported("the element does not have exact timeline frame boundaries")
    if any(row.get(key) is not None and frames.get(f"{key}_frame") is None for key in ("in", "out")):
        return Unsupported("the element does not have exact source frame boundaries")
    if "out" in row and abs(row["out"] - row.get("in", 0) - row["duration"]) > 1e-8:
        return Unsupported("the source range differs from the timeline duration")
    return {"placement": row}


def compile_plan(production, sources, variant="default", proxies=None):
    """Read canonical elements, checking the media and rejecting unmapped properties before staging.

    proxies: None (originals) or a proxies.build_map() mapping. The canonical production is not changed: only the
    FableCut media entries (src, geometry, rate) point at the proxy files, so the editor works on them."""
    try:
        rows = pm.elements(production, variant)
    except pm.ProductionError as error:
        return Unsupported(str(error))
    scope = production if variant == "default" else production["variants"][variant]
    output = {"name": scope.get("name") or production.get("name") or "Production",
              "width": scope["width"], "height": scope["height"], "fps": float(pm.scope_rate(scope, production)),
              "tracks": production["tracks"], "media": production.get("media", []),
              "clips": [], "titles": [], "transitions": []}
    sfx, markers = [], []
    root = Path(sources).resolve()
    for media in output["media"]:
        relative = Path(media["file"])
        path = (root / relative).resolve()
        if relative.is_absolute() or ".." in relative.parts or not path.is_relative_to(root) or not path.is_file():
            return Unsupported(f"{media['id']}: expected a relative file inside the media root")
        if media.get("sha256") and digest_file(path) != media["sha256"].lower():
            return Unsupported(f"{media['id']}: source digest does not match the canonical asset")
    for element in rows:
        decision = plan(element)
        if isinstance(decision, Unsupported):
            return Unsupported(f"{element['key']}: {decision.reason}", decision.alternatives)
        if decision.get("metadata"):
            continue
        section = element["section"]
        row = decision["placement"]
        if section == "music":
            output["music"] = row
        elif section == "sfx":
            sfx.append(row)
        elif section == "markers":
            markers.append(row)
        else:
            if section == "clips":
                kind = next((m.get("kind") for m in production.get("media", []) if m["id"] == row.get("media")), "video")
                row = dict(row, audio=pm.clip_sound(row, kind))    # the shared camera-sound rule
            output[section].append(row)
    try:
        if output.get("music"):
            output["music"] = audio.music(output["music"], {clip["id"] for clip in output["clips"]})
        native = mapper.build(output, root, revision=1)
    except (KeyError, ValueError, SystemExit) as error:
        return Unsupported(f"could not represent the plan in FableCut: {error}")
    for native_media, source in zip(native["media"], output["media"], strict=True):
        native_media["src"] = "/media/" + quote(source["file"])
        entry = ((proxies or {}).get("entries") or {}).get(source["id"])
        if entry:
            native_media["src"] = "/media/" + quote(entry["staged"])
            native_media["proxyOf"] = source["file"]
            native_media.update(width=entry["width"], height=entry["height"], fps=round(
                entry["rate"]["numerator"] / entry["rate"]["denominator"], 3), codec="h264")
    for row in sfx:
        native["clips"].append({"id": row["id"], "mediaId": "m_" + row["media"], "kind": "audio", "track": row["track"],
                                "start": row["start"], "in": row.get("in", 0), "duration": row["duration"],
                                "name": row.get("cue") or row["id"], "props": {"gain": row.get("gain_db", 0)}})
    native["markers"] = [{"t": row["t"], "label": row.get("label", row["id"]), "color": row.get("color", "cyan")}
                         for row in sorted(markers, key=lambda m: m["t"])]
    return native


def _placement(document):
    tracks = [{"id": t["id"], "kind": t["kind"]} for t in document["tracks"]]
    # FableCut derives stack order from native IDs and normalizes its track array on open.
    tracks.sort(key=lambda track: track["id"])
    assets = [{"id": m["id"], "kind": m["kind"], "file": m["src"]} for m in document["media"]]
    clips = [{"id": c["id"], "media": c["mediaId"], "track": c["track"],
              "start": c["start"], "in": c["in"], "duration": c["duration"]}
             for c in document["clips"] if c.get("mediaId")]
    return {"width": document["width"], "height": document["height"], "fps": document["fps"],
            "tracks": tracks, "media": assets, "clips": clips}


def verify(production, actual):
    """Measure canonical clip placement and the native render-relevant properties."""
    expected = compile_plan(production, actual["sources"], actual.get("variant", "default"), actual.get("proxies"))
    if isinstance(expected, Unsupported):
        return {"ok": False, "reason": expected.reason}
    differences = driver.compare_projects(expected, actual["saved"])
    try:
        placement = pm.readback(_placement(expected), _placement(actual["saved"]))
    except (pm.ProductionError, KeyError) as error:
        placement = {"ok": False, "reason": str(error)}
    return {"ok": not differences and placement["ok"], "differences": differences, "placement": placement}


def build_status(ok):
    """A staged, saved, reopened and read-back project is synthetic-tested (the shared convention for a staged
    build); it never exceeds the manifest, and a failed or mismatched build is capped at "implemented"."""
    word = backends.weakest("synthetic-tested", backends.status_of(capabilities())[0])
    return {"status": word if ok else backends.cap(word, backends.FAILED_CEILING), "status_basis": "run-evidence"}


def build(production, *, sources, project, artifacts, app, variant="default", proxies=None):
    """Save and reopen a new editable project in an isolated application data directory."""
    choice = read_choice(project) or backend_plan.implied_choice(project)   # recorded, else implied by Premiere work
    if choice and backend_plan.refusal(choice, BACKEND_ID):
        return Unsupported(backend_plan.refusal(choice, BACKEND_ID))
    compiled = compile_plan(production, sources, variant, proxies)
    if isinstance(compiled, Unsupported):
        return compiled
    folder = Path(tempfile.mkdtemp(prefix="fablecut-", dir=artifacts))
    plan_path = folder / "plan.json"
    plan_path.write_text(json.dumps(compiled, indent=2) + "\n")
    opened_dir = folder / "native"
    try:
        trip = driver.roundtrip(app, opened_dir, compiled)
        media_dir = opened_dir / "editor" / "media"
        files = {Path(media["file"]): media for media in production.get("media", [])}
        entries = (proxies or {}).get("entries") or {}
        for relative, media in files.items():
            entry = entries.get(media["id"])
            source = Path(entry["proxy"]) if entry else Path(sources) / relative
            target = media_dir / (entry["staged"] if entry else relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.open("rb") as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst)
            expected_digest = entry["proxy_sha256"] if entry else (media.get("sha256") or "").lower()
            if expected_digest and digest_file(target) != expected_digest:
                raise driver.ProjectError(f"{media['id']}: {'proxy' if entry else 'source'} changed while staging")
        saved = json.loads((opened_dir / "reopened.json").read_text())
    except (OSError, ValueError, driver.ProjectError) as error:
        return {"ok": False, "artifacts": [str(folder)], "readback": None, "reason": str(error),
                **build_status(False)}
    result = verify(production, {"sources": sources, "variant": variant, "saved": saved, "proxies": proxies})
    record = {"ok": result["ok"], "artifacts": [str(plan_path), str(opened_dir / "editor")], "readback": result,
              "project_id": trip["project"], "editor_data": str(opened_dir / "editor"), "media": "original",
              **build_status(result["ok"])}
    if proxies:
        record.update(media="proxy", proxies=proxies)
    return record
