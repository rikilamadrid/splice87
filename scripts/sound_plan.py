#!/usr/bin/env python3
"""Timeline-aware sound-design cue plans: every cue has an editorial purpose and an explicit anchor. Stdlib (+ ffmpeg-free).

  sound_plan.py check PLAN.json [--events EVENTS.json] [--dialogue DIALOGUE.json] [--duration S] [--fps 30]
                [--density-per 1.5] [--window 10] [--json]
  sound_plan.py render PLAN.json --duration S --out stem.wav [--events ...] [--dialogue ...] [--report r.json]
                [--fragment f.json] [--seq-in S]
  sound_plan.py from-events EVENTS.json --tone calm|neutral|energetic|comedic|tense|nostalgic
                [--film-type documentary|personal|comedy|promo|...] [--duration S] [--out PLAN.json]
  sound_plan.py gesture GESTURES.json [--fps 30] [--out PLAN.json]
                GESTURES is {"fps": 30, "next_sound_t"?: S, "gestures": [{id, t0, t1, peak_t?, travel, stops?, kind?}]}:
                envelope-based whoosh and impact cues (see gesture_cues)

PLAN is {"fps": 30, "rules": {...}, "events": [...], "cues": [...]} (or a bare list of cues). A cue:
  id         unique string
  anchor     {event: what is seen or heard ("door slams"), t: timeline seconds  OR  ref: an event id}
             (events come from the plan's "events" and --events: [{id, type, t | frame, label?, transition?, audio?}])
  purpose    impact | anticipation | transition | texture | comedic | reveal | ambience-bed | foley | silence | music-sync
  why        free text, required: the editorial reason
  relation   sync | lead | lag, with offset_ms (>= 0): lead starts offset_ms BEFORE the anchor, lag after it
             (a whoosh leads a cut by 4-8 frames; an impact lands on the frame)
  duration   seconds (required for location, library, silence and beds; synth one-shots default to their natural length)
  gain_db    clip gain; fades {in_ms, out_ms, shape: linear | equal-power | exp}
  frequency  {highpass_hz, lowpass_hz, notes}; spatial {pan -1..1, width 0..1}
  source     {kind: location, ref, src_in?}  original location audio      -> authentic: true
             {kind: library, file, license}  a library file with its license -> designed
             {kind: synth, category}         an sfx_synth.py category         -> designed
             {kind: silence}                 a deliberate absence (contrast)
  dialogue   {protect: bool, duck_db}: a designed cue over dialogue must protect it and duck >= 6 dB (the cue moves, never the voice)
  music      {relation: under | replaces | hits-beat, beat_t?}: hits-beat must land within 1 frame of beat_t
  markers    {prepare, cross, release} timeline seconds (gesture envelopes): prepare and release are the cue's start and
             end, a whoosh's cross is its loudest point (54 % in); check refuses a tail that runs past the next designed
             onset and a whoosh that peaks on an impact frame (they do separate jobs)
  authentic  set by the tool: true only for location recordings. Synth and library cues are designed and can never claim it.
Voices and reactions are never invented: source kinds voice / reaction / laugh / crowd / applause, and designed sources
whose category or file names a voice, laugh, crowd, cheer or reaction, are refused. Use the location recording.

check: every cue must resolve to a timeline time, or it is reported unplaced and DROPPED with a reason. Rules: a density
cap (default <= 1 designed onset per 1.5 s, measured in any 10 s window), per-purpose minimum spacing between designed
cues, impact and comedic in sync within +-1 frame, anticipation leads, designed cues over dialogue protect and duck, cues
past --duration dropped, library sources carry a license, purpose and why present. With more than 8 cues and no silence
cue a warning suggests a deliberate silence. Exit 0 clean, 2 with problems.

render: placed synth cues become sfx_cues.py hand cues {t, cue, gain, duration, pan} and are rendered by sfx_cues (its
planner, variant picker and stem mixer; this script adds per-cue trims, fades and filters), so lead/lag, gain, pan,
duration and fades apply. The stem is exactly --duration long. Location and library cues are NOT mixed: they go into the
native_build audio[] fragment as their own items (role "location" / "location ambience" or "secondary sfx"), editable in
the timeline, with authentic/designed kept. The report lists placed and dropped cues with reasons. Exit 2 if check failed
(outputs are still written for review).

from-events: a SMALL starter plan from typed events (cut, reveal, title-in, title-out, impact, reaction, transition,
location-change, joke-beat) and a tone. At most about one cue per 4 s (calm and nostalgic: per 8 s; documentary and
personal films stretch it by 1.5). Whooshes only for whip / speed-ramp / camera-motion transitions; reactions and
location beds only from the event's own location audio ("audio": ref), otherwise a suggestion. Each cue carries its why.
"""
import argparse
import json
import math
import random
import re
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sfx_synth as syn  # noqa: E402
import sfx_cues as sc  # noqa: E402

SR = syn.SR
PURPOSES = ("impact", "anticipation", "transition", "texture", "comedic", "reveal", "ambience-bed", "foley", "silence",
            "music-sync")
KINDS = ("location", "library", "synth", "silence")
REFUSED_KINDS = ("voice", "reaction", "laugh", "crowd", "applause", "vocal")
HUMAN = re.compile(r"voice|vocal|laugh|giggl|crowd|cheer|applause|audience|gasp|scream|shout|yell|cry|sob|reaction|speech|"
                   r"talk|chatter|whisper|walla|singing", re.I)   # name-based: a guard, not proof of what a file contains
