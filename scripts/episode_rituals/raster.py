"""Episode rituals · skia-python raster backend: hand-drawn shapes, paper and paint textures, variable-font type.

Optional dependency: `skia-python` and `numpy` in a project virtual environment. Nothing here touches the
network or global state; fonts are loaded from files passed in by the production.
"""
from __future__ import annotations

import math

from . import _deps

np = _deps.require("numpy")
skia = _deps.require("skia")

from . import core as C

# ---------------------------------------------------------------- colour / paint


def col(rgba):
    return skia.Color4f(*rgba)


def paint(rgba, stroke=None, aa=True, cap="round", join="round", blend=None, shader=None, filt=None,
          path_effect=None):
    p = skia.Paint(AntiAlias=aa)
    p.setColor4f(col(rgba))
    if stroke is not None:
        p.setStyle(skia.Paint.kStroke_Style)
        p.setStrokeWidth(stroke)
        p.setStrokeCap({"round": skia.Paint.kRound_Cap, "butt": skia.Paint.kButt_Cap,
                        "square": skia.Paint.kSquare_Cap}[cap])
        p.setStrokeJoin({"round": skia.Paint.kRound_Join, "miter": skia.Paint.kMiter_Join}[join])
    if blend:
        p.setBlendMode(getattr(skia.BlendMode, "k" + blend))
    if shader is not None:
        p.setShader(shader)
    if filt is not None:
        p.setImageFilter(filt)
    if path_effect is not None:
        p.setPathEffect(path_effect)
    return p


# ---------------------------------------------------------------- fonts

_TF_CACHE = {}


def _tag(s):
    return (ord(s[0]) << 24) | (ord(s[1]) << 16) | (ord(s[2]) << 8) | ord(s[3])


def typeface(path, **axes):
    """Variable typeface from a font file. axes: wght=700, SOFT=100, WONK=1, opsz=144 ..."""
    key = (path, tuple(sorted(axes.items())))
    if key in _TF_CACHE:
        return _TF_CACHE[key]
    tf = skia.Typeface.MakeFromFile(str(path))
    if tf is None:
        raise FileNotFoundError(path)
    if axes:
        Co = skia.FontArguments.VariationPosition.Coordinate
        coords = skia.FontArguments.VariationPosition.Coordinates([Co(_tag(k), float(v)) for k, v in axes.items()])
        a = skia.FontArguments()
        a.setVariationDesignPosition(skia.FontArguments.VariationPosition(coords))
        tf = tf.makeClone(a)
    _TF_CACHE[key] = tf
    return tf


def font(path, size, **axes):
    f = skia.Font(typeface(path, **axes), size)
    f.setEdging(skia.Font.Edging.kAntiAlias)
    f.setSubpixel(True)
    return f


def glyph_layout(text, fnt, tracking=0.0):
    """Per-character (char, x_offset, advance) with extra tracking in px; returns (items, total_width)."""
    items, x = [], 0.0
    for ch in text:
        w = fnt.measureText(ch)
        items.append((ch, x, w))
        x += w + tracking
    total = x - tracking if items else 0.0
    return items, total


def draw_text(canvas, text, x, y, fnt, rgba, align="left", tracking=0.0, alpha=1.0):
    items, total = glyph_layout(text, fnt, tracking)
    x0 = x - (total / 2 if align == "center" else total if align == "right" else 0)
    p = paint(rgba[:3] + (rgba[3] * alpha,))
    for ch, dx, _ in items:
        canvas.drawString(ch, x0 + dx, y, fnt, p)
    return total


# ---------------------------------------------------------------- paths


def path_from_points(pts, closed=True):
    p = skia.Path()
    p.moveTo(*pts[0])
    for q in pts[1:]:
        p.lineTo(*q)
    if closed:
        p.close()
    return p


def smooth_closed_path(pts):
    """Catmull-Rom through points → closed cubic path (hand-drawn smoothness)."""
    n = len(pts)
    p = skia.Path()
    p.moveTo(*pts[0])
    for i in range(n):
        p0, p1, p2, p3 = pts[(i - 1) % n], pts[i], pts[(i + 1) % n], pts[(i + 2) % n]
        c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
        c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
        p.cubicTo(*c1, *c2, *p2)
    p.close()
    return p


def blob_path(cx, cy, r, seed=1, drawing=0, amp=0.012, sx=1.0, sy=1.0, rot=0.0, n=48, squash_dir=None,
              squash=0.0):
    """Hand-drawn circle: radius wobble that boils per drawing, optional stretch (sx, sy, rot) and a flattened
    side (`squash_dir` in radians, `squash` 0-1) for contact."""
    pts = []
    cr, sr = math.cos(rot), math.sin(rot)
    for i in range(n):
        th = 2 * math.pi * i / n
        rr = r * C.wobble_radius(th, seed, drawing, amp)
        x, y = rr * math.cos(th) * sx, rr * math.sin(th) * sy
        x, y = x * cr - y * sr, x * sr + y * cr
        if squash_dir is not None and squash > 1e-3:
            # contact: flatten (softly) the side facing squash_dir, in world space, bulging the rest
            ux, uy = math.cos(squash_dir), math.sin(squash_dir)
            d = x * ux + y * uy
            lim = r * (1 - squash)
            if d > lim:
                k = (d - lim) * 0.85
                x -= k * ux
                y -= k * uy
        pts.append((cx + x, cy + y))
    return smooth_closed_path(pts)


