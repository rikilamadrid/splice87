"""Animated end credits as a short sequence of still, readable cards (no crawl).

Each card holds long enough to read, enters with a staggered fade-and-rise per line and leaves with a short fade.
Card kinds:
  title      {"kicker", "number", "title", "credits": [("ROLE", "Name"), ...]}  (optional lead credits)
  roles      {"groups": [{"role": "...", "names": ["...", ...]}]}
  list       {"heading", "items": ["[1] ...", ...], "footer"}      (source cards: fixed, ≥ 12 s recommended)
  note       {"lines": ["...", ...]}
  closing    {"kicker", "name", "tagline", "small"}              (brand mark via callback)
Every card: {"kind", "t", "dur", "frame": bool}. Timings usually sit on a musical bar grid: pass `bar` and give
cards in bars with {"bars": n}; `t` is then computed in order.

Brand mark: `mark(canvas, cx, cy, size, k)` (k = 0→1 entrance) so the production keeps its master logo, or
`lockup(canvas, t_local)` to draw the production's full closing lockup instead of the stacked layout.
"""
from __future__ import annotations

from . import core as C
from . import raster as R

DEFAULTS = {
    "size": [1920, 1080], "fps": 24, "bar": None, "lead_in": 0.0, "tail": 0.0,
    "colors": {"bg": "#2C2A35", "text": "#F4F1EA", "soft": "#D6D2DC", "accent": "#F4C95D", "frame": "#F4C95D"},
    "cards": [],
    "stagger": 0.09, "enter": 0.45, "exit": 0.35,
    "corner": None,
}


