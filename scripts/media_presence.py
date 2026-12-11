#!/usr/bin/env python3
"""Media presence: a finished build must actually carry its pictures.

Three independent checks, none of which touches an Adobe application (they read files, a timeline readback the
caller already holds, and an exported master):

  preflight  the SOURCE FILES: exists, non-empty, decodable, and an encoding the application imports. A progressive
             JPEG, a CMYK JPEG, a truncated file or a stream with no picture is named BEFORE assembly, with the fix.
  timeline   the TIMELINE READBACK: every planned picture has a picture clip of its own media covering its whole
             span, enabled and online. Audio that survived without its picture (a linked half lost, an import that
             failed to decode, offline media) is reported as exactly that. Counting clips is not enough: the clip
             count can match while a picture is offline or sits somewhere else.
  frames     the EXPORTED MASTER: one frame from the middle of every planned picture span (bounded, evenly spread);
             a flat black or flat white frame where a picture was planned is a finding.

    python3 scripts/media_presence.py preflight --plan PLAN | PATH... [--project ROOT [--make-copies]]
    python3 scripts/media_presence.py timeline  --plan PLAN --clips CLIPS.json [--items ITEMS.json]
    python3 scripts/media_presence.py frames    --plan PLAN --export MASTER.mp4 [--limit 40]

preflight --project ROOT offers a compatible working copy (working_copy.py) for an encoding a copy can fix: a recorded,
still-valid copy is used instead of a finding; with --make-copies a missing one is made (baseline RGB JPEG or PNG,
orientation applied, provenance in intent.py lineage). The original is never changed. A copy is `decoder-compatible`
until native evidence makes it `adobe-verified`.

Exit 0 clean, 2 findings. Compatibility rules live in RULES below as data: add a rule there, not a new checker.
"""
import argparse
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

TOLERANCE = 1.5 / 24                 # timeline readback tolerance, seconds (about one and a half frames)
OFFLINE_FLAGS = ("offline", "isOffline", "mediaOffline", "missingMedia", "isMissing")
ONLINE_FLAGS = ("online", "mediaOnline", "isOnline")
OFFLINE_WORDS = {"offline", "missing", "unlinked", "media offline", "media pending", "failed"}
PICTURE_KINDS = {"clip", "img", "photo"}
JPEG_EXT = {".jpg", ".jpeg", ".jpe"}
IMAGE_EXT = JPEG_EXT | {".png", ".tif", ".tiff", ".gif", ".bmp", ".heic", ".webp"}

# Compatibility rules, as data. `id` is stable (reports and issues cite it). `fix` is what to do about it.
RULES = {
    "progressive-jpeg": ("Premiere's importer rejects or mis-decodes a progressive JPEG (SOF2)",
                         "re-encode as a baseline JPEG: ffmpeg -i IN.jpg -q:v 2 OUT.jpg (ffmpeg writes baseline)"),
    "unsupported-jpeg": ("this JPEG variant (lossless, arithmetic, hierarchical or 12-bit) is not importable",
                         "convert to an 8-bit baseline JPEG or PNG"),
    "cmyk-jpeg": ("a four-component (CMYK/YCCK) JPEG is not reliably importable or colour-correct",
                  "convert to sRGB: ffmpeg -i IN.jpg -pix_fmt yuvj444p -q:v 2 OUT.jpg"),
    "truncated": ("the file ends before its image data does", "re-copy it from the original source"),
    "not-an-image": ("the extension says picture but the bytes are not one", "find the real file or re-export it"),
    "empty": ("the file is empty", "re-copy it from the original source"),
    "missing-file": ("the file does not exist or cannot be read", "restore it or fix the plan's path"),
    "undecodable": ("ffmpeg cannot decode a frame from it", "re-encode or re-export the source"),
    "source-too-short": ("the source is shorter than the span the plan gives it: its tail would expose whatever is "
                         "below (a background, a black frame)", "trim the slot to the file, loop or extend the file, "
                         "or plan a layer underneath"),
    "no-picture-stream": ("the file has no picture stream", "this cannot supply a picture; replace the source"),
}


def finding(code, where, detail=""):
    why, fix = RULES.get(code, (code, ""))
    return dict(id=code, where=str(where), problem=why + (f" ({detail})" if detail else ""), fix=fix)


