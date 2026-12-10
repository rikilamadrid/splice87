"""Venn of discoveries: two recognisable ends (starting point left, destination right) and a small set of
discoveries (default three) that each get a large moment of their own before flying into a slot inside the
golden intersection. A travelling link threads the ends through the discoveries; the spark resolves.

Explains instead of listing: no stacked dates, one icon and a minimal label per discovery. Works at any frame
size (landscape film, 4:5 and 2:3 posters, square/portrait carousel slides) because every measure derives from
the circle radius, and a still at any time reuses the exact animation state (cover, single discovery, full Venn).

Art comes from callbacks so productions keep their own drawings:
  left_art(canvas, cx, cy, size, k)          k: 0→1 entrance
  right_art(canvas, cx, cy, size, k)
  icon_art[i](canvas, cx, cy, size, k, a)    k: 0→1 internal animation (e.g. pixels filling), a: opacity
Without callbacks neutral glyphs are drawn.
"""
from __future__ import annotations

import math

from . import core as C
from . import raster as R

DEFAULTS = {
    "size": [1920, 1080], "fps": 24, "seed": 11,
    "colors": {"ground": "#EEF0F6", "left": "#3E4A6B", "right": "#8FA3C7", "gold": "#F4C95D",
               "ink": "#25232A", "highlight": "#F4F1EA", "veil": "#24283A", "pill": "#F4F1EA",
               "text": "#25232A", "text_on_veil": "#F4F1EA", "accent": "#F4C95D", "lens": "#F3E3B5"},
    "labels": {"left_title": "STARTING POINT", "left": "An object", "right_title": "DESTINATION",
               "right": "Another object", "center_title": None, "kicker": None, "title": None,
               "corner": None},
    # [{"label": ["Line one", "line two"], "title": "Large-moment title", "line": "optional short line",
    #   "ref": 1}]
    "discoveries": [],
    "radius": 0.40,          # × frame height (landscape) — clamped so the Venn fits the width
    "max_width": 0.94,       # × frame width the two circles may span
    "center_y": 0.53,        # × frame height
    "ratio": C.DEFAULT_VENN_RATIO,
    "slot_spread": 0.56,     # slot spacing × r
    "slot_shift": 0.06,      # slots' centre below the Venn centre × r (room for the spark on the upper tip)
    "spark_lift": 0.07,      # spark above the lens' upper tip × r
    "spark_size": 0.27,      # × r
    "icon_size": 0.30,       # × r
    "label_size": 0.058,     # × r
    "big": {"y": 0.42, "icon": 0.36, "title": 0.058, "line": 0.032, "max_w": 0.82},  # × H / × W
    "timing": {"left": 0.3, "right": 1.2, "first": 2.6, "each": 3.4, "big_in": 0.45, "fly": 0.8,
               "link": 0.6, "spark_after_link": 1.3, "hold": 3.0},
    "cues": {},              # explicit overrides: {"left", "right", "d1".., "l1".., "link", "spark", "end"}
                             # dN = discovery N shown large · lN = it lands in the lens (e.g. end of its voice line)
    "highlights": True,
    "spark_d": None,
}


def _bezier(p0, p1, p2, t):
    u = 1 - t
    return (u * u * p0[0] + 2 * u * t * p1[0] + t * t * p2[0], u * u * p0[1] + 2 * u * t * p1[1] + t * t * p2[1])


