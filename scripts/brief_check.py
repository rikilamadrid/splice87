#!/usr/bin/env python3
"""Creative brief compliance: does the cut do what the brief asked, given what the footage can support?

Technical QA can pass a film that fails its purpose (an omitted adventure, the wrong people, photographs standing in
for footage that exists). This checks the PLAN against the production's own BRIEF and its SOURCE EVIDENCE. There are
no universal quotas: every threshold is either the brief's own words or a comparison with what the sources hold.

    python3 scripts/brief_check.py check --brief BRIEF.json --plan PLAN.json [--inventory INVENTORY.json] [--json]
    python3 scripts/brief_check.py template

BRIEF (all keys optional; ask for what the film needs, nothing else is checked)
  chapters      [{id, title, required}]                         required narrative chapters
  protagonists  [{name, required, confirmed_by, reference}]     `confirmed_by` is the person who confirmed this
                                                                participant reference (a face or name match is a
                                                                proposal until someone confirms it)
  experiences   {include: [{id, label}], exclude: [id]}         adventures that must / must not be in the film
  media_types   {required: ["video", "photo", "ambient", ...]}
  moving_footage  true | {"tolerance": 0.15}                    prefer footage where footage exists
  geography     [{place, required, via: "any" | "map"}]
  authentic_audio  "required" | "where-available"
  variation     {axes: ["transition", "treatment"], max_run: 4} the brief's own tolerance for repetition
  features      [{id, required, techniques: ["MP5"]}]           motion graphics, sound design, animated map...

PLAN items carry optional tags: chapter, experience, people[], place, techniques[], features[], and any variation
axis (transition, treatment, ...). INVENTORY (the source evidence) lists sources: {src, kind: video|photo|audio,
seconds, has_audio, chapter, experience, people[], place, highlight}. Without an inventory, only the checks that
need no evidence run, and the report says which were skipped.

Ownership: this module validates and reports. Which technique to use, and how it looks, belongs to Creative Lab; a
technique ID is read from references/techniques/INDEX.md (never copied or extended here), and `features` ids are
opaque strings the plan's items declare.

Exit 0 (warnings allowed) or 2 (a failure).
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
GRAPHIC_ROLES = {"title", "caption", "lower-third", "lower_third", "graphic", "overlay", "label", "map", "route"}
AMBIENT_ROLES = {"ambient", "native", "sync", "nat", "atmos", "room-tone", "wildtrack"}
DESIGN_ROLES = ("sfx", "design", "foley", "riser", "whoosh", "impact", "hit", "stinger")
MAP_ROLES = {"map", "route"}
CHECK_FIELDS = ("chapters", "protagonists", "experiences", "media_types", "moving_footage", "geography",
                "authentic_audio", "variation", "features")
EDITORIAL_TAGS = frozenset({"chapter", "experience", "people", "place", "techniques", "features", "transition",
                            "treatment"})


def requirements(brief):
    """The structured requirements. Empty onboarding defaults do not require a separate plan."""
    fields = {key: brief[key] for key in CHECK_FIELDS if key in brief and brief[key] not in (None, [], {}, False, "")}
    if fields.get("experiences") == {"include": [], "exclude": []}:
        del fields["experiences"]
    return fields


def production_plan(production, inventory=None):
    """Read the default edit the independent hand-off will build, using its resolved timeline times."""
    import production_model as pm
    plan = {"video": [], "audio": []}
    media = {row["id"]: row for row in production.get("media", [])}
    with_audio = {row.get("src") for row in (inventory or {}).get("sources", []) if row.get("has_audio")}
    transitions = {row["to"]: row["type"] for row in production.get("transitions", [])}
    for row in pm.elements(production, "default"):
        element, section = row["element"], row["section"]
        item = {tag: element[tag] for tag in EDITORIAL_TAGS if tag in element}
        start = element.get("start") or 0
        item.update(t0=start, t1=start + (element.get("duration") or 0))
        if section == "clips":
            asset = media[element["media"]]
            kind = asset["kind"]
            item.update(src=asset["file"], kind="clip" if kind == "video" else "still")
            if element.get("role"):
                item["role"] = element["role"]
            if row["id"] in transitions:
                item["transition"] = transitions[row["id"]]
            plan["audio" if kind == "audio" else "video"].append(item)
            if asset["file"] in with_audio and pm.clip_sound(element, kind):
                plan["audio"].append({"src": asset["file"], "role": "sync"})
        elif section in ("titles", "shapes", "maps"):
            role = {"titles": "title", "shapes": "graphic", "maps": "map"}[section]
            plan["video"].append(dict(item, kind="mov", role=element.get("role") or role))
        elif section in ("sfx", "music"):
            plan["audio"].append(dict(item, src=media[element["media"]]["file"], role=element.get("role") or section))
    return plan


def f(code, severity, message, **extra):
    return dict(code=code, severity=severity, message=message, **extra)


def as_list(v):
    return v if isinstance(v, list) else [] if v is None else [v]


def technique_ids():
    """IDs from the technique index, read-only. None when the index cannot be read (then IDs are not judged)."""
    try:
        import technique_search
        return set(technique_search.load_index())
    except Exception:
        return None


def seconds(item):
    return max(0.0, float(item.get("t1", 0)) - float(item.get("t0", 0)))


def classify(item, kind_of=None):
    """'video' | 'photo' | 'graphic' for a plan video item."""
    if item.get("kind") == "mov" or item.get("role") in GRAPHIC_ROLES:
        return "graphic"
    src_kind = (kind_of or {}).get(item.get("src"))
    if item.get("kind") == "clip":
        return "photo" if src_kind == "photo" else "video"
    src_kind = (kind_of or {}).get(item.get("src"))
    return "video" if src_kind == "video" else "photo"


def check(brief, plan, inventory=None):
    out, skipped = [], []
    sources = {s.get("src"): s for s in (inventory or {}).get("sources", []) if isinstance(s, dict)}
    kind_of = {k: v.get("kind") for k, v in sources.items()}
    vids = [i for i in plan.get("video", []) if isinstance(i, dict)]
    auds = [i for i in plan.get("audio", []) if isinstance(i, dict)]
    shown = [i for i in vids if classify(i, kind_of) != "graphic"]
    cls = {id(i): classify(i, kind_of) for i in vids}
    tagged = lambda key: {v for i in vids + auds for v in as_list(i.get(key))}           # noqa: E731
    evidence = bool(sources)

    # chapters
    present = tagged("chapter")
    for ch in brief.get("chapters") or []:
        if ch.get("required", True) and ch["id"] not in present:
            has = [s for s in sources.values() if s.get("chapter") == ch["id"]]
            out.append(f("chapter-missing", "fail", f"required chapter {ch['id']!r} ({ch.get('title', '')}) has no item "
                         f"in the plan" + (f"; the sources hold {len(has)} file(s) for it" if has else "")))
    if brief.get("chapters") and not present:
        out.append(f("chapters-untagged", "warn", "no plan item carries a `chapter` tag, so chapters cannot be judged"))

    # protagonists and participant references
    seen_people = tagged("people")
    for p in brief.get("protagonists") or []:
        name = p["name"]
        if not (p.get("confirmed_by") or "").strip():
            out.append(f("participant-unconfirmed", "fail" if p.get("required", True) else "warn",
                         f"{name}: the participant reference is not confirmed by the user (confirmed_by); a "
                         "recognition match is a proposal, not an identity"))
        if p.get("required", True) and name not in seen_people:
            out.append(f("protagonist-missing", "fail", f"requested protagonist {name!r} does not appear in the plan"
                         + ("" if not evidence else
                            f" (the sources show them in {sum(1 for s in sources.values() if name in as_list(s.get('people')))} file(s))")))
    if brief.get("protagonists") and not seen_people:
        out.append(f("people-untagged", "warn", "no plan item carries a `people` tag, so protagonists cannot be judged"))

    # included / excluded experiences, and available highlights nobody asked about
    exp = brief.get("experiences") or {}
    used = tagged("experience")
    for e in exp.get("include") or []:
        if e["id"] in used:
            continue
        has = [s for s in sources.values() if s.get("experience") == e["id"]]
        if has or not evidence:
            out.append(f("experience-missing", "fail", f"required experience {e['id']!r} ({e.get('label', '')}) is not in "
                         "the plan" + (f"; the sources hold {len(has)} file(s) for it" if has else "")))
        else:
            out.append(f("experience-no-sources", "warn", f"required experience {e['id']!r} has no source material: the "
                         "director must supply it or drop it from the brief"))
    for e in exp.get("exclude") or []:
        if e in used:
            out.append(f("experience-excluded-present", "fail", f"experience {e!r} was excluded by the brief but is in the plan"))
    wanted = {e["id"] for e in exp.get("include") or []}
    for e in sorted({s.get("experience") for s in sources.values() if s.get("highlight")} - used - wanted
                    - set(exp.get("exclude") or []) - {None}):
        out.append(f("highlight-unused", "warn", f"the sources mark experience {e!r} as a highlight; the plan does not "
                     "use it and the brief neither asks for nor excludes it"))

    # media types
    kinds = {classify(i, kind_of) for i in vids}
    if any(i.get("role") in AMBIENT_ROLES for i in auds):
        kinds.add("ambient")
    for need in (brief.get("media_types") or {}).get("required") or []:
        if need not in kinds:
            out.append(f("media-type-missing", "fail", f"the brief requires {need!r} but the plan has none ({', '.join(sorted(kinds)) or 'nothing'})"))

    # moving footage, and dependence on stills: measured against what the sources can supply
    mf = brief.get("moving_footage")
    if mf and evidence:
        tol = mf.get("tolerance", 0.15) if isinstance(mf, dict) else 0.15
        by_group = {}
        for key in ("chapter", "experience"):
            for s in sources.values():
                g = s.get(key)
                if g is not None:
                    row = by_group.setdefault((key, g), {})
                    row[s.get("kind", "photo")] = row.get(s.get("kind", "photo"), 0.0) + float(s.get("seconds") or 0)
        for (key, g), have in sorted(by_group.items()):
            mine = [i for i in shown if g in as_list(i.get(key))]
            if have.get("video", 0) > 0 and mine and not any(classify(i, kind_of) == "video" for i in mine):
                out.append(f("moving-footage-unused", "fail", f"{key} {g!r} is told with photographs only; the sources "
                             f"hold {have['video']:.0f}s of footage for it"))
        # dependence on stills is judged against what exists: are photographs used more fully than the footage is?
        used_src = {i.get("src") for i in shown}
        rate = {}
        for k in ("video", "photo"):
            have = [x for x, s in sources.items() if s.get("kind") == k]
            if have:
                rate[k] = sum(1 for x in have if x in used_src) / len(have)
        if len(rate) == 2 and rate["photo"] > rate["video"] + tol:
            out.append(f("static-dependence", "fail", f"{rate['photo']:.0%} of the available photographs are used but "
                         f"only {rate['video']:.0%} of the available footage (tolerance {tol:.0%}): footage exists and "
                         "is not being used"))
    elif mf:
        skipped.append("moving-footage (no inventory)")

    # geography
    for g in brief.get("geography") or []:
        if not g.get("required", True):
            continue
        place, via = g["place"], g.get("via", "any")
        mine = [i for i in vids if place in as_list(i.get("place"))]
        if not mine:
            out.append(f("geography-missing", "fail", f"required place {place!r} is not in the plan"))
        elif via == "map" and not any(i.get("role") in MAP_ROLES or "map" in " ".join(as_list(i.get("features")))
                                      for i in mine):
            out.append(f("geography-not-mapped", "fail", f"{place!r} is in the plan but never shown on a map or route"))

    # authentic audio
    aa = brief.get("authentic_audio")
    if aa and evidence:
        with_audio = {k for k, s in sources.items() if (s.get("kind") == "video" and s.get("has_audio"))
                      or s.get("kind") == "audio"}
        used_native = {i.get("src") for i in auds if i.get("role") in AMBIENT_ROLES
                       or (i.get("src") in with_audio and i.get("role") not in ("music", "song", "score"))}
        shown_audio = {i.get("src") for i in shown if i.get("src") in with_audio}
        if not with_audio:
            out.append(f("authentic-audio-unavailable", "fail" if aa == "required" else "warn",
                         "no source carries usable sound of its own: say so to the director; do not replace it silently"))
        elif not (used_native & with_audio):
            out.append(f("authentic-audio-unused", "fail", f"{len(shown_audio)} shown clip(s) have their own sound and "
                         "the plan uses none of it"))
        for i in auds:
            if i.get("role") in AMBIENT_ROLES and i.get("src") in sources and i.get("src") not in with_audio:
                out.append(f("authentic-audio-claimed", "fail", f"{i['src']} is used as authentic sound but the file "
                             "has no audio"))
    elif aa:
        skipped.append("authentic-audio (no inventory)")

    # variation: the brief's own tolerance
    var = brief.get("variation") or {}
    for axis in var.get("axes") or []:
        run, last, longest = 0, object(), 0
        order = sorted((i for i in vids if cls[id(i)] != "graphic"), key=lambda i: float(i.get("t0", 0)))
        if not any(i.get(axis) is not None for i in order):
            out.append(f("variation-untagged", "warn", f"no plan item carries {axis!r}: variation cannot be judged"))
            continue
        for i in order:
            value = i.get(axis)
            run = run + 1 if value is not None and value == last else 1
            last = value
            longest = max(longest, run)
        if var.get("max_run") and longest > var["max_run"]:
            out.append(f("variation-low", "fail", f"{axis}: the same value repeats {longest} times in a row "
                         f"(the brief allows {var['max_run']})"))

    # requested features: evidence in the plan, never a registry of ours
    known = technique_ids()
    declared = tagged("features")
    used_tech = tagged("techniques")
    for t in sorted(used_tech):
        if known is not None and t not in known:
            out.append(f("technique-unknown", "warn", f"technique {t!r} is not in references/techniques/INDEX.md "
                         "(owned by Creative Lab)"))
    for feat in brief.get("features") or []:
        fid = feat["id"]
        have = fid in declared or bool(set(feat.get("techniques") or []) & used_tech) or {
            "motion-graphics": any(cls[id(i)] == "graphic" and i.get("role") not in MAP_ROLES for i in vids),
            "sound-design": any(any(w in str(i.get("role", "")).lower() for w in DESIGN_ROLES) for i in auds),
            "animated-map": any(i.get("role") in MAP_ROLES for i in vids),
        }.get(fid, False)
        if feat.get("required", True) and not have:
            out.append(f("feature-missing", "fail", f"requested feature {fid!r} has no evidence in the plan "
                         f"(an item declaring it in `features`" + (f" or one of its techniques {feat['techniques']}" if feat.get("techniques") else "") + ")"))
    return dict(ok=not any(x["severity"] == "fail" for x in out), findings=out, skipped=skipped,
                evidence="inventory" if evidence else "none")


def template():
    return {"chapters": [{"id": "ch1", "title": "Arrival", "required": True}],
            "protagonists": [{"name": "Name", "required": True, "confirmed_by": "", "reference": ""}],
            "experiences": {"include": [{"id": "exp1", "label": "A named adventure"}], "exclude": []},
            "media_types": {"required": ["video", "photo"]}, "moving_footage": True,
            "geography": [{"place": "Place", "required": True, "via": "any"}],
            "authentic_audio": "where-available", "variation": {"axes": ["transition"], "max_run": 4},
            "features": [{"id": "animated-map", "required": False}]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--brief", required=True)
    c.add_argument("--plan", required=True)
    c.add_argument("--inventory")
    c.add_argument("--json", action="store_true")
    sub.add_parser("template")
    a = ap.parse_args(argv)
    if a.cmd == "template":
        print(json.dumps(template(), indent=1))
        return 0
    rep = check(json.loads(Path(a.brief).read_text()), json.loads(Path(a.plan).read_text()),
                json.loads(Path(a.inventory).read_text()) if a.inventory else None)
    if a.json:
        print(json.dumps(rep, indent=1))
    else:
        for x in rep["findings"]:
            print(f"{x['severity'].upper():4} {x['code']}: {x['message']}")
        for s in rep["skipped"]:
            print(f"SKIP {s}")
        print("brief compliance: " + ("passed" if rep["ok"] else "FAILED")
              + f" ({sum(1 for x in rep['findings'] if x['severity'] == 'fail')} failure(s), "
                f"{sum(1 for x in rep['findings'] if x['severity'] == 'warn')} warning(s); evidence: {rep['evidence']})")
    return 0 if rep["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
