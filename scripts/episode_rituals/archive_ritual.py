"""Archive ritual: a drawer opens, the episode's record card is filed, the drawer closes, the brass number
plate lands, and the episode's artefact settles into its lit niche while a short motif plays.

Generic: wood/brass colours, texts (number, title, subtitle, status line), cue times; the artefact and the card
are callbacks `artefact(canvas, cx, cy, size, k, rot_deg)` and `card(canvas, x, y, w, h)` so the production keeps its
art. Laid out on a 1080 × 1350 niche design centred in the frame, with empty neighbour niches for scale.
Keep the status line ("proposal") whenever the archive itself is not approved.
"""
from __future__ import annotations

import math

from . import core as C
from . import raster as R

DEFAULT_CUES = {"drawer_open": [0.2, 1.0], "card": [1.75, 2.3], "drawer_close": 3.75, "plate": 4.91,
                "motif": [5.0, 7.4], "end": 8.0}

DEFAULTS = {
    "size": [1920, 1080], "fps": 24, "seed": 21,
    "colors": {"wall": "#7C5537", "panel": "#553A26", "niche": "#352A23", "shelf": "#7C5537", "drawer": "#9A6C42",
               "tab": "#3E4A6B", "light": "#FFF1CC", "ink": "#262422", "text": "#FFF8EC", "text_soft": "#EBD8BC",
               "status": "#F5C451", "brass_hi": "#EFCB6C", "brass": "#D2A443", "brass_lo": "#A98030",
               "brass_ink": "#382810"},
    "texts": {"heading": "Niche Nº 001", "status": "PROPOSAL · PENDING APPROVAL", "plate": "Nº 001",
              "title": "Episode title", "subtitle": "Field · lead", "tab": "Card 001",
              "corner": None},  # screen-space tag kept on for the whole ritual (e.g. "PROPOSAL")
    "cues": DEFAULT_CUES,
    # camera on the 1080×1350 niche design: close on the drawer, tilt up to the niche before the plate lands
    "camera": {"start": [1.32, 940.0], "end": [1.0, 675.0], "move": None},
}


