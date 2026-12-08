"""SPLICE87 identity generator: writes outlined SVGs and live-text sources into docs/branding."""
import sys
from pathlib import Path
from fontTools.ttLib import TTFont
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen

OUT = Path(sys.argv[1])
FD = OUT / "fonts"
FONTS = {
    "cond": (FD / "barlow/BarlowCondensed-Bold.ttf", "Barlow Condensed", 700),
    "condsb": (FD / "barlow/BarlowCondensed-SemiBold.ttf", "Barlow Condensed", 600),
    "sans": (FD / "barlow/Barlow-Regular.ttf", "Barlow", 400),
    "mono": (FD / "ibm-plex-mono/IBMPlexMono-Regular.ttf", "IBM Plex Mono", 400),
    "monom": (FD / "ibm-plex-mono/IBMPlexMono-Medium.ttf", "IBM Plex Mono", 500),
}
_tt = {}

C = dict(ink="#15130F", paper="#F1ECE1", safelight="#BD3D27",
         graphite="#6E695F", edge="#8F897D", stock="#24211C", leader="#2F6A6C", tape="#D9A441")


def font(k):
    if k not in _tt:
        _tt[k] = TTFont(FONTS[k][0])
    return _tt[k]


def measure(text, k, size, track=0.0):
    f = font(k); cmap = f.getBestCmap(); hm = f["hmtx"]; upm = f["head"].unitsPerEm
    w = sum(hm[cmap[ord(ch)]][0] for ch in text) * size / upm
    return w + track * size * (len(text) - 1)


LIVE = False


def T(text, k, size, x, y, fill, track=0.0, anchor="start", extra=""):
    """Text as outlined path (default) or live <text> (source mode). y is the baseline."""
    w = measure(text, k, size, track)
    if anchor == "middle":
        x -= w / 2
    elif anchor == "end":
        x -= w
    if LIVE:
        fam, wt = FONTS[k][1], FONTS[k][2]
        return (f'<text x="{x:.2f}" y="{y:.2f}" font-family="{fam}" font-weight="{wt}" font-size="{size:.2f}" '
                f'letter-spacing="{track*size:.2f}" fill="{fill}"{extra}>{text}</text>')
    f = font(k); gs = f.getGlyphSet(); cmap = f.getBestCmap(); hm = f["hmtx"]; upm = f["head"].unitsPerEm
    s = size / upm; pen = SVGPathPen(gs, lambda v: f"{v:.1f}".rstrip("0").rstrip("."))
    cx = x
    for ch in text:
        g = cmap[ord(ch)]
        gs[g].draw(TransformPen(pen, (s, 0, 0, -s, cx, y)))
        cx += hm[g][0] * s + track * size
    d = pen.getCommands()
    return f'<path fill="{fill}"{extra} d="{d}"/>' if d else ""


def fontface(rel):
    faces = []
    for k, (p, fam, wt) in FONTS.items():
        faces.append(f"@font-face{{font-family:'{fam}';font-weight:{wt};src:url('{rel}/{p.relative_to(FD).as_posix()}')}}")
    return "<style>" + "".join(faces) + "</style>"


def svg(w, h, body, title, vb=None):
    vb = vb or f"0 0 {w} {h}"
    head = fontface("../fonts") if LIVE else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="{vb}" role="img" '
            f'aria-label="{title}"><title>{title}</title>{head}{body}</svg>\n')


def rr(x, y, w, h, r, fill, extra=""):
    return f'<rect x="{x:.2f}" y="{y:.2f}" width="{w:.2f}" height="{h:.2f}" rx="{r:.2f}" fill="{fill}"{extra}/>'


# ---------------------------------------------------------------- the 87 film fragment (shared by wordmark + symbol)
def fragment(x, y, w, h, slant, fill, holes_fill, num_fill, holes=4, num_size=None, cut_gap=0):
    """A piece of film: diagonal splice on the left, straight end on the right, perforations top and bottom,
    '87' frame number inside. Returns svg body."""
    poly = f"{x+slant:.2f},{y:.2f} {x+w:.2f},{y:.2f} {x+w:.2f},{y+h:.2f} {x:.2f},{y+h:.2f}"
    out = [f'<polygon points="{poly}" fill="{fill}"/>']
    hw, hh = h * 0.075, h * 0.058
    m = h * 0.07
    x0, x1 = x + slant + hw * 0.9, x + w - hw * 1.6
    for i in range(holes):
        cx = x0 + (x1 - x0) * i / (holes - 1)
        out.append(rr(cx, y + m, hw, hh, hh * 0.28, holes_fill))
        cx2 = cx - slant * 0.0
        out.append(rr(cx2, y + h - m - hh, hw, hh, hh * 0.28, holes_fill))
    ns = num_size or h * 0.86
    cap = ns * 0.7
    out.append(T("87", "cond", ns, x + slant * 0.5 + w / 2 - slant * 0.25, y + h / 2 + cap / 2, num_fill, 0.01, "middle"))
    return "".join(out)


