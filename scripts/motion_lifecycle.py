#!/usr/bin/env python3
"""SPLICE87 motion lifecycle: how a graphic arrives, holds and leaves, chosen for the film, not from a template.

Standard library only. motion_kit.py imports it; the CLI explains and audits.

  motion_lifecycle.py vocabulary [--json]                     entrances, holds, exits, tones and what each is for
  motion_lifecycle.py choose --enter rise [--tone calm] [--role title] [--index 0] [--words 4] [--hold-s 3] [--json]
  motion_lifecycle.py audit SPEC.json [--fps 30] [--json]     reading time, dangling layers, exits that overrun
  motion_lifecycle.py variety PLAN.json [--json]              repeated enter/exit pairs across a film's graphics
  motion_lifecycle.py variety --photos FILE... [--json]       repeated photo treatments (lists or render manifests)

THE LIFECYCLE. Every text layer has three phases. ENTRANCE is the kit's reveal (rise, fade, words, tracking, type,
sweep, none). HOLD is what it does while it is read: still, breathe (a 1-2 % scale over the hold) or widen (tracking
opens by about 2 % of the size); a hold is never so busy that it competes with reading. EXIT is chosen by relation to
the entrance:
  mirror        the exit undoes the entrance (rise -> drop, type -> unwrite, sweep -> sweep-out): calm, closed, formal.
  pass-through  the exit continues the entrance's direction (rise -> lift): forward momentum, energy, travel.
  soft          a plain fade: memory, restraint, archive. Its textured variant, dissolve, eats the layer away through
                a fixed noise texture in about 8 frames with a long ease tail (paper, archive and atlas looks; never
                clean corporate ones). Ask for it by name (style kit "exit": "dissolve" or prefer="dissolve").
  hard          a deliberate one-frame cut on a beat or a joke; never as a default.

CHOREOGRAPHY. Layers of one graphic leave in a deliberate order: mirror exits leave last-in first-out (the subtitle and
ornament go before the title), pass-through exits leave first-in first-out. Every layer is fully gone by the graphic's
exit time: a stagger is shortened rather than allowed to overrun it.

TONES map to tempo and relation: calm and nostalgic favour mirror and soft with longer, gentler exits; neutral mirrors;
energetic passes through, faster; comedic is snappy and may cut hard on a small label; tense unwrites or fades slowly.
The film's tone comes from its creative direction (art-direction.json motion.tone) or the content's "tone".

READING TIME. A hold shorter than 1.0 s + 0.3 s per word (about 200 words a minute) is reported: viewers must be able
to read a title before it leaves. `title_hold.py` measures the same hold on the decoded export.

TEXT BEHIND A SUBJECT. A title set behind a cut-out subject (motion_kit `type_behind`) keeps at least 35 % of its
text in front of the subject in a horizontal frame (warned under 50 %). A vertical frame is read small, on a phone:
there it needs 55 % (warned under 65 %), because 40 % passed the old single threshold and read poorly (#50).

PHOTOGRAPHS. Photo cards and stacks have the same three phases. A card's exit answers its entrance by the same
relations (drop -> lift-away or fall, slide -> slide-back or slide-through, develop -> fade-to-paper, tape -> peel,
fade-up -> sink, scale -> recede, swing -> swing-back or swing-out). Cards of one stack leave one after another
(mirror and soft: last in first out; pass-through: first in first out), a focused card always last, and every card is
gone by the graphic's last frame. A film's photo treatments (component, layout, entrance, exit, border, background)
are checked for monotony with `variety --photos`.

VARIETY. A film's graphics should not all share one enter/exit pair; `variety` reports any pair used by more than 40 %
of the graphics (and at least three) and two consecutive graphics with the same pair and the same role.
"""
import argparse
import json
import math
from pathlib import Path
import sys

ENTRANCES = {
    "rise": "masked lines or words rise into place from below their baseline",
    "fade": "a short lift with opacity, the quietest arrival",
    "words": "words arrive one after another, readable as they come",
    "tracking": "letterspacing closes in while it fades up: cinematic, formal",
    "type": "characters typed with a cursor: documents, places, dates, procedure",
    "sweep": "a left-to-right wipe, like a pen or a highlighter",
    "none": "already there, or cut in",
}

# name -> (what it does, relation it usually expresses)
EXITS = {
    "fade": ("whole layer fades out, unstaggered", "soft"),
    "drop": ("lines or words sink below the baseline, last in first out", "mirror"),
    "lift": ("lines or words continue upward and out, first in first out", "pass-through"),
    "scatter": ("words dissolve from the edges inward with a slight lift", "mirror"),
    "tracking-out": ("letterspacing opens while the layer fades", "mirror"),
    "unwrite": ("characters are deleted back to the cursor", "mirror"),
    "sweep-out": ("the wipe retracts from right to left", "mirror"),
    "cut": ("gone on one frame: a deliberate hard out on a beat or a joke", "hard"),
    "dissolve": ("a textured threshold eats the layer away (noise, not a fade), long ease tail: paper and archive", "soft"),
}
DISSOLVE_MIN_F, DISSOLVE_MAX_F = 8, 14           # the textured dissolve takes about 8 frames, never a slow fade
DISSOLVE_EASE = "bezier(0.25,0.55,0.35,1)"       # fast bite, extended tail: the last islands linger, then clear

