#!/usr/bin/env python3
"""SPLICE87 style library: visual languages a film can adopt, adapt or combine, compiled into its art direction.

Standard library only. Styles live in references/creative-lab/styles/<id>.json; each one describes when it serves a
film, its visual, typographic, colour, motion, transition, map, photograph, footage and sound grammar, and an `art`
block of overrides in the motion kit's own style schema, so a chosen style becomes a real editing/art-direction.json
that the kit, the lifecycle, the map treatments and the sound plan already read.

  creative_styles.py list [--category C]                          one line per style
  creative_styles.py suggest --film-type travel [--tone calm] [--intent memory] [--has photos,maps,archive,footage]
                             [--limit 3] [--json]                  a short, reasoned menu (never a verdict); styles
                                                                   recent films used (creative_identity.py catalogue)
                                                                   rank lower
  creative_styles.py show ID [--facet typography] [--json]        one style, or one facet of it
  creative_styles.py compose --style ID [--borrow typography=art-deco,texture=risograph] [--family F] [--seed N]
                             [--palette-set N] [--name FILM] --out editing/art-direction.json
  creative_styles.py frames --style ID [--borrow ...] --out DIR [--vertical] [--photos a.jpg,b.jpg]
                                                                   style frames: title, lower third, photographs, map,
                                                                   rendered as stills and one contact sheet (macOS)
  creative_styles.py check                                         every style complete, provenance and overrides valid

STYLE FRAMES are the cheap test before a production commits to a look: four stills of the composed style in the
chosen orientation, with the film's own photographs when given (generated placeholders otherwise). Look at them,
adjust (--palette-set, --borrow, --family), and only then compose the art direction. A style with a signature "look"
(riso plates, a CRT glyph screen, a pixel framebuffer, a light table, a pop-up page) gets it rendered over its frames
(or over the photograph, for looks that apply to photos) by scripts/style_looks.py; the sheet shows the result.

COMPOSE starts from a motion-kit identity family (the style's own base, or --family), applies the style's overrides,
then each borrowed facet from another style, keeps type contrast readable (ink on ground at least 4.5:1), and records
the style, the borrowings and their provenance in the art direction. A film can therefore take Swiss typography with
riso texture and an archive photo treatment and arrive at its own language. The style history (motion_kit) still
refuses a look a previous film already used.

FACETS that can be borrowed: palette, typography, motion, texture, photos, maps, sound, layout (title, location and
marker grammar in the kit block).
"""
import argparse
import copy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
STYLES = ROOT / "references" / "creative-lab" / "styles"
sys.path.insert(0, str(ROOT / "scripts"))

FACETS = {"palette": ["palette"], "typography": ["type"], "motion": ["motion"], "texture": ["texture"],
          "photos": ["photo", "kit:photo_from", "kit:stack_layout"], "maps": ["map", "kit:marker", "kit:route_style"],
          "sound": ["sound"], "layout": ["kit:title_align", "kit:title_reveal", "kit:title_ornament", "kit:lower_third",
                                         "kit:location_style", "kit:title_sub_case"]}
REQUIRED = ("id", "name", "category", "summary", "suits", "avoid", "visual", "typography", "palette", "motion",
            "transitions", "maps", "photos", "footage", "sound", "formats", "backends", "params", "art", "provenance",
            "resources", "validation", "status")
STATUSES = ("working", "experimental", "reference")
TONES = ("calm", "nostalgic", "neutral", "energetic", "comedic", "tense")
FILM_TYPES = ("travel", "family", "music", "documentary", "reel", "other")


class StyleError(ValueError):
    pass


def load_all(folder=None):
    out = {}
    for p in sorted(Path(folder or STYLES).glob("*.json")):
        s = json.loads(p.read_text(encoding="utf-8"))
        out[s["id"]] = s
    return out


def get(styles, sid):
    if sid not in styles:
        raise StyleError(f"no style {sid!r} (creative_styles.py list)")
    return styles[sid]