SHAPES = ("linear", "equal-power", "exp")
SPACING_S = {"impact": 2.0, "comedic": 3.0, "reveal": 3.0, "transition": 1.0, "anticipation": 1.5, "texture": 2.0,
             "foley": 0.25, "music-sync": 0.5, "ambience-bed": 0.0, "silence": 0.0}
RULES = {"fps": 30.0, "density_per_s": 1.5, "window_s": 10.0, "silence_after": 8, "duck_min_db": 6.0,
         "spacing_s": SPACING_S}
PLAN_PALETTE = {"name": "sound-plan", "events": {}, "min_spacing_ms": {"default": 0}, "max_per_second": 1000,
                "gain_jitter_db": 0.0, "pitch_jitter": 0.0, "pan_width": 1.0, "allow_explicit": True, "variants": 4}


# ---------------------------------------------------------------- loading
def read_json(path):
    return json.loads(Path(path).read_text())


def load_plan(path_or_obj):
    p = read_json(path_or_obj) if isinstance(path_or_obj, (str, Path)) else path_or_obj
    return {"cues": p, "events": [], "rules": {}} if isinstance(p, list) else p


def load_events(*sources, fps=30.0):
    """Event lists (plan-embedded first, then --events) -> {id: event with t}. Later sources win."""
    out = {}
    for src in sources:
        if src is None:
            continue
        items = read_json(src) if isinstance(src, (str, Path)) else src
        if isinstance(items, dict):
            items = items.get("events", items.get("markers", []))
        for i, e in enumerate(items):
            e = dict(e)
            e.setdefault("id", f"e{i + 1}")
            if e.get("t") is None and e.get("frame") is not None:
                e["t"] = float(e["frame"]) / fps
            out[str(e["id"])] = e
    return out


def load_dialogue(src):
    """[{t0, t1}] | [{start, end}] | [[t0, t1]] | {"regions": [...]} -> [(t0, t1)]."""
    if src is None:
        return []
    items = read_json(src) if isinstance(src, (str, Path)) else src
    if isinstance(items, dict):
        items = items.get("regions", items.get("dialogue", []))
    out = []
    for r in items:
        a, b = (r[0], r[1]) if isinstance(r, (list, tuple)) else (r.get("t0", r.get("start")), r.get("t1", r.get("end")))
        out.append((float(a), float(b)))
    return out


_NATURAL = {}


def natural_len(cat):
    if cat not in _NATURAL:
        _NATURAL[cat] = len(syn.render(cat, syn.category_seed(cat, 0))) / SR
    return _NATURAL[cat]


# ---------------------------------------------------------------- check
def designed(c):
    return (c.get("source") or {}).get("kind") in ("synth", "library")


def counts_as_onset(c):
    return designed(c) and c.get("purpose") != "ambience-bed"


def anchor_time(c, events):
    a = c.get("anchor") or {}
    if not isinstance(a, dict):
        return None, "anchor must be an object {event, t | ref}"
    if a.get("t") is not None:
        try:
            return float(a["t"]), None
        except (TypeError, ValueError):
            return None, f"anchor.t {a['t']!r} is not a number"
    ref = a.get("ref")
    if ref is None:
        return None, "no anchor time: give anchor.t (timeline seconds) or anchor.ref (an event id)"
    e = events.get(str(ref))
    if e is None:
        return None, f"anchor.ref {ref!r} is not in the events list" + ("" if events else " (no events supplied)")
    if e.get("t") is None:
        return None, f"event {ref!r} has no t or frame"
    return float(e["t"]), None


