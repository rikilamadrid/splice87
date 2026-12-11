"""Path geometry: SVG path data <-> cubic Bezier subpaths, affine transforms and simple measures.

Every shape in the performance renderer is held as a list of subpaths. A subpath is a dict
``{"start": (x, y), "segs": [(c1, c2, p), ...], "closed": bool}`` where each segment is one cubic
Bezier in absolute coordinates. Lines and quadratics are promoted to cubics, arcs are split into
cubics, so deformers only ever see points. Standard library only.
"""
import math
import re

_CMD = re.compile(r"[MmLlHhVvCcSsQqTtAaZz]|[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?")


def _tokens(d):
    return _CMD.findall(d or "")


def _arc_to_cubics(p0, rx, ry, phi_deg, large, sweep, p1):
    """Endpoint arc parametrisation (SVG 1.1 F.6) split into cubic segments of at most 90 degrees."""
    x1, y1 = p0
    x2, y2 = p1
    if rx == 0 or ry == 0 or (x1 == x2 and y1 == y2):
        return [(p0, p1, p1)]
    rx, ry = abs(rx), abs(ry)
    phi = math.radians(phi_deg)
    cp, sp = math.cos(phi), math.sin(phi)
    dx, dy = (x1 - x2) / 2.0, (y1 - y2) / 2.0
    x1p, y1p = cp * dx + sp * dy, -sp * dx + cp * dy
    lam = (x1p * x1p) / (rx * rx) + (y1p * y1p) / (ry * ry)
    if lam > 1:
        s = math.sqrt(lam)
        rx, ry = rx * s, ry * s
    num = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p
    den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
    co = math.sqrt(max(0.0, num / den)) if den else 0.0
    if large == sweep:
        co = -co
    cxp, cyp = co * rx * y1p / ry, -co * ry * x1p / rx
    cx = cp * cxp - sp * cyp + (x1 + x2) / 2.0
    cy = sp * cxp + cp * cyp + (y1 + y2) / 2.0

    def ang(ux, uy, vx, vy):
        a = math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
        return a

    t1 = ang(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    dt = ang((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not sweep and dt > 0:
        dt -= 2 * math.pi
    elif sweep and dt < 0:
        dt += 2 * math.pi
    n = max(1, int(math.ceil(abs(dt) / (math.pi / 2) - 1e-9)))
    step = dt / n
    k = 4.0 / 3.0 * math.tan(step / 4.0)
    out = []
    t = t1

    def pt(a):
        ex, ey = rx * math.cos(a), ry * math.sin(a)
        return (cx + cp * ex - sp * ey, cy + sp * ex + cp * ey)

    def der(a):
        ex, ey = -rx * math.sin(a), ry * math.cos(a)
        return (cp * ex - sp * ey, sp * ex + cp * ey)

    for _ in range(n):
        a0, a1 = t, t + step
        q0, q1 = pt(a0), pt(a1)
        d0, d1 = der(a0), der(a1)
        out.append(((q0[0] + k * d0[0], q0[1] + k * d0[1]), (q1[0] - k * d1[0], q1[1] - k * d1[1]), q1))
        t = a1
    out[-1] = (out[-1][0], out[-1][1], p1)
    return out


def parse(d):
    """Parse SVG path data into cubic subpaths (absolute coordinates)."""
    toks = _tokens(d)
    i = 0
    subs = []
    cur = None
    x = y = 0.0
    sx = sy = 0.0
    cmd = None
    last_c2 = None   # reflected control for S
    last_q = None    # reflected control for T

    def num():
        nonlocal i
        v = float(toks[i])
        i += 1
        return v

    def flag():
        # arc flags can be packed ("a10 10 0 011 1"); the tokenizer may join them into one number
        nonlocal i
        t = toks[i]
        if len(t) > 1 and t[0] in "01" and t[1] in "01.":
            toks[i] = t[1:]
            return int(t[0])
        i += 1
        return int(float(t))

    def ensure():
        nonlocal cur
        if cur is None:
            cur = {"start": (x, y), "segs": [], "closed": False}
            subs.append(cur)

    while i < len(toks):
        t = toks[i]
        if t.isalpha():
            cmd = t
            i += 1
            if cmd in "Zz":
                if cur is not None:
                    cur["closed"] = True
                    x, y = cur["start"]
                cur = None
                last_c2 = last_q = None
                continue
        elif cmd is None:
            raise ValueError("path data must start with a command")
        rel = cmd.islower()
        c = cmd.upper()
        if c == "M":
            nx, ny = num(), num()
            if rel:
                nx, ny = x + nx, y + ny
            x, y = nx, ny
            cur = {"start": (x, y), "segs": [], "closed": False}
            subs.append(cur)
            sx, sy = x, y
            cmd = "l" if rel else "L"
            last_c2 = last_q = None
            continue
        ensure()
        if c in "LHV":
            if c == "L":
                nx, ny = num(), num()
                if rel:
                    nx, ny = x + nx, y + ny
            elif c == "H":
                nx, ny = num(), y
                if rel:
                    nx = x + nx
            else:
                nx, ny = x, num()
                if rel:
                    ny = y + ny
            p0 = (x, y)
            p1 = (nx, ny)
            cur["segs"].append(((p0[0] + (p1[0] - p0[0]) / 3, p0[1] + (p1[1] - p0[1]) / 3),
                                (p0[0] + 2 * (p1[0] - p0[0]) / 3, p0[1] + 2 * (p1[1] - p0[1]) / 3), p1))
            x, y = nx, ny
            last_c2 = last_q = None
        elif c in "CS":
            if c == "C":
                a = [num() for _ in range(6)]
                if rel:
                    a = [a[0] + x, a[1] + y, a[2] + x, a[3] + y, a[4] + x, a[5] + y]
                c1 = (a[0], a[1])
                c2 = (a[2], a[3])
                p = (a[4], a[5])
            else:
                a = [num() for _ in range(4)]
                if rel:
                    a = [a[0] + x, a[1] + y, a[2] + x, a[3] + y]
                c1 = (2 * x - last_c2[0], 2 * y - last_c2[1]) if last_c2 else (x, y)
                c2 = (a[0], a[1])
                p = (a[2], a[3])
            cur["segs"].append((c1, c2, p))
            last_c2 = c2
            last_q = None
            x, y = p
        elif c in "QT":
            if c == "Q":
                a = [num() for _ in range(4)]
                if rel:
                    a = [a[0] + x, a[1] + y, a[2] + x, a[3] + y]
                q = (a[0], a[1])
                p = (a[2], a[3])
            else:
                a = [num() for _ in range(2)]
                if rel:
                    a = [a[0] + x, a[1] + y]
                q = (2 * x - last_q[0], 2 * y - last_q[1]) if last_q else (x, y)
                p = (a[0], a[1])
            c1 = (x + 2.0 / 3.0 * (q[0] - x), y + 2.0 / 3.0 * (q[1] - y))
            c2 = (p[0] + 2.0 / 3.0 * (q[0] - p[0]), p[1] + 2.0 / 3.0 * (q[1] - p[1]))
            cur["segs"].append((c1, c2, p))
            last_q = q
            last_c2 = None
            x, y = p
        elif c == "A":
            rx, ry, rot = num(), num(), num()
            large, sweep = flag(), flag()
            nx, ny = num(), num()
            if rel:
                nx, ny = x + nx, y + ny
            cur["segs"].extend(_arc_to_cubics((x, y), rx, ry, rot, large, sweep, (nx, ny)))
            x, y = nx, ny
            last_c2 = last_q = None
        else:
            raise ValueError("unsupported path command %r" % cmd)
    return [s for s in subs if s["segs"] or s["closed"]]


def ellipse(cx, cy, rx, ry):
    k = 0.5522847498
    return [{"start": (cx + rx, cy), "closed": True, "segs": [
        ((cx + rx, cy + k * ry), (cx + k * rx, cy + ry), (cx, cy + ry)),
        ((cx - k * rx, cy + ry), (cx - rx, cy + k * ry), (cx - rx, cy)),
        ((cx - rx, cy - k * ry), (cx - k * rx, cy - ry), (cx, cy - ry)),
        ((cx + k * rx, cy - ry), (cx + rx, cy - k * ry), (cx + rx, cy))]}]


def polyline(points, closed=False):
    pts = [tuple(p) for p in points]
    segs = []
    for a, b in zip(pts, pts[1:]):
        segs.append(((a[0] + (b[0] - a[0]) / 3, a[1] + (b[1] - a[1]) / 3),
                     (a[0] + 2 * (b[0] - a[0]) / 3, a[1] + 2 * (b[1] - a[1]) / 3), b))
    return [{"start": pts[0], "segs": segs, "closed": closed}]


def rect(x, y, w, h):
    return polyline([(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)], closed=True)


def smooth(points, closed=False, tension=1.0):
    """Catmull-Rom spline through points, as cubic subpath (hand-drawn curves for authored drawings)."""
    pts = [tuple(p) for p in points]
    n = len(pts)
    if n < 3:
        return polyline(pts, closed)
    segs = []
    rng = range(n) if closed else range(n - 1)
    for i in rng:
        p0 = pts[(i - 1) % n] if (closed or i > 0) else pts[i]
        p1 = pts[i]
        p2 = pts[(i + 1) % n]
        p3 = pts[(i + 2) % n] if (closed or i + 2 < n) else p2
        t = tension / 6.0
        c1 = (p1[0] + (p2[0] - p0[0]) * t, p1[1] + (p2[1] - p0[1]) * t)
        c2 = (p2[0] - (p3[0] - p1[0]) * t, p2[1] - (p3[1] - p1[1]) * t)
        segs.append((c1, c2, p2))
    return [{"start": pts[0], "segs": segs, "closed": closed}]


def map_points(subs, fn):
    """Apply fn((x, y)) -> (x, y) to every control and anchor point."""
    out = []
    for s in subs:
        out.append({"start": fn(s["start"]), "closed": s["closed"],
                    "segs": [(fn(c1), fn(c2), fn(p)) for c1, c2, p in s["segs"]]})
    return out


def points(subs):
    for s in subs:
        yield s["start"]
        for c1, c2, p in s["segs"]:
            yield c1
            yield c2
            yield p


def bbox(subs):
    xs, ys = [], []
    for p in points(subs):
        xs.append(p[0])
        ys.append(p[1])
    if not xs:
        return (0.0, 0.0, 0.0, 0.0)
    return (min(xs), min(ys), max(xs), max(ys))


def fmt(v):
    s = "%.2f" % v
    s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def to_d(subs):
    parts = []
    for s in subs:
        parts.append("M%s %s" % (fmt(s["start"][0]), fmt(s["start"][1])))
        for c1, c2, p in s["segs"]:
            parts.append("C%s %s %s %s %s %s" % (fmt(c1[0]), fmt(c1[1]), fmt(c2[0]), fmt(c2[1]), fmt(p[0]), fmt(p[1])))
        if s["closed"]:
            parts.append("Z")
    return "".join(parts)


def _bez(p0, c1, c2, p1, t):
    u = 1 - t
    return (u * u * u * p0[0] + 3 * u * u * t * c1[0] + 3 * u * t * t * c2[0] + t * t * t * p1[0],
            u * u * u * p0[1] + 3 * u * u * t * c1[1] + 3 * u * t * t * c2[1] + t * t * t * p1[1])


def sample(subs, per_seg=8):
    """Polyline approximation of each subpath (list of point lists)."""
    out = []
    for s in subs:
        pts = [s["start"]]
        p0 = s["start"]
        for c1, c2, p in s["segs"]:
            for k in range(1, per_seg + 1):
                pts.append(_bez(p0, c1, c2, p, k / float(per_seg)))
            p0 = p
        if s["closed"] and pts[0] != pts[-1]:
            pts.append(pts[0])
        out.append(pts)
    return out


def length(subs, per_seg=8):
    total = 0.0
    for pts in sample(subs, per_seg):
        for a, b in zip(pts, pts[1:]):
            total += math.hypot(b[0] - a[0], b[1] - a[1])
    return total


def point_at(subs, frac, per_seg=8):
    """Point and tangent angle at a fraction of the total arc length (chalk tip on a stroke reveal)."""
    polys = sample(subs, per_seg)
    segs = []
    for pts in polys:
        for a, b in zip(pts, pts[1:]):
            segs.append((a, b, math.hypot(b[0] - a[0], b[1] - a[1])))
    total = sum(s[2] for s in segs) or 1.0
    target = max(0.0, min(1.0, frac)) * total
    acc = 0.0
    for a, b, L in segs:
        if acc + L >= target and L > 0:
            u = (target - acc) / L
            return (a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u), math.atan2(b[1] - a[1], b[0] - a[0])
        acc += L
    a, b, _ = segs[-1] if segs else ((0, 0), (1, 0), 1)
    return b, math.atan2(b[1] - a[1], b[0] - a[0])


def area(subs, per_seg=8):
    """Signed area summed over closed subpaths (shoelace on a sampled outline)."""
    tot = 0.0
    for pts in sample(subs, per_seg):
        for a, b in zip(pts, pts[1:]):
            tot += a[0] * b[1] - b[0] * a[1]
    return tot / 2.0


# ----------------------------------------------------------------------------- affine matrices
# (a, b, c, d, e, f) maps (x, y) -> (a x + c y + e, b x + d y + f), SVG order.

IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def mat_mul(m, n):
    """m after n (apply n first, then m)."""
    a, b, c, d, e, f = m
    A, B, C, D, E, F = n
    return (a * A + c * B, b * A + d * B, a * C + c * D, b * C + d * D, a * E + c * F + e, b * E + d * F + f)


def translate(tx, ty):
    return (1.0, 0.0, 0.0, 1.0, float(tx), float(ty))


def scale(sx, sy=None):
    return (float(sx), 0.0, 0.0, float(sx if sy is None else sy), 0.0, 0.0)


def rotate(deg, cx=0.0, cy=0.0):
    r = math.radians(deg)
    co, si = math.cos(r), math.sin(r)
    m = (co, si, -si, co, 0.0, 0.0)
    if cx or cy:
        return mat_mul(translate(cx, cy), mat_mul(m, translate(-cx, -cy)))
    return m


def skew_x(deg):
    return (1.0, 0.0, math.tan(math.radians(deg)), 1.0, 0.0, 0.0)


def apply(m, p):
    a, b, c, d, e, f = m
    return (a * p[0] + c * p[1] + e, b * p[0] + d * p[1] + f)


def transform(subs, m):
    if m == IDENTITY:
        return subs
    return map_points(subs, lambda p: apply(m, p))


_TF = re.compile(r"(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^)]*)\)")


def parse_transform(s):
    m = IDENTITY
    for name, args in _TF.findall(s or ""):
        v = [float(x) for x in re.split(r"[\s,]+", args.strip()) if x]
        if name == "matrix":
            n = tuple(v)
        elif name == "translate":
            n = translate(v[0], v[1] if len(v) > 1 else 0.0)
        elif name == "scale":
            n = scale(v[0], v[1] if len(v) > 1 else None)
        elif name == "rotate":
            n = rotate(v[0], v[1] if len(v) > 2 else 0.0, v[2] if len(v) > 2 else 0.0)
        elif name == "skewX":
            n = skew_x(v[0])
        else:
            n = (1.0, math.tan(math.radians(v[0])), 0.0, 1.0, 0.0, 0.0)
        m = mat_mul(m, n)
    return m