HOLDS = {
    "still": "no movement while it is read",
    "breathe": "a slow 1-2 % scale over the hold, felt rather than seen",
    "widen": "letterspacing opens by about 2 % of the size over the hold",
}

MIRROR = {"rise": "drop", "fade": "fade", "words": "scatter", "tracking": "tracking-out", "type": "unwrite",
          "sweep": "sweep-out", "none": "fade"}
PASS = {"rise": "lift", "fade": "lift", "words": "lift", "tracking": "tracking-out", "type": "unwrite",
        "sweep": "sweep-out", "none": "fade"}       # text that was simply there leaves quietly; a hard out is only asked for

# tone -> exit seconds, preferred relations in order, hold for long holds, stagger frames per word, exit ease
TONES = {
    "calm":      {"exit_s": 0.85, "relations": ["mirror", "soft"], "hold": "breathe", "stagger": 4,
                  "ease": "bezier(0.45,0,0.55,1)"},
    "nostalgic": {"exit_s": 1.0, "relations": ["soft", "mirror"], "hold": "breathe", "stagger": 5,
                  "ease": "bezier(0.45,0,0.55,1)"},
    "neutral":   {"exit_s": 0.6, "relations": ["mirror", "pass-through"], "hold": "still", "stagger": 3,
                  "ease": "bezier(0.64,0,0.78,0)"},
    "energetic": {"exit_s": 0.42, "relations": ["pass-through", "mirror"], "hold": "still", "stagger": 2,
                  "ease": "bezier(0.7,0,0.84,0)"},
    "comedic":   {"exit_s": 0.32, "relations": ["pass-through", "hard"], "hold": "still", "stagger": 2,
                  "ease": "bezier(0.7,0,0.84,0)"},
    "tense":     {"exit_s": 0.9, "relations": ["mirror", "soft"], "hold": "widen", "stagger": 4,
                  "ease": "bezier(0.32,0,0.67,0)"},
}
RELATION_FOR = {"mirror": MIRROR, "pass-through": PASS}
SMALL_ROLES = {"label", "counter", "meta", "role", "caption", "eyebrow"}
READ_BASE_S, READ_PER_WORD_S = 1.0, 0.3
WORD_MIN_S = 0.3                                   # a word of a phrase (readGroup) stays at least this long after it arrives
BEHIND_READABLE = {"horizontal": (0.35, 0.5),      # (refused below, warned below): share of a title behind a subject
                   "vertical": (0.55, 0.65)}       # that stays in front of it; vertical is read small (#50)


class LifecycleError(ValueError):
    pass


def reading_time(words):
    return READ_BASE_S + READ_PER_WORD_S * max(0, int(words))


def behind_readable(vertical):
    """Readable-share thresholds for text behind a subject: {"min": refused below, "warn": warned below}."""
    lo, warn = BEHIND_READABLE["vertical" if vertical else "horizontal"]
    return {"min": lo, "warn": warn}


def exit_for(entrance, relation):
    if relation == "soft":
        return "fade"
    if relation == "hard":
        return "cut"
    table = RELATION_FOR.get(relation)
    if table is None:
        raise LifecycleError(f"unknown relation {relation!r} (mirror, pass-through, soft, hard)")
    return table.get(entrance, "fade")


def choose(entrance, tone="neutral", role="title", index=0, words=0, hold_s=None, prefer=None):
    """A lifecycle for one text layer: {enter, hold, exit, relation, exit_s, order, stagger_f, ease, reasons, warnings}.

    prefer: an exit name, a relation (mirror, pass-through, soft, hard) or None (the tone decides). index varies the
    choice between a tone's relations and the exit order so successive graphics of one film do not move identically."""
    if entrance not in ENTRANCES:
        raise LifecycleError(f"unknown entrance {entrance!r} ({', '.join(ENTRANCES)})")
    if tone not in TONES:
        raise LifecycleError(f"unknown tone {tone!r} ({', '.join(TONES)})")
    t = TONES[tone]
    reasons, warnings = [], []
    if prefer in EXITS:
        ex, relation = prefer, EXITS[prefer][1]
        reasons.append(f"exit {ex} requested")
    else:
        if prefer:
            if prefer not in ("mirror", "pass-through", "soft", "hard"):
                raise LifecycleError(f"unknown exit or relation {prefer!r}")
            relation = prefer
            reasons.append(f"relation {relation} requested")
        else:
            rels = list(t["relations"])
            if "hard" in rels and role not in SMALL_ROLES:
                rels.remove("hard")              # a hard out is for a small label on a beat, never a title by default
            relation = rels[1] if len(rels) > 1 and index % 3 == 2 else rels[0]
            reasons.append(f"{tone} tone favours {relation}" if relation == rels[0]
                           else f"every third graphic takes the tone's second choice, {relation}, for variety")
        ex = exit_for(entrance, relation)
    if ex in ("drop", "lift", "scatter") and entrance in ("type", "sweep") and prefer not in EXITS:
        ex = MIRROR[entrance]
        reasons.append(f"{entrance} entrance keeps its own mirror exit")
    if ex == "unwrite" and entrance != "type" and prefer not in EXITS:
        ex = "fade"
    exit_s = t["exit_s"] if ex != "cut" else 1.0 / 30
    if ex == "dissolve":
        exit_s = min(max(exit_s, DISSOLVE_MIN_F / 30), DISSOLVE_MAX_F / 30)
    order = "forward" if relation == "pass-through" else "reverse"
    if ex == "scatter":
        order = "edges" if index % 2 == 0 else "center"
    elif index % 4 == 3 and ex in ("drop", "lift"):
        order = "forward" if order == "reverse" else "reverse"
        reasons.append("order varied for this graphic")
    hold = "still"
    if hold_s is not None and hold_s >= 3.0 and role not in SMALL_ROLES:
        hold = t["hold"]
        if hold == "widen" and entrance == "tracking":
            hold = "breathe"
    if words and hold_s is not None and hold_s + 1e-6 < reading_time(words):
        warnings.append(f"hold {hold_s:.1f} s is shorter than the {reading_time(words):.1f} s needed to read {words} words")
    return {"enter": entrance, "hold": hold, "exit": ex, "relation": relation, "exit_s": round(exit_s, 3),
            "order": order, "stagger_f": t["stagger"], "ease": t["ease"], "reasons": reasons, "warnings": warnings}