def check(plan, events=None, dialogue=None, duration=None, rules=None):
    """-> {placed, dropped, problems, warnings, rules}. Placed cues gain _onset, _end, _anchor_t, _authentic."""
    plan = load_plan(plan)
    R = dict(RULES, **(plan.get("rules") or {}), **(rules or {}))
    R["spacing_s"] = dict(SPACING_S, **(R.get("spacing_s") or {}))
    fps = float((rules or {}).get("fps") or plan.get("fps") or R["fps"])   # the command line wins over the plan
    frame = 1.0 / fps
    evs = load_events(plan.get("events"), events, fps=fps)
    dia = load_dialogue(dialogue)
    placed, dropped, problems, warnings = [], [], [], []
    seen = set()

    for i, c in enumerate(plan.get("cues") or []):
        c = json.loads(json.dumps(c))
        cid = str(c.get("id") or f"cue-{i + 1}")
        had_id, c["id"] = bool(c.get("id")), cid
        prob = lambda rule, msg: problems.append({"id": cid, "rule": rule, "message": msg})  # noqa: E731

        def drop(reason, rule="unplaced"):
            dropped.append({"id": cid, "reason": reason})
            prob(rule, f"dropped: {reason}")

        if not had_id or cid in seen:
            prob("id", f"duplicate id {cid!r}" if had_id else f"cue {i + 1} has no id")
        seen.add(cid)
        src = c.get("source") or {}
        kind = str(src.get("kind") or "").lower()
        if kind in REFUSED_KINDS:
            drop(f"source kind {kind!r} refused: never invent voices or reactions; use the location recording "
                 "(source.kind location)", "honesty")
            continue
        if kind not in KINDS:
            drop(f"source.kind {kind or None!r} is not one of {', '.join(KINDS)}", "source")
            continue
        label = f"{src.get('category') or ''} {src.get('file') or ''}"
        if kind in ("synth", "library") and HUMAN.search(label):
            drop(f"designed source {label.strip()!r} names a voice or reaction: never fake one; use location audio", "honesty")
            continue
        if c.get("authentic") and kind != "location":
            prob("honesty", f"authentic: true is only for location recordings, not {kind}; set to false")
        c["_authentic"] = kind == "location"
        purpose = c.get("purpose")
        if purpose not in PURPOSES:
            prob("purpose", f"purpose {purpose!r} must be one of {', '.join(PURPOSES)}")
        if not str(c.get("why") or "").strip():
            prob("why", "why is empty: say the editorial reason for this sound")
        anc = c.get("anchor") if isinstance(c.get("anchor"), dict) else {}
        if not str(anc.get("event") or "").strip():
            ev = evs.get(str(anc.get("ref")))
            if ev:
                anc["event"] = ev.get("label") or ev.get("type") or str(anc["ref"])
            else:
                prob("anchor", "anchor.event is empty: say what is seen or heard at the anchor")
        t_anchor, err = anchor_time(c, evs)
        if err:
            drop(err)
            continue
        rel = c.get("relation") or "sync"
        off = float(c.get("offset_ms") or 0.0) / 1000.0
        if rel not in ("sync", "lead", "lag") or off < 0:
            prob("relation", f"relation {rel!r} / offset_ms must be sync | lead | lag with offset_ms >= 0")
            rel = "sync"
        onset = t_anchor - off if rel == "lead" else t_anchor + off if rel == "lag" else t_anchor
        if purpose in ("impact", "comedic") and abs(onset - t_anchor) > frame + 1e-9:
            prob("sync", f"{purpose} must be sync within 1 frame of its anchor; it is {(onset - t_anchor) * 1000:+.0f} ms off")
        if purpose == "anticipation" and not (rel == "lead" and off > 0):
            prob("lead", "anticipation must lead its anchor (relation lead, offset_ms > 0)")
        dur = c.get("duration")
        if dur is None and kind == "synth" and src.get("category") in syn.CATEGORIES \
                and src["category"] not in syn.ANY_LENGTH | syn.LOOPS:
            dur = natural_len(src["category"])
        if kind == "synth" and src.get("category") not in syn.CATEGORIES:
            drop(f"unknown sfx_synth category {src.get('category')!r}", "source")
            continue
        if dur is None or float(dur) <= 0:
            drop(f"no duration: {kind} cues need duration > 0 to be placed", "duration")
            continue
        dur = float(dur)
        if kind == "library" and not str(src.get("license") or "").strip():
            prob("license", f"library file {src.get('file')!r} has no license string")
        if kind == "library" and not src.get("file"):
            prob("source", "library cue needs source.file")
        if kind == "location" and not src.get("ref"):
            prob("source", "location cue needs source.ref (the original recording)")
        if onset < -1e-9:
            drop(f"starts at {onset:.3f} s, before the timeline", "range")
            continue
        if duration is not None and onset >= float(duration) - 1e-9:
            drop(f"starts at {onset:.3f} s, past --duration {float(duration):.3f} s", "range")
            continue
        if duration is not None and onset + dur > float(duration) + 1e-9:
            warnings.append({"id": cid, "message": f"ends past --duration; trimmed to {float(duration) - onset:.3f} s"})
        fades = c.get("fades") or {}
        if fades.get("shape", "linear") not in SHAPES:
            prob("fades", f"fades.shape must be one of {', '.join(SHAPES)}")
        sp = c.get("spatial") or {}
        if not -1.0 <= float(sp.get("pan", 0.0)) <= 1.0 or not 0.0 <= float(sp.get("width", 1.0)) <= 1.0:
            prob("spatial", "spatial.pan must be -1..1 and width 0..1")
        fq = c.get("frequency") or {}
        if fq.get("highpass_hz") and fq.get("lowpass_hz") and float(fq["highpass_hz"]) >= float(fq["lowpass_hz"]):
            prob("frequency", "highpass_hz must be below lowpass_hz")
        mus = c.get("music") or {}
        if mus.get("relation") not in (None, "under", "replaces", "hits-beat"):
            prob("music", "music.relation must be under | replaces | hits-beat")
        if mus.get("relation") == "hits-beat" and (mus.get("beat_t") is None or abs(onset - float(mus["beat_t"])) > frame + 1e-9):
            prob("music", "hits-beat needs music.beat_t within 1 frame of the cue's onset")
        c["_dialogue_overlap"] = False
        if designed(c) and any(onset < b and a < onset + dur for a, b in dia):
            c["_dialogue_overlap"] = True
            d = c.get("dialogue") or {}
            if not (d.get("protect") and abs(float(d.get("duck_db") or 0.0)) >= R["duck_min_db"]):
                prob("dialogue", f"designed cue over dialogue at {onset:.2f} s needs dialogue.protect and "
                                 f"duck_db >= {R['duck_min_db']:g}")
        c.update(_onset=round(onset, 6), _end=round(onset + dur, 6), _anchor_t=t_anchor, _duration=dur)
        placed.append(c)

    placed.sort(key=lambda c: c["_onset"])
    ons = [c for c in placed if counts_as_onset(c)]
    for j, c in enumerate(ons):                                     # per-purpose spacing, same purpose only
        gap = float(R["spacing_s"].get(c.get("purpose"), 0.0))
        prev = next((p for p in reversed(ons[:j]) if p.get("purpose") == c.get("purpose")), None)
        if prev is not None and c["_onset"] - prev["_onset"] < gap - 1e-9:
            problems.append({"id": c["id"], "rule": "spacing", "message": f"{c['_onset'] - prev['_onset']:.2f} s after "
                             f"{prev['id']}; {c.get('purpose')} cues need {gap:g} s"})
    win, cap = float(R["window_s"]), float(R["window_s"]) / float(R["density_per_s"])
    flagged_until = -1.0
    for c in ons:                                                   # density: designed onsets in any window
        s = c["_onset"]
        inside = [d for d in ons if s <= d["_onset"] < s + win - 1e-9]
        if len(inside) > cap + 1e-9 and s >= flagged_until:
            problems.append({"id": c["id"], "rule": "density", "message": f"{len(inside)} designed onsets in "
                             f"{s:.1f}-{s + win:.1f} s; cap is {cap:.1f} (1 per {R['density_per_s']:g} s)"})
            flagged_until = s + win
    designed_onsets = sorted(c["_onset"] for c in ons)
    for c in placed:                                                # envelope cues: markers, tail clearance, separate jobs
        mk = c.get("markers")
        if not isinstance(mk, dict):
            continue
        pre, cross, rel_ = (mk.get(k) for k in ("prepare", "cross", "release"))
        if None in (pre, cross, rel_) or not float(pre) <= float(cross) <= float(rel_):
            problems.append({"id": c["id"], "rule": "markers", "message": "markers need prepare <= cross <= release"})
            continue
        if abs(float(pre) - c["_onset"]) > frame + 1e-9 or abs(float(rel_) - c["_end"]) > frame + 1e-9:
            problems.append({"id": c["id"], "rule": "markers", "message": "prepare and release must be the cue's start "
                             f"and end ({c['_onset']:.3f}, {c['_end']:.3f} s)"})
        if (c.get("source") or {}).get("category") == "whoosh":
            want = c["_onset"] + syn.WHOOSH_CROSS * c["_duration"]
            if abs(want - float(cross)) > frame + 1e-9:
                problems.append({"id": c["id"], "rule": "markers", "message": f"the whoosh peaks at {want:.3f} s, not on "
                                 f"its cross marker {float(cross):.3f} s"})
        nxt = next((t for t in designed_onsets if t > c["_onset"] + 1e-9), None)
        if nxt is not None and c["_end"] > nxt + 1e-9:
            problems.append({"id": c["id"], "rule": "tail", "message": f"tail runs to {c['_end']:.3f} s, past the next "
                             f"sound at {nxt:.3f} s: shorten it so it clears"})
        for o in placed:
            if o is not c and o.get("purpose") == "impact" and abs(o["_onset"] - float(cross)) <= frame + 1e-9:
                problems.append({"id": c["id"], "rule": "separate-jobs", "message": f"the whoosh peaks on impact {o['id']}: "
                                 "a whoosh peaks where the motion is fastest, an impact lands where it stops"})
    if sum(1 for c in placed if c.get("purpose") != "silence") > int(R["silence_after"]) and \
            not any(c.get("purpose") == "silence" for c in placed):
        warnings.append({"id": None, "message": f"more than {R['silence_after']} cues and no silence: consider one "
                         "deliberate silence or contrast moment (a held quiet bed before an entrance)"})
    return {"placed": placed, "dropped": dropped, "problems": problems, "warnings": warnings, "fps": fps,
            "rules": {k: v for k, v in R.items()}, "events": evs}


