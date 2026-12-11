"""Layered cut-out rig with drawn deformation.

A rig is a tree of parts. Each part takes its artwork from a named group of an approved master (or from a
procedural component), turns about its pivot, and can squash, stretch and bend before it is placed, so the
pieces flex like drawings. Children follow the bent end of their parent (a head rides a bending neck).

A pose is a flat dict of channel values ``"part.channel" -> value``. Channels per part:

    rot      degrees about the pivot             x, y     offset in parent space (master units)
    stretch  volume-preserving squash/stretch    bend     degrees of arc along the part's bend axis
    scale    uniform scale about the pivot       swap     name of a drawing that replaces the artwork
    opacity  0..1                                hide     truthy hides the part (and its children)

Anything else (``eye.close``, ``mouth.viseme``) is read by the part's component. Standard library only.
"""
import copy
import json
import math
import os

from . import deform as D
from . import paths as P
from .svgsource import SvgSource, shapes_from_markup


class Part:
    def __init__(self, pid, parent=None, pivot=(0.0, 0.0), shapes=None, z=0, squash_axis=-90.0,
                 squash_origin=None, bend=None, component=None, swaps=None, follow_bend=True, ride="carry"):
        self.id = pid
        self.parent = parent
        self.pivot = tuple(pivot)
        self.shapes = shapes or []
        self.z = z
        self.squash_axis = squash_axis
        self.squash_origin = tuple(squash_origin) if squash_origin else self.pivot
        self.bend = bend              # {"origin": (x, y), "angle": deg, "length": L, "falloff": 0..1, "region": (y0, y1)}
        #                               or a list of such dicts (base to tip), channels bend, bend2, ... or "channel"
        self.component = component    # object with draw(pose, part_id) -> shapes (local coords)
        self.swaps = swaps or {}      # name -> shapes
        self.follow_bend = follow_bend
        # how the part rides its parent's deformation: "carry" moves and turns it with the deformed surface
        # at its pivot (a head on a bending neck); "deform" bends its drawing with the parent (a face
        # printed on a flexing body); "rigid" ignores the parent's deformation
        self.ride = ride


