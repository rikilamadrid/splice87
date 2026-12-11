#!/usr/bin/env python3
"""Signature looks for the style library: the print, screen and table treatments a style names but the kit cannot draw.

Standard library + ffmpeg (no GPU, no web backend). Each look is an independent render pass over a still or a clip:
the kit (or any footage) renders first, then the look turns it into the style's signature surface. The parameters
come from the style (references/creative-lab/styles/<id>.json "look") and its palette set, and can be overridden.

  style_looks.py list                                        the looks and what each renders
  style_looks.py apply --look riso IN OUT [--style risograph] [--palette-set 0] [--set dot_px=8 --set misreg_px=3]
                       [--at 0.6] [--seconds 3]
  style_looks.py for-style ID [--json]                       the look a style uses, with its resolved parameters

IN is an image (png, jpg) or a clip; OUT is .png for a still, .mp4 or .mov for a clip. --at is the progress shown on a
still for the animated looks (light-table loupe travel, popup rise); --seconds limits a clip.

LOOKS
  riso         two spot-ink plates (ink and subject roles) separated from luminance, each an amplitude-modulated
               halftone at its own screen angle, the second plate misregistered by a few pixels (and, on clips, jittering
               a pixel at 12 fps), overprinted multiplicatively on the paper colour, with paper grain.
  pixel        an indexed framebuffer: area downsample to a coarse grid, the style's palette only (ordered Bayer dither),
               nearest-neighbour upsample so every cell is one flat colour; clips step at 12 fps (posterised time).
  crt          a phosphor screen: afterglow on clips (slow decay of bright pixels), bloom, an RGB aperture mask,
               scanlines, barrel curvature with dark corners and a vignette.
  glyph        a monospace glyph grid: each cell's brightness picks a character from a density ramp (a built-in 5x7
               bitmap face, so no font is needed), phosphor ink on a dark ground. ascii-crt is glyph then crt.
  light-table  a transparency on a light box: the picture lifted and backlit on a cool white table with a bright centre,
               and a loupe (a magnified circle with a rim and lens falloff) travelling across it.
  popup        a pop-up book page: the picture as a white-bordered card hinged on the fold, rising from flat to upright
               with a small overshoot (perspective foreshortening and a cast shadow), over a paper page with a soft
               depth-of-field blur behind.

These are independent renders, measured by tests on generated media (halftone dots, palette membership, flat cells,
scanline period, magnification, foreshortening). They are not native Photoshop or After Effects recipes, and a style
stays `experimental` until the director has accepted its rendered look.
"""
import argparse
import json
import math
import struct
import os
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STYLES = ROOT / "references" / "creative-lab" / "styles"
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp")

