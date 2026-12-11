"""Characters, layers, camera and the per-frame display list.

A ``Character`` owns a rig, its screen placement and baked channel arrays (authored spring tracks plus
additive procedural layers). A ``Scene`` stacks layers (plates, characters, props, foreground mattes,
paper) under a camera and produces, for each output frame, a display list of plain drawing operations
that a backend rasterises. Characters are exposed on twos unless their motion asks for ones, and every
drawing gets its own line boil, so a held pose still breathes like hand-drawn cels. Standard library.
"""
import math

from . import deform as D
from . import motion as M
from . import paths as P


class Look:
    """Mid-century finish for characters: ink colour, line weight, boil and fill registration offset."""

    def __init__(self, line="#292721", line_map=None, line_scale=1.0, boil=0.9, boil_freq=0.018,
                 registration=(1.6, 1.1), fill_tint=None, min_width=1.2, finish=None):
        self.line = line
        self.line_map = line_map or {}
        self.line_scale = line_scale
        self.boil = boil                    # screen pixels
        self.boil_freq = boil_freq          # per screen pixel
        self.registration = registration    # fill offset from line (screen px), like an off-register print
        self.fill_tint = fill_tint
        self.min_width = min_width
        self.finish = finish                # painterly.Finish: brush ink and painted washes instead of flat vector


def styled_ops(shapes, look, drawing, seed=0, extra=None):
    """Turn posed shapes (screen space) into draw ops with boil, ink and registration offset."""
    bfn = D.boil_fn(drawing, look.boil, look.boil_freq, seed)
    rx, ry = look.registration
    ops = []
    for s in shapes:
        subs = D.apply(s["subs"], *(extra or []))
        subs = D.apply(subs, bfn)
        clip = s.get("clip")
        if clip is not None:
            clip = D.apply(D.apply(clip, *(extra or [])), bfn)
        alpha = s.get("opacity", 1.0)
        if s.get("fill"):
            fsubs = P.transform(subs, P.translate(rx, ry)) if (rx or ry) else subs
            fclip = P.transform(clip, P.translate(rx, ry)) if (clip is not None and (rx or ry)) else clip
            ops.append({"op": "path", "d": fsubs, "fill": s["fill"], "alpha": alpha * s.get("fill_opacity", 1.0),
                        "clip": fclip})
        if s.get("stroke") and s.get("width", 0) > 0:
            col = look.line_map.get(s["stroke"].upper(), look.line_map.get(s["stroke"], s["stroke"]))
            w = max(look.min_width, s["width"] * s.get("scale", 1.0) * look.line_scale)
            ops.append({"op": "path", "d": subs, "stroke": col, "width": w, "cap": s.get("cap", "round"),
                        "join": s.get("join", "round"), "alpha": alpha * s.get("stroke_opacity", 1.0), "clip": clip,
                        "trim": s.get("trim")})
    return ops


