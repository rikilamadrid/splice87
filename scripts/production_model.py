#!/usr/bin/env python3
"""Application-independent production representation (SPLICE 87). Standard library only; never runs an app.

A production is the editor-neutral description of a film: tracks, clips (in/out, photo moves, reframing), titles
with an entrance/hold/exit lifecycle, shapes, maps, transitions, masks/mattes, audio (music, fades, ducks, SFX),
markers, variants (e.g. v9x16, composed on its own, never cropped), deliveries and provenance. Every element may
say how it is realised (`editability`, `editable_source`, `backend`).

The format is the neutral edit list the independence benchmark generators consume (times in seconds on the
timeline). `version` is optional: a document without one is read as version 1 (a legacy edit list) and
`wrap` adds it. Vocabulary is reused, not invented: marker/anchor ids are the av_timeline event ids
(`anchor_event`), `sfx` rows follow sound_plan/sfx_cues (`cue`, `anchor_t`, `relation`), titles carry the
motion_lifecycle lifecycle (`entrance`, `exit`), plan items keep edit_build's `in`/`duration`/`fit`/`audio`.

  production_model.py validate EDIT.json [--json]    exit 0 valid, 1 problems, 2 unreadable
  production_model.py describe EDIT.json [--json]    counts, operations, editability, variants
  production_model.py wrap EDIT.json                 print the document with `version` set (never writes)
"""
import argparse
import hashlib
import json
import math
import re
from fractions import Fraction
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

VERSION = 1
SCHEMA = "splice87.production/1"

# One vocabulary, shared with references/production.schema.json and references/backends/*.json.
SOURCE_AUDIO_USES = ("included", "ducked", "suppressed", "replaced", "removed")   # what happened to camera sound


def clip_sound(el, media_kind="video"):
    """Does this clip play its own camera sound? One rule for every backend: an explicit `audio` flag wins, then the
    recorded source_audio decision, and otherwise the camera sound is kept (silence is a decision, never a default)."""
    if media_kind != "video":
        return False
    if isinstance(el.get("audio"), bool):
        return el["audio"]
    sa = el.get("source_audio")
    if isinstance(sa, dict) and sa.get("use") in SOURCE_AUDIO_USES:
        return sa["use"] in ("included", "ducked")
    return True
EDITABILITY = ("native", "native-parametric", "rendered-overlay", "baked")
EDITABILITY_RANK = {v: i for i, v in enumerate(EDITABILITY)}          # lower is more editable
PROVENANCE_CLASSES = ("adapted", "original", "learned-idea")           # LICENSES/THIRD-PARTY.md conventions
TRACK_KINDS = ("video", "audio")
SECTIONS = ("clips", "titles", "shapes", "maps", "transitions", "sfx")  # element lists, in a scope
MEDIA_KINDS = ("image", "video", "audio")
RELATIONS = ("sync", "lead", "lag")
NTSC_RATES = {Fraction(alias): Fraction(num, 1001) for alias, num in (
    ("23.976", 24000), ("23.98", 24000), ("29.97", 30000), ("47.952", 48000),
    ("59.94", 60000), ("59.9401", 60000), ("119.88", 120000), ("119.8801", 120000),
)}
RESERVED_ID_TOKENS = (":dispatch", ":arrival", ":xf:", ":fx:", ":ax:", ":lim:")
HASH = re.compile(r"[0-9a-f]{64}", re.I)
FRAME_KEYS = {"start": "start_frame", "duration": "duration_frames", "end": "end_frame",
              "in": "in_frame", "out": "out_frame", "t": "time_frame", "hold": "hold_frames",
              "fade_in": "fade_in_frames", "fade_out": "fade_out_frames"}
TIMED_SECTIONS = (*SECTIONS, "music", "markers", "sections")
FLOAT_FRAME_TOLERANCE = Fraction(1, 100_000_000)
TRANSITION_ALIASES = {"whip": "whip_pan", "dissolve": "crossfade", "cross_dissolve": "crossfade",
                      "slide": "slide_left", "wipe": "directional_wipe", "zoom_through": "zoom_through"}

# Operations: what a backend can realise. Transitions are `transition.<type>` for any type.
BASE_OPS = ("clip", "clip.move", "clip.layout", "reframe.follow", "title", "title.plate", "title.counter",
            "shape.polyline", "shape.ellipse", "map", "matte", "audio.music", "audio.fade", "audio.duck",
            "audio.sfx", "marker")


class ProductionError(ValueError):
    pass


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ProductionError(f"cannot read {path}: {e}")


def _legacy_revision(doc):
    # The second benchmark used version for the creative revision. Its camera
    # and silence plans distinguish it from a future canonical schema version.
    return ("schema" not in doc and type(doc.get("version")) is int and doc["version"] == 2
            and isinstance(doc.get("cameras"), dict) and isinstance(doc.get("silence"), list))


