"""Painterly finish for drawn characters: variable-width ink and watercolour/gouache washes.

The default finish strokes every outline with one uniform width, which reads as vector art. This module
turns posed shapes into two richer operations that the skia backend understands:

``ink``   a stroke drawn as a brush line: its width varies along the path with pressure (slow noise),
          tapers at the ends of open strokes, swells on the side of a closed shape that faces away from
          the light and thins on the lit side, and boils a little from drawing to drawing.
``wash``  extra layers on a filled path, clipped to it: a soft form shadow on the side away from the
          light, a soft light on the lit side, a darker wet edge where pigment pools, and a tileable
          pigment/paper texture that rides the part (its matrix), so it does not swim as the part moves.

``Finish`` holds the knobs. Shapes may carry per-shape overrides: ``ink`` (dict of Finish fields for that
line, e.g. ``{"taper": 0.0}``), ``wash`` (dict, or False for a flat fill) and ``weight`` (line weight
multiplier). Standard library only; the backend uses skia and numpy.
"""
import math
import zlib

from . import deform as D
from . import paths as P


class Finish:
    def __init__(self, line_scale=0.55, min_width=0.9, max_width=None, pressure=0.28, pressure_freq=0.012,
                 taper=0.32, taper_len=22.0, light=(-0.55, -0.83), light_gain=0.55, lit_thin=0.3,
                 width_boil=0.12, step=2.6, shade=0.16, shade_offset=0.09, shade_blur=0.045, light_alpha=0.16,
                 edge_alpha=0.22, edge_width=0.018, edge_blur=0.006, texture=0.26, texture_scale=1.0,
                 shade_color=None, light_color="#FFF6E4", edge_darken=0.62, shade_darken=0.72):
        self.line_scale = line_scale        # global multiplier on master widths
        self.min_width = min_width          # px
        self.max_width = max_width          # px (None: unlimited)
        self.pressure = pressure            # relative width variation from slow noise
        self.pressure_freq = pressure_freq  # per px of arc length
        self.taper = taper                  # width fraction left at the tips of open strokes
        self.taper_len = taper_len          # px over which an open stroke tapers (scaled by character size)
        self.light = _unit(light)           # direction the light travels FROM (screen), default top-left
        self.light_gain = light_gain        # extra width on the shadow side of closed shapes
        self.lit_thin = lit_thin            # width reduction on the lit side
        self.width_boil = width_boil        # per-drawing width jitter
        self.step = step                    # sampling step (px)
        # washes: sizes are fractions of the shape's own size, so a close-up keeps the same look
        self.shade = shade
        self.shade_offset = shade_offset
        self.shade_blur = shade_blur
        self.light_alpha = light_alpha
        self.edge_alpha = edge_alpha
        self.edge_width = edge_width
        self.edge_blur = edge_blur
        self.texture = texture
        self.texture_scale = texture_scale
        self.shade_color = shade_color
        self.light_color = light_color
        self.edge_darken = edge_darken
        self.shade_darken = shade_darken

    def with_(self, **kw):
        f = Finish.__new__(Finish)
        f.__dict__.update(self.__dict__)
        for k, v in kw.items():
            if k == "light":
                v = _unit(v)
            setattr(f, k, v)
        return f


def _unit(v):
    d = math.hypot(v[0], v[1]) or 1.0
    return (v[0] / d, v[1] / d)


def hex_rgb(c):
    c = c.strip()
    if len(c) == 4:
        c = "#" + "".join(ch * 2 for ch in c[1:])
    return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)


def darken(c, k, toward=(60, 34, 52)):
    """Pigment-like darkening: scale toward a warm plum rather than grey (gouache shadows stay coloured)."""
    r, g, b = hex_rgb(c)
    tr, tg, tb = toward
    m = lambda x, t: int(round(max(0, min(255, x * k + t * (1 - k) * 0.55))))
    return "#%02X%02X%02X" % (m(r, tr), m(g, tg), m(b, tb))


# ----------------------------------------------------------------------------- ink geometry