LOOKS = {
    "riso": {"about": "two misregistered halftone spot-ink plates overprinted on warm paper",
             "params": {"dot_px": 7.0, "angle_a": 15.0, "angle_b": 75.0, "misreg_px": 3.0, "jitter_px": 1.0,
                        "grain": 7, "density": 1.0},
             "ranges": {"dot_px": (3, 24), "angle_a": (0, 90), "angle_b": (0, 90), "misreg_px": (0, 8),
                        "jitter_px": (0, 3), "grain": (0, 30), "density": (0.3, 1.6)}},
    "pixel": {"about": "indexed framebuffer: coarse cells, the style palette only, Bayer dither, stepped time",
              "params": {"cell_px": 6, "bayer": 2, "step_fps": 12},
              "ranges": {"cell_px": (2, 24), "bayer": (0, 5), "step_fps": (4, 30)}},
    "crt": {"about": "phosphor screen: afterglow, bloom, aperture mask, scanlines, curvature, vignette",
            "params": {"scan": 0.35, "mask": 0.18, "curve": 0.08, "bloom": 0.35, "afterglow": 0.82},
            "ranges": {"scan": (0, 0.8), "mask": (0, 0.5), "curve": (0, 0.25), "bloom": (0, 1), "afterglow": (0, 0.97)}},
    "glyph": {"about": "monospace glyph grid from a density ramp, phosphor ink on a dark ground",
              "params": {"cell_px": 12, "ink": "#7CFF9B", "ground": "#05140A"},
              "ranges": {"cell_px": (6, 40)}},
    "ascii-crt": {"about": "glyph grid, then the crt screen over it",
                  "params": {"cell_px": 12, "ink": "#7CFF9B", "ground": "#05140A", "scan": 0.3, "mask": 0.12,
                             "curve": 0.08, "bloom": 0.45, "afterglow": 0.82},
                  "ranges": {"cell_px": (6, 40), "scan": (0, 0.8), "mask": (0, 0.5), "curve": (0, 0.25),
                             "bloom": (0, 1), "afterglow": (0, 0.97)}},
    "light-table": {"about": "backlit transparency on a light box with a travelling loupe",
                    "params": {"table": "#EEF3F8", "photo_scale": 0.78, "loupe_r": 0.2, "mag": 2.2,
                               "from": [0.32, 0.4], "to": [0.66, 0.6], "at": 0.5},
                    "ranges": {"photo_scale": (0.4, 0.95), "loupe_r": (0.08, 0.35), "mag": (1.3, 4.0), "at": (0, 1)}},
    "popup": {"about": "a card hinged on a pop-up page's fold, rising with perspective, shadow and depth of field",
              "params": {"page": "#EDE3CF", "card_h": 0.62, "fold_y": 0.8, "rise_s": 1.2, "at": 0.55, "blur": 6.0},
              "ranges": {"card_h": (0.3, 0.75), "fold_y": (0.6, 0.92), "rise_s": (0.3, 4.0), "at": (0, 1), "blur": (0, 30)}},
}

# 5x7 bitmap glyphs for the density ramp, darkest to brightest
RAMP = " .-:+=%*#@"         # ordered by lit pixels in the face below (4, 5, 8, 9, 10, 15, 17, 18, 21)
FONT = {
    " ": ["00000"] * 7,
    ".": ["00000", "00000", "00000", "00000", "00000", "01100", "01100"],
    ":": ["00000", "01100", "01100", "00000", "01100", "01100", "00000"],
    "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
    "=": ["00000", "00000", "11111", "00000", "11111", "00000", "00000"],
    "+": ["00000", "00100", "00100", "11111", "00100", "00100", "00000"],
    "*": ["00000", "10101", "01110", "11111", "01110", "10101", "00000"],
    "#": ["01010", "11111", "01010", "01010", "11111", "01010", "00000"],
    "%": ["11001", "11010", "00010", "00100", "01000", "01011", "10011"],
    "@": ["01110", "10001", "10111", "10101", "10111", "10000", "01111"],
}


class LookError(ValueError):
    pass


# ---------------------------------------------------------------- helpers
def _rgb(h):
    h = str(h).lstrip("#")
    if len(h) != 6:
        raise LookError(f"colour {h!r} must be #rrggbb")
    return [int(h[i:i + 2], 16) for i in (0, 2, 4)]


def _mix(a, b, t):
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(_rgb(a), _rgb(b)))


# Every ffmpeg call is bounded twice: its output has an explicit frame count (or one frame for a still), and the
# process has a wall-clock timeout after which it is killed and the look fails with a clear error. A still image or a
# generated colour source is an endless input to ffmpeg; without both bounds an overlay on one can run forever.
FF_TIMEOUT_S = float(os.environ.get("SPLICE87_FFMPEG_TIMEOUT_S", "0") or 0)


def ff_timeout(frames=1):
    """Seconds an ffmpeg call may take: 60 s plus 2 s a frame (SPLICE87_FFMPEG_TIMEOUT_S overrides)."""
    return FF_TIMEOUT_S if FF_TIMEOUT_S > 0 else 60.0 + 2.0 * max(1, int(frames))


def run_ff(args, frames=1, **kw):
    """subprocess.run for ffmpeg/ffprobe with the timeout; a timeout kills the process and raises LookError."""
    t = ff_timeout(frames)
    try:
        return subprocess.run([str(a) for a in args], capture_output=True, timeout=t, **kw)
    except subprocess.TimeoutExpired:
        raise LookError(f"{Path(str(args[0])).name} did not finish within {t:.0f} s and was stopped "
                        f"(an unbounded input?): {' '.join(str(a) for a in args)[:300]}") from None