def is_legacy(doc):
    return isinstance(doc, dict) and ("version" not in doc or _legacy_revision(doc))


def wrap(doc):
    """The same production with `version` (and `schema`) set; a legacy edit list is wrapped, never altered."""
    if not isinstance(doc, dict):
        raise ProductionError("a production is a JSON object")
    out = dict(doc)
    if _legacy_revision(doc):
        out["edit_revision"] = out.pop("version")
    out.setdefault("version", VERSION)
    out.setdefault("schema", SCHEMA)
    return out


# ---------------------------------------------------------------- validation
def _num(x):
    return type(x) is int or type(x) is float and math.isfinite(x)


def rate(value):
    """Return a positive rational rate. An explicit ratio is used exactly."""
    try:
        if isinstance(value, dict):
            num, den = value["numerator"], value["denominator"]
            if type(num) is not int or type(den) is not int or num <= 0 or den <= 0:
                raise ValueError
            result = Fraction(num, den)
        else:
            result = Fraction(str(value))
            if "/" not in str(value):
                result = next((exact for alias, exact in NTSC_RATES.items()
                               if abs(result - alias) < Fraction(1, 10000)), result)
        if result <= 0:
            raise ValueError
        return result
    except (ValueError, KeyError, ZeroDivisionError) as exc:
        raise ProductionError(f"invalid frame rate {value!r}") from exc


def frame(seconds, frame_rate):
    """Return a frame index and offset. A genuine off-grid value has no frame index."""
    exact = Fraction(str(seconds)) * frame_rate
    nearest = round(exact)
    offset = abs(exact - nearest)
    return (nearest if offset <= FLOAT_FRAME_TOLERANCE else None), float(offset)


def scope_rate(scope, parent=None):
    """Read the scope's own rate or inherit the parent's rate for a variant."""
    if "rate" in scope:
        return rate(scope["rate"])
    if "fps" in scope:
        return rate(scope["fps"])
    if parent is not None:
        return scope_rate(parent)
    raise ProductionError("a production requires rate or fps")


def _rows(scope, section):
    value = scope.get(section, [])
    if section == "music" and isinstance(value, dict):
        return [value]
    return value if isinstance(value, list) else []


def _timed(row, grid, source_grid, where, errors, warnings, exact):
    """Make a validation view in seconds and retain integer frame evidence."""
    view, frames = dict(row), {}
    for key, frame_key in FRAME_KEYS.items():
        local_rate = source_grid if key in ("in", "out") else grid
        seconds, number = row.get(key), row.get(frame_key)
        if frame_key in row and (type(number) is not int or number < 0):
            errors.append(f"{where}.{frame_key}: expected a non-negative integer")
            continue
        if _num(seconds):
            inferred, distance = frame(seconds, local_rate)
            if frame_key in row and number != inferred:
                errors.append(f"{where}.{frame_key}: conflicts with {key} at {local_rate} fps")
            elif inferred is None:
                (errors if exact else warnings).append(
                    f"{where}.{key}: {seconds!r} is off the {local_rate} fps grid by {distance:.6g} frames")
            frames[frame_key] = inferred
        elif frame_key in row:
            if key in row and seconds is not None:
                errors.append(f"{where}.{key}: expected a number")
            frames[frame_key] = number
            view[key] = float(Fraction(number, 1) / local_rate)
    return view, frames


def _timed_element(row, grid, source_grid, where, errors, warnings, exact):
    """Provide the same nested seconds view to validation and every adapter."""
    data, frames = _timed(row, grid, source_grid, where, errors, warnings, exact)
    for phase in ("entrance", "exit"):
        if isinstance(row.get(phase), dict):
            data[phase], _ = _timed(row[phase], grid, grid, f"{where}.{phase}", errors, warnings, exact)
    for field in ("keyframes", "mask_keyframes"):
        if isinstance(row.get(field), dict):
            data[field] = {
                prop: [_timed(point, grid, grid, f"{where}.{field}.{prop}[{j}]", errors, warnings, exact)[0]
                       if isinstance(point, dict) else point for j, point in enumerate(points)]
                if isinstance(points, list) else points for prop, points in row[field].items()
            }
    return data, frames


