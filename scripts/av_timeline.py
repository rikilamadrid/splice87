#!/usr/bin/env python3
"""SPLICE87 shared audiovisual event timeline: one list of timed events that picture and sound tools all speak.

Standard library (+ ffmpeg for `verify`). The format is references/creative-lab/timeline.md.

  av_timeline.py validate TL.json
  av_timeline.py merge SRC [SRC ...] [--out TL.json] [--fps 30] [--dedupe-ms 10]
        SRC is [type:]path; type is web (window.EV / web_render events), kit (motion_kit cues.json), joins
        (transition_select plan output), music (music_analysis .music.json), plan (sound_plan plan), dialogue
        (sound_plan dialogue regions) or timeline; without a type the shape decides.
  av_timeline.py to-cues TL.json [--palette paper|digital-minimal|silent|PALETTE.json] [--dialogue D.json]
        [--fps 30] [--out PLAN.json] [--json]
  av_timeline.py export TL.json --to ev|sound-events|markers|dialogue [--out FILE]
  av_timeline.py verify --planned TL.json|PLAN.json --actual AUDIO.wav [--tolerance-ms 20] [--window-ms 150]
        [--kinds sfx] [--json]
  av_timeline.py lead TL.json [--frames 2] [--fps 30] [--out KEYS.json]
        picture keys for a sound-first edit: the frame each visual hit should land on, 2-3 frames BEFORE its sound
        (sfx, accented or strong beats, music-cue starts), so it reads as in sync at full speed
  av_timeline.py lead-check TL.json [--window-ms 150] [--json]
        each visual-hit against its nearest sound: in-sync when the picture leads by 2-3 frames, late or early
        otherwise (exit 1)

A TIMELINE is {"version": 1, "fps": 30, "duration": S | null, "events": [...]}; an event is
  {t, kind, id, source, t1?, label?, strength?: strong|normal|weak, protect?, cue?, transition?, accent?, from?, data?}
kind: visual-hit | beat | graphic-in | graphic-out | cut | transition | dialogue | silence | sfx | music-cue.
t is timeline seconds; t1 (>= t) closes a region (dialogue, silence, music-cue). source names where the event came
from (web:<page>, kit:<file>, joins:<file>, music:<file>, plan:<file>, dialogue:<file>); merge keeps it, and a
duplicate folded into another event is recorded in that event's "from".

to-cues turns events into a sound_plan plan with anchored, motivated defaults: graphic-in gets a designed in-sound only
when the palette maps one (a silent palette gives none); visual-hit an impact in sync (weak hits none); accented beats
a music-sync tick that hits the beat; a whip / speed-ramp / camera-motion transition air leading 6 frames; silence a
deliberate silence; sfx events their named synth category. Same-purpose cues closer than sound_plan's spacing are left
out with a reason. Dialogue regions block designed cues (sound_plan's dialogue rule) unless the event says protect:
true, in which case the cue ducks 6 dB under the voice. Voices and reactions are never synthesized (sound_plan refuses
them). The result still goes through `sound_plan.py check` and `render`.

verify is for STEMS: the designed-sound stem alone (sound_plan render), never the full mix, where a music or speech
transient would pass for the cue. It measures onsets in rendered audio (ffmpeg decode, 2 ms energy envelope, rise detection, sample refinement) and
reports planned-vs-actual errors for each planned sound: from a sound_plan plan its placed designed cues, from a
timeline the events of --kinds (default sfx). More than one onset inside --window-ms of a planned sound is reported as
ambiguous and fails that sound. Exit 0 when every planned onset is found, unambiguous, within the tolerance; 1 not.
"""
import argparse
import array
import json
import math
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

KINDS = ("visual-hit", "beat", "graphic-in", "graphic-out", "cut", "transition", "dialogue", "silence", "sfx",
         "music-cue")
REGION_KINDS = ("dialogue", "silence", "music-cue")
STRENGTHS = ("strong", "normal", "weak")
SOURCE_TYPES = ("web", "kit", "joins", "music", "plan", "dialogue", "timeline")
KIND_ORDER = {k: i for i, k in enumerate(("cut", "transition", "dialogue", "silence", "music-cue", "beat", "graphic-out",
                                          "graphic-in", "visual-hit", "sfx"))}
# window.EV and other free-form event names -> kind
ALIASES = {"hit": "visual-hit", "impact": "visual-hit", "land": "visual-hit", "pop": "visual-hit", "slam": "visual-hit",
           "in": "graphic-in", "enter": "graphic-in", "title-in": "graphic-in", "reveal": "graphic-in",
           "reveal-start": "graphic-in", "appear": "graphic-in",
           "out": "graphic-out", "exit": "graphic-out", "leave": "graphic-out", "title-out": "graphic-out",
           "hard-cut": "cut", "colour-cut": "cut", "color-cut": "cut", "whip": "transition", "wipe": "transition",
           "music": "music-cue", "sting": "sfx", "speech": "dialogue", "quiet": "silence"}
