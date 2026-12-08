#!/usr/bin/env python3
"""SPLICE87 creative identity across films: does this film look like the last ones, facet by facet?

Standard library only. The style hash (creative_direction.style_hash) refuses only an EXACT repeat of a whole look;
this compares a film's identity FINGERPRINT with the director's previous films, facet by facet, so a near repeat
(the same paper ground, the same push on every photograph, the same map look, the same title treatment) is caught
too, with the evidence and distinct alternatives.

  creative_identity.py fingerprint --project ROOT [--json]           the film's identity, as extracted
  creative_identity.py record   --project ROOT --film NAME           add it to the catalogue (approval / delivery)
  creative_identity.py backfill [--roots DIR ...] [--json]           read-only scan of previous productions
  creative_identity.py list     [--json]                             the catalogue, oldest first
  creative_identity.py check    --project ROOT [--window 5] [--strict] [--json]
                                                                     exit 2 on an unapproved repeat of a recent film
  creative_identity.py suggest  --project ROOT [--window 5] [--json] distinct alternatives for repeated facets

SOURCES (read, never written): ROOT/editing/art-direction.json, ROOT/graphics/*/manifest.json (photo treatments and
pushes, map treatments, graphic lifecycles), ROOT/editing/joins.json and graphics/*/transition.json (transitions), and
PIXELS for any tool (identity_pixels.py): frames sampled from the newest export per orientation and from rendered
graphics stills and movies (After Effects, Photoshop, HTML, the kit), at most 60 per film at 64 px wide, cached per
file in FILM_EDITOR_HOME/identity-pixels/. A film with only its exports is still fingerprinted.
CATALOGUE: FILM_EDITOR_HOME/identity-catalogue.jsonl, one fingerprint per film (private user data, never in the
repo). `record` replaces the film's earlier entry; `backfill` adds only films not yet catalogued (idempotent) from
the given roots, else the configured production roots (production_roots.py) and FILM_EDITOR_HOME/productions.json;
an unreadable production is skipped with a note.

FACETS: ground (colour, texture kind, paper), palette (roles, CIEDE2000), typography (display/label/editorial fonts,
case, tracking), motion (eases, tone, tempo, camera push), photos (frame, border, tilt, layouts, entrances, exits,
push per card), maps (treatment, base, labels, marker, route), titles (title reveal/ornament/alignment, lower third,
location stamp), transitions (non-cut joins), style (library id + borrowings), sound (palette, character); measured
(source "pixels"): pixel_ground (dominant grounds + grain), pixel_palette (k-means in Lab), pixel_cards (the most
repeated photo card on a ground). `Reuse ground|palette|photos from <film>` also covers the pixel facet.

VERDICTS per facet against the most similar catalogued film: repeat, close or distinct. Colour: a ground within
ΔE00 3 (indistinguishable on screen) with the same texture kind is a repeat, within 8 close; a palette whose roles
average under ΔE00 5 is a repeat, under 10 close. Categorical facets: the share of matching attributes, repeat at
0.8 (over at least three attributes), close at 0.6. A photo push that is the same on every card, as in two or more recent films, is a repeat habit.
Transitions and sound have a small vocabulary and are reported as close at most.
GATE: exit 2 when a facet repeats one of the last N films (--window, default 5) and editing/creative-direction.md
does not record it: `Reuse <facet> from <film>: <reason>` (per facet) or `Same look as <film>: approved by director`
(every facet). Close facets and in-film monotony (motion_lifecycle variety, photo treatment variety, one push on
every card, one ground + layout across the sampled graphic frames) are reported, with or without a catalogue;
--strict makes monotony fail too.
"""
import argparse
import contextlib
import datetime
import fcntl
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from splice_home import data_home  # noqa: E402

CATALOGUE = "identity-catalogue.jsonl"
WINDOW = 5
FACETS = ("ground", "palette", "typography", "motion", "photos", "maps", "titles", "transitions", "style", "sound",
          "pixel_ground", "pixel_palette", "pixel_cards")
PIXEL_BASE = {"pixel_ground": "ground", "pixel_palette": "palette", "pixel_cards": "photos"}   # a reuse of the base covers it
ALIASES = {"background": "ground", "paper": "ground", "colour": "palette", "color": "palette", "type": "typography",
           "fonts": "typography", "photo": "photos", "photographs": "photos", "map": "maps", "title": "titles",
           "lower-third": "titles", "transition": "transitions", "look": "style", "music": "sound"}
GROUND_REPEAT, GROUND_CLOSE = 3.0, 8.0          # ΔE00: ~2-3 is the limit of what a viewer separates on graded video
PALETTE_REPEAT, PALETTE_CLOSE = 5.0, 10.0       # mean ΔE00 over shared roles
CAT_REPEAT, CAT_CLOSE = 0.8, 0.6                # share of matching categorical attributes
MIN_ATTRS = 3                                   # fewer compared attributes than this is too thin for a repeat
CAPPED = {"transitions", "sound"}               # small vocabularies: close at most
PALETTE_ROLES = ("ground", "ink", "subject", "counter", "accent", "muted", "land", "water")
HEX = re.compile(r"^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$")
# An override is a whole line (a list bullet is fine): `Reuse <facet> from <film>: <reason>`. Prose that merely contains
# the words ("Do not reuse ...", "never Reuse ...") is not an approval. A film name may contain colons: it is matched
# against the catalogued names (approvals), and without them it ends at the first ": ".
REUSE_RE = re.compile(r"^[ \t]*(?:[-*+][ \t]+)?Reuse[ \t]+([\w-]+)[ \t]+from[ \t]+(\S.*)$", re.I | re.M)
SAME_RE = re.compile(r"^[ \t]*(?:[-*+][ \t]+)?Same look as[ \t]+(.+?)[ \t]*:[ \t]*approved by director[ \t.]*$", re.I | re.M)


