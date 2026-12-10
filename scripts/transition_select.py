#!/usr/bin/env python3
"""SPLICE87 transition selection: which join serves this cut, and why not something more elaborate.

Standard library (+ ffmpeg for `features`). The vocabulary is references/editorial-vocabulary.md and the ED cards in
references/techniques/editing.md; this script decides between them from evidence about the two shots.

  transition_select.py vocabulary [--json]                         every transition, its job and its conditions
  transition_select.py choose JOIN.json [--json]                   ranked candidates, rejections with the missing condition
  transition_select.py plan JOINS.json [--json] [--cues OUT.json [--fps 30]]   a film's joins in order, with variety
                                                                   limits; --cues writes one sound_plan.py plan with
                                                                   the anchored cues of every rendered transition
                                                                   (transition_render.py), so sound follows picture
  transition_select.py features CLIP --side out|in [--at S] [--window 0.6] [--json]   measured shot evidence at a join

A JOIN describes the cut between an outgoing (out) and an incoming (in) shot:
  {"id": "j07", "intent": "place-change", "tone": "energetic", "pace": "fast", "t": 84.2,
   "out": {"kind": "video", "motion": {"dir": "right", "speed": 9.0, "type": "pan"}, "subject": {"x": 0.7, "y": 0.4},
           "luma": 0.55, "hue": 30, "audio": "ambience", "action": "continues", "gaze": "right", "occluder": false,
           "shape": "circle", "place": "Porto", "date": "2019-06-02"},
   "in":  {... same keys ...},
   "music": {"downbeat_near": true}, "map": {"route_verified": true}}
Unknown keys are ignored and absent evidence counts as absent, never as satisfied: a match cut is not proposed
without a shape or action to match. intent: continuity, place-change, time-jump, contrast, emotion, rhythm, reveal,
comic, memory, introduce. tone: calm, nostalgic, neutral, energetic, comedic, tense. pace: slow, medium, fast.
motion.speed is % of the frame per second (analyze_footage.py's pan_speed); dir is left, right, up, down, in, out,
none. luma 0..1, hue in degrees, subject x/y 0..1. kind: video, photo, graphic, map. audio: dialogue, ambience,
music, silence, effect.
For a map paired with video, set both sides' place to the same verified name and use map.places_verified: true.

THE RULE. A straight cut is always available and is the default. Another transition is chosen only when its
conditions hold AND it scores at least 0.15 above the cut: an elaborate transition that is merely possible loses.
`plan` also limits showy joins (whip, speed ramp, zoom-through, object wipe, split screen, freeze intro, directional
wipe) to 1 in 5 joins and the same showy join to once in 45 s, and penalises repeating the previous join.
"""
import argparse
import json
import math
from pathlib import Path
import subprocess
import sys

INTENTS = ["continuity", "place-change", "time-jump", "contrast", "emotion", "rhythm", "reveal", "comic", "memory",
           "introduce"]
TONES = ["calm", "nostalgic", "neutral", "energetic", "comedic", "tense"]
PACES = ["slow", "medium", "fast"]
OPPOSITE = {"left": "right", "right": "left", "up": "down", "down": "up", "in": "out", "out": "in"}
SHOWY = {"whip", "speed-ramp", "zoom-through", "object-wipe", "split-screen", "freeze-intro", "directional-wipe"}
MARGIN = 0.15


class JoinError(ValueError):
    pass


def _g(d, *path, default=None):
    for p in path:
        if not isinstance(d, dict) or p not in d:
            return default
        d = d[p]
    return d


def _speed(side):
    return float(_g(side, "motion", "speed", default=0) or 0)


def _dir(side):
    return _g(side, "motion", "dir", default="none") or "none"


def _hue_gap(a, b):
    if a is None or b is None:
        return None
    d = abs(float(a) - float(b)) % 360
    return min(d, 360 - d)


def _luma_gap(o, i):
    if o.get("luma") is None or i.get("luma") is None:
        return None
    return abs(float(o["luma"]) - float(i["luma"]))


