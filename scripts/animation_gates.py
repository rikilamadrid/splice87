#!/usr/bin/env python3
"""Measurements behind the Animation Studio gates (issue #102, phases 2 to 4). Read-only; standard library + ffmpeg.

Each command measures and can BLOCK. None can pass a gate: acting, intelligibility, room tone, staging and the
viewers' understanding are people's judgements, recorded with the evidence they saw (references/creative-quality-gates.md).

  animation_gates.py mouth-keys RHUBARB.json --fps 24 --audio-sha256 HEX [--out KEYS.json]
        Convert a Rhubarb Lip Sync JSON (`mouthCues`: start, end, value) into editable frame-indexed mouth keys, labelled
        a first pass (`corrected_by: null`): the cue file a person then corrects by hand.

  animation_gates.py sync --keys KEYS.json --targets TARGETS.json [--audio SCENE.wav]
        Phase 3: compare named mouth events (closures, releases) with manually marked audio targets. The working aim is
        +-1 frame, the hard diagnostic limit +-2 frames. Needs at least three named events, a cue file someone corrected
        by hand, and the same audio digest in the keys, the targets and (when given) the WAV.

  animation_gates.py revision --before A --after B --changed START-END [--changed ...] [--fps 24]
        Phase 2 clean-copy revision: decode both renders frame by frame (lossless media: PNG sequence pattern, FFV1,
        ProRes 4444, ...) and verify that frames outside the declared changed ranges are identical and every declared
        range really changed. A difference outside the declaration blocks.

  animation_gates.py viewers --responses R.json --revision-sha256 HEX --beats notice,shield,release [--min 2 --panel 3]
        Phase 2 and 4 brief-blind tally: count recorded viewer answers bound to the exact delivered revision. Viewers
        who saw the brief, answered another revision or appear twice are not counted. The answers are people's.

Exit 0 measured (no block), 1 blocked, 2 refused (unreadable or mismatched input).

Formats
  KEYS     {"schema": "splice87.mouth-keys/1", "fps": "24/1", "audio_sha256": HEX, "frame_count": N (optional),
            "shapes": {"closed": ["A", "M"], ...} (optional), "corrected_by": "who corrected it" | null,
            "keys": [{"frame": 0, "shape": "X"}, ...]}            frames ascending and unique
  TARGETS  {"schema": "splice87.sync-targets/1", "audio_sha256": HEX, "sample_rate": 48000,
            "events": [{"name": "closure on 'bell'", "sample": 52800, "shapes": ["A"], "marked_by": "who"}]}
           `shapes` are the mouth drawings that realise the event; the nearest key of one of them within the search
           window is the one measured.
  R        {"schema": "splice87.viewer-responses/1",
            "responses": [{"viewer": "V1", "revision_sha256": HEX, "saw_brief": false,
                           "identified": {"notice": true, "shield": true, "release": false}, "recorded_by": "who"}]}
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

KEYS_SCHEMA = "splice87.mouth-keys/1"
TARGETS_SCHEMA = "splice87.sync-targets/1"
RESPONSES_SCHEMA = "splice87.viewer-responses/1"
AIM_FRAMES, LIMIT_FRAMES = 1, 2
SEARCH_FRAMES = 12
MIN_EVENTS = 3
NOT_A_PASS = "measurement only: acting, intelligibility, room tone and the director's verdict remain human gates"


class Refused(ValueError):
    """Input that cannot be measured: unreadable, inconsistent or bound to other audio."""


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def rate(value):
    """A frame rate as an exact Fraction from "24", "24/1", "30000/1001", 23.976 is refused (ambiguous)."""
    if isinstance(value, int) and value > 0:
        return Fraction(value)
    if isinstance(value, str) and re.fullmatch(r"[1-9]\d*(/[1-9]\d*)?", value.strip()):
        return Fraction(value.strip())
    raise Refused(f"frame rate {value!r}: give an integer or an exact ratio such as 30000/1001")


def load_json(path, schema):
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Refused(f"{path}: {e}")
    if not isinstance(doc, dict) or doc.get("schema") != schema:
        raise Refused(f"{path}: schema {schema} expected")
    return doc


def digest(value, what):
    """A SHA-256 hex digest, normalised to lower case so case never decides a comparison."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value.strip()):
        raise Refused(f"{what}: a SHA-256 hex digest is required")
    return value.strip().lower()