# ---------------------------------------------------------------- colour (sRGB -> CIE Lab D65, CIEDE2000)

def _hex(h):
    if not isinstance(h, str) or not HEX.match(h.strip()):
        return None
    h = h.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return "#" + h.lower()


def lab(h):
    h = _hex(h)
    if not h:
        return None
    rgb = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = (0.2126729 * r + 0.7151522 * g + 0.0721750 * b)
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883
    f = [t ** (1 / 3) if t > 216 / 24389 else (24389 / 27 * t + 16) / 116 for t in (x, y, z)]
    return (116 * f[1] - 16, 500 * (f[0] - f[1]), 200 * (f[1] - f[2]))


def de2000(l1, l2):
    """CIEDE2000 colour difference between two Lab triples (Sharma, Wu, Dalal 2005)."""
    L1, a1, b1 = l1
    L2, a2, b2 = l2
    cb = (math.hypot(a1, b1) + math.hypot(a2, b2)) / 2
    g = 0.5 * (1 - math.sqrt(cb ** 7 / (cb ** 7 + 25 ** 7)))
    a1p, a2p = (1 + g) * a1, (1 + g) * a2
    c1p, c2p = math.hypot(a1p, b1), math.hypot(a2p, b2)
    h1p = math.degrees(math.atan2(b1, a1p)) % 360 if c1p else 0.0
    h2p = math.degrees(math.atan2(b2, a2p)) % 360 if c2p else 0.0
    dlp, dcp = L2 - L1, c2p - c1p
    dh = 0.0
    if c1p * c2p:
        dh = h2p - h1p
        dh = dh - 360 if dh > 180 else dh + 360 if dh < -180 else dh
    dhp = 2 * math.sqrt(c1p * c2p) * math.sin(math.radians(dh / 2))
    lbp, cbp = (L1 + L2) / 2, (c1p + c2p) / 2
    if not c1p * c2p:
        hbp = h1p + h2p
    elif abs(h1p - h2p) <= 180:
        hbp = (h1p + h2p) / 2
    else:
        hbp = (h1p + h2p + 360) / 2 if h1p + h2p < 360 else (h1p + h2p - 360) / 2
    t = (1 - 0.17 * math.cos(math.radians(hbp - 30)) + 0.24 * math.cos(math.radians(2 * hbp))
         + 0.32 * math.cos(math.radians(3 * hbp + 6)) - 0.20 * math.cos(math.radians(4 * hbp - 63)))
    dtheta = 30 * math.exp(-((hbp - 275) / 25) ** 2)
    rc = 2 * math.sqrt(cbp ** 7 / (cbp ** 7 + 25 ** 7))
    sl = 1 + 0.015 * (lbp - 50) ** 2 / math.sqrt(20 + (lbp - 50) ** 2)
    sc, sh = 1 + 0.045 * cbp, 1 + 0.015 * cbp * t
    rt = -math.sin(math.radians(2 * dtheta)) * rc
    return math.sqrt((dlp / sl) ** 2 + (dcp / sc) ** 2 + (dhp / sh) ** 2 + rt * (dcp / sc) * (dhp / sh))


def delta(h1, h2):
    a, b = lab(h1), lab(h2)
    return None if a is None or b is None else de2000(a, b)


# ---------------------------------------------------------------- fingerprint

