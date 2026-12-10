#!/usr/bin/env python3
"""Compatible working copies: when a picture's encoding is one an Adobe importer refuses (a progressive or CMYK JPEG,
a 12-bit or lossless JPEG, a picture saved under the wrong extension), make a baseline RGB JPEG or a PNG of it for the
edit to use. The original is only read, never changed, moved or renamed.

    working_copy.py make   --project ROOT FILE... [--json]     make (or reuse) a working copy of each refused picture
    working_copy.py status --project ROOT [FILE...] [--json]   what copies exist and how far each is trusted
    working_copy.py native --project ROOT --copy FILE --evidence EVIDENCE.json
                                                                 attach an operator's native import record

Each copy:
  - keeps the picture as it is seen: EXIF orientation is applied to the pixels (and the tag is not carried), so a
    rotated phone picture stays upright; the copy's dimensions must equal the original's oriented dimensions, or no
    copy is kept;
  - keeps the file name (Premiere names the project item after it, and the plan's `src` refers to it); a format change
    changes only the extension;
  - is recorded in <root>/.film-editor/working-copies.json and as lineage through `intent.py lineage` (source path and
    SHA-256 to copy path and SHA-256, tool and parameters), so director intent still traces the copy to its original;
  - is deduplicated by content: the same source bytes are converted once. A second file with the same bytes reuses
    the verified copy's bytes; an unchanged source reuses its copy.

Labels. `decoder-compatible`: the copy is a baseline JPEG or a PNG and a decoder (ffmpeg, or sips on macOS) reads it.
That is not Adobe evidence. `adobe-verified` is set only by `native`, from an operator-recorded native import of that
exact copy (status native-verified, the application, its version, the copy's SHA-256, a time); nothing else sets it.

Converters: ffmpeg (strict decoding: an error stops it; orientation applied with explicit filters, autorotation off),
and sips on macOS when ffmpeg is not installed or its build lacks the format (HEIC, TIFF). A CMYK JPEG with an embedded
ICC profile is matched to sRGB through that profile by sips (ColorSync) and then encoded by ffmpeg; without sips it is
refused. Every copy must decode strictly at the original's oriented dimensions, whatever wrote it. The lineage
parameters record `colour_conversion`. A source ffmpeg reads and
finds damaged is refused, never handed to a more lenient decoder. Exit 0 done, 2 a file could not be given a verified copy.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import media_presence as mp  # noqa: E402

SCHEMA = "splice87-working-copies/1"
DIR = "working-copies"
DECODER, ADOBE = "decoder-compatible", "adobe-verified"
CONVERTIBLE = {"progressive-jpeg", "cmyk-jpeg", "unsupported-jpeg", "not-an-image", "undecodable"}
ADOBE_APPS = {"premiere pro", "after effects", "photoshop", "media encoder"}
# EXIF orientation -> ffmpeg filters that bring the stored pixels upright
FFMPEG_ORIENT = {1: "", 2: "hflip", 3: "hflip,vflip", 4: "vflip", 5: "transpose=0", 6: "transpose=1",
                 7: "transpose=3", 8: "transpose=2"}
# the same for sips: flip first, then rotate clockwise
SIPS_ORIENT = {1: ((), 0), 2: (("horizontal",), 0), 3: ((), 180), 4: (("vertical",), 0), 5: (("horizontal",), 270),
               6: ((), 90), 7: (("horizontal",), 90), 8: ((), 270)}
SIPS_ONLY = {"heic", "tiff"}          # kinds an ffmpeg build may lack; sips may convert them after ffmpeg refuses
SIGNATURES = ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8", "jpeg"), (b"GIF8", "gif"), (b"II*\0", "tiff"),
              (b"MM\0*", "tiff"), (b"BM", "bmp"))


class CopyError(Exception):
    pass


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def meta(root):
    d = Path(root) / ".film-editor"
    d.mkdir(parents=True, exist_ok=True)
    return d


def index_path(root):
    return meta(root) / "working-copies.json"


def load_index(root):
    try:
        data = json.loads(index_path(root).read_text())
        if data.get("schema") == SCHEMA and isinstance(data.get("sources"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"schema": SCHEMA, "sources": {}}


def save_index(root, data):
    p = index_path(root)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    os.replace(tmp, p)


def sha256(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


# ---- reading the source: kind, raw dimensions, orientation, colour profile ----
def sniff(head):
    for magic, kind in SIGNATURES:
        if head.startswith(magic):
            return kind
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1", b"ftypmsf1"):
        return "heic"
    return None


def jpeg_info(data):
    """{w, h, orientation, icc} from JPEG marker segments (no decoding)."""
    out, i = {"orientation": 1, "icc": False}, 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker in (0xD9, 0xDA):
            break
        length = struct.unpack(">H", data[i + 2:i + 4])[0]
        body = data[i + 4:i + 2 + length]
        if marker == 0xE1 and body[:6] == b"Exif\0\0":
            out["orientation"] = exif_orientation(body[6:])
        elif marker == 0xE2 and body[:12] == b"ICC_PROFILE\0":
            out["icc"] = True
        elif marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            out["h"], out["w"] = struct.unpack(">HH", body[1:5])
            out["components"] = body[5]
        i += 2 + length
    return out


def exif_orientation(tiff):
    """Orientation 1-8 from a TIFF block (1 when absent or unreadable)."""
    try:
        end = "<" if tiff[:2] == b"II" else ">"
        off = struct.unpack(end + "I", tiff[4:8])[0]
        for k in range(struct.unpack(end + "H", tiff[off:off + 2])[0]):
            e = off + 2 + 12 * k
            tag, typ = struct.unpack(end + "HH", tiff[e:e + 4])
            if tag == 0x0112 and typ == 3:
                value = struct.unpack(end + "H", tiff[e + 8:e + 10])[0]
                return value if 1 <= value <= 8 else 1
    except (struct.error, IndexError):
        pass
    return 1


def png_info(data):
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return {}
    w, h, depth, colour = struct.unpack(">IIBB", data[16:26])
    return {"w": w, "h": h, "orientation": 1, "alpha": colour in (4, 6) or b"tRNS" in data[:4096],
            "icc": b"iCCP" in data[:65536]}


def probe_dims(path):
    """(w, h) of the stored pixels by ffprobe, then sips; None when neither can say."""
    if shutil.which("ffprobe"):
        try:
            r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                "stream=width,height", "-of", "csv=p=0", str(path)],
                               capture_output=True, text=True, timeout=30)
            w, h = r.stdout.strip().split("\n")[0].split(",")[:2]
            return int(w), int(h)
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    if shutil.which("sips"):
        try:
            r = subprocess.run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
                               capture_output=True, text=True, timeout=30)
            vals = dict(line.split(":") for line in r.stdout.splitlines()[1:] if ":" in line)
            return int(vals["pixelWidth"]), int(vals["pixelHeight"])
        except (OSError, subprocess.SubprocessError, ValueError, KeyError):
            pass
    return None


def describe(path):
    """What the source is: {kind, w, h, orientation, oriented: [w, h], alpha, icc}."""
    with open(path, "rb") as f:
        head = f.read(4 * 1024 * 1024)
    kind = sniff(head)
    info = jpeg_info(head) if kind == "jpeg" else png_info(head) if kind == "png" else {"orientation": 1}
    if "w" not in info:
        dims = probe_dims(path)
        if dims:
            info["w"], info["h"] = dims
    info["kind"] = kind
    if "w" in info:
        swap = info["orientation"] in (5, 6, 7, 8)
        info["oriented"] = [info["h"], info["w"]] if swap else [info["w"], info["h"]]
    return info


def output_format(source_name, info):
    """jpeg or png, and the copy's file name. A JPEG name stays a baseline JPEG; a PNG name, or a picture with alpha,
    becomes a PNG; anything else becomes a JPEG (or a PNG when it has alpha) with the extension changed."""
    p = Path(source_name)
    ext = p.suffix.lower()
    if ext in mp.JPEG_EXT and not info.get("alpha"):
        return "jpeg", p.name
    if ext == ".png":
        return "png", p.name
    fmt = "png" if info.get("alpha") else "jpeg"
    return fmt, p.stem + (".png" if fmt == "png" else ".jpg")


# ---- converting ----
def tool_version(name):
    try:
        r = subprocess.run([name, "-version"] if name == "ffmpeg" else ["sw_vers", "-productVersion"],
                           capture_output=True, text=True, timeout=15)
        line = (r.stdout or "").splitlines()[0] if r.stdout else ""
        return line.strip() if name == "ffmpeg" else f"sips (macOS {line.strip()})"
    except (OSError, subprocess.SubprocessError, IndexError):
        return name


SRGB = "/System/Library/ColorSync/Profiles/sRGB Profile.icc"


def available(tool):
    return shutil.which(tool) is not None


def colour_note(info):
    """How ffmpeg's conversion treats colour, said plainly for the lineage record."""
    if info.get("components") == 4:
        return "CMYK to RGB by ffmpeg without a colour profile (the source embeds none)"
    if info.get("icc"):
        return "embedded ICC profile not applied: sRGB assumed"
    return "none (no embedded profile; sRGB assumed)"


