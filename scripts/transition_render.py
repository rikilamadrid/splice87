#!/usr/bin/env python3
"""SPLICE87 transition rendering: the chosen join, rendered independently, only when its source conditions hold.

Standard library + ffmpeg. transition_select.py decides which join serves a cut; this script renders that join as a
short clip for the edit to place between the two cuts, and writes the sound cues that belong to it.

  transition_render.py render JOIN.json --out OUT_DIR [--fps 30] [--size WxH] [--transition NAME] [--no-measure] [--json]
  transition_render.py cues JOIN.json [--fps 30] [--transition NAME] [--out CUES.json]     cues only, no media
  transition_render.py methods                                                             what renders, and how

JOIN is transition_select's schema plus the media: out.src and out.t_out (seconds: the outgoing shot's last frame
time, where the plain cut would leave it) and in.src and in.t_in (where the plain cut would enter the incoming shot).
"transition" names the join to render; without it transition_select.choose() picks. "params" may set frames (the
method's own range), color (dip: black | white), direction (directional-wipe: left-to-right | right-to-left |
top-to-bottom | bottom-to-top, or east | west | north | south | forward | back).

THE RULE. The chosen transition's conditions are re-run first (transition_select's needs, plus the renderer's own:
the wipe needs a direction to express). Evidence the join does not state is measured from the sources where it can
be (motion, luma, hue via transition_select.features), never assumed. If a condition fails, nothing is rendered:
exit 2 with the missing conditions. A cut, a split edit or a match cut is an edit, not a render.

OUTPUT (OUT_DIR): transition.mov (ProRes 422 HQ, yuv422p10le, no audio), transition.jpg (the cut frame),
transition.json (frames, fps, cut frame, method, conditions checked, measured evidence, native route, how the edit
places it), transition.cues.json (a sound_plan.py plan: anchored cues for the transition, or none with a note).

PLACEMENT. The clip replaces the timeline from cut - cut_frame/fps to cut + (frames - cut_frame)/fps, where cut is
the join's t. The outgoing shot is trimmed to end at out.t_out - cut_frame/fps; the incoming shot resumes at
in.t_in + (frames - cut_frame)/fps (freeze-intro inserts its frames and resumes at in.t_in). Overlapping methods
(dissolve, zoom-through) use source handles past out.t_out and before in.t_in; a missing handle is padded by holding
the nearest frame and reported.

ROUTE. Every method is one ffmpeg filter graph over two normalised F-frame segments (no per-pixel Python):
whip = shifted-copy accumulation (crop with per-frame offsets + mix, two stages: 9 x 3 copies) along the measured
direction, with a scale ramp to 1.1 at the peak (zoompan) and mirrored borders so shifted edges never show;
zoom-through = zoompan ease-in on A, 1.5 -> 1.0 ease-out on B, a 3-frame fade overlap, optional zoom-blur
accumulation; directional-wipe = maskedmerge through a soft-edged matte moved per frame; dissolve = xfade fade;
dip = fade out to colour, a held colour beat, fade in; photo-video = zoompan hold registered on the subject + xfade;
freeze-intro = one frame held by zoompan with a slight push. This is independent rendering, not a native Premiere or
After Effects transition: the native route is recorded beside it for an editor who wants the editable version.
"""
import argparse
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import transition_select as ts  # noqa: E402

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".heic", ".webp", ".bmp"}
METHODS = ("whip", "zoom-through", "directional-wipe", "dissolve", "dip", "photo-video", "freeze-intro")
ROUTES = {
    "whip": "ffmpeg: shifted-copy accumulation (crop + mix, 9 x 3 copies) along the pan, mirrored borders, zoompan 1.0-1.1",
    "zoom-through": "ffmpeg: zoompan ease-in (A) and 1.5-1.0 ease-out (B), xfade overlap, zoom-blur accumulation",
    "directional-wipe": "ffmpeg: maskedmerge through a soft-edged matte moved per frame (eased)",
    "dissolve": "ffmpeg: xfade fade",
    "dip": "ffmpeg: fade to colour, held colour beat, fade in, concat",
    "photo-video": "ffmpeg: zoompan hold registered on the subject + xfade fade",
    "freeze-intro": "ffmpeg: one frame held by zoompan with a slight push",
}
DIRECTIONS = {"left-to-right": "x+", "right-to-left": "x-", "top-to-bottom": "y+", "bottom-to-top": "y-",
              "east": "x+", "west": "x-", "south": "y+", "north": "y-", "forward": "x+", "back": "x-",
              "later": "x+", "earlier": "x-"}


class Refused(Exception):
    def __init__(self, method, missing, checked=None):
        super().__init__(f"{method}: conditions do not hold")
        self.method, self.missing, self.checked = method, missing, checked or []


class RenderError(RuntimeError):
    pass


def _f(n, fps):
    """Frame counts are authored at 30 fps and scale with the timeline."""
    return max(1, int(round(n * fps / 30.0)))


def ease_in(u):
    return u ** 3


def ease_out(u):
    return 1 - (1 - u) ** 3


def ease_io(u):
    return u * u * (3 - 2 * u)


def table(var, values, fmt="{:.4f}"):
    """Per-frame value table as an ffmpeg expression (nested if on the frame counter)."""
    expr = fmt.format(values[-1])
    for k in range(len(values) - 2, -1, -1):
        expr = f"if(eq({var},{k}),{fmt.format(values[k])},{expr})"
    return expr