SPARK_D = None  # optional production master: SVG path data in a 130-unit box centred on (0, 0)


def spark_path(cx, cy, height, width_scale=1.0, rot_deg=0.0):
    if SPARK_D:
        p = svg_path(SPARK_D)
        m = skia.Matrix()
        m.setScale(height / 130.0 * width_scale, height / 130.0)
        m.postRotate(rot_deg)
        m.postTranslate(cx, cy)
        p.transform(m)
        return p
    segs = C.spark_points(cx, cy, height, width_scale, rot_deg)
    p = skia.Path()
    p.moveTo(*segs[0][0])
    for (_, c1, c2, p1) in segs:
        p.cubicTo(*c1, *c2, *p1)
    p.close()
    return p


def trim_path(path, start, end):
    """Sub-path between fractions [start, end] of the total length (stroke reveal)."""
    meas = skia.PathMeasure(path, False)
    out = skia.Path()
    lengths = []
    while True:
        lengths.append(meas.getLength())
        if not meas.nextContour():
            break
    total = sum(lengths)
    if total <= 0 or end <= start:
        return out
    a, b = start * total, end * total
    meas = skia.PathMeasure(path, False)
    acc = 0.0
    for L in lengths:
        s0, s1 = max(a - acc, 0), min(b - acc, L)
        if s1 > s0:
            meas.getSegment(s0, s1, out, True)
        acc += L
        if not meas.nextContour():
            break
    return out


def path_op(a, b, op="intersect"):
    o = {"intersect": skia.PathOp.kIntersect_PathOp, "union": skia.PathOp.kUnion_PathOp,
         "difference": skia.PathOp.kDifference_PathOp}[op]
    r = skia.Op(a, b, o)
    return r if r is not None else skia.Path()


# ---------------------------------------------------------------- textures


def grain_shader(seed=7, freq=0.9, octaves=2):
    return skia.PerlinNoiseShader.MakeFractalNoise(freq, freq, octaves, seed)


def draw_paper(canvas, w, h, base_rgba, seed=3, strength=0.10, fibres=True):
    """Ivory paper: flat base, soft mottling and fine grain (multiplied)."""
    canvas.drawRect(skia.Rect(0, 0, w, h), paint(base_rgba))
    mott = skia.PerlinNoiseShader.MakeFractalNoise(0.004, 0.006, 3, seed)
    p = skia.Paint(Shader=mott)
    p.setColorFilter(skia.ColorFilters.Matrix([0.3, 0.3, 0.3, 0, 0.55, 0.3, 0.3, 0.3, 0, 0.53,
                                               0.3, 0.3, 0.3, 0, 0.5, 0, 0, 0, 0, strength * 0.9]))
    p.setBlendMode(skia.BlendMode.kMultiply)
    canvas.drawRect(skia.Rect(0, 0, w, h), p)
    if fibres:
        g = skia.Paint(Shader=grain_shader(seed + 11, 0.85, 2))
        g.setColorFilter(skia.ColorFilters.Matrix([0.33, 0.33, 0.33, 0, 0, 0.33, 0.33, 0.33, 0, 0,
                                                   0.33, 0.33, 0.33, 0, 0, 0, 0, 0, 0, strength]))
        g.setBlendMode(skia.BlendMode.kMultiply)
        canvas.drawRect(skia.Rect(0, 0, w, h), g)


def grain_overlay(canvas, w, h, seed=0, strength=0.07):
    """Animated film/paper grain: call with a seed per drawing."""
    g = skia.Paint(Shader=grain_shader(seed, 0.95, 1))
    g.setColorFilter(skia.ColorFilters.Matrix([0.33, 0.33, 0.33, 0, 0, 0.33, 0.33, 0.33, 0, 0,
                                               0.33, 0.33, 0.33, 0, 0, 0, 0, 0, 0, strength]))
    g.setBlendMode(skia.BlendMode.kOverlay)
    canvas.drawRect(skia.Rect(0, 0, w, h), g)


def gouache_filter(seed=1, scale=6.0, freq=0.035):
    """Displacement that makes clean vector edges read as brushed paint."""
    rec = skia.PictureRecorder()
    big = skia.Rect(-4000, -4000, 8000, 8000)
    c = rec.beginRecording(big)
    c.drawRect(big, skia.Paint(Shader=skia.PerlinNoiseShader.MakeFractalNoise(freq, freq, 3, seed)))
    disp = skia.ImageFilters.Picture(rec.finishRecordingAsPicture(), big)
    return skia.ImageFilters.DisplacementMap(skia.ColorChannel.kR, skia.ColorChannel.kG, scale, disp, skia.ImageFilters.Offset(0, 0))