# ---- 1. source files ----
def jpeg_structure(data):
    """(kind, detail) for JPEG bytes: kind is 'ok', or a RULES id. Walks the marker segments, no decoding."""
    if data[:2] != b"\xff\xd8":
        return "not-an-image", "no JPEG start-of-image marker"
    i, n, sof = 2, len(data), None
    while i + 4 <= n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xFF, 0x00) or 0xD0 <= marker <= 0xD8 or marker == 0x01:
            i += 1 if marker == 0xFF else 2
            continue
        if marker == 0xD9:
            break
        length = int.from_bytes(data[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if i + 4 + 6 <= n:
                sof = (marker, data[i + 4], data[i + 9])      # marker, sample precision, components
            break
        i += 2 + max(length, 2)
    if sof is None:
        return "truncated", "no frame header"
    marker, precision, components = sof
    if marker == 0xC2:
        return "progressive-jpeg", "SOF2"
    if marker not in (0xC0, 0xC1) or precision != 8:
        return "unsupported-jpeg", f"SOF{marker - 0xC0}, {precision}-bit"
    if components == 4:
        return "cmyk-jpeg", "4 components"
    if b"\xff\xd9" not in data:      # data may follow the end marker (trailers); none at all is a cut file
        return "truncated", "no end-of-image marker"
    return "ok", ""


def png_structure(data):
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return "not-an-image", "no PNG signature"
    if b"IEND" not in data[-16:]:
        return "truncated", "no IEND chunk"
    return "ok", ""


def decode_one_frame(path, timeout=30):
    """True/False when ffmpeg can decode a first frame, None when ffmpeg is not installed (unchecked, never passed)."""
    if not shutil.which("ffmpeg"):
        return None
    try:
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-frames:v", "1", "-f", "null", "-"],
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None                                   # too slow to judge here: unchecked, not undecodable
    except OSError:
        return False
    return r.returncode == 0


def has_picture_stream(path, timeout=20):
    """True/False, or None when ffprobe is not installed."""
    if not shutil.which("ffprobe"):
        return None
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=codec_type",
                            "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and "video" in r.stdout


def preflight_file(path, picture=True, decode=True):
    """Findings for one source file. `picture`: the plan needs a picture from it (an audio-only file passes)."""
    p = Path(path)
    try:
        size = p.stat().st_size
    except OSError:
        return [finding("missing-file", p)]
    if size == 0:
        return [finding("empty", p)]
    ext = p.suffix.lower()
    out = []
    if ext in IMAGE_EXT:
        try:
            with p.open("rb") as f:
                head = f.read(256 * 1024 * 1024)
        except OSError:
            return [finding("missing-file", p)]
        # the bytes decide, not the extension: a progressive JPEG named .png is still a progressive JPEG
        check = jpeg_structure if head[:2] == b"\xff\xd8" else png_structure if ext == ".png" else \
            jpeg_structure if ext in JPEG_EXT else None
        if check:
            kind, detail = check(head)
            if kind != "ok":
                return [finding(kind, p, detail)]
    if picture and decode:
        if ext not in IMAGE_EXT and has_picture_stream(p) is False:
            return [finding("no-picture-stream", p)]
        if decode_one_frame(p) is False:
            out.append(finding("undecodable", p))
    return out


def probe_duration(path, timeout=20):
    """Seconds, or None when ffprobe is missing or the file has no duration."""
    if not shutil.which("ffprobe"):
        return None
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True, timeout=timeout)
        return float(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def short_source(item, duration, tolerance=1.5 / 24):
    """Finding when a moving source (a clip or a graphic movie) cannot cover its slot, else None."""
    if item.get("kind") not in ("clip", "mov") or duration is None:
        return None
    slot = float(item["t1"]) - float(item["t0"])
    need = float(item.get("sourceOut")) if item.get("sourceOut") is not None and item.get("kind") == "clip" \
        else float(item.get("sourceIn") or 0) + slot
    if duration + tolerance < need:
        return finding("source-too-short", item.get("path") or item.get("src"),
                       f"file {duration:.2f}s, slot needs {need:.2f}s; {need - duration:.2f}s would be empty")
    return None


def preflight_plan(plan, decode=True):
    """Every sourced item of the plan that names a path. Items without a path are already in the project and are
    judged by the timeline check. One finding list, grouped by file, each file read once."""
    seen, out = {}, []
    for lane, picture in (("video", True), ("audio", False)):
        for item in plan.get(lane) or []:
            path = item.get("path")
            if not path or path in seen:
                continue
            seen[path] = True
            need = picture and item.get("kind") in PICTURE_KINDS
            found = preflight_file(path, need, decode)
            if not found and picture and item.get("kind") in ("clip", "mov"):
                short = short_source(item, probe_duration(path))
                found = [short] if short else []
            out += [dict(f, item=item.get("id"), src=item.get("src")) for f in found]
    return out


def offer_copies(found, project, create=False):
    """Working copies for the findings a copy can fix. Returns (findings left, copies used). A file whose copy exists
    (or is made, with `create`) leaves the findings; one without a copy keeps its findings, with the command that
    would make one added to the fix."""
    import working_copy
    by_path = {}
    for f in found:
        by_path.setdefault(f["where"], []).append(f)
    left, used = [], []
    for where, group in by_path.items():
        copy = None
        if working_copy.convertible(group):
            try:
                copy = working_copy.resolve(project, where, group, create)
            except working_copy.CopyError as e:
                group = [dict(f, problem=f"{f['problem']}; no working copy: {e}") for f in group]
            if copy is None and not create:
                group = [dict(f, fix=f"{f['fix']}; or make a working copy: working_copy.py make --project "
                                     f"{project} {where}") for f in group]
        if copy:
            used.append(dict(source=where, copy=copy["path"], label=copy["label"], reason=group[0]["id"],
                             items=[f.get("item") for f in group if f.get("item") is not None],
                             reused=copy.get("reused", True)))
        else:
            left += group
    return left, used


# ---- 2. timeline readback ----
def clip_is_offline(clip):
    for k in OFFLINE_FLAGS:
        if clip.get(k):
            return k
    for k in ONLINE_FLAGS:
        if clip.get(k) is False:
            return k
    for k in ("mediaStatus", "status", "state"):
        v = clip.get(k)
        if isinstance(v, str) and v.strip().lower() in OFFLINE_WORDS:
            return f"{k}={v}"
    return None


def covered(spans, t0, t1):
    """Seconds of [t0, t1] covered by the union of the spans."""
    total, cursor = 0.0, t0
    for a, b in sorted(spans):
        a, b = max(a, cursor), min(b, t1)
        if b > a:
            total += b - a
            cursor = b
    return total


def picture_items(plan_or_items):
    items = plan_or_items.get("video") if isinstance(plan_or_items, dict) else plan_or_items
    # background and under-picture items count: when one is missing the frame shows black (or the layer below)
    return [v for v in items or [] if v.get("kind") in PICTURE_KINDS and v.get("src")]


def offline_item_ids(items):
    """The project item IDs reported offline in a get_project_items / find_project_items listing. Premiere's native
    clip records carry no offline state: only the project item does (`offline: true`, native acceptance 2026-12-11),
    so a timeline readback alone cannot show an offline picture.

    The listing may be flat or nested: every list and object is walked, so an item inside a bin's `children` or
    `items` (at any depth) is found too (fail closed)."""
    found, stack = set(), [items]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, dict):
            if node.get("offline") and node.get("nodeId") is not None:
                found.add(str(node["nodeId"]))
            stack.extend(v for v in node.values() if isinstance(v, (list, dict)))
    return found


def check_timeline(items, clips, project_ids=None, offline_items=None):
    """Findings for the planned pictures against a timeline readback. `items` are plan video items (t0, t1, src,
    optional id); `project_ids` maps src to the project item id the build resolved (strengthens the match);
    `offline_items` are the project item IDs Premiere reports offline (offline_item_ids)."""
    out = []
    offline_items = {str(i) for i in offline_items or ()}
    video = [c for c in clips if c.get("trackType") == "video"]
    audio = [c for c in clips if c.get("trackType") == "audio"]
    for it in picture_items(items):
        t0, t1, src = float(it["t0"]), float(it["t1"]), it["src"]
        want = str((project_ids or {}).get(src, ""))

        def mine(c):
            return c.get("name") == src or (want and str(c.get("projectItemId")) == want)

        here = [c for c in video if mine(c) and c["end"] > t0 + TOLERANCE and c["start"] < t1 - TOLERANCE]
        label = f"{src} {t0:g}–{t1:g}s" + (f" [{it['id']}]" if it.get("id") is not None else "")
        live = []
        for c in here:
            why = clip_is_offline(c) or ("project item offline" if str(c.get("projectItemId")) in offline_items else None)
            if why:
                out.append(dict(id="picture-offline", where=label, problem=f"the picture clip is offline ({why})",
                                fix="relink or re-import the media; check the source with preflight"))
            elif c.get("enabled") is False or c.get("disabled"):
                out.append(dict(id="picture-disabled", where=label, problem="the picture clip is disabled",
                                fix="enable it or repair the item"))
            elif not (c["end"] - c["start"] > 0):
                out.append(dict(id="picture-empty", where=label, problem="the picture clip has no duration",
                                fix="repair the item"))
            else:
                live.append((c["start"], c["end"]))
        got = covered(live, t0, t1)
        if got < (t1 - t0) - TOLERANCE and not any(f["where"] == label for f in out):
            kept = [c for c in audio if mine(c) and c["end"] > t0 + TOLERANCE and c["start"] < t1 - TOLERANCE]
            if kept:
                out.append(dict(id="audio-without-picture", where=label,
                                problem="the audio is on the timeline but its picture is not (a linked half was "
                                        "lost, or the picture failed to import)",
                                fix="repair the item (--resume --repair) after running preflight on the source"))
            else:
                out.append(dict(id="picture-missing", where=label,
                                problem=f"no picture clip covers the span ({got:.2f} of {t1 - t0:.2f}s)",
                                fix="repair the item (--resume --repair)"))
        elif got < (t1 - t0) - TOLERANCE:
            pass                                          # already named as offline/disabled/empty above
    return out


# ---- audio cues: planned against placed ----
def audit_cues(items, clips, tolerance=1.5 / 24):
    """One row per planned audio item: where it was meant to be and what the timeline holds. `status` is ok, moved,
    trimmed, wrong-track or missing, so a difference between a sound plan and the placed cues is a list, not a hunch."""
    audio = [c for c in clips if c.get("trackType") == "audio"]
    rows = []
    for it in items or []:
        t0, t1 = float(it["t0"]), float(it["t1"])
        same = [c for c in audio if c.get("name") == it.get("src")]
        near = [c for c in same if abs(c["start"] - t0) <= tolerance]
        row = dict(id=it.get("id"), src=it.get("src"), planned=[t0, t1], track=it.get("track"))
        if not same:
            row.update(status="missing", found=None)
        elif not near:
            best = min(same, key=lambda c: abs(c["start"] - t0))
            row.update(status="moved", found=[best["start"], best["end"]], delta=round(best["start"] - t0, 4))
        else:
            c = near[0]
            row["found"] = [c["start"], c["end"]]
            if abs(c["end"] - t1) > tolerance:
                row.update(status="trimmed", delta=round(c["end"] - t1, 4))
            elif it.get("track") is not None and c.get("trackIndex") != it["track"]:
                row.update(status="wrong-track", found_track=c.get("trackIndex"))
            else:
                row["status"] = "ok"
        rows.append(row)
    return rows


# ---- 3. exported master ----
def frame_stats(export, t, timeout=30):
    """(mean, stddev) of a 32x18 gray frame at second t, or None when it cannot be read."""
    if not shutil.which("ffmpeg"):
        return None
    try:
        r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(export), "-frames:v", "1",
                            "-vf", "scale=32:18,format=gray", "-f", "rawvideo", "-"],
                           capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    px = r.stdout
    if r.returncode != 0 or len(px) < 32 * 18:
        return None
    mean = sum(px) / len(px)
    return mean, math.sqrt(sum((b - mean) ** 2 for b in px) / len(px))