def _read_json(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def _font(v):
    return v.get("font") if isinstance(v, dict) else v if isinstance(v, str) else None


def _counts(values):
    out = {}
    for v in values:
        if v not in (None, ""):
            out[str(v)] = out.get(str(v), 0) + 1
    return out


def _texture_kind(tex):
    if (tex.get("paper") or 0) > 0.05:
        return "paper"
    return "grain" if (tex.get("grain") or 0) > 0.05 else "flat"


def manifests(project):
    out = []
    for p in sorted(Path(project, "graphics").glob("*/manifest.json")):
        m = _read_json(p)
        if isinstance(m, dict) and m.get("component"):
            m.setdefault("name", p.parent.name)
            out.append(m)
    return out


def _transitions(project):
    project = Path(project)
    choices = []
    j = _read_json(project / "editing" / "joins.json")
    joins = j.get("joins", []) if isinstance(j, dict) else j if isinstance(j, list) else []
    for x in joins:
        if isinstance(x, dict):
            c = x.get("choice") or x.get("transition") or x.get("chosen")
            choices.append(c.get("choice") if isinstance(c, dict) else c)
    for p in sorted(project.glob("graphics/*/transition.json")):
        t = _read_json(p)
        if isinstance(t, dict) and t.get("method"):
            choices.append(t["method"])
    return _counts(c for c in choices if isinstance(c, str))


def fingerprint(project, film=None, pixels=True):
    """The film's identity facets: declared (art direction, render manifests, joins) and, with pixels, measured from
    its exports and rendered graphics (identity_pixels). None when there is nothing at all to read."""
    project = Path(project)
    art = _read_json(project / "editing" / "art-direction.json")
    has_art = isinstance(art, dict)
    art = art if has_art else {}
    d = lambda k: art.get(k) if isinstance(art.get(k), dict) else {}      # noqa: E731
    pal, tex, mo, ph, mp, kit, ty, snd, sty = (d("palette"), d("texture"), d("motion"), d("photo"), d("map"), d("kit"),
                                               d("type"), d("sound"), d("style"))
    ground = _hex(pal.get("ground") or pal.get("bg") or pal.get("background"))
    mans = manifests(project)
    photos = [m for m in mans if m["component"] in ("photo_card", "photo_stack") or isinstance(m.get("treatment"), dict)]
    treat = [m["treatment"] for m in photos if isinstance(m.get("treatment"), dict)]
    pushes = []
    for m in photos:
        c = m.get("content") if isinstance(m.get("content"), dict) else {}
        try:
            if c.get("push") is not None:
                pushes.append(round(float(c["push"]), 3))
            elif m["component"] == "photo_card":          # the kit's card default: style push, at least 6 %, at most 10 %
                pushes.append(round(min(0.10, max(0.06, float(mo.get("push") or 0.06))), 3))
        except (TypeError, ValueError):
            continue
    graphics = []
    for m in mans:
        groups = (m.get("lifecycle") or {}).get("graphic") or []
        lay = next((L for g in groups if isinstance(g, dict) for L in g.get("layers") or [] if L.get("enter")), None)
        if lay:
            graphics.append({"id": m["name"], "role": m["component"], "enter": lay.get("enter"), "exit": lay.get("exit")})
    maps_used = [((m.get("map_treatment") or {}).get("name")) for m in mans if m.get("map_treatment")]
    tfont = {r: _font(ty.get(r)) for r in ("display", "label", "editorial")}
    fp = {
        "ground": {"color": ground, "texture": _texture_kind(tex), "paper": tex.get("paper"), "grain": tex.get("grain")},
        "palette": {r: _hex(pal.get(r)) for r in PALETTE_ROLES if _hex(pal.get(r))} | ({"ground": ground} if ground else {}),
        "typography": {**{r: f for r, f in tfont.items() if f},
                       **{f"{r}_case": ty[r].get("case") for r in ("display", "label") if isinstance(ty.get(r), dict) and ty[r].get("case")},
                       **{f"{r}_tracking": ty[r].get("tracking") for r in ("display", "label")
                          if isinstance(ty.get(r), dict) and ty[r].get("tracking") is not None}},
        "motion": {k: mo.get(k) for k in ("enter", "exit", "settle", "tone", "tempo", "push", "step", "handheld", "ease")
                   if mo.get(k) is not None} | ({"camera": kit["camera"]} if kit.get("camera") else {}),
        "photos": {"frame": ph.get("frame"), "border": ph.get("border"), "tilt": ph.get("tilt"),
                   "stack_layout": kit.get("stack_layout"), "from": "+".join(kit["photo_from"]) if isinstance(kit.get("photo_from"), list) else None,
                   "layouts": _counts(t.get("layout") for t in treat), "entrances": _counts(t.get("entrance") for t in treat),
                   "exits": _counts(t.get("exit") for t in treat), "backgrounds": _counts(t.get("background") for t in treat),
                   "push": pushes},
        "maps": {"treatment": mp.get("treatment"), "base": mp.get("base"), "labels": mp.get("labels"),
                 "marker": kit.get("marker"), "route_style": kit.get("route_style"), "used": _counts(maps_used)},
        "titles": {k: kit.get(k) for k in ("title_align", "title_reveal", "title_ornament", "title_sub_case", "lower_third",
                                           "location_style") if kit.get(k) is not None},
        "transitions": _transitions(project),
        "style": {"id": sty.get("id"), "borrowed": sty.get("borrowed") or {}, "family": art.get("family"),
                  "palette_set": sty.get("palette_set")},
        "sound": {"palette": snd.get("palette"), "character": sty.get("sound_character")},
    }
    px = None
    if pixels:
        import identity_pixels
        px = identity_pixels.film_pixels(project)
    if not has_art and not mans and not px and not fp["transitions"]:
        return None
    fp["pixels"] = px
    import creative_direction as cd
    return {"version": 1, "film": film or art.get("film") or project.name, "project": str(project.resolve()),
            "production_id": production_id(art),
            "date": datetime.date.today().isoformat(), "style_hash": cd.style_hash(art) if has_art else None, "facets": fp,
            "declared": has_art, "graphics": graphics, "photo_treatments": treat}


# ---------------------------------------------------------------- catalogue

def catalogue_path():
    return data_home() / CATALOGUE


def load():
    p = catalogue_path()
    out = []
    if p.is_file():
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict) and isinstance(e.get("facets"), dict):
                out.append(e)
    return sorted(out, key=lambda e: str(e.get("date", "")))      # stable: insertion order within a day


def _write(entries):
    p = catalogue_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp", dir=str(p.parent))      # unique, same filesystem
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries))
        os.replace(tmp, p)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def _locked():
    """Exclusive flock on a sibling lock file: one read-modify-write of the catalogue at a time."""
    p = catalogue_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_name(p.name + ".lock"), "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def production_id(art):
    """A stable id the production carries in its art direction (`production_id`), if any."""
    v = art.get("production_id") if isinstance(art, dict) else None
    return v.strip() if isinstance(v, str) and v.strip() else None


def _same(e, film, project, pid=None):
    """The same production: by production id when both sides have one (a renamed or moved film is still itself),
    else by name or path (catalogue lines written before ids stay readable)."""
    if pid and e.get("production_id"):
        return e["production_id"] == pid
    return bool((film and str(e.get("film", "")).casefold() == str(film).casefold())
                or (project and e.get("project") == project))


def record(project, film):
    fp = fingerprint(project, film)
    if fp is None:
        raise SystemExit(f"{Path(project) / 'editing' / 'art-direction.json'} is missing or unreadable; nothing to record")
    fp["source"] = "record"
    with _locked():
        _write([e for e in load() if not _same(e, fp["film"], fp["project"], fp.get("production_id"))] + [fp])
    return fp


