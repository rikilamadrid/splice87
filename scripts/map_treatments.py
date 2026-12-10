#!/usr/bin/env python3
"""Map treatments: how a map looks, chosen separately from the film's identity family. Standard library + ffmpeg.

A family (motion_kit.py families) is the film's whole identity: type, palette, motion, photos, sound. A treatment is only
the cartographic language of its maps: palette roles for land, water and ground, label style, texture, line styles and
motion tempo hints. It is set once per film in the style (`map.treatment`, a name or "auto") and can be overridden per
graphic with content `"treatment"`. Every treatment is built from Natural Earth (public domain) and the renderer's
existing features; none changes geography (views, borders, places and routes are the same under every treatment).

  motion_kit.py treatments                                          list them
  motion_kit.py treatments --family archive-desk --tone nostalgic   the motivated default, with reasons

Relief under a treatment (topographic, vintage-postcard) is multiplied over flat Natural Earth land, so the sea keeps the
treatment's water colour (the shaded relief paints the sea the same grey as flat land).

Treatments: minimal-editorial, analogue-atlas, topographic, documentary, vintage-postcard, contemporary-infographic.
No urban treatment: Natural Earth stops at populated-place points and country/coast lines; there are no streets,
blocks or buildings at city scale, and the only way to get them (OpenStreetMap) would bring ODbL obligations.

Topographic honesty: the kit's rasters are Natural Earth *shaded relief* (hillshade), not elevation. The topographic
treatment bands the hillshade into steps and traces the step edges (ffmpeg: blur, quantise, edge detect), which reads as
terracing and contour-like lines but is NOT an elevation contour map; the manifest says so. The derived rasters are
written once to FILM_EDITOR_HOME/cache/geodata-derived, named by the source raster's SHA-256, so they are reproducible.
"""
import hashlib
import json
import random
import struct
import subprocess
import zlib
from pathlib import Path

import geodata
import storage

ATTRIBUTION = geodata.ATTRIBUTION
DERIVED_NOTE = ("Relief banding and contour-like lines derived with ffmpeg from Natural Earth shaded relief (hillshade): "
                "stepped shading, not elevation contours.")
PURPOSES = ("orientation", "journey", "arrival", "comparison", "data", "terrain", "memory")
FILM_TYPES = ("documentary", "explainer", "travel", "family", "archive", "history", "nature", "expedition", "news",
              "personal", "city")
TONES = ("calm", "nostalgic", "neutral", "energetic", "comedic", "tense")
MAP_COMPONENTS = ("route_map", "globe_zoom", "region_highlight", "map_window")


class TreatmentError(ValueError):
    pass


