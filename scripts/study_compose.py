#!/usr/bin/env python3
"""Compose a short audiovisual study with ffmpeg: footage, kit overlays, role stems, split edits, a dialogue-driven duck
(audio_duck.py), a scrim under type, cut verification, and the final master by audio_master.py.
EXPERIMENTAL: synthetic-tested and used for seven studies; nobody has listened to the results. Standard library + ffmpeg/ffprobe.
Not a whole-film editor and not the ffmpeg-composite backend (references/backends/ffmpeg-composite.json lists it as a
short-study op). What is new here is only: role stems, the duck, split edits measured in frames, cut verification, the scrim.
Mastering is NOT done here: audio_master.master measures the encoded file, never limits unless the spec opts in, and says
when the result is out of range.

  study_compose.py render SPEC.json --out OUT.mp4 [--keep-stems DIR] [--no-video] [--json]
  study_compose.py verify RECORD.json --export OUT.mp4 [--window 6] [--json]       cut frames found in the export
  study_compose.py sheet EXPORT.mp4 --out SHEET.png --times 1.0,4.5,... [--title T] [--cell 480]

SPEC (seconds; paths relative to the spec file):
  {"name": "s1", "size": [1920, 1080], "fps": 30, "duration_s": 12.0,
   "video":    [{"id": "ice", "src": "ice.webm", "in_s": 2.0, "start_s": 4.2, "dur_s": 7.0, "fit": "cover",
                 "focus": [0.5, 0.5], "zoom": [1.06, 1.0], "zoom_ease": "out", "fade_in_s": 0, "fade_out_s": 0.5,
                 "scrim": {"side": "bottom", "strength": 0.55, "from": 0.45,
                           "from_s": 0.4, "to_s": 7.0, "ramp_s": 0.5}}],  scrim: a black gradient under type; from_s/to_s (seconds in the
                                                                         clip) keep it to the time the type is up
   "overlays": [{"id": "map", "src": "map.mov", "start_s": 0, "in_s": 0, "dur_s": 6.2}],        alpha movies on top
   "audio":    [{"id": "amb", "role": "ambience", "src": "ice.webm", "in_s": 2.0, "start_s": 4.2, "dur_s": 7.0,
                 "gain_db": -6, "fade_in_s": 0.3, "fade_out_s": 0.6},
                {"id": "ice-snd", "role": "ambience", "from_video": "ice", "lead_s": 0.8, "tail_s": 0, "gain_db": -3,
                 "fade_in_s": 0.7},                                       a J-cut: the incoming sound starts 0.8 s early
                {"id": "hit", "role": "sfx", "src": "tick.wav", "anchor_s": 4.2, "onset_in_src_s": 0.0}],
   "duck":   {"under": "dialogue", "targets": ["music", "ambience"], "depth_db": 12, "attack_s": 0.18, "release_s": 0.6,
              "hold_s": 0.25, "lead_s": 0.0},
   "master": {"destination": "youtube", "target_lufs": -16.5, "true_peak_dbtp": -2.0, "limiter": false}}

RULES.
- Every source range is checked against its file (a clip too short, a negative source start, a missing file stop the
  render with the reason); nothing is padded silently. `lead_s` is the split edit: from_video items take the clip's own
  sound from `in_s - lead_s` (the sound of the NEXT shot under the previous one, a J-cut) to `in_s + dur_s + tail_s`
  (the sound of this shot over the next, an L-cut); the record gives the offset in frames against the picture cut.
- Roles are mixed as stems first: dialogue, music, ambience, camera, sfx. A `duck` derives the gain curve from the
  DIALOGUE stem (audio_duck.py: voice regions, attack before the first syllable, hold, release) and multiplies the target
  stems by it, then the stems are summed. The record carries the voice regions, the dips and the measured depth.
- Stems and the mix are 32-bit float until the master, so a hot sum is not clipped on the way. The master is
  audio_master.master run on the rendered file (video copied bit-exact, audio encoded once to AAC, the ENCODED file
  measured): one static gain to the target, reduced if true peak would pass the ceiling (shortfall reported), a true-peak
  limiter only with "limiter": true. audio_master's own record is stored under `master` in the compose record.
- The record (OUT.compose.json) lists every placement in frames, the cuts a verify pass looks for, the sound events in
  av_timeline format, the duck and loudness measurements and the exact ffmpeg commands. It makes no listening claim.
- `scrim`: a black gradient under type on one clip; a `zoom` is [z0, z1] with both >= 1 (no soft upscale below the frame).
- `lead_s` / `tail_s` are snapped to whole frames (the snapped value is in the record). An anchored sound starts at
  anchor - (onset - in_s); an onset before in_s is refused. Source start times are honoured.
Exit codes: 0 ok, 1 render or verification failed, 2 refused (spec or sources), 3 verify found no cuts to verify,
6 rendered but the master is outside the accepted range (audio_master's exit 6).
"""
import argparse
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audio_duck  # noqa: E402
import audio_master  # noqa: E402