def _subject_gap(o, i):
    so, si = o.get("subject"), i.get("subject")
    if not so or not si:
        return None
    return math.hypot(float(so.get("x", 0.5)) - float(si.get("x", 0.5)), float(so.get("y", 0.5)) - float(si.get("y", 0.5)))


# ---------------------------------------------------------------- the vocabulary
# Each entry: job, card, native route, independent route, needs(join) -> list of missing conditions, fit(join) -> score
def _needs_none(j):
    return []


def _n_match_action(j):
    o, i = j["out"], j["in"]
    miss = []
    if o.get("action") not in ("continues", "ends") or i.get("action") not in ("continues", "starts"):
        miss.append("an action that carries across the cut (out.action continues|ends, in.action continues|starts)")
    if _dir(o) != "none" and _dir(i) != "none" and _dir(o) != _dir(i):
        miss.append(f"matching direction (out {_dir(o)}, in {_dir(i)})")
    return miss


def _n_match_graphic(j):
    o, i = j["out"], j["in"]
    miss = []
    if not o.get("shape") or o.get("shape") != i.get("shape"):
        miss.append("the same dominant shape in both frames (out.shape == in.shape)")
    g = _subject_gap(o, i)
    if g is None or g > 0.18:
        miss.append("the shape in nearly the same screen position (subject gap <= 0.18 of the frame)")
    return miss


def _n_eyeline(j):
    o, i = j["out"], j["in"]
    if o.get("gaze") not in ("left", "right", "up", "down"):
        return ["the outgoing subject looking off screen (out.gaze)"]
    if i.get("kind") not in ("video", "photo"):
        return ["an incoming picture of what is looked at"]
    return []


SOUNDING = ("dialogue", "ambience", "effect")


def _n_j(j):
    i = j["in"]
    if i.get("kind") != "video" or i.get("audio") not in SOUNDING:
        return ["incoming video with its own sound to lead (in.kind video, in.audio dialogue|ambience|effect)"]
    return []


def _n_l(j):
    o = j["out"]
    if o.get("kind") != "video" or o.get("audio") not in SOUNDING:
        return ["outgoing video with its own sound to trail (out.kind video, out.audio dialogue|ambience|effect)"]
    return []


def _n_dissolve(j):
    if j.get("intent") not in ("time-jump", "memory", "emotion"):
        return ["a motivation: time passing, memory or emotion (intent time-jump|memory|emotion)"]
    return []


def _n_whip(j):
    o, i = j["out"], j["in"]
    miss = []
    if _g(o, "motion", "type") not in ("pan", "tilt") or _g(i, "motion", "type") not in ("pan", "tilt"):
        miss.append("a real camera pan or tilt on both shots (motion.type pan|tilt)")
    if _dir(o) == "none" or _dir(o) != _dir(i):
        miss.append(f"the same direction on both sides (out {_dir(o)}, in {_dir(i)})")
    if min(_speed(o), _speed(i)) < 12:
        miss.append(f"fast movement on both sides (>= 12 % of the frame per second; out {_speed(o):g}, in {_speed(i):g})")
    lg = _luma_gap(o, i)
    if lg is None or lg > 0.25:
        miss.append("similar brightness (luma gap <= 0.25)")
    return miss


def _n_speed_ramp(j):
    o, i = j["out"], j["in"]
    miss = []
    if o.get("kind") != "video" or i.get("kind") != "video":
        miss.append("video on both sides")
    if min(_speed(o), _speed(i)) < 4:
        miss.append("continuous motion through the cut (>= 4 % of the frame per second on both sides)")
    if o.get("audio") == "dialogue" or i.get("audio") == "dialogue":
        miss.append("no speech at the ramp (a ramp destroys dialogue)")
    if not _g(j, "music", "downbeat_near"):
        miss.append("a downbeat to land the ramp on (music.downbeat_near)")
    return miss


def _n_object_wipe(j):
    if not j["out"].get("occluder") and not j["in"].get("occluder"):
        return ["a foreground object crossing the frame (out.occluder or in.occluder)"]
    return []


def _n_zoom_through(j):
    o, i = j["out"], j["in"]
    miss = []
    if _dir(o) != "in":
        miss.append("the outgoing shot already pushing in (out.motion.dir in)")
    lg = _luma_gap(o, i)
    if lg is None or lg > 0.3:
        miss.append("similar brightness (luma gap <= 0.3)")
    return miss