def _resample(pts, step):
    """Even arc-length resampling of a polyline."""
    if len(pts) < 2:
        return list(pts), [0.0] * len(pts)
    out = [pts[0]]
    arc = [0.0]
    acc = 0.0
    carry = 0.0
    for a, b in zip(pts, pts[1:]):
        L = math.hypot(b[0] - a[0], b[1] - a[1])
        if L <= 1e-9:
            continue
        pos = step - carry
        while pos <= L:
            u = pos / L
            out.append((a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u))
            arc.append(acc + pos)
            pos += step
        carry = L - (pos - step)
        acc += L
    if math.hypot(out[-1][0] - pts[-1][0], out[-1][1] - pts[-1][1]) > step * 0.3:
        out.append(pts[-1])
        arc.append(acc)
    return out, arc


def _signed_area(pts):
    s = 0.0
    for a, b in zip(pts, pts[1:] + pts[:1]):
        s += a[0] * b[1] - b[0] * a[1]
    return s / 2.0


def ink_strokes(subs, width, finish, seed=0, drawing=0, closed_hint=None, size=1.0, over=None):
    """Variable-width brush strokes for a stroked shape (screen space): a list of ``ink`` ops' geometry
    ``{"pts": [...], "w": [...], "closed": bool}``. ``size`` scales the taper length (character scale)."""
    f = finish
    if over:
        f = f.with_(**over)
    out = []
    per = 10
    for si, poly in enumerate(P.sample(subs, per)):
        sub = subs[si]
        closed = sub["closed"] if closed_hint is None else closed_hint
        if closed and len(poly) > 2 and poly[0] == poly[-1]:
            poly = poly[:-1]
        if len(poly) < 2:
            continue
        pts, arc = _resample(poly + ([poly[0]] if closed else []), max(0.8, f.step))
        if closed and len(pts) > 2 and math.hypot(pts[-1][0] - pts[0][0], pts[-1][1] - pts[0][1]) < f.step * 0.6:
            pts, arc = pts[:-1], arc[:-1]
        n = len(pts)
        if n < 2:
            continue
        total = arc[-1] if arc else 0.0
        orient = 1.0
        if closed and n > 2:
            orient = 1.0 if _signed_area(pts) > 0 else -1.0     # screen y down: >0 is clockwise
        lx, ly = f.light
        tl = max(4.0, f.taper_len * size)
        ws = []
        s_noise = seed * 13 + si * 7
        d_noise = seed * 31 + drawing * 17 + si
        for i in range(n):
            a = pts[i - 1] if (i > 0 or closed) else pts[i]
            b = pts[(i + 1) % n] if (i < n - 1 or closed) else pts[i]
            tx, ty = b[0] - a[0], b[1] - a[1]
            tlen = math.hypot(tx, ty) or 1.0
            tx, ty = tx / tlen, ty / tlen
            w = width * (1.0 + f.pressure * D.noise1(arc[i] * f.pressure_freq, s_noise))
            w *= 1.0 + f.width_boil * D.noise1(arc[i] * 0.05 + drawing * 0.37, d_noise)
            if closed:
                # outward normal (screen, y down): for clockwise rings it is (ty, -tx)
                nx, ny = ty * orient, -tx * orient
                facing = -(nx * lx + ny * ly)        # >0: the edge faces away from the light (shadow side)
                w *= 1.0 + f.light_gain * max(0.0, facing) - f.lit_thin * max(0.0, -facing)
            else:
                if f.taper < 0.999 and total > 1e-6:
                    e = min(arc[i], total - arc[i])
                    u = D.smoothstep(0.0, min(tl, total * 0.45), e)
                    w *= f.taper + (1.0 - f.taper) * u
                # open lines: slightly heavier where they run across the light (a down-stroke press)
                w *= 1.0 + 0.25 * f.light_gain * abs(tx * ly - ty * lx)
            w = max(f.min_width, w)
            if f.max_width:
                w = min(f.max_width, w)
            ws.append(w)
        out.append({"pts": pts, "w": ws, "closed": closed})
    return out


# ----------------------------------------------------------------------------- ops