def _candidate_roots(roots=None):
    if roots:
        return [Path(r).expanduser() for r in roots], []
    out, notes = [], []
    try:
        import production_roots as pr
        out += [Path(r["path"]) for r in pr.roots()]
    except Exception as e:                               # noqa: BLE001  a broken config must not stop a read-only scan
        notes.append(f"production roots unavailable: {e}")
    idx = _read_json(data_home() / "productions.json")
    for rec in ((idx or {}).get("productions") or {}).values() if isinstance(idx, dict) else []:
        if isinstance(rec, dict) and rec.get("path"):
            out.append(Path(rec["path"]))
    return out, notes


def _is_production(p):
    """A folder with an art direction, or exports to sample (archived films may have nothing else)."""
    import identity_pixels
    return (p / "editing" / "art-direction.json").is_file() or bool(identity_pixels._videos(p / "exports"))


def _film_date(prod):
    """The art direction's date, else the newest export's (an archived film's only trace)."""
    import identity_pixels
    try:
        art = prod / "editing" / "art-direction.json"
        t = art.stat().st_mtime if art.is_file() else max(f.stat().st_mtime for f in identity_pixels._videos(prod / "exports"))
        return datetime.date.fromtimestamp(t).isoformat()
    except (OSError, ValueError):
        return None


def backfill(roots=None):
    """Catalogue previous productions without writing anything in them. Returns {added, skipped, notes}."""
    cands, notes = _candidate_roots(roots)
    with _locked():
        return _backfill(cands, notes)


def _backfill(cands, notes):
    entries = load()
    added, skipped, seen = [], [], set()
    for root in cands:
        try:
            prods = [root] if _is_production(root) else sorted(p for p in root.iterdir() if p.is_dir() and _is_production(p))
        except OSError as e:
            notes.append(f"{root}: unreadable ({e.strerror or e})")
            continue
        for prod in prods:
            key = str(prod.resolve())
            if key in seen:
                continue
            seen.add(key)
            pid = production_id(_read_json(prod / "editing" / "art-direction.json"))
            if any(_same(e, prod.name, key, pid) for e in entries):
                skipped.append(prod.name)
                continue
            try:
                fp = fingerprint(prod, prod.name)
            except Exception as e:                       # noqa: BLE001  one bad production never stops the scan
                fp, why = None, str(e)
            else:
                why = "nothing readable: art direction, manifests, exports"
            if fp is None:
                notes.append(f"{prod}: skipped ({why})")
                continue
            fp["date"] = _film_date(prod) or fp["date"]
            fp["source"] = "backfill"
            entries.append(fp)
            added.append(prod.name)
    if added:
        _write(sorted(entries, key=lambda e: str(e.get("date", ""))))
    return {"added": added, "skipped": skipped, "notes": notes}


# ---------------------------------------------------------------- comparison

def _cat_score(a, b, keys=None):
    keys = keys or sorted(set(a) | set(b))
    both = [k for k in keys if a.get(k) not in (None, "", {}, []) and b.get(k) not in (None, "", {}, [])]
    if not both:
        return None, [], 0
    same = [k for k in both if _eq(a[k], b[k])]
    return len(same) / len(both), same, len(both)


def _eq(x, y):
    if isinstance(x, (int, float)) and isinstance(y, (int, float)) and not isinstance(x, bool):
        return abs(x - y) <= max(0.1 * max(abs(x), abs(y)), 0.005)
    if isinstance(x, dict) and isinstance(y, dict):
        return _top(x) == _top(y)
    return x == y


def _top(counts):
    return max(sorted(counts), key=lambda k: counts[k]) if counts else None


def constant_push(pushes):
    return pushes[0] if len(pushes) >= 2 and len(set(pushes)) == 1 else None


def _dominant(px, min_share=0.15):
    gs = (px or {}).get("grounds") or []
    return [g for g in gs if g["share"] >= min_share] or gs[:1]


def compare_pixels(facet, a, b):
    """Pixel facets (identity_pixels) of this film against a catalogued film's; None when not comparable."""
    if not a or not b:
        return None
    if facet == "pixel_ground":
        best = None
        for ga in _dominant(a):
            for gb in _dominant(b):
                dE = delta(ga["color"], gb["color"])
                if dE is not None and (best is None or dE < best[0]):
                    best = (dE, ga, gb)
        if best is None:
            return None
        dE, ga, gb = best
        gra, grb = a.get("grain"), b.get("grain")
        same_grain = gra is None or grb is None or abs(gra - grb) <= max(1.5, 0.5 * max(gra, grb))
        verdict = "repeat" if dE < GROUND_REPEAT and same_grain else "close" if dE < GROUND_CLOSE else "distinct"
        grain = f", grain {gra} vs {grb}" if gra is not None and grb is not None else ""
        return (round(max(0.0, 1 - dE / (2 * GROUND_CLOSE)), 3), verdict,
                f"pixels: ground {ga['color']} in {ga['share']:.0%} of sampled frames vs {gb['color']} in {gb['share']:.0%} "
                f"(ΔE00 {dE:.1f}{grain})")
    if facet == "pixel_palette":
        pa, pb = a.get("palette") or [], b.get("palette") or []
        if len(pa) < 2 or len(pb) < 2:
            return None
        tot = sum(c["share"] for c in pa) or 1
        mean = sum(c["share"] * min(delta(c["color"], d["color"]) or 99 for d in pb) for c in pa) / tot
        verdict = "repeat" if mean < PALETTE_REPEAT else "close" if mean < PALETTE_CLOSE else "distinct"
        return (round(max(0.0, 1 - mean / (2 * PALETTE_CLOSE)), 3), verdict,
                f"pixels: palette {' '.join(c['color'] for c in pa[:4])} vs {' '.join(c['color'] for c in pb[:4])} "
                f"(weighted ΔE00 {mean:.1f})")
    ra, rb = a.get("repetition") or {}, b.get("repetition") or {}
    if not ra.get("card") or not rb.get("card") or ra.get("frames", 0) < 2 or rb.get("frames", 0) < 2:
        return None
    dE = delta(ra["ground"], rb["ground"])
    same_layout = all(abs(x - y) <= 0.1 for x, y in zip(ra["card"], rb["card"]))
    if dE is None:
        return None
    verdict = "repeat" if same_layout and dE < GROUND_REPEAT else "close" if same_layout and dE < GROUND_CLOSE or dE < GROUND_REPEAT else "distinct"
    return ((1.0 if verdict == "repeat" else 0.7 if verdict == "close" else 0.2), verdict,
            f"pixels: photo card at {_box(ra['card'])} on {ra['ground']} in {ra['frames']} of {ra['of']} frames vs "
            f"{_box(rb['card'])} on {rb['ground']} (ΔE00 {dE:.1f})")