# ---------------------------------------------------------------- wordmark
def wordmark(dark):
    word = C["paper"] if dark else C["ink"]
    cap = 100; size = cap / 0.7; track = 0.035
    ww = measure("SPLICE", "cond", size, track)
    pad = 34
    top, bot = -pad - 6, cap + pad + 6
    h = bot - top
    gap = 20; slant = 46
    fx = ww + gap
    fw = 198
    body = T("SPLICE", "cond", size, 0, cap, word, track)
    body += fragment(fx, top, fw, h, slant, C["safelight"], C["ink"] if dark else C["paper"], C["paper"],
                     holes=4, num_size=size)
    W = fx + fw
    return svg(round(W + 2), round(h), f'<g transform="translate(1 {-top})">{body}</g>', "SPLICE87"), W + 2, h


# ---------------------------------------------------------------- symbol
def symbol_body(S, tile, holes_fill, full_bleed=False):
    r = 0 if full_bleed else S * 0.11
    body = rr(0, 0, S, S, r, tile)
    # fragment occupies the tile centre; safe inside a circle when full bleed
    if full_bleed:
        fx, fy, fw, fh = S * 0.13, S * 0.23, S * 0.74, S * 0.54
    else:
        fx, fy, fw, fh = S * 0.10, S * 0.20, S * 0.80, S * 0.60
    body += fragment(fx, fy, fw, fh, fw * 0.2, C["safelight"], holes_fill, C["paper"], holes=3,
                     num_size=fh * 0.92)
    return body


def symbol_small(S=16):
    """Optical variant for 16-24 px: no perforations, larger fragment and numerals."""
    body = rr(0, 0, S, S, S * 0.14, C["ink"])
    fx, fy, fw, fh = S * 0.0, S * 0.12, S * 1.0, S * 0.76
    slant = fw * 0.16
    body += f'<polygon points="{fx+slant},{fy} {fx+fw},{fy} {fx+fw},{fy+fh} {fx},{fy+fh}" fill="{C["safelight"]}"/>'
    ns = fh * 1.0
    body += T("87", "cond", ns, fx + slant / 4 + fw / 2, fy + fh / 2 + ns * 0.35, C["paper"], 0.02, "middle")
    return svg(S, S, body, "SPLICE87 symbol, small sizes")


def symbol(dark=True, S=512, full_bleed=False):
    tile = C["ink"] if dark else C["paper"]
    holes = C["ink"] if dark else C["paper"]
    return svg(S, S, symbol_body(S, tile, holes, full_bleed), "SPLICE87 symbol")


