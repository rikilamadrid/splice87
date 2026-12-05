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


def _set_time(row, key, seconds, rate, problems, where):
    frame = _frame(seconds, rate)
    if frame is None:
        problems.append(f"{where}.{key}: {seconds} s is not on the {rate} fps frame grid")
        return
    frame_key = {"start": "start_frame", "in": "in_frame", "duration": "duration_frames"}[key]
    row[frame_key] = frame
    row[key] = float(Fraction(frame) / rate)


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
    for field in ("width", "height", "fps", "tracks", "media", "markers"):
        if field in staged and _differs(staged[field], saved.get(field)):
            problems.append(f"{field}: changed in the editor and has no mapping back")
    for cid in sorted(staged_clips.keys() & saved_clips.keys()):
        want, have = staged_clips[cid], saved_clips[cid]
        diffs = []
        _walk(want, have, "", diffs)
        if not diffs:
            continue
        if cid not in rows:
            problems.append(f"{cid}: changed, but it has no canonical element (music and transitions are not mapped)")
            continue
        section, row = rows[cid]
        for path, _, value in diffs:
            where = f"{section}.{cid}"
            key = path.lstrip(".")
            if key in TIMING and (section != "sfx" or key == "start"):
                _set_time(row, key, value, rate, problems, where)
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
    if problems:
        return ImportRefused(problems)
    try:
        pm.elements(new, variant)                       # the revision must still be a valid exact production
    except pm.ProductionError as error:
        return ImportRefused([f"the imported revision is not valid: {error}"])
    return new, changes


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
