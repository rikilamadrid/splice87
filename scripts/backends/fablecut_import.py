"""Read a saved FableCut project back into the canonical production, for the fields this mapping can verify.

The staged plan (the exact native document SPLICE 87 wrote) is compared with the project FableCut saved. Each
difference must be one of the mapped editable fields below, on an element that exists in the canonical production,
and land on the production's frame grid. Anything else (an added or removed clip, a changed effect, keyframe,
transition, media file, or an off-grid time) refuses the whole import with the list of what could not be mapped;
nothing is dropped and the canonical production is never partly updated.

Mapped fields:
  clips   start, in, duration                    -> start_frame, in_frame, duration_frames (and seconds)
  titles  start, duration, props.text, props.x/y, props.fontSize, props.color -> timing, text, pos, size, color
  sfx     start, props.gain                      -> start_frame, gain_db
"""

from copy import deepcopy
from fractions import Fraction

import production_model as pm

TIMING = ("start", "in", "duration")
TITLE_PROPS = {"text": "text", "fontSize": "size", "color": "color"}
SECTIONS = ("clips", "titles", "sfx")


class ImportRefused(ValueError):
    def __init__(self, problems):
        super().__init__("; ".join(problems))
        self.problems = problems


def _scope(production, variant):
    return production if variant in (None, "default") else production["variants"][variant]


def _rows(scope):
    return {row["id"]: (section, row) for section in SECTIONS for row in scope.get(section, []) or []}


def _frame(seconds, rate):
    frames = Fraction(str(seconds)) * rate
    nearest = round(frames)
    return nearest if abs(frames - nearest) <= Fraction(1, 1000) else None


def _source_rate(media, timeline_rate):
    """in/out live on the media's own rate when it declares one (as in production_model), else the timeline's."""
    return pm.rate(media["rate"]) if media and "rate" in media else timeline_rate


def _set_time(row, key, seconds, rate, problems, where):
    """start/duration on the timeline grid; in on the media's own grid (source_grid). out follows in + duration."""
    frame = _frame(seconds, rate)
    if frame is None:
        problems.append(f"{where}.{key}: {seconds} s is not on the {rate} fps frame grid")
        return
    frame_key = {"start": "start_frame", "in": "in_frame", "duration": "duration_frames"}[key]
    uses_frames = frame_key in row or key not in row          # keep the form (frames or seconds) the row uses
    if uses_frames:
        row[frame_key] = frame
    if key in row or not uses_frames:
        row[key] = float(Fraction(frame) / rate)


def _settle_out(row, source_rate, timeline_rate):
    """A clip that carries out keeps out = in + duration after a trim or duration edit."""
    if "out" not in row and "out_frame" not in row:
        return
    start = Fraction(row["in_frame"]) / source_rate if "in_frame" in row else Fraction(str(row.get("in", 0)))
    length = Fraction(row["duration_frames"]) / timeline_rate if "duration_frames" in row \
        else Fraction(str(row["duration"]))
    out = start + length
    if "out" in row:
        row["out"] = float(out)
    if "out_frame" in row:
        frame = _frame(out, source_rate)
        if frame is None:
            raise ValueError(f"{row['id']}: the new source out {float(out)} s is off the source frame grid")
        row["out_frame"] = frame