def ffmpeg_parameters(fmt, orientation, info=None):
    vf = FFMPEG_ORIENT.get(orientation, "")
    params = {"autorotate": False, "orientation_filter": vf or None, "decode": "strict (err_detect explode)",
              "colour_conversion": colour_note(info or {})}
    if fmt == "jpeg":
        params.update(codec="mjpeg (baseline)", pix_fmt="yuvj444p", quality="q:v 2")
    else:
        params.update(codec="png", pix_fmt="rgba or rgb24")
    return params


def convert_ffmpeg(src, out, fmt, info):
    # a decoding error stops the conversion: a concealed, half-decoded picture must never become a clean copy
    cmd = ["ffmpeg", "-v", "error", "-y", "-xerror", "-err_detect", "explode", "-noautorotate", "-i", str(src), "-frames:v", "1", "-map_metadata", "-1"]
    vf = FFMPEG_ORIENT.get(info.get("orientation", 1), "")
    if vf:
        cmd += ["-vf", vf]
    if fmt == "jpeg":
        cmd += ["-c:v", "mjpeg", "-pix_fmt", "yuvj444p", "-q:v", "2", "-f", "image2"]
    else:
        cmd += ["-c:v", "png", "-pix_fmt", "rgba" if info.get("alpha") else "rgb24", "-f", "image2"]
    r = subprocess.run(cmd + [str(out)], capture_output=True, text=True, timeout=300)
    if r.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
        raise CopyError(f"ffmpeg could not convert it ({(r.stderr or '').strip()[-300:]})")
    return "ffmpeg", ffmpeg_parameters(fmt, info.get("orientation", 1), info)