def _n_dip(j):
    if j.get("intent") not in ("time-jump", "emotion", "memory", "introduce"):
        return ["a real break in time or a chapter (intent time-jump|emotion|memory|introduce)"]
    return []


def _n_photo_video(j):
    o, i = j["out"], j["in"]
    kinds = (o.get("kind"), i.get("kind"))
    if set(kinds) != {"photo", "video"}:
        return ["a photograph on one side and video on the other"]
    miss = []
    if not (o.get("place") and o.get("place") == i.get("place")) and not (o.get("subject") and i.get("subject")):
        miss.append("the same place or subject in both (place equal, or subject positions)")
    g = _subject_gap(o, i)
    if g is not None and g > 0.25:
        miss.append("subjects close in frame position (gap <= 0.25) so the match reads")
    return miss


def _n_freeze(j):
    if j["in"].get("kind") != "video":
        return ["incoming video to freeze on"]
    if j.get("intent") != "introduce":
        return ["a person or place being introduced (intent introduce)"]
    if not j["in"].get("subject"):
        return ["a located subject to freeze on (in.subject)"]
    return []


def _n_map(j):
    o, i = j["out"], j["in"]
    a, b = o.get("place"), i.get("place")
    known = all(isinstance(place, str) and place.strip() for place in (a, b))
    places_verified = _g(j, "map", "places_verified") is True
    if "map" in (o.get("kind"), i.get("kind")):
        if "video" not in (o.get("kind"), i.get("kind")) or not known or a != b:
            return ["a map and footage of the same known place (out.place == in.place)"]
        return [] if places_verified else ["the map marker and footage location verified (map.places_verified: true)"]
    miss = []
    if not known or a == b:
        miss.append("two different, known places (out.place, in.place)")
    if not places_verified and _g(j, "map", "route_verified") is not True:
        miss.append("verified places or route (map.route_verified or map.places_verified); routes are never invented")
    return miss


def _n_split(j):
    if j.get("intent") not in ("contrast", "rhythm", "comic") and j.get("intent") != "time-jump":
        return ["a comparison to show side by side (intent contrast|time-jump|rhythm|comic)"]
    if j["out"].get("kind") not in ("video", "photo") or j["in"].get("kind") not in ("video", "photo"):
        return ["pictures on both sides"]
    return []


def _n_smash(j):
    o, i = j["out"], j["in"]
    if j.get("intent") not in ("contrast", "comic"):
        return ["a contrast or a joke to land (intent contrast|comic)"]
    lg = _luma_gap(o, i)
    hg = _hue_gap(o.get("hue"), i.get("hue"))
    loud = (o.get("audio"), i.get("audio")) in (("silence", "music"), ("music", "silence"), ("dialogue", "effect"),
                                                 ("ambience", "effect"), ("silence", "effect"))
    if not ((lg is not None and lg >= 0.3) or (hg is not None and hg >= 90) or loud):
        return ["a strong change of brightness, colour or sound across the cut"]
    return []


def _n_reaction(j):
    if j["in"].get("kind") != "video" or not j["in"].get("subject"):
        return ["an incoming shot of a person reacting (in.kind video with in.subject)"]
    if j.get("intent") not in ("comic", "emotion", "reveal"):
        return ["something to react to (intent comic|emotion|reveal)"]
    return []


def _n_jump(j):
    o, i = j["out"], j["in"]
    if not (o.get("subject") and i.get("subject")) or (o.get("place") and i.get("place") and o["place"] != i["place"]):
        return ["the same subject and place on both sides (a jump cut compresses one continuous situation)"]
    if j.get("intent") not in ("rhythm", "comic", "time-jump"):
        return ["a reason to compress time (intent rhythm|comic|time-jump)"]
    return []


def _n_sound_led(j):
    if j["in"].get("audio") not in ("effect", "music", "dialogue") and j["out"].get("audio") not in ("effect",):
        return ["a decisive sound to cut on (an effect, a music hit or a line)"]
    return []


