"""Approved type in After Effects without installing fonts: text → outlines → native shape layers.

After Effects can only set text in fonts the operating system has activated. When a production may not install
fonts (system- or user-wide), set the type here from the font *files* (variable axes, tracking, size, baseline as
in the approved artwork), convert every glyph to its outline and write a JSON scene that `ae_build.jsx` rebuilds
inside After Effects as shape layers: one layer per line, one group per glyph (named by its character), cubic
paths with in/out tangents, fill colour and fill rule. The result renders identically with `aerender` on any
machine, keeps per-glyph animation possible (each glyph has its own transform) and stays editable as vectors.
What it does not keep: live re-typing. Change the words by editing the scene JSON and re-running the build.

Also exports SVG path data (`to_svg`) for checking the outlines against a raster reference.
"""
from __future__ import annotations

import json
import math

from . import _deps

skia = _deps.require("skia")


def _font(path, size, axes=None):
    """skia Font from a font file, variable axes clamped to the font's own ranges (as browsers and AE do)."""
    from . import raster as R
    axes = dict(axes or {})
    base = skia.Typeface.MakeFromFile(str(path))
    if base is None:
        raise ValueError(f"cannot read font {path}")
    try:
        params = base.getVariationDesignParameters() or []
    except RuntimeError:          # static font: skia raises instead of returning no axes
        params = []
    rng = {a.tag: (a.min, a.max) for a in params}
    for k in list(axes):
        t = R._tag(k)
        if t in rng:
            axes[k] = min(max(float(axes[k]), rng[t][0]), rng[t][1])
        else:
            axes.pop(k)
    f = skia.Font(R.typeface(path, **axes) if axes else base, size)
    f.setSubpixel(True)
    f.setLinearMetrics(True)
    return f


def _contours(path):
    """skia path → list of AE-style contours {v, i, o, closed} (tangents relative to their vertex)."""
    out, cur = [], None

    def start(p):
        return {"v": [[p.x(), p.y()]], "i": [[0.0, 0.0]], "o": [[0.0, 0.0]], "closed": False}

    def seg(c1, c2, p):
        last = cur["v"][-1]
        cur["o"][-1] = [c1[0] - last[0], c1[1] - last[1]]
        cur["v"].append([p[0], p[1]])
        cur["i"].append([c2[0] - p[0], c2[1] - p[1]])
        cur["o"].append([0.0, 0.0])

    it = skia.Path.Iter(path, False)
    V = skia.Path.Verb
    for verb, pts in it:
        if verb == V.kMove_Verb:
            if cur and len(cur["v"]) > 1:
                out.append(cur)
            cur = start(pts[0])
        elif verb == V.kLine_Verb:
            a, b = (pts[0].x(), pts[0].y()), (pts[1].x(), pts[1].y())
            seg(a, b, b)
        elif verb == V.kQuad_Verb:
            p0, q, p1 = [(p.x(), p.y()) for p in pts]
            c1 = (p0[0] + 2 / 3 * (q[0] - p0[0]), p0[1] + 2 / 3 * (q[1] - p0[1]))
            c2 = (p1[0] + 2 / 3 * (q[0] - p1[0]), p1[1] + 2 / 3 * (q[1] - p1[1]))
            seg(c1, c2, p1)
        elif verb == V.kConic_Verb:
            quads = skia.Path.ConvertConicToQuads(pts[0], pts[1], pts[2], it.conicWeight(), 2)
            for k in range(0, len(quads) - 2, 2):
                p0, q, p1 = [(p.x(), p.y()) for p in quads[k:k + 3]]
                c1 = (p0[0] + 2 / 3 * (q[0] - p0[0]), p0[1] + 2 / 3 * (q[1] - p0[1]))
                c2 = (p1[0] + 2 / 3 * (q[0] - p1[0]), p1[1] + 2 / 3 * (q[1] - p1[1]))
                seg(c1, c2, p1)
        elif verb == V.kCubic_Verb:
            p0, c1, c2, p1 = [(p.x(), p.y()) for p in pts]
            seg(c1, c2, p1)
        elif verb == V.kClose_Verb and cur:
            if len(cur["v"]) > 1 and math.dist(cur["v"][0], cur["v"][-1]) < 1e-3:
                cur["i"][0] = cur["i"][-1]
                for k in ("v", "i", "o"):
                    cur[k].pop()
            cur["closed"] = True
            out.append(cur)
            cur = None
    if cur and len(cur["v"]) > 1:
        out.append(cur)
    return out


def text_glyphs(text, font_path, size, x, y, axes=None, tracking=0.0, align="left"):
    """Glyph outlines of one line of text, positioned like SVG <text> (baseline at y, letter-spacing in px)."""
    f = _font(font_path, size, axes)
    gids = f.textToGlyphs(text)
    widths = f.getWidths(gids)
    total = sum(widths) + tracking * len(gids)
    x0 = x - (total if align == "right" else total / 2 if align == "center" else 0)
    glyphs, pen = [], x0
    for ch, g, w in zip(text, gids, widths):
        p = f.getPath(g)
        if p is not None and not p.isEmpty():
            p.offset(pen, y)
            glyphs.append({"char": ch, "contours": _contours(p), "advance": [pen, w]})
        pen += w + tracking
    return glyphs


def svg_contours(d, matrix=None):
    """SVG path data (optionally transformed by a skia.Matrix) → AE contours."""
    p = skia.Path()
    from . import raster as R
    p = R.svg_path(d)
    if matrix is not None:
        p.transform(matrix)
    return _contours(p)


def scene(comp, layers):
    """The JSON scene `ae_build.jsx` reads. comp: {name, width, height, fps, duration, bg}; layers top to bottom:
    {name, groups: [{name, contours, fill, opacity}], anim (optional, see ae_build.jsx)}."""
    for k in ("name", "width", "height", "fps", "duration"):
        if k not in comp:
            raise ValueError(f"comp needs {k}")
    return {"schema": "episode_rituals.ae_scene/1", "comp": comp, "layers": layers}


def to_svg(sc):
    """The scene as one SVG (for a visual diff against the approved artwork)."""
    c = sc["comp"]
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{c["width"]}" height="{c["height"]}">']
    if c.get("bg"):
        out.append(f'<rect width="100%" height="100%" fill="{c["bg"]}"/>')
    for layer in reversed(sc["layers"]):
        for g in layer["groups"]:
            d = []
            for ct in g["contours"]:
                v, i, o = ct["v"], ct["i"], ct["o"]
                d.append(f"M{v[0][0]:.3f} {v[0][1]:.3f}")
                n = len(v)
                for k in range(1, n + (1 if ct["closed"] else 0)):
                    a, b = v[k - 1], v[k % n]
                    c1 = (a[0] + o[k - 1][0], a[1] + o[k - 1][1])
                    c2 = (b[0] + i[k % n][0], b[1] + i[k % n][1])
                    d.append(f"C{c1[0]:.3f} {c1[1]:.3f} {c2[0]:.3f} {c2[1]:.3f} {b[0]:.3f} {b[1]:.3f}")
                if ct["closed"]:
                    d.append("Z")
            out.append(f'<path d="{" ".join(d)}" fill="{g["fill"]}" fill-opacity="{g.get("opacity", 1)}"/>')
    out.append("</svg>")
    return "\n".join(out)


def write(sc, path):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(sc, fh, ensure_ascii=False)
    return path
