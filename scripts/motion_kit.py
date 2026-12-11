#!/usr/bin/env python3
"""Motion kit: one art-direction (style) file per film + small content JSON -> finished, editable motion graphics.

  motion_kit.py families                              # the identity families
  motion_kit.py style --family NAME [--seed N] [--name FILM] [--allow-same] --out editing/art-direction.json
  motion_kit.py components                            # components and their content schemas
  motion_kit.py treatments [--family F --tone T --film-type X --purpose P --index N] [--json]
                                                      # map treatments; with inputs, the motivated default and why
  motion_kit.py render COMPONENT --style art-direction.json --content content.json --out graphics/<name>_v01
        [--size 1920x1080 | --vertical] [--fps 30] [--spec-only] [--sfx [--sfx-palette P]] [--seq-in SECONDS] [--no-preview]
  motion_kit.py preview DIR                           # labelled 6-frame contact sheet of a rendered component

`render` writes into OUT: spec.json (the renderer source, never edited by the kit afterwards), <name>.mov (ProRes 4444,
unless --spec-only; refuses to overwrite: bump _vNN), cues.json, manifest.json (kit version, style hash, content, honesty
flags, geodata sources, renderer warnings), preview.jpg, package.json (a native_build package spec: graphics_layers entry
plus, with --sfx, the audio item) and, with --sfx, sfx.wav + sfx.audio.json. References: references/motion-kit.md,
references/motion-vocabulary.md. The renderer is scripts/motion_render.swift, compiled once into
FILM_EDITOR_HOME/cache/motion_render-<sha> (FE_MOTION_BIN points at a prebuilt one).
"""
import argparse
import copy
import hashlib
import importlib
import contextlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import zlib
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import geodata  # noqa: E402
import backdrops  # noqa: E402
import map_treatments as mt  # noqa: E402
import motion_lifecycle as life  # noqa: E402
import resource_ledger  # noqa: E402
import storage  # noqa: E402
import storage_plan  # noqa: E402