SR = 48000
ROLES = ("dialogue", "music", "ambience", "camera", "sfx")
SCRIM_SIDES = {"bottom": ("Y", False), "top": ("Y", True), "left": ("X", True), "right": ("X", False)}
EASE = {"linear": "{u}", "out": "(1-pow(1-({u}),3))", "in": "pow({u},3)", "inout": "(({u})*({u})*(3-2*({u})))"}


class Refused(Exception):
    pass


class RenderError(RuntimeError):
    pass


def sh(cmd, binary=False):
    p = subprocess.run([str(c) for c in cmd], stdin=subprocess.DEVNULL, capture_output=True)
    return p.returncode, (p.stdout if binary else p.stdout.decode(errors="replace")), p.stderr.decode(errors="replace")


def ffprobe(path):
    rc, out, err = sh(["ffprobe", "-v", "error", "-show_entries", "format=duration,start_time:stream=codec_type,width,height,channels,sample_rate,r_frame_rate,start_time",
                       "-of", "json", path])
    if rc:
        raise Refused(f"cannot read {path}: {err.strip()[-200:]}")
    j = json.loads(out)
    streams = j.get("streams", [])
    return {"duration": float(j.get("format", {}).get("duration") or 0), "format_start": _num(j.get("format", {}).get("start_time")), "video": next((s for s in streams if s["codec_type"] == "video"), None),
            "audio": next((s for s in streams if s["codec_type"] == "audio"), None)}


