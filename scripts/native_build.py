#!/usr/bin/env python3
"""Native Premiere build: a plan JSON (plus optional graphics package specs) becomes an editable sequence.

Standard library only. Run only by the single Premiere operator, after `session.py preflight` said ready and while
this session holds the Premiere lease (`session.py check --premiere` is run first). Drives Premiere through
scripts/premiere_client.py, so the deny list is enforced. See references/premiere.md §6 for the techniques and
limitations this encodes.

  native_build.py --plan PLAN.json --name "SEQ v01" --project ROOT --expect-project "My Film.prproj" [--pkg SPEC.json ...]
                  [--bin "02 Sequences"] [--gfx-bin "03 Graphics"] [--stills-bin "02 Photos/Stills"] [--fps 30]
                  [--media-root DIR] [--limiter-ceiling -2.5 | --no-limiter] [--save] [--remove-empty-tracks]
  native_build.py --plan PLAN.json --name "SEQ v01" --dry-run        track allocation only; no Premiere
  native_build.py ... --resume        continue an interrupted build: reconcile Premiere's real state with the journal
  native_build.py --update --plan NEW.json --name "SEQ v07" [--to "SEQ v08"] ...   surgical revision on a clone

Execution safeguards (references/premiere.md §6b): every mutation is journalled before and after it
(<project>/.film-editor/builds/<sequence>.jsonl); a re-run after an interruption must use --resume, which reads
the project, the sequence and the timeline, skips steps whose effect is verifiably present and never repeats an
unverifiable non-idempotent step (Lumetri, Hard Limiter, markers) unless --redo-unverified. Imports reuse project
items by name and media path (another file only when its content is identical); two different files with one name
are refused before Premiere is touched. Imports go in batches of --import-batch with --import-timeout each; a timeout
records what arrived and stops with exit 4 (a modal dialog is the likely cause), never retrying. --update applies the
plan diff by item `id` to a clone of the existing sequence (the next version) after a create_checkpoint, touching only
removed, moved, changed and added items; it refuses an APPROVED sequence. The Premiere lease is re-verified every
--lease-every mutations and before every batch import; a failed check stops at once with exit 7 and sends nothing more.

PLAN: size [W, H], optional fps, video[] (kind clip|img|photo|mov, src, path?, t0, t1, sourceIn/sourceOut, x, y,
scale, cropLR/cropTB or crop{l,t,r,b}, box [x, y, w, h] + crop_anchor [ax, ay] for cover-fit, role (picture | panel
| photo | background), slide{from_x, to_x, t:[a, b]}, keyframes[{prop, t_seq, value, ease}], lumetri{name: value},
motion[{prop: position|scale, keys[{t, v, ease}]}] in plan coordinates (re-based after cover-fit), freeze_at
(seconds: a still of that source frame, extracted with ffmpeg, replaces the clip), look "bw" | "xerox", blend,
opacity, id), audio[] (src, t0, t1, sourceIn, sourceOut, gain, fin, fout, env[[dt, dB]], role),
markers[{time|t, name, comment, type, color, duration}], track_names{tier: name}.
Package spec: graphics_layers[] (file, role, z_order, seq_in, seq_out, src_in, src_out, under_picture,
native_keyframes[]), photos[] (plan_video = a plan video id, file = a PNG already sized to its box,
box_xywh_px [x, y, w, h], native_keyframes[]): the plan item is replaced by that PNG at 100 %, centred in the box.
A layer file is looked up next to the spec, then under --project.

Every audio clip gets a Hard Limiter as a safety ceiling (default -2.5 dB with Limit True Peak on; --no-limiter
turns it off). It is a ceiling, not the loudness step: loudness is native_finish.py's gain-only offset.
Track names lose the characters Premiere refuses (\\ / : * ? " < > |), which it answers with a modal dialog.

Exit codes: 0 built and read back clean, 1 usage or plan error, 2 refused or a tool failed (or a started step cannot be
reconciled, or production storage refused before any Premiere request was sent, or a recorded storage pause not yet
verified), 3 connector not configured, 4 Premiere timeout (re-run with --resume), 5 server/panel failure, 6 built but the readback found problems, 7 lease or
project check failed, 8 paused at a safe boundary (host memory, the --max-ops bound, or production storage lost or
changed mid-run: the pause is recorded in .film-editor/storage-pause.json and --resume needs --storage-verified).
"""
import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
import unicodedata
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_memory  # noqa: E402
import fact_check  # noqa: E402
import media_presence  # noqa: E402
import premiere_client as prc  # noqa: E402
import premiere_levels as levels  # noqa: E402
import production_roots as production_storage  # noqa: E402
import storage  # noqa: E402
import working_copy  # noqa: E402

PICTURE_TIERS = ["background", "picture", "panel", "photo"]     # bottom to top; graphics go above all of them
AUDIO_TIERS = ["spine", "secondary", "ambience"]
DEFAULT_TRACK_NAMES = {"background": "BACKGROUND", "picture": "PICTURE", "panel": "PANEL", "photo": "PHOTO",
                       "gfx": "GFX", "spine": "SPINE", "secondary": "SECONDARY", "ambience": "AMBIENCE"}
# Connector clip boundaries are reported to four decimal places.
READBACK_SECONDS = 0.000101
LEAN_FIELDS = ("clipId", "projectItemId", "trackType", "trackIndex", "start", "end", "sourceIn", "sourceOut")
# Existing plan producers may serialize both source marks to milliseconds.
PLAN_MARK_ROUNDING = 0.000500001
NTSC_RATES = {23.976: 24000, 23.98: 24000, 29.97: 30000, 47.952: 48000,
              59.94: 60000, 59.9401: 60000, 119.88: 120000, 119.8801: 120000}

# Lumetri Color property indices, verified on Premiere 26.3. Names repeat inside Lumetri (Basic and Creative both
# have Saturation, etc.), so set_effect_property by name hits the wrong one: address by index.
LUMETRI = {"temperature": 14, "tint": 15, "saturation": 16, "exposure": 19, "contrast": 20, "highlights": 21,
           "shadows": 22, "whites": 23, "blacks": 24}
LOOKS = {"bw": {"saturation": 0}, "xerox": {"saturation": 0, "contrast": 45, "blacks": -20}}
KEYFRAME_PROPS = {"position": ("Motion", "Position"), "scale": ("Motion", "Scale"), "rotation": ("Motion", "Rotation"),
                  "opacity": ("Opacity", "Opacity"), "cropLeft": ("Motion", "Crop Left"),
                  "cropRight": ("Motion", "Crop Right"), "cropTop": ("Motion", "Crop Top"),
                  "cropBottom": ("Motion", "Crop Bottom")}
TRACK_NAME_FORBIDDEN = set('\\/:*?"<>|')     # Premiere answers these with a blocking "Invalid Track Name" dialog
MARKER_TYPES = ("comment", "chapter", "segmentation", "weblink")
# EXIF orientations 5-8 store the picture rotated by 90 degrees: displayed width and height are swapped
EXIF_TRANSPOSED = {5, 6, 7, 8}


class BuildError(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


def live_build_hold(project, target):
    """For the length of a live build: an `interactive` reservation in the host resource broker (heavy jobs of every
    session back off; the same build cannot run twice) and a display/idle power assertion (a slept display must not
    stall the connector). Taken before the client opens, so a deferral sends nothing to Premiere."""
    import contextlib
    import power_assertion
    import resource_broker

    @contextlib.contextmanager
    def hold():
        with contextlib.ExitStack() as stack:
            try:
                stack.enter_context(resource_broker.reservation(
                    "premiere-build:%s:%s" % (Path(project).resolve() if project else "-", target), "interactive",
                    cores=1, mem_gb=1.0, wait_max=300, command="native_build %s" % target))
            except resource_broker.REFUSALS as e:
                raise BuildError("host resources: %s. Nothing was sent to Premiere" % e, e.code) from e
            except Exception as e:   # the broker itself is unavailable: never block Premiere on it (warned)
                print("native_build: resource broker unavailable; the build proceeds without a host reservation "
                      "(run `resource-broker status`): %s" % e, file=sys.stderr, flush=True)
            stack.enter_context(power_assertion.held())
            yield
    return hold()


class Paused(BuildError):
    """The run stopped on purpose at a safe boundary (exit 8): the host is not safe for more native work, or the
    operation bound was reached. The journal holds the last verified checkpoint; --resume continues from it.
    Nothing was retried and nothing further was sent to Premiere."""

    def __init__(self, message, info):
        super().__init__(message, host_memory.EXIT_PAUSED)
        self.info = info


def track_name(name):
    """A track name Premiere accepts without a modal dialog."""
    return "".join("-" if ch in TRACK_NAME_FORBIDDEN else ch for ch in str(name)).strip() or "TRACK"


def oriented_size(width, height, rotation=0, exif_orientation=1):
    """Displayed size of a stored frame: a +-90/270 degree rotation (video side data) or an EXIF orientation of
    5-8 (photos) swaps width and height. ffprobe reports the stored size; Premiere places the displayed one."""
    turned = (round(float(rotation or 0)) % 180 == 90) != (int(exif_orientation or 1) in EXIF_TRANSPOSED)
    return (float(height), float(width)) if turned else (float(width), float(height))


def normalise_markers(markers):
    """Plan markers to add_markers arguments: `t` is accepted for `time`, an unknown type becomes a comment, and
    empty fields are dropped."""
    out = []
    for m in markers:
        t = m.get("time", m.get("t"))
        if t is None:
            raise BuildError(f"marker {m!r} has no time")
        mk = dict(time=t, name=m.get("name", ""), comment=m.get("comment"),
                  type=m.get("type") if m.get("type") in MARKER_TYPES else "comment",
                  color=m.get("color"), duration=m.get("duration"))
        out.append({k: v for k, v in mk.items() if v is not None})
    return out


def frame_rate(value):
    """Canonical rate for Premiere's decimal aliases or an explicit rational rate."""
    try:
        rate = float(Fraction(str(value)))
    except (ValueError, ZeroDivisionError, OverflowError):
        raise BuildError(f"invalid frame rate {value!r}") from None
    for alias, numerator in NTSC_RATES.items():
        if abs(rate - alias) < 0.000001:
            return numerator / 1001
    if not math.isfinite(rate) or rate <= 0:
        raise BuildError(f"invalid frame rate {value!r}")
    return rate


def checkpoint_limits(item_count, physical_mb):
    """Conservative production defaults pending the disposable performance sweep."""
    memory_cap = (25 if not physical_mb or physical_mb < 16 * 1024 else
                  50 if physical_mb < 32 * 1024 else
                  100 if physical_mb < 64 * 1024 else 200)
    timeline_cap = 25 if item_count > 400 else 50 if item_count > 150 else 200
    cap = min(memory_cap, timeline_cap)
    return min(cap, 50), cap


def frame_number(t, fps):
    return round(float(t) * fps)


def snap(t, fps):
    """Keep enough precision to send the same sequence-frame tick to Premiere."""
    return frame_number(t, fps) / fps


AUDIO_FADE_SILENCE_DB = -96
AUDIO_MIN_RAMP_FRAMES = 2
# Connector clip boundaries and key times are read back rounded to four decimal places.
AUDIO_TIME_ROUNDING = 0.00005


def audio_automation_values(item):
    def numeric(value, field, maximum=None, minimum=None):
        if (type(value) not in (int, float) or not -sys.float_info.max <= value <= sys.float_info.max
                or (maximum is not None and value > maximum) or (minimum is not None and value < minimum)):
            raise BuildError(f"{item['src']}: invalid audio {field} {value!r}")
        return value

    gain, fin, fout = (0 if item.get(k) is None else item[k] for k in ("gain", "fin", "fout"))
    envelope = [] if item.get("env") is None else item["env"]
    if not isinstance(envelope, (list, tuple)):
        raise BuildError(f"{item['src']}: audio env must contain [seconds, dB] pairs")
    for pair in envelope:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise BuildError(f"{item['src']}: audio env must contain [seconds, dB] pairs")
        numeric(pair[0], "env time")
        numeric(pair[1], "env gain", maximum=15)
    return (numeric(gain, "gain", maximum=15), numeric(fin, "fin", minimum=0),
            numeric(fout, "fout", minimum=0), envelope)


class BoundaryRejected(BuildError):
    """The connector refused a Volume key at a clip boundary: place_audio recovers once by itself."""


# The connector's native wording (Premiere 26.5.3, connector 1.2.0, 2026-12-11): a key exactly at the clip end is
# accepted, a negative time is clamped to the start, and a key past the end is refused "Time 2.5s is outside the clip".
BOUNDARY_WORDS = re.compile(r"boundar|at the (?:start|end) of the clip|clip edge|exactly at|outside the clip", re.I)


def audio_volume_keys(gain, fin, fout, envelope, start, end, fps, guard_frames=0):
    """One Level curve relative to the placed clip, with space for each ramp and an exclusive end. `guard_frames`
    keeps the first and last key that many whole frames inside the clip (for connectors that reject a key at, or
    rounding to, a clip boundary)."""
    duration = end - start
    origin = max(0, start + AUDIO_TIME_ROUNDING + 1e-8) + guard_frames / fps
    last_frame = math.floor((duration + 2 * AUDIO_TIME_ROUNDING) * fps) - 1 - 2 * guard_frames
    last_frame = min(max(0, last_frame), math.ceil((end - AUDIO_TIME_ROUNDING - origin) * fps) - 1)
    if last_frame < 0:
        return []

    spacing = AUDIO_MIN_RAMP_FRAMES
    head = max(spacing, round(min(fin, duration) * fps)) if fin else 0
    # Keep the ordinary fade-out knee at end - fout and reserve the last frame for silence.
    tail = max(spacing, round(min(fout, duration) * fps) - 1) if fout else 0
    if last_frame < spacing * (bool(head) + bool(tail)):
        head = tail = 0
    elif head and tail and head + tail > last_frame - spacing:
        head = min(max(spacing, round(last_frame * head / (head + tail))), last_frame - spacing)
        tail = last_frame - head
    else:
        head = min(head, last_frame)
        tail = min(tail, last_frame)

    fade_keys = {}
    if head:
        fade_keys.update({0: AUDIO_FADE_SILENCE_DB, head: gain})
    if tail:
        fade_keys.update({last_frame - tail: gain, last_frame: AUDIO_FADE_SILENCE_DB})
    # An explicit envelope level may override a knee, while the fade endpoints stay silent.
    candidates = {min(last_frame, round(dt * fps)): db for dt, db in envelope
                  if 0 <= dt <= duration + 2 * AUDIO_TIME_ROUNDING}
    keys = dict(fade_keys)
    previous = -spacing
    for frame, db in sorted(candidates.items()):
        if not head <= frame <= last_frame - tail:
            continue
        if frame - previous < spacing or any(0 < abs(frame - k) < spacing for k in fade_keys):
            continue
        keys[frame] = db
        previous = frame
    return [(origin + frame / fps, db) for frame, db in sorted(keys.items())]


def volume_db_matches(actual, target):
    return type(actual) in (int, float) and abs(actual - target) <= 0.0001


def completed_volume_keys(current, keys, clip_id):
    """Match observed Level keys to a subset of the planned curve without guessing at duplicates."""
    if not isinstance(current, dict) or not ("keyframes" in current or "volumeDb" in current):
        raise BuildError(f"audio clip {clip_id}: could not read back the Volume level", 2)
    observed = current.get("keyframes", [])
    if not isinstance(observed, list):
        raise BuildError(f"audio clip {clip_id}: could not read back its Volume keyframes", 2)
    if not keys and "keyframes" in current:
        raise BuildError(f"audio clip {clip_id}: expected static Volume but the clip is animated; "
                         "review the clip before resuming the build", 2)
    completed = set()
    for key in observed:
        time = key.get("time") if isinstance(key, dict) else None
        index = next((i for i, (t, db) in enumerate(keys) if type(time) in (int, float)
                      and abs(t - time) <= AUDIO_TIME_ROUNDING + 1e-8
                      and volume_db_matches(key.get("value"), db)), None)
        if index is None or index in completed:
            raise BuildError(f"audio clip {clip_id}: existing Volume keys differ from the planned curve; "
                             "review the clip or rebuild in a new sequence", 2)
        completed.add(index)
    return completed


def picture_tier(item):
    if item.get("under_picture") or item.get("role") == "background":
        return "background"
    if item["kind"] == "mov":
        return "gfx"
    if item.get("role") in PICTURE_TIERS:
        return item["role"]
    if item.get("role") in ("tile", "grid"):
        return "panel"
    return {"clip": "picture", "img": "photo", "photo": "photo"}.get(item["kind"], "photo")


def audio_tier(item):
    role = (item.get("role") or "spine").lower()
    if "crowd" in role or "secondary" in role:
        return "secondary"
    if "amb" in role or "room" in role:
        return "ambience"
    return "spine"


def overlaps(a, b, fps):
    return (frame_number(a["t0"], fps) < frame_number(b["t1"], fps)
            and frame_number(b["t0"], fps) < frame_number(a["t1"], fps))


def allocate(items, tiers, tier_of, fps, base=0):
    """Greedy interval lanes per tier, tiers stacked bottom to top.

    Returns ({item index: absolute track index}, {tier: (first track, count)}, next free track)."""
    out, tier_tracks = {}, {}
    for tier in tiers:
        lanes = []                                      # end time of the last item on each lane
        members = sorted((i for i, x in enumerate(items) if tier_of(x) == tier), key=lambda i: (items[i]["t0"], i))
        for i in members:
            it = items[i]
            start = frame_number(it["t0"], fps)
            end_frame = frame_number(it["t1"], fps)
            for li, end in enumerate(lanes):
                if start >= end:
                    lanes[li] = end_frame
                    out[i] = base + li
                    break
            else:
                lanes.append(end_frame)
                out[i] = base + len(lanes) - 1
        if lanes:
            tier_tracks[tier] = (base, len(lanes))
        base += len(lanes)
    return out, tier_tracks, base


def pack_graphics(layers, fps):
    """Order-preserving packing by z_order: each layer goes on the lowest lane that is above every overlapping
    layer of lower (or equal, earlier) z and free in time. Returns a lane per layer, in input order."""
    order = sorted(range(len(layers)), key=lambda i: (layers[i].get("z", 0), i))
    lanes, lane_of = [], {}
    for pos, i in enumerate(order):
        g = layers[i]
        floor = max([lane_of[j] + 1 for j in order[:pos] if overlaps(g, layers[j], fps)] or [0])
        lane = floor
        while lane < len(lanes) and any(overlaps(g, h, fps) for h in lanes[lane]):
            lane += 1
        if lane == len(lanes):
            lanes.append([])
        lanes[lane].append(g)
        lane_of[i] = lane
    return [lane_of[i] for i in range(len(layers))], len(lanes)


def parse_video_info(text):
    """'1080 x 1920 (1.0)' from get_project_item_info's 'Video Info' -> (1080.0, 1920.0)."""
    try:
        w, h = str(text).split(" (")[0].split(" x ")
        return float(w), float(h)
    except ValueError:
        raise BuildError(f"cannot read dimensions from Video Info {text!r}", 2)


def cover_fit(src_w, src_h, box, anchor=(0.5, 0.5)):
    """Scale, crop and centre that make a source of Premiere's own dimensions cover `box` = [x, y, w, h].

    Premiere's dimensions can differ from ffprobe's (a portrait JPEG's EXIF orientation), so pass the dimensions
    from get_project_item_info. Crops are percent of the source; Premiere crops around the anchor point, so the
    centre moves by x = box_cx - (cropL - cropR)/100 * displayW/2 (and the same vertically)."""
    bx, by, bw, bh = box
    ax, ay = anchor
    scale = max(bw / src_w, bh / src_h)
    dw, dh = src_w * scale, src_h * scale
    ox, oy = (dw - bw) / dw * 100, (dh - bh) / dh * 100
    # float noise can leave -1e-15 on an exact fit; the connector rejects any negative crop
    crop = {k: max(0.0, v) for k, v in {"l": ox * ax, "r": ox * (1 - ax), "t": oy * ay, "b": oy * (1 - ay)}.items()}
    x = bx + bw / 2 - (crop["l"] - crop["r"]) / 100 * dw / 2
    y = by + bh / 2 - (crop["t"] - crop["b"]) / 100 * dh / 2
    return round(scale * 100, 3), crop, x, y


def package_photos(pkgs, gfx_bin="03 Graphics"):
    """{plan video id: replacement} from the packages' photos[]: a PNG already sized to its box."""
    subst = {}
    for sp in pkgs:
        spec = json.loads(Path(sp).read_text())
        root = Path(sp).resolve().parent
        for ph in spec.get("photos", []):
            if ph.get("plan_video") in subst:
                raise BuildError(f"two packages replace plan video {ph['plan_video']!r}")
            bx, by, bw, bh = ph["box_xywh_px"]
            subst[ph["plan_video"]] = dict(src=Path(ph["file"]).name, path=str(root / ph["file"]),
                                           bin=f"{gfx_bin}/{spec.get('id', Path(sp).resolve().parent.name)} photos",
                                           x=bx + bw / 2, y=by + bh / 2, keyframes=ph.get("native_keyframes", []))
    return subst


def layer_path(spec_root, file, project=None):
    """A package layer next to its spec, else under the project root (specs may reference earlier packages)."""
    for base in (spec_root, project):
        if base is not None and (Path(base) / file).exists():
            return str(Path(base) / file)
    raise BuildError(f"layer file missing: {file} (looked next to the spec and under the project root)")


def snap_source(item, fps, key_in="sourceIn", key_out="sourceOut"):
    """Put a plan's source in-point on the sequence frame grid, moving an explicit out-point by the same amount so the
    span is unchanged. Premiere lands an off-grid in-point a frame early (variable-frame-rate phone copies did, native
    build 2026-12-11), and the readback then fails. A canonical source (source_sha256) keeps its own source grid."""
    if item.get("source_sha256") or item.get(key_in) is None:
        return item
    start = float(item[key_in])
    if not math.isfinite(start):
        return item                                   # source_range refuses it with the item's name
    shift = snap(start, fps) - start
    if not shift:
        return item
    item = dict(item, **{key_in: start + shift})
    if item.get(key_out) is not None:
        item[key_out] = float(item[key_out]) + shift
    return item


def load_plan(plan_path, pkgs, fps=None, project=None, gfx_bin="03 Graphics", *, plan_data=None):
    plan = json.loads(Path(plan_path).read_text() if plan_data is None else plan_data)
    fps = frame_rate(fps if fps is not None else (plan.get("fps") or 30))
    if "size" not in plan:
        raise BuildError("plan has no size [W, H]")
    subst = package_photos(pkgs, gfx_bin)
    vids = []
    for v in plan.get("video", []):
        if v["kind"] == "mov":
            continue                                  # graphics layers come from package specs
        v = snap_source(dict(v, t0=snap(v["t0"], fps), t1=snap(v["t1"], fps)), fps)
        if "anchor" in v and "crop_anchor" not in v:
            v["crop_anchor"] = v["anchor"]
        if v.get("id") is not None and v["id"] in subst:
            ph = subst.pop(v["id"])
            # the package PNG is the treated photo at its box size: 100 %, no crop, no look, its own keyframes
            v = dict(v, kind="photo", src=ph["src"], path=ph["path"], bin=ph["bin"], x=ph["x"], y=ph["y"], scale=100,
                     box=None, crop=None, cropLR=0, cropTB=0, look=None, lumetri=None, motion=[], slide=None,
                     keyframes=ph["keyframes"], freeze_at=None, sourceIn=0, sourceOut=None)
        elif v.get("freeze_at") is not None:
            v["still"] = True                         # extracted at build time (the connector has no frame hold)
        vids.append(v)
    if subst:
        raise BuildError(f"package photos name plan videos that do not exist: {sorted(subst)}")
    for sp in pkgs:
        spec = json.loads(Path(sp).read_text())
        root = Path(sp).resolve().parent
        for g in spec.get("graphics_layers", []):
            vids.append(snap_source(dict(kind="mov", src=Path(g["file"]).name, path=layer_path(root, g["file"], project),
                             id=g.get("id") or f"gfx:{g['file']}@{snap(g['seq_in'], fps)}", role=g.get("role"),
                             t0=snap(g["seq_in"], fps), t1=snap(g["seq_out"], fps), sourceIn=g.get("src_in", 0),
                             sourceOut=g.get("src_out"), z=g.get("z_order", 0),
                             under_picture=g.get("under_picture", False), keyframes=g.get("native_keyframes", [])),
                                    fps))
    auds = [snap_source(dict(a, t0=snap(a["t0"], fps), t1=snap(a["t1"], fps)), fps) for a in plan.get("audio", [])]
    for it in vids + auds:
        if it["t1"] <= it["t0"]:
            raise BuildError(f"{it.get('src')}: t1 {it['t1']} is not after t0 {it['t0']}")
    return plan, fps, vids, auds


def verify_source_digests(items, hashes, storage_check):
    """Check declared media identity before passing the files to Premiere."""
    for item in items:
        if digest := item.get("source_sha256"):
            storage_check()
            got = hashes.identity(item["path"]) if item.get("path") else None
            if not isinstance(digest, str) or not got or got["sha256"] != digest.lower():
                raise BuildError(f"{item['src']}: cannot verify the declared source SHA-256 against the file", 2)



def director_intent_preflight(a, vids=None, auds=None, *, hashes=None):
    """The director's hard requirements (intent.py ledger in editing/brief.json) refuse the build before Premiere
    is touched: a rejected source or range (also through a freeze frame or a rendered composition), a missing
    required inclusion, an unconfirmed person as a named introduction, or unexplained silence of requested camera
    sound. A hard exclusion that cannot be verified (an unreadable source, a derived file without lineage)
    also refuses: the unidentified file may be the rejected one."""
    if not a.project or not (Path(a.project) / "editing" / "brief.json").is_file():
        return
    import intent
    root = Path(a.project).resolve()
    written = json.loads(Path(a.plan).read_text())
    items = intent.load_items(root, film=written.get("film"))        # a plan may name its film in a shared project
    if not items:
        return
    written = {"video": [v for v in written.get("video", []) if v.get("kind") != "mov"],   # placeholders: resolved below
               "audio": written.get("audio", [])}
    try:          # both what the plan names and what load_plan resolved (package layers and photo substitutions)
        uses = intent.uses_from_plan(written, Path(a.plan).resolve().parent, a.media_root)
        if vids is not None:
            uses += intent.uses_from_plan({"video": vids, "audio": auds}, Path(a.plan).resolve().parent, a.media_root)
    except ValueError as e:
        raise BuildError(f"director intent: {e}", 1) from None
    participants = intent._jload(intent.meta_dir(root) / "participants.json", {"participants": {}})["participants"]
    results = intent.check(root, uses, items, hashes or intent.Hashes(root), participants)
    for r in results:
        if r["strength"] == "hard" and r["status"] == "unverified":
            print(f"native_build: director requirement {r['id']} unverified: " + "; ".join(dict.fromkeys(r["uncertain"])),
                  file=sys.stderr)
    bad = [r for r in results if intent.blocks_build(r)]
    if bad:
        raise BuildError("director requirements violated, nothing was built: " + "; ".join(
            f"{r['id']} {r['kind']} '{r['text']}' {r['status']}" + "".join(f" [{x['item']} at {x['timeline'][0]}-{x['timeline'][1]} s]"
                                                          for x in r["locations"][:2]) for r in bad)
            + "".join(f" ({u})" for r in bad for u in dict.fromkeys(r["uncertain"][:1]))
            + " (change the plan, give the unreadable sources a readable `path` or --media-root, record lineage with "
              "intent.py lineage, or record newer director feedback with intent.py supersede)", 2)


def extract_stills(vids, plan_path, media_root=None, stills_bin="02 Photos/Stills", *, storage_check=None, hashes=None):
    """Before any Premiere call: every freeze_at clip becomes a PNG of that exact source frame (the connector has
    no frame hold), kept in `stills/` next to the plan. A missing source, a failed extraction or a frame past the
    end stops the build here, before anything is created."""
    out_dir = Path(plan_path).resolve().parent / "stills"
    root = Path(media_root) if media_root else Path(plan_path).resolve().parent
    for k, v in enumerate(vids):
        if not v.get("still"):
            continue
        if storage_check:
            storage_check()
        src = Path(v["path"]) if v.get("path") else root / v["src"]
        if not src.is_file():
            raise BuildError(f"{v['src']}: freeze_at needs the source file (plan `path` or --media-root); {src} not found")
        at = float(v["freeze_at"])
        source_identity = hashes.identity(src) if hashes is not None else None
        if hashes is not None and not source_identity:
            raise BuildError(f"{v['src']}: could not verify the freeze frame source", 2)
        seek = f"{at:.12f}"
        identity = str(src.resolve())
        if source_identity:
            identity += f":{source_identity['sha256']}:{seek}"
        tag = hashlib.sha256(identity.encode()).hexdigest()[:16] if source_identity else (
            hashlib.sha1(identity.encode()).hexdigest()[:8])
        png = out_dir / f"{src.stem}_{tag}_f{at:.3f}.png"
        if hashes is not None or not png.is_file() or png.stat().st_size == 0:
            out_dir.mkdir(exist_ok=True)
            tmp = png.with_name(png.stem + ".part.png")
            r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", seek, "-i", str(src), "-frames:v", "1",
                                str(tmp)], capture_output=True, text=True)
            if storage_check:
                storage_check()
            if r.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
                tmp.unlink(missing_ok=True)
                raise BuildError(f"{v['src']}: no frame extracted at freeze_at {at} (past the end?) "
                                 f"{r.stderr.strip()[-200:]}")
            if hashes is not None and hashes.identity(src) != source_identity:
                tmp.unlink(missing_ok=True)
                raise BuildError(f"{v['src']}: freeze frame source changed during extraction", 2)
            os.replace(tmp, png)                       # never leave a truncated still to be reused
        vids[k] = dict(v, kind="photo", src=png.name, path=str(png), bin=stills_bin, sourceIn=0, sourceOut=None,
                       still=False)
        if v.get("source_sha256"):
            with png.open("rb") as stream:
                vids[k]["source_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
    return vids


def explicit_layout(items, tracks, kind, fps):
    """Allocate declared native tracks for a canonical adapter plan."""
    scoped = [t for t in tracks if t["kind"] == kind]
    lanes = {t["id"]: i for i, t in enumerate(scoped)}
    mapping, ends = {}, {}
    for i, item in sorted(enumerate(items), key=lambda row: row[1]["t0"]):
        track = item.get("track_id")
        if track not in lanes:
            raise BuildError(f"{item.get('id')}: no declared {kind} track {track!r}")
        start = frame_number(item["t0"], fps)
        if track in ends and start < ends[track]:
            raise BuildError(f"{item.get('id')}: overlaps another item on explicit track {track!r}")
        ends[track] = frame_number(item["t1"], fps)
        mapping[i] = lanes[track]
    return mapping, {t["id"]: (i, 1) for i, t in enumerate(scoped)}, len(scoped)


def layout(vids, auds, fps, tracks=None):
    """Use adapter track IDs when provided and existing tier allocation for legacy plans."""
    if tracks is not None:
        return (*explicit_layout(vids, tracks, "video", fps), *explicit_layout(auds, tracks, "audio", fps))
    pic = [i for i, v in enumerate(vids) if picture_tier(v) != "gfx"]
    gfx = [i for i, v in enumerate(vids) if picture_tier(v) == "gfx"]
    pmap, vt, nv = allocate([vids[i] for i in pic], PICTURE_TIERS, picture_tier, fps)
    vmap = {pic[k]: track for k, track in pmap.items()}
    lanes, ng = pack_graphics([vids[i] for i in gfx], fps)
    for k, i in enumerate(gfx):
        vmap[i] = nv + lanes[k]
    if ng:
        vt["gfx"] = (nv, ng)
    nv += ng
    amap, at, na = allocate(auds, AUDIO_TIERS, audio_tier, fps)
    return vmap, vt, nv, amap, at, na


def source_range(item, kind, fps):
    """Source seconds at normal speed. Still images have a synthetic source range."""
    still = kind == "video" and (item.get("kind") in ("img", "photo") or item.get("still"))
    start = 0.0 if still else float(item.get("sourceIn", 0) or 0)
    frames = frame_number(item["t1"], fps) - frame_number(item["t0"], fps)
    duration = frames / fps
    explicit_end = item.get("sourceOut") if not still else None
    end = start + duration if explicit_end is None else float(explicit_end)
    if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end):
        raise BuildError(f"{item['src']}: invalid source range {start}–{end}")
    if abs(end - start - duration) > 2 * PLAN_MARK_ROUNDING:
        raise BuildError(f"{item['src']}: source range duration {end - start:.6f}s differs from "
                         f"the {duration:.6f}s timeline span at normal speed")
    if item.get("source_sha256"):
        return start, end                      # canonical source grid, independent of the timeline rate
    grid_start = snap(start, fps)
    if abs(grid_start - start) <= PLAN_MARK_ROUNDING:
        start = grid_start
    return start, start + duration