def _local_style_hash(style):
    return hashlib.sha256(json.dumps({"palette": style["palette"], "type": style["type"], "map": style["map"]},
                                     sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


try:                                              # one definition, shared with the creative-direction gate when present
    style_hash = importlib.import_module("creative_direction").style_hash
except (ImportError, AttributeError):
    style_hash = _local_style_hash

KIT_VERSION = "1.1.0"
RENDERER = HERE / "motion_render.swift"


class KitError(Exception):
    pass


# ====================================================================== colour
def hex_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def rgb_hex(rgb):
    return "#" + "".join(f"{max(0, min(255, int(round(v)))):02x}" for v in rgb)


def lum(h):
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (ch(v) for v in hex_rgb(h))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = lum(a), lum(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def mix(a, b, t):
    return rgb_hex(tuple(x + (y - x) * t for x, y in zip(hex_rgb(a), hex_rgb(b))))


def alpha(h, a):
    return h[:7] + f"{max(0, min(255, int(round(a * 255)))):02x}"


def hsl(h):
    r, g, b = (v / 255 for v in hex_rgb(h))
    mx, mn = max(r, g, b), min(r, g, b)
    l = (mx + mn) / 2
    if mx == mn:
        return 0.0, 0.0, l
    d = mx - mn
    s = d / (2 - mx - mn) if l > 0.5 else d / (mx + mn)
    hh = ((g - b) / d + (6 if g < b else 0)) if mx == r else ((b - r) / d + 2 if mx == g else (r - g) / d + 4)
    return hh * 60, s, l


def from_hsl(h, s, l):
    h = (h % 360) / 360

    def f(p, q, t):
        t %= 1
        if t < 1 / 6:
            return p + (q - p) * 6 * t
        if t < 1 / 2:
            return q
        if t < 2 / 3:
            return p + (q - p) * (2 / 3 - t) * 6
        return p
    if s == 0:
        return rgb_hex((l * 255,) * 3)
    q = l * (1 + s) if l < 0.5 else l + s - l * s
    p = 2 * l - q
    return rgb_hex((f(p, q, h + 1 / 3) * 255, f(p, q, h) * 255, f(p, q, h - 1 / 3) * 255))


def shift_hue(h, deg, dl=0.0):
    hh, s, l = hsl(h)
    return from_hsl(hh + deg, s, max(0.02, min(0.98, l + dl)))


def ensure_contrast(fg, bg, ratio=4.5):
    """Move fg's lightness away from bg until the pair reaches the ratio."""
    for _ in range(60):
        if contrast(fg, bg) >= ratio:
            return fg
        fg = mix(fg, "#ffffff" if lum(bg) < 0.4 else "#000000", 0.08)
    return fg


# ====================================================================== families and styles
FONT_OPTIONS = {
    "night-atlas": {"display": ["AvenirNextCondensed-Heavy", "DINCondensed-Bold", "Futura-CondensedExtraBold"],
                    "editorial": ["Baskerville", "Georgia", "Palatino-Roman"],
                    "label": ["AvenirNext-DemiBold", "Avenir-Medium", "GillSans-SemiBold"]},
    "sand-relief": {"display": ["Baskerville-SemiBold", "Didot", "BodoniSvtyTwoITCTT-Bold"],
                    "editorial": ["Baskerville", "Palatino-Roman", "Cochin"],
                    "label": ["GillSans-SemiBold", "AvenirNext-DemiBold", "Optima-Bold"]},
    "archive-desk": {"display": ["AmericanTypewriter-Bold", "Rockwell-Regular", "Superclarendon-Regular"],
                     "editorial": ["Baskerville", "Georgia", "IowanOldStyle-Roman"],
                     "label": ["AmericanTypewriter", "CourierNewPSMT", "Courier"]},
    "field-notebook": {"display": ["Noteworthy-Bold", "BradleyHandITCTT-Bold", "MarkerFelt-Thin"],
                       "editorial": ["Baskerville-Italic", "Georgia-Italic", "Charter-Italic"],
                       "label": ["Noteworthy-Light", "GillSans-SemiBold", "AvenirNext-Medium"]},
    "clean-editorial": {"display": ["AvenirNext-DemiBold", "DINAlternate-Bold", "HelveticaNeue-Medium"],
                        "editorial": ["Georgia", "Charter-Roman", "Baskerville"],
                        "label": ["DINAlternate-Bold", "AvenirNext-Medium", "HelveticaNeue-Medium"]},
    "travel-journal": {"display": ["Cochin", "Didot", "Baskerville-SemiBold"],
                       "editorial": ["Georgia-Italic", "Cochin-Italic", "Baskerville-Italic"],
                       "label": ["AvenirNext-DemiBold", "GillSans-SemiBold", "Optima-Bold"]},
}
HAND_FONTS = {"night-atlas": ["BradleyHandITCTT-Bold"], "sand-relief": ["BradleyHandITCTT-Bold", "SnellRoundhand-Bold"],
              "archive-desk": ["BradleyHandITCTT-Bold", "Noteworthy-Bold"], "field-notebook": ["BradleyHandITCTT-Bold", "Noteworthy-Bold"],
              "clean-editorial": ["BradleyHandITCTT-Bold"], "travel-journal": ["SnellRoundhand-Bold", "BradleyHandITCTT-Bold"]}
MONO_FONTS = {"night-atlas": ["Menlo-Regular"], "sand-relief": ["AmericanTypewriter"], "archive-desk": ["AmericanTypewriter", "CourierNewPSMT"],
              "field-notebook": ["AmericanTypewriter"], "clean-editorial": ["Menlo-Regular"], "travel-journal": ["AmericanTypewriter"]}

FAMILIES = {
    "night-atlas": {
        "about": "geopolitics, night, tension: dark navy ground, graded grey relief, glowing subject, warm counter-party, yellow route",
        "case": {"display": "upper", "label": "upper"}, "tracking": {"display": 3, "label": 9},
        "palette": {"ground": "#0a1520", "ink": "#eaf0f4", "subject": "#5fd0e6", "counter": "#ff8456", "accent": "#f4c542",
                    "muted": "#8fa3b2", "land": "#1f3548", "water": "#08121b", "highlighter": "#f4c542"},
        "map": {"base": "relief", "relief": "gray50", "rasterAdjust": {"saturation": 0.3, "brightness": -0.1, "contrast": 1.3, "tint": "#9fc4e2"},
                "glow": True, "pitch": 0, "tiltShift": False, "graticule": True, "labels": "tracked-caps"},
        "texture": {"paper": 0.0, "grain": 0.22, "vignette": 0.6},
        "motion": {"enter": "bezier(0.16,1,0.3,1)", "exit": "bezier(0.7,0,0.84,0)", "settle": "outCubic", "draw_s": 3.2,
                   "arrival_gap_s": 2.0, "push": 0.06, "step": 0, "handheld": 0},
        "annotation": {"style": "clean", "wobble": 0, "boil": 0, "width": 5, "color": "accent"},
        "photo": {"frame": "none", "border": 0, "shadow": 0.5, "tilt": 0},
        "sound": {"palette": "digital-minimal"},
        "kit": {"lower_third": "rule", "title_align": "center", "glow_text": True, "highlight_skew": 0}},
    "sand-relief": {
        "about": "travel, deserts, rivers, history of a place: sunlit gold relief, saturated water, editorial serif, haze and tilt-shift",
        "case": {"display": "none", "label": "upper"}, "tracking": {"display": 1, "label": 7},
        "palette": {"ground": "#f0e2c3", "ink": "#2a2016", "subject": "#b4461c", "counter": "#6f2b3a", "accent": "#c9741a",
                    "muted": "#7d6a4c", "land": "#e1c48a", "water": "#2c7c93", "highlighter": "#f2c64a"},
        "map": {"base": "relief", "relief": "sr50", "rasterAdjust": {"saturation": 1.15, "brightness": 0.02, "contrast": 1.08, "tint": "#ffe2a8"},
                "glow": False, "pitch": 0, "tiltShift": True, "graticule": False, "labels": "serif-spaced"},
        "texture": {"paper": 0.0, "grain": 0.14, "vignette": 0.3},
        "motion": {"enter": "bezier(0.22,1,0.36,1)", "exit": "bezier(0.64,0,0.78,0)", "settle": "outCubic", "draw_s": 3.6,
                   "arrival_gap_s": 2.2, "push": 0.06, "step": 0, "handheld": 0},
        "annotation": {"style": "pen", "wobble": 1.1, "boil": 0, "width": 5, "color": "counter"},
        "photo": {"frame": "print", "border": 16, "shadow": 0.35, "tilt": 2},
        "sound": {"palette": "paper"},
        "kit": {"lower_third": "rule", "title_align": "left", "glow_text": False, "highlight_skew": -2}},
    "archive-desk": {
        "about": "family archives, documents, history: warm paper, sepia ink, typewriter and old-style serif, coral highlighter, printed photos",
        "case": {"display": "upper", "label": "upper"}, "tracking": {"display": 2, "label": 5},
        "palette": {"ground": "#e6d8ba", "ink": "#2a2018", "subject": "#7a4a26", "counter": "#9c3326", "accent": "#b8442c",
                    "muted": "#7f6c4e", "land": "#e4d3a8", "water": "#cdc8ac", "highlighter": "#ff8f6b"},
        "map": {"base": "paper", "relief": "none", "rasterAdjust": {"saturation": 0.35, "brightness": 0.02, "contrast": 1.0, "tint": "#e8d5a8"},
                "glow": False, "pitch": 0, "tiltShift": False, "graticule": True, "labels": "serif-spaced"},
        "texture": {"paper": 0.34, "grain": 0.3, "vignette": 0.42},
        "motion": {"enter": "bezier(0.22,1,0.36,1)", "exit": "bezier(0.64,0,0.78,0)", "settle": "outBack", "draw_s": 3.4,
                   "arrival_gap_s": 2.2, "push": 0.07, "step": 0, "handheld": 0},
        "annotation": {"style": "pen", "wobble": 1.6, "boil": 0, "width": 5, "color": "accent"},
        "photo": {"frame": "print", "border": 20, "shadow": 0.42, "tilt": 3},
        "sound": {"palette": "paper"},
        "kit": {"lower_third": "plate", "title_align": "left", "glow_text": False, "highlight_skew": -4}},
    "field-notebook": {
        "about": "personal journeys, slow travel, sketch-like: off-white paper, graphite map, ink and pencil annotations, stepped motion",
        "case": {"display": "none", "label": "none"}, "tracking": {"display": 0, "label": 1},
        "palette": {"ground": "#f2eee2", "ink": "#2b2d31", "subject": "#2c5a86", "counter": "#b23c35", "accent": "#c8502a",
                    "muted": "#7c7f84", "land": "#e8e2d0", "water": "#f2eee2", "highlighter": "#f5e07a"},
        "map": {"base": "paper", "relief": "none", "rasterAdjust": {"saturation": 0.0, "brightness": 0.0, "contrast": 1.0, "tint": "#ffffff"},
                "glow": False, "pitch": 0, "tiltShift": False, "graticule": False, "labels": "hand"},
        "texture": {"paper": 0.2, "grain": 0.08, "vignette": 0.16},
        "motion": {"enter": "bezier(0.33,1,0.68,1)", "exit": "bezier(0.64,0,0.78,0)", "settle": "outCubic", "draw_s": 3.0,
                   "arrival_gap_s": 2.0, "push": 0.05, "step": 2, "handheld": 0},
        "annotation": {"style": "pen", "wobble": 1.9, "boil": 3, "width": 4, "color": "accent"},
        "photo": {"frame": "print", "border": 14, "shadow": 0.3, "tilt": 2},
        "sound": {"palette": "paper"},
        "kit": {"lower_third": "plate", "title_align": "left", "glow_text": False, "highlight_skew": -5}},
    "clean-editorial": {
        "about": "explainers, data, modern cities: flat cream land and cyan water, DIN or Avenir type, crisp lines, no texture, smooth eases",
        "case": {"display": "none", "label": "upper"}, "tracking": {"display": -1, "label": 7},
        "palette": {"ground": "#f5f0e3", "ink": "#14202b", "subject": "#0a7ca6", "counter": "#d4493f", "accent": "#e8940a",
                    "muted": "#66737f", "land": "#ece1c6", "water": "#bfe1ec", "highlighter": "#ffe14d"},
        "map": {"base": "flat", "relief": "none", "rasterAdjust": {"saturation": 1.0, "brightness": 0.0, "contrast": 1.0, "tint": "#ffffff"},
                "glow": False, "pitch": 0, "tiltShift": False, "graticule": False, "labels": "tracked-caps"},
        "texture": {"paper": 0.0, "grain": 0.0, "vignette": 0.0},
        "motion": {"enter": "bezier(0.33,1,0.68,1)", "exit": "bezier(0.32,0,0.67,0)", "settle": "outCubic", "draw_s": 2.8,
                   "arrival_gap_s": 1.8, "push": 0.04, "step": 0, "handheld": 0},
        "annotation": {"style": "clean", "wobble": 0, "boil": 0, "width": 5, "color": "accent"},
        "photo": {"frame": "none", "border": 0, "shadow": 0.28, "tilt": 0},
        "sound": {"palette": "digital-minimal"},
        "kit": {"lower_third": "rule", "title_align": "left", "glow_text": False, "highlight_skew": 0}},
    "travel-journal": {
        "about": "holidays, family trips, short vertical travel: warm photographic relief, polaroids, hand script with serif, sunny accent, gentle handheld",
        "case": {"display": "none", "label": "upper"}, "tracking": {"display": 1, "label": 6},
        "palette": {"ground": "#f4e8d2", "ink": "#33261b", "subject": "#d9652a", "counter": "#2c7a88", "accent": "#e9a21d",
                    "muted": "#8c7861", "land": "#e6cf9f", "water": "#76bcc6", "highlighter": "#ffd75e"},
        "map": {"base": "relief", "relief": "sr50", "rasterAdjust": {"saturation": 0.85, "brightness": 0.05, "contrast": 1.04, "tint": "#ffeccc"},
                "glow": False, "pitch": 0, "tiltShift": False, "graticule": False, "labels": "serif-spaced"},
        "texture": {"paper": 0.0, "grain": 0.2, "vignette": 0.22},
        "motion": {"enter": "bezier(0.22,1,0.36,1)", "exit": "bezier(0.64,0,0.78,0)", "settle": "outBack", "draw_s": 3.0,
                   "arrival_gap_s": 2.0, "push": 0.05, "step": 0, "handheld": 1.2},
        "annotation": {"style": "pen", "wobble": 1.3, "boil": 0, "width": 6, "color": "accent"},
        "photo": {"frame": "polaroid", "border": 24, "shadow": 0.38, "tilt": 4},
        "sound": {"palette": "paper"},
        "kit": {"lower_third": "plate", "title_align": "left", "glow_text": False, "highlight_skew": -3}},
}
ROLES = ("subject", "counter", "accent")

# ---- layout and motion grammar per family. Seed 0 is the family's own grammar; any other seed may swap keys for one of the
# alternatives (alt), so two films of one family still differ in layout and motion, not only in palette and font.
#   title:    title_align left|center|lower-left, title_reveal mask-up|tracking|type|stagger-words|hand, title_ornament none|rule|bar|dots|scribble|double,
#             title_sub_case upper|none, title_sub_ratio (sub size / title size), title_scale
#   location: location_style block|inline-rule|plate|stamp
#   photos:   photo_from (rotation list for from:auto: drop|slide|fade-up|tape|develop), stack_layout pile|grid|strip|fan
#   maps:     marker dot-ring|pin|crosshair|badge, route_style dashed|solid|solid-glow|beads|double, camera creep|drift|stepped (map.labels is the label style)
#   motion:   tempo (duration multiplier), hold (hold multiplier), enter/settle/exit eases, step, handheld
GRAMMAR = {
    "night-atlas": {
        "kit": {"title_align": "center", "title_reveal": "tracking", "title_ornament": "none", "title_sub_case": "upper", "title_sub_ratio": 0.3,
                "title_scale": 1.0, "location_style": "inline-rule", "photo_from": ["slide", "fade-up"], "stack_layout": "strip",
                "marker": "crosshair", "route_style": "solid-glow", "camera": "creep"},
        "motion": {"tempo": 0.7, "hold": 1.35, "enter": "bezier(0.05,0.9,0.1,1)", "settle": "outExpo"},
        "annotation": {"style": "clean"},
        "alt": {"title_reveal": ["tracking", "mask-up"], "location_style": ["inline-rule", "plate"], "stack_layout": ["strip", "grid"], "marker": ["crosshair", "badge"]}},
    "sand-relief": {
        "kit": {"title_align": "lower-left", "title_reveal": "mask-up", "title_ornament": "rule", "title_sub_case": "none", "title_sub_ratio": 0.46,
                "title_scale": 1.08, "location_style": "block", "photo_from": ["fade-up", "slide", "drop"], "stack_layout": "fan",
                "marker": "dot-ring", "route_style": "beads", "camera": "drift"},
        "motion": {"tempo": 1.3, "hold": 1.15, "settle": "outCubic"},
        "annotation": {"style": "pen"},
        "alt": {"title_reveal": ["mask-up", "tracking"], "stack_layout": ["fan", "pile"], "route_style": ["beads", "double"], "marker": ["dot-ring", "pin"]}},
    "archive-desk": {
        "kit": {"title_align": "left", "title_reveal": "type", "title_ornament": "double", "title_sub_case": "none", "title_sub_ratio": 0.34,
                "title_scale": 0.9, "location_style": "stamp", "photo_from": ["tape", "drop"], "stack_layout": "pile",
                "marker": "badge", "route_style": "double", "camera": "creep"},
        "motion": {"tempo": 1.0, "hold": 1.0, "settle": "outCubic"},
        "annotation": {"style": "pen"},
        "alt": {"title_reveal": ["type", "mask-up"], "location_style": ["stamp", "plate"], "stack_layout": ["pile", "grid"], "route_style": ["double", "dashed"]}},
    "field-notebook": {
        "kit": {"title_align": "left", "title_reveal": "hand", "title_ornament": "scribble", "title_sub_case": "none", "title_sub_ratio": 0.4,
                "title_scale": 0.95, "location_style": "plate", "photo_from": ["tape", "slide"], "stack_layout": "grid",
                "marker": "pin", "route_style": "dashed", "camera": "stepped"},
        "motion": {"tempo": 1.0, "hold": 1.0, "settle": "outCubic", "step": 2},
        "annotation": {"style": "pen"},
        "alt": {"title_reveal": ["hand", "type"], "location_style": ["plate", "stamp"], "stack_layout": ["grid", "pile"], "marker": ["pin", "badge"]}},
    "clean-editorial": {
        "kit": {"title_align": "left", "title_reveal": "stagger-words", "title_ornament": "bar", "title_sub_case": "upper", "title_sub_ratio": 0.3,
                "title_scale": 1.0, "location_style": "block", "photo_from": ["fade-up", "slide"], "stack_layout": "grid",
                "marker": "badge", "route_style": "solid", "camera": "creep"},
        "motion": {"tempo": 0.8, "hold": 0.85, "enter": "bezier(0.2,0,0,1)", "settle": "outQuart", "exit": "bezier(0.4,0,1,1)"},
        "annotation": {"style": "clean"},
        "alt": {"title_reveal": ["stagger-words", "mask-up"], "location_style": ["block", "inline-rule"], "stack_layout": ["grid", "strip"], "marker": ["badge", "dot-ring"]}},
    "travel-journal": {
        "kit": {"title_align": "center", "title_reveal": "hand", "title_ornament": "dots", "title_sub_case": "none", "title_sub_ratio": 0.42,
                "title_scale": 1.0, "location_style": "stamp", "photo_from": ["develop", "drop", "fade-up"], "stack_layout": "fan",
                "marker": "pin", "route_style": "dashed", "camera": "drift"},
        "motion": {"tempo": 1.15, "hold": 1.1, "settle": "outBack"},
        "annotation": {"style": "marker"},
        "alt": {"title_reveal": ["hand", "stagger-words"], "location_style": ["stamp", "block"], "stack_layout": ["fan", "pile"], "route_style": ["dashed", "beads"]}},
}
for _f, _g in GRAMMAR.items():
    FAMILIES[_f]["kit"].update(_g["kit"])
    FAMILIES[_f]["motion"].update(_g["motion"])
    FAMILIES[_f]["annotation"].update(_g["annotation"])
FAMILIES["archive-desk"]["map"]["labels"] = "mono-caps"
FAMILIES["clean-editorial"]["map"]["labels"] = "plate"


def make_style(family, seed=0, film=None):
    """A style file from a family. Seed 0 is the family's starting point; any other seed picks among 2-3 fonts per role
    and moves hues, texture and motion inside the family's constraints, so two films of one family still differ."""
    if family not in FAMILIES:
        raise KitError(f"unknown family {family!r}; one of {', '.join(FAMILIES)}")
    fam = copy.deepcopy(FAMILIES[family])
    rng = random.Random(f"{family}:{seed}")
    opts = FONT_OPTIONS[family]
    pick = (lambda lst: lst[rng.randrange(len(lst))]) if seed else (lambda lst: lst[0])
    pal = fam["palette"]
    if seed:
        for role in ROLES:
            pal[role] = shift_hue(pal[role], rng.uniform(-14, 14), rng.uniform(-0.03, 0.03))
        pal["ground"] = shift_hue(pal["ground"], rng.uniform(-8, 8))
        pal["land"] = shift_hue(pal["land"], rng.uniform(-8, 8))
        pal["water"] = shift_hue(pal["water"], rng.uniform(-10, 10))
        pal["muted"] = shift_hue(pal["muted"], rng.uniform(-8, 8))
        fam["texture"]["grain"] = round(max(0.0, fam["texture"]["grain"] * rng.uniform(0.7, 1.3)), 3)
        fam["texture"]["vignette"] = round(max(0.0, fam["texture"]["vignette"] * rng.uniform(0.8, 1.2)), 3)
        fam["motion"]["push"] = round(fam["motion"]["push"] * rng.uniform(0.8, 1.25), 3)
        fam["motion"]["draw_s"] = round(fam["motion"]["draw_s"] * rng.uniform(0.9, 1.15), 2)
        for key, opts_ in GRAMMAR[family]["alt"].items():
            fam["kit"][key] = opts_[rng.randrange(len(opts_))]
        fam["motion"]["tempo"] = round(fam["motion"]["tempo"] * rng.uniform(0.9, 1.12), 3)
        if fam["map"]["pitch"] or fam["map"]["tiltShift"]:
            fam["map"]["pitch"] = int(rng.choice([0, 0, 28, 34]))
    pal["ink"] = ensure_contrast(pal["ink"], pal["ground"], 7.0)
    for role in ROLES + ("muted",):
        pal[role] = ensure_contrast(pal[role], pal["ground"], 3.0)
    lowc = FAMILIES[family]["case"]
    style = {
        "film": film or "", "family": family, "seed": seed, "version": 1,
        "type": {"display": {"font": pick(opts["display"]), "case": lowc["display"], "tracking": FAMILIES[family]["tracking"]["display"]},
                 "editorial": {"font": pick(opts["editorial"]), "tracking": 0},
                 "label": {"font": pick(opts["label"]), "case": lowc["label"], "tracking": FAMILIES[family]["tracking"]["label"]},
                 "hand": {"font": pick(HAND_FONTS[family])}, "mono": {"font": pick(MONO_FONTS[family])}},
        "palette": pal, "map": fam["map"], "texture": fam["texture"], "motion": fam["motion"], "annotation": fam["annotation"],
        "photo": fam["photo"], "sound": fam["sound"], "kit": fam["kit"],
    }
    return style


def history_path():
    return storage.home_dir() / "style-history.jsonl"


def read_history():
    p = history_path()
    out = []
    if p.is_file():
        for line in p.read_text().splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def check_history(style, allow_same=False):
    """The director does not want every film to look the same: refuse a style whose hash equals the previous film's."""
    h = style_hash(style)
    prev = [r for r in read_history() if r.get("film") != style.get("film") or not style.get("film")]
    if prev and prev[-1].get("style_hash") == h and not allow_same:
        raise KitError(f"this style is identical (hash {h[:12]}) to the previous film's ({prev[-1].get('film') or '?'}); "
                       "pick another --family or --seed, or pass --allow-same to reuse it deliberately")
    return h


def record_history(style, project=None):
    p = history_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as fh:
        fh.write(json.dumps({"date": date.today().isoformat(), "project": project or "", "film": style.get("film", ""),
                             "family": style["family"], "style_hash": style_hash(style)}) + "\n")


def load_style(path):
    try:
        st = json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        raise KitError(f"cannot read style {path}: {e}")
    for k in ("family", "type", "palette", "map", "motion", "annotation", "photo", "sound"):
        if k not in st:
            raise KitError(f"style {path} lacks {k!r}")
    base = FAMILIES.get(st["family"])
    st["kit"] = {**(base["kit"] if base else {"lower_third": "rule", "title_align": "left", "glow_text": False}), **st.get("kit", {})}
    if base:
        st["motion"] = {**{kk: vv for kk, vv in base["motion"].items() if kk in ("tempo", "hold")}, **st["motion"]}
    st.setdefault("texture", {"paper": 0.0, "grain": 0.0, "vignette": 0.0})
    return st


# ====================================================================== builder
MIN_TEXT = 30
BADGE_D, BADGE_TEXT = 64, 40      # numbered map badge: disc diameter and digit size (1080-short-side px)
SCRIM_OPACITY = 0.55          # a feathered rounded rectangle hugging the text block; raised only as far as the contrast test needs
SCRIM_GROUND_OPACITY = 0.62   # scrim "ground": the style's ground colour, for light families over dark footage
SCRIM_PAD = (64.0, 40.0)      # padding around the measured text bounds, in 1080-short-side px
SCRIM_BLUR = 26
SAFE_X = 0.075                                   # horizontal margin (fraction of width), inside the 5 % title-safe margin


def est_factor(font):
    f = font or ""
    if "Condensed" in f:
        k = 0.42
    elif any(s in f for s in ("Typewriter", "Courier", "Menlo")):
        k = 0.60
    elif any(s in f for s in ("Bradley", "Noteworthy", "MarkerFelt", "Snell")):
        k = 0.45
    elif any(s in f for s in ("Didot", "Bodoni")):
        k = 0.50
    elif any(s in f for s in ("Baskerville", "Georgia", "Palatino", "Cochin", "Charter", "Iowan", "Hoefler")):
        k = 0.50
    else:
        k = 0.55
    if any(s in f for s in ("Heavy", "Black", "Bold", "Semibold", "SemiBold", "DemiBold")):
        k += 0.04
    return k


def est_width(text, font, size, tracking=0.0, upper=False):
    return len(text) * (size * est_factor(font) * (1.18 if upper else 1.0) + tracking)


_METRICS = {}


def text_metrics(items):
    """Real CoreText widths and heights from `motion_render --measure` (items: dicts with text, font, size, tracking, case);
    falls back to the width estimate when the renderer is not available. Cached."""
    keys = [(i["text"], i["font"], round(i["size"], 2), round(i.get("tracking", 0), 2), i.get("case", "none")) for i in items]
    todo = [(kk, i) for kk, i in zip(keys, items) if kk not in _METRICS]
    if todo:
        got = None
        try:
            with tempfile.TemporaryDirectory(prefix="fe-kit-measure-") as td:
                f = Path(td) / "m.json"
                f.write_text(json.dumps([{"text": i["text"], "font": i["font"], "size": i["size"], "tracking": i.get("tracking", 0),
                                          "case": i.get("case", "none")} for _, i in todo]))
                r = subprocess.run(renderer_bin() + ["--measure", str(f)], capture_output=True, text=True, timeout=60)
                if r.returncode == 0:
                    got = json.loads(r.stdout.strip().splitlines()[-1])
        except (KitError, OSError, ValueError, subprocess.SubprocessError):
            got = None
        for n, (kk, i) in enumerate(todo):
            if got and n < len(got):
                _METRICS[kk] = got[n]
            else:
                w = est_width(i["text"], i["font"], i["size"], i.get("tracking", 0), i.get("case") == "upper")
                _METRICS[kk] = {"width": w, "height": i["size"] * 1.25, "ascent": i["size"] * 0.95, "descent": i["size"] * 0.3, "estimated": True}
    return [_METRICS[kk] for kk in keys]


def wrap_lines(text, font, size, tracking, upper, max_w, max_lines=4):
    """Greedy wrap, then rebalanced: the narrowest column that keeps the line count."""
    words = text.split()
    if not words:
        return [""]

    def greedy(limit):
        lines, cur = [], ""
        for w in words:
            t = (cur + " " + w).strip()
            if cur and est_width(t, font, size, tracking, upper) > limit:
                lines.append(cur)
                cur = w
            else:
                cur = t
        lines.append(cur)
        return lines
    best = greedy(max_w)
    n = len(best)
    lo, hi = max_w * 0.45, max_w
    for _ in range(14):
        mid = (lo + hi) / 2
        cand = greedy(mid)
        if len(cand) <= n:
            best, hi = cand, mid
        else:
            lo = mid
    return best


class K:
    """Layer builder for one graphic: units are 1080-short-side pixels; positions are emitted as frame fractions."""

    def __init__(self, style, W, H, fps=30, opaque=False, name="graphic"):
        self.st, self.W, self.H, self.fps, self.opaque, self.name = style, W, H, fps, opaque, name
        self.unit = min(W, H) / 1080.0
        self.wu, self.hu = W / self.unit, H / self.unit
        self.vertical = H > W
        self.layers, self.cam, self.warnings, self.meta = [], {}, [], {"honesty": {}}
        self._pool, self.scrim, self._pooled = [], True, False
        self.pal, self.mo = style["palette"], style["motion"]
        self.frames = 0
        self._n = 0
        light = lum(self.pal["ground"]) > 0.4
        over = mix(self.pal["ink"] if not light else self.pal["ground"], "#ffffff", 0.45)   # overlay type: near-white, held up by the ink pool
        self.ink = self.pal["ink"] if opaque else over
        self.sub_ink = self.pal["muted"] if opaque else mix(over, "#808080", 0.08)
        self.light_ground = light
        self.scrim_mode = "ink"
        self.tempo = float(self.mo.get("tempo", 1.0))
        self.hold_mult = float(self.mo.get("hold", 1.0))
        # lifecycle (motion_lifecycle.py): exits are written at spec() time so a graphic's layers leave in order
        self.tone = self.mo.get("tone") or self.kit("tone") or "neutral"
        self.exit_pref = self.kit("exit")          # an exit name, a relation, or "fade" for the plain legacy fade
        self.index = 0                              # the graphic's place in the film, varies choices deterministically
        self._exits = []
        self.photo_exit_pref = None                 # content "photo_exit": a photo exit name or a relation
        self.flat_ground = False                    # an opaque ground without the family's paper texture

    def use_ground_scrim(self):
        """scrim: "ground": a light, ground-coloured block behind dark type, for light families over dark footage."""
        self.scrim_mode = "ground"
        if not self.opaque:
            self.ink = ensure_contrast(self.pal["ink"], mix(self.pal["ground"], "#000000", 0.2), 7.0)
            self.sub_ink = ensure_contrast(self.pal["muted"], mix(self.pal["ground"], "#000000", 0.2), 4.6)

    def hold_s(self, ct, default):
        return float(ct["hold_s"]) if "hold_s" in ct else default * self.hold_mult

    # ---- small helpers
    def c(self, ref):
        return self.pal.get(ref, ref)

    def f(self, sec):
        return int(round(sec * self.fps))

    def kit(self, key, default=None):
        return self.st.get("kit", {}).get(key, default)

    def X(self, frac):
        return frac * self.wu

    def Y(self, frac):
        return frac * self.hu

    def fx(self, xu):
        return xu / self.wu

    def fy(self, yu):
        return yu / self.hu

    def ez(self, which="enter"):
        if which == "settle":
            return self.mo.get("settle", "outCubic")
        return self.mo.get(which, "outCubic")

    def ks(self, *pts, ease=None):
        """Keys from (seconds, value[, ease]) points; the first point carries no ease."""
        out = []
        for i, p in enumerate(pts):
            e = p[2] if len(p) > 2 else (ease if i else None)
            k = {"f": self.f(p[0]), "v": round(p[1], 4) if isinstance(p[1], float) else p[1]}
            if e and i:
                k["ease"] = e
            out.append(k)
        # frames must increase strictly except for holds; nudge equal frames so every key is addressable
        for a, b in zip(out, out[1:]):
            if b["f"] < a["f"]:
                b["f"] = a["f"]
        return out

    def font(self, role):
        return self.st["type"][role]["font"]

    def tcase(self, role):
        return self.st["type"][role].get("case", "none")

    def track(self, role):
        return self.st["type"][role].get("tracking", 0)

    def lid(self, base):
        self._n += 1
        return f"{base}{self._n}"

    def add(self, layer, base=None):
        layer = dict(layer)
        layer.setdefault("id", self.lid(base or layer["type"]))
        self.layers.append(layer)
        return layer

    def shadow(self, blur=18, dy=4, op=0.5, color="#000000"):
        return {"shadow": {"blur": blur, "offset": [0, dy], "opacity": op, "color": color}}

    # ---- text
    def text(self, role, text, y, x=None, size=60, align="center", color=None, t=0.0, reveal="rise", dur=0.95,
             exit_t=None, maxw=None, lines=None, tracking=None, z=1, leading=1.12, glow=None, shadow=None, box=None,
             case=None, stagger_words=True, base="text", extra=None, sfx=None, group="main"):
        size = max(size, MIN_TEXT)                         # nothing under 30 px (at a 1080 short side) is ever drawn
        font = self.font(role)
        case = case if case is not None else self.tcase(role)
        track = self.track(role) if tracking is None else tracking
        upper = case == "upper"
        if x is None:
            x = self.wu / 2
        if lines is None:
            if maxw is None:
                maxw = 0.86
            lines = wrap_lines(text, font, size, track, upper, maxw * self.wu)
        col = color or self.ink
        L = {"type": "text", "lines": lines, "font": font, "size": size, "tracking": track, "color": self.c(col),
             "position": [round(self.fx(x), 4), round(self.fy(y), 4)], "align": align, "leading": leading, "z": z}
        if upper:
            L["case"] = "upper"
        if maxw:
            L["maxWidth"] = maxw
        a = {}
        e_in = self.ez("enter")
        f0 = self.f(t)
        dur = dur * self.tempo
        if reveal == "rise":
            L["mask"] = True
            L["staggerBy"], L["stagger"] = ("line", 3) if len(lines) > 1 else ("word", 2)
            a["y"] = [{"f": f0, "v": round(size * 1.15, 2)}, {"f": f0 + self.f(dur), "v": 0, "ease": e_in}]
            a["opacity"] = [{"f": f0, "v": 0}, {"f": f0 + max(1, self.f(dur * 0.35)), "v": 1, "ease": "outCubic"}]
        elif reveal == "fade":
            a["opacity"] = [{"f": f0, "v": 0}, {"f": f0 + self.f(dur), "v": 1, "ease": "outCubic"}]
            a["y"] = [{"f": f0, "v": round(size * 0.22, 2)}, {"f": f0 + self.f(dur), "v": 0, "ease": e_in}]
        elif reveal == "words":
            L["staggerBy"], L["stagger"] = "word", 5
            a["opacity"] = [{"f": f0, "v": 0}, {"f": f0 + self.f(dur * 0.6), "v": 1, "ease": "outCubic"}]
            a["y"] = [{"f": f0, "v": round(size * 0.35, 2)}, {"f": f0 + self.f(dur), "v": 0, "ease": e_in}]
        elif reveal == "tracking":
            a["tracking"] = [{"f": f0, "v": track + size * 0.28}, {"f": f0 + self.f(dur * 1.4), "v": track, "ease": e_in}]
            a["opacity"] = [{"f": f0, "v": 0}, {"f": f0 + self.f(dur * 0.7), "v": 1, "ease": "outCubic"}]
        elif reveal == "type":
            n = sum(len(s) for s in lines)
            L["cursor"], L["cursorBlink"] = "_", 8
            a["chars"] = [{"f": f0, "v": 0}, {"f": f0 + max(n, self.f(dur)), "v": n}]
        elif reveal == "sweep":
            a["reveal"] = [{"f": f0, "v": 0}, {"f": f0 + self.f(dur), "v": 1, "ease": "inOutCubic"}]
        elif reveal == "none":
            if t > 0:
                a["opacity"] = [{"f": 0, "v": 0}, {"f": f0, "v": 0}, {"f": f0 + 1, "v": 1}]
        else:
            raise KitError(f"unknown text reveal {reveal!r}")
        pending = exit_t is not None and self.exit_pref != "legacy"
        if exit_t is not None and not pending:
            a["fade"] = [{"f": self.f(exit_t) - self.f(0.55), "v": 1}, {"f": self.f(exit_t), "v": 0, "ease": self.ez("exit")}]
        if box:
            L["box"] = box
            b0 = f0
            a["boxReveal"] = [{"f": b0, "v": 0}, {"f": b0 + self.f(0.7), "v": 1, "ease": e_in}]
        if a:
            L["animate"] = a
        fx = {}
        if glow:
            fx["glow"] = glow
        if shadow is None and not self.opaque and self.scrim_mode != "ground":
            shadow = self.shadow()
        if shadow:
            fx.update(shadow if "shadow" in shadow else {"shadow": shadow})
        if fx:
            L["effects"] = fx
        if sfx:
            L["sfx"] = sfx
        if extra:
            L.update(extra)
        added = self.add(L, base)
        if pending:
            words = sum(len(s.split()) for s in lines)
            self._exits.append({"layer": added, "kind": "text", "t": t, "exit_t": exit_t, "enter": reveal, "base": base,
                                "words": words, "hold_s": max(0.0, exit_t - t - dur)})
        if not self.opaque and self.scrim and not box:
            self._pool.append({"layer": added, "group": group, "t": t, "exit": exit_t, "z": z})
        return added

    def rule(self, x0, x1, y, t, color="accent", width=3, dur=0.7, exit_t=None, base="rule", wobble=0, z=1):
        L = {"type": "path", "points": [[round(self.fx(x0), 4), round(self.fy(y), 4)], [round(self.fx(x1), 4), round(self.fy(y), 4)]],
             "width": width, "color": self.c(color), "cap": "butt", "z": z,
             "animate": {"draw": [{"f": self.f(t), "v": 0}, {"f": self.f(t) + self.f(dur), "v": 1, "ease": self.ez("enter")}]}}
        if wobble:
            L["wobble"] = wobble
        if exit_t is not None and self.exit_pref == "legacy":
            L["animate"]["opacity"] = [{"f": self.f(exit_t) - self.f(0.55), "v": 1}, {"f": self.f(exit_t), "v": 0, "ease": self.ez("exit")}]
        added = self.add(L, base)
        if exit_t is not None and self.exit_pref != "legacy":
            self._exits.append({"layer": added, "kind": "rule", "t": t, "exit_t": exit_t, "base": base})
        return added

    def finish_exits(self):
        """Choose and write every pending exit (motion_lifecycle.py). Layers sharing an exit time are one group:
        the earliest text layer's lifecycle sets the group's relation, and the group leaves in choreographed order."""
        if not self._exits:
            return
        groups = {}
        for e in self._exits:
            groups.setdefault(round(e["exit_t"], 3), []).append(e)
        self.meta.setdefault("lifecycle", [])
        for gi, (et, es) in enumerate(sorted(groups.items())):
            texts = sorted([e for e in es if e["kind"] == "text"], key=lambda e: e["t"])
            lead = None
            for e in texts:
                role = "title" if e is texts[0] else str(e["base"]).split("-")[0]
                prefer = self.exit_pref if lead is None else (self.exit_pref if self.exit_pref in life.EXITS else lead["relation"])
                e["life"] = life.choose(e["enter"], self.tone, role, self.index + gi, e["words"], e["hold_s"], prefer)
                if lead is None:
                    lead = e["life"]
                e["enter_end_f"] = life._arrived_frame(e["layer"])
            if lead is None:                    # rules only: undraw them like a mirror exit
                lead = life.choose("sweep", self.tone, "rule", self.index + gi, prefer="mirror")
            rule_exit = {"pass-through": "retract", "mirror": "undraw", "hard": "cut"}.get(lead["relation"], "fade")
            for e in es:
                if e["kind"] == "rule":
                    e["life"] = {"enter": "draw", "hold": "still", "exit": rule_exit, "relation": lead["relation"],
                                 "exit_s": lead["exit_s"], "ease": lead["ease"], "order": lead["order"]}
            life.choreograph(es, self.f(et), self.fps)
            probe = {"fps": self.fps, "frames": 0, "layers": [e["layer"] for e in es if e["kind"] == "text"]}
            self.warnings += [f"lifecycle: {x['layer']} {x['detail']}" for x in life.audit(probe)
                              if x["kind"] == "short-hold"]   # measured from the real exit start, after choreography
            self.meta["lifecycle"].append({"exit_t": et, "tone": self.tone, "relation": lead["relation"],
                                           "layers": [{"id": e["layer"].get("id"), "enter": e["life"].get("enter", e.get("enter")),
                                                       "hold": e["life"].get("hold"), "exit": e["life"]["exit"],
                                                       "order": e["life"].get("order")} for e in es]})
        self._exits = []

    # ---- camera: a slow push on whatever is held
    def creep(self, t0, t1, amount=None, ease="inOutCubic", mute=True):
        amount = self.mo.get("push", 0.05) if amount is None else amount
        self.cam.setdefault("zoom", [])
        z = self.cam["zoom"]
        if not z:
            z.append({"f": 0, "v": 1.0})
        if self.f(t0) > z[-1]["f"]:
            z.append({"f": self.f(t0), "v": z[-1]["v"]})
        z.append({"f": self.f(t1), "v": round(z[-1]["v"] + amount, 4), "ease": ease})

    def orbit(self, spec, t0, t1):
        """A delayed-bearing orbit (Creative Lab wave 2b): the camera rolls `deg` degrees as the push completes, starting
        `delay` of the move after it began (the bearing lags the zoom, so the place is brought out rather than spun).
        spec: true (22 degrees, delay 0.33) or {"deg": 8..35 or -35..-8, "delay": 0.25..0.4}. Every text layer and every
        geo layer carrying labels becomes a billboard, so names stay upright while the map turns under them."""
        if spec is None or spec is False:
            return None
        o = {"deg": 22.0, "delay": 0.33} if spec is True else dict(spec) if isinstance(spec, dict) else None
        if o is None:
            raise KitError("orbit is true or {deg, delay}")
        unknown = set(o) - {"deg", "delay"}
        if unknown:
            raise KitError(f"orbit takes deg and delay, not {', '.join(sorted(unknown))}")
        deg, delay = float(o.get("deg", 22.0)), float(o.get("delay", 0.33))
        if not 8.0 <= abs(deg) <= 35.0:
            raise KitError("orbit deg must be 8 to 35 degrees either way: less reads as drift, more turns labels and "
                           "north far enough to disorient")
        if not 0.25 <= delay <= 0.4:
            raise KitError("orbit delay is the share of the move before the bearing starts: 0.25 to 0.4")
        if t1 - t0 < 1.5:
            raise KitError("an orbit needs a camera move of at least 1.5 s")
        ts = t0 + delay * (t1 - t0)
        self.cam["rot"] = [{"f": 0, "v": 0.0}, {"f": self.f(ts), "v": 0.0}, {"f": self.f(t1), "v": round(deg, 3), "ease": "inOutCubic"}]
        for L in self.layers:
            if L.get("type") == "text" and L.get("z", 1) != 0:
                L["billboard"] = True
            elif L.get("type") == "geo" and (L.get("areaLabels") or L.get("markers")):
                L["billboard"] = True
        rec = {"deg": round(deg, 3), "delay": delay, "starts_s": round(ts, 3), "ends_s": round(t1, 3),
               "move_s": [round(t0, 3), round(t1, 3)], "labels": "billboard (upright)"}
        self.meta["orbit"] = rec
        return rec

    def camera_move(self, t0, t1, amount=None):
        """The family's camera behaviour on whatever is held: a creep (slow push), a drift (push plus a slow lateral slide) or a stepped push."""
        amount = self.mo.get("push", 0.05) if amount is None else amount
        mode = self.kit("camera", "creep")
        if mode == "drift":
            self.creep(t0, t1, amount * 0.7, ease="inOutCubic")
            sgn = 1 if (zlib.crc32(self.name.encode()) + int(self.st.get("seed", 0))) % 2 else -1
            span = 16.0 * sgn
            self.cam["x"] = [{"f": self.f(t0), "v": round(-span, 2)}, {"f": self.f(t1), "v": round(span, 2), "ease": "inOutCubic"}]
        elif mode == "stepped":
            n = max(3, int((t1 - t0) / 1.4))
            z = self.cam.setdefault("zoom", [])
            if not z:
                z.append({"f": 0, "v": 1.0})
            base = z[-1]["v"]
            for i in range(1, n + 1):
                ta, tb = t0 + (t1 - t0) * (i - 1) / n, t0 + (t1 - t0) * i / n
                z.append({"f": self.f(ta + (tb - ta) * 0.72), "v": round(base + amount * (i - 1) / n, 4)})
                z.append({"f": self.f(tb), "v": round(base + amount * i / n, 4), "ease": "outCubic"})
        else:
            self.creep(t0, t1, amount)

    # ---- the ground: paper under, grain and vignette over (opaque graphics only)
    def ground_under(self):
        if getattr(self, "backdrop_layer", None):          # a procedural backdrop replaces the paper ground
            return [self.backdrop_layer]
        tx = self.st.get("texture", {})
        lay = []
        if self.opaque and tx.get("paper", 0) > 0 and not getattr(self, "paper_over", False) and not self.flat_ground:
            lay.append({"id": "paper", "type": "texture", "kind": "paper", "color": self.pal["ground"], "amount": tx["paper"],
                        "seed": int(self.st.get("seed", 0)) + 3})
        return lay

    def ground_over(self):
        tx = self.st.get("texture", {})
        lay = []
        if getattr(self, "paper_over", False):
            lay.append({"id": "paper", "type": "texture", "kind": "paper", "color": mix(self.pal["ground"], "#ffffff", 0.55), "amount": tx["paper"] * 0.7,
                        "seed": int(self.st.get("seed", 0)) + 3, "blend": "multiply"})
        deckle = (self.st.get("map") or {}).get("deckle") and getattr(self, "out", None) is not None and getattr(self, "treatment", None)
        if tx.get("vignette", 0) > 0:
            vc = "#000000" if not self.light_ground else mix(self.pal["ink"], self.pal["ground"], 0.35)
            lay.append({"id": "vignette", "type": "texture", "kind": "vignette", "amount": tx["vignette"], "softness": 0.75, "color": vc})
        if deckle:                                       # a deckled postcard border, in a lighter paper colour, over the map
            name = mt.deckle_frame(self.out / "assets", self.W, self.H, mix(self.pal["ground"], "#ffffff", 0.45), int(self.st["map"].get("deckle_seed", 1)))
            self.meta.setdefault("assets", []).append({"role": "deckle", "source": "generated", "copy": f"assets/{name}"})
            lay.append({"id": "deckle", "type": "texture", "kind": "image", "image": f"assets/{name}", "mode": "stretch"})
        if tx.get("grain", 0) > 0:
            lay.append({"id": "grain", "type": "texture", "kind": "grain", "amount": tx["grain"], "size": 1.4,
                        "blend": "overlay" if not self.light_ground else "softLight"})
        return lay

    def add_pools(self):
        """A scrim behind overlay text: a feathered rounded rectangle that hugs the measured text block plus padding (not a round pool),
        at a low opacity and a small blur, so type reads over any footage without a visible box. One per text block, fading in and out
        with its text. scrim "ground" uses the style's ground colour (light) instead of dark ink."""
        if self._pooled or self.opaque or not self.scrim or not self._pool:
            return
        self._pooled = True
        reqs = []
        for r in self._pool:
            L = r["layer"]
            for ln in L["lines"]:
                reqs.append({"text": ln, "font": L["font"], "size": L["size"], "tracking": L.get("tracking", 0), "case": L.get("case", "none")})
        mets = iter(text_metrics(reqs))
        groups = {}
        for r in self._pool:
            L = r["layer"]
            w = max(next(mets)["width"] for _ in L["lines"])
            h = len(L["lines"]) * L["size"] * L.get("leading", 1.12)
            x, y = L["position"][0] * self.wu, L["position"][1] * self.hu
            x0 = x if L.get("align") == "left" else (x - w if L.get("align") == "right" else x - w / 2)
            g = groups.setdefault(r["group"], {"rect": None, "t": r["t"], "exit": r["exit"], "first": L, "z": r["z"]})
            rc = (x0, y - h / 2, x0 + w, y + h / 2)
            g["rect"] = rc if g["rect"] is None else (min(g["rect"][0], rc[0]), min(g["rect"][1], rc[1]), max(g["rect"][2], rc[2]), max(g["rect"][3], rc[3]))
            g["t"] = min(g["t"], r["t"])
            gone = life._gone_frame(L)                 # the choreographed exit, not the nominal exit time
            ex = gone / self.fps if gone is not None and r["exit"] is not None else r["exit"]
            if ex is not None:
                g["exit"] = ex if g.get("_set") is None else max(g["exit"], ex)
                g["_set"] = True
        if self.scrim_mode == "ground":
            col, op = mix(self.pal["ground"], "#ffffff", 0.2), SCRIM_GROUND_OPACITY
        else:
            darker = self.pal["ground"] if lum(self.pal["ground"]) < lum(self.pal["ink"]) else self.pal["ink"]
            col, op = mix(darker, "#000000", 0.85), SCRIM_OPACITY
        op = float(self.scrim_opacity) if getattr(self, "scrim_opacity", None) else op
        padx, pady = SCRIM_PAD
        for gname, g in groups.items():
            x0, y0, x1, y1 = g["rect"]
            R = [round(self.fx(x0 - padx), 5), round(self.fy(y0 - pady), 5), round(self.fx(x1 - x0 + 2 * padx), 5), round(self.fy(y1 - y0 + 2 * pady), 5)]
            keys = [{"f": self.f(g["t"]), "v": 0}, {"f": self.f(g["t"]) + self.f(0.9), "v": op, "ease": "outCubic"}]
            if g["exit"] is not None:
                keys += [{"f": self.f(g["exit"]) - self.f(0.55), "v": op}, {"f": self.f(g["exit"]), "v": 0}]
            pool = {"id": f"pool-{gname}", "type": "rect", "rect": R, "color": col, "radius": 30,
                    "effects": {"blur": SCRIM_BLUR}, "z": g["first"].get("z", 1), "sfx": {"cue": "none"}, "animate": {"opacity": keys}}
            grow = getattr(self, "pool_reveal", {}).get(gname)   # kinetic words: the scrim widens word by word
            if grow:
                pool["revealFrom"], pool["animate"]["reveal"] = "left", grow
            self.layers.insert(self.layers.index(g["first"]), pool)
        self.meta["scrim"] = {"opacity": op, "groups": len(groups), "mode": self.scrim_mode, "shape": "rounded-rect"}

    def spec(self):
        try:
            self.finish_exits()
        except life.LifecycleError as e:
            raise KitError(str(e)) from None
        self.add_pools()
        layers = self.ground_under() + self.layers + (self.ground_over() if self.opaque else [])
        sp = {"size": [self.W, self.H], "fps": self.fps, "frames": self.frames,
              "background": getattr(self, "bg_override", self.pal["ground"]) if self.opaque else None, "safe": 0.9, "layers": layers}
        cam = {}
        if self.cam:
            cam["animate"] = self.cam
            if self.mo.get("handheld"):
                cam["handheld"] = {"amp": self.mo["handheld"], "freq": 0.7, "seed": int(self.st.get("seed", 0)) + 4, "rotAmp": 0.12}
        if self.mo.get("step", 0) > 1 and (cam or any("boil" in x for x in self.layers)):
            cam["step"] = self.mo["step"]
        if cam:
            sp["camera"] = cam
        return sp

    def end(self, duration):
        self.frames = max(2, self.f(duration))
        self.meta["duration_s"] = self.frames / self.fps
        return self.meta["duration_s"]

    def pad_over(self, key):
        return self.hu * 0.0


# ====================================================================== content helpers
def need(ct, key, kind=None):
    if key not in ct or ct[key] in (None, "", []):
        raise KitError(f"content needs {key!r}")
    v = ct[key]
    if kind and not isinstance(v, kind):
        raise KitError(f"content {key!r} must be {kind.__name__}")
    return v


def frac_pt(p, key="at"):
    if not (isinstance(p, (list, tuple)) and len(p) >= 2 and all(isinstance(v, (int, float)) for v in p[:2])):
        raise KitError(f"{key} must be [x, y] frame fractions")
    return float(p[0]), float(p[1])


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


# ====================================================================== components: type
def fmt_coord(coord):
    """'13.52 S 71.97 W' from [lon, lat] or a string given as is."""
    if isinstance(coord, str):
        return coord
    lon, lat = float(coord[0]), float(coord[1])
    return f"{abs(lat):.2f}° {'N' if lat >= 0 else 'S'}   {abs(lon):.2f}° {'E' if lon >= 0 else 'W'}"


def left_x(k):
    return k.wu * (0.09 if k.vertical else 0.085)


def ornament(k, kind, x, y, align, t, end, length=None):
    """A rule, bar, dots, scribble or double line at (x, y) (units; x is the block's left, centre or right by align). Returns its height."""
    if kind in (None, "none", ""):
        return 0.0
    ln = length or 72
    x0 = x if align == "left" else (x - ln / 2 if align == "center" else x - ln)
    if kind == "rule":
        k.rule(x0, x0 + ln, y, t, exit_t=end, base="rule")
        return 3.0
    if kind == "double":
        for dy in (-5, 5):
            k.rule(x0, x0 + max(ln, 150), y + dy, t, width=2, dur=0.8, exit_t=end, base="rule")
        return 12.0
    if kind == "scribble":
        ln = max(ln, 260)
        pts = [(x0 + ln * i / 6, y + (4 if i % 2 else -4) + (2 if i == 5 else 0)) for i in range(7)]
        k.add({"type": "path", "points": [[round(k.fx(a_), 4), round(k.fy(b_), 4)] for a_, b_ in pts], "width": 4, "color": k.c("accent"), "cap": "round",
               "smooth": True, "wobble": 2.2, "wobbleWave": 26, "seed": 5 + int(k.st.get("seed", 0)), "z": 1,
               "animate": {"draw": [{"f": k.f(t), "v": 0}, {"f": k.f(t) + k.f(0.8 * k.tempo), "v": 1, "ease": "inOutCubic"}],
                           **({"opacity": [{"f": k.f(end) - k.f(0.55), "v": 1}, {"f": k.f(end), "v": 0, "ease": k.ez("exit")}]} if end is not None else {})}}, "scribble")
        return 8.0
    if kind == "dots":
        cx = x0 + ln / 2 if align != "center" else x
        for i in (-1, 0, 1):
            d = 12
            k.add({"type": "ellipse", "rect": [round(k.fx(cx + i * 34 - d / 2), 5), round(k.fy(y - d / 2), 5), round(k.fx(d), 5), round(k.fy(d), 5)],
                   "fill": k.c("accent"), "z": 1, "sfx": {"cue": "none"},
                   "animate": {"opacity": [{"f": 0, "v": 0}, {"f": k.f(t + 0.15 * (i + 1)), "v": 0}, {"f": k.f(t + 0.15 * (i + 1)) + k.f(0.35), "v": 1, "ease": "outCubic"}]
                               + ([{"f": k.f(end) - k.f(0.55), "v": 1}, {"f": k.f(end), "v": 0}] if end is not None else [])}}, "dot")
        return 12.0
    if kind == "bar":
        w_, h_ = 96, 12
        k.add({"type": "rect", "rect": [round(k.fx(x0), 5), round(k.fy(y - h_ / 2), 5), round(k.fx(w_), 5), round(k.fy(h_), 5)], "color": k.c("accent"), "z": 1,
               "sfx": {"cue": "none"}, "animate": {"reveal": [{"f": k.f(t), "v": 0}, {"f": k.f(t) + k.f(0.6 * k.tempo), "v": 1, "ease": k.ez("enter")}],
                                                     **({"opacity": [{"f": k.f(end) - k.f(0.55), "v": 1}, {"f": k.f(end), "v": 0}]} if end is not None else {})}}, "bar")
        return float(h_)
    raise KitError(f"title_ornament must be none, rule, bar, dots, scribble or double (got {kind!r})")


def c_title(k, ct):
    text = need(ct, "text", str)
    sub = ct.get("sub")
    reveal = ct.get("reveal") or k.kit("title_reveal", "mask-up")
    rv = {"mask-up": "rise", "type": "type", "tracking": "tracking", "stagger-words": "words", "hand": "sweep"}
    if reveal not in rv:
        raise KitError(f"reveal must be one of {', '.join(rv)}")
    pos = ct.get("position", "auto")
    hold = k.hold_s(ct, 3.5)
    align_kind = ct.get("align") or k.kit("title_align", "left")
    if align_kind not in ("left", "center", "lower-left"):
        raise KitError("align must be left, center or lower-left")
    center = pos == "center" or (pos == "auto" and align_kind == "center")
    lower_left = pos == "auto" and align_kind == "lower-left"
    orn = ct.get("ornament", k.kit("title_ornament", "rule"))
    role = {"hand": "hand", "type": "mono"}.get(reveal, "display")
    S = {"display": 150, "hand": 150, "mono": 122}[role] * (0.95 if k.vertical else 1.0) * float(k.kit("title_scale", 1.0))
    font, case, track = k.font(role), k.tcase(role) if role == "display" else "none", k.track(role) if role == "display" else 0
    upper = case == "upper"
    maxw = 0.84 if center else (0.84 if k.vertical else 0.72)
    for _ in range(14):
        lines = wrap_lines(text, font, S, track, upper, maxw * k.wu)
        want = 2 if len(text) <= 34 else 3
        if len(lines) <= want and max(est_width(s, font, S, track, upper) for s in lines) <= maxw * k.wu:
            break
        S *= 0.92
    lead = 1.02 if upper else 1.08
    th = len(lines) * S * lead
    sub_upper = k.kit("title_sub_case", "none") == "upper"
    sub_size = clamp(S * float(k.kit("title_sub_ratio", 0.38)), 34, 84)
    sub_role, sub_track = ("label", 8) if sub_upper else ("editorial", 0)
    sub_lines = wrap_lines(sub, k.font(sub_role), sub_size, sub_track, sub_upper, maxw * k.wu)[:2] if sub else []
    gap1 = max(36, 0.3 * S)
    sh = len(sub_lines) * sub_size * 1.3 if sub else 0
    bar_above = orn == "bar"
    block = th + ((gap1 + 3 + 34 + sh) if sub else 0) + (48 if bar_above else 0)
    if pos == "lower" or lower_left:
        top = (0.82 if lower_left else 0.8) * k.hu - block
    elif pos == "upper":
        top = 0.14 * k.hu
    else:
        top = 0.5 * k.hu - block / 2
    xl = left_x(k)
    x = k.wu / 2 if center else xl
    al = "center" if center else "left"
    t0, dur = 0.3, 1.15
    t_sub = t0 + 1.6 * k.tempo
    end = (t_sub + 1.1 if sub else t0 + dur * k.tempo) + hold + 0.6
    if bar_above:
        ornament(k, "bar", x, top + 14, al, t0 - 0.1, end)
        top += 48
    glow = {"color": k.c("subject"), "radius": 10, "intensity": 0.4} if (k.kit("glow_text") and not k.opaque) else None
    k.text(role, text, top + th / 2, x=x, size=S, align=al, t=t0, reveal=rv[reveal], dur=dur, exit_t=end, lines=lines,
           leading=lead, maxw=maxw, glow=glow, base="title", tracking=track, case=case if upper else "none")
    if sub:
        ry = top + th + gap1
        olen = 220 if (lower_left and orn == "rule") else None
        if orn != "bar":
            ornament(k, orn, x, ry, al, t_sub - 0.45, end, olen)
        k.text(sub_role, sub, ry + 34 + sh / 2, x=x, size=sub_size, align=al, color=k.sub_ink, t=t_sub, reveal="fade", dur=1.0,
               exit_t=end, lines=sub_lines, leading=1.3, maxw=maxw, base="sub", tracking=sub_track, case="upper" if sub_upper else "none")
    k.camera_move(t0, end, k.mo.get("push", 0.05) * 0.6)
    return end


def c_lower_third(k, ct):
    name = need(ct, "name", str)
    role_txt = ct.get("role")
    side = ct.get("side", "left")
    hold = float(ct.get("hold_s", 4.2))
    right = side == "right"
    kind = ct.get("kind") or k.kit("lower_third", "rule")
    xm = k.wu * (0.08 if k.vertical else 0.07)
    x = k.wu - xm if right else xm
    al = "right" if right else "left"
    y = k.hu * (0.77 if k.vertical else 0.81)
    t0 = 0.25
    end = t0 + 1.0 + hold + 0.55
    if kind == "plate":
        pad = [32, 16]
        S = 60 * (0.92 if k.vertical else 1)
        ground = alpha(k.pal["ground"], 0.94)
        k.text("display", name, y, x=x + (-pad[0] if right else pad[0]), size=S, align=al, color=k.pal["ink"], t=t0, reveal="rise", dur=0.8,
               exit_t=end, maxw=0.62 if not k.vertical else 0.74, shadow={}, box={"color": ground, "padding": pad, "radius": 4, "revealFrom": "right" if right else "left"},
               base="name", leading=1.05)
        if role_txt:
            rs = 32
            k.text("label", role_txt, y + S * 0.6 + 16 + 34, x=x + (-22 if right else 22), size=rs, align=al, color=k.pal["ground"], t=t0 + 0.4, reveal="fade", dur=0.7,
                   exit_t=end, maxw=0.6, shadow={}, box={"color": k.pal["ink"], "padding": [22, 12], "radius": 3, "revealFrom": "right" if right else "left"}, base="role")
    else:
        S = 76 * (0.9 if k.vertical else 1)
        font, upper = k.font("display"), k.tcase("display") == "upper"
        w = clamp(est_width(name, font, S, k.track("display"), upper), 180, 0.7 * k.wu)
        k.text("display", name, y, x=x, size=S, align=al, t=t0, reveal="rise", dur=0.9, exit_t=end, maxw=0.7 if not k.vertical else 0.84, base="name")
        by = y + S * 0.62
        k.rule(x - w if right else x, x if right else x + w, by, t0 + 0.2, width=3, dur=0.9, exit_t=end, base="bar")
        if role_txt:
            k.text("label", role_txt, by + 34, x=x, size=34, align=al, color=k.sub_ink, t=t0 + 0.6, reveal="fade", dur=0.8, exit_t=end, maxw=0.7, base="role")
    return end


def _loc_block(k, ct, place, meta, S, lines, th, xl, end_hold, bottom):
    font, upper, track = k.font("display"), k.tcase("display") == "upper", k.track("display")
    mh = 42 * 1.5 * len(meta)
    block = th + (36 + 3 + 30 + mh if meta else 0)
    top = bottom - block
    t0, t1 = 0.3, 1.9 * (0.7 + 0.3 * k.tempo)
    end = (t1 + 1.0 if meta else t0 + 1.1) + end_hold + 0.6
    k.text("display", place, top + th / 2, x=xl, size=S, align="left", t=t0, reveal="rise", dur=1.1, exit_t=end, lines=lines, leading=1.05,
           maxw=0.84 if k.vertical else 0.62, base="place", tracking=track, case="upper" if upper else "none",
           glow={"color": k.c("subject"), "radius": 14, "intensity": 0.7} if (k.kit("glow_text") and not k.opaque) else None)
    if meta:
        ry = top + th + 36
        k.rule(xl, xl + 72, ry, t1 - 0.45, exit_t=end, base="rule")
        for i, m in enumerate(meta):
            k.text("mono", m, ry + 30 + 26 + i * 54, x=xl, size=44 if i == 0 else 34, align="left", color=k.ink if i == 0 else k.sub_ink,
                   t=t1 + 0.35 * i, reveal="fade", dur=0.8, exit_t=end, maxw=0.8, base="meta", tracking=2, case="none")
    return end, t0


def _loc_inline(k, ct, place, meta, xl, end_hold, bottom):
    """place - rule - date on one row (horizontal); stacked with a long rule in vertical."""
    font, upper, track = k.font("display"), k.tcase("display") == "upper", k.track("display")
    S = 84 * (0.8 if k.vertical else 1)
    total = k.wu * (0.84 - 0.09 if k.vertical else 0.66)
    while est_width(place, font, S, track, upper) > total * (1.0 if k.vertical else 0.55) and S > 44:
        S *= 0.93
    pw = est_width(place, font, S, track, upper)
    t0, t1 = 0.3, 1.5 * (0.7 + 0.3 * k.tempo)
    end = t1 + 1.4 + end_hold + 0.6
    y = bottom - 60
    k.text("display", place, y, x=xl, size=S, align="left", t=t0, reveal="rise", dur=1.0, exit_t=end, maxw=0.9, base="place", tracking=track,
           case="upper" if upper else "none", lines=[place],
           glow={"color": k.c("subject"), "radius": 14, "intensity": 0.7} if (k.kit("glow_text") and not k.opaque) else None)
    if k.vertical:
        ry = y + S * 0.72
        k.rule(xl, xl + total, ry, t1 - 0.5, dur=1.0, exit_t=end, base="rule")
        for i, m in enumerate(meta):
            k.text("mono", m, ry + 40 + i * 50, x=xl, size=40 if i == 0 else 34, align="left", color=k.ink if i == 0 else k.sub_ink, t=t1 + 0.3 * i,
                   reveal="fade", dur=0.8, exit_t=end, maxw=0.8, base="meta", tracking=2, case="none")
    else:
        mw = max([est_width(m, k.font("mono"), 40, 2, False) for m in meta] + [0]) if meta else 0
        xr = xl + total
        x_start = xl + pw + 36
        x_end = xr - (mw + 36 if meta else 0)
        if x_end - x_start > 80:
            k.rule(x_start, x_end, y + S * 0.08, t1 - 0.5, dur=1.0, exit_t=end, base="rule", width=2)
        for i, m in enumerate(meta):
            k.text("mono", m, y - 8 + i * 46, x=xr, size=40 if i == 0 else 34, align="right", color=k.ink if i == 0 else k.sub_ink, t=t1 + 0.3 * i,
                   reveal="fade", dur=0.8, exit_t=end, maxw=0.4, base="meta", tracking=2, case="none")
    return end, t0


def _loc_plate(k, ct, place, meta, xl, end_hold, bottom):
    S = 84 * (0.85 if k.vertical else 1)
    pad = [34, 18]
    t0 = 0.3
    end = t0 + 2.0 + end_hold + 0.6
    y = bottom - (70 if meta else 40)
    k.text("display", place, y, x=xl + pad[0], size=S, align="left", color=k.pal["ink"], t=t0, reveal="rise", dur=0.9, exit_t=end,
           maxw=0.62 if not k.vertical else 0.74, shadow={}, base="place", case="upper" if k.tcase("display") == "upper" else "none",
           box={"color": alpha(k.pal["ground"], 0.94), "padding": pad, "radius": 4, "revealFrom": "left"}, leading=1.05)
    if meta:
        k.text("mono", "  ".join(meta) if not k.vertical else meta[0], y + S * 0.62 + 44, x=xl + 26, size=32, align="left", color=k.pal["ground"], t=t0 + 0.7,
               reveal="fade", dur=0.7, exit_t=end, maxw=0.7, shadow={}, base="meta", tracking=2, case="none",
               box={"color": k.pal["accent"] if contrast(k.pal["ground"], k.pal["accent"]) >= 3.0 else k.pal["ink"], "padding": [22, 12], "radius": 3, "revealFrom": "left"})
    return end, t0


def _loc_stamp(k, ct, place, meta, xl, end_hold, bottom):
    """A typewriter stamp: the place typed in capitals inside a slightly tilted ink rectangle that lands after the typing."""
    S = 84 * (0.8 if k.vertical else 1)
    font = k.font("mono")
    maxw = (0.84 if k.vertical else 0.6) * k.wu
    while est_width(place.upper(), font, S, 4, False) > maxw - 90 and S > 44:
        S *= 0.93
    pw = est_width(place.upper(), font, S, 4, False)
    tilt = -3.0
    t0 = 0.3
    n = len(place)
    t_box = t0 + max(0.9, n / 15.0) * k.tempo
    end = t_box + 1.8 + end_hold + 0.6
    ink = mix(k.pal["accent"], "#ffffff", 0.35) if not k.opaque else k.pal["accent"]
    bw, bh = pw + 76, S * 1.0 + 44
    cx, cy = xl + bw / 2, bottom - bh / 2 - (110 if meta else 0)
    k.add({"type": "rect", "rect": [round(k.fx(cx - bw / 2), 5), round(k.fy(cy - bh / 2), 5), round(k.fx(bw), 5), round(k.fy(bh), 5)], "stroke": ink, "strokeWidth": 6,
           "radius": 6, "rotation": tilt, "z": 1, "sfx": {"cue": "none"},
           "animate": {"scale": [{"f": k.f(t_box), "v": 1.22}, {"f": k.f(t_box) + k.f(0.35), "v": 1.0, "ease": "outBack"}],
                       "opacity": [{"f": 0, "v": 0}, {"f": k.f(t_box), "v": 0}, {"f": k.f(t_box) + 2, "v": 1}, {"f": k.f(end) - k.f(0.55), "v": 1}, {"f": k.f(end), "v": 0}]}}, "stamp")
    k.text("mono", place, cy, x=cx, size=S, align="center", color=ink, t=t0, reveal="type", dur=max(0.9, n / 15.0), exit_t=end, maxw=0.95, base="place", tracking=4,
           case="upper", lines=[place.upper()], extra={"rotation": tilt}, group="stamp")
    for i, m in enumerate(meta):
        k.text("mono", m, cy + bh / 2 + 44 + i * 46, x=xl + 6, size=38 if i == 0 else 32, align="left", color=k.ink if i == 0 else k.sub_ink, t=t_box + 0.5 + 0.3 * i,
               reveal="type", dur=0.9, exit_t=end, maxw=0.8, base="meta", tracking=2, case="none", group="stamp")
    return end, t0


def c_location(k, ct):
    place = need(ct, "place", str)
    dt, coord = ct.get("date"), ct.get("coord")
    hold = k.hold_s(ct, 4.0)
    xl = left_x(k)
    style = ct.get("style") or k.kit("location_style", "block")
    if style not in ("block", "inline-rule", "plate", "stamp"):
        raise KitError("location style must be block, inline-rule, plate or stamp")
    S = 118 * (0.8 if k.vertical else 1)
    font, case, track = k.font("display"), k.tcase("display"), k.track("display")
    upper = case == "upper"
    maxw = 0.84 if k.vertical else 0.62
    lines = wrap_lines(place, font, S, track, upper, maxw * k.wu)
    while (len(lines) > 2 or max(est_width(s, font, S, track, upper) for s in lines) > maxw * k.wu) and S > 60:
        S *= 0.92
        lines = wrap_lines(place, font, S, track, upper, maxw * k.wu)
    th = len(lines) * S * 1.05
    meta = [s for s in (dt and str(dt).upper(), coord and fmt_coord(coord)) if s]
    bottom = 0.8 * k.hu
    if style == "block":
        end, t0 = _loc_block(k, ct, place, meta, S, lines, th, xl, hold, bottom)
    elif style == "inline-rule":
        end, t0 = _loc_inline(k, ct, place, meta, xl, hold, bottom)
    elif style == "plate":
        end, t0 = _loc_plate(k, ct, place, meta, xl, hold, bottom)
    else:
        end, t0 = _loc_stamp(k, ct, place, meta, xl, hold, bottom)
    if ct.get("locator"):
        ll = None
        if isinstance(coord, (list, tuple)):
            ll = (float(coord[0]), float(coord[1]))
        else:
            r = geodata.place(place, ct.get("country"))
            ll = (r["lon"], r["lat"])
            k.meta.setdefault("geodata_places", []).append(r)
        R_u = 150
        zoom = R_u * k.unit / (0.45 * k.H)
        cxu = k.wu - k.wu * (0.075 if not k.vertical else 0.09) - R_u
        cyu = k.hu * (0.1 if not k.vertical else 0.085) + R_u
        k.cam["x"] = [{"f": 0, "v": round(-(cxu - k.wu / 2), 2)}]
        k.cam["y"] = [{"f": 0, "v": round(-(cyu - k.hu / 2), 2)}]
        for L in k.layers:
            L["z"] = 0
        ga = [{"f": k.f(0.4), "v": 0}, {"f": k.f(1.6), "v": 1, "ease": "outCubic"}]
        gx = [{"f": k.f(0.4), "v": ll[0] - 42}, {"f": k.f(3.2), "v": ll[0], "ease": k.ez("enter")}]
        pal = k.pal
        sources = geodata.vector_path("countries", "110m")
        k.add({"type": "geo", "projection": "ortho", "geojson": str(sources), "view": [ll[0], ll[1], round(zoom, 4)], "z": 1,
               "sphere": {"fill": alpha(pal["water"], 0.92), "stroke": alpha(k.ink, 0.55), "width": 2},
               "fill": alpha(mix(pal["land"], pal["ground"], 0.15), 0.95), "stroke": alpha(pal["ground"], 0.7),
               "graticule": {"step": 30, "color": alpha(k.ink, 0.14), "width": 1},
               "markers": [{"at": [ll[0], ll[1]], "f": k.f(2.2)}], "routeColor": pal["accent"],
               "effects": k.shadow(20, 6, 0.4),
               "animate": {"opacity": [{"f": k.f(0.4), "v": 0}, {"f": k.f(1.6), "v": 1, "ease": "outCubic"},
                                       {"f": k.f(end) - k.f(0.55), "v": 1}, {"f": k.f(end), "v": 0}],
                           "cx": gx}}, "locator")
        k.meta["geodata_sources"] = [str(sources)]
    else:
        k.camera_move(t0, end, k.mo.get("push", 0.05) * 0.5)
    return end


def digits_of(n):
    return [int(c) for c in str(int(n))]


def c_date_ticker(k, ct):
    items = sorted(need(ct, "items", list), key=lambda i: i["t"])
    for i in items:
        if "t" not in i or "text" not in i:
            raise KitError("each ticker item needs t (seconds) and text")
    last = items[-1]["t"]
    end = float(ct.get("duration_s", last + 6.0))
    xl, y = left_x(k) * 0.9, (236 if k.vertical else 196)
    S = 70
    pitch = S * 0.58
    has_num = any("day" in i for i in items)
    label_txt = ct.get("label", "DAY")
    tx = xl
    if has_num:
        maxd = max(len(str(int(i["day"]))) for i in items if "day" in i)
        k.text("label", label_txt, y - S * 0.62, x=xl, size=30, align="left", color=k.sub_ink, t=0.2, reveal="fade", dur=0.7, exit_t=end,
               base="tick-label", case="upper")
        base_x = xl + pitch / 2
        tx = xl + pitch * maxd + 26
        prev = None
        for n, it in enumerate(items):
            ds = [int(c) for c in str(int(it["day"]))] if "day" in it else None
            if ds is None:
                continue
            ds = [None] * (maxd - len(ds)) + ds
            t_in = 0.3 if n == 0 else it["t"]
            t_next = items[n + 1]["t"] if n + 1 < len(items) else None
            nxt = None
            if t_next is not None and "day" in items[n + 1]:
                nd = [int(c) for c in str(int(items[n + 1]["day"]))]
                nxt = [None] * (maxd - len(nd)) + nd
            for pidx, d in enumerate(ds):
                if d is None:
                    continue
                changed_in = prev is None or prev[pidx] != d
                changed_out = nxt is not None and nxt[pidx] != d
                if not changed_in and not changed_out:
                    continue
                a = {}
                f_in, f_out = k.f(t_in), (k.f(t_next) if t_next is not None else None)
                pts = []
                if changed_in:
                    pts += [{"f": f_in, "v": round(S * 1.3, 2)}, {"f": f_in + k.f(0.55), "v": 0, "ease": k.ez("enter")}]
                else:
                    pts += [{"f": 0, "v": 0}]
                if changed_out:
                    pts += [{"f": f_out, "v": 0}, {"f": f_out + k.f(0.55), "v": round(-S * 1.3, 2), "ease": k.ez("exit")}]
                a["y"] = pts
                k.text("display", str(d), y, x=base_x + pidx * pitch, size=S, align="center", t=0, reveal="none", exit_t=end, lines=[str(d)],
                       base="digit", extra={"mask": True, "animate": dict(a, **{"fade": [{"f": k.f(end) - k.f(0.55), "v": 1}, {"f": k.f(end), "v": 0}]})},
                       tracking=0, case="none")
            prev = ds
    for n, it in enumerate(items):
        t_in = 0.5 if n == 0 else it["t"] + 0.12
        t_next = items[n + 1]["t"] if n + 1 < len(items) else None
        pts = [{"f": k.f(t_in), "v": 40}, {"f": k.f(t_in) + k.f(0.6), "v": 0, "ease": k.ez("enter")}]
        if t_next is not None:
            pts += [{"f": k.f(t_next), "v": 0}, {"f": k.f(t_next) + k.f(0.5), "v": -40, "ease": k.ez("exit")}]
        op = [{"f": k.f(t_in), "v": 0}, {"f": k.f(t_in) + k.f(0.3), "v": 1}]
        if t_next is not None:
            op += [{"f": k.f(t_next), "v": 1}, {"f": k.f(t_next) + k.f(0.4), "v": 0}]
        k.text("label", it["text"], y + (6 if has_num else 0), x=tx, size=40, align="left", t=0, reveal="none", exit_t=end,
               maxw=0.7 if not k.vertical else 0.62, base="tick-text", lines=[it["text"].upper() if k.tcase("label") == "upper" else it["text"]],
               extra={"mask": True, "animate": {"y": pts, "opacity": op, "fade": [{"f": k.f(end) - k.f(0.55), "v": 1}, {"f": k.f(end), "v": 0}]}})
    k.rule(xl, xl + 56, y + S * 0.72, 0.6, width=3, dur=0.8, exit_t=end, base="tick-rule")
    return end


def c_chapter(k, ct):
    title = need(ct, "title", str)
    sub, num = ct.get("sub"), ct.get("number")
    dur = float(ct.get("duration_s", 6.0))
    xl = left_x(k)
    S = 118 * (0.86 if k.vertical else 1)
    font, upper, track = k.font("display"), k.tcase("display") == "upper", k.track("display")
    maxw = 0.84 if k.vertical else 0.6
    lines = wrap_lines(title, font, S, track, upper, maxw * k.wu)
    while (len(lines) > 3 or max(est_width(s, font, S, track, upper) for s in lines) > maxw * k.wu) and S > 60:
        S *= 0.92
        lines = wrap_lines(title, font, S, track, upper, maxw * k.wu)
    th = len(lines) * S * 1.04
    sub_size = 44 if k.vertical else 50
    sub_lines = wrap_lines(sub, k.font("editorial"), sub_size, 0, False, maxw * k.wu)[:3] if sub else []
    sh = len(sub_lines) * sub_size * 1.32 if sub else 0
    block = th + ((50 + 3 + 36 + sh) if sub else 0)
    cy = 0.56 * k.hu if k.vertical else 0.52 * k.hu
    top = cy - block / 2
    if num is not None:
        ns = str(num).zfill(2) if isinstance(num, int) else str(num)
        big = (640 if not k.vertical else 560)
        k.add({"type": "text", "lines": [ns], "font": k.font("display"), "size": big, "tracking": 0, "color": k.c("ink"),
               "position": [round(k.fx(k.wu * 0.9), 4),
                            round(k.fy(0.5 * k.hu if not k.vertical else 0.27 * k.hu), 4)],
               "align": "right", "z": 1.2, "opacity": 1, "maxWidth": 0.62,
               "animate": {"opacity": [{"f": 0, "v": 0}, {"f": k.f(1.8), "v": 0.085, "ease": "outCubic"}],
                           "x": [{"f": 0, "v": -50}, {"f": k.f(2.4), "v": 0, "ease": k.ez("enter")}]}}, "ghost")
        k.text("label", f"CHAPTER {ns}", top - 52, x=xl, size=34, align="left", color=k.sub_ink,
               t=0.35, reveal="fade", dur=0.8, exit_t=dur, base="eyebrow", case="upper")
    k.text("display", title, top + th / 2, x=xl, size=S, align="left", t=0.6, reveal="rise", dur=1.1, exit_t=dur, lines=lines, leading=1.04,
           maxw=maxw, base="chapter-title", tracking=track, case="upper" if upper else "none")
    if sub:
        ry = top + th + 50
        k.rule(xl, xl + 72, ry, 1.7, exit_t=dur, base="rule")
        k.text("editorial", sub, ry + 36 + sh / 2, x=xl, size=sub_size, align="left", color=k.sub_ink, t=2.2, reveal="fade", dur=1.0,
               exit_t=dur, lines=sub_lines, leading=1.32, maxw=maxw, base="chapter-sub")
    k.creep(0.4, dur, k.mo.get("push", 0.05) * 0.8)
    return dur


def c_counter(k, ct):
    to = float(need(ct, "to"))
    frm = float(ct.get("from", 0))
    unit_txt, label = ct.get("unit"), ct.get("label")
    hold = float(ct.get("hold_s", 3.2))
    decimals = ct.get("decimals")
    if decimals is None:
        decimals = max((len(str(ct["to"]).split(".")[1]) if "." in str(ct["to"]) else 0), (len(str(ct.get("from", 0)).split(".")[1]) if "." in str(ct.get("from", 0)) else 0))
    roll = float(ct.get("roll_s", 2.6))
    t0 = 0.6
    end = t0 + roll + 0.4 + hold + 0.6
    S = 300 * (0.82 if k.vertical else 1)
    fmt = (lambda v: f"{v:,.{decimals}f}")
    S = min(S, 0.8 * k.wu / max(1, len(fmt(to))) / 0.56)
    cy = 0.47 * k.hu
    n0, n1 = k.f(t0), k.f(t0 + roll)
    seq = []
    for f in range(n0, n1 + 1):
        p = (f - n0) / max(1, n1 - n0)
        e = 1 - (1 - p) ** 4 if p < 1 else 1.0
        v = frm + (to - frm) * e
        seq.append(fmt(round(v, decimals) if decimals else round(v)))
    runs = []
    for i, s in enumerate(seq):
        if runs and runs[-1][0] == s:
            runs[-1][2] = n0 + i
        else:
            runs.append([s, n0 + i, n0 + i])
    last = len(runs) - 1
    for idx, (s, a, b) in enumerate(runs):
        keys = []
        if idx == 0:
            keys += [{"f": 0, "v": 0}, {"f": a, "v": 0}, {"f": a + 0.001, "v": 1}]
        else:
            keys += [{"f": a - 0.01, "v": 0}, {"f": a, "v": 1}]
        if idx < last:
            keys += [{"f": b + 0.99, "v": 1}, {"f": b + 1, "v": 0}]
        a_ = {"opacity": keys, "fade": [{"f": k.f(end) - k.f(0.55), "v": 1}, {"f": k.f(end), "v": 0, "ease": k.ez("exit")}]}
        k.text("display", s, cy, x=k.wu / 2, size=S, align="center", t=0, reveal="none", lines=[s], base="count", tracking=-1 if S > 200 else 0,
               case="none", maxw=0.9, glow={"color": k.c("subject"), "radius": 18, "intensity": 0.6} if (k.kit("glow_text") and not k.opaque) else None,
               sfx={"cue": "none"}, extra={"animate": a_})
    ty = cy + S * 0.5 + 40
    if unit_txt:
        k.text("editorial", unit_txt, ty + 20, size=60 if not k.vertical else 52, t=t0 + roll + 0.1, reveal="fade", dur=0.9, exit_t=end, color=k.ink,
               maxw=0.8, base="unit", case="none")
        ty += 88
    if label:
        k.text("label", label, ty + 26, size=34, t=t0 + roll + 0.6, reveal="fade", dur=0.9, exit_t=end, color=k.sub_ink, maxw=0.8, base="label", case="upper")
    k.rule(k.wu / 2 - 40, k.wu / 2 + 40, cy - S * 0.5 - 48, t0, exit_t=end, base="rule")
    k.creep(t0, end, k.mo.get("push", 0.05) * 0.5)
    return end


# ====================================================================== annotate
class Pen:
    """Hand-drawn strokes from the style's annotation settings."""

    def __init__(self, k):
        self.k = k
        an = k.st["annotation"]
        self.clean = an.get("style") == "clean"
        self.marker = an.get("style") == "marker"           # a fat felt marker: wide, slightly translucent, little wobble
        self.wobble = float(an.get("wobble", 1.2)) * (0.45 if self.marker else 1.0)
        self.boil = int(an.get("boil", 0))
        self.width = float(an.get("width", 5)) * (2.3 if self.marker else 1.25)
        self.color = k.c(an.get("color", "accent"))
        if not k.opaque:                                   # over footage a dark pen would vanish: lift it
            if lum(self.color) < 0.2:
                self.color = k.c("highlighter")
            self.color = mix(self.color, "#ffffff", 0.5)
        if self.marker:
            self.color = alpha(self.color, 0.88) if len(self.color) == 7 else self.color
        self.n = 0

    def stroke(self, pts_u, t, dur, arrow=None, smooth=None, exit_t=None, base="pen", width=None, color=None, dash=None):
        k = self.k
        self.n += 1
        pts = [[round(k.fx(x), 4), round(k.fy(y), 4)] for x, y in pts_u]
        L = {"type": "path", "points": pts, "width": width or self.width, "color": color or self.color, "cap": "round",
             "smooth": (not self.clean) if smooth is None else smooth, "seed": self.n * 7 + int(k.st.get("seed", 0)), "z": 1,
             "effects": k.shadow(5, 2, 0.45) if not k.opaque else {}}
        if not self.clean:
            L["wobble"], L["wobbleWave"] = self.wobble, 30
            if self.boil:
                L["boil"] = self.boil
        if arrow:
            L["arrow"], L["arrowSize"] = arrow, (self.width * 6.5 if self.clean else (self.width * 3.6 if self.marker else self.width * 7.2))
            L["arrowStyle"] = "filled" if (self.clean or self.marker) else "open"
        if dash:
            L["dash"] = dash
        L["animate"] = {"draw": [{"f": k.f(t), "v": 0}, {"f": k.f(t) + k.f(dur), "v": 1, "ease": "inOutCubic" if not self.clean else k.ez("enter")}]}
        if exit_t is not None:
            L["animate"]["opacity"] = [{"f": k.f(exit_t) - k.f(0.55), "v": 1}, {"f": k.f(exit_t), "v": 0, "ease": k.ez("exit")}]
        if not k.opaque and "shadow" not in L["effects"]:
            L.pop("effects", None)
        if not self.clean and k.st["sound"]["palette"] == "paper" and base == "pen-circle":
            L["sfx"] = {"cue": "circle-scribble"}
        return k.add(L, base)

    def circle(self, rect_u, t, dur, exit_t=None):
        k = self.k
        self.n += 1
        x, y, w, h = rect_u
        L = {"type": "ellipse", "rect": [round(k.fx(x), 4), round(k.fy(y), 4), round(k.fx(w), 4), round(k.fy(h), 4)], "stroke": self.color,
             "width": self.width, "overshoot": 0.0 if self.clean else 0.12, "seed": self.n * 11, "cap": "round", "z": 1,
             "animate": {"draw": [{"f": k.f(t), "v": 0}, {"f": k.f(t) + k.f(dur), "v": 1, "ease": "outCubic"}]}}
        if not self.clean:
            L["wobble"], L["wobbleWave"] = self.wobble * 1.2, 34
            if self.boil:
                L["boil"] = self.boil
        if exit_t is not None:
            L["animate"]["opacity"] = [{"f": k.f(exit_t) - k.f(0.55), "v": 1}, {"f": k.f(exit_t), "v": 0, "ease": k.ez("exit")}]
        if not k.opaque:
            L["effects"] = k.shadow(5, 2, 0.45)
        if not self.clean and k.st["sound"]["palette"] == "paper":
            L["sfx"] = {"cue": "circle-scribble"}
        return k.add(L, "pen-circle")


def annot_label(k, pen, it, x, y, align, t, exit_t):
    txt = it.get("text")
    if not txt:
        return
    hand = it.get("hand", k.st["annotation"].get("style") in ("pen", "marker"))
    role = "hand" if hand else "label"
    size = 66 if hand else 38
    if k.vertical:
        size *= 0.9
    k.text(role, txt, y, x=x, size=size, align=align, color=(mix(pen.color[:7], "#ffffff", 0.6) if (hand and not k.opaque) else (pen.color[:7] if hand else k.ink)), t=t,
           reveal="sweep", dur=0.7, exit_t=exit_t, maxw=0.42 if not k.vertical else 0.7, base="note", tracking=0 if hand else None,
           case="none" if hand else None, group=f"note{id(it)}")


def c_annotate(k, ct):
    items = need(ct, "items", list)
    pen = Pen(k)
    gap = max(1.5, float(ct.get("gap_s", k.mo.get("arrival_gap_s", 2.0))))
    t = 0.5
    end = 0.5 + gap * (len(items) - 1) + 1.0 + 0.9 + float(ct.get("hold_s", 2.2)) + 0.6
    for i, it in enumerate(items):
        kind = it.get("kind")
        t = 0.5 + gap * i
        if "rect" in it:
            rx, ry, rw, rh = (float(v) for v in it["rect"])
            cx, cy = rx + rw / 2, ry + rh / 2
            rect_u = (rx * k.wu, ry * k.hu, rw * k.wu, rh * k.hu)
        else:
            cx, cy = frac_pt(it.get("at"))
            rw = rh = None
            rect_u = None
        PX, PY = cx * k.wu, cy * k.hu
        d = 0.9
        if kind == "arrow":
            dx, dy = (-1, 1) if cx > 0.45 else (1, 1)
            L = float(it.get("length", 190))
            if "from" in it:
                fx_, fy_ = frac_pt(it["from"], "from")
                tx_, ty_ = fx_ * k.wu, fy_ * k.hu
            else:
                tx_, ty_ = PX + dx * L * 0.82, PY + dy * L * 0.62
            mx, my = (PX + tx_) / 2 + (-(ty_ - PY) * 0.18), (PY + ty_) / 2 + ((tx_ - PX) * 0.18)
            gx, gy = PX - (PX - tx_) * 0.0, PY
            # keep the tip a little off the target so the head does not cover it
            vx, vy = tx_ - PX, ty_ - PY
            n = math.hypot(vx, vy) or 1
            tipx, tipy = PX + vx / n * 18, PY + vy / n * 18
            pts = [(tx_, ty_), (mx, my), (tipx, tipy)] if not pen.clean else [(tx_, ty_), (tipx, tipy)]
            pen.stroke(pts, t, d, arrow="end", exit_t=end, base="pen-arrow")
            al = "left" if tx_ >= PX else "right"
            annot_label(k, pen, it, tx_ + (14 if tx_ >= PX else -14), ty_ + (36 if ty_ >= PY else -36), al, t + d * 0.7, end)
        elif kind == "circle":
            if rect_u is None:
                r = float(it.get("radius", 86))
                rect_u = (PX - r * 1.25, PY - r, r * 2.5, r * 2)
            else:
                pad = 26
                rect_u = (rect_u[0] - pad, rect_u[1] - pad * 0.7, rect_u[2] + 2 * pad, rect_u[3] + 1.4 * pad)
            pen.circle(rect_u, t, 1.1, exit_t=end)
            annot_label(k, pen, it, rect_u[0] + rect_u[2] / 2, rect_u[1] + rect_u[3] + 44, "center", t + 0.8, end)
        elif kind == "underline":
            if rect_u is None:
                w = float(it.get("length", 360))
                rect_u = (PX - w / 2, PY - 20, w, 40)
            x0, y0, w, h = rect_u
            yy = y0 + h + 8
            pts = [(x0 - 6, yy + 3), (x0 + w * 0.33, yy - 3), (x0 + w * 0.66, yy + 2), (x0 + w + 6, yy - 2)]
            pen.stroke(pts if not pen.clean else [(x0, yy), (x0 + w, yy)], t, 0.8, exit_t=end, base="pen-underline")
            annot_label(k, pen, it, x0 + w / 2, yy + 46, "center", t + 0.6, end)
        elif kind == "bracket":
            if rect_u is None:
                rect_u = (PX - 150, PY - 70, 300, 140)
            x0, y0, w, h = rect_u
            side = it.get("side", "left")
            xb = x0 - 18 if side == "left" else x0 + w + 18
            dxk = 22 if side == "left" else -22
            pts = [(xb + dxk, y0), (xb, y0 + 2), (xb, y0 + h - 2), (xb + dxk, y0 + h)]
            pen.stroke(pts, t, 0.8, smooth=False, exit_t=end, base="pen-bracket")
            annot_label(k, pen, it, xb - 22 if side == "left" else xb + 22, y0 + h / 2, "right" if side == "left" else "left", t + 0.6, end)
        elif kind == "box":
            if rect_u is None:
                rect_u = (PX - 160, PY - 90, 320, 180)
            x0, y0, w, h = rect_u
            pad = 16
            x0, y0, w, h = x0 - pad, y0 - pad, w + 2 * pad, h + 2 * pad
            pts = [(x0, y0), (x0 + w, y0 + 2), (x0 + w - 3, y0 + h), (x0 + 1, y0 + h - 2), (x0 + 2, y0 - 6)]
            pen.stroke(pts, t, 1.2, smooth=False, exit_t=end, base="pen-box")
            annot_label(k, pen, it, x0, y0 - 40, "left", t + 0.9, end)
        else:
            raise KitError(f"annotation kind must be arrow, circle, underline, bracket or box (got {kind!r})")
    return end


# ====================================================================== images (photographs, documents)
def ff(*args, check=True):
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], capture_output=True, text=True)
    if check and r.returncode:
        raise KitError(f"ffmpeg failed: {r.stderr.strip()[-300:]}")
    return r


def image_size(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0",
                        str(path)], capture_output=True, text=True)
    try:
        w, h = (int(v) for v in r.stdout.strip().split(",")[:2])
        return w, h
    except ValueError:
        raise KitError(f"cannot read image {path}")


