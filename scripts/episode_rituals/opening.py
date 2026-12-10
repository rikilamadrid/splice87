"""Opening ritual: two circles meet, the intersection turns gold, the spark is born, the title lands.

Parametric by palette, texts, fonts and a cue sheet. Three choreographies:
  entry "slide": the circles hop in from the sides on alternating plucks, kiss with a squash, merge.
  entry "rise":  the circles rise like two moons on arcs and meet at the centre.
  entry "draw":  an ink line draws each circle, paint washes in, the title is stamped letter by letter.
Looks: "flat" (master colours, no outline), "ink" (boiling ink outline, paper), "night" (dark ground, glow).
Layouts: "side" (the Venn slides left, two-level name and tagline at its right, master lockup proportions)
or "below" (Venn centred, name below).
"""
from __future__ import annotations

import math

from . import core as C
from . import raster as R

DEFAULT_CUES = {
    "circles_enter": (0.25, 1.75),
    "circles_touch": (2.0, None),
    "intersection_fill": (2.5, 3.5),
    "spark": (3.5, None),
    "title": (4.0, 5.75),
    "last_hit": (6.0, None),
}

DEFAULTS = {
    "size": [1920, 1080], "fps": 24, "duration": 7.5, "seed": 7,
    "variant": {"entry": "slide", "look": "flat", "layout": "side"},
    "title": {"kicker": "THE SERIES", "name": "TITLE", "tagline": None},
    "venn": {"ratio": C.DEFAULT_VENN_RATIO},
    "title_notes": None,  # four note times; default: title start + 0, .25, .5, .75
    "boil": 0.007,
    # lockup geometry in Venn radii (r = circle radius at rest); defaults = a typical two-level side lockup
    "lockup": {"gap": 0.72, "text_dx": 0.0,
               "kicker": {"size": 0.30, "wght": 720, "tracking": 0.14, "base": -0.84},
               "name": {"size": 0.835, "wght": 800, "tracking": -0.041, "base": 0.05},
               "tagline": {"size": 0.43, "axes": {"wght": 420, "SOFT": 50, "opsz": 72}, "base": 0.68}},
}