def is_still(item, kind):
    return kind == "video" and (item.get("kind") in ("img", "photo") or bool(item.get("still")))


def expected_clip(item, kind, track, fps, node_id=None):
    sin, sout = source_range(item, kind, fps)
    want = dict(name=item["src"], trackType=kind, trackIndex=track, start=snap(item["t0"], fps),
                end=snap(item["t1"], fps), sourceIn=sin, sourceOut=sout, projectItemId=node_id)
    if is_still(item, kind):
        want.update(still=True, frame=1 / fps)
    return want


def clip_differences(expected, actual):
    fields = ("trackType", "trackIndex", "projectItemId")
    differences = [f"{k} expected {expected[k]!r}, got {actual.get(k)!r}"
                   for k in fields if expected.get(k) is not None and str(expected[k]) != str(actual.get(k))]
    still = bool(expected.get("still"))
    for key in ("start", "end", "sourceIn", "sourceOut"):
        if key not in expected or (still and key in ("sourceIn", "sourceOut")):
            continue          # a still has no source timing of its own (Premiere reports it from 3600 s; see STILL_*)
        value = actual.get(key)
        if not isinstance(value, (int, float)) or not math.isfinite(value):
            differences.append(f"{key} expected {expected[key]:.6f}s, got {value!r}")
        elif still and key == "end":
            # STILL_SHORT_FRAME: Premiere conforms a still to its own 29.97 fps item timebase, so N sequence frames
            # at 30 fps arrive as N-1. A still may end at most one sequence frame early, never late.
            short = expected[key] - value
            if short < -READBACK_SECONDS or short > float(expected.get("frame") or 0) + READBACK_SECONDS:
                differences.append(f"{key} expected {expected[key]:.6f}s (a still may end one frame early), "
                                   f"got {value!r}")
        elif abs(value - expected[key]) > READBACK_SECONDS:
            differences.append(f"{key} expected {expected[key]:.6f}s, got {value!r}")
    if actual.get("enabled") is False or actual.get("disabled"):
        differences.append("clip is disabled")
    return differences


def readback(placed, clips, n_video, n_audio, fps, evidence=None):
    """Compare actual clip IDs, exact bounds, source ranges, tracks and item counts."""
    by_id = {c["clipId"]: c for c in clips}
    problems = []
    for item, cid, track in placed:
        c = by_id.get(cid)
        if not c:
            problems.append(f"missing {item['src']} @{item['t0']}")
            continue
        expected = (evidence or {}).get(cid) or expected_clip(item, c.get("trackType"), track, fps)
        if mismatch := clip_differences(expected, c):
            problems.append(f"{item['src']} at {item['t0']:.6f}s: " + "; ".join(mismatch))
    nv = sum(1 for c in clips if c.get("trackType") == "video")
    na = sum(1 for c in clips if c.get("trackType") == "audio")
    if nv != n_video:
        problems.append(f"video items {nv} != plan {n_video}")
    if na != n_audio:
        problems.append(f"audio items {na} != plan {n_audio}")
    return problems


def timeline_fingerprint(clips):
    fields = ("clipId", "projectItemId", "trackType", "trackIndex", "start", "end", "sourceIn", "sourceOut",
              "enabled", "disabled")
    rows = [tuple(c.get(key) for key in fields) for c in sorted(clips, key=lambda clip: str(clip["clipId"]))]
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


def check_open_project(call, expect_name, project_root):
    """The open project must be the expected one: its name, a path inside the project root, and no other project
    open. Anything else stops before any mutation (never switch projects)."""
    info = call("get_project_info") or {}
    name, path = info.get("name"), info.get("path")
    if name != expect_name:
        raise BuildError(f"the open project is {name!r}, not {expect_name!r}: stop, never switch projects", 7)
    root = Path(project_root).resolve()
    try:
        inside = path and Path(path).resolve().is_relative_to(root)
    except (OSError, ValueError):
        inside = False
    if not inside:
        raise BuildError(f"the open project {path!r} is not inside the project root {str(root)!r} "
                         "(a backup or copy with the same name?): stop, never switch projects", 7)
    others = [o for o in info.get("openProjects") or [] if o.get("path") != path]
    if others:
        raise BuildError(f"other projects are open ({', '.join(str(o.get('name')) for o in others)}): "
                         "ask the director to close them", 7)
    return info




class SaveUnverified(BuildError):
    def __init__(self, why):
        super().__init__(f"the save could not be verified: {why}", 2)
        self.why = why


def save_and_verify(call, expect_project, project_root, before=None, require_write=False):
    """Save the open project and prove it: still the expected project (name, path inside the project root, nothing
    else open) before and after, `before()` (lease and active-sequence checks) passes, and the project file on disk is
    non-empty and was written by this save. Returns {path, bytes}; raises SaveUnverified. Shared by the build's
    checkpoints and by native_retention, so both stand on the same verified save."""
    info = check_open_project(call, expect_project, project_root)
    path = Path(info.get("path") or "")
    if require_write:
        previous = path.stat()
    started = time.time()
    if before:
        before()
    call("save_project")
    after = check_open_project(call, expect_project, project_root)
    try:
        st = path.stat()
    except OSError as e:
        raise SaveUnverified(f"the project file {str(path)!r} cannot be read after the save ({e.__class__.__name__})")
    if after.get("path") != info.get("path"):
        raise SaveUnverified("the open project changed during the save")
    if require_write and (st.st_ino, st.st_mtime_ns, st.st_size) == (
            previous.st_ino, previous.st_mtime_ns, previous.st_size):
        raise SaveUnverified("the project file did not change during the save")
    if st.st_size <= 0:
        raise SaveUnverified(f"the project file {str(path)!r} is empty after the save")
    if st.st_mtime < started - 2:
        raise SaveUnverified(f"the project file {str(path)!r} was not written by the save (modified "
                             f"{time.time() - st.st_mtime:.0f}s ago)")
    return {"path": str(path), "bytes": st.st_size}


def read_generation(project):
    """The project-lease generation this session holds now (lease.json), recorded once at the start of a run."""
    try:
        g = json.loads((Path(project) / ".film-editor" / "lease.json").read_text()).get("generation")
    except (OSError, ValueError, AttributeError):
        return None
    return g if isinstance(g, int) else None


def check_lease(project, generation=None):
    """The build mutates Premiere: this session must hold the Premiere lease (and, with `generation`, the project
    lease at the generation recorded at the start: a takeover in between fails the check)."""
    cmd = [sys.executable, str(Path(__file__).resolve().parent / "session.py"), "check", "--project", str(project),
           "--premiere"] + (["--generation", str(generation)] if generation is not None else [])
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise BuildError("this session does not hold the Premiere lease (`session.py check --premiere`): "
                         + (r.stdout + r.stderr).strip()[-400:] + " Nothing further was sent to Premiere.", 7)


def assumed_lease(flag):
    """--assume-lease [FILE], tests against a fake server only: with a FILE the lease counts as lost once the file
    says 'lost' (the fake server writes it after N mutations). Without one nothing is checked."""
    if os.environ.get("SPLICE87_APP_BOUNDARY") != "fake":
        raise BuildError("assumed Premiere leases require the isolated fake-connector test boundary", 7)
    if not isinstance(flag, str):
        return None

    def check():
        if Path(flag).is_file() and "lost" in Path(flag).read_text():
            raise BuildError("the (assumed) Premiere lease was lost: nothing further was sent to Premiere", 7)
    return check


def spec_hash(item):
    """Identity of an item's content apart from where it sits: a change of anything but t0/t1/track is a change
    of the clip itself (source, in/out, transform, keyframes, look, audio treatment)."""
    body = {k: v for k, v in item.items() if k not in ("t0", "t1")}
    return hashlib.sha1(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:12]


def item_key(kind, item, index):
    return f"{kind}:{item['id']}" if item.get("id") is not None else f"{kind}:@{index}"


def bump_name(name):
    """'SEQ v07' -> 'SEQ v08' (the last vNN in the name; the digits keep their width)."""
    hits = list(re.finditer(r"v(\d+)", name))
    if not hits:
        raise BuildError(f"{name!r} has no version number (vNN) to bump: pass --to with the next version's name", 1)
    m = hits[-1]
    return name[:m.start(1)] + str(int(m.group(1)) + 1).zfill(len(m.group(1))) + name[m.end(1):]


def journal_path(project, name):
    safe = re.sub(r"[^A-Za-z0-9._ -]", "_", name).strip() or "sequence"
    return Path(project) / ".film-editor" / "builds" / f"{safe}.jsonl"


# Journal events a run writes before its first mutation intent. A journal holding only these was refused by a
# preflight (media, facts) or stopped before sending anything: a plain re-run of the same name is safe.
NOTHING_SENT_EVENTS = frozenset({"start", "halt", "facts", "working-copy"})


class Journal:
    """Append-only JSONL of every mutation step, written BEFORE (intent) and AFTER (done, with returned ids) it
    runs, and fsynced: a crash or a timeout leaves the last intent without a done. path=None keeps it in memory."""

    def __init__(self, path, storage_check=None):
        self.storage_check = storage_check
        self.path = Path(path) if path else None
        self.records, self.state = [], {}
        if self.path and self.path.is_file():
            for line in self.path.read_text().splitlines():
                try:
                    self._add(json.loads(line))
                except ValueError:
                    continue                             # a line cut short by the crash itself

    def _add(self, rec):
        self.records.append(rec)
        key = rec.get("key")
        if rec.get("ev") == "intent":
            self.state[key] = {"intent": rec}             # a new intent supersedes an earlier done
        elif rec.get("ev") == "done":
            self.state.setdefault(key, {})["done"] = rec

    def append(self, **rec):
        if self.storage_check:
            self.storage_check()
        self.append_unchecked(**rec)

    def append_unchecked(self, **rec):
        """Append without the storage check: only for the storage-pause record itself, written after the caller
        established that the production directory is still the one pinned at start."""
        rec = dict(rec, t=time.strftime("%Y-%m-%dT%H:%M:%S"))
        self._add(rec)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a") as f:
                f.write(json.dumps(rec, default=str) + "\n")
                f.flush()
                os.fsync(f.fileno())

    def intent(self, key, **info):
        self.append(ev="intent", key=key, **info)

    def done(self, key, **result):
        self.append(ev="done", key=key, **result)

    def rotate(self):
        """Set a finished build's journal aside (its sequence no longer exists): a new build starts a clean one."""
        if self.storage_check:
            self.storage_check()
        if self.path and self.path.is_file():
            self.path.rename(self.path.with_name(f"{self.path.stem}.{time.strftime('%Y%m%dT%H%M%S')}.old"))
        self.records, self.state = [], {}

    def last(self, ev):
        return next((r for r in reversed(self.records) if r.get("ev") == ev), None)