def asset_image(k, src, max_edge=2560, tag="img"):
    """A copy of the source image in OUT/assets (orientation applied by ffmpeg, long edge capped): the spec never points at
    the original, so the graphic stays editable and the original is never touched."""
    src = Path(src).expanduser()
    if not src.is_file():
        raise KitError(f"image not found: {src}")
    h = hashlib.sha1(src.read_bytes()).hexdigest()[:10]
    out_dir = k.out / "assets"
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / f"{tag}-{src.stem[:24]}-{h}.jpg"
    if not dest.is_file():
        ff("-i", src, "-vf", f"scale='min({max_edge},iw)':'min({max_edge},ih)':force_original_aspect_ratio=decrease", "-frames:v", "1", "-q:v", "2", dest)
    w, hh = image_size(dest)
    k.meta.setdefault("assets", []).append({"role": tag, "source": str(src), "copy": f"assets/{dest.name}", "size": [w, hh]})
    return f"assets/{dest.name}", w, hh


# ---- moving footage in a photo slot: {"video": clip, "in": s, "focus": [...], "audio": bool}
FOOTAGE_MAX_EDGE = 1600      # decoded frames are capped here: a slot is never wider than the frame's short side at 1080


def is_video(item):
    return isinstance(item, dict) and isinstance(item.get("video"), str)


def probe_clip(src):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,avg_frame_rate,r_frame_rate:format=duration",
                        "-of", "json", str(src)], capture_output=True, text=True)
    try:
        info = json.loads(r.stdout)
        dur = float(info["format"]["duration"])
    except (ValueError, KeyError, TypeError):
        raise KitError(f"cannot read video {src}")
    vids = [s_ for s_ in info.get("streams", []) if s_.get("codec_type") == "video"]
    if not vids:
        raise KitError(f"no video stream in {src}")
    num, _, den = (vids[0].get("avg_frame_rate") or vids[0].get("r_frame_rate") or "0/1").partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 0.0
    return {"duration": dur, "fps": round(fps, 3), "audio": any(s_.get("codec_type") == "audio" for s_ in info.get("streams", []))}


def footage_asset(k, item, tag="clip"):
    """A video slot: its poster (the frame at `in`) as the layer image now, the frame sequence once the slot's timing is
    known (attach_footage). The clip itself is only read; its frames are decoded into OUT/assets."""
    src = Path(item["video"]).expanduser()
    if not src.is_file():
        raise KitError(f"video not found: {src}")
    info = probe_clip(src)
    t_in = float(item.get("in", 0) or 0)
    if not 0 <= t_in < info["duration"] - 1.0 / max(info["fps"], 1):
        raise KitError(f"in {t_in} is outside {src.name} (duration {info['duration']:.2f} s)")
    with open(src, "rb") as fh:
        head = fh.read(1 << 20)
    h = hashlib.sha1(head + f"|{src.stat().st_size}|{t_in:.4f}".encode()).hexdigest()[:10]
    k.footage = getattr(k, "footage", {})
    slot = len(k.footage)                                # one record per slot: the same clip and in-point twice still plays twice
    rel = f"assets/{tag}-{src.stem[:24]}-{h}-s{slot}"
    d = k.out / rel
    d.mkdir(parents=True, exist_ok=True)
    poster = d / "poster.jpg"
    edge = FOOTAGE_MAX_EDGE
    scale = f"scale='min({edge},iw)':'min({edge},ih)':force_original_aspect_ratio=decrease"
    ff("-ss", f"{t_in:.4f}", "-i", src, "-an", "-vf", scale, "-frames:v", "1", "-q:v", "2", poster)
    w, hh = image_size(poster)
    rec = {"source": str(src.resolve()), "in": round(t_in, 4), "dir": rel, "poster": f"{rel}/poster.jpg", "size": [w, hh],
           "src_fps": info["fps"], "src_duration": round(info["duration"], 3), "has_audio": info["audio"],
           "audio": bool(item.get("audio", False)), "scale": scale}
    if rec["audio"] and not info["audio"]:
        k.warnings.append(f"{src.name}: audio asked but the clip has no audio stream")
        rec["audio"] = False
    rec["slot"] = slot
    k.footage[rec["poster"]] = rec
    k.meta.setdefault("assets", []).append({"role": tag, "source": rec["source"], "copy": rel, "size": [w, hh], "kind": "video frames"})
    return rec["poster"], w, hh


def slot_asset(k, item, max_edge, tag):
    """A photo slot's picture: a still copied into assets, or a video clip (its poster now, its frames later)."""
    if is_video(item):
        return footage_asset(k, item)
    return asset_image(k, item["image"], max_edge, tag)


def attach_footage(k, cards, end):
    """Every card showing a clip plays it from its own entrance: decode exactly the frames the slot is on screen (the
    graphic's fps, frame 1 at the card's first frame), cover-fitted by the renderer like a still. A clip shorter than
    its slot holds its last frame (warned). A lifted duplicate of a card shares the original's timing."""
    recs = getattr(k, "footage", {})
    for c in cards:
        L = c["layer"]
        rec = recs.get(L.get("image"))
        if not rec:
            continue
        if "start_f" not in rec:                         # planned now; decoded by decode_footage (after the storage claim)
            start = max(0, k.f(c["t"]))
            want = max(1, k.f(end) - start + 1)
            avail = int((rec["src_duration"] - rec["in"]) * k.fps + 1e-6)
            n = max(1, min(want, avail))
            rec.update(start_f=start, want=want, frames=n, out=round(rec["in"] + n / k.fps, 4), held=n < want)
        L["frames"] = f"{rec['dir']}/%05d.jpg"
        L["frameStart"] = rec["start_f"]
        L["frameCount"] = rec["frames"]
        rec.setdefault("layers", []).append(L["id"])
        rec.setdefault("refs", []).append(L)


def footage_estimate(k):
    """Bytes the planned frame sequences will take (the poster's size per frame, plus a margin)."""
    tot = 0
    for rec in getattr(k, "footage", {}).values():
        if "start_f" in rec and not rec.get("decoded"):
            tot += int((k.out / rec["poster"]).stat().st_size * 1.1 + 4096) * rec["frames"]
    return tot


def decode_footage(k):
    """Decode every planned slot's frames into the render's assets; the layers follow what was really decoded."""
    for rec in getattr(k, "footage", {}).values():
        if "start_f" not in rec or rec.get("decoded"):
            continue
        d = k.out / rec["dir"]
        ff("-ss", f"{rec['in']:.4f}", "-i", rec["source"], "-an", "-vf", f"fps={k.fps},{rec['scale']}", "-frames:v", rec["frames"],
           "-q:v", "3", "-start_number", 1, d / "%05d.jpg")
        got = len(list(d.glob("[0-9]" * 5 + ".jpg")))
        if got < 1:
            raise KitError(f"no frames decoded from {rec['source']} at {rec['in']} s")
        want = rec["want"]
        if got < want:
            k.warnings.append(f"{Path(rec['source']).name}: {got / k.fps:.2f} s of footage for a {want / k.fps:.2f} s slot; "
                              f"its last frame holds from {(rec['start_f'] + got) / k.fps:.2f} s")
        rec.update(frames=got, out=round(rec["in"] + got / k.fps, 4), held=got < want, decoded=True,
                   bytes=sum(f.stat().st_size for f in d.iterdir() if f.is_file()))
        for L in rec["refs"]:
            L["frameCount"] = got


def footage_manifest(k, seq_in=0.0):
    """Per-slot provenance (source, in/out, where it plays in the graphic) and the location-audio items."""
    rows, audio = [], []
    for i, rec in enumerate(getattr(k, "footage", {}).values()):
        if "start_f" not in rec:
            continue
        t0 = rec["start_f"] / k.fps
        row = {"slot": i, "layers": rec["layers"], "source": rec["source"], "in": rec["in"], "out": rec["out"], "frames": rec["frames"],
               "graphic_t0": round(t0, 4), "graphic_t1": round(t0 + rec["frames"] / k.fps, 4), "fps": k.fps, "src_fps": rec["src_fps"],
               "frames_dir": rec["dir"], "frames_bytes": rec.get("bytes"), "held_last_frame": rec["held"], "audio": "location item" if rec["audio"] else
               ("muted (clip has audio: set \"audio\": true on the slot for a location item)" if rec["has_audio"] else "none")}
        if rec["src_fps"] and abs(rec["src_fps"] - k.fps) > 0.01:
            row["note"] = f"resampled from {rec['src_fps']} to {k.fps} fps (frames dropped or repeated)"
        rows.append(row)
        if rec["audio"]:
            audio.append({"id": f"location:{Path(rec['source']).stem}@{rec['in']}", "src": rec["source"], "role": "location",
                          "t0": round(seq_in + t0, 4), "t1": round(seq_in + t0 + rec["frames"] / k.fps, 4),
                          "sourceIn": rec["in"], "sourceOut": rec["out"], "gain": 0.0, "fin": 0.25, "fout": 0.5,
                          "note": "the clip's own sound, authentic, muted in the graphic; level it under dialogue"})
    return rows, audio


def card_geometry(k, aspect, box_w, box_h, border, border_bottom):
    """Largest card (image + print border) that fits a box (units); returns outer w, h."""
    inner_w = box_w - 2 * border
    inner_h = box_h - border - border_bottom
    if inner_w / inner_h > aspect:
        iw, ih = inner_h * aspect, inner_h
    else:
        iw, ih = inner_w, inner_w / aspect
    return iw + 2 * border, ih + border + border_bottom


def frame_spec(k, caption=None):
    ph = k.st["photo"]
    kind = ph.get("frame", "print")
    border = float(ph.get("border", 14))
    paper = mix(k.pal["ground"], "#ffffff", 0.7) if k.light_ground else "#e9e6df"
    cap_in_frame = kind in ("print", "torn", "polaroid")
    if kind == "polaroid":
        bb = border * 3.6
    elif kind in ("print", "torn"):
        bb = border * (3.4 if caption else 1.0)
    else:
        bb = border
    if kind == "none":
        border = bb = 0.0
    return {"kind": kind, "border": border, "bottom": bb, "color": paper, "caption_in": cap_in_frame}


def photo_layer(k, asset, rect_u, fr, caption=None, rot=0.0, focus=None, base="photo"):
    ph = k.st["photo"]
    x, y, w, h = rect_u
    L = {"type": "photo", "image": asset, "rect": [round(k.fx(x), 5), round(k.fy(y), 5), round(k.fx(w), 5), round(k.fy(h), 5)],
         "fit": "cover", "border": fr["border"], "borderBottom": fr["bottom"], "borderColor": fr["color"],
         "rotation": rot, "z": 1,
         "shadow": {"blur": round(38 * ph.get("shadow", 0.35) + 10, 1), "offset": [8, 16], "opacity": round(ph.get("shadow", 0.35), 2), "color": "#000000"}}
    if focus:
        L["focus"] = focus
    if caption and fr["caption_in"]:
        if fr["kind"] == "polaroid":
            L.update({"caption": caption, "captionFont": k.font("hand"), "captionSize": 54, "captionColor": k.pal["ink"], "captionAlign": "center"})
        else:
            L.update({"caption": caption, "captionFont": k.font("editorial"), "captionSize": 40, "captionColor": mix(k.pal["ink"], k.pal["ground"], 0.25),
                      "captionAlign": "center"})
    return L


def tape(k, cx, cy, rot, t, end=None, w=150, h=46):
    """A strip of tape that lands on the card's top edge after the card (t is when it lands)."""
    c = alpha(mix(k.pal["highlighter"], k.pal["ground"], 0.45), 0.78)
    op = [{"f": 0, "v": 0}, {"f": k.f(t), "v": 0}, {"f": k.f(t) + k.f(0.25), "v": 1, "ease": "outCubic"}]
    if end is not None:
        op += [{"f": k.f(end) - k.f(0.5), "v": 1}, {"f": k.f(end), "v": 0}]
    return k.add({"type": "rect", "rect": [round(k.fx(cx - w / 2), 5), round(k.fy(cy - h / 2), 5), round(k.fx(w), 5), round(k.fy(h), 5)], "color": c,
                  "rotation": rot, "blend": "multiply", "z": 1, "radius": 2,
                  "animate": {"opacity": op, "scale": [{"f": k.f(t), "v": 1.6}, {"f": k.f(t) + k.f(0.25), "v": 1.0, "ease": "outBack"}],
                              "y": [{"f": k.f(t), "v": -36}, {"f": k.f(t) + k.f(0.25), "v": 0, "ease": "outCubic"}]}}, "tape")


ENTRANCES = ("drop", "slide", "fade-up", "tape", "develop", "none")


def pick_entrance(k, ct, name, idx=None):
    """from: auto rotates through the family's photo_from list by the card's index (content `index`, else a hash of the file name), so
    consecutive cards of one film do not all arrive the same way; a fixed `from` is honoured."""
    frm = ct.get("from", "auto")
    if frm == "auto":
        opts = k.kit("photo_from", ["drop"]) or ["drop"]
        i = idx if idx is not None else (ct["index"] if isinstance(ct.get("index"), int) else zlib.crc32(Path(name).name.encode()))
        frm = opts[i % len(opts)]
    if frm not in ENTRANCES:
        raise KitError(f"from must be auto, {', '.join(ENTRANCES)}")
    return frm


def entrance_anim(k, mode, t0, land, cx, cy, w, h, tilt, e):
    """Animate keys for one card entrance; the tape piece and the developing wash are separate layers (entrance_extras)."""
    f0, f1 = k.f(t0), k.f(t0 + land)
    a = {}
    if mode == "drop":
        a["cardY"] = [{"f": f0, "v": round(-(cy + h / 2 + 40), 1)}, {"f": f1, "v": 0, "ease": e}]
        a["rot"] = [{"f": f0, "v": round(tilt - 12, 2)}, {"f": f1, "v": tilt, "ease": e}]
        a["opacity"] = [{"f": 0, "v": 0}, {"f": f0, "v": 0}, {"f": f0 + 1, "v": 1}]
    elif mode == "slide":      # a skewed slide in from the side: the card leans into the move and straightens as it stops
        a["cardX"] = [{"f": f0, "v": round(-(cx + w / 2 + 40), 1)}, {"f": f1, "v": 0, "ease": e}]
        a["rot"] = [{"f": f0, "v": round(tilt - 7, 2)}, {"f": f1, "v": tilt, "ease": e}]
        a["opacity"] = [{"f": 0, "v": 0}, {"f": f0, "v": 0}, {"f": f0 + 1, "v": 1}]
    elif mode == "fade-up":
        a["cardY"] = [{"f": f0, "v": 70}, {"f": f1, "v": 0, "ease": k.ez("enter")}]
        a["opacity"] = [{"f": f0, "v": 0}, {"f": f0 + max(2, int((f1 - f0) * 0.8)), "v": 1, "ease": "outCubic"}]
    elif mode == "tape":       # the card is simply there; the tape lands on it afterwards
        a["cardScale"] = [{"f": f0, "v": 0.96}, {"f": f1, "v": 1, "ease": k.ez("enter")}]
        a["opacity"] = [{"f": f0, "v": 0}, {"f": f0 + max(2, int((f1 - f0) * 0.6)), "v": 1, "ease": "outCubic"}]
    elif mode == "develop":    # polaroid develop: the card exists at once, its picture comes up out of a warm wash (entrance_extras)
        a["cardScale"] = [{"f": f0, "v": 0.97}, {"f": f1, "v": 1, "ease": k.ez("enter")}]
        a["opacity"] = [{"f": f0, "v": 0}, {"f": f0 + 3, "v": 1}]
    else:
        a["cardScale"] = [{"f": f0, "v": 0.94}, {"f": f1, "v": 1, "ease": k.ez("enter")}]
        a["opacity"] = [{"f": f0, "v": 0}, {"f": f0 + max(2, int((f1 - f0) * 0.7)), "v": 1, "ease": "outCubic"}]
    return a


def entrance_extras(k, mode, t0, land, cx, cy, w, h, tilt, fr, end=None):
    """The tape strip or the developing wash of an entrance. Returns the layers that must leave with the card (tape);
    the wash is gone by itself once the picture has come up."""
    if mode == "tape":
        return [tape(k, cx, cy - h / 2 + 6, tilt * 0.6 - 3 + (6 if (int(cx) % 2) else 0), t0 + land + 0.15 * k.tempo, end)]
    if mode == "develop":
        wash = alpha(mix("#f3dfb4", k.pal["ground"], 0.15), 1.0)
        f0 = k.f(t0)
        d = 1.9 * k.tempo
        k.add({"type": "rect", "rect": [round(k.fx(cx - w / 2), 5), round(k.fy(cy - h / 2), 5), round(k.fx(w), 5), round(k.fy(h), 5)], "color": wash,
               "rotation": tilt, "z": 1, "sfx": {"cue": "none"},
               "animate": {"opacity": [{"f": 0, "v": 0}, {"f": f0, "v": 0}, {"f": f0 + 3, "v": 0.92}, {"f": f0 + k.f(0.4), "v": 0.92},
                                       {"f": f0 + k.f(0.4 + d), "v": 0, "ease": "inOutCubic"}]}}, "wash")
    return []


# ---- photo lifecycle: every card leaves by its own entrance (motion_lifecycle.choose_photo), in choreographed order
def _photo_pref(k):
    if k.photo_exit_pref:
        return k.photo_exit_pref
    return k.exit_pref if k.exit_pref in ("mirror", "pass-through", "soft", "hard") else None


def _photo_legacy(k):
    return k.exit_pref == "legacy" and not k.photo_exit_pref


def photo_room(k, enter, n):
    """Seconds a graphic needs after its hold for n cards to leave."""
    if _photo_legacy(k):
        return 0.6
    try:
        lead = life.choose_photo(enter, k.tone, k.index, _photo_pref(k))
    except life.LifecycleError as e:
        raise KitError(str(e)) from None
    return lead["exit_s"] + life.photo_spread_s(lead, n) + 2.0 / k.fps


def card_geom(k, cx, cy, w, h, rot=0.0, side=-1, **kw):
    return dict(cx=cx, cy=cy, w=w, h=h, wu=k.wu, hu=k.hu, rot=rot, side=side, **kw)