KIT_EVENTS = {"reveal-start": "graphic-in", "draw-start": "graphic-in", "exit": "graphic-out", "land": "visual-hit",
              "marker": "visual-hit", "draw-end": "visual-hit", "camera-move-start": "visual-hit",
              "camera-move-end": "visual-hit"}


class TimelineError(ValueError):
    pass


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        raise TimelineError(f"cannot read {path}: {e}")


def timeline(events, fps=30.0, duration=None):
    evs = sorted(events, key=lambda e: (float(e["t"]), KIND_ORDER.get(e["kind"], 99), str(e["id"])))
    return {"version": 1, "fps": float(fps), "duration": duration, "events": evs}


# ---------------------------------------------------------------- validation
def validate(tl):
    """-> list of problems (empty when valid)."""
    if not isinstance(tl, dict) or not isinstance(tl.get("events"), list):
        return ["a timeline is an object with an events list"]
    probs, seen = [], set()
    if tl.get("version") != 1:
        probs.append("version must be 1")
    for i, e in enumerate(tl["events"]):
        where = f"event {i + 1} ({e.get('id') if isinstance(e, dict) else '?'})"
        if not isinstance(e, dict):
            probs.append(f"{where}: not an object")
            continue
        t = e.get("t")
        if not isinstance(t, (int, float)) or isinstance(t, bool) or not math.isfinite(t) or t < 0:
            probs.append(f"{where}: t must be a number >= 0")
        if e.get("kind") not in KINDS:
            probs.append(f"{where}: kind {e.get('kind')!r} is not one of {', '.join(KINDS)}")
        if not isinstance(e.get("id"), str) or not e["id"]:
            probs.append(f"{where}: id must be a non-empty string")
        elif e["id"] in seen:
            probs.append(f"{where}: duplicate id")
        else:
            seen.add(e["id"])
        if not isinstance(e.get("source"), str) or not e["source"]:
            probs.append(f"{where}: source must name where the event came from")
        if e.get("t1") is not None:
            if not isinstance(e["t1"], (int, float)) or (isinstance(t, (int, float)) and e["t1"] < t):
                probs.append(f"{where}: t1 must be a number >= t")
        if e.get("strength") not in (None,) + STRENGTHS:
            probs.append(f"{where}: strength must be one of {', '.join(STRENGTHS)}")
    return probs


def require_valid(tl):
    p = validate(tl)
    if p:
        raise TimelineError("invalid timeline: " + "; ".join(p[:8]))
    return tl


# ---------------------------------------------------------------- into the timeline
def _ev(t, kind, eid, source, **kw):
    e = {"t": round(float(t), 6), "kind": kind, "id": str(eid), "source": source}
    e.update({k: v for k, v in kw.items() if v is not None})
    return e


def from_web(raw, source="web"):
    """window.EV ([{t, kind | type, id?, ...}] or {dur, ev}) -> timeline. Unknown types become sfx with cue = type."""
    dur = raw.get("dur") if isinstance(raw, dict) else None
    items = raw.get("ev", raw.get("events", [])) if isinstance(raw, dict) else raw
    out = []
    for i, x in enumerate(items or []):
        if not isinstance(x, dict) or x.get("t") is None:
            continue
        name = str(x.get("kind") or x.get("type") or "").lower()
        kind = name if name in KINDS else ALIASES.get(name)
        extra = {k: v for k, v in x.items() if k not in ("t", "kind", "type", "id", "source")}
        if kind is None:
            kind, extra["cue"] = "sfx", extra.get("cue") or name or None
        if name and name != kind:
            extra.setdefault("label", x.get("label") or name)
        out.append(_ev(x["t"], kind, x.get("id") or f"w{i + 1}", source, **extra))
    return timeline(out, duration=float(dur) if isinstance(dur, (int, float)) and dur > 0 else None)


def from_kit_cues(cues, source="kit"):
    items = cues.get("events", []) if isinstance(cues, dict) else cues
    out = []
    for i, c in enumerate(items):
        kind = KIT_EVENTS.get(c.get("event"))
        if kind is None or c.get("t") is None:
            continue
        weak = c["event"].startswith("camera-move") or c["event"] == "draw-end"
        out.append(_ev(c["t"], kind, f"k{i + 1}", source, label=f"{c.get('event')} {c.get('layer') or c.get('id') or ''}".strip(),
                       strength="weak" if weak else None, data={"event": c.get("event"), "type": c.get("type"),
                                                                "sfx": c.get("sfx")}))
    return timeline(out, duration=cues.get("duration_s") if isinstance(cues, dict) else None)


