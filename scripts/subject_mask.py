#!/usr/bin/env python3
"""Subject matte and cut-out of a still or a video frame, with Apple Vision, independent of Adobe (SPLICE87).

  subject_mask.py isolate IMAGE [--person] [--max-edge 2560] [--refresh] [--json]
  subject_mask.py isolate --video CLIP --at SECONDS [--person] [--json]
  subject_mask.py check MATTE_OR_CUTOUT.png [--json]          measure an RGBA cut-out (or an opaque grey matte) made anywhere

`isolate` runs scripts/subject_mask.swift (compiled once by swift_tools.py; macOS 14+ for foreground instance masks,
person segmentation otherwise) and caches the result by content hash in <data home>/cache/subject_mask/<key>/:
photo.jpg (the image as analysed, upright), matte.png (8-bit grey), cutout.png (RGBA), all the same pixel size so they
register, and report.json. The original is only read. A video frame is extracted with ffmpeg into the cache first.

The report records the mask source (vision-instance | vision-person | supplied), coverage, bounding box, faces
(evidence of where faces are, never of who), edge_ratio (soft matte pixels per subject pixel: hair, fur, blur) with a
quality note, and a cross-check of the helper's coverage against the matte measured here. It refuses (exit 2, with the
reason) when no subject is found or the coverage is implausible (under 1 % or over 90 % of the frame).

Used by motion_kit.py `type_behind` and `cutout_depth`. Exit codes: 0 ok, 2 refused, 1 usage or input error.
"""
import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from splice_home import data_home  # noqa: E402

VERSION = "1"
MIN_COVERAGE, MAX_COVERAGE = 0.01, 0.90
EDGE_RISK = 0.20          # soft pixels per subject pixel above which fine edges (hair, fur) are at risk (provisional:
EDGE_WARN = 0.10          # a hard-edged synthetic figure measures about 0.08 through Vision)
GRID_COLS = 256
COVERAGE_TOLERANCE = 0.03


class SubjectError(Exception):
    """Input or tool failure (exit 1)."""


class SubjectRefused(Exception):
    """No usable subject (exit 2). cacheable: False when the refusal followed a tool error and may be transient."""

    def __init__(self, msg, cacheable=True):
        super().__init__(msg)
        self.cacheable = cacheable