def summary(res):
    out = [f"{len(res['placed'])} placed, {len(res['dropped'])} dropped, {len(res['problems'])} problems, "
           f"{len(res['warnings'])} warnings"]
    out += [f"  DROPPED {d['id']}: {d['reason']}" for d in res["dropped"]]
    out += [f"  PROBLEM {p['id']} [{p['rule']}]: {p['message']}" for p in res["problems"] if not p["message"].startswith("dropped")]
    out += [f"  warning {w['id'] or '-'}: {w['message']}" for w in res["warnings"]]
    return "\n".join(out)


def public(c):
    keep = {k: v for k, v in c.items() if not k.startswith("_")}
    keep.update(onset=c["_onset"], end=c["_end"], anchor_t=c["_anchor_t"], authentic=c["_authentic"])
    return keep


# ---------------------------------------------------------------- render
def duck(c):
    d = c.get("dialogue") or {}
    return -abs(float(d.get("duck_db") or 0.0)) if c.get("_dialogue_overlap") and d.get("protect") else 0.0


def fade_curve(x, shape):
    return math.sin(x * math.pi / 2) if shape == "equal-power" else x * x if shape == "exp" else x


def shape_samples(xs, sh):
    xs = list(xs)
    fq = sh.get("frequency") or {}
    if fq.get("highpass_hz"):
        xs = syn.filt(xs, ("hp", float(fq["highpass_hz"]), 0.707))
    if fq.get("lowpass_hz"):
        xs = syn.filt(xs, ("lp", float(fq["lowpass_hz"]), 0.707))
    n = int(round(sh["duration"] * SR))
    if n < len(xs):
        xs = xs[:n]
        sh.setdefault("fades", {}).setdefault("out_ms", 6)        # a trim never ends on a click
    f = sh.get("fades") or {}
    shape = f.get("shape", "linear")
    fi, fo = int(float(f.get("in_ms") or 0) * SR / 1000), int(float(f.get("out_ms") or 0) * SR / 1000)
    for i in range(min(fi, len(xs))):
        xs[i] *= fade_curve(i / fi, shape)
    for i in range(min(fo, len(xs))):
        xs[-1 - i] *= fade_curve(i / fo, shape)
    return xs