def check_export_frames(items, export, limit=40, flat_std=2.0, dark=10, bright=245):
    """One frame from the middle of each picture span, at most `limit`, spread evenly over the timeline in plan
    order (deterministic). Findings name the plan item; unreadable frames are reported, never assumed fine."""
    if not shutil.which("ffmpeg"):
        return [dict(id="frames-unchecked", where=str(export), problem="ffmpeg is not installed: the exported "
                     "master was not sampled", fix="install ffmpeg and rerun; this is not a pass")]
    picks = sorted(picture_items(items), key=lambda v: float(v["t0"]))
    picks = [v for v in picks if not v.get("flat_ok")]
    if len(picks) > limit > 0:
        step = len(picks) / limit
        picks = [picks[int(i * step)] for i in range(limit)]
    out = []
    for it in picks:
        t = (float(it["t0"]) + float(it["t1"])) / 2
        label = f"{it['src']} {float(it['t0']):g}–{float(it['t1']):g}s" + (f" [{it['id']}]" if it.get("id") is not None else "")
        s = frame_stats(export, t)
        if s is None:
            out.append(dict(id="frame-unreadable", where=label, problem=f"no frame could be read at {t:.2f}s",
                            fix="check the export is complete"))
        elif s[1] < flat_std and (s[0] <= dark or s[0] >= bright):
            out.append(dict(id="frame-blank", where=label,
                            problem=f"the exported frame at {t:.2f}s is flat {'black' if s[0] <= dark else 'white'} "
                                    "where a picture was planned",
                            fix="the picture was lost or offline when this was rendered; repair and re-export"))
    return out


