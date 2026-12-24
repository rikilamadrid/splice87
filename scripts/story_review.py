#!/usr/bin/env python3
"""Story, picture and review evidence (issue #47, increment 03): creative QA tied to the exact exported artifact.

Standard library only (ffmpeg only for `extracts` and `qa --export`). Two halves:

  story_review.py qa PLAN [--pkg SPEC ...] [--min-dwell-wps WPS] [--export FILE] [--json]
      Deterministic checks on the native plan: story details cropped out of frame, titles that cover a story detail
      or sit outside the mobile safe area, titles too small for a phone, titles without an entrance and exit,
      graphics that outlive or never had a picture, pacing extremes and monotony, narrative beats missing or out of
      order. Reading time is the motion_lifecycle.py rule. With --export, every placed title is also measured on the
      decoded export (title_hold.py): entrance completion, exit start and readable hold, each title reported pass or
      fail with its numbers; a title behind a subject is held to its orientation's readable share (vertical is
      stricter). Exit 0 clean, 2 findings with severity `fail`. Warnings never fail.

  story_review.py qa PLAN --school-notes NOTES.json [--json]
      Experimental Film School questions bound to the exact plan. Advisory only. Additional --pkg files receive
      the usual technical QA and are outside the observation sheet.

  story_review.py review-init  --export FILE --reviewer R --author A [--plan PLAN] [--project ROOT] [--out FILE]
  story_review.py review-check REVIEW --export FILE [--plan PLAN]
  story_review.py review-carry OLD NEW --plan PLAN
  story_review.py extracts --export FILE --ranges 12-20,40-48 [--out DIR]

A review is a dated JSON record bound to the export's sha256: stale the moment the export changes. It must cover story,
framing, pacing, title_lifecycle and sound, each with a status (pass, fail, note) and, for a pass, at least one timecode
(no unevidenced approvals); the reviewer differs from the author; every `fail` blocks. With a plan, each observation
carries an evidence hash of the plan items inside its time range, so `review-carry` reuses only observations whose
evidence did not change and lists the rest for a fresh look. `extracts` cuts short listening clips (at most 6, 12 s each)
that are reused when the export is unchanged.

PLAN items (native_build's schema) may add: `beat` (story beat), `details` [{label, rect [x,y,w,h] as fractions of the
oriented source, story: true}], `focus`; graphics layers `role: "title"`, `box` [x,y,w,h] in sequence pixels, `font_px`,
`words` (else counted from `text`), `in`/`out` (entrance and exit seconds), `anchor` (id of the picture it belongs to), `behind_subject` and
`readable_share` (a type_behind title: the manifest's honesty.subject.readable_text_ratio). Plan key `story_beats`
lists the beat names in order. Plan times are export times (the export starts at the sequence start); a box is scaled
when the export's size differs from the plan's.
"""
import argparse
import datetime
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import motion_lifecycle as lifecycle  # noqa: E402  the one reading-time rule
import title_hold  # noqa: E402  the same rule, measured on the decoded export

CATEGORIES = ("story", "framing", "pacing", "title_lifecycle", "sound")
STATUSES = ("pass", "fail", "note")
MIN_FONT_FRACTION = 0.04            # title height >= 4 % of the shorter frame side
SIDE_MARGIN = 0.06                  # titles stay 6 % inside the sides
VERTICAL_TOP, VERTICAL_BOTTOM = 0.12, 0.20      # platform UI zones of a vertical frame
OBSTRUCTION = 0.10                  # a title covering more than 10 % of a story detail obstructs it
CROP_TOLERANCE = 0.01
SHORT_SHOT, LONG_STILL, LONG_CLIP, MONOTONE_RUN = 0.4, 10.0, 30.0, 5
MIN_DWELL_FLOOR = 1.0
EDGE = 1e-6
GRAPHIC_ROLES = {"title", "caption", "lower-third", "lower_third", "graphic", "overlay", "label"}
TIMECODE = re.compile(r"^\d+(:\d{2}){1,2}(\.\d+)?$")


def finding(code, severity, message, item=None, t=None):
    return dict(code=code, severity=severity, message=message, item=item, t=t)


def overlap_area(a, b):
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    return max(0.0, w) * max(0.0, h)


def oriented(size, item):
    """The source's displayed size: a quarter-turn rotation or an EXIF orientation 5-8 swaps width and height."""
    w, h = size
    if (item.get("rotation", 0) or 0) % 180 == 90 or (item.get("exif_orientation", 1) or 1) in (5, 6, 7, 8):
        return h, w
    return w, h