def convert_sips(src, out, fmt, info):
    flips, degrees = SIPS_ORIENT.get(info.get("orientation", 1), ((), 0))
    cmd = ["sips", "-s", "format", fmt, "-s", "formatOptions", "best" if fmt == "jpeg" else "default",
           "-m", SRGB]
    for f in flips:
        cmd += ["-f", f]
    if degrees:
        cmd += ["-r", str(degrees)]
    r = subprocess.run(cmd + [str(src), "--out", str(out)], capture_output=True, text=True, timeout=300)
    if r.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
        raise CopyError(f"sips could not convert it ({(r.stderr or r.stdout or '').strip()[-300:]})")
    strip_orientation(out)
    return "sips", {"format": fmt, "flip": list(flips), "rotate_cw": degrees,
                    "colour_conversion": "embedded ICC profile matched to sRGB by sips (ColorSync)" if info.get("icc")
                    else "matched to sRGB by sips (ColorSync; no embedded profile)"}


def convert_icc(src, out, fmt, info):
    """A picture whose colours depend on its embedded ICC profile (a CMYK JPEG): sips matches it to sRGB through that
    profile into an intermediate PNG, then ffmpeg applies orientation and encodes, as for any other copy."""
    with tempfile.TemporaryDirectory(dir=Path(out).parent) as tmpdir:
        mid = Path(tmpdir) / "srgb.png"
        r = subprocess.run(["sips", "-s", "format", "png", "-m", SRGB, str(src), "--out", str(mid)],
                           capture_output=True, text=True, timeout=300)
        if r.returncode != 0 or not mid.is_file():
            raise CopyError(f"sips could not apply the embedded profile ({(r.stderr or r.stdout or '').strip()[-300:]})")
        got = png_info(mid.read_bytes())
        if [got.get("w"), got.get("h")] != [info["w"], info["h"]]:
            raise CopyError("sips changed the stored dimensions while matching colours")
        _, params = convert_ffmpeg(mid, out, fmt, dict(info, alpha=False, components=3, icc=False))
    params.update(colour_conversion="embedded ICC profile matched to sRGB by sips (ColorSync), then encoded by ffmpeg")
    return "sips+ffmpeg", params