def _validation_view(scope, parent, media, label, errors, warnings, exact):
    try:
        grid = scope_rate(scope, parent)
        if "rate" in scope and "fps" in scope and rate(scope["fps"]) != grid:
            errors.append(f"{label}fps conflicts with rate")
    except ProductionError as exc:
        errors.append(f"{label}{exc}")
        return scope
    view, _ = _timed(scope, grid, grid, label.rstrip(".") or "production", errors, warnings, exact)
    for section in TIMED_SECTIONS:
        if section not in scope:
            continue
        if not isinstance(scope[section], list) and not (section == "music" and isinstance(scope[section], dict)):
            errors.append(f"{label}{section}: expected a list of objects")
            view[section] = []
            continue
        normalised = []
        for i, row in enumerate(_rows(scope, section)):
            if not isinstance(row, dict):
                normalised.append(row)
                continue
            where = f"{label}{section}[{i}]"
            asset_id = row.get("media")
            asset = media.get(asset_id, {}) if isinstance(asset_id, str) else {}
            try:
                source_grid = rate(asset["rate"]) if "rate" in asset else grid
            except ProductionError:
                source_grid = grid  # the invalid media rate is reported by check()
            data, _ = _timed_element(row, grid, source_grid, where, errors, warnings, exact)
            if _num(data.get("out")) and _num(data.get("in", 0)) and data["out"] <= data.get("in", 0):
                errors.append(f"{where}.out must be after in")
            normalised.append(data)
        view[section] = normalised
    return view


def _id_problem(value):
    return (not isinstance(value, str) or not value.strip() or value != value.strip() or value.startswith("@")
            or any(token in value for token in RESERVED_ID_TOKENS)
            or any(ord(char) < 32 for char in value))


def _identities(scope, label, seen, problems, sections):
    for section in sections:
        for i, row in enumerate(_rows(scope, section)):
            if not isinstance(row, dict):
                continue
            key, where = row.get("id"), f"{label}{section}[{i}]"
            if _id_problem(key):
                problems.append(f"{where}: id is empty, invalid or reserved")
            elif key in seen:
                problems.append(f"{where}: duplicate id {key!r} (also in {seen[key]})")
            else:
                seen[key] = where


def _ref(value, index):
    return isinstance(value, str) and value in index


def _keyframes(kf, where, probs):
    if not isinstance(kf, dict):
        probs.append(f"{where}: keyframes must be an object of property -> [{{t, v}}]")
        return
    for prop, pts in kf.items():
        if not isinstance(pts, list) or not pts:
            probs.append(f"{where}: keyframes.{prop} must be a non-empty list")
            continue
        last = -1.0
        for j, p in enumerate(pts):
            if not (isinstance(p, dict) and _num(p.get("t")) and _num(p.get("v"))):
                probs.append(f"{where}: keyframes.{prop}[{j}] needs numeric t and v")
                continue
            if p["t"] < last:
                probs.append(f"{where}: keyframes.{prop} times must not go backwards")
            last = p["t"]


def _lifecycle(el, where, probs, warns):
    for phase in ("entrance", "exit"):
        v = el.get(phase)
        if v is None:
            continue
        if not (isinstance(v, dict) and isinstance(v.get("type"), str) and v["type"]):
            probs.append(f"{where}: {phase} needs a type")
            continue
        if v.get("duration") is not None and not (_num(v["duration"]) and v["duration"] >= 0):
            probs.append(f"{where}: {phase}.duration must be a number >= 0")
    if el.get("hold") is not None and not (_num(el["hold"]) and el["hold"] >= 0):
        probs.append(f"{where}: hold must be a number >= 0 (seconds fully readable)")
    ent, ex = (el.get(phase) if isinstance(el.get(phase), dict) else {} for phase in ("entrance", "exit"))
    dur = el.get("duration")
    if all(_num(x) for x in (ent.get("duration", 0), ex.get("duration", 0), dur)):
        if ent.get("duration", 0) + ex.get("duration", 0) > dur + 1e-6:
            probs.append(f"{where}: entrance + exit last longer than the element ({dur} s): no hold left")


def _realisation(el, where, probs):
    ed = el.get("editability")
    if ed is not None and ed not in EDITABILITY:
        probs.append(f"{where}: editability {ed!r} is not one of {', '.join(EDITABILITY)}")
    src = el.get("editable_source")
    if src is not None and not (isinstance(src, dict) and isinstance(src.get("path"), str) and src["path"]):
        probs.append(f"{where}: editable_source needs a path (and optionally engine, sha256)")
    if ed == "rendered-overlay" and not src:
        probs.append(f"{where}: a rendered-overlay needs its editable_source (the retained JSON/source)")
    if el.get("backend") is not None and not (isinstance(el["backend"], str) and el["backend"]):
        probs.append(f"{where}: backend must be a backend id")
    sa = el.get("source_audio")
    if sa is not None:
        if not (isinstance(sa, dict) and sa.get("use") in SOURCE_AUDIO_USES):
            probs.append(f"{where}: source_audio.use must be one of {', '.join(SOURCE_AUDIO_USES)}")
        else:
            if sa["use"] in ("suppressed", "replaced", "removed") and not (isinstance(sa.get("reason"), str) and sa["reason"].strip()):
                probs.append(f"{where}: source_audio {sa['use']} needs a reason (quality, privacy, story)")
            if sa["use"] in ("included", "ducked") and el.get("audio") is False:
                probs.append(f"{where}: source_audio {sa['use']} contradicts audio: false")
            if sa["use"] in ("suppressed", "replaced", "removed") and el.get("audio") is True:
                probs.append(f"{where}: source_audio {sa['use']} contradicts audio: true")
    if el.get("people") is not None and not (isinstance(el["people"], list) and all(isinstance(x, str) for x in el["people"])):
        probs.append(f"{where}: people is a list of participant ids")
    pv = el.get("provenance")
    if pv is not None:
        if not (isinstance(pv, dict) and pv.get("class") in PROVENANCE_CLASSES):
            probs.append(f"{where}: provenance.class must be one of {', '.join(PROVENANCE_CLASSES)}")


