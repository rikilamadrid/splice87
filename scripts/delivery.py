#!/usr/bin/env python3
"""The delivery package: a finished production is delivered only when its exports AND its publication assets are
complete and verified. Standard library plus ffmpeg/ffprobe; titles render with scripts/motion_render.swift (macOS).

  delivery.py candidates --video EXPORT.mp4 [--plan PLAN.json] [--every 2] [--count 12] [--detections DETS.jsonl]
                         --out DIR [--json]
  delivery.py compose SPEC.json [--out DIR]            one thumbnail or cover option + its safe-area sidecar + previews
  delivery.py sheet OPTION.jpg OPTION.jpg [OPTION.jpg] --out SHEET.jpg      options side by side, full and small
  delivery.py check --project ROOT [--json]             the package in <root>/exports/delivery.json, verified
  delivery.py template --project ROOT                   print a delivery.json to fill in
  delivery.py approve --project ROOT --by NAME --statement "their words" --disclosed "how they were told" [--archive "their words"]
                                                        record the director's final approval of these exact exports

Package (exports/delivery.json, paths relative to the project root):
  {"schema": 1, "kind": "film-editor/delivery-package", "production": "My Film",
   "platforms": ["youtube", "instagram"],
   "master": "exports/My Film master.mov",
   "exports": [{"platform": "youtube", "file": "exports/My Film YT.mp4", "qa": "exports/qa/My Film YT.qa.json"}, ...],
   "youtube_thumbnail": {"file": "exports/thumbnails/Recommended Thumbnail.jpg",
                         "options": ["exports/thumbnails/A.jpg", "exports/thumbnails/B.jpg"],
                         "sources": "exports/thumbnails/source"}            (or {"not_applicable": "why"})
   "reel_cover": {...same...},
   "metadata": {"title": "exports/publication/title.txt", "description": "exports/publication/description.md",
                "credits": "exports/publication/credits.md"},
   "premiere_project": "My Film.prproj",           (or "editable_project": "path/timeline.kdenlive", only where editing/backend.json records kdenlive-mlt
                                                    and a build in .film-editor/independent staged that file)
   "creative_review": {"file": "editing/review-notes.md", "reviewer": "...", "author": "...",
                       "record": "editing/review-record.json",     (bound to the master's sha256: story_review.py)
                       "plan": "editing/plan.json",                (optional: also checks the plan hash at review)
                       "exception": {"reason": "...", "approved_by": "...", "at": "YYYY-MM-DD"}},   (instead of a record)
   "factual_integrity": {"plan": "editing/plan.json", "inventory": "editing/facts-inventory.json"},
                                          (or {"not_applicable": {"reason", "approved_by", "at"}}; fact_check.py)
   "director_acceptance": {"creative_approval": {"approved_by": "...", "at": "YYYY-MM-DD", "statement": "..."},
                           "archival_authorization": {"approved_by": "...", "at": "YYYY-MM-DD", "statement": "..."}},
                                          (optional; see "Four separate facts" below)
   "stage": "definitive"}                                          ("review" for an intermediate review export)

A DEFINITIVE delivery (the default, and what lifecycle approval runs) needs a valid creative review record bound to
the exact master, or a documented exception; missing creative evidence never passes as a finished film. An
intermediate review export (`"stage": "review"`) may leave it out, with a warning.

Four separate facts, never merged into one "pass":
  1. technical validation   exports, QA records, assets, safe areas, project: always blocking.
  2. factual verification   fact_check.py findings: blocking, unless the director authorised archival (4).
  3. creative approval      the director's acceptance of the cut (director_acceptance.creative_approval).
  4. archival authorization the director's word that the approved deliverables may be archived as delivered
                            (director_acceptance.archival_authorization).
With BOTH 3 and 4 recorded, the fact check must still have been run ({plan, inventory}) and the creative review must
still exist, but their findings (fact-check `fail` findings, and sections the independent reviewer failed) become
`open_findings`: carried forward with the package, the lifecycle record and the archive, never converted into
exceptions or passes, and never attributed to the director as factual approvals. Integrity problems of the review
record (stale or wrong export, malformed, reviewer = author) stay blocking.

A FINAL APPROVAL ENDS THE CREATIVE DISCUSSION. `approve` binds the director's words to the SHA-256 of the master and
every export. From then on creative findings on those files (hard requirements unmet or not judged, sections the
reviewer failed) are `accepted_exceptions`: closed, reported as accepted and never as passes. What was found wrong
must have been told to the director first (`--disclosed` says how); a finding that appears later is a problem again.
Changing one byte of an export voids the approval. Runtime caps, technical validation, facts not checked and a stale
review are never closed this way. A requirement recorded for another film of the same project is not applied.

`check` verifies presence, integrity (ffprobe + a full demux for video), dimensions and aspect (YouTube thumbnail
>= 1280x720, 16:9, JPG under 2 MB; Instagram cover 1080x1920), the safe-area sidecar of every asset (key text and
subject inside the 3:4 profile-grid centre crop and clear of the Reel UI; thumbnail text clear of the timestamp),
2 to 3 options with the recommended one among them, editable sources, non-empty title, description and credits
(credits name the music and give a rights assessment), the editable Premiere project, a technical QA record per
export with no failure, and an independent creative review (reviewer differs from author). lifecycle.py refuses
Review -> Approved until it passes.

Exit codes: 0 ok, 2 the package is incomplete or invalid, 1 usage or tool error.
"""
import argparse
import hashlib
import datetime
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCHEMA = 1
KIND = "film-editor/delivery-package"
YT_MIN = (1280, 720)
YT_MAX_BYTES = 2 * 1024 * 1024
REEL = (1080, 1920)
# Instagram: the profile grid shows the 3:4 centre crop (y 240-1680) and, historically, 1:1 (y 420-1500); the Reel
# UI covers about 220 px at the top, 420 px at the bottom (caption, audio) and 140 px on the right (buttons).
# Key text and the subject stay inside all of that: x 60-940, y 240-1500.
REEL_SAFE = (60, 240, 880, 1260)
REEL_GRID_34 = (0, 240, 1080, 1440)
REEL_GRID_11 = (0, 420, 1080, 1080)
# YouTube: keep a 5 % margin, and text clear of the duration stamp at the bottom right.
YT_MARGIN = 0.05
YT_TIMESTAMP = (1 - 0.18, 1 - 0.14, 0.18, 0.14)        # fractions: x, y, w, h
SMALL_YT = [(360, 202), (168, 94)]
MOTION = Path(__file__).resolve().parent / "motion_render.swift"


class DeliveryError(Exception):
    pass


def run(cmd, **kw):
    return subprocess.run([str(c) for c in cmd], capture_output=True, text=True, **kw)


def probe(path):
    r = run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration,format_name",
             "-of", "json", path])
    if r.returncode != 0:
        raise DeliveryError(f"{path}: ffprobe cannot read it ({r.stderr.strip()[-200:]})")
    return json.loads(r.stdout or "{}")


def image_size(path):
    s = [x for x in probe(path).get("streams", []) if x.get("codec_type") == "video"]
    if not s:
        raise DeliveryError(f"{path}: not an image")
    return int(s[0]["width"]), int(s[0]["height"])


# ---------------------------------------------------------------- frame candidates

