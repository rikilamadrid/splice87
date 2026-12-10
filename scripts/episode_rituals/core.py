"""Episode rituals · standard-library core: timing, springs, seeded noise, palettes, cue sheets and Venn geometry.

Everything here is deterministic and dependency-free so it can be tested anywhere. The raster backend
(`raster.py`, skia-python) and the templates build on it.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------- scalars and easing


def clamp(x, lo=0.0, hi=1.0):
    return lo if x < lo else hi if x > hi else x


def lerp(a, b, t):
    return a + (b - a) * t


def remap(x, a, b, c=0.0, d=1.0, clip=True):
    """Map x from [a, b] to [c, d]."""
    if b == a:
        return d if x >= b else c
    t = (x - a) / (b - a)
    if clip:
        t = clamp(t)
    return c + (d - c) * t


def smoothstep(t):
    t = clamp(t)
    return t * t * (3 - 2 * t)


def ease_out_cubic(t):
    t = clamp(t)
    return 1 - (1 - t) ** 3


def ease_in_cubic(t):
    t = clamp(t)
    return t ** 3


def ease_in_out_cubic(t):
    t = clamp(t)
    return 4 * t ** 3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


def ease_out_back(t, s=1.70158):
    t = clamp(t)
    return 1 + (s + 1) * (t - 1) ** 3 + s * (t - 1) ** 2


def ease_out_expo(t):
    t = clamp(t)
    return 1.0 if t >= 1 else 1 - 2 ** (-10 * t)


def spring(t, t0, start, end, freq=2.2, damping=0.35):
    """Damped harmonic response from `start` to `end`, released at `t0`.

    freq in Hz (natural), damping ratio < 1 overshoots. Before t0 returns start.
    """
    if t <= t0:
        return start
    tau = t - t0
    w = 2 * math.pi * freq
    z = clamp(damping, 0.01, 0.999)
    wd = w * math.sqrt(1 - z * z)
    env = math.exp(-z * w * tau)
    return end + (start - end) * env * (math.cos(wd * tau) + (z * w / wd) * math.sin(wd * tau))


def spring_velocity(t, t0, start, end, freq=2.2, damping=0.35, h=1 / 240):
    return (spring(t + h, t0, start, end, freq, damping) - spring(t - h, t0, start, end, freq, damping)) / (2 * h)


def pulse(t, t0, attack=0.06, release=0.35):
    """0 → 1 → 0 bump peaking at t0 + attack."""
    if t < t0:
        return 0.0
    if t < t0 + attack:
        return ease_out_cubic((t - t0) / attack)
    return math.exp(-(t - t0 - attack) / max(release, 1e-6) * 3.0)


def on_twos(t, fps=24, step=2):
    """Quantise time to drawings held for `step` frames (limited-animation boil)."""
    f = int(math.floor(t * fps + 1e-6))
    return (f - f % step) / fps


def drawing_index(t, fps=24, step=2):
    return int(math.floor(t * fps + 1e-6)) // step


# ---------------------------------------------------------------- seeded noise


def hash01(*ints):
    """Deterministic hash of integers to [0, 1)."""
    h = 2166136261
    for i in ints:
        h ^= (int(i) & 0xFFFFFFFF)
        h = (h * 16777619) & 0xFFFFFFFF
        h ^= h >> 13
        h = (h * 1274126177) & 0xFFFFFFFF
    return (h & 0xFFFFFF) / float(0x1000000)


def value_noise(x, seed=0):
    """Smooth 1-D value noise in [-1, 1]."""
    i = math.floor(x)
    f = x - i
    a = hash01(seed, i) * 2 - 1
    b = hash01(seed, i + 1) * 2 - 1
    return lerp(a, b, smoothstep(f))


# ---------------------------------------------------------------- colour and palettes


def hex_rgba(h, alpha=1.0):
    h = h.strip().lstrip("#")
    if len(h) not in (6, 8) or any(c not in "0123456789abcdefABCDEF" for c in h):
        raise ValueError(f"not a hex colour: #{h}")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    a = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
    return (r, g, b, a * alpha)


def mix(c1, c2, t):
    return tuple(lerp(a, b, t) for a, b in zip(c1, c2))


PALETTE_KEYS = ("left", "right", "gold", "spark", "highlight", "bg", "ink", "paper")


@dataclass
class Palette:
    """Palette for the ritual templates. Every value is a hex string."""

    left: str
    right: str
    gold: str
    spark: str
    highlight: str = "#F4F1EA"
    bg: str = "#F4F1EA"
    ink: str = "#25232A"
    paper: str = "#F2EEE6"
    accent: dict = field(default_factory=dict)  # free extra named colours (editorial palettes)

    def rgba(self, key, alpha=1.0):
        v = getattr(self, key, None) if key in PALETTE_KEYS else self.accent.get(key)
        if v is None:
            v = self.accent[key]
        return hex_rgba(v, alpha)

    @classmethod
    def from_dict(cls, d):
        missing = [k for k in ("left", "right", "gold", "spark") if k not in d]
        if missing:
            raise ValueError(f"palette missing {missing}")
        known = {k: d[k] for k in PALETTE_KEYS if k in d}
        extra = {k: v for k, v in d.items() if k not in PALETTE_KEYS}
        for v in list(known.values()) + list(extra.values()):
            hex_rgba(v)
        return cls(accent=extra, **known)


# ---------------------------------------------------------------- cue sheets


def load_cues(path_or_dict, defaults=None):
    """Read a cue sheet `{"cues": [{"id": ..., "t": ..., "fin_t": ...}]}` into {id: (t, end)}.

    Unknown ids are kept; missing ids fall back to `defaults` ({id: t or (t, end)}).
    """
    if isinstance(path_or_dict, (str, Path)):
        data = json.loads(Path(path_or_dict).read_text(encoding="utf-8"))
    else:
        data = path_or_dict or {}
    out = {}
    for k, v in (defaults or {}).items():
        out[k] = tuple(v) if isinstance(v, (list, tuple)) else (float(v), None)
    for c in data.get("cues", []):
        t = float(c["t"])
        end = c.get("fin_t")
        out[c["id"]] = (t, float(end) if end is not None else None)
    return out


def cue_t(cues, key):
    return cues[key][0]


def cue_end(cues, key, fallback=0.5):
    t, e = cues[key]
    return e if e is not None else t + fallback


# ---------------------------------------------------------------- Venn geometry

# Default two-circle proportion: centre distance / radius. Pass a production's own ratio to keep its master geometry.
DEFAULT_VENN_RATIO = 1.1


def venn_centres(cx, cy, r, ratio=DEFAULT_VENN_RATIO):
    d = r * ratio
    return (cx - d / 2, cy), (cx + d / 2, cy)


def lens_half_height(r, d):
    """Half-height of the lens where two equal circles of radius r with centre distance d overlap."""
    if d >= 2 * r:
        return 0.0
    return math.sqrt(max(r * r - (d / 2) ** 2, 0.0))


def lens_width(r, d):
    return max(2 * r - d, 0.0)


# Generic four-point star in a 130-unit-tall box centred on (0, 0) with concave cubic sides. Productions can
# replace it with their own master shape (raster.SPARK_D, SVG path data in the same box).
_SPARK = [((0, -65), (6, -18), (18, -6), (46, 0)), ((46, 0), (18, 6), (6, 18), (0, 65)),
          ((0, 65), (-6, 18), (-18, 6), (-46, 0)), ((-46, 0), (-18, -6), (-6, -18), (0, -65))]


def spark_points(cx, cy, height, width_scale=1.0, rot_deg=0.0):
    """Cubic segments (p0, c1, c2, p1) of the four-point spark, scaled from the master shape."""
    k = height / 130.0
    ca, sa = math.cos(math.radians(rot_deg)), math.sin(math.radians(rot_deg))
    out = []
    for seg in _SPARK:
        pts = []
        for x, y in seg:
            x, y = x * k * width_scale, y * k
            pts.append((cx + x * ca - y * sa, cy + x * sa + y * ca))
        out.append(tuple(pts))
    return out


def wobble_radius(theta, seed, drawing, amp=0.012, lobes=(2, 3, 5)):
    """Relative radius offset for a hand-drawn circle at angle theta. Changes with `drawing` (boil)."""
    s = 0.0
    for k, n in enumerate(lobes):
        ph = hash01(seed, drawing, k) * 2 * math.pi
        a = (0.55 + 0.45 * hash01(seed, k, 99)) / (k + 1)
        s += a * math.sin(n * theta + ph)
    return 1.0 + amp * s


# ---------------------------------------------------------------- parameters


def deep_merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def require(params, keys, where):
    missing = [k for k in keys if k not in params or params[k] in (None, "")]
    if missing:
        raise ValueError(f"{where}: missing {missing}")


# ---------------------------------------------------------------- SVG path data

import re as _re

_TOK = _re.compile(r"[MmLlHhVvCcSsQqTtAaZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _arc_to_cubics(x1, y1, rx, ry, phi, fa, fs, x2, y2):
    """SVG elliptical arc → cubic segments [(c1, c2, p)] (W3C implementation notes, F.6)."""
    if rx == 0 or ry == 0:
        return [((x1, y1), (x2, y2), (x2, y2))]
    cp, sp = math.cos(math.radians(phi)), math.sin(math.radians(phi))
    dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
    x1p, y1p = cp * dx + sp * dy, -sp * dx + cp * dy
    rx, ry = abs(rx), abs(ry)
    lam = x1p ** 2 / rx ** 2 + y1p ** 2 / ry ** 2
    if lam > 1:
        rx, ry = rx * math.sqrt(lam), ry * math.sqrt(lam)
    num = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p
    den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
    co = math.sqrt(max(num / den, 0)) if den else 0
    if fa == fs:
        co = -co
    cxp, cyp = co * rx * y1p / ry, -co * ry * x1p / rx
    cx = cp * cxp - sp * cyp + (x1 + x2) / 2
    cy = sp * cxp + cp * cyp + (y1 + y2) / 2

    def ang(ux, uy, vx, vy):
        a = math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
        return a

    t1 = ang(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    dt = ang((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not fs and dt > 0:
        dt -= 2 * math.pi
    elif fs and dt < 0:
        dt += 2 * math.pi
    n = max(1, int(math.ceil(abs(dt) / (math.pi / 2))))
    d = dt / n
    k = 4 / 3 * math.tan(d / 4)
    out = []

    def pt(a):
        return (cx + rx * math.cos(a) * cp - ry * math.sin(a) * sp, cy + rx * math.cos(a) * sp + ry * math.sin(a) * cp)

    def der(a):
        return (-rx * math.sin(a) * cp - ry * math.cos(a) * sp, -rx * math.sin(a) * sp + ry * math.cos(a) * cp)

    a = t1
    for _ in range(n):
        b = a + d
        p0, p1 = pt(a), pt(b)
        d0, d1 = der(a), der(b)
        out.append(((p0[0] + k * d0[0], p0[1] + k * d0[1]), (p1[0] - k * d1[0], p1[1] - k * d1[1]), p1))
        a = b
    return out


def parse_svg_path(d):
    """Parse SVG path data into absolute commands: ("M", x, y), ("L", x, y), ("C", x1, y1, x2, y2, x, y),
    ("Q", x1, y1, x, y), ("Z",). Arcs become cubics."""
    toks = _TOK.findall(d)
    i, cmd = 0, None
    x = y = sx = sy = 0.0
    last_c = last_q = None
    out = []

    def num():
        nonlocal i
        v = float(toks[i])
        i += 1
        return v

    while i < len(toks):
        if toks[i].isalpha():
            cmd = toks[i]
            i += 1
            if cmd in "Zz":
                out.append(("Z",))
                x, y = sx, sy
                last_c = last_q = None
                continue
        if cmd is None:
            raise ValueError("path data must start with a command")
        rel = cmd.islower()
        C_ = cmd.upper()
        ox, oy = (x, y) if rel else (0.0, 0.0)
        if C_ == "M":
            x, y = ox + num(), oy + num()
            sx, sy = x, y
            out.append(("M", x, y))
            cmd = "l" if rel else "L"
            last_c = last_q = None
        elif C_ == "L":
            x, y = ox + num(), oy + num()
            out.append(("L", x, y))
            last_c = last_q = None
        elif C_ == "H":
            x = (x if rel else 0) + num()
            out.append(("L", x, y))
            last_c = last_q = None
        elif C_ == "V":
            y = (y if rel else 0) + num()
            out.append(("L", x, y))
            last_c = last_q = None
        elif C_ == "C":
            x1, y1, x2, y2 = ox + num(), oy + num(), ox + num(), oy + num()
            x, y = ox + num(), oy + num()
            out.append(("C", x1, y1, x2, y2, x, y))
            last_c, last_q = (x2, y2), None
        elif C_ == "S":
            x1, y1 = (2 * x - last_c[0], 2 * y - last_c[1]) if last_c else (x, y)
            x2, y2 = ox + num(), oy + num()
            x, y = ox + num(), oy + num()
            out.append(("C", x1, y1, x2, y2, x, y))
            last_c, last_q = (x2, y2), None
        elif C_ == "Q":
            x1, y1 = ox + num(), oy + num()
            x, y = ox + num(), oy + num()
            out.append(("Q", x1, y1, x, y))
            last_q, last_c = (x1, y1), None
        elif C_ == "T":
            x1, y1 = (2 * x - last_q[0], 2 * y - last_q[1]) if last_q else (x, y)
            x, y = ox + num(), oy + num()
            out.append(("Q", x1, y1, x, y))
            last_q, last_c = (x1, y1), None
        elif C_ == "A":
            rx, ry, phi, fa, fs = num(), num(), num(), num(), num()
            nx, ny = ox + num(), oy + num()
            for c1, c2, p in _arc_to_cubics(x, y, rx, ry, phi, int(fa), int(fs), nx, ny):
                out.append(("C", c1[0], c1[1], c2[0], c2[1], p[0], p[1]))
            x, y = nx, ny
            last_c = last_q = None
        else:
            raise ValueError(f"unsupported command {cmd}")
    return out