def _scope(sc, label, tracks, media, markers, probs, warns):
    """Validate one scope: the default edit or one variant. Returns the element ids."""
    ids, clip_ids = {}, set()
    for sec in SECTIONS:
        rows = sc.get(sec, [])
        if not isinstance(rows, list):
            probs.append(f"{label}{sec}: must be a list")
            continue
        for i, el in enumerate(rows):
            where = f"{label}{sec}[{i}] ({el.get('id') if isinstance(el, dict) else '?'})"
            if not isinstance(el, dict):
                probs.append(f"{where}: not an object")
                continue
            eid = el.get("id")
            if not isinstance(eid, str) or not eid:
                probs.append(f"{where}: id must be a non-empty string")
            elif eid in ids:
                probs.append(f"{where}: duplicate id (also in {ids[eid]})")
            else:
                ids[eid] = sec
            if sec == "clips" and isinstance(eid, str):
                clip_ids.add(eid)
            if sec != "transitions" and sec != "maps" or "start" in el:
                if not (_num(el.get("start")) and el["start"] >= 0):
                    probs.append(f"{where}: start must be a number >= 0")
            if sec != "transitions":
                if not (_num(el.get("duration")) and el["duration"] > 0):
                    probs.append(f"{where}: duration must be a number > 0")
            if sec in ("clips", "titles", "shapes", "sfx") and not _ref(el.get("track"), tracks):
                probs.append(f"{where}: track {el.get('track')!r} is not in tracks")
            if sec in ("clips", "sfx"):
                if not _ref(el.get("media"), media):
                    probs.append(f"{where}: media {el.get('media')!r} is not in media")
                if el.get("in") is not None and not (_num(el["in"]) and el["in"] >= 0):
                    probs.append(f"{where}: in must be a number >= 0")
            if sec == "clips":
                if el.get("keyframes") is not None:
                    _keyframes(el["keyframes"], where, probs)
                if el.get("subject_track") is not None and not isinstance(el["subject_track"], str):
                    probs.append(f"{where}: subject_track must be a path to a tracking file")
            if sec == "titles":
                if not isinstance(el.get("text"), str) or not el["text"]:
                    probs.append(f"{where}: text must be a non-empty string")
                if "entrance" not in el and not isinstance(el.get("motion"), dict):
                    probs.append(f"{where}: a title needs an entrance (lifecycle: entrance, hold, exit)")
            if sec in ("clips", "titles", "shapes"):
                _lifecycle(el, where, probs, warns)
                a = el.get("anchor_event")
                if a is not None and markers and not _ref(a, markers):
                    warns.append(f"{where}: anchor_event {a!r} is not a marker id")
            if sec == "sfx":
                if el.get("relation") not in (None,) + RELATIONS:
                    probs.append(f"{where}: relation must be one of {', '.join(RELATIONS)}")
                if el.get("gain_db") is not None and not _num(el["gain_db"]):
                    probs.append(f"{where}: gain_db must be a number")
            if sec == "shapes" and not isinstance(el.get("kind"), str):
                probs.append(f"{where}: kind must name the shape (polyline, ellipse, ...)")
            _realisation(el, where, probs)
    for i, tr in enumerate(sc.get("transitions", []) if isinstance(sc.get("transitions", []), list) else []):
        if not isinstance(tr, dict):
            continue
        where = f"{label}transitions[{i}] ({tr.get('id')})"
        if not isinstance(tr.get("type"), str) or not tr["type"]:
            probs.append(f"{where}: type must be a non-empty string")
        for end in ("from", "to"):
            if not _ref(tr.get(end), clip_ids):
                probs.append(f"{where}: {end} {tr.get(end)!r} is not a clip in this edit")
        if not (_num(tr.get("duration")) and tr["duration"] >= 0):
            probs.append(f"{where}: duration must be a number >= 0")
        if tr.get("overlay") is not None and not _ref(tr["overlay"], clip_ids):
            probs.append(f"{where}: overlay {tr['overlay']!r} is not a clip in this edit")
        if tr.get("mask") is not None and not _ref(tr["mask"], media):
            warns.append(f"{where}: mask {tr['mask']!r} is not a media id")
        if tr.get("mask_keyframes") is not None:
            _keyframes(tr["mask_keyframes"], where, probs)
    return ids