# Each treatment: what it is for, then the parts it sets. Palettes are recipes over the family palette (so a film's hues
# survive the treatment), resolved by palette(). "vary" holds small, non-structural alternatives picked by graphic index:
# a film's maps share one treatment but are not identical. "vertical" composes 9:16 on its own terms (bigger labels,
# stacked label sides), never a crop of the horizontal.
TREATMENTS = {
    "minimal-editorial": {
        "about": "quiet flat map: near-white ground, pale land, soft water, thin borders, tracked caps; nothing competes with the story",
        "for": "explainers, interviews, neutral orientation",
        "map": {"base": "flat", "relief": "none", "glow": False, "graticule": False, "labels": "tracked-caps", "tiltShift": False, "pitch": 0,
                "border_alpha": 0.2, "highlight_alpha": 0.24, "highlight_width": 2.6},
        "texture": {"paper": 0.0, "grain": 0.0, "vignette": 0.0},
        "kit": {"marker": "dot-ring", "route_style": "dashed", "camera": "creep"},
        "motion": {"draw_mult": 0.95, "push": 0.03},
        "vertical": {"label_scale": 1.1, "sides": ["above", "below", "right", "left"]},
        "vary": [{"marker": "dot-ring"}, {"marker": "badge"}, {"marker": "dot-ring", "route_style": "beads"}],
        "lines": "0.8 px borders at 20 %, 2.6 px highlight edge, dashed route",
        "tempo": "even, small push (3 %)"},
    "analogue-atlas": {
        "about": "printed atlas: cream paper, hatched water lines, ink outlines, serif labels, graticule",
        "for": "history, family archives, slow personal films",
        "map": {"base": "paper", "relief": "none", "glow": False, "graticule": True, "labels": "serif-spaced", "tiltShift": False, "pitch": 0,
                "border_alpha": 0.5, "highlight_alpha": 0.22, "highlight_width": 2.8, "hatch": "lines", "graticule_alpha": 0.22},
        "texture": {"paper": 0.32, "grain": 0.16, "vignette": 0.3},
        "kit": {"marker": "badge", "route_style": "double", "camera": "creep"},
        "motion": {"draw_mult": 1.15, "push": 0.04},
        "vertical": {"label_scale": 1.08, "sides": ["above", "below", "right", "left"]},
        "vary": [{"hatch": "lines"}, {"hatch": "d45"}, {"hatch": "lines", "graticule_step_mult": 2}],
        "lines": "ink borders at 50 %, cased (double) route, graticule over the land",
        "tempo": "unhurried: route draw x1.15, push 4 %"},
    "topographic": {
        "about": "relief map: Natural Earth hillshade banded into steps with contour-like edge lines over pale land and blue water (shading, not elevation)",
        "for": "nature, expeditions, overland travel where terrain matters",
        "map": {"base": "relief", "relief": "sr50", "glow": False, "graticule": False, "labels": "serif-spaced", "tiltShift": False, "pitch": 0,
                "rasterAdjust": {"saturation": 0.0, "brightness": 0.21, "contrast": 1.0, "tint": "#fffaf0"},
                "relief_multiply": True, "derive": {"steps": 7}, "border_alpha": 0.28, "highlight_alpha": 0.2, "highlight_width": 3.0},
        "texture": {"paper": 0.0, "grain": 0.06, "vignette": 0.14},
        "kit": {"marker": "crosshair", "route_style": "dashed", "camera": "drift"},
        "motion": {"draw_mult": 1.1, "push": 0.04},
        "vertical": {"label_scale": 1.1, "sides": ["right", "left", "above", "below"]},
        "vary": [{"tint": "#fffaf0"}, {"tint": "#f6fbf0"}, {"tint": "#fff4e6"}],
        "lines": "contour-like step edges multiplied over the bands, light borders, crosshair markers",
        "tempo": "slow drift, route draw x1.1"},
    "documentary": {
        "about": "dark ground, dimmed relief, one glowing subject and a strong route: the map as evidence",
        "for": "geopolitics, investigations, tense documentaries, night",
        "map": {"base": "relief", "relief": "gray50", "glow": True, "graticule": False, "labels": "tracked-caps", "tiltShift": False, "pitch": 0,
                "rasterAdjust": {"saturation": 0.0, "brightness": -0.22, "contrast": 1.35, "tint": "#8fa6b8"},
                "border_alpha": 0.18, "highlight_alpha": 0.34, "highlight_width": 3.8},
        "texture": {"paper": 0.0, "grain": 0.2, "vignette": 0.65},
        "kit": {"marker": "crosshair", "route_style": "solid-glow", "camera": "creep"},
        "motion": {"draw_mult": 0.9, "push": 0.06},
        "vertical": {"label_scale": 1.12, "sides": ["right", "left", "above", "below"]},
        "vary": [{"glow_radius": 11}, {"glow_radius": 14}, {"glow_radius": 9}],
        "lines": "glowing highlight edge (3.8 px), glowing route, faint borders",
        "tempo": "fast in, long creep (6 %)"},
    "vintage-postcard": {
        "about": "warm duotone relief, faded teal water, postal red and blue, stamp-style labels, deckled border",
        "for": "holidays, nostalgic travel, family trips",
        "map": {"base": "relief", "relief": "sr50", "glow": False, "graticule": False, "labels": "stamp", "tiltShift": False, "pitch": 0,
                "rasterAdjust": {"saturation": 0.0, "brightness": 0.26, "contrast": 0.8, "tint": "#fff1dc"}, "relief_multiply": True,
                "border_alpha": 0.3, "highlight_alpha": 0.26, "highlight_width": 3.0, "deckle": True},
        "texture": {"paper": 0.18, "grain": 0.24, "vignette": 0.45},
        "kit": {"marker": "pin", "route_style": "dashed", "camera": "drift"},
        "motion": {"draw_mult": 1.15, "push": 0.05},
        "vertical": {"label_scale": 1.06, "sides": ["above", "below", "right", "left"]},
        "vary": [{"deckle_seed": 1}, {"deckle_seed": 2}, {"deckle_seed": 3}],
        "lines": "dashed postal route, pins, stamp plates with a ruled border",
        "tempo": "soft drift, route draw x1.15"},
    "contemporary-infographic": {
        "about": "flat and bold: solid fills, white gaps between countries, heavy sans plates, no texture",
        "for": "explainers, data, comparisons, energetic or comedic films",
        "map": {"base": "flat", "relief": "none", "glow": False, "graticule": False, "labels": "plate", "tiltShift": False, "pitch": 0,
                "border_alpha": 1.0, "border_ground": True, "highlight_alpha": 0.82, "highlight_width": 0.0, "label_font": "AvenirNext-Bold"},
        "texture": {"paper": 0.0, "grain": 0.0, "vignette": 0.0},
        "kit": {"marker": "badge", "route_style": "solid", "camera": "creep"},
        "motion": {"draw_mult": 0.8, "push": 0.02},
        "vertical": {"label_scale": 1.16, "sides": ["above", "below", "left", "right"]},
        "vary": [{"marker": "badge"}, {"marker": "badge", "route_style": "dashed"}, {"marker": "dot-ring"}],
        "lines": "solid fills, ground-coloured borders, solid route (long dashes when symbolic)",
        "tempo": "crisp: route draw x0.8, push 2 %"},
}