def suggest(styles, film_type=None, tone=None, intent=None, has=(), limit=3, used=(), history=None):
    """history: catalogue entries of previous films (creative_identity); None reads the catalogue, [] ignores it."""
    has = set(has)
    out = []
    import creative_identity as ci
    r_ids, r_borrowed, r_grounds = ci.recent_styles(history=history)
    for s in styles.values():
        if s["status"] == "reference":
            continue
        suits = s["suits"]
        score, why = 0.0, []
        if film_type:
            if film_type in suits.get("film_types", []):
                score += 1.0
                why.append(f"suits {film_type} films")
            else:
                score -= 0.3
        if tone:
            if tone in suits.get("tones", []):
                score += 0.6
                why.append(f"{tone} tone")
            else:
                score -= 0.5
                why.append(f"not usually {tone}")
        if intent and intent in suits.get("intents", []):
            score += 0.4
            why.append(f"serves {intent}")
        need = set(s.get("needs", []))
        if need - has:
            score -= 1.0
            why.append(f"wants {', '.join(sorted(need - has))}")
        if s["id"] in used:
            score -= 0.8
            why.append("a previous film already used it")
        elif s["id"] in r_ids:
            score -= 0.8
            why.append("a recent film used it")
        elif s["id"] in r_borrowed:
            score -= 0.3
            why.append("a recent film borrowed from it")
        sets = [st.get("ground") for st in s["palette"].get("sets") or [] if st.get("ground")]
        if sets and r_grounds and all(any((ci.delta(g, rg) or 99) < ci.GROUND_REPEAT for rg in r_grounds) for g in sets):
            score -= 0.3
            why.append("its grounds repeat a recent film's")
        out.append({"id": s["id"], "score": round(score, 2), "name": s["name"], "why": why, "avoid": s["avoid"]})
    out.sort(key=lambda x: (-x["score"], x["id"]))
    return out[:limit]


def _deep(dst, src):
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _deep(dst[k], v)
        else:
            dst[k] = copy.deepcopy(v)


def _apply_facet(st, art, facet):
    for key in FACETS[facet]:
        if key.startswith("kit:"):
            k = key[4:]
            if k in art.get("kit", {}):
                st.setdefault("kit", {})[k] = copy.deepcopy(art["kit"][k])
        elif key in art:
            if isinstance(art[key], dict):
                st.setdefault(key, {})
                _deep(st[key], art[key])
            else:
                st[key] = copy.deepcopy(art[key])


def compose(styles, sid, borrow=None, family=None, seed=0, palette_set=0, film=None):
    import motion_kit as mk
    s = get(styles, sid)
    art = s["art"]
    st = mk.make_style(family or art["base_family"], seed=seed, film=film)
    for facet in FACETS:
        _apply_facet(st, art, facet)
    sets = s["palette"].get("sets") or []
    if sets:
        st["palette"].update(sets[palette_set % len(sets)])
    st["motion"]["tone"] = s["motion"]["tone"]
    if s["maps"].get("treatment"):
        st.setdefault("map", {})["treatment"] = s["maps"]["treatment"]
    borrowed = {}
    for facet, other in (borrow or {}).items():
        if facet not in FACETS:
            raise StyleError(f"cannot borrow {facet!r}: facets are {', '.join(FACETS)}")
        o = get(styles, other)
        _apply_facet(st, o["art"], facet)
        if facet == "palette" and o["palette"].get("sets"):
            st["palette"].update(o["palette"]["sets"][0])
        if facet == "motion":
            st["motion"]["tone"] = o["motion"]["tone"]
        if facet == "maps" and o["maps"].get("treatment"):
            st["map"]["treatment"] = o["maps"]["treatment"]
        borrowed[facet] = other
    pal = st["palette"]
    fixed = mk.ensure_contrast(pal["ink"], pal["ground"], 4.5)
    notes = []
    if fixed != pal["ink"]:
        notes.append(f"ink adjusted {pal['ink']} -> {fixed} for 4.5:1 on the ground")
        pal["ink"] = fixed
    st["style"] = {"id": sid, "name": s["name"], "borrowed": borrowed, "palette_set": palette_set,
                   "provenance": [s["provenance"]] + [get(styles, o)["provenance"] for o in borrowed.values()],
                   "transitions": s["transitions"], "sound_character": s["sound"].get("character"), "notes": notes}
    return st