def guard_of(journal, key, explicit=0):
    """Frames the Volume keys of the audio item journaled under KEY stay inside its clip. An explicit
    --key-guard-frames applies to every clip. The automatic guard comes from the journal's `key-guard-auto` events:
    the clip that triggered one and every clip completed after the first event are guarded; a clip completed before it
    was keyed without the guard. An event never applies to a clip it did not cover."""
    if explicit or key is None:
        return int(explicit or 0)
    recs = journal.records
    events = [(i, r) for i, r in enumerate(recs) if r.get("ev") == "key-guard-auto"]
    if not events:
        return 0
    if any(r.get("key") == key for _i, r in events):
        return int(events[0][1].get("frames") or 1)
    last = max((i for i, r in enumerate(recs) if r.get("ev") == "done" and r.get("key") == key), default=None)
    if last is not None and last < events[0][0]:
        return 0
    return int(events[0][1].get("frames") or 1)


def resolve_guard(project, name, item_id, explicit=0, depth=0):
    """The effective guard of audio item ITEM_ID as it sits in the sequence NAME, following the update chain back to the
    build that keyed it: a build journal answers for its own `a:<id>` keys; an update journal answers for the clips it
    placed itself (`u:a:<id>`), and for a clip it carried over uses the guard recorded when the update began, else
    asks the sequence it was updated from. Fails closed: a chain that is too deep or a missing, empty or rotated
    journal is a refusal, never "no guard"."""
    if explicit:
        return int(explicit)

    def cannot(why):
        raise BuildError(f"cannot establish the key guard of clip {item_id!r}: {why}; rebuild the sequence or pass "
                         "--key-guard-frames N (0 for none)", 2)
    path = journal_path(project, name)
    j = Journal(path)
    if not j.records:
        cannot(f"the journal of {name!r} ({path}) is missing or empty")
    upd = j.last("update")
    if upd is None:
        return guard_of(j, f"a:{item_id}")
    if f"u:a:{item_id}" in j.state and j.state[f"u:a:{item_id}"].get("done"):
        return guard_of(j, f"u:a:{item_id}")
    recorded = (upd.get("guards") or {}).get(str(item_id))
    if recorded is not None:
        return int(recorded)
    if depth > 50:
        cannot("the update chain is longer than 50 sequences")
    if not upd.get("source"):
        cannot(f"the update of {name!r} names no source sequence")
    return resolve_guard(project, upd["source"], item_id, 0, depth + 1)


class CallStats:
    """What a build costs the connector: calls, clip records and bytes returned, time spent waiting."""

    def __init__(self):
        self.calls, self.rows, self.bytes, self.secs = {}, 0, 0, 0.0
        self.by_bytes = {}

    def record(self, tool, result, secs):
        self.calls[tool] = self.calls.get(tool, 0) + 1
        self.secs += secs
        try:
            size = len(json.dumps(result, default=str))
            self.bytes += size
            self.by_bytes[tool] = self.by_bytes.get(tool, 0) + size
        except (TypeError, ValueError):
            pass
        if isinstance(result, dict):
            for key in ("clips", "placed", "items"):
                if isinstance(result.get(key), list):
                    self.rows += len(result[key])

    def as_dict(self):
        return dict(calls=sum(self.calls.values()), by_tool=dict(sorted(self.calls.items())),
                    clip_records_returned=self.rows, response_bytes=self.bytes,
                    bytes_by_tool=dict(sorted(self.by_bytes.items(), key=lambda kv: -kv[1])[:5]), connector_seconds=round(self.secs, 3))


class Progress:
    """Concise, rate-limited progress for a long native build: one stderr line and an atomically replaced JSON file
    (`builds/<name>.progress.json`) that a harness can poll without touching Premiere. Phase changes, pauses and
    stops are always written; steady-state updates at most every `every` seconds."""

    def __init__(self, path, total, every=20.0, stream=None, clock=time.monotonic, storage_check=None):
        self.path, self.total, self.every, self.stream, self.clock = path, total, every, stream, clock
        self.storage_check = storage_check
        self.phase, self.done, self.blocker, self.last_write = "starting", 0, None, None
        self.window = []                          # (clock, items done): recent throughput
        self.started = clock()

    def update(self, phase=None, done=None, ops=0, last_save=None, host=None, blocker=None, force=False,
               unchecked=False):
        now = self.clock()
        changed = (phase is not None and phase != self.phase) or (blocker != self.blocker)
        if phase is not None:
            self.phase = phase
        if done is not None:
            self.done = done
            self.window = [w for w in self.window if now - w[0] <= 300] + [(now, done)]
        self.blocker = blocker
        if not (force or changed or self.last_write is None or now - self.last_write >= self.every):
            return None
        self.last_write = now
        rate = None
        if len(self.window) >= 2 and self.window[-1][0] > self.window[0][0]:
            rate = round((self.window[-1][1] - self.window[0][1]) / (self.window[-1][0] - self.window[0][0]) * 60, 1)
        sample = (host or {}).get("sample", {})
        swap = sample.get("swap_used_mb")
        rec = dict(phase=self.phase, items_done=self.done, items_total=self.total, operations=ops,
                   last_verified_save=last_save and dict(ops=last_save["ops"], placed=last_save["placed"], t=last_save["t"]),
                   items_per_minute=rate, memory_pressure=sample.get("pressure"),
                   swap_used_gb=None if swap is None else round(swap / 1024, 2),
                   swap_growth_gb=(host or {}).get("swap_growth_gb"), blocker=self.blocker,
                   elapsed_s=round(now - self.started))
        if self.path:
            if self.storage_check and not unchecked:
                self.storage_check()
            try:
                tmp = Path(str(self.path) + ".tmp")
                tmp.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_text(json.dumps(rec) + "\n")
                os.replace(tmp, self.path)
            except OSError:
                pass
        if self.stream:
            save = rec["last_verified_save"]
            print(f"[build] {rec['phase']} {rec['items_done']}/{rec['items_total']} items, {ops} ops"
                  f" | save {'@' + str(save['placed']) + ' items' if save else 'none yet'}"
                  f" | {rec['items_per_minute'] if rec['items_per_minute'] is not None else '?'}/min"
                  f" | pressure {rec['memory_pressure'] if rec['memory_pressure'] is not None else '?'}"
                  f" swap {rec['swap_used_gb'] if rec['swap_used_gb'] is not None else '?'} GB"
                  f" (+{rec['swap_growth_gb'] if rec['swap_growth_gb'] is not None else '?'})"
                  + (f" | BLOCKED: {rec['blocker']}" if rec["blocker"] else ""), file=self.stream, flush=True)
        return rec


# every connector tool the builder calls that changes Premiere (reads are never counted or gated)
MUTATING = {"create_bin", "import_media", "create_sequence", "move_project_item", "set_active_sequence", "add_tracks",
            "rename_track", "overwrite_clip", "unlink_clip", "remove_clip", "set_clip_transform",
            "set_keyframe_interpolation", "apply_effect", "set_effect_property", "set_clip_volume", "fade_clip_volume",
            "add_markers", "set_track_locked", "remove_empty_tracks", "save_project", "clone_sequence",
            "create_checkpoint", "trim_clip"}
# calls that move, add or remove timeline clips (the others change effects, levels, markers or the project file)
GEOMETRY = {"overwrite_clip", "unlink_clip", "remove_clip", "remove_empty_tracks", "clone_sequence",
            "set_active_sequence", "create_sequence", "trim_clip"}
ID_TARGETED = {"unlink_clip", "remove_clip", "set_clip_transform", "set_keyframe_interpolation", "apply_effect",
               "set_effect_property", "set_clip_volume", "fade_clip_volume"}
PROJECT_MUTATIONS = {"create_bin", "import_media", "create_sequence", "move_project_item", "set_active_sequence",
                     "clone_sequence"}
UNVERIFIED = ("the step was started, never confirmed, and its effect cannot be read back from Premiere "
              "(it may or may not have applied; repeating it could duplicate it). Check it in Premiere, then run "
              "again with --resume --redo-unverified to repeat it, or bump the version")
IMPORT_TIMEOUT_HELP = (
    "Premiere did not finish the import in {secs:g}s. {arrived} Check for a modal dialog "
    "(offline media, a codec or save prompt, a warning, a crash report) or a busy import. Have the operator "
    "identify the blocker and verify the original volumes and Premiere media state before resuming. "
    "Nothing was retried. --resume reads the project, reuses what "
    "arrived and imports only what is missing, in batches of --import-batch.")