def photo_exits(k, cards, end, exit_map=None):
    """cards: [{layer, enter, t, land, geom, last?, extras?}] of one graphic. Writes every card's exit so the last one is
    gone on the graphic's final frame, tape coming off first and a fade-to-paper wash rising over the picture; records
    the choice in meta lifecycle. Returns the lead lifecycle (None for the legacy fade)."""
    f_gone = k.f(end) - 1                                # gone on the last rendered frame, not one after it
    attach_footage(k, cards, end)
    if _photo_legacy(k):
        for c in cards:
            for L in [c["layer"]] + c.get("extras", []):
                life._append(L.setdefault("animate", {}), "opacity",
                             [{"f": f_gone - k.f(0.5), "v": 1}, {"f": f_gone, "v": 0, "ease": k.ez("exit")}])
        k.meta["photo_exit"] = ["fade"]
        return None
    pref = _photo_pref(k)
    try:
        lead = life.choose_photo(cards[0]["enter"], k.tone, k.index, pref)
        for c in cards:
            ex = pref if pref in life.PHOTO_EXITS else life.photo_exit_for(c["enter"], lead["relation"])
            ex = (exit_map or {}).get(ex, ex)
            if ex.startswith("swing-") and not c["geom"].get("pivot"):    # a swing needs the fan's pivot
                alt = life.photo_exit_for(c["enter"], life.PHOTO_EXITS[ex][1])
                c["fallback"] = f"{ex} needs a fan pivot: {c['enter']} card leaves by {alt}"
                ex = alt
            c["life"] = dict(lead, enter=c["enter"], exit=ex)
            c["arrived_f"] = k.f(c["t"] + c["land"])
        done = life.choreograph_photos(cards, f_gone, k.fps)
    except life.LifecycleError as e:
        raise KitError(str(e)) from None
    rec = []
    fallbacks = sorted({c["fallback"] for c in cards if c.get("fallback")})
    for rank, (c, f0, f1) in enumerate(done):
        ex = c["life"]["exit"]
        for x in c.get("extras", []):
            a = x.setdefault("animate", {})
            if ex == "cut":
                life._append(a, "opacity", [{"f": f1 - 1, "v": 1}, {"f": f1, "v": 0}])
            else:
                off = f0 + max(2, (f1 - f0) // 3)          # the tape comes off before the card moves much
                life._append(a, "opacity", [{"f": f0, "v": 1}, {"f": off, "v": 0, "ease": "inCubic"}])
                life._append(a, "y", [{"f": f0, "v": 0}, {"f": off, "v": -24, "ease": "inCubic"}])
        if ex == "fade-to-paper":
            g, L = c["geom"], c["layer"]
            top = f0 + int((f1 - f0) * 0.55)
            wash = {"id": k.lid("wash"), "type": "rect", "rect": list(L["rect"]), "rotation": g["rot"], "z": 1, "sfx": {"cue": "none"},
                    "color": alpha(mix("#f6ead0", k.pal["ground"], 0.25), 1.0),
                    "animate": {"opacity": [{"f": 0, "v": 0}, {"f": f0, "v": 0}, {"f": top, "v": 0.92, "ease": "outCubic"},
                                            {"f": f1, "v": 0, "ease": "inCubic"}]}}
            k.layers.insert(k.layers.index(L) + 1, wash)
        rec.append({"id": c["layer"]["id"], "enter": c["enter"], "hold": "still", "exit": ex, "order": rank,
                    "last": bool(c.get("last"))})
    k.meta.setdefault("lifecycle", []).append({"kind": "photo", "exit_t": round(f_gone / k.fps, 3), "tone": k.tone,
                                               "relation": lead["relation"], "layers": rec, **({"fallbacks": fallbacks} if fallbacks else {})})
    k.warnings += [f"photo exit: {x}" for x in fallbacks]
    k.meta["photo_exit"] = sorted({r["exit"] for r in rec})
    return lead


def record_treatment(k, component, layout, entrances, border):
    """What a viewer sees of this photo graphic, for motion_lifecycle.py variety --photos (also in the manifest)."""
    paper = k.st.get("texture", {}).get("paper", 0) > 0
    bg = "transparent" if not k.opaque else ("flat" if k.flat_ground or not paper else "paper")
    k.meta["treatment"] = {"component": component, "layout": layout, "entrance": "+".join(sorted(set(entrances))),
                           "exit": "+".join(k.meta.get("photo_exit") or ["fade"]), "border": border, "background": bg}


def fit_focus(aspect, w, h, focus, push=0.0):
    """A cover crop that keeps the subject: returns (w, h, renderer focus point, push) for an image of this aspect in a
    w x h window. focus [fx, fy] is a point (as photo_card); [x, y, w, h] a box (fractions of the image), which is kept
    whole: a window that would cut it is narrowed or shortened, and the push is capped so it never crops it later."""
    if not focus:
        return w, h, None, push
    f = [float(v) for v in focus]
    if len(f) == 2:
        return w, h, [clamp(f[0], 0, 1), clamp(f[1], 0, 1)], push
    if len(f) != 4:
        raise KitError("focus must be [fx, fy] or [x, y, w, h] fractions of the image")
    bx, by = clamp(f[0], 0, 0.99), clamp(f[1], 0, 0.99)
    bw, bh = clamp(f[2], 0.01, 1 - bx), clamp(f[3], 0.01, 1 - by)
    big = max(bw, bh)
    s = max(1.0, min(1.0 + max(0.0, push), 1.0 / (big * 1.005)))
    m = max(s, min(s * 1.005, 1.0 / big))               # a hair of slack so rounding never shaves the box's edge
    lo, hi = aspect * bw * m, aspect / (bh * m)          # window aspects whose crop still holds the box at full push
    if w / h > hi:
        w = h * hi
    elif w / h < lo:
        h = w / lo
    cell = w / h
    vw, vh = min(1.0, cell / aspect) / m, min(1.0, aspect / cell) / m

    def anchor(c, v):
        return 0.5 if v >= 1 else clamp((c - v / 2) / (1 - v), 0, 1)
    return w, h, [round(anchor(bx + bw / 2, vw), 4), round(anchor(by + bh / 2, vh), 4)], round(s - 1, 4)


def card_focus(aspect, w, h, fr, focus, push=0.0):
    """The renderer focus point (and the push it allows) for a whole-image card of outer size w x h: a focus box is
    converted, never passed raw (the renderer reads two values as an anchor)."""
    _, _, pt, push = fit_focus(aspect, w - 2 * fr["border"], h - fr["border"] - fr["bottom"], focus, push)
    return pt, push


def c_photo_card(k, ct):
    if is_video(ct):
        asset, iw, ih = footage_asset(k, ct)
    else:
        asset, iw, ih = asset_image(k, need(ct, "image", str), tag="photo")
    cap = ct.get("caption")
    frm = pick_entrance(k, ct, str(ct.get("video") or ct["image"]))
    hold = k.hold_s(ct, 5.5)
    fr = frame_spec(k, cap)
    ph = k.st["photo"]
    tilt = float(ph.get("tilt", 0)) * (1 if (zlib.crc32(asset.encode()) % 2) else -1)
    if frm in ("fade-up", "develop"):
        tilt *= 0.5
    box_w = k.wu * (0.80 if k.vertical else 0.50)
    box_h = k.hu * (0.62 if k.vertical else 0.80)
    w, h = card_geometry(k, iw / ih, box_w, box_h, fr["border"], fr["bottom"])
    cx, cy = k.wu / 2, k.hu * (0.47 if k.vertical else 0.5)
    t0, land = 0.0, 0.75 * k.tempo                     # already arriving on frame 0
    room = photo_room(k, frm, 1)
    end = t0 + land + hold + room
    if cap and not fr["caption_in"]:                   # a caption under the card needs time to arrive and leave first
        end = max(end, t0 + land + 0.5 + 0.9 + 1.2 + 0.6 * room)
    push = clamp(float(ct.get("push", max(k.mo.get("push", 0.06), 0.06))), 0.05, 0.10)
    fpt, push = card_focus(iw / ih, w, h, fr, ct.get("focus"), push)    # a large focus box caps the push
    L = photo_layer(k, asset, (cx - w / 2, cy - h / 2, w, h), fr, cap, tilt, fpt)
    e = k.ez("settle")
    a = entrance_anim(k, frm, t0, land, cx, cy, w, h, tilt, e)
    a["scale"] = [{"f": k.f(t0 + land), "v": 1.0}, {"f": k.f(end), "v": round(1 + push, 3), "ease": "inOutCubic"}]
    L["animate"] = a
    L = k.add(L, "photo")
    extras = entrance_extras(k, frm, t0, land, cx, cy, w, h, tilt, fr)
    photo_exits(k, [{"layer": L, "enter": frm, "t": t0, "land": land, "geom": card_geom(k, cx, cy, w, h, tilt, -1), "extras": extras}], end)
    if cap and not fr["caption_in"]:
        k.text("label", cap, cy + h / 2 + 50, size=34, color=k.sub_ink, t=t0 + land + 0.5, reveal="fade", dur=0.9,
               exit_t=min(end, max(t0 + land + 3.0, end - 0.6 * room)), maxw=0.8, base="caption", case="upper")
    k.meta["entrance"] = frm
    record_treatment(k, "photo_card", "single", [frm], fr["kind"])
    return end


def layout_cards(k, n, layout, aspects, fr, seed):
    """[(cx, cy, w, h, rot)] in units for n cards."""
    rng = random.Random(seed)
    out = []
    ph_tilt = float(k.st["photo"].get("tilt", 3))
    if layout == "stack":
        bw, bh = k.wu * (0.60 if k.vertical else 0.34), k.hu * (0.56 if k.vertical else 0.74)
        for i in range(n):
            w, h = card_geometry(k, aspects[i], bw, bh, fr["border"], fr["border"] if fr["kind"] != "polaroid" else fr["bottom"])
            out.append((k.wu / 2 + rng.uniform(-0.05, 0.05) * k.wu, k.hu * 0.5 + rng.uniform(-0.04, 0.04) * k.hu, w, h, rng.uniform(-1, 1) * (ph_tilt + 3)))
    elif layout in ("grid", "row"):
        if layout == "row":
            cols, rows = (1, n) if k.vertical else (n, 1)
        else:
            cols = max(1, round(math.sqrt(n * (k.wu / k.hu) * 0.9)))
            cols = min(cols, n)
            rows = math.ceil(n / cols)
            if k.vertical and n >= 4:
                cols = 2 if n <= 6 else 3
                rows = math.ceil(n / cols)
        area_w, area_h = k.wu * (0.84 if k.vertical else 0.86), k.hu * (0.80 if k.vertical else 0.80)
        gx, gy = area_w / cols, area_h / rows
        for i in range(n):
            r, c = divmod(i, cols)
            nin = cols if r < rows - 1 else n - (rows - 1) * cols
            xoff = (cols - nin) * gx / 2 if r == rows - 1 else 0
            w, h = card_geometry(k, aspects[i], gx * 0.9, gy * 0.9, fr["border"] * 0.7, fr["border"] * 0.7 if fr["kind"] != "polaroid" else fr["bottom"] * 0.7)
            cxx = k.wu / 2 - area_w / 2 + xoff + gx * (c + 0.5)
            cyy = k.hu / 2 - area_h / 2 + gy * (r + 0.5)
            out.append((cxx, cyy, w, h, rng.uniform(-1, 1) * ph_tilt * 0.6))
    elif layout in ("scatter", "pile"):    # a pile: cards overlap around the centre, each 28-36 % (vertical 55-65 %) of the width
        base_w = k.wu * (0.60 if k.vertical else 0.32)
        for i in range(n):
            ang = math.radians(i * 137.5 + rng.uniform(-15, 15))
            r = (0.12 if k.vertical else 0.16) * (0.55 + 0.45 * min(1.0, i / max(1, n - 1)))
            sw = base_w * rng.uniform(0.92, 1.08)
            w, h = card_geometry(k, aspects[i], sw, k.hu * (0.5 if k.vertical else 0.7), fr["border"] * 0.8, fr["border"] * 0.8 if fr["kind"] != "polaroid" else fr["bottom"] * 0.8)
            out.append((k.wu / 2 + math.cos(ang) * r * k.wu * (0.55 if k.vertical else 1.0), k.hu * 0.5 + math.sin(ang) * r * k.hu * (1.0 if k.vertical else 0.85),
                        w, h, rng.uniform(-8, 8)))
    elif layout == "strip":                # a contact strip: one tight row (a column when vertical), no tilt, advancing from the right
        cols, rows = (1, n) if k.vertical else (n, 1)
        if k.vertical and n > 4:
            cols, rows = 2, math.ceil(n / 2)
        area_w, area_h = k.wu * (0.84 if k.vertical else 0.88), k.hu * (0.74 if k.vertical else 0.46)
        gx, gy = area_w / cols, area_h / rows
        for i in range(n):
            r, c = divmod(i, cols)
            w, h = card_geometry(k, aspects[i], gx * 0.94, gy * 0.9, fr["border"] * 0.6, fr["border"] * 0.6 if fr["kind"] != "polaroid" else fr["bottom"] * 0.5)
            out.append((k.wu / 2 - area_w / 2 + gx * (c + 0.5), k.hu / 2 - area_h / 2 + gy * (r + 0.5), w, h, 0.0))
    elif layout == "fan":                  # cards fanned about a pivot below the frame; each rotates in from the corner on that pivot
        pv, R = (k.wu * 0.5, k.hu * 0.98), k.hu * 0.42
        bw, bh = k.wu * (0.46 if k.vertical else 0.28), k.hu * (0.36 if k.vertical else 0.52)
        if not k.vertical:
            pv, R = (k.wu * 0.5, k.hu * 1.06), k.hu * 0.62
        step = min(13.0 if not k.vertical else 15.0, 62.0 / max(1, n - 1)) if n > 1 else 0.0
        for i in range(n):
            ang = (i - (n - 1) / 2) * step
            w, h = card_geometry(k, aspects[i], bw, bh, fr["border"], fr["border"] if fr["kind"] != "polaroid" else fr["bottom"])
            out.append((pv[0] + R * math.sin(math.radians(ang)), pv[1] - R * math.cos(math.radians(ang)), w, h, ang))
        k.meta["fan"] = {"pivot": [round(pv[0], 1), round(pv[1], 1)], "radius": round(R, 1)}
    else:
        raise KitError("layout must be stack, pile, grid, row, strip, fan or scatter")
    return out


def stack_items(ct):
    """images: paths, or {image, focus?: [fx, fy] | [x, y, w, h], caption?} records, or {video, in?, focus?, caption?, audio?}."""
    items = []
    for it in need(ct, "images", list):
        if isinstance(it, str):
            items.append({"image": it})
        elif isinstance(it, dict) and (isinstance(it.get("image"), str) or is_video(it)):
            items.append(it)
        else:
            raise KitError("images entries must be paths, {image, focus?, caption?} or {video, in?, focus?, caption?, audio?}")
    return items


COMPOSITIONS = {"editorial": (2, 3), "scrapbook": (2, 5), "split": (2, 2), "polaroid-row": (2, 5), "comic": (2, 6)}

# ---- comic page: panels in tiers, read left to right then down, with gutters, captions, balloons and sound words
COMIC_TIERS = {False: {2: [[1, 1]], 3: [[1.4, 1, 1]], 4: [[1.35, 1], [1, 1.35]], 5: [[1, 1.35], [1, 1, 1]],
                       6: [[1.3, 1, 1], [1, 1, 1.3]]},
               True: {2: [[1], [1]], 3: [[1], [1, 1]], 4: [[1], [1, 1], [1]], 5: [[1], [1, 1], [1, 1]], 6: [[1, 1], [1, 1], [1, 1]]}}
COMIC_GUTTER = (12, 48)            # gutter range, units (1080-short-side px); the default is 26
COMIC_BORDER = 5                   # panel rule, units
COMIC_PAD = 16                     # inset of captions, balloons and sound words from the panel rule


def comic_cells(k, n, gutter):
    """Panel rectangles (x, y, w, h units) in reading order: tiers of panels inside the title-safe frame, separated by
    the gutter. A tier's panels share its height; weights vary panel widths so a page is not a plain grid."""
    tiers = COMIC_TIERS[k.vertical][n]
    mx, my = k.wu * (0.07 if k.vertical else 0.06), k.hu * (0.07 if k.vertical else 0.08)
    aw, ah = k.wu - 2 * mx, k.hu - 2 * my
    th = (ah - gutter * (len(tiers) - 1)) / len(tiers)
    cells, y = [], my
    for row in tiers:
        avail, x = aw - gutter * (len(row) - 1), mx
        for wgt in row:
            w = avail * wgt / sum(row)
            cells.append((x, y, w, th))
            x += w + gutter
        y += th + gutter
    return cells


def _fit_text(k, role, text, size, max_w, max_lines, min_size=MIN_TEXT, upper=True):
    """(lines, size, width, height) of text wrapped into max_w units, shrinking to min_size before giving up (None)."""
    font = k.font(role)
    while size >= min_size:
        lines = wrap_lines(text, font, size, 0, upper, max_w, max_lines)
        widths = [m["width"] for m in text_metrics([{"text": ln, "font": font, "size": size, "tracking": 0,
                                                       "case": "upper" if upper else "none"} for ln in lines])]
        if lines and len(lines) <= max_lines and max(widths) <= max_w and " ".join(lines).split() == str(text).split():
            return lines, size, max(widths), len(lines) * size * 1.12
        size -= 2
    return None


def comic_balloon(k, i, panel, spec, top, t, ink, paper):
    """A speech balloon in a panel: an ellipse round its lettering and a tail pointing at the speaker (`at`, panel
    fractions). It sits in the panel's upper part on the side away from the speaker, never over the speaker's point,
    and wholly inside the panel. Returns (layers, record)."""
    if isinstance(spec, str):
        spec = {"text": spec}
    if not isinstance(spec, dict) or not str(spec.get("text", "")).strip():
        raise KitError(f"panel {i}: balloon needs text")
    px, py, pw, ph = panel
    at = spec.get("at", [0.3, 0.75])
    if not (isinstance(at, list) and len(at) == 2 and all(isinstance(v, (int, float)) and 0 <= v <= 1 for v in at)):
        raise KitError(f"panel {i}: balloon at must be [x, y] fractions of the panel")
    sx, sy = px + at[0] * pw, py + at[1] * ph
    inner = pw - 2 * (COMIC_BORDER + COMIC_PAD)
    fit = _fit_text(k, "label", str(spec["text"]), 36, min(inner / 1.45 - 30, max(220.0, pw * 0.62)), 4)
    if fit is None:
        raise KitError(f"panel {i}: the balloon's words do not fit the panel; shorten them or give the panel more room")
    lines, size, tw, th = fit
    rx, ry = tw * 0.62 + 26, th * 0.72 + 18
    x_lo, x_hi = px + COMIC_BORDER + COMIC_PAD + rx, px + pw - COMIC_BORDER - COMIC_PAD - rx
    cy = top + ry
    if x_lo > x_hi or cy + ry > py + ph - COMIC_BORDER - COMIC_PAD:
        raise KitError(f"panel {i}: the balloon does not fit inside the panel")
    cx = x_hi if at[0] < 0.5 else x_lo                  # the side away from the speaker
    cx = clamp(cx, x_lo, x_hi)
    if ((sx - cx) / rx) ** 2 + ((sy - cy) / ry) ** 2 <= 1.0:
        raise KitError(f"panel {i}: the balloon would cover its speaker; move at or shorten the words")
    dx, dy = sx - cx, sy - cy
    d = math.hypot(dx, dy) or 1.0
    ux, uy = dx / d, dy / d
    edge = 1.0 / math.sqrt((ux / rx) ** 2 + (uy / ry) ** 2)     # centre to the ellipse boundary along the tail
    out = min(70.0, max(24.0, (d - edge) * 0.6))                # the tail stops short of the speaker
    base = (cx + ux * (edge - 26), cy + uy * (edge - 26))
    tip = (cx + ux * (edge + out), cy + uy * (edge + out))
    tip_in = (cx + ux * (edge + out - 7), cy + uy * (edge + out - 7))
    P = lambda q: [round(k.fx(q[0]), 5), round(k.fy(q[1]), 5)]
    f0 = k.f(t)
    pop = {"opacity": [{"f": 0, "v": 0}, {"f": f0, "v": 0}, {"f": f0 + 2, "v": 1}],
           "scale": [{"f": f0, "v": 0.6}, {"f": f0 + k.f(0.28), "v": 1, "ease": "outBack"}]}
    lay = []
    ln_out = math.hypot(tip[0] - base[0], tip[1] - base[1])
    ln_in = math.hypot(tip_in[0] - base[0], tip_in[1] - base[1])
    lay.append(k.add({"type": "path", "points": [P(base), P(tip)], "width": 1, "color": ink, "arrow": "end", "arrowSize": round(ln_out, 1),
                      "z": 1, "sfx": {"cue": "none"}, "animate": {"opacity": [dict(x) for x in pop["opacity"]]}}, "tail"))
    lay.append(k.add({"type": "ellipse", "rect": [round(k.fx(cx - rx), 5), round(k.fy(cy - ry), 5), round(k.fx(2 * rx), 5), round(k.fy(2 * ry), 5)],
                      "fill": paper, "stroke": ink, "width": 4, "z": 1, "sfx": {"cue": "none"},
                      "animate": {k2: [dict(x) for x in v] for k2, v in pop.items()}}, "balloon"))
    lay.append(k.add({"type": "path", "points": [P(base), P(tip_in)], "width": 1, "color": paper, "arrow": "end", "arrowSize": round(ln_in, 1),
                      "z": 1, "sfx": {"cue": "none"}, "animate": {"opacity": [dict(x) for x in pop["opacity"]]}}, "tail"))
    words = k.text("label", str(spec["text"]), cy, x=cx, size=size, lines=lines, color=ink, t=t + 0.12, reveal="fade", dur=0.4,
                   shadow={}, case="upper", base="balloon-text", tracking=0)
    words["arrivedAt"] = life._arrived_frame(words)
    lay.append(words)
    rec = {"panel": i, "rect": [round(cx - rx, 1), round(cy - ry, 1), round(2 * rx, 1), round(2 * ry, 1)], "speaker": [round(sx, 1), round(sy, 1)],
           "tail_tip": [round(tip[0], 1), round(tip[1], 1)], "size": size, "lines": lines}
    return lay, rec


def comic(k, ct, items, assets, gap, land, hold, e, cards):
    """A comic page from 2-6 pictures: panels in tiers revealed one per beat in reading order; each panel may carry a
    narration caption (top left), a speech balloon pointing at its speaker and a sound word. Returns (end, border)."""
    n = len(items)
    gutter = ct.get("gutter", 26)
    if not isinstance(gutter, (int, float)) or not COMIC_GUTTER[0] <= gutter <= COMIC_GUTTER[1]:
        raise KitError(f"gutter must be {COMIC_GUTTER[0]}-{COMIC_GUTTER[1]} (units at a 1080 short side)")
    if ct.get("ground") is None:
        k.flat_ground = True
    ink = k.pal["ink"] if k.light_ground else "#141414"
    paper = "#fbf8f1" if k.light_ground else mix(k.pal["ground"], "#ffffff", 0.85)
    fr = {"kind": "panel", "border": float(COMIC_BORDER), "bottom": float(COMIC_BORDER), "color": ink, "caption_in": False}
    cells = comic_cells(k, n, float(gutter))
    beat = gap * 0.7
    t_last = beat * (n - 1)
    extra_s = 0.9 if any(it.get("balloon") or it.get("caption") or it.get("sfx") for it in items) else 0.0
    end = t_last + land + extra_s + hold + photo_room(k, "scale", n)
    page = {"gutter": gutter, "panels": [], "balloons": [], "captions": [], "sfx": []}
    for i, ((asset, aw, ah), it, cell) in enumerate(zip(assets, items, cells)):
        L, cx, cy, w, h, _ = _cell_photo(k, it, asset, aw, ah, cell, fr, shadow=False)
        t = beat * i
        L["animate"] = {"cardScale": [{"f": k.f(t), "v": 0.94}, {"f": k.f(t + land * 0.6), "v": 1, "ease": k.ez("enter")}],
                        "opacity": [{"f": 0, "v": 0}, {"f": k.f(t), "v": 0}, {"f": k.f(t) + 2, "v": 1}]}
        L = k.add(L, "panel")
        panel = (cx - w / 2, cy - h / 2, w, h)
        page["panels"].append([round(v, 1) for v in panel])
        extras = []
        top = panel[1] + COMIC_BORDER + COMIC_PAD
        tx = t + land * 0.6 + 0.15
        if it.get("caption"):
            inner = w - 2 * (COMIC_BORDER + COMIC_PAD)
            fit = _fit_text(k, "label", str(it["caption"]), 32, inner * 0.8 - 32, 3)
            if fit is None:
                raise KitError(f"panel {i}: the caption does not fit the panel; shorten it")
            lines, size, tw, th = fit
            bx = panel[0] + COMIC_BORDER + COMIC_PAD
            capL = k.text("label", str(it["caption"]), top + 10 + th / 2, x=bx + 16, size=size, lines=lines, align="left", color=ink,
                          t=tx, reveal="fade", dur=0.4, shadow={}, case="upper", base="caption", tracking=0,
                          box={"color": mix(k.pal.get("highlighter", "#f2d36b"), "#ffffff", 0.35), "padding": [16, 10], "radius": 0, "revealFrom": "left"})
            capL["arrivedAt"] = life._arrived_frame(capL)      # fixed now: the exit's lift must not read as arrival
            extras.append(capL)
            page["captions"].append({"panel": i, "rect": [round(bx, 1), round(top, 1), round(tw + 32, 1), round(th + 20, 1)], "size": size})
            top += th + 20 + 12
        if it.get("balloon"):
            lay, rec = comic_balloon(k, i, panel, it["balloon"], top, tx + 0.2, ink, paper)
            extras += lay
            page["balloons"].append(rec)
        if it.get("sfx"):
            word = str(it["sfx"]).strip()
            room_w = w - 2 * (COMIC_BORDER + COMIC_PAD) - 20
            fit = _fit_text(k, "display", word, min(150, int(h * 0.28)), room_w * 0.85, 1, 40)
            if fit is None:
                raise KitError(f"panel {i}: the sound word does not fit the panel")
            lines, size, tw, th = fit
            wx = panel[0] + w - COMIC_BORDER - COMIC_PAD - tw / 2 - 10
            wy = panel[1] + h - COMIC_BORDER - COMIC_PAD - th / 2 - 6
            f0 = k.f(tx + 0.35)
            sL = k.text("display", word, wy, x=wx, size=size, lines=lines, color=k.pal.get("subject", k.pal["accent"]), t=tx + 0.35,
                        reveal="none", shadow={"shadow": {"blur": 0, "offset": [5, 5], "opacity": 1.0, "color": ink}}, case="upper",
                        base="sfx", extra={"rotation": -7})
            sL.setdefault("animate", {})["scale"] = [{"f": f0, "v": 1.6}, {"f": f0 + k.f(0.22), "v": 1, "ease": "outBack"}]
            sL["arrivedAt"] = f0 + k.f(0.22)
            extras.append(sL)
            page["sfx"].append({"panel": i, "word": word, "center": [round(wx, 1), round(wy, 1)], "size": size})
        cards.append({"layer": L, "enter": "scale", "t": t, "land": land, "geom": card_geom(k, cx, cy, w, h, 0.0, -1), "extras": extras})
    page["reading_order"] = list(range(n))
    page["beat_s"] = round(beat, 3)
    k.meta["comic"] = page
    return end, "panel"


def c_photo_stack(k, ct):
    items = stack_items(ct)
    if len(items) > 12:
        raise KitError("photo_stack takes at most 12 images")
    layout = ct.get("layout") or k.kit("stack_layout", "stack")
    order = ct.get("order") or list(range(len(items)))
    if sorted(order) != list(range(len(items))):
        raise KitError("order must be a permutation of the image indices")
    if layout in COMPOSITIONS:
        lo, hi = COMPOSITIONS[layout]
        if not lo <= len(items) <= hi:
            raise KitError(f"layout {layout} takes {lo}-{hi} images" if lo != hi else f"layout {layout} takes {lo} images")
        return compose(k, ct, layout, [items[i] for i in order])
    assets = [slot_asset(k, items[i], 1800, "stack") for i in order]
    fr = frame_spec(k)
    n = len(assets)
    geo = layout_cards(k, n, layout, [a[1] / a[2] for a in assets], fr, int(k.st.get("seed", 0)) + n)
    gap = max(1.5, float(ct.get("gap_s", k.mo.get("arrival_gap_s", 2.0))))
    gap = min(gap, 3.0)
    t_first = 0.0                                       # the first card is already arriving on frame 0
    land = 0.75 * k.tempo
    t_last = t_first + gap * (n - 1)
    focus = ct.get("focus")
    first_enter = {"grid": "scale", "row": "scale", "strip": "slide", "fan": "swing"}.get(layout)
    if first_enter is None:
        first_enter = pick_entrance(k, ct, "", 0) if ct.get("from") in (None, "auto") else pick_entrance(k, ct, "")
    end = t_last + land + (3.6 if focus is None else 1.2 + 1.0 + 3.4) * k.hold_mult + photo_room(k, first_enter, n + (focus is not None))
    e = k.ez("settle")
    if layout == "strip":                                # the film strip the frames sit on
        x0, x1 = min(g[0] - g[2] / 2 for g in geo), max(g[0] + g[2] / 2 for g in geo)
        y0, y1 = min(g[1] - g[3] / 2 for g in geo), max(g[1] + g[3] / 2 for g in geo)
        pad = 34
        strip = k.add({"type": "rect", "rect": [round(k.fx(x0 - pad), 5), round(k.fy(y0 - pad), 5), round(k.fx(x1 - x0 + 2 * pad), 5), round(k.fy(y1 - y0 + 2 * pad), 5)],
                       "color": mix(k.pal["ground"], "#000000", 0.55 if not k.light_ground else 0.82), "radius": 6, "z": 1, "sfx": {"cue": "none"},
                       "animate": {"reveal": [{"f": 0, "v": 0}, {"f": k.f(0.7), "v": 1, "ease": k.ez("enter")}]}}, "strip")
    cards, entrances = [], []
    pivot = k.meta.get("fan", {}).get("pivot")
    for i, (asset, aw, ah) in enumerate(assets):
        cx, cy, w, h, rot = geo[i]
        t = t_first + gap * i
        f0, f1 = k.f(t), k.f(t + land)
        mode, side, extra_geo = "none", -1, {}
        if layout in ("grid", "row"):
            mode = "scale"
            a = {"cardScale": [{"f": f0, "v": 0.9}, {"f": f1, "v": 1, "ease": k.ez("enter")}],
                 "opacity": [{"f": 0, "v": 0}, {"f": f0, "v": 0}, {"f": k.f(t + land * 0.6), "v": 1, "ease": "outCubic"}]}
        elif layout == "strip":
            mode, side = "slide", 1
            a = {"cardX": [{"f": f0, "v": round(k.wu * 0.5 + w, 1)}, {"f": f1, "v": 0, "ease": k.ez("enter")}],
                 "opacity": [{"f": 0, "v": 0}, {"f": f0, "v": 0}, {"f": f0 + 2, "v": 1}]}
        elif layout == "fan":
            mode = "swing"
            R = k.meta["fan"]["radius"]
            extra_geo = {"pivot": pivot, "radius": R}
            th0 = -42.0                                  # every card swings in from the left on the shared pivot
            x0_, y0_ = pivot[0] + R * math.sin(math.radians(th0)), pivot[1] - R * math.cos(math.radians(th0))
            a = {"cardX": [{"f": f0, "v": round(x0_ - cx, 1)}, {"f": f1, "v": 0, "ease": e}],
                 "cardY": [{"f": f0, "v": round(y0_ - cy, 1)}, {"f": f1, "v": 0, "ease": e}],
                 "rot": [{"f": f0, "v": th0}, {"f": f1, "v": round(rot, 2), "ease": e}],
                 "opacity": [{"f": 0, "v": 0}, {"f": f0, "v": 0}, {"f": f0 + 2, "v": 1}]}
        else:                                            # pile: the family's entrance list, rotated card by card
            mode = pick_entrance(k, ct, "", i) if ct.get("from") in (None, "auto") else pick_entrance(k, ct, "")
            a = entrance_anim(k, mode, t, land, cx, cy, w, h, rot, e)
            if mode in ("drop", "slide"):
                a["rot"] = [{"f": f0, "v": round(rot - (9 if mode == "drop" else 5), 2)}, {"f": f1, "v": round(rot, 2), "ease": e}]
            if mode == "slide" and i % 2:
                side = 1
                a["cardX"] = [{"f": f0, "v": round(k.wu * 0.5 + w / 2 + 20, 1)}, {"f": f1, "v": 0, "ease": e}]
        L = photo_layer(k, asset, (cx - w / 2, cy - h / 2, w, h), fr, None, rot, card_focus(aw / ah, w, h, fr, items[order[i]].get("focus"))[0])
        L["animate"] = a
        L = k.add(L, "card")
        extras = entrance_extras(k, mode, t, land, cx, cy, w, h, rot, fr) if mode in ("tape", "develop") else []
        cards.append({"layer": L, "enter": mode, "t": t, "land": land, "geom": card_geom(k, cx, cy, w, h, rot, side, **extra_geo),
                      "extras": extras})
        entrances.append(mode)
    dim = None
    if focus is not None:
        if not isinstance(focus, int) or not 0 <= focus < n:
            raise KitError("focus must be an image index")
        fi = order.index(focus)
        t_f = t_last + land + 1.2
        dim = k.add({"type": "rect", "rect": [0, 0, 1, 1], "color": alpha(k.pal["ground"], 0.7), "z": 0,
                     "animate": {"opacity": [{"f": 0, "v": 0}, {"f": k.f(t_f), "v": 0}, {"f": k.f(t_f) + k.f(0.9), "v": 1, "ease": "outCubic"}]}}, "dim")
        asset, aw, ah = assets[fi]
        cx, cy, w, h, rot = geo[fi]
        box_w, box_h = k.wu * (0.88 if k.vertical else 0.60), k.hu * (0.66 if k.vertical else 0.84)
        W2, H2 = card_geometry(k, aw / ah, box_w, box_h, fr["border"], fr["border"] if fr["kind"] != "polaroid" else fr["bottom"])
        L = photo_layer(k, asset, (cx - w / 2, cy - h / 2, w, h), fr, None, rot, card_focus(aw / ah, w, h, fr, items[focus].get("focus"))[0])
        sc = round(W2 / w, 3)
        L["animate"] = {"opacity": [{"f": 0, "v": 0}, {"f": k.f(t_f), "v": 0}, {"f": k.f(t_f) + 1, "v": 1}],
                        "cardScale": [{"f": k.f(t_f), "v": 1}, {"f": k.f(t_f) + k.f(1.0), "v": sc, "ease": k.ez("enter")}],
                        "cardX": [{"f": k.f(t_f), "v": 0}, {"f": k.f(t_f) + k.f(1.0), "v": round(k.wu / 2 - cx, 1), "ease": k.ez("enter")}],
                        "cardY": [{"f": k.f(t_f), "v": 0}, {"f": k.f(t_f) + k.f(1.0), "v": round(k.hu * 0.5 - cy, 1), "ease": k.ez("enter")}],
                        "rot": [{"f": k.f(t_f), "v": round(rot, 2)}, {"f": k.f(t_f) + k.f(1.0), "v": 0, "ease": k.ez("enter")}]}
        L = k.add(L, "focus")
        k.meta["focus_note"] = "the focused card is drawn twice (in place, then lifted over a dimmed ground)"
        # it leaves last, from where it was lifted to (centred, upright, scaled): "recede" or a plain fade reads right there
        cards.append({"layer": L, "enter": "scale", "t": t_f, "land": 1.0, "last": True,
                      "geom": card_geom(k, k.wu / 2, k.hu / 2, W2, H2, 0.0, -1)})
    photo_exits(k, cards, end)
    if dim is not None:                                  # the dim lifts as the last card starts to leave
        x0 = cards[-1]["layer"]["exitFrom"]
        life._append(dim["animate"], "opacity", [{"f": max(k.f(t_f) + k.f(0.9), x0 - k.f(0.4)), "v": 1}, {"f": x0 + 2, "v": 0, "ease": "outCubic"}])
    if layout == "strip":                                # the strip retracts once its frames have gone
        gone = max(life._gone_frame(c["layer"]) or 0 for c in cards)
        life._append(strip["animate"], "reveal", [{"f": max(k.f(0.7), gone - k.f(0.5)), "v": 1}, {"f": gone, "v": 0, "ease": "inCubic"}])
    k.creep(t_first, end, 0.025)
    record_treatment(k, "photo_stack", layout, entrances, fr["kind"])
    return end


# ---- compositions: designed layouts with fixed crops, each crop holding its subject (fit_focus)
def _cell_photo(k, item, asset, aw, ah, cell, fr, rot=0.0, push=0.0, shadow=True, align=(0.5, 0.5)):
    """A photo layer filling a cell (x, y, w, h units) with a cover crop that keeps the item's focus whole; the window
    shrinks inside the cell (aligned by `align`) only when the focus needs it. Returns (layer, cx, cy, w, h, push)."""
    x, y, cw, ch = cell
    b, bb = fr["border"], fr["bottom"]
    iw, ih, fpt, push = fit_focus(aw / ah, cw - 2 * b, ch - b - bb, item.get("focus"), push)
    w, h = iw + 2 * b, ih + b + bb
    x += (cw - w) * align[0]
    y += (ch - h) * align[1]
    L = photo_layer(k, asset, (x, y, w, h), fr, None, rot, fpt)
    if not shadow:
        L.pop("shadow", None)
    return L, x + w / 2, y + h / 2, w, h, push


def _rects_overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def keep_subjects_clear(k, boxes, focus_of):
    """boxes: [[cx, cy, w, h]] in stacking order (later on top), moved in place so no later box covers an earlier card's
    focus box (focus_of(i) -> [x0, y0, x1, y1] units or None). Returns the subjects still covered (none in practice)."""
    m = 0.02 * k.wu
    for _ in range(4):
        moved = False
        for i in range(len(boxes)):
            fb = focus_of(i)
            if not fb:
                continue
            for j in range(i + 1, len(boxes)):
                cx, cy, w, h = boxes[j]
                pad = 0.07 * max(w, h)                  # rotated corners reach past the unrotated rectangle
                r = (cx - w / 2 - pad, cy - h / 2 - pad, cx + w / 2 + pad, cy + h / 2 + pad)
                if not _rects_overlap(r, fb):
                    continue
                moves = [(fb[2] - r[0], 0), (fb[0] - r[2], 0), (0, fb[3] - r[1]), (0, fb[1] - r[3])]
                moves.sort(key=lambda d: abs(d[0]) + abs(d[1]))
                for dx, dy in moves:
                    nx, ny = cx + dx, cy + dy
                    if w / 2 + m <= nx <= k.wu - w / 2 - m and h / 2 + m <= ny <= k.hu - h / 2 - m:
                        boxes[j] = [nx, ny, w, h]
                        moved = True
                        break
        if not moved:
            break
    return [(i, j) for i in range(len(boxes)) for j in range(i + 1, len(boxes)) if focus_of(i) and _rects_overlap(
        (boxes[j][0] - boxes[j][2] / 2, boxes[j][1] - boxes[j][3] / 2, boxes[j][0] + boxes[j][2] / 2, boxes[j][1] + boxes[j][3] / 2), focus_of(i))]


def compose(k, ct, layout, items):
    assets = [slot_asset(k, it, 1800, "stack") for it in items]
    n = len(items)
    gap = clamp(float(ct.get("gap_s", k.mo.get("arrival_gap_s", 2.0))), 1.5, 3.0)
    land = 0.75 * k.tempo
    hold = 3.6 * k.hold_mult
    e = k.ez("settle")
    cards, layers_meta = [], {}
    if layout == "editorial":
        # an asymmetric hero and up to two supporting crops, no borders, no shadows, flat ground and negative space
        if ct.get("ground") is None:
            k.flat_ground = True
        fr = {"kind": "none", "border": 0.0, "bottom": 0.0, "color": k.pal["ground"], "caption_in": False}
        hero_aspect = assets[0][1] / assets[0][2]
        if k.vertical:
            cells, cap_at = [(0.08, 0.07, 0.84, 0.42), (0.08, 0.54, 0.40, 0.24), (0.54, 0.60, 0.38, 0.26)], (0.08, 0.83)
        elif hero_aspect >= 1.15:
            cells, cap_at = [(0.06, 0.12, 0.50, 0.62), (0.62, 0.12, 0.22, 0.36), (0.70, 0.54, 0.22, 0.30)], (0.06, 0.83)
        else:
            cells, cap_at = [(0.08, 0.08, 0.34, 0.72), (0.50, 0.14, 0.24, 0.34), (0.60, 0.55, 0.28, 0.31)], (0.08, 0.875)
        t_last = gap * (n - 1) * 0.6                     # supports follow the hero closely: one composition, not a queue
        end = t_last + land + hold + photo_room(k, "fade-up", n)
        for i, ((asset, aw, ah), it) in enumerate(zip(assets, items)):
            cell = (k.X(cells[i][0]), k.Y(cells[i][1]), k.X(cells[i][2]), k.Y(cells[i][3]))
            L, cx, cy, w, h, push = _cell_photo(k, it, asset, aw, ah, cell, fr, push=0.04 if i == 0 else 0.0, shadow=False,
                                                align=(0.0, 0.5) if i == 0 else (0.5, 0.0))
            t = gap * i * 0.6
            mode = "fade-up" if i == 0 else "scale"
            a = entrance_anim(k, mode, t, land, cx, cy, w, h, 0.0, e)
            if mode == "scale":
                a = {"cardScale": [{"f": k.f(t), "v": 0.92}, {"f": k.f(t + land), "v": 1, "ease": k.ez("enter")}],
                     "opacity": [{"f": 0, "v": 0}, {"f": k.f(t), "v": 0}, {"f": k.f(t + land * 0.7), "v": 1, "ease": "outCubic"}]}
            if push:
                a["scale"] = [{"f": k.f(t + land), "v": 1.0}, {"f": k.f(end), "v": round(1 + push, 3), "ease": "inOutCubic"}]
            L["animate"] = a
            L = k.add(L, "hero" if i == 0 else "support")
            cards.append({"layer": L, "enter": mode, "t": t, "land": land, "geom": card_geom(k, cx, cy, w, h, 0.0, -1)})
        if ct.get("caption"):
            k.text("label", ct["caption"], k.Y(cap_at[1]), x=k.X(cap_at[0]), size=34, align="left", color=k.sub_ink,
                   t=t_last + land + 0.3, reveal="fade", dur=0.9, exit_t=end - 0.5, maxw=0.42, base="caption", case="upper")
        border = "none"
    elif layout == "split":
        # then and now: two photographs side by side (stacked when vertical), each crop holding its subject
        fr = {"kind": "none", "border": 0.0, "bottom": 0.0, "color": k.pal["ground"], "caption_in": False}
        if k.vertical:
            cells, labs = [(0.08, 0.06, 0.84, 0.36), (0.08, 0.50, 0.84, 0.36)], [0.455, 0.895]
        else:
            cells, labs = [(0.06, 0.12, 0.425, 0.66), (0.515, 0.12, 0.425, 0.66)], [0.86, 0.86]
        labels = ct.get("labels") or [it.get("caption") for it in items]
        end = gap + land + hold + photo_room(k, "slide", 2)
        for i, ((asset, aw, ah), it) in enumerate(zip(assets, items)):
            cell = (k.X(cells[i][0]), k.Y(cells[i][1]), k.X(cells[i][2]), k.Y(cells[i][3]))
            L, cx, cy, w, h, _ = _cell_photo(k, it, asset, aw, ah, cell, fr, shadow=False)
            t, side = gap * i, -1 if i == 0 else 1
            a = entrance_anim(k, "slide", t, land, cx, cy, w, h, 0.0, e)
            a["rot"] = [{"f": k.f(t), "v": -3.0 * side}, {"f": k.f(t + land), "v": 0.0, "ease": e}]
            if side > 0:
                a["cardX"] = [{"f": k.f(t), "v": round(k.wu - cx + w / 2 + 40, 1)}, {"f": k.f(t + land), "v": 0, "ease": e}]
            L["animate"] = a
            L = k.add(L, "then" if i == 0 else "now")
            cards.append({"layer": L, "enter": "slide", "t": t, "land": land, "geom": card_geom(k, cx, cy, w, h, 0.0, side)})
            if i < len(labels) and labels[i]:
                k.text("label", str(labels[i]), k.Y(labs[i]), x=cx, size=36, color=k.sub_ink, t=t + land + 0.2, reveal="fade",
                       dur=0.8, exit_t=end - 0.5, maxw=0.4 if not k.vertical else 0.8, base="label", case="upper")
        layers_meta["exit_map"] = {"slide-through": "lift-away"}   # carrying on would drive one photograph across the other
        border = "none"
    elif layout == "scrapbook":
        # prints taped down at slight angles, overlapping, with a handwritten note; no card covers another's subject
        fr = frame_spec(k)
        if fr["kind"] == "none":
            fr = dict(fr, kind="print", border=14.0, bottom=14.0, color="#efeae0", caption_in=True)
        else:
            fr = dict(fr, bottom=fr["border"] if fr["kind"] != "polaroid" else fr["bottom"])
        if k.vertical:
            slots = {2: [(0.40, 0.30), (0.60, 0.58)], 3: [(0.36, 0.24), (0.64, 0.44), (0.40, 0.66)],
                     4: [(0.33, 0.22), (0.67, 0.30), (0.35, 0.50), (0.65, 0.62)],
                     5: [(0.32, 0.20), (0.68, 0.27), (0.34, 0.46), (0.66, 0.55), (0.36, 0.72)]}[n]
            bw, bh, note_at = 0.50, 0.27, (0.62, 0.86)
        else:
            slots = {2: [(0.33, 0.46), (0.58, 0.42)], 3: [(0.24, 0.42), (0.47, 0.36), (0.66, 0.50)],
                     4: [(0.22, 0.36), (0.44, 0.30), (0.64, 0.38), (0.36, 0.68)],
                     5: [(0.20, 0.34), (0.42, 0.30), (0.64, 0.34), (0.30, 0.68), (0.53, 0.68)]}[n]
            bw, bh, note_at = 0.25, 0.40, (0.79, 0.76)
        boxes, rots = [], []
        for i, (asset, aw, ah) in enumerate(assets):
            w, h = card_geometry(k, aw / ah, k.X(bw), k.Y(bh), fr["border"], fr["bottom"])
            boxes.append([k.X(slots[i][0]), k.Y(slots[i][1]), w, h])
            rots.append(round((3.0 + (i * 2.3) % 4.0) * (1 if i % 2 else -1), 2))
        note = ct.get("note")
        note_size = 46
        if note:
            font = k.font("hand")
            note_lines = wrap_lines(str(note), font, note_size, 0, False, k.X(0.26 if not k.vertical else 0.56), 3)
            nw = max(est_width(ln, font, note_size) for ln in note_lines) + 56
            nh = len(note_lines) * note_size * 1.15 + 40
            boxes.append([k.X(note_at[0]), k.Y(note_at[1]), nw, nh])

        def focus_units(i):
            if i >= n or not items[i].get("focus") or len(items[i]["focus"]) != 4:
                return None
            cx, cy, w, h = boxes[i]
            x0, y0 = cx - w / 2 + fr["border"], cy - h / 2 + fr["border"]
            iw, ih = w - 2 * fr["border"], h - fr["border"] - fr["bottom"]
            fx, fy, fw, fh = (float(v) for v in items[i]["focus"])
            return (x0 + fx * iw, y0 + fy * ih, x0 + (fx + fw) * iw, y0 + (fy + fh) * ih)
        covered = keep_subjects_clear(k, boxes, focus_units)
        if covered:
            k.warnings.append(f"scrapbook: subjects still covered by a later card or the note: {covered}")
        t_last = gap * (n - 1)
        end = t_last + land + hold + (1.4 if note else 0) + photo_room(k, "tape", n)
        for i, ((asset, aw, ah), it) in enumerate(zip(assets, items)):
            cx, cy, w, h = boxes[i]
            t = gap * i
            L = photo_layer(k, asset, (cx - w / 2, cy - h / 2, w, h), fr, None, rots[i], card_focus(aw / ah, w, h, fr, it.get("focus"))[0])
            L["animate"] = entrance_anim(k, "tape", t, land, cx, cy, w, h, rots[i], e)
            L = k.add(L, "print")
            extras = entrance_extras(k, "tape", t, land, cx, cy, w, h, rots[i], fr)
            cards.append({"layer": L, "enter": "tape", "t": t, "land": land, "geom": card_geom(k, cx, cy, w, h, rots[i], -1), "extras": extras})
        if note:
            cx, cy, nw, nh = boxes[-1]
            ink = k.pal["ink"] if k.light_ground else "#2b2620"
            paper = mix(k.pal["ground"], "#ffffff", 0.7) if k.light_ground else "#efe7d6"
            k.text("hand", str(note), cy, x=cx, size=note_size, lines=note_lines, color=ink, t=t_last + land + 0.6, reveal="sweep",
                   dur=1.1, exit_t=end - 0.5, shadow={}, case="none", base="note",
                   box={"color": paper, "padding": [28, 20], "radius": 2, "revealFrom": "left"}, extra={"rotation": -2.5})
        border = fr["kind"] + "+tape"
    elif layout == "polaroid-row":                      # polaroids in a row, each with its own typed caption card
        b_frac, bb_frac = 0.06, 0.24
        paper = mix(k.pal["ground"], "#ffffff", 0.75) if k.light_ground else "#ecebe6"
        caps = [it.get("caption") for it in items]
        cap_room = 96 if any(caps) else 0
        cols = n if not k.vertical else (1 if n <= 2 else 2)
        rows = math.ceil(n / cols)
        area_w, area_h, top = k.wu * 0.88, k.hu * 0.80, k.hu * (0.11 if rows == 1 else 0.08)
        cell_w, cell_h = area_w / cols, area_h / rows
        w0 = min(cell_w * 0.86, (cell_h * 0.92 - cap_room) / (1 - 2 * b_frac + b_frac + bb_frac))
        t_last = gap * (n - 1) * 0.75
        end = t_last + land + hold + 0.6 + photo_room(k, "develop", n)
        for i, ((asset, aw, ah), it) in enumerate(zip(assets, items)):
            r, c = divmod(i, cols)
            nin = cols if r < rows - 1 else n - (rows - 1) * cols
            ccx = k.wu / 2 - area_w / 2 + (cols - nin) * cell_w / 2 + cell_w * (c + 0.5)
            ccy = top + cell_h * (r + 0.5) - cap_room / 2 + (k.hu * 0.018) * (1 if i % 2 else -1)
            b, bb = w0 * b_frac, w0 * bb_frac
            fr = {"kind": "polaroid", "border": round(b, 1), "bottom": round(bb, 1), "color": paper, "caption_in": False}
            side = w0 - 2 * b
            iw, ih, fpt, _ = fit_focus(aw / ah, side, side, it.get("focus"))
            w, h = iw + 2 * b, ih + b + bb
            rot = round((2.5 + 1.5 * (i % 2)) * (1 if i % 2 else -1), 2)
            L = photo_layer(k, asset, (ccx - w / 2, ccy - h / 2, w, h), fr, None, rot, fpt)
            t = gap * i * 0.75
            L["animate"] = entrance_anim(k, "develop", t, land, ccx, ccy, w, h, rot, e)
            L = k.add(L, "polaroid")
            entrance_extras(k, "develop", t, land, ccx, ccy, w, h, rot, fr)
            cards.append({"layer": L, "enter": "develop", "t": t, "land": land, "geom": card_geom(k, ccx, ccy, w, h, rot, -1)})
            if caps[i]:
                k.text("mono", str(caps[i]), ccy + h / 2 + 52, x=ccx, size=30, color=k.pal["ink"] if k.light_ground else "#2b2620",
                       t=t + land + 0.9, reveal="type", exit_t=end - 0.5, maxw=min(0.9, cell_w * 0.92 / k.wu), shadow={}, base="caption",
                       box={"color": mix(paper, "#000000", 0.04), "padding": [20, 12], "radius": 2, "revealFrom": "left"},
                       extra={"rotation": round(-rot * 0.4, 2)})
        border = "polaroid"
    elif layout == "comic":
        end, border = comic(k, ct, items, assets, gap, land, hold, e, cards)
    photo_exits(k, cards, end, layers_meta.get("exit_map"))
    if layout in ("scrapbook", "polaroid-row"):
        k.creep(0.0, end, 0.02)
    k.meta["composition"] = {"layout": layout, "images": n}
    record_treatment(k, "photo_stack", layout, [c["enter"] for c in cards], border)
    return end


# ====================================================================== document
def c_document(k, ct):
    asset, iw, ih = asset_image(k, need(ct, "image", str), 3200, "document")
    fr_ = [float(v) for v in need(ct, "focus_rect", list)]
    hls = [[float(v) for v in r] for r in ct.get("highlight_rects", [])]
    circ = [float(v) for v in ct["circle_rect"]] if ct.get("circle_rect") else None
    label = ct.get("label")
    for r in [fr_] + hls + ([circ] if circ else []):
        if len(r) != 4 or not all(0 <= v <= 1 for v in r) or r[0] + r[2] > 1.001 or r[1] + r[3] > 1.001:
            raise KitError("document rects are [x, y, w, h] as fractions of the image (0..1)")
    a = iw / ih
    box_w, box_h = k.wu * (0.80 if k.vertical else 0.86), k.hu * (0.88 if not k.vertical else 0.80)
    dw, dh = (box_h * a, box_h) if box_w / box_h > a else (box_w, box_w / a)
    dx0, dy0 = k.wu / 2 - dw / 2, k.hu * (0.5 if not k.vertical else 0.46) - dh / 2

    def U(r):                                              # image fraction -> frame units
        return (dx0 + r[0] * dw, dy0 + r[1] * dh, r[2] * dw, r[3] * dh)

    def R(u):
        return [round(k.fx(u[0]), 5), round(k.fy(u[1]), 5), round(k.fx(u[2]), 5), round(k.fy(u[3]), 5)]
    fu = U(fr_)
    t_focus, zdur = 1.4, 1.1
    zl = clamp(min((0.66 if not k.vertical else 0.86) * k.wu / fu[2], 0.36 * k.hu / fu[3]), 1.2, 5.0)
    T = (k.wu / 2, k.hu * (0.40 if not k.vertical else 0.38))
    Fx, Fy = fu[0] + fu[2] / 2, fu[1] + fu[3] / 2
    camx, camy = zl * (Fx - k.wu / 2) - (T[0] - k.wu / 2), zl * (Fy - k.hu / 2) - (T[1] - k.hu / 2)
    e = k.ez("enter")
    k.cam["zoom"] = [{"f": 0, "v": 1.0}, {"f": k.f(t_focus), "v": 1.0}, {"f": k.f(t_focus + zdur), "v": round(zl, 4), "ease": e}]
    k.cam["x"] = [{"f": 0, "v": 0}, {"f": k.f(t_focus), "v": 0}, {"f": k.f(t_focus + zdur), "v": round(camx, 2), "ease": e}]
    k.cam["y"] = [{"f": 0, "v": 0}, {"f": k.f(t_focus), "v": 0}, {"f": k.f(t_focus + zdur), "v": round(camy, 2), "ease": e}]
    t_hl = t_focus + zdur + 0.6
    hl_gap = 1.2
    t_circ = t_hl + hl_gap * len(hls) + (0.4 if hls else 0)
    t_lab = t_circ + (1.3 if circ else 0)
    end = (t_lab + 1.0 if label else t_circ + 1.2) + 2.6 + 0.6
    # the sheet on the desk
    k.add({"type": "photo", "image": asset, "rect": R((dx0, dy0, dw, dh)), "fit": "cover", "border": 0, "z": 1,
           "shadow": {"blur": 46, "offset": [10, 20], "opacity": 0.5, "color": "#000000"},
           "animate": {"scale": [{"f": 0, "v": 0.96}, {"f": k.f(1.2), "v": 1, "ease": e}],
                       "opacity": [{"f": 0, "v": 0}, {"f": k.f(0.7), "v": 1, "ease": "outCubic"}],
                       "blur": [{"f": k.f(t_focus), "v": 0}, {"f": k.f(t_focus + zdur), "v": 5, "ease": e}]},
           "sfx": {"cue": "paper-land"} if k.st["sound"]["palette"] == "paper" else {}}, "sheet")
    k.add({"type": "rect", "rect": [-0.5, -0.5, 2, 2], "color": alpha(k.pal["ground"], 0.28), "z": 1,
           "animate": {"opacity": [{"f": k.f(t_focus), "v": 0}, {"f": k.f(t_focus + zdur), "v": 1, "ease": e}]}}, "dim")
    # a sharp copy of the sentence at full resolution; its edge feathers into the blurred page over about 54 px, so there is no
    # card edge: only depth of field. The alpha ramp reaches 1 exactly at the focus rect.
    F = 54.0
    fx_, fy_ = F / dw, F / dh                                   # feather as a fraction of the image
    cr = [max(0.0, fr_[0] - fx_), max(0.0, fr_[1] - fy_), 0, 0]
    cr[2], cr[3] = min(1 - cr[0], fr_[0] + fr_[2] + fx_ - cr[0]), min(1 - cr[1], fr_[1] + fr_[3] + fy_ - cr[1])
    cw, chh = max(8, int(cr[2] * iw)), max(8, int(cr[3] * ih))

    def ramp(coord, size, dist_img):                            # smooth 0 -> 1 over dist_img pixels from an edge, or 1 when there is none
        if dist_img < 1:
            return "1"
        t = f"clip({coord}/{dist_img:.2f}\\,0\\,1)"
        return f"(1-cos(PI*{t}))/2"
    dl, dr = (fr_[0] - cr[0]) * iw, (cr[0] + cr[2] - fr_[0] - fr_[2]) * iw
    dt, db = (fr_[1] - cr[1]) * ih, (cr[1] + cr[3] - fr_[1] - fr_[3]) * ih
    aexpr = "255*" + "*".join([ramp("X", cw, dl), ramp(f"({cw}-1-X)", cw, dr), ramp("Y", chh, dt), ramp(f"({chh}-1-Y)", chh, db)])
    crop_name = f"focus-{hashlib.sha1((asset + str(cr)).encode()).hexdigest()[:8]}.png"
    src = k.out / asset
    ff("-i", src, "-vf", f"crop={cw}:{chh}:{int(cr[0] * iw)}:{int(cr[1] * ih)},format=rgba,geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='{aexpr}'",
       "-frames:v", "1", k.out / "assets" / crop_name)
    k.add({"type": "image", "image": f"assets/{crop_name}", "rect": R(U(cr)), "z": 1,
           "animate": {"opacity": [{"f": k.f(t_focus + 0.1), "v": 0}, {"f": k.f(t_focus + zdur * 0.8), "v": 1, "ease": "outCubic"}]}}, "sentence")
    skew = float(k.kit("highlight_skew", 0))
    for i, h in enumerate(hls):
        t = t_hl + hl_gap * i
        hu_ = U(h)
        hl_ = {"type": "rect", "rect": R((hu_[0] - 4, hu_[1], hu_[2] + 8, hu_[3])), "color": alpha(k.c("highlighter"), 0.8), "blend": "multiply",
               "radius": 2, "z": 1, "animate": {"reveal": [{"f": k.f(t), "v": 0}, {"f": k.f(t + 0.75), "v": 1, "ease": "inOutCubic"}]},
               "sfx": {"cue": "tick"} if k.st["sound"]["palette"] == "paper" else {}}
        if skew:
            hl_["skew"] = skew
        k.add(hl_, "highlighter")
    pen = Pen(k)
    if circ:
        cu = U(circ)
        pad_ = 18
        pen.circle((cu[0] - pad_ * 1.4, cu[1] - pad_, cu[2] + pad_ * 2.8, cu[3] + pad_ * 2), t_circ, 1.1)
    if label:
        ly = k.hu * (0.86 if not k.vertical else 0.84)
        k.text("mono", label, ly, size=40 if not k.vertical else 34, color=k.pal["ink"], t=t_lab, reveal="type", dur=1.2, z=0, maxw=0.8,
               shadow={}, box={"color": alpha(k.pal["ground"], 0.94), "padding": [28, 14], "radius": 4}, base="note", case="none", tracking=1)
    # everything fades with the card's end
    for L in k.layers:
        an = L.setdefault("animate", {})
        key = "fade" if L["type"] == "text" else "opacity"
        if key in an and L["type"] != "text":
            an[key] = an[key] + [{"f": k.f(end) - k.f(0.5), "v": 1}, {"f": k.f(end), "v": 0}]
        elif key == "fade":
            an[key] = [{"f": k.f(end) - k.f(0.5), "v": 1}, {"f": k.f(end), "v": 0}]
        else:
            an[key] = [{"f": 0, "v": 1}, {"f": k.f(end) - k.f(0.5), "v": 1}, {"f": k.f(end), "v": 0}]
    k.creep(t_focus + zdur, end, 0.03, mute=True)
    k.meta["camera_move"] = "zoom to the sentence"
    k.meta["preview_t"] = [0.9, t_focus + 0.9, t_hl + 1.0, t_circ + 1.0, (t_lab + 1.3) if label else t_circ + 1.5, end - 1.0]
    k.meta["extra_cues"] = [{"t": round(t_focus, 3), "cue": "air-soft", "gain": -3, "duration": zdur}] if k.st["sound"]["palette"] == "paper" else []
    return end


# ====================================================================== maps
class Proj:
    """The renderer's equirectangular camera: frame fractions of a lon/lat for a view [cx, cy, zoom]."""

    def __init__(self, view, W, H):
        self.cx, self.cy, self.zoom, self.W, self.H = view[0], view[1], view[2], W, H
        self.ppd = H * self.zoom / 100.0
        self.k = math.cos(math.radians(self.cy))

    def inv(self, x, y):
        lat = self.cy - (y - 0.5) * self.H / self.ppd
        lon = self.cx + (x - 0.5) * self.W / (self.k * self.ppd)
        return ((lon + 180) % 360) - 180, lat

    def pt(self, lon, lat):
        dl = lon - self.cx
        while dl > 180:
            dl -= 360
        while dl < -180:
            dl += 360
        return 0.5 + dl * self.k * self.ppd / self.W, 0.5 - (lat - self.cy) * self.ppd / self.H


def lon_extent(lons):
    """(centre, span) of the smallest arc containing every longitude (handles the antimeridian)."""
    ls = sorted(((l + 180) % 360) - 180 for l in lons)
    if len(ls) == 1:
        return ls[0], 0.0
    gaps = [(ls[(i + 1) % len(ls)] - ls[i]) % 360 for i in range(len(ls))]
    i = max(range(len(ls)), key=lambda j: gaps[j])
    start = ls[(i + 1) % len(ls)]
    span = 360 - gaps[i]
    c = start + span / 2
    return ((c + 180) % 360) - 180, span


def fit_view(k, lons, lats, pad, min_lat_span=3.0, max_zoom=60.0):
    """A [cx, cy, zoom] view that frames the points inside a padded frame (pad: l, r, t, b fractions)."""
    clon, slon = lon_extent(lons)
    lat0, lat1 = min(lats), max(lats)
    clat, slat = (lat0 + lat1) / 2, max(lat1 - lat0, 0.0)
    kk = max(0.2, math.cos(math.radians(clat)))
    slat = max(slat, min_lat_span)
    slon = max(slon, min_lat_span * 0.9 / kk)
    pl, pr, pt, pb = pad
    aw, ah = k.W * (1 - pl - pr), k.H * (1 - pt - pb)
    ppd = min(aw / (slon * kk), ah / slat)
    zoom = clamp(ppd * 100.0 / k.H, 0.45, max_zoom)
    ppd = k.H * zoom / 100.0
    # the padded box need not be centred: shift the view so the points sit in the middle of it
    sx = (pl + (1 - pl - pr) / 2) - 0.5
    sy = (pt + (1 - pt - pb) / 2) - 0.5
    cx = clon - sx * k.W / (kk * ppd)
    cy = clat + sy * k.H / ppd
    return [round(((cx + 180) % 360) - 180, 4), round(clamp(cy, -80, 80), 4), round(zoom, 4)], (slon, slat)


def geo_scale(span_lon, span_lat):
    if span_lat > 45 or span_lon > 80:
        return "110m"
    if span_lat <= 12 and span_lon <= 18 and _has_scale("10m"):
        return "10m"                                    # city-to-region views: 1:50m coastlines look blocky here
    return "50m"


def _has_scale(scale):
    try:
        geodata.vector_path("countries", scale)
        return True
    except Exception:
        return False


def countries_path(k, scale):
    p = geodata.vector_path("countries", scale)
    k.meta.setdefault("geodata_sources", [])
    if str(p) not in k.meta["geodata_sources"]:
        k.meta["geodata_sources"].append(str(p))
    return str(p)


def map_ground(k):
    """Map scenes sit on the style's water; paper styles get their fibre over everything (multiply)."""
    k.opaque = True
    k.bg_override = k.pal["water"] if (k.st["map"].get("base") in ("paper", "flat") or k.st["map"].get("relief_multiply")) else k.pal["ground"]
    k.paper_over = (k.st["map"].get("base") == "paper" or bool(k.st["map"].get("relief_multiply"))) and k.st["texture"].get("paper", 0) > 0


def map_base(k, view, scale, spanlon, spanlat, t_in=0.0, dur_in=1.2, tilt=True, borders=True):
    m, pal = k.st["map"], k.pal
    L = {"type": "geo", "view": view, "geojson": countries_path(k, scale), "z": 1}
    kind = m.get("base", "relief")
    fade = {"opacity": [{"f": k.f(t_in), "v": 0}, {"f": k.f(t_in + dur_in), "v": 1, "ease": "inOutCubic"}]}
    contours = None
    if m.get("hatch") and getattr(k, "out", None) is not None:      # engraved water lines: a tiled pattern under the land
        name = mt.hatch_tile(k.out / "assets", m["hatch"], mix(pal["water"], pal["ink"], 0.55))
        k.meta.setdefault("assets", []).append({"role": "hatch", "source": "generated", "copy": f"assets/{name}"})
        k.add({"type": "texture", "kind": "image", "image": f"assets/{name}", "mode": "tile", "tileScale": 1.0, "z": 0,
               "animate": copy.deepcopy(fade)}, "hatch")
    relief_over = None
    if kind == "relief" and m.get("relief", "none") != "none" and m.get("relief_multiply"):
        # flat land and water underneath, the (graded) relief multiplied over it: the sea keeps its own colour
        rp = geodata.relief_path(m["relief"])
        if m.get("derive"):
            rp, contours, rec = mt.derived_relief(m["relief"], int(m["derive"].get("steps", 7)))
            k.meta["map_treatment_derived"] = rec
        L["fill"] = pal["land"]
        L["stroke"] = alpha(pal["ink"], 0.28)
        relief_over = {"type": "geo", "view": view, "raster": {"image": str(rp), "bounds": geodata.RELIEF_BOUNDS}, "rasterAdjust": m["rasterAdjust"],
                       "blend": "multiply", "z": 1, "sfx": {"cue": "none"}}
        k.meta.setdefault("geodata_sources", []).append(str(rp)) if str(rp) not in k.meta.get("geodata_sources", []) else None
    elif kind == "relief" and m.get("relief", "none") != "none":
        rp = geodata.relief_path(m["relief"])
        if m.get("derive"):                              # topographic: banded hillshade plus contour-like step edges (not elevation)
            bands, contours, rec = mt.derived_relief(m["relief"], int(m["derive"].get("steps", 7)))
            k.meta["map_treatment_derived"] = rec
            rp = bands
        L["raster"] = {"image": str(rp), "bounds": geodata.RELIEF_BOUNDS}
        L["rasterAdjust"] = m["rasterAdjust"]
        L["fill"] = "#00000000"
        L["stroke"] = alpha(pal["ink"] if k.light_ground else "#ffffff", 0.22 if not k.light_ground else 0.3)
        k.meta.setdefault("geodata_sources", []).append(str(rp)) if str(rp) not in k.meta.get("geodata_sources", []) else None
    else:
        L["fill"] = pal["land"]
        L["stroke"] = alpha(pal["ink"], 0.42 if kind == "paper" else 0.28)
    if "border_alpha" in m:                              # a treatment's line weight for the borders
        L["stroke"] = alpha(pal["ground"] if m.get("border_ground") else (pal["ink"] if k.light_ground else "#ffffff"), m["border_alpha"])
    if not borders:                                     # no emphasis on country lines: the land reads as one mass
        L["stroke"] = "#00000000" if kind == "relief" and m.get("relief", "none") != "none" else L["fill"]
    if m.get("graticule"):
        step = (5 if spanlat < 25 else (10 if spanlat < 60 else 30)) * int(m.get("graticule_step_mult", 1))
        L["graticule"] = {"step": step, "color": alpha(pal["ink"] if k.light_ground else "#ffffff", m.get("graticule_alpha", 0.11)), "width": 1, "over": True}
    if tilt and m.get("tiltShift"):
        L["pitch"] = {"deg": 0, "tiltShift": {"focus": 0.55, "width": 0.34, "maxBlur": 7}, "haze": {"color": mix(pal["ground"], "#ffffff", 0.3), "amount": 0.22, "reach": 0.45}}
    L["animate"] = fade
    if relief_over is not None:                          # land stroke goes on top of the multiplied relief, not under it
        stroke, L["stroke"] = L["stroke"], "#00000000"
        grat = L.pop("graticule", None)
        base = k.add(L, "base")
        relief_over["animate"] = copy.deepcopy(fade)
        k.add(relief_over, "relief")
        k.add({"type": "geo", "view": view, "geojson": L["geojson"], "fill": "#00000000", "stroke": stroke, "z": 1, "sfx": {"cue": "none"},
               "animate": copy.deepcopy(fade), **({"graticule": grat} if grat else {})}, "borders")
    else:
        base = k.add(L, "base")
    if contours is not None:
        k.add({"type": "geo", "view": view, "raster": {"image": str(contours), "bounds": geodata.RELIEF_BOUNDS}, "blend": "multiply", "z": 1,
               "sfx": {"cue": "none"}, "animate": copy.deepcopy(fade)}, "contours")
    return base


def region_layer(k, view, scale, names, color, t, draw_s, labels=None, glow=True, base="highlight", quiet=False):
    """Border traces on, then a translucent tint rises so the relief stays visible through it. Emphasis is on the edge: a glow
    edge where the family glows (night-atlas), a crisp stroke elsewhere. The counter-party is quieter than the subject."""
    admin = [geodata.country(n, scale)["admin"] for n in names]
    keys = {"borderDraw": [{"f": k.f(t), "v": 0}, {"f": k.f(t + draw_s), "v": 1, "ease": "inOutCubic"}]}
    gcol = (k.pal["ink"] if not k.light_ground else None)
    m = k.st["map"]
    if glow and not quiet and m.get("glow"):
        k.add({"type": "geo", "view": view, "geojson": countries_path(k, scale), "fill": "#00000000", "stroke": "#00000000", "highlight": admin,
               "highlightColor": "#00000000", "highlightStroke": color, "highlightWidth": 3.0, "z": 1, "sfx": {"cue": "none"},
               "effects": {"glow": {"color": color, "radius": m.get("glow_radius", 11), "intensity": m.get("glow_intensity", 1.5)}},
               "animate": {"borderDraw": keys["borderDraw"]}}, base + "-edge")
    L = {"type": "geo", "view": view, "geojson": countries_path(k, scale), "fill": "#00000000", "stroke": "#00000000", "highlight": admin,
         "highlightColor": alpha(color, m.get("highlight_alpha", 0.3) * (0.7 if quiet else 1.0)), "highlightStroke": color,
         "highlightWidth": (m["highlight_width"] * (0.75 if quiet else 1.0)) if "highlight_width" in m else (2.4 if quiet else 3.4),
         "z": 1, "sfx": {"cue": "none"},
         "animate": {"borderDraw": keys["borderDraw"],
                     "hi": [{"f": k.f(t + draw_s * 0.55), "v": 0}, {"f": k.f(t + draw_s * 0.55 + 1.3), "v": 1, "ease": "outCubic"}]}}
    if labels:
        L["areaLabels"] = labels
    if m.get("border_double") and not quiet:
        # the archival double stroke (wave 2b): a thin feathered companion inside the heavy border, reading as one line at
        # distance and as a glow close up; its offset grows a little with the line weight
        w = float(L["highlightWidth"])
        L["highlightDouble"] = {"offset": round(max(3.0, 1.4 * w + 1.0), 2), "width": 1.6, "blur": 1.5,
                                "opacity": 0.65, "color": color}
    return k.add(L, base), admin


def area_label(k, scale, name, t, color=None, size=40):
    rec = geodata.country(name, scale)
    m = k.st["map"]
    if m.get("label_scale"):                    # the treatment option scales region names with the place names; 1.0 changes nothing
        size = size * float(m["label_scale"])
    return {"at": rec["centroid"], "text": rec["admin"].upper(), "f": k.f(t), "dur": k.f(1.4), "size": size, "tracking": 14,
            "color": k.c(color or "ink"), "font": map_label_font(k)}


def map_label_font(k):
    """The map's label font: a treatment may name one (contemporary-infographic: a heavy sans); otherwise the label role."""
    return k.st["map"].get("label_font") or k.font("label")


def map_markers(k, view, places, color, t0, step=0.32, beacon=True, number0=1):
    """The family's marker shape at each place: dot+ring (the renderer's settling marker plus a soft beacon), pin, cross-hair or numbered
    badge. places: [(lon, lat)]. The renderer's marker layer is always present (it carries the marker cues); it is drawn only for dot+ring."""
    shape = k.kit("marker", "dot-ring")
    pr = Proj(view, k.W, k.H)
    f = [k.f(t0 + step * i) for i in range(len(places))]
    L = {"type": "geo", "view": view, "routeColor": color if shape == "dot-ring" else alpha(color, 0.0), "z": 1,
         "markers": [{"at": [p[0], p[1]], "f": fi} for p, fi in zip(places, f)]}
    k.add(L, "markers")
    ink, gnd = k.pal["ink"], k.pal["ground"]

    def fx_(d):
        return d * k.unit / k.W

    def fy_(d):
        return d * k.unit / k.H

    def appear(fi):
        return {"opacity": [{"f": 0, "v": 0}, {"f": fi, "v": 0}, {"f": fi + k.f(0.5), "v": 1, "ease": "outCubic"}]}

    def ell(x, y, d, fi, base, fill=None, stroke=None, width=None, dy=0.0, dw=None):
        d2 = dw or d
        lay = {"type": "ellipse", "rect": [round(x - fx_(d2) / 2, 5), round(y + fy_(dy) - fy_(d) / 2, 5), round(fx_(d2), 5), round(fy_(d), 5)], "z": 1,
               "sfx": {"cue": "none"}, "animate": appear(fi)}
        if fill:
            lay["fill"] = fill
        if stroke:
            lay["stroke"], lay["width"] = stroke, width or 3
        k.add(lay, base)

    def seg(x0, y0, x1, y1, fi, col, width, base):
        k.add({"type": "path", "points": [[round(x0, 5), round(y0, 5)], [round(x1, 5), round(y1, 5)]], "width": width, "color": col, "cap": "round", "z": 1,
               "sfx": {"cue": "none"}, "animate": appear(fi)}, base)

    for i, ((lon, lat), fi) in enumerate(zip(places, f)):
        x, y = pr.pt(lon, lat)
        if shape == "dot-ring":
            if beacon:
                for d, a_ in ((58.0, 0.2), (17.0, 1.0)):
                    ell(x, y, d, fi, "beacon" if d > 20 else "dot", fill=alpha(color, a_) if d > 20 else dot_color(k, color))
        elif shape == "pin":                                   # a lollipop pin: head on a stem whose point sits on the place
            ell(x, y, 16, fi, "pin-shadow", fill=alpha("#000000", 0.35), dy=0.0, dw=26)
            seg(x, y - fy_(2), x, y - fy_(26), fi, ink, 5, "pin-stem")
            ell(x, y, 34, fi, "pin-head", fill=color, stroke=ink, width=3, dy=-40)
            ell(x, y, 11, fi, "pin-eye", fill=ink, dy=-40)
        elif shape == "crosshair":
            ell(x, y, 40, fi, "xh-ring", stroke=color, width=3)
            ell(x, y, 9, fi, "xh-dot", fill=ink)
            for ux, uy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                seg(x + fx_(ux * 26), y + fy_(uy * 26), x + fx_(ux * 44), y + fy_(uy * 44), fi, color, 3, "xh-tick")
        elif shape == "badge":
            ell(x, y, BADGE_D, fi, "badge", fill=color, stroke=ink, width=3)
            tcol = gnd if contrast(gnd, color) >= contrast("#ffffff", color) else "#ffffff"
            tcol = ensure_contrast(tcol, color, 4.5)               # the number must read at a glance, at any output size
            k.text("display", str(number0 + i), y * k.hu, x=x * k.wu, size=BADGE_TEXT, align="center", color=tcol, t=fi / k.fps, reveal="none", base="badge-n",
                   tracking=0, case="none", shadow={}, maxw=0.1, lines=[str(number0 + i)], extra={"sfx": {"cue": "none"}})
        else:
            raise KitError(f"marker must be dot-ring, pin, crosshair or badge (got {shape!r})")


def route_color(k):
    """The family's accent, unless it would sink into the subject's highlight (then the ink colour)."""
    acc, sub = k.pal["accent"], k.pal["subject"]
    if contrast(acc, sub) < 1.8 and k.light_ground:
        return k.pal["ink"]
    return acc


def dot_color(k, color):
    """The marker dot is the ink colour (it reads over a same-hued highlight); the family colour is the beacon around it."""
    return k.pal["ink"]


def route_len_frac(k, view, pts):
    pr = Proj(view, k.W, k.H)
    tot = 0.0
    xy = [pr.pt(*p) for p in pts]
    for a, b in zip(xy, xy[1:]):
        tot += math.hypot((b[0] - a[0]) * k.W, (b[1] - a[1]) * k.H)
    return tot / math.hypot(k.W, k.H)


def label_style(k):
    m = k.st["map"]
    mode = m.get("labels", "tracked-caps")
    if mode == "hand":
        ls = {"role": "hand", "size": 60, "case": "none", "tracking": 0, "sub_size": 32}
    elif mode == "serif-spaced":
        ls = {"role": "editorial", "size": 42, "case": "upper", "tracking": 5, "sub_size": 32}
    elif mode == "mono-caps":                            # typed labels, as on an archive index card
        ls = {"role": "mono", "size": 36, "case": "upper", "tracking": 3, "sub_size": 32}
    elif mode == "stamp":                                # postcard: typed caps on a paper plate inside a ruled border
        ls = {"role": "mono", "size": 36, "case": "upper", "tracking": 4, "sub_size": 32, "plate": True, "stamp": True}
    elif mode == "plate":                                # a flat label plate behind each name
        ls = {"role": "label", "size": 36, "case": "upper" if m.get("label_font") else k.tcase("label"), "tracking": 4, "sub_size": 32, "plate": True}
    else:
        ls = {"role": "label", "size": 40, "case": k.tcase("label"), "tracking": 6, "sub_size": 32}
    if m.get("label_font") and ls["role"] == "label":
        ls["font"] = m["label_font"]
    if m.get("label_scale"):                             # the treatment option: names and their sub-lines, any orientation
        ls["size"] *= float(m["label_scale"])
        ls["sub_size"] *= float(m["label_scale"])
    if m.get("sub_scale"):                               # the treatment option: only the sub-lines (coordinates, dates), against the names
        ls["sub_size"] *= float(m["sub_scale"])
    if k.vertical and m.get("vertical"):                 # 9:16 is composed on its own: bigger names, stacked sides first
        ls["vscale"] = float(m["vertical"].get("label_scale", 1.08))
        ls["sides"] = list(m["vertical"].get("sides") or [])
    return ls


def place_label_boxes(k, view, places, ls, zoom_max, route_xy=(), size_mult=1.0):
    """Choose a side for each label from eight candidates around its marker, tested with real text metrics against the route
    polyline, the other labels, every marker and the safe area. A label always sits next to its own marker."""
    pr = Proj(view, k.W, k.H)
    pts = [(pr.pt(p["lon"], p["lat"])[0] * k.wu, pr.pt(p["lon"], p["lat"])[1] * k.hu) for p in places]
    font = ls.get("font") or k.font(ls["role"])
    upper = ls["case"] == "upper"
    sz = ls["size"] * (ls.get("vscale", 1.08) if k.vertical else 1.0) * size_mult
    sub_sz = ls["sub_size"] * (1.0 if not k.vertical else 1.05)
    reqs = [{"text": p["label"], "font": font, "size": sz, "tracking": ls["tracking"], "case": "upper" if upper else "none"} for p in places]
    reqs += [{"text": str(p["sub"]), "font": k.font("mono"), "size": sub_sz, "tracking": 2} for p in places if p.get("sub")]
    mets = text_metrics(reqs)
    sub_m = iter(mets[len(places):])
    shape = k.kit("marker", "dot-ring")
    taken = [((x - 30, y - 74, 60, 80) if shape == "pin" else ((x - 38, y - 38, 76, 76) if shape == "badge" else ((x - 30, y - 30, 60, 60) if shape == "crosshair" else (x - 26, y - 26, 52, 52)))) for x, y in pts]
    out = []
    zm = zoom_max
    bx0, bx1 = k.wu * 0.5 - (k.wu * 0.5 - k.wu * (SAFE_X + 0.015)) / zm, k.wu * 0.5 + (k.wu * 0.5 - k.wu * (SAFE_X + 0.015)) / zm
    by0, by1 = k.hu * 0.5 - (k.hu * 0.5 - k.hu * 0.075) / zm, k.hu * 0.5 + (k.hu * 0.5 - k.hu * 0.075) / zm

    def overlap(a, b):
        return max(0.0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])) * max(0.0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    plate = 2 * 16 if ls.get("plate") else 0
    for (x, y), p, m in zip(pts, places, mets):
        w = m["width"] + 14 + plate
        h = m["height"] + 4 + plate * 0.7
        sub_h = 0.0
        if p.get("sub"):
            sm = next(sub_m)
            w = max(w, sm["width"] + 14)
            sub_h = sm["height"] + 2
        H_ = h + sub_h
        g = 20.0 + (22.0 if shape == "badge" else (14.0 if shape == "crosshair" else 0.0)) + (12.0 if shape == "pin" else 0.0)
        # (name, rect x, rect y, align): rect is the whole block (name + sub), adjacent to the marker
        cands = [("right", x + g, y - h / 2, "left"), ("left", x - g - w, y - h / 2, "right"),
                 ("above", x - w / 2, y - g - H_, "center"), ("below", x - w / 2, y + g, "center"),
                 ("above-right", x + g * 0.7, y - g * 0.7 - H_, "left"), ("below-right", x + g * 0.7, y + g * 0.7, "left"),
                 ("above-left", x - g * 0.7 - w, y - g * 0.7 - H_, "right"), ("below-left", x - g * 0.7 - w, y + g * 0.7, "right")]
        pref = p.get("side")
        if ls.get("sides"):                              # the treatment's side order for this orientation
            rank = {s_: i_ for i_, s_ in enumerate(ls["sides"])}
            cands.sort(key=lambda c_: rank.get(c_[0], len(rank)))
        best, bs = None, 1e18
        for i, (side, rx, ry, al) in enumerate(cands):
            r = (rx, ry, w, H_)
            pen_ = i * 40.0 - (400.0 if pref == side else 0.0)
            for t in taken:
                pen_ += overlap(r, t) * 6
            hits = sum(1 for (qx, qy) in route_xy if r[0] - 6 < qx < r[0] + r[2] + 6 and r[1] - 6 < qy < r[1] + r[3] + 6)
            pen_ += hits * 220
            for xx in (r[0], r[0] + r[2]):
                if xx < bx0 or xx > bx1:
                    pen_ += 20000 + abs(xx - (bx0 if xx < bx0 else bx1)) * 40
            for yy in (r[1], r[1] + r[3]):
                if yy < by0 or yy > by1:
                    pen_ += 20000 + abs(yy - (by0 if yy < by0 else by1)) * 40
            if pen_ < bs:
                best, bs = (side, r, al), pen_
        side, r, al = best
        taken.append((r[0] - 6, r[1] - 4, r[2] + 12, r[3] + 8))
        inset = plate / 2                                # a plate's padding sits inside the measured block, not over the marker
        tx = r[0] + inset if al == "left" else (r[0] + r[2] - inset if al == "right" else r[0] + r[2] / 2)
        out.append({"side": side, "x": tx, "y": r[1] + h / 2 + 2, "align": al, "size": sz, "rect": r, "w": w, "sub_y": r[1] + h + sub_h / 2, "sub_size": sub_sz,
                    "score": bs})
    return out, taken


def emit_place_label(k, p, b, ls, t, halo, minsize=26):
    a = {"opacity": [{"f": k.f(t), "v": 0}, {"f": k.f(t + 0.7), "v": 1, "ease": "outCubic"}],
         "x": [{"f": k.f(t), "v": -10 if b["align"] == "left" else (10 if b["align"] == "right" else 0)}, {"f": k.f(t + 0.8), "v": 0, "ease": k.ez("enter")}]}
    lab = {"type": "text", "lines": [p["label"]], "font": ls.get("font") or k.font(ls["role"]), "size": b["size"], "tracking": ls["tracking"], "minSize": minsize,
           "color": k.pal["ink"], "position": [round(k.fx(b["x"]), 4), round(k.fy(b["y"]), 4)], "align": b["align"], "z": 1,
           **({"case": "upper"} if ls["case"] == "upper" else {}), "effects": {"glow": halo}, "animate": a, "sfx": {"cue": "none"}}
    if ls.get("plate"):
        lab["effects"] = {}
        lab["color"] = k.pal["ground"] if contrast(k.pal["ground"], k.pal["ink"]) >= 4.5 else "#ffffff"
        lab["box"] = {"color": k.pal["ink"], "padding": [14, 7], "radius": 3, "revealFrom": "left"}
        a["boxReveal"] = [{"f": k.f(t), "v": 0}, {"f": k.f(t + 0.6), "v": 1, "ease": k.ez("enter")}]
    if ls.get("stamp"):                                  # a paper plate, ink type, and a ruled border in the postal colour
        lab["color"] = k.pal["ink"]
        lab["box"] = {"color": mix(k.pal["ground"], "#ffffff", 0.5), "padding": [14, 8], "radius": 1, "revealFrom": "left"}
        tw = b["w"] - 14 - 32                            # the name's own width (the block adds 14 + a 2 x 16 plate)
        left = b["x"] if b["align"] == "left" else (b["x"] - tw if b["align"] == "right" else b["x"] - tw / 2)
        x0, w_ = left - 14, tw + 28
        h_ = b["size"] * 1.15 + 16
        y0 = b["y"] - h_ / 2
        k.add({"type": "rect", "rect": [round(k.fx(x0 - 6), 5), round(k.fy(y0 - 6), 5), round(k.fx(w_ + 12), 5), round(k.fy(h_ + 12), 5)],
               "stroke": k.pal["subject"], "strokeWidth": 3, "radius": 2, "z": 1, "sfx": {"cue": "none"},
               "animate": {"opacity": copy.deepcopy(a["opacity"])}}, "stamp-rule")
    k.add(lab, "place")
    if p.get("sub"):
        k.add({"type": "text", "lines": [str(p["sub"])], "font": k.font("mono"), "size": b["sub_size"], "tracking": 2, "minSize": minsize,
               "color": mix(k.pal["ink"], k.pal["ground"], 0.28),
               "position": [round(k.fx(b["x"]), 4), round(k.fy(b["sub_y"]), 4)], "align": b["align"], "z": 1,
               "effects": {"glow": halo}, "animate": a, "sfx": {"cue": "none"}}, "place-sub")


def label_halo(k):
    """A knockout halo in the style's ground colour: the label reads on any relief, and the pair is measured."""
    k.meta["honesty"]["label_contrast"] = round(contrast(k.pal["ink"], k.pal["ground"]), 1)
    return {"color": k.pal["ground"], "radius": 5, "intensity": 6.0}


def area_label_at(k, view, rec, text_w, taken, zoom_max, route_xy=()):
    """Where to put a country name: its centroid, moved to the nearest clear spot inside the safe frame."""
    pr = Proj(view, k.W, k.H)
    cx, cy = pr.pt(*rec["centroid"])
    cx, cy = cx * k.wu, cy * k.hu
    bx0, bx1 = k.wu * 0.5 - (k.wu * 0.5 - k.wu * (SAFE_X + 0.02)) / zoom_max, k.wu * 0.5 + (k.wu * 0.5 - k.wu * (SAFE_X + 0.02)) / zoom_max
    by0, by1 = k.hu * 0.5 - (k.hu * 0.5 - k.hu * 0.09) / zoom_max, k.hu * 0.5 + (k.hu * 0.5 - k.hu * 0.09) / zoom_max
    h = 56.0
    best, bs = (cx, cy), 1e18
    cands = [(0, 0)] + [(dx * 90, dy * 70) for r in (1, 2, 3, 4) for dx in range(-r, r + 1) for dy in range(-r, r + 1) if max(abs(dx), abs(dy)) == r]
    for dx, dy in cands:
        x, y = cx + dx, cy + dy
        r = (x - text_w / 2, y - h / 2, text_w, h)
        sc = math.hypot(dx, dy) * 0.4
        if r[0] < bx0 or r[0] + r[2] > bx1 or r[1] < by0 or r[1] + r[3] > by1:
            sc += 5000
        for t in taken:
            ox = max(0.0, min(r[0] + r[2], t[0] + t[2]) - max(r[0], t[0]))
            oy = max(0.0, min(r[1] + r[3], t[1] + t[3]) - max(r[1], t[1]))
            sc += ox * oy * 3
        for (rx, ry) in route_xy:
            if r[0] - 12 < rx < r[0] + r[2] + 12 and r[1] - 12 < ry < r[1] + r[3] + 12:
                sc += 900
        if sc < bs:
            best, bs = (x, y), sc
    taken.append((best[0] - text_w / 2, best[1] - h / 2, text_w, h))
    return pr.inv(best[0] / k.wu, best[1] / k.hu)


def resolve_places(k, ct):
    places = need(ct, "places", list)
    out, report = [], []
    for i, p in enumerate(places):
        if isinstance(p, str):
            p = {"name": p}
        name = p.get("name")
        if not name:
            raise KitError(f"place {i} has no name")
        if "lon" in p and "lat" in p:
            lon, lat, src = float(p["lon"]), float(p["lat"]), "content"
        else:
            try:
                r = geodata.place(name, p.get("country"))
            except geodata.Ambiguous as e:
                raise KitError(f"place {name!r} has no coordinates and is ambiguous in Natural Earth: give lon/lat or country.\n{e}")
            except geodata.GeodataError as e:
                raise KitError(f"place {name!r} has no coordinates in the content and Natural Earth cannot supply them ({e}); the kit never invents geography")
            lon, lat, src = r["lon"], r["lat"], f"natural-earth populated places ne_id {r['ne_id']}"
        if not (-180 <= lon <= 180 and -90 <= lat <= 90):
            raise KitError(f"place {name!r}: lon/lat out of range")
        out.append({"name": name, "lon": lon, "lat": lat, "label": p.get("label") or name, "sub": p.get("sub"), "side": p.get("side"),
                    "kind": p.get("kind", "subject")})
        report.append({"name": name, "lon": lon, "lat": lat, "source": src})
    k.meta["honesty"]["places"] = report
    return out


def timeline_route(k, ct, view, places, route_pts, kind, has_hi, has_counter, n_labels, hold, has_route=True):
    """Seconds for each beat; the reveal order is base -> highlight -> markers -> route -> labels. A map with one place
    (a locator) has no route beat: the labels follow the marker at once."""
    gap = clamp(k.mo.get("arrival_gap_s", 2.0), 1.5, 3.0)
    T = {"base": 0.0, "title": 0.5}
    t = 1.5
    if has_hi:
        T["hi"] = t
        t += 2.4 if not has_counter else 2.4 + gap
    T["markers"] = t
    t += 0.32 * max(0, len(places) - 1) + 0.9
    lf = route_len_frac(k, view, route_pts)
    dur = clamp(k.mo.get("draw_s", 3.0) + 2.4 * lf, 2.5, 6.0) if has_route else 0.0
    T["route"], T["route_dur"] = t, dur
    t += dur + (0.3 if has_route else 0.0)
    T["labels"] = t
    t += 0.5 * max(1, n_labels) + 0.7
    T["hold"] = t
    T["end"] = t + hold + 0.7
    return T


def c_route_map(k, ct, freeze_at=None):
    if ct.get("orbit"):
        raise KitError("orbit is for arriving at one place (globe_zoom, region_highlight); turning a long route disorients")
    map_ground(k)
    places = resolve_places(k, ct)
    kind = ct.get("route_kind", "symbolic")
    if kind not in ("actual", "symbolic"):
        raise KitError("route_kind must be actual or symbolic")
    route = ct.get("route")
    if kind == "actual":
        if not route or len(route) < 2:
            raise KitError("an actual route needs route: [[lon, lat], ...] (the kit never makes up a path); use route_kind: symbolic for an illustrative line")
        route_pts = [(float(a), float(b)) for a, b in route]
    else:
        route_pts = [(float(a), float(b)) for a, b in route] if route else [(p["lon"], p["lat"]) for p in places]
    if len(route_pts) < 2:
        route_pts = None
    k.meta["honesty"].update({"route_kind": kind, "symbolic_route": kind == "symbolic", "route_given": bool(route)})
    pts_for_fit = [(p["lon"], p["lat"]) for p in places] + (route_pts or [])
    hi, counter = ct.get("highlight") or [], ct.get("counter") or []
    padx = 0.17 if k.vertical else 0.19
    pad = (padx, padx, 0.22, 0.2 if not k.vertical else 0.24)
    lons, lats = [p[0] for p in pts_for_fit], [p[1] for p in pts_for_fit]
    view, (sl, sa) = fit_view(k, lons, lats, pad)
    if hi or counter:                           # take in the highlighted countries, but never zoom out past 60 % of the places' own framing
        lo2, la2 = list(lons), list(lats)
        for n in hi + counter:
            r = geodata.country(n, "110m")
            lo2 += [r["bbox"][0], r["bbox"][2]]
            la2 += [r["bbox"][1], r["bbox"][3]]
        v2, span2 = fit_view(k, lo2, la2, pad)
        if v2[2] >= view[2] * 0.6:
            view, (sl, sa) = v2, span2
        else:
            view[2] = round(view[2] * 0.6, 4)
            sl, sa = sl / 0.6, sa / 0.6
    scale = geo_scale(sl, sa)
    k.meta["view"] = view
    ls = label_style(k)
    push = k.mo.get("push", 0.05)
    zoom_max = 1 + push
    route_xy = []
    if route_pts:
        pr_ = Proj(view, k.W, k.H)
        crv = 0.1 if (kind == "symbolic" and not route) else 0.0
        for (a_, b_) in zip(route_pts, route_pts[1:]):                 # the renderer's own arc: a quadratic Bezier lifted to the left of travel
            (ax, ay), (bx, by) = pr_.pt(*a_), pr_.pt(*b_)
            ax, bx, ay, by = ax * k.W, bx * k.W, (1 - ay) * k.H, (1 - by) * k.H      # CG pixels, y up
            mx, my, dx, dy = (ax + bx) / 2, (ay + by) / 2, bx - ax, by - ay
            cx_, cy_ = mx - dy * crv, my + dx * crv
            for i_ in range(0, 25):
                t_ = i_ / 24
                x_ = (1 - t_) ** 2 * ax + 2 * (1 - t_) * t_ * cx_ + t_ * t_ * bx
                y_ = (1 - t_) ** 2 * ay + 2 * (1 - t_) * t_ * cy_ + t_ * t_ * by
                route_xy.append((x_ / k.unit, (k.H - y_) / k.unit))
    boxes, taken = place_label_boxes(k, view, places, ls, zoom_max, route_xy)
    area_names = hi + counter
    n_labels = len(places) + len(area_names)
    hold = float(ct.get("hold_s", 3.0))
    T = timeline_route(k, ct, view, places, route_pts or [(places[0]["lon"], places[0]["lat"])] * 2, kind, bool(hi), bool(counter), n_labels, hold,
                       has_route=bool(route_pts))
    if ct.get("duration_s"):
        hold = max(1.0, float(ct["duration_s"]) - (T["end"] - 0.7 - hold) - 0.7)
        T = timeline_route(k, ct, view, places, route_pts or [(places[0]["lon"], places[0]["lat"])] * 2, kind, bool(hi), bool(counter), n_labels, hold,
                       has_route=bool(route_pts))
        if T["end"] - float(ct["duration_s"]) > 0.05:
            k.warnings.append(f"duration_s {ct['duration_s']} is shorter than the reveal needs ({T['end']:.1f} s); the reveal order is kept")
    map_base(k, view, scale, sl, sa, T["base"])
    ink = k.pal["ink"] if not k.light_ground else k.pal["ink"]
    dy = ct.get("region_label_dy", 0)
    if isinstance(dy, bool) or not isinstance(dy, (int, float)) or not math.isfinite(dy) or not -0.3 <= dy <= 0.3:
        raise KitError(f"region_label_dy must be a number from -0.3 to 0.3 (a fraction of the frame height; positive moves the name down), not {dy!r}")
    dy = float(dy)
    labels_t = T["labels"]
    li = 0
    for names, color, delay in ((hi, k.c("subject"), 0.0), (counter, k.c("counter"), clamp(k.mo.get("arrival_gap_s", 2.0), 1.5, 3.0))):
        if not names:
            continue
        al = []
        for n in names:
            lab = area_label(k, scale, n, labels_t + 0.5 * li, color="ink", size=34)
            rec = geodata.country(n, scale)
            aw = text_metrics([{"text": lab["text"], "font": lab.get("font") or k.font("label"), "size": lab["size"], "tracking": 14}])[0]["width"] + 20
            lab["at"] = list(area_label_at(k, view, rec, aw, taken, zoom_max, route_xy))
            if dy:                       # slide the region name down the frame (fraction of the frame height) to leave room around a marker
                pr_ = Proj(view, k.W, k.H)
                x_, y_ = pr_.pt(lab["at"][0], lab["at"][1])
                lab["at"] = [round(v, 5) for v in pr_.inv(x_, y_ + dy)]
                own = taken.pop()                                        # area_label_at claimed the unmoved spot: claim the moved one instead
                box = (x_ * k.wu - aw / 2, (y_ + dy) * k.hu - own[3] / 2, aw, own[3])
                if box[0] < 0 or box[1] < 0 or box[0] + box[2] > k.wu or box[1] + box[3] > k.hu:
                    k.warnings.append(f"region_label_dy {dy:g}: the name of {n} now leaves the frame; use a smaller value")
                hit = [t for t in taken if min(box[0] + box[2], t[0] + t[2]) > max(box[0], t[0]) and min(box[1] + box[3], t[1] + t[3]) > max(box[1], t[1])]
                if hit:
                    k.warnings.append(f"region_label_dy {dy:g}: the name of {n} now lands on {len(hit)} other label or marker box(es); try another value")
                taken.append(box)
            al.append(lab)
            li += 1
        region_layer(k, view, scale, names, color, T["hi"] + delay, 1.6, al, base="highlight" if color == k.c("subject") else "counter", quiet=color != k.c("subject"))
    # markers by side of the story
    subj = [(p["lon"], p["lat"]) for p in places if p["kind"] != "counter"]
    ctr = [(p["lon"], p["lat"]) for p in places if p["kind"] == "counter"]
    idx_t = 0
    mcol = k.pal["ink"] if k.st["map"].get("highlight_alpha", 0.3) > 0.6 and hi else k.c("subject")   # solid fills would swallow a subject-coloured marker
    m0 = len(k.layers)
    if subj:
        map_markers(k, view, subj, mcol, T["markers"])
    if ctr:
        map_markers(k, view, ctr, k.c("counter"), T["markers"] + 0.32 * len(subj), number0=len(subj) + 1)
    marker_layers = k.layers[m0:]
    if route_pts:
        rcol = k.c(ct["route_color"]) if ct.get("route_color") else route_color(k)
        sym = kind == "symbolic"
        rstyle = ct.get("route_style") or k.kit("route_style", "dashed")
        if rstyle not in ("dashed", "solid", "solid-glow", "beads", "double"):
            raise KitError("route_style must be dashed, solid, solid-glow, beads or double")
        wd = 9 if not k.vertical else 10
        # a symbolic route is never a solid line: solid and double fall back to a long dash so it cannot read as the path taken
        dash = {"dashed": [20, 14], "beads": [0.1, 24]}.get(rstyle, [34, 14] if sym else None)
        if rstyle == "beads":
            wd += 4
        curve = 0.1 if (sym and not route) else 0.0
        draw = {"draw": [{"f": k.f(T["route"]), "v": 0}, {"f": k.f(T["route"] + T["route_dur"]), "v": 1, "ease": "inOutCubic"}]}

        def route_layer(width, color, dsh, base, quiet=False):
            R = {"points": [[round(a, 4), round(b, 4)] for a, b in route_pts], "color": color, "width": width, "kind": kind, "dash": dsh, "curve": curve}
            R = {a: b for a, b in R.items() if b is not None}
            RL = {"type": "geo", "view": view, "routes": [R], "z": 1, "animate": dict(draw)}
            if quiet:
                RL["sfx"] = {"cue": "none"}
            return k.add(RL, base)
        if rstyle == "double":                                   # a cased line: two parallel strokes with the ground showing between
            route_layer(wd + 8, rcol, dash, "route")
            route_layer(wd - 4, k.pal["ground"] if k.st["map"].get("base") != "relief" else mix(k.pal["ground"], "#000000", 0.2), dash, "route-core", quiet=True)
        else:
            RL = route_layer(wd, rcol, dash, "route")
            if k.st["map"].get("glow") or rstyle == "solid-glow":
                RL["routeGlow"] = {"color": rcol, "radius": 12, "intensity": 1.0}
        # markers sit on top of the route line: a dash must never cut through a pin head or a badge number
        k.layers = [x for x in k.layers if not any(x is m for m in marker_layers)] + marker_layers
    # labels last, one every half second
    halo = label_halo(k)
    lt = labels_t + 0.5 * len(area_names)
    for p, b in zip(places, boxes):
        emit_place_label(k, p, b, ls, lt, halo)
        lt += 0.5
    if ct.get("title"):
        k.text("label", str(ct["title"]), k.hu * 0.095, x=left_x(k) * 0.9, size=38, align="left", color=k.pal["ink"], t=T["title"], reveal="fade", dur=1.0, z=0,
               exit_t=T["end"], maxw=0.7, base="map-title", case="upper", shadow={}, glow={"color": k.pal["ground"], "radius": 6, "intensity": 2.4})
    if freeze_at is None:
        k.camera_move(0.8, T["end"], push)
    k.meta["timeline"] = {a: round(b, 2) for a, b in T.items()}
    k.meta["preview_t"] = [T["hi"] + 2.0 if hi else 1.0, T["markers"] + 1.2, T["route"] + T["route_dur"] * 0.5, T["route"] + T["route_dur"] + 0.2,
                           T["labels"] + 0.5 * n_labels, T["end"] - 1.0]
    return T["end"]


def c_region_highlight(k, ct, freeze_at=None):
    map_ground(k)
    regions = need(ct, "regions", list)
    counter = ct.get("counter") or []
    scale0 = "110m"
    allr = [geodata.country(n, scale0) for n in regions + counter]
    lons = [v for r in allr for v in (r["bbox"][0], r["bbox"][2])]
    lats = [v for r in allr for v in (r["bbox"][1], r["bbox"][3])]
    pad = (0.14, 0.14, 0.16, 0.2 if not k.vertical else 0.26)
    view, (sl, sa) = fit_view(k, lons, lats, pad, min_lat_span=6)
    scale = geo_scale(sl, sa)
    k.meta["view"] = view
    draw = clamp(k.mo.get("draw_s", 3.0), 2.2, 4.0)
    gap = clamp(k.mo.get("arrival_gap_s", 2.0), 1.5, 3.0)
    t_hi = 1.5
    t_counter = t_hi + draw + 1.6 + gap - 1.0
    t_lab = (t_counter + draw + 1.4) if counter else (t_hi + draw + 1.6)
    t_text = t_lab + 0.6 * (len(regions) + len(counter)) + 0.6
    hold = float(ct.get("hold_s", 3.2))
    end = (t_text + 1.0 if ct.get("label") else t_lab + 1.6) + hold + 0.7
    if ct.get("duration_s"):
        end = float(ct["duration_s"])
    map_base(k, view, scale, sl, sa, 0.0)
    k.meta["preview_t"] = [0.9, t_hi + draw * 0.6, t_hi + draw + 1.4, t_lab + 0.9, t_text + 1.3, end - 1.0]
    li = 0
    for names, color, t in ((regions, k.c("subject"), t_hi), (counter, k.c("counter"), t_counter)):
        if not names:
            continue
        al = []
        for n in names:
            al.append(area_label(k, scale, n, t_lab + 0.6 * li, color="ink", size=40 if not k.vertical else 34))
            li += 1
        region_layer(k, view, scale, names, color, t, draw, al, base="region" if color == k.c("subject") else "counter", quiet=color != k.c("subject"))
    if ct.get("label"):
        S = 78 * (0.85 if k.vertical else 1)
        glow = {"color": k.pal["ground"], "radius": 7, "intensity": 3.0}
        yb = k.hu * (0.77 if not k.vertical else 0.76)
        k.text("display", str(ct["label"]), yb, x=left_x(k) * 0.9, size=S, align="left", t=t_text, reveal="rise", dur=1.0, exit_t=end, maxw=0.8, z=0,
               base="map-label", shadow={}, glow=glow, color=k.pal["ink"])
    if freeze_at is None:
        k.camera_move(0.8, end, k.mo.get("push", 0.05))
        k.orbit(ct.get("orbit"), 0.8, end)
    elif ct.get("orbit"):
        raise KitError("orbit is for a map that holds on screen; a map window freezes its map")
    k.meta["honesty"]["borders"] = "Natural Earth admin-0 boundaries as drawn by Natural Earth (public domain); check any border the story depends on"
    return end


def c_globe_zoom(k, ct):
    map_ground(k)
    dest = need(ct, "to")
    if isinstance(dest, str):
        try:
            r = geodata.place(dest, ct.get("country"))
        except (geodata.GeodataError, geodata.Ambiguous) as e:
            raise KitError(f"globe_zoom `to` {dest!r}: {e}")
        k.meta.setdefault("geodata_places", []).append(r)
        to = {"name": r["name"], "lon": r["lon"], "lat": r["lat"]}
    else:
        if not all(key in dest for key in ("name", "lon", "lat")):
            raise KitError("globe_zoom `to` needs name, lon and lat (or a place name Natural Earth can resolve)")
        to = {"name": dest["name"], "lon": float(dest["lon"]), "lat": float(dest["lat"])}
    k.meta["honesty"]["places"] = [{"name": to["name"], "lon": to["lon"], "lat": to["lat"], "source": "content" if not isinstance(dest, str) else "natural-earth populated places"}]
    span = float(ct.get("region_span_deg", 24.0))
    if not 0.3 <= span <= 120:
        raise KitError("region_span_deg is the degrees visible across the frame's long side at the end of the zoom: 0.3 to 120")
    frm = ct.get("from") or [to["lon"] - 40, clamp(to["lat"] * 0.5, -30, 30), 1.0]     # land in view from the first frame
    fz = float(frm[2]) if len(frm) > 2 else 1.0
    pad = (0.2, 0.2, 0.24, 0.3 if not k.vertical else 0.34)
    # the zoom honours region_span_deg: the frame's long side shows that many degrees (of longitude at the place's latitude), then the view
    # is shifted so the place sits in the padded box (room for its label)
    kk = max(0.2, math.cos(math.radians(to["lat"])))
    ppd = (k.W / (span * kk)) if not k.vertical else (k.H / span)
    zoom = clamp(ppd * 100.0 / k.H, 0.45, 400.0)
    ppd = k.H * zoom / 100.0
    sx_, sy_ = (pad[0] + (1 - pad[0] - pad[1]) / 2) - 0.5, (pad[2] + (1 - pad[2] - pad[3]) / 2) - 0.5
    view = [round(((to["lon"] - sx_ * k.W / (kk * ppd) + 180) % 360) - 180, 4), round(clamp(to["lat"] + sy_ * k.H / ppd, -80, 80), 4), round(zoom, 4)]
    sl, sa = k.W / (kk * ppd), k.H / ppd
    scale = geo_scale(sl, sa)                       # 110m for world and continent views, 50m for regional ones
    explicit_none = "highlight" in ct and not ct["highlight"]
    zg_end = view[2] / (0.45 * math.pi / 1.8)        # ortho: R = 0.45*H*z, R*pi/180 px per degree; equirect: ppd = H*z/100
    t_rot, t_x, x_dur = 4.4, 3.5, 1.5
    pal, m = k.pal, k.st["map"]
    hl = ct.get("highlight") or []
    # regional relief (or flat) underneath, revealed as the globe fades
    base = map_base(k, view, scale, sl, sa, t_x, x_dur, tilt=True, borders=not explicit_none)
    admin = []
    if hl:
        region_layer(k, view, scale, hl, k.c("subject"), t_x + x_dur + 0.2, 1.8, None, base="highlight")
    t_mark = t_x + x_dur + (2.6 if hl else 0.6)
    map_markers(k, view, [(to["lon"], to["lat"])], k.c("accent") if k.light_ground else k.c("subject"), t_mark)
    # the globe
    sources = countries_path(k, ("10m" if _has_scale("10m") and zg_end > 6 else "50m") if zg_end > 1.8 else "110m")     # a globe that ends regional needs the finer coastline
    G = {"type": "geo", "projection": "ortho", "geojson": sources, "view": [frm[0], frm[1], fz], "z": 1,
         "sphere": {"fill": pal["water"] if m.get("base") in ("flat", "paper") else mix(pal["water"], pal["ground"], 0.2), "stroke": alpha(k.pal["ink"], 0.5), "width": 2},
         "fill": mix(pal["land"], pal["ground"], 0.1),
         "stroke": mix(pal["land"], pal["ground"], 0.1) if explicit_none else alpha(pal["ink"] if k.light_ground else "#ffffff", 0.3),
         "graticule": {"step": 15, "color": alpha(pal["ink"] if k.light_ground else "#ffffff", 0.12), "width": 1},
         "animate": {"cx": [{"f": 0, "v": frm[0]}, {"f": k.f(t_rot), "v": to["lon"], "ease": "inOutCubic"}],
                     "cy": [{"f": 0, "v": frm[1]}, {"f": k.f(t_rot), "v": to["lat"], "ease": "inOutCubic"}],
                     "zoom": [{"f": 0, "v": fz}, {"f": k.f(t_rot), "v": round(zg_end, 3), "ease": "inOutCubic"}],
                     "opacity": [{"f": 0, "v": 0}, {"f": k.f(0.7), "v": 1, "ease": "outCubic"}, {"f": k.f(t_x), "v": 1}, {"f": k.f(t_x + x_dur), "v": 0, "ease": "inOutCubic"}]}}
    if m.get("glow"):
        G["effects"] = {"glow": {"color": k.c("subject"), "radius": 26, "intensity": 0.7}}
    k.add(G, "globe")
    # the name sits next to its marker, after the marker lands
    t_text = t_mark + 0.8
    ls = label_style(k)
    bx, _ = place_label_boxes(k, view, [{"lon": to["lon"], "lat": to["lat"], "label": to["name"], "sub": None, "side": "right"}], ls, 1 + k.mo.get("push", 0.05), (), 1.5)
    emit_place_label(k, {"label": to["name"], "sub": None}, bx[0], ls, t_text, label_halo(k))
    hold = float(ct.get("hold_s", 3.0))
    end = t_text + 1.0 + hold + 0.7
    for L in k.layers:
        if L["type"] == "text":
            L.setdefault("animate", {})["fade"] = [{"f": k.f(end) - k.f(0.55), "v": 1}, {"f": k.f(end), "v": 0}]
    k.camera_move(t_x + x_dur, end, k.mo.get("push", 0.05))
    k.orbit(ct.get("orbit"), t_x + x_dur, end)
    k.meta["globe"] = {"from": frm, "to": to, "region_view": view, "region_span_deg": span, "visible_span_deg": round(sl if not k.vertical else sa, 3),
                       "highlight": "none (explicit empty list)" if explicit_none else (hl or "unset")}
    k.meta["preview_t"] = [1.0, 2.6, t_x + 0.75, t_mark + 0.5, t_text + 1.2, end - 1.0]
    return end


def c_map_window(k, ct):
    inner = need(ct, "map", dict)
    wk = ct.get("window", "circle")
    if wk not in ("circle", "rounded"):
        raise KitError("window must be circle or rounded")
    rect = ct.get("window_rect") or [0.22, 0.2, 0.56, 0.5]
    rx, ry, rw, rh = (float(v) for v in rect)
    if "places" in inner:
        end0 = c_route_map(k, inner, freeze_at=True)
        t_still = (k.meta["timeline"]["hold"])
    elif "regions" in inner:
        end0 = c_region_highlight(k, inner, freeze_at=True)
        t_still = end0 - 3.9
    else:
        raise KitError("map needs places (a route map) or regions (a region highlight)")
    t_open = float(ct.get("open_at_s", t_still + 0.6))
    if ct.get("handoff") is not None and ct["handoff"] is not False:
        return map_handoff(k, ct, t_open)
    t_close = float(ct.get("close_at_s", t_open + 4.5))
    if t_close <= t_open + 1.0:
        raise KitError("close_at_s must be at least 1 s after open_at_s")
    end = t_close + 2.4
    # the window rect in frame units (a circle is the largest circle inside the rect)
    px, py, pw, ph = rx * k.wu, ry * k.hu, rw * k.wu, rh * k.hu
    if wk == "circle":
        s = min(pw, ph)
        px, py, pw, ph = px + (pw - s) / 2, py + (ph - s) / 2, s, s
    radius = (min(pw, ph) / 2) if wk == "circle" else 54
    e_in, e_out = k.ez("enter"), k.ez("exit")
    keys = [{"f": 0, "v": 0.001}, {"f": k.f(t_open), "v": 0.001}, {"f": k.f(t_open + 0.9), "v": 1.0, "ease": e_in},
            {"f": k.f(t_close), "v": 1.0}, {"f": k.f(t_close + 0.8), "v": 0.001, "ease": e_out}]
    R = [round(k.fx(px), 5), round(k.fy(py), 5), round(k.fx(pw), 5), round(k.fy(ph), 5)]
    k.add({"type": "rect", "rect": R, "stroke": alpha(k.pal["ink"], 0.9), "strokeWidth": 4, "radius": radius, "z": 1,
           "effects": k.shadow(26, 6, 0.45), "animate": {"scale": keys}, "sfx": {"cue": "none"}}, "window-rim")
    k.meta["window"] = {"kind": wk, "rect": R, "radius": radius, "open_at_s": t_open, "close_at_s": t_close,
                        "matte": {"size": [k.W, k.H], "fps": k.fps, "frames": k.f(end), "background": "#000000", "safe": 0.9,
                                  "layers": [{"id": "hole", "type": "rect", "rect": R, "color": "#ffffff", "radius": radius, "z": 0,
                                              "animate": {"scale": keys}}]}}
    k.meta["note"] = "the movie carries a transparent hole where the window is open; put the footage on the track below"
    return end


HANDOFF_EASE = "bezier(0.45,0,0.35,1)"  # an iris that eases in and out; the style's `enter` curve front-loads it


def map_handoff(k, ct, t_open):
    """Open an iris on the verified footage location's marker, optionally closing it back to the map."""
    h = ct["handoff"]
    if h is True:
        h = {}
    if not isinstance(h, dict):
        raise KitError("handoff must be true or an object")
    places = k.meta["honesty"].get("places")
    if not places:
        raise KitError("handoff needs a route map (places): the window opens on one of its places")

    footage = ct.get("footage_place")
    if "footage_place" not in ct:
        # Older graphics specs may be rendered again, with their original marker selection and no place claim.
        anchor = h.get("anchor")
        name = None
        if isinstance(anchor, (list, tuple)) and len(anchor) == 2:
            lon, lat = map(float, anchor)
        else:
            point = places[-1] if anchor is None else next((p for p in places if p["name"] == anchor), None)
            if point is None:
                raise KitError(f"handoff anchor {anchor!r} is not one of the map's places")
            lon, lat, name = point["lon"], point["lat"], point["name"]
        k.warnings.append("handoff: legacy overlay has no verified footage place; attach footage_place before editorial use")
    else:
        if not isinstance(footage, dict) or any(not isinstance(footage.get(key), str) or not footage[key].strip()
                                                for key in ("name", "evidence")):
            raise KitError("handoff needs footage_place: {name, evidence} identifying where the footage was filmed and how it was verified")
        name = footage["name"]
        anchor = h.get("anchor", name)
        if isinstance(anchor, (list, tuple)):
            found = [p for p in places if [p["lon"], p["lat"]] == list(anchor)]
        else:
            found = [p for p in places if p["name"] == anchor]
        if not found:
            raise KitError(f"handoff anchor {anchor!r} is not one of the map's places")
        matches = {(p["lon"], p["lat"]) for p in found if p["name"] == name}
        if len(matches) != 1:
            raise KitError(f"handoff footage_place {name!r} must match one unambiguous map marker at anchor {anchor!r}")
        lon, lat = matches.pop()
    view = k.meta.get("view")
    if not view:
        raise KitError("handoff needs the map's view (route_map)")
    fx, fy = Proj(view, k.W, k.H).pt(lon, lat)
    if not (0.02 < fx < 0.98 and 0.02 < fy < 0.98):
        raise KitError(f"handoff anchor falls outside the map frame ({fx:.2f}, {fy:.2f})")
    if not math.isfinite(t_open) or t_open < 0:
        raise KitError("handoff open_at_s must be a nonnegative time")
    grow = h.get("grow_s", 1.5)
    if type(grow) not in (int, float) or not math.isfinite(grow) or grow < 0.6:
        raise KitError("handoff grow_s must be at least 0.6 s: a faster iris reads as a wipe, not an arrival")
    r0 = float(h.get("start_radius", 0.05)) * k.hu
    ax, ay = fx * k.wu, fy * k.hu
    drift = h.get("drift_px", [0, 0])
    if not (isinstance(drift, (list, tuple)) and len(drift) == 2 and
            all(type(v) in (int, float) and abs(v) <= 80 for v in drift)):
        raise KitError("handoff drift_px is [dx, dy] in px at 1080p, each at most 80")
    far = max(math.hypot(x - cx, y - cy)
              for x, y in ((ax, ay), (ax - drift[0], ay - drift[1]))
              for cx in (0, k.wu) for cy in (0, k.hu))
    R = far * 1.04
    s0 = max(r0 / R, 0.001)
    t_end_grow = t_open + grow
    t_close = ct.get("close_at_s") if footage else None
    if t_close is not None:
        if type(t_close) not in (int, float) or not math.isfinite(t_close) or t_close < t_end_grow + 0.5:
            raise KitError("handoff close_at_s must be at least 0.5 s after the iris is fully open")
        t_closed = t_close + grow
    e_in = h.get("ease") or HANDOFF_EASE
    if not isinstance(e_in, str) or not e_in.startswith(("bezier(", "in", "out", "linear")):
        raise KitError(f"handoff ease {e_in!r} is not an easing name or bezier(x1,y1,x2,y2)")
    keys = [{"f": 0, "v": 0.001}, {"f": k.f(t_open), "v": 0.001}, {"f": k.f(t_open) + 1, "v": s0, "ease": "linear"},
            {"f": k.f(t_end_grow), "v": 1.0, "ease": e_in}]
    rect = [round(k.fx(ax - R), 5), round(k.fy(ay - R), 5), round(k.fx(2 * R), 5), round(k.fy(2 * R), 5)]
    shown = [{"f": 0, "v": 0}, {"f": k.f(t_open), "v": 0}, {"f": k.f(t_open) + 1, "v": 1}]      # nothing at all before the window opens
    if t_close is not None:
        keys += [{"f": k.f(t_close), "v": 1.0}, {"f": k.f(t_closed) - 1, "v": s0, "ease": HANDOFF_EASE},
                 {"f": k.f(t_closed), "v": 0.001}]
        shown += [{"f": k.f(t_closed) - 1, "v": 1}, {"f": k.f(t_closed), "v": 0}]
    # the map's text goes before the iris does
    out_s = float(h.get("labels_out_s", 0.5))
    if out_s < 0 or out_s > max(t_open - 0.5, 0):
        raise KitError(f"handoff labels_out_s must be between 0 and open_at_s - 0.5 ({max(t_open - 0.5, 0):g} s), not {out_s:g}")
    end = t_end_grow + 0.5 if t_close is None else t_closed + out_s + 1.0
    faded = []
    if out_s > 0:
        f1 = k.f(t_open)
        f0 = f1 - k.f(out_s)
        for L in k.layers:
            if L["type"] != "text":
                continue
            fade = L.setdefault("animate", {}).setdefault("fade", [])
            if any(q["f"] >= f0 for q in fade):
                fade[:] = [q for q in fade if q["f"] < f0]       # the exit it was given for the end of the clip comes later than this one
            fade.append({"f": f0, "v": 1.0})
            fade.append({"f": f1, "v": 0.0, "ease": "inOutCubic"})
            if t_close is not None:
                fade += [{"f": k.f(t_closed), "v": 0.0},
                         {"f": k.f(t_closed + out_s), "v": 1.0, "ease": "inOutCubic"}]
            faded.append(L.get("id"))
        revealing = sorted({L.get("id") for L in k.layers if L["type"] == "text" and life._arrived_frame(L) > f0})
        if revealing:
            k.warnings.append(f"handoff: labels_out_s {out_s:g} starts the labels' fade at {f0 / k.fps:.2f} s, before {', '.join(revealing)} "
                              f"finish revealing; shorten labels_out_s or open the window later")
        for L in k.layers:                      # region names are drawn inside the highlight's geo layer: they get the same exit
            labels = L.get("areaLabels") or []
            for al in list(labels):
                al["out"], al["outDur"] = f0, f1 - f0
                faded.append(f"{L.get('id')}:{al.get('text')}")
                if t_close is not None:
                    labels.append({key: value for key, value in al.items() if key not in ("out", "outDur")}
                                  | {"f": k.f(t_closed), "dur": k.f(out_s)})
    # a slow slide of the whole map; the hole's centre moves with it so the iris stays on the marker
    hole_anim = {"scale": keys, "opacity": shown}
    if any(drift):
        f_a, f_b = max(k.f(t_open) - k.f(0.5), 0), k.f(t_end_grow) + k.f(0.5)
        for axis, dv in (("x", drift[0]), ("y", drift[1])):
            if dv:
                # The camera moves right/down; the rect's x/y move the picture right/down.
                k.cam.setdefault(axis, [{"f": 0, "v": 0}])
                k.cam[axis] += [{"f": f_a, "v": 0}, {"f": f_b, "v": round(float(dv), 3), "ease": "linear"}]
                hole_anim[axis] = [{"f": 0, "v": 0}, {"f": f_a, "v": 0}, {"f": f_b, "v": round(-float(dv), 3), "ease": "linear"}]
    rim = bool(h.get("rim", False))
    if rim:
        k.add({"type": "rect", "rect": rect, "stroke": alpha(k.pal["ink"], 0.85), "strokeWidth": 3, "radius": R, "z": 1,
               "effects": k.shadow(18, 4, 0.35), "animate": {"scale": keys, "opacity": shown}, "sfx": {"cue": "none"}}, "window-rim")
    feather = float(h.get("feather_px", 14))
    k.meta["window"] = {"kind": "handoff", "shape": "circle", "anchor": {"place": name, "lon": lon, "lat": lat, "frame": [round(fx, 4), round(fy, 4)]},
                        "footage_place": {"name": name, "evidence": footage["evidence"].strip()} if footage else None,
                        "open_at_s": t_open, "full_at_s": round(t_end_grow, 3), "grow_s": grow, "feather_px": feather,
                        "start_radius_px": round(r0 * k.unit, 1), "rect": rect,
                        "matte": {"size": [k.W, k.H], "fps": k.fps, "frames": k.f(end), "background": "#000000", "safe": 0.9,
                                  "layers": [{"id": "hole", "type": "rect", "rect": rect, "color": "#ffffff", "radius": R, "z": 0,
                                              "animate": hole_anim}]}}
    k.meta["window"].update({"rim": rim, "labels_faded": faded, "labels_out_s": out_s, "drift_px": [float(v) for v in drift]})
    k.meta["note"] = ("handoff: the movie is the map with a hole that grows from the place's marker until the frame is footage; put the place's "
                      "footage on the track below, starting at the first frame of the hole; nothing of the map remains after full_at_s")
    k.meta["timeline"]["handoff_open"] = round(t_open, 2)
    k.meta["timeline"]["handoff_full"] = round(t_end_grow, 2)
    if t_close is not None:
        k.meta["window"].update({"close_at_s": t_close, "closed_at_s": round(t_closed, 3)})
        k.meta["note"] = ("handoff: put the verified place's footage on the track below from open_at_s to closed_at_s; "
                          "the iris opens to full footage and closes back to the map on the same marker")
    return end


# ====================================================================== components: subject-aware photographs
# share of a type_behind title that must stay in front of the cut-out (refused below MIN, warned below WARN);
# the thresholds live in motion_lifecycle.py, and a vertical frame has its own, higher pair (#50)
READABLE_MIN, READABLE_WARN = life.BEHIND_READABLE["horizontal"]
READABLE_MIN_VERTICAL, READABLE_WARN_VERTICAL = life.BEHIND_READABLE["vertical"]
HIDDEN_AIM = 0.3         # the share hidden behind the subject that placement aims for: clearly behind, still readable
CUTOUT_WINDOW = 1.1      # the cut-out's image window is this much larger than the frame, so its parallax offset never clips it


def _sm():
    import subject_mask
    return subject_mask


def subject_source(k, ct):
    """(report, photo, cutout) from content: `subject` (a subject_mask.py report), `cutout` (supplied, same size as
    `image`), or Apple Vision on `image` now. Refusals and missing tools become KitError."""
    sm = _sm()
    try:
        if ct.get("subject"):
            p = Path(ct["subject"]).expanduser()
            try:
                rep = json.loads(p.read_text())
            except (OSError, ValueError) as e:
                raise KitError(f"cannot read subject report {p}: {e}")
            if rep.get("refused"):
                raise KitError(f"refused: the subject report says {rep['refused']}")
            if ct.get("image"):                    # a stale report must not put another photograph on screen
                img = Path(ct["image"]).expanduser()
                if not img.is_file():
                    raise KitError(f"image not found: {img}")
                sha, src = rep.get("source_sha256"), rep.get("source_image")
                if sha:
                    if hashlib.sha256(img.read_bytes()).hexdigest() != sha:
                        raise KitError(f"refused: the subject report {p} was made from another image ({src}), not {img}")
                elif not src or Path(src).expanduser().resolve() != img.resolve():
                    raise KitError(f"refused: the subject report {p} does not name {img} as its source")
            photo, cut = rep.get("photo") or p.parent / "photo.jpg", rep.get("cutout") or p.parent / "cutout.png"
            if not (Path(photo).is_file() and Path(cut).is_file()):
                raise KitError(f"subject report {p}: its photograph and cut-out are missing (expected beside it)")
            sm.quality(rep)
        elif ct.get("cutout"):
            photo, cut = need(ct, "image", str), ct["cutout"]
            rep = sm.supplied(cut, photo)
        else:
            rep = sm.isolate(need(ct, "image", str), person=bool(ct.get("person")))
            photo, cut = rep["photo"], rep["cutout"]
    except sm.SubjectRefused as e:
        raise KitError(f"refused: {e}") from None
    except sm.SubjectError as e:
        raise KitError(str(e)) from None
    except SystemExit as e:                       # swiftc missing: swift_tools explains what to install
        raise KitError(str(e)) from None
    return rep, photo, cut


def subject_assets(k, photo, cut):
    """Copies of the photograph and its cut-out in OUT/assets, at one identical pixel size (they must register)."""
    photo, cut = Path(photo).expanduser(), Path(cut).expanduser()
    for p in (photo, cut):
        if not p.is_file():
            raise KitError(f"image not found: {p}")
    try:
        (w, h), pw = _sm().image_size(cut), _sm().image_size(photo)
    except _sm().SubjectError as e:
        raise KitError(str(e)) from None
    if tuple(pw) != (w, h):
        raise KitError(f"the cut-out ({w}x{h}) and the photograph ({pw[0]}x{pw[1]}) differ in size: they must register exactly")
    out_dir = k.out / "assets"
    out_dir.mkdir(parents=True, exist_ok=True)
    scale = min(1.0, 2560 / max(w, h))
    tw, th = (max(2, int(round(w * scale))), max(2, int(round(h * scale)))) if scale < 1 else (w, h)
    names = []
    for src, tag in ((photo, "photo"), (cut, "cutout")):
        hsh = hashlib.sha1(src.read_bytes()).hexdigest()[:10]
        keep = scale == 1 and (src.suffix.lower() == ".png" if tag == "cutout" else src.suffix.lower() in (".jpg", ".jpeg", ".png"))
        ext = src.suffix.lower() if keep else (".png" if tag == "cutout" else ".jpg")
        dest = out_dir / f"{tag}-{src.stem[:24]}-{hsh}{ext}"
        if not dest.is_file():
            if keep:
                shutil.copyfile(src, dest)
            else:
                vf = f"scale={tw}:{th}:flags=lanczos" + (",format=rgba" if tag == "cutout" else "")
                ff("-i", src, "-vf", vf, "-frames:v", "1", *(["-q:v", "2"] if ext == ".jpg" else []), dest)
        k.meta.setdefault("assets", []).append({"role": tag, "source": str(src), "copy": f"assets/{dest.name}", "size": [tw, th]})
        names.append(f"assets/{dest.name}")
    return names[0], names[1], tw, th


class Cover:
    """The image-layer geometry: the picture fills the frame (cover) and scales about the frame centre; a cut-out may
    also be offset (units). Frame positions are in units (1080 short side), image positions are fractions."""

    def __init__(self, k, iw, ih):
        self.wu, self.hu, self.iw, self.ih = k.wu, k.hu, iw, ih
        self.s0 = max(k.wu / iw, k.hu / ih)

    def to_frame(self, fx, fy, s=1.0, off=(0.0, 0.0)):
        return (self.wu / 2 + off[0] + (fx - 0.5) * self.iw * self.s0 * s, self.hu / 2 + off[1] + (fy - 0.5) * self.ih * self.s0 * s)

    def to_image(self, x, y, s=1.0, off=(0.0, 0.0)):
        return (0.5 + (x - self.wu / 2 - off[0]) / (self.iw * self.s0 * s), 0.5 + (y - self.hu / 2 - off[1]) / (self.ih * self.s0 * s))

    def rect(self, box, scales=(1.0,), pad=0.0):
        """A box [x, y, w, h] (image fractions) as a frame rect (x0, y0, x1, y1) in units, padded by a share of its size,
        the union over the given background scales."""
        x, y, w, h = box[:4]
        x, y, w, h = x - w * pad, y - h * pad, w * (1 + 2 * pad), h * (1 + 2 * pad)
        pts = [self.to_frame(px, py, s) for s in scales for px, py in ((x, y), (x + w, y + h))]
        return (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))