def strip_orientation(path):
    """Remove EXIF blocks from a JPEG (APP1 Exif) or PNG (eXIf): the pixels are already upright."""
    data = Path(path).read_bytes()
    if data[:2] == b"\xff\xd8":
        out, i = bytearray(data[:2]), 2
        while i + 4 <= len(data) and data[i] == 0xFF and data[i + 1] not in (0xDA, 0xD9):
            length = struct.unpack(">H", data[i + 2:i + 4])[0]
            if not (data[i + 1] == 0xE1 and data[i + 4:i + 10] == b"Exif\0\0"):
                out += data[i:i + 2 + length]
            i += 2 + length
        out += data[i:]
    elif data[:8] == b"\x89PNG\r\n\x1a\n":
        out, i = bytearray(data[:8]), 8
        while i + 8 <= len(data):
            length = struct.unpack(">I", data[i:i + 4])[0]
            chunk = data[i:i + 12 + length]
            if data[i + 4:i + 8] != b"eXIf":
                out += chunk
            i += 12 + length
    else:
        return
    if bytes(out) != data:
        Path(path).write_bytes(bytes(out))


def decodes(path, want):
    """The decoder that read the whole copy cleanly at the expected size [w, h], or None. ffmpeg decodes strictly (an
    error fails) and the decoded frame must hold exactly w x h pixels; without ffmpeg, sips decodes it to BMP."""
    w, h = want
    if available("ffmpeg"):
        try:
            r = subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-err_detect", "explode", "-noautorotate", "-i",
                                str(path), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                               capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError):
            return None
        return "ffmpeg" if r.returncode == 0 and not r.stderr.strip() and len(r.stdout) == w * h else None
    if available("sips"):
        with tempfile.TemporaryDirectory() as tmpdir:
            bmp = Path(tmpdir) / "check.bmp"
            try:
                r = subprocess.run(["sips", "-s", "format", "bmp", str(path), "--out", str(bmp)],
                                   capture_output=True, text=True, timeout=120)
                head = bmp.read_bytes()[:26] if r.returncode == 0 and bmp.is_file() else b""
            except (OSError, subprocess.SubprocessError):
                return None
            if len(head) == 26 and head[:2] == b"BM":
                bw, bh = struct.unpack("<ii", head[18:26])
                return "sips" if (bw, abs(bh)) == (w, h) else None
    return None


def verify_copy(path, fmt, want):
    """Problems with a fresh copy: wrong structure, undecodable, or not the original's oriented dimensions."""
    data = Path(path).read_bytes()
    kind, detail = (mp.jpeg_structure if fmt == "jpeg" else mp.png_structure)(data)
    if kind != "ok":
        return f"the copy is not a clean {fmt} ({kind} {detail})".strip()
    info = jpeg_info(data) if fmt == "jpeg" else png_info(data)
    got = [info.get("w"), info.get("h")]
    if got != list(want):
        return f"the copy is {got[0]}x{got[1]}, the original is {want[0]}x{want[1]} as displayed"
    if info.get("orientation", 1) != 1:
        return "the copy still carries an orientation tag"
    return None


# ---- the index ----
def native_ok(evidence, copy_sha):
    """An operator-recorded native import of exactly these bytes."""
    return (isinstance(evidence, dict) and evidence.get("status") == "native-verified"
            and str(evidence.get("app", "")).strip().lower() in ADOBE_APPS
            and isinstance(evidence.get("app_version"), str) and evidence["app_version"].strip()
            and isinstance(evidence.get("at"), str) and evidence["at"].strip()
            and str(evidence.get("file_sha256", "")).lower() == copy_sha)


def label(copy):
    """adobe-verified only from native evidence for these exact bytes; otherwise decoder-compatible (or unverified)."""
    if any(native_ok(e, copy.get("sha256")) for e in copy.get("native_evidence") or []):
        return ADOBE
    return DECODER if copy.get("decoder") else "unverified"