# --- selection: family, film type, tone and purpose each vote; the highest score wins, ties by the table's order.
AFFINITY = {
    "family": {"archive-desk": {"analogue-atlas": 3, "vintage-postcard": 2}, "field-notebook": {"analogue-atlas": 2, "minimal-editorial": 1},
               "sand-relief": {"topographic": 3, "vintage-postcard": 1}, "night-atlas": {"documentary": 3, "topographic": 1},
               "clean-editorial": {"contemporary-infographic": 2, "minimal-editorial": 2}, "travel-journal": {"vintage-postcard": 3, "topographic": 1}},
    "tone": {"nostalgic": {"analogue-atlas": 2, "vintage-postcard": 2}, "tense": {"documentary": 3}, "neutral": {"minimal-editorial": 2, "contemporary-infographic": 1},
             "calm": {"minimal-editorial": 1, "topographic": 1, "analogue-atlas": 1}, "energetic": {"contemporary-infographic": 2, "documentary": 1},
             "comedic": {"contemporary-infographic": 2, "vintage-postcard": 1}},
    "film_type": {"explainer": {"contemporary-infographic": 3, "minimal-editorial": 2}, "documentary": {"documentary": 2, "minimal-editorial": 1},
                  "news": {"documentary": 2, "contemporary-infographic": 1}, "travel": {"vintage-postcard": 2, "topographic": 1},
                  "family": {"vintage-postcard": 2, "analogue-atlas": 2}, "archive": {"analogue-atlas": 3}, "history": {"analogue-atlas": 2, "documentary": 1},
                  "nature": {"topographic": 3}, "expedition": {"topographic": 3, "documentary": 1}, "personal": {"analogue-atlas": 1, "minimal-editorial": 1},
                  "city": {"minimal-editorial": 2, "contemporary-infographic": 1}},
    "purpose": {"comparison": {"contemporary-infographic": 2, "minimal-editorial": 1}, "data": {"contemporary-infographic": 3},
                "terrain": {"topographic": 3}, "journey": {"topographic": 1}, "memory": {"vintage-postcard": 1, "analogue-atlas": 1},
                "arrival": {}, "orientation": {"minimal-editorial": 1}},
}