def crop_anchor(item):
    a = item.get("crop_anchor")
    if a is None and isinstance(item.get("anchor"), (list, tuple)):
        a = item["anchor"]                       # native_build copies a picture's list `anchor` to `crop_anchor`
    return tuple(a) if isinstance(a, (list, tuple)) and len(a) == 2 else (0.5, 0.5)


def visible_fraction(item):
    """The part of a boxed picture's oriented source that stays on screen: (x0, y0, x1, y1) as fractions. The box is
    filled by a cover fit around the item's anchor, so the cropped part is what the box's aspect cannot show."""
    box, size = item.get("box"), item.get("src_size")
    if not box or not size:
        return (0.0, 0.0, 1.0, 1.0)
    sw, sh = oriented(size, item)
    if min(sw, sh, box[2], box[3]) <= 0:
        raise ValueError(f"item {item.get('id')}: zero-sized box or source")
    scale = max(box[2] / sw, box[3] / sh)
    vis_w, vis_h = box[2] / (sw * scale), box[3] / (sh * scale)
    ax, ay = crop_anchor(item)
    x0, y0 = (1 - vis_w) * ax, (1 - vis_h) * ay
    return (x0, y0, x0 + vis_w, y0 + vis_h)


def detail_in_sequence(item, rect):
    """A detail's source rect mapped into sequence pixels through the item's box and cover fit."""
    box = item["box"]
    x0, y0, x1, y1 = visible_fraction(item)
    sx, sy = box[2] / (x1 - x0), box[3] / (y1 - y0)
    return [box[0] + (rect[0] - x0) * sx, box[1] + (rect[1] - y0) * sy, rect[2] * sx, rect[3] * sy]


def plan_items(plan):
    items = plan.get("video", [])
    graphics = [i for i in items if i.get("kind") == "mov" or i.get("role") in GRAPHIC_ROLES]
    pictures = [i for i in items if i.get("kind") != "mov" and i.get("role") not in GRAPHIC_ROLES]
    return pictures, graphics


def load(plan_path, pkgs=()):
    plan = json.loads(Path(plan_path).read_text())
    layers = []
    for sp in pkgs:
        spec = json.loads(Path(sp).read_text())
        for g in spec.get("graphics_layers", []):
            t0, t1 = g.get("seq_in", g.get("t0")), g.get("seq_out", g.get("t1"))
            if t0 is None or t1 is None:
                raise ValueError(f"graphics layer {g.get('id') or g.get('file')!r} has no seq_in/seq_out")
            layers.append(dict(g, kind="mov", t0=t0, t1=t1))
    pictures, graphics = plan_items(plan)
    return plan, pictures, graphics + layers


PANEL_ROLES = {"tile", "grid", "panel", "split", "left", "right"}
PANEL_TOLERANCE = 1 / 24


def panel_findings(plan, pictures, graphics):
    """Split-screen and grid compositions: panels that share a frame must arrive and leave together (or have a
    backing layer under the gap), otherwise one half is empty until the other arrives. Panels are grouped by an
    explicit `group`, else by overlapping time."""
    panels = [p for p in pictures if p.get("role") in PANEL_ROLES or p.get("group") is not None]
    groups = {}
    for p in sorted(panels, key=lambda x: x["t0"]):
        key = p.get("group")
        if key is None:
            for k, members in groups.items():
                if isinstance(k, tuple) and any(m["t0"] < p["t1"] and m["t1"] > p["t0"] for m in members):
                    members.append(p)
                    break
            else:
                groups[("auto", len(groups))] = [p]
        else:
            groups.setdefault(key, []).append(p)
    backing = [i for i in pictures + graphics if i.get("under_picture") or i.get("role") == "background"]
    out = []
    for key, ms in groups.items():
        if len(ms) < 2:
            continue
        lo, hi = min(m["t0"] for m in ms), max(m["t0"] for m in ms)
        if hi - lo > PANEL_TOLERANCE and not any(b["t0"] <= lo + PANEL_TOLERANCE and b["t1"] >= hi for b in backing):
            late = max(ms, key=lambda m: m["t0"])
            out.append(finding("panel-entrance-mismatch", "fail",
                               f"the panels of one composition start {hi - lo:.2f}s apart: until {hi:.2f}s part of the "
                               "frame is empty (black). Start them together, or put a background under the gap",
                               late.get("id"), late["t0"]))
        end_lo, end_hi = min(m["t1"] for m in ms), max(m["t1"] for m in ms)
        if end_hi - end_lo > PANEL_TOLERANCE and not any(b["t1"] >= end_hi - PANEL_TOLERANCE and b["t0"] <= end_lo for b in backing):
            early = min(ms, key=lambda m: m["t1"])
            out.append(finding("panel-exit-mismatch", "fail",
                               f"the panels of one composition end {end_hi - end_lo:.2f}s apart: from {end_lo:.2f}s part "
                               "of the frame is empty (black)", early.get("id"), early["t1"]))
    return out