def _box(c):
    return f"x{c[0]:.2f} y{c[1]:.2f} {c[2]:.2f}x{c[3]:.2f}"


def compare_facet(facet, a, b):
    """(score 0..1, verdict, evidence) of facet a (this film) against b (a catalogued film); None when not comparable."""
    if facet in PIXEL_BASE:
        return compare_pixels(facet, a, b)
    if facet == "ground":
        dE = delta(a.get("color"), b.get("color"))
        if dE is None:
            return None
        same_tex = a.get("texture") == b.get("texture")
        dp = abs((a.get("paper") or 0) - (b.get("paper") or 0))
        rep = dE < GROUND_REPEAT and same_tex and dp <= 0.15
        verdict = "repeat" if rep else "close" if dE < GROUND_CLOSE else "distinct"
        tex = lambda g: f"{g.get('texture')}" + (f" {g.get('paper')}" if g.get("texture") == "paper" else "")  # noqa: E731
        ev = f"ground {a['color']} {tex(a)} vs {b['color']} {tex(b)} (ΔE00 {dE:.1f})"
        return round(max(0.0, 1 - dE / (2 * GROUND_CLOSE)), 3), verdict, ev
    if facet == "palette":
        ds = {r: delta(a[r], b[r]) for r in a if r in b}
        ds = {r: v for r, v in ds.items() if v is not None}
        if len(ds) < 2:
            return None
        mean = sum(ds.values()) / len(ds)
        verdict = "repeat" if mean < PALETTE_REPEAT else "close" if mean < PALETTE_CLOSE else "distinct"
        near = ", ".join(f"{r} ΔE {v:.1f}" for r, v in sorted(ds.items(), key=lambda kv: kv[1])[:3])
        return round(max(0.0, 1 - mean / (2 * PALETTE_CLOSE)), 3), verdict, f"palette mean ΔE00 {mean:.1f} over {len(ds)} roles ({near})"
    if facet == "photos":
        keys = ["frame", "border", "tilt", "stack_layout", "from", "layouts", "entrances", "exits"]
        score, same, n = _cat_score(a, b, keys)
        ca, cb = constant_push(a.get("push") or []), constant_push(b.get("push") or [])
        if ca is not None and cb is not None and abs(ca - cb) <= 0.005:
            same = same + [f"push {ca:.0%} on every card"]
            score = 1.0 if score is None else min(1.0, score + 0.2)
            n = max(n, MIN_ATTRS)
        if score is None:
            return None
    elif facet == "style":
        if not a.get("id") or not b.get("id"):
            return None
        if a["id"] != b["id"]:
            return 0.0, "distinct", f"style {a['id']} vs {b['id']}"
        rep = (a.get("borrowed") or {}) == (b.get("borrowed") or {})
        return (1.0 if rep else 0.7), ("repeat" if rep else "close"), \
            f"style {a['id']}" + (f" borrowing {a['borrowed']}" if a.get("borrowed") else "") + (" (same borrowings)" if rep else "")
    elif facet == "transitions":
        ta = {k: v for k, v in a.items() if k != "cut"}
        tb = {k: v for k, v in b.items() if k != "cut"}
        if sum(ta.values()) < 2 or sum(tb.values()) < 2:
            return None
        dot = sum(ta.get(k, 0) * tb.get(k, 0) for k in ta)
        score = dot / (math.sqrt(sum(v * v for v in ta.values())) * math.sqrt(sum(v * v for v in tb.values())))
        same, n = sorted(set(ta) & set(tb)), MIN_ATTRS
    else:
        keys = {"maps": ["treatment", "base", "labels", "marker", "route_style", "used"]}.get(facet)
        score, same, n = _cat_score(a, b, keys)
        if score is None:
            return None
    verdict = "repeat" if score >= CAT_REPEAT else "close" if score >= CAT_CLOSE else "distinct"
    if (facet in CAPPED or n < MIN_ATTRS) and verdict == "repeat":
        verdict = "close"
    shown = [s if s.startswith("push ") else f"{s} {_show(a.get(s))}" for s in same][:6]
    return round(score, 3), verdict, (f"{facet}: same " + ", ".join(shown)) if shown else f"{facet}: nothing in common"


def _show(v):
    if isinstance(v, dict):
        return _top(v) or ""
    return str(v)


def approvals(project, names=()):
    """{(facet, film casefold)} from editing/creative-direction.md; ("*", film) for a whole approved look.
    `names` are the catalogued film names: a film whose name contains colons is matched whole (the longest name
    wins), else the name ends at the first ": " and a reason is required."""
    p = Path(project) / "editing" / "creative-direction.md"
    try:
        text = re.sub(r"<!--.*?-->", "", p.read_text(encoding="utf-8"), flags=re.S)
    except OSError:
        return set()
    out = set()
    known = sorted({str(n).strip().casefold() for n in names if str(n).strip()}, key=len, reverse=True)
    for facet, rest in REUSE_RE.findall(text):
        f = facet.lower()
        rest = rest.strip().strip("\"'`").casefold()
        film = next((n for n in known if rest.startswith(n + ":") and rest[len(n) + 1:].strip()), None)
        if film is None:
            m = re.match(r"(.+?)\s*:\s+(\S.*)$", rest) or re.match(r"([^:]+?)\s*:\s*(\S.*)$", rest)
            if not m:
                continue                                  # no reason: not an approval
            film = m.group(1).strip().strip("\"'`")
        out.add((ALIASES.get(f, f), film))
    for film in SAME_RE.findall(text):
        out.add(("*", film.strip().strip("\"'`").casefold()))
    return out