class ShapedLibrary(sc.Library):
    """sfx_cues' Library, plus each plan cue's trim, fades and filters (keyed like sfx_cues.render_stem's uid)."""

    def __init__(self, shapes, **kw):
        super().__init__(**kw)
        self.shapes = shapes

    def get(self, cat, variant, duration=None, uid=0):
        if cat in syn.LOOPS and uid in self.shapes:
            xs = syn.render(cat, syn.category_seed(cat, variant, self.base_seed), self.shapes[uid]["duration"])
        else:
            xs = super().get(cat, variant, duration, uid)
        return shape_samples(xs, self.shapes[uid]) if uid in self.shapes else xs


def render(plan, duration, out, events=None, dialogue=None, report=None, fragment=None, seq_in=None, rules=None, seed=0):
    res = check(plan, events, dialogue, duration, rules)
    fps = res["fps"]
    unsafe = {p["id"] for p in res["problems"] if p.get("rule") == "dialogue"}
    if unsafe:                      # never write a designed cue over unprotected dialogue into an importable output
        res["dropped"] = res["dropped"] + [{"id": c["id"], "reason": "over dialogue without protect and duck; not rendered"}
                                           for c in res["placed"] if c["id"] in unsafe]
        res["placed"] = [c for c in res["placed"] if c["id"] not in unsafe]
    n = int(round(float(duration) * SR))
    synth = [c for c in res["placed"] if c["source"]["kind"] == "synth"]
    hand, shapes = [], {}
    for c in synth:
        sp = c.get("spatial") or {}
        hand.append({"t": c["_onset"], "cue": c["source"]["category"], "gain": float(c.get("gain_db") or 0.0) + duck(c),
                     "duration": c["_duration"], "pan": float(sp.get("pan", 0.0)), "id": c["id"]})
        uid = zlib.crc32(f"{c['id']}|{c['_onset']:.4f}".encode())
        shapes[uid] = {"duration": c["_duration"], "fades": dict(c.get("fades") or {}), "frequency": c.get("frequency")}
    rng = random.Random(seed * 7919 + 17)
    ev, sdrop = sc.plan_events(sc.norm_cues(hand, fps, "plan"), PLAN_PALETTE, rng)
    lib = ShapedLibrary(shapes, base_seed=seed, variants=PLAN_PALETTE["variants"])
    sc.pick_variants(ev, lib, rng)
    L, R = sc.render_stem(ev, n, PLAN_PALETTE, lib, rng)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    sc.write_stereo(out, L, R)
    dropped = res["dropped"] + [{"id": d["id"], "reason": f"sfx_cues: {d['reason']}"} for d in sdrop]

    seq = float(seq_in or 0.0)
    snap = lambda t: round(round(t * fps) / fps, 4)  # noqa: E731
    items = []
    if ev:
        frames = int(n / SR * fps + 1e-9)
        items.append({"src": str(out.resolve()), "t0": snap(seq), "t1": round(snap(seq) + frames / fps, 4), "sourceIn": 0,
                      "sourceOut": round(frames / fps, 4), "gain": 0, "fin": 0, "fout": 0, "role": "secondary sfx",
                      "id": "sound-plan-stem", "authentic": False, "designed": True,
                      "cues": [c["id"] for c in synth], "licence": syn.LICENCE})
    for c in res["placed"]:
        s = c["source"]
        if s["kind"] not in ("location", "library"):
            continue
        dur = min(c["_duration"], float(duration) - c["_onset"])
        t0 = snap(seq + c["_onset"])
        f = c.get("fades") or {}
        loc = s["kind"] == "location"
        it = {"src": s.get("ref") if loc else s.get("file"), "t0": t0, "t1": round(t0 + max(round(dur * fps), 1) / fps, 4),
              "sourceIn": float(s.get("src_in") or 0.0), "gain": round(float(c.get("gain_db") or 0.0) + duck(c), 2),
              "fin": float(f.get("in_ms") or 0) / 1000, "fout": float(f.get("out_ms") or 0) / 1000,
              "role": ("location ambience" if c.get("purpose") == "ambience-bed" else "location") if loc else "secondary sfx",
              "id": c["id"], "purpose": c.get("purpose"), "authentic": loc, "designed": not loc}
        it["sourceOut"] = round(it["sourceIn"] + (it["t1"] - it["t0"]), 4)
        if not loc:
            it["license"] = s.get("license")
        items.append(it)
    frag = {"audio": items, "track_names": {"secondary": "SFX"}}
    if fragment or seq_in is not None:
        Path(fragment or out.with_suffix(".audio.json")).write_text(json.dumps(frag, indent=2) + "\n")
    where = {"synth": "stem", "silence": "silence (nothing rendered)", "location": "fragment", "library": "fragment"}
    rep = {"duration_s": n / SR, "samples": n, "sample_rate": SR, "stem": str(out), "fps": fps,
           "placed": [dict(public(c), rendered=where[c["source"]["kind"]]) for c in res["placed"]
                      if not any(d["id"] == c["id"] for d in sdrop)],
           "dropped": dropped, "problems": res["problems"], "warnings": res["warnings"],
           "stem_events": [{k: (round(v, 4) if isinstance(v, float) else v) for k, v in e.items()
                            if k in ("t", "sample", "cat", "variant", "id", "gain_applied_db", "pan", "samples", "clipped")}
                           for e in ev],
           "honesty": "synth and library cues are designed sound, never location audio; authentic is true only for "
                      "original location recordings. Measured, not listened to.",
           "licence": syn.LICENCE}
    Path(report or out.with_suffix(".report.json")).write_text(json.dumps(rep, indent=2) + "\n")
    return rep, frag