def needed_reading(words, wps=None):
    """Seconds a title of `words` words must stay up. Creative Lab's rule (motion_lifecycle.reading_time) is the
    authority; an explicit --min-dwell-wps (a director's own rate) replaces it, never silently."""
    if wps:
        return max(MIN_DWELL_FLOOR, words / wps)
    return lifecycle.reading_time(words)


def qa(plan, pictures, graphics, wps=None):
    W, H = plan["size"]
    vertical = H > W
    out = []
    by_id = {p.get("id"): p for p in pictures if p.get("id") is not None}
    for p in pictures:                                                  # framing: story details inside the visible part
        story = [d for d in p.get("details", []) if d.get("story", True)]
        if story and not (p.get("box") and p.get("src_size")):
            out.append(finding("framing-unchecked", "warn", "story details are listed but the picture has no box and "
                               "src_size: its crop cannot be checked", p.get("id"), p["t0"]))
            continue
        try:
            vis = visible_fraction(p)
        except (ValueError, TypeError) as e:
            out.append(finding("bad-geometry", "fail", str(e), p.get("id"), p["t0"]))
            continue
        for d in p.get("details", []):
            if not d.get("story", True):
                continue
            r = d["rect"]
            if (r[0] < vis[0] - CROP_TOLERANCE or r[1] < vis[1] - CROP_TOLERANCE
                    or r[0] + r[2] > vis[2] + CROP_TOLERANCE or r[1] + r[3] > vis[3] + CROP_TOLERANCE):
                out.append(finding("cropped-detail", "fail", f"story detail {d.get('label', '?')!r} is cut off by the "
                                   "frame (reframe or move the crop anchor)", p.get("id"), p["t0"]))
    for g in graphics:                                                  # titles and graphics
        gid, role = g.get("id"), g.get("role")
        box = g.get("box")
        if role == "title":
            if not box:
                out.append(finding("title-unplaced", "fail", "a title has no box: its safe area cannot be checked", gid, g["t0"]))
            else:
                if g.get("font_px") is None:
                    out.append(finding("title-size-unchecked", "warn", "title has no font_px", gid, g["t0"]))
                if g.get("font_px") is not None and g["font_px"] < MIN_FONT_FRACTION * min(W, H):
                    out.append(finding("title-too-small", "fail", f"font {g['font_px']} px is under "
                                       f"{MIN_FONT_FRACTION * min(W, H):.0f} px for a phone", gid, g["t0"]))
                inside = box[0] >= SIDE_MARGIN * W - EDGE and box[0] + box[2] <= (1 - SIDE_MARGIN) * W + EDGE
                if vertical:
                    inside = inside and box[1] >= VERTICAL_TOP * H - EDGE and box[1] + box[3] <= (1 - VERTICAL_BOTTOM) * H + EDGE
                if not inside:
                    out.append(finding("title-outside-safe-area", "fail",
                                       "title leaves the safe area (side margins" + (", platform UI zones)" if vertical else ")"),
                                       gid, g["t0"]))
                for p in pictures:
                    if p["t1"] <= g["t0"] or p["t0"] >= g["t1"] or not p.get("box"):
                        continue
                    for d in p.get("details", []):
                        if not d.get("story", True):
                            continue
                        try:
                            dr = detail_in_sequence(p, d["rect"])
                        except (ValueError, TypeError):
                            continue
                        if dr[2] * dr[3] > 0 and overlap_area(box, dr) / (dr[2] * dr[3]) > OBSTRUCTION:
                            out.append(finding("obstructed-detail", "fail", f"title covers the story detail "
                                               f"{d.get('label', '?')!r} of {p.get('id')}", gid, g["t0"]))
            for key in ("in", "out"):
                if not g.get(key):
                    out.append(finding("title-lifecycle", "fail", f"title has no {'entrance' if key == 'in' else 'exit'} "
                                       "animation: it pops on or off", gid, g["t0"]))
            words = g.get("words")
            if words and wps:            # explicit rate: whole time on screen, the older backstop
                need = needed_reading(words, wps)
                if g["t1"] - g["t0"] + 1e-6 < need:
                    out.append(finding("title-dwell", "fail", f"{words} words need {need:.1f}s, "
                                       f"on screen {g['t1'] - g['t0']:.1f}s", gid, g["t0"]))
            elif words:                  # the lifecycle rule (motion_lifecycle.py): readable hold between entrance and exit
                held = g["t1"] - g["t0"] - float(g.get("in") or 0) - float(g.get("out") or 0)
                need = needed_reading(words)
                if held + 1e-6 < need:
                    out.append(finding("title-dwell", "fail", f"{words} words need {need:.1f}s readable, held "
                                       f"{max(0.0, held):.1f}s between entrance and exit", gid, g["t0"]))
            if g.get("in") and g.get("out") and g["in"] + g["out"] > g["t1"] - g["t0"] + EDGE:
                out.append(finding("title-lifecycle", "fail", "entrance and exit are longer than the title", gid, g["t0"]))
        anchor = g.get("anchor")
        if anchor is not None and anchor not in by_id:
            out.append(finding("dangling-graphic", "fail", f"graphic is anchored to {anchor!r}, which is not in the plan", gid, g["t0"]))
        elif anchor is not None and g["t1"] > by_id[anchor]["t1"] + EDGE:
            out.append(finding("dangling-graphic", "fail", f"graphic outlives its picture {anchor!r} by "
                               f"{g['t1'] - by_id[anchor]['t1']:.2f}s", gid, g["t1"]))
        elif anchor is None and not any(p["t0"] <= g["t0"] + EDGE and p["t1"] >= g["t1"] - EDGE for p in pictures):
            out.append(finding("dangling-graphic", "fail", "graphic is not covered by a picture for its whole duration", gid, g["t0"]))
    shots = sorted(pictures, key=lambda p: p["t0"])                    # pacing
    for p in shots:
        d = p["t1"] - p["t0"]
        if d < SHORT_SHOT and not p.get("beat_cut"):
            out.append(finding("flash-shot", "warn", f"{d:.2f}s shot reads as a flash", p.get("id"), p["t0"]))
        limit = LONG_STILL if p.get("kind") in ("img", "photo") else LONG_CLIP
        if d > limit and not (p.get("motion") or p.get("keyframes") or p.get("slide")):
            out.append(finding("static-hold", "warn", f"{d:.1f}s without motion", p.get("id"), p["t0"]))
    run = 1
    for a, b in zip(shots, shots[1:]):
        run = run + 1 if abs((a["t1"] - a["t0"]) - (b["t1"] - b["t0"])) < 0.05 else 1
        if run == MONOTONE_RUN:
            out.append(finding("monotone-pacing", "warn", f"{MONOTONE_RUN} shots of the same length in a row", b.get("id"), b["t0"]))
    out += panel_findings(plan, pictures, graphics)
    beats = plan.get("story_beats")                                     # narrative coherence
    if beats:
        first = {}
        for p in shots:
            if p.get("beat") is not None:
                first.setdefault(p["beat"], p["t0"])
        for b in beats:
            if b not in first:
                out.append(finding("beat-missing", "fail", f"story beat {b!r} has no picture"))
        seen = [first[b] for b in beats if b in first]
        if seen != sorted(seen):
            out.append(finding("beat-order", "fail", "story beats first appear out of order: " + ", ".join(
                b for _, b in sorted((first[b], b) for b in beats if b in first))))
        unknown = sorted({p["beat"] for p in shots if p.get("beat") not in (None, *beats)})
        if unknown:
            out.append(finding("beat-unknown", "warn", "pictures tagged with beats the plan does not list: " + ", ".join(map(str, unknown))))
        unlabeled = sum(1 for p in shots if p.get("beat") is None)
        if unlabeled:
            out.append(finding("beat-untagged", "warn", f"{unlabeled} pictures carry no story beat"))
    return out