def names():
    return list(TREATMENTS)


def get(name):
    if name not in TREATMENTS:
        raise TreatmentError(f"unknown map treatment {name!r}; one of {', '.join(TREATMENTS)}")
    return TREATMENTS[name]


def choose_treatment(family=None, film_type=None, tone=None, purpose=None, index=0):
    """The motivated default treatment for a film's maps, with the reasons and the runner-up. Deterministic: the same
    inputs give the same answer. The graphic index never changes the treatment (a film's maps stay consistent); it only
    picks the variant. A different purpose may choose a different treatment."""
    scores = {n: 0 for n in TREATMENTS}
    reasons = {n: [] for n in TREATMENTS}
    notes = []
    for axis, value in (("family", family), ("film_type", film_type), ("tone", tone), ("purpose", purpose)):
        if not value:
            continue
        table = AFFINITY[axis].get(str(value).lower())
        if table is None:
            notes.append(f"{axis} {value!r} is not one the selector knows; it was not counted")
            continue
        for n, s in table.items():
            scores[n] += s
            reasons[n].append(f"{axis.replace('_', ' ')} {value} (+{s})")
    order = sorted(TREATMENTS, key=lambda n: (-scores[n], list(TREATMENTS).index(n)))
    best, alt = order[0], order[1]
    why = reasons[best] or ["no signal from the inputs: the quietest treatment, minimal-editorial, until the art direction says more"]
    t = TREATMENTS[best]
    return {"treatment": best, "alternative": alt, "reasons": why + notes, "scores": scores,
            "variant": int(index) % len(t["vary"]), "inputs": {"family": family, "film_type": film_type, "tone": tone, "purpose": purpose}}


# --- colour helpers (the kit's own, imported lazily so motion_kit can import this module)
def _mk():
    import motion_kit
    return motion_kit


def palette(name, fam):
    """The treatment's palette from the family palette: structural roles (ground, land, water, ink) are the treatment's;
    story roles (subject, counter, accent) keep the film's hues, pushed to read on the new ground."""
    mk = _mk()
    mix, ec = mk.mix, mk.ensure_contrast
    p = dict(fam)
    if name == "minimal-editorial":
        g = mix(fam["ground"], "#ffffff", 0.6)
        p.update(ground=g, land=mix(g, fam["ink"], 0.08), water=mix(g, "#9db4c2", 0.32), ink=mix(fam["ink"], "#1a1d21", 0.5))
    elif name == "analogue-atlas":
        g = mix(fam["ground"], "#ecdfbf", 0.65)
        p.update(ground=g, land=mix(g, "#d6c08e", 0.55), water=mix(g, "#a9bcb4", 0.6), ink=mix(fam["ink"], "#35281c", 0.6),
                 subject=mix(fam["subject"], "#7a3b20", 0.35), counter=mix(fam["counter"], "#4d5c6e", 0.3), accent=mix(fam["accent"], "#9a3324", 0.4))
    elif name == "topographic":
        g = "#ece6d2"
        p.update(ground=g, land="#dcdab4", water="#b7d0d6", ink="#2e3226", subject=mix(fam["subject"], "#b4461c", 0.4),
                 accent=mix(fam["accent"], "#8a2f1e", 0.45))
    elif name == "documentary":
        g = mix(fam["ground"], "#06090d", 0.88)
        p.update(ground=g, land=mix(g, "#ffffff", 0.1), water=mix(g, "#000000", 0.4), ink="#eef2f4", muted="#93a2ae",
                 accent=mix(fam["accent"], "#f2c14e", 0.5))
    elif name == "vintage-postcard":
        g = "#f1e0bd"
        p.update(ground=g, land="#e8c99a", water="#9cc3c0", ink="#4a2418", subject="#b23a2a", counter="#2f5d7c",
                 accent=mix(fam["accent"], "#c0392b", 0.6), muted="#8a6a4c")
    elif name == "contemporary-infographic":
        g = mix(fam["ground"], "#ffffff", 0.75)
        p.update(ground=g, land=mix(g, "#20262c", 0.14), water=mix(g, fam["subject"], 0.16), ink="#121519",
                 subject=mk.from_hsl(mk.hsl(fam["subject"])[0], 0.78, 0.42), counter=mk.from_hsl(mk.hsl(fam["counter"])[0], 0.72, 0.5))
    else:
        get(name)
    p["ink"] = ec(p["ink"], p["ground"], 7.0)
    for role in ("subject", "counter", "accent", "muted"):
        p[role] = ec(p[role], p["ground"], 3.0)
    return p