# ---------------------------------------------------------------- key writing (used by motion_kit.K)
def _value_at(keys, f, dflt):
    if not keys:
        return dflt
    v = keys[0]["v"]
    for k in keys:
        if k["f"] <= f:
            v = k["v"]
    return v


def _append(anim, prop, keys):
    """Append keys after the existing ones; earlier keys at or after the first new frame are dropped (the exit wins)."""
    old = [k for k in anim.get(prop, []) if k["f"] < keys[0]["f"]]
    anim[prop] = old + keys


def unit_count(layer, by):
    lines = layer.get("lines") or [layer.get("text", "")]
    if by == "line":
        return len(lines)
    if by == "word":
        return sum(len(s.split()) for s in lines)
    return sum(len(s) for s in lines)


def stagger_for(n_units, exit_f, want_f):
    """Per-unit delay so the last unit still has at least 45 % of the exit to move: never overruns the exit time."""
    if n_units <= 1 or exit_f <= 2:
        return 0
    cap = (exit_f * 0.55) / (n_units - 1)
    return math.floor(max(0.0, min(float(want_f), cap)) * 1000) / 1000


def apply_hold(layer, hold, f_from, f_to):
    """Write the hold behaviour between the end of the entrance and the start of the exit."""
    if hold == "still" or f_to - f_from < 12:
        return
    a = layer.setdefault("animate", {})
    if hold == "breathe":
        _append(a, "scale", [{"f": f_from, "v": 1.0}, {"f": f_to, "v": 1.018, "ease": "linear"}])
    elif hold == "widen":
        tr = float(layer.get("tracking", 0) or 0)
        base = _value_at(a.get("tracking"), f_from, tr)
        _append(a, "tracking", [{"f": f_from, "v": base}, {"f": f_to, "v": round(base + layer.get("size", 60) * 0.02, 3),
                                                            "ease": "linear"}])
    else:
        raise LifecycleError(f"unknown hold {hold!r} ({', '.join(HOLDS)})")


TAIL_F = 4              # at least this many frames of opacity tail at the end of a masked or moving exit
TAIL_SHARE = 0.5        # ... or this share of the exit, if that is more
TAIL_CLEAR_SHARE = 0.3  # the tail reaches zero this share of the exit (at least 3 frames) before the exit's end


