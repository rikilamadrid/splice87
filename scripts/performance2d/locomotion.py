"""Varied locomotion for characters that hop, scoot, lean-walk and spin, written as exact root arrays.

Springs make poor ballistics, so travel is computed directly: each move writes ``root.x``, ``root.y``,
``root.scale`` (depth), ``root.stretch`` (squash on contacts), ``root.rot`` (lean) and ``root.facing`` (a
turn) from its start time on, holding the arrival until the next move takes over. Every move takes a little
seeded variation (height, timing, apex position, lean) so no two arcs on screen are the same. Standard
library only.
"""
import math
import random


def _ease(u):
    u = max(0.0, min(1.0, u))
    return u * u * (3 - 2 * u)


class Locomotion:
    """Author a sequence of moves for one character, then ``apply(character)``.

    Positions are in the character's screen units (pixels) and ``scale`` is the depth multiplier. Moves
    are laid down in time order; ``busy`` collects the spans so idle acting can stay out of the way.
    """

    CHANNELS = ("x", "y", "scale", "stretch", "rot", "facing")

    def __init__(self, n, fps, x, y, scale=1.0, seed=0):
        self.n, self.fps = n, fps
        self.state = {"x": float(x), "y": float(y), "scale": float(scale), "stretch": 0.0, "rot": 0.0, "facing": 1.0}
        self.arr = {c: [self.state[c]] * n for c in self.CHANNELS}
        self.rand = random.Random(seed)
        self.busy = []
        self.used = []

    # ------------------------------------------------------------------ plumbing
    def _frames(self, t0, t1):
        return range(max(0, int(math.floor(t0 * self.fps))), min(self.n, int(math.ceil(t1 * self.fps)) + 1))

    def _write(self, t0, t1, fn, end):
        """fn(t) -> dict of channel values for t0 <= t < t1; afterwards hold ``end`` (stretch and rot ease
        back to rest through a short settle written by the caller)."""
        for f in self._frames(t0, t1):
            t = f / float(self.fps)
            if t < t0:
                continue
            vals = fn(min(t, t1))
            for c, v in vals.items():
                self.arr[c][f] = v
        f1 = min(self.n, int(math.ceil(t1 * self.fps)) + 1)
        for f in range(f1, self.n):
            for c in self.CHANNELS:
                self.arr[c][f] = end.get(c, self.state[c])
        self.state.update(end)
        self.busy.append((t0, t1))
        return t1

    def _vary(self, value, spread):
        return value * (1.0 + self.rand.uniform(-spread, spread))

    def _unique(self, height, air):
        """Nudge a new arc away from any arc already used (no two identical hops)."""
        for h, a in self.used:
            if abs(h - height) < 0.06 * max(h, 1.0) and abs(a - air) < 0.02:
                height *= 1.12
                air += 0.03
        self.used.append((height, air))
        return height, air

    # ------------------------------------------------------------------ moves
    def hop(self, t0, x=None, y=None, scale=None, height=60.0, air=0.34, crouch=0.14, land=0.14, squash=0.24,
            lean=6.0, vary=0.12):
        """A full hop: crouch (sink and widen), take-off stretch, an arc whose apex shifts with the seed, a
        landing squash that springs back with overshoot. Returns the time the landing settles."""
        x0, y0, s0 = self.state["x"], self.state["y"], self.state["scale"]
        x1 = x0 if x is None else x
        y1 = y0 if y is None else y
        s1 = s0 if scale is None else scale
        height, air = self._unique(self._vary(height, vary), self._vary(air, vary * 0.6))
        skew = self.rand.uniform(0.82, 1.22)          # apex early or late
        lean = self._vary(lean, 0.3) * (1 if x1 >= x0 else -1)
        ta, tl = t0 + crouch, t0 + crouch + air
        tend = tl + land * 3.0

        def fn(t):
            if t < ta:
                u = (t - t0) / crouch
                return {"x": x0 - (x1 - x0) * 0.03 * _ease(u), "y": y0, "scale": s0, "stretch": -squash * 0.85 * _ease(u),
                        "rot": -lean * 0.4 * _ease(u)}
            if t < tl:
                u = (t - ta) / air
                us = u ** skew
                e = _ease(u)
                return {"x": x0 + (x1 - x0) * u, "y": y0 + (y1 - y0) * e - 4 * height * us * (1 - us),
                        "scale": s0 + (s1 - s0) * e,
                        "stretch": 0.24 * (1 - u) ** 2 - 0.02 + 0.12 * max(0.0, u - 0.8) / 0.2,
                        "rot": lean * math.sin(math.pi * u)}
            u = t - tl
            return {"x": x1, "y": y1, "scale": s1, "stretch": -squash * math.exp(-u / land * 1.2) * math.cos(u * 22.0),
                    "rot": -lean * 0.3 * math.exp(-u / land)}

        return self._write(t0, tend, fn, {"x": x1, "y": y1, "scale": s1, "stretch": 0.0, "rot": 0.0})

    def small_hop(self, t0, x=None, y=None, scale=None, height=22.0, **kw):
        """A quick little hop (an adjustment, an excited bounce in place)."""
        kw.setdefault("air", 0.2)
        kw.setdefault("crouch", 0.08)
        kw.setdefault("land", 0.08)
        kw.setdefault("squash", 0.14)
        kw.setdefault("lean", 3.0)
        return self.hop(t0, x, y, scale, height=height, **kw)

    def squash_land(self, t0, x=None, y=None, scale=None, height=90.0, hold=0.18, **kw):
        """A big hop that lands flat and holds the pancake a beat before popping back (a comic landing)."""
        kw.setdefault("squash", 0.42)
        kw.setdefault("land", 0.24)
        t = self.hop(t0, x, y, scale, height=height, **kw)
        # deepen the landing hold
        tl = self.busy[-1][0] + kw.get("crouch", 0.14) + self.used[-1][1]
        for f in self._frames(tl, tl + hold):
            self.arr["stretch"][f] = min(self.arr["stretch"][f], -kw["squash"])
        return t + hold * 0.5

    def scoot(self, t0, x, steps=3, step_time=0.16, lift=7.0, lean=9.0):
        """Shuffle along the ground in small low pulses, leaning into the travel (a scoot)."""
        x0, y0 = self.state["x"], self.state["y"]
        steps = max(1, int(steps))
        dur = steps * step_time
        lean = self._vary(lean, 0.25) * (1 if x >= x0 else -1)

        def fn(t):
            u = (t - t0) / dur
            k = (u * steps) % 1.0
            return {"x": x0 + (x - x0) * _ease(u), "y": y0 - lift * abs(math.sin(math.pi * k)),
                    "stretch": -0.1 * math.cos(2 * math.pi * k), "rot": lean * math.sin(math.pi * min(1.0, u * 1.4))}

        return self._write(t0, t0 + dur, fn, {"x": x, "stretch": 0.0, "rot": 0.0})

    def lean_walk(self, t0, x, y=None, scale=None, step_time=0.28, lean=12.0, bob=10.0):
        """Travel with the body leaning ahead of the feet and a bob on each step (a walk for a footless body)."""
        x0, y0, s0 = self.state["x"], self.state["y"], self.state["scale"]
        y1 = y0 if y is None else y
        s1 = s0 if scale is None else scale
        dist = abs(x - x0) + abs(y1 - y0)
        steps = max(2, int(round(dist / max(1.0, 70.0 * s0))))
        step_time = self._vary(step_time, 0.1)
        dur = steps * step_time
        lean = self._vary(lean, 0.2) * (1 if x >= x0 else -1)

        def fn(t):
            u = (t - t0) / dur
            k = (u * steps) % 1.0
            e = _ease(u)
            ramp = min(1.0, u * 4.0, (1 - u) * 4.0)
            return {"x": x0 + (x - x0) * e, "y": y0 + (y1 - y0) * e - bob * abs(math.sin(math.pi * k)) * ramp,
                    "scale": s0 + (s1 - s0) * e, "stretch": 0.06 * math.cos(2 * math.pi * k) * ramp, "rot": lean * ramp}

        return self._write(t0, t0 + dur, fn, {"x": x, "y": y1, "scale": s1, "stretch": 0.0, "rot": 0.0})

    def spin(self, t0, turns=1, dur=0.5, height=30.0, x=None):
        """Turn round on the spot (a flip of facing through edge-on) on a small hop: delight, a show-off."""
        x0, y0 = self.state["x"], self.state["y"]
        x1 = x0 if x is None else x
        f0 = self.state["facing"]
        dur = self._vary(dur, 0.1)

        def fn(t):
            u = (t - t0) / dur
            return {"x": x0 + (x1 - x0) * _ease(u), "y": y0 - 4 * height * u * (1 - u),
                    "facing": f0 * math.cos(2 * math.pi * turns * _ease(u)), "stretch": 0.12 * math.sin(math.pi * u),
                    "rot": 0.0}

        return self._write(t0, t0 + dur, fn, {"x": x1, "facing": f0, "stretch": 0.0})

    def turn(self, t0, facing, dur=0.18):
        """Face the other way (squeeze through edge-on)."""
        f0 = self.state["facing"]

        def fn(t):
            u = _ease((t - t0) / dur)
            return {"facing": f0 + (facing - f0) * u}

        return self._write(t0, t0 + dur, fn, {"facing": facing})

    def place(self, t, x=None, y=None, scale=None, facing=None):
        """Jump to a spot instantly at t (an editorial cut)."""
        end = {k: v for k, v in (("x", x), ("y", y), ("scale", scale), ("facing", facing)) if v is not None}
        return self._write(t, t, lambda _t: end, end)

    # ------------------------------------------------------------------ output
    def at(self, t):
        f = max(0, min(self.n - 1, int(round(t * self.fps))))
        return {c: self.arr[c][f] for c in self.CHANNELS}

    def apply(self, character, layer="loco"):
        """Add the arrays to a scene Character's root channels as ``@layer`` offsets from its placement."""
        c = character
        c.add("root.x@" + layer, [v - c.x for v in self.arr["x"]])
        c.add("root.y@" + layer, [v - c.y for v in self.arr["y"]])
        c.add("root.scale@" + layer, [v - 1.0 for v in self.arr["scale"]])
        c.add("root.stretch@" + layer, list(self.arr["stretch"]))
        c.add("root.rot@" + layer, list(self.arr["rot"]))
        base_facing = c.tracks["root.facing"].rest if "root.facing" in c.tracks else 1.0
        c.add("root.facing@" + layer, [v * base_facing - base_facing for v in self.arr["facing"]])
        return self