# ---------------------------------------------------------------- conditions
def _speed_tone(join):
    tone, pace = join.get("tone") or "neutral", join.get("pace") or "medium"
    if tone in ("calm", "nostalgic") or pace == "slow":
        return "slow"
    if tone == "energetic" or pace == "fast":
        return "fast"
    return "medium"


def wipe_direction(join):
    """-> (axis+sign like 'x+', how it was decided) or (None, reason). Direction must come from the join."""
    p = join.get("params") or {}
    for key in (p.get("direction"), join.get("direction")):
        if key:
            d = DIRECTIONS.get(str(key).lower())
            if d is None:
                return None, f"direction {key!r} is not one of {', '.join(DIRECTIONS)}"
            return d, f"stated direction {key}"
    o, i = join.get("out") or {}, join.get("in") or {}
    if all(isinstance(s.get(k), (int, float)) for s in (o, i) for k in ("lon", "lat")):
        dlon = ((float(i["lon"]) - float(o["lon"]) + 540) % 360) - 180
        dlat = float(i["lat"]) - float(o["lat"])
        if abs(dlon) < 1e-6 and abs(dlat) < 1e-6:
            return None, "the two places share coordinates"
        if abs(dlon) * math.cos(math.radians((float(i["lat"]) + float(o["lat"])) / 2)) >= abs(dlat):
            return ("x+" if dlon > 0 else "x-"), f"place change {'east' if dlon > 0 else 'west'}ward (lon {dlon:+.2f})"
        return ("y-" if dlat > 0 else "y+"), f"place change {'north' if dlat > 0 else 'south'}ward (lat {dlat:+.2f})"
    if o.get("date") and i.get("date") and o["date"] != i["date"]:
        fwd = str(i["date"]) > str(o["date"])
        return ("x+" if fwd else "x-"), f"time moves {'forward' if fwd else 'back'} ({o['date']} -> {i['date']})"
    return None, "no direction to express"


def _is_image(src):
    return Path(str(src)).suffix.lower() in IMAGE_EXT


def measure(join, log):
    """Fill motion/luma/hue the join does not state from the sources (video sides only)."""
    for side, at_key in (("out", "t_out"), ("in", "t_in")):
        s = join[side]
        src = s.get("src")
        if not src or _is_image(src) or s.get("kind", "video") != "video":
            continue
        if s.get("motion") is not None and s.get("luma") is not None:
            continue
        try:
            f = ts.features(src, side, s.get(at_key))
        except ts.JoinError as e:
            log.append({"side": side, "error": str(e)})
            continue
        took = []
        for k in ("motion", "luma", "hue"):
            if s.get(k) is None and f.get(k) is not None:
                s[k] = f[k]
                took.append(k)
        s.setdefault("kind", "video")
        log.append({"side": side, "measured": took, "values": {k: f[k] for k in ("motion", "luma", "hue")},
                    "evidence": f["evidence"]})


def join_conditions(join, method):
    """Conditions decided by the join alone (render and the cue paths share them). -> (checked, missing)."""
    if method not in ts.T:
        raise Refused(method, [f"{method!r} is not in transition_select's vocabulary"])
    if method not in METHODS:
        raise Refused(method, [f"{method} is an edit, not a rendered transition (render: {', '.join(METHODS)})"])
    missing = list(ts.T[method]["needs"](join))
    checked = [f"transition_select needs({method})"]
    if method == "directional-wipe":
        d, why = wipe_direction(join)
        checked.append(f"wipe direction: {why}")
        if d is None:
            missing.append(f"a direction to express ({why}): params.direction, out/in lon+lat, or out/in date")
    return checked, missing


def cue_conditions(join, method):
    """The renderer's own checks that need no media: raise Refused, so cue plans never promise a refused render."""
    checked, missing = join_conditions(join, method)
    if missing:
        raise Refused(method, missing, checked)
    return checked


def conditions(join, method):
    """-> list of checked condition strings; raises Refused with the missing ones."""
    checked, missing = join_conditions(join, method)
    for side, key in (("out", "t_out"), ("in", "t_in")):
        s = join[side]
        if method == "freeze-intro" and side == "out":
            continue
        if not s.get("src"):
            missing.append(f"{side}.src (the {side}going media)")
        elif not Path(str(s["src"])).exists():
            missing.append(f"{side}.src {s['src']} exists")
        if s.get("src") and not _is_image(s["src"]) and s.get(key) is None:
            missing.append(f"{side}.{key} (seconds in the source)")
    if method == "photo-video":
        photo = "out" if join["out"].get("kind") == "photo" else "in"
        if join[photo].get("src") and not _is_image(join[photo]["src"]) and join[photo].get("t_out" if photo == "out" else "t_in") is None:
            missing.append(f"{photo}.src a still image (or a frame time) for the photograph")
    if missing:
        raise Refused(method, missing, checked)
    return checked


