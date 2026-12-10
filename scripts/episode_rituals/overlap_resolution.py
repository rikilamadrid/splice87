"""Overlap resolution: starting point (left), destination (right), the chain of intermediate findings in the
golden intersection, a travelling link through the chain and the spark as resolution.

Parametric by palette, labels, stations and cues. Object art comes from callbacks
`left_art(canvas, cx, cy, size, k)` and `right_art(...)` (k = 0→1 entrance), so productions keep their own art;
without callbacks a neutral glyph is drawn.
"""
from __future__ import annotations

import math

from . import core as C
from . import raster as R

DEFAULT_CUES = {"left": 0.0, "right": 2.0, "chain": 4.0, "motif": 6.0, "spark": 8.0, "end": 10.6}

DEFAULTS = {
    "size": [1920, 1080], "fps": 24, "seed": 11,
    "ground": "#3E4A6B", "text": "#F4F1EA", "text_soft": "#C8CEDD",
    "labels": {"left_title": "STARTING POINT", "left": "An object", "center_title": "FINDINGS IN BETWEEN",
               "right_title": "DESTINATION", "right": "Another object", "kicker": None},
    "stations": [],  # [{"year": "1900", "text": "a first clue", "ref": 1}]
    "cues": DEFAULT_CUES,
    "radius": 0.30,  # × frame height
    "ratio": C.DEFAULT_VENN_RATIO,  # centre distance / radius
}


