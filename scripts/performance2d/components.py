"""Procedural parts that act: an eye with lids, a rubber-hose limb with hand drawings, a hinged beak or jaw.

Each component draws its part in the part's local coordinates from pose channels, keeping the master's own
shapes (eye white, pupil, beak) and adding only what the master cannot express as a still drawing (a lid
that closes, an elbow that bends, a jaw that opens). Standard library only.
"""
import copy
import math

from . import deform as D
from . import paths as P


def _shape(subs, fill=None, stroke=None, width=0.0, cap="round", join="round", clip=None, opacity=1.0):
    return {"subs": subs, "fill": fill, "stroke": stroke, "width": width, "cap": cap, "join": join,
            "opacity": opacity, "fill_opacity": 1.0, "stroke_opacity": 1.0, "clip": clip, "src": ""}


class Eye:
    """An eye built from a master's white and pupil shapes.

    Channels (prefix ``<part>.``): ``look_x``/``look_y`` pupil offset in -1..1 of ``look_range``,
    ``close`` 0..1 upper lid, ``squint`` 0..1 lower lid, ``tilt`` degrees of the upper lid (positive lowers
    the inner corner: the skeptic or cross read), ``wide`` 0..1 surprise (white grows, lid lifts),
    ``pupil`` dilation scale, ``pupil_sy`` extra vertical pupil squash, ``brow_y``/``brow_rot`` for a brow,
    ``smile`` 0..1 an eye smile (the lower lid rises as an upward arch), ``lid_arch`` -1..1 bows a line-mode lid
    (positive arches it up: delight; negative sags it: boredom).

    ``lid_mode="fill"`` draws a lid of ``lid_color`` that slides over the white (a creature with skin
    around the eye). ``lid_mode="line"`` keeps the white untouched and moves the master's lid line, cutting
    the pupil under it (a lens or a graphic eye whose lid is only a stroke).
    """

    def __init__(self, white, pupil, line="#292721", line_width=2.5, lid_color="#4154AB", brow=None,
                 look_range=(6.0, 4.0), inner_side=-1, rest_lid=None, white_fill=None, lid_mode="fill",
                 lid_line=None, lid_travel=None, closed_shape=None, draw_white=True, extras=None,
                 lid_weight=1.0, always_lid=False, lashes=None, catchlight=None):
        self.white = white
        self.pupil = pupil
        self.line = line
        self.line_width = line_width
        self.lid_color = lid_color
        self.brow = brow or []
        self.look_range = look_range
        self.inner = inner_side
        self.white_fill = white_fill or white.get("fill")
        x0, y0, x1, y1 = P.bbox(white["subs"])
        self.box = (x0, y0, x1, y1)
        self.center = ((x0 + x1) / 2.0, (y0 + y1) / 2.0)
        self.rest_lid = rest_lid
        self.mode = lid_mode
        self.lid_line = lid_line
        self.travel = lid_travel if lid_travel is not None else (y1 - y0) * 0.6
        self.closed_shape = closed_shape
        self.draw_white = draw_white
        self.extras = extras or []
        # drawn-eye finish: a heavier upper-lid line (cartoon eyes read from the lid, not the white), a lid that
        # stays drawn at rest (heavy-lidded looks with ``rest_lid``), lashes that ride the lid and a catchlight
        # that follows the pupil but is never covered by the lid colour
        self.lid_weight = lid_weight
        self.always_lid = always_lid
        self.lashes = lashes or []
        self.catchlight = catchlight

    def lid_curve(self, close, tilt, arch=0.18, lower=False):
        x0, y0, x1, y1 = self.box
        w, h = x1 - x0, y1 - y0
        pad = w * 0.25
        cx = self.center[0]
        if lower:
            y = y1 - close * h
            ys = (y, y + h * arch * 0.5)
        else:
            top = self.rest_lid if self.rest_lid is not None else y0
            y = top + close * (y1 - top) * 1.02
            ys = (y, y - h * arch * (1.0 - close))
        t = math.tan(math.radians(tilt)) * self.inner
        left = (x0 - pad, ys[0] - t * (x0 - pad - cx))
        right = (x1 + pad, ys[0] - t * (x1 + pad - cx))
        mid = (cx, ys[1])
        return left, mid, right

    def _pupils(self, g, wide, clip):
        lx, ly = self.look_range
        dx = max(-1.0, min(1.0, g("look_x"))) * lx
        dy = max(-1.0, min(1.0, g("look_y"))) * ly
        ps = g("pupil", 1.0) * (1.0 - (0.28 if self.mode == "fill" else -0.25) * wide)
        sy = g("pupil_sy", 1.0)
        out = []
        for p in self.pupil:
            pb = P.bbox(p["subs"])
            pc = ((pb[0] + pb[2]) / 2.0, (pb[1] + pb[3]) / 2.0)
            m = P.mat_mul(P.translate(pc[0] + dx, pc[1] + dy), P.mat_mul(P.scale(ps, ps * sy), P.translate(-pc[0], -pc[1])))
            q = dict(p)
            q["subs"] = P.transform(p["subs"], m)
            q["clip"] = clip
            out.append(q)
        return out

    def draw(self, pose, pid):
        g = lambda ch, d=0.0: pose.get("%s.%s" % (pid, ch), d)
        if self.mode == "line":
            return self._draw_line_mode(g)
        close = max(0.0, min(1.0, g("close")))
        squint = max(0.0, min(1.0, g("squint")))
        wide = max(0.0, min(1.0, g("wide")))
        tilt = g("tilt")
        cx, cy = self.center
        out = []
        grow = 1.0 + 0.16 * wide
        wsubs = P.transform(self.white["subs"], P.mat_mul(P.translate(cx, cy), P.mat_mul(P.scale(1.0 - 0.05 * wide, grow), P.translate(-cx, -cy))))
        if close >= 0.93:
            if self.closed_shape is not None:
                out.extend(_tilted(self.closed_shape, tilt * self.inner * 0.5, self.center))
            else:
                x0, y0, x1, y1 = self.box
                yy = y0 + (y1 - y0) * 0.62
                line = P.smooth([(x0, yy), (cx, yy + (y1 - y0) * 0.35), (x1, yy)])
                out.append(_shape(line, stroke=self.line, width=self.line_width * 1.15))
            out.extend(self._brows(g))
            return out
        if self.draw_white:
            out.append(_shape(wsubs, fill=self.white_fill))
        out.extend(self._pupils(g, wide, wsubs))
        if self.catchlight is not None:
            out.extend(self._catch(g, wide, wsubs))
        lid_dy = 0.0
        if close > 0.01 or self.always_lid:
            l, m_, r = self.lid_curve(close, tilt)
            l0, m0, r0 = self.lid_curve(0.0, 0.0)
            lid_dy = m_[1] - m0[1]
            x0, y0, x1, y1 = self.box
            top = y0 - (y1 - y0)
            lid = P.smooth([l, m_, r])[0]
            poly = {"start": (l[0], top), "closed": True, "segs": [_line_seg((l[0], top), l)] + lid["segs"] +
                    [_line_seg(r, (r[0], top)), _line_seg((r[0], top), (l[0], top))]}
            out.append(_shape([poly], fill=self.lid_color, clip=wsubs))
            out.append(_shape(P.smooth([l, m_, r]), stroke=self.line, width=self.line_width * self.lid_weight,
                              clip=_grow(wsubs, 1.12)))
        smile = max(0.0, min(1.0, g("smile")))
        if squint > 0.01 or smile > 0.01:
            amount = max(squint * 0.55, smile * 0.62)
            l, m_, r = self.lid_curve(amount, -tilt * 0.3, lower=True)
            if smile > 0.01:
                h = self.box[3] - self.box[1]
                m_ = (m_[0], m_[1] - h * 0.55 * smile)
            x0, y0, x1, y1 = self.box
            bot = y1 + (y1 - y0)
            lid = P.smooth([l, m_, r])[0]
            poly = {"start": (l[0], bot), "closed": True, "segs": [_line_seg((l[0], bot), l)] + lid["segs"] +
                    [_line_seg(r, (r[0], bot)), _line_seg((r[0], bot), (l[0], bot))]}
            out.append(_shape([poly], fill=self.lid_color, clip=wsubs))
            out.append(_shape(P.smooth([l, m_, r]), stroke=self.line, width=self.line_width * 0.9, clip=_grow(wsubs, 1.1)))
        if self.draw_white:
            out.append(_shape(wsubs, stroke=self.white.get("stroke") or self.line, width=self.white.get("width") or self.line_width))
        for la in self.lashes:
            q = dict(la)
            q["subs"] = P.transform(la["subs"], P.translate(0.0, lid_dy * 0.85 - wide * (self.box[3] - self.box[1]) * 0.08))
            q["clip"] = None
            out.append(q)
        out.extend(self._brows(g))
        out.extend(self.extras)
        return out

    def _catch(self, g, wide, clip):
        """The catchlight follows the pupil's look but less (it is a reflection), and shrinks as the pupil does."""
        lx, ly = self.look_range
        dx = max(-1.0, min(1.0, g("look_x"))) * lx * 0.75
        dy = max(-1.0, min(1.0, g("look_y"))) * ly * 0.75
        ps = g("pupil", 1.0)
        q = dict(self.catchlight)
        b = P.bbox(q["subs"])
        c = ((b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0)
        q["subs"] = P.transform(q["subs"], P.mat_mul(P.translate(c[0] + dx, c[1] + dy), P.mat_mul(P.scale(max(0.5, ps)), P.translate(-c[0], -c[1]))))
        q["clip"] = clip
        return [q]

    def _draw_line_mode(self, g):
        close = g("close")
        wide = max(0.0, min(1.0, g("wide")))
        tilt = g("tilt")
        lb = P.bbox(self.lid_line["subs"])
        lc = ((lb[0] + lb[2]) / 2.0, (lb[1] + lb[3]) / 2.0)
        dy = close * self.travel - wide * self.travel * 0.35
        m = P.mat_mul(P.translate(lc[0], lc[1] + dy), P.mat_mul(P.rotate(-tilt * self.inner), P.translate(-lc[0], -lc[1])))
        lid = P.transform(self.lid_line["subs"], m)
        x0, y0, x1, y1 = self.box
        w, h = x1 - x0, y1 - y0
        cx = (x0 + x1) / 2.0
        arch = g("lid_arch")
        if abs(arch) > 1e-3:
            half = max(1e-6, w / 2.0)
            lid = D.apply(lid, lambda p: (p[0], p[1] - arch * h * 0.22 * max(0.0, 1.0 - ((p[0] - cx) / half) ** 2)))
        # region under the lid line (the pupil lives there), closed from below by a lower lid when one shows
        pts = P.sample(lid, 6)[0]
        pts = sorted(pts, key=lambda p: p[0])
        pad = w
        squint = max(0.0, min(1.0, g("squint")))
        smile = max(0.0, min(1.0, g("smile")))
        lower = None
        if squint > 0.01 or smile > 0.01:
            ly = y1 - max(squint * 0.5, smile * 0.3) * h
            sag = h * (0.1 * squint - 0.24 * smile)
            span = w * (0.36 + 0.06 * smile)
            lower = P.smooth([(cx - span, ly), (cx, ly + sag), (cx + span, ly)])
        if lower is None:
            bottom = [(x1 + pad, y1 + pad), (x0 - pad, y1 + pad)]
        else:
            lp = sorted(P.sample(lower, 6)[0], key=lambda p: p[0])
            bottom = [(x1 + pad, lp[-1][1])] + list(reversed(lp)) + [(x0 - pad, lp[0][1])]
        poly = [(x0 - pad, pts[0][1]), *pts, (x1 + pad, pts[-1][1])] + bottom
        clip = P.polyline(poly + [poly[0]], closed=True)
        out = []
        if self.draw_white:
            out.append(_shape(self.white["subs"], fill=self.white_fill))
        out.extend(self._pupils(g, wide, clip))
        if self.catchlight is not None:
            out.extend(self._catch(g, wide, clip))
        ln = dict(self.lid_line)
        ln["subs"] = lid
        out.append(ln)
        if lower is not None:
            out.append(_shape(lower, stroke=self.lid_line.get("stroke") or self.line,
                              width=(self.lid_line.get("width") or self.line_width) * 0.85))
        out.extend(self._brows(g))
        out.extend(self.extras)
        return out

    def _brows(self, g):
        return [self._brow(b, g) for b in self.brow]

    def _brow(self, b, g):
        bb = P.bbox(b["subs"])
        bc = ((bb[0] + bb[2]) / 2.0, (bb[1] + bb[3]) / 2.0)
        m = P.mat_mul(P.translate(bc[0], bc[1] + g("brow_y")), P.mat_mul(P.rotate(g("brow_rot")), P.translate(-bc[0], -bc[1])))
        q = dict(b)
        q["subs"] = P.transform(b["subs"], m)
        q["clip"] = None
        return q


def _tilted(shape, deg, center):
    q = dict(shape)
    q["subs"] = P.transform(shape["subs"], P.rotate(deg, center[0], center[1]))
    return [q]


def _line_seg(a, b):
    return ((a[0] + (b[0] - a[0]) / 3, a[1] + (b[1] - a[1]) / 3), (a[0] + 2 * (b[0] - a[0]) / 3, a[1] + 2 * (b[1] - a[1]) / 3), b)


def _grow(subs, k):
    x0, y0, x1, y1 = P.bbox(subs)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    return P.transform(subs, P.mat_mul(P.translate(cx, cy), P.mat_mul(P.scale(k), P.translate(-cx, -cy))))


class Limb:
    """Rubber-hose two-segment limb (a rod arm) with substitutable hand drawings.

    Channels: ``a1`` shoulder angle (deg, 0 = +x, y down), ``a2`` elbow bend relative to the upper segment,
    ``reach`` stretch of both segments, ``hand`` drawing name, ``hand_rot`` extra hand angle,
    ``curve`` 0..1 bows the segments into a hose. ``point('hand')`` gives the hand position for props.
    """

    def __init__(self, shoulder, l1, l2, line="#292721", width=3.2, joint=None, hands=None, joint_fill="#F5DCAD",
                 joint_r=3.0, rest=(150.0, -60.0)):
        self.shoulder = tuple(shoulder)
        self.l1, self.l2 = l1, l2
        self.line = line
        self.width = width
        self.joint_fill = joint_fill
        self.joint_r = joint_r
        self.hands = hands or {}
        self.rest = rest

    def joints(self, pose, pid):
        g = lambda ch, d=0.0: pose.get("%s.%s" % (pid, ch), d)
        a1 = math.radians(g("a1", self.rest[0]))
        a2 = a1 + math.radians(g("a2", self.rest[1]))
        k = g("reach", 1.0)
        sx, sy = self.shoulder
        ex, ey = sx + math.cos(a1) * self.l1 * k, sy + math.sin(a1) * self.l1 * k
        hx, hy = ex + math.cos(a2) * self.l2 * k, ey + math.sin(a2) * self.l2 * k
        return (sx, sy), (ex, ey), (hx, hy), a2

    def point(self, pose, pid, name="hand"):
        s, e, h, a2 = self.joints(pose, pid)
        return {"shoulder": s, "elbow": e, "hand": h}[name]

    def draw(self, pose, pid):
        g = lambda ch, d=0.0: pose.get("%s.%s" % (pid, ch), d)
        s, e, h, a2 = self.joints(pose, pid)
        bow = g("curve", 0.0)
        if bow > 0.01:
            mid1 = ((s[0] + e[0]) / 2 + (e[1] - s[1]) * 0.18 * bow, (s[1] + e[1]) / 2 - (e[0] - s[0]) * 0.18 * bow)
            mid2 = ((e[0] + h[0]) / 2 + (h[1] - e[1]) * 0.18 * bow, (e[1] + h[1]) / 2 - (h[0] - e[0]) * 0.18 * bow)
            arm = P.smooth([s, mid1, e, mid2, h])
        else:
            arm = P.polyline([s, e, h])
        out = [_shape(arm, stroke=self.line, width=self.width)]
        name = pose.get("%s.hand" % pid) or "rest"
        hand = self.hands.get(name) or self.hands.get("rest") or []
        m = P.mat_mul(P.translate(h[0], h[1]), P.rotate(math.degrees(a2) + g("hand_rot")))
        for hs in hand:
            q = copy.copy(hs)
            q["subs"] = P.transform(hs["subs"], m)
            out.append(q)
        out.append(_shape(P.ellipse(e[0], e[1], self.joint_r, self.joint_r), fill=self.joint_fill, stroke=self.line,
                          width=self.width))
        return out


class Hinge:
    """A beak or jaw that opens about a hinge without a separate lower drawing in the master.

    The master's closed shape becomes the upper mandible; a slimmer copy swings down as the lower one, and
    a dark interior fills the gap. Channel ``open`` in degrees (0 closed)."""

    def __init__(self, shapes, hinge, lower_fill=None, interior="#5A2A2A", upper_share=0.3, lower_scale=(0.92, 0.8)):
        self.shapes = shapes
        self.hinge = tuple(hinge)
        self.lower_fill = lower_fill
        self.interior = interior
        self.upper_share = upper_share
        self.lower_scale = lower_scale

    def draw(self, pose, pid):
        ang = max(0.0, pose.get("%s.open" % pid, 0.0))
        hx, hy = self.hinge
        if ang < 0.3:
            return self.shapes
        up = P.rotate(-ang * self.upper_share, hx, hy)
        lo = P.mat_mul(P.rotate(ang * (1 - self.upper_share), hx, hy),
                       P.mat_mul(P.translate(hx, hy), P.mat_mul(P.scale(*self.lower_scale), P.translate(-hx, -hy))))
        mid = P.rotate(ang * (0.5 - self.upper_share), hx, hy)
        main = self.shapes[0]
        out = []
        low = dict(main)
        low["subs"] = P.transform(main["subs"], lo)
        if self.lower_fill:
            low["fill"] = self.lower_fill
        out.append(low)
        inner = _shape(P.transform(main["subs"], P.mat_mul(mid, P.mat_mul(P.translate(hx, hy), P.mat_mul(P.scale(0.97, 0.9), P.translate(-hx, -hy))))),
                       fill=self.interior)
        out.append(inner)
        for s in self.shapes:
            q = dict(s)
            q["subs"] = P.transform(s["subs"], up)
            out.append(q)
        return out


# ----------------------------------------------------------------------------- elastic arm (a limb that grows)

def _capsule(x0, x1, r):
    """A horizontal rounded bar from x0 to x1 of radius r (a finger), in hand units."""
    return P.parse("M%s %sH%sA%s %s 0 0 1 %s %sH%sA%s %s 0 0 1 %s %sZ" % (
        P.fmt(x0), P.fmt(-r), P.fmt(x1), P.fmt(r), P.fmt(r), P.fmt(x1), P.fmt(r), P.fmt(x0), P.fmt(r), P.fmt(r),
        P.fmt(x0), P.fmt(-r)))


def _turned(subs, deg, dx=0.0, dy=0.0):
    return P.transform(subs, P.mat_mul(P.translate(dx, dy), P.rotate(deg)))


def mitten_hands():
    """Designed hand drawings for an elastic arm, in hand units: the wrist at (0, 0), the hand pointing +x,
    about one unit long. Each entry is a list of (subs, role) with role "fill" (body colour) or "line"."""
    palm = P.ellipse(0.42, 0.0, 0.42, 0.34)
    thumb = _turned(_capsule(0.0, 0.3, 0.12), -55, 0.22, -0.16)
    fingers3 = [_turned(_capsule(0.0, 0.42, 0.11), a, 0.62, 0.0) for a in (-30, 0, 30)]
    spread3 = [_turned(_capsule(0.0, 0.48, 0.11), a, 0.6, 0.0) for a in (-48, -5, 38)]
    curl = P.smooth([(0.5, -0.2), (0.78, -0.02), (0.55, 0.18)])
    return {
        "rest": [(palm, "fill"), (_turned(_capsule(0.0, 0.22, 0.12), -40, 0.3, -0.18), "fill")],
        "open": [(f, "fill") for f in fingers3] + [(thumb, "fill"), (palm, "fill")],
        "wave": [(f, "fill") for f in spread3] + [(_turned(_capsule(0.0, 0.34, 0.12), -80, 0.2, -0.18), "fill"), (palm, "fill")],
        "grasp": [(P.ellipse(0.4, 0.0, 0.4, 0.36), "fill"), (curl, "line"), (_turned(_capsule(0.0, 0.2, 0.11), -70, 0.3, -0.2), "fill")],
        "point": [(_capsule(0.4, 1.12, 0.11), "fill"), (P.ellipse(0.38, 0.04, 0.38, 0.33), "fill"), (curl, "line")],
        "pinch": [(_turned(_capsule(0.0, 0.42, 0.1), -14, 0.55, -0.06), "fill"),
                  (_turned(_capsule(0.0, 0.34, 0.1), 22, 0.5, 0.12), "fill"), (P.ellipse(0.38, 0.0, 0.38, 0.32), "fill")],
    }


FINGER_PRESETS = {
    # curl 0 = straight, 1 = folded; f1 index (thumb side), f2 middle, f3 ring; spread fans the fingers
    "rest": {"f1": 0.45, "f2": 0.55, "f3": 0.62, "thumb": 0.35, "spread": 0.0},
    "open": {"f1": 0.06, "f2": 0.0, "f3": 0.08, "thumb": 0.05, "spread": 0.35},
    "wave": {"f1": 0.0, "f2": 0.0, "f3": 0.0, "thumb": 0.0, "spread": 1.0},
    "grasp": {"f1": 0.92, "f2": 0.95, "f3": 0.95, "thumb": 0.9, "spread": 0.0},
    "point": {"f1": 0.0, "f2": 0.93, "f3": 1.0, "thumb": 0.8, "spread": 0.0},
    "pinch": {"f1": 0.4, "f2": 0.25, "f3": 0.35, "thumb": 0.7, "spread": 0.45},
}
FINGER_CHANNELS = ("f1", "f2", "f3", "thumb", "spread")


def finger_pose(part, hand):
    """Channel values ``{part.f1: .., ...}`` for a named hand: key these to animate the fingers smoothly."""
    return {"%s.%s" % (part, k): v for k, v in FINGER_PRESETS.get(hand, FINGER_PRESETS["rest"]).items()}


class ElasticArm:
    """A limb that grows out of a body instead of hanging from it: a tapering elastic hose from an anchor
    hidden inside the silhouette to a designed mitten hand (a cactus pad, a blob, a tentacle-armed prop).

    Channels (prefix ``<part>.``): ``out`` 0..1 how far the arm has emerged (0 retracted inside the body,
    1 full reach), ``tx``/``ty`` where the hand goes at full reach (part coordinates; default straight out
    along the rest direction), ``curl`` -1..1 bows the hose, ``hand`` drawing name (rest, open, wave, grasp,
    point, pinch), ``hand_rot`` extra hand turn in degrees, ``hand_scale``. ``point()`` gives ``hand`` (the
    wrist), ``tip`` (a pointing or pinching fingertip: where chalk touches) and ``anchor``.

    Keep the part under the body in z so the root of the hose is hidden by the silhouette it grows from;
    key ``out`` with an anticipating, overshooting tempo for an emerge, and back to 0 to retract.
    """

    def __init__(self, anchor, direction=-30.0, length=60.0, base_width=16.0, tip_width=8.0, fill="#9CCFA6",
                 line="#292721", width=2.6, hand_size=20.0, hands=None, max_reach=2.5, articulated=False):
        self.articulated = articulated
        self.anchor = tuple(anchor)
        self.direction = direction
        self.length = float(length)
        self.base_width = base_width
        self.tip_width = tip_width
        self.fill = fill
        self.line = line
        self.width = width
        self.hand_size = hand_size
        self.hands = hands or mitten_hands()
        self.max_reach = max_reach

    def _target(self, g):
        ax, ay = self.anchor
        a = math.radians(self.direction)
        tx = g("tx", ax + math.cos(a) * self.length)
        ty = g("ty", ay + math.sin(a) * self.length)
        dx, dy = tx - ax, ty - ay
        d = math.hypot(dx, dy)
        lim = self.length * self.max_reach
        if d > lim:
            tx, ty = ax + dx / d * lim, ay + dy / d * lim
        return tx, ty

    def _curve(self, g):
        out = max(0.0, min(1.25, g("out")))
        ax, ay = self.anchor
        tx, ty = self._target(g)
        ex, ey = ax + (tx - ax) * out, ay + (ty - ay) * out
        L = math.hypot(ex - ax, ey - ay)
        a = math.radians(self.direction)
        # leave the body along the rest direction, then bow toward the target
        c1 = (ax + math.cos(a) * L * 0.4, ay + math.sin(a) * L * 0.4)
        mx, my = (c1[0] + ex) / 2.0, (c1[1] + ey) / 2.0
        nx, ny = -(ey - c1[1]), (ex - c1[0])
        n = math.hypot(nx, ny) or 1.0
        curl = g("curl")
        c2 = (mx + nx / n * curl * L * 0.35, my + ny / n * curl * L * 0.35)
        return out, (ax, ay), c1, c2, (ex, ey)

    # -- articulated hand: three two-joint fingers and a thumb, in hand units (wrist at 0,0, pointing +x)
    PALM = (0.4, 0.0, 0.36, 0.31)
    FINGERS = ((26.0, (0.3, 0.22), 0.1), (0.0, (0.33, 0.24), 0.105), (-26.0, (0.28, 0.2), 0.095))
    THUMB = ((0.2, 0.2), 68.0, (0.22, 0.16), 0.11)

    def _fingers(self, pose, pid):
        preset = FINGER_PRESETS.get(pose.get("%s.hand" % pid) or "rest", FINGER_PRESETS["rest"])
        return {k: float(pose.get("%s.%s" % (pid, k), preset[k])) for k in FINGER_CHANNELS}

    def _chains(self, fv):
        cx, cy, rx, ry = self.PALM
        spread = 1.0 + 0.7 * max(-0.5, min(1.5, fv["spread"]))
        out = []
        for i, (ang, lens, r) in enumerate(self.FINGERS):
            a = ang * spread
            if i == 0:   # an extended index with the others folded lines up with the hand: a clear point
                a *= 1.0 - 0.9 * max(0.0, min(1.0, min(fv["f2"], fv["f3"]) - fv["f1"]))
            base = (cx + rx * 0.82 * math.cos(math.radians(a)), cy + ry * 0.82 * math.sin(math.radians(a)))
            c = max(-0.2, min(1.1, fv["f%d" % (i + 1)]))
            d1 = a + c * 80.0
            j = (base[0] + lens[0] * math.cos(math.radians(d1)), base[1] + lens[0] * math.sin(math.radians(d1)))
            d2 = d1 + c * 88.0
            tip = (j[0] + lens[1] * math.cos(math.radians(d2)), j[1] + lens[1] * math.sin(math.radians(d2)))
            out.append(([base, j, tip], r, c))
        (bx, by), ang, lens, r = self.THUMB
        t = max(-0.2, min(1.1, fv["thumb"]))
        d1 = ang - t * 62.0
        j = (bx + lens[0] * math.cos(math.radians(d1)), by + lens[0] * math.sin(math.radians(d1)))
        d2 = d1 - t * 22.0
        tip = (j[0] + lens[1] * math.cos(math.radians(d2)), j[1] + lens[1] * math.sin(math.radians(d2)))
        out.append(([(bx, by), j, tip], r, t))
        return out

    def _finger_tip(self, fv):
        ch = self._chains(fv)
        index, middle, thumb = ch[0][0][-1], ch[1][0][-1], ch[3][0][-1]
        if fv["thumb"] > 0.5 and 0.25 < fv["f1"] < 0.75 and fv["f2"] < fv["f1"] + 0.3:          # pinch: between index and thumb tips
            return ((index[0] + thumb[0]) / 2.0, (index[1] + thumb[1]) / 2.0)
        if fv["f1"] < 0.3 and fv["f2"] > 0.6:                     # point: the index tip
            return index
        return middle

    def _draw_hand(self, fv, m, s):
        cx, cy, rx, ry = self.PALM
        palm = _shape(P.transform(P.ellipse(cx, cy, rx, ry), m), fill=self.fill, stroke=self.line, width=self.width)
        under, over = [], []
        for pts, r, c in self._chains(fv):
            d = P.polyline([P.apply(m, q) for q in pts])
            pair = [_shape(d, stroke=self.line, width=2 * r * s + 2 * self.width), _shape(d, stroke=self.fill, width=2 * r * s)]
            (over if c > 0.5 else under).extend(pair)
        return under + [palm] + over

    @staticmethod
    def _bez(p0, c1, c2, p1, t):
        u = 1 - t
        return (u * u * u * p0[0] + 3 * u * u * t * c1[0] + 3 * u * t * t * c2[0] + t * t * t * p1[0],
                u * u * u * p0[1] + 3 * u * u * t * c1[1] + 3 * u * t * t * c2[1] + t * t * t * p1[1])

    def _wrist_angle(self, g, curve):
        out, p0, c1, c2, p1 = curve
        a = self._bez(p0, c1, c2, p1, 0.96)
        if math.hypot(p1[0] - a[0], p1[1] - a[1]) < 1e-6:
            return self.direction + g("hand_rot")
        return math.degrees(math.atan2(p1[1] - a[1], p1[0] - a[0])) + g("hand_rot")

    def _hand_scale(self, g, out):
        grow = max(0.0, min(1.0, (out - 0.12) / 0.45))
        return self.hand_size * g("hand_scale", 1.0) * grow * grow * (3 - 2 * grow)

    def point(self, pose, pid, name="hand"):
        g = lambda ch, d=0.0: pose.get("%s.%s" % (pid, ch), d)
        curve = self._curve(g)
        if name == "anchor":
            return self.anchor
        end = curve[4]
        if name == "tip" and self.articulated:
            s = self._hand_scale(g, curve[0])
            m = P.mat_mul(P.translate(end[0], end[1]), P.mat_mul(P.rotate(self._wrist_angle(g, curve)), P.scale(max(s, 1e-6))))
            return P.apply(m, self._finger_tip(self._fingers(pose, pid)))
        if name == "tip":
            ang = math.radians(self._wrist_angle(g, curve))
            s = self._hand_scale(g, curve[0])
            reach = 1.12 if (pose.get("%s.hand" % pid) or "rest") == "point" else 0.9
            return (end[0] + math.cos(ang) * s * reach, end[1] + math.sin(ang) * s * reach)
        return end

    def draw(self, pose, pid):
        g = lambda ch, d=0.0: pose.get("%s.%s" % (pid, ch), d)
        curve = self._curve(g)
        out, p0, c1, c2, p1 = curve
        if out <= 0.02:
            return []
        thin = math.sqrt(min(1.0, out / 0.6))
        n = 14
        left, right = [], []
        for i in range(n + 1):
            t = i / float(n)
            a = self._bez(p0, c1, c2, p1, t)
            b = self._bez(p0, c1, c2, p1, min(1.0, t + 0.02)) if t < 1 else a
            if t >= 1:
                pa = self._bez(p0, c1, c2, p1, 0.98)
                dx, dy = a[0] - pa[0], a[1] - pa[1]
            else:
                dx, dy = b[0] - a[0], b[1] - a[1]
            d = math.hypot(dx, dy) or 1.0
            nx, ny = -dy / d, dx / d
            w = (self.base_width + (self.tip_width - self.base_width) * t) * 0.5 * thin
            left.append((a[0] + nx * w, a[1] + ny * w))
            right.append((a[0] - nx * w, a[1] - ny * w))
        hose = P.smooth(left + list(reversed(right)), closed=True)
        shapes = [_shape(hose, fill=self.fill, stroke=self.line, width=self.width)]
        s = self._hand_scale(g, out)
        if s > 0.5 and self.articulated:
            m = P.mat_mul(P.translate(p1[0], p1[1]), P.mat_mul(P.rotate(self._wrist_angle(g, curve)), P.scale(s)))
            return shapes + self._draw_hand(self._fingers(pose, pid), m, s)
        if s > 0.5:
            name = pose.get("%s.hand" % pid) or "rest"
            m = P.mat_mul(P.translate(p1[0], p1[1]), P.mat_mul(P.rotate(self._wrist_angle(g, curve)), P.scale(s)))
            for subs, role in self.hands.get(name) or self.hands["rest"]:
                ws = P.transform(subs, m)
                if role == "fill":
                    shapes.append(_shape(ws, fill=self.fill, stroke=self.line, width=self.width))
                else:
                    shapes.append(_shape(ws, stroke=self.line, width=self.width * 0.9))
        return shapes