def subject_faces(ct, rep):
    """Face boxes (image fractions): content `faces`, the faces of a vision_dense.swift detections file (`detections`,
    the reframe input), and the faces the subject helper found. Boxes are evidence of where faces are, never of who."""
    faces, src = [], []
    declared_none = ct.get("faces") == "none"
    for f in ([] if declared_none else ct.get("faces") or []):
        if not (isinstance(f, (list, tuple)) and len(f) >= 4 and all(isinstance(v, (int, float)) for v in f[:4])):
            raise KitError("faces must be [[x, y, w, h], ...] fractions of the image")
        faces.append([float(v) for v in f[:4]])
    if faces:
        src.append("content")
    if ct.get("detections"):
        p = Path(ct["detections"]).expanduser()
        try:
            frames = [json.loads(line) for line in p.read_text().splitlines() if line.strip()]
        except (OSError, ValueError) as e:
            raise KitError(f"cannot read detections {p}: {e}")
        if ct.get("detections_clip"):
            frames = [f for f in frames if f.get("clip") == ct["detections_clip"]]
        if len(frames) > 1 and ct.get("detections_t") is None:
            raise KitError(f"detections {p} has {len(frames)} frames: give detections_t (the still's time in the clip, seconds) "
                           "so only that frame's faces are used")
        if frames:
            t = float(ct.get("detections_t") or 0)
            near = min(frames, key=lambda f: abs(float(f.get("t", 0)) - t))
            fs = [[float(v) for v in b[:4]] for b in near.get("faces") or []]
            if fs:
                faces += fs
                src.append("detections")
    rf = [[float(v) for v in b[:4]] for b in rep.get("faces") or []]
    if rf:
        faces += rf
        src.append("vision")
    if declared_none and not faces:
        src.append("declared-none")     # an object subject (a building, a ship): no face region is assumed. Detected faces still count.
    return faces, src


