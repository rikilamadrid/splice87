"""Read approved SVG masters into flat, transform-baked shapes.

A production's masters keep each body part as a named group (``<g id="...">``) inside ``<defs>`` or the
document, often reusing pieces through ``<use href>`` and CSS classes. ``SvgSource.shapes(group_id)``
resolves all of that into a list of plain shape dicts with absolute cubic geometry, so a rig can map a part
to a group id without copying or editing the master. Text, images and filters are ignored. Standard library.
"""
import re
import xml.etree.ElementTree as ET

from . import paths as P

SVG_NS = "{http://www.w3.org/2000/svg}"
XLINK = "{http://www.w3.org/1999/xlink}href"
INHERITED = ("fill", "stroke", "stroke-width", "stroke-linecap", "stroke-linejoin", "fill-opacity",
             "stroke-opacity", "fill-rule")
SKIP = {"title", "desc", "metadata", "style", "text", "image", "filter", "linearGradient", "radialGradient",
        "pattern", "clipPath", "mask", "marker"}


def _local(tag):
    return tag.split("}", 1)[-1]


def parse_css(text):
    rules = {}
    for sel, body in re.findall(r"([^{}]+)\{([^}]*)\}", text or ""):
        decl = {}
        for item in body.split(";"):
            if ":" in item:
                k, v = item.split(":", 1)
                decl[k.strip()] = v.strip()
        for s in sel.split(","):
            s = s.strip()
            if s.startswith("."):
                rules.setdefault(s[1:], {}).update(decl)
    return rules


def _num(v, default=0.0):
    if v is None:
        return default
    m = re.match(r"\s*([-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?)", str(v))
    return float(m.group(1)) if m else default


class SvgSource:
    def __init__(self, path=None, text=None):
        if text is None:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        self.root = ET.fromstring(text)
        self.css = {}
        self.ids = {}
        self.parent = {ch: p for p in self.root.iter() for ch in p}
        for el in self.root.iter():
            if _local(el.tag) == "style":
                for k, v in parse_css(el.text).items():
                    self.css.setdefault(k, {}).update(v)
            if el.get("id"):
                self.ids[el.get("id")] = el

    def has(self, gid):
        return gid in self.ids

    def _style(self, el, parent):
        st = {k: parent[k] for k in INHERITED if k in parent}
        st["opacity"] = 1.0
        for cls in (el.get("class") or "").split():
            for k, v in self.css.get(cls, {}).items():
                st[k] = v
        for k in INHERITED + ("opacity",):
            if el.get(k) is not None:
                st[k] = el.get(k)
        if el.get("style"):
            for item in el.get("style").split(";"):
                if ":" in item:
                    k, v = item.split(":", 1)
                    st[k.strip()] = v.strip()
        st["opacity"] = _num(st.get("opacity"), 1.0)
        return st

    def shapes(self, gid, include_root_transform=False):
        """Flatten the element with this id into shapes. The element's own transform is ignored unless
        include_root_transform, so a part is read in the coordinates its master defines it in."""
        el = self.ids[gid]
        m = P.parse_transform(el.get("transform")) if include_root_transform else P.IDENTITY
        out = []
        self._walk(el, m, self.inherited(el), 1.0, out, skip_transform=True)
        return out

    def inherited(self, el):
        """Style an element inherits from its ancestors (presentation attributes and classes)."""
        chain = []
        p = self.parent.get(el)
        while p is not None:
            chain.append(p)
            p = self.parent.get(p)
        st = {"fill": "#000000"}
        for anc in reversed(chain):
            st = self._style(anc, st)
        return st

    def children(self, gid=None):
        """Drawable children of an element (or of the document root), in paint order. Lets a rig pick
        unnamed detail strokes of a master by position."""
        el = self.root if gid is None else self.ids[gid]
        return [ch for ch in el if _local(ch.tag) not in SKIP and _local(ch.tag) != "defs"]

    def shapes_of(self, el):
        """Flatten one element with the style it inherits from its ancestors."""
        out = []
        self._walk(el, P.IDENTITY, self.inherited(el), 1.0, out)
        return out

    def _walk(self, el, m, pst, op, out, skip_transform=False):
        tag = _local(el.tag)
        if tag in SKIP or el.get("display") == "none":
            return
        st = self._style(el, pst)
        if not skip_transform and el.get("transform"):
            m = P.mat_mul(m, P.parse_transform(el.get("transform")))
        op = op * st["opacity"]
        if tag in ("g", "svg", "defs", "symbol"):
            for ch in el:
                self._walk(ch, m, st, op, out)
            return
        if tag == "use":
            ref = (el.get("href") or el.get(XLINK) or "").lstrip("#")
            if ref in self.ids:
                mm = P.mat_mul(m, P.translate(_num(el.get("x")), _num(el.get("y"))))
                self._walk(self.ids[ref], mm, st, op, out)
            return
        subs = self._geometry(el, tag)
        if not subs:
            return
        fill = st.get("fill", "#000000")
        stroke = st.get("stroke")
        out.append({
            "subs": P.transform(subs, m),
            "fill": None if fill in (None, "none") else fill,
            "stroke": None if stroke in (None, "none") else stroke,
            "width": _num(st.get("stroke-width"), 1.0) * _scale_of(m) if stroke not in (None, "none") else 0.0,
            "cap": st.get("stroke-linecap", "butt"),
            "join": st.get("stroke-linejoin", "miter"),
            "opacity": op,
            "fill_opacity": _num(st.get("fill-opacity"), 1.0),
            "stroke_opacity": _num(st.get("stroke-opacity"), 1.0),
            "src": el.get("id") or "",
        })

    def _geometry(self, el, tag):
        g = el.get
        if tag == "path":
            return P.parse(g("d"))
        if tag == "circle":
            r = _num(g("r"))
            return P.ellipse(_num(g("cx")), _num(g("cy")), r, r)
        if tag == "ellipse":
            return P.ellipse(_num(g("cx")), _num(g("cy")), _num(g("rx")), _num(g("ry")))
        if tag == "rect":
            return P.rect(_num(g("x")), _num(g("y")), _num(g("width")), _num(g("height")))
        if tag == "line":
            return P.polyline([(_num(g("x1")), _num(g("y1"))), (_num(g("x2")), _num(g("y2")))])
        if tag in ("polyline", "polygon"):
            v = [float(x) for x in re.split(r"[\s,]+", (g("points") or "").strip()) if x]
            pts = list(zip(v[::2], v[1::2]))
            return P.polyline(pts + ([pts[0]] if tag == "polygon" else []), closed=tag == "polygon")
        return None


def _scale_of(m):
    a, b, c, d, _, _ = m
    return abs(a * d - b * c) ** 0.5


def shapes_from_markup(fragment, css=""):
    """Shapes from an SVG fragment (authored drawings such as visemes or eyelid substitutions)."""
    text = '<svg xmlns="http://www.w3.org/2000/svg"><style>%s</style><g id="__root">%s</g></svg>' % (css, fragment)
    return SvgSource(text=text).shapes("__root")