def import_changes(production, staged, saved, variant="default"):
    """(new_production, changes) or ImportRefused. staged: the plan.json the adapter wrote; saved: FableCut's file."""
    new = deepcopy(production)
    scope = _scope(new, variant)
    rate = pm.scope_rate(_scope(production, variant), production)
    rows = _rows(scope)
    width, height = staged["width"], staged["height"]
    staged_clips = {c["id"]: c for c in staged["clips"]}
    saved_clips = {c["id"]: c for c in saved.get("clips", [])}
    problems, changes = [], []
    for cid in sorted(saved_clips.keys() - staged_clips.keys()):
        problems.append(f"{cid}: added in the editor; add it to the production instead")
    for cid in sorted(staged_clips.keys() - saved_clips.keys()):
        problems.append(f"{cid}: removed in the editor; remove it from the production instead")
    for field in ("width", "height", "fps", "media", "markers"):
        if field in staged and _differs(staged[field], saved.get(field)):
            problems.append(f"{field}: changed in the editor and has no mapping back")
    by_id = lambda tracks: sorted((t.get("id"), t.get("kind")) for t in tracks or [])   # FableCut sorts tracks on load
    if by_id(staged.get("tracks")) != by_id(saved.get("tracks")):
        problems.append("tracks: changed in the editor and has no mapping back")
    for cid in sorted(staged_clips.keys() & saved_clips.keys()):
        want, have = staged_clips[cid], saved_clips[cid]
        diffs = []
        _walk(want, have, "", diffs)
        for path in _added(want, have, ""):
            problems.append(f"{cid}: {path.lstrip('.')} was added in the editor and has no mapping back")
        if not diffs:
            continue
        if cid not in rows:
            problems.append(f"{cid}: changed, but it has no canonical element (music and transitions are not mapped)")
            continue
        section, row = rows[cid]
        media = next((m for m in production.get("media", []) if m["id"] == row.get("media")), {})
        source_rate = _source_rate(media, rate)
        for path, _, value in diffs:
            where = f"{section}.{cid}"
            key = path.lstrip(".")
            if key in TIMING and (section != "sfx" or key == "start"):
                _set_time(row, key, value, source_rate if key == "in" else rate, problems, where)
            elif section == "titles" and key.startswith("props.") and key[6:] in TITLE_PROPS:
                row[TITLE_PROPS[key[6:]]] = value
            elif section == "titles" and key in ("props.x", "props.y"):
                row.setdefault("pos", {})[key[-1]] = round(value / (width if key[-1] == "x" else height), 4)
            elif section == "sfx" and key == "props.gain":
                row["gain_db"] = value
            else:
                problems.append(f"{where}: {key} changed and has no mapping back")
                continue
            changes.append({"element": cid, "section": section, "field": key, "from": _get(want, key),
                            "to": value})
    for change in changes:
        section, row = rows[change["element"]]
        if section == "clips" and change["field"] in ("in", "duration"):
            media = next((m for m in production.get("media", []) if m["id"] == row.get("media")), {})
            try:
                _settle_out(row, _source_rate(media, rate), rate)
            except ValueError as error:
                problems.append(str(error))
    if problems:
        return ImportRefused(problems)
    try:
        pm.elements(new, variant)                       # the revision must still be a valid exact production
    except pm.ProductionError as error:
        return ImportRefused([f"the imported revision is not valid: {error}"])
    return new, changes


def _added(want, have, path):
    """Keys the editor added that the staged plan never wrote (FableCut adds none on save; measured 2026-12-05)."""
    if isinstance(want, dict) and isinstance(have, dict):
        for key in have:
            if key not in want:
                yield f"{path}.{key}"
            else:
                yield from _added(want[key], have[key], f"{path}.{key}")


def _get(obj, dotted):
    for part in dotted.split("."):
        obj = obj.get(part) if isinstance(obj, dict) else None
    return obj


def _differs(a, b):
    out = []
    _walk(a, b, "", out)
    return bool(out)


def _walk(want, have, path, out):
    """Every key the plan wrote must hold its value; editor-added defaults are ignored."""
    if isinstance(want, dict) and isinstance(have, dict):
        for key in want:
            _walk(want[key], have.get(key, _MISSING), f"{path}.{key}", out)
    elif isinstance(want, list) and isinstance(have, list) and len(want) == len(have):
        for i, (u, v) in enumerate(zip(want, have)):
            _walk(u, v, f"{path}[{i}]", out)
    elif isinstance(want, (int, float)) and isinstance(have, (int, float)) and not isinstance(want, bool):
        if abs(want - have) > 1e-6:
            out.append((path, want, have))
    elif want != have:
        out.append((path, want, have))


_MISSING = object()
