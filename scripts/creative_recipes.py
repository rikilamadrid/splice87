#!/usr/bin/env python3
"""SPLICE87 creative recipes: find the few techniques a moment needs, without loading the whole library.

Standard library only. The index is references/creative-lab/recipes.json; each recipe points at its implementations
(kit components, Studio registry capabilities, technique cards, scripts), which keep their own documentation.

  creative_recipes.py list [--category C] [--status S]               one line per recipe
  creative_recipes.py find --intent memory [--tone nostalgic] [--has photos=8,video,place,dialogue]
                           [--format vertical] [--used ID,ID,...] [--limit 5] [--json]
  creative_recipes.py show ID [--json]                               one full record
  creative_recipes.py check                                          every reference resolves; fields and statuses valid
  creative_recipes.py study BRIEF.json                               experimental comparison or retain control

FIND. A recipe is offered only when its needs are met by --has (absent media is absent, never assumed), it fits the
intent, and it supports the format. Tone fit and status rank it; a recipe already in --used (this film's choices so
far, repeats allowed) loses 0.25 per use so the film does not lean on one device. A recipe whose status is planned or
reference is never offered as something to execute. The output is the short line; `show` the one you will use.

NEEDS tokens include photo, photos>=N, video, place, places>=N, subject, dialogue, music, archive, graphics,
occluder and designed-matte. "a|b" means either. --has takes the same names with optional counts (photos=8,
places=2). Photo/photos and place/places count the same media. For a foreground-object wipe, supply picture input
plus occluder for an isolated, tracked foreground or designed-matte for an authored moving matte.
"""
import argparse
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "references" / "creative-lab" / "recipes.json"
CATALOG = ROOT / "assets" / "studio" / "catalog"
REGISTRY = ROOT / "assets" / "studio" / "registry"
TECH_INDEX = ROOT / "references" / "techniques" / "INDEX.md"
STATUSES = ("verified", "working", "experimental", "reference", "planned")
STATUS_RANK = {"verified": 0.2, "working": 0.15, "experimental": 0.0}
REQUIRED = ("id", "category", "title", "purpose", "fit", "needs", "avoid", "source_conditions", "parameters", "routes",
            "implements", "formats", "resources", "limits", "licensing", "references", "validation", "status")
ALIASES = {"photos": "photo", "places": "place"}


class RecipeError(ValueError):
    pass


def load(path=None):
    data = json.loads(Path(path or INDEX).read_text(encoding="utf-8"))
    return data["recipes"]


def parse_has(text):
    has = {}
    for tok in [t.strip() for t in (text or "").split(",") if t.strip()]:
        m = re.fullmatch(r"([a-z-]+)(?:=(\d+))?", tok)
        if not m:
            raise RecipeError(f"--has token {tok!r} is not name or name=count")
        name = ALIASES.get(m.group(1), m.group(1))
        has[name] = max(has.get(name, 0), int(m.group(2)) if m.group(2) else 1)
    return has


def need_met(token, has):
    for alt in token.split("|"):
        m = re.fullmatch(r"([a-z-]+)(?:>=(\d+))?", alt.strip())
        if not m:
            raise RecipeError(f"bad needs token {token!r}")
        name = ALIASES.get(m.group(1), m.group(1))
        if has.get(name, 0) >= int(m.group(2) or 1):
            return True
    return False


def find(recipes, intent=None, tone=None, has=None, fmt=None, used=None, limit=5):
    has = has or {}
    used = used or []
    out = []
    for r in recipes:
        if r["status"] in ("planned", "reference"):
            continue
        if fmt and fmt not in r["formats"]:
            continue
        missing = [n for n in r["needs"] if not need_met(n, has)]
        if missing:
            continue
        intents, tones = r["fit"].get("intents", []), r["fit"].get("tones", [])
        if intent and intent not in intents:
            continue
        score = 1.0 if intent else 0.5
        why = [f"serves {intent}"] if intent else []
        if tone:
            if tone in tones:
                score += 0.3
                why.append(f"suits a {tone} film")
            else:
                score -= 0.4
                why.append(f"not usually {tone}")
        score += STATUS_RANK.get(r["status"], 0)
        n_used = used.count(r["id"])
        if n_used:
            score -= 0.25 * n_used
            why.append(f"already used {n_used}x in this film")
        if len(intents) >= 8:                         # general-purpose engines rank below specific devices
            score -= 0.2
        out.append({"id": r["id"], "score": round(score, 3), "title": r["title"], "status": r["status"],
                    "why": why, "avoid": r["avoid"]})
    out.sort(key=lambda x: (-x["score"], x["id"]))
    return out[:limit]


def _known_ids():
    ids = set()
    for p in CATALOG.glob("*.json"):
        d = json.loads(p.read_text(encoding="utf-8"))
        for e in d.get("entries", []) if isinstance(d, dict) else []:
            if isinstance(e, dict) and e.get("id"):
                ids.add(e["id"])
    for p in REGISTRY.glob("*.json"):
        e = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(e, dict) and e.get("id"):
            ids.add(e["id"])
    return ids