# ---------------------------------------------------------------- from-events
TONES = {"calm": 8.0, "nostalgic": 8.0, "neutral": 4.0, "energetic": 4.0, "comedic": 4.0, "tense": 5.0}
WHOOSH = {"whip", "whip-pan", "speed-ramp", "camera-motion"}
QUIET = ("calm", "nostalgic")


def _cue(ev, purpose, why, source, relation="sync", offset_ms=0, **kw):
    c = {"anchor": {"event": f"{ev.get('type')}: {ev.get('label') or ev['id']}", "ref": ev["id"]}, "purpose": purpose,
         "why": why, "relation": relation, "offset_ms": offset_ms, "source": source,
         "gain_db": kw.pop("gain_db", -6.0), "fades": kw.pop("fades", {"in_ms": 0, "out_ms": 20, "shape": "linear"}),
         "spatial": {"pan": 0.0, "width": 1.0}}
    c.update(kw)
    return c


def propose(ev, tone, fps, next_t, end):
    """One event -> (priority, [cues], suggestion | None). Lower priority wins the budget."""
    typ, quiet, lead6 = ev.get("type"), tone in QUIET, round(6 / fps * 1000)
    if typ == "joke-beat":
        if tone == "comedic":
            return 1, [_cue(ev, "silence", "drop everything for a beat so the punchline lands into a gap", {"kind": "silence"},
                            "lead", 500, duration=0.5, music={"relation": "replaces"}),
                       _cue(ev, "comedic", "a small sting on the punchline frame, after the gap",
                            {"kind": "synth", "category": "typewriter-bell"}, gain_db=-8.0)], None
        if tone in ("neutral", "energetic"):
            return 1, [_cue(ev, "comedic", "a light tap on the punchline frame", {"kind": "synth", "category": "tap"})], None
        return 9, [], f"joke-beat at {ev['t']:.2f} s: let the location sound carry it"
    if typ == "impact":
        if quiet and not ev.get("strong"):
            return 9, [], None
        return 1, [_cue(ev, "impact", "weight on the frame where the action lands",
                        {"kind": "synth", "category": "soft-impact"}, gain_db=-8.0 if quiet else -5.0)], None
    if typ == "reaction":
        if ev.get("audio"):
            return 1, [_cue(ev, "foley", "the real reaction leads; the music recedes under it",
                            {"kind": "location", "ref": ev["audio"], "src_in": ev.get("audio_in", 0.0)},
                            duration=float(ev.get("duration") or 2.0), gain_db=0.0, music={"relation": "under"},
                            fades={"in_ms": 80, "out_ms": 250, "shape": "equal-power"})], None
        return 9, [], f"reaction at {ev['t']:.2f} s: keep its location sound; never add a designed or library reaction"
    if typ == "transition" and str(ev.get("transition") or "").lower() in WHOOSH:
        return 3, [_cue(ev, "transition", f"air that rides the {ev['transition']} into the cut (leads 6 frames)",
                        {"kind": "synth", "category": "air-soft"}, "lead", lead6, gain_db=-12.0 if quiet else -8.0)], None
    if typ == "reveal" and not quiet:
        if tone == "tense":
            return 2, [_cue(ev, "anticipation", "a breath that builds into the reveal", {"kind": "synth", "category": "swell"},
                            "lead", 800, gain_db=-8.0)], None
        return 2, [_cue(ev, "reveal", "a soft bloom so the reveal reads as a moment", {"kind": "synth", "category": "swell"},
                        "lead", 300, gain_db=-9.0)], None
    if typ == "title-in" and tone in ("neutral", "energetic", "comedic"):
        return 4, [_cue(ev, "reveal", "a fingertip tap as the title lands", {"kind": "synth", "category": "tap"},
                        gain_db=-10.0)], None
    if typ == "location-change":
        span = ev.get("duration") or ((next_t - ev["t"]) if next_t is not None else (end - ev["t"]) if end else None)
        if ev.get("audio") and span and span > 0:
            return (0 if quiet else 2), [_cue(ev, "ambience-bed", "the new place's own bed carries every shot until the "
                                              "next place", {"kind": "location", "ref": ev["audio"],
                                                             "src_in": ev.get("audio_in", 0.0)},
                                              duration=round(float(span), 3), gain_db=-18.0,
                                              fades={"in_ms": 700, "out_ms": 700, "shape": "equal-power"})], None
        return 9, [], f"location-change at {ev['t']:.2f} s: find the original bed of the new place (no ref given)"
    return 9, [], None