class OverlapFindings:
    def __init__(self, params, left_art=None, right_art=None, icon_art=None):
        p = C.deep_merge(DEFAULTS, params)
        C.require(p, ["fonts"], "overlap_findings")
        n = len(p["discoveries"])
        if not 1 <= n <= 4:
            raise ValueError("overlap_findings: 1–4 discoveries")
        self.p, self.n = p, n
        self.W, self.H = p["size"]
        self.fps = p["fps"]
        self.left_art, self.right_art = left_art, right_art
        self.icon_art = list(icon_art or [])
        span = 2 + p["ratio"]
        self.r = min(self.H * p["radius"], self.W * p["max_width"] / span)
        self.cx, self.cy = self.W / 2, self.H * p["center_y"]
        (self.lx, _), (self.rx, _) = C.venn_centres(self.cx, self.cy, self.r, p["ratio"])
        self.d = self.rx - self.lx
        self.hh = C.lens_half_height(self.r, self.d)
        # cues
        tm = p["timing"]
        cues = {"left": tm["left"], "right": tm["right"]}
        for i in range(n):
            cues[f"d{i + 1}"] = tm["first"] + i * tm["each"]
        cues["link"] = tm["first"] + n * tm["each"] - 0.2
        cues["spark"] = cues["link"] + tm["spark_after_link"]
        cues["end"] = cues["spark"] + tm["hold"]
        cues.update(p["cues"])
        self.cues = cues
        self.duration = float(cues["end"])
        f = p["fonts"]
        r = self.r
        self.f_caps = R.font(f["sans"], max(r * 0.05, 11), wght=800)
        self.f_obj = R.font(f.get("serif_italic", f["serif"]), max(r * 0.07, 13), wght=650, SOFT=100, WONK=1)
        self.f_lab = R.font(f["sans"], max(r * p["label_size"], 11), wght=800)
        self.f_num = R.font(f["sans"], max(r * 0.05, 10), wght=800)
        b = p["big"]
        self.f_big = R.font(f["serif"], self.H * b["title"], wght=700, SOFT=100, WONK=0, opsz=144)
        self.f_bigline = R.font(f.get("serif_italic", f["serif"]), self.H * b["line"], wght=550, SOFT=100)
        self.f_bignum = R.font(f["sans"], self.H * 0.026, wght=800)
        self.f_kick = R.font(f["sans"], max(self.H * 0.020, 12), wght=800)
        self.f_title = R.font(f["serif"], max(self.H * 0.040, 16), wght=700, SOFT=100, opsz=144)
        if p.get("spark_d"):
            R.SPARK_D = p["spark_d"]

    # ------------------------------------------------------------ helpers
    def col(self, k, a=1.0):
        return C.hex_rgba(self.p["colors"][k], a)

    def slot(self, i):
        sp = self.r * self.p["slot_spread"]
        y = self.cy + (i - (self.n - 1) / 2) * sp
        return self.cx, y + self.r * self.p["slot_shift"]

    def slot_band(self, i):
        sp = self.r * self.p["slot_spread"]
        _, y = self.slot(i)
        top = -1e5 if i == 0 else y - sp / 2
        bot = 1e5 if i == self.n - 1 else y + sp / 2
        return top, bot

    def obj_pos(self, side):
        return (self.lx - self.r * 0.40, self.cy - self.r * 0.10) if side == 0 else \
            (self.rx + self.r * 0.40, self.cy - self.r * 0.10)

    def phase(self, t, i):
        """(k_big, k_fly, landed_k) for discovery i at time t."""
        tm = self.p["timing"]
        t0 = self.cues[f"d{i + 1}"]
        land = self.cues.get(f"l{i + 1}")
        fly0 = (land - tm["fly"]) if land is not None else t0 + tm["each"] - tm["fly"] - 0.25
        kb = C.ease_out_cubic(C.remap(t, t0, t0 + tm["big_in"]))
        kf = C.ease_in_out_cubic(C.remap(t, fly0, fly0 + tm["fly"]))
        land = fly0 + tm["fly"]
        return kb, kf, land

    def wrap(self, text, fnt, max_w):
        words, lines, cur = text.split(), [], ""
        for w in words:
            cand = (cur + " " + w).strip()
            if fnt.measureText(cand) <= max_w or not cur:
                cur = cand
            else:
                lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
        return lines

    # ------------------------------------------------------------ passes
    def draw_background(self, canvas, t):
        R.draw_paper(canvas, self.W, self.H, self.col("ground"), seed=3, strength=0.06)
        R.grain_overlay(canvas, self.W, self.H, C.drawing_index(t, self.fps), 0.035)

    def _icon(self, canvas, i, x, y, size, k, a):
        if i < len(self.icon_art) and self.icon_art[i]:
            self.icon_art[i](canvas, x, y, size, k, a)
        else:
            canvas.drawCircle(x, y, size * 0.3, R.paint(self.col("ink", a)))

    def _pill_label(self, canvas, lines, x, y, a, fnt=None):
        fnt = fnt or self.f_lab
        if not lines or a <= 0:
            return
        lh = fnt.getSize() * 1.18
        w = max(fnt.measureText(s) for s in lines) + fnt.getSize() * 1.1
        h = lh * len(lines) + fnt.getSize() * 0.55
        rr = R.skia.Rect(x - w / 2, y, x + w / 2, y + h)
        canvas.drawRoundRect(rr, h * 0.28 if len(lines) > 1 else h / 2, h * 0.28 if len(lines) > 1 else h / 2,
                             R.paint(self.col("pill", 0.96 * a)))
        canvas.drawRoundRect(rr, h * 0.28 if len(lines) > 1 else h / 2, h * 0.28 if len(lines) > 1 else h / 2,
                             R.paint(self.col("ink", a), stroke=max(self.r * 0.006, 1.5)))
        for j, s in enumerate(lines):
            R.draw_text(canvas, s, x, y + fnt.getSize() * 0.28 + lh * (j + 0.82), fnt, self.col("text", a),
                        align="center", tracking=fnt.getSize() * 0.04)

    def draw(self, canvas, t):
        p, cu, r = self.p, self.cues, self.r
        S = R.skia
        dr = C.drawing_index(t, self.fps)
        ink = self.col("ink")
        stroke = max(r * 0.011, 2.0)
        # ---- circles
        paths = []
        for side in (0, 1):
            t0 = cu["left"] if side == 0 else cu["right"]
            if t < t0:
                paths.append(None)
                continue
            tx = self.lx if side == 0 else self.rx
            sx = tx - r * 0.5 if side == 0 else tx + r * 0.5
            x = C.spring(t, t0, sx, tx, freq=1.6, damping=0.55)
            sc = max(C.spring(t, t0, 0.0, 1.0, freq=2.0, damping=0.42), 0.0)
            pth = R.blob_path(x, self.cy, r * sc, p["seed"] + side, dr, 0.004)
            canvas.drawPath(pth, R.paint(self.col("left" if side == 0 else "right")))
            paths.append(pth)
        both = paths[0] is not None and paths[1] is not None
        lens = R.path_op(paths[0], paths[1], "intersect") if both else None
        if lens is not None and not lens.isEmpty():
            # pale gold from the start: the intersection is where discoveries go
            k0 = C.ease_out_cubic(C.remap(t, cu["right"] + 0.3, cu["right"] + 0.9))
            canvas.drawPath(lens, R.paint(self.col("lens", k0)))
            # empty dashed places foreshadow how many discoveries are coming
            for i in range(self.n):
                _, _, land = self.phase(t, i)
                if t >= land:
                    continue
                sx_, sy_ = self.slot(i)
                canvas.drawCircle(sx_, sy_ - r * self.p["icon_size"] * 0.12, r * self.p["icon_size"] * 0.5,
                                  R.paint(self.col("ink", 0.35 * k0), stroke=max(r * 0.006, 1.5),
                                          path_effect=S.DashPathEffect.Make([r * 0.025, r * 0.02], 0)))
            # each landed discovery turns its band fully gold, with a ripple from the slot
            for i in range(self.n):
                _, _, land = self.phase(t, i)
                kg = C.ease_out_cubic(C.remap(t, land - 0.05, land + 0.45))
                if kg <= 0:
                    continue
                top, bot = self.slot_band(i)
                sx_, sy_ = self.slot(i)
                canvas.save()
                canvas.clipPath(lens, S.ClipOp.kIntersect, True)
                canvas.clipRect(S.Rect(0, top, self.W, bot))
                canvas.drawCircle(sx_, sy_, r * 1.2 * kg, R.paint(self.col("gold")))
                canvas.restore()
            # resolution pulse
            ks = C.pulse(t, cu["spark"], 0.05, 0.6)
            if ks > 0.01:
                canvas.drawPath(lens, R.paint(self.col("highlight", 0.35 * ks)))
        for pth in paths:
            if pth is not None:
                canvas.drawPath(pth, R.paint(ink, stroke=stroke))
        if p["highlights"]:
            for side, pth in enumerate(paths):
                if pth is None:
                    continue
                cx_ = self.lx if side == 0 else self.rx
                arc = S.Path()
                rect = S.Rect(cx_ - r * 0.86, self.cy - r * 0.86, cx_ + r * 0.86, self.cy + r * 0.86)
                arc.addArc(rect, 200 if side == 0 else 290, 50)
                ka = C.ease_out_cubic(C.remap(t, (cu["left"] if side == 0 else cu["right"]) + 0.3,
                                              (cu["left"] if side == 0 else cu["right"]) + 0.8))
                canvas.drawPath(arc, R.paint(self.col("highlight", 0.6 * ka), stroke=r * 0.035))
        # ---- ends: objects and their names inside the circles
        L = p["labels"]
        for side, art in ((0, self.left_art), (1, self.right_art)):
            t0 = cu["left"] if side == 0 else cu["right"]
            if t < t0 + 0.2:
                continue
            k = max(C.spring(t, t0 + 0.2, 0.0, 1.0, freq=2.2, damping=0.4), 0)
            ox, oy = self.obj_pos(side)
            if art:
                art(canvas, ox, oy, r * 0.62, k)
            else:
                canvas.drawCircle(ox, oy, r * 0.2 * k, R.paint(ink))
            la = C.ease_out_cubic(C.remap(t, t0 + 0.5, t0 + 1.0))
            if la > 0:
                title, body = (L["left_title"], L["left"]) if side == 0 else (L["right_title"], L["right"])
                on_dark = side == 0 and p["colors"].get("left_text")
                tc = C.hex_rgba(p["colors"]["left_text"]) if on_dark else (
                    C.hex_rgba(p["colors"]["right_text"]) if side == 1 and p["colors"].get("right_text") else ink)
                y0 = oy + r * 0.47
                R.draw_text(canvas, title, ox, y0, self.f_caps, tc[:3] + (la,), align="center",
                            tracking=self.f_caps.getSize() * 0.14)
                R.draw_text(canvas, body, ox, y0 + r * 0.10, self.f_obj, tc[:3] + (la,), align="center")
        # ---- discoveries resting in their slots (drawn under the large moment)
        isz = r * p["icon_size"]
        for i in range(self.n):
            kb, kf, land = self.phase(t, i)
            if t < land:
                continue
            sx_, sy_ = self.slot(i)
            sq = C.spring(t, land, 0.82, 1.0, freq=3.0, damping=0.35)
            self._icon(canvas, i, sx_, sy_ - isz * 0.12, isz * sq, 1.0, 1.0)
            # number badge
            bx, by = sx_ - isz * 0.62, sy_ - isz * 0.5
            canvas.drawCircle(bx, by, r * 0.05, R.paint(ink))
            R.draw_text(canvas, str(i + 1), bx, by + self.f_num.getSize() * 0.36, self.f_num, self.col("gold"),
                        align="center")
            la = C.ease_out_cubic(C.remap(t, land + 0.15, land + 0.55))
            self._pill_label(canvas, p["discoveries"][i].get("label", []), sx_, sy_ + isz * 0.42, la)
        # ---- travelling link (documented thread from start to destination through each discovery)
        mk = C.remap(t, cu["link"], cu["link"] + 1.2)
        if mk > 0:
            o0, o1 = self.obj_pos(0), self.obj_pos(1)
            pts = [(o0[0] + r * 0.2, o0[1])] + [self.slot(i) for i in range(self.n)] + [(o1[0] - r * 0.2, o1[1])]
            path = S.Path()
            path.moveTo(*pts[0])
            for a_, b_ in zip(pts[:-1], pts[1:]):
                side = -1 if a_[0] < self.cx else 1
                cx_ = (a_[0] + b_[0]) / 2 + side * r * 0.18
                path.quadTo(cx_, (a_[1] + b_[1]) / 2, *b_)
            head = C.ease_in_out_cubic(mk)
            fade = 1 - C.remap(t, cu["spark"] + 0.4, cu["spark"] + 1.4) * 0.5
            canvas.drawPath(R.trim_path(path, 0, head),
                            R.paint(self.col("ink", 0.75 * fade), stroke=max(r * 0.008, 2),
                                    path_effect=S.DashPathEffect.Make([r * 0.004, r * 0.03], 0)))
            if 0 < mk < 1:
                m = S.PathMeasure(path, False)
                pos = m.getPosTan(m.getLength() * head)
                if pos:
                    R.glow(canvas, pos[0].x(), pos[0].y(), r * 0.09, self.col("highlight"), 1.0)
                    canvas.drawCircle(pos[0].x(), pos[0].y(), r * 0.018, R.paint(self.col("gold")))
        # ---- spark: born at the lens' upper tip
        ts = cu["spark"]
        if t >= ts:
            sx_, sy_ = self.cx, self.cy - self.hh - r * p["spark_lift"]
            sc = max(C.spring(t, ts, 0.0, 1.0, freq=2.4, damping=0.33), 0)
            rot = C.spring(t, ts, -90.0, 0.0, freq=1.5, damping=0.5)
            fl = C.pulse(t, ts + 0.08, 0.04, 0.6)
            if fl > 0.01:
                R.glow(canvas, sx_, sy_, r * 0.9 * (0.5 + fl), self.col("gold"), 0.85 * fl)
            R.glow(canvas, sx_, sy_, r * 0.3, self.col("gold"), 0.5)
            sp = R.spark_path(sx_, sy_, r * p["spark_size"] * sc, rot_deg=rot)
            canvas.drawPath(sp, R.paint(self.col("gold")))
            canvas.drawPath(sp, R.paint(ink, stroke=stroke))
            ring = C.remap(t, ts, ts + 1.0)
            if 0 < ring < 1:
                canvas.drawCircle(sx_, sy_, r * (0.15 + 1.4 * C.ease_out_cubic(ring)),
                                  R.paint(self.col("gold", 0.8 * (1 - ring)), stroke=r * 0.012))
        # ---- frame texts
        kick = L.get("kicker")
        if kick:
            ka = C.ease_out_cubic(C.remap(t, 0.1, 0.7))
            R.draw_text(canvas, kick, self.W / 2, self.H * 0.065, self.f_kick, self.col("text", ka), align="center",
                        tracking=self.f_kick.getSize() * 0.2)
        ttl = L.get("title")
        if ttl:
            ka = C.ease_out_cubic(C.remap(t, cu["spark"] + 0.5, cu["spark"] + 1.2))
            if ka > 0:
                R.draw_text(canvas, ttl, self.W / 2, self.cy + r + (self.H - self.cy - r) * 0.62, self.f_title,
                            self.col("text", ka), align="center")
        # ---- large moment for each discovery (on top of everything)
        for i in range(self.n):
            self._big(canvas, t, i, isz)
        if L.get("corner"):
            R.draw_text(canvas, L["corner"], self.W - self.H * 0.04, self.H * 0.065, self.f_kick,
                        self.col("text", 0.9), align="right", tracking=self.f_kick.getSize() * 0.15)

    def _big(self, canvas, t, i, isz):
        p, r = self.p, self.r
        kb, kf, land = self.phase(t, i)
        if kb <= 0 or t >= land:
            return
        S = R.skia
        b = p["big"]
        d = p["discoveries"][i]
        t0 = self.cues[f"d{i + 1}"]
        # veil over the Venn
        va = 0.9 * kb * (1 - kf)
        canvas.drawRect(S.Rect(0, 0, self.W, self.H), R.paint(self.col("veil", va)))
        big = self.H * b["icon"]
        bx, by = self.W / 2, self.H * b["y"]
        tx, ty = self.slot(i)
        ty -= isz * 0.12
        ctrl = ((bx + tx) / 2 + (self.W * 0.08 if i % 2 else -self.W * 0.08), min(by, ty) - self.H * 0.12)
        x, y = _bezier((bx, by), ctrl, (tx, ty), kf)
        pop = max(C.spring(t, t0, 0.0, 1.0, freq=1.9, damping=0.45), 0)
        size = C.lerp(big * pop, isz, kf)
        rot = math.sin(kf * math.pi) * (8 if i % 2 else -8)
        k_int = C.ease_in_out_cubic(C.remap(t, t0 + 0.25, t0 + (land - t0) * 0.55))
        # disc behind the icon
        da = (1 - kf) * kb
        canvas.drawCircle(x, y, size * 0.72, R.paint(self.col("gold", 0.95 * da)))
        canvas.drawCircle(x, y, size * 0.72, R.paint(self.col("ink", da), stroke=max(r * 0.01, 2)))
        canvas.save()
        canvas.rotate(rot, x, y)
        self._icon(canvas, i, x, y, size, k_int, 1.0)
        canvas.restore()
        # number + title + line
        ta = kb * (1 - C.remap(kf, 0, 0.35))
        if ta > 0:
            ny = by - big * 0.72 - self.H * 0.035
            nr = self.H * 0.03
            canvas.drawCircle(self.W / 2, ny, nr, R.paint(self.col("accent", ta)))
            canvas.drawCircle(self.W / 2, ny, nr, R.paint(self.col("ink", ta), stroke=2.5))
            R.draw_text(canvas, str(i + 1), self.W / 2, ny + self.f_bignum.getSize() * 0.36, self.f_bignum,
                        self.col("ink", ta), align="center")
            lines = self.wrap(d.get("title", ""), self.f_big, self.W * b["max_w"])
            y0 = by + big * 0.72 + self.H * 0.075
            lh = self.f_big.getSize() * 1.08
            for j, s in enumerate(lines):
                R.draw_text(canvas, s, self.W / 2, y0 + j * lh, self.f_big, self.col("text_on_veil", ta),
                            align="center")
            if d.get("line"):
                y1 = y0 + len(lines) * lh + self.f_bigline.getSize() * 0.4
                for j, s in enumerate(self.wrap(d["line"], self.f_bigline, self.W * b["max_w"])):
                    R.draw_text(canvas, s, self.W / 2, y1 + j * self.f_bigline.getSize() * 1.25, self.f_bigline,
                                self.col("accent", ta), align="center")
            if d.get("ref"):
                f = self.f_kick
                R.draw_text(canvas, f"[{d['ref']}]", self.W - self.H * 0.045, self.H - self.H * 0.045, f,
                            self.col("text_on_veil", 0.85 * ta), align="right")

    def hit_times(self):
        """Musical hit points for the score: ends, each discovery's large moment and landing, link, spark."""
        out = {"left": self.cues["left"], "right": self.cues["right"]}
        for i in range(self.n):
            _, _, land = self.phase(0, i)
            out[f"discovery_{i + 1}_big"] = round(self.cues[f"d{i + 1}"], 3)
            out[f"discovery_{i + 1}_lands"] = round(land, 3)
        out["link"] = round(self.cues["link"], 3)
        out["spark"] = round(self.cues["spark"], 3)
        out["end"] = round(self.cues["end"], 3)
        return out
