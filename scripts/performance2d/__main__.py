"""performance2d command line.

    python -m performance2d still RIG.json OUT.(svg|png) [--pose JSON] [--size WxH] [--unit PX]
    python -m performance2d analyse TAKE.wav [--cues CUES.json] [--out JSON]
    python -m performance2d contact VIDEO.mp4 OUT.png [--count 24] [--cols 6]
    python -m performance2d verify VIDEO.mp4

Scenes are authored in Python against the package API (see references/expressive-2d-animation.md); the CLI
covers rig checks, voice analysis and delivery checks. PNG output needs the optional extras skia-python and NumPy
(`python3 optional_extras.py` reports them); without them it refuses with the install command, and SVG still works.
"""
import argparse
import json
import sys

import optional_extras as X

from . import audio as AU
from . import backends as B
from . import encode as E
from . import speech as SP
from .rig import Rig
from .scene import Character, Scene


def cmd_still(a):
    if a.out.endswith(".png"):
        B.require_raster()                  # refuse before any work when an extra is missing
    rig = Rig.from_json(a.rig)
    w, h = (int(v) for v in a.size.split("x"))
    S = Scene(w, h, frames=1)
    unit = a.unit or (h * 0.8 / rig.height)
    ch = Character("rig", rig, w / 2.0, h * 0.92, unit, frames=1)
    for k, v in json.loads(a.pose or "{}").items():
        if isinstance(v, str):
            ch.step(k).key(0, v)
        else:
            ch.track(k).key(0, v)
    S.add_character(ch, 10)
    S.bake()
    if a.out.endswith(".png"):
        E.still(S, 0, a.out)
    else:
        with open(a.out, "w", encoding="utf-8") as fh:
            fh.write(B.to_svg(S.frame(0), w, h))
    print(a.out)


def cmd_analyse(a):
    feats = AU.analyse(a.take)
    lines = SP.load_cues(a.cues) if a.cues else [{"index": 0, "who": "?", "start": 0.0, "end": len(feats.level) * feats.hop,
                                                    "text": "", "words": []}]
    rep = []
    for ln in lines:
        syls = SP.syllable_events(ln, feats) if (ln["words"] or ln["text"]) else SP.syllables_from_audio(ln, feats)
        rep.append({"who": ln["who"], "start": ln["start"], "end": ln["end"],
                    "syllables": [{"t": round(s.t, 3), "vowel": s.vowel, "stressed": bool(s.stressed), "level": round(s.level, 3),
                                   "pitch": round(s.pitch or 0.0, 1)} for s in syls],
                    "accents": [round(s.t, 3) for s in SP.accents(syls)]})
    text = json.dumps(rep, ensure_ascii=False, indent=1)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as fh:
            fh.write(text)
    else:
        print(text)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="performance2d")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("still")
    s.add_argument("rig")
    s.add_argument("out")
    s.add_argument("--pose")
    s.add_argument("--size", default="800x600")
    s.add_argument("--unit", type=float)
    s.set_defaults(fn=cmd_still)
    s = sub.add_parser("analyse")
    s.add_argument("take")
    s.add_argument("--cues")
    s.add_argument("--out")
    s.set_defaults(fn=cmd_analyse)
    s = sub.add_parser("contact")
    s.add_argument("video")
    s.add_argument("out")
    s.add_argument("--count", type=int, default=24)
    s.add_argument("--cols", type=int, default=6)
    s.set_defaults(fn=lambda a: print(E.contact_sheet(a.video, a.out, cols=a.cols, count=a.count)))
    s = sub.add_parser("verify")
    s.add_argument("video")
    s.set_defaults(fn=lambda a: print(json.dumps(E.verify(a.video), indent=1)))
    a = ap.parse_args(argv)
    try:
        a.fn(a)
    except X.MissingExtra as e:
        print(f"performance2d: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