def draw_gouache(canvas, path, rgba, seed=1, edge=6.0, texture=0.16, drawing=0):
    """Fill a path as opaque gouache: wobbly edge, dry-brush mottling inside."""
    p = paint(rgba, filt=gouache_filter(seed * 31 + drawing, edge))
    canvas.drawPath(path, p)
    if texture > 0:
        canvas.save()
        canvas.clipPath(path, skia.ClipOp.kIntersect, True)
        sh = skia.PerlinNoiseShader.MakeFractalNoise(0.012, 0.05, 3, seed + 5)
        q = skia.Paint(Shader=sh)
        q.setColorFilter(skia.ColorFilters.Matrix([0.33, 0.33, 0.33, 0, 0, 0.33, 0.33, 0.33, 0, 0,
                                                   0.33, 0.33, 0.33, 0, 0, 0, 0, 0, 0, texture]))
        q.setBlendMode(skia.BlendMode.kSoftLight)
        canvas.drawPaint(q)
        canvas.restore()


def chalk_paint(rgba, width, seed=0):
    """Chalk stroke: rough edge (discrete effect) and broken coverage."""
    pe = skia.DiscretePathEffect.Make(4.0, width * 0.14, seed)
    p = paint(rgba, stroke=width, path_effect=pe)
    p.setMaskFilter(skia.MaskFilter.MakeBlur(skia.kNormal_BlurStyle, 0.6))
    return p


def draw_chalk(canvas, path, rgba, width, seed=0, passes=3):
    for k in range(passes):
        a = rgba[:3] + (rgba[3] * (0.55 if k else 0.85),)
        canvas.drawPath(path, chalk_paint(a, width * (1.0 - 0.18 * k), seed * 7 + k))
    # dust holes
    canvas.save()
    hole = skia.Paint(Shader=skia.PerlinNoiseShader.MakeFractalNoise(0.6, 0.6, 1, seed + 3))
    hole.setColorFilter(skia.ColorFilters.Matrix([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
                                                  -2.2, 0, 0, 0, 0.95]))
    hole.setBlendMode(skia.BlendMode.kDstOut)
    hole.setStyle(skia.Paint.kStroke_Style)
    hole.setStrokeWidth(width * 1.3)
    canvas.drawPath(path, hole)
    canvas.restore()


def halftone_shader(cell, angle_deg, rgba, dot_frac=0.42):
    """Screen-print dot pattern as a picture shader."""
    rec = skia.PictureRecorder()
    c = rec.beginRecording(skia.Rect(0, 0, cell, cell))
    c.drawCircle(cell / 2, cell / 2, cell * dot_frac, paint(rgba))
    pic = rec.finishRecordingAsPicture()
    m = skia.Matrix()
    m.setRotate(angle_deg)
    return pic.makeShader(skia.TileMode.kRepeat, skia.TileMode.kRepeat, skia.FilterMode.kLinear, m, None)


def glow(canvas, cx, cy, r, rgba, alpha=1.0):
    sh = skia.GradientShader.MakeRadial((cx, cy), max(r, 1e-3),
                                        [col(rgba[:3] + (rgba[3] * alpha,)), col(rgba[:3] + (0,))])
    canvas.drawCircle(cx, cy, r, skia.Paint(Shader=sh, BlendMode=skia.BlendMode.kScreen))


# ---------------------------------------------------------------- frames and encode


class FrameBuffer:
    """One RGBA surface at render size, drawing in design units (default 1920×1080)."""

    def __init__(self, w=1920, h=1080, scale=1.0):
        self.W, self.H, self.scale = w, h, scale
        self.pw, self.ph = int(round(w * scale)), int(round(h * scale))
        self.surface = skia.Surface(self.pw, self.ph)

    def begin(self):
        c = self.surface.getCanvas()
        c.resetMatrix()
        c.clear(skia.Color4f(0, 0, 0, 0))
        c.scale(self.scale, self.scale)
        return c

    def rgba(self):
        im = self.surface.makeImageSnapshot()
        return im.toarray(colorType=skia.kRGBA_8888_ColorType, alphaType=skia.kUnpremul_AlphaType)

    def image(self):
        return self.surface.makeImageSnapshot()


def over(fg, bg):
    """Composite unpremultiplied RGBA uint8 fg over bg (RGB or RGBA uint8) → RGB uint8."""
    a = fg[..., 3:4].astype(np.float32) / 255.0
    out = fg[..., :3].astype(np.float32) * a + bg[..., :3].astype(np.float32) * (1 - a)
    return np.clip(out + 0.5, 0, 255).astype(np.uint8)


def svg_path(d, tx=0.0, ty=0.0, s=1.0):
    """skia Path from SVG path data, optionally translated and scaled."""
    p = skia.Path()
    for c in C.parse_svg_path(d):
        k = c[0]
        v = [(tx + c[i] * s) if i % 2 == 1 else (ty + c[i] * s) for i in range(1, len(c))]
        if k == "M":
            p.moveTo(*v)
        elif k == "L":
            p.lineTo(*v)
        elif k == "C":
            p.cubicTo(*v)
        elif k == "Q":
            p.quadTo(*v)
        else:
            p.close()
    return p
