"""Shape deformers for drawn performance: squash and stretch, bend, smear and line boil.

All deformers are pure point functions, applied in a part's local coordinates before the part is placed,
so a cut-out piece can flex like a drawing instead of only rotating. Standard library only.
"""
import math

from . import paths as P


def squash_fn(origin, angle_deg, stretch):
    """Volume-preserving squash/stretch about origin. stretch > 1 lengthens along angle_deg and thins the
    perpendicular by 1/stretch, so the area of a closed shape is unchanged."""
    s = max(0.2, float(stretch))
    if abs(s - 1.0) < 1e-6:
        return None
    a = math.radians(angle_deg)
    ux, uy = math.cos(a), math.sin(a)
    ox, oy = origin
    inv = 1.0 / s

    def fn(p):
        dx, dy = p[0] - ox, p[1] - oy
        along = dx * ux + dy * uy
        perp = -dx * uy + dy * ux
        along *= s
        perp *= inv
        return (ox + along * ux - perp * uy, oy + along * uy + perp * ux)
    return fn


def bend_fn(origin, angle_deg, length, bend_deg, falloff=None):
    """Bend a part along an axis that starts at origin and points along angle_deg.

    A point at distance u along the axis is carried onto a circular arc whose total turn over ``length``
    is ``bend_deg`` (positive turns the way SVG ``rotate`` does: clockwise on screen). Points behind
    the origin are left alone; points beyond ``length`` continue on the tangent. ``falloff`` (0..1 of the
    length) delays the start of the bend so a neck can stay planted at its base.
    """
    k_total = math.radians(bend_deg)
    if abs(k_total) < 1e-5 or length <= 0:
        return None
    a = math.radians(angle_deg)
    ux, uy = math.cos(a), math.sin(a)
    px, py = -uy, ux
    ox, oy = origin
    start = (falloff or 0.0) * length
    span = max(1e-6, length - start)
    k = k_total / span            # curvature
    R = 1.0 / k

    def fn(p):
        dx, dy = p[0] - ox, p[1] - oy
        u = dx * ux + dy * uy
        v = dx * px + dy * py
        if u <= start:
            return p
        s = min(u, length) - start
        th = s * k
        # position on the arc for a point at offset v from the axis
        cu = start + (R - v) * math.sin(th)
        cv = R - (R - v) * math.cos(th)
        if u > length:
            extra = u - length
            cu += extra * math.cos(th)
            cv += extra * math.sin(th)
        return (ox + cu * ux + cv * px, oy + cu * uy + cv * py)
    return fn


def bend_end_transform(origin, angle_deg, length, bend_deg, falloff=None):
    """Affine matrix that carries a child attached at the end of a bent axis (a head on a neck)."""
    fn = bend_fn(origin, angle_deg, length, bend_deg, falloff)
    if fn is None:
        return P.IDENTITY
    a = math.radians(angle_deg)
    end = (origin[0] + math.cos(a) * length, origin[1] + math.sin(a) * length)
    moved = fn(end)
    return P.mat_mul(P.translate(moved[0], moved[1]), P.mat_mul(P.rotate(bend_deg), P.translate(-end[0], -end[1])))


def smear_fn(origin, velocity, gain=0.004, limit=1.6):
    """Stretch a fast-moving part along its velocity (units per frame), anchored at the leading edge, so a
    snap reads as one elongated drawing instead of a strobing cut-out."""
    vx, vy = velocity
    sp = math.hypot(vx, vy)
    stretch = min(limit, 1.0 + sp * gain)
    if stretch < 1.02:
        return None
    ang = math.degrees(math.atan2(vy, vx))
    return squash_fn(origin, ang, stretch)


# ----------------------------------------------------------------------------- noise and boil

def _hash(ix, iy, seed):
    h = (ix * 374761393 + iy * 668265263 + seed * 1442695041) & 0xFFFFFFFF
    h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
    return ((h ^ (h >> 16)) & 0xFFFF) / 65535.0


def value_noise(x, y, seed=0):
    """Smooth 2D value noise in [-1, 1]."""
    ix, iy = math.floor(x), math.floor(y)
    fx, fy = x - ix, y - iy
    sx = fx * fx * (3 - 2 * fx)
    sy = fy * fy * (3 - 2 * fy)
    a = _hash(ix, iy, seed)
    b = _hash(ix + 1, iy, seed)
    c = _hash(ix, iy + 1, seed)
    d = _hash(ix + 1, iy + 1, seed)
    top = a + (b - a) * sx
    bot = c + (d - c) * sx
    return (top + (bot - top) * sy) * 2.0 - 1.0


def noise1(t, seed=0):
    """Smooth 1D noise in [-1, 1] (breathing rate, drift)."""
    return value_noise(t, 0.5, seed)


def boil_fn(drawing, amplitude, freq=0.035, seed=0):
    """Per-drawing hand jitter. The same drawing number gives the same wobble; the next drawing redraws it.
    Displacement is spatially smooth, so outlines wobble instead of fraying."""
    if amplitude <= 0:
        return None
    s1 = seed * 7 + drawing * 131
    s2 = seed * 11 + drawing * 197 + 5

    def fn(p):
        return (p[0] + amplitude * value_noise(p[0] * freq, p[1] * freq, s1),
                p[1] + amplitude * value_noise(p[0] * freq + 17.3, p[1] * freq + 3.1, s2))
    return fn


def apply_point(p, fns):
    for fn in fns:
        if fn is not None:
            p = fn(p)
    return p


def apply(subs, *fns):
    for fn in fns:
        if fn is not None:
            subs = P.map_points(subs, fn)
    return subs


def weighted(fn, weight):
    """Blend a deformer with identity by a per-point weight function (0 = untouched, 1 = full)."""
    if fn is None:
        return None

    def g(p):
        w = max(0.0, min(1.0, weight(p)))
        if w <= 0:
            return p
        q = fn(p)
        return (p[0] + (q[0] - p[0]) * w, p[1] + (q[1] - p[1]) * w)
    return g


def smoothstep(e0, e1, x):
    if e1 == e0:
        return 1.0 if x >= e1 else 0.0
    t = max(0.0, min(1.0, (x - e0) / (e1 - e0)))
    return t * t * (3 - 2 * t)
