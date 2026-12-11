"""Rasterising a display list: an SVG writer (standard library) and an optional skia-python renderer.

Display-list operations (screen pixels):

    {"op": "clear", "color"}
    {"op": "group", "m": (a, b, c, d, e, f), "ops": [...], "alpha"?}
    {"op": "path", "d": subpaths, "fill"? , "stroke"?, "width"?, "cap"?, "join"?, "alpha"?, "clip"?, "trim"?, "blend"?}
    {"op": "image", "src": file, "x", "y", "w", "h", "alpha"?, "clip"?, "blend"?, "crop"?: (x, y, w, h)}
    {"op": "text", "text", "x", "y", "size", "font"?, "fill", "alpha"?, "rot"?, "anchor"?}
    {"op": "grain", "seed", "alpha"}         paper texture, varied per drawing

``trim`` (start, end) as fractions of the stroke length reveals a stroke progressively (chalk lines).
The skia backend needs the optional extras skia-python and NumPy (see ``optional_extras``), imported only
when a SkiaRenderer is made; ``available()`` reports them and a missing extra raises ``MissingExtra`` with the
install command.
"""
import html
import importlib.util
import math

import optional_extras as X

from . import paths as P


def _hex(c):
    c = c.strip()
    if c.startswith("#") and len(c) == 4:
        c = "#" + "".join(ch * 2 for ch in c[1:])
    if c.startswith("#") and len(c) == 7:
        return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)
    named = {"white": (255, 255, 255), "black": (0, 0, 0), "none": (0, 0, 0)}
    return named.get(c.lower(), (0, 0, 0))


# ----------------------------------------------------------------------------- SVG

def to_svg(ops, width, height):
    defs = []
    body = []
    counter = [0]

    def clip_id(subs):
        counter[0] += 1
        cid = "c%d" % counter[0]
        defs.append('<clipPath id="%s"><path d="%s"/></clipPath>' % (cid, P.to_d(subs)))
        return cid

    def emit(op, out):
        kind = op["op"]
        a = op.get("alpha", 1.0)
        if kind == "clear":
            out.append('<rect width="%d" height="%d" fill="%s"/>' % (width, height, op["color"]))
        elif kind == "group":
            m = op["m"]
            inner = []
            for o in op["ops"]:
                emit(o, inner)
            out.append('<g transform="matrix(%s)"%s>%s</g>' % (" ".join(P.fmt(v) for v in m),
                       ' opacity="%s"' % P.fmt(a) if a != 1.0 else "", "".join(inner)))
        elif kind == "path":
            attrs = ['d="%s"' % P.to_d(op["d"])]
            attrs.append('fill="%s"' % (op.get("fill") or "none"))
            if op.get("stroke"):
                attrs.append('stroke="%s" stroke-width="%s" stroke-linecap="%s" stroke-linejoin="%s"' % (
                    op["stroke"], P.fmt(op.get("width", 1)), op.get("cap", "round"), op.get("join", "round")))
                if op.get("trim"):
                    s, e = op["trim"]
                    attrs.append('pathLength="1" stroke-dasharray="%s 2" stroke-dashoffset="%s"' % (P.fmt(max(0, e - s) + 1e-4), P.fmt(-s)))
            if a != 1.0:
                attrs.append('opacity="%s"' % P.fmt(a))
            if op.get("clip") is not None:
                attrs.append('clip-path="url(#%s)"' % clip_id(op["clip"]))
            if op.get("blend"):
                attrs.append('style="mix-blend-mode:%s"' % op["blend"])
            out.append("<path %s/>" % " ".join(attrs))
        elif kind == "ink":
            w = sum(op["w"]) / max(1, len(op["w"]))
            d = "M" + " L".join("%s %s" % (P.fmt(x), P.fmt(y)) for x, y in op["pts"]) + (" Z" if op.get("closed") else "")
            out.append('<path d="%s" fill="none" stroke="%s" stroke-width="%s" stroke-linecap="round" stroke-linejoin="round"%s/>' % (
                d, op["color"], P.fmt(w), ' opacity="%s"' % P.fmt(a) if a != 1.0 else ""))
        elif kind == "image":
            extra = ' clip-path="url(#%s)"' % clip_id(op["clip"]) if op.get("clip") is not None else ""
            out.append('<image href="%s" x="%s" y="%s" width="%s" height="%s" preserveAspectRatio="none"%s%s/>' % (
                html.escape(op["src"]), P.fmt(op["x"]), P.fmt(op["y"]), P.fmt(op["w"]), P.fmt(op["h"]),
                ' opacity="%s"' % P.fmt(a) if a != 1.0 else "", extra))
        elif kind == "text":
            anchor = {"center": "middle", "left": "start", "right": "end"}.get(op.get("anchor", "left"), "start")
            out.append('<text x="%s" y="%s" font-size="%s" font-family="%s" fill="%s" text-anchor="%s" transform="rotate(%s %s %s)"%s>%s</text>' % (
                P.fmt(op["x"]), P.fmt(op["y"]), P.fmt(op["size"]), html.escape(op.get("font", "sans-serif")), op["fill"], anchor,
                P.fmt(op.get("rot", 0)), P.fmt(op["x"]), P.fmt(op["y"]), ' opacity="%s"' % P.fmt(a) if a != 1.0 else "",
                html.escape(op["text"])))
        elif kind == "grain":
            fid = "g%d" % op.get("seed", 0)
            defs.append('<filter id="%s"><feTurbulence type="fractalNoise" baseFrequency=".9" numOctaves="2" seed="%d"/>'
                        '<feColorMatrix type="saturate" values="0"/></filter>' % (fid, op.get("seed", 0)))
            out.append('<rect width="%d" height="%d" filter="url(#%s)" opacity="%s" style="mix-blend-mode:multiply"/>' % (
                width, height, fid, P.fmt(a)))

    for op in ops:
        emit(op, body)
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d"><defs>%s</defs>%s</svg>'
            % (width, height, width, height, "".join(defs), "".join(body)))