# Knobs a film may turn on its treatment (style `map.options`, one graphic's content `treatment_options`). They change
# how loud the map is, never what it says: views, borders' positions, names, places and routes are untouched.
# key -> (type, low, high). A value outside its range, an unknown key or a knob the treatment cannot use is refused.
OPTIONS = {"highlight_alpha": (float, 0.0, 1.0), "highlight_width": (float, 0.0, 8.0), "border_alpha": (float, 0.0, 1.0),
           "glow": (bool, None, None), "glow_radius": (float, 0.0, 40.0), "glow_intensity": (float, 0.0, 2.0), "label_scale": (float, 0.5, 3.0), "sub_scale": (float, 0.4, 1.5), "graticule": (bool, None, None),
           "graticule_alpha": (float, 0.0, 1.0), "relief_brightness": (float, -0.5, 0.5), "relief_contrast": (float, 0.5, 2.0),
           "relief_saturation": (float, 0.0, 2.0), "relief_tint": (str, None, None), "relief_steps": (int, 3, 12),
           "border_double": (bool, None, None)}
# border_double: the archival double stroke on highlighted borders (a heavy line with a thin feathered companion a few
# pixels inside it, after old printed atlases). Regions too small to carry two lines get the single line.


def check_options(options):
    """The options as a clean dict, or TreatmentError naming the problem."""
    out = {}
    for key, val in (options or {}).items():
        if key not in OPTIONS:
            raise TreatmentError(f"unknown treatment option {key!r}; one of {', '.join(OPTIONS)}")
        kind, lo, hi = OPTIONS[key]
        if kind is bool:
            if not isinstance(val, bool):
                raise TreatmentError(f"treatment option {key} must be true or false")
        elif kind is str:
            if not (isinstance(val, str) and len(val) == 7 and val.startswith("#") and all(c in "0123456789abcdefABCDEF" for c in val[1:])):
                raise TreatmentError(f"treatment option {key} must be a #rrggbb colour")
        else:
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise TreatmentError(f"treatment option {key} must be a number")
            if not lo <= val <= hi:
                raise TreatmentError(f"treatment option {key} must be between {lo:g} and {hi:g}, not {val:g}")
            val = int(val) if kind is int else float(val)
        out[key] = val
    return out


def apply_options(m, options, name):
    """Apply checked options to the (already treatment-built) map dict in place; returns what was applied."""
    applied = {}
    ra = m.setdefault("rasterAdjust", {"saturation": 1.0, "brightness": 0.0, "contrast": 1.0, "tint": "#ffffff"})
    for key, val in options.items():
        if key == "relief_steps":
            if "derive" not in m:
                raise TreatmentError(f"relief_steps applies to a derived relief (topographic), not to {name}")
            m["derive"] = {**m["derive"], "steps": val}
        elif key.startswith("relief_"):
            if m.get("relief", "none") == "none":
                raise TreatmentError(f"{key} needs a treatment with a relief raster; {name} draws flat land")
            ra[{"relief_brightness": "brightness", "relief_contrast": "contrast", "relief_saturation": "saturation", "relief_tint": "tint"}[key]] = val
        else:
            m[key] = val
        applied[key] = val
    return applied


