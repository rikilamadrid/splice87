"""Translate an exact canonical edit into the existing Premiere native PLAN."""

import json
import sys
import tempfile
import unicodedata
from pathlib import Path

import build_receipt
import licences
import native_build as nb
import production_model as pm
import backends
from backends import Unsupported
from storage_plan import digest_file

SCRIPTS = Path(__file__).resolve().parents[1]
BACKEND_ID = "premiere-native"
PLACEMENT = {"id", "track", "media", "start", "duration", "in", "out", "start_frame", "duration_frames",
             "in_frame", "out_frame"}
METADATA = {"provenance", "editability", "backend", "anchor_event", "anchor_t", "cue", "relation", "offset_ms",
            "role", "beat", "source_audio", "people"}
AUDIO = {"gain_db", "fade_in", "fade_out", "fade_in_frames", "fade_out_frames"}


def capabilities():
    manifest = SCRIPTS.parent / "references" / "backends" / f"{BACKEND_ID}.json"
    return backends.normalize_capabilities(json.loads(manifest.read_text()))


def _provenance(production, variant, project=None):
    """Source, licence and provenance of every asset the build uses; a registry that cannot be read is recorded
    as such, never papered over."""
    try:
        return licences.build_provenance(production, BACKEND_ID, variant, project=project)
    except (licences.RegistryError, pm.ProductionError, OSError, ValueError) as e:
        return {"schema": licences.PROVENANCE_SCHEMA, "error": str(e), "backend": BACKEND_ID, "variant": variant}


def _status(word):
    return {"status": word, "status_basis": "run-evidence"}


def build_status(evidence, ok):
    """Status of a build record: the evidence the caller can vouch for, never more than the manifest supports and
    never more than "implemented" for a build that failed or whose readback found problems."""
    ceiling = backends.status_of(capabilities())[0]
    word = backends.weakest(evidence, ceiling)
    return word if ok else backends.cap(word, backends.FAILED_CEILING)


def plan(element):
    """Check that the edit can be expressed by the current native PLAN adapter."""
    section, row = element["section"], element["element"]
    if section == "sections":
        return {"metadata": True}
    if row.get("backend") not in (None, BACKEND_ID) or row.get("editability") not in (None, "native", "native-parametric"):
        return Unsupported("the element requests a different execution or editability route", ("backend negotiation",))
    if section not in ("clips", "music", "sfx"):
        return Unsupported(f"{section} requires another declared creative route", ("render a reproducible overlay",))
    if row.get("audio"):
        return Unsupported("linked audio is not implicit in this adapter", ("declare a clip on an audio track",))
    fields = row.keys() - PLACEMENT - METADATA - AUDIO - {"audio"}
    if fields:
        return Unsupported("unmapped settings: " + ", ".join(sorted(fields)), ("use a backend that declares these settings",))
    if not all(element["frames"].get(key) is not None for key in ("start_frame", "duration_frames")):
        return Unsupported("placement has no exact start and duration frames", ("resolve the intended frame boundaries",))
    if any(row.get(key) is not None and element["frames"].get(f"{key}_frame") is None for key in ("in", "out")):
        return Unsupported("a source boundary is off its declared frame grid", ("resolve the intended source frames",))
    return {"placement": row}