def _music(m, tracks, media, probs, label=""):
    rows = m if isinstance(m, list) else [m]
    for i, row in enumerate(rows):
        where = f"{label}music[{i}] ({row.get('id') if isinstance(row, dict) else '?'})"
        if not isinstance(row, dict):
            probs.append(f"{where}: not an object")
            continue
        if not _ref(row.get("media"), media):
            probs.append(f"{where}: media {row.get('media')!r} is not in media")
        if not _ref(row.get("track"), tracks):
            probs.append(f"{where}: track {row.get('track')!r} is not in tracks")
        for k in ("start", "duration", "fade_in", "fade_out"):
            if row.get(k) is not None and not (_num(row[k]) and row[k] >= 0):
                probs.append(f"{where}: {k} must be a number >= 0")
        if row.get("gain_db") is not None and not _num(row["gain_db"]):
            probs.append(f"{where}: gain_db must be a number")
        duck = row.get("duck", [])
        if not isinstance(duck, list):
            probs.append(f"{where}: duck must be a list")
            duck = []
        for j, d in enumerate(duck):
            if not (isinstance(d, dict) and _num(d.get("db")) and (d.get("under") or _num(d.get("t")))):
                probs.append(f"{where}: duck[{j}] needs db and either under (a clip id) or t")
        _realisation(row, where, probs)


def check(doc):
    """-> {"errors": [...], "warnings": [...], "legacy": bool}. Reads only; the benchmark edit list passes as is."""
    probs, warns = [], []
    if not isinstance(doc, dict):
        return {"errors": ["a production is a JSON object"], "warnings": [], "legacy": False}
    legacy = is_legacy(doc)
    try:
        json.dumps(doc, allow_nan=False)
    except (ValueError, TypeError) as exc:
        return {"errors": [f"invalid JSON value: {exc}"], "warnings": [], "legacy": legacy}
    if "schema" in doc and doc["schema"] != SCHEMA:
        probs.append(f"schema must be {SCHEMA}")
    if legacy:
        warns.append("legacy edit list: read as canonical version 1 (wrap adds its schema)")
    elif type(doc.get("version")) is not int or doc["version"] != VERSION:
        probs.append(f"version must be {VERSION}")
    for k in ("width", "height"):
        if not (isinstance(doc.get(k), int) and not isinstance(doc.get(k), bool) and doc[k] > 0):
            probs.append(f"{k} must be a positive integer")
    exact = "rate" in doc or isinstance(doc.get("variants"), dict) and any(
        isinstance(v, dict) and "rate" in v for v in doc["variants"].values())
    media = {}
    for section in ("media", "tracks", "deliveries"):
        if section in doc and not isinstance(doc[section], list):
            probs.append(f"{section}: must be a list")
    for i, m in enumerate(_rows(doc, "media")):
        where = f"media[{i}] ({m.get('id') if isinstance(m, dict) else '?'})"
        if not (isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]):
            probs.append(f"{where}: id must be a non-empty string")
        elif m["id"] in media:
            probs.append(f"{where}: duplicate id")
        else:
            media[m["id"]] = m
            if m.get("kind") not in MEDIA_KINDS:
                probs.append(f"{where}: kind must be one of {', '.join(MEDIA_KINDS)}")
            if not isinstance(m.get("file"), str) or not m["file"]:
                probs.append(f"{where}: file must be a path relative to the sources folder")
            if (exact or "sha256" in m) and not (isinstance(m.get("sha256"), str) and HASH.fullmatch(m["sha256"])):
                probs.append(f"{where}: sha256 must be a 64-digit asset digest")
            if "rate" in m:
                try:
                    rate(m["rate"])
                except ProductionError as exc:
                    probs.append(f"{where}: {exc}")
            if m.get("provenance") is not None:
                _realisation({"provenance": m["provenance"]}, where, probs)
    tracks = {}
    for i, t in enumerate(_rows(doc, "tracks")):
        if not (isinstance(t, dict) and isinstance(t.get("id"), str) and t.get("kind") in TRACK_KINDS):
            probs.append(f"tracks[{i}]: needs an id and kind {' or '.join(TRACK_KINDS)}")
        elif t["id"] in tracks:
            probs.append(f"tracks[{i}]: duplicate id {t['id']!r}")
        else:
            tracks[t["id"]] = t["kind"]
    if not tracks:
        probs.append("tracks must list at least one track")
    view = _validation_view(doc, None, media, "", probs, warns, exact)
    if view.get("duration") is not None and not (_num(view["duration"]) and view["duration"] > 0):
        probs.append("duration must be a number > 0")
    seen = {}
    _identities(doc, "", seen, probs, (*TIMED_SECTIONS, "media", "tracks", "deliveries"))
    markers = set()
    for i, m in enumerate(_rows(view, "markers")):
        if not (isinstance(m, dict) and isinstance(m.get("id"), str) and _num(m.get("t")) and m["t"] >= 0):
            probs.append(f"markers[{i}]: needs an id and t >= 0 (an av_timeline event id and time)")
        else:
            markers.add(m["id"])
    for i, s in enumerate(_rows(view, "sections")):
        if not (isinstance(s, dict) and _num(s.get("start")) and _num(s.get("end")) and s["end"] > s["start"]):
            probs.append(f"sections[{i}]: needs start < end")
    _scope(view, "", tracks, media, markers, probs, warns)
    if "music" in view:
        _music(view["music"], tracks, media, probs)
    variants = doc.get("variants", {})
    if not isinstance(variants, dict):
        probs.append("variants must be an object of id -> an edit that replaces the default one")
        variants = {}
    for vid, v in variants.items():
        if not isinstance(v, dict):
            probs.append(f"variants.{vid}: not an object")
            continue
        for k in ("width", "height"):
            if not (type(v.get(k)) is int and v[k] > 0):
                probs.append(f"variants.{vid}: {k} must be a positive integer")
        label = f"variants.{vid}."
        if _id_problem(vid) or vid == "default" or ":" in vid:
            probs.append(f"{label} invalid or reserved variant id")
        _identities(v, label, seen if exact or "rate" in v else {}, probs, TIMED_SECTIONS)
        variant_view = _validation_view(v, doc, media, label, probs, warns, exact or "rate" in v)
        _scope(variant_view, label, tracks, media, markers, probs, warns)
        if "music" in variant_view:
            _music(variant_view["music"], tracks, media, probs, label)
    for i, d in enumerate(_rows(doc, "deliveries")):
        if not (isinstance(d, dict) and isinstance(d.get("id"), str)):
            probs.append(f"deliveries[{i}]: needs an id")
        elif d.get("variant") is not None and not _ref(d["variant"], variants):
            probs.append(f"deliveries[{i}] ({d['id']}): variant {d['variant']!r} is not in variants")
    return {"errors": probs, "warnings": warns, "legacy": legacy}