def _n_directional_wipe(j):
    if j["out"].get("kind") != "graphic" and j["in"].get("kind") != "graphic" and j.get("intent") != "place-change":
        return ["a graphic context or a place change that the wipe's direction can express"]
    return []


T = {
    "cut": dict(job="a straight cut: invisible, honest, always available", card="ED6", needs=_needs_none,
                native="Premiere: plain edit (native_build)", independent="concat / edit_build"),
    "j-cut": dict(job="the next shot's sound arrives first and pulls us forward", card="ED1", needs=_n_j,
                  native="Premiere: split edit, audio in point earlier (native_build audio t0 < video t0)",
                  independent="edit_build audio offset"),
    "l-cut": dict(job="the outgoing sound stays and lets a moment land", card="ED2", needs=_n_l,
                  native="Premiere: split edit, audio out point later", independent="edit_build audio offset"),
    "match-action": dict(job="an action continues across the cut", card="ED4", needs=_n_match_action,
                         native="Premiere: cut on the action frame (frame-addressed edit)", independent="edit_build"),
    "match-graphic": dict(job="a shape rhymes across time or place", card="ED4", needs=_n_match_graphic,
                          native="Premiere: cut, Motion scale/position to register the shapes", independent="edit_build + scale"),
    "eyeline": dict(job="we see what the person sees", card="ED4", needs=_n_eyeline,
                    native="Premiere: cut", independent="edit_build"),
    "dissolve": dict(job="time passes, or memory overlaps the present", card="ED10", needs=_n_dissolve,
                     native="Premiere: Cross Dissolve 12-30 frames", independent="ffmpeg xfade=fade"),
    "dip": dict(job="a chapter break or a pause of real time", card="ED10", needs=_n_dip,
                native="Premiere: Dip to Black / Dip to White 10-20 frames", independent="ffmpeg xfade=fadeblack|fadewhite"),
    "whip": dict(job="momentum: the camera seems to fling us to the next place", card="ED4", needs=_n_whip,
                 native="Premiere/AE: adjustment layer, Transform position + Directional Blur peaking on the cut, 8-14 frames",
                 independent="motion-blur accumulation of shifted frames around the cut"),
    "speed-ramp": dict(job="energy builds and releases on a beat", card="ED6", needs=_n_speed_ramp,
                       native="Premiere: Time Remapping with eased speed handles (manual; constant speed only via connector)",
                       independent="ffmpeg setpts curve (rendered)"),
    "object-wipe": dict(job="a foreground object carries us into the next shot", card="ED4", needs=_n_object_wipe,
                        native="Premiere/AE: tracked mask or track matte on the occluder (manual roto)",
                        independent="study_compose.py: checked foreground alpha over the cut (references/creative-lab/transitions.md)"),
    "zoom-through": dict(job="we push into a detail and arrive somewhere new", card="ED9", needs=_n_zoom_through,
                         native="AE/Premiere: scale 100-300 % ease-in, incoming 150-100 % ease-out, 10-16 frames",
                         independent="ffmpeg zoompan / xfade=zoomin"),
    "photo-video": dict(job="a photograph comes alive, or a moment is kept as a print", card="PH5", needs=_n_photo_video,
                        native="Premiere: frame hold + cross dissolve 6-12 frames registered on the subject",
                        independent="motion_kit photo_card + xfade"),
    "freeze-intro": dict(job="stop on a person or place to introduce them", card="MO3", needs=_n_freeze,
                         native="Premiere: Frame Hold segment + motion_kit lower_third", independent="render frame hold"),
    "map": dict(job="geography links verified places or hands between a map and the footage of its place", card="MP6", needs=_n_map,
                native="motion_kit route_map / map_window between the shots", independent="motion_kit"),
    "split-screen": dict(job="two things side by side: then and now, here and there", card="ED5", needs=_n_split,
                         native="Premiere: Crop + Motion on two tracks", independent="ffmpeg hstack/vstack"),
    "smash": dict(job="a hard contrast lands a joke or a shock", card="ED5", needs=_n_smash,
                  native="Premiere: plain cut on the contrast frame", independent="edit_build"),
    "reaction": dict(job="cut to the face: the reaction tells us how to feel", card="ED5", needs=_n_reaction,
                     native="Premiere: cut", independent="edit_build"),
    "jump": dict(job="compress one continuous situation, deliberately", card="ED8", needs=_n_jump,
                 native="Premiere: remove the middle of a shot", independent="edit_build"),
    "sound-led": dict(job="a sound decides the cut point", card="SD2", needs=_n_sound_led,
                      native="Premiere: cut on the audio transient (audio_qa onsets)", independent="edit_build"),
    "directional-wipe": dict(job="a graphic wipe whose direction means something (forward in time, east)", card="MO6",
                             needs=_n_directional_wipe, native="AE: shape-layer wipe in the style's colours",
                             independent="motion_kit rect revealFrom"),
}