def _num(v):
    try:
        return float(v or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _start(stream, format_start=0.0):
    """Where the stream's first sample sits on the clock ffmpeg trims by. The CLI subtracts the container start_time from every stream, so a stream's offset is its own start_time minus the container's."""
    return _num((stream or {}).get("start_time")) - format_start


def fr(sec, fps):
    return int(round(float(sec) * fps))


# ---------------------------------------------------------------- spec -> plan
def load_spec(path):
    path = Path(path)
    try:
        spec = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise Refused(f"cannot read the spec {path}: {e}")
    spec["_base"] = str(path.resolve().parent)
    return spec


def resolve(spec, p):
    q = Path(p).expanduser()
    return str(q if q.is_absolute() else Path(spec["_base"]) / q)


def plan(spec):
    """The normalised plan: probed sources, every item in seconds and frames, the cuts and sound events. Raises Refused."""
    size = spec.get("size") or [1920, 1080]
    W, H = int(size[0]), int(size[1])
    fps = float(spec.get("fps", 30))
    probes = {}

    def probe(p):
        if p not in probes:
            if not Path(p).is_file():
                raise Refused(f"no such file: {p}")
            probes[p] = ffprobe(p)
        return probes[p]

    videos, overlays, audio = [], [], []
    for v in spec.get("video", []):
        src = resolve(spec, v["src"])
        pr = probe(src)
        if not pr["video"]:
            raise Refused(f"video {v.get('id')}: {src} has no picture")
        item = {"id": v["id"], "src": src, "in_s": float(v.get("in_s", 0)), "start_s": float(v.get("start_s", 0)), "dur_s": float(v["dur_s"]),
                "fit": v.get("fit", "cover"), "focus": v.get("focus", [0.5, 0.5]), "zoom": v.get("zoom"), "zoom_ease": v.get("zoom_ease", "out"),
                "fade_in_s": float(v.get("fade_in_s", 0)), "fade_out_s": float(v.get("fade_out_s", 0)), "hard_cut": v.get("hard_cut", True), "scrim": v.get("scrim")}
        sc = item["scrim"]
        if sc is not None:
            if not isinstance(sc, dict) or sc.get("side", "bottom") not in SCRIM_SIDES or not (0 < float(sc.get("strength", 0.5)) <= 0.9) \
                    or not (0 <= float(sc.get("from", 0.45)) < 1):
                raise Refused(f"video {item['id']}: scrim is {{side: {'|'.join(SCRIM_SIDES)}, strength: 0-0.9, from: 0-1, from_s?, to_s?, ramp_s?}}")
            a_s, b_s, ramp = float(sc.get("from_s", 0)), float(sc.get("to_s", item["dur_s"])), float(sc.get("ramp_s", 0.5))
            if not (0 <= a_s < b_s <= item["dur_s"] + 1e-6) or ramp <= 0 or ramp * 2 > b_s - a_s + 1e-6:
                raise Refused(f"video {item['id']}: scrim from_s/to_s must sit inside the clip (0-{item['dur_s']:g} s) and be at least two ramps long (ramp_s {ramp:g})")
        if item["in_s"] < -1e-6 or item["in_s"] + item["dur_s"] > pr["duration"] + 0.034:
            raise Refused(f"video {item['id']}: source range {item['in_s']:g}-{item['in_s'] + item['dur_s']:g} s is outside {Path(src).name} "
                          f"({pr['duration']:.2f} s)")
        if item["fit"] not in ("cover", "contain"):
            raise Refused(f"video {item['id']}: fit must be cover or contain")
        if item["zoom_ease"] not in EASE:
            raise Refused(f"video {item['id']}: zoom_ease must be one of {', '.join(EASE)}")
        if item["zoom"]:
            if len(item["zoom"]) != 2 or min(float(z) for z in item["zoom"]) < 1.0 - 1e-9:
                raise Refused(f"video {item['id']}: zoom is [z0, z1] with both >= 1: below 1 the picture is smaller than the frame")
        item["pts0"] = _start(pr["video"], pr["format_start"])
        item["start_frame"], item["end_frame"] = fr(item["start_s"], fps), fr(item["start_s"] + item["dur_s"], fps)
        item["source_fps"] = pr["video"].get("r_frame_rate")
        videos.append(item)
    for o in spec.get("overlays", []):
        src = resolve(spec, o["src"])
        pr = probe(src)
        dur = float(o.get("dur_s") or pr["duration"])
        item = {"id": o["id"], "src": src, "in_s": float(o.get("in_s", 0)), "start_s": float(o.get("start_s", 0)), "dur_s": dur}
        if item["in_s"] + dur > pr["duration"] + 0.05:
            raise Refused(f"overlay {item['id']}: {dur:g} s from {item['in_s']:g} s is outside {Path(src).name} ({pr['duration']:.2f} s)")
        item["start_frame"], item["end_frame"] = fr(item["start_s"], fps), fr(item["start_s"] + dur, fps)
        overlays.append(item)
    by_id = {v["id"]: v for v in videos}
    ids = [x["id"] for x in videos + overlays]
    if len(ids) != len(set(ids)):
        raise Refused("video and overlay ids must be unique")
    for a in spec.get("audio", []):
        if a.get("role") not in ROLES:
            raise Refused(f"audio {a.get('id')}: role must be one of {', '.join(ROLES)}")
        item = {"id": a["id"], "role": a["role"], "gain_db": float(a.get("gain_db", 0.0)), "fade_in_s": float(a.get("fade_in_s", 0.02)),
                "fade_out_s": float(a.get("fade_out_s", 0.02)), "split_edit": None}
        if a.get("from_video"):
            v = by_id.get(a["from_video"])
            if not v:
                raise Refused(f"audio {item['id']}: from_video {a['from_video']!r} is not a video id")
            lead, tail = float(a.get("lead_s", 0)), float(a.get("tail_s", 0))
            if lead < 0 or tail < 0:
                raise Refused(f"audio {item['id']}: lead_s and tail_s are >= 0")
            lead, tail = round(lead * fps) / fps, round(tail * fps) / fps          # whole frames: the record reports them
            item["lead_s"], item["tail_s"] = lead, tail
            if v["in_s"] - lead < -1e-6:
                raise Refused(f"audio {item['id']}: the lead of {lead:g} s needs {lead - v['in_s']:.2f} s of source before the in point "
                              f"({v['in_s']:g} s); shorten the lead or move the in point later")
            item.update(src=v["src"], in_s=v["in_s"] - lead, start_s=v["start_s"] - lead, dur_s=v["dur_s"] + lead + tail)
            if item["start_s"] < -1e-6:
                raise Refused(f"audio {item['id']}: the lead starts before the timeline (start {item['start_s']:.2f} s)")
            if lead:
                item["split_edit"] = {"kind": "j-cut", "picture_cut_frame": v["start_frame"], "audio_onset_frame": fr(item["start_s"], fps),
                                      "lead_frames": v["start_frame"] - fr(item["start_s"], fps), "video": v["id"]}
            if tail:
                item["split_edit"] = {**(item["split_edit"] or {}), "kind": "l-cut" if not lead else "j+l-cut",
                                      "picture_end_frame": v["end_frame"], "audio_end_frame": fr(item["start_s"] + item["dur_s"], fps),
                                      "tail_frames": fr(item["start_s"] + item["dur_s"], fps) - v["end_frame"], "video": v["id"]}
        else:
            item["src"] = resolve(spec, a["src"])
            item["in_s"] = float(a.get("in_s", 0))
            if "anchor_s" in a:
                onset = float(a.get("onset_in_src_s", 0.0))
                if onset < item["in_s"] - 1e-9:
                    raise Refused(f"audio {item['id']}: the onset ({onset:g} s in the source) is before the in point ({item['in_s']:g} s): "
                                  "the sound it should land on is not in the trimmed range")
                item["start_s"] = float(a["anchor_s"]) - (onset - item["in_s"])     # the onset lands on the anchor
                item["anchor_s"] = float(a["anchor_s"])
            else:
                item["start_s"] = float(a.get("start_s", 0))
            pr = probe(item["src"])
            item["dur_s"] = float(a.get("dur_s") or max(0.0, pr["duration"] - item["in_s"]))
        pr = probe(item["src"])
        if not pr["audio"]:
            raise Refused(f"audio {item['id']}: {item['src']} has no audio stream")
        if item["in_s"] + item["dur_s"] > pr["duration"] + 0.05:
            raise Refused(f"audio {item['id']}: range {item['in_s']:g}-{item['in_s'] + item['dur_s']:g} s is outside {Path(item['src']).name} "
                          f"({pr['duration']:.2f} s)")
        if item["start_s"] < -1e-6:
            raise Refused(f"audio {item['id']}: starts before the timeline ({item['start_s']:.3f} s)")
        item["channels"] = int(pr["audio"].get("channels") or 2)
        item["pts0"] = _start(pr["audio"], pr["format_start"])
        item["start_frame"] = fr(item["start_s"], fps)
        item["end_frame"] = fr(item["start_s"] + item["dur_s"], fps)
        audio.append(item)
    if len({a["id"] for a in audio}) != len(audio):
        raise Refused("audio ids must be unique")
    end = max([v["start_s"] + v["dur_s"] for v in videos] + [o["start_s"] + o["dur_s"] for o in overlays] +
              [a["start_s"] + a["dur_s"] for a in audio] + [0.0])
    D = float(spec.get("duration_s") or end)
    if D < end - 1e-6 and not spec.get("duration_s"):
        D = end
    duck = spec.get("duck")
    if duck:
        if not any(a["role"] == duck.get("under", "dialogue") for a in audio):
            raise Refused(f"duck: there is no {duck.get('under', 'dialogue')} audio to duck under")
        bad = [t for t in duck.get("targets", ["music"]) if t not in ROLES]
        if bad:
            raise Refused(f"duck: unknown target role(s) {bad}")
        if duck.get("under", "dialogue") in duck.get("targets", ["music"]):
            raise Refused(f"duck: the {duck.get('under', 'dialogue')} stem cannot duck itself (targets {duck.get('targets', ['music'])})")
    cuts = []
    ordered = sorted(videos, key=lambda v: v["start_frame"])
    for a, b in zip(ordered, ordered[1:]):
        if abs(a["end_frame"] - b["start_frame"]) <= 1 and b["hard_cut"] and not b["fade_in_s"] and not a["fade_out_s"]:
            cuts.append({"between": [a["id"], b["id"]], "frame": b["start_frame"]})
    return {"name": spec.get("name", "study"), "size": [W, H], "fps": fps, "duration_s": D, "frames": fr(D, fps), "video": videos,
            "overlays": overlays, "audio": audio, "duck": duck, "master": spec.get("master"), "cuts": cuts}


# ---------------------------------------------------------------- video
def video_graph(p, inputs):
    """-> (filter_complex string, final label). `inputs` maps ('v'|'o', id) -> ffmpeg input index."""
    W, H, fps, D = p["size"][0], p["size"][1], p["fps"], p["duration_s"]
    parts = [f"color=c=black:s={W}x{H}:r={fps:g}:d={D:.4f},format=yuv420p[base]"]
    last = "base"
    for n, v in enumerate(p["video"]):
        i = inputs[("v", v["id"])]
        a, d = v["in_s"], v["dur_s"]
        ch = [f"trim=start={a + v.get('pts0', 0.0):.4f}:duration={d:.4f}", "setpts=PTS-STARTPTS", f"fps={fps:g}"]
        if v["fit"] == "cover":
            ch.append(f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos")
        else:
            ch.append(f"scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black")
        fx, fy = v["focus"]
        if v["zoom"]:
            z0, z1 = float(v["zoom"][0]), float(v["zoom"][1])
            u = f"min(1,t/{max(d, 0.001):.4f})"
            z = f"({z0:.5f}+({z1 - z0:.5f})*{EASE[v['zoom_ease']].format(u=u)})"
            ch.append(f"scale=w='trunc(iw*{z}/2)*2':h='trunc(ih*{z}/2)*2':eval=frame:flags=bicubic")
        ch.append(f"crop={W}:{H}:x='(iw-{W})*{fx:.4f}':y='(ih-{H})*{fy:.4f}'")
        if v.get("scrim"):
            sc = v["scrim"]
            st, a0 = float(sc.get("strength", 0.5)), float(sc.get("from", 0.45))
            axis, flip = SCRIM_SIDES[sc.get("side", "bottom")]
            u = {"Y": "Y/H", "X": "X/W"}[axis]
            u = f"(1-{u})" if flip else u
            a_s, b_s, ramp = float(sc.get("from_s", 0)), float(sc.get("to_s", d)), float(sc.get("ramp_s", 0.5))
            # the scrim is only there while the type is: it eases in over ramp_s from from_s and out over ramp_s to to_s
            # (a whole-clip scrim, the default, has no ramps)
            env = "1" if ("from_s" not in sc and "to_s" not in sc) else f"min(1,max(0,(T-{a_s:.3f})/{ramp:.3f}))*min(1,max(0,({b_s:.3f}-T)/{ramp:.3f}))"
            parts.append(f"color=c=white:s=64x64:r={fps:g}:d={d:.4f},format=gray,geq=lum='255*{st:.3f}*({env})*pow(max(0,({u}-{a0:.3f})/{1 - a0:.3f}),1.6)',"
                         f"scale={W}:{H}:flags=bicubic,format=gray[sm{n}]")
            parts.append(f"color=c=black:s={W}x{H}:r={fps:g}:d={d:.4f},format=yuva420p[sb{n}]")
            parts.append(f"[sb{n}][sm{n}]alphamerge[sa{n}]")
            ch.append(f"__SCRIM{n}__")
        fades = []
        if v["fade_in_s"]:
            fades.append(f"fade=t=in:st=0:d={v['fade_in_s']:.3f}:alpha=1")
        if v["fade_out_s"]:
            fades.append(f"fade=t=out:st={max(0, d - v['fade_out_s']):.3f}:d={v['fade_out_s']:.3f}:alpha=1")
        ch.append("format=yuva420p" if fades else "format=yuv420p")
        ch += fades
        ch.append(f"setpts=PTS+{v['start_s']:.4f}/TB")
        if v.get("scrim"):
            k = ch.index(f"__SCRIM{n}__")
            parts.append(f"[{i}:v]{','.join(ch[:k])},format=yuv420p[pre{n}]")
            parts.append(f"[pre{n}][sa{n}]overlay=format=auto:eof_action=pass,{','.join(ch[k + 1:]) or 'null'}[v{n}]")
        else:
            parts.append(f"[{i}:v]{','.join(ch)}[v{n}]")
        out = f"c{n}"
        parts.append(f"[{last}][v{n}]overlay=eof_action=pass:repeatlast=0:enable='between(t,{v['start_s']:.4f},{v['start_s'] + d:.4f})':format=auto[{out}]")
        last = out
    for n, o in enumerate(p["overlays"]):
        i = inputs[("o", o["id"])]
        ch = [f"trim=start={o['in_s']:.4f}:duration={o['dur_s']:.4f}", "setpts=PTS-STARTPTS", f"fps={fps:g}", "format=yuva444p",
              f"setpts=PTS+{o['start_s']:.4f}/TB"]
        parts.append(f"[{i}:v]{','.join(ch)}[o{n}]")
        out = f"d{n}"
        parts.append(f"[{last}][o{n}]overlay=eof_action=pass:repeatlast=0:enable='between(t,{o['start_s']:.4f},{o['start_s'] + o['dur_s']:.4f})':format=auto[{out}]")
        last = out
    parts.append(f"[{last}]format=yuv420p,trim=duration={D:.4f},setpts=PTS-STARTPTS[vout]")
    return ";".join(parts), "vout"


# ---------------------------------------------------------------- audio
def item_chain(a, D):
    ms = max(0, int(round(a["start_s"] * 1000)))
    upmix = "pan=stereo|c0=c0|c1=c0" if a["channels"] == 1 else "aformat=channel_layouts=stereo"
    d = a["dur_s"]
    ch = [f"atrim=start={a['in_s'] + a.get('pts0', 0.0):.4f}:duration={d:.4f}", "asetpts=PTS-STARTPTS", f"aresample={SR}", upmix,
          "aformat=sample_fmts=fltp:channel_layouts=stereo", f"volume={a['gain_db']:.3f}dB"]
    if a["fade_in_s"]:
        ch.append(f"afade=t=in:st=0:d={a['fade_in_s']:.3f}:curve=tri")
    if a["fade_out_s"]:
        ch.append(f"afade=t=out:st={max(0.0, d - a['fade_out_s']):.3f}:d={a['fade_out_s']:.3f}:curve=tri")
    if ms:
        ch.append(f"adelay={ms}|{ms}")
    ch.append(f"apad=whole_dur={D:.4f}")
    return ",".join(ch)


def render_stem(role, items, p, out_wav, commands):
    D = p["duration_s"]
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error"]
    for a in items:
        cmd += ["-i", a["src"]]
    parts = [f"[{i}:a:0]{item_chain(a, D)}[a{i}]" for i, a in enumerate(items)]
    mix = "".join(f"[a{i}]" for i in range(len(items)))
    # no atrim after apad: it cut a padded stem back to the item's own length; the output is bounded by -t instead
    parts.append(f"{mix}amix=inputs={len(items)}:normalize=0:duration=longest[o]" if len(items) > 1 else "[a0]anull[o]")
    cmd += ["-filter_complex", ";".join(parts), "-map", "[o]", "-t", f"{D:.4f}", "-ar", str(SR), "-c:a", "pcm_f32le", "-y", str(out_wav)]
    commands.append([str(c) for c in cmd])
    rc, _, err = sh(cmd)
    if rc:
        raise RenderError(f"{role} stem failed: {err.strip()[-400:]}")


def mix_stems(stems, p, out_wav, commands):
    """Sum the stems into one 32-bit float WAV. No gain, no limiter: the master is audio_master's job on the encoded file."""
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error"]
    for s_ in stems:
        cmd += ["-i", str(s_)]
    n = len(stems)
    mixf = (f"{''.join(f'[{i}:a]' for i in range(n))}amix=inputs={n}:normalize=0:duration=longest" if n > 1 else "[0:a]anull")
    c0 = cmd + ["-filter_complex", f"{mixf}[o]", "-map", "[o]", "-t", f"{p['duration_s']:.4f}", "-c:a", "pcm_f32le", "-ar", str(SR), "-y", str(out_wav)]
    commands.append([str(c) for c in c0])
    rc, _, err = sh(c0)
    if rc:
        raise RenderError(f"mix failed: {err.strip()[-300:]}")


def sound_events(p):
    """av_timeline events for the placed sound: every sfx at its onset, and the split edits as markers."""
    ev = []
    for a in p["audio"]:
        if a["role"] == "sfx":
            ev.append({"t": round(a.get("anchor_s", a["start_s"]), 4), "kind": "sfx", "id": a["id"], "source": "plan:study_compose"})
    return {"version": 1, "fps": p["fps"], "duration": round(p["duration_s"], 3), "events": ev}


# ---------------------------------------------------------------- render
def render(spec_path, out, keep_stems=None, no_video=False):
    spec = load_spec(spec_path)
    p = plan(spec)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    commands = []
    record = {"tool": "study_compose.py", "name": p["name"], "size": p["size"], "fps": p["fps"], "duration_s": round(p["duration_s"], 4), "frames": p["frames"],
              "video": [{k: v[k] for k in ("id", "src", "in_s", "start_s", "dur_s", "start_frame", "end_frame", "fit", "zoom", "scrim", "source_fps")} for v in p["video"]],
              "overlays": [{k: o[k] for k in ("id", "src", "in_s", "start_s", "dur_s", "start_frame", "end_frame")} for o in p["overlays"]],
              "audio": [{k: a.get(k) for k in ("id", "role", "src", "in_s", "start_s", "dur_s", "gain_db", "fade_in_s", "fade_out_s", "start_frame", "end_frame",
                                               "anchor_s", "split_edit")} for a in p["audio"]],
              "cuts": p["cuts"], "timeline": sound_events(p), "claims": "measured only; no listening review"}
    with tempfile.TemporaryDirectory(prefix="study-compose-") as td:
        work = Path(td)
        stems, role_stem = [], {}
        for role in ROLES:
            items = [a for a in p["audio"] if a["role"] == role]
            if items:
                w = work / f"stem-{role}.wav"
                render_stem(role, items, p, w, commands)
                role_stem[role] = w
        duck = p["duck"]
        if duck:
            under = duck.get("under", "dialogue")
            envp, jp = work / "duck-env.wav", work / "duck.json"
            regions, vad = audio_duck.find_regions(role_stem[under], **{k: duck.get(k) for k in ("threshold_db", "margin_db", "min_speech_s", "min_gap_s", "floor_db")})
            if not regions:
                raise Refused("duck: " + (vad.get("warning") or f"no voice found in the {under} stem"))
            hold_through = float(duck.get("hold_through_s", 0.0))
            env, dips = audio_duck.build_envelope(regions, p["duration_s"], duck.get("depth_db", 12.0), duck.get("attack_s", 0.18),
                                                  duck.get("release_s", 0.6), duck.get("hold_s", 0.25), duck.get("lead_s", 0.0),
                                                  hold_through_s=hold_through)
            audio_duck.write_envelope_wav(envp, env)
            ramps = {"attack_s": duck.get("attack_s", 0.18), "release_s": duck.get("release_s", 0.6), "hold_s": duck.get("hold_s", 0.25),
                     "lead_s": duck.get("lead_s", 0.0), "hold_through_s": hold_through}
            measured = {}
            for t in duck.get("targets", ["music"]):
                if t not in role_stem:
                    continue
                ducked = work / f"stem-{t}.ducked.wav"
                audio_duck.apply_envelope(role_stem[t], envp, ducked)
                m = audio_duck.measure_depth(regions, role_stem[t], ducked, ramps)
                m["problems"] = audio_duck.verdict(m, requested_db=float(duck.get("depth_db", 12.0)))
                measured[t] = m
                if keep_stems:
                    Path(keep_stems).mkdir(parents=True, exist_ok=True)
                    shutil.copy(role_stem[t], Path(keep_stems) / f"stem-{t}.preduck.wav")
                role_stem[t] = ducked
            record["duck"] = {"under": under, "targets": duck.get("targets", ["music"]), "depth_db": duck.get("depth_db", 12.0), "attack_s": ramps["attack_s"],
                              "release_s": ramps["release_s"], "hold_s": ramps["hold_s"], "lead_s": duck.get("lead_s", 0.0),
                              "hold_through_s": hold_through, "vad": vad,
                              "regions": regions, "dips": [[round(a, 3), round(b, 3)] for a, b in dips],
                              "regions_frames": [[fr(a, p["fps"]), fr(b, p["fps"])] for a, b in regions], "measured": measured}
        mix = work / "mix.wav"
        if role_stem:
            mix_stems(list(role_stem.values()), p, mix, commands)
        if keep_stems:
            Path(keep_stems).mkdir(parents=True, exist_ok=True)
            for role, w in role_stem.items():
                shutil.copy(w, Path(keep_stems) / f"stem-{role}.wav")
            if role_stem:
                shutil.copy(mix, Path(keep_stems) / "mix.wav")
        if no_video:
            if role_stem:
                shutil.copy(mix, out.with_suffix(".wav"))
            record["output"] = str(out.with_suffix(".wav"))
            record["master"] = {"status": "unmastered", "note": "--no-video writes the unmastered role mix only: audio_master was not run, so no loudness or true-peak target was applied or checked"}
        else:
            inputs, cmd = {}, ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error"]
            k = 0
            for v in p["video"]:
                cmd += ["-i", v["src"]]
                inputs[("v", v["id"])] = k
                k += 1
            for o in p["overlays"]:
                cmd += ["-i", o["src"]]
                inputs[("o", o["id"])] = k
                k += 1
            graph, label = video_graph(p, inputs)
            cmd += ["-i", str(mix)] if role_stem else []
            ain = k
            cmd += ["-filter_complex", graph, "-map", f"[{label}]"]
            if role_stem:
                cmd += ["-map", f"{ain}:a"]
            W, H = p["size"]
            encoded = (work / "unmastered.mov") if role_stem else out
            cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "15", "-pix_fmt", "yuv420p", "-profile:v", "high", "-r", f"{p['fps']:g}",
                    "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
                    "-x264-params", "colorprim=bt709:transfer=bt709:colormatrix=bt709:range=tv", "-t", f"{p['duration_s']:.4f}"]
            if role_stem:
                cmd += ["-c:a", "pcm_f32le", "-ar", str(SR)]      # unmastered, float: audio_master encodes once, from this
            else:
                cmd += ["-movflags", "+faststart"]
            cmd += ["-y", str(encoded)]
            commands.append([str(c) for c in cmd])
            rc, _, err = sh(cmd)
            if rc:
                raise RenderError(f"video render failed: {err.strip()[-600:]}")
            if role_stem:
                m = p.get("master") or {}
                mrec_path = out.with_suffix(".master.json")
                for stale in (out, mrec_path):                    # this tool's own earlier render of the same name; audio_master never overwrites
                    stale.unlink(missing_ok=True)
                code, mrec = audio_master.master(encoded, out, destination=m.get("destination"), target=m.get("target_lufs"),
                                                 tp=m.get("true_peak_dbtp"), limiter=bool(m.get("limiter", False)),
                                                 lra_tol=float(m.get("lra_tol", 1.0)), record=mrec_path, with_advice=False)
                record["master"] = {**mrec, "exit_code": code}
                if code not in (0, 6):
                    raise RenderError(f"audio_master {mrec.get('status')}: {'; '.join(mrec.get('problems') or [])}")
            record["output"] = str(out)
            h = hashlib.sha256()
            with open(out, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            record["output_sha256"] = h.hexdigest()
            record["output_bytes"] = out.stat().st_size
    record["commands"] = commands
    rec_path = out.with_suffix(".compose.json")
    rec_path.write_text(json.dumps(record, indent=1))
    return record, rec_path


# ---------------------------------------------------------------- verify cuts
def gray_frames(export, t0, n, fps, size=(96, 54)):
    w, h = size
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{max(0.0, t0):.4f}", "-i", str(export), "-vf", f"scale={w}:{h}:flags=area,format=gray,fps={fps:g}",
           "-frames:v", str(n), "-f", "rawvideo", "-"]
    rc, out, err = sh(cmd, binary=True)
    if rc:
        raise RenderError(err.strip()[-200:])
    return [out[i * w * h:(i + 1) * w * h] for i in range(len(out) // (w * h))]


def verify(record_path, export, window=6):
    rec = json.loads(Path(record_path).read_text())
    fps = rec["fps"]
    rows = []
    for c in rec.get("cuts", []):
        f0 = max(0, c["frame"] - window)
        frames = gray_frames(export, f0 / fps, 2 * window + 1, fps)
        diffs = [sum(abs(a - b) for a, b in zip(frames[i], frames[i - 1])) / len(frames[i]) for i in range(1, len(frames))]
        if not diffs:
            rows.append({**c, "found_frame": None, "error_frames": None, "ok": False})
            continue
        best = max(range(len(diffs)), key=lambda i: diffs[i])
        found = f0 + best + 1
        rest = sorted(diffs)[:-1]
        strong = diffs[best] > 4 * (rest[len(rest) // 2] if rest else 0) + 2
        rows.append({**c, "found_frame": found, "error_frames": found - c["frame"], "diff": round(diffs[best], 2), "distinct": strong,
                     "ok": strong and abs(found - c["frame"]) <= 1})
    return rows


def contact_sheet(export, out, times, title=None, cell=480, columns=None):
    import swift_tools
    binary = swift_tools.compiled("contact_sheet", "labelled contact sheets (CoreGraphics)")
    out = Path(out)
    with tempfile.TemporaryDirectory(prefix="study-sheet-") as td:
        items = []
        for i, t in enumerate(times):
            img = Path(td) / f"f{i:02d}.png"
            rc, _, err = sh(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{t:.3f}", "-i", export, "-frames:v", "1", "-y", str(img)])
            if rc or not img.is_file():
                raise RenderError(f"cannot extract a frame at {t}: {err.strip()[-200:]}")
            m, s = divmod(t, 60)
            items.append({"image": str(img), "label": f"{int(m)}:{s:05.2f}", "sub": ""})
        spec = {"columns": columns or min(len(items), 4), "cell": cell, "title": title, "items": items}
        sp = Path(td) / "spec.json"
        sp.write_text(json.dumps(spec))
        rc, _, err = sh([binary, sp, out.with_suffix(".jpg")])
        if rc:
            raise RenderError(f"contact sheet failed: {err.strip()[-300:]}")
        jpg = out.with_suffix(".jpg")
        rc, _, err = sh(["ffmpeg", "-nostdin", "-v", "error", "-i", jpg, "-y", str(out)])
        if rc:
            raise RenderError(err.strip()[-200:])
        if jpg != out:
            jpg.unlink(missing_ok=True)
    return str(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Compose a short audiovisual study with ffmpeg.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("render")
    r.add_argument("spec")
    r.add_argument("--out", required=True)
    r.add_argument("--keep-stems", default=None)
    r.add_argument("--no-video", action="store_true")
    r.add_argument("--json", action="store_true")
    v = sub.add_parser("verify")
    v.add_argument("record")
    v.add_argument("--export", required=True)
    v.add_argument("--window", type=int, default=6)
    v.add_argument("--json", action="store_true")
    s = sub.add_parser("sheet")
    s.add_argument("export")
    s.add_argument("--out", required=True)
    s.add_argument("--times", required=True)
    s.add_argument("--title", default=None)
    s.add_argument("--cell", type=int, default=480)
    s.add_argument("--columns", type=int, default=None)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "render":
            rec, path = render(a.spec, a.out, a.keep_stems, a.no_video)
            if a.json:
                print(json.dumps(rec, indent=1))
            else:
                m = rec.get("master") or {}
                res = m.get("result") or {}
                if m.get("status") == "unmastered":
                    print(f"{rec['output']}  {rec['frames']} frames  UNMASTERED mix (--no-video: no loudness or true-peak pass)  -> {path}")
                else:
                    print(f"{rec['output']}  {rec['frames']} frames  loudness {res.get('integrated_lufs')} LUFS  true peak {res.get('true_peak_dbtp')} dBTP"
                          f"  master {m.get('status')}  -> {path}")
                for prob in m.get("problems") or []:
                    print("  MASTER: " + prob, file=sys.stderr)
            return 6 if (rec.get("master") or {}).get("exit_code") == 6 else 0
        if a.cmd == "verify":
            rows = verify(a.record, a.export, a.window)
            if not rows:
                print("no cuts to verify: the record lists no hard cut (a fade or overlap is not a cut this tool can find)")
                if a.json:
                    print(json.dumps({"status": "no-cuts", "rows": []}))
                return 3
            if a.json:
                print(json.dumps(rows, indent=1))
            for r_ in rows:
                if r_["found_frame"] is None:
                    print(f"cut {r_['between']}: not measurable")
                else:
                    print(f"cut {r_['between'][0]} -> {r_['between'][1]}: planned frame {r_['frame']}, found {r_['found_frame']} "
                          f"({r_['error_frames']:+d}) {'ok' if r_['ok'] else 'NOT CONFIRMED'}")
            return 0 if all(r_["ok"] for r_ in rows) else 1
        if a.cmd == "sheet":
            print(contact_sheet(a.export, a.out, [float(x) for x in a.times.split(",")], a.title, a.cell, a.columns))
            return 0
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    except (RenderError, audio_duck.DuckError) as e:
        print(f"study_compose: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