def live_copy(copy):
    """The recorded copy still exists with its recorded bytes."""
    try:
        return Path(copy["path"]).is_file() and sha256(copy["path"]) == copy["sha256"]
    except (OSError, KeyError):
        return False


def lookup(root, source):
    """The verified working copy recorded for `source` (path), or None. The source's bytes decide, not its name."""
    try:
        digest = sha256(source)
    except OSError:
        return None
    rec = load_index(root)["sources"].get(digest)
    if not rec:
        return None
    name = Path(source).name
    for copy in rec.get("copies") or []:
        if copy.get("for_name") == name and live_copy(copy):
            return dict(copy, label=label(copy), source=str(source), source_sha256=digest, reason=rec.get("reason"),
                        reused=True, converted=False)
    return None


def _write_copy(source, folder, target, fmt, info, rec):
    """Write the copy into `target` through a temporary file in its folder: converted, or the verified bytes of a copy
    already made from the same source bytes. Returns (tool, parameters, tool version, converted, decoder)."""
    donor = next((c for c in rec["copies"] if c.get("format") == fmt and live_copy(c)), None)
    with tempfile.TemporaryDirectory(dir=folder) as tmpdir:
        tmp = Path(tmpdir) / ("copy." + ("jpg" if fmt == "jpeg" else "png"))
        if donor:                       # same source bytes, another name: reuse the verified bytes, no conversion
            shutil.copyfile(donor["path"], tmp)
            tool, params, version = donor["tool"], donor["parameters"], donor.get("tool_version")
            converted = False
        else:
            errors = []
            tool = None
            if info.get("components") == 4 and info.get("icc"):
                if not available("sips"):
                    raise CopyError(f"{source}: a CMYK picture with an embedded ICC profile needs sips (macOS "
                                    "ColorSync) to convert its colours faithfully; no copy was made rather than one "
                                    "with shifted colours")
                converters = ((convert_icc if available("ffmpeg") else convert_sips, "sips"),)
            else:
                converters = ((convert_ffmpeg, "ffmpeg"), (convert_sips, "sips"))
            for converter, needs in converters:
                if not available(needs):
                    continue
                if needs == "sips" and errors and info.get("kind") not in SIPS_ONLY:
                    break               # ffmpeg read it and refused: a more lenient decoder would hide damage
                try:
                    tool, params = converter(source, tmp, fmt, info)
                    problem = verify_copy(tmp, fmt, info["oriented"])
                    if problem:
                        raise CopyError(problem)
                    if not decodes(tmp, info["oriented"]):
                        raise CopyError(f"the copy does not decode cleanly at {info['oriented'][0]}x"
                                        f"{info['oriented'][1]}")
                    break
                except (CopyError, subprocess.SubprocessError, OSError) as e:
                    errors.append(f"{needs}: {e}")
                    tool = None
                    tmp.unlink(missing_ok=True)
            if tool is None:
                raise CopyError(f"{source}: no verified working copy could be made ("
                                + ("; ".join(errors) or "neither ffmpeg nor sips is installed") + ")")
            version = tool_version(tool)
            converted = True
        if not converted and (problem := verify_copy(tmp, fmt, info["oriented"])):
            raise CopyError(f"{source}: {problem}")
        decoder = decodes(tmp, info["oriented"])
        if not decoder:
            raise CopyError(f"{source}: the copy {tool} wrote does not decode")
        if target.exists():
            os.chmod(target, 0o644)
        os.replace(tmp, target)
    return tool, params, version, converted, decoder