def parallax_pivot(rep, faces):
    """Where the cut-out is pinned to its photograph (image fractions): the largest face, else the upper subject."""
    if faces:
        x, y, w, h = max(faces, key=lambda b: b[2] * b[3])
        return x + w / 2, y + h / 2
    x, y, w, h = rep["bbox"]
    return x + w / 2, y + h * 0.2


def parallax_plan(k, ct, rep, faces, iw, ih, depth_default, push_default):
    """The 2.5D move: the photograph pushes `push`, the cut-out scales `depth` more about the pivot (the largest face,
    else the upper subject), offset so the pivot stays where the photograph has it. transforms: the cut-out's
    (photo scale, cut-out scale, offset in units) at the start and the end, for occlusion checks."""
    cov = Cover(k, iw, ih)
    depth = clamp(float(ct.get("depth", depth_default)), 0.0, 0.08)
    push = clamp(float(ct.get("push", push_default)), 0.0, 0.10)
    piv = parallax_pivot(rep, faces)
    px, py = cov.to_frame(*piv)
    sb1, sc1 = 1.0 + push, 1.0 + push + depth
    off1 = ((px - k.wu / 2) * (sb1 - sc1), (py - k.hu / 2) * (sb1 - sc1))
    return {"cov": cov, "depth": depth, "push": push, "pivot": piv, "transforms": [(1.0, 1.0, (0.0, 0.0)), (sb1, sc1, off1)]}


