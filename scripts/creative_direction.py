#!/usr/bin/env python3
"""SPLICE87 creative-direction gate: a short, filled-in answer to "what is this film doing, and what is it not?".

Standard library only. The file is ROOT/editing/creative-direction.md (template:
assets/templates/creative-direction.md); the technique cards live in references/techniques/.

  creative_direction.py init    --project ROOT --film-type travel|family|music|documentary|reel|other [--narration yes|no]
  creative_direction.py suggest --film-type X [--has maps,photos,narration,archive,music,vertical]
  creative_direction.py check   --project ROOT [--json]       exit 0 "creative direction: READY", 2 with a list
  creative_direction.py record  --project ROOT --film NAME    append to FILM_EDITOR_HOME/style-history.jsonl (at delivery)
                                                              and the film's identity to identity-catalogue.jsonl

The gate checks that every section is present and non-empty ("none: <reason>" counts), that every chosen card ID
exists in INDEX.md and has a reason, that at least one ID is left out with a reason, that Musical identity has a
non-empty "Never:" line, and that editing/art-direction.json parses with family, palette, type and motion keys.
It also refuses a look already used by a different film (same style hash in style-history.jsonl) unless the file says
`Same look as <film>: approved by director`. When FILM_EDITOR_HOME/identity-catalogue.jsonl exists it also runs
creative_identity.check: a facet (ground, palette, type, motion, photos, maps, titles, style) repeating one of the last
five films fails unless the file says `Reuse <facet> from <film>: <reason>`; the problem carries the alternatives.

STYLE HASH. style_hash(style) is the one definition of "the same look": sha256 of the canonical JSON (sorted keys,
separators "," and ":", ensure_ascii False) of {"palette": ..., "type": ..., "map": ...} taken from the art-direction
JSON (an absent block is null). motion_kit.py (a sibling branch) must `import` this function, not re-implement it,
so that the gate and the kit can never disagree.

Suggestions are a menu for thinking, never a checklist: they are written as HTML comments, never as answers.
"""
import argparse
import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from splice_home import data_home  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "assets" / "templates" / "creative-direction.md"
FILM_TYPES = ["travel", "family", "music", "documentary", "reel", "other"]
SECTIONS = ["Intention", "Story spine", "Visual identity", "Musical identity", "Sound strategy",
            "Photography opportunities", "Motion-graphics opportunities", "Geography", "Historical context",
            "Editorial rhythm", "Opening", "Ending", "Platforms", "Techniques chosen", "Techniques left out"]
ART_KEYS = ["family", "palette", "type", "motion"]
ID_RE = re.compile(r"\b[A-Z]{2}\d+\b")
COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
NEVER_RE = re.compile(r"^\s*(?:[-*]\s*)?\**Never\**\s*:\**\s*(.+?)\s*$", re.I | re.M)

# film type -> technique tags that matter most
TYPE_TAGS = {
    "travel": ["travel", "establishing", "place", "ambience", "transition", "opening"],
    "family": ["family", "personal", "memory", "emotion", "photo", "no-narration"],
    "music": ["music", "rhythm", "structure", "montage", "motion"],
    "documentary": ["documentary", "archive", "history", "evidence", "structure", "discovery"],
    "reel": ["vertical", "reels", "shorts", "opening", "rhythm", "ending"],
    "other": ["opening", "ending", "structure", "rhythm", "identity"],
}
HAS_TAGS = {"maps": ["map"], "photos": ["photo"], "narration": ["narration", "documentary"],
            "archive": ["archive", "history"], "music": ["music"], "vertical": ["vertical"]}
SECTION_TAGS = {
    "Story spine": ["structure", "discovery", "chapters"],
    "Visual identity": ["identity", "typography", "colour"],
    "Musical identity": ["music"],
    "Sound strategy": ["sound", "ambience", "sfx"],
    "Photography opportunities": ["photo"],
    "Motion-graphics opportunities": ["motion"],
    "Geography": ["map"],
    "Historical context": ["history", "archive"],
    "Editorial rhythm": ["rhythm", "pacing"],
    "Opening": ["opening"],
    "Ending": ["ending"],
    "Platforms": ["vertical"],
}


