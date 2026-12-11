#!/usr/bin/env python3
"""Procedural backgrounds for SPLICE87 graphics (Creative Lab). Standard library + ffmpeg.

A backdrop is a moving ground generated from a kind, a seed and the style's palette: the same inputs always give the
same frames, so a graphic can be re-rendered or revised without drift. It sits under a kit graphic (content
"backdrop" on an opaque component) or renders on its own as a plate for the edit.

Kinds (each a field from 0 to 1 that tints the ground towards one palette colour):
  gradient   a broad soft band drifting across the frame
  blobs      three to five soft colour pools wandering on slow Lissajous paths (a mesh-gradient feel)
  halftone   a dot screen whose dot size follows a slow travelling wave (print, comic)
  sunburst   rays turning slowly about a point (comic, celebration)
  grid       graph paper sliding by (notebook, plan, data)
  stripes    diagonal stripes sliding by (energy, warning, retro)

Readability is designed in, not checked afterwards: `amount` (how far the field may move the ground towards its
colour) is capped so the style's ink keeps 4.5:1 contrast and its muted ink 3:1 against every colour the backdrop can
produce. The cap and the worst contrast are recorded.

Every ffmpeg call is bounded: an explicit frame count and a wall-clock timeout (style_looks.run_ff).

Usage:
  backdrops.py list
  backdrops.py render --kind blobs --seed 7 --size 1920x1080 --seconds 6 [--fps 30] [--amount 0.35] [--speed 1]
                      [--palette PALETTE.json] [--ink HEX] [--muted HEX] OUT(.mov|.mp4|.png|DIR)
"""
import argparse
import json
import math
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import style_looks  # noqa: E402

KINDS = {
    "gradient": {"tint": "accent", "work": 0.25, "about": "a broad soft band drifting across the frame"},
    "blobs": {"tint": "subject", "work": 0.25, "about": "soft colour pools wandering on slow paths"},
    "halftone": {"tint": "ink", "work": 1.0, "about": "a dot screen whose dots swell with a travelling wave"},
    "sunburst": {"tint": "accent", "work": 0.5, "about": "rays turning slowly about a point"},
    "grid": {"tint": "ink", "work": 1.0, "about": "graph paper sliding by"},
    "stripes": {"tint": "accent", "work": 0.5, "about": "diagonal stripes sliding by"},
}
DEFAULT_AMOUNT = 0.35
INK_RATIO, MUTED_RATIO = 4.5, 3.0


class BackdropError(Exception):
    pass


def _rgb(h):
    h = h.lstrip("#")[:6]
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _hex(c):
    return "#" + "".join(f"{max(0, min(255, round(v))):02x}" for v in c)


def _mix(a, b, t):
    return _hex(tuple(x + (y - x) * t for x, y in zip(_rgb(a), _rgb(b))))