# ====================================================================== PNG (standard library; fixtures and fallbacks)
def write_png(path, w, h, pixels, channels):
    """pixels: bytes of h rows of w * channels 8-bit samples (1 grey, 2 grey+alpha, 3 RGB, 4 RGBA)."""
    ctype = {1: 0, 2: 4, 3: 2, 4: 6}[channels]
    stride = w * channels
    raw = b"".join(b"\x00" + bytes(pixels[y * stride:(y + 1) * stride]) for y in range(h))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, ctype, 0, 0, 0))
                           + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def read_png(path):
    """(w, h, channels, bytes) of an 8-bit, non-interlaced PNG (grey, grey+alpha, RGB, RGBA)."""
    data = Path(path).read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise SubjectError(f"not a PNG: {path}")
    pos, idat, w = 8, [], None
    while pos < len(data):
        n = struct.unpack(">I", data[pos:pos + 4])[0]
        tag, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + n]
        pos += 12 + n
        if tag == b"IHDR":
            w, h, depth, ctype, _, _, inter = struct.unpack(">IIBBBBB", body)
            if depth != 8 or inter or ctype not in (0, 2, 4, 6):
                raise SubjectError(f"{path}: only 8-bit non-interlaced grey/RGB(A) PNGs are read without ffmpeg")
        elif tag == b"IDAT":
            idat.append(body)
        elif tag == b"IEND":
            break
    if w is None:
        raise SubjectError(f"{path}: no IHDR")
    ch = {0: 1, 2: 3, 4: 2, 6: 4}[ctype]
    raw, stride = zlib.decompress(b"".join(idat)), w * ch
    out, prev = bytearray(h * stride), bytearray(stride)
    for y in range(h):
        f, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            a = line[i - ch] if i >= ch else 0
            b, c = prev[i], prev[i - ch] if i >= ch else 0
            if f == 1:
                line[i] = (line[i] + a) & 255
            elif f == 2:
                line[i] = (line[i] + b) & 255
            elif f == 3:
                line[i] = (line[i] + (a + b) // 2) & 255
            elif f == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        out[y * stride:(y + 1) * stride] = line
        prev = line
    return w, h, ch, bytes(out)


def image_size(path):
    if not Path(path).is_file():
        raise SubjectError(f"image not found: {path}")
    with open(path, "rb") as f:
        d = f.read(24)
    if d[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", d[16:24])
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    try:
        w, h = (int(v) for v in r.stdout.strip().split(",")[:2])
        return w, h
    except ValueError:
        raise SubjectError(f"cannot read image size: {path}") from None


# ====================================================================== grids: a matte, an alpha or a luminance, downsampled
class Grid:
    """A small cols x rows map of values in 0..1 over a whole image (fractions in, value out)."""

    def __init__(self, cols, rows, values, src_size):
        self.cols, self.rows, self.v, self.src_size = cols, rows, values, src_size

    def at(self, fx, fy):
        if not (0 <= fx < 1 and 0 <= fy < 1):
            return 0.0
        return self.v[int(fy * self.rows) * self.cols + int(fx * self.cols)]


def _grid_dims(w, h, cols):
    cols = max(8, min(cols, w))
    return cols, max(4, round(cols * h / w))


def load_grid(path, channel="alpha", cols=GRID_COLS):
    """channel: alpha (the A channel of an RGBA cut-out: an image without real transparency is refused), matte (a grey
    matte's value, or the alpha of a cut-out), luma (brightness of a photograph)."""
    path = Path(path)
    w, h = image_size(path)
    gc, gr = _grid_dims(w, h, cols)
    if shutil.which("ffmpeg"):
        fmt = "rgba" if channel in ("alpha", "matte") else "gray"
        r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-vf", f"scale={gc}:{gr}:flags=area,format={fmt}",
                            "-frames:v", "1", "-f", "rawvideo", "-"], capture_output=True)
        if r.returncode or len(r.stdout) < gc * gr * (4 if fmt == "rgba" else 1):
            raise SubjectError(f"cannot read {path}: {r.stderr.decode(errors='replace')[-200:]}")
        b = r.stdout
        if fmt == "rgba":
            vals = [b[i * 4 + 3] / 255 for i in range(gc * gr)]
            if all(v >= 0.999 for v in vals):          # no transparency: a cut-out is refused, a grey matte is read by value
                if channel == "alpha":
                    raise SubjectRefused(f"{path.name} has no transparency: a cut-out needs a real alpha channel (an opaque image would cover the title)")
                vals = [(b[i * 4] + b[i * 4 + 1] + b[i * 4 + 2]) / 765 for i in range(gc * gr)]
        else:
            vals = [b[i] / 255 for i in range(gc * gr)]
        return Grid(gc, gr, vals, (w, h))
    if path.suffix.lower() != ".png":
        raise SubjectError(f"reading {path.name} needs ffmpeg")
    w, h, ch, px = read_png(path)
    if channel == "alpha" and (ch in (1, 3) or all(px[i] == 255 for i in range(ch - 1, len(px), ch))):
        raise SubjectRefused(f"{path.name} has no transparency: a cut-out needs a real alpha channel (an opaque image would cover the title)")
    if channel == "matte" and ch in (2, 4) and all(px[i] == 255 for i in range(ch - 1, len(px), ch)):
        ch_alpha = False
    else:
        ch_alpha = ch in (2, 4)
    sums, counts = [0.0] * (gc * gr), [0] * (gc * gr)
    for y in range(h):
        gy = y * gr // h
        for x in range(w):
            i = (y * w + x) * ch
            if channel in ("alpha", "matte"):
                v = px[i + ch - 1] if ch_alpha else px[i] if ch <= 2 else sum(px[i:i + 3]) / 3
            else:
                v = px[i] if ch <= 2 else 0.2126 * px[i] + 0.7152 * px[i + 1] + 0.0722 * px[i + 2]
            j = gy * gc + x * gc // w
            sums[j] += v
            counts[j] += 1
    return Grid(gc, gr, [s / 255 / max(1, c) for s, c in zip(sums, counts)], (w, h))