def from_joins(plan, source="joins"):
    """transition_select plan output ({joins: [{id, t, choice, audio}]}) or join inputs ({id, t, ...})."""
    items = plan.get("joins", []) if isinstance(plan, dict) else plan
    out = []
    for i, j in enumerate(items):
        if j.get("t") is None:
            continue
        choice = j.get("choice") or "cut"
        kind = "cut" if choice == "cut" else "transition"
        out.append(_ev(j["t"], kind, j.get("id") or f"j{i + 1}", source,
                       transition=None if kind == "cut" else choice, label=choice,
                       data={"audio": j.get("audio")} if j.get("audio") else None))
    return timeline(out)


def from_music(m, source="music", which="beats"):
    """music_analysis .music.json -> beat events; bars are accent, phrases strong accent."""
    beats = m.get("beats") or []
    bars, phrases = set(m.get("bars") or []), set(m.get("phrases") or [])
    out = []
    for i, b in enumerate(beats):
        bar, phrase = b in bars, b in phrases
        if which == "bars" and not bar or which == "phrases" and not phrase:
            continue
        out.append(_ev(b, "beat", f"b{i + 1}", source, accent=bool(bar) or None,
                       strength="strong" if phrase else "normal" if bar else "weak"))
    for i, s in enumerate(m.get("sections") or []):
        if s.get("start") is not None:
            out.append(_ev(s["start"], "music-cue", f"sec{i + 1}", source, t1=s.get("end"), label=f"section {i + 1}"))
    return timeline(out, duration=m.get("duration_s"))


PLAN_EVENT_KINDS = {"cut": "cut", "title-in": "graphic-in", "title-out": "graphic-out", "impact": "visual-hit",
                    "reveal": "visual-hit", "joke-beat": "visual-hit", "transition": "transition",
                    "location-change": "cut", "reaction": "visual-hit"}


def from_plan(plan, source="plan"):
    """sound_plan plan -> its typed events plus one event per placed cue (sfx / silence / music-cue)."""
    import sound_plan
    res = sound_plan.check(plan)
    out = []
    for e in res["events"].values():
        k = PLAN_EVENT_KINDS.get(e.get("type"))
        if k and e.get("t") is not None:
            out.append(_ev(e["t"], k, f"ev:{e['id']}", source, label=e.get("label"), transition=e.get("transition")))
    for c in res["placed"]:
        purpose = c.get("purpose")
        kind = "silence" if purpose == "silence" else "music-cue" if purpose == "music-sync" and not sound_plan.designed(c) else "sfx"
        out.append(_ev(c["_onset"], kind, f"cue:{c['id']}", source, t1=c["_end"], label=f"{purpose}: {c.get('why', '')}"[:80],
                       cue=(c.get("source") or {}).get("category"), data={"purpose": purpose, "anchor_t": c["_anchor_t"],
                                                                           "kind": (c.get("source") or {}).get("kind")}))
    return timeline(out, fps=res["fps"], duration=plan.get("duration") if isinstance(plan, dict) else None)


def from_dialogue(d, source="dialogue"):
    import sound_plan
    return timeline([_ev(a, "dialogue", f"d{i + 1}", source, t1=b) for i, (a, b) in enumerate(sound_plan.load_dialogue(d))])


def detect(data):
    if isinstance(data, dict):
        if data.get("version") == 1 and isinstance(data.get("events"), list) and all(
                isinstance(e, dict) and "kind" in e for e in data["events"]):
            return "timeline"
        if "ev" in data:
            return "web"
        if "beats" in data and ("bpm" in data or "beat_period_s" in data):
            return "music"
        if "joins" in data:
            return "joins"
        if "cues" in data:
            return "plan"
        if "regions" in data or "dialogue" in data:
            return "dialogue"
        if isinstance(data.get("events"), list) and data["events"] and "event" in data["events"][0]:
            return "kit"
    if isinstance(data, list) and data:
        x = data[0]
        if isinstance(x, (list, tuple)) or isinstance(x, dict) and ("t0" in x or "start" in x):
            return "dialogue"
        if isinstance(x, dict) and "event" in x and "frame" in x:
            return "kit"
        if isinstance(x, dict) and ("choice" in x or "intent" in x):
            return "joins"
        if isinstance(x, dict) and "cue" not in x and ("type" in x or "kind" in x):
            return "web"
    raise TimelineError("cannot tell what this file is; prefix it with a type (web:, kit:, joins:, music:, plan:, "
                        "dialogue:, timeline:)")


CONVERT = {"web": from_web, "kit": from_kit_cues, "joins": from_joins, "music": from_music, "plan": from_plan,
           "dialogue": from_dialogue}