class Builder:
    def __init__(self, client, plan, fps, vids, auds, args, journal=None, lease=None, gate=None, progress=None):
        self.s, self.plan, self.fps, self.vids, self.auds, self.a = client, plan, fps, vids, auds, args
        self.nodes, self.dims, self.bins = {}, {}, set()
        self.canonical_sources = {it["src"]: (it["path"], it["source_sha256"]) for it in (*vids, *auds)
                                  if "source_sha256" in it}
        self.source_digests = {}
        self.j = journal or Journal(None)
        self.lease = lease                       # callable: raises BuildError(.., 7) when the lease is not held
        self.every = max(1, int(getattr(args, "lease_every", 10) or 10))
        self.since = 0                           # mutations since the last lease check
        self.lean_scope = False                  # inside a lean placement: its own overwrite/unlink/remove keep the model
        self.halted = None                       # once set, nothing more is sent to Premiere
        self.working_copies = []                 # working_copy.substitute rows: journaled before any import
        self.resume = bool(getattr(args, "resume", False))
        self.redo = bool(getattr(args, "redo_unverified", False))
        self._clips = None
        self.claimed = set()
        self.pfx = ""
        self.seqname = getattr(args, "name", None)
        self.seqid = None
        self.reused = []
        self.placement_evidence = {}
        self.gate = gate                         # host_memory.MemoryGate or None (unit tests of other behaviour)
        self.ops = 0                             # native mutation attempts in this invocation, including saves
        self.max_ops = max(0, int(getattr(args, "max_ops", 0) or 0))
        self.ckpt_every = max(0, int(getattr(args, "checkpoint_every", 0) or 0))
        self.ckpt_mark = 0                       # ops at the last checkpoint
        self.last_checkpoint = None              # verified checkpoint from this invocation
        self.confirmed_removals = set()
        self.last_level = None
        self.stats = CallStats()
        self.progress = progress or Progress(None, len(vids) + len(auds), every=0, stream=None)
        self.host = {}
        self.repair = bool(getattr(args, "repair", False))
        self.middle_slot = bool(getattr(args, "middle_slot", False))
        self.middle_key = None                   # the one repair placement allowed to land before a later neighbour
        self.duration = None                     # the sequence duration of the last full read, when reported
        self.repaired = []
        self.project_path = None
        self.light_active = None                 # None until the first routine check tells whether get_project_info names the active sequence
        self.production = bool(getattr(args, "production", False))   # a real build: verified saves are mandatory
        self.last_save = None                    # the last verified save: {ops, placed, path, bytes, t}
        self.active_ops = -1
        self.active_every = max(1, int(getattr(args, "active_every", 5) or 5))
        self.lean = bool(getattr(args, "lean_reads", True))   # verify placements from single-clip reads between syncs
        self.model = None                        # {clipId: record}: the timeline as of the last full read, kept current by lean placements
        self.sync_ops = 0                        # ops at the last full read of the timeline

    def build_signature(self, vmap, amap):
        opts = [getattr(self.a, name, None) for name in ("bin", "limiter_ceiling", "remove_empty_tracks")]
        data = (self.plan, self.fps, self.vids, self.auds, vmap, amap, opts)
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    def require_signature(self, record, signature):
        if not record or record.get("signature") != signature:
            raise BuildError("the resume journal lacks a matching build plan and layout. "
                             "Re-run with the original effective plan or build a new version", 2)

    # ---- the connector, gated ----
    def call(self, tool, **kw):
        if self.halted:
            raise self.halted
        if tool in MUTATING:
            if tool not in PROJECT_MUTATIONS:
                # position-targeted calls always re-check the active sequence; clip-ID-targeted ones at most
                # every --active-every mutations (the ID names the clip, and each position-targeted call between them
                # re-checks)
                if self.active_ops == self.ops:
                    pass                     # verified moments ago and nothing was sent since
                elif self.active_ops < 0 or tool not in ID_TARGETED or self.ops - self.active_ops >= self.active_every:
                    self.verify_active()
            self.tick()
            self._clips = None
            if tool in GEOMETRY and not self.lean_scope:
                self.model = None                # a change the local model cannot account for: the next read resyncs
        elif self.since >= self.every:
            self.verify_lease()
        started = time.monotonic()
        try:
            result = self.s.call_json(tool, **kw)
            self.stats.record(tool, result, time.monotonic() - started)
            return result
        except prc.ClientError as e:
            if e.code in (4, 5):                 # Premiere or the server is not answering: send nothing more
                self.halted = e
            raise

    def verify_lease(self):
        if self.lease:
            try:
                self.lease()
            except BuildError as e:
                self.halted = e
                raise
        self.since = 0

    def tick(self):
        if self.since >= self.every:
            self.verify_lease()
        self.since += 1
        self.ops += 1

    # ---- host resources: memory gate, bounded batches, verified checkpoints ----
    def report_progress(self, placed=None, phase=None, force=False, blocker=None):
        done = len(placed) if placed is not None else None
        self.progress.update(phase=phase, done=done, ops=self.ops, last_save=self.last_save, host=self.host,
                             blocker=blocker, force=force)

    def pause(self, reason, detail, placed=None):
        self.report_progress(placed, force=True, blocker=f"{reason}: {detail}")
        cp = self.j.last("checkpoint")
        info = dict(reason=reason, detail=detail, ops=self.ops, placed=len(placed) if placed is not None else None,
                    checkpoint=cp and {k: cp.get(k) for k in ("t", "ops", "placed", "verified", "saved")})
        self.j.append(ev="pause", **info)
        raise Paused(f"paused ({reason}): {detail}. Nothing was retried and no further build mutations were sent to Premiere. "
                     "Wait for the host to recover (or have the production harness act on the application), then "
                     "run again with --resume: it continues from the last verified checkpoint", info)

    def guard_host(self, placed=None):
        """Ask the memory gate whether more native work may start. A stop pauses the run; a warning is journaled
        once per change so the trend is on record."""
        if not self.gate:
            return None
        v = self.gate.observe(self.ops)
        base = self.gate.baseline_swap
        swap = v.sample.get("swap_used_mb")
        self.host = dict(sample=v.sample, swap_growth_gb=None if swap is None or base is None
                         else round((swap - base) / 1024, 2))
        self.report_progress(placed)
        if v.level != self.last_level:
            self.j.append(ev="memory", ops=self.ops, **v.as_dict())
            self.last_level = v.level
        if not v.ok:
            self.pause("memory", "; ".join(v.reasons), placed)
        return v

    def placed_problems(self, placed, clips):
        """Per-item readback of what this run placed (counts are not compared: a surgical update's clone also holds
        items the run never touched)."""
        mine = [p for p in readback(placed, clips, 0, 0, self.fps, self.placement_evidence)
                if not p.startswith(("video items", "audio items"))]
        pics = [item for item, _, track in placed if item in self.vids and picture_tier(item) != "gfx"]
        found = media_presence.check_timeline(pics, clips, project_ids=self.nodes, offline_items=self.offline_items())
        return mine + [f"{f['id']}: {f['where']}: {f['problem']}" for f in found]

    def checkpoint(self, placed, why, *, removal_inventory=None, removed_ids=()):
        """Read the timeline back, compare every placed item with the journal, and record a durable checkpoint
        (clip IDs and a timeline fingerprint). The project is saved only when the run was authorized to save."""
        self.verify_active(strong=True)
        self._clips = None
        if self.model is not None:
            self.resync_check("checkpoint")
            clips = self._clips
        else:
            clips = self.actual()
        problems = self.placed_problems(placed, clips)
        fingerprint = timeline_fingerprint(clips)
        if removal_inventory is not None and fingerprint != timeline_fingerprint(removal_inventory.values()):
            problems.append("the surviving timeline differs from the verified surgical removal inventory")
        if problems:
            self.j.append(ev="checkpoint", why=why, ops=self.ops, placed=len(placed), verified=False, saved=False,
                          problems=problems[:20])
            raise BuildError("checkpoint readback disagrees with the journal: " + "; ".join(problems[:5])
                             + (f" (+{len(problems) - 5} more)" if len(problems) > 5 else ""), 6)
        before_save_ops = self.ops
        saved = None
        if self.a.save or self.production:
            saved = self.durable_save(placed)
        clip_ids = removal_inventory if removal_inventory is not None else (cid for _, cid, _ in placed)
        summary = dict(why=why, ops=self.ops, before_save_ops=before_save_ops, interval_ops=self.ops - self.ckpt_mark,
                       placed=len(placed), verified=True, saved=bool(saved))
        self.j.append(ev="checkpoint", **summary, save=saved, fingerprint=fingerprint, clipIds=sorted(map(str, clip_ids)),
                      removedIds=sorted(map(str, self.confirmed_removals.union(removed_ids))),
                      removalPhase=removal_inventory is not None)
        self.check_journal_on_disk()
        self.ckpt_mark = self.ops
        self.last_checkpoint = summary

    def durable_save(self, placed, *, require_write=False):
        """Save the project and verify it: the open project is still the expected one (name, path inside the
        project root, nothing else open), the lease is still held, and the project file on disk is non-empty and
        was written by this save. Anything else stops the build: a checkpoint that cannot be shown saved is not one."""
        a = self.a
        try:
            saved = save_and_verify(self.call, a.expect_project, a.project,
                                    before=lambda: (self.verify_lease(), self.verify_active()), require_write=require_write)
        except SaveUnverified as e:
            self.j.append(ev="checkpoint", why="save", ops=self.ops, placed=len(placed), verified=True, saved=False,
                          problem=e.why)
            raise BuildError(f"checkpoint save could not be verified: {e.why}. Nothing further was sent; inspect the "
                             "project in Premiere before continuing", 2)
        path, st = Path(saved["path"]), saved
        self.last_save = dict(ops=self.ops, placed=len(placed), path=str(path), bytes=st["bytes"],
                              t=time.strftime("%Y-%m-%dT%H:%M:%S"))
        return self.last_save

    def check_journal_on_disk(self):
        """The journal on disk must say exactly what this run believes: same record count, same last record."""
        if not self.j.path:
            return
        disk = Journal(self.j.path)
        if len(disk.records) != len(self.j.records) or disk.records[-1:] != self.j.records[-1:]:
            raise BuildError(f"the build journal {self.j.path} does not match this run ({len(disk.records)} records "
                             f"on disk, {len(self.j.records)} in memory): another process wrote to it or the disk "
                             "refused a write. Nothing further was sent", 2)

    def boundary(self, placed, *, removal_inventory=None, removed_ids=()):
        """Guard both placement and removal phases at a complete operation boundary."""
        can_checkpoint = bool(placed) or removal_inventory is not None

        def checkpoint(why):
            self.checkpoint(placed, why, removal_inventory=removal_inventory, removed_ids=removed_ids)

        try:
            self.guard_host(placed)
        except Paused:
            if can_checkpoint and self.ckpt_every and self.ops - self.ckpt_mark >= self.ckpt_every:
                try:                             # best effort: do not leave a due checkpoint unsaved
                    checkpoint("before pause")
                except (BuildError, prc.ClientError):
                    pass
            raise
        if self.ckpt_every and self.ops - self.ckpt_mark >= self.ckpt_every and can_checkpoint:
            checkpoint("periodic")
            self.guard_host(placed)
        if self.max_ops and self.ops >= self.max_ops:
            if can_checkpoint and self.ops != self.ckpt_mark:
                checkpoint("operation bound")
            self.pause("operation bound", f"{self.ops} native mutations attempted (threshold {self.max_ops}), "
                       f"{len(placed)} items placed", placed)

    def check_resume_checkpoint(self):
        """A resume must not build on a timeline older than its last verified checkpoint (an unsaved project
        reopened, an undo, a recycle without a save): the checkpointed clips must still be there."""
        cp = self.j.last("checkpoint")
        if not cp or not cp.get("verified"):
            return
        have = {str(c["clipId"]) for c in self.actual()}
        planned_later = set()
        if cp.get("removalPhase") or cp.get("removedIds"):
            index = next(i for i, record in reversed(list(enumerate(self.j.records))) if record is cp)
            after = self.j.records[index + 1:]
            planned_later = {str(r["clipId"]) for r in after if r.get("ev") == "intent"
                             and str(r.get("key", "")).startswith("u:rm:") and r.get("clipId") is not None}
        gone = [cid for cid in cp.get("clipIds", []) if cid not in have and cid not in planned_later]
        resurrected = have.intersection(cp.get("removedIds", []))
        if resurrected:
            raise BuildError(f"checkpoint mismatch: {len(resurrected)} checkpointed removals have reappeared. "
                             "Inspect the saved project before resuming the update", 2)
        if gone:
            raise BuildError(f"checkpoint mismatch: {len(gone)} of {len(cp.get('clipIds', []))} clips recorded at the "
                             "last verified checkpoint are not on the timeline (Premiere may have reopened an older "
                             "saved state). Nothing was changed. Inspect the project in Premiere; if the state was lost, "
                             "build a new version rather than resuming onto it", 2)

    def actual(self):
        """Premiere's real timeline of the active sequence (re-read after any mutation)."""
        if self._clips is None:
            snapshot = self.call("get_timeline_clips", trackType="all")
            if self.seqid is not None and snapshot.get("sequence") != self.seqname:
                raise BuildError(f"timeline readback is for {snapshot.get('sequence')!r}, expected {self.seqname!r}", 2)
            self._clips = snapshot["clips"]
            duration = snapshot.get("duration")
            self.duration = duration if type(duration) in (int, float) else None
            self.sync(self._clips)
        return self._clips

    def sync(self, clips):
        """A full read is authoritative: it becomes the model."""
        self.model = {c["clipId"]: c for c in clips}
        self.sync_ops = self.ops

    def drift(self, live):
        """Differences between a full read and the model the lean placements maintained (anything the builder did
        not do itself: a clamped overwrite, a hand edit, a vanished clip)."""
        if self.model is None:
            return []
        now = {c["clipId"]: c for c in live}
        out = [f"clip {cid} is missing" for cid in self.model if cid not in now]
        out += [f"unexpected clip {cid} ({c.get('name')} {c.get('trackType')} {c.get('trackIndex')})"
                for cid, c in now.items() if cid not in self.model]
        for cid, c in self.model.items():
            if cid in now:
                out += [f"clip {cid} ({c.get('name')}): {d}" for d in clip_differences(c, now[cid])]
        return out

    def resync_check(self, why):
        """The bounded authoritative read: compare the whole timeline with the model, refuse on any drift."""
        before = self.model
        self._clips = None
        live = self.actual() if before is None else self.call("get_timeline_clips", trackType="all")["clips"]
        if before is not None:
            self.model, found = before, self.drift(live)
            if found:
                self.j.append(ev="drift", why=why, problems=found[:20])
                raise BuildError("the timeline no longer matches what this build placed: " + "; ".join(found[:5])
                                 + (f" (+{len(found) - 5} more)" if len(found) > 5 else "")
                                 + ". Inspect the timeline before continuing", 2 if self.resume else 6)
            self._clips = live
            self.sync(live)

    def view(self, fresh_item):
        """The clips a placement decides on: the model between bounded full reads (lean), else a full read."""
        if not (self.lean and fresh_item):
            return self.actual()
        bound = self.ckpt_every or 50
        if self.model is None:
            return self.actual()
        if self.ops - self.sync_ops >= bound:
            self.resync_check("bounded verification")
        return list(self.model.values())

    def lean_arrivals(self, result, clips):
        """After an overwrite: the model plus the clips the connector says it created, each read once by ID. Falls
        back to a full read (and turns lean reads off) when the connector's clip record lacks a compared field."""
        known = {c["clipId"] for c in clips}
        fresh = []
        for rep in result.get("placed", []):
            cid = rep.get("clipId")
            if cid is None or cid in known:
                continue
            try:
                info = self.call("get_clip_info", clipId=cid)
            except (BuildError, prc.ClientError) as e:
                # the connector reported a clip it cannot read back: the picture may be gone while its linked audio
                # stayed. The full timeline is authoritative and names what is really there.
                self.j.append(ev="reported-clip-unreadable", clipId=cid, message=str(e)[:200])
                return self.actual()
            needed = (set(clips[0]) if clips else set()) | set(LEAN_FIELDS) | {"name"}
            needed |= {k for k in info if k in media_presence.OFFLINE_FLAGS + media_presence.ONLINE_FLAGS
                       + ("mediaStatus",)}               # a lean arrival keeps the offline state it was reported with
            missing = sorted(k for k in needed if k not in info or (k in LEAN_FIELDS and info[k] is None))
            if missing:
                self.lean = False
                self.j.append(ev="lean-off", reason="get_clip_info lacks " + ",".join(missing))
                return self.actual()
            fresh.append({k: v for k, v in info.items() if k in needed})      # same keys as a timeline read
        for c in fresh:
            self.model[c["clipId"]] = c
        return list(self.model.values())

    def seq_info(self):
        return self.named_sequence(self.call("get_sequences"), self.seqname)

    def named_sequence(self, sequences, name):
        matches = [q for q in sequences if q["name"] == name]
        if len(matches) > 1:
            raise BuildError(f"multiple sequences are named {name!r}: resolve the ambiguity before building", 2)
        return matches[0] if matches else None

    def ensure_sequence(self, key, create):
        sequences = self.call("get_sequences")
        current = self.named_sequence(sequences, self.seqname)
        state = self.j.state.get(key, {})
        done = state.get("done")
        if done:
            if not current or not done.get("id") or str(done["id"]) != str(current["id"]):
                raise BuildError(f"{self.seqname!r} no longer matches the journaled sequence ID", 2)
            return current
        intent = state.get("intent")
        if intent:
            raise BuildError(f"creation of {self.seqname!r} has no connector receipt; "
                             "review the project and build a new version", 2)
        if current:
            raise BuildError(f"{self.seqname!r} exists without a recorded creation attempt", 2)
        self.j.intent(key, name=self.seqname)
        result = create()
        current = self.seq_info()
        if not current or str(result.get("id")) != str(current["id"]):
            raise BuildError(f"Premiere did not return the expected new sequence ID for {self.seqname!r}", 2)
        self.j.done(key, id=current["id"])
        return current

    def checkpoint_copy(self, key, label):
        """create_checkpoint, journaling the one sequence it adds (when it adds one) as this build's temporary sequence:
        the ownership record native_retention needs to remove it later, only with this build's own sequence. A step that
        adds anything else is journaled as unattributed, and what it added stays the director's."""
        before = {str(q.get("id")) for q in self.call("get_sequences")}
        self.call("create_checkpoint", label=label)
        new = [q for q in self.call("get_sequences") if str(q.get("id")) not in before and str(q.get("id")) != str(self.seqid)]
        if len(new) == 1 and isinstance(new[0].get("id"), str) and label.casefold() in str(new[0].get("name")).casefold():
            self.j.append(ev="temp-sequence", key=key, id=new[0]["id"], name=new[0]["name"], of=self.seqid,
                          ofName=self.seqname)
        elif new:
            self.j.append(ev="temp-sequence-unattributed", key=key,
                          sequences=[dict(id=q.get("id"), name=q.get("name")) for q in new])
        return {}

    # ---- journalled steps ----
    def step(self, key, info, do, verify=None, safe=False, adopt=None):
        """Run one mutation under the journal and the reconcile rules.

        verify() reads Premiere and returns a result dict when the step's effect is present, else None. A done step
        whose effect is still there is skipped; one whose effect is gone is repeated. A started step (intent
        without done) is adopted when its effect is present, repeated when it is verifiably absent or `safe`
        (idempotent), and otherwise STOPS the build: it is never repeated blindly."""
        st = self.j.state.get(key, {})
        if st.get("done"):
            if verify is None:
                return st["done"]
            found = verify()
            if found:
                return dict(st["done"], **found)
        elif st.get("intent"):
            found = verify() if verify else None
            if found:
                if adopt:
                    adopt(found)
                self.j.done(key, reconciled=True, **found)
                return found
            if verify is None and not safe and not self.redo:
                raise BuildError(f"step {key}: {UNVERIFIED}", 2)
        elif self.resume and verify is not None:
            found = verify()
            if found:
                if adopt:
                    adopt(found)
                self.j.done(key, reconciled=True, **found)
                return found
        self.j.intent(key, **info)
        result = do() or {}
        self.j.done(key, **result)
        return result

    # ---- bins and imports ----
    def ensure_bin(self, path):
        """Create the bin (and its parents) when no bin of that name exists yet. Premiere may accept a second bin
        with the same name, so an existing one is never created again."""
        parts = [p for p in str(path).split("/") if p]
        for k in range(1, len(parts) + 1):
            sub = "/".join(parts[:k])
            if sub in self.bins:
                continue
            leaf = parts[k - 1]
            hits = [h for h in self.call("find_project_items", query=leaf, type="bin") if h.get("name") == leaf]
            with_path = [h for h in hits if any(key in h for key in ("path", "binPath", "treePath"))]
            if with_path:      # path-aware answer: only the bin at this path counts
                hits = [h for h in with_path if any(str(h.get(key, "")).strip("/") == sub
                                                    for key in ("path", "binPath", "treePath"))]
            # without paths in the answer a same-named bin elsewhere counts as this one (never a duplicate bin)
            if not hits:
                self.j.intent(f"bin:{sub}")
                try:
                    self.call("create_bin", name=leaf, parentBinPath="/".join(parts[:k - 1]))
                except prc.ClientError as e:
                    if e.code != 2:                # a tool error is reported by the import that follows
                        raise
                self.j.done(f"bin:{sub}")
            self.bins.add(sub)

    def source_digest(self, path):
        st = os.stat(path)
        key = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        if key not in self.source_digests:
            with open(path, "rb") as stream:
                self.source_digests[key] = hashlib.file_digest(stream, "sha256").hexdigest()
        return self.source_digests[key]

    @staticmethod
    def matching_source_path(expected, reported):
        return bool(expected and reported and os.path.realpath(reported) == os.path.realpath(expected)
                    and os.path.isfile(reported))

    def canonical_source(self, src, reported_path, expected, sha256):
        if not self.matching_source_path(expected, reported_path) or self.source_digest(reported_path) != sha256:
            raise BuildError(f"the native source for {src!r} does not match its verified path and digest", 2)
        return {"path": os.path.realpath(reported_path), "sha256": sha256}

    def verify_canonical_inputs(self):
        for src, (path, sha256) in self.canonical_sources.items():
            self.canonical_source(src, path, path, sha256)
            hits = self.lookup(src, path)
            if len(hits) > 1:
                raise BuildError(f"the canonical source {src!r} matches multiple project items", 2)

    def observed_sources(self, placed, clips):
        """Verify declared media identities against the project items on the actual clips."""
        live = {clip["clipId"]: clip for clip in clips}
        evidence, cached = {}, {}
        for item, clip_id, _ in placed:
            src, path = item["src"], item.get("path")
            has_digest = "source_sha256" in item
            if not path and not has_digest:
                continue  # name-only items have no declared file identity to verify
            sha256 = item.get("source_sha256")
            node_id = live[clip_id].get("projectItemId")
            key = (src, node_id, path, has_digest, sha256)
            if key not in cached:
                if node_id is None:
                    raise BuildError(f"native clip {item.get('id', src)!r} has no verified project item ID", 6)
                info = self.call("get_project_item_info", nodeId=node_id)
                if info.get("offline") or info.get("nodeId") not in (None, node_id):
                    raise BuildError(f"native clip {item.get('id', src)!r} has an offline or incorrect project item", 6)
                reported_path = info.get("mediaPath")
                if has_digest:
                    identity = self.canonical_source(src, reported_path, path, sha256)
                else:
                    if not self.matching_source_path(path, reported_path):
                        raise BuildError(f"the native source for {src!r} does not match its verified path", 2)
                    identity = {"path": os.path.realpath(reported_path)}
                cached[key] = {"projectItemId": node_id, **identity}
            if item.get("id") is not None:
                evidence[item["id"]] = cached[key]
        return evidence

    def lookup(self, src, path=None):
        """Project items named `src`. find_project_items reports {name, nodeId, type, bin?, mediaPath?, offline?}
        and no size. With the plan's local `path` an item is reusable when its mediaPath resolves to the same file
        (realpath), or to another file on disk with identical content (size, then SHA-256). An offline item, one
        without a media path or whose file is gone is not reusable, and neither is one from a different file: stop
        rather than import a duplicate."""
        candidates = [h for h in self.call("find_project_items", query=src) if h.get("type") != "bin"]
        if src in self.canonical_sources:
            key = unicodedata.normalize("NFC", src).casefold()
            hits = [h for h in candidates if unicodedata.normalize("NFC", h["name"]).casefold() == key]
            for hit in hits:
                if hit.get("offline") or not hit.get("nodeId"):
                    raise BuildError(f"the canonical source {src!r} is offline or lacks a project item ID", 2)
                self.canonical_source(src, hit.get("mediaPath"), *self.canonical_sources[src])
            return hits
        hits = [h for h in candidates if h["name"] == src]
        if path:
            size = os.path.getsize(path) if os.path.isfile(path) else None
            for h in hits:
                mp = h.get("mediaPath")
                if h.get("offline") or not mp or not os.path.isfile(mp):
                    raise BuildError(f"the project item {src!r} is not reusable ({'offline' if h.get('offline') else 'no readable media path'}"
                                     f"{': ' + mp if mp else ''}): relink or remove it in Premiere. Not importing a "
                                     "duplicate", 2)
                if os.path.realpath(mp) != os.path.realpath(path):
                    held = os.path.getsize(mp)
                    if held != size:
                        why = f"{held} bytes, not {size}"
                    elif file_sha256(mp) != file_sha256(path):
                        why = f"same size, {held} bytes, but different content"
                    else:
                        continue
                    raise BuildError(f"the project already holds {src!r} from {mp}, a different file than {path} "
                                     f"({why}): rename one so the plan names one item", 2)
        return hits

    def node(self, src, path=None, bin_path=None):
        if src in self.nodes:
            return self.nodes[src]
        hits = self.lookup(src, path)
        if not hits and path:
            target = bin_path or self.a.gfx_bin
            self.ensure_bin(target)
            self.import_files([(src, path)], target)
            hits = self.lookup(src, path)
        if not hits:
            raise BuildError(f"project item not found: {src}", 2)
        if len(hits) > 1:
            raise BuildError(f"{len(hits)} project items are named {src!r}: rename or remove the duplicates so the "
                             "plan names one item", 2)
        self.nodes[src] = hits[0]["nodeId"]
        return self.nodes[src]

    def preflight_facts(self):
        """Before assembly, a plan that makes claims is checked against its evidence. A contradiction stops the build
        before anything is sent; unresolved evidence is reported and journaled, and decides nothing here (a
        definitive delivery decides it)."""
        if not fact_check.applies(self.plan):
            return
        candidates = [self.a.facts] if getattr(self.a, "facts", None) else [
            Path(self.a.plan).with_name("facts-inventory.json")]
        if self.a.project:
            candidates.append(Path(self.a.project) / "editing" / "facts-inventory.json")
        path = next((Path(c) for c in candidates if c and Path(c).is_file()), None)
        try:
            inventory = json.loads(path.read_text()) if path else {"sources": []}
        except (OSError, ValueError) as e:
            raise BuildError(f"the facts inventory {path} is not readable JSON ({e})", 2)
        rep = fact_check.check(self.plan, inventory, "assembly")
        self.facts = dict(inventory=str(path) if path else None, ok=rep["ok"],
                          contradictions=sum(1 for x in rep["findings"] if x["class"] == "contradiction"),
                          unresolved=sum(1 for x in rep["findings"] if x["class"] == "unresolved"),
                          exceptions=len(rep["exceptions"]))
        self.j.append(ev="facts", **self.facts)
        if not rep["ok"]:
            shown = "; ".join(x["message"] for x in rep["findings"] if x["severity"] == "fail")[:600]
            raise BuildError(f"the plan contradicts its evidence ({shown}). Nothing was sent to Premiere; fix the plan, "
                             "mark deliberate cases `illustrative`, or record an approved fact_exceptions entry", 2)
        if self.facts["unresolved"] and not path:
            print(f"[facts] {self.facts['unresolved']} claim(s) have no evidence inventory (facts-inventory.json): unresolved",
                  file=sys.stderr)

    def preflight_media(self):
        """Before anything is imported or placed: every sourced file must exist, decode and be an encoding the
        application imports (a progressive JPEG, a CMYK JPEG, a truncated file). Nothing is sent on a finding."""
        found = media_presence.preflight_plan(dict(video=self.vids, audio=self.auds), decode=True)
        if found:
            shown = "; ".join(f"{f.get('src') or f['where']}: {f['problem']} -> {f['fix']}" for f in found[:6])
            raise BuildError(f"{len(found)} source file(s) cannot be imported as they are ({shown}"
                             f"{'; ...' if len(found) > 6 else ''}). Nothing was sent to Premiere. "
                             "Fix the sources (media_presence.py preflight --plan PLAN lists all)"
                             + ("" if getattr(self.a, "working_copies", False) else
                                ", or rerun with --working-copies to place verified working copies of the pictures "
                                "a copy can fix (working_copy.py; the originals are not changed)"), 2)

    def import_all(self):
        """Reuse what the project already holds (by name, media path and size), import the rest in small batches."""
        self.preflight_facts()
        self.preflight_media()
        for src, (path, sha256) in self.canonical_sources.items():
            self.canonical_source(src, path, path, sha256)
        want = {}
        for it in list(self.vids) + list(self.auds):
            if it.get("path") and it["src"] not in want:
                want[it["src"]] = (it["path"], it.get("bin") or self.a.gfx_bin)
        todo = {}
        for src, (path, bin_path) in want.items():
            hits = self.lookup(src, path)
            if len(hits) > 1:
                raise BuildError(f"{len(hits)} project items are named {src!r}: rename or remove the duplicates so "
                                 "the plan names one item", 2)
            if hits:
                self.nodes[src] = hits[0]["nodeId"]
                self.reused.append(src)
            else:
                todo.setdefault(bin_path, []).append((src, path))
        size = max(1, int(getattr(self.a, "import_batch", 8) or 8))
        for bin_path, files in todo.items():
            self.ensure_bin(bin_path)
            for k in range(0, len(files), size):
                self.import_files(files[k:k + size], bin_path)

    def import_files(self, chunk, bin_path):
        """One batch import with its own timeout. The lease is verified first. A timeout reads back what arrived,
        journals it, and stops with exit 4: never retried automatically."""
        self.verify_lease()
        self.guard_host()
        names = [n for n, _ in chunk]
        key = f"import:{bin_path}:" + hashlib.sha1("|".join(names).encode()).hexdigest()[:8]
        secs = float(getattr(self.a, "import_timeout", 300) or 300)
        self.j.intent(key, bin=bin_path, files=[p for _, p in chunk])
        try:
            self.call("import_media", _timeout=secs, filePaths=[p for _, p in chunk], targetBinPath=bin_path)
        except prc.ClientError as e:
            if e.code != 4:
                raise
            arrived, known = [], True
            for n, p in chunk:
                try:
                    if [h for h in self.s.call_json("find_project_items", _timeout=20, query=n)
                            if h["name"] == n and h.get("type") != "bin"]:
                        arrived.append(n)
                except prc.ClientError:
                    known = False
                    break
            self.j.append(ev="timeout", key=key, arrived=arrived if known else None,
                          missing=[n for n in names if n not in arrived] if known else None)
            seen = (f"{len(arrived)} of {len(names)} files had arrived ({', '.join(arrived) or 'none'})."
                    if known else "The project could not be read afterwards (Premiere is still blocked).")
            raise prc.ClientError(IMPORT_TIMEOUT_HELP.format(secs=secs, arrived=seen), 4)
        for src, path in chunk:
            hits = self.lookup(src, path)
            if len(hits) != 1:
                raise BuildError(f"after the import, {len(hits)} project items are named {src!r}", 2)
            self.nodes[src] = hits[0]["nodeId"]
        self.j.done(key, imported=names)

    def source_dims(self, nid):
        if nid not in self.dims:
            self.dims[nid] = parse_video_info(self.call("get_project_item_info", nodeId=nid).get("Video Info", ""))
        return self.dims[nid]

    def keyframes(self, v):
        """Package keyframes plus plan motion[], re-based from the plan's position and scale to the placed ones
        (cover-fit moves the centre and changes the scale)."""
        kfs = list(v.get("keyframes") or [])
        px, py = v.get("plan_xy") or (None, None)
        psc = v.get("plan_scale")
        for m in v.get("motion") or []:
            for k in m["keys"]:
                val = k["v"]
                if m["prop"] == "position" and px is not None and "x" in v:
                    val = [val[0] - px + v["x"], val[1] - py + v["y"]]
                elif m["prop"] == "scale" and psc:
                    val = val * v["scale"] / psc
                kfs.append({"prop": m["prop"], "t_seq": k["t"], "value": val, "ease": k.get("ease", "linear")})
        return kfs

    def geometry(self, v, cid):
        """Transform, crop, slide and keyframes: absolute values, so repeating it is harmless."""
        # motion[] keys are in plan coordinates: relative to the plan's x/y and scale, or, for a boxed item
        # without them, to the box centre and 100 %
        box = v.get("box")
        if "x" in v:
            plan_xy = (v["x"], v["y"])
        elif box:
            plan_xy = (box[0] + box[2] / 2, box[1] + box[3] / 2)
        else:
            plan_xy = (None, None)
        v = dict(v, plan_xy=plan_xy, plan_scale=v.get("scale") or (100 if box else None))
        if v.get("box") and v["kind"] != "mov":
            sw, sh = self.source_dims(self.node(v["src"], v.get("path")))
            if v.get("src_size"):     # the plan's (ffprobe) size, oriented, must agree with Premiere's
                ow, oh = oriented_size(*v["src_size"], v.get("rotation", 0), v.get("exif_orientation", 1))
                if (round(ow), round(oh)) != (round(sw), round(sh)):
                    print(f"NOTE: {v['src']}: the plan's oriented size {ow:g} x {oh:g} differs from Premiere's "
                          f"{sw:g} x {sh:g}; fitting with Premiere's")
            scale, crop, x, y = cover_fit(sw, sh, v["box"], tuple(v.get("crop_anchor", (0.5, 0.5))))
            if v.get("slide"):
                sl = v["slide"]
                v = dict(v, slide=dict(sl, to_x=x, from_x=x + (sl["from_x"] - sl["to_x"])))
            v = dict(v, scale=scale, crop=crop, x=x, y=y)
        tr = {}
        if "x" in v and v["kind"] != "mov":
            tr.update(x=v["x"], y=v["y"], scale=v.get("scale", 100))
            c = v.get("crop") or {}
            lr, tb = v.get("cropLR", 0), v.get("cropTB", 0)
            crops = dict(cropLeft=c.get("l", lr), cropRight=c.get("r", lr), cropTop=c.get("t", tb), cropBottom=c.get("b", tb))
            tr.update({k: val for k, val in crops.items() if val})
        if v.get("blend"):
            tr["blendMode"] = v["blend"]
        if v.get("opacity") is not None:
            tr["opacity"] = v["opacity"]
        if v.get("slide"):
            sl = v["slide"]
            still = {k: tr[k] for k in ("y", "scale") if k in tr}
            self.call("set_clip_transform", clipId=cid, x=sl["from_x"], time=snap(sl["t"][0], self.fps), **still)
            self.call("set_clip_transform", clipId=cid, x=sl["to_x"], time=snap(sl["t"][1], self.fps), **still)
            rest = {k: val for k, val in tr.items() if k not in ("x", "y", "scale")}
            if rest:
                self.call("set_clip_transform", clipId=cid, **rest)
            # 'ease' is accepted and reads back as bezier: verify as bezier, not ease
            self.call("set_keyframe_interpolation", clipId=cid, effect="Motion", property="Position", keyframe="all",
                      interpolation="ease")
        elif tr:
            self.call("set_clip_transform", clipId=cid, **tr)
        for kf in self.keyframes(v):
            prop = kf["prop"]
            if prop not in KEYFRAME_PROPS:
                raise BuildError(f"{v['src']}: keyframe property {prop!r} is not supported")
            # a key outside the clip is lost: clamp it to the clip's first and last frame
            t = min(max(snap(kf["t_seq"], self.fps), v["t0"]), snap(v["t1"] - 1 / self.fps, self.fps))
            if prop == "position":
                self.call("set_clip_transform", clipId=cid, x=kf["value"][0], y=kf["value"][1], time=t)
            else:
                self.call("set_clip_transform", clipId=cid, time=t, **{prop: kf["value"]})
            if kf.get("ease", "linear") != "linear":
                effect, name = KEYFRAME_PROPS[prop]
                self.call("set_keyframe_interpolation", clipId=cid, effect=effect, property=name, keyframe={"time": t},
                          interpolation=kf["ease"])

    def lumetri_values(self, v):
        values = dict(LOOKS.get(v.get("look"), {}), **(v.get("lumetri") or {}))
        if v.get("look") and v["look"] not in LOOKS:
            raise BuildError(f"{v['src']}: unknown look {v['look']!r} (known: {', '.join(LOOKS)})")
        unknown = sorted(set(values) - set(LUMETRI))
        if unknown:
            raise BuildError(f"{v['src']}: unknown Lumetri properties {unknown} (known: {', '.join(LUMETRI)})")
        return values

    def lumetri(self, v, cid):
        """apply_effect adds an effect instance each time: never repeated without a way to read it back."""
        values = self.lumetri_values(v)
        if values:
            self.call("apply_effect", clipId=cid, effectName="Lumetri Color")
            for k, val in values.items():
                self.call("set_effect_property", clipId=cid, effect="Lumetri Color", property=LUMETRI[k], value=val)

    def transform(self, v, cid):
        self.geometry(v, cid)
        self.lumetri(v, cid)

    # ---- placing ----
    def placement_error(self, want, reason):
        code = 2 if self.resume else 6
        return BuildError(f"{want['name']} at {want['start']:.6f}s on {want['trackType']} track "
                          f"{want['trackIndex'] + 1}: {reason}. Inspect the timeline before continuing", code)

    def verify_placement(self, want, clip):
        if clip is None:
            raise self.placement_error(want, "the journaled placement is missing")
        if problems := clip_differences(want, clip):
            raise self.placement_error(want, "; ".join(problems))

    def placement_locks(self, want, clips):
        if any(c.get("clipId") is None for c in clips):
            raise self.placement_error(want, "connector did not identify every existing clip")
        if self.middle_key is None:
            self.require_clear_target(want, clips)
        other = "audio" if want["trackType"] == "video" else "video"
        # Native range setters can clamp or ignore marks. Protect occupied
        # opposite lanes beyond the requested end as well as inside the range.
        tracks = sorted({c["trackIndex"] for c in clips
                         if c["trackType"] == other and c["end"] > want["start"] + READBACK_SECONDS})
        unlock = []
        for track in tracks:
            info = self.call("get_track_info", trackType=other, trackIndex=track)
            if type(info.get("locked")) is not bool:
                raise self.placement_error(want, f"cannot read lock state of occupied {other} track {track + 1}")
            if not info["locked"]:
                unlock.append(track)
        return tracks, unlock

    def require_clear_target(self, want, clips):
        # Native overwrite can ignore or clamp source marks before touching the track.
        if any(c["trackType"] == want["trackType"] and c["trackIndex"] == want["trackIndex"]
               and c["end"] > want["start"] + READBACK_SECONDS for c in clips):
            raise self.placement_error(want, "a clip at or after the insertion point could be overwritten; "
                                       "build a new version for this change")

    def placement_receipt(self, key, want, intent, clips):
        receipt = self.j.state.get(f"{key}:arrival", {}).get("done")
        dispatch = self.j.state.get(f"{key}:dispatch", {})
        if "intent" in dispatch and "done" not in dispatch:
            raise self.placement_error(want, "the overwrite has no connector receipt; "
                                       "review the partial sequence and build a new version")
        if receipt:
            new_ids = {receipt["clipId"], *receipt["companions"].keys()}
        else:
            prior = set(intent["near_ids"])
            new_ids = {c["clipId"] for c in clips if c["clipId"] not in prior
                       and str(c.get("projectItemId")) == str(want["projectItemId"])
                       and abs(c["start"] - want["start"]) <= READBACK_SECONDS}
        if timeline_fingerprint([c for c in clips if c["clipId"] not in new_ids]) != intent["before"]:
            raise self.placement_error(want, "overwrite changed an existing clip or produced an unidentifiable placement")
        if receipt:
            return receipt
        if not new_ids:
            return None
        if "done" not in dispatch or not new_ids <= set(dispatch["done"]["reported"]):
            raise self.placement_error(want, "the new clips cannot be attributed to the overwrite dispatch")
        arrivals = [c for c in clips if c["clipId"] in new_ids]
        main = [c for c in arrivals if c["trackType"] == want["trackType"] and c["trackIndex"] == want["trackIndex"]]
        if not main and arrivals and want["trackType"] == "video" and not any(c["trackType"] == "video" for c in arrivals):
            raise self.placement_error(want, f"the picture is missing: only linked {arrivals[0]['trackType']} arrived "
                                       "(the media may have failed to import or decode; run media_presence.py preflight)")
        if len(main) != 1 or any(c["trackType"] == want["trackType"] and c is not main[0] for c in arrivals):
            raise self.placement_error(want, "the new placement is ambiguous")
        primary = main[0]
        self.verify_placement(want, primary)
        companions = [c for c in arrivals if c is not primary]
        if companions:
            info = self.call("get_clip_info", clipId=primary["clipId"])
            linked = [(c["trackType"], c["trackIndex"], c["name"]) for c in info.get("linked", [])]
            observed = [(c["trackType"], c["trackIndex"], c.get("name")) for c in companions]
            if sorted(linked) != sorted(observed) or len(set(observed)) != len(observed):
                raise self.placement_error(want, "linked arrivals cannot be attributed to this overwrite")
        receipt = dict(clipId=primary["clipId"], companions={c["clipId"]: c for c in companions})
        self.j.done(f"{key}:arrival", **receipt)
        return receipt

    def place(self, key, kind, item, track):
        node_id = self.node(item["src"], item.get("path"), item.get("bin"))
        want = expected_clip(item, kind, track, self.fps, node_id)
        st = self.j.state.get(key, {})
        lean_item = self.lean and not st.get("intent") and not st.get("done")
        clips = self.view(lean_item)
        lean_item = lean_item and self.model is not None and self.lean
        self.lean_scope = lean_item
        try:
            return self.place_checked(key, kind, item, track, node_id, want, st, clips, lean_item)
        finally:
            self.lean_scope = False

    def repair_item(self, key, kind, item, track, node_id, want, clip, clips):
        """Re-place ONE journaled item whose clip is missing or wrong, and nothing else. Refused (nothing sent) when
        the slot holds any clip other than the one being replaced, or when the clip is not the journaled one:
        another edit is never overwritten. Every other clip is fingerprinted before and after the new placement."""
        slot = [c for c in clips if c["trackType"] == want["trackType"] and c["trackIndex"] == want["trackIndex"]
                and c["start"] < want["end"] - READBACK_SECONDS and c["end"] > want["start"] + READBACK_SECONDS
                and (clip is None or c["clipId"] != clip["clipId"])]
        if slot:
            raise self.placement_error(want, "repair refused: the slot holds clips this build did not place "
                                       f"({', '.join(str(c.get('name')) for c in slot[:3])}); nothing was changed")
        if clip is not None and any(c["clipId"] in self.claimed for c in [clip]):
            raise self.placement_error(want, "repair refused: the clip belongs to another item")
        # A long overwrite can damage a later neighbour before readback detects it. Check the same lane bound as
        # a new placement, before removing even the clip we intend to repair.
        others = [c for c in clips if clip is None or c["clipId"] != clip["clipId"]]
        if self.middle_slot and self.later_neighbours(want, others):
            return self.repair_middle_slot(key, kind, item, track, node_id, want, clip)
        self.require_clear_target(want, others)
        if self.production or self.a.save:
            self.durable_save([])
        n = 1 + sum(1 for r in self.j.records if r.get("ev") == "repair" and r.get("key") == key)
        self.j.append(ev="repair", key=key, was=clip and clip["clipId"], n=n,
                      problems=["missing"] if clip is None else clip_differences(want, clip)
                      or ["the audio levels differ from the planned curve"])
        if clip is not None:
            self.call("remove_clip", clipId=clip["clipId"], includeLinked=False)
        self._clips = None
        fresh = self.actual()
        res = self.place_checked(f"{key}#r{n}", kind, item, track, node_id, want, {}, fresh, False)
        self.j.done(key, clipId=res["clipId"], halves_removed=res.get("halves_removed", 0), repaired=True)
        self.repaired.append(dict(item=item.get("id") or item["src"], was=clip and clip["clipId"], now=res["clipId"]))
        return res

    def later_neighbours(self, want, clips):
        """Clips on the target lane that end after the insertion point: what a clamped or extended overwrite could reach."""
        return [c for c in clips if c["trackType"] == want["trackType"] and c["trackIndex"] == want["trackIndex"]
                and c["end"] > want["start"] + READBACK_SECONDS]

    def owned_clip_ids(self):
        """Clip IDs this build's journal recorded as its own finished placements."""
        return {str(r["clipId"]) for r in self.j.records if r.get("ev") == "done" and r.get("clipId") is not None}

    def middle_slot_refusal(self, want, why):
        self.j.append(ev="middle-slot-refused", start=want["start"], track=[want["trackType"], want["trackIndex"]],
                      reason=why)
        return self.placement_error(want, f"middle-slot repair refused: {why}; nothing was changed")

    def middle_slot_evidence(self, want, clip):
        """A full read of the timeline and the proof the guarded middle-slot repair stands on: every clip identified
        once, a reported sequence duration, and later same-lane neighbours that this build's journal placed. Raises,
        with nothing sent, when any of it cannot be proven."""
        self._clips = None
        clips = self.actual()
        ids = [c.get("clipId") for c in clips]
        if any(cid is None for cid in ids):
            raise self.middle_slot_refusal(want, "the connector did not identify every clip")
        if len(set(map(str, ids))) != len(ids):
            raise self.middle_slot_refusal(want, "clip IDs repeat in the timeline readback, so neighbours cannot be "
                                           "told apart")
        if self.duration is None:
            raise self.middle_slot_refusal(want, "the connector does not report the sequence duration, so a shortened "
                                           "sequence could not be detected")
        current = None
        if clip is not None:
            current = next((c for c in clips if c["clipId"] == clip["clipId"]), None)
            if current is None or clip_differences(clip, current):
                raise self.middle_slot_refusal(want, "the damaged clip changed between reads")
            if current["clipId"] in self.claimed:
                raise self.middle_slot_refusal(want, "the clip belongs to another item")
        others = [c for c in clips if current is None or c["clipId"] != current["clipId"]]
        later = self.later_neighbours(want, others)
        inside = [c for c in later if c["start"] < want["end"] - READBACK_SECONDS]
        if inside:
            raise self.middle_slot_refusal(want, "the slot is not empty ("
                                           + ", ".join(str(c.get("name")) for c in inside[:3]) + ")")
        owned = self.owned_clip_ids()
        foreign = [c for c in later if str(c["clipId"]) not in owned]
        if foreign:
            raise self.middle_slot_refusal(want, "a later same-lane neighbour was not placed by this build ("
                                           + ", ".join(str(c.get("name")) for c in foreign[:3]) + ")")
        return clips, others, later

    def middle_slot_stop(self, want, stage, problems, save):
        self.j.append(ev="middle-slot-failed", stage=stage, problems=problems[:20], restore=(save or {}).get("path"))
        where = f"the verified save taken before it ({save['path']})" if save else "the verified save taken before it"
        return BuildError(f"{want['name']} at {want['start']:.6f}s: middle-slot repair stopped after the {stage}: "
                          + "; ".join(problems[:5]) + f". Nothing was saved. Close the project without saving and "
                          f"reopen {where}; then inspect the timeline before continuing", 2 if self.resume else 6)

    def middle_slot_check(self, want, stage, before, duration, save, *, gone=None, placed=None):
        """After each mutation: a full read in which every other clip keeps its ID, track and bounds, the sequence keeps
        its duration, and only the expected clip went away or arrived."""
        self._clips = None
        now = self.actual()
        problems = []
        live = {c["clipId"]: c for c in now}
        if gone is not None and gone in live:
            problems.append(f"the removed clip {gone} is still on the timeline")
        for cid, c in before.items():
            if cid not in live:
                problems.append(f"neighbour {c.get('name')} ({cid}) is missing")
            elif clip_differences(c, live[cid]):
                problems.append(f"neighbour {c.get('name')} ({cid}): " + "; ".join(clip_differences(c, live[cid])))
        extra = [c for cid, c in live.items() if cid not in before and cid != placed]
        problems += [f"unexpected clip {c.get('clipId')} ({c.get('name')} {c.get('trackType')} {c.get('trackIndex')})"
                     for c in extra]
        if self.duration is None:
            problems.append("the connector stopped reporting the sequence duration")
        elif abs(self.duration - duration) > READBACK_SECONDS:
            problems.append(f"the sequence duration changed from {duration:.6f}s to {self.duration:.6f}s")
        if problems:
            raise self.middle_slot_stop(want, stage, problems, save)
        return now

    def repair_middle_slot(self, key, kind, item, track, node_id, want, clip):
        """Guarded repair of a slot with later same-lane neighbours (opt-in: --middle-slot). Refused, with nothing sent,
        unless a full read identifies every clip once, reports the sequence duration, and shows the later neighbours are
        this build's own placements. Then: a verified save (the rollback point), an explicit no-ripple removal of the
        damaged clip, the placement, and after each step a full read proving every neighbour kept its ID and bounds and
        the sequence kept its duration. Any difference stops the build without saving and names the save to reopen.
        Fake-connector tested only: native acceptance in a disposable project is still required."""
        if not (self.production or self.a.save):
            raise self.middle_slot_refusal(want, "it needs a verified save to return to: pass --save (or run as a "
                                           "production build)")
        self.middle_slot_evidence(want, clip)
        save = self.durable_save([])
        clips, others, later = self.middle_slot_evidence(want, clip)   # again, after the save: nothing moved
        duration = self.duration
        before = {c["clipId"]: c for c in others}
        n = 1 + sum(1 for r in self.j.records if r.get("ev") == "repair" and r.get("key") == key)
        self.j.append(ev="repair", key=key, was=clip and clip["clipId"], n=n, middle_slot=True,
                      problems=["missing"] if clip is None else clip_differences(want, clip)
                      or ["the audio levels differ from the planned curve"],
                      neighbours=sorted(str(c["clipId"]) for c in later), duration=duration,
                      restore=(save or {}).get("path"))
        if clip is not None:
            self.verify_active()
            self.call("remove_clip", clipId=clip["clipId"], includeLinked=False, ripple=False)
            fresh = self.middle_slot_check(want, "removal", before, duration, save, gone=clip["clipId"])
        else:
            fresh = clips
        self.middle_key = f"{key}#r{n}"
        try:
            res = self.place_checked(self.middle_key, kind, item, track, node_id, want, {}, fresh, False)
        except BuildError as e:
            raise self.middle_slot_stop(want, "placement", [str(e)], save) from e
        finally:
            self.middle_key = None
        self.middle_slot_check(want, "placement", before, duration, save, placed=res["clipId"])
        self.j.done(key, clipId=res["clipId"], halves_removed=res.get("halves_removed", 0), repaired=True,
                    middle_slot=True)
        self.repaired.append(dict(item=item.get("id") or item["src"], was=clip and clip["clipId"], now=res["clipId"],
                                  middle_slot=True, neighbours=len(later), duration=duration))
        return res

    def place_checked(self, key, kind, item, track, node_id, want, st, clips, lean_item):
        intent, done = st.get("intent"), st.get("done")
        if intent and (intent.get("hash") != spec_hash(item) or intent.get("want", want) != want
                       or intent.get("sequenceId", self.seqid) != self.seqid
                       or abs(intent["t0"] - want["start"]) > READBACK_SECONDS
                       or abs(intent["t1"] - want["end"]) > READBACK_SECONDS or intent["track"] != track):
            raise self.placement_error(want, "the resume plan differs from the journaled placement")
        if done:
            cid = done["clipId"]
            clip = next((c for c in clips if c["clipId"] == cid), None)
            if self.repair and (clip is None or clip_differences(want, clip)
                                or (kind == "audio" and self.audio_levels_inconsistent(item, clip, key))):
                return self.repair_item(key, kind, item, track, node_id, want, clip, clips)
            self.verify_placement(want, clip)
            self.placement_evidence[cid] = want
            return dict(done, actual_clip=clip)
        if intent and "before" not in intent:
            raise self.placement_error(want, "the interrupted placement predates ownership records")

        other = "audio" if kind == "video" else "video"
        if intent is None:
            protect, unlock = self.placement_locks(want, clips)
            intent = dict(want=want, before=timeline_fingerprint(clips), protect=protect, unlock=unlock,
                          near_ids=[c["clipId"] for c in clips if abs(c["start"] - want["start"]) <= READBACK_SECONDS],
                          hash=spec_hash(item), t0=want["start"], t1=want["end"], track=track,
                          sequenceId=self.seqid)
            self.j.intent(key, **intent)
            receipt = None
        else:
            unlock = intent["unlock"]
        try:
            if st.get("intent"):
                receipt = self.placement_receipt(key, want, intent, clips)
            if receipt is None:
                # Check that every occupied opposite track is protected before native overwrite.
                for idx in unlock:
                    self.call("set_track_locked", trackType=other, trackIndex=idx, locked=True)
                for idx in intent["protect"]:
                    if self.call("get_track_info", trackType=other, trackIndex=idx).get("locked") is not True:
                        raise self.placement_error(want, f"occupied {other} track {idx + 1} is unlocked")
                self.verify_active()
                self.j.intent(f"{key}:dispatch")
                result = self.call("overwrite_clip", nodeId=node_id, trackType=kind, trackIndex=track,
                                   sourceIn=want["sourceIn"], sourceOut=want["sourceOut"], time=want["start"])
                self.j.done(f"{key}:dispatch", reported=[c["clipId"] for c in result["placed"]])
                clips = self.lean_arrivals(result, clips) if lean_item else self.actual()
                receipt = self.placement_receipt(key, want, intent, clips)
                if receipt is None:
                    raise self.placement_error(want, "overwrite returned without a new clip")
            cid = receipt["clipId"]
            primary = next((c for c in clips if c["clipId"] == cid), None)
            self.verify_placement(want, primary)
            companions = [c for c in clips if c["clipId"] in receipt["companions"]]
            if receipt["companions"]:
                for c in companions:
                    prior = receipt["companions"][c["clipId"]]
                    if c["clipId"] in self.claimed or clip_differences(prior, c):
                        raise self.placement_error(want, "a journaled companion no longer matches its placement")
                info = self.call("get_clip_info", clipId=cid)
                def link_label(clip):
                    return clip["trackType"], clip["trackIndex"], clip["name"]

                links = sorted(map(link_label, info.get("linked", [])))
                owned = sorted(map(link_label, companions))
                if links and links != owned:
                    raise self.placement_error(want, "the placement is now linked to an unrelated clip")
                if self.resume and links and any(c["clipId"] not in receipt["companions"] and link_label(c) in links
                                                 for c in clips):
                    raise self.placement_error(want, "the linked clip readback is ambiguous")
                if self.resume and not links and any(self.call("get_clip_info", clipId=c["clipId"]).get("linked")
                                                    for c in companions):
                    raise self.placement_error(want, "a companion is now linked to an unrelated clip")
                if links:
                    self.call("unlink_clip", clipId=cid)
                for c in companions:
                    self.call("remove_clip", clipId=c["clipId"], includeLinked=False)
                if lean_item and self.lean and self.model is not None:
                    info = self.call("get_clip_info", clipId=cid)       # the one clip, read again after the cleanup
                    self.verify_placement(want, info)
                    for c in companions:
                        self.model.pop(c["clipId"], None)
                    clips = list(self.model.values())
                else:
                    clips = self.actual()
                    self.verify_placement(want, next((c for c in clips if c["clipId"] == cid), None))
                if timeline_fingerprint([c for c in clips if c["clipId"] != cid]) != intent["before"]:
                    raise self.placement_error(want, "linked cleanup did not preserve the earlier timeline")
        finally:
            if not self.halted:
                for idx in unlock:
                    self.call("set_track_locked", trackType=other, trackIndex=idx, locked=False)
        result = dict(clipId=cid, halves_removed=len(receipt["companions"]))
        self.j.done(key, **result)
        self.placement_evidence[cid] = want
        return dict(result, actual_clip=primary)

    def place_video(self, key, v, track):
        res = self.place(key, "video", v, track)
        cid = res["clipId"]
        self.claimed.add(cid)
        if is_still(v, "video"):
            self.extend_short_still(key, v, track, cid)
        self.step(f"{key}:xf:{cid}", {"clipId": cid}, lambda: self.geometry(v, cid), safe=True)
        if self.lumetri_values(v):
            self.step(f"{key}:fx:{cid}", {"clipId": cid}, lambda: self.lumetri(v, cid))
        return res

    def extend_short_still(self, key, v, track, cid):
        """STILL_SHORT_FRAME (Premiere 26.5.3, connector 1.2.0, 2026-12-11): a still is conformed to its own 29.97 fps
        item timebase, so some spans arrive one sequence frame short (1 s at 30 fps placed as 0.9667 s), which left a
        black frame in the export. Padding the source mark is not reliable (it overshoots by a frame for other spans),
        so the still is extended to its planned end with trim_clip, which keeps the clip ID, and read back exactly.
        Refused when anything else on the lane starts inside the missing frame."""
        want = expected_clip(v, "video", track, self.fps, self.nodes.get(v["src"]))
        # A full read becomes the model (sync), so compare it with the model first: anything the builder did not
        # place itself (a residual clip, a hand edit) is drift and stops here, as the lean placements would have.
        # Only this still's own one-frame-short end is expected.
        before = None if self.model is None else dict(self.model)
        live = self.actual()
        if before is not None:
            synced, self.model = self.model, before
            try:
                drift = [d for d in self.drift(live) if not d.startswith(f"clip {cid} ")]
            finally:
                self.model = synced
            if drift:
                raise self.placement_error(want, "timeline drift: " + "; ".join(drift))
        clip = next((c for c in live if c["clipId"] == cid), None)
        if clip is None:
            raise self.placement_error(want, "the placed still is missing")
        exact = dict(want)
        exact.pop("frame", None)                  # after the extension a still must end exactly on its planned frame
        if abs(clip["end"] - want["end"]) > READBACK_SECONDS:
            if problems := clip_differences(want, clip):
                raise self.placement_error(want, "; ".join(problems))
            lane = [c for c in self.actual() if c["clipId"] != cid and c["trackType"] == "video"
                    and c["trackIndex"] == clip["trackIndex"]
                    and c["start"] < want["end"] - READBACK_SECONDS and c["end"] > clip["end"] + READBACK_SECONDS]
            if lane or type(clip.get("clipIndex")) is not int:
                raise self.placement_error(want, "the still ended one frame early and cannot be extended safely "
                                           "(another clip occupies that frame, or the clip index is unknown)")

            def extended():
                now = next((c for c in self.actual() if c["clipId"] == cid), None)
                return dict(end=now["end"]) if now and not clip_differences(exact, now) else None

            self.step(f"{key}:still-end:{cid}", {"clipId": cid, "from": clip["end"], "to": want["end"]},
                      lambda: self.call("trim_clip", trackType="video", trackIndex=clip["trackIndex"],
                                        clipIndex=clip["clipIndex"], newEnd=want["end"], includeLinked=False),
                      verify=extended, safe=True)
            self._clips = None
            now = next((c for c in self.actual() if c["clipId"] == cid), None)
            if now is None or clip_differences(exact, now):
                raise self.placement_error(want, "the still could not be extended to its planned end: "
                                           + "; ".join(clip_differences(exact, now) if now else ["it is missing"]))
        self.placement_evidence[cid] = exact

    def guard_frames(self, key, journal=None):
        """See guard_of: the explicit --key-guard-frames, else the journal's automatic guard for KEY."""
        return guard_of(journal or self.j, key, int(getattr(self.a, "key_guard_frames", 0) or 0))

    def audio_levels(self, item, clip, key=None, journal=None, frames=None):
        gain, fin, fout, envelope = audio_automation_values(item)
        keys = audio_volume_keys(gain, fin, fout, envelope, clip["start"], clip["end"], self.fps,
                                 self.guard_frames(key, journal) if frames is None else frames)
        return gain, keys

    def audio_levels_inconsistent(self, item, clip, key=None):
        """True when the clip carries Volume keys that are not a subset of the planned curve (a half-configured clip
        left by an interrupted or rejected run): such a clip cannot be resumed in place."""
        gain, keys = self.audio_levels(item, clip, key)
        try:
            completed_volume_keys(self.call("get_clip_volume", clipId=clip["clipId"]), keys, clip["clipId"])
        except BuildError as e:
            return "differ from the planned curve" in str(e) or "animated" in str(e)
        return False

    def verify_audio_levels(self, cid, gain, keys):
        current = self.call("get_clip_volume", clipId=cid)
        if len(completed_volume_keys(current, keys, cid)) != len(keys):
            raise BuildError(f"audio clip {cid}: Volume readback is missing planned keyframes", 2)
        if not keys and not volume_db_matches(current.get("volumeDb"), gain):
            raise BuildError(f"audio clip {cid}: static Volume differs from planned {gain} dB", 2)

    def place_audio(self, key, x, track, recovered=False):
        try:
            return self.place_audio_once(key, x, track)
        except BoundaryRejected as e:
            if recovered or getattr(self.a, 'no_auto_guard', False):
                raise
            # automatic recovery, once: keys stay one frame inside the clip from now on, the half-configured clip is
            # placed again by the targeted repair, and both are on the journal
            self.j.append(ev="key-guard-auto", frames=1, key=key, reason=str(e)[:160])
            was, self.repair = self.repair, True
            try:
                return self.place_audio(key, x, track, recovered=True)
            finally:
                self.repair = was

    def place_audio_once(self, key, x, track):
        a = self.a
        res = self.place(key, "audio", x, track)
        cid = res["clipId"]
        self.claimed.add(cid)

        gain, keys = self.audio_levels(x, res["actual_clip"], key)
        automation_step = f"{key}:ax:{cid}"
        state = self.j.state.get(automation_step, {})

        def levels_():
            current, completed = {}, set()
            if self.resume or state.get("intent"):
                current = self.call("get_clip_volume", clipId=cid)
                completed = completed_volume_keys(current, keys, cid)

            if keys:
                # Untimed writes can create a key at the playhead once the clip is animated.
                for index, (t, db) in enumerate(keys):
                    if index not in completed:
                        try:
                            self.call("set_clip_volume", clipId=cid, volumeDb=db, time=t)
                        except (BuildError, prc.ClientError) as e:
                            if BOUNDARY_WORDS.search(str(e)) and not self.guard_frames(key):
                                self.j.append(ev="key-boundary-rejected", clipId=cid, time=t, message=str(e)[:200])
                                raise BoundaryRejected(f"the connector rejected a Volume key at {t:.4f}s next to a clip boundary "
                                                 f"({str(e)[:120]}). The clip now holds a partial curve: run again with "
                                                 "--resume --repair --key-guard-frames 1 (keys stay one frame inside the "
                                                 "clip; the repair places that clip again)", 2)
                            raise
            elif gain and not volume_db_matches(current.get("volumeDb"), gain):
                self.call("set_clip_volume", clipId=cid, volumeDb=gain)
            self.verify_audio_levels(cid, gain, keys)
            return {"volume_keyframes": len(keys)}

        if state.get("done") or (self.resume and not (keys or gain)):
            self.verify_audio_levels(cid, gain, keys)
        elif keys or gain:
            self.step(automation_step, {"clipId": cid}, levels_, safe=True)
        limited = 0
        if a.limiter_ceiling is not None:
            def limit():
                # safety ceiling only; Maximum Amplitude is normalised (1.0 = 0 dB, linear in dB to 0 = -100 dB)
                self.call("apply_effect", clipId=cid, effectName="Hard Limiter")
                self.call("set_effect_property", clipId=cid, effect="Hard Limiter", property=levels.MAX_AMPLITUDE_INDEX,
                          value=round(levels.db_to_limiter(a.limiter_ceiling), 4))
                self.call("set_effect_property", clipId=cid, effect="Hard Limiter",
                          property=levels.LIMIT_TRUE_PEAK_INDEX, value=1)
            self.step(f"{key}:lim:{cid}", {"clipId": cid}, limit)
            limited = 1
        return res, limited

    # ---- sequence scaffolding ----
    def activate(self, cur):
        if not cur or not cur.get("id") or not cur.get("fps"):
            raise BuildError(f"sequence {self.seqname!r} has no verified ID or frame rate", 2)
        if abs(frame_rate(cur["fps"]) - self.fps) > 0.00005:
            raise BuildError(f"sequence {self.seqname!r} is {cur['fps']} fps, plan is {self.fps:.8f} fps", 2)
        self.call("set_active_sequence", sequence=cur["id"])
        self.seqid = cur["id"]
        self.verify_active(strong=True)
        self._clips = None
        return cur

    def verify_active(self, strong=False):
        """Verify the pinned project path and its active sequence at the mutation boundary. A routine check uses the
        project record. Activation and checkpoints also read the sequence itself to compare its ID."""
        if self.seqid is None:
            return
        self.active_ops = self.ops
        info = {}
        if self.project_path or (not strong and self.light_active is not False):
            info = self.call("get_project_info") or {}
        if self.project_path and (info.get("path") != self.project_path
                                  or any(o.get("path") != self.project_path for o in info.get("openProjects") or [])):
            self.halted = BuildError("active project changed or another project opened: stop", 7)
            raise self.halted
        if not strong and self.light_active is not False:
            live = info.get("activeSequence")
            live_id = live.get("id") if isinstance(live, dict) else None
            live = live.get("name") if isinstance(live, dict) else live
            if isinstance(live, str):
                self.light_active = True
                if (live != self.seqname or (live_id is not None and str(live_id) != str(self.seqid))
                        or (self.a.expect_project and info.get("name") != self.a.expect_project)):
                    self.halted = BuildError(f"active sequence or project changed: now {info.get('name')!r} / "
                                             f"{live!r}, expected {self.a.expect_project!r} / {self.seqname!r}: stop", 2)
                    raise self.halted
                return
            self.light_active = False                # the connector does not report it there: use the sequence call
        active = self.call("get_active_sequence") or {}
        if active.get("name") != self.seqname or str(active.get("id")) != str(self.seqid):
            self.halted = BuildError(f"active sequence changed from {self.seqname!r} ({self.seqid}) "
                                     f"to {active.get('name')!r} ({active.get('id')}): stop", 2)
            raise self.halted

    def setup_tracks(self, vt, at, nv, na, first=(0, 0)):
        def have():
            q = self.seq_info()
            return {"videoTracks": q["videoTracks"], "audioTracks": q["audioTracks"]} \
                if q["videoTracks"] >= nv and q["audioTracks"] >= na else None

        def add():
            q = self.seq_info()
            if nv > q["videoTracks"] or na > q["audioTracks"]:
                self.call("add_tracks", videoTracks=max(0, nv - q["videoTracks"]), audioTracks=max(0, na - q["audioTracks"]))
            return {}

        self.step(f"{self.pfx}tracks", {"video": nv, "audio": na}, add, verify=have)
        names = dict(DEFAULT_TRACK_NAMES, **(self.plan.get("track_names") or {}))
        for ki, (kind, tiers) in enumerate((("video", vt), ("audio", at))):
            for tier, (start, n) in tiers.items():
                for k in range(n):
                    idx = start + k
                    if idx < first[ki]:
                        continue
                    label = track_name(names.get(tier, tier.upper()) + (f" {k + 1}" if n > 1 else ""))

                    def rename(kind=kind, idx=idx, label=label):
                        try:
                            self.call("rename_track", trackType=kind, trackIndex=idx, name=label)
                        except prc.ClientError as e:
                            if e.code in (4, 5):
                                raise
                            print(f"NOTE: rename_track: {e}")
                        return {}
                    self.step(f"{self.pfx}rename:{kind}:{idx}", {"name": label}, rename, safe=True)

    def finish(self, placed, nv, na, report_extra):
        """Markers are done by the caller; read the timeline back, optionally tidy and save, journal the final state."""
        a = self.a
        self.verify_active()
        self._clips = None
        if self.model is not None:
            self.resync_check("final readback")
            clips = self._clips
        else:
            clips = self.actual()
        problems = readback(placed, clips, len(self.vids), len(self.auds), self.fps, self.placement_evidence)
        problems += self.picture_problems(clips)
        if a.remove_empty_tracks and not problems:
            for kind in ("video", "audio"):
                populated = sorted({c["trackIndex"] for c in clips if c["trackType"] == kind})
                indexes = {track: i for i, track in enumerate(populated)}
                for evidence in self.placement_evidence.values():
                    if evidence["trackType"] == kind:
                        evidence["trackIndex"] = indexes[evidence["trackIndex"]]
            self.verify_active()
            self.call("remove_empty_tracks", checkpoint=False)
            clips = self.actual()
            problems = (readback(placed, clips, len(self.vids), len(self.auds), self.fps, self.placement_evidence)
                        + self.picture_problems(clips))
        sources = self.observed_sources(placed, clips) if self.canonical_sources and not problems else {}
        items = []
        for item, cid, _ in placed:
            evidence = self.placement_evidence[cid]
            items.append(dict(id=item.get("id"), kind=evidence["trackType"], src=item["src"],
                              t0=item["t0"], t1=item["t1"], track=evidence["trackIndex"], hash=spec_hash(item),
                              clipId=cid, evidence=evidence))
        saved_final = None
        guided_paths = getattr(a, "guided_paths", None)
        if (a.save or self.production) and not problems:
            saved_final = self.durable_save([cid for _, cid, _ in placed], require_write=bool(guided_paths))
        self.j.append(ev="state", name=self.seqname, sequenceId=self.seqid, items=items, saved=bool(saved_final),
                      readback_problems=len(problems), markers=normalise_markers(self.plan.get("markers") or []))
        report = dict(sequence=self.seqname, plan=str(a.plan), packages=[str(p) for p in a.pkg],
                    built_at=time.strftime("%Y-%m-%dT%H:%M:%S"), video_items=len(self.vids), audio_items=len(self.auds),
                    video_tracks=nv, audio_tracks=na, limiter_ceiling_db=a.limiter_ceiling, readback_problems=problems,
                    saved=bool(saved_final), last_verified_save=self.last_save, resumed=self.resume, reused_imports=self.reused,
                    journal=str(self.j.path) if self.j.path else None, facts=getattr(self, "facts", None),
                    cue_audit=dict(planned=len(self.auds), differences=[r for r in media_presence.audit_cues(self.auds, clips)
                                                                       if r["status"] != "ok"]),
                    native_cost=dict(self.stats.as_dict(), operations=self.ops, lean_reads=self.lean), **report_extra)

        if guided_paths and saved_final and not problems:
            from handoff import artifact_sha
            self.verify_lease()
            self.verify_active(strong=True)
            timeline_sha = timeline_fingerprint(clips)
            if timeline_fingerprint(self.actual()) != timeline_sha:
                raise BuildError("the timeline changed across the final Premiere save; the edition has no guided receipt", 2)
            if artifact_sha(guided_paths.plan) != a.guided_plan_sha256:
                raise BuildError("the guided plan changed during the build; the saved edition has no guided receipt", 2)
            report["guided"] = dict(evidence_level="native", plan_sha256=a.guided_plan_sha256, plan_subject_sha256=a.guided_plan_subject,
                                    project=str(guided_paths.project), project_sha256=artifact_sha(guided_paths.project),
                                    sequence_id=str(self.seqid), timeline_sha256=timeline_sha,
                                    export=str(guided_paths.export))
        if self.plan.get("canonical_tracks") is not None and not problems:
            report["observed_sequence"] = self.seq_info()
            report["observed_clips"] = clips
            report["native_clip_ids"] = {item["id"]: cid for item, cid, _ in placed}
            report["observed_sources"] = sources
        return report

    def offline_items(self):
        """Project item IDs Premiere reports offline, from one recursive get_project_items. The clip records of a
        timeline read carry no offline state natively; only the project items do."""
        return media_presence.offline_item_ids(self.call("get_project_items", recursive=True))

    def picture_problems(self, clips):
        """Every planned picture is on the timeline, online, enabled, and covers its whole span: a matching clip
        count is not evidence of that. Audio that survived without its picture is named as such."""
        pics = [v for v in self.vids if picture_tier(v) != "gfx"]
        found = media_presence.check_timeline(pics, clips, project_ids=self.nodes, offline_items=self.offline_items())
        return [f"{f['id']}: {f['where']}: {f['problem']}" for f in found]

    def guarded(self, fn, *args):
        """Journal why a run stopped, and point a stopped run at --resume."""
        try:
            return fn(*args)
        except (BuildError, prc.ClientError) as e:
            self.j.append(ev="halt", code=e.code, message=str(e)[:500])
            self.report_progress(force=True, blocker=f"exit {e.code}: {str(e)[:200]}")
            if e.code in (4, 5, 7, 8) and self.j.path and "--resume" not in str(e):
                raise type(e)(f"{e} [journal {self.j.path}: after fixing the cause run again with --resume; it "
                              "reads Premiere's real state and never repeats a step blindly]", e.code)
            raise

    def run(self, vmap, vt, nv, amap, at, na):
        return self.guarded(self._run, vmap, vt, nv, amap, at, na)

    def journal_working_copies(self):
        """Each picture placed from a working copy instead of its original, in the journal before any import, so the
        record survives a build that fails afterwards."""
        for row in self.working_copies:
            self.j.append(ev="working-copy", **row)

    def _run(self, vmap, vt, nv, amap, at, na):
        a = self.a
        self.project_path = check_open_project(self.call, a.expect_project, a.project)["path"]
        guided = getattr(a, "guided_paths", None)
        if guided and Path(self.project_path) != guided.project:
            raise BuildError(f"the open project is not the exact guided project {guided.project}", 7)
        existing = self.named_sequence(self.call("get_sequences"), a.name)
        signature = self.build_signature(vmap, amap)
        if not self.resume:
            if existing:
                raise BuildError(f"sequence {a.name!r} exists: bump the version instead "
                                 "(or --resume to continue an interrupted build of it)", 1)
            if self.j.records and self.j.last("state"):
                self.j.rotate()                  # a finished build whose sequence is gone: start clean
            elif self.j.records and all(r.get("ev") in NOTHING_SENT_EVENTS for r in self.j.records):
                self.j.rotate()                  # a run refused before its first mutation (preflight): nothing to resume
            if self.j.records:
                raise BuildError(f"a build journal for {a.name!r} exists: an earlier run was interrupted. Run again "
                                 "with --resume (it reads Premiere's real state and continues) or bump the version; "
                                 "a blind re-run could duplicate what already arrived", 2)
            self.j.append(ev="start", name=a.name, plan=str(a.plan), signature=signature)
        else:
            if existing and not self.j.records:
                raise BuildError(f"sequence {a.name!r} exists but there is no build journal for it: nothing to "
                                 "reconcile against. Bump the version", 2)
            self.require_signature(self.j.last("start"), signature)
            self.j.append(ev="resume")
        self.journal_working_copies()
        self.seqname = a.name
        self.report_progress(phase="importing", force=True)
        self.import_all()
        self.report_progress(phase="sequence and tracks", force=True)
        W, H = self.plan["size"]
        sequence = self.ensure_sequence("sequence", lambda: self.call("create_sequence", name=a.name, width=W,
                                                                       height=H, fps=self.fps))
        if a.bin:
            self.step("sequence-bin", {"bin": a.bin}, self.move_to_bin, safe=True)
        self.activate(sequence)
        self.setup_tracks(vt, at, nv, na)
        if self.resume and not self.repair:
            self.check_resume_checkpoint()
        elif self.production and not self.resume:
            self.checkpoint([], "imports and tracks")      # the imports are on disk before the first placement
        placed, removed, limited = [], 0, 0
        self.report_progress(placed, phase="placing", force=True)
        for i in sorted(range(len(self.vids)), key=lambda index: (self.vids[index]["t0"], index)):
            v = self.vids[i]
            self.boundary(placed)
            res = self.place_video(item_key("v", v, i), v, vmap[i])
            removed += res.get("halves_removed", 0)
            placed.append((v, res["clipId"], vmap[i]))
        for i in sorted(range(len(self.auds)), key=lambda index: (self.auds[index]["t0"], index)):
            x = self.auds[i]
            self.boundary(placed)
            res, lim = self.place_audio(item_key("a", x, i), x, amap[i])
            removed += res.get("halves_removed", 0)
            limited += lim
            placed.append((x, res["clipId"], amap[i]))
        if self.plan.get("markers"):
            # add_markers duplicates when repeated and markers cannot be read back: an unconfirmed one stops a resume
            self.verify_active()
            self.step("markers", {"count": len(self.plan["markers"])},
                      lambda: self.call("add_markers", markers=normalise_markers(self.plan["markers"])) and {} or {})
        self.report_progress(placed, phase="final readback", force=True)
        return self.finish(placed, nv, na, dict(linked_halves_removed=removed, limited_audio_clips=limited,
                                           repaired=self.repaired))

    def move_to_bin(self):
        a = self.a
        leaf = a.bin.rstrip("/").split("/")[-1]
        seqs = [h for h in self.call("find_project_items", query=a.name, type="sequence") if h["name"] == a.name]
        dest = [h for h in self.call("find_project_items", query=leaf, type="bin") if h["name"] == leaf]
        if seqs and dest:
            self.call("move_project_item", nodeId=seqs[0]["nodeId"], targetBinPath=a.bin)
        else:
            print(f"NOTE: bin {a.bin!r} not found; the sequence stays where Premiere created it")
        return {}

    # ---- surgical update ----
    def update(self, vmap, vt, nv, amap, at, na):
        return self.guarded(self._update, vmap, vt, nv, amap, at, na)

    def _update(self, vmap, vt, nv, amap, at, na):
        """Apply the plan diff to a CLONE of an existing sequence (the director's versioning: a new version is a
        clone_sequence of the latest, never an edit in place), touching only the items that changed."""
        a = self.a
        self.project_path = check_open_project(self.call, a.expect_project, a.project)["path"]
        self.verify_canonical_inputs()
        src_name, target = a.name, a.to or bump_name(a.name)
        explicit = int(getattr(a, "key_guard_frames", 0) or 0)
        for n in (src_name, target):
            if "APPROVED" in n.upper():
                raise BuildError(f"{n!r} is APPROVED: an approved sequence is never edited or updated (premiere.md §5). "
                                 "Clone it to the next version by hand and update that one", 2)
        seqs = self.call("get_sequences")
        src, tgt = self.named_sequence(seqs, src_name), self.named_sequence(seqs, target)
        if src is None and not (self.resume and tgt):
            raise BuildError(f"sequence {src_name!r} not found: --update needs the existing sequence's name", 1)
        self.seqname, self.pfx = target, "u:"
        signature = self.build_signature(vmap, amap)
        if not self.resume:
            if tgt:
                raise BuildError(f"{target!r} exists: run again with --resume to continue an interrupted update of it, "
                                 "or pass --to with another name", 1)
            if self.j.records and self.j.last("state"):
                self.j.rotate()
            if self.j.records:
                raise BuildError(f"an update journal for {target!r} exists: an earlier run was interrupted. Run again "
                                 "with --resume, or pass --to with another name", 2)
            base = self.base_items(src_name, src)
            guards = {str(it["id"]): resolve_guard(a.project, src_name, it["id"], explicit)
                      for it in base if it["kind"] == "audio"}
            self.j.append(ev="update", source=src_name, target=target, base=base, plan=str(a.plan),
                          signature=signature, sourceId=src["id"], guards=guards,
                          markers=(self.last_state(src_name) or {}).get("markers", []))
        else:
            if not self.j.last("update"):
                raise BuildError(f"no update journal for {target!r}: nothing to reconcile against", 2)
            self.require_signature(self.j.last("update"), signature)
            if src and str(self.j.last("update").get("sourceId")) != str(src["id"]):
                raise BuildError(f"{src_name!r} no longer matches the journaled source sequence ID", 2)
            self.j.append(ev="resume")
        self.journal_working_copies()
        upd = self.j.last("update")
        base = upd["base"]

        # 1. the clone (verifiable: the target either exists or it does not)
        clone = self.ensure_sequence("u:clone", lambda: self.call("clone_sequence", sequence=upd["sourceId"], newName=target))
        cur = self.activate(clone)
        if self.resume and not self.repair:
            self.check_resume_checkpoint()
        self.step("u:checkpoint", {"label": f"before surgical update {target}"},
                  lambda: self.checkpoint_copy("u:checkpoint", f"before surgical update {target}"), safe=True)

        # 2. which clip of the clone is which plan item (read once, journalled)
        mp = self.j.last("map")
        if mp is None:
            self.claimed = set()
            mapping = {}
            clips = self.actual()
            for it in base:
                matches = [c for c in clips if c["clipId"] not in self.claimed
                           and not clip_differences(it["evidence"], c)]
                if len(matches) != 1:
                    raise BuildError(f"the clone {target!r} does not have exactly one verified clip "
                                     f"for {it['kind']} item {it['id']!r}. Nothing was updated", 2)
                cid = matches[0]["clipId"]
                mapping[f"{it['kind']}:{it['id']}"] = cid
                self.claimed.add(cid)
            if len(self.claimed) != len(clips):
                raise BuildError(f"the clone {target!r} contains unexpected clips. Nothing was updated", 2)
            self.j.append(ev="map", map=mapping)
            mp = self.j.last("map")
        mapping = mp["map"]

        # 3. the diff, by plan id
        old = {(it["kind"], it["id"]): it for it in base}
        new = {("video", v["id"]): (v, vmap[i]) for i, v in enumerate(self.vids)}
        new.update({("audio", x["id"]): (x, amap[i]) for i, x in enumerate(self.auds)})
        diff = {"removed": [k for k in old if k not in new], "added": [k for k in new if k not in old],
                "changed": [], "moved": [], "same": []}
        for k, (item, track) in new.items():
            o = old.get(k)
            if o is None:
                continue
            if o["hash"] != spec_hash(item):
                diff["changed"].append(k)
            elif o["track"] != track or abs(o["t0"] - item["t0"]) > 1e-4 or abs(o["t1"] - item["t1"]) > 1e-4:
                diff["moved"].append(k)
            else:
                diff["same"].append(k)
        self.claimed = {mapping[f"{k[0]}:{k[1]}"] for k in diff["same"]}
        self.verify_active()
        live = {c["clipId"]: c for c in self.actual()}
        for k in diff["same"] + diff["removed"] + diff["changed"] + diff["moved"]:
            cid = mapping[f"{k[0]}:{k[1]}"]
            state = self.j.state.get(f"u:rm:{k[0]}:{k[1]}", {})
            if cid not in live and k not in diff["same"] and state.get("intent"):
                continue
            want = old[k]["evidence"]
            self.verify_placement(want, live.get(cid))
            if k in diff["same"]:
                self.placement_evidence[cid] = want
                if k[0] == "audio":
                    # an unchanged clip keeps the guard it was keyed under, recorded when this update began
                    gain, keys = self.audio_levels(new[k][0], live[cid], frames=self.carried_guard(upd, k[1]))
                    self.verify_audio_levels(cid, gain, keys)

        # Refuse an unsafe surgical placement before removing anything from the clone.
        redo = set(diff["changed"] + diff["moved"] + diff["added"])
        retained = list(self.placement_evidence.values())
        for kind, ident in redo:
            item, track = new[kind, ident]
            self.require_clear_target(expected_clip(item, kind, track, self.fps), retained)

        # 4. tracks the new layout needs, and the removals
        first = (src or cur)["videoTracks"], (src or cur)["audioTracks"]
        self.setup_tracks(vt, at, nv, na, first=first)
        targets = diff["removed"] + diff["changed"] + diff["moved"]
        removed_ids = {mapping[f"{k[0]}:{k[1]}"] for k in targets} - live.keys()
        self.confirmed_removals.update(removed_ids)
        for k in targets:
            cid = mapping[f"{k[0]}:{k[1]}"]
            self.boundary([], removal_inventory=live, removed_ids=removed_ids)
            self.verify_active()
            self.step(f"u:rm:{k[0]}:{k[1]}", {"clipId": cid},
                      lambda cid=cid: self.call("remove_clip", clipId=cid, includeLinked=False) and {} or {},
                      verify=lambda cid=cid: {"removed": cid} if cid not in {c["clipId"] for c in self.actual()} else None)
            self.claimed.discard(cid)
            live.pop(cid, None)
            removed_ids.add(cid)
            self.confirmed_removals.add(cid)
        if targets:
            self.boundary([], removal_inventory=live, removed_ids=removed_ids)

        # 5. placements of what changed, moved or is new
        placed, removed, limited = [], 0, 0
        for i in sorted(range(len(self.vids)), key=lambda index: (self.vids[index]["t0"], index)):
            v = self.vids[i]
            k = ("video", v["id"])
            if k in redo:
                self.boundary(placed)
                res = self.place_video(f"u:v:{v['id']}", v, vmap[i])
                removed += res.get("halves_removed", 0)
                placed.append((v, res["clipId"], vmap[i]))
            else:
                placed.append((v, mapping[f"video:{v['id']}"], vmap[i]))
        for i in sorted(range(len(self.auds)), key=lambda index: (self.auds[index]["t0"], index)):
            x = self.auds[i]
            if ("audio", x["id"]) in redo:
                self.boundary(placed)
                res, lim = self.place_audio(f"u:a:{x['id']}", x, amap[i])
                removed += res.get("halves_removed", 0)
                limited += lim
                placed.append((x, res["clipId"], amap[i]))
            else:
                placed.append((x, mapping[f"audio:{x['id']}"], amap[i]))

        # 6. markers: add the new ones; removing or moving a marker has no verified route, so report them
        old_m = [json.dumps(m, sort_keys=True) for m in upd.get("markers") or []]
        new_m = normalise_markers(self.plan.get("markers") or [])
        add_m = [m for m in new_m if json.dumps(m, sort_keys=True) not in old_m]
        gone_m = [m for m in map(json.loads, old_m) if m not in new_m]
        if add_m:
            self.verify_active()
            self.step("u:markers", {"count": len(add_m)}, lambda: self.call("add_markers", markers=add_m) and {} or {})
        label = lambda ks: sorted(f"{kind}:{i}" for kind, i in ks)
        extra = dict(updated_from=src_name, unchanged=label(diff["same"]), removed=label(diff["removed"]),
                     moved=label(diff["moved"]), changed=label(diff["changed"]), added=label(diff["added"]),
                     markers_added=len(add_m), markers_not_removed=gone_m, linked_halves_removed=removed,
                     limited_audio_clips=limited)
        return self.finish(placed, nv, na, extra)

    def carried_guard(self, upd, item_id):
        recorded = (upd.get("guards") or {}).get(str(item_id))
        return int(recorded) if recorded is not None else resolve_guard(self.a.project, upd["source"], item_id,
                                                                         int(getattr(self.a, "key_guard_frames", 0) or 0))

    def last_state(self, name):
        return Journal(journal_path(self.a.project, name)).last("state")

    def base_items(self, src_name, src):
        """The items of the source sequence as its build journal recorded them, checked against Premiere itself."""
        st = self.last_state(src_name)
        if not st:
            raise BuildError(f"no finished build journal for {src_name!r} ({journal_path(self.a.project, src_name)}): "
                             "--update matches items by plan id against what the build recorded, so a sequence built "
                             "without one cannot be updated surgically. Rebuild it as a new version", 2)
        if any(it.get("id") is None for it in st["items"]):
            raise BuildError(f"{src_name!r} was built from a plan with items that have no `id`: cannot match them. "
                             "Give every item an id and rebuild as a new version", 2)
        if st.get("readback_problems") or any(not it.get("evidence") for it in st["items"]):
            raise BuildError(f"{src_name!r} does not have a clean source-range and identity record. "
                             "Rebuild it as a new version before using --update", 2)
        if not src.get("fps") or abs(frame_rate(src["fps"]) - self.fps) > 0.00005:
            raise BuildError(f"{src_name!r} has a different frame rate from the update plan", 2)
        keep, self.seqname = self.seqname, src_name
        self.call("set_active_sequence", sequence=src["id"] if src.get("id") else src_name)
        self.seqid = src["id"]
        self.verify_active()
        live = {c["clipId"]: c for c in self.actual()}
        self.seqname, self.seqid, self._clips = keep, None, None
        for it in st["items"]:
            mismatch = clip_differences(it["evidence"], live.get(it["clipId"], {}))
            if mismatch:
                raise BuildError(f"{src_name!r} differs from its build journal at {it['src']!r}: "
                                 + "; ".join(mismatch) + ". Nothing was updated", 2)
        if len(live) != len(st["items"]):
            raise BuildError(f"{src_name!r} contains clips outside its build journal. Nothing was updated", 2)
        return st["items"]