def source_conditions(join, method, L, fps):
    """Join times must lie inside the sources, and no side may be mostly padding. -> checked; raises Refused."""
    F, c = L["frames"], L["cut"]
    missing, checked = [], []
    sides = (("in", "t_in", 0.0),) if method == "freeze-intro" else (("out", "t_out", c / fps), ("in", "t_in", c / fps))
    for side, key, back in sides:
        s = join[side]
        if _is_image(s["src"]) or (method == "photo-video" and L["photo"] == side):
            if method == "photo-video" and not _is_image(s["src"]):
                _, _, dur = probe(s["src"])
                t = float(s.get(key) or 0.0)
                if dur is not None and not 0 <= t < dur:
                    missing.append(f"{side}.{key} {t:g} s inside {Path(s['src']).name} (0-{dur:.3f} s)")
            continue
        _, _, dur = probe(s["src"])
        t = float(s[key])
        if dur is None:
            checked.append(f"{side}: duration unknown, range not checked")
            continue
        bad = t > dur + 1e-6 if key == "t_out" else t >= dur - 1e-6
        if t < 0 or bad:
            missing.append(f"{side}.{key} {t:g} s inside {Path(s['src']).name} (0-{dur:.3f} s)")
            continue
        checked.append(f"{side}.{key} {t:g} s inside the source ({dur:.3f} s)")
        if method == "freeze-intro":
            continue
        start = t - back
        real = max(0.0, min(dur, start + F / fps) - max(0.0, start)) * fps
        if real < F / 2 - 1e-6:
            missing.append(f"{side}: at least half of the {F} frames from the source (only {real:.0f} real; the rest "
                           "would be held padding)")
    if missing:
        raise Refused(method, missing, checked)
    return checked