def depth_layers(k, plan, photo_a, cut_a, end, text_between=None):
    """Background photograph, optional text layers (callables), the cut-out on top, moving by the plan."""
    sb1, sc1, off1 = plan["transforms"][1]
    f0, f1 = 0, k.f(end)
    ease = "inOutCubic"
    k.add({"type": "image", "image": photo_a, "rect": [0, 0, 1, 1], "z": 1, "sfx": {"cue": "none"},
           "animate": {"scale": [{"f": f0, "v": 1.0}, {"f": f1, "v": round(sb1, 4), "ease": ease}]}}, "photo")
    for fn in text_between or []:
        fn()
    g = CUTOUT_WINDOW
    m = (g - 1) / 2
    k.add({"type": "image", "image": cut_a, "rect": [-m, -m, g, g], "z": 1, "sfx": {"cue": "none"},
           "effects": {"shadow": {"blur": 22, "offset": [0, 6], "opacity": 0.3, "color": "#000000"}},
           # an image layer's x/y moves the picture inside its fixed window (the renderer used to apply it twice)
           "animate": {"scale": [{"f": f0, "v": round(1 / g, 5)}, {"f": f1, "v": round(sc1 / g, 5), "ease": ease}],
                       "x": [{"f": f0, "v": 0}, {"f": f1, "v": round(off1[0], 3), "ease": ease}],
                       "y": [{"f": f0, "v": 0}, {"f": f1, "v": round(off1[1], 3), "ease": ease}]}}, "cutout")
    k.meta["parallax"] = {"pivot": [round(v, 4) for v in plan["pivot"]], "photo_scale": [1.0, round(sb1, 4)],
                          "cutout_scale": [1.0, round(sc1, 4)], "depth": round(plan["depth"], 4)}


def subject_honesty(k, rep, faces, face_src):
    h = {"mask_source": rep["source"], "coverage": rep["coverage"], "bbox": rep["bbox"], "edge_ratio": rep.get("edge_ratio"),
         "fine_edge_risk": bool(rep.get("fine_edge_risk")), "quality": rep.get("quality"),
         "faces": len(faces), "face_source": face_src or None}
    if rep.get("report"):
        h["report"] = rep["report"]
    k.meta["honesty"]["subject"] = h
    k.warnings += [w for w in rep.get("warnings") or [] if w not in k.warnings]
    return h


def _hidden_share(cov, alpha, rects, transforms, step):
    """Share of sample points over the rects (units) that the cut-out hides (alpha >= 0.5) in any of the transforms."""
    tot = hid = 0
    for x0, y0, x1, y1 in rects:
        nx, ny = max(2, int((x1 - x0) / step)), max(2, int((y1 - y0) / step))
        for j in range(ny):
            y = y0 + (j + 0.5) * (y1 - y0) / ny
            for i in range(nx):
                x = x0 + (i + 0.5) * (x1 - x0) / nx
                tot += 1
                if any(alpha.at(*cov.to_image(x, y, sc, off)) >= 0.5 for _, sc, off in transforms):
                    hid += 1
    return hid / tot if tot else 0.0