def make(root, source, reason=None, hashes=None):
    """A verified working copy for `source`, reusing one when the same bytes were already converted. Returns
    {path, sha256, label, reused, ...}. Raises CopyError when no verified copy can be made; nothing half-made is kept."""
    root = Path(root).resolve()
    source = Path(source)
    try:
        digest = sha256(source)
        info = describe(source)
    except OSError as e:
        raise CopyError(f"{source}: cannot be read ({e})")
    if info.get("kind") is None and source.suffix.lower() not in mp.IMAGE_EXT:
        raise CopyError(f"{source}: not a picture this can convert")
    if "oriented" not in info:
        raise CopyError(f"{source}: its dimensions cannot be read, so a copy could not be checked against it")
    fmt, name = output_format(source.name, info)
    index = load_index(root)
    rec = index["sources"].setdefault(digest, {"copies": []})
    rec.update(source_size=source.stat().st_size, reason=reason or rec.get("reason"),
               orientation=info["orientation"], oriented=info["oriented"], raw=[info["w"], info["h"]],
               icc_profile="present in the source; not carried (sRGB assumed)" if info.get("icc") else None)
    paths = rec.setdefault("source_paths", [])
    if str(source.resolve()) not in paths:
        paths.append(str(source.resolve()))
    folder = meta(root) / DIR / digest[:16]
    target = folder / name
    reused = None
    for copy in rec["copies"]:
        if copy.get("for_name") == name and copy.get("path") == str(target) and live_copy(copy):
            reused = copy
            break
    if reused is None:
        folder.mkdir(parents=True, exist_ok=True)
        try:
            tool, params, version, converted, decoder = _write_copy(source, folder, target, fmt, info, rec)
        except BaseException:
            if not any(folder.iterdir()):
                folder.rmdir()                  # nothing half-made is left behind
            raise
        os.chmod(target, 0o444)
        copy_sha = sha256(target)
        rec["copies"] = [c for c in rec["copies"] if c.get("path") != str(target)]
        reused = dict(path=str(target), sha256=copy_sha, size=target.stat().st_size, format=fmt, for_name=name,
                      tool=tool, tool_version=version, parameters=params, decoder=decoder, made_at=now(),
                      converted=converted, native_evidence=[])
        rec["copies"].append(reused)
        fresh = True
    else:
        fresh = False
    save_index(root, index)
    import intent
    entry = intent.record_lineage(root, reused["path"], source, tool=f"working_copy.py via {reused['tool']}",
                                  parameters=dict(reused["parameters"] or {}, format=fmt, reason=rec.get("reason"),
                                                  orientation=info["orientation"]), hashes=hashes)
    if hashes is not None:
        hashes.save()
    if entry is None:
        raise CopyError(f"{source}: the lineage of its copy could not be recorded")
    return dict(reused, label=label(reused), source=str(source), source_sha256=digest, reason=rec.get("reason"),
                reused=not fresh, converted=fresh and reused.get("converted", False))


def original_of(root, path):
    """The original a working copy was made from (an existing source with the recorded bytes), or None."""
    try:
        want = str(Path(path).resolve())
    except OSError:
        return None
    for digest, rec in load_index(root)["sources"].items():
        if any(c.get("path") == want for c in rec.get("copies") or []):
            for src in rec.get("source_paths") or []:
                try:
                    if sha256(src) == digest:
                        return src
                except OSError:
                    continue
    return None


def attach_native(root, copy_path, evidence):
    """Record an operator's native import evidence for one copy. Refused unless it names this copy's exact bytes."""
    copy_path = str(Path(copy_path).resolve())
    index = load_index(root)
    for rec in index["sources"].values():
        for copy in rec.get("copies") or []:
            if copy.get("path") == copy_path:
                if not live_copy(copy):
                    raise CopyError("the copy changed or is gone since it was made: make it again")
                if not native_ok(evidence, copy["sha256"]):
                    raise CopyError("the evidence must be status native-verified, name the Adobe application and its "
                                    "version, the time, and this copy's SHA-256")
                copy.setdefault("native_evidence", []).append(evidence)
                save_index(root, index)
                return dict(copy, label=label(copy))
    raise CopyError(f"{copy_path} is not a recorded working copy")


# ---- callers: preflight and native builds ----
def convertible(findings):
    return bool(findings) and all(f["id"] in CONVERTIBLE for f in findings)


def resolve(root, path, findings, create=True, hashes=None):
    """For a source whose preflight findings a working copy can fix: the copy record (made when `create`), or None."""
    if not root or not convertible(findings):
        return None
    try:
        with open(path, "rb") as f:
            kind = sniff(f.read(64))
    except OSError:
        return None
    if kind is None and (findings[0]["id"] == "not-an-image" or Path(path).suffix.lower() not in mp.IMAGE_EXT):
        return None                       # not recognisably a picture: a copy would only hide the problem
    found = lookup(root, path)
    if found or not create:
        return found
    return make(root, path, reason=findings[0]["id"], hashes=hashes)