def monotony(fp):
    """In-film monotony: graphic enter/exit pairs, photo treatments, one push on every card."""
    import motion_lifecycle as life
    out = [dict(x, source="graphics") for x in life.variety(fp.get("graphics") or [])]
    out += [dict(x, source="photos") for x in life.photo_variety(fp.get("photo_treatments") or [])]
    pushes = (fp["facets"].get("photos") or {}).get("push") or []
    c = constant_push(pushes)
    if c is not None and len(pushes) >= 3:
        out.append({"kind": "same-push", "source": "photos", "detail": f"photo push {c:.0%} on every card ({len(pushes)} cards)"})
    r = (fp["facets"].get("pixels") or {}).get("repetition") or {}
    if r.get("frames", 0) >= 3 and r["frames"] >= 0.4 * r.get("of", 1):
        what = f"one inset photo card at {_box(r['card'])}" if r.get("card") else "one layout"
        out.append({"kind": "pixel-repetition", "source": "pixels",
                    "detail": f"{r['frames']} of {r['of']} sampled {r.get('scope', '')} frames share ground {r['ground']} and {what}"})
    return out


def check(project, window=WINDOW, history=None, film=None, pixels=True):
    """The identity report of a film against the catalogue (the same film excluded)."""
    project = Path(project)
    fp = fingerprint(project, film, pixels=pixels)
    if fp is None:
        return {"ok": True, "film": film or project.name, "facets": {}, "repeats": [], "monotony": [], "suggestions": {},
                "compared": [], "recent": [], "window": window,
                "note": "no art direction, render manifests, exports or rendered graphics: nothing to read"}
    hist = [e for e in (load() if history is None else history)
            if not _same(e, fp["film"], fp["project"], fp.get("production_id"))]
    recent = hist[-window:] if window > 0 else []
    recent_ids = {id(e) for e in recent}
    ok_reuse = approvals(project, [str(e.get("film", "")) for e in hist])
    facets = {}
    for facet in FACETS:
        best = None
        for e in hist:
            key = "pixels" if facet in PIXEL_BASE else facet
            r = compare_facet(facet, fp["facets"].get(key) or {}, (e.get("facets") or {}).get(key) or {})
            if r is None:
                continue
            ename = str(e.get("film", "?")).casefold()
            ok = any((f, ename) in ok_reuse for f in (facet, PIXEL_BASE.get(facet), "*"))
            # an unapproved recent repeat outranks everything: approving film A must never hide an identical repeat of B
            gate = r[1] == "repeat" and id(e) in recent_ids and not ok
            rank = (gate, {"repeat": 2, "close": 1, "distinct": 0}[r[1]], id(e) in recent_ids, r[0])
            if best is None or rank > best[0]:
                best = (rank, r, e)
        if best is None:
            continue
        (_, _, _, _), (score, verdict, ev), e = best
        name = str(e.get("film", "?"))
        approved = any((f, name.casefold()) in ok_reuse for f in (facet, PIXEL_BASE.get(facet), "*"))
        facets[facet] = {"verdict": verdict, "score": score, "film": name, "recent": id(e) in recent_ids,
                         "evidence": f"{ev}, like {name}" if verdict != "distinct" else f"{ev} (closest: {name})",
                         "approved": approved}
    # a habit shared by several recent films: the same push on every photo card
    mine = constant_push((fp["facets"].get("photos") or {}).get("push") or [])
    if mine is not None:
        same = [str(e.get("film")) for e in recent
                if (c := constant_push(((e.get("facets") or {}).get("photos") or {}).get("push") or [])) is not None and abs(c - mine) <= 0.005]
        if len(same) >= 2:
            f = facets.setdefault("photos", {"score": 1.0, "film": same[-1], "recent": True, "approved": False})
            f["verdict"] = "repeat"
            f["recent"] = True
            f["evidence"] = f"photo push {mine:.0%} on every card as in {len(same)} previous films ({', '.join(same)})"
            f["approved"] = all((("photos", s.casefold()) in ok_reuse or ("*", s.casefold()) in ok_reuse) for s in same)
    repeats = [dict(facet=k, **v) for k, v in facets.items() if v["verdict"] == "repeat" and v["recent"] and not v["approved"]]
    mono = monotony(fp)
    rep = {"film": fp["film"], "compared": [str(e.get("film")) for e in hist], "recent": [str(e.get("film")) for e in recent],
           "window": window, "facets": facets, "repeats": repeats, "monotony": mono,
           "ok": not repeats}
    rep["suggestions"] = suggest(fp, recent or hist, list(dict.fromkeys(
        PIXEL_BASE.get(k, k) for k, v in facets.items() if v["verdict"] in ("repeat", "close"))))
    return rep


# ---------------------------------------------------------------- suggestions

def _recent_values(hist, facet, key):
    out = set()
    for e in hist:
        v = ((e.get("facets") or {}).get(facet) or {}).get(key)
        if isinstance(v, dict):
            out |= set(v)
        elif v not in (None, ""):
            out.add(v)
    return out