FRAME_SET = [
    ("title", {"text": "A title in this style", "sub": "and its subtitle", "bg": "ground"}, 0.55),
    ("lower_third", {"name": "A person", "role": "how they relate to the story", "bg": "ground"}, 0.55),
    ("photo_stack", {"bg": "ground"}, 0.6),
    ("location", {"place": "A place", "meta": ["a date"], "bg": "ground"}, 0.55),
]


def _placeholder_photos(folder, n=3):
    import subprocess
    out = []
    for i, (c, w, h) in enumerate((("0x8a9a8b", 1600, 1067), ("0xb08a6a", 1067, 1600), ("0x6a7ab0", 1600, 1067))[:n]):
        p = Path(folder) / f"placeholder_{i}.jpg"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={c}:s={w}x{h}",
                        "-vf", "drawgrid=w=iw/8:h=ih/8:t=2:c=white@0.25", "-frames:v", "1", str(p)], check=True)
        out.append(str(p))
    return out


def frames(styles, sid, out_dir, borrow=None, vertical=False, photos=None, seed=0, palette_set=0):
    """Render the style frames; returns {stills: [...], sheet: path}."""
    import subprocess
    import motion_kit as mk
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    st = compose(styles, sid, borrow, seed=seed, palette_set=palette_set, film=f"style-frames-{sid}")
    style_path = out_dir / "art-direction.json"
    style_path.write_text(json.dumps(st, indent=1))
    pics = photos or _placeholder_photos(out_dir)
    size = (1080, 1920) if vertical else (1920, 1080)
    stills = []
    for comp, content, at in FRAME_SET:
        content = dict(content)
        if comp == "photo_stack":
            content["images"] = list(pics[:3])
            content["layout"] = st["kit"].get("stack_layout", "grid")
        cdir = out_dir / comp
        cdir.mkdir(parents=True, exist_ok=True)
        k = mk.build(comp, st, content, size, 30, cdir)
        spec = k.spec()
        sp = cdir / "spec.json"                          # assets resolve relative to the spec's folder
        sp.write_text(json.dumps(spec))
        frame = int(spec["frames"] * at)
        mk.run_renderer(sp, "--png", cdir, "--still", frame, size=size)
        png = cdir / f"still_{frame:04d}.png"
        dest = out_dir / f"{comp}.png"
        png.replace(dest)
        stills.append(str(dest))
    looks = []

    s_obj = get(styles, sid)
    if s_obj.get("look"):                                # the style's signature surface over the kit frames
        import style_looks
        look_id, params, pal, where = style_looks.for_style(s_obj, palette_set)
        for i, path in enumerate(list(stills)):
            comp = FRAME_SET[i][0]
            if where == "photos" and comp != "photo_stack":
                continue
            src = Path(path)
            if where == "photos":                        # a table or a page needs the photograph itself, at frame size
                src = out_dir / f"{comp}.photo.png"
                r = style_looks.run_ff(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(pics[0]), "-vf",
                                        f"scale={size[0]}:{size[1]}:force_original_aspect_ratio=increase,crop={size[0]}:{size[1]}",
                                        "-frames:v", "1", str(src)])
                if r.returncode:
                    raise style_looks.LookError(f"cannot fit {Path(pics[0]).name} to the frame: {r.stderr.decode(errors='replace')[-300:]}")
            dest = out_dir / f"{comp}.{look_id}.png"
            rec = style_looks.apply(look_id, src, dest, params, pal)
            looks.append({"component": comp, "still": str(dest), "look": look_id, "params": rec["params"]})
            stills[i] = str(dest)
    sheet = out_dir / "style-frames.jpg"
    inputs = sum([["-i", s] for s in stills], [])
    w = 640 if not vertical else 360
    graph = "".join(f"[{i}]scale={w}:-2[s{i}];" for i in range(len(stills))) + "".join(f"[s{i}]" for i in range(len(stills))) + \
        f"hstack={len(stills)}"
    subprocess.run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", graph, "-frames:v", "1", str(sheet)], check=True)
    return {"stills": stills, "sheet": str(sheet), "style": str(style_path), "looks": looks}