class Character:
    def __init__(self, name, rig, x, y, unit_px, facing=1.0, seed=0, look=None, fps=24, frames=0):
        self.name = name
        self.rig = rig
        self.x, self.y = float(x), float(y)
        self.unit_px = float(unit_px)
        self.seed = seed
        self.look = look or Look()
        self.fps = fps
        self.n = frames
        self.tracks = {}
        self.steps = {}
        self.additive = {}
        self.channels = {}
        self.ones = None
        self.exposure = None
        self.track("root.facing", facing, "snap")
        self.hidden_ranges = []
        self.stretch_limits = None     # (min, max) root squash/stretch, smear included; None = unlimited
        self.follow = {}                    # channel -> (source channel, delay, looseness, gain)
        self.secondaries = []               # (channel, {source: gain or ("vel", gain)}, freq, zeta, delay)
        self.speed_parts = ["root.x", "root.y"]

    # authoring --------------------------------------------------------------
    def track(self, name, rest=0.0, tempo="settle"):
        if name not in self.tracks:
            self.tracks[name] = M.Track(rest, tempo)
        return self.tracks[name]

    def step(self, name, rest=None):
        if name not in self.steps:
            self.steps[name] = M.StepTrack(rest)
        return self.steps[name]

    def add(self, name, arr):
        cur = self.additive.get(name)
        self.additive[name] = arr if cur is None else M.add(cur, arr)

    def follow_through(self, channel, source, delay=0.12, looseness=0.6, gain=1.0):
        """Drive channel from another channel's keys, later and looser (overlapping action)."""
        self.follow[channel] = (source, delay, looseness, gain)

    def secondary(self, channel, sources, freq=1.8, zeta=0.4, delay=0.06):
        """Overlapping action on baked motion: channel += spring(sum of gain * source), where a source can
        be a position (``"cabeza.rot": -0.8``) or a velocity (``"root.x": ("vel", 0.3)``). Lower freq and
        zeta make the part arrive later and overshoot more (a counterweight, feathers, a trailing pad)."""
        self.secondaries.append((channel, sources, freq, zeta, delay))

    def key_pose(self, t, pose, tempo="settle", anticipate=0.0, only=None, lead=None):
        """Set a key on every channel of a pose dict at time t."""
        for ch, v in pose.items():
            if only and not any(ch.startswith(o) for o in only):
                continue
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                self.track(ch, _rest_for(ch)).key(t, v, tempo, anticipate=anticipate if _anticipates(ch) else 0.0, lead=lead)
            else:
                self.step(ch).key(t, v)

    # baking -------------------------------------------------------------------
    def bake(self, n=None, ones_threshold=9.0):
        n = n or self.n
        self.n = n
        ch = {}
        for name, tr in self.tracks.items():
            ch[name] = tr.sample(self.fps, n)
        for name, (src, delay, loose, gain) in self.follow.items():
            base = self.tracks.get(src)
            if base is None:
                continue
            arr = base.follow(self.fps, n, delay, loose)
            own = ch.get(name)
            ch[name] = [gain * a + (own[i] if own else 0.0) for i, a in enumerate(arr)]
        for name, arr in self.additive.items():
            base = ch.get(name) or [_rest_for(name)] * n
            ch[name] = [b + (arr[i] if i < len(arr) else 0.0) for i, b in enumerate(base)]
        # layered channels: "x.rot@gaze" adds onto "x.rot" (gaze, speech and poses keyed independently)
        for name in [k for k in ch if "@" in k]:
            base_name = name.split("@", 1)[0]
            base = ch.get(base_name) or [_rest_for(base_name)] * n
            arr = ch.pop(name)
            ch[base_name] = [b + arr[i] for i, b in enumerate(base)]
        for name, srcs, freq, zeta, delay in self.secondaries:
            target = [0.0] * n
            for src, g in srcs.items():
                arr = ch.get(src)
                if arr is None:
                    continue
                if isinstance(g, tuple):
                    kind, gain = g
                    for i in range(1, n):
                        target[i] += gain * (arr[i] - arr[i - 1]) * self.fps / 24.0
                else:
                    rest = _rest_for(src)          # respond to the departure from rest (stretch rests at 1)
                    for i in range(n):
                        target[i] += g * (arr[i] - rest)
            sec = M.spring_filter(target, self.fps, freq, zeta, delay)
            base = ch.get(name) or [_rest_for(name)] * n
            ch[name] = [b + sec[i] for i, b in enumerate(base)]
        for name, st in self.steps.items():
            ch[name] = st.sample(self.fps, n)
        self.channels = ch
        speeds = [0.0] * n
        for c in self.speed_parts:
            arr = ch.get(c)
            if not arr:
                continue
            k = self.unit_px if not c.startswith("root.") else 1.0
            for i in range(1, n):
                speeds[i] += abs(arr[i] - arr[i - 1]) * k
        for c, arr in ch.items():
            if c.endswith(".rot") and isinstance(arr[0], (int, float)):
                for i in range(1, n):
                    speeds[i] += abs(arr[i] - arr[i - 1]) * 0.6
        self.speeds = speeds
        mask = M.ones_from_speed(speeds, ones_threshold)
        for name in self.channels:
            if name.endswith(".close"):
                arr = self.channels[name]
                for i in range(1, n):
                    if abs(arr[i] - arr[i - 1]) > 0.18:
                        mask[i] = True
        for name, arr in self.channels.items():
            if name.endswith(".ones"):
                for i in range(n):
                    if arr[i]:
                        mask[i] = True
        self.ones = mask
        self.exposure = M.exposure(n, mask)
        return self

    def pose_at(self, f):
        f = max(0, min(self.n - 1, f))
        return {k: v[f] for k, v in self.channels.items()}

    def root_matrix(self, pose):
        fx = pose.get("root.facing", 1.0)
        gx, gy = self.rig.ground
        m = P.translate(self.x + pose.get("root.x", 0.0), self.y + pose.get("root.y", 0.0))
        m = P.mat_mul(m, P.rotate(pose.get("root.rot", 0.0)))
        sc = pose.get("root.scale", 1.0)            # depth: smaller as the character walks away from camera
        m = P.mat_mul(m, P.scale(self.unit_px * fx * sc, self.unit_px * sc))
        return P.mat_mul(m, P.translate(-gx, -gy))

    def ground_point(self, pose):
        return (self.x + pose.get("root.x", 0.0), self.y + pose.get("root.y", 0.0))

    @staticmethod
    def rig_pose(pose):
        """The pose without the ``root.*`` placement channels: those move the character on screen in pixels and
        must not also reach a rig part that happens to be called ``root``."""
        return {k: v for k, v in pose.items() if not k.startswith("root.")}

    def screen_point(self, name, f):
        """A rig point on screen, through the same root squash and motion smear the drawing gets, so props held
        or balanced on a part stay on it through hops and landings."""
        d = self.exposure[f] if self.exposure else f
        pose = self.pose_at(d)
        root = self.root_matrix(pose)
        pt = self.rig.point(name, self.rig_pose(pose), root)
        return D.apply_point(pt, self.root_deforms(d, pose, root))

    def root_deforms(self, d, pose, root, shapes=None):
        """The whole-body deformers for drawing d: squash/stretch about the ground point, then the motion smear."""
        gx, gy = self.ground_point(pose)
        extra = []
        st = pose.get("root.stretch", 1.0)
        lim = getattr(self, "stretch_limits", None)       # (min, max) of squash x smear, keeps the silhouette
        if lim:
            st = max(lim[0], min(lim[1], st))
        if abs(st - 1.0) > 1e-3:
            extra.append(D.squash_fn((gx, gy), -90.0 + pose.get("root.rot", 0.0) + pose.get("root.squash_angle", 0.0), st))
        if d > 0:
            prev = self.pose_at(d - 1)
            vx = pose.get("root.x", 0) - prev.get("root.x", 0)
            vy = pose.get("root.y", 0) - prev.get("root.y", 0)
            if math.hypot(vx, vy) > 6:
                if shapes is None:
                    shapes = self.rig.shapes(self.rig_pose(pose), root)
                lead = max(P.bbox(s["subs"])[3] for s in shapes) if shapes else gy
                cap = 1.45 if not lim else max(1.0, min(1.45, lim[1] / max(1.0, st), st / lim[0] if st < 1 else 1.45))
                extra.append(D.smear_fn((gx, (gy + lead) / 2.0), (vx, vy), gain=0.012, limit=cap))
        return [e for e in extra if e is not None]

    def ops(self, f):
        if pose_hidden(self, f):
            return []
        d = self.exposure[f] if self.exposure else f
        pose = self.pose_at(d)
        root = self.root_matrix(pose)
        shapes = self.rig.shapes(self.rig_pose(pose), root)
        if self.look.finish is not None:
            from . import painterly
            return painterly.painted_ops(shapes, self.look, self.look.finish, d, self.seed,
                                         self.root_deforms(d, pose, root, shapes),
                                         char_px=self.unit_px * self.rig.height * pose.get("root.scale", 1.0))
        return styled_ops(shapes, self.look, d, self.seed, self.root_deforms(d, pose, root, shapes))