def apply_exit(layer, life, f_end, fps=30):
    """Write a text layer's exit so it is completely gone at frame f_end. Returns the exit's first frame."""
    a = layer.setdefault("animate", {})
    ex = life["exit"]
    exit_f = max(1, int(round(life["exit_s"] * fps)))
    f0 = f_end - exit_f
    ease = life.get("ease") or "outCubic"
    size = float(layer.get("size", 60))
    gone = [{"f": f_end - 1, "v": 1}, {"f": f_end, "v": 0}]
    # A masked or moving exit leaves its last pixels (letter crumbs: the dots and bars the eased travel has not yet cleared)
    # for as many frames as the ease's slow end takes. The text is therefore faded out BEFORE the exit ends, not at its last
    # frame: an opacity tail of max(TAIL_F, 50 % of the exit) frames that reaches zero TAIL_CLEAR_SHARE (30 %, at least 3
    # frames) of the exit before f_end, then holds at zero. (A tail that reached zero exactly at f_end still showed crumbs at
    # a quarter to half opacity for about five frames on a full-resolution render.) Exits of TAIL_F frames or fewer keep the
    # one-frame cut.
    clear_f = max(3, int(round(exit_f * TAIL_CLEAR_SHARE)))
    tail_f = max(TAIL_F, int(round(exit_f * TAIL_SHARE)))
    t_end = f_end - clear_f
    tail = [{"f": max(f0, t_end - tail_f), "v": 1}, {"f": t_end, "v": 0, "ease": "linear"}, {"f": f_end, "v": 0}] if exit_f > TAIL_F + clear_f else gone
    if ex == "fade":
        _append(a, "fade", [{"f": f0, "v": 1}, {"f": f_end, "v": 0, "ease": ease}])
        return f0
    if ex == "cut":
        _append(a, "fade", gone)
        return f_end - 1
    if ex == "dissolve":
        # the threshold completes clear_f frames before the end (remnants clear before the next beat); a one-frame fade at
        # the end makes "gone" explicit for the audit and the cue sheet. Grain scales with the type (about 12 % of its size)
        exit_f = max(exit_f, DISSOLVE_MIN_F)
        f0 = f_end - exit_f
        done = max(f0 + DISSOLVE_MIN_F - 2, f_end - max(2, int(round(exit_f * 0.2))))
        _append(a, "dissolve", [{"f": f0, "v": 0}, {"f": done, "v": 1, "ease": DISSOLVE_EASE}])
        layer.setdefault("dissolveScale", round(max(3.0, min(14.0, size * 0.12)), 2))
        layer.setdefault("dissolveSoft", 0.12)
        _append(a, "fade", [{"f": max(done, f_end - 1), "v": 1}, {"f": f_end, "v": 0}])
        return f0
    if ex in ("drop", "lift", "scatter"):
        by = "line" if (ex != "scatter" and len(layer.get("lines") or []) > 1) else "word"
        n = unit_count(layer, by)
        st = stagger_for(n, exit_f, life.get("stagger_f", 3))
        move_f = max(2, int(round(exit_f - st * max(0, n - 1))))
        masked = bool(layer.get("mask"))
        if ex == "scatter":
            travel = -size * 0.18
        else:
            travel = size * (1.15 if masked else 0.32) * (1 if ex == "drop" else -1)
        layer["exitBy"], layer["exitStagger"], layer["exitOrder"] = by, st, life.get("order", "reverse")
        a["exitY"] = [{"f": f0, "v": 0}, {"f": f0 + move_f, "v": round(travel, 2), "ease": ease}]
        if not masked or ex == "scatter":
            a["exitOpacity"] = [{"f": f0, "v": 1}, {"f": f0 + move_f, "v": 0, "ease": "linear" if ex == "scatter" else ease}]
        _append(a, "fade", tail)
        return f0
    if ex == "tracking-out":
        tr = _value_at(a.get("tracking"), f0, float(layer.get("tracking", 0) or 0))
        _append(a, "tracking", [{"f": f0, "v": tr}, {"f": f_end, "v": round(tr + size * 0.22, 3), "ease": ease}])
        _append(a, "fade", [{"f": f0, "v": 1}, {"f": f_end, "v": 0, "ease": "linear"}])
        return f0
    if ex == "unwrite":
        n = unit_count(layer, "glyph")
        span = min(exit_f, max(2, n))            # a character a frame at most, like the typed entrance
        _append(a, "chars", [{"f": f_end - span, "v": n}, {"f": f_end, "v": 0}])
        _append(a, "fade", gone)
        return f_end - span
    if ex == "sweep-out":
        _append(a, "reveal", [{"f": f0, "v": 1}, {"f": f_end, "v": 0, "ease": "inOutCubic"}])
        _append(a, "fade", tail)
        return f0
    raise LifecycleError(f"unknown exit {ex!r} ({', '.join(EXITS)})")


def apply_box_exit(layer, f0, f_end):
    """A text plate closes after its text has started to leave."""
    if not layer.get("box"):
        return
    a = layer.setdefault("animate", {})
    start = f0 + max(1, int((f_end - f0) * 0.35))
    if start < f_end:
        _append(a, "boxReveal", [{"f": start, "v": 1}, {"f": f_end, "v": 0, "ease": "bezier(0.64,0,0.78,0)"}])


def apply_rule_exit(layer, relation, f_end, exit_f, ease):
    """A drawn line retracts: pass-through pulls it away in its drawing direction, mirror un-draws it."""
    a = layer.setdefault("animate", {})
    f0 = f_end - max(2, exit_f)
    # a retracting line ends as a round-capped dot of a few pixels for the slow end of its ease; it is faded out over two
    # frames, TAIL_CLEAR_SHARE of the exit (at least 3 frames) before the line is fully retracted
    gone_f = max(f0 + 1, f_end - max(3, int(round(max(2, exit_f) * TAIL_CLEAR_SHARE))))
    if relation == "pass-through":
        _append(a, "start", [{"f": f0, "v": 0}, {"f": f_end, "v": 1, "ease": ease}])
        _append(a, "opacity", [{"f": gone_f - 1, "v": 1}, {"f": gone_f, "v": 0}])
    elif relation == "mirror":
        _append(a, "draw", [{"f": f0, "v": 1}, {"f": f_end, "v": 0, "ease": ease}])
        _append(a, "opacity", [{"f": gone_f - 1, "v": 1}, {"f": gone_f, "v": 0}])
    elif relation == "hard":
        _append(a, "opacity", [{"f": f_end - 1, "v": 1}, {"f": f_end, "v": 0}])
    else:
        _append(a, "opacity", [{"f": f0, "v": 1}, {"f": f_end, "v": 0, "ease": ease}])


def _hidden_at(layer, f):
    a = layer.get("animate") or {}
    return _value_at(a.get("opacity"), f, 1) <= 0 or _value_at(a.get("fade"), f, 1) <= 0


