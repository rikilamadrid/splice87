#!/usr/bin/env python3
"""Measure each title's readable hold on the DECODED export, and hold it to the motion_lifecycle reading-time rule.

Standard library plus ffmpeg/ffprobe. Reads only the export; writes nothing.

    title_hold.py EXPORT --box X,Y,W,H --window T0-T1 (--words N | --text TEXT) [--id ID]
                  [--behind-subject [--readable-share R]] [--frames] [--json]
    title_hold.py EXPORT --titles TITLES.json [--json]

TITLES.json is a list of {id, box: [x, y, w, h] in export pixels, t0, t1 (seconds in the export), words or text,
behind_subject, readable_share}; `story_review.py qa PLAN --export FILE` builds the same list from the plan's titles
and runs this on them. The word count is `words`, else counted from `text`; a title with neither is UNMEASURED.

What is measured, per title (the window is t0-t1 widened by 0.5 s each side, inside the file, and never past the
plan times of another title whose box overlaps it: the end of the one before, the start of the one after):
  1. the luma (Y plane, as stored) of the title's box, frame by frame, scaled down to at most 256 px wide;
  2. the REFERENCE frame, where the box carries the most edge energy (the title fully up), and the BACKGROUND frame,
     where it carries the least (the title gone); the glyph pixels are those that differ by at least 24 code values
     between the two, so bright text on a dark picture and dark text on a light one both work;
  3. for every frame, the share of glyph pixels that are within 5 % of their span (at least 4 code values, for
     compression noise) of the reference: the title is FULLY READABLE in a frame when 95 % of its glyph pixels are.
From that, on the readable run that overlaps the title's own t0-t1 most (the longest on a tie): entrance completion
(its first frame), exit start (the frame after its last), readable hold (its length in seconds), the frame the title
is gone (under 5 % of its glyph pixels are even 15 % of the way up), and the exit's shape (a one-frame cut or a fade
of N frames). A title fully readable on the export's very first frame has its entrance at the start of the export
(`entrance: start-of-export`): a cold open is measured from frame 0.

The hold passes when it is at least motion_lifecycle.reading_time(words) (1.0 s + 0.3 s per word). A title that is
never absent or never fully up inside the window, or whose word count is unknown, is reported UNMEASURED, never
passed.

TEXT BEHIND A SUBJECT (--behind-subject, or behind_subject in TITLES.json). The glyph pixels hidden by the subject are
not in the reference frame, so the hold above is measured on the part that is visible. How much of the text is
visible at all comes from the motion kit's manifest (honesty.subject.readable_text_ratio), passed as
--readable-share; it is compared with motion_lifecycle.behind_readable(vertical): a vertical export needs more of
the text in front of the subject than a horizontal one (#50). Without a share the title is reported unchecked.

Assumes the picture under the title box is steady across the window (a static or slowly moving shot). Over fast
footage the reading is noisier; check those by eye with --frames. Whether the title reads on a phone stays a human
judgement. Exit 0 every title passes, 2 a title fails or is unmeasured, 1 usage or input error.
"""
import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import motion_lifecycle as lifecycle  # noqa: E402  the one reading-time rule

PAD_S = 0.5               # the window is widened by this on each side, to see the title arrive and leave
MAX_W = 256               # the box is scaled down to at most this width before it is read
GLYPH_DELTA = 24          # a glyph pixel differs at least this much (code values) between reference and background
UP_TOL, UP_TOL_MIN = 0.05, 4   # a glyph pixel is "up" within 5 % of its span (at least 4 code values) of the reference
FULL_SHARE = 0.95         # a frame is fully readable when this share of glyph pixels is up
GONE_LIT, GONE_SHARE = 0.15, 0.05   # the title is gone when under GONE_SHARE of its pixels are even GONE_LIT up
MIN_GLYPH_PX = 12         # fewer glyph pixels than this: nothing to measure
EPS = 1e-6


class HoldError(RuntimeError):
    pass


def need_tools():
    missing = [t for t in ("ffmpeg", "ffprobe") if not shutil.which(t)]
    if missing:
        raise HoldError(f"missing dependency: {', '.join(missing)} not found on PATH. Install ffmpeg "
                        "(macOS: brew install ffmpeg) and retry.")