def export_titles(plan, graphics, export):
    """Measure the plan's placed titles on the decoded export. Returns (findings, per-title measurements)."""
    title_hold.need_tools()
    W, H, _, _ = title_hold.probe(export)
    PW, PH = plan.get("size") or (W, H)
    sx, sy = W / PW, H / PH
    titles = [dict(id=g.get("id"), box=[g["box"][0] * sx, g["box"][1] * sy, g["box"][2] * sx, g["box"][3] * sy],
                   t0=g["t0"], t1=g["t1"], words=g.get("words") or 0, text=g.get("text"),
                   behind_subject=bool(g.get("behind_subject")),
                   readable_share=g.get("readable_share"))
              for g in graphics if g.get("role") == "title" and g.get("box")]
    res = title_hold.measure_titles(export, titles)
    out = []
    for t, r in zip(titles, res):
        status = r.get("status")
        if status == "fail":
            out.append(finding("title-hold-export", "fail", f"on the export the title is readable from "
                               f"{r['entrance_complete_s']:.2f}s to {r['exit_start_s']:.2f}s: {r['hold_s']:.2f}s; "
                               f"{r['words']} words need {r['need_s']:.1f}s", t["id"], t["t0"]))
        elif status == "unmeasured":
            out.append(finding("title-hold-unmeasured", "fail", f"the title's hold could not be measured on the "
                               f"export: {r.get('why')}", t["id"], t["t0"]))
        b = r.get("behind_subject")
        if b and b["status"] in ("fail", "warn", "unchecked"):
            out.append(finding("title-behind-subject", "fail" if b["status"] == "fail" else "warn",
                               f"text behind the subject ({b['orientation']}): {b['why']}", t["id"], t["t0"]))
    return out, res