def apply(style, name, index=0, vertical=False, options=None):
    """A copy of the style with the treatment applied to its map, palette, texture, kit and motion. Content is never
    touched: the geography a graphic shows does not depend on the treatment. `options` (see OPTIONS) turn the
    treatment's loudness up or down after it is built; the style's own `map.options` apply first, then these."""
    import copy
    t = get(name)
    st = copy.deepcopy(style)
    var = dict(t["vary"][int(index) % len(t["vary"])])
    own_options = (st.get("map") or {}).get("options")
    m = {k: v for k, v in st.get("map", {}).items() if k in ("treatment", "treatment_reasons", "options")}
    m.update(copy.deepcopy(t["map"]))
    m.setdefault("rasterAdjust", {"saturation": 1.0, "brightness": 0.0, "contrast": 1.0, "tint": "#ffffff"})
    for key in ("hatch", "deckle_seed", "glow_radius", "graticule_step_mult"):
        if key in var:
            m[key] = var[key]
    if "tint" in var:
        m["rasterAdjust"]["tint"] = var["tint"]
    m["treatment_applied"] = name
    m["vertical"] = dict(t["vertical"]) if vertical else None
    applied = apply_options(m, check_options({**(own_options or {}), **(options or {})}), name)
    st["map"] = m
    st["palette"] = palette(name, style["palette"])
    st["texture"] = dict(t["texture"])
    kit = dict(st.get("kit", {}))
    kit.update(t["kit"])
    for key in ("marker", "route_style"):
        if key in var:
            kit[key] = var[key]
    st["kit"] = kit
    mo = dict(st.get("motion", {}))
    mo["draw_s"] = round(float(mo.get("draw_s", 3.0)) * t["motion"]["draw_mult"], 3)
    mo["push"] = t["motion"]["push"]
    if name in ("contemporary-infographic", "minimal-editorial"):
        mo["handheld"] = 0
        mo["step"] = 0
    st["motion"] = mo
    return st, {"name": name, "variant": int(index) % len(t["vary"]), "vary": var, "attribution": attribution(name),
                "about": t["about"], "options": applied}


def attribution(name):
    get(name)
    return ATTRIBUTION + (" " + DERIVED_NOTE if "derive" in TREATMENTS[name]["map"] else "")


def resolve(style, content, component):
    """(name, choice) for a map graphic: content "treatment" wins, then the style's map.treatment; "auto" asks
    choose_treatment with the style's family, film type and tone and the content's purpose. None when unset."""
    want = content.get("treatment") or (style.get("map") or {}).get("treatment")
    if not want or want == "none" or component not in MAP_COMPONENTS:
        return None, None
    if want == "auto":
        ch = choose_treatment(style.get("family"), style.get("film_type") or (style.get("kit") or {}).get("film_type"),
                              content.get("tone") or (style.get("motion") or {}).get("tone") or (style.get("kit") or {}).get("tone"),
                              content.get("purpose"), int(content.get("index", 0) or 0))
        return ch["treatment"], ch
    get(want)
    return want, None


# --- generated assets: tiny PNGs written with the standard library, and the derived relief rasters
def write_png(path, w, h, rgba_rows):
    """An RGBA PNG from a list of h rows of 4*w bytes."""
    raw = b"".join(b"\x00" + bytes(r) for r in rgba_rows)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    Path(path).write_bytes(png)


def _rgb(h):
    h = h.lstrip("#")
    return [int(h[i:i + 2], 16) for i in (0, 2, 4)]