def validate(doc):
    """-> list of problems (empty when valid), like av_timeline.validate."""
    return check(doc)["errors"]


# ---------------------------------------------------------------- operations
def _transition_op(tr):
    t = str(tr.get("type") or "").replace("-", "_")
    t = TRANSITION_ALIASES.get(t, t)
    return f"transition.{t}"


def element_ops(doc, variant=None):
    """The operations a scope asks for: [{"id", "section", "op", "scope", "editability"}], in document order.

    Refinements come from the element itself: keyframes make a move, subject_track a reframing track, plate and
    counter their own operations, `duck` an audio.duck. A variant's own element list replaces the default one."""
    sc = doc if variant is None else (doc.get("variants") or {}).get(variant)
    if sc is None:
        raise ProductionError(f"no variant {variant!r}")
    scope = variant or "default"
    out = []

    def add(el, sec, op):
        out.append({"id": el.get("id"), "section": sec, "op": op, "scope": scope,
                    "editability": el.get("editability"), "backend": el.get("backend")})

    for el in sc.get("clips", []):
        add(el, "clips", "clip")
        if el.get("keyframes") and not el.get("layout"):
            add(el, "clips", "clip.move")
        if el.get("layout") or el.get("frame"):
            add(el, "clips", "clip.layout")
        if el.get("subject_track"):
            add(el, "clips", "reframe.follow")
        if el.get("blend"):
            add(el, "clips", "matte" if "matte" in str(el["blend"]) else "clip")
    for el in sc.get("titles", []):
        add(el, "titles", "title")
        if el.get("plate"):
            add(el, "titles", "title.plate")
        if el.get("counter"):
            add(el, "titles", "title.counter")
    for el in sc.get("shapes", []):
        add(el, "shapes", f"shape.{el.get('kind') or 'polyline'}")
    for el in sc.get("maps", []):
        add(el, "maps", "map")
    for el in sc.get("transitions", []):
        add(el, "transitions", _transition_op(el))
        if el.get("mask"):
            add(el, "transitions", "matte")
    for el in sc.get("sfx", []):
        add(el, "sfx", "audio.sfx")
    for el in _rows(sc, "music"):
        add(el, "music", "audio.music")
        if any(el.get(key) for key in ("fade_in", "fade_out", "fade_in_frames", "fade_out_frames")):
            add(el, "music", "audio.fade")
        if el.get("duck") or el.get("automation"):
            add(el, "music", "audio.duck")
    for el in _rows(sc, "markers"):
        add(el, "markers", "marker")
    return out


