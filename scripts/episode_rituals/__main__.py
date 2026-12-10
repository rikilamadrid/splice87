"""Episode ritual templates · command line.

  python -m episode_rituals check   --template opening --params p.json [--cues c.json]
  python -m episode_rituals preview --template opening|overlap_resolution|board_to_world|archive|findings|credits --sans S.ttf --serif F.ttf
                                    [--serif-italic I.ttf] [--params p.json] [--cues c.json]
                                    --out preview.mp4 [--alpha preview.mov] [--scale 0.5]
  python -m episode_rituals timings --template opening [--params p.json] [--cues c.json]

`check` and `timings` need only the standard library for parameter validation and cue arithmetic when the
template does not load fonts; `preview` needs skia-python, numpy and ffmpeg. Previews use neutral placeholder
art and colours — productions pass their own palettes, texts, shapes and art callbacks from private scripts.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

NEUTRAL = {"left": "#8FA3C7", "right": "#E3A57E", "gold": "#F4C95D", "spark": "#2C2A35",
           "highlight": "#FFFFFF", "bg": "#F4F1EA", "ink": "#25232A", "paper": "#F2EEE6"}


def _load(path):
    return json.loads(Path(path).read_text(encoding="utf-8")) if path else {}


def build(name, params, cues, fonts):
    from . import raster as R
    p = dict(params)
    p.setdefault("fonts", fonts)
    p.setdefault("palette", NEUTRAL)
    if name == "opening":
        from .opening import Opening
        p.setdefault("title", {"kicker": "THE SERIES", "name": "TITLE", "tagline": "A short tagline."})
        return Opening(p, cues)
    if name == "overlap_resolution":
        from .overlap_resolution import OverlapResolution
        p.setdefault("ground", "#3E4A6B")
        p.setdefault("stations", [{"year": "1900", "text": "a first clue", "ref": 1},
                                  {"year": "1950", "text": "a second clue", "ref": 2},
                                  {"year": "2000", "text": "the last clue", "ref": 3}])

        def dot(c, x, y, s, k):
            c.drawCircle(x, y, s * 0.3 * max(k, 0), R.paint((1, 1, 1, 1)))

        def square(c, x, y, s, k):
            h = s * 0.3 * max(k, 0)
            c.drawRect(R.skia.Rect(x - h, y - h, x + h, y + h), R.paint((1, 1, 1, 1)))
        return OverlapResolution(p, dot, square)
    if name == "board_to_world":
        from .board_world import BoardToWorld
        p.setdefault("strokes", [
            {"d": "M380 380 L500 170 L620 380 Z", "width": 7, "paint": "#2C2A35", "fill": "#E3A57E"},
            {"d": "M440 330 L560 330", "width": 6, "paint": "#2C2A35", "t": [0.05, 1.1]}])
        p.setdefault("focal", [0.5, 0.5])

        def world(c, t):
            R.draw_paper(c, 1920, 1080, R.C.hex_rgba("#EEF0F6"))
            c.drawPath(R.path_from_points([(960 - 260, 760), (960, 300), (960 + 260, 760)]),
                       R.paint(R.C.hex_rgba("#E3A57E")))
        return BoardToWorld(p, world=world)
    if name == "archive":
        from .archive_ritual import ArchiveRitual

        def art(c, x, y, s, k, rot):
            c.save()
            c.translate(x, y)
            c.rotate(rot)
            c.drawRoundRect(R.skia.Rect(-s / 2, -s / 2, s / 2, s / 2), 14, 14, R.paint((0.25, 0.35, 0.66, k)))
            c.restore()

        def card(c, x, y, w, h):
            c.drawRoundRect(R.skia.Rect(x, y, x + w, y + h), 18, 18, R.paint((0.25, 0.35, 0.66, 1)))
        return ArchiveRitual(p, artefact=art, card=card)
    if name == "findings":
        from .overlap_findings import OverlapFindings
        p.setdefault("discoveries", [{"label": ["First idea"], "title": "A first discovery", "ref": 1},
                                     {"label": ["Second idea"], "title": "A second discovery", "ref": 2},
                                     {"label": ["Third idea"], "title": "A third discovery", "ref": 3}])
        p.setdefault("labels", {"left_title": "STARTING POINT", "left": "An object", "right_title": "DESTINATION",
                                "right": "Another object", "kicker": "THE CONNECTION"})

        def glyph(i):
            def draw(c, x, y, s, k, a):
                c.drawCircle(x, y, s * 0.3, R.paint((0.17, 0.16, 0.21, a)))
                c.drawCircle(x, y, s * 0.3 * (0.4 + 0.6 * k), R.paint((1, 1, 1, a), stroke=max(s * 0.04, 1)))
            return draw
        return OverlapFindings(p, icon_art=[glyph(i) for i in range(len(p["discoveries"]))])
    if name == "credits":
        from .credits_cards import CreditsCards
        p.setdefault("bar", 2.0)
        p.setdefault("cards", [
            {"kind": "title", "bars": 2, "kicker": "SERIES TITLE · EPISODE", "number": "001",
             "title": "An episode title", "credits": [("Lead research", "A character")]},
            {"kind": "list", "bars": 6, "frame": True, "heading": "Sources",
             "items": ["[1] A museum · A collection record", "[2] A university · A press release"],
             "footer": ["Full bibliography with links in the description."]},
            {"kind": "roles", "bars": 2, "groups": [{"role": "Made by", "names": ["A studio"]}]},
            {"kind": "closing", "bars": 2, "kicker": "THE SERIES", "name": "TITLE",
             "tagline": "A short tagline."}])
        return CreditsCards(p, mark=lambda c, x, y, s, k: c.drawCircle(x, y, s * 0.3 * max(k, 0),
                                                                       R.paint((0.96, 0.79, 0.36, 1))))
    raise SystemExit(f"unknown template {name}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="episode_rituals")
    ap.add_argument("cmd", choices=["check", "preview", "timings"])
    ap.add_argument("--template", required=True, choices=["opening", "overlap_resolution", "board_to_world", "archive", "findings", "credits"])
    ap.add_argument("--params")
    ap.add_argument("--cues")
    ap.add_argument("--sans")
    ap.add_argument("--serif")
    ap.add_argument("--serif-italic")
    ap.add_argument("--out")
    ap.add_argument("--alpha")
    ap.add_argument("--scale", type=float, default=1.0)
    a = ap.parse_args(argv)
    params, cues = _load(a.params), (_load(a.cues) or None)
    fonts = {"sans": a.sans, "serif": a.serif}
    if a.serif_italic:
        fonts["serif_italic"] = a.serif_italic
    if a.cmd == "check":
        from . import core as C
        C.load_cues(cues or {}, {})
        print(json.dumps({"ok": True, "template": a.template}))
        return 0
    if not (a.sans and a.serif):
        raise SystemExit("--sans and --serif font files are required")
    tpl = build(a.template, params, cues, fonts)
    if a.cmd == "timings":
        print(json.dumps(tpl.hit_times() if hasattr(tpl, "hit_times") else getattr(tpl, "cues", {}), indent=2))
        return 0
    from . import encode as E
    from . import render as RN
    info = RN.render(tpl, a.out, out_alpha=a.alpha, scale=a.scale, progress=False)
    print(json.dumps({"render": info, "verify": E.verify(a.out)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