# intent -> transitions that serve it (with weight)
INTENT_FIT = {
    "continuity": {"match-action": 0.9, "eyeline": 0.8, "cut": 0.6, "j-cut": 0.5, "l-cut": 0.5, "sound-led": 0.4},
    "place-change": {"map": 0.85, "j-cut": 0.7, "whip": 0.7, "directional-wipe": 0.5, "match-graphic": 0.6,
                     "object-wipe": 0.55, "zoom-through": 0.5, "speed-ramp": 0.55},
    "time-jump": {"dissolve": 0.7, "dip": 0.6, "match-graphic": 0.85, "split-screen": 0.55, "jump": 0.5, "l-cut": 0.45},
    "contrast": {"smash": 0.85, "split-screen": 0.6, "match-graphic": 0.55, "sound-led": 0.5},
    "emotion": {"l-cut": 0.85, "reaction": 0.7, "dissolve": 0.55, "dip": 0.45},
    "rhythm": {"sound-led": 0.8, "jump": 0.6, "speed-ramp": 0.6, "match-action": 0.6, "split-screen": 0.4},
    "reveal": {"reaction": 0.6, "zoom-through": 0.55, "object-wipe": 0.5, "sound-led": 0.5, "j-cut": 0.5},
    "comic": {"smash": 0.8, "reaction": 0.85, "jump": 0.6, "sound-led": 0.55},
    "memory": {"photo-video": 0.9, "dissolve": 0.75, "l-cut": 0.6, "match-graphic": 0.6},
    "introduce": {"freeze-intro": 0.75, "j-cut": 0.6, "eyeline": 0.5},
}
# tone adjustments: showy joins suit energy; calm and nostalgic tones prefer invisible or soft joins
TONE_ADJ = {
    "calm": {"showy": -0.3, "dissolve": 0.1, "l-cut": 0.1, "smash": -0.3},
    "nostalgic": {"showy": -0.35, "dissolve": 0.15, "photo-video": 0.1, "l-cut": 0.1, "smash": -0.3},
    "neutral": {"showy": -0.1},
    "energetic": {"showy": 0.12, "dissolve": -0.2, "dip": -0.15},
    "comedic": {"smash": 0.12, "reaction": 0.1, "jump": 0.1, "dissolve": -0.25},
    "tense": {"showy": -0.15, "sound-led": 0.1, "smash": 0.1, "dissolve": -0.1},
}
PACE_ADJ = {"slow": {"showy": -0.15, "dissolve": 0.05}, "medium": {}, "fast": {"showy": 0.05, "dissolve": -0.15,
                                                                                "dip": -0.15}}


def _validate(j):
    if not isinstance(j, dict) or not isinstance(j.get("out"), dict) or not isinstance(j.get("in"), dict):
        raise JoinError("a join needs \"out\" and \"in\" objects")
    for key, allowed in (("intent", INTENTS), ("tone", TONES), ("pace", PACES)):
        if j.get(key) is not None and j[key] not in allowed:
            raise JoinError(f"{key} {j[key]!r} is not one of {', '.join(allowed)}")
    num = (int, float)
    if j.get("t") is not None and (not isinstance(j["t"], num) or isinstance(j["t"], bool)):
        raise JoinError("t must be a number of seconds")
    for side in ("out", "in"):
        s = j[side]
        for k in ("luma", "hue"):
            if s.get(k) is not None and not isinstance(s[k], num):
                raise JoinError(f"{side}.{k} must be a number")
        if s.get("subject") is not None:
            sub = s["subject"]
            if not isinstance(sub, dict) or any(not isinstance(sub.get(k, 0.5), num) for k in ("x", "y")):
                raise JoinError(f"{side}.subject must be {{\"x\": 0..1, \"y\": 0..1}}")
        if s.get("motion") is not None:
            m = s["motion"]
            if not isinstance(m, dict) or (m.get("speed") is not None and not isinstance(m["speed"], num)):
                raise JoinError(f"{side}.motion must be an object with a numeric speed (% of the frame per second)")


