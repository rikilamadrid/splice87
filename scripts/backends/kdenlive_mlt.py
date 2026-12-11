"""Construct and verify an MLT rendering project from a canonical production."""

from collections import Counter
import json
import sys
import tempfile
from pathlib import Path

import production_model as pm
import backend_plan
from backend_plan import read_choice
import backends
from backends import Unsupported, audio
from brief_check import EDITORIAL_TAGS
from storage_plan import digest_file

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "independence"))
import kdenlive_project as mapper  # noqa: E402
from kdenlive_readback import readback as read_native  # noqa: E402

BACKEND_ID = "kdenlive-mlt"
VIDEO_TRACKS = ("V1", "V2", "V3")   # audio tracks map onto the generator layout: A1 music + effects, A2 clip sound
FIELDS = {
    "clips": {"media", "in", "out", "audio", "fit", "keyframes"},
    "titles": {"text", "font", "size", "color", "pos", "entrance", "exit"},
    "transitions": {"from", "to", "type"},
    "music": {"media", "in", "out", "gain_db", "fade_in", "fade_out", "duck"},
    "sfx": {"media", "in", "gain_db", "cue", "anchor_t", "anchor_event", "relation", "offset_ms"},
}
SKIPPED = {"markers": "an editorial marker: the MLT route renders and keeps no editable timeline for it"}
METADATA = {"id", "track", "provenance", "backend", "editability", "role", "editable_source", "source_audio"} | EDITORIAL_TAGS
TIMING = {"start", "duration", "start_frame", "duration_frames", "in_frame", "out_frame", "fade_in_frames",
          "fade_out_frames"}


def capabilities():
    path = ROOT / "references" / "backends" / f"{BACKEND_ID}.json"
    manifest = json.loads(path.read_text())
    manifest["editable_workflow"] = False
    supported = {"clip", "clip.move", "title", "transition.crossfade", "audio.music", "audio.fade", "audio.duck",
                 "audio.sfx"}
    candidates = manifest["ops"]["supported"]
    manifest["ops"]["supported"] = [op for op in candidates if op["op"] in supported]
    manifest["ops"]["unsupported"] += [
        {"op": op["op"], "reason": "requires a creative route outside the direct MLT executor"}
        for op in candidates if op["op"] not in supported
    ]
    return backends.normalize_capabilities(manifest)


def plan(element):
    section, row = element["section"], element["element"]
    if row.get("backend") not in (None, BACKEND_ID):
        return Unsupported("the element requests a different backend")
    if section == "sections":
        return {"metadata": True}
    if section in SKIPPED:
        return {"skipped": SKIPPED[section]}
    overlay = row.get("editability") == "rendered-overlay"
    if row.get("editability") and not (overlay and section == "clips"):
        return Unsupported("the MLT route has no verified editable workflow; it takes rendered overlay clips")
    if section not in FIELDS:
        return Unsupported(f"{section} requires another declared creative route")
    unmapped = row.keys() - FIELDS[section] - METADATA - TIMING
    if unmapped:
        return Unsupported("unmapped settings: " + ", ".join(sorted(unmapped)))
    if section == "transitions" and row["type"] != "crossfade":
        return Unsupported("the direct MLT route supports crossfades")
    if section == "titles" and (row["track"] != "V2" or
                                (row.get("entrance") and row["entrance"]["type"] != "slide_up") or
                                (row.get("exit") and row["exit"]["type"] != "fade")):
        return Unsupported("the direct MLT title uses V2, slide-up entrance and fade exit")
    if section == "clips" and row.get("track") != ("V3" if overlay else "V1"):
        return Unsupported("the direct MLT route puts picture clips on V1, titles on V2 and rendered overlays on V3")
    frames = element["frames"]
    required = ("duration_frames",) if section == "transitions" else ("start_frame", "duration_frames")
    if any(frames.get(key) is None for key in required):
        return Unsupported("the element does not have exact timeline frame boundaries")
    return {"placement": row, "frames": frames}