def pose_hidden(ch, f):
    return any(a <= f < b for a, b in ch.hidden_ranges)


def _rest_for(ch):
    if "@" in ch:
        return 0.0
    tail = ch.rsplit(".", 1)[-1]
    return {"stretch": 1.0, "scale": 1.0, "opacity": 1.0, "pupil": 1.0, "reach": 1.0, "sx": 1.0,
            "facing": 1.0}.get(tail, 0.0)


def _anticipates(ch):
    tail = ch.split("@", 1)[0].rsplit(".", 1)[-1]
    return tail in ("rot", "x", "y", "bend", "a1", "a2")


class Camera:
    """A 2D camera: centre and zoom as spring tracks, plus seeded handheld drift (off by default)."""

    def __init__(self, width, height, fps=24):
        self.w, self.h = width, height
        self.fps = fps
        self.cx = M.Track(width / 2.0, "glide")
        self.cy = M.Track(height / 2.0, "glide")
        self.zoom = M.Track(1.0, "glide")
        self.cuts = []                      # (time, cx, cy, zoom): hard cuts, no spring
        self.bounds = None                  # (x0, y0, x1, y1): never frame outside the painted set
        self.baked = None

    def cut(self, t, cx, cy, zoom):
        self.cuts.append((t, cx, cy, zoom))
        self.cuts.sort()

    def clamp(self, cx, cy, z, bounds):
        """Keep the view inside bounds: zoom in just enough to fit, then slide the centre in."""
        x0, y0, x1, y1 = bounds
        z = max(z, self.w / float(x1 - x0), self.h / float(y1 - y0))
        hw, hh = self.w / (2.0 * z), self.h / (2.0 * z)
        return min(max(cx, x0 + hw), x1 - hw), min(max(cy, y0 + hh), y1 - hh), z

    def bake(self, n):
        arr = {"cx": self.cx.sample(self.fps, n), "cy": self.cy.sample(self.fps, n), "zoom": self.zoom.sample(self.fps, n)}
        self.baked = arr

    def matrix(self, f):
        cx = self.baked["cx"][f]
        cy = self.baked["cy"][f]
        z = self.baked["zoom"][f]
        if self.bounds:
            cx, cy, z = self.clamp(cx, cy, z, self.bounds)
        return P.mat_mul(P.translate(self.w / 2.0, self.h / 2.0), P.mat_mul(P.scale(z), P.translate(-cx, -cy)))


class Scene:
    def __init__(self, width, height, fps=24, frames=0, background="#FCF4E3"):
        self.w, self.h = width, height
        self.fps = fps
        self.n = frames
        self.background = background
        self.layers = []                    # (z, name, fn(frame) -> ops, camera_bound)
        self.camera = Camera(width, height, fps)
        self.characters = {}

    def add_layer(self, z, name, fn, camera=True):
        self.layers.append((z, name, fn, camera))
        self.layers.sort(key=lambda l: l[0])

    def add_character(self, ch, z):
        self.characters[ch.name] = ch
        self.add_layer(z, ch.name, ch.ops)

    def bake(self):
        for ch in self.characters.values():
            ch.bake(self.n)
        self.camera.bake(self.n)

    def frame(self, f):
        cam = self.camera.matrix(f)
        out = [{"op": "clear", "color": self.background}]
        for z, name, fn, bound in self.layers:
            ops = fn(f)
            if not ops:
                continue
            out.append({"op": "group", "m": cam if bound else P.IDENTITY, "ops": ops})
        return out