def _adj(table, name):
    return table.get(name, 0) + (table.get("showy", 0) if name in SHOWY else 0)


def choose(join, history=None):
    """Ranked candidates for one join. history: [{"t", "choice"}] of earlier joins in this film."""
    _validate(join)
    intent, tone, pace = join.get("intent") or "continuity", join.get("tone") or "neutral", join.get("pace") or "medium"
    fit = INTENT_FIT.get(intent, {})
    history = history or []
    cands, rejected = [], []
    for name, spec in T.items():
        miss = spec["needs"](join)
        if miss:
            if name in fit:
                rejected.append({"transition": name, "missing": miss})
            continue
        base = 0.5 if name == "cut" else fit.get(name, 0.2)
        why = ["always available" if name == "cut" else (f"serves {intent}" if name in fit else "possible, not motivated")]
        score = base + _adj(TONE_ADJ.get(tone, {}), name) + _adj(PACE_ADJ.get(pace, {}), name)
        if name != "cut":
            if _adj(TONE_ADJ.get(tone, {}), name) < 0:
                why.append(f"{tone} tone counts against it")
            recent = [h for h in history[-3:] if h.get("choice") == name]
            if recent:
                score -= 0.15 * len(recent)
                why.append(f"used in {len(recent)} of the last 3 joins")
            if history and history[-1].get("choice") == name:
                score -= 0.1
            if name in SHOWY:
                t = join.get("t")
                if t is not None and any(h.get("choice") == name and h.get("t") is not None and abs(t - h["t"]) < 45
                                         for h in history):
                    score -= 0.5
                    why.append("the same showy join within 45 s")
                showy_share = sum(1 for h in history if h.get("choice") in SHOWY) / max(1, len(history))
                if len(history) >= 4 and showy_share >= 0.2:
                    score -= 0.4
                    why.append(f"showy joins already {showy_share:.0%} of the film")
            # evidence bonuses: measured agreement strengthens the case
            lg = _luma_gap(join["out"], join["in"])
            if name in ("match-graphic", "photo-video") and _subject_gap(join["out"], join["in"]) is not None:
                score += 0.1 * (1 - min(1, _subject_gap(join["out"], join["in"]) / 0.25))
            if name == "whip" and lg is not None:
                score += 0.05 * (1 - lg / 0.25)
        cands.append({"transition": name, "score": round(score, 3), "why": why, "card": spec["card"],
                      "native": spec["native"], "independent": spec["independent"]})
    cands.sort(key=lambda c: (-c["score"], c["transition"] != "cut"))
    cut = next(c for c in cands if c["transition"] == "cut")
    best = cands[0]
    if best["transition"] != "cut" and best["score"] < cut["score"] + MARGIN:
        best = cut
        cut["why"].append(f"nothing beats a cut by {MARGIN}: elaborate joins that are merely possible lose")
    audio = _audio_hint(join, best["transition"])
    return {"id": join.get("id"), "t": join.get("t"), "choice": best["transition"], "why": best["why"], "native": best["native"],
            "audio": audio, "candidates": cands[:5], "rejected": rejected}