def gray_frame(video, t, w=320):
    """A downscaled grayscale frame at t as (width, height, bytes)."""
    h = None
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
                        "-vf", f"scale={w}:-2,format=gray", "-f", "rawvideo", "-"], capture_output=True)
    if r.returncode != 0 or not r.stdout:
        return None
    h = len(r.stdout) // w
    return w, h, r.stdout


def sharpness(w, h, px):
    """Variance of the 4-neighbour Laplacian: higher is sharper (the usual focus measure)."""
    vals = []
    for y in range(1, h - 1, 2):
        row = y * w
        for x in range(1, w - 1, 2):
            c = px[row + x]
            vals.append(px[row + x - 1] + px[row + x + 1] + px[row - w + x] + px[row + w + x] - 4 * c)
    if not vals:
        return 0.0
    m = sum(vals) / len(vals)
    return sum((v - m) ** 2 for v in vals) / len(vals)


def exposure(px):
    n = len(px)
    mean = sum(px) / n
    sd = math.sqrt(sum((p - mean) ** 2 for p in px[::7]) / max(1, len(px[::7])))
    return mean, sd


def sample_times(video, plan=None, every=2.0):
    """Times to look at: inside every picture item of the plan (not at its edges), else every `every` seconds."""
    if plan:
        out = []
        for i, v in enumerate(plan.get("video") or []):
            if v.get("role") not in (None, "picture", "panel", "photo") or v.get("kind") == "mov":
                continue
            a, b = float(v["t0"]), float(v["t1"])
            n = max(1, int((b - a) // every))
            for k in range(n):
                out.append((a + (b - a) * (k + 0.5) / n, i))
        return sorted(out)
    dur = float(probe(video).get("format", {}).get("duration") or 0)
    return [(t + every / 2, int(t // every)) for t in [x * every for x in range(int(dur // every))]]


def candidates(video, plan=None, every=2.0, count=12, faces=None):
    """Ranked frames: sharp, well exposed, contrasty, a face when detections say so; at most one per plan item so
    the choice represents the film. faces: optional {item index: face area share}."""
    scored = []
    for t, item in sample_times(video, plan, every):
        g = gray_frame(video, t)
        if not g:
            continue
        w, h, px = g
        sharp = sharpness(w, h, px)
        mean, sd = exposure(px)
        expo = max(0.0, 1 - abs(mean - 120) / 120)
        face = (faces or {}).get(item, 0.0)
        score = math.log1p(sharp) * (0.5 + 0.5 * expo) * (0.6 + min(sd, 64) / 160) * (1 + min(face, 0.2) * 3)
        scored.append({"t": round(t, 3), "item": item, "sharpness": round(sharp, 1), "mean_luma": round(mean, 1),
                       "contrast": round(sd, 1), "face": round(face, 3), "score": round(score, 4)})
    best = {}
    for c in sorted(scored, key=lambda c: -c["score"]):
        if c["item"] not in best:
            best[c["item"]] = c
    ranked = sorted(best.values(), key=lambda c: -c["score"])[:count]
    soft = [c for c in ranked if c["sharpness"] < 0.25 * (ranked[0]["sharpness"] if ranked else 1)]
    for c in ranked:
        c["soft"] = c in soft
    return ranked


def extract(video, t, out):
    r = run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", video, "-frames:v", "1", out])
    if r.returncode != 0:
        raise DeliveryError(f"cannot extract {t} s from {video}: {r.stderr.strip()[-200:]}")
    return out


# ---------------------------------------------------------------- compose

def fit_crop(sw, sh, tw, th, focus=(0.5, 0.5)):
    """The largest crop of the target aspect, centred on focus (fractions), inside the source."""
    aspect = tw / th
    w, h = (sh * aspect, sh) if sw / sh > aspect else (sw, sw / aspect)
    x = min(max(focus[0] * sw - w / 2, 0), sw - w)
    y = min(max(focus[1] * sh - h / 2, 0), sh - h)
    return int(x), int(y), int(w), int(h)


def safe_region(kind, size):
    w, h = size
    if kind == "reel":
        return list(REEL_SAFE)
    m = YT_MARGIN
    return [round(w * m), round(h * m), round(w * (1 - 2 * m)), round(h * (1 - 2 * m))]


def inside(box, region):
    x, y, w, h = box
    rx, ry, rw, rh = region
    return x >= rx - 0.5 and y >= ry - 0.5 and x + w <= rx + rw + 0.5 and y + h <= ry + rh + 0.5


def overlaps(a, b):
    return not (a[0] + a[2] <= b[0] or b[0] + b[2] <= a[0] or a[1] + a[3] <= b[1] or b[1] + b[3] <= a[1])


def safe_problems(kind, size, meta):
    """Problems with an asset's safe-area metadata (sidecar): its text and subject boxes, in pixels."""
    probs = []
    region = safe_region(kind, size)
    boxes = [("text", b) for b in meta.get("text_boxes") or []] + [("subject", b) for b in meta.get("subject_boxes") or []]
    if not meta.get("text_boxes") and not meta.get("no_text"):
        probs.append("no text box recorded (set no_text: true for a deliberately text-free asset)")
    for what, b in boxes:
        if not (isinstance(b, list) and len(b) == 4):
            probs.append(f"{what} box {b!r} is not [x, y, w, h]")
            continue
        if not inside(b, region):
            where = "the 3:4 grid centre crop and the Reel UI safe area" if kind == "reel" else "the 5 % margin"
            probs.append(f"{what} box {b} leaves {where} {region}")
        if kind == "youtube" and what == "text":
            w, h = size
            ts = [YT_TIMESTAMP[0] * w, YT_TIMESTAMP[1] * h, YT_TIMESTAMP[2] * w, YT_TIMESTAMP[3] * h]
            if overlaps(b, ts):
                probs.append(f"text box {b} sits under YouTube's duration stamp")
    return probs


def motion_spec(spec, size, background):
    """A one-frame motion_render.swift spec: the cropped frame, an optional backing shape, the title hierarchy."""
    w, h = size
    layers = [{"type": "image", "image": str(background), "rect": [0, 0, 1, 1]}]
    for r in spec.get("shapes") or []:
        layers.append({"type": "rect", "rect": r["rect"], "color": r.get("color", "#00000080")})
    for t in spec.get("text") or []:
        layers.append({"type": "text", "text": t["text"], "font": t.get("font", "Helvetica-Bold"),
                       "size": t.get("size", 96), "color": t.get("color", "#FFFFFF"), "position": t["position"],
                       "align": t.get("align", "center"), "tracking": t.get("tracking", 0)})
    return {"size": [w, h], "fps": 30, "frames": 1, "background": None, "layers": layers}


def text_boxes(spec, size):
    """Pixel boxes of the text layers as the designer declared them (`box`, fractions of the frame)."""
    w, h = size
    return [[round(t["box"][0] * w), round(t["box"][1] * h), round(t["box"][2] * w), round(t["box"][3] * h)]
            for t in spec.get("text") or [] if t.get("box")]


def compose(spec_path, out_dir=None, renderer=None):
    """Render one option from its spec. Writes the JPG, a sidecar JSON with safe-area metadata, and a preview
    (small sizes for YouTube; grid crops and UI guides for a Reel cover)."""
    spec_path = Path(spec_path)
    spec = json.loads(spec_path.read_text())
    kind = spec["kind"]
    if kind not in ("youtube", "reel"):
        raise DeliveryError("kind must be youtube or reel")
    size = tuple(spec.get("size") or (YT_MIN if kind == "youtube" else REEL))
    out_dir = Path(out_dir or spec_path.parent.parent)
    out = out_dir / f"{spec['name']}.jpg"
    if out.exists():
        raise DeliveryError(f"{out} exists: give each revision a new name (assets are never overwritten)")
    src = (spec_path.parent / spec["frame"]).resolve() if not Path(spec["frame"]).is_absolute() else Path(spec["frame"])
    sw, sh = image_size(src)
    x, y, cw, ch = fit_crop(sw, sh, *size, tuple(spec.get("focus", (0.5, 0.5))))
    with tempfile.TemporaryDirectory(prefix="fe-compose-") as td:
        bg = Path(td) / "frame.png"
        vf = f"crop={cw}:{ch}:{x}:{y},scale={size[0]}:{size[1]}:flags=lanczos"
        if spec.get("grade"):
            vf += "," + spec["grade"]                       # an ffmpeg filter, e.g. eq=contrast=1.08:saturation=0.95
        r = run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src, "-vf", vf, bg])
        if r.returncode != 0:
            raise DeliveryError(f"cannot crop {src}: {r.stderr.strip()[-200:]}")
        composed = bg
        if spec.get("text") or spec.get("shapes"):
            ms = Path(td) / "title.json"
            ms.write_text(json.dumps(motion_spec(spec, size, bg)))
            composed = (renderer or render_still)(ms, Path(td))
        q = 2
        while True:
            r = run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", composed, "-q:v", str(q), out])
            if r.returncode != 0:
                raise DeliveryError(f"cannot write {out}: {r.stderr.strip()[-200:]}")
            if kind != "youtube" or out.stat().st_size < YT_MAX_BYTES or q >= 10:
                break
            q += 2
    meta = {"asset": out.name, "kind": kind, "size": list(size), "frame": str(spec["frame"]),
            "frame_time": spec.get("frame_time"), "crop_px": [x, y, cw, ch],
            "text_boxes": text_boxes(spec, size), "subject_boxes": spec.get("subject_boxes_px") or [],
            "no_text": not spec.get("text"), "safe_region": safe_region(kind, size),
            "spec": str(spec_path)}
    meta["problems"] = safe_problems(kind, size, meta)
    Path(f"{out}.json").write_text(json.dumps(meta, indent=1) + "\n")
    preview(out, kind, size, out_dir / f"{spec['name']} preview.jpg")
    return out, meta


def render_still(motion_json, workdir):
    if not shutil.which("swift") or sys.platform != "darwin":
        raise DeliveryError("titles render with motion_render.swift (macOS + Swift); on this machine give a "
                            "pre-rendered title PNG as an image layer instead")
    r = run(["swift", MOTION, motion_json, "--png", workdir, "--still", "0"], timeout=600)
    if r.returncode != 0:
        raise DeliveryError(f"motion_render.swift failed: {r.stderr.strip()[-300:]}")
    return Path(workdir) / "still_0000.png"


def preview(asset, kind, size, out):
    """YouTube: the asset with its 360x202 and 168x94 versions. Reel: the cover with safe-area guides, beside its
    3:4 and 1:1 grid crops."""
    if kind == "youtube":
        (a, b), (c, d) = SMALL_YT
        half = size[1] // 2
        fc = (f"[0]split=3[f][s][m];[s]scale={a}:{b}[s1];[m]scale={c}:{d}[m1];"
              f"[s1]pad={max(a, 2 * half)}:{half}:10:10:gray[s2];[m1]pad={max(a, 2 * half)}:{half}:10:10:gray[m2];"
              f"[s2][m2]vstack=2[sm];[f][sm]hstack=2")
    else:
        x, y, w, h = REEL_SAFE
        _, gy, _, gh = REEL_GRID_34
        _, oy, _, oh = REEL_GRID_11
        fc = (f"[0]split=3[g][c34][c11];"
              f"[g]drawbox=x=0:y={gy}:w=1080:h={gh}:color=yellow@0.9:t=4,"
              f"drawbox=x=0:y={oy}:w=1080:h={oh}:color=cyan@0.9:t=4,"
              f"drawbox=x={x}:y={y}:w={w}:h={h}:color=red@0.9:t=4[guides];"
              f"[c34]crop=1080:{gh}:0:{gy},scale=540:720,pad=540:1920:0:0:gray[p34];"
              f"[c11]crop=1080:{oh}:0:{oy},scale=540:540,pad=540:1920:0:0:gray[p11];"
              f"[guides][p34][p11]hstack=3")
    r = run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", asset, "-filter_complex", fc, "-q:v", "3", out])
    if r.returncode != 0:
        raise DeliveryError(f"cannot write the preview {out}: {r.stderr.strip()[-300:]}")
    return out


def sheet(options, out, height=360):
    """2-3 options side by side, each at `height` and at a small size beneath."""
    if not 2 <= len(options) <= 3:
        raise DeliveryError("a contact sheet shows 2 or 3 options")
    inputs = []
    for o in options:
        inputs += ["-i", o]
    n = len(options)
    parts = "".join(f"[{i}]scale=-2:{height},pad=iw+20:ih+20:10:10:white[o{i}];" for i in range(n))
    fc = parts + "".join(f"[o{i}]" for i in range(n)) + f"hstack={n}"
    r = run(["ffmpeg", "-nostdin", "-v", "error", "-y", *inputs, "-filter_complex", fc, "-q:v", "3", out])
    if r.returncode != 0:
        raise DeliveryError(f"cannot write the sheet: {r.stderr.strip()[-300:]}")
    return out


# ---------------------------------------------------------------- the package check

def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def template(root):
    name = Path(root).name
    return {"schema": SCHEMA, "kind": KIND, "production": name, "platforms": ["youtube", "instagram"],
            "master": f"exports/{name} master.mov",
            "exports": [{"platform": "youtube", "file": f"exports/{name} YT.mp4", "qa": f"exports/qa/{name} YT.qa.json"},
                        {"platform": "instagram", "file": f"exports/{name} Reel.mp4", "qa": f"exports/qa/{name} Reel.qa.json"}],
            "youtube_thumbnail": {"file": "exports/thumbnails/Recommended Thumbnail.jpg",
                                  "options": ["exports/thumbnails/A.jpg", "exports/thumbnails/B.jpg", "exports/thumbnails/C.jpg"],
                                  "sources": "exports/thumbnails/source"},
            "reel_cover": {"file": "exports/thumbnails/Recommended Cover.jpg",
                           "options": ["exports/thumbnails/Cover A.jpg", "exports/thumbnails/Cover B.jpg"],
                           "sources": "exports/thumbnails/source"},
            "metadata": {"title": "exports/publication/title.txt", "description": "exports/publication/description.md",
                         "credits": "exports/publication/credits.md"},
            "premiere_project": f"{name}.prproj",
            "creative_review": {"file": "editing/review-notes.md", "reviewer": "", "author": "",
                                "record": "editing/review-record.json"},
            "factual_integrity": {"plan": "editing/plan.json", "inventory": "editing/facts-inventory.json"},
            "review_gate": True, "stage": "definitive"}


STAGES = ("review", "definitive")



def _recorded_backend(root):
    """(backend, why): the editor recorded for this production by backend_plan.py select, else (None, the reason)."""
    try:
        import backend_plan
        choice = backend_plan.read_choice(root)
    except Exception as e:                                   # noqa: BLE001  PlanError and import errors: no backend known
        return None, str(e)
    return (choice["backend"], None) if choice else (None, "nothing recorded")


def _inside(path, folder):
    """True when `path` really lies under `folder` (symlinks resolved on both)."""
    try:
        Path(path).resolve().relative_to(Path(folder).resolve())
        return True
    except (OSError, ValueError, RuntimeError):
        return False


def _editable_problem(root, ep, master):
    """Why `ep` is not the Kdenlive project of the build that made THIS package's master, or None.
    * a regular file (never a link or folder) named .kdenlive with an <mlt> root;
    * the staged project of a build result under .film-editor/independent/artifacts (result files anywhere else, and the
      pointer files beside them, are not read: a planted one cannot vouch for it), no symlink out of that folder;
    * of the result whose rendered or mastered output is the package's master (same sha256), not another version's;
    * with a timeline: a playlist with at least one clip, and every clip's file is a media file of the production or lies
      in that build's own folder (conformed segments)."""
    import xml.etree.ElementTree as ET
    root = Path(root)
    if ep.suffix.lower() != ".kdenlive":
        return f"{ep.name} is not a .kdenlive project"
    if ep.is_symlink() or not ep.is_file():
        return f"{ep.name} is not a regular file"
    try:
        tree = ET.parse(ep).getroot()
    except (ET.ParseError, OSError) as e:
        return f"{ep.name} is not readable MLT XML ({e})"
    if tree.tag != "mlt":
        return f"{ep.name} is not an MLT project (root element <{tree.tag}>)"
    if master is None or not Path(master).is_file():
        return f"{ep.name}: the package's master is missing, so no build can be matched to it"
    artifacts = root / ".film-editor" / "independent" / "artifacts"
    master_sha = sha(Path(master))
    owner = None
    for found in sorted(artifacts.glob("*/*.result.json")) if artifacts.is_dir() else []:
        if found.is_symlink() or not _inside(found, artifacts):
            continue
        try:
            result = json.loads(found.read_text())
        except (OSError, ValueError):
            continue
        folder = found.parent
        render = result.get("render") or {}
        outputs = [Path(x) for x in (render.get("output"), render.get("unmastered")) if isinstance(x, str)]
        made = any(o.is_file() and not o.is_symlink() and _inside(o, folder) and sha(o) == master_sha for o in outputs)
        staged = [Path(x) for x in (result.get("stage") or {}).get("artifacts") or [] if isinstance(x, str)]
        if made and any(x.resolve() == ep.resolve() and _inside(x, folder) for x in staged):
            owner = (found, result, folder)
            break
    if owner is None:
        return (f"{ep.name} is not the project of the recorded build that rendered this package's master "
                "(.film-editor/independent/artifacts)")
    found, result, folder = owner
    media = set()
    try:
        production = json.loads((root / "editing" / "production.json").read_text())
        media = {(root / m["file"]).resolve() for m in production.get("media", []) if isinstance(m, dict) and m.get("file")}
    except (OSError, ValueError):
        pass
    resources = {}
    for node in list(tree.iter("producer")) + list(tree.iter("chain")):
        res = next((p.text for p in node.findall("property") if p.get("name") == "resource"), None)
        if node.get("id") and res:
            resources[node.get("id")] = Path(res)
    clips = [n for pl in tree.iter("playlist") if (pl.get("id") or "").startswith("playlist") for n in pl if n.tag == "entry"]
    if not clips:
        return f"{ep.name} has no clip on any timeline playlist (an empty project)"
    for entry in clips:
        res = resources.get(entry.get("producer"))
        if res is None or not (res.resolve() in media or _inside(res, folder)):
            return (f"{ep.name} places a file that is neither a media file of editing/production.json nor part of its build: "
                    f"{res or entry.get('producer')}")
    return None


def check(root, package=None, *, _approving=False):
    """Everything the package lacks or gets wrong. Returns a report with ok, problems and what was verified."""
    root = Path(root)
    pkg_path = Path(package) if package else root / "exports" / "delivery.json"
    problems, verified = [], []
    try:
        pkg = json.loads(pkg_path.read_text())
    except (OSError, ValueError) as e:
        return {"ok": False, "problems": [f"no readable delivery package at {pkg_path} ({e}); start from `delivery.py template`"],
                "verified": []}
    if pkg.get("schema") != SCHEMA or pkg.get("kind") != KIND:
        problems.append(f"{pkg_path}: schema {SCHEMA}, kind {KIND!r} expected")
    platforms = set(pkg.get("platforms") or [])
    if not platforms:
        problems.append("platforms: name at least one (youtube, instagram)")

    def path(rel, what):
        if not rel or not isinstance(rel, str):
            problems.append(f"{what}: not given")
            return None
        p = (root / rel) if not Path(rel).is_absolute() else Path(rel)
        try:
            real = p.resolve()
            real_root = root.resolve()
        except (OSError, RuntimeError):
            problems.append(f"{what}: {rel} cannot be resolved")
            return None
        if real != real_root and not real.is_relative_to(real_root):    # absolute, `..` or a symlink leaving the project
            problems.append(f"{what}: {rel} resolves outside the project folder")
            return None
        p = real
        if not p.exists():
            problems.append(f"{what}: {rel} does not exist")
            return None
        if p.is_file() and p.stat().st_size == 0:
            problems.append(f"{what}: {rel} is empty")
            return None
        return p

    def video(rel, what):
        p = path(rel, what)
        if not p:
            return None
        try:
            info = probe(p)
        except DeliveryError as e:
            problems.append(f"{what}: {e}")
            return None
        if not any(s.get("codec_type") == "video" for s in info.get("streams", [])) or not float(info.get("format", {}).get("duration") or 0):
            problems.append(f"{what}: {rel} has no video stream or no duration")
            return None
        r = run(["ffmpeg", "-nostdin", "-v", "error", "-i", p, "-map", "0", "-c", "copy", "-f", "null", "-"])
        if r.returncode != 0 or r.stderr.strip():
            problems.append(f"{what}: {rel} does not demux cleanly ({r.stderr.strip()[-160:]})")
            return None
        verified.append(f"{what}: {rel}")
        return info

    master_info = video(pkg.get("master"), "final master")
    master_duration = float((master_info or {}).get("format", {}).get("duration") or 0)
    artifact_durations = {"film": [(pkg.get("master"), master_duration)]}
    exports = pkg.get("exports") or []
    for entry in exports:
        if entry.get("platform") not in platforms:
            # Keep undeclared files visible to the cap gate. An omitted platform cannot bypass its cap.
            artifact_durations.setdefault(f"edition:{entry.get('platform')}", []).append((entry.get("file"), None))
    for plat in sorted(platforms):
        edition = artifact_durations.setdefault(f"edition:{plat}", [])
        ex = [e for e in exports if e.get("platform") == plat]
        if not ex:
            problems.append(f"no platform export for {plat}")
        for e in ex:
            info = video(e.get("file"), f"{plat} export")
            edition.append((e.get("file"), float(info["format"]["duration"]) if info else None))
            if not info:
                continue
            q = path(e.get("qa"), f"{plat} export technical QA")
            if q:
                try:
                    qa = json.loads(q.read_text())
                except ValueError:
                    problems.append(f"{plat} technical QA {e.get('qa')} is not JSON")
                    continue
                fails = [r for r in qa.get("results", []) if r.get("level") == "FAIL"]
                failed = [r.get("check", "?") for r in fails] + (["loudness"] if qa.get("loudness_ok") is False else []) \
                    + (["true peak"] if qa.get("true_peak_ok") is False else [])
                if failed:
                    problems.append(f"{plat} technical QA fails: " + ", ".join(failed))
                elif not qa.get("results") and "loudness_ok" not in qa:
                    problems.append(f"{plat} technical QA {e.get('qa')} records no checks")
                else:
                    recorded = qa.get("sha256")
                    if recorded and recorded != sha(root / e["file"]):
                        problems.append(f"{plat} technical QA {e.get('qa')} was measured on a different file "
                                        f"(SHA-256 of {e.get('file')} differs): export again")
                        continue
                    verified.append(f"{plat} technical QA: no failure" + (", SHA-256 matches" if recorded else ""))

    def asset(key, kind, needed):
        a = pkg.get(key)
        if not needed:
            return
        if not isinstance(a, dict):
            problems.append(f"{key}: required for {'YouTube' if kind == 'youtube' else 'Instagram'} "
                            "(or {\"not_applicable\": \"why\"})")
            return
        if a.get("not_applicable"):
            verified.append(f"{key}: not applicable ({a['not_applicable']})")
            return
        p = path(a.get("file"), key)
        opts = [path(o, f"{key} option") for o in a.get("options") or []]
        if not 2 <= len(a.get("options") or []) <= 3:
            problems.append(f"{key}: give 2 or 3 options (has {len(a.get('options') or [])})")
        src = path(a.get("sources"), f"{key} editable sources")
        if src is not None and (not src.is_dir() or not any(src.iterdir())):
            problems.append(f"{key}: editable sources {a.get('sources')} is not a folder with the specs")
        if not p:
            return
        if p.suffix.lower() not in (".jpg", ".jpeg", ".png"):
            problems.append(f"{key}: {p.name} must be JPG or PNG")
        try:
            w, h = image_size(p)
        except DeliveryError as e:
            problems.append(f"{key}: {e}")
            return
        if kind == "youtube":
            if w < YT_MIN[0] or h < YT_MIN[1] or abs(w / h - 16 / 9) > 0.01:
                problems.append(f"{key}: {w}x{h}; needs at least 1280x720 at 16:9")
            if p.stat().st_size >= YT_MAX_BYTES:
                problems.append(f"{key}: {p.stat().st_size / 1e6:.1f} MB; YouTube accepts under 2 MB")
        elif (w, h) != REEL:
            problems.append(f"{key}: {w}x{h}; needs 1080x1920 (9:16)")
        if opts and all(opts) and sha(p) not in {sha(o) for o in opts}:
            problems.append(f"{key}: the recommended file is none of the options")
        side = Path(f"{p}.json")
        source_side = next((Path(f"{o}.json") for o in opts if o and sha(o) == sha(p) and Path(f"{o}.json").is_file()), None)
        side = side if side.is_file() else source_side
        if not side:
            problems.append(f"{key}: no safe-area sidecar ({p.name}.json, written by delivery.py compose)")
            return
        try:
            meta = json.loads(side.read_text())
        except ValueError as e:
            problems.append(f"{key}: the safe-area sidecar {side.name} is not JSON ({e})")
            return
        sp = safe_problems(kind, (w, h), meta)
        problems.extend(f"{key}: {s}" for s in sp)
        if not sp:
            verified.append(f"{key}: {w}x{h}, safe areas kept")

    asset("youtube_thumbnail", "youtube", "youtube" in platforms)
    asset("reel_cover", "reel", "instagram" in platforms)
    md = pkg.get("metadata") or {}
    for k in ("title", "description", "credits"):
        p = path(md.get(k), f"publication {k}")
        if p and not p.read_text(errors="replace").strip():
            problems.append(f"publication {k}: {md.get(k)} is empty")
        elif p and k == "credits":
            text = p.read_text(errors="replace").lower()
            if "music" not in text or "rights" not in text:
                problems.append("publication credits: name the music and give a rights assessment (headings Music, Rights)")
            else:
                verified.append("music credits and rights assessment")
    if pkg.get("premiere_project") is None and pkg.get("editable_project") is not None:
        # an independent-route production (Kdenlive/MLT): its editable project is the .kdenlive the build wrote. Only a
        # production whose recorded backend is kdenlive-mlt may use it; a Premiere production always needs its .prproj.
        backend, why = _recorded_backend(root)
        if backend != "kdenlive-mlt":
            problems.append("editable project: only a production built on kdenlive-mlt (editing/backend.json, from "
                            "backend_plan.py select) may deliver a .kdenlive; "
                            + (f"the recorded backend is {backend}, " if backend else f"no backend is recorded ({why}), ")
                            + "so a Premiere production needs premiere_project (its .prproj)")
        else:
            ep = path(pkg.get("editable_project"), "editable project")
            if ep:
                master_rel = pkg.get("master")
                master_path = (root / master_rel) if isinstance(master_rel, str) else None
                bad = _editable_problem(root, ep, master_path)
                if bad:
                    problems.append(f"editable project: {bad}")
                else:
                    verified.append(f"editable project: {pkg['editable_project']}")
    else:
        pj = path(pkg.get("premiere_project"), "editable Premiere project")
        if pj and pj.suffix != ".prproj":
            problems.append(f"editable Premiere project: {pj.name} is not a .prproj")
    cr = pkg.get("creative_review")
    cr = cr if isinstance(cr, dict) else {}
    if path(cr.get("file"), "independent creative review"):
        if not (cr.get("reviewer") or "").strip() or not (cr.get("author") or "").strip():
            problems.append("independent creative review: name the reviewer and the author")
        elif cr["reviewer"].strip().casefold() == cr["author"].strip().casefold():
            problems.append("independent creative review: the reviewer must not be the author")
        else:
            verified.append(f"independent creative review by {cr['reviewer']}")
    stage = pkg.get("stage", "definitive")
    exceptions, open_findings, accepted = [], [], []
    acceptance, acceptance_problems = director_acceptance(pkg.get("director_acceptance"))
    problems += acceptance_problems
    archival_ok = bool(acceptance.get("creative_approval") and acceptance.get("archival_authorization"))
    bound, known = approval_binding(root, pkg, acceptance.get("creative_approval"), problems)

    def settle(facet, key, finding):
        """Under a bound final approval a creative finding is closed as accepted, if it is the very finding (facet, ID and
        text) that existed when the director approved. Another fault under the same ID is a new one."""
        if not _approving and finding_digest(facet, key, finding) not in known:
            problems.append(f"{finding} (found after the approval or never told to the director: tell them, then run "
                            "delivery.py approve again)")
        else:
            accepted.append({"facet": facet, "id": key, "finding": finding})
    if stage not in STAGES:
        problems.append(f"stage {stage!r}: use one of {', '.join(STAGES)}")
    if not cr.get("record"):
        waiver = cr.get("exception")
        if stage == "review":
            verified.append("WARNING: an intermediate review export: the creative review is not bound to it "
                            "(no creative_review.record); a definitive delivery needs one")
        elif waiver is not None:
            if not (isinstance(waiver, dict) and all(isinstance(waiver.get(k), str) and waiver[k].strip()
                                                     for k in ("reason", "approved_by", "at"))):
                problems.append("creative review exception: give a reason, who approved it (approved_by) and when (at)")
            else:
                try:
                    datetime.date.fromisoformat(waiver["at"])
                except ValueError:
                    problems.append("creative review exception: `at` must be a date (YYYY-MM-DD)")
                exceptions.append(dict(waiver, what="creative review"))
                verified.append(f"WARNING: the creative review is waived by {waiver['approved_by']} on {waiver['at']}: "
                                f"{waiver['reason']} (recorded as an exception, not a pass)")
        else:
            problems.append("a definitive delivery needs a creative review bound to the delivered master "
                            "(creative_review.record, from story_review.py review-init), or a documented exception "
                            "(creative_review.exception: reason, approved_by, at); missing creative evidence is "
                            "not an approved finished film")
    verified_review = None
    if cr.get("record"):                       # a dated review record bound to the exact master (story_review.py)
        rec_path, master = path(cr["record"], "creative review record"), path(pkg.get("master"), "final master")
        if rec_path and master:
            import story_review
            try:
                rec = json.loads(rec_path.read_text())
            except ValueError:
                rec = None
                problems.append("creative review record: not valid JSON")
            if rec is not None:
                plan_rel = cr.get("plan")                         # optional: also checks the plan hash recorded at review
                plan_file = path(plan_rel, "creative review plan") if plan_rel else None
                found = story_review.review_check(rec, master, plan_file)
                creative = [x for x in found if ": the reviewer failed it: " in x]
                if not found or (bound and len(creative) == len(found)):     # the record is sound: a failed section does not void its other verdicts
                    verified_review = rec
                if bound and creative:
                    for x in creative:
                        settle("creative review", x.partition(":")[0], f"creative review record: {x}")
                    found = [x for x in found if x not in creative]
                elif archival_ok and creative:      # creative findings the director accepted stay open, not passed
                    open_findings += [{"facet": "creative review", "finding": x} for x in creative]
                    found = [x for x in found if x not in creative]
                problems += [f"creative review record: {x}" for x in found]
                if not found and not creative:
                    verified.append("creative review record bound to the final master (sha256)")
    # factual integrity: what the film claims must agree with its evidence (fact_check.py)
    fi = pkg.get("factual_integrity")
    if stage == "definitive" or fi is not None:
        if not isinstance(fi, dict):
            if stage == "definitive":
                problems.append("a definitive delivery needs factual_integrity: {plan, inventory} (checked by "
                                "fact_check.py) or factual_integrity.not_applicable with a reason, approved_by and at")
        elif fi.get("not_applicable") is not None:
            na = fi["not_applicable"]
            if isinstance(na, dict) and all(isinstance(na.get(k), str) and na[k].strip() for k in ("reason", "approved_by", "at")):
                exceptions.append(dict(na, what="factual integrity"))
                verified.append(f"WARNING: factual integrity not applicable, declared by {na['approved_by']}: {na['reason']}")
            else:
                problems.append("factual_integrity.not_applicable: give a reason, approved_by and at")
        else:
            plan_f, inv_f = path(fi.get("plan"), "factual integrity plan"), path(fi.get("inventory"), "factual integrity inventory")
            if plan_f and inv_f:
                import fact_check
                try:
                    rep = fact_check.check(json.loads(plan_f.read_text()), json.loads(inv_f.read_text()), stage)
                except (OSError, ValueError) as e:
                    rep = None
                    problems.append(f"factual integrity: cannot read the plan or inventory ({e})")
                if rep:
                    failing = [x for x in rep["findings"] if x["severity"] == "fail"]
                    if archival_ok:                 # preserved transparently as open findings, never as approvals
                        open_findings += [{"facet": "factual verification", "class": x["class"], "code": x["code"],
                                           "item": x.get("item"), "finding": x["message"]} for x in failing]
                    else:
                        problems += [f"factual integrity [{x['class']}] {x['code']}: {x['message']}" for x in failing]
                    exceptions += [dict(x, what="factual integrity") for x in rep["exceptions"]]
                    kinds = {c: sum(1 for x in rep["findings"] if x["class"] == c) for c in
                             ("contradiction", "unresolved", "illustrative", "exception")}
                    verified.append("factual integrity checked: " + ", ".join(f"{n} {c}" for c, n in kinds.items()))
    # director intent: the director's hard requirements (intent.py ledger in editing/brief.json) hold in the cut
    problems_di, verified_di, unmet = director_intent_gate(
        Path(root), pkg.get("director_intent"), stage, path, verified_review, master_duration, artifact_durations,
        film=pkg.get("production")
    )
    problems += problems_di
    for r in unmet:
        if bound:
            settle("director requirement", r["id"], r["finding"])
        else:
            problems.append(r["finding"])
    verified += verified_di
    for file_, finding_, measured_ in review_gate_findings(root, pkg):
        if stage != "definitive" or not pkg.get("review_gate"):      # a package written before the gate was required
            verified.append(f"note: {finding_}")
        elif bound and not measured_:                # a technical refusal is not the director's to settle
            settle("review gate", f"review-gate:{file_}", finding_)
        else:
            problems.append(finding_)
    if accepted:
        verified.append(f"{len(accepted)} creative finding(s) accepted by {acceptance['creative_approval']['approved_by']} "
                        "on these exact exports: closed, not pending and not passes")
    if open_findings:
        verified.append(f"WARNING: {len(open_findings)} open finding(s) carried forward under the director's archival "
                        "authorization (not passes, not exceptions)")
    for k in ("creative_approval", "archival_authorization"):
        if acceptance.get(k):
            verified.append(f"{k.replace('_', ' ')}: {acceptance[k]['approved_by']} on {acceptance[k]['at']}")
    return {"ok": not problems, "problems": problems, "verified": verified, "package": str(pkg_path),
            "stage": stage, "exceptions": exceptions, "open_findings": open_findings, "accepted_exceptions": accepted,
            "director_acceptance": acceptance,
            "facets": {"technical_validation": "blocking", "factual_verification":
                       ("open findings carried forward" if any(f["facet"] == "factual verification" for f in open_findings)
                        else "no open findings"),
                       "creative_approval": bool(acceptance.get("creative_approval")),
                       "archival_authorization": bool(acceptance.get("archival_authorization"))}}


def director_acceptance(block):
    """The director's creative approval and archival authorization: two separate, signed, dated statements."""
    if block is None:
        return {}, []
    if not isinstance(block, dict):
        return {}, ["director_acceptance: an object with creative_approval and/or archival_authorization"]
    out, problems = {}, []
    for k in ("creative_approval", "archival_authorization"):
        v = block.get(k)
        if v is None:
            continue
        if not (isinstance(v, dict) and all(isinstance(v.get(f), str) and v[f].strip()
                                            for f in ("approved_by", "at", "statement"))):
            problems.append(f"director_acceptance.{k}: give approved_by, at (YYYY-MM-DD) and the director's statement")
            continue
        try:
            datetime.date.fromisoformat(v["at"])
        except ValueError:
            problems.append(f"director_acceptance.{k}: `at` must be a date (YYYY-MM-DD)")
            continue
        out[k] = {f: v[f].strip() for f in ("approved_by", "at", "statement")}
        if k == "creative_approval" and v.get("exports") is not None:
            if not (isinstance(v["exports"], dict) and isinstance(v.get("known_findings"), list)
                    and isinstance(v.get("disclosed"), str) and v["disclosed"].strip()):
                problems.append("director_acceptance.creative_approval: write the binding with delivery.py approve")
                continue
            out[k].update({f: v[f] for f in ("exports", "known_findings", "disclosed")})
    unknown = sorted(set(block) - {"creative_approval", "archival_authorization"})
    if unknown:
        problems.append(f"director_acceptance: unknown key(s) {', '.join(unknown)}")
    return out, problems


GATE_TECHNICAL = ("technical:", "not measured", "audio not measured", "picture not examined")


def finding_digest(facet, key, finding):
    return hashlib.sha256(f"{facet}|{key}|{finding}".encode()).hexdigest()[:16]


def review_gate_findings(root, pkg):
    """(file, finding, technical?) for exports that review_gate.py never passed. The gate existed for a whole production
    and nobody ran it."""
    import review_gate
    out = []
    for f in dict.fromkeys(e.get("file") for e in pkg.get("exports") or [] if isinstance(e, dict)):
        if not isinstance(f, str) or not (root / f).is_file():
            continue
        digest, seen = sha(root / f), []
        for kind in ("final", "cut"):
            try:
                seen.append(json.loads(review_gate.gate_record_path(root, digest, kind).read_text()))
            except (OSError, ValueError):
                pass
        if not seen:
            out.append((f, f"review gate: never ran on {f} (review_gate.py check --kind final)", False))
        elif all(r.get("verdict") != "PASS" for r in seen):
            points = list(dict.fromkeys(str(x) for r in seen for x in r.get("missing", []))) or ["refused, no reason recorded"]
            out += [(f, f"review gate: {f} was refused: {x}", x.startswith(GATE_TECHNICAL)) for x in points]
    return out


def delivered_files(pkg):
    return list(dict.fromkeys(f for f in [pkg.get("master"), *(e.get("file") for e in pkg.get("exports") or [])]
                              if isinstance(f, str) and f))


def approval_binding(root, pkg, approval, problems):
    """(bound, digests of the known findings): whether the final approval covers exactly the files of this package."""
    if not approval or "exports" not in approval:
        return False, set()
    files = delivered_files(pkg)
    stale = [f for f in files if not (root / f).is_file() or approval["exports"].get(f) != sha(root / f)]
    if stale:
        problems.append(f"the director approved other files than these: {', '.join(stale)} changed since the approval "
                        "(their approval does not carry over to a new export)")
        return False, set()
    return True, {str(x) for x in approval["known_findings"]}


def approve(root, by, statement, disclosed, archive=None, at=None):
    """Record the director's final approval of the exact files in exports/delivery.json. Refuses while anything the
    director cannot settle (technical, factual, a stale review) is missing, so there is one question, not several."""
    root = Path(root)
    pkg_path = root / "exports" / "delivery.json"
    pkg = json.loads(pkg_path.read_text())
    if not all((x or "").strip() for x in (by, statement, disclosed)):
        raise DeliveryError("approve needs --by, --statement (their words) and --disclosed (how they were told the findings)")
    day = at or datetime.date.today().isoformat()
    block = {"creative_approval": {"approved_by": by.strip(), "at": day, "statement": statement.strip(),
                                   "disclosed": disclosed.strip(), "known_findings": [],
                                   "exports": {f: sha(root / f) for f in delivered_files(pkg) if (root / f).is_file()}}}
    if archive:
        block["archival_authorization"] = {"approved_by": by.strip(), "at": day, "statement": archive.strip()}
    elif (pkg.get("director_acceptance") or {}).get("archival_authorization"):
        block["archival_authorization"] = pkg["director_acceptance"]["archival_authorization"]
    new = {**pkg, "director_acceptance": block}
    fd, tmp = tempfile.mkstemp(dir=pkg_path.parent, prefix=".delivery-", suffix=".json")
    os.close(fd)
    try:
        Path(tmp).write_text(json.dumps(new, indent=1, ensure_ascii=False) + "\n")
        report = check(root, tmp, _approving=True)
        if report["ok"]:
            block["creative_approval"]["known_findings"] = sorted(
                {finding_digest(x["facet"], x["id"], x["finding"]) for x in report["accepted_exceptions"]})
            Path(tmp).write_text(json.dumps(new, indent=1, ensure_ascii=False) + "\n")
            os.replace(tmp, pkg_path)
        return report
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def duration_cap_evidence(items, artifact_durations):
    import intent

    problems, verified = [], []
    for item in items:
        maximum = item["target"]["max_duration_seconds"]
        scope = item.get("scope") or "film"
        label = f"director requirement {item['id']} ({scope} runtime cap)"
        if (item.get("malformed") or item["kind"] != "format" or item["strength"] != "hard"
                or not intent.duration_scope(scope) or type(maximum) not in (int, float)
                or not 0 < maximum < float("inf")):
            problems.append(f"{label}: invalid hard runtime cap in the brief")
            continue
        if scope not in artifact_durations:
            continue  # a separately packaged edition is checked when that edition is delivered
        artifacts = artifact_durations[scope]
        if not artifacts or any(not duration or not 0 < duration < float("inf") for _, duration in artifacts):
            problems.append(f"{label}: actual duration was not measured for every applicable file. Check the package platforms and exports")
            continue
        for file, duration in artifacts:
            message = f"{label}: {file} measured {duration:.12g} s (maximum {maximum:.12g} s)"
            if duration > maximum:
                problems.append(message)
            else:
                verified.append(message)
    return problems, verified


def director_intent_gate(root, di, stage, path, verified_review=None, export_duration=None, artifact_durations=None,
                         film=None):
    """(problems, verified, unmet). `unmet` are the hard creative requirements of this film that are violated or, at the
    definitive stage, unverified: they block delivery unless a bound final approval closes them."""
    import intent
    try:
        everything = intent.load_items(root)
        items = [i for i in everything if intent.applies_to(i, film)]
    except Exception as e:  # noqa: BLE001 - an unreadable brief is a problem to report, not to skip
        return [f"director intent: the brief cannot be read ({e})"], [], []
    others = [i["id"] for i in everything if i not in items]
    cap_problems, cap_verified = duration_cap_evidence([i for i in items if intent.duration_cap(i)],
                                                       artifact_durations or {})
    if others:
        cap_verified = [f"{len(others)} requirement(s) of the project do not apply to {film}: {', '.join(others)}", *cap_verified]
    items = [i for i in items if not intent.duration_cap(i)]
    hard = [i for i in items if i["strength"] == "hard"]
    if not items:
        return cap_problems, cap_verified, []
    if not isinstance(di, dict):
        if stage == "definitive" and hard:
            return cap_problems + [f"the brief holds {len(hard)} hard director requirement(s): a definitive delivery needs "
                                   "director_intent: {plan | production [, sources, readback, render]} (checked by intent.py)"], cap_verified, []
        return cap_problems, cap_verified + [f"WARNING: {len(items)} director requirement(s) recorded but not checked (no director_intent block)"], []
    files = {k: path(di.get(k), f"director intent {k}") if di.get(k) else None
             for k in ("plan", "production", "readback", "render")}
    if not (files["plan"] or files["production"]):
        return cap_problems + ["director_intent: name the plan or the production that was delivered"], cap_verified, []
    media_root = (root / di["media_root"]) if di.get("media_root") else None    # as native_build --media-root
    hashes = intent.Hashes(root)
    participants = intent._jload(intent.meta_dir(root) / "participants.json", {"participants": {}})["participants"]
    try:
        if files["readback"]:
            uses = intent.uses_from_plan(json.loads(files["readback"].read_text()), files["readback"].parent, media_root)
            level = "readback-verified"
        elif files["plan"]:
            uses = intent.uses_from_plan(json.loads(files["plan"].read_text()), files["plan"].parent, media_root)
            level = "planned"
        else:
            sources = (root / di["sources"]) if di.get("sources") else files["production"].parent
            uses = intent.uses_from_production(json.loads(files["production"].read_text()), sources.resolve())
            level = "planned"
        receipt_note = intent.render_receipt_note(
            files["production"] if not files["plan"] else None, files["render"]
        ) if files["render"] else None
        results = intent.check(root, uses, items, hashes, participants, level)
        problems = intent.apply_creative_review(
            root, results, items, verified_review, files["plan"] or files["production"], export_duration
        ) if verified_review is not None else []
    except (OSError, ValueError, SystemExit) as e:
        return cap_problems + [f"director intent: the delivered cut cannot be checked ({e})"], cap_verified, []
    problems = cap_problems + problems
    verified, unmet = cap_verified, []
    for r in results:
        if r["strength"] == "hard" and r.get("damaged"):          # nobody knows what the director would be accepting
            finding = f"director requirement {r['id']} cannot be verified ({r['kind']}): " + "; ".join(dict.fromkeys(r["uncertain"]))
            (problems if stage == "definitive" or r["status"] == "violated" else verified).append(finding)
        elif r["strength"] == "hard" and r["status"] == "violated":
            review = r.get("creative_review")
            if review:
                times = ", ".join(str(t) for t in review["at"])
                where = f"export review at {times}: {review['notes']}"
            else:
                where = "; ".join(f"{x['item']} at {x['timeline'][0]}-{x['timeline'][1]} s" for x in r["locations"][:3])
            unmet.append({"id": r["id"], "finding":
                          f"director requirement {r['id']} violated ({r['kind']}): {r['text']}" + (f" [{where}]" if where else "")})
        elif r["strength"] == "hard" and r["status"] == "unverified":
            why = "; ".join(dict.fromkeys(r["uncertain"]))
            if stage == "definitive":
                fallback = "" if r.get("requires_creative_review") else (
                    " (make the sources readable, record lineage with intent.py lineage, or ask the director)"
                )
                finding = f"director requirement {r['id']} cannot be verified ({r['kind']}): {why}{fallback}"
                if r["kind"] == "exclusion" and not r.get("requires_creative_review"):
                    problems.append(finding)          # rejected media nobody could look for: it may be in the film
                else:
                    unmet.append({"id": r["id"], "finding": finding})
            else:
                verified.append(f"WARNING: director requirement {r['id']} UNVERIFIED: {why}")
    if receipt_note:
        verified.append(receipt_note)
    reviewed = [r["id"] for r in results if r.get("creative_review") and r["status"] == "satisfied"]
    if reviewed:
        verified.append("director requirements checked against the exact export: " + ", ".join(reviewed))
    ok_hard = sum(1 for r in results if r["strength"] == "hard" and r["status"] == "satisfied")
    verified.append(f"director intent checked at {level}: {ok_hard}/{len(hard)} hard requirement(s) satisfied; "
                    f"{len(items) - len(hard)} preference(s) left to creative review")
    return problems, verified, unmet


# ---------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("candidates")
    s.add_argument("--video", required=True)
    s.add_argument("--plan")
    s.add_argument("--every", type=float, default=2.0)
    s.add_argument("--count", type=int, default=12)
    s.add_argument("--out", required=True)
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("compose")
    s.add_argument("spec")
    s.add_argument("--out")
    s = sub.add_parser("sheet")
    s.add_argument("options", nargs="+")
    s.add_argument("--out", required=True)
    s = sub.add_parser("check")
    s.add_argument("--project", required=True)
    s.add_argument("--package")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("template")
    s.add_argument("--project", required=True)
    s = sub.add_parser("approve")
    s.add_argument("--project", required=True)
    s.add_argument("--by", required=True, help="the director")
    s.add_argument("--statement", required=True, help="their approval, quoted")
    s.add_argument("--disclosed", required=True, help="where the director was told the findings being accepted")
    s.add_argument("--archive", help="their authorisation to archive, quoted")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "candidates":
            plan = json.loads(Path(a.plan).read_text()) if a.plan else None
            ranked = candidates(a.video, plan, a.every, a.count)
            out = Path(a.out)
            out.mkdir(parents=True, exist_ok=True)
            for n, c in enumerate(ranked, 1):
                c["file"] = str(extract(a.video, c["t"], out / f"candidate {n:02d} @ {c['t']:.2f}s.png"))
            (out / "candidates.json").write_text(json.dumps(ranked, indent=1) + "\n")
            if a.json:
                print(json.dumps(ranked, indent=1))
            else:
                for c in ranked:
                    print(f"{c['score']:7.3f}  t {c['t']:8.2f}  sharp {c['sharpness']:8.1f}  luma {c['mean_luma']:5.1f}"
                          f"{'  SOFT' if c['soft'] else ''}  {Path(c['file']).name}")
            return 0
        if a.cmd == "compose":
            out, meta = compose(a.spec, a.out)
            print(f"{out}  {meta['size'][0]}x{meta['size'][1]}" + "".join(f"\nPROBLEM: {p}" for p in meta["problems"]))
            return 0 if not meta["problems"] else 2
        if a.cmd == "sheet":
            print(sheet(a.options, a.out))
            return 0
        if a.cmd == "template":
            print(json.dumps(template(a.project), indent=1))
            return 0
        if a.cmd == "approve":
            r = approve(a.project, a.by, a.statement, a.disclosed, a.archive)
            for x in r.get("accepted_exceptions", []):
                print(f"accepted {x['id']}: {x['finding'][:160]}")
            for x in r.get("open_findings", []):
                print(f"STILL OPEN ({x['facet']}), carried into the archive record: {x['finding'][:160]}")
            for p in r["problems"]:
                print(f"MISSING {p}")
            print("approval    : " + ("recorded and bound to the exports" if r["ok"] else
                                      "NOT recorded: fix the items above; they are not the director's to settle"))
            return 0 if r["ok"] else 2
        r = check(a.project, a.package)
        if a.json:
            print(json.dumps(r, indent=1))
        else:
            for v in r["verified"]:
                print(f"ok      {v}")
            for p in r["problems"]:
                print(f"MISSING {p}")
            print("delivery    : " + ("COMPLETE" if r["ok"] else f"INCOMPLETE ({len(r['problems'])} problems)"))
        return 0 if r["ok"] else 2
    except (DeliveryError, OSError, ValueError, KeyError) as e:
        print(f"delivery: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