class CreditsCards:
    def __init__(self, params, mark=None, lockup=None):
        p = C.deep_merge(DEFAULTS, params)
        C.require(p, ["fonts"], "credits_cards")
        if not p["cards"]:
            raise ValueError("credits_cards: no cards")
        self.p = p
        self.W, self.H = p["size"]
        self.fps = p["fps"]
        self.mark = mark
        self.lockup = lockup  # optional lockup(canvas, t_local): replaces the stacked closing texts
        t = p["lead_in"]
        self.cards = []
        for cd in p["cards"]:
            cd = dict(cd)
            if "bars" in cd and p["bar"]:
                cd["dur"] = cd["bars"] * p["bar"]
            cd.setdefault("t", t)
            cd.setdefault("dur", 3.0)
            t = cd["t"] + cd["dur"]
            self.cards.append(cd)
        self.duration = float(t + p["tail"])
        f = p["fonts"]
        u = self.H / 1080
        self.u = u
        self.f_kick = R.font(f["sans"], 26 * u, wght=800)
        self.f_role = R.font(f["sans"], 24 * u, wght=800)
        self.f_name = R.font(f["serif"], 52 * u, wght=650, SOFT=100, opsz=144)
        self.f_title = R.font(f["serif"], 76 * u, wght=700, SOFT=100, opsz=144)
        self.f_num = R.font(f["serif"], 120 * u, wght=800, SOFT=100, opsz=144)
        self.f_head = R.font(f["serif"], 56 * u, wght=700, SOFT=100, opsz=144)
        self.f_item = R.font(f["sans"], 32 * u, wght=600)
        self.f_foot = R.font(f["sans"], 24 * u, wght=500)
        self.f_note = R.font(f.get("serif_italic", f["serif"]), 40 * u, wght=550, SOFT=100)
        self.f_sig = R.font(f["sans"], 70 * u, wght=800)
        self.f_tag = R.font(f.get("serif_italic", f["serif"]), 54 * u, wght=500, SOFT=100, opsz=72)

    def col(self, k, a=1.0):
        return C.hex_rgba(self.p["colors"][k], a)

    def draw_background(self, canvas, t):
        canvas.drawRect(R.skia.Rect(0, 0, self.W, self.H), R.paint(self.col("bg")))
        R.grain_overlay(canvas, self.W, self.H, C.drawing_index(t, self.fps), 0.045)

    def card_times(self):
        return [{"n": i + 1, "kind": c["kind"], "t": round(c["t"], 3), "dur": round(c["dur"], 3)}
                for i, c in enumerate(self.cards)]

    # line alpha / rise for line j of a card
    def _line(self, t, cd, j):
        p = self.p
        t0 = cd["t"] + j * p["stagger"]
        k_in = C.ease_out_cubic(C.remap(t, t0, t0 + p["enter"]))
        last = cd is self.cards[-1]
        k_out = 0.0 if last else C.remap(t, cd["t"] + cd["dur"] - p["exit"], cd["t"] + cd["dur"])
        return k_in * (1 - k_out), (1 - k_in) * 14 * self.u

    def draw(self, canvas, t):
        for cd in self.cards:
            if cd["t"] - 0.01 <= t < cd["t"] + cd["dur"] + (1e9 if cd is self.cards[-1] else 0):
                getattr(self, "_" + cd["kind"])(canvas, t, cd)
        if self.p.get("corner"):
            R.draw_text(canvas, self.p["corner"], self.W - 48 * self.u, 56 * self.u, self.f_role,
                        self.col("accent", 0.9), align="right", tracking=3 * self.u)

    def _frame(self, canvas, t, cd):
        if not cd.get("frame"):
            return
        a, _ = self._line(t, cd, 0)
        m = 64 * self.u
        canvas.drawRoundRect(R.skia.Rect(m, m, self.W - m, self.H - m), 18 * self.u, 18 * self.u,
                             R.paint(self.col("frame", 0.8 * a), stroke=2.5 * self.u))

    def _txt(self, canvas, s, x, y, fnt, colk, a, align="center", tracking=0.0):
        if a > 0:
            R.draw_text(canvas, s, x, y, fnt, self.col(colk, a), align=align, tracking=tracking)

    def _title(self, canvas, t, cd):
        self._frame(canvas, t, cd)
        cx, u = self.W / 2, self.u
        lead = cd.get("credits", [])
        y0 = (380 if not lead else 250) * u
        a, dy = self._line(t, cd, 0)
        self._txt(canvas, cd.get("kicker", ""), cx, y0 + dy, self.f_kick, "soft", a, tracking=6 * u)
        a, dy = self._line(t, cd, 1)
        self._txt(canvas, cd.get("number", ""), cx, y0 + 170 * u + dy, self.f_num, "accent", a)
        a, dy = self._line(t, cd, 2)
        self._txt(canvas, cd.get("title", ""), cx, y0 + 310 * u + dy, self.f_title, "text", a)
        y = y0 + 430 * u
        for j, (role, name) in enumerate(lead):
            a, dy = self._line(t, cd, 4 + j)
            self._txt(canvas, role.upper(), cx, y + dy, self.f_role, "accent", a, tracking=4 * u)
            self._txt(canvas, name, cx, y + 56 * u + dy, self.f_name, "text", a)
            y += 130 * u

    def _roles(self, canvas, t, cd):
        self._frame(canvas, t, cd)
        cx, u = self.W / 2, self.u
        rows = []
        for g in cd["groups"]:
            rows.append(("role", g["role"]))
            rows += [("name", n) for n in g["names"]]
            rows.append(("gap", ""))
        rows = rows[:-1]
        hgt = sum(46 * u if k == "role" else 70 * u if k == "name" else 40 * u for k, _ in rows)
        y = self.H / 2 - hgt / 2 + 30 * u
        j = 0
        for k, s in rows:
            if k == "gap":
                y += 40 * u
                continue
            a, dy = self._line(t, cd, j)
            j += 1
            if k == "role":
                self._txt(canvas, s.upper(), cx, y + dy, self.f_role, "accent", a, tracking=4 * u)
                y += 46 * u
            else:
                y += 20 * u
                self._txt(canvas, s, cx, y + dy, self.f_name, "text", a)
                y += 50 * u

    def _list(self, canvas, t, cd):
        self._frame(canvas, t, cd)
        u = self.u
        items = cd.get("items", [])
        widest = max([self.f_item.measureText(s) for s in items] + [600 * u])
        x0 = (self.W - widest) / 2
        lh = 32 * 1.35 * u
        nfoot = len(cd["footer"] if isinstance(cd.get("footer"), list) else [cd.get("footer")] if cd.get("footer") else [])
        block = 90 * u + len(items) * (lh + 14 * u) + (40 * u + nfoot * 36 * u if nfoot else 0)
        top = (self.H - block) / 2 + 20 * u
        a, dy = self._line(t, cd, 0)
        self._txt(canvas, cd.get("heading", ""), x0, top + dy, self.f_head, "text", a, align="left")
        y = top + 90 * u
        for j, s in enumerate(items):
            a, dy = self._line(t, cd, j + 1)
            self._txt(canvas, s, x0, y + dy, self.f_item, "text", a, align="left")
            y += lh + 14 * u
        if cd.get("footer"):
            y += 40 * u
            for j, s in enumerate(cd["footer"] if isinstance(cd["footer"], list) else [cd["footer"]]):
                a, dy = self._line(t, cd, len(items) + 1 + j)
                self._txt(canvas, s, x0, y + dy, self.f_foot, "soft", a, align="left")
                y += 36 * u

    def _note(self, canvas, t, cd):
        self._frame(canvas, t, cd)
        u = self.u
        lines = cd.get("lines", [])
        y = self.H / 2 - (len(lines) - 1) * 30 * u
        for j, s in enumerate(lines):
            a, dy = self._line(t, cd, j)
            f = self.f_note if not s.startswith("·") else self.f_foot
            self._txt(canvas, s.lstrip("·").strip(), self.W / 2, y + dy, f, "text" if j == 0 else "soft", a)
            y += 60 * u

    def _closing(self, canvas, t, cd):
        u = self.u
        cx = self.W / 2
        if self.lockup:
            self.lockup(canvas, t - cd["t"])
            if cd.get("small"):
                a, dy = self._line(t, cd, 6)
                self._txt(canvas, cd["small"], cx, self.H - 70 * u + dy, self.f_role, "soft", 0.8 * a,
                          tracking=4 * u)
            return
        k = max(C.spring(t, cd["t"], 0.0, 1.0, freq=1.8, damping=0.5), 0.0)
        if self.mark:
            self.mark(canvas, cx, 400 * u, 360 * u, k)
        a, dy = self._line(t, cd, 1)
        self._txt(canvas, cd.get("kicker", ""), cx, 700 * u + dy, self.f_kick, "soft", a, tracking=8 * u)
        a, dy = self._line(t, cd, 2)
        self._txt(canvas, cd.get("name", ""), cx, 780 * u + dy, self.f_sig, "text", a, tracking=-2 * u)
        a, dy = self._line(t, cd, 4)
        self._txt(canvas, cd.get("tagline", ""), cx, 880 * u + dy, self.f_tag, "accent", a)
        if cd.get("small"):
            a, dy = self._line(t, cd, 6)
            self._txt(canvas, cd["small"], cx, self.H - 70 * u + dy, self.f_role, "soft", 0.8 * a, tracking=4 * u)