def hatch_tile(out_dir, kind, color, opacity=0.55, size=24):
    """A tileable water-line pattern: "lines" (engraved horizontal water lines) or "d45" (diagonal hatching)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    r, g, b = _rgb(color)
    a = int(round(255 * opacity))
    rows = []
    for y in range(size):
        row = []
        for x in range(size):
            on = (y % 8 == 0) if kind == "lines" else ((x + y) % 12 == 0)
            row += [r, g, b, a if on else 0]
        rows.append(row)
    name = f"hatch-{kind}-{color.lstrip('#')}-{a}.png"
    write_png(out_dir / name, size, size, rows)
    return name


def deckle_frame(out_dir, W, H, color, seed=1):
    """A deckled (torn-paper) border in the paper colour, transparent inside, stretched over the frame."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    w, h = (640, 360) if W >= H else (360, 640)
    rng = random.Random(f"deckle:{seed}:{w}x{h}")
    n = 96
    knots = [[rng.uniform(0.0, 1.0) for _ in range(n + 1)] for _ in range(4)]

    def noise(side, u):
        u = (u % 1.0) * n
        i = int(u)
        f = u - i
        f = f * f * (3 - 2 * f)
        k = knots[side]
        return k[i] * (1 - f) + k[min(n, i + 1)] * f
    base, amp, soft = 0.028 * min(w, h), 0.016 * min(w, h), 1.6
    r, g, b = _rgb(color)
    rows = []
    for y in range(h):
        row = []
        for x in range(w):
            ds = ((x, 0, y / h), (w - 1 - x, 1, y / h), (y, 2, x / w), (h - 1 - y, 3, x / w))
            a = 0.0
            for d, side, u in ds:
                edge = base + amp * noise(side, u * 3.0)
                a = max(a, min(1.0, max(0.0, (edge - d) / soft + 0.5)))
            row += [r, g, b, int(round(255 * a))]
        rows.append(row)
    name = f"deckle-{w}x{h}-{seed}-{color.lstrip('#')}.png"
    write_png(out_dir / name, w, h, rows)
    return name


def _sha(path):
    hs = hashlib.sha256()
    with open(path, "rb") as fh:
        for blk in iter(lambda: fh.read(1 << 20), b""):
            hs.update(blk)
    return hs.hexdigest()


def derived_dir():
    return storage.home_dir() / "cache" / "geodata-derived"


def derived_relief(kind="sr50", steps=7):
    """(bands.png, contours.png, record) derived from a Natural Earth relief raster with ffmpeg: blur, quantise the
    hillshade into `steps` bands, then trace the band edges as dark lines on white (for a multiply layer). Cached by the
    source's SHA-256 and the parameters, so the same input always gives the same files."""
    src = geodata.relief_path(kind)
    key = _sha(src)[:16]
    d = derived_dir()
    d.mkdir(parents=True, exist_ok=True)
    q = max(8, 256 // int(steps))
    bands, lines = d / f"{kind}-bands{steps}-{key}.png", d / f"{kind}-contours{steps}-{key}.png"
    vf_b = f"format=gray,gblur=sigma=1.4,lut=y='trunc(val/{q})*{q}+{q // 2}'"
    vf_l = vf_b + (",edgedetect=low=0.02:high=0.05,negate,format=rgb24,"
                   "lutrgb=r='255-(255-val)*0.55':g='255-(255-val)*0.66':b='255-(255-val)*0.78'")
    for out, vf in ((bands, vf_b), (lines, vf_l)):
        if out.is_file():
            continue
        storage.gate(d, "package", need_gb=0.05, quiet=True)
        tmp = out.with_suffix(".part.png")
        r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(src), "-vf", vf, "-frames:v", "1", str(tmp)],
                           capture_output=True, text=True)
        if r.returncode or not tmp.is_file():
            tmp.unlink(missing_ok=True)
            raise TreatmentError(f"could not derive the topographic raster from {src.name}: {r.stderr.strip()[-400:]}")
        tmp.replace(out)
    rec = {"source": str(src), "source_sha256": key, "steps": steps, "bands": str(bands), "contours": str(lines),
           "method": f"ffmpeg {vf_b} (+ edgedetect for the lines)", "note": DERIVED_NOTE}
    return bands, lines, rec


def describe():
    """Rows for `motion_kit.py treatments`."""
    return [{"name": n, "about": t["about"], "for": t["for"], "labels": t["map"]["labels"], "lines": t["lines"], "tempo": t["tempo"],
             "texture": t["texture"], "attribution": attribution(n)} for n, t in TREATMENTS.items()]


if __name__ == "__main__":
    print(json.dumps(describe(), indent=1))