def load_source(spec):
    typ, _, path = spec.partition(":") if spec.split(":", 1)[0] in SOURCE_TYPES else ("", "", spec)
    data = read_json(path)
    typ = typ or detect(data)
    src = f"{typ}:{Path(path).name}"
    if typ == "timeline":
        return require_valid(data)
    return CONVERT[typ](data, source=src)


def _same_identity(a, b):
    """sfx are the same only with the same cue, transitions only with the same transition name."""
    if a["kind"] == "sfx":
        return (a.get("cue") or None) == (b.get("cue") or None)
    if a["kind"] == "transition":
        return (a.get("transition") or None) == (b.get("transition") or None)
    return True


def merge(timelines, fps=30.0, dedupe_ms=10.0):
    """Combine timelines: sorted; a point event of the same kind (and, for sfx and transitions, the same cue or
    transition) from another source within dedupe_ms is folded into the first (its 'from' lists the others);
    overlapping regions (dialogue, silence, music-cue) become their union; ids made unique per source."""
    allev, durs = [], []
    for tl in timelines:
        durs.append(tl.get("duration"))
        for e in tl["events"]:
            allev.append(dict(e))
    allev.sort(key=lambda e: (e["t"], KIND_ORDER.get(e["kind"], 99)))
    out, ids = [], set()
    tol = dedupe_ms / 1000.0
    for e in allev:
        if e["kind"] in REGION_KINDS:              # regions: overlapping or touching ones become their union
            twin = next((o for o in reversed(out) if o["kind"] == e["kind"]
                         and e["t"] <= (o["t1"] if o.get("t1") is not None else o["t"]) + tol + 1e-9), None)
        else:                                      # point events: same identity from another source within tol
            twin = next((o for o in reversed(out[-16:]) if o["kind"] == e["kind"] and abs(o["t"] - e["t"]) <= tol + 1e-9
                         and o["source"] != e["source"] and _same_identity(o, e)), None)
        if twin is not None:
            if e["source"] not in twin.get("from", [twin["source"]]):
                twin.setdefault("from", [twin["source"]])
                twin["from"].append(e["source"])
            ends = [x for x in (twin.get("t1"), e.get("t1")) if x is not None]
            if ends:
                twin["t1"] = max(ends)
            continue
        eid = e["id"]
        if eid in ids:
            eid = f"{e['source'].split(':')[0]}:{eid}"
            n = 2
            while eid in ids:
                eid, n = f"{e['source'].split(':')[0]}:{e['id']}#{n}", n + 1
        e["id"] = eid
        ids.add(eid)
        out.append(e)
    dur = max([d for d in durs if isinstance(d, (int, float))], default=None)
    return require_valid(timeline(out, fps=fps, duration=dur))


# ---------------------------------------------------------------- out of the timeline
def _palette(spec):
    import sfx_cues
    return sfx_cues.load_palette(spec or "paper")