def _audio_hint(join, choice):
    """How the sound should behave at this join: the picture decision is never made without the sound one."""
    o, i = join["out"].get("audio"), join["in"].get("audio")
    if choice in ("j-cut",):
        return "lead the incoming sound 6-24 frames (dialogue: 6-12; ambience: up to 1 s)"
    if choice in ("l-cut",):
        return "hold the outgoing sound 12-36 frames under the new picture, then fade"
    if choice == "whip":
        return "whoosh starting 4-8 frames before the cut, peaking on it; no hit after"
    if choice == "speed-ramp":
        return "mute source sound through the ramp; land the release on the downbeat"
    if choice in ("smash", "sound-led"):
        return "cut the sound on the same frame as the picture; contrast is the point"
    if choice == "dip":
        return "let the sound breathe out with the picture; a beat of silence before the next chapter"
    if choice == "map":
        return "ambience bridge between places; pen or pin cues only where the map draws"
    if o == "dialogue" or i == "dialogue":
        return "protect the line: no effect over speech; consider a split edit if the line overlaps the cut"
    return "keep the source sound continuous; no effect needed"


def plan(joins):
    """Choose every join of a film in order, carrying history so variety limits apply."""
    history, out = [], []
    for j in joins:
        r = choose(j, history)
        out.append(r)
        history.append({"t": j.get("t"), "choice": r["choice"]})
    counts = {}
    for r in out:
        counts[r["choice"]] = counts.get(r["choice"], 0) + 1
    showy = sum(v for k, v in counts.items() if k in SHOWY)
    return {"joins": out, "summary": {"counts": counts, "showy_share": round(showy / max(1, len(out)), 3)}}


# ---------------------------------------------------------------- measured evidence
def _shift(a, b, maxs):
    best, bs, L = None, 0, len(a)
    for s in range(-maxs, maxs + 1):
        lo, hi = max(0, s), min(L, L + s)
        if hi - lo < L // 2:
            continue
        d = sum(abs(a[k] - b[k - s]) for k in range(lo, hi)) / (hi - lo)
        if best is None or d < best:
            best, bs = d, s
    return bs


def features(clip, side="out", at=None, window=0.6, w=96, h=54):
    """Luma, mean hue, global motion direction and speed in the window that touches the join."""
    if side not in ("out", "in"):
        raise JoinError("side must be out or in")
    dur = None
    if at is None:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(clip)],
                           capture_output=True, text=True)
        if r.returncode:
            raise JoinError(f"cannot read {clip}: {r.stderr.strip()[:200]}")
        dur = float(r.stdout.strip() or 0)
        at = max(0.0, dur - window) if side == "out" else 0.0
    elif side == "out":
        at = max(0.0, at - window)
    fps = 10
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{at:.3f}", "-t", f"{window:.3f}", "-i", str(clip),
                          "-an", "-vf", f"fps={fps},scale={w}:{h}:flags=area,format=rgb24", "-f", "rawvideo", "-"],
                         capture_output=True).stdout
    n = len(raw) // (w * h * 3)
    if n < 1:
        raise JoinError(f"no frames decoded from {clip} at {at:.2f} s")
    frames = [raw[k * w * h * 3:(k + 1) * w * h * 3] for k in range(n)]
    grays, rs, gs, bs = [], 0, 0, 0
    for f in frames:
        g = bytes(int(0.299 * f[p] + 0.587 * f[p + 1] + 0.114 * f[p + 2]) for p in range(0, len(f), 3))
        grays.append(g)
        rs += sum(f[0::3]); gs += sum(f[1::3]); bs += sum(f[2::3])
    npx = n * w * h
    R, G, B = rs / npx / 255, gs / npx / 255, bs / npx / 255
    mx, mn = max(R, G, B), min(R, G, B)
    hue = None
    if mx - mn > 0.04:
        if mx == R:
            hue = (60 * ((G - B) / (mx - mn))) % 360
        elif mx == G:
            hue = 60 * ((B - R) / (mx - mn)) + 120
        else:
            hue = 60 * ((R - G) / (mx - mn)) + 240
    dx, dy = [], []
    for a, b in zip(grays, grays[1:]):
        ca = [sum(a[y * w + x] for y in range(h)) for x in range(w)]
        cb = [sum(b[y * w + x] for y in range(h)) for x in range(w)]
        ra = [sum(a[y * w:(y + 1) * w]) for y in range(h)]
        rb = [sum(b[y * w:(y + 1) * w]) for y in range(h)]
        dx.append(_shift(cb, ca, 8))
        dy.append(_shift(rb, ra, 6))
    mdx = sum(dx) / len(dx) if dx else 0.0
    mdy = sum(dy) / len(dy) if dy else 0.0
    speed = 100 * math.hypot(mdx / w, mdy / h) * fps
    # image content moving left means the camera pans right
    if speed < 1.5:
        d = "none"
    elif abs(mdx / w) >= abs(mdy / h):
        d = "right" if mdx < 0 else "left"
    else:
        d = "down" if mdy < 0 else "up"
    return {"kind": "video", "luma": round(0.299 * R + 0.587 * G + 0.114 * B, 3),
            "hue": None if hue is None else round(hue, 1),
            "motion": {"dir": d, "speed": round(speed, 2), "type": "pan" if d in ("left", "right") else
                       ("tilt" if d in ("up", "down") else "none")},
            "evidence": {"clip": Path(clip).name, "side": side, "from_s": round(at, 3), "window_s": window, "frames": n,
                         "method": "integral projections at 10 fps; camera direction inferred from image shift"}}