def entry_grounds(e):
    """Declared ground and dominant pixel grounds of a catalogue entry."""
    f = e.get("facets") or {}
    out = [((f.get("ground") or {}).get("color"))] + [g["color"] for g in _dominant(f.get("pixels"))]
    return [g for g in out if g]


def palette_candidates(hist, styles=None):
    """Palette sets (style library and kit families) whose ground and roles are far from every film in hist."""
    import creative_styles as cs
    import motion_kit as mk
    styles = cs.load_all() if styles is None else styles
    pool = []
    for sid, s in styles.items():
        for i, st in enumerate(s["palette"].get("sets") or []):
            pool.append((f"creative_styles.py compose --style {sid} --palette-set {i}", f"{sid} set {i}", st))
    for fam, f in mk.FAMILIES.items():
        pool.append((f"motion_kit.py style --family {fam} --seed N", f"family {fam}", f["palette"]))
    out = []
    for cmd, label, st in pool:
        g = st.get("ground")
        dg = [delta(g, hg) for e in hist for hg in entry_grounds(e)]
        dg = [x for x in dg if x is not None]
        dp = []
        for e in hist:
            pe = (e.get("facets") or {}).get("palette") or {}
            ds = [delta(st.get(r), pe.get(r)) for r in PALETTE_ROLES if st.get(r) and pe.get(r)]
            ds = [x for x in ds if x is not None]
            if ds:
                dp.append(sum(ds) / len(ds))
        mg, mpal = (min(dg) if dg else 99.0), (min(dp) if dp else 99.0)
        if mg >= GROUND_CLOSE and mpal >= PALETTE_CLOSE:
            out.append({"label": label, "command": cmd, "ground": _hex(g), "min_ground_de": round(mg, 1), "min_palette_de": round(mpal, 1)})
    out.sort(key=lambda c: (-min(c["min_ground_de"], 40), c["label"]))
    return out


def _pick(vocab, used, n=3):
    return [v for v in vocab if v not in used][:n]


def suggest(fp, hist, facets):
    """{facet: [short actionable lines]} with alternatives distinct from the films in hist."""
    out = {}
    for facet in facets:
        lines = []
        if facet in ("ground", "palette"):
            for c in palette_candidates(hist)[:3]:
                lines.append(f"{c['label']}: ground {c['ground']} (ΔE00 ≥ {c['min_ground_de']} from recent grounds, "
                             f"palette ≥ {c['min_palette_de']}): {c['command']}")
            if facet == "ground":
                kinds = _recent_values(hist, "ground", "texture")
                alt = _pick(["flat", "grain", "paper"], kinds | {(fp["facets"].get("ground") or {}).get("texture")}, 1)
                if alt:
                    lines.append(f"texture: try a {alt[0]} ground (recent films used {', '.join(sorted(map(str, kinds)))})")
        elif facet == "typography":
            import motion_kit as mk
            used = _recent_values(hist, "typography", "display") | _recent_values(hist, "typography", "label")
            fonts = [f for opts in mk.FONT_OPTIONS.values() for f in opts["display"]]
            alt = _pick(list(dict.fromkeys(fonts)), used)
            if alt:
                lines.append(f"display font not used recently: {', '.join(alt)} (set type.display.font, or "
                             f"creative_styles.py compose --borrow typography=<style>)")
        elif facet == "motion":
            tones = ("calm", "nostalgic", "neutral", "energetic", "comedic", "tense")
            alt = _pick(tones, _recent_values(hist, "motion", "tone"), 2)
            tempo = (fp["facets"].get("motion") or {}).get("tempo")
            lines.append("motion: " + (f"a tone recent films did not use ({', '.join(alt)}); " if alt else "")
                         + (f"tempo {tempo} -> {round(tempo * 0.8, 2)} or {round(tempo * 1.25, 2)}; " if isinstance(tempo, (int, float)) else "")
                         + "or creative_styles.py compose --borrow motion=<style>")
        elif facet == "photos":
            used = _recent_values(hist, "photos", "layouts") | _recent_values(hist, "photos", "stack_layout")
            alt = _pick(["editorial", "split", "scrapbook", "polaroid-row", "grid", "strip", "fan", "pile"], used)
            if alt:
                lines.append(f"photo layouts not used recently: {', '.join(alt)} (photo_stack \"layout\")")
            frames = _pick(["none", "print", "polaroid"], _recent_values(hist, "photos", "frame"), 2)
            if frames:
                lines.append(f"photo frame: {' or '.join(frames)} (art-direction photo.frame)")
            ents = _pick(["develop", "tape", "slide", "fade-up", "drop"], _recent_values(hist, "photos", "entrances"), 2)
            if ents:
                lines.append(f"photo entrances not used recently: {', '.join(ents)} (content \"from\")")
            if constant_push((fp["facets"].get("photos") or {}).get("push") or []) is not None:
                lines.append("vary the push per card (content \"push\" 0.05-0.10), and let some photographs sit in a stack instead of a push")
        elif facet == "maps":
            try:
                import map_treatments as mt
                names = mt.names()
            except Exception:                            # noqa: BLE001
                names = []
            alt = _pick(names, _recent_values(hist, "maps", "treatment") | _recent_values(hist, "maps", "used"), 2)
            if alt:
                lines.append(f"map treatment not used recently: {', '.join(alt)} (art-direction map.treatment)")
            mk_ = _pick(["dot-ring", "pin", "crosshair", "badge"], _recent_values(hist, "maps", "marker"), 1)
            rs = _pick(["dashed", "solid", "solid-glow", "beads", "double"], _recent_values(hist, "maps", "route_style"), 1)
            if mk_ or rs:
                lines.append("map marks: " + ", ".join(([f"marker {mk_[0]}"] if mk_ else []) + ([f"route {rs[0]}"] if rs else [])))
        elif facet == "titles":
            rv = _pick(["mask-up", "tracking", "type", "stagger-words", "hand"], _recent_values(hist, "titles", "title_reveal"), 2)
            ls = _pick(["block", "inline-rule", "plate", "stamp"], _recent_values(hist, "titles", "location_style"), 2)
            orn = _pick(["none", "rule", "bar", "dots", "scribble", "double"], _recent_values(hist, "titles", "title_ornament"), 2)
            lines.append("titles: " + "; ".join(x for x in (f"reveal {'/'.join(rv)}" if rv else "", f"location {'/'.join(ls)}" if ls else "",
                                                             f"ornament {'/'.join(orn)}" if orn else "") if x) + " (art-direction kit)")
        elif facet == "style":
            import creative_styles as cs
            used = _recent_values(hist, "style", "id")
            res = cs.suggest(cs.load_all(), limit=10, used=tuple(used), history=[])
            alt = [r["id"] for r in res if r["id"] not in used][:3]
            if alt:
                lines.append(f"styles not used recently: {', '.join(alt)} (creative_styles.py frames --style ID)")
        elif facet == "transitions":
            lines.append("joins: let transition_select.py plan choose from each join's evidence; a cut wins unless a "
                         "transition is clearly better")
        elif facet == "sound":
            try:
                import sfx_cues
                pals = list(sfx_cues.PALETTES)
            except Exception:                            # noqa: BLE001
                pals = []
            alt = _pick(pals, _recent_values(hist, "sound", "palette"), 2)
            if alt:
                lines.append(f"sound palette not used recently: {', '.join(alt)} (art-direction sound.palette)")
        if lines:
            out[facet] = lines
    return out