def file_sha256(path, block=1 << 20):
    """Streamed SHA-256 of a file: used only when two same-size files share a Premiere name."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(block):
            h.update(chunk)
    return h.hexdigest()


def validate_plan(vids, auds, plan, fps=None):
    """Plan errors that must stop before Premiere is touched: effects the builder cannot apply."""
    fps = fps if fps is not None else frame_rate(plan.get("fps") or 30)
    if plan.get("canonical_tracks") is not None:
        identities = {}
        for item in (*vids, *auds):
            sha256, path, src = item.get("source_sha256"), item.get("path"), item["src"]
            if not isinstance(sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", sha256) or not path:
                raise BuildError(f"{src}: a canonical native item needs a source path and SHA-256")
            key = unicodedata.normalize("NFC", src).casefold()
            identity = (os.path.realpath(path), sha256)
            if key in identities and identities[key] != identity:
                raise BuildError(f"{src}: distinct canonical sources have the same Premiere basename")
            identities[key] = identity
    premiere_names = {}
    for item in (*vids, *auds):
        # Premiere names an imported item after its file name and the builder addresses items by that name: two
        # different files with one name (every After Effects package renders composition.mov) would silently
        # collapse onto the first one imported. Case and Unicode form are ignored, as on APFS and exFAT.
        if not item.get("path"):
            continue
        key = unicodedata.normalize("NFC", item["src"]).casefold()
        real = os.path.realpath(item["path"])
        other = premiere_names.setdefault(key, real)
        if other != real:
            raise BuildError(f"{item['src']}: two different files have the same Premiere name ({other} and {real}). "
                             "Give each a unique file name (for a graphics package, a copy named after the package, "
                             "such as shed_v01.mov) and point the plan at it", 2)
    for kind, items in (("video", vids), ("audio", auds)):
        seen = set()
        for item in items:
            if (ident := item.get("id")) is not None:
                label = str(ident)
                reserved = (":dispatch", ":arrival", ":xf:", ":fx:", ":ax:", ":lim:")
                if (type(ident) not in (str, int) or not label.strip() or label.startswith("@")
                        or any(token in label for token in reserved) or label in seen):
                    raise BuildError(f"{item['src']}: invalid or duplicate {kind} plan id {ident!r}")
                seen.add(label)
            if item["t0"] < 0:
                raise BuildError(f"{item['src']}: timeline start must be nonnegative")
            source_range(item, kind, fps)
            if kind == "audio":
                audio_automation_values(item)
    for v in vids:
        for kf in (v.get("keyframes") or []):
            if kf["prop"] not in KEYFRAME_PROPS:
                raise BuildError(f"{v['src']}: keyframe property {kf['prop']!r} is not supported")
        if v.get("look") and v["look"] not in LOOKS:
            raise BuildError(f"{v['src']}: unknown look {v['look']!r} (known: {', '.join(LOOKS)})")
        unknown = sorted(set(v.get("lumetri") or {}) - set(LUMETRI))
        if unknown:
            raise BuildError(f"{v['src']}: unknown Lumetri properties {unknown} (known: {', '.join(LUMETRI)})")


def require_ids(vids, auds):
    """--update matches items by plan id: every item needs one, and they are unique within video and audio."""
    for kind, items in (("video", vids), ("audio", auds)):
        missing = [f"{it.get('src')} @{it['t0']}" for it in items if it.get("id") is None]
        if missing:
            raise BuildError(f"--update needs an `id` on every plan item; {kind} items without one: "
                             f"{', '.join(missing[:6])}", 1)
        ids = [str(it["id"]) for it in items]
        dup = sorted({i for i in ids if ids.count(i) > 1}, key=str)
        if dup:
            raise BuildError(f"--update needs unique plan ids; duplicated {kind} ids: {dup}", 1)


STORAGE_CHECKS = (
    "Before resuming, the operator checks, in this order (references/storage.md, Resume after an unexpected "
    "disconnect): (0) copy the last verified project save and record its SHA-256 before anything else; "
    "(1) the original drives are reconnected at their original paths, and `production_roots.py list` shows every "
    "registered volume available with its registered UUID (a matching folder or volume name proves nothing); "
    "(2) every media file this build uses exists at its original path (and, where the production has a portable "
    "manifest, matches its size and SHA-256); "
    "(3) Premiere: after a remount it can show items offline although the files exist. If a Link Media dialog is "
    "open, press Cancel. Never press Locate, never relink by file name alone, never save while that dialog is open. "
    "Reopen the project only through the supported path (app_lifecycle.py quit, then app_lifecycle.py ensure or "
    "session.py startup); never send keystrokes, never force-quit, and report a missing Accessibility permission "
    "plainly. Read back the online media count; "
    "(4) a request that was pending at the stop has no receipt: --resume reconciles it or refuses it. "
    "Then run again with --resume --storage-verified: it re-checks the volume identities, every original path and "
    "the manifest's sizes and hashes, clears the pause, and continues.")
STORAGE_STARTUP = (
    "storage refused before any Premiere request was sent: {why}. Nothing changed in Premiere and there is nothing "
    "to reconcile. Reconnect the registered drive (or fix its configuration), check `production_roots.py list`, "
    "then run the same command again.")


def _write_json_atomic(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, default=str) + "\n")
    os.replace(tmp, path)


def record_storage_pause(project, target, volumes, journal, progress, why, ops=0, input_paths=()):
    """Best effort, after a mid-run storage stop and without the (now failing) storage check: a pause marker, a
    journal record and the progress phase `paused-storage`. They go into the production only when its directory is
    still the one pinned at start; otherwise the marker goes under the data home. Returns where it was recorded and
    any problem writing it (never raises: the stop itself must still be reported)."""
    pending = last_save = cp = None
    if journal is not None:
        open_intents = [k for k, s in journal.state.items() if s.get("intent") and not s.get("done")]
        pending = open_intents[-1] if open_intents else None
        cp = next((r for r in reversed(journal.records) if r.get("ev") == "checkpoint" and r.get("saved")), None)
        last_save = cp and {k: cp.get(k) for k in ("ops", "placed", "t")}
    doc = dict(ev="storage-pause", sequence=target, project=str(Path(project).absolute()), reason=why,
               pending_without_receipt=pending, last_verified_save=last_save,
               journal=str(journal.path) if journal is not None and journal.path else None,
               t=time.strftime("%Y-%m-%dT%H:%M:%S"), checks=STORAGE_CHECKS,
               mounts=volumes.mount_uuids, inputs=list(input_paths))
    intact = volumes is not None and volumes.project_intact()
    markers = production_storage.storage_pause_files(project)
    problems = []
    marker = None
    for candidate in markers if intact else markers[1:]:
        try:
            _write_json_atomic(candidate, doc)
            marker = candidate
            break
        except OSError as e:
            problems.append(f"pause marker {candidate}: {e}")
    if intact:
        try:
            if journal is not None and journal.path:
                journal.append_unchecked(**{k: v for k, v in doc.items() if k not in ("t", "checks", "journal")})
        except OSError as e:
            problems.append(f"journal: {e}")
        if progress is not None:
            progress.update(phase="paused-storage", ops=ops, last_save=cp, blocker=f"storage: {why}", force=True,
                            unchecked=True)
    return intact, marker, problems


def media_manifest_problems(project, paths):
    """Sizes of every file in the production's portable manifest, and the SHA-256 of those this build uses."""
    root = Path(project).resolve()
    man_path = root / ".film-editor" / "portable-manifest.json"
    if not man_path.is_file():
        return [], "no portable manifest (sizes and hashes not checked; original paths checked)"
    try:
        man = json.loads(man_path.read_text())
    except (OSError, ValueError) as e:
        return [f"portable manifest {man_path} unreadable: {e}"], None
    base = Path(man.get("root") or root)
    used = {Path(p).expanduser().resolve() for p in paths}
    problems, hashed = [], set()
    for f in man.get("files") or []:
        path = (base / f["path"]).resolve()
        if path not in used:
            continue
        try:
            size = path.stat().st_size
            if f.get("bytes") is not None and size != f["bytes"]:
                problems.append(f"{path}: {size} bytes, the manifest says {f['bytes']}")
                continue
            if f.get("sha256"):
                with path.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != f["sha256"]:
                        problems.append(f"{path}: SHA-256 differs from the portable manifest")
                hashed.add(path)
        except OSError as exc:
            problems.append(f"{path}: could not verify manifest entry ({exc})")
    note = f"portable manifest: {len(hashed)}/{len(used)} input hashes checked"
    if used - hashed:
        note += "; identity unverified for other inputs"
    return problems, note