def to_cues(tl, palette="paper", dialogue=None, fps=None):
    """Timeline -> {plan (a sound_plan plan), left_out: [{id, reason}], blocked: [{id, reason}], check: summary}."""
    import sound_plan
    import sfx_synth
    require_valid(tl)
    fps = float(fps or tl.get("fps") or 30.0)
    pal = _palette(palette)
    pev = pal.get("events") or {}
    silent = not pev
    land = pev.get("land") or {}
    in_cat = (land.get("by_type") or {}).get("title") or land.get("cue") or (pev.get("reveal-start") or {}).get("cue")
    beat_cat = (pev.get("marker") or {}).get("cue") or "tick"
    lead6 = round(6 / fps * 1000)
    evs = [e for e in tl["events"]]
    dia = [(e["t"], e.get("t1") if e.get("t1") is not None else e["t"]) for e in evs if e["kind"] == "dialogue"]
    dia += sound_plan.load_dialogue(dialogue) if dialogue else []
    beats = [e["t"] for e in evs if e["kind"] == "beat"]
    plan_events, cues, left_out = [], [], []

    def anchor(e):
        plan_events.append({"id": e["id"], "type": e["kind"], "t": e["t"], "label": e.get("label") or e["source"]})
        return {"event": f"{e['kind']}: {e.get('label') or e['id']}", "ref": e["id"]}

    def add(e, purpose, why, source, relation="sync", offset_ms=0, **kw):
        c = {"id": f"c{len(cues) + 1:02d}", "anchor": anchor(e), "purpose": purpose, "why": why, "relation": relation,
             "offset_ms": offset_ms, "source": source, "gain_db": kw.pop("gain_db", -8.0),
             "fades": {"in_ms": 0, "out_ms": 20, "shape": "linear"}, "spatial": {"pan": 0.0, "width": 1.0},
             "_from": e["id"], "_protect": bool(e.get("protect"))}
        c.update(kw)
        cues.append(c)

    for e in evs:
        k = e["kind"]
        if k == "graphic-in":
            if silent or not in_cat:
                left_out.append({"id": e["id"], "reason": f"palette {pal['name']} maps no in-sound for graphics"})
            else:
                add(e, "reveal", f"a {in_cat} as the graphic lands (palette {pal['name']})",
                    {"kind": "synth", "category": in_cat}, gain_db=-10.0)
        elif k == "visual-hit":
            if e.get("strength") == "weak":
                left_out.append({"id": e["id"], "reason": "weak hit: felt, not heard"})
            elif silent:
                left_out.append({"id": e["id"], "reason": f"palette {pal['name']} is silent"})
            else:
                kw = {}
                near = min(beats, key=lambda b: abs(b - e["t"]), default=None)
                if near is not None and abs(near - e["t"]) <= 1.0 / fps + 1e-9:
                    kw["music"] = {"relation": "hits-beat", "beat_t": near}
                add(e, "impact", "weight on the frame where the action lands", {"kind": "synth", "category": "soft-impact"},
                    gain_db=-6.0, **kw)
        elif k == "beat":
            if not e.get("accent"):
                continue                                   # plain beats inform, they are not cues
            if silent:
                left_out.append({"id": e["id"], "reason": f"palette {pal['name']} is silent"})
                continue
            add(e, "music-sync", "a dry tick that locks the graphic rhythm to the accented beat",
                {"kind": "synth", "category": beat_cat}, gain_db=-14.0, music={"relation": "hits-beat", "beat_t": e["t"]})
        elif k == "transition":
            name = str(e.get("transition") or e.get("label") or "").lower()
            if name in sound_plan.WHOOSH and not silent:
                add(e, "transition", f"air that rides the {name} into the cut (leads 6 frames)",
                    {"kind": "synth", "category": "air-soft"}, "lead", lead6, gain_db=-10.0)
            else:
                left_out.append({"id": e["id"], "reason": f"transition {name or '?'}: the cut carries it; no designed air"})
        elif k == "silence":
            span = (e.get("t1") or e["t"]) - e["t"]
            add(e, "silence", "a deliberate absence before what follows", {"kind": "silence"},
                duration=round(max(span, 0.25), 3), gain_db=0.0)
        elif k == "sfx":
            cat = e.get("cue")
            if cat in sfx_synth.CATEGORIES and not silent:
                add(e, str(e.get("purpose") or "foley") if e.get("purpose") in sound_plan.PURPOSES else "foley",
                    f"the page asked for {cat} here", {"kind": "synth", "category": cat}, gain_db=-10.0)
            else:
                left_out.append({"id": e["id"], "reason": f"sfx {cat!r} is not a synth category here; place a library "
                                                          "or location sound by hand"})
    # same-purpose spacing (sound_plan's rule), earlier cue wins
    kept = []
    for c in sorted(cues, key=lambda c: next(p["t"] for p in plan_events if p["id"] == c["_from"])):
        t = next(p["t"] for p in plan_events if p["id"] == c["_from"])
        gap = sound_plan.SPACING_S.get(c["purpose"], 0.0)
        prev = next((k for k in reversed(kept) if k[0]["purpose"] == c["purpose"]), None)
        if c["source"]["kind"] != "silence" and prev is not None and t - prev[1] < gap - 1e-9:
            left_out.append({"id": c["_from"], "reason": f"{c['purpose']} {t - prev[1]:.2f} s after {prev[0]['_from']}; "
                                                         f"needs {gap:g} s"})
            continue
        kept.append((c, t))
    cues = [c for c, _ in kept]
    for c in cues:
        if c.pop("_protect"):
            c["dialogue"] = {"protect": True, "duck_db": 6.0}
    plan = {"version": 1, "fps": fps, "duration": tl.get("duration"), "palette": pal["name"],
            "note": "from av_timeline to-cues: edit it, then sound_plan.py check / render",
            "events": plan_events, "cues": cues}
    res = sound_plan.check(plan, dialogue=dia, duration=tl.get("duration"))
    blocked_ids = {p["id"] for p in res["problems"] if p.get("rule") == "dialogue"}
    blocked = [{"id": c["_from"], "cue": c["id"], "reason": "over dialogue without protect: designed sound never covers a voice"}
               for c in cues if c["id"] in blocked_ids]
    plan["cues"] = [c for c in cues if c["id"] not in blocked_ids]
    for c in plan["cues"]:
        c["anchor"]["timeline_event"] = c.pop("_from")
    for c in cues:
        c.pop("_from", None)
    plan["dialogue"] = [{"t0": a, "t1": b} for a, b in dia]
    res = sound_plan.check(plan, dialogue=dia, duration=tl.get("duration"))
    return {"plan": plan, "left_out": left_out, "blocked": blocked,
            "check": {"placed": len(res["placed"]), "dropped": res["dropped"], "problems": res["problems"],
                      "warnings": res["warnings"]}}