def substitute(root, items, create=True, hashes=None, decode=True):
    """Point picture items whose source is refused at a verified working copy. Returns (items, used): new dicts,
    each keeping `original_path` (and `original_sha256`, `original_src` when they change). Items whose problem a
    copy cannot fix are left as they are, so the caller's preflight still names them."""
    out, used, cache = [], [], {}
    for it in items:
        path = it.get("path")
        if not path or it.get("kind") not in mp.PICTURE_KINDS:
            out.append(it)
            continue
        if path not in cache:
            findings = mp.preflight_file(path, True, decode)
            try:
                cache[path] = resolve(root, path, findings, create, hashes)
            except CopyError as e:
                print(f"[working copy] {e}", file=sys.stderr)
                cache[path] = None
        copy = cache[path]
        if not copy:
            out.append(it)
            continue
        new = dict(it, path=copy["path"], original_path=path, working_copy=copy["label"])
        if Path(copy["path"]).name != Path(path).name and it.get("src") == Path(path).name:
            new.update(src=Path(copy["path"]).name, original_src=it["src"])
        if "source_sha256" in it:
            new.update(source_sha256=copy["sha256"], original_sha256=it["source_sha256"])
        out.append(new)
        used.append(dict(item=it.get("id"), src=it.get("src"), original=path, copy=copy["path"],
                         label=copy["label"], reason=copy.get("reason"), reused=copy.get("reused", True)))
    return out, used


# ---- CLI ----
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("make")
    m.add_argument("files", nargs="+")
    s = sub.add_parser("status")
    s.add_argument("files", nargs="*")
    n = sub.add_parser("native")
    n.add_argument("--copy", required=True)
    n.add_argument("--evidence", required=True, help="JSON: {status: native-verified, app, app_version, at, "
                                                     "file_sha256, ...}")
    for p in (m, s, n):
        p.add_argument("--project", required=True)
        p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    root = Path(a.project).resolve()
    if a.cmd == "native":
        try:
            got = attach_native(root, a.copy, json.loads(Path(a.evidence).read_text()))
        except (CopyError, OSError, ValueError) as e:
            print(f"refused: {e}", file=sys.stderr)
            return 2
        print(json.dumps(got, indent=1) if a.json else f"{got['path']}: {got['label']}")
        return 0
    if a.cmd == "status":
        rows = []
        for digest, rec in load_index(root)["sources"].items():
            for copy in rec.get("copies") or []:
                rows.append(dict(source_sha256=digest, sources=rec.get("source_paths"), copy=copy["path"],
                                 label=label(copy) if live_copy(copy) else "missing-or-changed",
                                 reason=rec.get("reason")))
        if a.files:
            want = set()
            for f in a.files:
                try:
                    want.add(sha256(f))
                except OSError:
                    pass
            rows = [r for r in rows if r["source_sha256"] in want]
        if a.json:
            print(json.dumps(rows, indent=1))
        else:
            for r in rows:
                print(f"{r['label']:20} {r['copy']}  <- {', '.join(r['sources'] or [])} ({r['reason']})")
            print(f"working copies: {len(rows)}")
        return 0
    results, failed = [], 0
    for f in a.files:
        findings = mp.preflight_file(f, True, True)
        if not findings:
            results.append(dict(source=f, status="compatible", note="no working copy needed"))
            continue
        if not convertible(findings):
            failed += 1
            results.append(dict(source=f, status="refused", findings=findings,
                                note="a working copy cannot fix this; fix the source"))
            continue
        try:
            got = resolve(root, f, findings, True)
            if got is None:
                raise CopyError(f"{f}: not a picture this can convert")
            results.append(dict(got, status="reused" if got.get("reused", True) else
                                "made" if got.get("converted") else "copied"))
        except CopyError as e:
            failed += 1
            results.append(dict(source=f, status="failed", error=str(e)))
    if a.json:
        print(json.dumps(results, indent=1))
    else:
        for r in results:
            if r["status"] in ("made", "copied", "reused"):
                print(f"{r['status']:8} {r['label']}: {r['source']} -> {r['path']} ({r['reason']})")
            else:
                print(f"{r['status']:8} {r['source']}: {r.get('error') or r.get('note')}")
    return 2 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