def registry_status():
    """Studio registry capability id -> its current status (the source of truth over any recipe prose)."""
    out = {}
    for p in REGISTRY.glob("*.json"):
        e = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(e, dict) and e.get("id"):
            out[e["id"]] = e.get("status", "?")
    return out


def _cards():
    return set(re.findall(r"^\| ([A-Z]{2}\d+) \|", TECH_INDEX.read_text(encoding="utf-8"), re.M))


def check(recipes):
    problems, seen = [], set()
    ids, cards = _known_ids(), _cards()
    for r in recipes:
        rid = r.get("id", "?")
        miss = [k for k in REQUIRED if k not in r]
        if miss:
            problems.append(f"{rid}: missing {', '.join(miss)}")
            continue
        if rid in seen:
            problems.append(f"{rid}: duplicate id")
        seen.add(rid)
        if r["status"] not in STATUSES:
            problems.append(f"{rid}: status {r['status']!r} not in {', '.join(STATUSES)}")
        if not r["purpose"].strip() or not r["validation"].strip():
            problems.append(f"{rid}: purpose and validation must say something")
        if r["status"] == "verified" and not re.match(r"\s*(?:[DPSVY](?:\s*[,/+]\s*[DPSVY])*\s*:|"
                                                     r"(?:production|native)[ -](?:used|verified|evidence))", r["validation"], re.I):
            problems.append(f"{rid}: verified needs native or production evidence in validation")
        for n in r["needs"]:
            try:
                need_met(n, {})
            except RecipeError as e:
                problems.append(f"{rid}: {e}")
        for ref in r["implements"]:
            if ref.startswith("card:"):
                if ref[5:] not in cards:
                    problems.append(f"{rid}: card {ref[5:]} is not in references/techniques/INDEX.md")
            elif ref.startswith("script:"):
                if not (ROOT / ref[7:]).is_file():
                    problems.append(f"{rid}: {ref[7:]} does not exist")
            elif ref not in ids:
                problems.append(f"{rid}: {ref} is neither a catalogue entry nor a registry capability")
        for ref in r["references"]:
            if not (ROOT / ref.split("#")[0]).is_file():
                problems.append(f"{rid}: reference {ref} does not exist")
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--index", help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)
    li = sub.add_parser("list")
    li.add_argument("--category")
    li.add_argument("--status")
    f = sub.add_parser("find")
    f.add_argument("--intent")
    f.add_argument("--tone")
    f.add_argument("--has", default="")
    f.add_argument("--format", dest="fmt", choices=["horizontal", "vertical"])
    f.add_argument("--used", default="")
    f.add_argument("--limit", type=int, default=5)
    f.add_argument("--json", action="store_true")
    s = sub.add_parser("show")
    s.add_argument("id")
    s.add_argument("--json", action="store_true")
    study = sub.add_parser("study", help="Film School experiment, compare one idea to a simpler control")
    study.add_argument("brief", help="one before/after question with intent and available evidence")
    sub.add_parser("check")
    ns = ap.parse_args(argv)
    try:
        recipes = load(ns.index)
        if ns.cmd == "study":
            import film_school
            proposal = film_school.study(json.loads(Path(ns.brief).read_text(encoding="utf-8")), recipes)
            print(json.dumps(proposal, indent=2, ensure_ascii=False))
            return 0 if proposal["decision"] == "compare-only" else 1
        if ns.cmd == "list":
            for r in recipes:
                if (ns.category and r["category"] != ns.category) or (ns.status and r["status"] != ns.status):
                    continue
                print(f"{r['id']:24} {r['status']:12} {r['category']:12} {r['title']}")
            return 0
        if ns.cmd == "find":
            res = find(recipes, ns.intent, ns.tone, parse_has(ns.has), ns.fmt,
                       [u for u in ns.used.split(",") if u], ns.limit)
            if ns.json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
            elif not res:
                print("no recipe fits: a plain, well-timed edit is the answer here")
            else:
                for x in res:
                    print(f"{x['id']:24} {x['score']:.2f} {x['status']:12} {x['title']} — {'; '.join(x['why'])}")
            return 0 if res else 1
        if ns.cmd == "show":
            r = next((r for r in recipes if r["id"] == ns.id), None)
            if r is None:
                raise RecipeError(f"no recipe {ns.id!r} (creative_recipes.py list)")
            live = registry_status()
            r = dict(r, implements_status={ref: live[ref] for ref in r["implements"] if ref in live})
            if ns.json:
                print(json.dumps(r, indent=2, ensure_ascii=False))
            else:
                if r["implements_status"]:
                    print("live status: " + ", ".join(f"{k} {v}" for k, v in r["implements_status"].items()))
                for k in REQUIRED:
                    v = r[k]
                    print(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}")
            return 0
        problems = check(recipes)
        for p in problems:
            print(f"- {p}")
        print(f"creative recipes: {'OK' if not problems else f'{len(problems)} problem(s)'} ({len(recipes)} recipes)")
        return 2 if problems else 0
    except (RecipeError, OSError, ValueError, KeyError) as e:
        print(f"creative_recipes: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