def compile_plan(production, sources, variant="default"):
    try:
        rows = pm.elements(production, variant)
    except pm.ProductionError as error:
        return Unsupported(str(error))
    scope = production if variant == "default" else production["variants"][variant]
    grid = pm.scope_rate(scope, production)
    if grid.denominator != 1 or any(track["kind"] == "video" and track["id"] not in VIDEO_TRACKS
                                    for track in production["tracks"]):
        return Unsupported("the direct MLT route requires an integer timeline rate and V1/V2 video tracks")
    compiled = {"name": scope.get("name") or production.get("name") or "Production",
                "width": scope["width"], "height": scope["height"], "fps": grid.numerator,
                "media": production.get("media", []), "clips": [], "titles": [], "transitions": [], "sfx": [],
                "skipped": []}
    root = Path(sources).resolve()
    verified = {}
    for media in compiled["media"]:
        path = (root / media["file"]).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            return Unsupported(f"{media['id']}: expected a source file inside the media root")
        if media.get("sha256") and digest_file(path) != media["sha256"].lower():
            return Unsupported(f"{media['id']}: source digest does not match the canonical asset")
        verified[media["id"]] = (str(path), media["kind"])
    for element in rows:
        decision = plan(element)
        if isinstance(decision, Unsupported):
            return Unsupported(f"{element['key']}: {decision.reason}", decision.alternatives)
        if decision.get("metadata"):
            continue
        if decision.get("skipped"):
            compiled["skipped"].append({"key": element["key"], "reason": decision["skipped"]})
            continue
        row, section = decision["placement"], element["section"]
        if section == "music":
            compiled["music"] = row
            continue
        if section == "clips":
            _, kind = verified[row["media"]]
            if kind not in ("video", "image") or (kind == "video" and (row.get("keyframes") or
                                                                         row.get("fit") not in (None, "contain", "cover"))):
                return Unsupported(f"{element['key']}: the direct MLT route fits or covers video and animates only stills")
            if row.get("in") is not None and pm.frame(row["in"], grid)[0] is None:
                return Unsupported(f"{element['key']}: source in is off the renderer frame grid")
            if row.get("out") is not None and abs(row["out"] - row.get("in", 0) - row["duration"]) > 1e-8:
                return Unsupported(f"{element['key']}: source range differs from the timeline duration")
            row = dict(row, audio=pm.clip_sound(row, kind))     # the shared camera-sound rule
        compiled[section].append(row)
    fps = compiled["fps"]
    lanes = {"SFX on A1": compiled["sfx"], "rendered overlays on V3": [c for c in compiled["clips"] if c["track"] == "V3"]}
    for lane, rows in lanes.items():        # one MLT lane holds one entry at a time: refuse here, by name, not at build
        end, last = 0, None
        for row in sorted(rows, key=lambda r: r["start"]):
            start = round(row["start"] * fps)
            if last is not None and start < end:
                return Unsupported(f"{row['id']} overlaps {last} ({lane}); the direct MLT route plays one at a time",
                                   ("shift one of them", "premix the SFX", "use the FableCut route"))
            end, last = max(end, start + max(1, round(row["duration"] * fps))), row["id"]
    if compiled.get("music"):
        try:
            compiled["music"] = audio.music(compiled["music"], {clip["id"] for clip in compiled["clips"]})
        except ValueError as error:
            return Unsupported(str(error))
    return compiled, verified


def verify(production, actual):
    """Check persisted source paths, clip trims and title placement against the intended cut."""
    plan_result = compile_plan(production, actual["sources"], actual.get("variant", "default"))
    if isinstance(plan_result, Unsupported):
        return {"ok": False, "reason": plan_result.reason}
    compiled, sources = plan_result
    fps = compiled["fps"]
    transitions = {item["to"]: item["duration"] for item in compiled["transitions"]}
    wanted = Counter()
    for clip in compiled["clips"]:
        resource = sources[clip["media"]][0]
        start, source, length = (round(value * fps) for value in (clip["start"], clip.get("in", 0), clip["duration"]))
        overlap = round(transitions.get(clip["id"], 0) * fps)
        if overlap:
            wanted[(clip["track"], resource, start, source, overlap)] += 1
        wanted[(clip["track"], resource, start + overlap, source + overlap, length - overlap)] += 1
    for row in ([compiled["music"]] if compiled.get("music") else []) + compiled["sfx"]:
        start, source, length = (round(value * fps) for value in (row["start"], row.get("in", 0), row["duration"]))
        wanted[("A1", sources[row["media"]][0], start, source, max(1, length))] += 1
    for title in compiled["titles"]:
        wanted[("V2", title["text"], round(title["start"] * fps), 0, round(title["duration"] * fps))] += 1
    observed = Counter()
    native = actual["saved"]
    for track in native["tracks"]:
        if track["name"] not in ("V1", "V2", "V3", "A1"):
            continue
        for lane in track["lanes"]:
            for entry in lane["entries"]:
                props = entry["properties"]
                resource = props["kdenlive:clipname"] if props.get("mlt_service") == "kdenlivetitle" else props.get("resource")
                observed[(track["name"], resource, entry["start_frame"], entry["source_in_frame"], entry["duration_frames"])] += 1
    profile_ok = (native["width"], native["height"], native["rate"]) == (compiled["width"], compiled["height"], [fps, 1])
    return {"ok": profile_ok and wanted == observed, "profile_ok": profile_ok,
            "missing": list((wanted - observed).elements()), "unexpected": list((observed - wanted).elements())}