def measure(grid):
    """coverage, bbox [x, y, w, h] (fractions, top-left) and edge ratio of a matte grid."""
    solid = soft = 0
    x0, y0, x1, y1 = grid.cols, grid.rows, -1, -1
    for j in range(grid.rows):
        for i in range(grid.cols):
            v = grid.v[j * grid.cols + i]
            if v >= 0.5:
                solid += 1
                x0, x1, y0, y1 = min(x0, i), max(x1, i), min(y0, j), max(y1, j)
            if 0.06 < v < 0.94:
                soft += 1
    n = grid.cols * grid.rows
    bbox = [round(x0 / grid.cols, 4), round(y0 / grid.rows, 4), round((x1 - x0 + 1) / grid.cols, 4),
            round((y1 - y0 + 1) / grid.rows, 4)] if solid else None
    return {"coverage": round(solid / n, 4), "bbox": bbox, "edge_ratio": round(soft / solid, 4) if solid else None}


def quality(report):
    """Adds quality and warnings; raises SubjectRefused on an implausible matte."""
    cov = report.get("coverage")
    if cov is None or cov < MIN_COVERAGE:
        raise SubjectRefused(f"no usable subject: coverage {cov} is under {MIN_COVERAGE:.0%} of the frame")
    if cov > MAX_COVERAGE:
        raise SubjectRefused(f"implausible subject: coverage {cov} is over {MAX_COVERAGE:.0%} of the frame (the mask took the background)")
    warn = list(report.get("warnings") or [])
    edge = report.get("edge_ratio") or 0.0
    report["fine_edge_risk"] = edge > EDGE_RISK
    if edge > EDGE_RISK:
        report["quality"] = f"fine-edge risk: {edge:.2f} soft pixels per subject pixel (hair, fur or blur); check the edge at full size"
        warn.append(f"subject matte: fine-edge risk (edge ratio {edge:.2f} > {EDGE_RISK}): hair or fur may halo or vanish; check at full size")
    elif edge > EDGE_WARN:
        report["quality"] = f"soft edges in places (edge ratio {edge:.2f}); fine at normal viewing size"
    else:
        report["quality"] = f"clean edge (edge ratio {edge:.2f})"
    if cov < 0.04:
        warn.append(f"subject matte: a small subject ({cov:.1%} of the frame); type behind it will barely pass behind")
    report["warnings"] = warn
    return report


# ====================================================================== isolation (cached)
def cache_root():
    return data_home() / "cache" / "subject_mask"