def missing_fonts(styles):
    """macOS only: font names in the art overrides that CoreText cannot find (the renderer would fall back)."""
    import platform
    import shutil
    import subprocess
    if platform.system() != "Darwin" or not shutil.which("swift"):
        return None
    names = sorted({v["font"] for s in styles.values() for v in s["art"].get("type", {}).values()
                    if isinstance(v, dict) and v.get("font")})
    code = ("import CoreText\nfor n in CommandLine.arguments.dropFirst() { let f = CTFontCreateWithName(n as CFString, 12, nil); "
            "if (CTFontCopyPostScriptName(f) as String) != n { print(n) } }\n")
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".swift", delete=False) as fh:
        fh.write(code)
    r = subprocess.run(["swift", fh.name, *names], capture_output=True, text=True)
    Path(fh.name).unlink(missing_ok=True)
    return [x for x in r.stdout.split() if x] if r.returncode == 0 else None


def check(styles):
    import motion_kit as mk
    probs = []
    fams = set(mk.FAMILIES)
    try:
        import map_treatments
        treatments = set(map_treatments.names())
    except Exception:                                   # noqa: BLE001  map treatments are optional here
        treatments = None
    for sid, s in styles.items():
        miss = [k for k in REQUIRED if k not in s]
        if miss:
            probs.append(f"{sid}: missing {', '.join(miss)}")
            continue
        if s["status"] not in STATUSES:
            probs.append(f"{sid}: status must be one of {', '.join(STATUSES)}")
        if s["art"].get("base_family") not in fams:
            probs.append(f"{sid}: art.base_family must be one of {', '.join(sorted(fams))}")
        if s["motion"].get("tone") not in TONES:
            probs.append(f"{sid}: motion.tone must be one of {', '.join(TONES)}")
        bad = [t for t in s["suits"].get("film_types", []) if t not in FILM_TYPES]
        if bad:
            probs.append(f"{sid}: unknown film types {bad}")
        t = s["maps"].get("treatment")
        if t and treatments is not None and t not in treatments:
            probs.append(f"{sid}: unknown map treatment {t!r}")
        pv = s["provenance"]
        if pv.get("kind") not in ("original", "adapted-mit"):
            probs.append(f"{sid}: provenance.kind must be original or adapted-mit (no CC BY-NC material)")
        if pv.get("kind") == "adapted-mit" and not (pv.get("source") and pv.get("commit") and pv.get("licence") == "MIT"):
            probs.append(f"{sid}: adapted material needs source, commit and licence MIT")
        for st in s["palette"].get("sets", []):
            if "ink" in st and "ground" in st and mk.contrast(st["ink"], st["ground"]) < 4.5:
                probs.append(f"{sid}: a palette set's ink on ground is under 4.5:1")
            if "muted" in st and "ground" in st and mk.contrast(st["muted"], st["ground"]) < 3.0:
                probs.append(f"{sid}: a palette set's muted (subtitles, notes) on ground is under 3:1")
            if "accent" in st and "ground" in st and mk.contrast(st["accent"], st["ground"]) < 3.0:
                probs.append(f"{sid}: a palette set's accent on ground is under 3:1 (stamps and rules in it would not read)")
        try:
            compose(styles, sid)
        except Exception as e:                           # noqa: BLE001  report, do not crash the check
            probs.append(f"{sid}: compose fails: {e}")
        if s.get("look"):
            import style_looks
            try:
                _, _, _, where = style_looks.for_style(s)
                if where not in ("frames", "photos"):
                    probs.append(f"{sid}: look.applies_to must be frames or photos")
            except (style_looks.LookError, KeyError) as e:
                probs.append(f"{sid}: look: {e}")
    return probs


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    li = sub.add_parser("list")
    li.add_argument("--category")
    sg = sub.add_parser("suggest")
    sg.add_argument("--film-type", choices=FILM_TYPES)
    sg.add_argument("--tone", choices=TONES)
    sg.add_argument("--intent")
    sg.add_argument("--has", default="")
    sg.add_argument("--used", default="")
    sg.add_argument("--limit", type=int, default=3)
    sg.add_argument("--json", action="store_true")
    sh = sub.add_parser("show")
    sh.add_argument("id")
    sh.add_argument("--facet")
    sh.add_argument("--json", action="store_true")
    co = sub.add_parser("compose")
    co.add_argument("--style", required=True)
    co.add_argument("--borrow", default="")
    co.add_argument("--family")
    co.add_argument("--seed", type=int, default=0)
    co.add_argument("--palette-set", type=int, default=0)
    co.add_argument("--name")
    co.add_argument("--out", required=True)
    co.add_argument("--allow-same", action="store_true")
    fr = sub.add_parser("frames")
    fr.add_argument("--style", required=True)
    fr.add_argument("--borrow", default="")
    fr.add_argument("--out", required=True)
    fr.add_argument("--vertical", action="store_true")
    fr.add_argument("--photos", default="")
    fr.add_argument("--palette-set", type=int, default=0)
    ck = sub.add_parser("check")
    ck.add_argument("--fonts", action="store_true", help="also check that every font exists (macOS)")
    ns = ap.parse_args(argv)
    try:
        styles = load_all()
        if ns.cmd == "list":
            for s in styles.values():
                if not ns.category or s["category"] == ns.category:
                    print(f"{s['id']:22} {s['status']:12} {s['category']:16} {s['summary']}")
            return 0
        if ns.cmd == "suggest":
            res = suggest(styles, ns.film_type, ns.tone, ns.intent, [h for h in ns.has.split(",") if h],
                          ns.limit, [u for u in ns.used.split(",") if u])
            if ns.json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
            else:
                for r in res:
                    print(f"{r['id']:22} {r['score']:5.2f}  {r['name']} — {'; '.join(r['why']) or 'general fit'}")
            return 0
        if ns.cmd == "show":
            s = get(styles, ns.id)
            obj = s if not ns.facet else s.get(ns.facet)
            if obj is None:
                raise StyleError(f"{ns.id} has no facet {ns.facet!r}")
            print(json.dumps(obj, indent=2, ensure_ascii=False))
            return 0
        if ns.cmd == "compose":
            borrow = dict(kv.split("=", 1) for kv in ns.borrow.split(",") if kv)
            st = compose(styles, ns.style, borrow, ns.family, ns.seed, ns.palette_set, ns.name)
            import motion_kit as mk
            try:
                mk.check_history(st, allow_same=ns.allow_same)
            except mk.KitError as e:
                raise StyleError(f"{e} (or vary --palette-set / --borrow)") from None
            out = Path(ns.out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(st, indent=1, ensure_ascii=False))
            print(f"art direction: {ns.style}" + (f" borrowing {borrow}" if borrow else "") + f" -> {out}")
            for n in st["style"]["notes"]:
                print(f"note: {n}")
            return 0
        if ns.cmd == "frames":
            borrow = dict(kv.split("=", 1) for kv in ns.borrow.split(",") if kv)
            res = frames(styles, ns.style, ns.out, borrow, ns.vertical, [p for p in ns.photos.split(",") if p],
                         palette_set=ns.palette_set)
            print(f"style frames: {res['sheet']}")
            return 0
        probs = check(styles)
        if getattr(ns, "fonts", False):
            miss = missing_fonts(styles)
            probs += [f"font not installed: {m}" for m in (miss or [])]
        for p in probs:
            print(f"- {p}")
        print(f"styles: {'OK' if not probs else f'{len(probs)} problem(s)'} ({len(styles)} styles)")
        return 2 if probs else 0
    except (StyleError, OSError, json.JSONDecodeError, KeyError) as e:
        print(f"creative_styles: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