def choreograph(entries, f_end, fps=30, gap_s=0.12, max_spread_s=0.5):
    """entries: [{layer, kind: text|rule, t (entrance seconds), life}] of one graphic, all due to be gone at f_end.
    Mirror exits leave last-in first-out, pass-through first-in first-out; layers that entered together leave together;
    the final slot finishes on f_end and the whole spread is at most max_spread_s. Layers already hidden before the
    exit (a ticker's earlier items) are left alone."""
    entries = [e for e in entries if not _hidden_at(e["layer"], f_end - max(1, int(round(e["life"]["exit_s"] * fps))))]
    if not entries:
        return
    rel = entries[0]["life"]["relation"]
    slots = sorted({round(e["t"], 3) for e in entries}, reverse=(rel != "pass-through"))
    n = len(slots)
    gap = int(round(gap_s * fps))
    if n > 1:
        gap = min(gap, int(max_spread_s * fps) // (n - 1))
    rank_of = {s: r for r, s in enumerate(slots)}
    for e in entries:
        rank = rank_of[round(e["t"], 3)]
        end_i = f_end - gap * (n - 1 - rank) if rel != "hard" else f_end
        L, life = e["layer"], e["life"]
        if e["kind"] == "rule":
            apply_rule_exit(L, life["relation"], end_i, int(round(life["exit_s"] * fps)), life.get("ease") or "outCubic")
            continue
        f_in = e.get("enter_end_f", 0)
        L["arrivedAt"] = f_in                   # the audit's arrival, unaffected by hold keys (renderer ignores it)
        f0 = end_i - max(1, int(round(life["exit_s"] * fps)))
        apply_hold(L, life["hold"], f_in, f0)
        f0 = apply_exit(L, life, end_i, fps)
        apply_box_exit(L, f0, end_i)


# ---------------------------------------------------------------- audit and variety
def _gone_frame(layer):
    a = layer.get("animate") or {}
    for p in ("fade", "opacity"):
        ks = a.get(p) or []
        for j in range(1, len(ks)):
            if ks[j]["v"] <= 0 < ks[j - 1]["v"]:
                return ks[j]["f"]
    return None


def _arrived_frame(layer):
    if isinstance(layer.get("arrivedAt"), (int, float)):
        return layer["arrivedAt"]
    a = layer.get("animate") or {}
    ends = []
    for p in ("y", "opacity", "tracking", "chars", "reveal"):
        ks = a.get(p) or []
        for j in range(1, len(ks)):
            if ks[j]["v"] != ks[j - 1]["v"]:
                ends.append(ks[j]["f"])
                break
    if not ends:
        return 0
    f = max(ends)
    st = float(layer.get("stagger") or 0)
    if st and layer.get("staggerBy"):
        f += st * max(0, unit_count(layer, layer["staggerBy"]) - 1)
    return f


def audit(spec):
    """Problems a viewer would notice in a graphic's lifecycle. Returns a list of {layer, kind, detail}."""
    fps = float(spec.get("fps", 30))
    frames = int(spec.get("frames", 0))
    out = []
    groups = {}                                 # readGroup: words shown one by one as they are said, read as one phrase
    for i, L in enumerate(spec.get("layers", [])):
        if L.get("type") == "photo":
            out += _audit_photo(L, f"layer {i}", frames)
            continue
        if L.get("type") != "text" or float(L.get("opacity", 1) or 0) < 0.2:
            continue                            # ghost and texture type is decoration, not something to read
        lid = L.get("id") or f"layer {i}"
        words = sum(len(s.split()) for s in (L.get("lines") or [L.get("text", "")]))
        arrived, gone = _arrived_frame(L), _gone_frame(L)
        if gone is None:
            if frames and arrived < frames:
                out.append({"layer": lid, "kind": "no-exit",
                            "detail": "still on screen at the last frame: the cut will chop it unless the edit holds it"})
            continue
        if gone > frames > 0:
            out.append({"layer": lid, "kind": "overrun", "detail": f"leaves at frame {gone}, after the graphic ends ({frames})"})
        a = L.get("animate") or {}
        x0 = min([k["f"] for p in ("exitY", "exitOpacity", "fade", "dissolve") for k in (a.get(p) or [])[:1]] or [gone])
        held = (x0 - arrived) / fps
        if L.get("readGroup"):
            g = groups.setdefault(L["readGroup"], {"arrived": arrived, "x0": x0, "words": 0})
            g["arrived"], g["x0"], g["words"] = min(g["arrived"], arrived), min(g["x0"], x0), g["words"] + words
            if held + 1e-6 < WORD_MIN_S and words:       # each word of a phrase is still seen for itself
                out.append({"layer": lid, "kind": "short-hold",
                            "detail": f"word readable for {held:.2f} s after it arrives; at least {WORD_MIN_S:.1f} s"})
        elif held + 1e-6 < reading_time(words) and words:
            out.append({"layer": lid, "kind": "short-hold",
                        "detail": f"readable for {held:.1f} s; {words} words need {reading_time(words):.1f} s"})
        if x0 < arrived:
            out.append({"layer": lid, "kind": "exit-before-arrival", "detail": "starts leaving before it has fully arrived"})
    for gid, g in groups.items():               # the phrase is held from its first word until its first word leaves
        held = (g["x0"] - g["arrived"]) / fps
        if held + 1e-6 < reading_time(g["words"]):
            out.append({"layer": gid, "kind": "short-hold",
                        "detail": f"phrase readable for {held:.1f} s; {g['words']} words need {reading_time(g['words']):.1f} s"})
    return out


def _audit_photo(L, default_id, frames):
    lid = L.get("id") or default_id
    a = L.get("animate") or {}
    ks = a.get("opacity") or []
    if ks and max(k["v"] for k in ks) <= 0 and float(L.get("opacity", 1) or 0) > 0:
        return []                                # never shown
    gone = _gone_frame(L)
    if gone is None:
        return [{"layer": lid, "kind": "no-exit", "detail": "photograph still on screen at the last frame"}] if frames else []
    out = []
    if gone > frames > 0:
        out.append({"layer": lid, "kind": "overrun", "detail": f"leaves at frame {gone}, after the graphic ends ({frames})"})
    if isinstance(L.get("exitFrom"), (int, float)) and L["exitFrom"] < L.get("arrivedAt", 0):
        out.append({"layer": lid, "kind": "exit-before-arrival", "detail": "starts leaving before it has landed"})
    return out


def variety(graphics):
    """graphics: [{id?, role?, enter, exit}] in film order. Returns findings for monotony."""
    out = []
    n = len(graphics)
    counts = {}
    for g in graphics:
        counts[(g.get("enter"), g.get("exit"))] = counts.get((g.get("enter"), g.get("exit")), 0) + 1
    for pair, c in sorted(counts.items(), key=lambda kv: -kv[1]):
        if n >= 3 and c >= 3 and c / n > 0.4:
            out.append({"kind": "repeated-pair", "detail": f"{pair[0]} -> {pair[1]} used by {c} of {n} graphics"})
    for a, b in zip(graphics, graphics[1:]):
        if (a.get("enter"), a.get("exit"), a.get("role")) == (b.get("enter"), b.get("exit"), b.get("role")):
            out.append({"kind": "consecutive", "detail": f"{a.get('id', '?')} and {b.get('id', '?')} move identically"})
    return out


# ---------------------------------------------------------------- photographs
PHOTO_ENTRANCES = {
    "drop": "falls in from above, tilting, and settles",
    "slide": "slides in from a side, leaning into the move",
    "fade-up": "a short rise with opacity",
    "tape": "appears in place; a strip of tape lands on it",
    "develop": "a polaroid whose picture comes up out of a warm wash",
    "scale": "grows in place from about 90 %",
    "swing": "swings in on a pivot below the frame (fan)",
    "none": "already there",
}
PHOTO_EXITS = {
    "lift-away": ("the card is picked back up: it rises and tilts out of the top of the frame", "mirror"),
    "fall": ("the card keeps falling out of the bottom of the frame", "pass-through"),
    "slide-back": ("the card slides back out of the side it came from", "mirror"),
    "slide-through": ("the card carries on across and out of the opposite side", "pass-through"),
    "sink": ("the card sinks a little while it fades", "mirror"),
    "peel": ("the tape comes off first, then the card lifts at a corner and fades", "mirror"),
    "fade-to-paper": ("the warm wash rises back over the picture, then the print fades into the ground", "mirror"),
    "recede": ("the card shrinks back towards 90 % and fades in place", "mirror"),
    "swing-back": ("the card swings back on the fan's pivot the way it came", "mirror"),
    "swing-out": ("the card swings on past the far side of the fan", "pass-through"),
    "fade": ("the card fades out in place", "soft"),
    "cut": ("gone on one frame", "hard"),
}
PHOTO_MIRROR = {"drop": "lift-away", "slide": "slide-back", "fade-up": "sink", "tape": "peel", "develop": "fade-to-paper",
                "scale": "recede", "swing": "swing-back", "none": "fade"}
PHOTO_PASS = {"drop": "fall", "slide": "slide-through", "fade-up": "lift-away", "tape": "peel", "develop": "fade-to-paper",
              "scale": "recede", "swing": "swing-out", "none": "fade"}
PHOTO_EXIT_MULT, PHOTO_EXIT_MAX_S = 1.35, 1.4     # a print weighs more than a word; never a long, lazy exit
PHOTO_SPREAD_MAX_S = 1.2                           # a whole stack is gone within this after its first card leaves


def photo_exit_for(entrance, relation):
    if entrance not in PHOTO_ENTRANCES:
        raise LifecycleError(f"unknown photo entrance {entrance!r} ({', '.join(PHOTO_ENTRANCES)})")
    if relation == "soft":
        return "fade"
    if relation == "hard":
        return "cut"
    if relation not in ("mirror", "pass-through"):
        raise LifecycleError(f"unknown relation {relation!r} (mirror, pass-through, soft, hard)")
    return (PHOTO_MIRROR if relation == "mirror" else PHOTO_PASS)[entrance]


def choose_photo(entrance, tone="neutral", index=0, prefer=None):
    """A photo card's exit: {enter, exit, relation, exit_s, ease, gap_s, reasons}. prefer: a photo exit name, a
    relation or None (the tone decides; a hard cut is never chosen for a photograph unless asked)."""
    if tone not in TONES:
        raise LifecycleError(f"unknown tone {tone!r} ({', '.join(TONES)})")
    t = TONES[tone]
    reasons = []
    if prefer in PHOTO_EXITS:
        relation, ex = PHOTO_EXITS[prefer][1], prefer
        if entrance not in PHOTO_ENTRANCES:
            raise LifecycleError(f"unknown photo entrance {entrance!r}")
        reasons.append(f"exit {ex} requested")
    else:
        if prefer:
            if prefer not in ("mirror", "pass-through", "soft", "hard"):
                raise LifecycleError(f"unknown photo exit or relation {prefer!r} ({', '.join(PHOTO_EXITS)})")
            relation = prefer
            reasons.append(f"relation {relation} requested")
        else:
            rels = [r for r in t["relations"] if r != "hard"] or ["mirror"]
            if len(rels) == 1:
                rels.append("mirror" if rels[0] != "mirror" else "soft")
            relation = rels[1] if index % 3 == 2 else rels[0]
            reasons.append(f"{tone} tone favours {relation}" if relation == rels[0]
                           else f"every third graphic takes the tone's second choice, {relation}, for variety")
        ex = photo_exit_for(entrance, relation)
    exit_s = 1.0 / 30 if ex == "cut" else min(PHOTO_EXIT_MAX_S, t["exit_s"] * PHOTO_EXIT_MULT)
    return {"enter": entrance, "exit": ex, "relation": relation, "exit_s": round(exit_s, 3), "ease": t["ease"],
            "gap_s": round(t["stagger"] * 0.05, 3), "reasons": reasons}


def photo_spread_s(life_, n):
    """Seconds between the first and last card of a stack starting to leave."""
    if n <= 1 or life_["exit"] == "cut":
        return 0.0
    return min(life_["gap_s"] * (n - 1), PHOTO_SPREAD_MAX_S)


def apply_photo_exit(layer, life_, f_end, geom, fps=30):
    """Write a photo layer's exit so it is completely gone at frame f_end. geom (units, 1080 short side): cx, cy, w, h
    where the card is seen as it starts to leave, wu, hu, rot, side (-1 entered from the left, +1 from the right), pivot and radius for a fan. Returns the exit's
    first frame."""
    a = layer.setdefault("animate", {})
    ex = life_["exit"]
    exit_f = max(2, int(round(life_["exit_s"] * fps)))
    f0 = f_end - exit_f
    ease = life_.get("ease") or "inCubic"
    cx, cy, w, h = geom["cx"], geom["cy"], geom["w"], geom["h"]
    wu, hu = geom["wu"], geom["hu"]
    rot = _value_at(a.get("rot"), f0, layer.get("rotation", 0) or 0)
    side = -1 if geom.get("side", -1) < 0 else 1
    off = 60 + max(w, h) * 0.2                       # far enough that the shadow and the tilted corner are out too

    def move(prop, by, base=0.0, e=ease, scale=False):
        cur = _value_at(a.get(prop), f0, base)     # relative to where the card is now (a lifted card is already moved)
        _append(a, prop, [{"f": f0, "v": round(cur, 3)}, {"f": f_end, "v": round(cur * by if scale else cur + by, 3), "ease": e}])

    def fade(start=f0, e="linear"):
        _append(a, "opacity", [{"f": start, "v": 1}, {"f": f_end, "v": 0, "ease": e}])

    def gone():
        _append(a, "opacity", [{"f": f_end - 1, "v": 1}, {"f": f_end, "v": 0}])

    lean = 1 if rot >= 0 else -1
    if ex == "lift-away":
        move("cardY", -(cy + h / 2 + off))
        move("rot", 9 * lean, rot)
        gone()
    elif ex == "fall":
        move("cardY", hu - cy + h / 2 + off)
        move("rot", -7 * lean, rot)
        gone()
    elif ex in ("slide-back", "slide-through"):
        s = side if ex == "slide-back" else -side
        move("cardX", -(cx + w / 2 + off) if s < 0 else (wu - cx + w / 2 + off))
        move("rot", 5 * s, rot)
        gone()
    elif ex == "sink":
        move("cardY", 60, e="outCubic")
        fade(e="outCubic")
    elif ex == "peel":
        move("rot", 7 * lean, rot, "inOutCubic")
        move("cardScale", 1.05, 1.0, "inOutCubic", True)
        move("cardY", -36, 0.0, "inOutCubic")
        fade(f0 + exit_f // 3)
    elif ex == "fade-to-paper":
        move("cardScale", 0.985, 1.0, "inOutCubic", True)
        fade(f0 + int(exit_f * 0.55), "inCubic")      # the wash (written by the kit) covers the picture first
    elif ex == "recede":
        move("cardScale", 0.9, 1.0, "outCubic", True)
        fade(e="outCubic")
    elif ex in ("swing-back", "swing-out"):
        if not geom.get("pivot") or not geom.get("radius"):
            raise LifecycleError(f"{ex} needs a fan pivot and radius in geom")
        pv, R = geom["pivot"], geom["radius"]
        th = -48.0 if ex == "swing-back" else 48.0
        tx, ty = pv[0] + R * math.sin(math.radians(th)), pv[1] - R * math.cos(math.radians(th))
        move("cardX", tx - cx)
        move("cardY", ty - cy)
        move("rot", th - rot, rot)
        fade(f0 + exit_f // 2)
    elif ex == "fade":
        fade(e="inOutCubic")
    elif ex == "cut":
        gone()
        f0 = f_end - 1
    else:
        raise LifecycleError(f"unknown photo exit {ex!r} ({', '.join(PHOTO_EXITS)})")
    return f0


def choreograph_photos(entries, f_end, fps=30):
    """entries: [{layer, t (arrival seconds), life, geom, last?: bool}] of one graphic, all gone at f_end. Mirror and
    soft exits leave last-in first-out, pass-through first-in first-out; entries marked last (a focused card) leave
    after every other card. Returns [(entry, exit_start_f, gone_f)] in leaving order."""
    if not entries:
        return []
    lead = entries[0]["life"]
    rel = lead["relation"]
    rest = sorted([e for e in entries if not e.get("last")], key=lambda e: e["t"], reverse=(rel != "pass-through"))
    order = rest + [e for e in entries if e.get("last")]
    n = len(order)
    gap = int(round(photo_spread_s(lead, n) * fps / (n - 1))) if n > 1 else 0
    out = []
    for rank, e in enumerate(order):
        end_i = f_end - gap * (n - 1 - rank)
        e["layer"]["arrivedAt"] = e.get("arrived_f", 0)
        f0 = apply_photo_exit(e["layer"], e["life"], end_i, e["geom"], fps)
        e["layer"]["exitFrom"] = f0               # the audit's exit start (the renderer ignores both)
        out.append((e, f0, end_i))
    return out


def photo_variety(treatments):
    """treatments: [{id?, component, layout, entrance, exit, border, background}] in film order. Reports consecutive
    identical treatments and any treatment used by more than 40 % of the photo graphics (and at least three)."""
    keys = ("component", "layout", "entrance", "exit", "border", "background")

    def key(t):
        return tuple(str(t.get(k, "")) for k in keys)

    def name(kt):
        return " / ".join(v for v in kt if v)
    out = []
    n = len(treatments)
    counts = {}
    for t in treatments:
        counts[key(t)] = counts.get(key(t), 0) + 1
    for kt, c in sorted(counts.items(), key=lambda kv: -kv[1]):
        if n >= 3 and c >= 3 and c / n > 0.4:
            out.append({"kind": "repeated-treatment", "detail": f"{name(kt)} used by {c} of {n} photo graphics"})
    for i, (a, b) in enumerate(zip(treatments, treatments[1:])):
        if key(a) == key(b):
            out.append({"kind": "consecutive-treatment",
                        "detail": f"{a.get('id', i)} and {b.get('id', i + 1)} share one treatment ({name(key(a))})"})
    return out


def load_treatments(paths):
    """Photo treatments from JSON files: a list, {"photos": [...]}, or render manifests (their "treatment")."""
    out = []
    for p in paths:
        d = json.loads(Path(p).read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("treatment"), dict):
            out.append(dict(d["treatment"], id=d.get("name", Path(p).parent.name)))
        elif isinstance(d, dict) and isinstance(d.get("photos"), list):
            out += d["photos"]
        elif isinstance(d, list):
            out += d
        else:
            raise LifecycleError(f"{p}: neither a treatment list nor a render manifest with a treatment")
    return out


# ---------------------------------------------------------------- CLI
def _print(obj, as_json):
    if as_json:
        print(json.dumps(obj, indent=2, ensure_ascii=False))
        return
    if isinstance(obj, list):
        for x in obj:
            print(f"- {x.get('layer', '')}{' ' if x.get('layer') else ''}{x['kind']}: {x['detail']}")
        return
    for k, v in obj.items():
        print(f"{k}: {v}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("vocabulary")
    v.add_argument("--json", action="store_true")
    c = sub.add_parser("choose")
    c.add_argument("--enter", required=True)
    c.add_argument("--tone", default="neutral")
    c.add_argument("--role", default="title")
    c.add_argument("--index", type=int, default=0)
    c.add_argument("--words", type=int, default=0)
    c.add_argument("--hold-s", type=float)
    c.add_argument("--prefer")
    c.add_argument("--json", action="store_true")
    a = sub.add_parser("audit")
    a.add_argument("spec")
    a.add_argument("--json", action="store_true")
    w = sub.add_parser("variety")
    w.add_argument("plan", nargs="+", help="a plan JSON; with --photos, treatment lists or render manifest.json files")
    w.add_argument("--photos", action="store_true", help="check photo treatments instead of enter/exit pairs")
    w.add_argument("--json", action="store_true")
    ns = ap.parse_args(argv)
    try:
        if ns.cmd == "vocabulary":
            voc = {"entrances": ENTRANCES, "holds": HOLDS, "exits": {k: {"does": d, "relation": r} for k, (d, r) in EXITS.items()},
                   "photo_entrances": PHOTO_ENTRANCES,
                   "photo_exits": {k: {"does": d, "relation": r} for k, (d, r) in PHOTO_EXITS.items()},
                   "tones": {k: {"exit_s": t["exit_s"], "relations": t["relations"], "hold": t["hold"]} for k, t in TONES.items()}}
            if ns.json:
                _print(voc, True)
            else:
                for sec, items in voc.items():
                    print(f"{sec}:")
                    for k, d in items.items():
                        print(f"  {k:13} {d if isinstance(d, str) else json.dumps(d)}")
            return 0
        if ns.cmd == "choose":
            _print(choose(ns.enter, ns.tone, ns.role, ns.index, ns.words, ns.hold_s, ns.prefer), ns.json)
            return 0
        if ns.cmd == "audit":
            res = audit(json.loads(Path(ns.spec).read_text(encoding="utf-8")))
            _print(res, ns.json) if res else print("lifecycle: OK")
            return 2 if res else 0
        if ns.photos:
            res = photo_variety(load_treatments(ns.plan))
            _print(res, ns.json) if res else print("photo variety: OK")
            return 2 if res else 0
        plan = json.loads(Path(ns.plan[0]).read_text(encoding="utf-8"))
        res = variety(plan.get("graphics", plan) if isinstance(plan, dict) else plan)
        _print(res, ns.json) if res else print("variety: OK")
        return 2 if res else 0
    except (LifecycleError, OSError, json.JSONDecodeError) as e:
        print(f"motion_lifecycle: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