def compile_plan(production, sources, variant="default"):
    """Build the existing execution PLAN with explicit track order and verified media paths."""
    rows = pm.elements(production, variant)
    scope = production if variant == "default" else production["variants"][variant]
    grid = pm.scope_rate(scope, production)
    tracks = {row["id"]: row for row in production["tracks"]}
    media = {row["id"]: row for row in production.get("media", [])}
    root = Path(sources).resolve()
    verified, names, refused = {}, {}, []
    result = {"size": [scope["width"], scope["height"]], "fps": str(grid), "video": [], "audio": [],
              "canonical_tracks": list(tracks.values()),
              "track_names": {key: value.get("name", key) for key, value in tracks.items()}}
    for element in rows:
        decision = plan(element)
        label = element["key"]
        if isinstance(decision, Unsupported):
            refused.append(f"{label}: {decision.reason}")
            continue
        if decision.get("metadata"):
            continue
        row = decision["placement"]
        track, asset = tracks[row["track"]], media[row["media"]]
        kind = track["kind"]
        if kind == "video" and (asset["kind"] == "audio" or row.keys() & AUDIO):
            refused.append(f"{label}: the requested media or audio treatment cannot be placed on a video track")
            continue
        if kind == "audio" and asset["kind"] == "image":
            refused.append(f"{label}: a still image cannot be placed on an audio track")
            continue
        if asset["id"] not in verified:
            path = (root / asset["file"]).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                refused.append(f"{label}: expected a source file inside the media root")
                continue
            basename = unicodedata.normalize("NFC", path.name).casefold()
            if basename in names and names[basename] != path:
                refused.append(f"{label}: distinct sources have the same Premiere basename {path.name!r}")
                continue
            names[basename] = path
            fingerprint = digest_file(path)
            if asset.get("sha256") and fingerprint != asset["sha256"].lower():
                refused.append(f"{label}: source digest does not match the canonical asset")
                continue
            verified[asset["id"]] = (path, fingerprint)
        path, fingerprint = verified[asset["id"]]
        start = element["frames"]["start_frame"]
        length = element["frames"]["duration_frames"]
        source_grid = pm.rate(asset["rate"]) if "rate" in asset else grid
        source_in = (element["frames"].get("in_frame") or 0) / source_grid
        source_out = source_in + length / grid
        declared_out = element["frames"].get("out_frame")
        if asset["kind"] != "image":
            if declared_out is not None and declared_out / source_grid != source_out:
                refused.append(f"{label}: exact source span differs from the native normal-speed placement")
                continue
            if (source_out * source_grid).denominator != 1:
                refused.append(f"{label}: native normal-speed placement would end between source frames")
                continue
            if 1 / source_grid <= 2 * nb.READBACK_SECONDS:
                refused.append(f"{label}: source grid is finer than the connector can verify")
                continue
        entry = {"id": row["id"], "src": path.name, "path": str(path), "source_sha256": fingerprint,
                 "track_id": track["id"], "t0": float(start / grid), "t1": float((start + length) / grid),
                 "sourceIn": float(source_in), "sourceOut": float(source_out)}
        if kind == "video":
            entry["kind"] = "img" if asset["kind"] == "image" else "clip"
        else:
            entry.update(gain=row.get("gain_db", 0), fin=row.get("fade_in", 0), fout=row.get("fade_out", 0))
        result[kind].append(entry)
    if refused:
        return Unsupported("; ".join(refused), ("choose an adapter with the required capabilities",))
    try:
        nb.validate_plan(result["video"], result["audio"], result, float(grid))
        nb.layout(result["video"], result["audio"], float(grid), result["canonical_tracks"])
    except nb.BuildError as exc:
        return Unsupported(str(exc))
    return result


def verify(production, actual):
    """Compare final connector placement and source evidence to the intended scope."""
    variant = actual.get("variant", "default")
    scope = production if variant == "default" else production["variants"][variant]
    grid = pm.scope_rate(scope, production)
    expected = pm.elements(production, variant)
    sequence = actual.get("observed_sequence") or {}
    by_clip = {clip["clipId"]: clip for clip in actual.get("observed_clips", [])}
    native_ids = actual.get("native_clip_ids") or {}
    observed_sources = actual.get("observed_sources") or {}
    assets = {asset["id"]: asset for asset in production.get("media", [])}
    observed, original = [], []
    missing, content, misplaced = [], [], []
    for element in expected:
        # Section markers are editorial metadata and have no corresponding clip.
        if element["section"] == "sections":
            continue
        row, key = element["element"], element["key"]
        native_id = native_ids.get(row["id"])
        clip = by_clip.get(native_id)
        if clip is None:
            missing.append(key)
            continue
        track = next(t for t in production["tracks"] if t["id"] == row["track"])
        tracks = [t["id"] for t in production["tracks"] if t["kind"] == track["kind"]]
        low, high = (round(clip[boundary] * grid) for boundary in ("start", "end"))
        if (clip["trackType"], clip["trackIndex"]) != (track["kind"], tracks.index(track["id"])):
            misplaced.append({"key": key, "reason": "native track differs"})
        if any(abs(clip[boundary] - float(frame / grid)) > nb.READBACK_SECONDS
               for boundary, frame in (("start", low), ("end", high))):
            misplaced.append({"key": key, "reason": "native clip is off the frame grid"})
        asset = assets[row["media"]]
        source = observed_sources.get(row["id"]) or {}
        if (clip.get("projectItemId") is None or source.get("projectItemId") != clip["projectItemId"]
                or not source.get("path") or not source.get("sha256")
                or asset.get("sha256") and source["sha256"] != asset["sha256"].lower()):
            content.append({"key": key, "reason": "native source identity is unverified or differs"})
        wanted_source = nb.source_range({"kind": "img" if asset["kind"] == "image" else "clip",
                                         "src": row["media"], "t0": row["start"], "t1": row["start"] + row["duration"],
                                         "sourceIn": row.get("in", 0), "sourceOut": row.get("out"), "source_sha256": True},
                                        track["kind"], float(grid))
        if any(abs(clip[field] - want) > nb.READBACK_SECONDS
               for field, want in zip(("sourceIn", "sourceOut"), wanted_source)):
            content.append({"key": key, "reason": "native source range differs"})
        original.append({field: row[field] for field in ("id", "track", "media")} | {
            "start_frame": element["frames"]["start_frame"], "duration_frames": element["frames"]["duration_frames"]})
        observed.append(original[-1] | {"start_frame": low, "duration_frames": high - low})
    if (sequence.get("width"), sequence.get("height")) != (scope["width"], scope["height"]):
        content.append({"key": f"{variant}:@timeline", "reason": "native dimensions differ"})
    if not sequence.get("fps") or abs(nb.frame_rate(sequence["fps"]) - float(grid)) > 0.00005:
        content.append({"key": f"{variant}:@timeline", "reason": "native rate differs"})
    base = dict(width=scope["width"], height=scope["height"], version=1, fps=float(grid),
                tracks=production["tracks"], media=production.get("media", []))
    shared = pm.readback(base | {"clips": original}, base | {"clips": observed})
    unexpected = sorted(set(by_clip) - set(native_ids.values()))
    faults = actual.get("readback_problems") or []
    result = {"missing": missing, "unexpected": unexpected, "misplaced": [*misplaced, *shared["misplaced"]],
              "content": [*content, *shared["content"]], "native_problems": faults}
    return {"ok": not any(result.values()), **result}