# ---------------------------------------------------------------- motifs
def sprocket_strip(w=640, h=48, fill=None, hole=None, holes=None):
    fill = fill or C["ink"]; hole = hole or C["paper"]
    pitch = h * 0.62
    n = int(w // pitch)
    body = f'<rect width="{w}" height="{h}" fill="{fill}"/>'
    hw, hh = pitch * 0.45, h * 0.34
    off = (w - n * pitch) / 2 + (pitch - hw) / 2
    for i in range(n):
        body += rr(off + i * pitch, (h - hh) / 2, hw, hh, hh * 0.22, hole)
    return body


def edge_label(dark=False):
    """Edge-code / timecode label: archival tag."""
    ink, paper = (C["paper"], C["ink"]) if dark else (C["ink"], C["paper"])
    W, H = 420, 64
    b = rr(0.75, 0.75, W - 1.5, H - 1.5, 3, paper, f' stroke="{ink}" stroke-width="1.5"')
    b += f'<rect x="0" y="0" width="58" height="{H}" rx="3" fill="{ink}"/>'
    b += T("87", "cond", 36, 29, 44, paper, 0, "middle")
    b += T("SPLICE87 · REEL 01", "monom", 13, 74, 26, ink, 0.04)
    b += T("KN S87 0087+00   TC 01:00:00:00", "mono", 13, 74, 46, C["graphite"] if not dark else C["edge"], 0.02)
    b += f'<rect x="{W-34}" y="14" width="18" height="36" fill="{C["safelight"]}"/>'
    return svg(W, H, b, "Edge-code label")


def splice_diagonal():
    W, H = 320, 120
    b = sprocket_strip(W, H, C["ink"], C["paper"]).replace(f'<rect width="{W}" height="{H}" fill="{C["ink"]}"/>', "")
    # two pieces of stock meeting on a diagonal, with a strip of tape over the cut
    b = (f'<polygon points="0,0 172,0 148,{H} 0,{H}" fill="{C["ink"]}"/>'
         f'<polygon points="176,0 {W},0 {W},{H} 152,{H}" fill="{C["safelight"]}"/>')
    for i, x in enumerate(range(12, W, 40)):
        b += rr(x, 10, 16, 12, 3, C["paper"]) + rr(x, H - 22, 16, 12, 3, C["paper"])
    b += f'<polygon points="148,0 200,0 176,{H} 124,{H}" fill="{C["paper"]}" fill-opacity=".28"/>'
    return svg(W, H, b, "Splice diagonal")


def frame_counter():
    W, H = 260, 96
    b = rr(0, 0, W, H, 8, C["ink"])
    cells = "0087"
    for i, ch in enumerate(cells):
        x = 14 + i * 44
        b += rr(x, 14, 38, 68, 4, C["stock"])
        b += f'<rect x="{x}" y="47.25" width="38" height="1.5" fill="{C["ink"]}"/>'
        b += T(ch, "monom", 50, x + 19, 66, C["paper"] if i >= 2 else C["edge"], 0, "middle")
    b += T("+", "monom", 30, 194, 58, C["safelight"], 0, "start")
    b += T("00", "mono", 18, 218, 58, C["edge"], 0, "start")
    return svg(W, H, b, "Frame counter 0087")


def sprocket_motif():
    W, H = 640, 48
    return svg(W, H, sprocket_strip(W, H), "Sprocket strip")


# ---------------------------------------------------------------- banners
def banner(dark, W=1280, H=320):
    bg = C["ink"] if dark else C["paper"]
    fg = C["paper"] if dark else C["ink"]
    sub = C["edge"] if dark else C["graphite"]
    b = f'<rect width="{W}" height="{H}" fill="{bg}"/>'
    # film edge along the bottom
    sh = 34
    strip = sprocket_strip(W, sh, C["stock"] if dark else C["ink"], bg)
    b += f'<g transform="translate(0 {H-sh})">{strip}</g>'
    # wordmark
    wm, ww, wh = wordmark(dark)
    inner = wm.split("</title>", 1)[1].rsplit("</svg>", 1)[0]
    sc = 104 / wh
    b += f'<g transform="translate(72 {H/2 - sh/2 - wh*sc/2 - 10}) scale({sc:.4f})">{inner}</g>'
    # right column
    rx = W - 72
    b += T("Cut from a different frame.", "condsb", 34, rx, 132, fg, 0.005, "end")
    b += T("AUTONOMOUS CREATIVE STUDIO FOR AGENTS", "mono", 13, rx, 164, sub, 0.08, "end")
    b += T("FILM · EDIT · ART DIRECTION · MOTION · SOUND", "mono", 13, rx, 186, sub, 0.08, "end")
    # edge print above the strip
    y = H - sh - 14
    b += T("S87  KN 0087+00", "mono", 12, 72, y, sub, 0.1)
    b += T("TC 01:00:00:00", "mono", 12, rx, y, sub, 0.1, "end")
    tcw = measure("TC 01:00:00:00", "mono", 12, 0.1)
    b += f'<rect x="{rx-tcw-20}" y="{y-9}" width="9" height="9" fill="{C["safelight"]}"/>'
    return svg(W, H, b, "SPLICE87 — Cut from a different frame.")


def social(W=1280, H=640):
    bg, fg, sub = C["ink"], C["paper"], C["edge"]
    b = f'<rect width="{W}" height="{H}" fill="{bg}"/>'
    sh = 44
    for yy in (0, H - sh):
        b += f'<g transform="translate(0 {yy})">{sprocket_strip(W, sh, C["stock"], bg)}</g>'
    wm, ww, wh = wordmark(True)
    inner = wm.split("</title>", 1)[1].rsplit("</svg>", 1)[0]
    sc = 190 / wh
    b += f'<g transform="translate(96 168) scale({sc:.4f})">{inner}</g>'
    b += T("Cut from a different frame.", "condsb", 52, 96, 446, fg, 0.005)
    b += T("An autonomous creative studio, as an open-source Agent Skill.", "sans", 24, 96, 488, sub)
    b += T("FILM · EDIT · ART DIRECTION · DESIGN · MOTION · PHOTO · MAPS · MUSIC · SOUND", "mono", 14, 96, 548, sub, 0.06)
    b += T("S87  KN 0087+00", "mono", 13, 96, 98, sub, 0.1)
    b += T("TC 01:00:00:00", "mono", 13, W - 96, 98, sub, 0.1, "end")
    tcw = measure("TC 01:00:00:00", "mono", 13, 0.1)
    b += f'<rect x="{W-96-tcw-22}" y="88" width="10" height="10" fill="{C["safelight"]}"/>'
    return svg(W, H, b, "SPLICE87 — Cut from a different frame.")


# ---------------------------------------------------------------- studies (alternate executions)
def study_edgecode():
    """B: Edge code. The name printed as key-number edge print between perforations."""
    W, H = 480, 160
    b = rr(0, 0, W, H, 10, C["ink"])
    for i in range(10):
        x = 22 + i * 46
        b += rr(x, 14, 20, 16, 3, C["paper"]) + rr(x, H - 30, 20, 16, 3, C["paper"])
    b += T("SPLICE", "cond", 64, 24, 102, C["paper"], 0.05)
    b += T("87", "monom", 56, 248, 101, C["safelight"], 0)
    b += T("KN S87 0087+00", "mono", 13, W - 24, 101, C["edge"], 0.06, "end")
    b += f'<rect x="24" y="112" width="{W-48}" height="1" fill="{C["graphite"]}"/>'
    return svg(W, H, b, "Study B: edge code")


def study_label():
    """C: Mag-media label. Cassette spine label with ruled lines and a red record tab."""
    W, H = 480, 160
    b = rr(0, 0, W, H, 6, C["paper"], f' stroke="{C["ink"]}" stroke-width="2"')
    b += f'<rect x="0" y="0" width="{W}" height="34" rx="6" fill="{C["ink"]}"/>'
    b += T("SPLICE87 · MASTER", "monom", 14, 18, 23, C["paper"], 0.12)
    b += T("REC", "monom", 14, W - 18, 23, C["safelight"], 0.12, "end")
    for y in (110, 142):
        b += f'<rect x="18" y="{y}" width="{W-36}" height="1" fill="{C["edge"]}"/>'
    b += T("SPLICE", "cond", 56, 18, 102, C["ink"], 0.04)
    b += T("87", "cond", 56, 186, 102, C["safelight"], 0.02)
    b += T("Cut from a different frame.", "sans", 15, 18, 132, C["graphite"])
    b += T("SP  ·  0087", "mono", 13, W - 18, 132, C["graphite"], 0.06, "end")
    return svg(W, H, b, "Study C: magnetic media label")


def write(name, content):
    if LIVE and name.startswith("source/") and name.count("/") > 1:
        name = "source/" + name[len("source/"):].replace("/", "-")
    p = OUT / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)


def build(live=False):
    global LIVE
    LIVE = live
    pre = "source/" if live else ""
    sfx = "" if not live else ""
    write(pre + "wordmark.svg", wordmark(False)[0])
    write(pre + "wordmark-dark.svg", wordmark(True)[0])
    write(pre + "symbol.svg", symbol(True))
    write(pre + "symbol-light.svg", symbol(False))
    write(pre + "symbol-small.svg", symbol_small())
    write(pre + "avatar.svg", symbol(True, 1024, True))
    write(pre + "banner-light.svg", banner(False))
    write(pre + "banner-dark.svg", banner(True))
    write(pre + "social-preview.svg", social())
    write(pre + "motifs/edge-code-label.svg", edge_label(False))
    write(pre + "motifs/frame-counter-87.svg", frame_counter())
    write(pre + "studies/edge-code.svg", study_edgecode())
    write(pre + "studies/mag-label.svg", study_label())
    if not live:
        write("motifs/sprocket-strip.svg", sprocket_motif())
        write("motifs/splice-diagonal.svg", splice_diagonal())


if __name__ == "__main__":
    build(False)
    build(True)