def probe(path):
    """(width, height, fps, frame count) of the export's first video stream."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
                        "stream=width,height,r_frame_rate,nb_read_packets", "-of", "json", str(path)],
                       capture_output=True, text=True)
    if r.returncode:
        raise HoldError(f"ffprobe failed on {path}: {r.stderr.strip()[-300:]}")
    try:
        s = json.loads(r.stdout)["streams"][0]
        n, d = s["r_frame_rate"].split("/")
        return int(s["width"]), int(s["height"]), float(n) / float(d), int(s.get("nb_read_packets") or 0)
    except (KeyError, IndexError, ValueError, ZeroDivisionError) as e:
        raise HoldError(f"{path}: no readable video stream ({e})")


def frames_y(path, box, first, last):
    """Luma of the box for frames first..last (0-based, inclusive), scaled to at most MAX_W wide: (w, h, [bytes])."""
    x, y, w, h = box
    sw = min(w, MAX_W)
    sh = max(1, round(h * sw / w))
    vf = (f"select='between(n\\,{first}\\,{last})',crop={w}:{h}:{x}:{y},"
          f"scale={sw}:{sh}:flags=area,format=gray")
    r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-vf", vf, "-fps_mode", "passthrough",
                        "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True)
    if r.returncode:
        raise HoldError(f"ffmpeg failed: {r.stderr.decode(errors='replace').strip()[-300:]}")
    size = sw * sh
    if len(r.stdout) % size:
        raise HoldError(f"unexpected output size {len(r.stdout)} for a {sw}x{sh} box")
    return sw, sh, [r.stdout[i:i + size] for i in range(0, len(r.stdout), size)]


def edge_energy(frame, w):
    return sum(abs(frame[i] - frame[i + 1]) for i in range(len(frame) - 1) if (i + 1) % w)


def _clip_box(box, W, H):
    x, y, w, h = (int(round(v)) for v in box)
    x, y = max(0, x), max(0, y)
    w, h = min(w, W - x), min(h, H - y)
    if w < 2 or h < 2:
        raise HoldError(f"box {list(box)} is outside the {W}x{H} export")
    return x, y, w, h


def word_count(title):
    """`words` if given, else the words of `text`; None when neither is known."""
    if title.get("words"):
        return int(title["words"])
    text = title.get("text")
    if isinstance(text, (list, tuple)):
        text = " ".join(map(str, text))
    n = len(str(text).split()) if text else 0
    return n or None


def measure(export, box, t0, t1, words=0, fps=None, size=None, frame_count=None, keep_frames=False, lo=None, hi=None):
    """The readable hold of one title in the export. Returns a dict; status is pass, fail or unmeasured.
    lo/hi (seconds) bound the search window, so it never reaches into a neighbouring title in the same box."""
    if fps is None or size is None:
        W, H, fps, frame_count = probe(export)
    else:
        W, H = size
    box = _clip_box(box, W, H)
    t0, t1 = float(t0), float(t1)
    start_s = t0 - PAD_S if lo is None else max(t0 - PAD_S, min(float(lo), t0))
    end_s = t1 + PAD_S if hi is None else min(t1 + PAD_S, max(float(hi), t1))
    first = max(0, int(round(start_s * fps)))
    last = int(round(end_s * fps))
    if frame_count:
        last = min(last, frame_count - 1)
    if last <= first:
        raise HoldError(f"window {t0}-{t1}s is outside the export")
    need = lifecycle.reading_time(words) if words else None
    out = dict(box=list(box), window_s=[round(first / fps, 3), round(last / fps, 3)], fps=round(fps, 3),
               words=words or None, need_s=need)
    w, _, frames = frames_y(export, box, first, last)
    if not frames:
        raise HoldError(f"no frames decoded in {first}-{last}")
    energy = [edge_energy(f, w) for f in frames]
    ri = max(range(len(frames)), key=lambda i: energy[i])
    bi = min(range(len(frames)), key=lambda i: energy[i])
    ref, bg = frames[ri], frames[bi]
    mask = [i for i in range(len(ref)) if abs(ref[i] - bg[i]) >= GLYPH_DELTA]
    out.update(reference_frame=first + ri, background_frame=first + bi, glyph_px=len(mask))
    if len(mask) < MIN_GLYPH_PX or ri == bi:
        out.update(status="unmeasured", why="no title found in the box: it never differs from the picture behind it "
                   "inside the window (wrong box or times, or it is up for the whole window)")
        return out
    span = [ref[i] - bg[i] for i in mask]

    up_at = [max(abs(d) - max(UP_TOL * abs(d), UP_TOL_MIN), 1) for d in span]   # distance from bg that counts as up
    on_at = [GONE_LIT * abs(d) for d in span]

    def share(f, need):
        return sum(1 for i, d, n in zip(mask, span, need) if (f[i] - bg[i]) * (1 if d > 0 else -1) >= n) / len(mask)

    up = [share(f, up_at) for f in frames]
    on = [share(f, on_at) for f in frames]
    readable = [u >= FULL_SHARE for u in up]
    runs, start = [], None
    for i, r in enumerate(readable + [False]):
        if r and start is None:
            start = i
        elif not r and start is not None:
            runs.append((start, i))
            start = None
    if not runs:
        out.update(status="unmeasured", why=f"never fully readable in the window: at most {max(up):.0%} of the glyph "
                   f"pixels are up at once (needs {FULL_SHARE:.0%}); the title is cut off, moving, or the box is wrong")
        return out
    f0, f1 = t0 * fps - first, t1 * fps - first               # the title's own interval, in window frames

    def overlap(r):
        return max(0.0, min(r[1], f1) - max(r[0], f0))
    a, b = max(runs, key=lambda r: (overlap(r), r[1] - r[0]))   # the hold: the run that is this title's
    hold_s = (b - a) / fps
    gone = next((i for i in range(b, len(frames)) if on[i] < GONE_SHARE), None)
    arrived_from = next((i for i in range(a, -1, -1) if on[i] < GONE_SHARE), None)
    out.update(entrance_complete_frame=first + a, entrance_complete_s=round((first + a) / fps, 3),
               exit_start_frame=first + b, exit_start_s=round((first + b) / fps, 3),
               hold_s=round(hold_s, 3), readable_runs=len(runs))
    if arrived_from is not None:
        out["entrance_s"] = round((a - arrived_from - 1) / fps, 3) if a > arrived_from else 0.0
    if gone is not None:
        out["gone_frame"] = first + gone
        out["gone_s"] = round((first + gone) / fps, 3)
        out["exit_s"] = round((gone - b) / fps, 3)
        out["exit_kind"] = "cut" if gone - b <= 1 else f"fade over {gone - b} frames"
    if keep_frames:
        out["frames"] = [dict(frame=first + i, t=round((first + i) / fps, 3), up=round(u, 3), on=round(o, 3))
                         for i, (u, o) in enumerate(zip(up, on))]
    if b >= len(frames):
        out.update(status="unmeasured", why="the title is still fully readable at the end of the window: its exit "
                   "is not inside it (check t1, or the export ends on the title)")
        return out
    if a == 0 and first == 0:
        out["entrance"] = "start-of-export"                    # a cold open: readable on the export's first frame
    elif a == 0:
        out.update(status="unmeasured", why="the title is already fully readable at the start of the window: its "
                   "entrance is not inside it (check t0, or a neighbouring title in the same box)")
        return out
    else:
        out["entrance"] = "measured"
    if need is None:
        out.update(status="unmeasured", why=f"no word count or text: the {hold_s:.2f}s hold cannot be compared with "
                   "the reading time")
        return out
    ok = hold_s + EPS >= need
    out.update(status="pass" if ok else "fail",
               why=f"readable {hold_s:.2f}s; {words} words need {need:.1f}s (motion_lifecycle reading time)")
    return out


def behind_subject_check(readable_share, vertical):
    """The share of a behind-subject title in front of its subject against the orientation's threshold (#50)."""
    bar = lifecycle.behind_readable(vertical)
    res = dict(orientation="vertical" if vertical else "horizontal", min=bar["min"], warn=bar["warn"],
               readable_share=readable_share)
    if readable_share is None:
        res.update(status="unchecked", why="no readable_share given (the motion kit manifest's "
                   "honesty.subject.readable_text_ratio)")
    elif readable_share + EPS < bar["min"]:
        res.update(status="fail", why=f"{readable_share:.0%} of the text is in front of the subject; a "
                   f"{res['orientation']} frame needs {bar['min']:.0%}")
    elif readable_share + EPS < bar["warn"]:
        res.update(status="warn", why=f"{readable_share:.0%} of the text is in front of the subject; a "
                   f"{res['orientation']} frame reads better from {bar['warn']:.0%}")
    else:
        res.update(status="pass", why=f"{readable_share:.0%} in front of the subject (min {bar['min']:.0%})")
    return res