class Rig:
    def __init__(self, name, parts, ground=(0.0, 0.0), height=100.0, style=None, points=None):
        self.name = name
        self.parts = {p.id: p for p in parts}
        self.order = [p.id for p in parts]
        self.ground = tuple(ground)
        self.height = float(height)
        self.style = style or {}
        self.points = points or {}    # named local points: {"hand": ("part", (x, y))}
        for p in parts:
            if p.parent and p.parent not in self.parts:
                raise ValueError("part %s has unknown parent %s" % (p.id, p.parent))

    # ------------------------------------------------------------------ loading
    @classmethod
    def from_spec(cls, spec, base_dir="."):
        """Build a rig from a JSON-able spec mapping master groups to parts (see the reference doc)."""
        sources = {}
        for key, rel in spec.get("sources", {}).items():
            sources[key] = SvgSource(os.path.join(base_dir, rel))
        css = spec.get("css", "")
        drawings = {}
        for name, frag in spec.get("drawings", {}).items():
            drawings[name] = shapes_from_markup(frag, css)

        def load(ref):
            if ref is None:
                return []
            if isinstance(ref, list):
                out = []
                for r in ref:
                    out.extend(load(r))
                return out
            if ref.startswith("drawing:"):
                return copy.deepcopy(drawings[ref[8:]])
            src, _, gid = ref.partition("#")
            return sources[src].shapes(gid)

        parts = []
        for ps in spec["parts"]:
            shapes = load(ps.get("source"))
            if ps.get("transform"):
                m = P.parse_transform(ps["transform"])
                for s in shapes:
                    s["subs"] = P.transform(s["subs"], m)
            swaps = {k: load(v) for k, v in ps.get("swaps", {}).items()}
            parts.append(Part(ps["id"], ps.get("parent"), ps.get("pivot", (0, 0)), shapes, ps.get("z", 0),
                              ps.get("squash_axis", -90.0), ps.get("squash_origin"), ps.get("bend"),
                              None, swaps, ps.get("follow_bend", True), ps.get("ride", "carry")))
        rig = cls(spec.get("name", "rig"), parts, spec.get("ground", (0, 0)), spec.get("height", 100.0),
                  spec.get("style"), {k: (v[0], v[1] if isinstance(v[1], str) else tuple(v[1])) for k, v in spec.get("points", {}).items()})
        rig.drawings = drawings
        return rig

    @classmethod
    def from_json(cls, path):
        with open(path, encoding="utf-8") as fh:
            spec = json.load(fh)
        return cls.from_spec(spec, os.path.dirname(os.path.abspath(path)))

    # ------------------------------------------------------------------ evaluation
    def children(self, pid):
        return [q for q in self.order if self.parts[q].parent == pid]

    def local_matrix(self, part, pose):
        g = lambda ch, d=0.0: pose.get("%s.%s" % (part.id, ch), d)
        px, py = part.pivot
        m = P.translate(px + g("x"), py + g("y"))
        m = P.mat_mul(m, P.rotate(g("rot")))
        sc = g("scale", 1.0)
        if sc != 1.0:
            m = P.mat_mul(m, P.scale(sc))
        sx = g("sx", 1.0)
        if sx != 1.0:
            m = P.mat_mul(m, P.scale(sx, 1.0))
        return P.mat_mul(m, P.translate(-px, -py))

    def deformers(self, part, pose):
        g = lambda ch, d=0.0: pose.get("%s.%s" % (part.id, ch), d)
        fns = []
        # one bend axis, or a list of them from base to tip (an S-curve neck); the tip bends are applied
        # first so the base bend carries them. Each reads its own channel (default "bend", "bend2", ...).
        bends = part.bend if isinstance(part.bend, (list, tuple)) else ([part.bend] if part.bend else [])
        for i in reversed(range(len(bends))):
            b = bends[i]
            bend_deg = g(b.get("channel") or ("bend" if i == 0 else "bend%d" % (i + 1)))
            if abs(bend_deg) <= 1e-4:
                continue
            fn = D.bend_fn(tuple(b["origin"]), b.get("angle", -90.0), b["length"], bend_deg, b.get("falloff"))
            if b.get("region"):
                y0, y1 = b["region"]
                fn = D.weighted(fn, lambda p, y0=y0, y1=y1: D.smoothstep(y0, y1, p[1]))
            fns.append(fn)
        st = g("stretch", 1.0)
        if abs(st - 1.0) > 1e-4:
            fns.append(D.squash_fn(part.squash_origin, part.squash_axis + g("squash_angle"), st))
        return fns

    def world(self, pose, root=P.IDENTITY):
        """Per part: (world matrix, own deformers, ride) where ride is None or (parent matrix, parent
        deformers, local matrix) for parts whose drawing bends with their parent."""
        out = {}

        def visit(pid, parent_m, parent_fns):
            part = self.parts[pid]
            L = self.local_matrix(part, pose)
            fns = self.deformers(part, pose)
            ride = None
            live = [f for f in parent_fns if f is not None]
            if live and part.ride == "deform":
                ride = (parent_m, live, L)
                m = P.mat_mul(parent_m, L)
            elif live and part.ride == "carry":
                m = P.mat_mul(parent_m, P.mat_mul(carry_matrix(part.pivot, live), L))
            else:
                m = P.mat_mul(parent_m, L)
            out[pid] = (m, fns, ride)
            for c in self.children(pid):
                visit(c, m, fns)

        for pid in self.order:
            if self.parts[pid].parent is None:
                visit(pid, root, [])
        return out

    def _place(self, subs, entry):
        m, fns, ride = entry
        subs = D.apply(subs, *fns)
        if ride is None:
            return P.transform(subs, m)
        pm, pfns, L = ride
        return P.transform(D.apply(P.transform(subs, L), *pfns), pm)

    def point(self, name, pose, root=P.IDENTITY, world=None):
        """World position of a named point (a hand, a beak tip, a pad tip) after deformation."""
        pid, loc = self.points[name]
        w = world or self.world(pose, root)
        if isinstance(loc, str):
            loc = self.parts[pid].component.point(pose, pid, loc)
        sub = [{"start": tuple(loc), "segs": [], "closed": False}]
        return self._place(sub, w[pid])[0]["start"]

    def shapes(self, pose, root=P.IDENTITY, world=None):
        """Posed shapes (world coordinates) sorted by z, each tagged with its part id."""
        w = world or self.world(pose, root)
        hidden = set()
        for pid in self.order:
            part = self.parts[pid]
            if pose.get("%s.hide" % pid) or (part.parent in hidden):
                hidden.add(pid)
        items = []
        for idx, pid in enumerate(self.order):
            if pid in hidden:
                continue
            part = self.parts[pid]
            entry = w[pid]
            swap = pose.get("%s.swap" % pid)
            if part.component is not None:
                local = part.component.draw(pose, pid)
            elif swap and swap in part.swaps:
                local = part.swaps[swap]
            else:
                local = part.shapes
            op = pose.get("%s.opacity" % pid, 1.0)
            if op <= 0.001:
                continue
            z = part.z + pose.get("%s.z" % pid, 0.0)
            sc = _mscale(entry[0])
            for s in local:
                sh = dict(s)
                sh["subs"] = self._place(s["subs"], entry)
                if s.get("clip") is not None:
                    sh["clip"] = self._place(s["clip"], entry)
                sh["opacity"] = s.get("opacity", 1.0) * op
                sh["part"] = pid
                sh["scale"] = sc
                sh["m"] = entry[0]
                items.append((z, idx, sh))
        items.sort(key=lambda it: (it[0], it[1]))
        return [it[2] for it in items]


def carry_matrix(pivot, fns, probe=4.0):
    """Rigid matrix that moves a child's pivot to where its parent's deformation takes it and turns it
    with the deformed surface there (estimated from a short probe along local up)."""
    p = tuple(pivot)
    up = (p[0], p[1] - probe)
    q = D.apply_point(p, fns)
    r = D.apply_point(up, fns)
    ang = math.degrees(math.atan2(r[1] - q[1], r[0] - q[0])) + 90.0
    return P.mat_mul(P.translate(q[0], q[1]), P.mat_mul(P.rotate(ang), P.translate(-p[0], -p[1])))


def _mscale(m):
    a, b, c, d, _, _ = m
    return abs(a * d - b * c) ** 0.5


def _inverse(m):
    a, b, c, d, e, f = m
    det = a * d - b * c
    if abs(det) < 1e-12:
        return P.IDENTITY
    ia, ib, ic, id_ = d / det, -b / det, -c / det, a / det
    return (ia, ib, ic, id_, -(ia * e + ic * f), -(ib * e + id_ * f))


def inverse(m):
    return _inverse(m)