SOUND_EVENT_TYPES = {"visual-hit": "impact", "graphic-in": "title-in", "graphic-out": "title-out", "cut": "cut",
                     "transition": "transition"}


def export(tl, to):
    require_valid(tl)
    evs = tl["events"]
    if to == "ev":
        return {"dur": tl.get("duration"), "ev": [dict({k: v for k, v in e.items() if k not in ("kind",)}, type=e["kind"])
                                                  for e in evs]}
    if to == "sound-events":
        return [{"id": e["id"], "type": SOUND_EVENT_TYPES[e["kind"]], "t": e["t"], "label": e.get("label") or e["source"],
                 **({"transition": e["transition"]} if e.get("transition") else {})}
                for e in evs if e["kind"] in SOUND_EVENT_TYPES]
    if to == "markers":
        return [{"time": e["t"], "name": f"{e['kind']} {e.get('label') or e['id']}"[:60], "color": "green",
                 "type": "comment", "comment": e["source"]} for e in evs if e["kind"] != "beat" or e.get("accent")]
    if to == "dialogue":
        return {"regions": [{"t0": e["t"], "t1": e.get("t1", e["t"])} for e in evs if e["kind"] == "dialogue"]}
    raise TimelineError(f"--to must be ev, sound-events, markers or dialogue (not {to!r})")


# ---------------------------------------------------------------- verify
VSR, HOP = 16000, 32                                   # 2 ms hops