def _intersects(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def text_block_rects(k, lines, font, size, track, upper, x, yc, align, lead):
    """Glyph rects (units) of a centred-at-yc text block: cap height of each line, measured width."""
    lh = size * lead
    top = yc - len(lines) * lh / 2
    rects = []
    for i, s in enumerate(lines):
        w = est_width(s, font, size, track, upper)
        x0 = x if align == "left" else (x - w if align == "right" else x - w / 2)
        cy = top + (i + 0.5) * lh
        ch = size * (0.72 if upper else 0.8)
        rects.append((x0, cy - ch / 2, x0 + w, cy + ch / 2))
    return rects


def place_behind(k, ct, cov, alpha, transforms, face_zones, lines, font, size, track, upper, lead):
    """The text block position: overlapping the subject (about HIDDEN_AIM of it behind the cut-out), never over a face
    zone, at least READABLE_MIN readable (READABLE_MIN_VERTICAL in a vertical frame). Returns (x, yc, align, readable,
    rects) or raises KitError with the reason."""
    need_readable = life.behind_readable(k.vertical)["min"]
    margin = left_x(k)
    xs = {"left": margin, "center": k.wu / 2, "right": k.wu - margin}
    aligns = [ct["align"]] if ct.get("align") in xs else ["center", "left", "right"]
    if ct.get("align") not in (None, "auto") and ct.get("align") not in xs:
        raise KitError("align must be auto, center, left or right")
    bh = len(lines) * size * lead
    lo, hi = 0.07 * k.hu + bh / 2, 0.93 * k.hu - bh / 2
    if "text_y" in ct:
        ys = [clamp(float(ct["text_y"]), 0.0, 1.0) * k.hu]
    else:
        band = {"upper": (0.0, 0.4), "middle": (0.3, 0.7), "lower": (0.6, 1.0)}.get(ct.get("position", "auto"), (0.0, 1.0))
        a, b = max(lo, band[0] * k.hu), min(hi, band[1] * k.hu)
        ys = [a + (b - a) * i / 24 for i in range(25)] if b > a else [(lo + hi) / 2]
    step = max(4.0, size / 14)
    best, why = None, {"face": 0, "readable": 0, "best_readable": 0.0}
    for al in aligns:
        for yc in ys:
            rects = text_block_rects(k, lines, font, size, track, upper, xs[al], yc, al, lead)
            if any(_intersects(r, z) for r in rects for z in face_zones):
                why["face"] += 1
                continue
            readable = 1 - _hidden_share(cov, alpha, rects, transforms, step)
            why["best_readable"] = max(why["best_readable"], readable)
            if readable < need_readable:
                why["readable"] += 1
                continue
            score = -abs((1 - readable) - HIDDEN_AIM) - 0.15 * abs(yc / k.hu - 0.45) - (0.0 if al == "center" else 0.03)
            if best is None or score > best[0]:
                best = (score, xs[al], yc, al, readable, rects)
    if best is None:
        if why["face"] and not why["readable"]:
            raise KitError("refused: every text position covers the face region; shorten the text or give text_y away from the face")
        raise KitError(f"refused: at most {why['best_readable']:.0%} of the text would stay readable in front of the subject "
                       f"(needs {need_readable:.0%}{' in a vertical frame' if k.vertical else ''}); shorten the text, use a position away from the subject, or a smaller subject")
    return best[1:]


def _ink_over(k, luma, cov, rects):
    vals = [luma.at(*cov.to_image((r[0] + r[2]) / 2 + (r[2] - r[0]) * dx, (r[1] + r[3]) / 2)) for r in rects for dx in (-0.4, -0.2, 0, 0.2, 0.4)]
    g = sum(vals) / len(vals) if vals else 0.5
    under = rgb_hex((g * 255,) * 3)
    pick = max((k.pal["ink"], k.pal["ground"]), key=lambda c: contrast(c, under))
    if contrast(pick, under) < 3.0:
        pick = "#ffffff" if contrast("#ffffff", under) >= contrast("#111111", under) else "#111111"
    return pick, under, round(contrast(pick, under), 2)


def c_type_behind(k, ct):
    text = need(ct, "text", str)
    rep, photo, cut = subject_source(k, ct)
    photo_a, cut_a, iw, ih = subject_assets(k, photo, cut)
    faces, face_src = subject_faces(ct, rep)
    hon = subject_honesty(k, rep, faces, face_src)
    sm = _sm()
    alpha = sm.load_grid(k.out / cut_a, "alpha")
    luma = sm.load_grid(k.out / photo_a, "luma", cols=96)
    reveal = ct.get("reveal") or k.kit("title_reveal", "mask-up")
    rv = {"mask-up": "rise", "type": "type", "tracking": "tracking", "stagger-words": "words", "hand": "rise"}
    if reveal not in rv:
        raise KitError(f"reveal must be one of {', '.join(rv)}")
    font, case, track = k.font("display"), k.tcase("display"), k.track("display")
    upper = case == "upper"
    lead = 0.98 if upper else 1.04
    S = (190 if k.vertical else 230) * float(k.kit("title_scale", 1.0))
    maxw = 0.84
    want = 3 if k.vertical else 2
    for _ in range(18):
        lines = wrap_lines(text, font, S, track, upper, maxw * k.wu)
        if len(lines) <= want and max(est_width(s, font, S, track, upper) for s in lines) <= maxw * k.wu:
            break
        S *= 0.92
    hold = k.hold_s(ct, 4.0)
    t0, dur = 0.5, 1.1
    exit_t = t0 + dur * k.tempo + hold + 0.6
    end = exit_t + 0.6
    plan = parallax_plan(k, ct, rep, faces, iw, ih, 0.025, 0.04)      # known before any layer: place the text against it
    cov, transforms, push = plan["cov"], plan["transforms"], plan["push"]
    if faces:
        zones = [cov.rect(f, (1.0, 1.0 + push), pad=0.15) for f in faces]
        hon["face_region"] = "faces (" + ", ".join(face_src) + ")"
    elif "declared-none" in face_src:
        zones = []
        hon["face_region"] = 'none: the content declares an object subject ("faces": "none") and no face was detected'
    else:
        x, y, w, h = rep["bbox"]
        zones = [cov.rect([x, y, w, h * 0.25], (1.0, 1.0 + push), pad=0.05)]
        hon["face_region"] = "assumed: the top quarter of the subject box (no face boxes given or found)"
    x, yc, al, readable, rects = place_behind(k, ct, cov, alpha, transforms, zones, lines, font, S, track, upper, lead)
    hidden = 1 - readable
    hon["readable_text_ratio"] = round(readable, 3)
    hon["text_behind_ratio"] = round(hidden, 3)
    bar = life.behind_readable(k.vertical)
    hon["readable_threshold"] = dict(bar, orientation="vertical" if k.vertical else "horizontal")
    if readable < bar["warn"]:
        k.warnings.append(f"type_behind: only {readable:.0%} of the text is readable in front of the subject"
                          + (f" (a vertical frame wants {bar['warn']:.0%})" if k.vertical else ""))
    if hidden < 0.05:
        k.warnings.append(f"type_behind: the text barely passes behind the subject ({hidden:.0%} hidden): the device will not read")
    ink, under, ratio = _ink_over(k, luma, cov, rects)
    hon["text_contrast"] = ratio
    if ratio < 3.0:
        k.warnings.append(f"type_behind: text contrast {ratio}:1 over the photograph is under 3:1")
    shade = "#000000" if lum(ink) > 0.4 else "#ffffff"

    def text_layer():
        k.text("display", text, yc, x=x, size=S, align=al, color=ink, t=t0, reveal=rv[reveal], dur=dur, exit_t=exit_t, lines=lines,
               leading=lead, maxw=maxw, base="title", tracking=track, case=case if upper else "none",
               shadow={"shadow": {"blur": 20, "offset": [0, 3], "opacity": 0.35, "color": shade}})
    depth_layers(k, plan, photo_a, cut_a, end, text_between=[text_layer])
    k.meta["text_block"] = {"align": al, "y": round(yc / k.hu, 4), "size": round(S, 1), "lines": lines}
    return end


def c_cutout_depth(k, ct):
    rep, photo, cut = subject_source(k, ct)
    photo_a, cut_a, iw, ih = subject_assets(k, photo, cut)
    faces, face_src = subject_faces(ct, rep)
    subject_honesty(k, rep, faces, face_src)
    end = k.hold_s(ct, 5.0)
    depth_layers(k, parallax_plan(k, ct, rep, faces, iw, ih, 0.04, 0.03), photo_a, cut_a, end)
    return end


# ====================================================================== components registry
# ====================================================================== kinetic words (timed to speech)
KINETIC_BOLDER = {"Cochin": "Cochin-Bold", "Didot": "Didot-Bold", "Baskerville-SemiBold": "Baskerville-Bold", "Baskerville": "Baskerville-Bold",
                  "AvenirNext-DemiBold": "AvenirNext-Heavy", "AvenirNext-Medium": "AvenirNext-Bold", "HelveticaNeue-Medium": "HelveticaNeue-Bold",
                  "Rockwell-Regular": "Rockwell-Bold", "Superclarendon-Regular": "Superclarendon-Bold", "MarkerFelt-Thin": "MarkerFelt-Wide",
                  "Georgia": "Georgia-Bold", "Palatino-Roman": "Palatino-Bold", "Avenir-Medium": "Avenir-Heavy", "GillSans-SemiBold": "GillSans-Bold"}
KINETIC_LINGER_S = 0.35       # a phrase stays this long after its last word is spoken before it starts to leave
KINETIC_GAP_S = 0.6           # a pause this long between words starts a new phrase
KINETIC_ARRIVE_F = 4          # frames a word takes to settle (it is visible from its onset frame)
SENTENCE_END = re.compile(r"[.!?;:…—]$")


def _word_rec(w, t0, t1):
    w = str(w).strip()
    t0 = float(t0)
    t1 = float(t1) if t1 is not None else t0 + 0.25
    return {"w": w, "t0": t0, "t1": max(t1, t0 + 0.04)}


def _utf8(s):
    """Token bytes joined back into characters (lone surrogate escapes from a split character become the character)."""
    try:
        return s.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    except UnicodeEncodeError:
        return s.encode("utf-8", "replace").decode("utf-8", "replace")


def words_from_transcript(path):
    """Word timings from a transcript file. Accepts {"words": [{w|word|text, t0|start, t1|end}]} (or the bare list), and
    whisper.cpp full JSON (-oj -ojf, what transcribe.py keeps in its cache): tokens are merged into words at their
    leading space and timed by the token offsets, which whisper.cpp estimates per token (approximate, not a forced
    alignment). Segment-only timing is refused: it cannot place a word."""
    try:
        # whisper.cpp splits a UTF-8 character across tokens: keep the raw bytes (surrogateescape) and join them per word
        data = json.loads(Path(path).expanduser().read_bytes().decode("utf-8", "surrogateescape"))
    except (OSError, ValueError) as e:
        raise KitError(f"cannot read transcript {path}: {e}")
    if isinstance(data, dict) and isinstance(data.get("words"), list):
        data = data["words"]
    if isinstance(data, list):
        out = []
        for x in data:
            if not isinstance(x, dict):
                raise KitError("transcript words must be {w, t0, t1} records")
            w = x.get("w", x.get("word", x.get("text")))
            t0 = x.get("t0", x.get("start"))
            if w is None or t0 is None:
                raise KitError("transcript words need w and t0")
            out.append(_word_rec(w, t0, x.get("t1", x.get("end"))))
        return out, "explicit word timings"
    if isinstance(data, dict) and isinstance(data.get("transcription"), list):
        out, cur = [], None
        has_tokens = False
        for seg in data["transcription"]:
            seg_start = len(out)
            for tok in seg.get("tokens") or []:
                txt = tok.get("text") or ""
                off = tok.get("offsets") or {}
                if txt.startswith("[_") or txt.startswith("<|") or "from" not in off:
                    continue
                has_tokens = True
                t0, t1 = off["from"] / 1000.0, off.get("to", off["from"]) / 1000.0
                if txt.startswith(" ") or cur is None:
                    if cur and cur["w"].strip():
                        out.append(cur)
                    cur = {"w": txt.strip(), "t0": t0, "t1": t1}
                else:
                    cur["w"] += txt
                    cur["t1"] = max(cur["t1"], t1)
            if cur and cur["w"].strip():
                out.append(cur)
            cur = None
            mine = out[seg_start:]
            for x in mine:
                x["w"] = _utf8(x["w"])
            said = _utf8(seg.get("text") or "").split()       # the segment's text is whole characters: trust it word for word
            if any("\ufffd" in x["w"] for x in mine) and len(said) == len(mine):
                for x, w in zip(mine, said):
                    x["w"] = w
        if not has_tokens:
            raise KitError("transcript has segment timing only; kinetic words need word timing: whisper.cpp full JSON "
                           "(-oj -ojf, the transcribe.py cache file) or an explicit words list")
        out = [_word_rec(x["w"], x["t0"], x["t1"]) for x in out if re.search(r"\w", x["w"])]
        return out, "whisper.cpp token timestamps (approximate, not forced alignment)"
    raise KitError("unknown transcript format: give {words: [...]} or whisper.cpp full JSON")


def kinetic_source(ct):
    """(words in graphic seconds, provenance). Explicit words are graphic times unless `from` is given."""
    if ct.get("transcript"):
        words, timing = words_from_transcript(ct["transcript"])
        src = str(ct["transcript"])
    elif isinstance(ct.get("words"), list) and ct["words"]:
        words, timing, src = [], "explicit word timings", "content"
        for x in ct["words"]:
            if not isinstance(x, dict) or x.get("w", x.get("word")) is None or x.get("t0") is None:
                raise KitError("words entries need {w, t0, t1}")
            words.append(_word_rec(x.get("w", x.get("word")), x["t0"], x.get("t1")))
    else:
        raise KitError("kinetic_words needs words [{w, t0, t1}] or transcript (+ from, to)")
    t_from = float(ct.get("from", 0) or 0)
    t_to = float(ct["to"]) if ct.get("to") is not None else None
    words = sorted((w for w in words if w["t0"] >= t_from - 1e-6 and (t_to is None or w["t0"] < t_to)), key=lambda w: w["t0"])
    for w in words:
        w["t0"], w["t1"] = round(w["t0"] - t_from, 4), round(min(w["t1"], t_to if t_to is not None else w["t1"]) - t_from, 4)
    if not words:
        raise KitError("no words in the chosen span")
    return words, {"source": src, "timing": timing, "from": t_from, "to": t_to}


def _display(w):
    return re.sub(r"[,.;:…]+$", "", w) or w


def _norm(w):
    return re.sub(r"[^\w']", "", w.lower())


def key_value(keys, f, dflt=1.0):
    """A keyed property at frame f, linearly interpolated (the renderer eases, but never crosses zero between keys)."""
    if not keys:
        return dflt
    if f <= keys[0]["f"]:
        return keys[0]["v"]
    for a, b in zip(keys, keys[1:]):
        if a["f"] <= f < b["f"]:
            return a["v"] + (b["v"] - a["v"]) * (f - a["f"]) / max(1e-9, b["f"] - a["f"])
    return keys[-1]["v"]


def word_visible(L, f):
    a = L.get("animate") or {}
    return key_value(a.get("opacity"), f) > 0 and key_value(a.get("fade"), f) > 0


def c_kinetic_words(k, ct):
    words, prov = kinetic_source(ct)
    cap = int(ct.get("max_on_screen", 4))
    if not 1 <= cap <= 8:
        raise KitError("max_on_screen must be 1-8")
    emph = ct.get("emphasis") or []
    emph_words = {_norm(e) for e in emph if isinstance(e, str)}
    emph_idx = {e for e in emph if isinstance(e, int)}
    kin = dict(k.kit("kinetic", {}) or {})
    font = kin.get("font") or k.font("display")
    efont = kin.get("emphasis_font") or KINETIC_BOLDER.get(font, font)
    escale = clamp(float(kin.get("emphasis_scale", 1.3)), 1.0, 1.8)
    case = k.tcase("display")
    track = k.track("display")
    V = k.vertical
    size = float(ct.get("size", 132 if V else 108))
    maxw = k.X(0.78 if V else 0.60)
    max_lines = 3 if V else 2
    pos = ct.get("position") or "auto"
    ys = {"upper": 0.30 if V else 0.28, "middle": 0.42 if V else 0.50, "lower": 0.62 if V else 0.72}
    if pos == "auto":
        pos = "middle" if V else "lower"
    if pos not in ys:
        raise KitError("position must be auto, upper, middle or lower")
    yc = k.Y(ys[pos])
    ink = k.ink
    if k.opaque:
        e_col = ensure_contrast(k.pal["subject"], k.pal["ground"], 4.5)
    else:
        e_col = ensure_contrast(mix(k.pal["subject"], "#ffffff", 0.3), "#1c1c1c", 4.5)
    e_col = kin.get("emphasis_color") and k.c(kin["emphasis_color"]) or e_col
    for i, w in enumerate(words):
        w["text"] = _display(w["w"])
        w["emph"] = _norm(w["w"]) in emph_words or i in emph_idx
        w["size"] = round(size * (escale if w["emph"] else 1.0), 1)
        w["font"] = efont if w["emph"] else font
    mets = text_metrics([{"text": w["text"], "font": w["font"], "size": w["size"], "tracking": track, "case": case} for w in words])
    for w, m in zip(words, mets):
        w["width"], w["asc"], w["desc"] = m["width"], m.get("ascent", w["size"] * 0.8), m.get("descent", w["size"] * 0.25)
    space = size * 0.3

    def lines_of(ws):
        lines, cur, cw = [], [], 0.0
        for w in ws:
            add = w["width"] + (space if cur else 0)
            if cur and cw + add > maxw:
                lines.append(cur)
                cur, cw = [w], w["width"]
            else:
                cur.append(w)
                cw += add
        if cur:
            lines.append(cur)
        return lines

    phrases, cur = [], []
    for i, w in enumerate(words):
        if cur:
            prev = cur[-1]
            brk = (len(cur) >= cap or w["t0"] - prev["t1"] >= KINETIC_GAP_S or SENTENCE_END.search(prev["w"])
                   or (prev["w"].endswith(",") and len(cur) >= 2) or len(lines_of(cur + [w])) > max_lines)
            if brk:
                phrases.append(cur)
                cur = []
        cur.append(w)
    phrases.append(cur)
    for w in words:
        if w["width"] > maxw:
            k.warnings.append(f"kinetic_words: {w['text']!r} is wider than the line ({w['width']:.0f} > {maxw:.0f} units)")
    pref = k.exit_pref if k.exit_pref not in (None, "legacy") else None
    report, short = [], []
    gone_last = 0
    for pi, ph in enumerate(phrases):
        lines = lines_of(ph)
        pitch = max(w["size"] for w in ph) * 1.12
        top = yc - pitch * (len(lines) - 1) / 2
        for li, ln in enumerate(lines):
            lw = sum(w["width"] for w in ln) + space * (len(ln) - 1)
            x = k.wu / 2 - lw / 2
            base = top + li * pitch + size * 0.3              # one baseline per line, whatever each word's size
            for w in ln:
                w["x"], w["y"] = x, base - (w["asc"] - w["desc"]) / 2
                x += w["width"] + space
        entries = []
        for w in ph:
            f0 = k.f(w["t0"])
            L = k.text("display", w["text"], w["y"], x=w["x"], size=w["size"], align="left", color=e_col if w["emph"] else ink,
                       t=w["t0"], reveal="fade", lines=[w["text"]], tracking=track, case=case, base="word", group=f"p{pi}")
            L["font"] = w["font"]
            a = {"opacity": [{"f": f0 - 1, "v": 0}, {"f": f0 + 2, "v": 1, "ease": "outCubic"}],
                 "y": [{"f": f0 - 1, "v": round(w["size"] * 0.28, 2)}, {"f": f0 + KINETIC_ARRIVE_F, "v": 0, "ease": "outCubic"}]}
            if w["emph"]:
                a["scale"] = [{"f": f0 - 1, "v": 1.25}, {"f": f0 + 6, "v": 1.0, "ease": "outBack"}]
            L["animate"] = a
            L["readGroup"] = f"p{pi}"
            w["layer"], w["f0"] = L, f0
            entries.append({"layer": L, "kind": "text", "t": w["t0"], "enter_end_f": f0 + KINETIC_ARRIVE_F})
        n = len(ph)
        nxt = k.f(phrases[pi + 1][0]["t0"]) if pi + 1 < len(phrases) else None
        lf = life.choose("fade", k.tone, "title", k.index, n, None, pref)
        exit_f = max(1, int(round(lf["exit_s"] * k.fps)))
        gap = min(int(round(0.12 * k.fps)), int(0.5 * k.fps) // max(1, n - 1)) if n > 1 else 0
        spread = gap * (n - 1)
        arrive_first, arrive_last = ph[0]["f0"] + KINETIC_ARRIVE_F, ph[-1]["f0"] + KINETIC_ARRIVE_F
        R = int(math.ceil(life.reading_time(n) * k.fps))
        x0 = max(k.f(ph[-1]["t1"] + KINETIC_LINGER_S), arrive_first + R, arrive_last + int(math.ceil(life.WORD_MIN_S * k.fps)))
        G = x0 + spread + exit_f
        squeezed = None
        if nxt is not None and G > nxt:
            G = nxt                                       # gone on the frame the next phrase's first word appears
            avail = G - arrive_last
            if avail >= 4:
                exit_f = max(2, min(exit_f, avail * 2 // 3))
                spread = min(spread, avail - exit_f)
                gap = spread // max(1, n - 1)
                lf = dict(lf, exit_s=exit_f / k.fps)
                squeezed = "exit shortened to fit before the next phrase"
            else:
                lf = life.choose("fade", k.tone, "title", k.index, n, None, "cut")
                exit_f, spread, gap = 1, 0, 0
                squeezed = "cut: the next phrase follows at once"
        for e in entries:
            e["life"] = lf
        life.choreograph(entries, G, k.fps, gap_s=gap / k.fps if n > 1 else 0.12, max_spread_s=max(spread, 0) / k.fps)
        x_start = min(min([kk["f"] for p in ("exitY", "exitOpacity", "fade") for kk in (e["layer"]["animate"].get(p) or [])[:1]] or [G])
                      for e in entries)
        held = (x_start - arrive_first) / k.fps
        rec = {"phrase": " ".join(w["text"] for w in ph), "words": n, "lines": len(lines), "t0": ph[0]["t0"], "gone_t": round(G / k.fps, 3),
               "exit": lf["exit"], "relation": lf["relation"], "held_s": round(held, 2), "needs_s": life.reading_time(n)}
        if squeezed:
            rec["note"] = squeezed
        # the audit's own measure, on this phrase alone: the phrase's reading time and each word's own minimum
        found = [x for x in life.audit({"fps": k.fps, "frames": 0, "layers": [w["layer"] for w in ph]}) if x["kind"] == "short-hold"]
        for x in found:
            short.append(dict(rec, check=x["layer"], detail=x["detail"]))
        if found:
            k.warnings.append(f"kinetic_words: \"{rec['phrase']}\": " + "; ".join(x["detail"] for x in found)
                              + " (the next phrase follows; slow the cut or lower max_on_screen)")
        for r in k._pool:
            if r["layer"] in [w["layer"] for w in ph]:
                r["exit"] = G / k.fps
        if len(lines) == 1 and n > 1:                    # one line: its scrim grows with the words instead of waiting empty
            padx = SCRIM_PAD[0]
            x0, x1 = ph[0]["x"] - padx, ph[-1]["x"] + ph[-1]["width"] + padx
            grow, prev = [], None
            for w in ph:
                frac = round(min(1.0, (w["x"] + w["width"] + padx - x0) / (x1 - x0)), 4)
                if prev is None:
                    grow.append({"f": w["f0"] - 1, "v": frac})
                else:
                    grow += [{"f": max(grow[-1]["f"], w["f0"] - 1), "v": prev}, {"f": w["f0"] + 3, "v": frac, "ease": "outCubic"}]
                prev = frac
            k.pool_reveal = getattr(k, "pool_reveal", {})
            k.pool_reveal[f"p{pi}"] = grow
        report.append(rec)
        gone_last = max(gone_last, G)
    k.meta.setdefault("lifecycle", []).append({"kind": "kinetic", "tone": k.tone, "phrases": [
        {"phrase": r["phrase"], "exit": r["exit"], "relation": r["relation"], "gone_t": r["gone_t"]} for r in report]})
    # never more than max_on_screen words at once (counted from the written keys, every frame)
    top_count = 0
    for f in range(0, gone_last + 1):
        vis = sum(1 for w in words if word_visible(w["layer"], f))
        top_count = max(top_count, vis)
    if top_count > cap:
        raise KitError(f"kinetic_words: {top_count} words on screen at once, more than max_on_screen {cap}")
    k.meta["kinetic"] = {**prov, "words": len(words), "phrases": report, "max_on_screen": cap, "max_visible": top_count,
                         "short_holds": short, "emphasis": [w["text"] for w in words if w["emph"]],
                         "onsets": [{"w": w["text"], "t0": w["t0"], "frame": w["f0"]} for w in words],
                         "layout": {"orientation": "vertical" if V else "horizontal", "position": pos, "line_width_units": round(maxw),
                                    "max_lines": max_lines, "size": size, "emphasis_scale": escale, "font": font, "emphasis_font": efont}}
    return (gone_last + 1) / k.fps


COMPONENTS = {
    "title": {"fn": c_title, "opaque": False, "job": "name the film, a part or an idea", "schema": {
        "text": "the title", "sub?": "one line under it", "reveal?": "mask-up | type | tracking | stagger-words | hand (the family's default)",
        "align?": "left | center | lower-left (the family's default)", "ornament?": "none | rule | bar | dots | scribble | double (the family's default)",
        "hold_s?": "seconds held (3.5 x the family's hold)", "position?": "auto | center | lower | upper", "bg?": "ground for an opaque card",
        "scrim?": "true (default) | false | ground (a light ground-coloured block, for light families over dark footage)"}},
    "lower_third": {"fn": c_lower_third, "opaque": False, "job": "name a person or a thing on screen", "schema": {
        "name": "the name", "role?": "the line under it", "side?": "left (default) | right", "kind?": "rule | plate (the family's default)",
        "hold_s?": "4.2"}},
    "location": {"fn": c_location, "opaque": False, "job": "say where and when a scene is", "schema": {
        "place": "the place", "date?": "a date line", "coord?": "[lon, lat] or text", "style?": "block | inline-rule | plate | stamp (the family's default)", "locator?": "true: a small globe with the place marked "
        "(coordinates from coord, else Natural Earth)", "country?": "to disambiguate the locator's place", "hold_s?": "4"}},
    "date_ticker": {"fn": c_date_ticker, "opaque": False, "job": "a running chapter clock that steps every 8-12 s", "schema": {
        "items": "[{t: seconds, text, day?: number}] (digits roll when day changes)", "label?": "DAY", "duration_s?": "last t + 6"}},
    "route_map": {"fn": c_route_map, "opaque": True, "job": "show a journey or a connection between places", "schema": {
        "places": "[{name, lon?, lat?, label?, sub?, kind?: subject|counter, country?}] coordinates from the content or Natural Earth, never invented",
        "route_kind?": "symbolic (default, dashed) | actual (needs route)", "route_style?": "dashed | solid | solid-glow | beads | double (the family's default; a symbolic route is never solid)", "route?": "[[lon, lat], ...]", "highlight?": "[country names]",
        "counter?": "[country names in the counter-party colour]", "title?": "small heading", "duration_s?": "total length", "hold_s?": "3",
        "region_label_dy?": "0: slide a highlighted region's name by a fraction of the frame height, -0.3..0.3 (positive down, negative up); warns if the name leaves the frame or lands on another label or marker"}},
    "globe_zoom": {"fn": c_globe_zoom, "opaque": True, "job": "arrive at a place from space", "schema": {
        "to": "place name (Natural Earth) or {name, lon, lat}", "from?": "[lon, lat, zoom]",
        "region_span_deg?": "24: degrees visible across the frame's long side when the zoom ends (7 = a city and its surroundings; relief softens below about 15)", "highlight?": "[names]; an explicit [] means no country fill and no border emphasis", "country?": "to disambiguate", "hold_s?": "3",
        "orbit?": "true or {deg: 8-35, delay: 0.25-0.4}: the bearing turns as the arrival push completes, labels stay upright"}},
    "region_highlight": {"fn": c_region_highlight, "opaque": True, "job": "say which countries or regions the story is about", "schema": {
        "regions": "[country names]", "counter?": "[country names]", "label?": "a line of type", "duration_s?": "total", "hold_s?": "3.2",
        "orbit?": "true or {deg: 8-35, delay: 0.25-0.4}: a delayed-bearing orbit over the push (labels stay upright)"}},
    "annotate": {"fn": c_annotate, "opaque": False, "job": "point at something in footage or a still", "schema": {
        "items": "[{kind: arrow|circle|underline|bracket|box, at: [x, y] | rect: [x, y, w, h], text?, hand?: bool, from?: [x, y]}] frame fractions",
        "gap_s?": "seconds between items (>= 1.5)", "hold_s?": "2.2"}},
    "document": {"fn": c_document, "opaque": True, "job": "show the sentence that matters in a scanned page", "schema": {
        "image": "the scan", "focus_rect": "[x, y, w, h] fractions of the image", "highlight_rects?": "[[x, y, w, h], ...]",
        "circle_rect?": "[x, y, w, h]", "label?": "typed caption"}},
    "photo_card": {"fn": c_photo_card, "opaque": True, "job": "hold one photograph", "schema": {
        "image": "path (or video)", "video?": "a clip instead of image: plays inside the card from in", "in?": "seconds into the clip (video)",
        "audio?": "video: true emits the clip's sound as a native_build role location item (muted otherwise)",
        "caption?": "text", "focus?": "[fx, fy] kept in view, or [x, y, w, h] kept whole", "from?": "auto (default: the family's list, rotated by index) | drop | slide | fade-up | tape | develop | none",
        "index?": "the card's number in the film (0, 1, 2...): drives the from:auto rotation", "hold_s?": "5.5",
        "ground?": "flat | paper", "photo_exit?": "a photo exit or relation (motion_lifecycle.py vocabulary)"}},
    "photo_stack": {"fn": c_photo_stack, "opaque": True, "job": "build a set of photographs one by one", "schema": {
        "images": "[paths or {image, focus?: [fx, fy] | [x, y, w, h] kept whole, caption?} or {video, in?, focus?, caption?, audio?} (footage in the slot)] (up to 12)",
        "layout?": "pile (alias scatter) | stack | grid | row | strip (contact strip) | fan (the family's default) | editorial (2-3: hero and supporting crops, no borders) | split (2: then and now) | scrapbook (2-5: taped prints and a note) | polaroid-row (2-5: polaroids with caption cards) | comic (2-6: a comic page; images may carry caption, balloon {text, at: [x, y] the speaker in panel fractions} and sfx)",
        "gutter?": "comic: 12-48 units between panels (26)",
        "from?": "pile only: auto | drop | slide | fade-up | tape | develop", "order?": "[indices]", "focus?": "index to lift at the end (pile, grid...)",
        "caption?": "editorial: one line in the negative space", "labels?": "split: [then, now] (else the images' captions)", "note?": "scrapbook: a handwritten note",
        "ground?": "flat | paper (editorial defaults to flat)", "photo_exit?": "a photo exit or relation (motion_lifecycle.py vocabulary)",
        "gap_s?": "seconds between arrivals (1.5-3)"}},
    "map_window": {"fn": c_map_window, "opaque": True, "job": "open a window in a map onto the footage below", "schema": {
        "map": "route_map content (places) or region_highlight content (regions)", "window?": "circle | rounded", "window_rect?": "[x, y, w, h] fractions",
        "open_at_s?": "after the map has revealed", "close_at_s?": "plain window: open + 4.5; handoff: optional return starting at least 0.5 s after full coverage",
        "footage_place?": "{name, evidence} required for handoff: verified filming location and a reference to the verification",
        "handoff?": "true | {anchor?: place name or [lon, lat] on the named footage marker (default: footage_place.name), grow_s?: 1.5, start_radius?: 0.05, "
                    "feather_px?: 14, ease?: bezier(0.45,0,0.35,1)}: a circle expands from the verified marker until the frame is footage"}},
    "chapter": {"fn": c_chapter, "opaque": True, "job": "start a part of the film", "schema": {
        "title": "text", "number?": "1 or '01'", "sub?": "one line", "duration_s?": "6"}},
    "type_behind": {"fn": c_type_behind, "opaque": True, "job": "set a title behind the subject of a photograph", "schema": {
        "text": "the title (short: two lines at most, three vertical)", "image": "the photograph (Apple Vision isolates its subject unless subject or cutout is given)",
        "subject?": "a subject_mask.py report (photo + cut-out + measurements)", "cutout?": "an RGBA cut-out of image, same pixel size (mask source: supplied)",
        "faces?": "[[x, y, w, h], ...] image fractions the text must never cover, or \"none\" for an object subject (a building, a ship): then no face region is assumed (faces the detector finds are still kept)", "detections?": "vision_dense.swift JSONL (the reframe input): the faces of the frame nearest detections_t",
        "detections_t?": "seconds: required when the JSONL has more than one frame", "detections_clip?": "keep only this clip's lines",
        "position?": "auto | upper | middle | lower", "align?": "auto | center | left | right", "text_y?": "fixed block centre (fraction); refused if it covers a face or under 35 % stays readable",
        "depth?": "0.025: extra scale of the cut-out over its photograph (0-0.08)", "push?": "0.04: the photograph's slow push", "reveal?": "mask-up | type | tracking | stagger-words",
        "hold_s?": "4", "person?": "true: people only (person segmentation)"}},
    "cutout_depth": {"fn": c_cutout_depth, "opaque": True, "job": "give a photograph depth: its subject moves apart from the background", "schema": {
        "image": "the photograph", "subject?": "a subject_mask.py report", "cutout?": "an RGBA cut-out, same pixel size", "faces?": "[[x, y, w, h]] image fractions (the pivot)",
        "depth?": "0.04: extra scale of the cut-out (0-0.08)", "push?": "0.03", "hold_s?": "5", "person?": "true: people only"}},
    "kinetic_words": {"fn": c_kinetic_words, "opaque": False, "job": "set spoken words on screen as they are said", "schema": {
        "words": "[{w, t0, t1}] seconds in the graphic (or the clip with from)", "transcript?": "instead of words: {words: [...]} or whisper.cpp full JSON (transcribe.py cache)",
        "from?": "start of the span (seconds in the transcript; graphic time 0)", "to?": "end of the span",
        "emphasis?": "[words or word indices] set larger, bolder, in the subject colour", "max_on_screen?": "4 (1-8): words visible at once",
        "position?": "auto (horizontal lower, vertical middle) | upper | middle | lower", "size?": "80 horizontal, 96 vertical",
        "tone?": "lifecycle tone for the phrase exits", "bg?": "ground for an opaque card"}},
    "counter": {"fn": c_counter, "opaque": True, "job": "land a number", "schema": {
        "to": "number", "from?": "0", "unit?": "text under the number", "label?": "small caps line", "decimals?": "auto", "roll_s?": "2.6", "hold_s?": "3.2"}},
}
ALIASES_C = {"label": "lower_third", "contact_sheet": "photo_stack"}


def resolve_component(name):
    name = ALIASES_C.get(name, name)
    if name not in COMPONENTS:
        raise KitError(f"unknown component {name!r}; one of {', '.join(COMPONENTS)}")
    return name


BACKDROP_REFUSED = ("route_map", "globe_zoom", "region_highlight", "map_window", "document", "type_behind", "cutout_depth")


def add_backdrop(k, b):
    """content "backdrop": a seeded procedural ground (backdrops.py) under an opaque graphic, rendered once as a frame
    sequence beside the spec (backdrop/, with backdrop.json to regenerate it). Its strength is capped so the style's
    ink keeps 4.5:1 and its muted ink 3:1 on every colour it produces."""
    if isinstance(b, str):
        b = {"kind": b}
    if not isinstance(b, dict) or not isinstance(b.get("kind"), str):
        raise KitError("backdrop must be a kind name or {kind, seed?, amount?, speed?}")
    extra = set(b) - {"kind", "seed", "amount", "speed"}
    if extra:
        raise KitError(f"backdrop: unknown key(s) {', '.join(sorted(extra))}")
    if k.component in BACKDROP_REFUSED:
        raise KitError(f"{k.component} draws its own ground; a backdrop would hide it")
    if not k.opaque:
        raise KitError('a backdrop needs an opaque graphic: set "bg": "ground"')
    seed = b.get("seed", int(k.st.get("seed", 0)) + k.index)
    if not isinstance(seed, int):
        raise KitError("backdrop seed must be an integer")
    try:
        rec = backdrops.render(b["kind"], seed, (k.W, k.H), k.frames / k.fps, k.fps, k.out / "backdrop", k.pal,
                               b.get("amount", backdrops.DEFAULT_AMOUNT), b.get("speed", 1.0),
                               inks=[(k.ink, backdrops.INK_RATIO), (k.sub_ink, backdrops.MUTED_RATIO)])
    except (backdrops.BackdropError, backdrops.style_looks.LookError, TypeError, ValueError) as e:
        raise KitError(f"backdrop: {e}") from None
    rec["frames_dir"] = "backdrop"
    (k.out / "backdrop" / "backdrop.json").write_text(json.dumps(rec, indent=1))
    k.backdrop_layer = {"id": "backdrop", "type": "photo", "image": "backdrop/00001.jpg", "frames": "backdrop/%05d.jpg",
                        "frameStart": 0, "frameCount": rec["frames"], "rect": [0, 0, 1, 1], "fit": "cover", "border": 0, "z": 0,
                        "sfx": {"cue": "none"}}
    k.meta["backdrop"] = rec
    if rec.get("capped"):
        k.warnings.append(f"backdrop: {rec['capped']}")


def build(component, style, content, size, fps, out, defer_footage=False):
    name = resolve_component(component)
    comp = COMPONENTS[name]
    opaque = comp["opaque"]
    bg = content.get("bg")
    if bg == "ground":
        opaque = True
    elif bg == "transparent" and name not in ("route_map", "globe_zoom", "region_highlight", "map_window", "document"):
        opaque = False
    tname, tchoice = mt.resolve(style, content, name)
    tinfo = None
    if tname:                                            # the map's treatment: palette, labels, texture, lines, tempo; never the geography
        try:
            style, tinfo = mt.apply(style, tname, int(content.get("index", 0) or 0), size[1] > size[0], options=content.get("treatment_options"))
        except mt.TreatmentError as e:
            raise KitError(str(e))
        if tchoice:
            tinfo["chosen"] = {"reasons": tchoice["reasons"], "alternative": tchoice["alternative"], "inputs": tchoice["inputs"]}
    k = K(style, size[0], size[1], fps, opaque=opaque, name=name)
    k.treatment = tinfo
    if tinfo:
        k.meta["map_treatment"] = tinfo
    k.scrim = content.get("scrim", True) is not False
    if content.get("scrim") == "ground":
        k.use_ground_scrim()
    k.out = Path(out)
    k.component = name
    k.index = int(content.get("index", 0) or 0)
    if content.get("tone"):
        k.tone = content["tone"]
    if content.get("exit"):
        k.exit_pref = content["exit"]
    k.photo_exit_pref = content.get("photo_exit")
    if content.get("ground") in ("flat", "paper"):
        k.flat_ground = content["ground"] == "flat"
    elif content.get("ground") is not None:
        raise KitError("ground must be flat or paper")
    if content.get("backdrop") is not None and (name in BACKDROP_REFUSED or not k.opaque):
        raise KitError(f"{name} draws its own ground; a backdrop would hide it" if name in BACKDROP_REFUSED
                       else 'a backdrop needs an opaque graphic: set "bg": "ground"')
    end = comp["fn"](k, content)
    k.end(end)
    if content.get("backdrop") is not None:
        add_backdrop(k, content["backdrop"])
    if not defer_footage:                                # render_component decodes after it has gated and claimed the space
        decode_footage(k)
    return k


# ====================================================================== renderer
def renderer_bin():
    env = os.environ.get("FE_MOTION_BIN")
    if env:
        return [env]
    sha = hashlib.sha256(RENDERER.read_bytes()).hexdigest()[:12]
    cache = storage.home_dir() / "cache"
    binp = cache / f"motion_render-{sha}"
    if binp.is_file() and os.access(binp, os.X_OK):
        return [str(binp)]
    if shutil.which("swiftc"):
        cache.mkdir(parents=True, exist_ok=True)
        tmp = cache / f".motion_render-{sha}.{os.getpid()}"
        r = subprocess.run(["swiftc", "-O", str(RENDERER), "-o", str(tmp)], capture_output=True, text=True)
        if r.returncode == 0:
            os.replace(tmp, binp)
            return [str(binp)]
        tmp.unlink(missing_ok=True)
        raise KitError(f"cannot compile the renderer:\n{r.stderr[-800:]}")
    if shutil.which("swift"):
        return ["swift", str(RENDERER)]
    raise KitError("rendering needs macOS with swift (the renderer is scripts/motion_render.swift); --spec-only still writes the spec")


def run_renderer(spec_path, *args, size=None, check=True):
    cmd = renderer_bin()
    if cmd[0] == "swift":
        cmd = cmd + [str(spec_path)]
    else:
        cmd = cmd + [str(spec_path)]
    cmd += list(map(str, args))
    if size:
        cmd += ["--size", f"{size[0]}x{size[1]}"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if check and r.returncode:
        raise KitError(f"renderer failed ({r.returncode}):\n{(r.stdout + r.stderr).strip()[-1200:]}")
    return r


def merge_window(map_png_or_mov, matte, out, still=False, feather_px=0):
    """Alpha = inverted matte: the hole is where the matte is white. feather_px softens the hole's edge (gaussian sigma)."""
    soft = f",gblur=sigma={float(feather_px) / 2:g}:steps=2" if feather_px and float(feather_px) > 0 else ""
    fg = f"[1:v]format=gray{soft},negate[m];[0:v]format=rgba[a];[a][m]alphamerge[o]"
    if still:
        ff("-i", map_png_or_mov, "-i", matte, "-filter_complex", fg, "-map", "[o]", "-frames:v", "1", out)
    else:
        ff("-i", map_png_or_mov, "-i", matte, "-filter_complex", fg, "-map", "[o]", "-c:v", "prores_ks", "-profile:v", "4444",
           "-qscale:v", "8", "-pix_fmt", "yuva444p10le", "-vendor", "apl0", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", out)


def _window_feather(out_dir):
    """The soft edge a rendered window recorded in its manifest (0 for a plain window or before the manifest exists)."""
    man = Path(out_dir) / "manifest.json"
    try:
        return float((json.loads(man.read_text()).get("window") or {}).get("feather_px") or 0)
    except (OSError, ValueError):
        return 0.0


def render_still(out_dir, spec_name, frame, size, dest_dir):
    """One frame of the component as an RGBA PNG (the window component is merged with its matte)."""
    d = Path(dest_dir)
    d.mkdir(parents=True, exist_ok=True)
    sp = Path(out_dir) / spec_name
    sub = d / f"s{frame:05d}"
    sub.mkdir(exist_ok=True)
    r = run_renderer(sp, "--still", frame, "--png", sub, size=size)
    png = Path(r.stdout.strip().splitlines()[-1])
    mp = Path(out_dir) / "window.spec.json"
    if mp.is_file():
        r2 = run_renderer(mp, "--still", frame, "--png", sub / "matte", size=size)
        matte = Path(r2.stdout.strip().splitlines()[-1])
        merged = sub / "merged.png"
        merge_window(png, matte, merged, still=True, feather_px=_window_feather(out_dir))
        return merged
    return png


# ====================================================================== preview contact sheet
PREVIEW_FRACS = (0.07, 0.22, 0.40, 0.58, 0.77, 0.93)


def preview(out_dir, size=None, log=print):
    out_dir = Path(out_dir)
    spec = json.loads((out_dir / "spec.json").read_text())
    man = json.loads((out_dir / "manifest.json").read_text()) if (out_dir / "manifest.json").is_file() else {}
    W, H = size or spec["size"]
    frames = spec["frames"]
    fps = spec["fps"]
    secs = man.get("preview_t") or [f * (frames / fps) for f in PREVIEW_FRACS]
    fl = [int(clamp(round(t * fps), 0, frames - 1)) for t in secs][:6]
    opaque = spec.get("background") is not None
    has_window = (out_dir / "window.spec.json").is_file()
    tile_w = 640 if W >= H else 300
    tile_h = round(tile_w * H / W)
    cols, gap, head, lab = 3, 14, 78, 38
    rows = math.ceil(len(fl) / cols)
    SW = cols * tile_w + (cols + 1) * gap
    SH = head + rows * (tile_h + lab + gap) + gap
    with tempfile.TemporaryDirectory(prefix="fe-kit-preview-") as td:
        td = Path(td)
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=3) as ex:
            pngs = list(ex.map(lambda f: render_still(out_dir, "spec.json", f, (W, H), td), fl))
        bd = td / "backdrop.png"
        ff("-f", "lavfi", "-i", f"gradients=s={W}x{H}:c0=0x2e3b44:c1=0x8b7b66:x0=0:y0=0:x1={W}:y1={H}:seed=3", "-frames:v", "1", bd)
        layers = []
        title = f"{man.get('component', 'graphic')}   {man.get('style', {}).get('family', '')}   {W}x{H}   {frames / fps:.1f} s"
        layers.append({"type": "text", "text": title, "font": "AvenirNext-DemiBold", "size": 30, "color": "#e8e6e0", "position": [gap / SW, 0.5 * head / SH],
                       "align": "left", "z": 0, "tracking": 1})
        for i, (f, p) in enumerate(zip(fl, pngs)):
            r, c = divmod(i, cols)
            x = gap + c * (tile_w + gap)
            y = head + gap + r * (tile_h + lab + gap)
            rect = [x / SW, y / SH, tile_w / SW, tile_h / SH]
            if not opaque or has_window:
                layers.append({"type": "image", "image": str(bd), "rect": rect, "z": 0})
                if has_window:                         # placeholder footage behind the hole (this preview only; the movie keeps the real alpha)
                    layers.append({"type": "text", "text": "FOOTAGE", "font": "AvenirNext-DemiBold", "size": 34 if W >= H else 26, "tracking": 8,
                                   "color": "#ffffff55", "position": [(x + tile_w / 2) / SW, (y + tile_h / 2) / SH], "align": "center", "z": 0})
            layers.append({"type": "image", "image": str(p), "rect": rect, "z": 0})
            layers.append({"type": "text", "text": f"{f / fps:5.1f} s   frame {f}", "font": "Menlo-Regular", "size": 20, "color": "#b9b6ad",
                           "position": [x / SW, (y + tile_h + lab / 2) / SH], "align": "left", "z": 0})
        sheet = {"size": [SW, SH], "fps": 30, "frames": 1, "background": "#14171a", "layers": layers}
        sp = td / "sheet.json"
        sp.write_text(json.dumps(sheet))
        run_renderer(sp, "--still", 0, "--png", td / "sheet", size=(SW, SH))
        png = td / "sheet" / "still_0000.png"
        dest = out_dir / "preview.jpg"
        ff("-i", png, "-q:v", "3", "-frames:v", "1", dest)
    return dest


# ====================================================================== render
def parse_size(s):
    m = re.fullmatch(r"(\d{2,5})x(\d{2,5})", s or "")
    if not m:
        raise KitError("--size must look like 1920x1080")
    w, h = int(m.group(1)), int(m.group(2))
    if w % 2 or h % 2:
        raise KitError("--size must be even in both directions (ProRes)")
    return w, h


def sfx_stem(out, cues, duration, palette, fps, seq_in, width, extra=None, log=print):
    import sfx_cues
    items = []
    for e in cues.get("events", []):
        c = {"frame": e["frame"], "t": e["t"], "id": e.get("layer"), "type": e.get("type"), "event": e["event"]}
        if e.get("sfx"):
            c["sfx"] = e["sfx"]
        items.append(c)
    # a slow creep push is felt, not heard: only camera moves shorter than 4 s get a sound
    starts = [(e, next((x for x in cues.get("events", []) if x["event"] == "camera-move-end" and x["t"] >= e["t"]), None))
              for e in cues.get("events", []) if e["event"] == "camera-move-start"]
    for st, en in starts:
        if en is None or en["t"] - st["t"] >= 4.0:
            for c in items:
                if c["event"] in ("camera-move-start", "camera-move-end") and abs(c["t"] - st["t"]) < 1e-6:
                    c["sfx"] = {"cue": "none"}
            if en is not None:
                for c in items:
                    if c["event"] == "camera-move-end" and abs(c["t"] - en["t"]) < 1e-6:
                        c["sfx"] = {"cue": "none"}
    args = {"palette": palette, "fps": fps, "duration": duration, "out": str(out), "seed": 0, "width": width, "seq_in": seq_in,
            "report": str(Path(out).with_suffix(".report.json")), "fragment": str(Path(out).with_suffix(".audio.json"))}
    rep, frag = sfx_cues.run(args, items, extra)
    return rep, frag


def render_component(component, style_path, content_path, out, size=(1920, 1080), fps=30, spec_only=False, sfx=False, sfx_palette=None,
                     seq_in=0.0, do_preview=True, log=print):
    style = load_style(style_path)
    try:
        content = json.loads(Path(content_path).read_text())
    except (OSError, ValueError) as e:
        raise KitError(f"cannot read content {content_path}: {e}")
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise KitError(f"{out} is not empty: render into a new folder (bump _vNN) so a cached render in Premiere is never replaced in place")
    name = out.name
    out.mkdir(parents=True, exist_ok=True)
    try:
        k = build(component, style, content, size, fps, out, defer_footage=True)
        fbytes = footage_estimate(k)
        if fbytes:                                       # decoded clip frames are written before the movie: gate and claim them too
            need_f = int(fbytes * storage_plan.MARGIN)
            storage.gate(out, "package", need_gb=max(0.1, need_f / 1e9))
            try:
                with resource_ledger.claim("motion_kit", name + ":footage", need_f, str(out)):
                    decode_footage(k)
            except ValueError as e:
                raise KitError(f"not enough room to decode the footage of {name} safely alongside other jobs: {e}")
        spec = k.spec()
        (out / "spec.json").write_text(json.dumps(spec, indent=1))
        win = k.meta.get("window")
        if win:
            (out / "window.spec.json").write_text(json.dumps(win["matte"], indent=1))
        dur = k.meta["duration_s"]
        cue_path = out / "cues.json"
        rman = out / ".renderer-manifest.json"
        res = run_renderer(out / "spec.json", "--check", "--strict", "--cues", cue_path, "--manifest", rman, size=size, check=False)
        if res.returncode:
            raise KitError(f"title-safe check failed for {name}:\n{(res.stdout + res.stderr).strip()[-1500:]}")
        if "warning" in (res.stderr or ""):
            k.warnings += [ln[len("warning: "):] for ln in res.stderr.splitlines() if ln.startswith("warning: ")]
        mov = out / f"{name}.mov"
        if not spec_only:
            storage.gate(out, "package", need_gb=max(0.1, dur * 0.05))
            # Claim the space for the length of the render, so a second render started now, on the same disk, sees it as taken. A window
            # renders two movies and merges a third, hence the factor.
            est = storage_plan.estimate("prores4444_alpha", max(dur, 0.1), size[0], size[1], fps)
            need = int(((est["output_bytes"] * (3 if win else 1)) + est["scratch_bytes"]) * storage_plan.MARGIN)
            with contextlib.ExitStack() as stack:
                try:
                    stack.enter_context(resource_ledger.claim("motion_kit", name, need, str(out)))
                except ValueError as e:
                    raise KitError(f"not enough room to render {name} safely alongside other jobs: {e}")
                if win:
                    with tempfile.TemporaryDirectory(prefix="fe-kit-win-") as td:
                        a, b = Path(td) / "map.mov", Path(td) / "matte.mov"
                        run_renderer(out / "spec.json", "--mov", a, size=size)
                        run_renderer(out / "window.spec.json", "--mov", b, size=size)
                        merge_window(a, b, mov, feather_px=win.get("feather_px", 0))
                else:
                    run_renderer(out / "spec.json", "--mov", mov, size=size)
        rm = json.loads(rman.read_text()) if rman.is_file() else {}
        rman.unlink(missing_ok=True)
        cues = json.loads(cue_path.read_text())
        extra = k.meta.get("extra_cues")
        footage_rows, location_audio = footage_manifest(k, seq_in)
        man = {"kit_version": KIT_VERSION, "component": k.component, "name": name, "size": list(size), "fps": fps, "frames": spec["frames"],
               "duration_s": round(dur, 3), "style": {"family": style["family"], "seed": style.get("seed", 0), "film": style.get("film", ""),
                                                      "hash": style_hash(style), "file": str(style_path)},
               "content": content, "honesty": k.meta.get("honesty", {}), "geodata_sources": k.meta.get("geodata_sources", []),
               "geodata_places": k.meta.get("geodata_places", []), "assets": k.meta.get("assets", []), "warnings": k.warnings + rm.get("warnings", []),
               "lifecycle": {"graphic": k.meta.get("lifecycle"), "audit": life.audit(spec)},
               "treatment": k.meta.get("treatment"),
               "footage": footage_rows or None,
               "footage_bytes": sum(r["frames_bytes"] or 0 for r in footage_rows) if footage_rows else None,
               "kinetic": k.meta.get("kinetic"),
               "timeline": k.meta.get("timeline"), "preview_t": k.meta.get("preview_t"), "window": {kk: vv for kk, vv in (win or {}).items() if kk != "matte"} or None,
               "attribution": ((k.meta["map_treatment"]["attribution"] if k.meta.get("map_treatment") else geodata.ATTRIBUTION)
                               if k.meta.get("geodata_sources") else None),
               "map_treatment": ({**k.meta["map_treatment"], "derived": k.meta.get("map_treatment_derived")} if k.meta.get("map_treatment") else None),
               "renderer": {"layers": len(rm.get("layers", [])), "fonts": rm.get("fonts", [])},
               "spec": "spec.json", "movie": None if spec_only else mov.name, "note": k.meta.get("note")}
        if not spec_only:
            with mov.open("rb") as stream:
                man["movie_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        source_digests = {}
        for row in [*man["assets"], *footage_rows]:
            source = row.get("source")
            if not source or source == "generated":
                continue
            if source not in source_digests:
                try:
                    with Path(source).open("rb") as stream:
                        source_digests[source] = hashlib.file_digest(stream, "sha256").hexdigest()
                except OSError:
                    source_digests[source] = None
            if source_digests[source]:
                row["source_sha256"] = source_digests[source]
        (out / "manifest.json").write_text(json.dumps(man, indent=1))
        pkg = {"note": f"native_build package spec for {name}: pass with --pkg; place seq_in/seq_out to taste",
               "graphics_layers": [{"file": mov.name, "role": "gfx", "z_order": 0, "seq_in": round(seq_in, 4), "seq_out": round(seq_in + dur, 4),
                                    "src_in": 0, "src_out": round(dur, 4)}]}
        if sfx:
            pal = sfx_palette or style["sound"]["palette"]
            rep, frag = sfx_stem(out / "sfx.wav", cues, dur, pal, fps, seq_in, size[0], extra, log)
            pkg["audio"] = frag["audio"] if frag else []
            pkg["track_names"] = frag.get("track_names", {}) if frag else {}
            for a in pkg["audio"]:
                a["src"] = "sfx.wav"
            man["sfx"] = {"palette": pal, "events": len(rep["events"]), "dropped": len(rep["dropped"]), "stem": "sfx.wav"}
            (out / "manifest.json").write_text(json.dumps(man, indent=1))
        if location_audio:                               # the clips' own sound: separate, authentic, editable
            pkg.setdefault("audio", []).extend(location_audio)
        (out / "package.json").write_text(json.dumps(pkg, indent=1))
        if do_preview:
            preview(out)
        return {"out": str(out), "duration_s": dur, "movie": None if spec_only else str(mov), "warnings": man["warnings"]}
    except BaseException:
        # a failed render leaves nothing half-written for a bumped name to trip over
        if out.exists() and not (out / "manifest.json").is_file():
            shutil.rmtree(out, ignore_errors=True)
        raise


# ====================================================================== CLI
def cmd_families(a):
    for n, f in FAMILIES.items():
        p = f["palette"]
        print(f"{n:16s} {f['about']}")
        print(f"{'':16s} ground {p['ground']}  ink {p['ink']}  subject {p['subject']}  counter {p['counter']}  accent {p['accent']}")
    return 0


def cmd_treatments(a):
    if a.family or a.tone or a.film_type or a.purpose:
        ch = mt.choose_treatment(a.family, a.film_type, a.tone, a.purpose, a.index)
        if a.json:
            print(json.dumps(ch, indent=1))
        else:
            print(f"{ch['treatment']} (variant {ch['variant']}; runner-up {ch['alternative']})")
            for r in ch["reasons"]:
                print(f"  because {r}")
        return 0
    rows = mt.describe()
    if a.json:
        print(json.dumps(rows, indent=1))
        return 0
    for r in rows:
        print(f"{r['name']:26s} {r['about']}")
        print(f"{'':26s} for {r['for']}; labels {r['labels']}; {r['lines']}; {r['tempo']}")
    print("set map.treatment in the style (a name or auto), or \"treatment\" in a map's content; no urban treatment "
          "(Natural Earth has no city-scale streets or blocks)")
    return 0


def cmd_components(a):
    for n, c in COMPONENTS.items():
        print(f"{n}: {c['job']}")
        for kk, v in c["schema"].items():
            print(f"    {kk}: {v}")
    print("aliases: label = lower_third, contact_sheet = photo_stack")
    return 0


def cmd_style(a):
    st = make_style(a.family, a.seed, a.name)
    if a.tone:
        st["motion"]["tone"] = a.tone
    if a.film_type:
        st["film_type"] = a.film_type
    if a.map_treatment and a.map_treatment != "none":
        if a.map_treatment == "auto":                    # fixed once for the film, so every map agrees
            ch = mt.choose_treatment(a.family, a.film_type, a.tone)
            st["map"]["treatment"], st["map"]["treatment_reasons"] = ch["treatment"], ch["reasons"]
        else:
            mt.get(a.map_treatment)
            st["map"]["treatment"] = a.map_treatment
    if a.map_option:
        opts = {}
        for item in a.map_option:
            key, sep, raw = item.partition("=")
            if not sep:
                raise KitError(f"--map-option needs key=value, not {item!r}")
            try:
                opts[key] = json.loads(raw)
            except ValueError:
                opts[key] = raw
        try:
            st["map"]["options"] = mt.check_options(opts)
        except mt.TreatmentError as e:
            raise KitError(str(e))
    h = style_hash(st) if a.no_history else check_history(st, a.allow_same)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(st, indent=2) + "\n")
    if not a.no_history:
        record_history(st, a.project)
    print(f"{out}: family {st['family']}, seed {st['seed']}, style hash {h[:12]}; ink/ground contrast {contrast(st['palette']['ink'], st['palette']['ground']):.1f}:1")
    return 0


def cmd_render(a):
    size = (1080, 1920) if a.vertical else parse_size(a.size or "1920x1080")
    r = render_component(a.component, a.style, a.content, a.out, size, a.fps, a.spec_only, a.sfx, a.sfx_palette, a.seq_in, not a.no_preview)
    print(f"rendered {a.component}: {r['duration_s']:.1f} s -> {r['out']}")
    for w in r["warnings"]:
        print(f"  warning: {w}", file=sys.stderr)
    return 0


def cmd_preview(a):
    print(preview(a.dir))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Motion kit: art direction + content -> editable motion graphics")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("families").set_defaults(fn=cmd_families)
    sub.add_parser("components").set_defaults(fn=cmd_components)
    t = sub.add_parser("treatments")
    t.add_argument("--family", choices=sorted(FAMILIES))
    t.add_argument("--tone")
    t.add_argument("--film-type")
    t.add_argument("--purpose")
    t.add_argument("--index", type=int, default=0)
    t.add_argument("--json", action="store_true")
    t.set_defaults(fn=cmd_treatments)
    s = sub.add_parser("style")
    s.add_argument("--family", required=True, choices=sorted(FAMILIES))
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--name", help="the film's name (recorded in the style and the history)")
    s.add_argument("--project")
    s.add_argument("--allow-same", action="store_true")
    s.add_argument("--no-history", action="store_true",
                   help="neither read nor append the style history (style-history.jsonl in the data home, normally recorded on every run): for tests, studies and anything that must not touch the data home")
    s.add_argument("--map-treatment", help="a treatment name, auto (chosen from family, --film-type and --tone) or none (the family's own map)")
    s.add_argument("--film-type")
    s.add_argument("--tone")
    s.add_argument("--map-option", action="append", metavar="KEY=VALUE",
                   help="a treatment option kept in the style (highlight_alpha=0.12, glow=false, relief_brightness=-0.1 ...; see map_treatments.OPTIONS); repeatable")
    s.add_argument("--out", required=True)
    s.set_defaults(fn=cmd_style)
    r = sub.add_parser("render")
    r.add_argument("component")
    r.add_argument("--style", required=True)
    r.add_argument("--content", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--size")
    r.add_argument("--vertical", action="store_true")
    r.add_argument("--fps", type=int, default=30)
    r.add_argument("--spec-only", action="store_true")
    r.add_argument("--sfx", action="store_true")
    r.add_argument("--sfx-palette")
    r.add_argument("--seq-in", type=float, default=0.0)
    r.add_argument("--no-preview", action="store_true")
    r.set_defaults(fn=cmd_render)
    p = sub.add_parser("preview")
    p.add_argument("dir")
    p.set_defaults(fn=cmd_preview)
    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except (KitError, geodata.GeodataError, storage.StorageRefused, mt.TreatmentError) as e:
        print(f"motion_kit: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