def from_events(events, tone, film_type=None, duration=None, fps=30.0):
    if tone not in TONES:
        raise ValueError(f"tone must be one of {', '.join(TONES)}")
    evs = sorted(load_events(events, fps=fps).values(), key=lambda e: float(e.get("t") or 0))
    evs = [e for e in evs if e.get("t") is not None]
    every = TONES[tone] * (1.5 if film_type in ("documentary", "personal") else 1.0)
    end = float(duration) if duration else (evs[-1]["t"] + 1.0 if evs else 0.0)
    budget = max(1, int(end / every))
    locs = [e["t"] for e in evs if e.get("type") == "location-change"]
    offers, suggestions = [], []
    for e in evs:
        nxt = next((t for t in locs if t > e["t"]), None)
        pri, cues, sug = propose(e, tone, fps, nxt, duration)
        if sug:
            suggestions.append(sug)
        if cues:
            offers.append((pri, e["t"], cues))
    chosen, used = [], 0
    for pri, t, cues in sorted(offers, key=lambda o: (o[0], o[1])):
        heavy = [c for c in cues if c["purpose"] != "silence"]
        if used + len(heavy) > budget:
            suggestions.append(f"{t:.2f} s: {cues[-1]['purpose']} left out to keep the plan sparse (1 cue per {every:g} s)")
            continue
        if any(c["source"]["kind"] in ("synth", "library") and o["source"]["kind"] in ("synth", "library")
               and c["purpose"] == o["purpose"] and abs(t - ot) < SPACING_S.get(c["purpose"], 0)
               for c in cues for o, ot in chosen):
            suggestions.append(f"{t:.2f} s: {cues[-1]['purpose']} too close to another one; left out")
            continue
        chosen += [(c, t) for c in cues]
        used += len(heavy)
    chosen.sort(key=lambda ct: ct[1])
    cues = [dict({"id": f"p{i + 1:02d}"}, **c) for i, (c, _) in enumerate(chosen)]
    return {"version": 1, "fps": fps, "tone": tone, "film_type": film_type, "duration": duration,
            "note": "starter plan: edit it. Every cue has an explicit anchor and a why; run sound_plan.py check.",
            "events": evs, "cues": cues, "suggestions": suggestions}


# ---------------------------------------------------------------- gesture envelopes (Creative Lab wave 2b)
TITLE_GAP_S = 0.08          # a title whoosh leaves its last 80 ms empty for the separate impact
MIN_WHOOSH_S = 0.12         # shorter than this, a whoosh is a click: leave it out
SIZES = {"small": (1.3, 0.15, 0.3), "medium": (1.6, 0.35, 0.7), "large": (1.8, 0.7, 1.15)}   # (x duration, min, max)


def gesture_size(travel, dur):
    if travel < 0.15 and dur < 0.25:
        return "small"
    if travel >= 0.6 or dur >= 0.8:
        return "large"
    return "medium"


def gesture_cues(gestures, fps=30.0, next_sound_t=None, gain_db=-10.0):
    """Gestures -> (cues, notes). A gesture is {id, t0, t1, peak_t?, travel (share of the frame crossed), stops?,
    kind?: object|title|transition, label?}. Each moving gesture gets a whoosh whose envelope is sized by the gesture
    (small 0.15-0.3 s, medium 0.35-0.7 s, large up to 1.15 s) with markers prepare / cross / release and its cross (the
    loudest point, 54 % in) on the visual speed peak (peak_t, else the middle of the move). A gesture that visibly stops,
    lands or attaches (stops: true) also gets a separate impact on its stop frame t1. The whoosh is shortened, never
    moved, so its tail clears the next sound (a title leaves 80 ms before its own impact); one that would be shorter
    than 0.12 s is left out with the reason."""
    gs = sorted((dict(g) for g in gestures), key=lambda g: float(g["t0"]))
    frame = 1.0 / float(fps)
    cues, notes = [], []
    impacts = [float(g["t1"]) for g in gs if g.get("stops")]
    for i, g in enumerate(gs):
        gid = str(g.get("id") or f"g{i + 1}")
        t0, t1 = float(g["t0"]), float(g["t1"])
        if t1 <= t0:
            raise ValueError(f"gesture {gid}: t1 must be after t0")
        travel = float(g.get("travel", 0.3))
        peak = float(g.get("peak_t", (t0 + t1) / 2))
        if not t0 <= peak <= t1:
            raise ValueError(f"gesture {gid}: peak_t must lie inside the move")
        label = g.get("label") or g.get("kind") or "the move"
        size = gesture_size(travel, t1 - t0)
        k, lo, hi = SIZES[size]
        L = min(hi, max(lo, (t1 - t0) * k))
        if g.get("kind") == "title" and g.get("stops"):
            L = min(L, 0.48)
        c = syn.WHOOSH_CROSS
        limit, why_limit = None, None
        if g.get("stops"):
            limit, why_limit = t1 - (TITLE_GAP_S if g.get("kind") == "title" else 0.0), "its own impact"
        later = [t for t in impacts if t > t1 + 1e-9] + [float(gg["t0"]) for gg in gs[i + 1:]]
        if next_sound_t is not None and float(next_sound_t) > peak:
            later.append(float(next_sound_t))
        nxt = min(later) if later else None
        if nxt is not None and (limit is None or nxt < limit):
            limit, why_limit = nxt, "the next sound"
        if limit is not None and peak + (1 - c) * L > limit:
            L = (limit - peak) / (1 - c)
            notes.append(f"{gid}: whoosh shortened to {max(0.0, L):.3f} s so its tail clears {why_limit}")
        start = peak - c * L
        if L < MIN_WHOOSH_S or start < 0:
            notes.append(f"{gid}: no whoosh (a {max(0.0, L):.2f} s envelope would read as a click"
                         + (" or start before the timeline" if start < 0 else "") + ")")
        else:
            cues.append({"id": f"{gid}-whoosh", "anchor": {"t": round(peak, 6), "event": f"{label} at its fastest"},
                         "purpose": "transition", "why": f"a {size} gesture ({travel:.0%} of the frame in "
                         f"{t1 - t0:.2f} s): the whoosh peaks where the motion is fastest",
                         "relation": "lead", "offset_ms": round(c * L * 1000, 3), "duration": round(L, 6),
                         "source": {"kind": "synth", "category": "whoosh"}, "gain_db": gain_db - (3.0 if size == "small" else 0.0),
                         "fades": {"in_ms": 0, "out_ms": 0, "shape": "linear"}, "spatial": {"pan": 0.0, "width": 1.0},
                         "markers": {"prepare": round(start, 6), "cross": round(peak, 6), "release": round(start + L, 6)},
                         "gesture": {"id": gid, "size": size, "t0": t0, "t1": t1, "travel": travel}})
        if g.get("stops"):
            cues.append({"id": f"{gid}-impact", "anchor": {"t": round(t1, 6), "event": f"{label} stops"},
                         "purpose": "impact", "why": "the impact lands where the motion visibly stops; it is not the whoosh's job",
                         "relation": "sync", "offset_ms": 0, "source": {"kind": "synth", "category": "soft-impact"},
                         "gain_db": gain_db + 2.0, "fades": {"in_ms": 0, "out_ms": 20, "shape": "linear"},
                         "spatial": {"pan": 0.0, "width": 1.0}, "gesture": {"id": gid}})
    if any(abs(a["anchor"]["t"] - b["anchor"]["t"]) <= frame for a in cues for b in cues
           if a is not b and a["purpose"] == "transition" and b["purpose"] == "impact"):
        notes.append("a whoosh peak falls on an impact frame: give the gesture a peak_t inside the move")
    return cues, notes