# ----------------------------------------------------------------------------- skia

FEATURE = "performance2d raster rendering"


def available():
    return all(importlib.util.find_spec(m) is not None for m in ("numpy", "skia"))


def require_raster():
    """Both raster extras, or MissingExtra naming every absent one and the install command."""
    missing = [d for d, m in X.EXTRAS.items() if importlib.util.find_spec(m) is None]
    if missing:
        raise X.MissingExtra(X.refusal(FEATURE, missing))
    return X.require("numpy", FEATURE), X.require("skia", FEATURE)


class SkiaRenderer:
    """Draws display lists into an RGBA numpy buffer. Images are decoded once and cached."""

    def __init__(self, width, height, grain_variants=4):
        np, skia = require_raster()
        self.np = np
        self.skia = skia
        self.w, self.h = width, height
        self.buf = np.zeros((height, width, 4), np.uint8)
        self.surface = skia.Surface(self.buf, colorType=skia.kRGBA_8888_ColorType)
        self.canvas = self.surface.getCanvas()
        self.images = {}
        self.fonts = {}
        self.grains = []
        self.grain_variants = grain_variants

    def _image(self, src):
        img = self.images.get(src)
        if img is None:
            data = self.skia.Data.MakeFromFileName(src)
            img = self.skia.Image.MakeFromEncoded(data)
            if img is None:
                raise IOError("cannot decode image " + src)
            self.images[src] = img
        return img

    def _grain(self, seed):
        if not self.grains:
            np = self.np
            rng = np.random.default_rng(1234)
            h, w = self.h + 48, self.w + 64
            for k in range(self.grain_variants):
                fine = rng.normal(0.0, 1.0, (h // 2 + 1, w // 2 + 1))
                fine = np.kron(fine, np.ones((2, 2)))[:h, :w]
                coarse = rng.normal(0.0, 1.0, (h // 24 + 2, w // 24 + 2))
                coarse = np.kron(coarse, np.ones((24, 24)))[:h, :w]
                fib = rng.normal(0.0, 1.0, (h // 3 + 1, w // 40 + 2))
                fib = np.kron(fib, np.ones((3, 40)))[:h, :w]
                v = 0.55 * fine + 0.25 * coarse + 0.2 * fib
                v = np.clip(235 + v * 14, 170, 255).astype(np.uint8)
                rgba = np.dstack([v, (v * 0.985).astype(np.uint8), (v * 0.955).astype(np.uint8), np.full_like(v, 255)])
                self.grains.append(self.skia.Image.fromarray(np.ascontiguousarray(rgba), colorType=self.skia.kRGBA_8888_ColorType))
        return self.grains[seed % len(self.grains)]

    def _path(self, subs):
        sk = self.skia
        p = sk.Path()
        for s in subs:
            p.moveTo(*s["start"])
            for c1, c2, q in s["segs"]:
                p.cubicTo(c1[0], c1[1], c2[0], c2[1], q[0], q[1])
            if s["closed"]:
                p.close()
        return p

    def _paint(self, op, color, alpha):
        sk = self.skia
        r, g, b = _hex(color)
        paint = sk.Paint(AntiAlias=True, Color=sk.Color(r, g, b, int(round(255 * max(0.0, min(1.0, alpha))))))
        if op.get("blend") == "multiply":
            paint.setBlendMode(sk.BlendMode.kMultiply)
        elif op.get("blend") == "screen":
            paint.setBlendMode(sk.BlendMode.kScreen)
        elif op.get("blend") == "overlay":
            paint.setBlendMode(sk.BlendMode.kOverlay)
        return paint

    # ------------------------------------------------------------------ painterly finish
    def _ink_path(self, pts, ws, closed):
        """A variable-width brush line: the union of one quad per sample step and a disc per sample, all
        wound the same way so the non-zero fill merges them without seams or alpha overlaps."""
        sk = self.skia
        path = sk.Path()
        n = len(pts)
        last = n if closed else n - 1
        for i in range(last):
            a, b = pts[i], pts[(i + 1) % n]
            wa, wb = ws[i] * 0.5, ws[(i + 1) % n] * 0.5
            dx, dy = b[0] - a[0], b[1] - a[1]
            L = math.hypot(dx, dy)
            if L < 1e-6:
                continue
            nx, ny = -dy / L, dx / L
            # wound clockwise on screen, like the discs (opposite windings would cancel under non-zero fill)
            path.addPoly([sk.Point(a[0] - nx * wa, a[1] - ny * wa), sk.Point(b[0] - nx * wb, b[1] - ny * wb),
                          sk.Point(b[0] + nx * wb, b[1] + ny * wb), sk.Point(a[0] + nx * wa, a[1] + ny * wa)], True)
        for i in range(n):
            path.addCircle(pts[i][0], pts[i][1], ws[i] * 0.5)
        path.setFillType(sk.PathFillType.kWinding)
        return path

    def _texture(self, seed):
        """Tileable pigment texture (multiply): slow blotches where pigment pooled, mid mottling and a fine
        paper granulation. Periodic by construction (filtered in the Fourier domain)."""
        if not hasattr(self, "_tex"):
            self._tex = {}
        img = self._tex.get(seed % 4)
        if img is None:
            np = self.np
            N = 512
            rng = np.random.default_rng(4242 + seed % 4)
            fy = np.fft.fftfreq(N)[:, None]
            fx = np.fft.fftfreq(N)[None, :]
            r = np.sqrt(fx * fx + fy * fy) + 1e-6

            def band(lo, hi, p):
                w = rng.normal(size=(N, N))
                F = np.fft.fft2(w) * (r ** -p) * ((r > lo) & (r < hi))
                v = np.real(np.fft.ifft2(F))
                return (v - v.mean()) / (v.std() + 1e-9)
            blot = band(0.004, 0.03, 1.2)
            mott = band(0.02, 0.12, 0.8)
            gran = band(0.2, 0.5, 0.0)
            v = 0.55 * blot + 0.3 * mott + 0.25 * gran
            v = np.clip(1.0 - 0.07 * (v + 1.6) * (v > -1.6), 0.6, 1.0)
            g = (v * 255).astype(np.uint8)
            rgba = np.dstack([g, (g * 0.99).astype(np.uint8), (g * 0.97).astype(np.uint8), np.full_like(g, 255)])
            img = self.skia.Image.fromarray(np.ascontiguousarray(rgba), colorType=self.skia.kRGBA_8888_ColorType)
            self._tex[seed % 4] = img
        return img

    def _wash(self, c, path, w, alpha):
        """Watercolour/gouache layers inside a filled path (see painterly.wash_for)."""
        sk = self.skia
        c.save()
        c.clipPath(path, doAntiAlias=True)
        b = path.getBounds()
        big = sk.Path()
        big.addRect(sk.Rect.MakeLTRB(b.left() - w["size"], b.top() - w["size"], b.right() + w["size"], b.bottom() + w["size"]))
        # form shadow: everything but the shape pushed toward the light, blurred -> a crescent on the far side
        if w.get("shade_alpha", 0) > 0:
            moved = sk.Path(path)
            moved.offset(-w["shade_dx"], -w["shade_dy"])
            crescent = sk.Op(big, moved, sk.PathOp.kDifference_PathOp)
            if crescent is not None:
                p = self._paint({}, w["shade"], w["shade_alpha"] * alpha)
                p.setMaskFilter(sk.MaskFilter.MakeBlur(sk.kNormal_BlurStyle, max(0.5, w["shade_blur"])))
                c.drawPath(crescent, p)
        if w.get("light_alpha", 0) > 0:
            moved = sk.Path(path)
            moved.offset(w["shade_dx"] * 0.8, w["shade_dy"] * 0.8)
            crescent = sk.Op(big, moved, sk.PathOp.kDifference_PathOp)
            if crescent is not None:
                p = self._paint({}, w["light"], w["light_alpha"] * alpha)
                p.setMaskFilter(sk.MaskFilter.MakeBlur(sk.kNormal_BlurStyle, max(0.5, w["shade_blur"] * 1.2)))
                c.drawPath(crescent, p)
        # wet edge: pigment pooled along the boundary
        if w.get("edge_alpha", 0) > 0:
            p = self._paint({}, w["edge"], w["edge_alpha"] * alpha)
            p.setStyle(sk.Paint.kStroke_Style)
            p.setStrokeWidth(w["edge_width"])
            p.setMaskFilter(sk.MaskFilter.MakeBlur(sk.kNormal_BlurStyle, w["edge_blur"]))
            c.drawPath(path, p)
        if w.get("tex", 0) > 0:
            img = self._texture(w.get("tex_seed", 0))
            m = w.get("tex_m")
            s = w.get("tex_scale", 1.0)
            if m:
                lm = sk.Matrix.MakeAll(m[0] * s, m[2] * s, m[4], m[1] * s, m[3] * s, m[5], 0, 0, 1)
            else:
                lm = sk.Matrix.Translate(b.left(), b.top())
            shader = img.makeShader(sk.TileMode.kRepeat, sk.TileMode.kRepeat, sk.SamplingOptions(sk.FilterMode.kLinear), lm)
            p = sk.Paint(AntiAlias=True)
            p.setShader(shader)
            p.setBlendMode(sk.BlendMode.kMultiply)
            p.setAlphaf(max(0.0, min(1.0, w["tex"] * alpha)))
            c.drawRect(b, p)
        c.restore()

    def render(self, ops):
        c = self.canvas
        for op in ops:
            self._draw(c, op)
        self.surface.flushAndSubmit() if hasattr(self.surface, "flushAndSubmit") else None
        return self.buf

    def _draw(self, c, op):
        sk = self.skia
        kind = op["op"]
        a = op.get("alpha", 1.0)
        if kind == "clear":
            r, g, b = _hex(op["color"])
            c.clear(sk.Color(r, g, b, 255))
        elif kind == "group":
            m = op["m"]
            c.save()
            c.concat(sk.Matrix.MakeAll(m[0], m[2], m[4], m[1], m[3], m[5], 0, 0, 1))
            if a < 1.0:
                c.saveLayerAlpha(None, int(255 * a))
            for o in op["ops"]:
                self._draw(c, o)
            if a < 1.0:
                c.restore()
            c.restore()
        elif kind == "path":
            if a <= 0.003:
                return
            clip = op.get("clip")
            if clip is not None:
                c.save()
                c.clipPath(self._path(clip), doAntiAlias=True)
            path = self._path(op["d"])
            if op.get("fill"):
                paint = self._paint(op, op["fill"], a)
                paint.setStyle(sk.Paint.kFill_Style)
                c.drawPath(path, paint)
                if op.get("wash"):
                    self._wash(c, path, op["wash"], a)
            if op.get("stroke"):
                paint = self._paint(op, op["stroke"], a)
                paint.setStyle(sk.Paint.kStroke_Style)
                paint.setStrokeWidth(op.get("width", 1.0))
                paint.setStrokeCap({"round": sk.Paint.kRound_Cap, "square": sk.Paint.kSquare_Cap}.get(op.get("cap"), sk.Paint.kButt_Cap))
                paint.setStrokeJoin({"round": sk.Paint.kRound_Join, "bevel": sk.Paint.kBevel_Join}.get(op.get("join"), sk.Paint.kMiter_Join))
                if op.get("trim"):
                    s, e = op["trim"]
                    if e - s <= 0.0005:
                        if clip is not None:
                            c.restore()
                        return
                    eff = sk.TrimPathEffect.Make(max(0.0, s), min(1.0, e))
                    if eff is not None:          # a full (0..1) trim needs no effect: skia returns None
                        paint.setPathEffect(eff)
                c.drawPath(path, paint)
            if clip is not None:
                c.restore()
        elif kind == "ink":
            if a <= 0.003 or len(op["pts"]) < 2:
                return
            clip = op.get("clip")
            if clip is not None:
                c.save()
                c.clipPath(self._path(clip), doAntiAlias=True)
            paint = self._paint(op, op["color"], 1.0)
            paint.setStyle(sk.Paint.kFill_Style)
            if a < 1.0:
                c.saveLayerAlpha(None, int(255 * a))
            c.drawPath(self._ink_path(op["pts"], op["w"], op.get("closed", False)), paint)
            if a < 1.0:
                c.restore()
            if clip is not None:
                c.restore()
        elif kind == "image":
            img = self._image(op["src"])
            paint = sk.Paint(AntiAlias=True)
            if a < 1.0:
                paint.setAlphaf(a)
            if op.get("blend") == "multiply":
                paint.setBlendMode(sk.BlendMode.kMultiply)
            clip = op.get("clip")
            if clip is not None:
                c.save()
                c.clipPath(self._path(clip), doAntiAlias=True)
            crop = op.get("crop")
            src = sk.Rect.MakeXYWH(*crop) if crop else sk.Rect.MakeWH(img.width(), img.height())
            c.drawImageRect(img, src, sk.Rect.MakeXYWH(op["x"], op["y"], op["w"], op["h"]),
                            sk.SamplingOptions(sk.FilterMode.kLinear, sk.MipmapMode.kLinear), paint)
            if clip is not None:
                c.restore()
        elif kind == "text":
            key = (op.get("font", "Helvetica"), op.get("weight", 400))
            tf = self.fonts.get(key)
            if tf is None:
                if key[0].lower().endswith((".ttf", ".otf")):
                    # a font file loaded by this process only (no system font lookup); a variable font gets
                    # its weight axis set from ``weight``
                    tf = sk.Typeface.MakeFromFile(key[0])
                    try:
                        coords = [sk.FontArguments.VariationPosition.Coordinate(
                            int.from_bytes(b"wght", "big"), float(key[1]))]
                        # keep every argument object alive until the clone exists (skia holds raw pointers)
                        cs = sk.FontArguments.VariationPosition.Coordinates(coords)
                        vp = sk.FontArguments.VariationPosition(cs)
                        args = sk.FontArguments()
                        args.setVariationDesignPosition(vp)
                        tf = tf.makeClone(args) or tf
                        del cs, vp, args
                    except Exception:
                        pass
                else:
                    style = sk.FontStyle.Bold() if op.get("weight", 400) >= 600 else sk.FontStyle.Normal()
                    tf = sk.Typeface(key[0], style)
                self.fonts[key] = tf
            font = sk.Font(tf, op["size"])
            paint = self._paint(op, op["fill"], a)
            wdt = font.measureText(op["text"])
            dx = {"center": -wdt / 2.0, "right": -wdt}.get(op.get("anchor", "left"), 0.0)
            c.save()
            c.translate(op["x"], op["y"])
            c.rotate(op.get("rot", 0.0))
            c.drawString(op["text"], dx, 0, font, paint)
            c.restore()
        elif kind == "grain":
            img = self._grain(op.get("seed", 0))
            paint = sk.Paint()
            paint.setBlendMode(sk.BlendMode.kMultiply)
            paint.setAlphaf(a)
            dx = (op.get("seed", 0) * 37) % 64
            dy = (op.get("seed", 0) * 53) % 48
            c.drawImage(img, -dx, -dy, sk.SamplingOptions(), paint)