def painted_ops(shapes, look, finish, drawing, seed=0, extra=None, char_px=600.0):
    """Like ``scene.styled_ops`` (boil, ink colour, registration), but fills get a wash and lines become
    brush ink. ``look`` is the scene ``Look`` (ink map, boil, registration)."""
    bfn = D.boil_fn(drawing, look.boil, look.boil_freq, seed)
    rx, ry = look.registration
    ops = []
    for s in shapes:
        subs = D.apply(s["subs"], *(extra or []))
        subs = D.apply(subs, bfn)
        clip = s.get("clip")
        if clip is not None:
            clip = D.apply(D.apply(clip, *(extra or [])), bfn)
        alpha = s.get("opacity", 1.0)
        sc = s.get("scale", 1.0)
        if s.get("fill"):
            fsubs = P.transform(subs, P.translate(rx, ry)) if (rx or ry) else subs
            fclip = P.transform(clip, P.translate(rx, ry)) if (clip is not None and (rx or ry)) else clip
            op = {"op": "path", "d": fsubs, "fill": s["fill"], "alpha": alpha * s.get("fill_opacity", 1.0), "clip": fclip}
            wash = s.get("wash", True)
            if wash and s["fill"].lower() not in ("none",):
                op["wash"] = wash_for(s, fsubs, finish, seed, wash if isinstance(wash, dict) else None, char_px)
            ops.append(op)
        if s.get("stroke") and s.get("width", 0) > 0:
            col = look.line_map.get(s["stroke"].upper(), look.line_map.get(s["stroke"], s["stroke"]))
            w = s["width"] * sc * finish.line_scale * s.get("weight", 1.0)
            a = alpha * s.get("stroke_opacity", 1.0)
            if s.get("trim") or s.get("ink") is False:
                ops.append({"op": "path", "d": subs, "stroke": col, "width": max(finish.min_width, w),
                            "cap": s.get("cap", "round"), "join": s.get("join", "round"), "alpha": a, "clip": clip,
                            "trim": s.get("trim")})
                continue
            for g in ink_strokes(subs, w, finish, seed=seed + (zlib.crc32(str(s.get("src", "")).encode()) & 0xFF), drawing=drawing,
                                 size=sc * 4.0, over=s.get("ink") if isinstance(s.get("ink"), dict) else None):
                ops.append({"op": "ink", "pts": g["pts"], "w": g["w"], "closed": g["closed"], "color": col, "alpha": a,
                            "clip": clip})
    return ops


def wash_for(shape, subs, finish, seed, over=None, char_px=600.0):
    f = finish.with_(**over) if over else finish
    x0, y0, x1, y1 = P.bbox(subs)
    size = max(4.0, math.sqrt(max(1.0, (x1 - x0) * (y1 - y0))))
    fill = shape["fill"]
    lx, ly = f.light
    m = shape.get("m")
    tm = None
    if m:
        # the texture rides the part (translation and rotation), at a size tied to the character, not the part
        sc = math.sqrt(abs(m[0] * m[3] - m[1] * m[2])) or 1.0
        k = f.texture_scale * char_px / 700.0
        tm = (m[0] / sc * k, m[1] / sc * k, m[2] / sc * k, m[3] / sc * k, m[4], m[5])
    return {
        "size": size,
        "shade": f.shade_color or darken(fill, f.shade_darken), "shade_alpha": f.shade,
        "shade_dx": -lx * f.shade_offset * size, "shade_dy": -ly * f.shade_offset * size,
        "shade_blur": f.shade_blur * size,
        "light": f.light_color, "light_alpha": f.light_alpha,
        "edge": darken(fill, f.edge_darken), "edge_alpha": f.edge_alpha,
        "edge_width": max(1.2, f.edge_width * size), "edge_blur": max(0.6, f.edge_blur * size),
        "tex": f.texture, "tex_m": tm, "tex_scale": 1.0,
        "tex_seed": (seed + (zlib.crc32(str(shape.get("part", "")).encode()) & 0xFF)) % 4,
    }