# ---------------------------------------------------------------- CLI
def _show(res):
    if "joins" in res:
        for r in res["joins"]:
            print(f"{r['id'] or '?':>6}  {r['choice']:16} {'; '.join(r['why'])}")
        print(f"counts {res['summary']['counts']}  showy {res['summary']['showy_share']:.0%}")
        return
    print(f"choice: {res['choice']}  ({'; '.join(res['why'])})")
    print(f"native: {res['native']}")
    print(f"audio:  {res['audio']}")
    for c in res["candidates"][1:]:
        print(f"  also {c['transition']:16} {c['score']:.2f}  {'; '.join(c['why'])}")
    for r in res["rejected"]:
        print(f"  not  {r['transition']:16} needs {'; '.join(r['missing'])}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("vocabulary")
    v.add_argument("--json", action="store_true")
    for name in ("choose", "plan"):
        p = sub.add_parser(name)
        p.add_argument("file")
        p.add_argument("--json", action="store_true")
    sub.choices["plan"].add_argument("--cues", help="write the film's transition cues as a sound_plan.py plan")
    sub.choices["plan"].add_argument("--fps", type=float, help="timeline fps for the cue plan (default: file or 30)")
    f = sub.add_parser("features")
    f.add_argument("clip")
    f.add_argument("--side", default="out")
    f.add_argument("--at", type=float)
    f.add_argument("--window", type=float, default=0.6)
    f.add_argument("--json", action="store_true")
    ns = ap.parse_args(argv)
    try:
        if ns.cmd == "vocabulary":
            voc = {k: {"job": s["job"], "card": s["card"], "native": s["native"], "independent": s["independent"],
                       "showy": k in SHOWY} for k, s in T.items()}
            if ns.json:
                print(json.dumps(voc, indent=2))
            else:
                for k, s in voc.items():
                    print(f"{k:16} {s['card']:5} {s['job']}")
            return 0
        if ns.cmd == "features":
            r = features(ns.clip, ns.side, ns.at, ns.window)
            print(json.dumps(r, indent=2 if ns.json else None))
            return 0
        data = json.loads(Path(ns.file).read_text(encoding="utf-8"))
        if ns.cmd == "choose":
            res = choose(data, data.get("history") if isinstance(data, dict) else None)
        else:
            joins = data.get("joins", data) if isinstance(data, dict) else data
            res = plan(joins)
            if ns.cues:
                import transition_render as tr   # lazy: transition_render imports this module
                fps = ns.fps or (data.get("fps") if isinstance(data, dict) else None) or 30.0
                cp = tr.film_cues(joins, res["joins"], float(fps))
                Path(ns.cues).write_text(json.dumps(cp, indent=2, ensure_ascii=False) + "\n")
                res["cues"] = {"file": ns.cues, "cues": len(cp["cues"]), "notes": len(cp["notes"])}
                if not ns.json:
                    print(f"cues: {len(cp['cues'])} anchored cues, {len(cp['notes'])} notes -> {ns.cues}",
                          file=sys.stderr)
        print(json.dumps(res, indent=2, ensure_ascii=False)) if ns.json else _show(res)
        return 0
    except (JoinError, OSError, json.JSONDecodeError) as e:
        print(f"transition_select: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