def _lum(h):
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (ch(v) for v in _rgb(h))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = _lum(a), _lum(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def safe_amount(ground, tint, inks, requested=DEFAULT_AMOUNT):
    """The largest amount <= requested for which every colour mix(ground, tint, 0..amount) keeps each (ink, ratio) in
    inks readable. The field only moves the ground towards the tint, so the worst colour is at an end or in between;
    the range is sampled finely."""
    def ok(a):
        for i in range(0, 21):
            c = _mix(ground, tint, a * i / 20)
            if any(contrast(ink, c) < r for ink, r in inks):
                return False
        return True
    if not ok(0):
        raise BackdropError("the ink is already unreadable on the plain ground")
    lo, hi = 0.0, float(requested)
    if ok(hi):
        return hi
    for _ in range(24):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if ok(mid) else (lo, mid)
    return math.floor(lo * 1000) / 1000                  # rounded down: never past the limit


def worst_contrast(ground, tint, amount, ink):
    return math.floor(min(contrast(ink, _mix(ground, tint, amount * i / 20)) for i in range(21)) * 100) / 100


def params_for(kind, seed, W, H, speed=1.0):
    """Seeded parameters of a kind (positions as frame fractions, speeds in cycles a second)."""
    if kind not in KINDS:
        raise BackdropError(f"unknown backdrop {kind!r}; one of {', '.join(KINDS)}")
    rng = random.Random(f"{kind}:{int(seed)}")
    s = float(speed)
    if not 0 <= s <= 3:
        raise BackdropError("speed must be 0..3")
    short = min(W, H)
    if kind == "gradient":
        return {"angle": rng.uniform(0, 180), "turn_dps": rng.choice((-1, 1)) * rng.uniform(1.5, 3.0) * s,
                "period": rng.uniform(1.1, 1.6), "drift": rng.uniform(0.04, 0.08) * s, "phase": rng.uniform(0, 1)}
    if kind == "blobs":
        n = rng.randint(3, 5)
        return {"blobs": [{"cx": rng.uniform(0.2, 0.8), "cy": rng.uniform(0.2, 0.8), "ax": rng.uniform(0.12, 0.28),
                           "ay": rng.uniform(0.10, 0.22), "fx": rng.uniform(0.03, 0.07) * s, "fy": rng.uniform(0.03, 0.07) * s,
                           "ph": rng.uniform(0, 2 * math.pi), "r": rng.uniform(0.22, 0.38)} for _ in range(n)]}
    if kind == "halftone":
        return {"pitch_px": round(short * rng.uniform(0.022, 0.032), 2), "angle": rng.choice((15, 45, 75)),
                "wave": rng.uniform(0.6, 1.0), "speed": rng.uniform(0.05, 0.1) * s, "min": 0.12, "max": 0.46}
    if kind == "sunburst":
        return {"cx": rng.uniform(0.35, 0.65), "cy": rng.uniform(0.4, 0.75), "rays": rng.choice((12, 14, 16, 18, 20)),
                "turn_dps": rng.choice((-1, 1)) * rng.uniform(2.0, 4.0) * s}
    if kind == "grid":
        return {"pitch_px": round(short * rng.uniform(0.04, 0.06), 2), "major": 5, "line_px": max(1.0, short / 900),
                "vx_pps": round(short * rng.uniform(0.006, 0.012) * s * rng.choice((-1, 1)), 3),
                "vy_pps": round(short * rng.uniform(0.003, 0.008) * s, 3)}
    return {"pitch_px": round(short * rng.uniform(0.07, 0.1), 2), "angle": rng.choice((30, 45, 60, 120, 135)),
            "duty": rng.uniform(0.35, 0.5), "speed": rng.uniform(0.15, 0.3) * s}


def field_expr(kind, p, W, H):
    """A geq luminance expression (0..255) of the field at X, Y (pixels of the working frame) and T (seconds)."""
    if kind == "gradient":
        th = f"({math.radians(p['angle']):.5f}+{math.radians(p['turn_dps']):.6f}*T)"
        u = f"((X/W-0.5)*cos({th})+(Y/H-0.5)*sin({th})*H/W)"
        return f"255*(0.5+0.5*sin(2*PI*({u}/{p['period']:.4f}+{p['drift']:.4f}*T+{p['phase']:.4f})))"
    if kind == "blobs":
        terms = []
        for b in p["blobs"]:
            cx = f"({b['cx']:.4f}+{b['ax']:.4f}*sin(2*PI*{b['fx']:.4f}*T+{b['ph']:.4f}))"
            cy = f"({b['cy']:.4f}+{b['ay']:.4f}*cos(2*PI*{b['fy']:.4f}*T+{b['ph'] * 0.7:.4f}))"
            terms.append(f"exp(-(pow(X/W-{cx},2)*W/H+pow(Y/H-{cy},2)*H/W)/{b['r'] ** 2:.4f})")
        return f"255*min(1,{'+'.join(terms)})"
    if kind == "halftone":
        P = p["pitch_px"]
        a = math.radians(p["angle"])
        ca, sa = math.cos(a), math.sin(a)
        u, v = f"(X*{ca:.5f}+Y*{sa:.5f})", f"(Y*{ca:.5f}-X*{sa:.5f})"
        du, dv = f"(mod({u},{P})-{P / 2})", f"(mod({v}+{4 * P},{P})-{P / 2})"
        size = f"({p['min']}+({p['max']}-{p['min']})*(0.5+0.5*sin(2*PI*({p['wave']:.4f}*(X+Y)/W-{p['speed']:.4f}*T))))"
        return f"255*clip({size}*{P}-hypot({du},{dv})+0.5,0,1)"
    if kind == "sunburst":
        cx, cy = p["cx"] * W, p["cy"] * H
        a = f"(atan2(Y-{cy:.2f},X-{cx:.2f})+{math.radians(p['turn_dps']):.6f}*T)"
        return f"255*clip(0.5+2.5*sin({p['rays']}*{a}),0,1)*clip(hypot(X-{cx:.2f},Y-{cy:.2f})/{0.08 * min(W, H):.2f},0,1)"
    if kind == "grid":
        P, lw = p["pitch_px"], p["line_px"]
        x, y = f"(X+{p['vx_pps']}*T+{8 * P})", f"(Y+{p['vy_pps']}*T+{8 * P})"
        minor = f"max(lt(mod({x},{P}),{lw}),lt(mod({y},{P}),{lw}))"
        major = f"max(lt(mod({x},{P * p['major']}),{2 * lw}),lt(mod({y},{P * p['major']}),{2 * lw}))"
        return f"255*max(0.45*{minor},{major})"
    P = p["pitch_px"]
    a = math.radians(p["angle"])
    u = f"(X*{math.cos(a):.5f}+Y*{math.sin(a):.5f})"
    return f"255*clip(0.5+3*(sin(2*PI*({u}/{P}-{p['speed']:.4f}*T))-cos(PI*{p['duty']:.3f})),0,1)"


def render(kind, seed, size, seconds, fps, out, palette, amount=DEFAULT_AMOUNT, speed=1.0, inks=None):
    """Render a backdrop to OUT: a directory (a 1-based JPEG sequence, the kit's moving-frames input), a .png still
    (frame 0) or a .mov/.mp4 plate. Returns the record (kind, seed, parameters, applied amount, worst contrast)."""
    W, H = (int(v) for v in size)
    if W < 16 or H < 16:
        raise BackdropError("size too small")
    fps = float(fps)
    n = max(1, int(round(float(seconds) * fps)))
    pal = dict(palette)
    ground = pal.get("ground") or "#f4eee2"
    tint = pal.get(KINDS.get(kind, {}).get("tint", "accent")) or pal.get("accent") or pal.get("ink") or "#000000"
    p = params_for(kind, seed, W, H, speed)
    inks = inks if inks is not None else [(pal.get("ink", "#000000"), INK_RATIO)] + (
        [(pal["muted"], MUTED_RATIO)] if pal.get("muted") else [])
    if not 0 <= float(amount) <= 1:
        raise BackdropError("amount must be 0..1")
    applied = safe_amount(ground, tint, inks, float(amount)) if inks else float(amount)
    work = KINDS[kind]["work"]
    w2, h2 = max(16, int(W * work) // 2 * 2), max(16, int(H * work) // 2 * 2)
    expr = field_expr(kind, p, w2, h2) if work == 1.0 else field_expr(kind, _scaled(kind, p, work), w2, h2)
    g0, t0 = _rgb(ground), _rgb(tint)
    lut = ":".join(f"{c}='{g0[i]}+({t0[i] - g0[i]})*{applied:.4f}*val/255'" for i, c in enumerate("rgb"))
    vf = (f"format=gray,geq=lum='{expr}'" + (f",scale={W}:{H}:flags=bicubic" if (w2, h2) != (W, H) else "")
          + f",format=rgb24,lutrgb={lut}")
    still = Path(out).suffix.lower() in (".png", ".jpg", ".jpeg")
    frames = 1 if still else n
    src = ["-f", "lavfi", "-i", f"color=c=black:s={w2}x{h2}:r={fps:g}:d={frames / fps + 1:.4f}"]
    out = Path(out)
    if still:
        style_looks._ff(*src, "-vf", vf, "-frames:v", 1, out, frames=1)
    elif out.suffix == "":
        out.mkdir(parents=True, exist_ok=True)
        for old in out.glob("[0-9]" * 5 + ".jpg"):
            old.unlink()
        style_looks._ff(*src, "-vf", vf, "-frames:v", frames, "-q:v", 3, "-start_number", 1, out / "%05d.jpg", frames=frames)
    else:
        out.parent.mkdir(parents=True, exist_ok=True)
        style_looks._ff(*src, "-vf", vf, *style_looks._encode_args(out, frames), frames=frames)
    rec = {"kind": kind, "seed": int(seed), "size": [W, H], "fps": fps, "frames": frames, "params": p,
           "ground": ground, "tint": tint, "amount_requested": float(amount), "amount": applied, "speed": float(speed),
           "contrast": {ink: worst_contrast(ground, tint, applied, ink) for ink, _ in inks},
           "regenerate": f"backdrops.py render --kind {kind} --seed {int(seed)} --size {W}x{H} --seconds {frames / fps:g} "
                         f"--fps {fps:g} --amount {float(amount):g} --speed {float(speed):g}"}
    if applied < float(amount):
        rec["capped"] = f"amount {float(amount):g} lowered to {applied:g} so the type keeps its contrast"
    return rec


def _scaled(kind, p, work):
    """Pixel parameters of a kind at the working resolution (fraction-based kinds are unchanged)."""
    q = dict(p)
    for key in ("pitch_px", "line_px", "vx_pps", "vy_pps"):
        if key in q:
            q[key] = q[key] * work
    return q


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    r = sub.add_parser("render")
    r.add_argument("--kind", required=True, choices=list(KINDS))
    r.add_argument("--seed", type=int, default=1)
    r.add_argument("--size", default="1920x1080")
    r.add_argument("--seconds", type=float, default=6.0)
    r.add_argument("--fps", type=float, default=30.0)
    r.add_argument("--amount", type=float, default=DEFAULT_AMOUNT)
    r.add_argument("--speed", type=float, default=1.0)
    r.add_argument("--palette", help="JSON with ground, ink, muted, accent, subject (a style's palette)")
    r.add_argument("--ink")
    r.add_argument("--muted")
    r.add_argument("out")
    ns = ap.parse_args(argv)
    if ns.cmd == "list":
        for k, v in KINDS.items():
            print(f"{k:10} tint {v['tint']:8} {v['about']}")
        return 0
    pal = {"ground": "#f4eee2", "ink": "#1f2a33", "muted": "#5b6670", "accent": "#d9822b", "subject": "#c8553d"}
    if ns.palette:
        j = json.loads(Path(ns.palette).read_text())
        pal.update(j.get("palette", j))
    if ns.ink:
        pal["ink"] = ns.ink
    if ns.muted:
        pal["muted"] = ns.muted
    try:
        W, H = (int(v) for v in ns.size.lower().split("x"))
        rec = render(ns.kind, ns.seed, (W, H), ns.seconds, ns.fps, ns.out, pal, ns.amount, ns.speed)
    except (BackdropError, style_looks.LookError, ValueError) as e:
        print(f"backdrops: {e}", file=sys.stderr)
        return 2
    print(json.dumps(rec, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