def _boxes_overlap(a, b):
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def neighbours(t, titles):
    """(lo, hi): the end of the title before and the start of the title after this one in an overlapping box."""
    lo = hi = None
    for o in titles:
        if o is t or not _boxes_overlap(t["box"], o["box"]):
            continue
        if float(o["t0"]) < float(t["t0"]):
            lo = float(o["t1"]) if lo is None else max(lo, float(o["t1"]))
        elif float(o["t0"]) > float(t["t0"]):
            hi = float(o["t0"]) if hi is None else min(hi, float(o["t0"]))
    return lo, hi


def measure_titles(export, titles, keep_frames=False):
    """Measure every title of a list ({id, box, t0, t1, words, behind_subject, readable_share}) in one export."""
    need_tools()
    W, H, fps, n = probe(export)
    out = []
    for t in titles:
        try:
            lo, hi = neighbours(t, titles)
            r = measure(export, t["box"], t["t0"], t["t1"], word_count(t) or 0, fps, (W, H), n, keep_frames, lo, hi)
        except (HoldError, KeyError, TypeError, ValueError) as e:
            r = dict(status="unmeasured", why=str(e))
        r["id"] = t.get("id")
        if t.get("behind_subject"):
            share = t.get("readable_share")
            r["behind_subject"] = behind_subject_check(None if share is None else float(share), H > W)
        out.append(r)
    return out