def _ff(*args, frames=1):
    r = run_ff(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], frames)
    if r.returncode:
        raise LookError("ffmpeg failed: " + r.stderr.decode(errors="replace").strip()[-900:])
    return r


def probe(path):
    r = run_ff(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                "stream=width,height,r_frame_rate:format=duration", "-of", "json", str(path)], 1, text=True)
    if r.returncode:
        raise LookError(f"cannot read {path}: {r.stderr.strip()[-300:]}")
    j = json.loads(r.stdout)
    s = j["streams"][0]
    num, den = (s.get("r_frame_rate") or "30/1").split("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 30.0
    dur = float((j.get("format") or {}).get("duration") or 0)
    return int(s["width"]), int(s["height"]), fps, dur


def is_still(path):
    return Path(path).suffix.lower() in IMAGE_EXT


def write_png(path, w, h, rgb_rows):
    raw = b"".join(b"\x00" + bytes(r) for r in rgb_rows)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                           + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _encode_args(out, n_frames=None):
    """Output arguments; a clip always carries its frame count, so no endless input can make it run on."""
    ext = Path(out).suffix.lower()
    if ext in IMAGE_EXT:
        return ["-frames:v", "1", str(out)]
    if not n_frames:
        raise LookError("a clip output needs its frame count")
    lim = ["-frames:v", str(int(n_frames))]
    if ext == ".mov":
        return lim + ["-c:v", "prores_ks", "-profile:v", "3", "-pix_fmt", "yuv422p10le", "-an", str(out)]
    if ext == ".mp4":
        return lim + ["-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", "-an", str(out)]
    raise LookError(f"output must be .png, .jpg, .mp4 or .mov (not {ext or 'no extension'})")


def check_params(look, params):
    if look not in LOOKS:
        raise LookError(f"unknown look {look!r}; one of {', '.join(LOOKS)}")
    p = dict(LOOKS[look]["params"])
    for k, v in (params or {}).items():
        if k not in p:
            raise LookError(f"look {look} has no parameter {k!r}; it takes {', '.join(p)}")
        lo_hi = LOOKS[look]["ranges"].get(k)
        if lo_hi and not isinstance(v, (list, str)):
            v = float(v)
            if not lo_hi[0] <= v <= lo_hi[1]:
                raise LookError(f"{look} {k} must be {lo_hi[0]:g} to {lo_hi[1]:g}, not {v:g}")
        if isinstance(p[k], str):
            _rgb(v)
        p[k] = v
    return p


# ---------------------------------------------------------------- the passes (ffmpeg filter graphs)
def riso_graph(p, pal, W, H, still):
    """Plate A (ink role) carries the shadows, plate B (subject role) the mid-tones and is misregistered; each is an AM
    halftone (cos x cos screen) at its own angle; inks multiply over the paper (ground role)."""
    P, A, B = _rgb(pal["ground"]), _rgb(pal["ink"]), _rgb(pal["subject"])
    d, dens = float(p["dot_px"]) * min(W, H) / 1080 * 1.6, float(p["density"])
    k = 2 * math.pi / max(2.0, d)
    mx = my = float(p["misreg_px"]) * min(W, H) / 1080 * 1.6
    j = 0.0 if still else float(p["jitter_px"])
    jx = f"({mx:.3f}+{j:.3f}*(mod(floor(T*12)*5,3)-1))"
    jy = f"({my * 0.6:.3f}+{j:.3f}*(mod(floor(T*12)*7,3)-1))"

    def lum(x, y):
        return f"(0.299*r({x},{y})+0.587*g({x},{y})+0.114*b({x},{y}))/255"

    def screen(ang, x, y):
        c, s = math.cos(math.radians(ang)), math.sin(math.radians(ang))
        return f"((cos((({x})*{c:.5f}+({y})*{s:.5f})*{k:.5f})*cos((({y})*{c:.5f}-({x})*{s:.5f})*{k:.5f})+1)/2)"

    dA = f"clip({dens}*(0.74-{lum('X', 'Y')})/0.62,0,1)"
    bx, by = f"X-{jx}", f"Y-{jy}"
    dB = f"clip({dens}*(0.93-{lum(bx, by)})/0.7,0,1)"
    covA = f"clip((1.1*{dA}-1+{screen(p['angle_a'], 'X', 'Y')})*4,0,1)"
    covB = f"clip((1.1*{dB}-1+{screen(p['angle_b'], bx, by)})*4,0,1)"
    chans = []
    for i, name in enumerate("rgb"):
        chans.append(f"{name}='st(0,{covA});st(1,{covB});{P[i]}*(1-ld(0)*(1-{A[i]}/255))*(1-ld(1)*(1-{B[i]}/255))'")
    g = "format=gbrp,geq=" + ":".join(chans)
    if float(p["grain"]) > 0:
        g += f",noise=alls={int(p['grain'])}:allf={'u' if still else 't+u'}"
    return g


def crt_graph(p, W, H, still):
    sc, mk, curve, bloom = float(p["scan"]), float(p["mask"]), float(p["curve"]), float(p["bloom"])
    per = max(2, round(H / 240))
    parts = []
    if not still and float(p["afterglow"]) > 0:
        parts.append(f"lagfun=decay={float(p['afterglow']):.3f}")
    body = ",".join(parts)
    bl = max(1.0, H / 110)
    chain = (f"{body + ',' if body else ''}format=gbrp,split[c0][c1];[c1]gblur=sigma={bl:.2f}[c2];"
             f"[c0][c2]blend=all_mode=screen:all_opacity={bloom:.3f}:shortest=1,format=gbrp,")
    rows = f"(1-{sc:.3f}*eq(mod(Y,{per}),{per - 1}))"
    chain += ("geq=" + ":".join(f"{c}='{c}(X,Y)*{rows}*(1-{mk:.3f}*(1-eq(mod(X,3),{i})))'" for i, c in enumerate("rgb")))
    if curve > 0:
        chain += f",lenscorrection=k1={curve:.3f}:k2={curve / 2:.3f}:i=bilinear"
    chain += ",vignette=angle=PI/5"
    return chain


def pixel_palette_png(folder, pal):
    """A 16x16 palette image (paletteuse needs 256 entries): the style's roles and three ground-to-ink steps."""
    roles = [pal[r] for r in ("ground", "ink", "subject", "accent", "muted", "counter") if pal.get(r)]
    roles += [_mix(pal["ground"], pal["ink"], t) for t in (0.25, 0.5, 0.75)]
    cols = []
    for c in roles:
        if c.lower() not in cols:
            cols.append(c.lower())
    px = [_rgb(cols[i % len(cols)]) for i in range(256)]
    rows = [sum(px[y * 16:(y + 1) * 16], []) for y in range(16)]
    path = Path(folder) / "palette.png"
    write_png(path, 16, 16, rows)
    return path, cols


def light_table_graph(p, W, H, dur, still, fps):
    s = float(p["photo_scale"])
    pw, ph = int(W * s) // 2 * 2, int(H * s) // 2 * 2
    ox, oy = (W - pw) // 2, (H - ph) // 2
    R = int(min(W, H) * float(p["loupe_r"]))
    m = float(p["mag"])
    cw = max(2, int(2 * R / m)) // 2 * 2
    fx, fy = p["from"]
    tx, ty = p["to"]
    if still:
        u = f"{float(p['at']):.4f}"
    else:
        u = f"(0.5-0.5*cos(PI*min(1,t/{max(0.5, dur):.3f})))"
    cx = f"({fx}+({tx}-{fx})*{u})*{W}"
    cy = f"({fy}+({ty}-{fy})*{u})*{H}"
    tb = _rgb(p["table"])
    rim = max(2, R // 14)
    g = (f"[0:v]scale={pw}:{ph},format=gbrp,eq=gamma=1.18:contrast=0.94:saturation=1.06,"
         f"geq=" + ":".join(f"{c}='min(255,{c}(X,Y)*1.06+10)'" for c in "rgb") + "[ph];"
         f"color=c=0x{''.join(f'{v:02x}' for v in tb)}:s={W}x{H}:r={fps:g},format=gbrp,"
         f"geq=" + ":".join(f"{c}='{tb[i]}*(1.04-0.16*(pow((X-{W / 2})/{W / 2},2)+pow((Y-{H / 2})/{H / 2},2)))'"
                            for i, c in enumerate("rgb")) + "[tb];"
         f"[tb][ph]overlay={ox}:{oy}:shortest=1:eof_action=endall,format=rgb24,split[base][b2];"
         f"[b2]crop={cw}:{cw}:x='max(0,min(iw-{cw},{cx}-{cw / 2}))':y='max(0,min(ih-{cw},{cy}-{cw / 2}))',"
         f"scale={2 * R}:{2 * R},format=rgba,"
         f"geq=r='if(gt(hypot(X-{R},Y-{R}),{R - rim}),38,r(X,Y)*(1-0.22*pow(hypot(X-{R},Y-{R})/{R},4)))':"
         f"g='if(gt(hypot(X-{R},Y-{R}),{R - rim}),34,g(X,Y)*(1-0.22*pow(hypot(X-{R},Y-{R})/{R},4)))':"
         f"b='if(gt(hypot(X-{R},Y-{R}),{R - rim}),30,b(X,Y)*(1-0.22*pow(hypot(X-{R},Y-{R})/{R},4)))':"
         f"a='if(lte(hypot(X-{R},Y-{R}),{R}),255,0)'[lp];"
         f"[base][lp]overlay=x='{cx}-{R}':y='{cy}-{R}':eval=frame:shortest=1:eof_action=endall")
    return g, {"loupe_r_px": R, "mag": m, "photo_rect": [ox, oy, pw, ph]}


def popup_apply(src, out, p, W, H, dur, still, fps, seconds):
    """Pop-up rendered with per-frame geometry computed here (ffmpeg's perspective takes corner positions). A clip is
    decoded once; each frame is its own card (footage plays on the rising card) over its own blurred far plane."""
    pg = _rgb(p["page"])
    fold = int(H * float(p["fold_y"]))
    ch = int(H * float(p["card_h"])) // 2 * 2
    border = max(4, ch // 40)
    blur = float(p["blur"]) * min(W, H) / 1080 * 2
    inner = ch - 2 * border
    cw = int(round(inner * W / H / 2)) * 2 + 2 * border
    cx0 = (W - cw) // 2
    with tempfile.TemporaryDirectory(prefix="popup-") as td:
        td = Path(td)

        def corners(a):
            ang = math.pi / 2 * (1 - (1 - a) ** 3) * (1 + 0.06 * math.sin(math.pi * a))
            h = ch * math.sin(ang)                         # apparent height of the rising card
            inset = cw * 0.16 * math.cos(ang) / 2           # the far (top) edge recedes
            top = fold - h
            return [(cx0 + inset, top), (cx0 + cw - inset, top), (cx0, fold), (cx0 + cw, fold)], ang
        if still:
            frames, srcs = [float(p["at"])], [Path(src)]
        else:
            n = max(1, int(round((min(dur, seconds) if seconds else dur) * fps)))
            _ff("-i", src, "-frames:v", n, td / "s%05d.png", frames=n)
            srcs = sorted(td.glob("s*.png"))
            frames = [min(1.0, (i / fps) / float(p["rise_s"])) for i in range(len(srcs))]
        geo = []
        for i, (a, s_in) in enumerate(zip(frames, srcs)):
            pts, ang = corners(a)
            geo.append({"a": round(a, 4), "angle_deg": round(math.degrees(ang), 2), "top_w": round(pts[1][0] - pts[0][0], 1),
                        "bottom_w": float(cw), "height": round(fold - pts[0][1], 1)})
            sh = math.cos(ang) * ch * 0.35                  # the shadow falls back on the page while the card is low
            v = ":".join(f"x{j}={x:.2f}:y{j}={y:.2f}" for j, (x, y) in enumerate(pts))
            g = (f"[0:v]split[a][b];"
                 # the bordered card, with a transparent 2 px margin (perspective repeats edge pixels into the unmapped
                 # area), is stretched over the frame, then its four corners are sent to the quad
                 f"[a]scale={cw - 2 * border}:{inner},pad={cw}:{ch}:{border}:{border}:white,format=rgba,"
                 f"pad={cw + 4}:{ch + 4}:2:2:color=black@0,scale={W}:{H},"
                 f"perspective=sense=destination:{v}[c];"
                 f"[c]split[c1][c2];[c2]colorchannelmixer=rr=0:gg=0:bb=0:aa=0.35,gblur=sigma={max(1.0, H / 160):.2f}[s];"
                 f"color=c=0x{''.join(f'{x:02x}' for x in pg)}:s={W}x{H}:d=1,format=rgb24,noise=alls=6:allf=u[pagebase];"
                 f"[b]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},gblur=sigma={blur:.2f},"
                 f"format=rgb24[far];[far][pagebase]blend=all_mode=normal:all_opacity=0.35:shortest=1,"
                 f"drawbox=x=0:y={fold}:w={W}:h={max(1, H // 360)}:color=black@0.3:t=fill[page];"
                 f"[page][s]overlay={sh * 0.2:.0f}:{sh * 0.1:.0f}:shortest=1:eof_action=endall[ps];"
                 f"[ps][c1]overlay=0:0:shortest=1:eof_action=endall")
            _ff("-i", s_in, "-filter_complex", g, "-frames:v", "1", out if still else td / f"f{i:05d}.png")
        if not still:
            _ff("-framerate", f"{fps:g}", "-i", td / "f%05d.png", *_encode_args(out, len(srcs)), frames=len(srcs))
    return {"fold_y_px": fold, "card_px": [cw, ch], "frames": geo if len(geo) <= 3 else [geo[0], geo[len(geo) // 2], geo[-1]]}


# ---------------------------------------------------------------- glyph grid (pure python over tiny gray frames)
def _glyph_rows(cell):
    """For each ramp character, `cell_h` rows of `cell_w` booleans (5x7 face scaled to the cell, one blank column/row)."""
    cw = cell
    chh = int(round(cell * 1.5))
    out = {}
    for ch in RAMP:
        bm = FONT[ch]
        rows = []
        for y in range(chh):
            gy = int(y * 8 / chh)
            row = []
            for x in range(cw):
                gx = int(x * 6 / cw)
                row.append(gy < 7 and gx < 5 and bm[gy][gx] == "1")
            rows.append(row)
        out[ch] = rows
    return out, cw, chh


def glyph_frames(src, W, H, p, fps, n_frames=None, still=True):
    cell = max(4, int(round(float(p["cell_px"]) * min(W, H) / 1080 * 1.6)))
    glyphs, cw, chh = _glyph_rows(cell)
    cols, rows = max(1, W // cw), max(1, H // chh)
    args = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(src)]
    if n_frames:
        args += ["-frames:v", str(n_frames)]
    args += ["-vf", f"scale={cols}:{rows}:flags=area,format=gray", "-f", "rawvideo", "-"]
    r = run_ff(args, n_frames or 1)
    if r.returncode:
        raise LookError("ffmpeg failed: " + r.stderr.decode(errors="replace")[-600:])
    data = r.stdout
    fg, bg = bytes(_rgb(p["ink"])), bytes(_rgb(p["ground"]))
    # pre-render every glyph row as bytes
    rowbytes = {ch: [b"".join(fg if on else bg for on in row) for row in glyphs[ch]] for ch in RAMP}
    blank_tail = bg * (W - cols * cw)
    out_frames, counts = [], {}
    per = cols * rows
    for fi in range(len(data) // per):
        g = data[fi * per:(fi + 1) * per]
        lines = []
        for cy in range(rows):
            chars = [RAMP[min(len(RAMP) - 1, v * len(RAMP) // 256)] for v in g[cy * cols:(cy + 1) * cols]]
            for c in chars:
                counts[c] = counts.get(c, 0) + 1
            for gy in range(chh):
                lines.append(b"".join(rowbytes[c][gy] for c in chars) + blank_tail)
        frame = b"".join(lines) + bg * (W * (H - rows * chh))
        out_frames.append(frame)
    return out_frames, {"cell_px": [cw, chh], "grid": [cols, rows], "ramp": RAMP, "chars": counts}


def _encode_raw(frames, W, H, fps, out, extra_vf=None):
    args = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
            "-r", f"{fps:g}", "-i", "-"]
    if extra_vf:
        args += ["-vf", extra_vf]
    args += _encode_args(out, len(frames))
    r = run_ff(args, len(frames), input=b"".join(frames))
    if r.returncode:
        raise LookError("ffmpeg failed: " + r.stderr.decode(errors="replace")[-600:])


# ---------------------------------------------------------------- apply
def apply(look, src, out, params=None, palette=None, seconds=None):
    """Render `look` over src into out. Returns a record of what was rendered (look, parameters, measurements)."""
    p = check_params(look, params)
    src, out = Path(src), Path(out)
    if not src.is_file():
        raise LookError(f"no such input: {src}")
    out.parent.mkdir(parents=True, exist_ok=True)
    W, H, fps, dur = probe(src)
    still = is_still(out)
    if not still and is_still(src):
        raise LookError("a still input renders to a still output (.png)")
    if seconds and not still:
        dur = min(dur, float(seconds))
    pal = dict(palette or {})
    pal.setdefault("ground", "#F4EEE2")
    pal.setdefault("ink", "#1F3F7A")
    pal.setdefault("subject", "#FF48B0")
    lim = [] if still or not seconds else ["-t", f"{float(seconds):.3f}"]
    nf = 1 if still else max(1, int(round(dur * fps)))         # every clip output is bounded to this many frames
    enc = _encode_args(out, nf)
    rec = {"look": look, "params": p, "input": src.name, "output": out.name, "size": [W, H], "still": still}
    W2, H2 = W // 2 * 2, H // 2 * 2
    even = f"scale={W2}:{H2}," if (W2, H2) != (W, H) and not still else ""
    if look == "riso":
        _ff(*lim, "-i", src, "-vf", even + riso_graph(p, pal, W, H, still), *enc, frames=nf)
        rec["inks"] = {"paper": pal["ground"], "plate_a": pal["ink"], "plate_b": pal["subject"]}
    elif look == "crt":
        _ff(*lim, "-i", src, "-filter_complex", "[0:v]" + crt_graph(p, W, H, still) + (f",{even[:-1]}" if even else ""),
            *enc, frames=nf)
        rec["scanline_period_px"] = max(2, round(H / 240))
    elif look == "pixel":
        with tempfile.TemporaryDirectory(prefix="pixel-") as td:
            pp, cols = pixel_palette_png(td, pal)
            c = int(p["cell_px"] * min(W, H) / 1080 * 1.6) or 1
            w2, h2 = max(1, W // c), max(1, H // c)
            step = "" if still else f"fps={float(p['step_fps']):g},"
            g = (f"[0:v]{step}scale={w2}:{h2}:flags=area[s];[s][1:v]paletteuse=dither={'bayer' if int(p['bayer']) else 'none'}"
                 f"{':bayer_scale=' + str(int(p['bayer'])) if int(p['bayer']) else ''}:diff_mode=none,"
                 f"format=rgb24,scale={W}:{H}:flags=neighbor" + ("" if still else f",fps={fps:g}") +
                 (",format=yuv444p" if Path(out).suffix.lower() == ".mov" else ""))
            _ff(*lim, "-i", src, "-i", pp, "-filter_complex", g, *enc, frames=nf)
        rec["palette"] = cols
        rec["cell_px"] = c
        rec["grid"] = [w2, h2]
    elif look in ("glyph", "ascii-crt"):
        n = None if still else max(1, int(round(dur * fps)))
        frames, info = glyph_frames(src, W, H, p, fps, n if not still else 1, still)
        rec.update(info)
        vf = None
        if look == "ascii-crt":
            vf = crt_graph(p, W, H, still)
        if still:
            _encode_raw(frames[:1], W, H, fps, out, vf)
        else:
            _encode_raw(frames, W, H, fps, out, (vf + "," + even[:-1]) if vf and even else (vf or (even[:-1] or None)))
    elif look == "light-table":
        g, info = light_table_graph(p, W, H, dur, still, fps)
        _ff(*lim, "-i", src, "-filter_complex", g + (f",{even[:-1]}" if even else ""), *enc, frames=nf)
        rec.update(info)
    elif look == "popup":
        rec.update(popup_apply(src, out, p, W, H, dur, still, fps, seconds))
    else:
        raise LookError(f"unknown look {look!r}")
    if not out.is_file() or out.stat().st_size == 0:
        raise LookError(f"{look}: nothing was written to {out}")
    return rec


# ---------------------------------------------------------------- styles
def load_style(sid):
    p = STYLES / f"{sid}.json"
    if not p.is_file():
        raise LookError(f"no style {sid!r}")
    return json.loads(p.read_text(encoding="utf-8"))


def for_style(style, palette_set=0):
    """(look, params, palette, applies_to) for a style dict, or None when the style has no signature look."""
    lk = style.get("look")
    if not lk:
        return None
    sets = (style.get("palette") or {}).get("sets") or [{}]
    pal = dict(sets[palette_set % len(sets)])
    params = dict(lk.get("params") or {})
    for key, role in (lk.get("palette_params") or {}).items():       # a parameter taken from the palette set
        if role in pal:
            params[key] = pal[role]
    check_params(lk["id"], params)
    return lk["id"], params, pal, lk.get("applies_to", "frames")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    a = sub.add_parser("apply")
    a.add_argument("--look", required=True, choices=sorted(LOOKS))
    a.add_argument("src")
    a.add_argument("out")
    a.add_argument("--style")
    a.add_argument("--palette-set", type=int, default=0)
    a.add_argument("--set", action="append", default=[], help="name=value (repeatable)")
    a.add_argument("--at", type=float)
    a.add_argument("--seconds", type=float)
    a.add_argument("--json", action="store_true")
    f = sub.add_parser("for-style")
    f.add_argument("id")
    f.add_argument("--palette-set", type=int, default=0)
    f.add_argument("--json", action="store_true")
    ns = ap.parse_args(argv)
    try:
        if ns.cmd == "list":
            for k, v in LOOKS.items():
                print(f"{k:12} {v['about']}")
            return 0
        if ns.cmd == "for-style":
            r = for_style(load_style(ns.id), ns.palette_set)
            if r is None:
                print(f"{ns.id}: no signature look")
                return 0
            obj = {"look": r[0], "params": r[1], "palette": r[2], "applies_to": r[3]}
            print(json.dumps(obj, indent=1) if ns.json else f"{ns.id}: {r[0]} {json.dumps(r[1])} on {r[3]}")
            return 0
        params, pal = {}, None
        if ns.style:
            r = for_style(load_style(ns.style), ns.palette_set)
            if r and r[0] == ns.look:
                params, pal = dict(r[1]), r[2]
            else:
                sets = (load_style(ns.style).get("palette") or {}).get("sets") or [{}]
                pal = sets[ns.palette_set % len(sets)]
        for kv in ns.set:
            if "=" not in kv:
                raise LookError(f"--set takes name=value, not {kv!r}")
            k, v = kv.split("=", 1)
            try:
                v = json.loads(v)
            except ValueError:
                pass
            params[k] = v
        if ns.at is not None:
            params["at"] = ns.at
        rec = apply(ns.look, ns.src, ns.out, params, pal, ns.seconds)
        print(json.dumps(rec, indent=1) if ns.json else f"{ns.look} -> {ns.out}")
        return 0
    except LookError as e:
        print(f"style_looks: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