class OverlapResolution:
    def __init__(self, params, left_art=None, right_art=None):
        p = C.deep_merge(DEFAULTS, params)
        C.require(p, ["palette", "fonts"], "overlap_resolution")
        if not 1 <= len(p["stations"]) <= 4:
            raise ValueError("overlap_resolution: 1–4 stations")
        self.p = p
        self.pal = C.Palette.from_dict(p["palette"])
        self.W, self.H = p["size"]
        self.fps = p["fps"]
        self.cues = {**DEFAULT_CUES, **p["cues"]}
        self.duration = float(self.cues["end"])
        self.left_art, self.right_art = left_art, right_art
        self.r = self.H * p["radius"]
        self.cx, self.cy = self.W / 2, self.H * 0.47
        (self.lx, _), (self.rx, _) = C.venn_centres(self.cx, self.cy, self.r, p["ratio"])
        f = p["fonts"]
        self.f_cap = R.font(f["sans"], self.H * 0.022, wght=800)
        self.f_lab = R.font(f.get("serif_italic", f["serif"]), self.H * 0.034, wght=600, SOFT=100)
        self.f_year = R.font(f["sans"], self.H * 0.040, wght=800)
        self.f_st = R.font(f.get("serif_italic", f["serif"]), self.H * 0.024, wght=600, SOFT=100)
        self.f_num = R.font(f["sans"], self.H * 0.026, wght=800)

    def station_pos(self, i):
        n = len(self.p["stations"])
        span = self.r * 0.98
        c0 = self.cy + self.r * 0.06
        y = c0 - span / 2 + span * (i / max(n - 1, 1)) if n > 1 else c0
        return self.cx, y

    def draw_background(self, canvas, t):
        R.draw_paper(canvas, self.W, self.H, C.hex_rgba(self.p["ground"]), seed=3, strength=0.07)
        R.grain_overlay(canvas, self.W, self.H, C.drawing_index(t, self.fps), 0.04)

    def _circle(self, t, side):
        c = self.cues
        t0 = c["left"] if side == 0 else c["right"]
        tx = self.lx if side == 0 else self.rx
        sx = -self.r * 1.2 if side == 0 else self.W + self.r * 1.2
        x = C.spring(t, t0, sx, tx, freq=1.5, damping=0.5)
        sc = C.spring(t, t0, 0.6, 1.0, freq=2.0, damping=0.4)
        return x, sc

    def draw(self, canvas, t):
        pal, c, r = self.pal, self.cues, self.r
        dr = C.drawing_index(t, self.fps)
        text = C.hex_rgba(self.p["text"])
        soft = C.hex_rgba(self.p["text_soft"])
        ink = pal.rgba("spark")
        paths = []
        for side in (0, 1):
            t0 = c["left"] if side == 0 else c["right"]
            if t < t0:
                paths.append(None)
                continue
            x, sc = self._circle(t, side)
            pth = R.blob_path(x, self.cy, r * sc, self.p["seed"] + side, dr, 0.006)
            canvas.drawPath(pth, R.paint(pal.rgba("left" if side == 0 else "right")))
            paths.append(pth)
        # lens fills gold when the chain starts
        if paths[0] is not None and paths[1] is not None:
            lens = R.path_op(paths[0], paths[1], "intersect")
            k = C.ease_in_out_cubic(C.remap(t, c["chain"], c["chain"] + 0.6))
            if k > 0 and not lens.isEmpty():
                b = lens.computeTightBounds()
                canvas.save()
                canvas.clipPath(lens, R.skia.ClipOp.kIntersect, True)
                canvas.drawRect(R.skia.Rect(b.left() - 4, C.lerp(b.bottom(), b.top() - 4, k), b.right() + 4,
                                            b.bottom() + 4), R.paint(pal.rgba("gold")))
                canvas.restore()
            for pth in paths:
                canvas.drawPath(pth, R.paint(ink, stroke=3.5))
        # objects
        for side, art in ((0, self.left_art), (1, self.right_art)):
            t0 = c["left"] if side == 0 else c["right"]
            if t < t0 + 0.25:
                continue
            k = C.spring(t, t0 + 0.25, 0.0, 1.0, freq=2.2, damping=0.38)
            ox = (self.lx - r * 0.42) if side == 0 else (self.rx + r * 0.42)
            if art:
                art(canvas, ox, self.cy, r * 0.62, k)
            else:
                canvas.drawCircle(ox, self.cy, r * 0.25 * max(k, 0), R.paint(text))
            # labels under each circle
            la = C.ease_out_cubic(C.remap(t, t0 + 0.5, t0 + 1.0))
            if la > 0:
                L = self.p["labels"]
                title, body = (L["left_title"], L["left"]) if side == 0 else (L["right_title"], L["right"])
                lx = ox
                R.draw_text(canvas, title, lx, self.cy + r + self.H * 0.06, self.f_cap, text[:3] + (la,),
                            align="center", tracking=self.H * 0.003)
                R.draw_text(canvas, body, lx, self.cy + r + self.H * 0.105, self.f_lab, soft[:3] + (la,),
                            align="center")
        # chain stations
        st = self.p["stations"]
        n = len(st)
        ca = C.ease_out_cubic(C.remap(t, c["chain"], c["chain"] + 0.5))
        if ca > 0:
            R.draw_text(canvas, self.p["labels"]["center_title"], self.cx, self.cy - r - self.H * 0.035,
                        self.f_cap, pal.rgba("gold", ca), align="center", tracking=self.H * 0.003)
        step = (c["motif"] - c["chain"] - 0.4) / max(n, 1)
        for i, s in enumerate(st):
            ti = c["chain"] + 0.4 + i * step
            if t < ti:
                continue
            x, y = self.station_pos(i)
            k = C.spring(t, ti, 0.0, 1.0, freq=2.4, damping=0.4)
            if i > 0:
                # solid link (documented sequence) drawn from the previous station
                px, py = self.station_pos(i - 1)
                lk = C.ease_out_cubic(C.remap(t, ti - 0.15, ti + 0.15))
                canvas.drawLine(px, py + self.H * 0.024, x, C.lerp(py + self.H * 0.024, y - self.H * 0.03, lk),
                                R.paint(ink, stroke=3))
            rr = self.H * 0.022 * max(k, 0)
            canvas.drawCircle(x - self.H * 0.0, y - self.H * 0.012, rr, R.paint(ink))
            R.draw_text(canvas, str(i + 1), x, y - self.H * 0.003, self.f_num, pal.rgba("gold", min(k, 1)),
                        align="center")
            ta = C.ease_out_cubic(C.remap(t, ti + 0.1, ti + 0.45))
            yr = s.get("year", "")
            R.draw_text(canvas, yr, x, y + self.H * 0.045, self.f_year, ink[:3] + (ta,), align="center")
            line = s.get("text", "") + (f" [{s['ref']}]" if s.get("ref") else "")
            R.draw_text(canvas, line, x, y + self.H * 0.075, self.f_st, ink[:3] + (ta,), align="center")
        # travelling link through the whole chain (motif)
        mk = C.remap(t, c["motif"], c["motif"] + 1.6)
        if mk > 0 and n:
            pts = [((self.lx - r * 0.42), self.cy)] + [self.station_pos(i) for i in range(n)] + \
                  [((self.rx + r * 0.42), self.cy)]
            path = R.skia.Path()
            path.moveTo(*pts[0])
            for a_, b_ in zip(pts[:-1], pts[1:]):
                mx = (a_[0] + b_[0]) / 2
                path.cubicTo(mx, a_[1] - r * 0.25, mx, b_[1] - r * 0.25, *b_)
            head = C.ease_in_out_cubic(mk)
            tail = C.ease_in_out_cubic(C.remap(t, c["motif"] + 0.5, c["motif"] + 2.6)) * 0.0
            canvas.drawPath(R.trim_path(path, tail, head), R.paint(pal.rgba("highlight", 0.9), stroke=4,
                                                                   path_effect=R.skia.DashPathEffect.Make([2, 12], 0)))
            if 0 < mk < 1:
                m = R.skia.PathMeasure(path, False)
                pos = m.getPosTan(m.getLength() * head)
                if pos:
                    R.glow(canvas, pos[0].x(), pos[0].y(), self.H * 0.03, pal.rgba("highlight"), 0.9)
        # resolution: the spark is born at the lens' upper tip and crowns the chain
        ts = c["spark"]
        if t >= ts:
            hh = C.lens_half_height(r, self.rx - self.lx)
            sx, sy = self.cx, self.cy - hh
            sc = max(C.spring(t, ts, 0.0, 1.0, freq=2.4, damping=0.33), 0)
            rot = C.spring(t, ts, -90.0, 0.0, freq=1.5, damping=0.5)
            fl = C.pulse(t, ts + 0.08, 0.04, 0.5)
            if fl > 0.01:
                R.glow(canvas, sx, sy, r * 0.9 * (0.5 + fl), pal.rgba("gold"), 0.8 * fl)
            canvas.drawPath(R.spark_path(sx, sy, r * 0.36 * sc, rot_deg=rot), R.paint(pal.rgba("gold")))
            canvas.drawPath(R.spark_path(sx, sy, r * 0.36 * sc, rot_deg=rot), R.paint(ink, stroke=3))
            ring = C.remap(t, ts, ts + 0.9)
            if 0 < ring < 1:
                canvas.drawCircle(sx, sy, r * (0.2 + 1.3 * C.ease_out_cubic(ring)),
                                  R.paint(pal.rgba("gold", 0.7 * (1 - ring)), stroke=4))
        kick = self.p["labels"].get("kicker")
        if kick:
            ka = C.ease_out_cubic(C.remap(t, 0.2, 0.8))
            R.draw_text(canvas, kick, self.W / 2, self.H * 0.075, self.f_cap, text[:3] + (ka,), align="center",
                        tracking=self.H * 0.004)
