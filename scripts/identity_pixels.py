#!/usr/bin/env python3
"""SPLICE87 pixel identity: what a film looks like from its pixels, whatever tool made them.

Standard library + ffmpeg/ffprobe. creative_identity.py imports it; the CLI prints one production's pixel facets.

  identity_pixels.py PROJECT [--json]

Productions build much of their look in After Effects, Photoshop or HTML, with no motion-kit manifest and sometimes no
art direction; older films may have nothing left but their exports. This samples, read-only and bounded:
  - the newest export per orientation in PROJECT/exports (and one sub-folder down): *.mp4, *.mov, *.m4v;
  - rendered graphics under PROJECT/graphics (PNG, JPG, MOV, MP4), at most GRAPHIC_FILES files, one frame each;
at most MAX_FRAMES frames per film, decoded at WIDTH pixels wide (RGBA, so transparent overlays are not read as black).
Per frame: the ground (a uniform border region), an inset rectangle on it (a photo card), the high-frequency energy
of the ground (grain / paper texture, in L* units) and a pixel sample for the palette. Per film: dominant grounds
(clustered at ΔE00 3), a k-means palette in CIE Lab, grain, the share of frames that are a card on a ground, and the
most repeated ground + layout (in the graphics, else the exports). Near-black grounds (L* < 10: letterbox, fades) are
ignored. Results are cached per file (size, mtime, first and last MiB hashed) in FILM_EDITOR_HOME/identity-pixels/.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from splice_home import data_home  # noqa: E402

VERSION = 1
WIDTH = 64
MAX_FRAMES = 60
EXPORT_FRAMES = 24
GRAPHIC_FILES = 36
VIDEO = {".mp4", ".mov", ".m4v"}
IMAGE = {".png", ".jpg", ".jpeg"}
UNIFORM_DE, CARD_DE = 10.0, 14.0
BLACK_L = 10.0
WALK_CAP = 5000
PROBE_TIMEOUT = 30                               # seconds; a hung ffprobe / ffmpeg must not hang the gate
GRAB_TIMEOUT = 60


class MediaTimeout(RuntimeError):
    """ffprobe or ffmpeg did not answer in time for one file; reported as a problem, never a traceback."""


def available():
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


# ---------------------------------------------------------------- colour helpers (Lab via creative_identity)

_LAB = {}


def _lab_rgb(r, g, b):
    key = (r, g, b)
    if key not in _LAB:
        import creative_identity as ci
        _LAB[key] = ci.lab("#%02x%02x%02x" % key)
    return _LAB[key]


def _de76(a, b):
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2) ** 0.5


def _hex(rgb):
    return "#%02x%02x%02x" % tuple(int(round(c)) for c in rgb)


def _median(vals):
    s = sorted(vals)
    return s[len(s) // 2] if s else 0


# ---------------------------------------------------------------- media

def probe(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:format=duration",
                        "-of", "json", str(path)], capture_output=True, text=True, timeout=PROBE_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise MediaTimeout(f"ffprobe timed out after {PROBE_TIMEOUT}s on {path}") from None
    try:
        d = json.loads(r.stdout)
        st = d["streams"][0]
        dur = float((d.get("format") or {}).get("duration") or 0)
        return int(st["width"]), int(st["height"]), dur
    except (ValueError, KeyError, IndexError, TypeError):
        return None


def grab(path, size, t=None):
    """One frame as (w, h, rgba, crop): the whole frame scaled to WIDTH (area-averaged: colours and layout) and a
    WIDTH x h crop of its top-left corner at full resolution (grain survives there). None when it cannot be decoded."""
    w, h = size
    hh = max(2, int(round(WIDTH * h / max(1, w) / 2)) * 2)
    graph = (f"[0:v]format=rgba,split[a][b];[a]scale={WIDTH}:{hh}:flags=area[s];"
             f"[b]crop=w='min(iw,{WIDTH})':h='min(ih,{hh})':x=0:y=0,scale={WIDTH}:{hh}:flags=neighbor[c];[s][c]vstack")
    cmd = ["ffmpeg", "-v", "error", "-nostdin"] + (["-ss", f"{t:.3f}"] if t else []) + \
          ["-i", str(path), "-frames:v", "1", "-filter_complex", graph, "-f", "rawvideo", "-pix_fmt", "rgba", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=GRAB_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise MediaTimeout(f"ffmpeg timed out after {GRAB_TIMEOUT}s on {path}") from None
    n = WIDTH * hh * 4
    if r.returncode or len(r.stdout) < 2 * n:
        return None
    return WIDTH, hh, r.stdout[:n], r.stdout[n:2 * n]


def analyse(w, h, buf, crop=None):
    """Facets of one frame: ground, card, hf (grain of the ground at full resolution), samples, opaque."""
    px = [(buf[i], buf[i + 1], buf[i + 2], buf[i + 3]) for i in range(0, len(buf), 4)]
    op = [p[3] >= 128 for p in px]
    opaque = sum(op) / len(px)
    labs = [_lab_rgb(p[0], p[1], p[2]) if o else None for p, o in zip(px, op)]
    step = max(1, len(px) // 48)
    samples = [_hex(px[i][:3]) for i in range(0, len(px), step) if op[i]][:48]
    out = {"ground": None, "card": None, "hf": None, "samples": samples, "opaque": round(opaque, 3)}
    border = [i for i in range(len(px)) if op[i] and (i % w < 2 or i % w >= w - 2 or i // w < 2 or i // w >= h - 2)]
    if opaque >= 0.5 and len(border) >= 0.5 * (2 * w + 2 * h):
        med = tuple(_median([px[i][c] for i in border]) for c in range(3))
        ml = _lab_rgb(*med)
        near = sum(1 for i in border if _de76(labs[i], ml) <= UNIFORM_DE)
        if near >= 0.75 * len(border):
            out["ground"] = _hex(med)
            ground_px = [labs[i] is not None and _de76(labs[i], ml) <= UNIFORM_DE for i in range(len(px))]
            out["ground_share"] = round(sum(ground_px) / len(px), 3)
            if crop:
                cl = [_lab_rgb(crop[i], crop[i + 1], crop[i + 2]) if crop[i + 3] >= 128 else None for i in range(0, len(crop), 4)]
                ok = [c is not None and _de76(c, ml) <= 3 * UNIFORM_DE for c in cl]
                diffs = [abs(cl[i][0] - cl[i + 1][0]) for i in range(len(cl) - 1) if (i + 1) % w and ok[i] and ok[i + 1]]
                out["hf"] = round(sum(diffs) / len(diffs), 2) if len(diffs) >= 0.5 * len(cl) else None
            mask = [i for i in range(len(px)) if labs[i] is not None and _de76(labs[i], ml) > CARD_DE]
            if mask:
                xs, ys = [i % w for i in mask], [i // w for i in mask]
                x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
                bw, bh = x1 - x0 + 1, y1 - y0 + 1
                fill, area = len(mask) / (bw * bh), bw * bh / (w * h)
                if fill >= 0.8 and 0.06 <= area <= 0.85 and x0 >= 1 and y0 >= 1 and x1 <= w - 2 and y1 <= h - 2:
                    out["card"] = [round(v * 20) / 20 for v in (x0 / w, y0 / h, bw / w, bh / h)]
    if out["hf"] is None:
        diffs = [abs(labs[i][0] - labs[i + 1][0]) for i in range(len(px) - 1) if (i + 1) % w and labs[i] and labs[i + 1]]
        out["hf_all"] = round(sum(diffs) / len(diffs), 2) if diffs else None
    return out


def _file_key(path, nframes):
    st = path.stat()
    h = hashlib.sha256(f"{VERSION}:{WIDTH}:{nframes}:{st.st_size}:{st.st_mtime_ns}".encode())
    with path.open("rb") as f:
        h.update(f.read(1 << 20))
        if st.st_size > 2 << 20:
            f.seek(-(1 << 20), os.SEEK_END)
            h.update(f.read(1 << 20))
    return h.hexdigest()


def cache_dir():
    return data_home() / "identity-pixels"


def frames_of(path, nframes, kind):
    """Analysed frames of one file, from the cache when the file is unchanged."""
    path = Path(path)
    try:
        key = _file_key(path, nframes)
    except OSError:                                       # dangling symlink, vanished or unreadable file: skip it
        return []
    cp = cache_dir() / f"{key}.json"
    try:
        return json.loads(cp.read_text())["frames"]
    except (OSError, ValueError, KeyError):
        pass
    out = []
    if path.suffix.lower() in IMAGE:
        info = probe(path)
        g = grab(path, info[:2]) if info else None
        if g:
            out.append(dict(analyse(*g), file=path.name, kind=kind))
    else:
        info = probe(path)
        if info:
            w, h, dur = info
            times = [dur * (i + 0.5) / nframes for i in range(nframes)] if dur > 0 else [None]
            for t in times:
                g = grab(path, (w, h), t)
                if g:
                    out.append(dict(analyse(*g), file=path.name, kind=kind, t=round(t or 0, 2)))
    try:
        cp.parent.mkdir(parents=True, exist_ok=True)
        tmp = cp.with_name(cp.name + ".tmp")
        tmp.write_text(json.dumps({"file": str(path), "frames": out}))
        os.replace(tmp, cp)
    except OSError:
        pass
    return out


def _videos(folder, depth=1):
    out = []
    try:
        for p in Path(folder).iterdir():
            if p.name.startswith("."):
                continue
            if p.is_file() and p.suffix.lower() in VIDEO:
                out.append(p)
            elif p.is_dir() and depth > 0:
                out += _videos(p, depth - 1)
    except OSError:
        pass
    return out


def _with_mtime(paths):
    out = []
    for p in paths:
        try:
            out.append((p.stat().st_mtime, p))
        except OSError:
            continue
    return out


def exports(project):
    """The newest export per orientation (horizontal, vertical, square)."""
    cands = sorted(_with_mtime(_videos(Path(project) / "exports")), key=lambda t: t[0], reverse=True)[:40]
    cands = [p for _, p in cands]
    chosen = {}
    for p in cands:
        info = probe(p)
        if not info:
            continue
        w, h, _ = info
        o = "horizontal" if w > h else "vertical" if h > w else "square"
        chosen.setdefault(o, p)
    return list(chosen.values())


def graphics_files(project):
    out, seen, capped = [], 0, False
    for dp, dns, fns in os.walk(Path(project) / "graphics"):
        dns[:] = sorted(d for d in dns if not d.startswith("."))
        for fn in sorted(fns):
            seen += 1
            if seen > WALK_CAP:
                capped = True
                break
            if not fn.startswith(".") and Path(fn).suffix.lower() in VIDEO | IMAGE:
                out.append(Path(dp) / fn)
        if capped:                                        # the cap ends the whole walk, not just this folder
            break
    if len(out) > GRAPHIC_FILES:                          # evenly spread, deterministic
        out = [out[int(i * len(out) / GRAPHIC_FILES)] for i in range(GRAPHIC_FILES)]
    return out


# ---------------------------------------------------------------- film level

def _cluster(colors, threshold=3.0):
    import creative_identity as ci
    groups = []
    for c in colors:
        for g in groups:
            if ci.delta(c, g["color"]) < threshold:
                g["n"] += 1
                break
        else:
            groups.append({"color": c, "n": 1})
    return sorted(groups, key=lambda g: -g["n"])


def kmeans(hexes, k=6, iters=8):
    """[{color, share}] of a k-means in CIE Lab, deterministic farthest-point start."""
    import creative_identity as ci
    pts = [ci.lab(h) for h in hexes]
    pts = [p for p in pts if p]
    if not pts:
        return []
    cents = [pts[0]]
    while len(cents) < min(k, len(pts)):
        far = max(pts, key=lambda p: min(_de76(p, c) for c in cents))
        if min(_de76(far, c) for c in cents) < 2:
            break
        cents.append(far)
    for _ in range(iters):
        groups = [[] for _ in cents]
        for p in pts:
            groups[min(range(len(cents)), key=lambda i: _de76(p, cents[i]))].append(p)
        cents = [tuple(sum(v[j] for v in g) / len(g) for j in range(3)) if g else c for g, c in zip(groups, cents)]
    out = []
    for c, g in sorted(zip(cents, groups), key=lambda cg: -len(cg[1])):
        if not g:
            continue
        twin = next((o for o in out if ci.de2000(o["lab"], c) < 3.0), None)    # one colour, split by grain: merge
        if twin:
            twin["n"] += len(g)
        else:
            out.append({"lab": c, "n": len(g)})
    return sorted(({"color": _lab_hex(o["lab"]), "share": round(o["n"] / len(pts), 3)} for o in out), key=lambda x: -x["share"])


def _lab_hex(lab):
    L, a, b = lab
    fy = (L + 16) / 116
    fx, fz = fy + a / 500, fy - b / 200
    inv = lambda f: f ** 3 if f ** 3 > 216 / 24389 else (116 * f - 16) / (24389 / 27)   # noqa: E731
    x, y, z = inv(fx) * 0.95047, inv(fy), inv(fz) * 1.08883
    r = 3.2404542 * x - 1.5371385 * y - 0.4985314 * z
    g = -0.9692660 * x + 1.8760108 * y + 0.0415560 * z
    bl = 0.0556434 * x - 0.2040259 * y + 1.0572252 * z
    enc = lambda c: 255 * max(0.0, min(1.0, 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055))  # noqa: E731
    return _hex((enc(r), enc(g), enc(bl)))


def _not_black(hexc):
    import creative_identity as ci
    lab = ci.lab(hexc)
    return lab is not None and lab[0] >= BLACK_L


def _repetition(frames):
    import creative_identity as ci
    keyed = [f for f in frames if f.get("ground") and _not_black(f["ground"])]
    if not keyed:
        return None
    groups = []
    for f in keyed:
        for g in groups:
            if ci.delta(f["ground"], g["ground"]) < 3.0 and f.get("card") == g["card"]:
                g["frames"] += 1
                break
        else:
            groups.append({"ground": f["ground"], "card": f.get("card"), "frames": 1})
    top = max(groups, key=lambda g: g["frames"])
    return dict(top, of=len(frames))


def film_pixels(project):
    """Pixel facets of a production, or None when there is nothing to sample (or no ffmpeg)."""
    if not available():
        return None
    project = Path(project)
    ex, gf = exports(project), graphics_files(project)
    if not ex and not gf:
        return None
    gframes = []
    for p in gf[:MAX_FRAMES]:
        gframes += frames_of(p, 1, "graphics")
    budget = max(0, min(EXPORT_FRAMES, MAX_FRAMES - len(gframes)))
    eframes = []
    for i, p in enumerate(ex):
        n = budget // len(ex) + (1 if i < budget % len(ex) else 0)
        if n:
            eframes += frames_of(p, n, "export")
    frames = (gframes + eframes)[:MAX_FRAMES]
    if not frames:
        return None
    grounds = [f["ground"] for f in frames if f.get("ground") and _not_black(f["ground"])]
    gs = _cluster(grounds)
    hfs = [f["hf"] for f in frames if f.get("hf") is not None and f.get("ground") and _not_black(f["ground"])]
    samples = [s for f in frames for s in f.get("samples", [])]
    cards = [f for f in frames if f.get("card")]
    scope = gframes if len(gframes) >= 3 else eframes or gframes
    return {"source": "pixels", "frames": len(frames), "graphic_frames": len(gframes), "export_frames": len(eframes),
            "exports": [p.name for p in ex], "graphic_files": len(gf),
            "grounds": [{"color": g["color"], "frames": g["n"], "share": round(g["n"] / len(frames), 3)} for g in gs[:5]],
            "palette": kmeans(samples), "grain": round(_median(hfs), 2) if hfs else None,
            "card_share": round(len(cards) / len(frames), 3),
            "repetition": dict(_repetition(scope) or {}, scope="graphics" if scope is gframes else "exports") if _repetition(scope) else None}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("project")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    res = film_pixels(a.project)
    if res is None:
        print("nothing to sample (no exports or rendered graphics, or no ffmpeg)", file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2 if a.json else None, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