# ---------------------------------------------------------------- frame layout (shared by render and cues)
def layout(join, method, fps):
    """-> {frames, cut, ...method timing}. Only the join and fps decide it, so cue plans need no media."""
    p = join.get("params") or {}
    pace = _speed_tone(join)
    want = p.get("frames")

    def pick(default, lo, hi):
        n = int(want) if want else _f(default, fps)
        return max(_f(lo, fps), min(_f(hi, fps), n))

    if method == "whip":
        F = pick(12, 8, 14)
        return {"frames": F, "cut": F // 2}
    if method == "zoom-through":
        F = pick(14, 10, 16)
        ov = max(2, min(4, _f(3, fps)))
        return {"frames": F, "cut": F // 2, "overlap": ov, "overlap_start": F // 2 - ov // 2}
    if method == "directional-wipe":
        F = pick(14, 10, 20)
        return {"frames": F, "cut": F // 2}
    if method == "dissolve":
        F = pick({"slow": 30, "medium": 20, "fast": 12}[pace], 12, 30)
        return {"frames": F, "cut": F // 2, "motivation": f"{pace} join: {F} frames"}
    if method == "dip":
        fade = {"slow": 8, "medium": 6, "fast": 5}[pace]
        hold = {"slow": 6, "medium": 4, "fast": 3}[pace]
        if want:
            total = max(_f(10, fps), min(_f(30, fps), int(want)))
            hold = max(2, total // 4)
            fade = (total - hold) // 2
        else:
            fade, hold = _f(fade, fps), _f(hold, fps)
        F = 2 * fade + hold
        return {"frames": F, "cut": fade + hold // 2, "fade_out": fade, "hold": hold, "fade_in": fade,
                "color": "white" if str(p.get("color") or "").lower() == "white" else "black"}
    if method == "photo-video":
        hold, D = _f(int(p.get("hold") or 24), fps), _f(10, fps)
        if join["out"].get("kind") == "photo":
            return {"frames": hold + D, "cut": hold + D // 2, "photo": "out", "hold": hold, "dissolve": D}
        return {"frames": hold + D, "cut": D // 2, "photo": "in", "hold": hold, "dissolve": D}
    if method == "freeze-intro":
        F = pick(45, 24, 90)
        return {"frames": F, "cut": 0, "push": 0.05}
    raise RenderError(f"no layout for {method}")


# ---------------------------------------------------------------- ffmpeg
def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode:
        raise RenderError(f"ffmpeg failed ({r.returncode}): {r.stderr.strip()[-800:]}")
    return r


def probe(src):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height:format=duration", "-of", "json", str(src)], capture_output=True, text=True)
    if r.returncode:
        raise RenderError(f"cannot read {src}: {r.stderr.strip()[:200]}")
    d = json.loads(r.stdout or "{}")
    st = (d.get("streams") or [{}])[0]
    dur = (d.get("format") or {}).get("duration")
    return int(st.get("width") or 0), int(st.get("height") or 0), float(dur) if dur not in (None, "N/A") else None


def segment_input(src, start, frames, fps, pads):
    """ffmpeg input args + the frames to pad at the start (handle before 0) and the side notes."""
    if _is_image(src):
        return ["-loop", "1", "-framerate", f"{fps:g}", "-t", f"{(frames + 2) / fps:.4f}", "-i", str(src)], 0
    pre = 0
    if start < 0:
        pre = int(math.ceil(-start * fps - 1e-6))
        pads.append(f"{Path(src).name}: {pre} frame(s) before the source start held from its first frame")
        start = 0.0
    _, _, dur = probe(src)
    if dur is not None and start + frames / fps > dur + 1e-3:
        pads.append(f"{Path(src).name}: handle past the source end held from its last frame")
    return ["-ss", f"{start:.4f}", "-t", f"{(frames + 2) / fps:.4f}", "-i", str(src)], pre


def norm(label_in, label_out, W, H, F, fps, pre=0):
    return (f"[{label_in}]fps={fps:g},scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H},"
            f"setsar=1,format=gbrp,tpad=start_mode=clone:start={pre}:stop_mode=clone:stop={F},trim=end_frame={F},"
            f"setpts=PTS-STARTPTS[{label_out}]")


def _sub_xy(side, default=(0.5, 0.5)):
    s = side.get("subject") or {}
    return float(s.get("x", default[0])), float(s.get("y", default[1]))


def zoompan(label_in, label_out, zs, center, W, H, fps, d=1, iw=None, ih=None):
    """zoompan with absolute per-frame zoom table and the zoom centred on `center` (fractions), clamped in frame."""
    iw, ih = iw or W, ih or H
    xs, ys = [], []
    for z in zs:
        vw, vh = iw / z, ih / z
        xs.append(min(max(center[0] * iw - vw / 2, 0), iw - vw))
        ys.append(min(max(center[1] * ih - vh / 2, 0), ih - vh))
    return (f"[{label_in}]zoompan=z='{table('on', zs)}':x='{table('on', xs, '{:.2f}')}':y='{table('on', ys, '{:.2f}')}'"
            f":d={d}:s={W}x{H}:fps={fps:g},format=gbrp[{label_out}]")


def g_whip(L, join, W, H, fps):
    F, c = L["frames"], L["cut"]
    d = ts._dir(join["out"])
    horiz = d in ("left", "right")
    sign = 1 if d in ("right", "down") else -1       # camera pans right -> content moves left -> crop window moves right
    size = W if horiz else H
    b = [max(0.0, 1 - abs(n - (c - 0.5)) / (c + 0.5)) ** 1.5 for n in range(F)]
    Smax, Tmax, N1, N2 = 0.22 * size, 0.07 * size, 9, 3
    S = [Smax * v for v in b]
    T = [sign * Tmax * v * (1 if n < c else -1) for n, v in enumerate(b)]
    E = int(math.ceil(Smax / (N1 - 1) / 2)) + 2
    M = int(math.ceil(Tmax + Smax / 2 + E)) + 4
    padw, padh = (W + 2 * M, H) if horiz else (W, H + 2 * M)
    px, py = (M, 0) if horiz else (0, M)
    g = [f"[a]trim=end_frame={c},setpts=PTS-STARTPTS[a0]", f"[b]trim=start_frame={c},setpts=PTS-STARTPTS[b0]",
         "[a0][b0]concat=n=2:v=1:a=0[s]",
         f"[s]pad={padw}:{padh}:{px}:{py},fillborders=left={px}:right={px}:top={py}:bottom={py}:mode=mirror,"
         f"split={N1}" + "".join(f"[p{k}]" for k in range(N1))]
    w1, h1 = (W + 2 * E, H) if horiz else (W, H + 2 * E)
    for k in range(N1):
        off = [T[n] + (k / (N1 - 1) - 0.5) * S[n] for n in range(F)]
        pos = table("n", [M - E + o for o in off], "{:.1f}")
        x, y = (pos, "0") if horiz else ("0", pos)
        g.append(f"[p{k}]crop={w1}:{h1}:'{x}':'{y}'[c{k}]")
    g.append("".join(f"[c{k}]" for k in range(N1)) + f"mix=inputs={N1},split={N2}" + "".join(f"[q{j}]" for j in range(N2)))
    for j in range(N2):
        pos = table("n", [E + (j - (N2 - 1) / 2) * S[n] / (N1 - 1) / N2 for n in range(F)], "{:.1f}")
        x, y = (pos, "0") if horiz else ("0", pos)
        g.append(f"[q{j}]crop={W}:{H}:'{x}':'{y}'[r{j}]")
    g.append("".join(f"[r{j}]" for j in range(N2)) + f"mix=inputs={N2}[m]")
    g.append(zoompan("m", "v", [1 + 0.1 * v for v in b], (0.5, 0.5), W, H, fps))
    L.update(blur_profile=[round(v, 3) for v in b], peak_frames=[c - 1, c], direction=d, max_spread_px=round(Smax),
             scale_peak=1.1)
    return g


def _zoom_copies(lab, out, zs, center, W, H, fps, blur, K=4):
    if not blur:
        return [zoompan(lab, out, zs, center, W, H, fps)]
    g = [f"[{lab}]split={K}" + "".join(f"[{lab}{j}]" for j in range(K))]
    for j in range(K):
        zj = []
        for n, z in enumerate(zs):
            dz = abs(z - zs[n - 1]) / z if n else abs(zs[1] - z) / z if len(zs) > 1 else 0
            zj.append(z * (1 + j * 0.3 * dz))
        g.append(zoompan(f"{lab}{j}", f"{lab}z{j}", zj, center, W, H, fps))
    g.append("".join(f"[{lab}z{j}]" for j in range(K)) + f"mix=inputs={K}[{out}]")
    return g


def g_zoom(L, join, W, H, fps):
    F, c, ov, o0 = L["frames"], L["cut"], L["overlap"], L["overlap_start"]
    blur = (join.get("params") or {}).get("radial_blur", True)
    a_end = o0 + ov
    za = [1 + 1.6 * ease_in(min(1.0, n / max(1, a_end - 1))) for n in range(F)]
    zb = [1.5 - 0.5 * ease_out(min(1.0, max(0.0, (n - o0) / max(1, F - 1 - o0)))) for n in range(F)]
    g = _zoom_copies("a", "az", za, _sub_xy(join["out"]), W, H, fps, blur)
    g += _zoom_copies("b", "bz", zb, _sub_xy(join["in"]), W, H, fps, blur)
    g += [f"[bz]trim=start_frame={o0},setpts=PTS-STARTPTS[bt]",
          f"[az][bt]xfade=transition=fade:duration={ov / fps:.4f}:offset={o0 / fps:.4f}[v]"]
    L.update(zoom_out=[round(z, 3) for z in za], zoom_in=[round(z, 3) for z in zb], radial_blur=bool(blur))
    return g


def g_wipe(L, join, W, H, fps, tmp):
    F = L["frames"]
    d, why = wipe_direction(join)
    horiz = d[0] == "x"
    soft = int(round((W if horiz else H) * 0.08))
    size = W if horiz else H
    mw, mh = (2 * size + soft, H) if horiz else (W, 2 * size + soft)
    # white (B) on the side the wipe comes from, a soft ramp, then black (A)
    coord = "X" if horiz else "Y"
    expr = f"255*clip(({size}+{soft}-{coord})/{soft},0,1)"
    matte = Path(tmp) / "matte.png"
    run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=black:s={mw}x{mh}:d=0.04",
         "-vf", f"format=gray,geq=lum='{expr}'", "-frames:v", "1", str(matte)])
    flip = d[1] == "-"
    pos = []
    for n in range(F):
        p = ease_io(n / (F - 1))
        pos.append((1 - p) * (size + soft))
    pos_e = table("n", pos, "{:.1f}")
    x, y = (pos_e, "0") if horiz else ("0", pos_e)
    flipf = ("hflip," if horiz else "vflip,") if flip else ""
    L.update(direction={"x+": "left-to-right", "x-": "right-to-left", "y+": "top-to-bottom", "y-": "bottom-to-top"}[d],
             direction_from=why, soft_edge_px=soft)
    return [f"[2]format=gray,fps={fps:g},trim=end_frame={F},setpts=PTS-STARTPTS,crop={W}:{H}:'{x}':'{y}',{flipf}"
            f"format=gbrp[mk]",
            "[a][b][mk]maskedmerge[v]"], ["-loop", "1", "-framerate", f"{fps:g}", "-t", f"{(F + 2) / fps:.4f}",
                                           "-i", str(matte)]


def g_dissolve(L, join, W, H, fps):
    F = L["frames"]
    return [f"[a][b]xfade=transition=fade:duration={(F - 1) / fps:.4f}:offset=0,trim=end_frame={F}[v]"]


def g_dip(L, join, W, H, fps):
    fo, hold, fi, col = L["fade_out"], L["hold"], L["fade_in"], L["color"]
    F = L["frames"]
    return [f"[a]trim=end_frame={fo},setpts=PTS-STARTPTS,fade=t=out:s=0:n={fo}:color={col}[a0]",
            f"color={col}:s={W}x{H}:r={fps:g},format=gbrp,trim=end_frame={hold},setpts=PTS-STARTPTS[k]",
            f"[b]trim=start_frame={fo + hold},setpts=PTS-STARTPTS,fade=t=in:s=0:n={fi}:color={col}[b0]",
            f"[a0][k][b0]concat=n=3:v=1:a=0,trim=end_frame={F}[v]"]


def photo_plan(src, sub_photo, target, W, H, k=1.25):
    """Cover-scale the photo to (W*k, H*k), then the zoompan window that puts the photo's subject at `target`."""
    pw, ph, _ = probe(src)
    if not pw or not ph:
        raise RenderError(f"cannot read the photograph {src}")
    cw, ch = int(round(W * k)), int(round(H * k))
    s = max(cw / pw, ch / ph)
    sw, sh = pw * s, ph * s
    ox, oy = (sw - cw) / 2, (sh - ch) / 2
    px, py = sub_photo[0] * sw - ox, sub_photo[1] * sh - oy
    return cw, ch, px / cw, py / ch


def g_photo(L, join, W, H, fps):
    F, hold, D = L["frames"], L["hold"], L["dissolve"]
    photo, video = ("a", "b") if L["photo"] == "out" else ("b", "a")
    pside, vside = (join["out"], join["in"]) if L["photo"] == "out" else (join["in"], join["out"])
    k = 1.25       # 25 % margin to register the subject; the canvas is drawn at 2x because zoompan positions are whole
    cw, ch, fx, fy = photo_plan(pside["src"], _sub_xy(pside), _sub_xy(vside), 2 * W, 2 * H, k)   # pixels (less stair-step)
    tx, ty = _sub_xy(vside)
    zs = [k * (1 + 0.03 * n / max(1, F - 1)) for n in range(F)]
    # window centre so that the photo subject (fx, fy of the cover image) lands at the video subject (tx, ty)
    xs, ys, err = [], [], 0.0
    for z in zs:
        vw, vh = cw / z, ch / z
        x = min(max(fx * cw - tx * vw, 0), cw - vw)
        y = min(max(fy * ch - ty * vh, 0), ch - vh)
        xs.append(x)
        ys.append(y)
        err = max(err, math.hypot((fx * cw - x) / vw - tx, (fy * ch - y) / vh - ty))
    lab_in = "0" if photo == "a" else "1"
    g = [f"[{lab_in}]scale={cw}:{ch}:force_original_aspect_ratio=increase:flags=lanczos,crop={cw}:{ch},setsar=1,"
         f"trim=end_frame=1,zoompan=z='{table('on', zs)}':x='{table('on', xs, '{:.2f}')}':y='{table('on', ys, '{:.2f}')}'"
         f":d={F}:s={W}x{H}:fps={fps:g},format=gbrp,setpts=PTS-STARTPTS[ph]"]
    L.update(registration_error=round(err, 3), registration="photo subject on the footage subject"
             if pside.get("subject") and vside.get("subject") else "centred (no subject positions)")
    if L["photo"] == "out":
        g += [f"[{video}]trim=start_frame={hold},setpts=PTS-STARTPTS[vt]",
              f"[ph][vt]xfade=transition=fade:duration={D / fps:.4f}:offset={hold / fps:.4f},trim=end_frame={F}[v]"]
    else:
        g += [f"[{video}][ph]xfade=transition=fade:duration={D / fps:.4f}:offset=0,trim=end_frame={F}[v]"]
    return g


def g_freeze(L, join, W, H, fps):
    F, push = L["frames"], L["push"]
    zs = [1 + push * ease_out(n / max(1, F - 1)) for n in range(F)]
    # a slow push: zoompan positions are whole input pixels, so work from a 2x frame to halve the stair-step
    return [f"[b]trim=end_frame=1,setpts=PTS-STARTPTS,scale={2 * W}:{2 * H}:flags=lanczos[f1]",
            zoompan("f1", "v", zs, _sub_xy(join["in"]), W, H, fps, d=F, iw=2 * W, ih=2 * H)]


# ---------------------------------------------------------------- render
def resolve(join, transition=None):
    ts._validate(join)
    if transition or join.get("transition"):
        return transition or join["transition"], "stated"
    return ts.choose(join)["choice"], "transition_select.choose"


def render(join, out_dir, fps=30.0, size=None, transition=None, do_measure=True):
    join = json.loads(json.dumps(join))
    out_dir = Path(out_dir)
    method, chosen_by = resolve(join, transition)
    mlog = []
    if do_measure and method in ts.T and method in METHODS:
        measure(join, mlog)
    checked = conditions(join, method)
    L = layout(join, method, fps)
    checked += source_conditions(join, method, L, fps)
    F, c = L["frames"], L["cut"]
    if size:
        W, H = (int(v) for v in str(size).lower().split("x"))
    else:
        src = join["in"]["src"] if method == "freeze-intro" else join["out"]["src"]
        if method == "photo-video":
            src = join["in"]["src"] if L["photo"] == "out" else join["out"]["src"]
        W, H, _ = probe(src)
        W, H = (W, H) if W and H else (1920, 1080)
    W, H = W - W % 2, H - H % 2
    out_dir.mkdir(parents=True, exist_ok=True)
    pads, inputs, pre = [], [], {}
    o, i = join["out"], join["in"]
    a_start = (float(o.get("t_out") or 0.0)) - c / fps
    b_start = (float(i.get("t_in") or 0.0)) - (0 if method == "freeze-intro" else c / fps)
    if method == "freeze-intro":
        sources = [(i["src"], b_start), (i["src"], b_start)]
    else:
        sources = [(o["src"], a_start), (i["src"], b_start)]
    for k, (src, start) in enumerate(sources):
        side = ("out", "in")[k]
        if method == "photo-video" and L["photo"] == side:
            ps = join[side]
            t = ps.get("t_out" if side == "out" else "t_in")
            # the photograph is the frame AT its own time: a separate input seeked there (the graph keeps frame 0)
            args = (["-i", str(src)] if _is_image(src) or t is None else
                    ["-ss", f"{float(t):.4f}", "-t", f"{3 / fps:.4f}", "-i", str(src)])
            pre[k] = 0
        else:
            args, pre[k] = segment_input(src, start, F, fps, pads)
        inputs += args
    g = [norm("0", "a", W, H, F, fps, pre[0]), norm("1", "b", W, H, F, fps, pre[1])]
    tmp = tempfile.mkdtemp(prefix="s87-trans-")
    try:
        if method == "whip":
            g += g_whip(L, join, W, H, fps)
        elif method == "zoom-through":
            g += g_zoom(L, join, W, H, fps)
        elif method == "directional-wipe":
            gw, extra = g_wipe(L, join, W, H, fps, tmp)
            g += gw
            inputs += extra
        elif method == "dissolve":
            g += g_dissolve(L, join, W, H, fps)
        elif method == "dip":
            g += g_dip(L, join, W, H, fps)
        elif method == "photo-video":
            g = [norm("1" if L["photo"] == "out" else "0", "b" if L["photo"] == "out" else "a", W, H, F, fps,
                      pre[1 if L["photo"] == "out" else 0])]
            g += g_photo(L, join, W, H, fps)
        elif method == "freeze-intro":
            g = [norm("1", "b", W, H, F, fps, pre[1])] + g_freeze(L, join, W, H, fps)
        mov, jpg = out_dir / "transition.mov", out_dir / "transition.jpg"
        g.append(f"[v]trim=end_frame={F},setpts=PTS-STARTPTS,format=yuv422p10le[out]")
        script = Path(tmp) / "graph.txt"
        script.write_text(";\n".join(g))
        run(["ffmpeg", "-nostdin", "-v", "error", "-y", *inputs, "-filter_complex_script", str(script),
             "-map", "[out]", "-an", "-r", f"{fps:g}", "-frames:v", str(F), "-c:v", "prores_ks", "-profile:v", "3",
             "-vendor", "apl0", "-pix_fmt", "yuv422p10le", str(mov)])
        run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(mov), "-vf", f"select=eq(n\\,{c})",
             "-frames:v", "1", "-q:v", "3", str(jpg)])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    frames = count_frames(mov)
    cut_t = join.get("t")
    rec = {
        "version": 1, "id": join.get("id"), "method": method, "chosen_by": chosen_by,
        "frames": frames, "fps": fps, "size": [W, H], "duration_s": round(frames / fps, 4),
        "cut_frame": c, "cut_offset_s": round(c / fps, 4),
        "clip": str(mov), "preview": str(jpg), "preview_frame": c, "codec": "ProRes 422 HQ (prores_ks profile 3), yuv422p10le",
        "conditions": {"checked": checked, "missing": [], "measured": mlog,
                       "evidence": {s: {k: join[s].get(k) for k in ("kind", "motion", "luma", "hue", "subject", "place")
                                        if join[s].get(k) is not None} for s in ("out", "in")}},
        "timing": {k: v for k, v in L.items() if k not in ("frames", "cut")},
        "placement": placement(join, method, L, fps),
        "handles": pads or ["none needed"],
        "native": ts.T[method]["native"], "independent": ROUTES[method],
        "audio": ts._audio_hint(join, method),
        "honesty": "independently rendered by ffmpeg; not a native Premiere or After Effects transition. Use the "
                   "native route for an editable version.",
    }
    if cut_t is None:
        rec["placement"]["note"] = "join has no t: timeline placement and cue anchors are clip-relative"
    (out_dir / "transition.json").write_text(json.dumps(rec, indent=2) + "\n")
    plan = cue_plan(join, method, fps, L)
    (out_dir / "transition.cues.json").write_text(json.dumps(plan, indent=2) + "\n")
    rec["cues"] = str(out_dir / "transition.cues.json")
    return rec


def placement(join, method, L, fps):
    F, c = L["frames"], L["cut"]
    o, i = join["out"], join["in"]
    t = join.get("t")
    p = {"clip_frames": F, "cut_frame": c}
    if t is not None:
        p["timeline_in_s"] = round(float(t) - c / fps, 4)
        p["timeline_out_s"] = round(float(t) + (F - c) / fps, 4)
    if method == "freeze-intro":
        p.update(out_ends_s=o.get("t_out"), in_resumes_s=i.get("t_in"), adds_s=round(F / fps, 4),
                 note_freeze="the freeze is inserted at the cut; the incoming shot resumes at in.t_in (lay the lower "
                             "third over the freeze separately)")
        return p
    if o.get("t_out") is not None:
        p["out_ends_s"] = round(float(o["t_out"]) - c / fps, 4)
    if i.get("t_in") is not None:
        p["in_resumes_s"] = round(float(i["t_in"]) + (F - c) / fps, 4)
    p["adds_s"] = 0.0
    return p


def count_frames(mov):
    r = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                        "stream=nb_read_frames", "-of", "csv=p=0", str(mov)], capture_output=True, text=True)
    try:
        return int(r.stdout.strip().split(",")[0])
    except ValueError:
        raise RenderError(f"cannot count frames in {mov}")


# ---------------------------------------------------------------- sound cues
def _natural(cat):
    import sound_plan as sp   # noqa: E402  (sound_plan imports the synth; only needed for cue timing)
    return sp.natural_len(cat)


def cue_plan(join, method, fps, L=None):
    """A sound_plan.py plan for one rendered join: the cut as an event, cues anchored to it, and notes."""
    L = L or layout(join, method, fps)
    jid = str(join.get("id") or "join")
    c = L["cut"]
    t = float(join["t"]) if join.get("t") is not None else c / fps
    ev = {"id": f"{jid}-cut", "type": "transition", "transition": method, "t": round(t, 4),
          "label": f"{method} cut ({jid})"}
    base = {"anchor": {"event": ev["label"], "ref": ev["id"]}, "spatial": {"pan": 0.0, "width": 1.0}}
    quiet = (join.get("tone") or "neutral") in ("calm", "nostalgic")
    cues, notes = [], []

    def cue(suffix, **kw):
        d = json.loads(json.dumps(base))
        d.update(id=f"{jid}-{suffix}", **kw)
        cues.append(d)

    if method in ("whip", "directional-wipe"):
        peak = _natural("air-soft") / 2                       # air-soft peaks mid-envelope
        lead_s = max(4 / 30, min(8 / 30, peak))               # 4-8 frames at 30 fps, held in seconds at any fps
        lead = round(lead_s * fps, 2)
        cue("whoosh" if method == "whip" else "air", purpose="transition", relation="lead",
            offset_ms=round(lead_s * 1000, 3), source={"kind": "synth", "category": "air-soft"},
            gain_db=(-12.0 if quiet else -6.0) if method == "whip" else -12.0,
            fades={"in_ms": 0, "out_ms": 20, "shape": "linear"},
            why=(f"designed whoosh rides the whip: starts {lead:g} frames before the cut, peaks on it, no hit after"
                 if method == "whip" else f"air carries the wipe across the frame: starts {lead:g} frames before the "
                 "cut, peaks as the edge crosses the middle"),
            sync={"lead_frames": lead, "lead_s": round(lead_s, 4), "peak": "cut frame"})
    elif method == "zoom-through":
        n = _natural("swell")
        lead_s = 0.86 * n                                      # swell envelope peaks near 86 % of its length
        lead = int(round(lead_s * fps))
        cue("swell", purpose="transition", relation="lead", offset_ms=round(lead / fps * 1000, 3),
            source={"kind": "synth", "category": "swell"}, duration=round(lead / fps + 0.15, 3),
            gain_db=-12.0 if quiet else -9.0, fades={"in_ms": 40, "out_ms": 120, "shape": "equal-power"},
            why="an air swell builds into the push and releases on the cut as we arrive somewhere new",
            sync={"lead_frames": lead, "peak": "cut frame"})
    elif method == "dip":
        lead = c - L["fade_out"]
        cue("silence", purpose="silence", relation="lead", offset_ms=round(lead / fps * 1000, 3),
            source={"kind": "silence"}, duration=round((L["hold"] + L["fade_in"] / 2) / fps, 3),
            why=f"a beat of silence over the {L['color']} so the next chapter starts clean",
            sync={"starts": "first held frame", "lead_frames": lead})
        notes.append(f"fade the outgoing sound with the picture over {L['fade_out']} frames; bring the next chapter's "
                     "sound up with its picture")
    elif method == "dissolve":
        notes.append("no designed cue: hold the outgoing sound 12-36 frames under the dissolve and let it fade "
                     "(l-cut), so time passes in the sound too")
    elif method == "photo-video":
        notes.append("no designed cue: bring the footage's own location sound in under the photograph as it dissolves "
                     "(j-cut); never invent a sound for the photograph")
    elif method == "freeze-intro":
        cue("freeze", purpose="reveal", relation="sync", offset_ms=0, source={"kind": "synth", "category": "shutter"},
            gain_db=-12.0, fades={"in_ms": 0, "out_ms": 20, "shape": "linear"},
            why="a soft shutter on the freeze frame marks the introduction", sync={"frame": "cut (first frozen frame)"})
        notes.append("the lower third's own sound comes from motion_kit --sfx; keep location sound under the freeze or "
                     "dip it, never cut it dead")
    return {"version": 1, "fps": fps, "source": "transition_render.py", "join": jid, "method": method,
            "timebase": "timeline" if join.get("t") is not None else "clip", "events": [ev], "cues": cues,
            "notes": notes}


def film_cues(joins, results, fps=30.0):
    """All joins of a film -> one sound plan with the rendered transitions' anchored cues (no media needed)."""
    events, cues, notes, added = [], [], [], 0.0
    for k, (j, r) in enumerate(zip(joins, results)):
        j = dict(j)
        j.setdefault("id", r.get("id") or f"j{k + 1}")
        if j.get("t") is not None and added:
            j["t"] = float(j["t"]) + added            # earlier freeze-intros inserted time before this join
        m = r["choice"]
        if m in METHODS:
            try:
                cue_conditions(j, m)
                L = layout(j, m, fps)
                p = cue_plan(j, m, fps, L)
            except Refused as e:
                notes.append(f"{j['id']}: {m}: would be refused by transition_render ({'; '.join(e.missing)}); no cues")
                continue
            except (KeyError, RenderError) as e:
                notes.append(f"{j['id']}: {m}: no cues ({e})")
                continue
            if m == "freeze-intro":
                added += L["frames"] / fps
            events += p["events"]
            cues += p["cues"]
            notes += [f"{j['id']}: {n}" for n in p["notes"]]
        elif m != "cut":
            notes.append(f"{j['id']}: {m}: {r.get('audio')}")
    return {"version": 1, "fps": fps, "source": "transition_select.py plan --cues",
            "note": "cues follow the picture decisions; run sound_plan.py check, then render",
            "events": events, "cues": cues, "notes": notes}


# ---------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("render")
    r.add_argument("join")
    r.add_argument("--out", required=True)
    r.add_argument("--fps", type=float, default=30.0)
    r.add_argument("--size")
    r.add_argument("--transition")
    r.add_argument("--no-measure", action="store_true")
    r.add_argument("--json", action="store_true")
    c = sub.add_parser("cues")
    c.add_argument("join")
    c.add_argument("--fps", type=float, default=30.0)
    c.add_argument("--transition")
    c.add_argument("--out")
    sub.add_parser("methods")
    ns = ap.parse_args(argv)
    try:
        if ns.cmd == "methods":
            for m in METHODS:
                print(f"{m:17} {ROUTES[m]}")
            return 0
        join = json.loads(Path(ns.join).read_text(encoding="utf-8"))
        if ns.cmd == "cues":
            m, _ = resolve(join, ns.transition)
            cue_conditions(join, m)
            text = json.dumps(cue_plan(join, m, ns.fps), indent=2) + "\n"
            Path(ns.out).write_text(text) if ns.out else sys.stdout.write(text)
            return 0
        rec = render(join, ns.out, ns.fps, ns.size, ns.transition, not ns.no_measure)
        if ns.json:
            print(json.dumps(rec, indent=2))
        else:
            print(f"{rec['method']}: {rec['frames']} frames at {rec['fps']:g} fps, cut on frame {rec['cut_frame']} "
                  f"-> {rec['clip']}")
            print(f"  native route: {rec['native']}")
        return 0
    except Refused as e:
        print(f"transition_render: refused {e.method}: the conditions do not hold", file=sys.stderr)
        for m in e.missing:
            print(f"  missing: {m}", file=sys.stderr)
        if getattr(ns, "json", False):
            print(json.dumps({"refused": e.method, "missing": e.missing, "checked": e.checked}, indent=2))
        return 2
    except (ts.JoinError, RenderError, OSError, json.JSONDecodeError, ValueError) as e:
        print(f"transition_render: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