def build(production, *, sources, project, expect_project, name, artifacts, variant="default", update_from=None,
          resume=False, max_ops=0, evidence="fake-connector-tested"):
    """Execute through the existing guarded CLI and measure every build invocation.

    `evidence` is the strongest status the caller can vouch for. The adapter cannot tell a real application from
    a simulated connector, so the default claims the weaker; pass "native-tested" only for a real, leased
    application run (a disposable project)."""
    backends.check_status(evidence)
    import backend_plan
    from backend_plan import read_choice

    choice = read_choice(project) or backend_plan.implied_choice(project)   # recorded, else implied by Premiere work
    if choice and backend_plan.refusal(choice, BACKEND_ID):
        return Unsupported(backend_plan.refusal(choice, BACKEND_ID))
    compiled = compile_plan(production, sources, variant)
    if isinstance(compiled, Unsupported):
        return compiled
    provenance = _provenance(production, variant, project)
    folder = Path(tempfile.mkdtemp(prefix="premiere-", dir=artifacts))
    plan_path, report_path, receipt_path = (folder / filename for filename in ("plan.json", "native.json", "receipt.json"))
    plan_path.write_text(json.dumps(compiled, indent=2) + "\n")
    cmd = [sys.executable, str(SCRIPTS / "native_build.py"), "--plan", str(plan_path), "--name", update_from or name,
           "--project", str(project), "--expect-project", expect_project, "--save", "--no-limiter",
           "--report", str(report_path), "--max-ops", str(max_ops)]
    if update_from is not None:
        cmd.extend(("--update", "--to", name))
    if resume:
        cmd.append("--resume")
    receipt = build_receipt.run(cmd, BACKEND_ID, label=name, watch=[str(folder)],
                                apps=["Adobe Premiere Pro"], outputs=[str(report_path)],
                                journals=[str(nb.journal_path(project, name))],
                                events_file=str(report_path.with_suffix(".events.json")),
                                status=build_status(evidence, True), provenance=provenance)
    build_receipt.write_atomic(receipt_path, receipt)
    if receipt.get("exit_code") != 0 or not report_path.is_file():
        return {"ok": False, "exit": receipt.get("exit_code"), "artifacts": [str(folder)], "readback": None,
                "provenance": provenance, **_status(build_status(evidence, False))}
    actual = json.loads(report_path.read_text()) | {"variant": variant}
    readback = verify(production, actual)
    artifacts = [str(plan_path), str(report_path), str(receipt_path)]
    if actual.get("saved") and (save := actual.get("last_verified_save") or {}).get("path"):
        artifacts.append(save["path"])
    ok = readback["ok"] and actual.get("saved") is True
    return {"ok": ok, "artifacts": artifacts, "readback": readback, "provenance": provenance,
            **_status(build_status(evidence, ok))}