def _search():
    spec = importlib.util.spec_from_file_location("technique_search", Path(__file__).with_name("technique_search.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def home():
    return data_home()


def style_hash(style):
    """sha256 of the canonical JSON of the palette, type and map blocks. motion_kit.py imports this."""
    blocks = {k: (style or {}).get(k) for k in ("palette", "type", "map")}
    blob = json.dumps(blocks, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# --- suggestions -------------------------------------------------------------

def suggest(film_type, has=(), limit=10):
    """8-12 cards (default 10) as [(id, name)], from tags, at most three per family file. A menu, not a checklist."""
    ts = _search()
    cards = ts.load_cards()
    has = {h.strip().lower() for h in has if h.strip()}
    want = list(TYPE_TAGS[film_type])
    for h in has:
        want += HAS_TAGS.get(h, [])
    ranked = []
    for i, c in enumerate(cards.values()):
        if c["file"] == "maps.md" and "maps" not in has and c["id"] != "MP1":
            continue
        if c["file"] == "photos.md" and "photos" not in has and film_type not in ("family",):
            continue
        if c["file"] == "vertical.md" and film_type != "reel" and "vertical" not in has:
            continue
        score = sum(1 for t in want if t in c["tags"])
        if "no-narration" in c["tags"] and "narration" in has:
            score -= 1
        if score > 0:
            ranked.append((-score, i, c))
    ranked.sort(key=lambda r: (r[0], r[1]))
    out, per = [], {}
    for _, _, c in ranked:
        if per.get(c["file"], 0) >= 3:
            continue
        per[c["file"]] = per.get(c["file"], 0) + 1
        out.append((c["id"], c["name"]))
        if len(out) >= limit:
            break
    return out


def _section_hint(ts_cards, tags, n=3):
    hits = [c for c in ts_cards.values() if any(t in c["tags"] for t in tags)][:n]
    return "<!-- cards to consider: " + "; ".join(f"{c['id']} {c['name']}" for c in hits) + " -->" if hits else ""


# --- init --------------------------------------------------------------------

def init(project, film_type, narration=None):
    project = Path(project)
    dest = project / "editing" / "creative-direction.md"
    if dest.exists():
        raise SystemExit(f"{dest} already exists; refusing to overwrite (edit it, or move it aside)")
    ts = _search()
    cards = ts.load_cards()
    text = TEMPLATE.read_text(encoding="utf-8")
    text = text.replace("{{FILM}}", project.name).replace("{{FILM_TYPE}}", film_type)
    text = text.replace("{{NARRATION}}", narration or "undecided")
    menu = suggest(film_type, has=["narration"] if narration == "yes" else [])
    menu_txt = "<!-- menu, not a checklist: " + "; ".join(f"{i} {n}" for i, n in menu) + " -->"
    for sec in SECTIONS:
        key = "{{SUGGEST_" + re.sub(r"[^A-Z]+", "_", sec.upper()).strip("_") + "}}"
        if sec == "Techniques chosen":
            hint = menu_txt
        elif sec in SECTION_TAGS:
            hint = _section_hint(cards, SECTION_TAGS[sec])
        else:
            hint = ""
        text = text.replace(key + "\n", hint + "\n" if hint else "")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text, encoding="utf-8")
    return dest


# --- check -------------------------------------------------------------------

def parse_sections(text):
    """{heading: body} for every `## ` section, HTML comments kept (strip them with COMMENT_RE)."""
    out, cur = {}, None
    for line in text.splitlines():
        if line.startswith("## "):
            cur = line[3:].strip()
            out[cur] = []
        elif cur is not None:
            out[cur].append(line)
    return {k: "\n".join(v) for k, v in out.items()}


def _id_lines(body):
    """[(id, reason)] for the card IDs in a section, comments removed. The reason is the rest of the line."""
    res = []
    for line in COMMENT_RE.sub("", body).splitlines():
        ids = ID_RE.findall(line)
        reason = ID_RE.sub("", line)
        reason = re.sub(r"[\s\-*:,;.()\[\]·/]+", " ", reason).strip()
        for i in ids:
            res.append((i, reason))
    return res


def load_history():
    path = home() / "style-history.jsonl"
    out = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


def check(project):
    """(problems, info). Problems are short, precise strings."""
    project = Path(project)
    problems, info = [], {}
    path = project / "editing" / "creative-direction.md"
    if not path.exists():
        return [f"missing {path} (run: creative_direction.py init --project ROOT --film-type TYPE)"], info
    text = path.read_text(encoding="utf-8")
    secs = parse_sections(text)
    ts = _search()
    index = ts.load_index()
    for s in SECTIONS:
        if s not in secs:
            problems.append(f"section missing: {s}")
        elif not COMMENT_RE.sub("", secs[s]).replace("- Never:", "").strip() and s not in ("Musical identity", "Techniques chosen", "Techniques left out"):
            problems.append(f"section empty: {s} (answer, or write \"none: <reason>\")")
    mus = COMMENT_RE.sub("", secs.get("Musical identity", ""))
    if "Musical identity" in secs:
        if not NEVER_RE.search(mus):
            problems.append('Musical identity: needs a non-empty "Never:" line')
        rest = NEVER_RE.sub("", mus).strip()
        if not rest:
            problems.append("section empty: Musical identity (instrumentation, tempo band, texture)")
    chosen = _id_lines(secs.get("Techniques chosen", ""))
    left = _id_lines(secs.get("Techniques left out", ""))
    if "Techniques chosen" in secs and not chosen:
        problems.append("Techniques chosen: list at least one card ID with a reason")
    for i, reason in chosen:
        if i not in index:
            problems.append(f"Techniques chosen: {i} is not in techniques/INDEX.md")
        elif not reason:
            problems.append(f"Techniques chosen: {i} has no reason")
    if "Techniques left out" in secs:
        if not left:
            problems.append("Techniques left out: list at least one card ID with a reason")
        for i, reason in left:
            if i not in index:
                problems.append(f"Techniques left out: {i} is not in techniques/INDEX.md")
            elif not reason:
                problems.append(f"Techniques left out: {i} has no reason")
    art = project / "editing" / "art-direction.json"
    style = None
    if not art.exists():
        problems.append("editing/art-direction.json is missing")
    else:
        try:
            style = json.loads(art.read_text(encoding="utf-8"))
            if not isinstance(style, dict):
                raise ValueError("not an object")
            miss = [k for k in ART_KEYS if k not in style]
            if miss:
                problems.append("editing/art-direction.json lacks key(s): " + ", ".join(miss))
        except ValueError as e:
            problems.append(f"editing/art-direction.json does not parse: {e}")
            style = None
    if isinstance(style, dict):
        h = style_hash(style)
        info["style_hash"] = h
        info["family"] = style.get("family")
        me = str(project.resolve())
        for e in load_history():
            if e.get("style_hash") == h and e.get("project") != me:
                film = str(e.get("film", "?"))
                ok = re.search(r"^[ \t]*(?:[-*+][ \t]+)?Same look as[ \t]+" + re.escape(film) + r"[ \t]*:[ \t]*approved by director",
                               text, re.I | re.M)
                if not ok:
                    problems.append(f"same look as \"{film}\" (style hash {h[:12]}): change the palette, type or map "
                                    f"blocks, or write `Same look as {film}: approved by director` in the file")
        try:
            problems += _identity(project, info)
        except Exception as e:                           # noqa: BLE001  unreadable media is a problem to report, not a traceback
            problems.append(f"identity: could not read the film's media ({type(e).__name__}: {e}); fix or remove the file, "
                            f"then run the check again")
    return problems, info


def _identity(project, info):
    """Near repeats of previous films, facet by facet (creative_identity.py), once a catalogue exists."""
    import creative_identity as ci
    if not ci.catalogue_path().is_file():
        return []
    rep = ci.check(project)
    info["identity"] = {k: {"verdict": v["verdict"], "film": v["film"], "approved": v["approved"]} for k, v in rep["facets"].items()}
    out = []
    for r in rep["repeats"]:
        tip = (rep["suggestions"].get(r["facet"]) or [""])[0]
        out.append(f"identity: {r['facet']} repeats \"{r['film']}\" ({r['evidence']}); change it"
                   + (f" (try {tip})" if tip else "") + f", or write `Reuse {r['facet']} from {r['film']}: <reason>`")
    return out


# --- record ------------------------------------------------------------------

def record(project, film):
    project = Path(project)
    art = project / "editing" / "art-direction.json"
    if not art.exists():
        raise SystemExit(f"{art} is missing; nothing to record")
    style = json.loads(art.read_text(encoding="utf-8"))
    entry = {"date": datetime.date.today().isoformat(), "project": str(project.resolve()), "film": film,
             "family": style.get("family"), "style_hash": style_hash(style)}
    path = home() / "style-history.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    import creative_identity as ci
    ci.record(project, film)             # first: when the media cannot be read nothing is written in either store
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init")
    p.add_argument("--project", required=True)
    p.add_argument("--film-type", required=True, choices=FILM_TYPES)
    p.add_argument("--narration", choices=["yes", "no"])
    p = sub.add_parser("suggest")
    p.add_argument("--film-type", required=True, choices=FILM_TYPES)
    p.add_argument("--has", default="", help="maps,photos,narration,archive,music,vertical")
    p = sub.add_parser("check")
    p.add_argument("--project", required=True)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("record")
    p.add_argument("--project", required=True)
    p.add_argument("--film", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "init":
        dest = init(a.project, a.film_type, a.narration)
        print(f"wrote {dest}\nfill it, add editing/art-direction.json, then: creative_direction.py check --project {a.project}")
        return 0
    if a.cmd == "suggest":
        has = [h for h in a.has.split(",") if h.strip()]
        bad = [h for h in has if h.strip() not in HAS_TAGS]
        if bad:
            ap.error("--has takes " + ",".join(HAS_TAGS))
        print("candidates (a menu, not a checklist; most films use a handful):")
        for i, n in suggest(a.film_type, has):
            print(f"  {i:<5}{n}")
        print("print one with: technique_search.py --ids ID")
        return 0
    if a.cmd == "check":
        problems, info = check(a.project)
        if a.json:
            print(json.dumps({"ready": not problems, "problems": problems, **info}, indent=2))
        elif problems:
            print("creative direction: NOT READY")
            for pr in problems:
                print(f"  - {pr}")
        else:
            print("creative direction: READY")
        return 2 if problems else 0
    if a.cmd == "record":
        print(json.dumps(record(a.project, a.film)))
        return 0


if __name__ == "__main__":
    sys.exit(main())