# ---- CLI ----
def _plan(path):
    return json.loads(Path(path).read_text())


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("preflight")
    p.add_argument("paths", nargs="*")
    p.add_argument("--plan")
    p.add_argument("--no-decode", action="store_true")
    p.add_argument("--project", help="production root: use its compatible working copies (working_copy.py)")
    p.add_argument("--make-copies", action="store_true", help="with --project: make a missing working copy")
    q = sub.add_parser("cues")
    q.add_argument("--plan", required=True)
    q.add_argument("--clips", required=True)
    t = sub.add_parser("timeline")
    t.add_argument("--plan", required=True)
    t.add_argument("--clips", required=True, help="JSON: a list of clips, or {clips: [...]}")
    t.add_argument("--items", help="JSON: get_project_items (recursive) of the same project, for the offline state "
                                   "that native clip records do not carry")
    f = sub.add_parser("frames")
    f.add_argument("--plan", required=True)
    f.add_argument("--export", required=True)
    f.add_argument("--limit", type=int, default=40)
    for s in (p, t, f):
        s.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "preflight":
        found = [x for path in a.paths for x in preflight_file(path, True, not a.no_decode)]
        if a.plan:
            found += preflight_plan(_plan(a.plan), not a.no_decode)
        if a.make_copies and not a.project:
            ap.error("--make-copies needs --project")
        if a.project:
            found, copies = offer_copies(found, a.project, a.make_copies)
            for c in copies:
                print(f"working copy ({c['label']}): {c['source']} -> {c['copy']} [{c['reason']}]"
                      + ("" if c["reused"] else " (made now)"), file=sys.stderr if a.json else sys.stdout)
    elif a.cmd == "cues":
        data = json.loads(Path(a.clips).read_text())
        rows = audit_cues(_plan(a.plan).get("audio"), data["clips"] if isinstance(data, dict) else data)
        for r in rows:
            print(f"{r['status']:11} {r['src']} planned {r['planned']} found {r['found']}")
        return 2 if any(r["status"] != "ok" for r in rows) else 0
    elif a.cmd == "timeline":
        data = json.loads(Path(a.clips).read_text())
        offline = offline_item_ids(json.loads(Path(a.items).read_text())) if a.items else None
        found = check_timeline(_plan(a.plan), data["clips"] if isinstance(data, dict) else data, offline_items=offline)
    else:
        found = check_export_frames(_plan(a.plan), a.export, a.limit)
    if a.json:
        print(json.dumps(found, indent=1))
    else:
        for x in found:
            print(f"{x['id']}: {x['where']}: {x['problem']}" + (f" -> {x['fix']}" if x.get("fix") else ""))
        print("media presence: " + (f"{len(found)} finding(s)" if found else "clean"))
    return 2 if found else 0


if __name__ == "__main__":
    sys.exit(main())