def build_status(ok):
    """A generated project that reads back as intended is synthetic-tested; never above the manifest, and a failed
    or mismatched build is capped at "implemented"."""
    word = backends.weakest("synthetic-tested", backends.status_of(capabilities())[0])
    return {"status": word if ok else backends.cap(word, backends.FAILED_CEILING), "status_basis": "run-evidence"}


def build(production, *, sources, project, artifacts, kdenlive_version, mlt_version, variant="default",
          rendering=False):
    """`rendering`: this build renders a production another editor owns (FableCut's listed renderer). Without it a
    production recorded for another backend is refused, so a direct call cannot make a second editable project."""
    choice = read_choice(project) or backend_plan.implied_choice(project)   # recorded, else implied by Premiere work
    if choice and backend_plan.refusal(choice, BACKEND_ID, rendering=rendering):
        return Unsupported(backend_plan.refusal(choice, BACKEND_ID, rendering=rendering))
    compiled = compile_plan(production, sources, variant)
    if isinstance(compiled, Unsupported):
        return compiled
    folder = Path(tempfile.mkdtemp(prefix="mlt-", dir=artifacts))
    native_path = folder / "timeline.kdenlive"
    try:
        native_path.write_text(mapper.generate(compiled[0], sources, kdenlive_version, mlt_version))
        observed = read_native(native_path)
    except (OSError, ValueError, KeyError, SystemExit) as error:
        return {"ok": False, "artifacts": [str(folder)], "readback": None, "reason": str(error), **build_status(False)}
    result = verify(production, {"sources": sources, "variant": variant, "saved": observed})
    return {"ok": result["ok"], "artifacts": [str(native_path)], "readback": result, "mode": "render",
            **build_status(result["ok"])}


def legacy_track_filters(path):
    """Problems of a .kdenlive written before 1.32: an enabled track mixer `panner` (Kdenlive 26.08.3 / MLT 7.43.0
    crash, issue #115) or a track `volume` at a non-zero `level` (MLT reads dB: the old 1 was +1 dB per track)."""
    import xml.etree.ElementTree as ET
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return []
    found = []
    for tractor in root.iter("tractor"):
        for f in tractor.findall("filter"):
            props = {**f.attrib, **{p.get("name"): (p.text or "") for p in f.findall("property")}}
            if str(props.get("internal_added")) != "237" or props.get("disable") == "1":
                continue
            if props.get("mlt_service") == "panner":
                found.append("an enabled audio track panner")
            elif props.get("mlt_service") == "volume" and props.get("level", "0") not in ("0", "0=0", ""):
                found.append(f"a track volume at level {props['level']} dB")
    return sorted(set(found))


def rebuild_warnings(project):
    """One warning per Kdenlive project this production built earlier that still has the pre-1.32 track filters."""
    out = []
    for pointer in sorted((Path(project) / ".film-editor" / "independent").glob("*.json")):
        try:
            ref = json.loads(pointer.read_text())
            if ref.get("backend") != BACKEND_ID:
                continue
            record = json.loads(Path(ref["result"]).read_text())
        except (OSError, ValueError, KeyError, TypeError):
            continue
        for native in (record.get("stage") or {}).get("artifacts") or []:
            if str(native).endswith(".kdenlive") and Path(native).is_file():
                problems = legacy_track_filters(native)
                if problems:
                    out.append(f"{native} was written before 1.32 ({', '.join(problems)}): rebuild it; Kdenlive "
                               "26.08.3 crashes on opening it (issue #115) and the old level adds 1 dB per audio track")
    return out
