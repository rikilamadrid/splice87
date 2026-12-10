"""Parameter and cue-sheet validation for the ritual templates. Standard library only, so `check` runs anywhere.

`validate(template, params, cues, require_content=True)` returns a list of readable errors (empty when valid).
With `require_content` (the `check` command) the keys a production must supply are required: the content a
template shows and the palette of the templates that draw with one. Without it (before a preview, which fills
neutral placeholders) only the values present are checked for type and range.
"""
from __future__ import annotations

from numbers import Real

from . import core as C

TEMPLATES = ("opening", "overlap_resolution", "board_to_world", "archive", "findings", "credits")

# keys a production must pass for a real render (the preview fills placeholders instead)
CONTENT = {
    "opening": ("palette", "title"),
    "overlap_resolution": ("palette", "stations"),
    "board_to_world": ("strokes",),
    "archive": ("texts",),
    "findings": ("discoveries",),
    "credits": ("cards",),
}

VARIANTS = {"entry": ("slide", "rise", "draw"), "look": ("flat", "ink", "night"), "layout": ("side", "below")}
CARD_KINDS = ("title", "roles", "list", "note", "closing")
MAX_SIDE = 8192


def _num(v):
    return isinstance(v, Real) and not isinstance(v, bool)


class _Errors(list):
    def num(self, where, v, lo=None, hi=None, lo_open=False):
        if not _num(v):
            self.append(f"{where}: expected a number, got {type(v).__name__}")
            return False
        if lo is not None and (v <= lo if lo_open else v < lo):
            self.append(f"{where}: {v} is below the allowed range ({'>' if lo_open else '>='} {lo})")
            return False
        if hi is not None and v > hi:
            self.append(f"{where}: {v} is above the allowed range (<= {hi})")
            return False
        return True

    def hex(self, where, v):
        if not isinstance(v, str):
            self.append(f"{where}: expected a hex colour string, got {type(v).__name__}")
            return
        try:
            C.hex_rgba(v)
        except ValueError as e:
            self.append(f"{where}: {e}")

    def typed(self, where, v, kind, name):
        if not isinstance(v, kind):
            self.append(f"{where}: expected {name}, got {type(v).__name__}")
            return False
        return True


def _cue_value(err, where, v):
    """A cue is a time, or [start, end] with end >= start; times are seconds >= 0."""
    if isinstance(v, (list, tuple)):
        if len(v) != 2:
            err.append(f"{where}: expected [start, end], got {len(v)} values")
            return
        if err.num(f"{where}[0]", v[0], 0) and v[1] is not None and err.num(f"{where}[1]", v[1], 0) and v[1] < v[0]:
            err.append(f"{where}: end {v[1]} is before start {v[0]}")
    elif v is not None:
        err.num(where, v, 0)


def _cue_sheet(err, where, sheet):
    if not err.typed(where, sheet, dict, "an object"):
        return
    if "cues" not in sheet:  # flat {id: time | [start, end]} overrides
        for k, v in sheet.items():
            _cue_value(err, f"{where}.{k}", v)
        return
    if not err.typed(f"{where}.cues", sheet["cues"], list, "a list"):
        return
    seen = set()
    for i, c in enumerate(sheet["cues"]):
        w = f"{where}.cues[{i}]"
        if not err.typed(w, c, dict, "an object"):
            continue
        if not isinstance(c.get("id"), str) or not c.get("id"):
            err.append(f"{w}: missing id")
        elif c["id"] in seen:
            err.append(f"{w}: duplicate id {c['id']!r}")
        else:
            seen.add(c["id"])
        if "t" not in c:
            err.append(f"{w}: missing t")
        elif err.num(f"{w}.t", c["t"], 0) and c.get("fin_t") is not None:
            if err.num(f"{w}.fin_t", c["fin_t"], 0) and c["fin_t"] < c["t"]:
                err.append(f"{w}: fin_t {c['fin_t']} is before t {c['t']}")


def _common(err, p):
    if "size" in p:
        s = p["size"]
        if not (isinstance(s, (list, tuple)) and len(s) == 2 and all(isinstance(x, int) and not isinstance(x, bool)
                                                                       for x in s)):
            err.append("size: expected [width, height] as integers")
        else:
            for i, x in enumerate(s):
                err.num(f"size[{i}]", x, 16, MAX_SIDE)
    if "fps" in p:
        err.num("fps", p["fps"], 0, 120, lo_open=True)
    if "duration" in p:
        err.num("duration", p["duration"], 0, 600, lo_open=True)
    if "seed" in p and not (isinstance(p["seed"], int) and not isinstance(p["seed"], bool)):
        err.append("seed: expected an integer")
    if "palette" in p and err.typed("palette", p["palette"], dict, "an object"):
        missing = [k for k in ("left", "right", "gold", "spark") if k not in p["palette"]]
        if missing:
            err.append(f"palette: missing {missing}")
        for k, v in p["palette"].items():
            err.hex(f"palette.{k}", v)
    if "colors" in p and err.typed("colors", p["colors"], dict, "an object"):
        for k, v in p["colors"].items():
            if v is not None:
                err.hex(f"colors.{k}", v)
    if "fonts" in p and err.typed("fonts", p["fonts"], dict, "an object"):
        for k, v in p["fonts"].items():
            if v is not None and not isinstance(v, str):
                err.append(f"fonts.{k}: expected a file path")
    if "cues" in p:
        _cue_sheet(err, "cues", p["cues"])
    for k in ("ratio",):
        if k in p:
            err.num(k, p[k], 0, 2, lo_open=True)
    if "radius" in p:
        err.num("radius", p["radius"], 0, 1, lo_open=True)