def plan_from_gestures(spec, fps=None):
    s = read_json(spec) if isinstance(spec, (str, Path)) else spec
    fps = float(fps or s.get("fps") or 30.0)
    cues, notes = gesture_cues(s.get("gestures") or [], fps, s.get("next_sound_t"), float(s.get("gain_db", -10.0)))
    return {"version": 1, "fps": fps, "note": "gesture envelopes: whoosh and impact are separate cues; run sound_plan.py check",
            "events": [], "cues": cues, "suggestions": notes}


# ---------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description="Timeline sound-design cue plans: check, render, propose")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("check", "render"):
        p = sub.add_parser(name)
        p.add_argument("plan")
        p.add_argument("--events")
        p.add_argument("--dialogue")
        p.add_argument("--duration", type=float, required=name == "render")
        p.add_argument("--fps", type=float)
        p.add_argument("--density-per", type=float, help="seconds per designed onset (default 1.5)")
        p.add_argument("--window", type=float, help="density window in seconds (default 10)")
        p.add_argument("--json", action="store_true")
    r = sub.choices["render"]
    r.add_argument("--out", required=True)
    r.add_argument("--report")
    r.add_argument("--fragment")
    r.add_argument("--seq-in", type=float)
    r.add_argument("--seed", type=int, default=0)
    f = sub.add_parser("from-events")
    f.add_argument("events")
    f.add_argument("--tone", required=True, choices=sorted(TONES))
    f.add_argument("--film-type")
    f.add_argument("--duration", type=float)
    f.add_argument("--fps", type=float, default=30.0)
    f.add_argument("--out")
    gz = sub.add_parser("gesture")
    gz.add_argument("gestures")
    gz.add_argument("--fps", type=float)
    gz.add_argument("--out")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "gesture":
            plan = plan_from_gestures(a.gestures, a.fps)
            text = json.dumps(plan, indent=2) + "\n"
            if a.out:
                Path(a.out).write_text(text)
                print(f"{len(plan['cues'])} cues, {len(plan['suggestions'])} notes -> {a.out}")
            else:
                sys.stdout.write(text)
            return 0
        if a.cmd == "from-events":
            plan = from_events(a.events, a.tone, a.film_type, a.duration, a.fps)
            text = json.dumps(plan, indent=2) + "\n"
            if a.out:
                Path(a.out).write_text(text)
                print(f"{len(plan['cues'])} cues, {len(plan['suggestions'])} suggestions -> {a.out}")
            else:
                sys.stdout.write(text)
            return 0
        rules = {k: v for k, v in (("fps", a.fps), ("density_per_s", a.density_per), ("window_s", a.window)) if v}
        if a.cmd == "check":
            res = check(a.plan, a.events, a.dialogue, a.duration, rules)
            if a.json:
                print(json.dumps({"placed": [public(c) for c in res["placed"]], "dropped": res["dropped"],
                                  "problems": res["problems"], "warnings": res["warnings"]}, indent=2))
            else:
                print(summary(res))
            return 2 if res["problems"] or res["dropped"] else 0
        rep, frag = render(a.plan, a.duration, a.out, a.events, a.dialogue, a.report, a.fragment, a.seq_in, rules, a.seed)
        print(json.dumps(rep, indent=2) if a.json else
              f"{len(rep['placed'])} placed ({len(rep['stem_events'])} in the stem, {len(frag['audio'])} fragment items), "
              f"{len(rep['dropped'])} dropped, {len(rep['problems'])} problems; stem {rep['duration_s']:.3f} s -> {a.out}")
        return 2 if rep["problems"] or rep["dropped"] else 0
    except (ValueError, KeyError, OSError, json.JSONDecodeError) as e:
        print(f"sound_plan: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