def decode(path):
    p = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(VSR),
                        "-f", "s16le", "-"], capture_output=True)
    if p.returncode:
        raise TimelineError(f"ffmpeg could not decode {path}: {p.stderr.decode(errors='replace')[-300:]}")
    a = array.array("h")
    a.frombytes(p.stdout[: len(p.stdout) // 2 * 2])
    return a


def onsets(samples, rise_db=12.0, floor_db=-55.0, min_gap_s=0.08):
    """Onset times (s): a 2 ms energy envelope rising rise_db above the previous 20 ms, above floor_db, refined to the
    first sample reaching a quarter of the next 5 ms peak."""
    n = len(samples) // HOP
    L = []
    for i in range(n):
        blk = samples[i * HOP:(i + 1) * HOP]
        e = sum(x * x for x in blk) / HOP / (32768.0 ** 2)
        L.append(10 * math.log10(e + 1e-12))
    out, last = [], -1e9
    k = 10
    for i in range(n):
        if L[i] < floor_db:
            continue
        prev = [-120.0] * max(0, k - i) + L[max(0, i - k):i]       # before the file starts is silence
        base = sum(prev) / len(prev)
        if L[i] - base >= rise_db and (i * HOP) / VSR - last >= min_gap_s:
            s0, s1 = max(0, (i - 1) * HOP), min(len(samples), (i + 1) * HOP + int(0.005 * VSR))
            seg = samples[s0:s1]
            peak = max((abs(x) for x in seg), default=0)
            j = next((q for q, x in enumerate(seg) if abs(x) >= 0.25 * peak), 0) if peak else 0
            t = (s0 + j) / VSR
            out.append(round(t, 5))
            last = t
    return out


def planned_times(planned, kinds=("sfx",)):
    """[(id, t)] from a sound_plan plan (placed designed cues' onsets) or a timeline (events of kinds)."""
    if isinstance(planned, dict) and "cues" in planned:
        import sound_plan
        res = sound_plan.check(planned, dialogue=planned.get("dialogue"))
        return [(c["id"], c["_onset"]) for c in res["placed"] if sound_plan.designed(c)]
    require_valid(planned)
    return [(e["id"], e["t"]) for e in planned["events"] if e["kind"] in kinds]


def verify(planned, audio, tolerance_ms=20.0, window_ms=150.0, kinds=("sfx",), detected=None):
    plan = planned_times(planned, kinds)
    found = detected if detected is not None else onsets(decode(audio))
    used, rows = set(), []
    win = max(window_ms, tolerance_ms) / 1000.0
    for pid, t in sorted(plan, key=lambda x: x[1]):
        cands = sorted((abs(o - t), j, o) for j, o in enumerate(found) if abs(o - t) <= win)
        free = [c for c in cands if c[1] not in used]
        if not free:
            rows.append({"id": pid, "planned": round(t, 4), "actual": None, "error_ms": None, "ok": False,
                         "note": f"no onset within {win * 1000:.0f} ms"})
            continue
        _, j, o = free[0]
        used.add(j)
        err = (o - t) * 1000.0
        row = {"id": pid, "planned": round(t, 4), "actual": round(o, 4), "error_ms": round(err, 1),
               "ok": abs(err) <= tolerance_ms + 1e-9, "candidates": len(cands)}
        if len(cands) > 1:                         # another transient could be the cue: not evidence of placement
            row.update(ok=False, ambiguous=True, note=f"{len(cands)} onsets within {win * 1000:.0f} ms "
                       f"({', '.join(f'{c[2]:.3f}' for c in cands[:4])} s): ambiguous; verify a stem, not a mix")
        rows.append(row)
    errs = [abs(r["error_ms"]) for r in rows if r["error_ms"] is not None]
    return {"tolerance_ms": tolerance_ms, "planned": len(plan), "detected": len(found),
            "within": sum(1 for r in rows if r["ok"]), "missing": sum(1 for r in rows if r["actual"] is None),
            "mean_abs_error_ms": round(sum(errs) / len(errs), 2) if errs else None,
            "max_abs_error_ms": round(max(errs), 2) if errs else None, "rows": rows,
            "ambiguous": sum(1 for r in rows if r.get("ambiguous")),
            "extra_onsets": [o for j, o in enumerate(found) if j not in used],
            "ok": bool(rows) and all(r["ok"] for r in rows)}


# ---------------------------------------------------------------- visual lead (Creative Lab wave 2b)
LEAD_FRAMES = (2.0, 3.0)        # picture keyed 2-3 frames before its sound reads as in sync at full speed
SOUND_ANCHORS = ("sfx", "beat", "music-cue")


def _anchors(tl, kinds=SOUND_ANCHORS):
    """Sound events a picture should hit: every sfx, accented or strong beats, the start of each music cue."""
    out = []
    for e in tl["events"]:
        if e["kind"] not in kinds:
            continue
        if e["kind"] == "beat" and not (e.get("accent") or e.get("strength") == "strong"):
            continue
        out.append(e)
    return out


def visual_lead(tl, frames=2.0, fps=None, kinds=SOUND_ANCHORS):
    """Picture keys for a sound-first timeline: for each sound anchor, the frame the visual hit should land on so it
    leads its sound by `frames` (2 to 3) frames. The frame is rounded down, so the lead is never less than asked."""
    frames = float(frames)
    if not LEAD_FRAMES[0] <= frames <= LEAD_FRAMES[1]:
        raise TimelineError(f"the visual lead is {LEAD_FRAMES[0]:g} to {LEAD_FRAMES[1]:g} frames, not {frames:g}")
    fps = float(fps or tl.get("fps") or 30.0)
    keys = []
    for e in _anchors(tl, kinds):
        f_sound = float(e["t"]) * fps
        f_vis = math.floor(f_sound - frames + 1e-6)
        if f_vis < 0:
            keys.append({"sound": e["id"], "kind": e["kind"], "t_sound": e["t"], "frame": None,
                         "note": "too close to the start for a visual lead"})
            continue
        keys.append({"sound": e["id"], "kind": e["kind"], "t_sound": e["t"], "frame": f_vis, "t_visual": round(f_vis / fps, 6),
                     "lead_frames": round(f_sound - f_vis, 3), **({"label": e["label"]} if e.get("label") else {})})
    return {"fps": fps, "lead_frames": frames, "keys": keys}


def lead_check(tl, fps=None, window_ms=150.0, lead=LEAD_FRAMES):
    """Each visual-hit paired with the nearest sound anchor within window_ms: in sync when the picture leads by 2-3
    frames; `late` when it leads by less (or lands after the sound), `early` when by more. Visual hits with no sound
    nearby are reported unpaired, not failed."""
    fps = float(fps or tl.get("fps") or 30.0)
    sounds = _anchors(tl)
    rows = []
    for v in (e for e in tl["events"] if e["kind"] == "visual-hit"):
        near = [s for s in sounds if abs(float(s["t"]) - float(v["t"])) * 1000 <= window_ms]
        if not near:
            rows.append({"visual": v["id"], "t": v["t"], "sound": None, "verdict": "unpaired"})
            continue
        s = min(near, key=lambda s: abs(float(s["t"]) - float(v["t"])))
        lf = round((float(s["t"]) - float(v["t"])) * fps, 3)
        verdict = "in-sync" if lead[0] - 1e-6 <= lf <= lead[1] + 1e-6 else ("late" if lf < lead[0] else "early")
        rows.append({"visual": v["id"], "t": v["t"], "sound": s["id"], "t_sound": s["t"], "lead_frames": lf, "verdict": verdict})
    bad = [r for r in rows if r["verdict"] in ("late", "early")]
    return {"fps": fps, "rows": rows, "ok": not bad, "late": sum(r["verdict"] == "late" for r in rows),
            "early": sum(r["verdict"] == "early" for r in rows)}


# ---------------------------------------------------------------- CLI
def _write(obj, out):
    text = json.dumps(obj, indent=1)
    if out:
        Path(out).write_text(text + "\n")
    else:
        print(text)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Shared audiovisual event timeline")
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate")
    v.add_argument("timeline")
    m = sub.add_parser("merge")
    m.add_argument("sources", nargs="+")
    m.add_argument("--out")
    m.add_argument("--fps", type=float, default=30.0)
    m.add_argument("--dedupe-ms", type=float, default=10.0)
    c = sub.add_parser("to-cues")
    c.add_argument("timeline")
    c.add_argument("--palette", default="paper")
    c.add_argument("--dialogue")
    c.add_argument("--fps", type=float)
    c.add_argument("--out")
    c.add_argument("--json", action="store_true")
    e = sub.add_parser("export")
    e.add_argument("timeline")
    e.add_argument("--to", required=True, choices=["ev", "sound-events", "markers", "dialogue"])
    e.add_argument("--out")
    f = sub.add_parser("verify")
    f.add_argument("--planned", required=True)
    f.add_argument("--actual", required=True)
    f.add_argument("--tolerance-ms", type=float, default=20.0)
    f.add_argument("--window-ms", type=float, default=150.0)
    f.add_argument("--kinds", default="sfx")
    f.add_argument("--json", action="store_true")
    ld = sub.add_parser("lead")
    ld.add_argument("timeline")
    ld.add_argument("--frames", type=float, default=2.0)
    ld.add_argument("--fps", type=float)
    ld.add_argument("--out")
    lc = sub.add_parser("lead-check")
    lc.add_argument("timeline")
    lc.add_argument("--fps", type=float)
    lc.add_argument("--window-ms", type=float, default=150.0)
    lc.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "lead":
            _write(visual_lead(require_valid(read_json(a.timeline)), a.frames, a.fps), a.out)
            return 0
        if a.cmd == "lead-check":
            r = lead_check(require_valid(read_json(a.timeline)), a.fps, a.window_ms)
            if a.json:
                print(json.dumps(r, indent=1))
            else:
                for row in r["rows"]:
                    tail = "" if row["sound"] is None else f" -> {row['sound']} leads {row['lead_frames']:+g} frames"
                    print(f"{row['verdict']:9} {row['visual']}{tail}")
                verdict = "OK" if r["ok"] else f"{r['late']} late, {r['early']} early"
                print(f"lead-check: {verdict} (2-3 frames ahead of the sound)")
            return 0 if r["ok"] else 1
        if a.cmd == "validate":
            probs = validate(read_json(a.timeline))
            for p in probs:
                print(f"- {p}")
            print(f"timeline: {'OK' if not probs else f'{len(probs)} problem(s)'}")
            return 2 if probs else 0
        if a.cmd == "merge":
            tl = merge([load_source(s) for s in a.sources], a.fps, a.dedupe_ms)
            _write(tl, a.out)
            if a.out:
                print(f"{len(tl['events'])} events from {len(a.sources)} sources -> {a.out}")
            return 0
        if a.cmd == "to-cues":
            r = to_cues(require_valid(read_json(a.timeline)), a.palette, a.dialogue, a.fps)
            if a.out:
                Path(a.out).write_text(json.dumps(r["plan"], indent=1) + "\n")
            if a.json or not a.out:
                print(json.dumps(r, indent=1))
            else:
                print(f"{len(r['plan']['cues'])} cues -> {a.out}; {len(r['left_out'])} left out, {len(r['blocked'])} "
                      f"blocked by dialogue, {len(r['check']['problems'])} check problem(s)")
                for x in r["left_out"] + r["blocked"]:
                    print(f"  {x['id']}: {x['reason']}")
            return 0
        if a.cmd == "export":
            _write(export(require_valid(read_json(a.timeline)), a.to), a.out)
            return 0
        if a.cmd == "verify":
            r = verify(read_json(a.planned), a.actual, a.tolerance_ms, a.window_ms, tuple(a.kinds.split(",")))
            if a.json:
                print(json.dumps(r, indent=1))
            else:
                for row in r["rows"]:
                    err = "missing" if row["actual"] is None else f"{row['error_ms']:+.1f} ms"
                    print(f"{'OK ' if row['ok'] else 'BAD'} {row['id']:<12} planned {row['planned']:.3f} s  {err}")
                for row in r["rows"]:
                    if row.get("ambiguous"):
                        print(f"    {row['id']}: {row['note']}")
                print(f"verify: {r['within']}/{r['planned']} within {r['tolerance_ms']:g} ms ({r['ambiguous']} ambiguous); mean |error| "
                      f"{r['mean_abs_error_ms']} ms; {len(r['extra_onsets'])} unplanned onset(s)")
            return 0 if r["ok"] else 1
    except TimelineError as e:
        print(f"av_timeline: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
