"""Board → full-screen world transition: the last chalk stroke lands, chalk turns into paint, the paint blooms
from the drawing until the explanation's world fills the screen.

Generic and parametric: board colours, chalk strokes (SVG path data in board units), the paint colour of each
stroke and optional fills, focal point, cue times. The world is a callback `world(canvas, t)` drawn full-frame
inside the bloom, so the production keeps its own art. Use it as the first layer of a longer piece, or render
alone with a flat world for a template preview.
"""
from __future__ import annotations

import math

from . import core as C
from . import raster as R

DEFAULTS = {
    "size": [1920, 1080], "fps": 24, "duration": 4.0, "seed": 5,
    "board": {"color": "#2B4943", "rail": "#6E4A30", "chalk": "#F6EEDC", "units": [1000, 560]},
    # where the board sits in frame at t=0 (x, y, w) — default: the board fills the frame with a rail below
    "board_frame": None,
    "strokes": [],  # {"d": "...", "width": 7, "paint": "#hex", "fill": "#hex"|null, "t": [a, b]|null}
    "focal": [0.5, 0.5],  # board-normalised
    "cues": {"chalk": [0.05, 1.1], "paint": [0.9, 2.4], "full": 2.4},
    "world_ground": "#EEF0F6",
    "push": 1.12,  # camera push toward the focal point over the transition
    "rim": None,  # colour of the wet rim at the bloom edge (default: first stroke's paint)
}