# ------------------------------------------------------------------------------------------------ mouth keys and sync

def mouth_keys_from_rhubarb(doc, fps, audio_sha256):
    """Rhubarb JSON to frame-indexed keys: each cue starts at the first frame whose timestamp is at or after its start.
    Repeated shapes collapse into one exposure; a later cue landing on the same frame replaces the earlier one."""
    fps = rate(fps)
    cues = doc.get("mouthCues") if isinstance(doc, dict) else None
    if not isinstance(cues, list) or not cues:
        raise Refused("a Rhubarb JSON with mouthCues is required")
    keys = {}
    for cue in cues:
        try:
            start, value = Fraction(str(cue["start"])), str(cue["value"])
        except (KeyError, TypeError, ValueError):
            raise Refused(f"mouth cue {cue!r}: start and value are required")
        frame = -(-(start * fps).numerator // (start * fps).denominator)       # ceiling: at or after the cue
        keys[frame] = value
    out, last = [], None
    for frame in sorted(keys):
        if keys[frame] != last:
            out.append({"frame": frame, "shape": keys[frame]})
            last = keys[frame]
    return {"schema": KEYS_SCHEMA, "fps": f"{fps.numerator}/{fps.denominator}", "audio_sha256": digest(audio_sha256, "audio"),
            "source": "rhubarb first pass", "corrected_by": None, "keys": out}


def check_keys(doc):
    """Problems that make a cue file not editable evidence (blocking), and the parsed keys."""
    problems = []
    keys = doc.get("keys")
    if not isinstance(keys, list) or not keys:
        raise Refused("keys: a non-empty list of {frame, shape} is required")
    frames = []
    for k in keys:
        if not (isinstance(k, dict) and type(k.get("frame")) is int and k["frame"] >= 0
                and isinstance(k.get("shape"), str) and k["shape"].strip()):
            raise Refused(f"key {k!r}: an integer frame >= 0 and a shape are required")
        frames.append(k["frame"])
    if frames != sorted(set(frames)):
        problems.append("keys are not in ascending order with one key per frame")
    count = doc.get("frame_count")
    if count is not None and (type(count) is not int or frames[-1] >= count):
        problems.append(f"a key lies beyond the shot's {count} frames")
    if not (isinstance(doc.get("corrected_by"), str) and doc["corrected_by"].strip()):
        problems.append("the cue file is an uncorrected first pass: a person must correct it and sign corrected_by")
    return problems, keys


def sync(keys_doc, targets_doc, audio_path=None):
    fps = rate(keys_doc.get("fps"))
    audio = digest(keys_doc.get("audio_sha256"), "keys audio_sha256")
    if digest(targets_doc.get("audio_sha256"), "targets audio_sha256") != audio:
        raise Refused("the cue file and the targets describe different audio")
    if audio_path is not None and sha256_file(audio_path) != audio:
        raise Refused(f"{audio_path} is not the audio the cue file and targets describe")
    sr = targets_doc.get("sample_rate")
    if type(sr) is not int or sr <= 0:
        raise Refused("targets sample_rate: a positive integer is required")
    problems, keys = check_keys(keys_doc)
    events = targets_doc.get("events")
    if not isinstance(events, list):
        raise Refused("targets events: a list is required")
    names = [e.get("name") for e in events if isinstance(e, dict)]
    if len(names) != len(events) or len(set(names)) != len(names) or not all(isinstance(n, str) and n for n in names):
        raise Refused("every target event needs a unique name")
    rows = []
    for e in events:
        if type(e.get("sample")) is not int or e["sample"] < 0 or not isinstance(e.get("shapes"), list) or not e["shapes"]:
            raise Refused(f"event {e['name']!r}: an integer sample and the shapes that realise it are required")
        if not (isinstance(e.get("marked_by"), str) and e["marked_by"].strip()):
            problems.append(f"event {e['name']!r} has no marked_by: targets must be marked by a person")
        target = Fraction(e["sample"]) * fps / sr                        # exact frame position of the sound
        near = [k for k in keys if k["shape"] in e["shapes"] and abs(k["frame"] - target) <= SEARCH_FRAMES]
        if not near:
            rows.append(dict(name=e["name"], target_frame=float(target), key_frame=None, offset_frames=None,
                             verdict="blocked", why=f"no {'/'.join(e['shapes'])} key within {SEARCH_FRAMES} frames"))
            continue
        key = min(near, key=lambda k: (abs(k["frame"] - target), k["frame"]))
        offset = key["frame"] - target
        verdict = ("within-aim" if abs(offset) <= AIM_FRAMES else "within-limit" if abs(offset) <= LIMIT_FRAMES
                   else "blocked")
        rows.append(dict(name=e["name"], target_frame=round(float(target), 3), key_frame=key["frame"],
                         offset_frames=round(float(offset), 3), verdict=verdict))
    if len(rows) < MIN_EVENTS:
        problems.append(f"{len(rows)} named event(s): at least {MIN_EVENTS} closures or releases are needed")
    blocked = bool(problems) or any(r["verdict"] == "blocked" for r in rows)
    worst = "blocked" if blocked else ("within-limit" if any(r["verdict"] == "within-limit" for r in rows) else "within-aim")
    return {"kind": "splice87/sync-check", "verdict": worst, "aim_frames": AIM_FRAMES, "limit_frames": LIMIT_FRAMES,
            "fps": f"{fps.numerator}/{fps.denominator}", "audio_sha256": audio, "events": rows, "problems": problems,
            "acceptance": NOT_A_PASS}


# ------------------------------------------------------------------------------------------------ clean-copy revision

def frame_hashes(media, ffmpeg="ffmpeg"):
    """SHA-256 of every decoded frame (rgba), in order. Lossy media re-encoded between versions will differ everywhere."""
    cmd = [ffmpeg, "-nostdin", "-v", "error"]
    if "%" in str(media):
        cmd += ["-start_number", "0", "-f", "image2"]
    cmd += ["-i", str(media), "-map", "0:v:0", "-pix_fmt", "rgba", "-f", "framehash", "-hash", "sha256", "-"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=600, check=True).stdout
    except (OSError, subprocess.SubprocessError) as e:
        raise Refused(f"{media}: cannot decode ({e})")
    hashes = [line.rsplit(",", 1)[1].strip() for line in out.splitlines() if line and not line.startswith("#")]
    if not hashes:
        raise Refused(f"{media}: no frames decoded")
    return hashes


def parse_ranges(specs):
    ranges = []
    for spec in specs:
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", spec.strip())
        if not m:
            raise Refused(f"changed range {spec!r}: use START-END (inclusive frame numbers)")
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        if b < a:
            raise Refused(f"changed range {spec!r}: END before START")
        ranges.append((a, b))
    if not ranges:
        raise Refused("declare at least one changed range")
    return sorted(ranges)


def revision(before, after, changed):
    ranges = parse_ranges(changed)
    a, b = frame_hashes(before), frame_hashes(after)
    problems = []
    if len(a) != len(b):
        problems.append(f"frame counts differ ({len(a)} before, {len(b)} after): the revision changed the shot length")
    n = min(len(a), len(b))
    if ranges[-1][1] >= n:
        problems.append(f"a declared range ends beyond the shot's {n} frames")
    differs = [i for i in range(n) if a[i] != b[i]]
    inside = lambda i: any(s <= i <= e for s, e in ranges)                 # noqa: E731
    undeclared = [i for i in differs if not inside(i)]
    if undeclared:
        problems.append(f"{len(undeclared)} frame(s) changed outside the declared ranges, first {undeclared[0]}")
    unchanged = [f"{s}-{e}" for s, e in ranges if not any(s <= i <= e for i in differs)]
    if unchanged:
        problems.append("declared range(s) did not change: " + ", ".join(unchanged))
    return {"kind": "splice87/revision-check", "verdict": "blocked" if problems else "isolated",
            "frames": n, "changed_frames": differs, "declared": [f"{s}-{e}" for s, e in ranges],
            "undeclared_changes": undeclared, "problems": problems,
            "acceptance": "measurement only: whether the change reads as intended is the director's call"}


# ------------------------------------------------------------------------------------------------ brief-blind viewers

def viewers(doc, revision_sha256, beats, minimum=2, panel=3):
    revision_sha256 = digest(revision_sha256, "revision")
    beats = [b.strip() for b in beats if b.strip()]
    if not beats:
        raise Refused("name the beats viewers must identify")
    responses = doc.get("responses")
    if not isinstance(responses, list):
        raise Refused("responses: a list is required")
    counted, excluded, seen = [], [], set()
    for r in responses:
        who = r.get("viewer") if isinstance(r, dict) else None
        if not isinstance(who, str) or not who.strip():
            raise Refused(f"response {r!r}: a viewer id is required")
        why = ("listed twice" if who in seen else "saw the brief" if r.get("saw_brief") is not False
               else "answered another revision" if str(r.get("revision_sha256") or "").strip().lower() != revision_sha256
               else "no recorded_by" if not (isinstance(r.get("recorded_by"), str) and r["recorded_by"].strip())
               else "no answer for every beat" if not (isinstance(r.get("identified"), dict)
                                                         and all(isinstance(r["identified"].get(b), bool) for b in beats))
               else None)
        seen.add(who)
        (excluded.append({"viewer": who, "why": why}) if why else counted.append(r))
    tally = {b: sum(1 for r in counted if r["identified"][b]) for b in beats}
    problems = []
    if len(counted) < panel:
        problems.append(f"{len(counted)} eligible brief-blind viewer(s): {panel} are needed")
    problems += [f"{b}: identified by {n} of {len(counted)}" for b, n in tally.items() if n < minimum]
    return {"kind": "splice87/viewer-tally", "verdict": "unmet" if problems else "met", "revision_sha256": revision_sha256,
            "eligible": len(counted), "tally": tally, "minimum": minimum, "panel": panel, "excluded": excluded,
            "problems": problems, "acceptance": "a tally of recorded human answers; the answers are the evidence"}


# ------------------------------------------------------------------------------------------------ command line

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("mouth-keys")
    m.add_argument("rhubarb")
    m.add_argument("--fps", required=True)
    m.add_argument("--audio-sha256", required=True)
    m.add_argument("--out")
    s = sub.add_parser("sync")
    s.add_argument("--keys", required=True)
    s.add_argument("--targets", required=True)
    s.add_argument("--audio")
    r = sub.add_parser("revision")
    r.add_argument("--before", required=True)
    r.add_argument("--after", required=True)
    r.add_argument("--changed", action="append", default=[])
    v = sub.add_parser("viewers")
    v.add_argument("--responses", required=True)
    v.add_argument("--revision-sha256", required=True)
    v.add_argument("--beats", required=True)
    v.add_argument("--min", type=int, default=2)
    v.add_argument("--panel", type=int, default=3)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "mouth-keys":
            try:
                doc = json.loads(Path(a.rhubarb).read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                raise Refused(f"{a.rhubarb}: {e}")
            out = mouth_keys_from_rhubarb(doc, a.fps, a.audio_sha256)
            text = json.dumps(out, indent=1) + "\n"
            Path(a.out).write_text(text) if a.out else sys.stdout.write(text)
            return 0
        if a.cmd == "sync":
            out = sync(load_json(a.keys, KEYS_SCHEMA), load_json(a.targets, TARGETS_SCHEMA), a.audio)
        elif a.cmd == "revision":
            out = revision(a.before, a.after, a.changed)
        else:
            out = viewers(load_json(a.responses, RESPONSES_SCHEMA), a.revision_sha256, a.beats.split(","), a.min, a.panel)
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    print(json.dumps(out, indent=1))
    return 1 if out["verdict"] in ("blocked", "unmet") else 0


if __name__ == "__main__":
    sys.exit(main())