def _opening(err, p):
    v = p.get("variant", {})
    if err.typed("variant", v, dict, "an object"):
        for k, allowed in VARIANTS.items():
            if k in v and v[k] not in allowed:
                err.append(f"variant.{k}: {v[k]!r} is not one of {list(allowed)}")
    if "title" in p and err.typed("title", p["title"], dict, "an object"):
        if not isinstance(p["title"].get("name"), str) or not p["title"]["name"].strip():
            err.append("title.name: required text")
        for k in ("kicker", "tagline"):
            if p["title"].get(k) is not None and not isinstance(p["title"][k], str):
                err.append(f"title.{k}: expected text")
    if "venn" in p and err.typed("venn", p["venn"], dict, "an object") and "ratio" in p["venn"]:
        err.num("venn.ratio", p["venn"]["ratio"], 0, 2, lo_open=True)
    tn = p.get("title_notes")
    if tn is not None:
        if not (isinstance(tn, (list, tuple)) and len(tn) == 4):
            err.append("title_notes: expected four note times")
        elif all(err.num(f"title_notes[{i}]", x, 0) for i, x in enumerate(tn)) and list(tn) != sorted(tn):
            err.append("title_notes: times must ascend")
    if "tail" in p and err.typed("tail", p["tail"], dict, "an object"):
        for k, x in p["tail"].items():
            err.num(f"tail.{k}", x, 0, 1)
    if "boil" in p:
        err.num("boil", p["boil"], 0, 0.1)


def _items(err, p, key, lo, hi, text_key):
    if key not in p:
        return
    items = p[key]
    if not err.typed(key, items, list, "a list"):
        return
    if not lo <= len(items) <= hi:
        err.append(f"{key}: {len(items)} items, expected {lo}–{hi}")
    for i, it in enumerate(items):
        if err.typed(f"{key}[{i}]", it, dict, "an object") and text_key and not it.get(text_key):
            err.append(f"{key}[{i}].{text_key}: required")


def _board(err, p):
    _items(err, p, "strokes", 1, 500, "d")
    for i, s in enumerate(p.get("strokes", []) if isinstance(p.get("strokes"), list) else []):
        if not isinstance(s, dict):
            continue
        if isinstance(s.get("d"), str) and s["d"]:
            try:
                C.parse_svg_path(s["d"])
            except ValueError as e:
                err.append(f"strokes[{i}].d: {e}")
        if "width" in s:
            err.num(f"strokes[{i}].width", s["width"], 0, lo_open=True)
        for k in ("paint", "fill"):
            if s.get(k) is not None:
                err.hex(f"strokes[{i}].{k}", s[k])
    if "focal" in p:
        f = p["focal"]
        if not (isinstance(f, (list, tuple)) and len(f) == 2):
            err.append("focal: expected [x, y] in 0–1")
        else:
            for i, x in enumerate(f):
                err.num(f"focal[{i}]", x, 0, 1)
    if "push" in p:
        err.num("push", p["push"], 0.5, 3)


def _archive(err, p):
    if "texts" in p and err.typed("texts", p["texts"], dict, "an object"):
        for k, v in p["texts"].items():
            if v is not None and not isinstance(v, str):
                err.append(f"texts.{k}: expected text")


def _credits(err, p):
    _items(err, p, "cards", 1, 50, "kind")
    for i, c in enumerate(p.get("cards", []) if isinstance(p.get("cards"), list) else []):
        if isinstance(c, dict) and c.get("kind") and c["kind"] not in CARD_KINDS:
            err.append(f"cards[{i}].kind: {c['kind']!r} is not one of {list(CARD_KINDS)}")
        if isinstance(c, dict):
            for k in ("t", "bars"):
                if k in c:
                    err.num(f"cards[{i}].{k}", c[k], 0)
            if "dur" in c:
                err.num(f"cards[{i}].dur", c["dur"], 0, lo_open=True)
    if p.get("bar") is not None:
        err.num("bar", p["bar"], 0, lo_open=True)


SPECIFIC = {
    "opening": _opening,
    "overlap_resolution": lambda e, p: _items(e, p, "stations", 1, 4, "text"),
    "board_to_world": _board,
    "archive": _archive,
    "findings": lambda e, p: _items(e, p, "discoveries", 1, 4, "title"),
    "credits": _credits,
}


def validate(template, params, cues=None, require_content=True):
    err = _Errors()
    if template not in TEMPLATES:
        return [f"unknown template {template!r}; expected one of {list(TEMPLATES)}"]
    if not isinstance(params, dict):
        return [f"params: expected a JSON object, got {type(params).__name__}"]
    if require_content:
        for k in CONTENT[template]:
            if params.get(k) in (None, "", [], {}):
                err.append(f"{k}: required for {template}")
    _common(err, params)
    SPECIFIC[template](err, params)
    if cues is not None:
        _cue_sheet(err, "cue sheet", cues)
    return list(err)