def all_ops(doc):
    """Every scope's operations: the default edit first, then each variant."""
    rows = element_ops(doc)
    for vid in (doc.get("variants") or {}):
        rows += element_ops(doc, vid)
    return rows


# ---------------------------------------------------------------- execution, diffs and readback
def digest(value):
    """Stable content hash for JSON-compatible state."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _clock(number, frame_number, grid):
    if frame_number is not None:
        return {"frame": frame_number, "rate": [grid.numerator, grid.denominator]}
    return {"seconds": str(Fraction(str(number)))} if _num(number) else None


def _element_rows(doc, name, scope):
    grid = scope_rate(scope, doc if name is not None else None)
    label = name or "default"
    media = {asset["id"]: asset for asset in _rows(doc, "media")}
    ops = {}
    for op in element_ops(doc, name):
        ops.setdefault(op["id"], []).append(op["op"])
    for section in TIMED_SECTIONS:
        for original in _rows(scope, section):
            asset = media.get(original.get("media"))
            source_grid = rate(asset["rate"]) if asset and "rate" in asset else grid
            data, frames = _timed_element(original, grid, source_grid, "", [], [], False)
            start = _clock(data.get("start"), frames.get("start_frame"), grid)
            end = _clock(data.get("end"), frames.get("end_frame"), grid)
            if _num(data.get("start")) and _num(data.get("duration")):
                if frames.get("start_frame") is not None and frames.get("duration_frames") is not None:
                    end = _clock(None, frames["start_frame"] + frames["duration_frames"], grid)
                else:
                    end = {"seconds": str(Fraction(str(data["start"])) + Fraction(str(data["duration"])))}
            placement = {"track": data.get("track"), "start": start, "end": end,
                         "event": _clock(data.get("t"), frames.get("time_frame"), grid)}
            body = {key: value for key, value in original.items()
                    if key not in FRAME_KEYS and key not in FRAME_KEYS.values() and key not in ("id", "track")}
            for key, frame_key in FRAME_KEYS.items():
                if key in ("start", "end", "t"):
                    continue
                clock = _clock(data.get(key), frames.get(frame_key), source_grid if key in ("in", "out") else grid)
                if clock is not None:
                    body[key] = clock
            if asset is not None:
                # Match by stable media ID and bind the actual bytes where a digest
                # is available. A verified relink of identical bytes is portable.
                body["asset"] = {key: value for key, value in asset.items()
                                 if key != "file" or not asset.get("sha256")}
            yield {"key": f"{label}:{original['id']}", "scope": label, "id": original["id"], "section": section,
                   "placement": placement, "frames": frames, "element": data, "ops": list(dict.fromkeys(ops.get(original["id"], []))),
                   "digest": digest({"section": section, "content": body})}


def elements(doc, variant=None):
    """Stable, frame-aware records for the default edit and its independent variants.

    Pass a variant ID or 'default' to limit the scope. Frame indexes remain null
    for legacy off-grid values. The seconds stay available to legacy adapters.
    """
    problems = validate(doc)
    if problems:
        raise ProductionError("; ".join(problems))
    variants = doc.get("variants") or {}
    if variant == "default":
        return list(_element_rows(doc, None, doc))
    if variant is not None:
        if variant not in variants:
            raise ProductionError(f"no variant {variant!r}")
        return list(_element_rows(doc, variant, variants[variant]))
    return [*list(_element_rows(doc, None, doc)),
            *(row for name, scope in variants.items() for row in _element_rows(doc, name, scope))]


def _indexed(doc):
    rows = {row["key"]: row for row in elements(doc)}
    for name, scope in (("default", doc), *(doc.get("variants") or {}).items()):
        grid = scope_rate(scope, doc)
        duration = scope.get("duration", doc.get("duration"))
        duration_frames = scope.get("duration_frames")
        if duration_frames is None and _num(duration):
            duration_frames = frame(duration, grid)[0]
        if duration_frames is None and "duration" not in scope and "duration_frames" in doc:
            inherited = Fraction(doc["duration_frames"]) / scope_rate(doc)
            inherited_frames = inherited * grid
            duration_frames = inherited_frames.numerator if inherited_frames.denominator == 1 else None
            duration = float(inherited)
        config = {"size": [scope["width"], scope["height"]], "rate": [grid.numerator, grid.denominator],
                  "duration": _clock(duration, duration_frames, grid), "tracks": doc["tracks"]}
        rows[f"{name}:@timeline"] = {"digest": digest(config), "placement": None}
    return rows


def diff(old, new):
    """Changes keyed by stable scope and element ID. Timeline settings are also tracked."""
    before, after = _indexed(old), _indexed(new)
    result = {"added": [], "removed": [], "moved": [], "changed": [], "unchanged": []}
    for key in sorted(before.keys() | after.keys()):
        if key not in before:
            kind = "added"
        elif key not in after:
            kind = "removed"
        elif before[key]["digest"] != after[key]["digest"]:
            kind = "changed"
        elif before[key]["placement"] != after[key]["placement"]:
            kind = "moved"
        else:
            kind = "unchanged"
        result[kind].append(key)
    return result


def readback(intended, actual):
    """Compare an intended edit against observed project state in the canonical model.

    Adapters supply only facts observed from the re-read project. They must
    preserve the original IDs in editable project metadata or a verified map.
    """
    want, got = _indexed(intended), _indexed(actual)
    result = {"missing": sorted(want.keys() - got.keys()), "unexpected": sorted(got.keys() - want.keys()),
              "misplaced": [], "content": []}
    for key in sorted(want.keys() & got.keys()):
        for prop, label in (("placement", "misplaced"), ("digest", "content")):
            if want[key][prop] != got[key][prop]:
                result[label].append({"key": key, "want": want[key][prop], "got": got[key][prop]})
    return {"ok": not any(result.values()), **result}


# ---------------------------------------------------------------- describe
def describe(doc):
    res = check(doc)
    ops = all_ops(doc) if not res["errors"] else []
    by_op, by_ed = {}, {}
    for r in ops:
        by_op[r["op"]] = by_op.get(r["op"], 0) + 1
        by_ed[r["editability"] or "unrecorded"] = by_ed.get(r["editability"] or "unrecorded", 0) + 1
    variants = {}
    for vid, v in (doc.get("variants") if isinstance(doc.get("variants"), dict) else {}).items():
        if isinstance(v, dict):
            variants[vid] = {"size": [v.get("width"), v.get("height")],
                             "elements": sum(len(_rows(v, s)) for s in SECTIONS)}
    return {"name": doc.get("name"), "version": doc.get("version", f"{VERSION} (legacy: no version field)"),
            "size": [doc.get("width"), doc.get("height")], "fps": doc.get("fps"), "duration": doc.get("duration"),
            "tracks": [t.get("id") for t in _rows(doc, "tracks") if isinstance(t, dict)],
            "elements": {s: len(_rows(doc, s)) for s in SECTIONS}
            | {"music": len(doc["music"]) if isinstance(doc.get("music"), list) else int(bool(doc.get("music"))),
               "markers": len(_rows(doc, "markers"))},
            "variants": variants, "operations": dict(sorted(by_op.items())),
            "editability": by_ed, "deliveries": [d.get("id") for d in _rows(doc, "deliveries") if isinstance(d, dict)],
            "valid": not res["errors"], "problems": len(res["errors"]), "warnings": len(res["warnings"])}


def main(argv=None):
    ap = argparse.ArgumentParser(description="SPLICE 87 production model (see references/backends.md)")
    sub = ap.add_subparsers(dest="verb", required=True)
    for name in ("validate", "describe", "wrap"):
        p = sub.add_parser(name)
        p.add_argument("production")
        if name != "wrap":
            p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        doc = read_json(a.production)
    except ProductionError as e:
        print(e, file=sys.stderr)
        return 2
    if a.verb == "wrap":
        try:
            print(json.dumps(wrap(doc), indent=1, ensure_ascii=False))
        except ProductionError as e:
            print(e, file=sys.stderr)
            return 2
        return 0
    if a.verb == "validate":
        res = check(doc)
        if a.json:
            print(json.dumps(res, indent=1))
        else:
            for p in res["errors"]:
                print(f"problem: {p}")
            for w in res["warnings"]:
                print(f"note: {w}")
            print("valid production" if not res["errors"] else f"{len(res['errors'])} problem(s)")
        return 1 if res["errors"] else 0
    if not isinstance(doc, dict):
        print("a production is a JSON object", file=sys.stderr)
        return 2
    d = describe(doc)
    if a.json:
        print(json.dumps(d, indent=1))
    else:
        print(f"{d['name']}: {d['size'][0]}x{d['size'][1]} @ {d['fps']} fps, {d['duration']} s, version {d['version']}")
        print("elements: " + ", ".join(f"{k} {v}" for k, v in d["elements"].items() if v))
        print("variants: " + (", ".join(f"{k} {v['size'][0]}x{v['size'][1]} ({v['elements']} elements)"
                                        for k, v in d["variants"].items()) or "none"))
        print("operations: " + ", ".join(f"{k} {v}" for k, v in d["operations"].items()))
        print("editability: " + ", ".join(f"{k} {v}" for k, v in d["editability"].items()))
        print("valid" if d["valid"] else f"{d['problems']} problem(s): run validate")
    return 0


if __name__ == "__main__":
    sys.exit(main())