def recent_styles(window=WINDOW, history=None):
    """(style ids, borrowed style ids, grounds) used by the last `window` catalogued films (creative_styles.suggest)."""
    hist = (load() if history is None else history)[-window:]
    ids, borrowed, grounds = set(), set(), []
    for e in hist:
        st = (e.get("facets") or {}).get("style") or {}
        if st.get("id"):
            ids.add(st["id"])
        borrowed |= set((st.get("borrowed") or {}).values())
        grounds += entry_grounds(e)
    return ids, borrowed, grounds


# ---------------------------------------------------------------- CLI

def _print_report(rep, strict=False):
    if rep.get("note"):
        print(f"creative identity: {rep['note']}")
        return
    if not rep["compared"]:
        print("creative identity: no previous film in the catalogue (creative_identity.py backfill); in-film checks only")
    for facet, f in rep["facets"].items():
        flag = " (approved reuse)" if f["approved"] and f["verdict"] == "repeat" else "" if f["recent"] else " (older film)"
        print(f"  {facet:<12} {f['verdict']:<9} {f['score']:.2f}  {f['evidence']}{flag}")
    for m in rep["monotony"]:
        print(f"  monotony     {m['kind']}: {m['detail']}")
    for facet, lines in rep["suggestions"].items():
        for ln in lines:
            print(f"  try ({facet}): {ln}")
    bad = rep["repeats"] or (strict and rep["monotony"])
    print("creative identity: " + ("REPEATS " + ", ".join(f"{r['facet']} ({r['film']})" for r in rep["repeats"])
                                   if rep["repeats"] else "MONOTONOUS" if bad else "DISTINCT"))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("fingerprint")
    p.add_argument("--project", required=True)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("record")
    p.add_argument("--project", required=True)
    p.add_argument("--film", required=True)
    p = sub.add_parser("backfill")
    p.add_argument("--roots", nargs="*")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("list")
    p.add_argument("--json", action="store_true")
    for name in ("check", "suggest"):
        p = sub.add_parser(name)
        p.add_argument("--project", required=True)
        p.add_argument("--film")
        p.add_argument("--window", type=int, default=WINDOW)
        p.add_argument("--strict", action="store_true", help="in-film monotony fails too")
        p.add_argument("--no-pixels", action="store_true", help="declared facets only (no frame sampling)")
        p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "fingerprint":
        fp = fingerprint(a.project)
        if fp is None:
            print("no editing/art-direction.json", file=sys.stderr)
            return 2
        print(json.dumps(fp, indent=2, ensure_ascii=False) if a.json else
              "\n".join(f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in fp["facets"].items()))
        return 0
    if a.cmd == "record":
        fp = record(a.project, a.film)
        print(f"recorded {fp['film']} in {catalogue_path()}")
        return 0
    if a.cmd == "backfill":
        res = backfill(a.roots)
        if a.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            print(f"backfill: {len(res['added'])} added, {len(res['skipped'])} already catalogued")
            for n in res["added"]:
                print(f"  + {n}")
            for n in res["notes"]:
                print(f"  note: {n}")
        return 0
    if a.cmd == "list":
        entries = load()
        if a.json:
            print(json.dumps(entries, indent=2, ensure_ascii=False))
        for e in entries if not a.json else []:
            st = (e["facets"].get("style") or {})
            g = (e["facets"].get("ground") or {})
            print(f"{e.get('date', '?')}  {e.get('film', '?'):<32} style {st.get('id') or st.get('family') or '-'}  "
                  f"ground {g.get('color') or '-'} {g.get('texture') or ''}")
        return 0
    rep = check(a.project, a.window, film=a.film, pixels=not a.no_pixels)
    if a.cmd == "suggest":
        print(json.dumps(rep["suggestions"], indent=2, ensure_ascii=False) if a.json else
              "\n".join(f"{k}: {ln}" for k, v in rep["suggestions"].items() for ln in v) or "nothing repeats: no suggestion needed")
        return 0
    if a.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        _print_report(rep, a.strict)
    return 2 if rep["repeats"] or (a.strict and rep["monotony"]) else 0


if __name__ == "__main__":
    sys.exit(main())