def verify_storage_pause(project, input_paths, markers, volumes):
    """Clear all pause markers only after matching the paused mounts and checking the original inputs."""
    records = []
    used = set(input_paths)
    for marker in markers:
        try:
            doc = json.loads(marker.read_text())
            mounts, inputs = doc["mounts"], doc["inputs"]
            if not isinstance(mounts, dict) or not isinstance(inputs, list) or not all(isinstance(p, str) for p in inputs):
                raise ValueError("invalid pause record")
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise BuildError(f"storage pause kept: cannot read the original mount and media identities ({exc})", 2) from exc
        for path, uuid in mounts.items():
            if not uuid or volumes.mount_uuids.get(path) != uuid:
                raise BuildError(f"storage pause kept: cannot establish the original volume UUID at {path}. "
                                 + STORAGE_CHECKS, 2)
        used.update(inputs)
        records.append((marker, doc))
    volumes.check("save")
    problems = [f"{p}: missing at its original path" for p in sorted(used) if not Path(p).is_file()]
    more, note = media_manifest_problems(project, used)
    problems += more
    if problems:
        raise BuildError("storage pause kept: " + "; ".join(problems[:8])
                         + (f" (+{len(problems) - 8} more)" if len(problems) > 8 else "")
                         + ". Never relink by file name alone. " + STORAGE_CHECKS, 2)
    stamp = time.strftime("%Y%m%dT%H%M%S")
    for marker, doc in records:
        volumes.check()
        doc["verified"] = dict(t=stamp, original_paths=len(used), manifest=note)
        _write_json_atomic(marker.with_name(f"{marker.stem}.{stamp}.verified.json"), doc)
    for marker, _ in records:
        marker.unlink()
    return note


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--name", required=True, help="new sequence name; an existing name is refused (bump the version). "
                    "With --update: the EXISTING sequence to revise (it is cloned to the next version)")
    ap.add_argument("--pkg", action="append", default=[], help="graphics package spec JSON (repeatable)")
    ap.add_argument("--project", help="project root: deny rules, lease check, report location")
    ap.add_argument("--expect-project", help="the open Premiere project's name, e.g. 'My Film.prproj'; anything else stops")
    ap.add_argument("--bin", default="", help="bin path to move the new sequence into")
    ap.add_argument("--gfx-bin", default="03 Graphics", help="bin for imported package graphics")
    ap.add_argument("--stills-bin", default="02 Photos/Stills", help="bin for freeze_at stills")
    ap.add_argument("--media-root", help="folder holding the plan's sources, for freeze_at (default: the plan's folder)")
    lim = ap.add_mutually_exclusive_group()
    lim.add_argument("--limiter-ceiling", type=float, default=-2.5,
                     help="Hard Limiter safety ceiling on every audio clip, dB (default -2.5; 0 .. -100)")
    lim.add_argument("--no-limiter", dest="limiter_ceiling", action="store_const", const=None,
                     help="no Hard Limiter on the audio clips")
    ap.add_argument("--fps", help="frame rate as a decimal or ratio (default: the plan's fps, else 30)")
    ap.add_argument("--save", action="store_true", help="save_project after a clean readback (ask the director first)")
    ap.add_argument("--remove-empty-tracks", action="store_true", help="after a clean readback, on the new sequence only")
    ap.add_argument("--timeout", type=float, help="seconds per connector call")
    ap.add_argument("--report", help="where to write the build report (default: next to the plan)")
    ap.add_argument("--guided-plan-subject", help="the current splice.py Build stop's plan digest, to produce a guided receipt")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--resume", action="store_true",
                    help="continue an interrupted build or update: read Premiere's real state (items, sequence, "
                         "timeline), reconcile it with the journal and the plan, skip what is verifiably there, and "
                         "continue from the first missing step. Required after any exit 4/5/7 and whenever a journal exists")
    ap.add_argument("--no-auto-guard", dest="no_auto_guard", action="store_true",
                    help="do not recover by itself from a Volume key rejected at a clip boundary")
    ap.add_argument("--key-guard-frames", type=int, default=0,
                    help="keep the first and last Volume key this many frames inside each audio clip (use 1 after a "
                         "connector rejection of a key at a clip boundary)")
    ap.add_argument("--working-copies", action="store_true",
                    help="place a verified, re-encoded working copy (working_copy.py: baseline RGB JPEG or PNG, "
                         "lineage to the original) of a picture whose encoding the importer rejects, instead of "
                         "refusing the build. Off by default: a build never re-encodes pictures unasked")
    ap.add_argument("--no-working-copies", action="store_true", help=argparse.SUPPRESS)   # the default; kept as a no-op
    ap.add_argument("--facts", help="source-evidence inventory JSON for fact_check.py (default: facts-inventory.json beside "
                    "the plan or in <project>/editing)")
    ap.add_argument("--repair", action="store_true",
                    help="with --resume: re-place only the journaled items whose clip is missing or wrong, refusing any "
                         "occupied slot or later clip on the same lane that a clamped overwrite could damage")
    ap.add_argument("--middle-slot", dest="middle_slot", action="store_true",
                    help="with --resume --repair: allow a guarded repair of a slot followed by later same-lane clips "
                         "this build placed. Needs a verified save (--save or a production build), refuses when clip "
                         "identity or the sequence duration cannot be read, and stops without saving if any neighbour "
                         "or the sequence duration changes. Experimental: fake-connector tested, not native-accepted")
    ap.add_argument("--redo-unverified", action="store_true",
                    help="with --resume: repeat a step that was started but cannot be read back (an effect, a marker) "
                         "after you checked in Premiere that it did not apply")
    ap.add_argument("--update", action="store_true",
                    help="surgical revision: apply the plan diff (by item id) to the existing sequence --name, on a "
                         "clone of it (the next version, or --to), after a create_checkpoint; only removed, moved, "
                         "changed and added items are touched. Refuses an APPROVED sequence")
    ap.add_argument("--to", help="with --update: the name of the new version (default: --name with its vNN bumped)")
    ap.add_argument("--generation", type=int,
                    help="the project-lease generation printed by `session.py claim` (default: read from the project's "
                         "lease at start); every lease re-check passes it")
    ap.add_argument("--lease-every", type=int, default=10, metavar="N",
                    help="re-verify the Premiere lease every N mutations and before every batch import (default 10); "
                         "a failed check stops the build with exit 7 and nothing further is sent")
    ap.add_argument("--import-batch", type=int, default=8, metavar="N", help="files per import_media call (default 8)")
    ap.add_argument("--import-timeout", type=float, default=300.0, metavar="S",
                    help="seconds per import batch (default 300); a timeout reads back what arrived and stops with exit 4")
    ap.add_argument("--max-ops", type=int, default=0, metavar="N",
                    help="pause before starting another item or removal once this run has attempted N native mutations. "
                         "Finishing the current item and saving its checkpoint can take additional mutations. "
                         "After exit 8, run again with --resume. 0 disables the threshold (default)")
    ap.add_argument("--checkpoint-every", type=int, metavar="N",
                    help="check for a due checkpoint at item and removal boundaries after at least N native mutation "
                         "attempts since the last checkpoint. The checkpoint save counts as an additional attempt. "
                         "Production defaults and caps depend on timeline size and host memory. "
                         "Disposable runs default to 50 and may use 0 to disable periodic checkpoints.")
    ap.add_argument("--active-every", type=int, default=5, metavar="N",
                    help="re-check the active sequence before clip-ID-targeted mutations at most every N of them "
                         "(position-targeted mutations always re-check; default 5)")
    ap.add_argument("--progress-every", type=float, default=20.0, metavar="S",
                    help="seconds between progress lines on stderr (phase changes, pauses and stops always print); "
                         "the same record is written to builds/<name>.progress.json. 0 = no stderr lines (default 20)")
    ap.add_argument("--full-reads", dest="lean_reads", action="store_false",
                    help="verify every placement against a full timeline read (the slower original behavior; every "
                         "placement re-reads the whole timeline). Default: lean reads between bounded full reads")
    ap.add_argument("--memory-stop-gb", type=float, metavar="GB",
                    help="pause when the Premiere process's resident size reaches GB (default 55%% of physical memory)")
    ap.add_argument("--swap-stop-gb", type=float, default=None, metavar="GB",
                    help="optional absolute swap ceiling (off by default: residual swap is not memory pressure; the gate "
                         "stops on critical pressure, active swap-out and swap growth during the run)")
    ap.add_argument("--swap-growth-stop-gb", type=float, default=2.0, metavar="GB",
                    help="pause when swap grows by GB during the run (default 2)")
    ap.add_argument("--growth-mb-per-op", type=float, metavar="MB",
                    help="pause when Premiere's resident size grows this many MB per native mutation over a window")
    ap.add_argument("--disposable", action="store_true",
                    help="this is a disposable test project (needs the marker file .film-editor/DISPOSABLE in the project "
                         "root): checkpoints save only with --save. Without it a build is a PRODUCTION build: every "
                         "checkpoint and the final readback save the project and verify the save")
    ap.add_argument("--retention", choices=("auto", "off", "report", "apply"), default="auto",
                    help="native sequence retention (native_retention.py) after a clean, verified-saved build: report = plan only "
                         "(never deletes), apply = remove the obsolete version sequences (verified save, project copy, "
                         "journaled, read back). auto (default) reports pending native acceptance")
    ap.add_argument("--force-production", dest="production", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--assume-lease", nargs="?", const=True, default=False, help=argparse.SUPPRESS)   # tests against a fake server only
    ap.add_argument("--storage-verified", action="store_true",
                    help="after a storage pause (exit 8, .film-editor/storage-pause.json): the operator has done the "
                         "checks the pause message lists. Re-checks volume identity, every original media path and the "
                         "portable manifest's sizes and hashes, then clears the pause; refused while anything differs")
    storage.add_override(ap)
    a = ap.parse_args(argv)
    volumes = journal = progress = client = b = None
    target = a.name
    try:
        if a.limiter_ceiling is not None:
            levels.db_to_limiter(a.limiter_ceiling)            # 0 .. -100 dB, else a usage error
        plan_data = None
        if a.guided_plan_subject:
            from handoff import guided_native_build
            if (not a.project or not a.expect_project or not a.report or not a.save or a.retention != "report"
                    or a.update or a.assume_lease or a.disposable or a.pkg or a.fps or prc.simulated_connector()):
                raise BuildError("guided Build needs the exact project, plan, name and report from splice.py status, "
                                 "with a live connector, --save --retention report, and the frame rate and items from editing/plan.json", 1)
            try:
                a.guided_paths, plan_data, a.guided_plan_sha256 = guided_native_build(
                    a.project, a.guided_plan_subject, a.name, a.plan, a.report, a.expect_project)
            except (OSError, ValueError) as e:
                raise BuildError(f"guided Build refused: {e}", 2) from e
            if a.guided_paths.report.exists() or a.guided_paths.report.is_symlink():
                raise BuildError("the guided build report already exists; preserve it and check the finish or resolve the edition", 2)
        plan, fps, vids, auds = load_plan(a.plan, a.pkg, a.fps, a.project, a.gfx_bin, plan_data=plan_data)
        if a.guided_plan_subject and any(item.get("kind") == "mov" for item in plan.get("video", [])):
            raise BuildError("this plan requires a graphics package. Guided Build currently accepts only items placed directly from editing/plan.json", 2)
        validate_plan(vids, auds, plan, fps)
        if a.update:
            require_ids(vids, auds)
            target = a.to or bump_name(a.name)
        else:
            target = a.name
        vmap, vt, nv, amap, at, na = layout(vids, auds, fps, plan.get("canonical_tracks"))
        print(f"plan {a.plan}: {len(vids)} video items on {nv} tracks {vt}; {len(auds)} audio on {na} tracks {at}")
        if a.dry_run:
            for i, v in enumerate(vids):
                print(f"  V{vmap[i] + 1:<3} {picture_tier(v):10s} {v['t0']:8.3f}-{v['t1']:8.3f} {v['src']}")
            for i, x in enumerate(auds):
                print(f"  A{amap[i] + 1:<3} {audio_tier(x):10s} {x['t0']:8.3f}-{x['t1']:8.3f} {x['src']} {x.get('gain', 0)} dB")
            return 0
        if not (a.project and a.expect_project):
            raise BuildError("a live build needs --project and --expect-project")
        if a.disposable and not (Path(a.project) / ".film-editor" / "DISPOSABLE").is_file():
            raise BuildError("--disposable needs the marker file .film-editor/DISPOSABLE in the project root: a "
                             "production build never skips its verified saves", 1)
        if a.repair and not a.resume:
            raise BuildError("--repair continues an interrupted or damaged build: pass --resume with it", 1)
        if a.middle_slot and not a.repair:
            raise BuildError("--middle-slot is a kind of repair: pass --resume --repair with it", 1)
        a.production = bool(a.production or not (a.assume_lease or a.disposable))
        if a.production:
            host_mb = host_memory.default_sampler()().get("physical_mb")
            planned_items = len(vids) + len(auds)
            if a.update:
                source_state = Journal(journal_path(a.project, a.name)).last("state") or {}
                planned_items = max(planned_items, len(source_state.get("items") or []))
            default_interval, cap = checkpoint_limits(planned_items, host_mb)
            if a.checkpoint_every is None:
                a.checkpoint_every = default_interval
            if not 1 <= a.checkpoint_every <= cap:
                raise BuildError(f"--checkpoint-every must be 1–{cap} for this production and host", 1)
        elif a.checkpoint_every is None:
            a.checkpoint_every = 50
        elif not 0 <= a.checkpoint_every <= 200:
            raise BuildError("--checkpoint-every must be 0–200 in a disposable build", 1)
        input_paths = [str(Path(it["path"]).expanduser().absolute()) for it in (*vids, *auds) if it.get("path")]
        source_mounts = [a.media_root] if a.media_root else []
        out = Path(a.report) if a.report else Path(a.plan).resolve().parent / f"build_{target.replace(' ', '_')}.json"
        journal_file = journal_path(a.project, target)
        try:
            pauses = production_storage.storage_pauses(a.project)
        except OSError as exc:
            raise BuildError(f"cannot check the production storage pause ({exc})", 2) from exc
        if pauses and not (a.resume and a.storage_verified):
            raise BuildError(f"a storage pause is recorded for this production ({', '.join(map(str, pauses))}): "
                             "nothing was sent to Premiere. " + STORAGE_CHECKS, 2)
        volumes = production_storage.MountedStorage(a.project, [a.plan, out, journal_file, *input_paths, *source_mounts])
        generation = a.generation if a.generation is not None else read_generation(a.project)
        if a.assume_lease:
            lease = assumed_lease(a.assume_lease)
        else:
            lease = lambda: check_lease(a.project, generation)
        if lease:
            lease()
        import intent
        hashes = intent.Hashes(a.project)
        verify_source_digests((*vids, *auds), hashes, volumes.check)
        if pauses:
            note = verify_storage_pause(a.project, input_paths, pauses, volumes)
            print(f"native_build: storage verified ({note}); the storage pause is cleared", file=sys.stderr)
        if a.pkg or any(v.get("still") for v in vids):     # imports graphics packages and writes stills
            storage.gate_or_exit(a.project, "import", override=a.storage_override, project=a.project)
        director_intent_preflight(a, vids, auds, hashes=hashes)   # before any connector call: rejected material never reaches Premiere
        volumes.check()
        hard_exclusions = any(i["strength"] == "hard" and i["kind"] == "exclusion"
                              for i in intent.load_items(a.project)) if any(v.get("still") for v in vids) else False
        strict_stills = hard_exclusions or any(v.get("still") and v.get("source_sha256") for v in vids)
        vids = extract_stills(vids, a.plan, a.media_root, a.stills_bin, storage_check=volumes.check,
                              hashes=hashes if strict_stills else None)
        volumes.check()
        log = Path(a.plan).resolve().parent / f"build_{target.replace(' ', '_')}.calls.jsonl"
        journal = Journal(journal_file, storage_check=volumes.check)
        copies_used = []
        if a.project and a.working_copies:
            # opt-in: an encoding the importer refuses (progressive or CMYK JPEG, ...) is placed from a verified,
            # re-encoded working copy with lineage to its original; the original was checked above and is never
            # changed. The builder journals each substitution before anything is imported or placed, so a build that
            # then fails still records it.
            vids, copies_used = working_copy.substitute(a.project, vids, create=True, hashes=hashes)
            for c in copies_used:
                print(f"native_build: {c['src']} uses a working copy ({c['label']}, {c['reason']}): {c['copy']}",
                      file=sys.stderr)
            volumes.check()
        with live_build_hold(a.project, target), \
                prc.open_client(a.project, a.timeout, log=log, storage_check=volumes.check) as client:
            connected, text = client.status(wait=15)
            if not connected:
                raise prc.ClientError(prc.NOT_CONNECTED, 5)
            if a.guided_plan_subject and prc.simulated_connector(client):
                raise BuildError("guided Build needs the live Premiere connector", 2)
            gate = host_memory.MemoryGate(host_memory.Policy(
                app_stop_mb=a.memory_stop_gb * 1024 if a.memory_stop_gb else None,
                swap_stop_mb=a.swap_stop_gb * 1024 if a.swap_stop_gb else None,
                swap_growth_stop_mb=a.swap_growth_stop_gb * 1024,
                growth_mb_per_op=a.growth_mb_per_op))
            progress = Progress(journal.path.with_suffix(".progress.json") if journal.path else None,
                                len(vids) + len(auds), every=a.progress_every,
                                stream=sys.stderr if a.progress_every > 0 else None,
                                storage_check=volumes.check)
            b = Builder(client, plan, fps, vids, auds, a, journal=journal, lease=lease, gate=gate, progress=progress)
            b.working_copies = copies_used
            try:
                report = (b.update if a.update else b.run)(vmap, vt, nv, amap, at, na)
            except BuildError as e:
                if e.code not in (6, host_memory.EXIT_PAUSED):
                    raise
                report = dict(sequence=target, readback_problems=[] if isinstance(e, Paused) else [str(e)],
                              saved=False, journal=str(journal.path))
                if isinstance(e, Paused):
                    report["paused"] = dict(e.info, message=str(e))
            if copies_used:
                report["working_copies"] = copies_used
            report["mutation_accounting"] = dict(max_ops=b.max_ops, checkpoint_every=b.ckpt_every,
                                                 attempted_mutations=b.ops, last_checkpoint=b.last_checkpoint)
            if (report.get("saved") and not report.get("readback_problems") and not report.get("paused")
                    and a.retention != "off"):
                volumes.check()
                import native_retention as NR
                mode = NR.resolve_mode(a.project, a.retention)
                # The build's own result stays authoritative: the retention outcome is reported (report["retention"],
                # stderr below) and never changes this exit code.
                report["retention"] = NR.at_checkpoint(client, a.project, a.expect_project, mode, lease=lease,
                                                       protect=[target, a.name, str(b.seqid)], trigger="build",
                                                       swap_stop_gb=a.swap_stop_gb, memory_stop_gb=a.memory_stop_gb,
                                                       growth_mb_per_op=a.growth_mb_per_op,
                                                       swap_growth_stop_gb=a.swap_growth_stop_gb)
        volumes.check()
        if report.get("paused") and out.exists():
            out = out.with_name(out.stem + ".paused.json")      # never clobber an earlier complete report
        if a.guided_plan_subject:
            if report.get("guided"):
                from handoff import artifact_sha
                lease()
                if (artifact_sha(a.guided_paths.project) != report["guided"]["project_sha256"]
                        or artifact_sha(a.guided_paths.plan) != a.guided_plan_sha256):
                    raise BuildError("the guided plan or project changed before the build receipt could be recorded", 2)
                out.parent.mkdir(parents=True, exist_ok=True)
                with out.open("x", encoding="utf-8") as stream:
                    json.dump(report, stream, indent=1)
                    stream.write("\n")
        else:
            out.write_text(json.dumps(report, indent=1) + "\n")
        if plan.get("canonical_tracks") is not None and report.get("native_cost"):
            # These are observed builder calls. Reopening is a separate acceptance step.
            events = {"tool_calls": report["native_cost"]["calls"], "save_reopen": "untested"}
            volumes.check()
            out.with_suffix(".events.json").write_text(json.dumps(events, indent=1) + "\n")
        print(json.dumps(report, indent=1))
        if report.get("paused"):
            print(f"native_build: {report['paused']['message']}", file=sys.stderr)
            if (report["paused"]["reason"] == "memory" and a.disposable and a.save
                    and not a.production and not a.assume_lease and not prc.simulated_connector()):
                import app_lifecycle
                try:
                    record = app_lifecycle.discover().get("premiere")
                    if not record:
                        raise app_lifecycle.Refused("Premiere installation could not be identified")
                    receipt = app_lifecycle.yield_disposable(
                        a.project, a.expect_project, app_lifecycle.Connector(a.project), record)
                    print(f"native_build: disposable checkpoint saved and Premiere released ({receipt})",
                          file=sys.stderr)
                except (app_lifecycle.Refused, prc.ClientError, OSError, ValueError,
                        subprocess.SubprocessError, production_storage.Unavailable) as e:
                    print(f"native_build: disposable handoff could not be confirmed: {e}", file=sys.stderr)
            return host_memory.EXIT_PAUSED
        retention = report.get("retention") or {}
        if retention.get("exit"):
            print(f"native_build: the build is complete, but native sequence retention did not finish "
                  f"({retention.get('outcome')}, exit {retention['exit']}): {retention.get('error')}", file=sys.stderr)
        return 6 if report["readback_problems"] else 0
    except production_storage.Unavailable as e:
        if client is None or not client.sent_calls:
            print("native_build: " + STORAGE_STARTUP.format(why=e), file=sys.stderr)
            return 2
        intact, marker, problems = record_storage_pause(a.project, target, volumes, journal, progress, str(e),
                                                       ops=getattr(b, "ops", 0), input_paths=input_paths)
        where = (f"recorded in the production ({marker}), with a journal record" if intact and marker else
                 f"the production directory is not reachable as it was at start, so nothing was written into it; "
                 f"pause recorded at {marker}" if marker else "the pause could not be recorded anywhere")
        print(f"native_build: paused (storage unavailable): {e}. The application was left open and the last verified "
              f"save was not touched; nothing more was sent. A request already sent may still have applied: treat "
              f"any pending request as unconfirmed. Pause {where}"
              + (f" (problems: {'; '.join(problems)})" if problems else "") + ". " + STORAGE_CHECKS,
              file=sys.stderr)
        return host_memory.EXIT_PAUSED
    except production_storage.RootsError as e:
        print(f"native_build: {e}. Nothing was sent to Premiere. Fix that file (validate it with "
              "`production_roots.py list`; assets/templates/storage-roots.example.json shows the format) or move it "
              "aside to use the storage policy's roots, then run again.", file=sys.stderr)
        return 1
    except (BuildError, prc.ClientError) as e:
        print(f"native_build: {e}", file=sys.stderr)
        return e.code
    except (OSError, ValueError, KeyError, TypeError, IndexError) as e:
        print(f"native_build: plan or response error: {e!r}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