# ---- reviews bound to the exact export ----
def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


APPROVAL_DIR = Path(".film-editor/creative-approvals")
APPROVAL_KIND = "splice87.creative-artifact-approval/1"
APPROVAL_SCOPES = ("concept", "style-frame", "opening-study", "creative-direction", "complete-film")
CONCEPT_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
SHA256 = re.compile(r"[0-9a-f]{64}")


def _approval_path(root, filename):
    # Store portable logical paths. A verified source symlink can be copied
    # or relinked during recovery and still prove the same bytes.
    path = Path(os.path.abspath(root / filename))
    if not path.is_relative_to(root) or path == root:
        raise ValueError(f"{filename!r}: approval artifacts need a path inside the production")
    return path


def _approval_fingerprint(root, filename):
    path = _approval_path(root, filename)
    if not path.is_file():
        raise ValueError(f"{path.relative_to(root)}: approval input is not a readable file")
    before = path.stat()
    if not before.st_size:
        raise ValueError(f"{path.relative_to(root)}: approval input is empty")
    digest = sha256_file(path)
    after = path.stat()
    identity = lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    if identity(before) != identity(after):
        raise ValueError(f"{path.relative_to(root)}: approval input changed while reading it")
    return {"path": path.relative_to(root).as_posix(), "bytes": after.st_size, "sha256": digest}