class BoardToWorld:
    def __init__(self, params, world=None):
        p = C.deep_merge(DEFAULTS, params)
        if not p["strokes"]:
            raise ValueError("board_world: at least one stroke")
        for s in p["strokes"]:
            C.require(s, ["d"], "board_world.stroke")
            C.parse_svg_path(s["d"])
        self.p = p
        self.W, self.H = p["size"]
        self.fps = p["fps"]
        self.duration = float(p["duration"])
        self.world = world
        bu = p["board"]["units"]
        if p["board_frame"]:
            x, y, w = p["board_frame"]
        else:
            w = self.W * 1.02
            x, y = (self.W - w) / 2, (self.H - w * bu[1] / bu[0]) / 2 - self.H * 0.02
        self.bx, self.by, self.bs = x, y, w / bu[0]
        self.paths = [R.svg_path(s["d"]) for s in p["strokes"]]

    # board units → frame
    def to_frame(self, u, v):
        return self.bx + u * self.bs, self.by + v * self.bs

    def focal_frame(self):
        bu = self.p["board"]["units"]
        return self.to_frame(self.p["focal"][0] * bu[0], self.p["focal"][1] * bu[1])

    def camera(self, t):
        cues = self.p["cues"]
        u = C.ease_in_out_cubic(C.remap(t, cues["paint"][0], cues["full"] + 0.4))
        return C.lerp(1.0, self.p["push"], u)

    def bloom_radius(self, t):
        cues = self.p["cues"]
        a = cues["paint"][1] - 0.55
        u = C.ease_in_cubic(C.remap(t, a, cues["full"]))
        return u * math.hypot(self.W, self.H) * 1.05

    def draw_background(self, canvas, t):
        canvas.drawRect(R.skia.Rect(0, 0, self.W, self.H), R.paint(C.hex_rgba(self.p["world_ground"])))

    def draw(self, canvas, t, world_t=None):
        p, cues = self.p, self.p["cues"]
        fx, fy = self.focal_frame()
        z = self.camera(t)
        rad = self.bloom_radius(t)
        full = t >= cues["full"]
        if full:
            canvas.drawRect(R.skia.Rect(0, 0, self.W, self.H), R.paint(C.hex_rgba(p["world_ground"])))
            if self.world:
                self.world(canvas, t if world_t is None else world_t)
            return
        canvas.save()
        canvas.translate(fx, fy)
        canvas.scale(z, z)
        canvas.translate(-fx, -fy)
        self._board(canvas, t, strokes=False)
        canvas.restore()
        if rad > 0:
            # the world blooms out from behind the painted drawing
            mask = R.blob_path(fx, fy, max(rad, 1), self.p["seed"], C.drawing_index(t, self.fps), 0.05, n=72)
            canvas.save()
            canvas.clipPath(mask, R.skia.ClipOp.kIntersect, True)
            canvas.drawRect(R.skia.Rect(0, 0, self.W, self.H), R.paint(C.hex_rgba(p["world_ground"])))
            if self.world:
                self.world(canvas, t if world_t is None else world_t)
            canvas.restore()
            rim = p.get("rim") or p["strokes"][0].get("paint", "#3E4A6B")
            canvas.drawPath(mask, R.paint(C.hex_rgba(rim, 0.9),
                                          stroke=10 + 22 * (1 - C.remap(t, cues["paint"][1] - 0.5, cues["full"])),
                                          filt=R.gouache_filter(self.p["seed"], 8)))
        canvas.save()
        canvas.translate(fx, fy)
        canvas.scale(z, z)
        canvas.translate(-fx, -fy)
        self._strokes(canvas, t)
        canvas.restore()

    def _board(self, canvas, t, strokes=True):
        p, cues = self.p, self.p["cues"]
        b = p["board"]
        bu = b["units"]
        x0, y0 = self.to_frame(0, 0)
        x1, y1 = self.to_frame(bu[0], bu[1])
        # wall behind the board (in case the push reveals it) and board slab
        canvas.drawRect(R.skia.Rect(0, 0, self.W, self.H), R.paint(C.mix(C.hex_rgba(b["color"]), (0, 0, 0, 1), 0.35)))
        canvas.drawRect(R.skia.Rect(x0, y0, x1, y1), R.paint(C.hex_rgba(b["color"])))
        # chalk haze (old erased marks)
        haze = R.skia.Paint(Shader=R.skia.PerlinNoiseShader.MakeFractalNoise(0.004, 0.009, 3, self.p["seed"]))
        haze.setColorFilter(R.skia.ColorFilters.Matrix([0, 0, 0, 0, 1, 0, 0, 0, 0, 0.96, 0, 0, 0, 0, 0.88,
                                                        0.16, 0, 0, 0, -0.03]))
        canvas.save()
        canvas.clipRect(R.skia.Rect(x0, y0, x1, y1))
        canvas.drawPaint(haze)
        canvas.restore()
        rail_h = 22 * self.bs
        canvas.drawRect(R.skia.Rect(x0 - 10, y1 - rail_h * 0.2, x1 + 10, y1 + rail_h),
                        R.paint(C.hex_rgba(b["rail"])))
        if strokes:
            self._strokes(canvas, t)

    def _strokes(self, canvas, t):
        p, cues = self.p, self.p["cues"]
        b = p["board"]
        pu = C.remap(t, cues["paint"][0], cues["paint"][1])
        chalk = C.hex_rgba(b["chalk"])
        dr = C.drawing_index(t, self.fps)
        canvas.save()
        canvas.translate(self.bx, self.by)
        canvas.scale(self.bs, self.bs)
        for i, (s, path) in enumerate(zip(p["strokes"], self.paths)):
            tw = s.get("t")
            rev = 1.0 if not tw else C.ease_in_out_cubic(C.remap(t, tw[0], tw[1]))
            if rev <= 0:
                continue
            sub = R.trim_path(path, 0, rev) if rev < 1 else path
            w = s.get("width", 7.0)
            # fill wash first (under the line)
            if s.get("fill") and pu > 0:
                fa = C.ease_out_cubic(C.remap(pu, 0.25, 1.0))
                canvas.save()
                canvas.clipPath(path, R.skia.ClipOp.kIntersect, True)
                bnd = path.computeTightBounds()
                lvl = C.lerp(bnd.bottom() + 4, bnd.top() - 4, fa)
                rp = R.skia.Path()
                rp.addRect(R.skia.Rect(bnd.left() - 6, lvl, bnd.right() + 6, bnd.bottom() + 6))
                R.draw_gouache(canvas, rp, C.hex_rgba(s["fill"]), seed=i + 3, edge=5, texture=0.2, drawing=dr)
                canvas.restore()
            if pu < 1:
                R.draw_chalk(canvas, sub, chalk[:3] + (chalk[3] * (1 - pu),), w, seed=i * 13 + dr % 3)
            if pu > 0:
                pc = C.hex_rgba(s.get("paint", "#3E4A6B"))
                pw = C.lerp(w * 0.6, s.get("paint_width", w * 1.9), C.ease_out_back(pu, 1.2))
                canvas.drawPath(sub, R.paint(pc[:3] + (min(1, pu * 1.6),), stroke=pw,
                                             filt=R.gouache_filter(i + 11, 3.5)))
        canvas.restore()