def verdict(r):
    """pass, fail or unmeasured for one title, folding in the behind-subject check."""
    s = r.get("status")
    if s in ("fail", "unmeasured"):
        return s
    if (r.get("behind_subject") or {}).get("status") == "fail":
        return "fail"
    return "pass" if s == "pass" else s


def line(r):
    def n(k, fmt=".2f", unit="s"):
        v = r.get(k)
        return "-" if v is None else f"{v:{fmt}}{unit}"
    txt = (f"{verdict(r).upper():10s} {str(r.get('id') or '-'):14s} readable from {n('entrance_complete_s')} "
           f"to {n('exit_start_s')}: hold {n('hold_s')} (needs {n('need_s', '.1f')}); "
           f"exit {r.get('exit_kind') or '-'}")
    if r.get("why") and r.get("status") != "pass":
        txt += f"; {r['why']}"
    b = r.get("behind_subject")
    if b:
        txt += f"; behind subject ({b['orientation']}): {b['status']}, {b['why']}"
    return txt


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("export")
    ap.add_argument("--titles", help="JSON list of titles")
    ap.add_argument("--box", help="X,Y,W,H of the title in export pixels (from the graphic's own alpha, not by eye)")
    ap.add_argument("--window", help="T0-T1 seconds: when the title is planned to be on screen")
    ap.add_argument("--words", type=int, default=0)
    ap.add_argument("--text", help="the title's text, to count its words when --words is not given")
    ap.add_argument("--id")
    ap.add_argument("--behind-subject", action="store_true")
    ap.add_argument("--readable-share", type=float)
    ap.add_argument("--frames", action="store_true", help="print the per-frame shares too")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.titles:
            titles = json.loads(Path(a.titles).read_text())
            if not isinstance(titles, list):
                raise ValueError("--titles must hold a JSON list")
        elif a.box and a.window:
            box = [float(v) for v in a.box.split(",")]
            t0, t1 = (float(v) for v in a.window.split("-"))
            if len(box) != 4 or t1 <= t0:
                raise ValueError("bad --box or --window")
            titles = [dict(id=a.id, box=box, t0=t0, t1=t1, words=a.words, text=a.text, behind_subject=a.behind_subject,
                           readable_share=a.readable_share)]
        else:
            ap.error("give --titles, or --box and --window")
        if not Path(a.export).is_file():
            raise ValueError(f"export {a.export} does not exist")
        res = measure_titles(a.export, titles, keep_frames=a.frames)
    except (HoldError, OSError, ValueError) as e:
        print(f"title_hold: {e}", file=sys.stderr)
        return 1
    bad = [r for r in res if verdict(r) in ("fail", "unmeasured")]
    if a.json:
        print(json.dumps(dict(export=Path(a.export).name, titles=res, failures=len(bad)), indent=1))
    else:
        for r in res:
            print(line(r))
            for f in r.get("frames", []):
                print(f"    frame {f['frame']:>6} {f['t']:8.3f}s up {f['up']:.3f} on {f['on']:.3f}")
        print(f"title hold: {'BLOCKED' if bad else 'clean'} ({len(bad)} of {len(res)} titles fail or unmeasured)")
    return 2 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