def _swift_runner(image, out_dir, person, max_edge):
    import swift_tools
    exe = swift_tools.compiled("subject_mask", "subject isolation (Apple Vision)")
    cmd = [exe, str(image), str(out_dir), "--max-edge", str(max_edge)] + (["--person"] if person else [])
    r = subprocess.run(cmd, capture_output=True, text=True)
    try:
        rep = json.loads((r.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        rep = None
    if r.returncode == 2 and rep:
        raise SubjectRefused(rep.get("refused", "no subject found"), cacheable=not rep.get("after_error"))
    if r.returncode or not rep:
        raise SubjectError(f"subject_mask.swift failed ({r.returncode}): {(r.stderr or r.stdout or '').strip()[-400:]}")
    return rep


def tool_hash():
    h = hashlib.sha256(VERSION.encode())
    sw = HERE / "subject_mask.swift"
    if sw.is_file():
        h.update(sw.read_bytes())
    return h.hexdigest()[:12]


def isolate(image, person=False, max_edge=2560, runner=None, cache=None, refresh=False):
    """Report dict of the subject of IMAGE (cached by content). runner(image, out_dir, person, max_edge) -> raw report,
    writing photo.jpg, matte.png and cutout.png into out_dir; default: the Swift helper. Raises SubjectRefused.
    refresh: ignore (and replace) a cached result. A refusal that followed a tool error is never cached."""
    image = Path(image).expanduser()
    if not image.is_file():
        raise SubjectError(f"image not found: {image}")
    data = image.read_bytes()
    src_sha = hashlib.sha256(data).hexdigest()
    key = hashlib.sha256(data + f"|{tool_hash()}|{int(person)}|{max_edge}".encode()).hexdigest()[:20]
    root = Path(cache) if cache else cache_root()
    d = root / key
    if not refresh and (d / "report.json").is_file():
        rep = json.loads((d / "report.json").read_text())
        if rep.get("refused"):
            raise SubjectRefused(rep["refused"])
        rep["cached"] = True
        return _absolute(rep, d)
    root.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{key}.", dir=root))
    try:
        try:
            raw = (runner or _swift_runner)(image, tmp, person, max_edge)
        except SubjectRefused as e:
            if e.cacheable:
                tmp.mkdir(exist_ok=True)
                (tmp / "report.json").write_text(json.dumps({"refused": str(e), "source_image": str(image.resolve())}))
                _publish(tmp, d, refresh)
            raise
        for name in ("photo.jpg", "matte.png", "cutout.png"):
            if not (tmp / name).is_file():
                raise SubjectError(f"the mask helper did not write {name}")
        rep = finish_report(raw, tmp / "matte.png")
        rep.update({"source_image": str(image.resolve()), "source_sha256": src_sha, "key": key, "tool": tool_hash()})
        try:
            quality(rep)
        except SubjectRefused as e:
            if raw.get("fallback_reason"):             # the person route after an instance-mask error: may be transient
                raise SubjectRefused(str(e), cacheable=False) from None
            (tmp / "report.json").write_text(json.dumps({"refused": str(e), "source_image": str(image.resolve()), "measured": rep}))
            for name in ("photo.jpg", "matte.png", "cutout.png"):
                (tmp / name).unlink(missing_ok=True)
            _publish(tmp, d, refresh)
            raise
        (tmp / "report.json").write_text(json.dumps(rep, indent=1))
        _publish(tmp, d, refresh)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    rep = json.loads((d / "report.json").read_text())
    if rep.get("refused"):                             # a concurrent run published a refusal first
        raise SubjectRefused(rep["refused"])
    return _absolute(rep, d)


def _publish(tmp, d, replace=False):
    """Move a finished result into place. Results are content-addressed, so when another process published the same key
    first, its copy is kept and ours dropped; replace (refresh) moves the old one aside before swapping."""
    if replace and d.exists():
        old = d.with_name(f".old-{d.name}-{os.getpid()}")
        try:
            os.replace(d, old)
            shutil.rmtree(old, ignore_errors=True)
        except OSError:
            pass
    try:
        os.replace(tmp, d)
    except OSError:
        if not (d / "report.json").is_file():
            raise SubjectError(f"cannot publish the subject cache entry {d}") from None


def _absolute(rep, d):
    for name, key in (("photo.jpg", "photo"), ("matte.png", "matte"), ("cutout.png", "cutout")):
        rep[key] = str(d / name)
    rep["report"] = str(d / "report.json")
    return rep


def finish_report(raw, matte):
    """The helper's report, checked against the matte measured here."""
    rep = {k: raw.get(k) for k in ("source", "w", "h", "coverage", "bbox", "edge_ratio", "instances", "faces", "fallback_reason")
           if raw.get(k) is not None}
    if rep.get("source") not in ("vision-instance", "vision-person"):
        raise SubjectError(f"unknown mask source {rep.get('source')!r}")
    m = measure(load_grid(matte, "matte"))
    rep["measured"] = m
    rep["warnings"] = []
    if rep.get("coverage") is None:
        rep["coverage"], rep["bbox"], rep["edge_ratio"] = m["coverage"], m["bbox"], m["edge_ratio"]
    elif abs(rep["coverage"] - m["coverage"]) > COVERAGE_TOLERANCE:
        rep["warnings"].append(f"subject matte: the helper reported coverage {rep['coverage']}, the matte measures {m['coverage']}")
    for k in ("coverage", "edge_ratio"):
        rep[k] = round(float(rep[k]), 4)
    rep["bbox"] = [round(float(v), 4) for v in rep["bbox"]]
    rep["faces"] = [[round(float(v), 4) for v in f] for f in rep.get("faces") or []]
    return rep


def supplied(cutout, photo=None, matte_ok=False):
    """A report for a cut-out made elsewhere (Photoshop, a designer, a test): measured from its alpha channel; an image
    without transparency is refused. matte_ok (the `check` command only): an opaque grey matte is measured by value."""
    cutout = Path(cutout).expanduser()
    if not cutout.is_file():
        raise SubjectError(f"cut-out not found: {cutout}")
    kind = "cutout"
    try:
        g = load_grid(cutout, "alpha")
    except SubjectRefused:
        if not matte_ok:
            raise
        g, kind = load_grid(cutout, "matte"), "matte"
    m = measure(g)
    w, h = g.src_size
    if photo is not None:
        pw, ph = image_size(photo)
        if (pw, ph) != (w, h):
            raise SubjectError(f"the cut-out ({w}x{h}) and the photograph ({pw}x{ph}) differ in size: they must register exactly")
    rep = {"source": "supplied", "kind": kind, "w": w, "h": h, **m, "faces": [], "photo": str(photo) if photo else None,
           ("cutout" if kind == "cutout" else "matte"): str(cutout), "warnings": []}
    return quality(rep)


def extract_frame(video, at, cache=None):
    video = Path(video).expanduser()
    if not video.is_file():
        raise SubjectError(f"video not found: {video}")
    if not shutil.which("ffmpeg"):
        raise SubjectError("missing dependency: ffmpeg (needed to take a frame from a video)")
    st = video.stat()
    key = hashlib.sha256(f"{video.resolve()}|{st.st_size}|{st.st_mtime_ns}|{float(at):.3f}".encode()).hexdigest()[:20]
    d = (Path(cache) if cache else cache_root()) / "frames"
    d.mkdir(parents=True, exist_ok=True)
    out = d / f"{key}.png"
    if not out.is_file():
        tmp = d / f".{key}.{os.getpid()}.png"
        r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{float(at):.3f}", "-i", str(video), "-frames:v", "1", str(tmp)],
                           capture_output=True, text=True)
        if r.returncode or not tmp.is_file():
            tmp.unlink(missing_ok=True)
            raise SubjectError(f"cannot take a frame at {at} s from {video.name}: {r.stderr.strip()[-200:]}")
        os.replace(tmp, out)
    return out


# ====================================================================== CLI
def _show(rep, as_json):
    if as_json:
        print(json.dumps(rep, indent=1))
        return
    print(f"source: {rep['source']}   coverage {rep['coverage']:.1%}   bbox {rep['bbox']}   faces {len(rep.get('faces') or [])}")
    print(f"quality: {rep['quality']}")
    for k in ("photo", "matte", "cutout"):
        if rep.get(k):
            print(f"{k}: {rep[k]}")
    for w in rep.get("warnings") or []:
        print(f"warning: {w}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("isolate")
    i.add_argument("image", nargs="?")
    i.add_argument("--video")
    i.add_argument("--at", type=float)
    i.add_argument("--person", action="store_true", help="people only (VNGeneratePersonSegmentationRequest)")
    i.add_argument("--max-edge", type=int, default=2560)
    i.add_argument("--refresh", action="store_true", help="run Vision again even when a cached result (or refusal) exists")
    i.add_argument("--json", action="store_true")
    c = sub.add_parser("check")
    c.add_argument("png")
    c.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "check":
            _show(supplied(a.png, matte_ok=True), a.json)
            return 0
        if bool(a.image) == bool(a.video):
            ap.error("give IMAGE or --video CLIP --at SECONDS")
        if a.video and a.at is None:
            ap.error("--video needs --at SECONDS")
        image = extract_frame(a.video, a.at) if a.video else a.image
        _show(isolate(image, person=a.person, max_edge=a.max_edge, refresh=a.refresh), a.json)
        return 0
    except SubjectRefused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    except SubjectError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