class ArchiveRitual:
    def __init__(self, params, artefact=None, card=None):
        p = C.deep_merge(DEFAULTS, params)
        C.require(p, ["fonts"], "archive_ritual")
        self.p = p
        self.W, self.H = p["size"]
        self.fps = p["fps"]
        self.c = {**DEFAULT_CUES, **p["cues"]}
        self.duration = float(self.c["end"])
        self.artefact, self.card = artefact, card
        self.s = self.H / 1350 * 0.985
        self.ox = (self.W - 1080 * self.s) / 2
        self.oy = (self.H - 1350 * self.s) / 2
        f = p["fonts"]
        self.f_head = R.font(f["serif"], 56, wght=650, SOFT=100, WONK=1, opsz=144)
        self.f_caps = R.font(f["sans"], 28, wght=700)
        self.f_plate = R.font(f["sans"], 48, wght=800)
        self.f_title = R.font(f.get("serif_italic", f["serif"]), 40, wght=620, SOFT=100, WONK=1)
        self.f_tab = R.font(f["sans"], 28, wght=800)

    def col(self, k, a=1.0):
        return C.hex_rgba(self.p["colors"][k], a)

    def draw_background(self, canvas, t):
        canvas.drawRect(R.skia.Rect(0, 0, self.W, self.H), R.paint(self.col("wall")))
        R.grain_overlay(canvas, self.W, self.H, C.drawing_index(t, self.fps), 0.05)

    def draw(self, canvas, t):
        p, c = self.p, self.c
        S = R.skia
        cam = p["camera"]
        mv = cam["move"] or [c["drawer_close"] - 0.1, c["plate"] + 0.25]
        k = C.ease_in_out_cubic(C.remap(t, mv[0], mv[1]))
        z = C.lerp(cam["start"][0], cam["end"][0], k)
        cyd = C.lerp(cam["start"][1], cam["end"][1], k)
        canvas.save()
        canvas.translate(self.W / 2, self.H / 2)
        canvas.scale(self.s * z, self.s * z)
        canvas.translate(-540, -cyd)
        # neighbour niches, empty and dim (the archive grows)
        for dx in (-1120, 1120):
            canvas.drawRoundRect(S.Rect(40 + dx, 40, 1040 + dx, 1310), 12, 12, R.paint(self.col("panel", 0.85)))
            canvas.drawRect(S.Rect(120 + dx, 190, 960 + dx, 890), R.paint(self.col("niche", 0.8)))
            canvas.drawRect(S.Rect(120 + dx, 190, 960 + dx, 890), R.paint(self.col("ink"), stroke=8))
        canvas.drawRoundRect(S.Rect(40, 40, 1040, 1310), 12, 12, R.paint(self.col("panel")))
        canvas.drawRect(S.Rect(120, 190, 960, 890), R.paint(self.col("niche")))
        # light comes on with the motif
        m0, m1 = c["motif"]
        lk = C.ease_out_cubic(C.remap(t, m0 - 0.1, m0 + 0.5))
        if lk > 0:
            sh = S.GradientShader.MakeRadial((540, 198), 820, [R.col(self.col("light", 0.55 * lk)),
                                                               R.col(self.col("light", 0))])
            canvas.save()
            canvas.clipRect(S.Rect(128, 198, 952, 798))
            canvas.drawRect(S.Rect(128, 198, 952, 798), S.Paint(Shader=sh))
            canvas.restore()
        canvas.drawRect(S.Rect(120, 190, 960, 890), R.paint(self.col("ink"), stroke=8))
        sp = R.svg_path("M120 890h840l-40-40H160Z")
        canvas.drawPath(sp, R.paint(self.col("shelf")))
        canvas.drawPath(sp, R.paint(self.col("ink"), stroke=5))
        canvas.drawOval(S.Rect(310, 834, 770, 870), R.paint((0, 0, 0, 0.35)))
        stand = R.svg_path("M420 852 L470 720 H610 L660 852Z")
        canvas.drawPath(stand, R.paint(self.col("panel")))
        canvas.drawPath(stand, R.paint(self.col("ink"), stroke=4))
        # artefact: descends into the niche on the motif, small settle
        land = m0 + 0.8
        if t >= m0 - 0.2:
            y = C.spring(t, m0 - 0.2, 60.0, 560.0, freq=1.3, damping=0.55)
            rot = C.spring(t, m0 - 0.2, 8.0, -5.0, freq=1.1, damping=0.45)
            k = C.ease_out_cubic(C.remap(t, m0 - 0.2, m0 + 0.2))
            canvas.save()
            canvas.clipRect(S.Rect(128, 198, 952, 882))
            if self.artefact:
                self.artefact(canvas, 540, y, 385, k, rot)
            else:
                canvas.drawRect(S.Rect(540 - 150, y - 150, 540 + 150, y + 150), R.paint(self.col("tab")))
            canvas.restore()
            fl = C.pulse(t, land, 0.04, 0.5)
            if fl > 0.01:
                R.glow(canvas, 540, 560, 360, self.col("light"), 0.35 * fl)
        # plate slides in and catches the light
        tp = c["plate"]
        if t >= tp - 0.35:
            x = C.spring(t, tp - 0.35, -520.0, 0.0, freq=2.0, damping=0.55)
            canvas.save()
            canvas.translate(x, 0)
            g = S.GradientShader.MakeLinear([(0, 912), (0, 1008)], [R.col(self.col("brass_hi")), R.col(self.col("brass")),
                                                                    R.col(self.col("brass_lo"))], [0, 0.55, 1])
            canvas.drawRoundRect(S.Rect(375, 912, 705, 1008), 7, 7, S.Paint(Shader=g, AntiAlias=True))
            canvas.drawRoundRect(S.Rect(375, 912, 705, 1008), 7, 7, R.paint(self.col("brass_lo"), stroke=3))
            for sx in (385, 695):
                canvas.drawCircle(sx, 960, 3.2, R.paint(self.col("brass_lo")))
            R.draw_text(canvas, p["texts"]["plate"], 540, 979, self.f_plate, self.col("brass_ink"), align="center",
                        tracking=4)
            # glint sweep
            gk = C.remap(t, tp + 0.05, tp + 0.55)
            if 0 < gk < 1:
                gx = C.lerp(360, 720, gk)
                canvas.save()
                canvas.clipRect(S.Rect(375, 912, 705, 1008))
                path = R.path_from_points([(gx, 900), (gx + 40, 900), (gx + 10, 1020), (gx - 30, 1020)])
                canvas.drawPath(path, R.paint((1, 1, 1, 0.55)))
                canvas.restore()
            canvas.restore()
        # drawer and card
        d0, d1 = c["drawer_open"]
        dc = c["drawer_close"]
        open_ = C.ease_out_back(C.remap(t, d0, d1), 1.1) * (1 - C.ease_in_out_cubic(C.remap(t, dc - 0.35, dc)))
        dy = 70 * open_
        cs, ce = c["card"]
        if self.card and cs - 0.8 <= t <= ce + 0.2:
            k = C.ease_in_out_cubic(C.remap(t, cs - 0.8, ce))
            cx_ = C.lerp(1300, 540, k)
            cy_ = C.lerp(420, 1180 + dy, k) - math.sin(math.pi * k) * 120
            sc = C.lerp(1.0, 0.55, k)
            canvas.save()
            canvas.translate(cx_, cy_)
            canvas.rotate(C.lerp(14, 0, k))
            canvas.scale(sc, sc)
            self.card(canvas, -160, -200, 320, 400)
            canvas.restore()
        filed = t >= ce
        tab_y = 1150 + dy if filed or open_ < 0.05 else 1150 + dy + 40 * (1 - open_)
        canvas.drawRoundRect(S.Rect(360, tab_y, 720, tab_y + 60), 4, 4, R.paint(self.col("tab")))
        canvas.drawRoundRect(S.Rect(360, tab_y, 720, tab_y + 60), 4, 4, R.paint(self.col("ink"), stroke=3))
        R.draw_text(canvas, p["texts"]["tab"], 540, tab_y + 40, self.f_tab, self.col("text"), align="center",
                    tracking=4)
        canvas.drawRoundRect(S.Rect(330, 1180 + dy, 750, 1290 + dy), 8, 8, R.paint(self.col("drawer")))
        canvas.drawRoundRect(S.Rect(330, 1180 + dy, 750, 1290 + dy), 8, 8, R.paint(self.col("ink"), stroke=5))
        canvas.drawRoundRect(S.Rect(500, 1225 + dy, 580, 1243 + dy), 6, 6, R.paint(self.col("brass")))
        # texts
        R.draw_text(canvas, p["texts"]["heading"], 540, 120, self.f_head, self.col("text"), align="center")
        R.draw_text(canvas, p["texts"]["status"], 540, 166, self.f_caps, self.col("status"), align="center",
                    tracking=4.5)
        ta = C.ease_out_cubic(C.remap(t, land + 0.4, land + 1.0))
        if ta > 0:
            R.draw_text(canvas, p["texts"]["title"], 540, 1086 + (1 - ta) * 10, self.f_title, self.col("text", ta),
                        align="center")
            R.draw_text(canvas, p["texts"]["subtitle"], 540, 1140, self.f_caps, self.col("text_soft", ta),
                        align="center", tracking=4.5)
        canvas.restore()
        if p["texts"].get("corner"):
            f = R.font(p["fonts"]["sans"], self.H * 0.022, wght=800)
            w = R.glyph_layout(p["texts"]["corner"], f, 3)[1]
            x, y = self.W - w - self.H * 0.06, self.H * 0.07
            canvas.drawRoundRect(R.skia.Rect(x - 18, y - self.H * 0.035, x + w + 18, y + self.H * 0.015), 8, 8,
                                 R.paint(self.col("panel", 0.9)))
            R.draw_text(canvas, p["texts"]["corner"], x, y, f, self.col("status"), tracking=3)