class Opening:
    def __init__(self, params, cues=None):
        p = C.deep_merge(DEFAULTS, params)
        C.require(p, ["palette", "fonts"], "opening")
        C.require(p["fonts"], ["sans", "serif"], "opening.fonts")
        self.p = p
        self.pal = C.Palette.from_dict(p["palette"])
        self.W, self.H = p["size"]
        self.fps = p["fps"]
        self.duration = float(p["duration"])
        self.cues = C.load_cues(cues, DEFAULT_CUES) if not isinstance(cues, dict) or "cues" in (cues or {}) \
            else C.load_cues(None, {**DEFAULT_CUES, **cues})
        v = p["variant"]
        if v["entry"] not in ("slide", "rise", "draw") or v["look"] not in ("flat", "ink", "night") \
                or v["layout"] not in ("side", "below"):
            raise ValueError(f"unknown variant {v}")
        self.v = v
        self.seed = p["seed"]
        t0 = C.cue_t(self.cues, "title")
        self.notes = p["title_notes"] or [t0, t0 + 0.25, t0 + 0.5, t0 + 0.75]
        self._layout()

    # ------------------------------------------------------------ layout

    def _layout(self):
        W, H = self.W, self.H
        ratio = self.p["venn"]["ratio"]
        self.ratio = ratio
        T = self.p["title"]
        self.r0 = H * 0.25  # radius while the ritual happens at centre
        if self.v["layout"] == "side":
            # default lockup proportions: name 0.835 r, kicker 0.30 r, tagline 0.43 r,
            # gap 0.72 r; baselines at -0.84 r, 0, +0.63 r from the Venn centre.
            r = 100.0
            lk = self.p["lockup"]
            fk, fn, ft = self._fonts(r)
            name_w = R.glyph_layout(T["name"], fn, lk["name"]["tracking"] * fn.getSize())[1]
            kick_w = R.glyph_layout(T["kicker"], fk, lk["kicker"]["tracking"] * fk.getSize())[1]
            tag_w = R.glyph_layout(T["tagline"], ft)[1] if T.get("tagline") else 0
            text_w = max(name_w, kick_w, tag_w)
            total = (2 + ratio) * r + lk["gap"] * r + text_w
            k = (W * 0.80) / total
            self.r1 = r * k
            left = (W - total * k) / 2
            self.c1 = (left + (1 + ratio / 2) * self.r1, H * 0.5 + 0.0 * self.r1)
            self.text_x = left + (2 + ratio + lk["gap"] + lk["text_dx"]) * self.r1
            self.base = {"kicker": self.c1[1] + lk["kicker"]["base"] * self.r1,
                         "name": self.c1[1] + lk["name"]["base"] * self.r1,
                         "tagline": self.c1[1] + lk["tagline"]["base"] * self.r1}
            self.align = "left"
        else:
            self.r1 = H * 0.19
            self.c1 = (W / 2, H * 0.40)
            self.text_x = W / 2
            self.base = {"kicker": H * 0.745, "name": H * 0.86, "tagline": H * 0.93}
            self.align = "center"
        self.fk, self.fn, self.ft = self._fonts(self.r1 if self.v["layout"] == "side" else H * 0.16)

    def _fonts(self, r):
        f = self.p["fonts"]
        if self.v["layout"] == "side":
            lk = self.p["lockup"]
            fk = R.font(f["sans"], lk["kicker"]["size"] * r, wght=lk["kicker"]["wght"])
            fn = R.font(f["sans"], lk["name"]["size"] * r, wght=lk["name"]["wght"])
            ax = dict(lk["tagline"]["axes"])
            if ax.get("opsz") == "auto":           # optical size follows the set size (as browsers do)
                ax["opsz"] = min(144.0, max(9.0, lk["tagline"]["size"] * r))
            ft = R.font(f["serif"], lk["tagline"]["size"] * r, **ax)
        else:
            fk = R.font(f["sans"], 0.30 * r, wght=720)
            fn = R.font(f["sans"], 0.82 * r, wght=800)
            ft = R.font(f["serif"], 0.36 * r, wght=420, SOFT=50, opsz=72)
        return fk, fn, ft

    # ------------------------------------------------------------ timing helpers

    def cue(self, k):
        return C.cue_t(self.cues, k)

    def hit_times(self):
        """Exported hit list for the sound team."""
        return {
            "circles_enter": list(self.cues["circles_enter"]),
            "steps": self._steps(),
            "circles_touch": self.cue("circles_touch"),
            "intersection_fill": list(self.cues["intersection_fill"]),
            "spark": self.cue("spark"),
            "glint": self.cue("spark") + 0.1,
            "title_note_times": self.notes,
            "last_hit": self.cue("last_hit"),
        }

    def _steps(self):
        a, b = self.cues["circles_enter"]
        b = b if b is not None else a + 1.5
        n = 6
        return [round(a + i * (b - a) / n, 3) for i in range(n)]

    # ------------------------------------------------------------ circle motion

    def _circle_state(self, t):
        """Returns (cxL, cyL, cxR, cyR, r, stretchL, stretchR, squash, alphaL, alphaR)."""
        W, H = self.W, self.H
        r = self.r0
        tc = self.cue("circles_touch")
        tg0, _ = self.cues["intersection_fill"]
        d_c = r * self.ratio
        cx, cy = W / 2, H / 2
        e = self.v["entry"]
        steps = self._steps()
        squash = 0.0
        if e == "slide":
            # positions after each hop: approach from far off-screen in alternating plucks
            start = W / 2 + r * 1.06  # just outside the frame edge
            stops = [start - (start - (r + 40)) * f for f in (0.30, 0.58, 0.80, 0.92)]
            xL = xR = start
            yL = yR = 0.0
            # L hops on even steps, R on odd steps
            hop_sy = [1.0, 1.0]
            for side in (0, 1):
                hops = steps[side::2][:3]
                x = start
                y = 0.0
                for th in hops:
                    # anticipation crouch just before take-off, squash on landing
                    hop_sy[side] -= 0.10 * C.pulse(t, th - 0.07, 0.05, 0.04) * (t < th)
                    hop_sy[side] -= 0.12 * math.sin(math.pi * C.remap(t, th + 0.17, th + 0.30)) * (th + 0.17 < t < th + 0.30)
                for i, th in enumerate(hops):
                    if t >= th:
                        u = C.clamp((t - th) / 0.24)
                        x_prev = start if i == 0 else stops[i - 1] if i - 1 < len(stops) else stops[-1]
                        x_to = stops[i]
                        x = C.lerp(x_prev, x_to, C.ease_out_back(u, 1.4))
                        y = -math.sin(math.pi * C.clamp(u * 1.15)) * r * (0.32 if i == 0 else 0.22)
                if side == 0:
                    xL, yL = x, y
                else:
                    xR, yR = x, y
            # lunge: from last stop to tangent at tc
            t_l = steps[-1] + 0.25
            d_half_tan = r
            if t >= t_l:
                u = C.clamp((t - t_l) / max(tc - t_l, 1e-3))
                xL = C.lerp(xL, d_half_tan, C.ease_in_cubic(u))
                xR = C.lerp(xR, d_half_tan, C.ease_in_cubic(u))
            half = self._merge(t, tc, tg0, r, d_c)
            if t >= tc:
                xL = xR = half
                yL = yR = 0.0
            squash = self._squash(t, tc)
            cxL, cxR = cx - xL, cx + xR
            cyL, cyR = cy + yL, cy + yR
            self._hop_sy = tuple(hop_sy)
        elif e == "rise":
            a, b = self.cues["circles_enter"]
            b = b if b is not None else a + 1.5
            # two moons rise from the lower corners and meet at the centre (paths never cross)
            def moon(side, t):
                u = C.clamp((t - a - side * 0.12) / (tc - a - side * 0.12))
                sgn = -1 if side == 0 else 1
                x = C.lerp(cx + sgn * W * 0.42, cx + sgn * r, C.ease_out_cubic(u))
                y = C.lerp(H + r * 1.2, cy, C.ease_out_back(u, 1.2))
                return x, y
            cxL, cyL = moon(0, t)
            cxR, cyR = moon(1, t)
            if t >= tc:
                half = self._merge(t, tc, tg0, r, d_c)
                cxL, cxR, cyL, cyR = cx - half, cx + half, cy, cy
            squash = self._squash(t, tc)
        else:  # draw
            cxL, cxR, cyL, cyR = cx - r * 1.08, cx + r * 1.08, cy, cy
            if t >= tc - 0.25:
                u = C.clamp((t - (tc - 0.25)) / 0.25)
                h = C.lerp(r * 1.08, r, C.ease_in_cubic(u))
                cxL, cxR = cx - h, cx + h
            if t >= tc:
                half = self._merge(t, tc, tg0, r, d_c)
                cxL, cxR = cx - half, cx + half
            squash = self._squash(t, tc)
        # velocity stretch (computed numerically on the x track)
        return cxL, cyL, cxR, cyR, r, squash

    def _merge(self, t, tc, tg0, r, d_c):
        """Half-distance after contact: kiss rebound, then merge to the canonical overlap with overshoot."""
        tr = tc + (tg0 - tc) * 0.5
        if t < tr:
            u = (t - tc) / max(tr - tc, 1e-3)
            return r + r * 0.10 * math.sin(math.pi * C.clamp(u))
        return C.spring(t, tr, r, d_c / 2, freq=1.9, damping=0.42)

    def _squash(self, t, tc):
        if t < tc - 0.02:
            return 0.0
        return 0.08 * C.pulse(t, tc - 0.01, 0.03, 0.045)

    # ------------------------------------------------------------ transition to lockup

    def _lockup_mix(self, t):
        t0 = self.notes[0] - 0.12
        return C.spring(t, t0, 0.0, 1.0, freq=1.6, damping=0.62)

    # ------------------------------------------------------------ drawing

    def draw_background(self, canvas, t):
        W, H = self.W, self.H
        look = self.v["look"]
        if look == "night":
            canvas.drawRect(R.skia.Rect(0, 0, W, H), R.paint(C.hex_rgba("#2C2A35")))
            sh = R.skia.GradientShader.MakeRadial((W / 2, H * 0.45), W * 0.62,
                                                  [R.col(C.hex_rgba("#45424F")), R.col(C.hex_rgba("#22212A"))])
            canvas.drawRect(R.skia.Rect(0, 0, W, H), R.skia.Paint(Shader=sh))
            # a few twinkling four-point stars
            for i in range(26):
                x = C.hash01(self.seed, i, 1) * W
                y = C.hash01(self.seed, i, 2) * H
                tw = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(t * (1.5 + C.hash01(i, 3) * 2.5) + i))
                s = 5 + 9 * C.hash01(self.seed, i, 4)
                canvas.drawPath(R.spark_path(x, y, s), R.paint(self.pal.rgba("gold", 0.35 * tw)))
            R.grain_overlay(canvas, W, H, C.drawing_index(t, self.fps), 0.06)
        else:
            base = self.pal.rgba("bg") if look == "flat" else self.pal.rgba("paper")
            R.draw_paper(canvas, W, H, base, seed=self.seed, strength=0.05 if look == "flat" else 0.11)
            R.grain_overlay(canvas, W, H, C.drawing_index(t, self.fps), 0.03 if look == "flat" else 0.05)

    def draw(self, canvas, t):
        ps = self.push(t)
        canvas.save()
        canvas.translate(self.W / 2, self.H / 2)
        canvas.scale(ps, ps)
        canvas.translate(-self.W / 2, -self.H / 2)
        self._draw(canvas, t)
        canvas.restore()

    def _draw(self, canvas, t):
        pal, look, e = self.pal, self.v["look"], self.v["entry"]
        dr = C.drawing_index(t, self.fps)
        self._hop_sy = (1.0, 1.0)
        cxL, cyL, cxR, cyR, r, squash = self._circle_state(t)
        hsyL, hsyR = self._hop_sy
        # stretch from horizontal velocity (on twos)
        tq = C.on_twos(t, self.fps)
        h = 1 / 48
        a = self._circle_state(tq - h)
        b = self._circle_state(tq + h)
        vL = math.hypot(b[0] - a[0], b[1] - a[1]) / (2 * h)
        vR = math.hypot(b[2] - a[2], b[3] - a[3]) / (2 * h)
        angL = math.atan2(b[1] - a[1], b[0] - a[0])
        angR = math.atan2(b[3] - a[3], b[2] - a[2])
        sL = 1 + min(vL / (r * 12), 0.13)
        sR = 1 + min(vR / (r * 12), 0.13)
        if t >= self.cue("circles_touch"):
            sL, sR = 1 + (sL - 1) * 0.35, 1 + (sR - 1) * 0.35

        # lockup: move/scale the whole Venn group toward its final place
        m = self._lockup_mix(t)
        gx = C.lerp(self.W / 2, self.c1[0], m)
        gy = C.lerp(self.H / 2, self.c1[1], m)
        gs = C.lerp(1.0, self.r1 / self.r0, m)
        tf_ = self.cue("last_hit")
        tail = self.p.get("tail", {})
        gs *= 1 + tail.get("breath", 0.035) * (C.pulse(t, tf_ - 0.02, 0.07, 0.32)
                                                 - 0.35 * C.pulse(t, tf_ - 0.16, 0.12, 0.05) * (t < tf_))
        canvas.save()
        canvas.translate(gx, gy)
        canvas.scale(gs, gs)
        canvas.translate(-self.W / 2, -self.H / 2)

        boil = self.p["boil"]
        if squash > 0.002:
            # contact: short volume-preserving squash (narrower, taller) plus a flattened kiss
            sL = sR = 1 - 1.3 * squash
            angL, angR = 0.0, math.pi
        # hold: the circles keep breathing in counter-phase (ramps in after the title lands)
        live = C.smoothstep(C.remap(t, self.notes[3] + 0.4, self.notes[3] + 1.4)) * self.p.get("tail", {}).get("bob", 0.012)
        if live > 0:
            ph = 2 * math.pi * (t - self.notes[3]) / 1.7
            cyL += r * live * math.sin(ph)
            cyR += r * live * math.sin(ph + math.pi * 0.8)
        pL = R.blob_path(cxL, cyL, r, self.seed, dr, boil, sx=sL, sy=1 / sL, rot=angL,
                         squash_dir=0.0, squash=squash)
        pR = R.blob_path(cxR, cyR, r, self.seed + 1, dr, boil, sx=sR, sy=1 / sR, rot=angR,
                         squash_dir=math.pi, squash=squash)
        for i, (hs, cxx, cyy) in enumerate(((hsyL, cxL, cyL), (hsyR, cxR, cyR))):
            if abs(hs - 1) > 1e-3:
                m_ = R.skia.Matrix()
                m_.setScale(1 / math.sqrt(hs), hs, cxx, cyy + r)  # volume-preserving, about the base
                (pL if i == 0 else pR).transform(m_)

        reveal = 1.0
        wash = 1.0
        if e == "draw":
            a0, a1 = self.cues["circles_enter"]
            a1 = a1 if a1 is not None else a0 + 1.5
            reveal = C.ease_in_out_cubic(C.remap(t, a0, a0 + (a1 - a0) * 0.8))
            wash = C.ease_out_cubic(C.remap(t, a0 + (a1 - a0) * 0.55, a1 + 0.2))
        elif e == "rise":
            a0, _ = self.cues["circles_enter"]
            wash = C.remap(t, a0, a0 + 0.3)

        if look == "night":
            for (x, y, c) in ((cxL, cyL, "left"), (cxR, cyR, "right")):
                R.glow(canvas, x, y, r * 1.5, pal.rgba(c), 0.35 * wash)

        # fills
        for path, key, seed in ((pL, "left", 3), (pR, "right", 5)):
            if wash <= 0:
                continue
            if look == "flat":
                canvas.drawPath(path, R.paint(pal.rgba(key, wash)))
            else:
                if e == "draw" and wash < 1:
                    # paint washes in from the outer side
                    canvas.save()
                    canvas.clipPath(path, R.skia.ClipOp.kIntersect, True)
                    bounds = path.computeTightBounds()
                    if key == "left":
                        rect = R.skia.Rect(bounds.left() - 20, bounds.top() - 20,
                                           C.lerp(bounds.left(), bounds.right() + 40, wash), bounds.bottom() + 20)
                    else:
                        rect = R.skia.Rect(C.lerp(bounds.right(), bounds.left() - 40, wash), bounds.top() - 20,
                                           bounds.right() + 20, bounds.bottom() + 20)
                    rp = R.skia.Path()
                    rp.addRect(rect)
                    R.draw_gouache(canvas, rp, pal.rgba(key), seed=seed, edge=14, texture=0.18, drawing=dr)
                    canvas.restore()
                else:
                    canvas.drawPath(path, R.paint(pal.rgba(key, wash)))
                    if look == "ink":
                        canvas.save()
                        canvas.clipPath(path, R.skia.ClipOp.kIntersect, True)
                        q = R.skia.Paint(Shader=R.skia.PerlinNoiseShader.MakeFractalNoise(0.01, 0.04, 3, seed))
                        q.setColorFilter(R.skia.ColorFilters.Matrix(
                            [0.33, 0.33, 0.33, 0, 0, 0.33, 0.33, 0.33, 0, 0, 0.33, 0.33, 0.33, 0, 0, 0, 0, 0, 0, 0.14]))
                        q.setBlendMode(R.skia.BlendMode.kSoftLight)
                        canvas.drawPaint(q)
                        canvas.restore()

        # gold intersection rising like liquid
        g0, g1 = self.cues["intersection_fill"]
        g1 = g1 if g1 is not None else g0 + 1.0
        lens = R.path_op(pL, pR, "intersect")
        if t >= g0 - 0.05 and not lens.isEmpty():
            u = C.ease_in_out_cubic(C.remap(t, g0, g1))
            bnd = lens.computeTightBounds()
            level = C.lerp(bnd.bottom() + 4, bnd.top() - 8, u)
            amp = r * 0.05 * (1 - u) * (1 if u > 0 else 0)
            wave = R.skia.Path()
            x0, x1 = bnd.left() - 10, bnd.right() + 10
            wave.moveTo(x0, bnd.bottom() + 20)
            n = 24
            for i in range(n + 1):
                x = C.lerp(x0, x1, i / n)
                y = level + amp * math.sin(i / n * 2 * math.pi * 1.5 + t * 9)
                wave.lineTo(x, y)
            wave.lineTo(x1, bnd.bottom() + 20)
            wave.close()
            canvas.save()
            canvas.clipPath(lens, R.skia.ClipOp.kIntersect, True)
            canvas.drawPath(wave, R.paint(pal.rgba("gold")))
            if 0 < u < 1:
                hl = R.skia.Path()
                hl.moveTo(x0, level)
                for i in range(n + 1):
                    x = C.lerp(x0, x1, i / n)
                    hl.lineTo(x, level + amp * math.sin(i / n * 2 * math.pi * 1.5 + t * 9))
                canvas.drawPath(hl, R.paint(pal.rgba("highlight", 0.8), stroke=r * 0.025))
            canvas.restore()

        # ink outline (ink / draw)
        if look == "ink" or e == "draw":
            ink = pal.rgba("spark")
            pe = R.skia.DiscretePathEffect.Make(10.0, 0.9, dr)
            for path in (pL, pR):
                sub = R.trim_path(path, 0.0, reveal) if reveal < 1 else path
                canvas.drawPath(sub, R.paint(ink, stroke=r * 0.028, path_effect=pe))
                if reveal < 1 and reveal > 0:
                    # pen nib
                    meas = R.skia.PathMeasure(path, False)
                    pos = meas.getPosTan(meas.getLength() * reveal)
                    if pos:
                        canvas.drawCircle(pos[0].x(), pos[0].y(), r * 0.03, R.paint(ink))
            if t >= g0 and not lens.isEmpty():
                canvas.drawPath(lens, R.paint(ink, stroke=r * 0.02, path_effect=pe))

        # brush reflections once circles settle: `highlight_d` (SVG path in a circle of radius 113 centred
        # on 0,0; the right circle gets its mirror image) or a generic crescent
        hr = C.ease_out_cubic(C.remap(t, g0 + 0.2, g0 + 0.75))
        if hr > 0:
            for side, (x, y) in ((-1, (cxL, cyL)), (1, (cxR, cyR))):
                k = r / 113.0
                hd = self.p.get("highlight_d") or "M-84 -42C-74 -63 -50 -80 -24 -86C-47 -71 -65 -58 -84 -42Z"
                hp = R.svg_path(hd)
                m_ = R.skia.Matrix()
                m_.setScale(k * (1 if side < 0 else -1), k)
                m_.postTranslate(x, y)
                hp.transform(m_)
                canvas.save()
                bb = hp.computeTightBounds()
                if side < 0:
                    clip = R.skia.Rect(bb.left() - 2, bb.top() - 2, C.lerp(bb.left(), bb.right() + 2, hr), bb.bottom() + 2)
                else:
                    clip = R.skia.Rect(C.lerp(bb.right(), bb.left() - 2, hr), bb.top() - 2, bb.right() + 2, bb.bottom() + 2)
                canvas.clipRect(clip)
                canvas.drawPath(hp, R.paint(pal.rgba("highlight", self.p.get("highlight_alpha", 0.74))))
                canvas.restore()

        # spark
        ts = self.cue("spark")
        tf = self.cue("last_hit")
        if t >= ts:
            sc = max(C.spring(t, ts, 0.0, 1.0, freq=2.6, damping=0.33), 0)
            sc *= 1 + 0.14 * C.pulse(t, tf, 0.05, 0.25)
            rot = C.spring(t, ts, -90.0, 0.0, freq=1.6, damping=0.5)
            cxs = (cxL + cxR) / 2
            cys = (cyL + cyR) / 2
            flash = C.pulse(t, ts + 0.1, 0.03, 0.35)
            if flash > 0.01:
                R.glow(canvas, cxs, cys, r * 1.4 * (0.6 + flash), pal.rgba("highlight"), 0.85 * flash)
            self.spark_state = (cxs, cys, r * 1.15 * sc, rot, canvas.getTotalMatrix())   # for subclasses
            if not getattr(self, "hide_spark", False):
                canvas.drawPath(R.spark_path(cxs, cys, r * 1.15 * sc, rot_deg=rot), R.paint(pal.rgba("spark")))
            # little sparks flying out on the flash
            fl = C.remap(t, ts + 0.08, ts + 0.75)
            if 0 < fl < 1:
                for i in range(4):
                    ang = math.radians(45 + 90 * i)
                    dist = r * (0.55 + 0.9 * C.ease_out_cubic(fl))
                    s = r * 0.16 * (1 - fl)
                    canvas.drawPath(R.spark_path(cxs + math.cos(ang) * dist, cys + math.sin(ang) * dist, s),
                                    R.paint(pal.rgba("gold" if look != "flat" else "spark", 0.9 * (1 - fl))))
            # last hit: a ring
            ring = C.remap(t, tf, tf + 0.6)
            if 0 < ring < 1:
                canvas.drawCircle(cxs, cys, r * (0.35 + 0.9 * C.ease_out_cubic(ring)),
                                  R.paint(pal.rgba("gold", 0.6 * (1 - ring)), stroke=r * 0.02 * (1 - ring) + 1))
        canvas.restore()

        self.draw_title(canvas, t)

    # ------------------------------------------------------------ title

    def draw_title(self, canvas, t):
        T = self.p["title"]
        pal = self.pal
        look = self.v["look"]
        ink = pal.rgba("spark") if look != "night" else pal.rgba("highlight")
        n1, n2, n3, n4 = self.notes
        stamp = self.v["entry"] == "draw"
        # kicker on note 1, letter cascade
        trk = self.p["lockup"]["kicker"]["tracking"] if self.v["layout"] == "side" else 0.14
        self._letters(canvas, T["kicker"], self.fk, self.base["kicker"], trk * self.fk.getSize(), n1, 0.018,
                      ink, drop=0.5, stamp=stamp)
        # name in three groups on notes 2, 3, 4 (last one longest, with a bounce)
        name = T["name"]
        k = len(name)
        g = [0, int(round(k * 0.36)), int(round(k * 0.7)), k]
        starts = [n2, n3, n4]
        ntr = self.p["lockup"]["name"]["tracking"] if self.v["layout"] == "side" else -0.041
        items, total = R.glyph_layout(name, self.fn, ntr * self.fn.getSize())
        x0 = self.text_x - (total / 2 if self.align == "center" else 0)
        if self.v["layout"] == "side":
            x0 += self.p["lockup"]["name"].get("dx", 0.0) * self.r1
        # last hit: a glint sweeps across the name (drawn per glyph, riding the ripple)
        self._glint = None
        tf = self.cue("last_hit")
        gw = C.remap(t, tf + 0.1, tf + 0.85)
        if 0 < gw < 1:
            sz = self.fn.getSize()
            bx = x0 - sz + (total + 2 * sz) * C.ease_in_out_cubic(gw)
            gp = R.paint((1, 1, 1, 1))
            gp.setShader(R.skia.GradientShader.MakeLinear(
                [(bx - sz * 0.9, 0), (bx + sz * 0.9, 0)],
                [R.col(pal.rgba("gold", 0.0)), R.col(pal.rgba("gold", 0.95)), R.col(pal.rgba("gold", 0.0))],
                [0.0, 0.5, 1.0]))
            self._glint = gp
        for gi in range(3):
            for j in range(g[gi], g[gi + 1]):
                ch, dx, w = items[j]
                tt = starts[gi] + (j - g[gi]) * 0.028
                self._glyph(canvas, ch, x0 + dx, self.base["name"], self.fn, tt, ink, big=True, stamp=stamp,
                            idx=j, last=(gi == 2))
        # tagline: written on after the last note
        if T.get("tagline"):
            tl0 = n4 + 0.35
            u = C.ease_out_cubic(C.remap(t, tl0, tl0 + 0.7))
            if u > 0:
                col = pal.rgba("spark") if look != "night" else pal.rgba("gold")
                items, total = R.glyph_layout(T["tagline"], self.ft)
                x = self.text_x - (total / 2 if self.align == "center" else 0)
                canvas.save()
                canvas.clipRect(R.skia.Rect(x - 10, self.base["tagline"] - self.ft.getSize() * 1.2,
                                            x + total * u + 4, self.base["tagline"] + self.ft.getSize() * 0.5))
                R.draw_text(canvas, T["tagline"], x, self.base["tagline"] + (1 - u) * 6, self.ft, col)
                canvas.restore()

    def _letters(self, canvas, text, fnt, base, tracking, t0, stagger, rgba, drop=0.5, stamp=False):
        items, total = R.glyph_layout(text, fnt, tracking)
        x0 = self.text_x - (total / 2 if self.align == "center" else 0)
        for j, (ch, dx, w) in enumerate(items):
            self._glyph(canvas, ch, x0 + dx, base, fnt, t0 + j * stagger, rgba, big=False, stamp=stamp, idx=j)

    def _glyph(self, canvas, ch, x, y, fnt, t0, rgba, big=False, stamp=False, idx=0, last=False):
        t = self._clock
        if t < t0 or ch == " ":
            return
        size = fnt.getSize()
        if stamp:
            # stamped: drops onto paper, two misregistered passes converge
            u = C.remap(t, t0, t0 + 0.16)
            s = C.lerp(1.6, 1.0, C.ease_out_cubic(u))
            a = C.ease_out_cubic(C.remap(t, t0, t0 + 0.06))
            off = (1 - C.ease_out_cubic(C.remap(t, t0 + 0.05, t0 + 0.45))) * size * 0.07
            canvas.save()
            canvas.translate(x + fnt.measureText(ch) / 2, y - size * 0.35)
            canvas.scale(s, s)
            canvas.translate(-(x + fnt.measureText(ch) / 2), -(y - size * 0.35))
            if off > 0.3:
                canvas.drawString(ch, x + off, y + off * 0.6, fnt, R.paint(self.pal.rgba("gold", a * 0.9)))
                canvas.drawString(ch, x - off * 0.6, y - off * 0.3, fnt, R.paint(self.pal.rgba("right", a * 0.6)))
            canvas.drawString(ch, x, y, fnt, R.paint(rgba[:3] + (rgba[3] * a,)))
            canvas.restore()
            return
        freq, damp = (2.4, 0.34) if not last else (2.0, 0.28)
        dy = C.spring(t, t0, size * (0.42 if big else 0.3), 0.0, freq=freq, damping=damp + 0.04)
        if big:
            dy -= size * self.p.get("tail", {}).get("ripple", 0.09) * C.pulse(t, self.cue("last_hit") + 0.028 * idx,
                                                                               0.07, 0.16)
        sc = C.spring(t, t0, 0.3, 1.0, freq=freq * 1.1, damping=damp + 0.06)
        a = C.ease_out_cubic(C.remap(t, t0, t0 + 0.1))
        rot = C.spring(t, t0, (8 if idx % 2 else -8), 0.0, freq=2.2, damping=0.4)
        cxg = x + fnt.measureText(ch) / 2
        canvas.save()
        canvas.translate(cxg, y + dy)
        canvas.rotate(rot)
        canvas.scale(sc, max(sc, 0.05) * (1 + 0.08 * C.pulse(t, t0 + 0.12, 0.04, 0.12)))
        canvas.translate(-cxg, -y)
        canvas.drawString(ch, x, y, fnt, R.paint(rgba[:3] + (rgba[3] * a,)))
        if big and getattr(self, "_glint", None) is not None:
            canvas.drawString(ch, x, y, fnt, self._glint)
        canvas.restore()

    # ------------------------------------------------------------ frame entry

    def frame(self, canvas, t, background=True):
        self._clock = t
        if background:
            self.draw_background(canvas, t)
        self.draw(canvas, t)

    def push(self, t):
        """Slow push-in over the hold, so the end never reads as a freeze."""
        a = self.notes[3]
        return 1 + self.p.get("tail", {}).get("push", 0.02) * C.ease_in_out_cubic(C.remap(t, a, self.duration))