def approve_artifact(root, scope, concept, version, artifact, dependencies, approved_by, decision=None):
    """Persist an explicit director decision for the exact artifact and dependencies."""
    from cleanup import versions_locked

    root = Path(root).resolve(strict=True)
    if scope not in APPROVAL_SCOPES or not CONCEPT_ID.fullmatch(concept) or type(version) is not int or version < 1:
        raise ValueError("use a known approval scope, a stable lowercase concept ID and a positive version")
    if not isinstance(approved_by, str) or not approved_by.strip():
        raise ValueError("the director's approval needs an approver")
    directory = root / APPROVAL_DIR
    target = directory / f"{scope}--{concept}--v{version:02d}.json"
    with versions_locked(root):
        if directory.is_symlink() or not directory.resolve().is_relative_to(root):
            raise ValueError("the creative approval directory must belong to this production")
        directory.mkdir(parents=True, exist_ok=True)
        if os.path.lexists(target):
            raise ValueError("this approval version is already recorded")
        main = _approval_fingerprint(root, artifact)
        sources = {}
        for filename in dependencies:
            asset = _approval_fingerprint(root, filename)
            if asset["path"] != main["path"]:
                sources[asset["path"]] = asset
        doc = {"kind": APPROVAL_KIND, "scope": scope, "concept_id": concept, "version": version,
               "approved_by": approved_by, "approved_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
               "decision": decision, "artifact": main, "dependencies": [sources[name] for name in sorted(sources)]}
        fd, scratch = tempfile.mkstemp(prefix=".approval-", dir=directory)
        try:
            with os.fdopen(fd, "w") as stream:
                stream.write(json.dumps(doc, indent=2) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(scratch, target)
        finally:
            Path(scratch).unlink(missing_ok=True)
    return target


def _approval_assets(root, doc):
    if (not isinstance(doc, dict) or doc.get("kind") != APPROVAL_KIND or doc.get("scope") not in APPROVAL_SCOPES
            or not isinstance(doc.get("concept_id"), str) or not CONCEPT_ID.fullmatch(doc["concept_id"])
            or type(doc.get("version")) is not int or doc["version"] < 1
            or not isinstance(doc.get("approved_by"), str) or not doc["approved_by"].strip()
            or not isinstance(doc.get("approved_at"), str) or not doc["approved_at"]
            or not isinstance(doc.get("dependencies"), list)):
        raise ValueError("invalid creative approval record")
    assets = [doc.get("artifact"), *doc["dependencies"]]
    for asset in assets:
        if (not isinstance(asset, dict) or not isinstance(asset.get("path"), str)
                or not isinstance(asset.get("sha256"), str) or not SHA256.fullmatch(asset["sha256"])
                or type(asset.get("bytes")) is not int or asset["bytes"] <= 0):
            raise ValueError("creative approval has an invalid artifact or dependency")
        if _approval_path(root, asset["path"]).relative_to(root).as_posix() != asset["path"]:
            raise ValueError("creative approval paths must be relative to the production")
    return assets


def check_approval(root, doc, scope):
    """An approval applies to one scope and the recorded bytes only."""
    root = Path(root).resolve(strict=True)
    assets = _approval_assets(root, doc)
    if doc["scope"] != scope:
        return [f"recorded scope {doc['scope']} does not approve {scope}"]
    problems = []
    for asset in assets:
        try:
            have = _approval_fingerprint(root, asset["path"])
        except (OSError, ValueError):
            problems.append(f"{asset['path']}: approval input is missing or unreadable")
            continue
        if have != asset:
            problems.append(f"{asset['path']}: bytes changed after approval")
    return problems


def approval_inventory(root):
    """Metadata for cleanup and portability. Stale approvals still preserve recorded sources."""
    root = Path(root).resolve(strict=True)
    directory = root / APPROVAL_DIR
    records, problems = [], []
    if (directory.is_symlink() or not directory.resolve().is_relative_to(root)
            or directory.exists() and not directory.is_dir()):
        return records, ["the creative approval directory cannot be verified"]
    try:
        paths = sorted(path for path in directory.iterdir() if path.suffix == ".json")
    except FileNotFoundError:
        return records, problems
    except OSError as exc:
        return records, [f"cannot enumerate creative approval records: {exc}"]
    for path in paths:
        try:
            if path.is_symlink():
                raise ValueError("an approval record cannot be a symlink")
            doc = json.loads(path.read_text())
            assets = _approval_assets(root, doc)
            records.append({"record": path.relative_to(root).as_posix(), "scope": doc["scope"],
                            "concept_id": doc["concept_id"], "version": doc["version"], "assets": assets})
        except (OSError, ValueError, TypeError) as exc:
            problems.append(f"{path.name}: {exc}")
    return records, problems


def span_hash(plan, t0, t1):
    """Hash of the plan items overlapping [t0, t1]: the evidence an observation about that span rests on."""
    rows = [i for i in list(plan.get("video", [])) + list(plan.get("audio", []))
            if i.get("t0") is not None and i.get("t1") is not None and i["t1"] > t0 and i["t0"] < t1]
    context = {k: plan.get(k) for k in ("size", "fps", "story_beats")}
    return hashlib.sha256(json.dumps([context, rows], sort_keys=True, default=str).encode()).hexdigest()[:16]


def timecode_seconds(value):
    if isinstance(value, str) and TIMECODE.fullmatch(value):
        parts = [float(part) for part in value.split(":")]
        if any(part >= 60 for part in parts[1:]):
            return None
        value = sum(part * 60 ** i for i, part in enumerate(reversed(parts)))
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < math.inf:
        return value
    return None


def looked_at(values, duration=None):
    """Return observation timecodes that resolve to real positions in the export."""
    times = []
    for value in values if isinstance(values, list) else ():
        seconds = timecode_seconds(value)
        if seconds is not None and (duration is None or seconds < duration):
            times.append(value)
    return times


def review_init(export, reviewer, author, plan=None, project=None, film=None):
    export = Path(export)
    rec = dict(export=export.name, export_sha256=sha256_file(export), export_bytes=export.stat().st_size,
               reviewed_on=datetime.date.today().isoformat(), reviewer=reviewer, author=author,
               plan_sha256=hashlib.sha256(Path(plan).read_bytes()).hexdigest() if plan else None,
               observations={c: dict(status=None, notes="", at=[], span=None, evidence=None) for c in CATEGORIES})
    if project is not None:
        import intent
        import splice
        rec["production_id"] = splice.brief_production_id(project, ensure=True)
        rec["director_requirements"] = {
            item["id"]: {"instruction_sha256": intent.instruction_digest(item), "text": item["text"],
                         "kind": item["kind"], "scope": item.get("scope"), "status": None, "basis": None,
                         "notes": "", "at": []}
            for item in intent.load_items(Path(project).resolve(), film=film) if item["strength"] == "hard"
        }
    return rec


def review_check(rec, export, plan=None):
    try:
        return _review_check(rec, export, plan)
    except (TypeError, AttributeError, ValueError, KeyError) as e:
        return [f"malformed review record ({e.__class__.__name__}: {e})"]


def _review_check(rec, export, plan=None):
    if not isinstance(rec, dict):
        return ["malformed review record: not an object"]
    problems = []
    export = Path(export)
    if not export.is_file():
        return [f"export {export} does not exist"]
    if rec.get("export_sha256") != sha256_file(export):
        problems.append("stale review: the export changed after it was reviewed (sha256 differs)")
    try:
        day = datetime.date.fromisoformat(rec.get("reviewed_on"))
        if day < datetime.date.fromtimestamp(export.stat().st_mtime):
            problems.append("the review is dated before the export was written")
        if day > datetime.date.today():
            problems.append("the review is dated in the future")
    except (ValueError, TypeError):
        problems.append("the review has no valid reviewed_on date")
    if not all(isinstance(rec.get(k), str) and rec[k].strip() for k in ("reviewer", "author")):
        problems.append("name the reviewer and the author")
    elif rec["reviewer"].strip().casefold() == rec["author"].strip().casefold():
        problems.append("the reviewer must not be the author")
    obs = rec.get("observations") or {}
    for c in CATEGORIES:
        o = obs.get(c) or {}
        if o.get("status") not in STATUSES:
            problems.append(f"{c}: not reviewed (status must be one of {', '.join(STATUSES)})")
        elif o["status"] == "fail":
            problems.append(f"{c}: the reviewer failed it: {o.get('notes') or 'no note'}")
        elif o["status"] == "pass" and not looked_at(o.get("at")):
            problems.append(f"{c}: a pass needs at least one timecode (h:mm:ss or seconds) that was looked at")
        elif o["status"] == "note" and not (o.get("notes") or "").strip():
            problems.append(f"{c}: a note needs text")
    if plan and rec.get("plan_sha256") and hashlib.sha256(Path(plan).read_bytes()).hexdigest() != rec["plan_sha256"]:
        problems.append("the plan changed since the review (re-run review-carry to see which observations still hold)")
    return problems


def review_carry(old, new, plan):
    """Carry over only the observations whose span evidence is unchanged; everything else must be reviewed again."""
    p = json.loads(Path(plan).read_text())
    carried, redo = [], []
    for c in CATEGORIES:
        o = (old.get("observations") or {}).get(c) or {}
        span = o.get("span")
        valid = (isinstance(span, (list, tuple)) and len(span) == 2
                 and all(isinstance(x, (int, float)) and math.isfinite(x) for x in span) and 0 <= span[0] < span[1])
        if (o.get("status") in ("pass", "note") and valid and o.get("evidence") == span_hash(p, *span)
                and any(i.get("t0") is not None and i["t1"] > span[0] and i["t0"] < span[1]
                        for i in list(p.get("video", [])) + list(p.get("audio", [])))):
            new["observations"][c] = dict(o, carried_from=old.get("export_sha256"))
            carried.append(c)
        else:
            redo.append(c)
    return carried, redo


def extracts(export, ranges, out_dir, max_n=6, max_len=12.0):
    export = Path(export)
    if len(ranges) > max_n:
        raise ValueError(f"at most {max_n} extracts per review ({len(ranges)} requested): pick the moments that matter")
    for a, b in ranges:
        if not (math.isfinite(a) and math.isfinite(b) and 0 <= a < b):
            raise ValueError(f"bad extract range {a}-{b}: need 0 <= start < end")
    sha = sha256_file(export)[:12]
    out_dir = Path(out_dir) / sha
    out_dir.mkdir(parents=True, exist_ok=True)
    made, wanted = [], []
    for a, b in ranges:
        b = min(b, a + max_len)
        dest = out_dir / f"{a:.3f}-{b:.3f}.m4a"
        wanted.append(dest)
        if not dest.is_file() or dest.stat().st_size == 0:
            tmp = dest.with_suffix(".part.m4a")
            r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{a}", "-t", f"{b - a}", "-i", str(export),
                                "-vn", "-c:a", "aac", "-b:a", "96k", str(tmp)], capture_output=True, text=True)
            if r.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
                tmp.unlink(missing_ok=True)
                raise RuntimeError(f"ffmpeg failed for {a}-{b}: {r.stderr.strip()[-200:]}")
            tmp.replace(dest)
            made.append(dest)
    return wanted, made


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("qa")
    q.add_argument("plan")
    q.add_argument("--pkg", action="append", default=[])
    q.add_argument("--min-dwell-wps", type=float, default=None,
                   help="override: words per second over the whole time on screen (default: motion_lifecycle reading time)")
    q.add_argument("--export", help="also measure every placed title's readable hold on this decoded export")
    q.add_argument("--json", action="store_true")
    q.add_argument("--school-notes", help="experimental Film School observations bound to this plan (advisory)")
    i = sub.add_parser("review-init")
    i.add_argument("--export", required=True)
    i.add_argument("--reviewer", required=True)
    i.add_argument("--author", required=True)
    i.add_argument("--plan")
    i.add_argument("--project", help="include the active hard director requirements from this production")
    i.add_argument("--film", help="the film reviewed, when several share the project: only its requirements")
    i.add_argument("--out", required=True)
    c = sub.add_parser("review-check")
    c.add_argument("review")
    c.add_argument("--export", required=True)
    c.add_argument("--plan")
    k = sub.add_parser("review-carry")
    k.add_argument("old")
    k.add_argument("new")
    k.add_argument("--plan", required=True)
    e = sub.add_parser("extracts")
    e.add_argument("--export", required=True)
    e.add_argument("--ranges", required=True)
    e.add_argument("--out", required=True)
    approval = sub.add_parser("approve-artifact")
    approval.add_argument("--project", required=True)
    approval.add_argument("--scope", choices=APPROVAL_SCOPES, required=True)
    approval.add_argument("--concept", required=True)
    approval.add_argument("--version", type=int, required=True)
    approval.add_argument("--artifact", required=True)
    approval.add_argument("--dependency", action="append", default=[])
    approval.add_argument("--approved-by", required=True)
    approval.add_argument("--decision")
    check = sub.add_parser("check-approval")
    check.add_argument("record")
    check.add_argument("--project", required=True)
    check.add_argument("--scope", choices=APPROVAL_SCOPES, required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "approve-artifact":
            path = approve_artifact(a.project, a.scope, a.concept, a.version, a.artifact, a.dependency,
                                    a.approved_by, a.decision)
            print(path)
            return 0
        if a.cmd == "check-approval":
            problems = check_approval(a.project, json.loads(Path(a.record).read_text()), a.scope)
            print(json.dumps({"valid": not problems, "problems": problems}, indent=2))
            return 2 if problems else 0
        if a.cmd == "qa":
            plan, pictures, graphics = load(a.plan, a.pkg)
            found = qa(plan, pictures, graphics, a.min_dwell_wps)
            if a.school_notes:
                import film_school
                notes = json.loads(Path(a.school_notes).read_text(encoding="utf-8"))
                # External --pkg layers aren't covered by the plan digest. Standard QA still inspects them.
                found += film_school.review(*plan_items(plan), notes, sha256_file(a.plan), finding, PANEL_ROLES)
            held = None
            if a.export:
                if not Path(a.export).is_file():
                    raise ValueError(f"export {a.export} does not exist")
                more, held = export_titles(plan, graphics, a.export)
                found += more
            fails = [f for f in found if f["severity"] == "fail"]
            if a.json:
                print(json.dumps(dict(findings=found, failures=len(fails),
                                      **({"school": "advisory only, creative review pending"} if a.school_notes else {}),
                                      **({} if held is None else {"title_hold": held})), indent=1))
            else:
                if a.school_notes:
                    print("Film School findings are advisory. Creative review remains pending.")
                for r in held or []:
                    print("TITLE " + title_hold.line(r))
                for f in found:
                    print(f"{f['severity'].upper():4s} {f['code']:24s} {f.get('item') or '-':14} "
                          f"{'' if f.get('t') is None else format(f['t'], '.2f') + 's':9} {f['message']}")
                print(f"story qa: {'BLOCKED' if fails else 'clean'} ({len(fails)} failures, {len(found) - len(fails)} warnings)")
            return 2 if fails else 0
        if a.cmd == "review-init":
            rec = review_init(a.export, a.reviewer, a.author, a.plan, a.project, a.film)
            Path(a.out).write_text(json.dumps(rec, indent=1) + "\n")
            print(f"review record {a.out} bound to sha256 {rec['export_sha256'][:12]}")
            return 0
        if a.cmd == "review-check":
            problems = review_check(json.loads(Path(a.review).read_text()), a.export, a.plan)
            for p in problems:
                print(f"BLOCKED: {p}")
            print("creative review: " + ("NOT VALID" if problems else "valid for this export"))
            return 2 if problems else 0
        if a.cmd == "review-carry":
            old, new = json.loads(Path(a.old).read_text()), json.loads(Path(a.new).read_text())
            carried, redo = review_carry(old, new, a.plan)
            Path(a.new).write_text(json.dumps(new, indent=1) + "\n")
            print(f"carried over: {', '.join(carried) or 'nothing'}; review again: {', '.join(redo) or 'nothing'}")
            return 0
        if a.cmd == "extracts":
            ranges = [tuple(float(x) for x in r.split("-")) for r in a.ranges.split(",")]
            have, made = extracts(a.export, ranges, a.out)
            print(f"{len(have)} extracts ({len(made)} new, {len(have) - len(made)} reused)")
            return 0
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as e:     # title_hold.HoldError is a RuntimeError
        print(f"story_review: {e!r}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
