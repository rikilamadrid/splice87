#!/usr/bin/env python3
"""Picture QA of a finished export: what an eye would stop at and a stream check does not see (SPLICE87 skill).

  picture_qa.py EXPORT --out DIR [--json]          writes DIR/<stem>.picture-qa.json and .md
  picture_qa.py EXPORT --out DIR --no-vision       only the checks that need ffmpeg (Linux, or no Swift tools)
  picture_qa.py EXPORT --out DIR --against OLD     also: what changed since OLD, the export reviewed before

After a correction, --against says which seconds differ from the reviewed export, so only those are looked at again and
an unasked change elsewhere shows. It compares pictures at the same time or shifted by the length difference; sound is
not compared. EXPORT may be a plan_preview.py render: the same faults are found before Premiere opens.

It reads the decoded picture, so it needs no plan. verify_export.py finds a frame that is black all over; this finds:
  panel-black     a whole side, half or band of the frame black while the rest shows a picture (a missing panel).
                  Bars present for most of the film (letterbox, pillarbox) are its frame, not a finding.
  text-on-face    on-screen text over a detected face.
  text-too-brief  a line that is up for less time than reading it takes (motion_lifecycle.reading_time).
  text-too-small  a line smaller than MIN_TEXT of the shorter side.
  picture-ends    the picture stops well before the sound does.
  shot-repeated   the same picture returning later: an intended callback, or a repeat nobody chose.
  face-cut        a face touching the edge of the frame.
`high` findings (panel-black, picture-ends, text-on-face, text less than half its reading time) are looked at before the director
sees the export: review_gate.py lists each with its time. Everything else is `note`, a place worth a look.

These are CANDIDATES from sampled frames, not a review. Text inside the scene (a sign, a shirt) is read like a title. A
clean report does not mean the picture is right. NOT_JUDGED lists what nothing here evaluates, and every report
repeats it, so a silent gap is never mistaken for a pass. Local only: ffmpeg and on-device Apple Vision.
Exit codes: 0 no high finding, 2 high findings, 1 usage or tool error.
"""
import argparse
import difflib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from motion_lifecycle import reading_time  # noqa: E402

GRID = (32, 32)                 # the frame as cells: enough for panels, cheap for every frame
BLACK = 1                       # a missing panel is exactly black; a night sky never is, cell after cell
CARD_SHARE = 0.25               # under this much of the usual picture it is a title on black, which is a design
PANEL_MIN = 0.25                # a black band this share of the width or height, right to an edge
PANEL_MIN_S = 0.1
FRAME_SHARE = 0.5               # a band black for more than half of the film is the film's own frame
VISION_FPS = 2.0
VISION_JOBS = 3
MIN_TEXT = 0.022                # cap height as a share of the shorter side; about 24 px of 1080
SUBTITLE_CPS = 20.0             # characters per second of one language; subtitles follow speech, not the title rule
DRIFT = 0.006                   # a title is set on the screen: a sign in the scene moves with the camera
FACE_OVERLAP = 0.12             # share of the face covered by a text box
REPEAT_GAP_S = 15.0
NOT_JUDGED = ("heads cut off where no face is visible", "whether a repeat or a callback was intended",
              "story, rhythm and emotion", "colour intent and matching between shots", "spelling and meaning of the text",
              "faces Vision does not find (bent, turned, covered)", "titles up for less than a second",
              "anything between two sampled frames", "sound: audio_qa.py measures it and only a person hears it")


class QAError(Exception):
    pass


def probe(path):
    p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height,avg_frame_rate,duration:stream_tags=DURATION:format=duration", "-of", "json",
                        str(path)],
                       capture_output=True, text=True, timeout=60)
    try:
        d = json.loads(p.stdout)
        v = d["streams"][0]
        num, den = v["avg_frame_rate"].split("/")
        length = v.get("duration")                    # the picture's own length: the sound may run on after it
        if not length and (tag := (v.get("tags") or {}).get("DURATION")):
            length = sum(float(x) * 60 ** i for i, x in enumerate(reversed(tag.split(":"))))
        whole = float(d["format"]["duration"])
        return v["width"], v["height"], float(num) / float(den), float(length or whole), whole
    except (ValueError, KeyError, IndexError, ZeroDivisionError) as e:
        raise QAError(f"{path}: not a readable video ({p.stderr.strip()[-200:] or e})") from None


def cells(path, fps):
    """The picture as GRID luma bytes at a constant FPS, so frame n is at n/fps also in a variable-rate file."""
    w, h = GRID
    p = subprocess.Popen(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:v:0", "-vf",
                          f"fps={fps:.6f},scale={w}:{h}:flags=area,format=gray", "-fps_mode", "passthrough", "-f", "rawvideo", "-"],
                         stdout=subprocess.PIPE)
    try:
        while len(frame := p.stdout.read(w * h)) == w * h:
            yield frame
    finally:
        p.stdout.close()
        if p.wait():
            raise QAError(f"{path}: ffmpeg could not decode the picture")


def black_bands(frame):
    """{edge: cells of black from that edge}, for a frame that also holds a picture; {} for a frame black all over."""
    w, h = GRID
    limit = BLACK
    cols = [max(frame[x::w]) <= limit for x in range(w)]
    rows = [max(frame[y * w:(y + 1) * w]) <= limit for y in range(h)]
    if all(cols):
        return {}

    def run(flags):
        n = 0
        for f in flags:
            if not f:
                break
            n += 1
        return n
    return {k: n for k, n in (("left", run(cols)), ("right", run(cols[::-1])),
                              ("top", run(rows)), ("bottom", run(rows[::-1]))) if n}


def read_frames(path, fps, duration):
    frames = list(cells(path, fps))
    if len(frames) < 0.95 * duration * fps - 2:
        raise QAError(f"{path}: only {len(frames)} of about {duration * fps:.0f} frames could be read: the file is damaged")
    return frames


def panel_findings(frames, fps):
    w, h = GRID
    per_edge, total = {}, len(frames)
    lit = [sum(v > BLACK for v in f) for f in frames]
    usual_lit = sorted(lit)[total // 2] if lit else 0
    for i, f in enumerate(frames):
        for edge, n in black_bands(f).items():
            per_edge.setdefault(edge, {})[i] = n
    out = []

    def add(t0, t1, detail):                     # a panel seen from two sides is one fault
        for p in out:
            if t0 < p["t_end"] and t1 > p["t"]:
                p["t"], p["t_end"] = min(p["t"], round(t0, 2)), max(p["t_end"], round(t1, 2))
                p["detail"] = p["detail"].replace(" of the frame", f" and {detail} of the frame", 1)
                return
        out.append(finding("panel-black", "high", t0, t1, f"{detail} of the frame is black beside a picture"))

    for edge, seen in per_edge.items():
        size = w if edge in ("left", "right") else h
        usual = 0
        for n in sorted(set(seen.values())):         # the widest band that is simply this film's frame
            if sum(1 for v in seen.values() if v >= n) > FRAME_SHARE * total:
                usual = n
        hits = sorted(i for i, n in seen.items() if n >= PANEL_MIN * size and n > usual + 1)
        for a, b in runs(hits):
            shown = max(lit[a:b + 1])
            if (b - a + 1) / fps >= PANEL_MIN_S and shown >= CARD_SHARE * usual_lit:
                share = max(seen[i] for i in range(a, b + 1)) / size
                add(a / fps, (b + 1) / fps, f"{edge} {share:.0%}")
    return out


def runs(idx, gap=1):
    out = []
    for i in idx:
        if out and i - out[-1][1] <= gap:
            out[-1][1] = i
        else:
            out.append([i, i])
    return out


def finding(kind, level, t0, t1, detail):
    return {"kind": kind, "level": level, "t": round(t0, 2), "t_end": round(t1, 2), "detail": detail}


# ---------------------------------------------------------------- repeated pictures

def signature(frame):
    """A 16x16 brightness-independent picture of the frame, or None when it has too little in it to compare."""
    w, h = GRID
    small = [sum(frame[(2 * y + j) * w + 2 * x + i] for i in (0, 1) for j in (0, 1)) / 4 for y in range(h // 2)
             for x in range(w // 2)]
    mean = sum(small) / len(small)
    dev = (sum((v - mean) ** 2 for v in small) / len(small)) ** 0.5
    return [(v - mean) / dev for v in small] if dev >= 14 else None


def repeated(frames, fps, step_s=0.5, same=0.985):
    step = max(1, round(step_s * fps))
    sigs = [(i / fps, s) for i in range(0, len(frames), step) if (s := signature(frames[i]))]
    runs_ = []
    coarse = [(t, s, tuple(v > 0 for v in s[::5])) for t, s in sigs]
    out = []
    for a, (ta, sa, ca) in enumerate(coarse):
        hits = []
        for tb, sb, cb in coarse[a + 1:]:
            if tb - ta < REPEAT_GAP_S or sum(p != q for p, q in zip(ca, cb)) > 8:
                continue
            if sum(p * q for p, q in zip(sa, sb)) / len(sa) >= same:
                hits.append(tb)
        if hits:
            first = hits[0]
            run = next((x for x in runs_ if ta - x[0] < 3 and abs(first - x[1]) < 3), None)
            if run:                                               # the same shot, still running
                run[:] = ta, first
                continue
            runs_.append([ta, first])
            out.append({**finding("shot-repeated", "note", ta, ta, f"the same picture returns at {clock(first)}: "
                                  "intended callback, or a repeat?"), "other_t": round(first, 2)})
    return out


# ---------------------------------------------------------------- text and faces (Apple Vision)

def vision(path, duration, fps=VISION_FPS, jobs=VISION_JOBS):
    """vision_dense.swift over the export, split between a few processes (an 8 minute film: about 20 s on a free Mac)."""
    import swift_tools
    exe = swift_tools.compiled("vision_dense", "reading text and faces on the export")
    n = max(1, min(jobs, int(duration // 20) or 1))
    size = max(1, round(duration * fps / n)) / fps        # whole samples, so parts neither overlap nor skip
    with tempfile.TemporaryDirectory(prefix="picture-qa-") as d:
        procs = []
        for i in range(n):
            t0 = i * size
            t1 = duration - 0.02 if i == n - 1 else t0 + size - 0.5 / fps
            lst, out = Path(d) / f"{i}.txt", Path(d) / f"{i}.jsonl"
            lst.write_text(f"export\t{Path(path).resolve()}\t{t0:.3f}\t{t1:.3f}\t{fps}\ttext\n")
            procs.append((subprocess.Popen([exe, str(lst), str(out)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE), out))
        rows = []
        for p, out in procs:
            _, err = p.communicate()
            if p.returncode:
                raise QAError(f"vision_dense failed: {err.decode(errors='replace')[-300:]}")
            rows += [r for x in out.read_text().splitlines() if not (r := json.loads(x)).get("failed")]
    if len(rows) < 0.8 * duration * fps:
        raise QAError(f"Vision read {len(rows)} of about {duration * fps:.0f} frames: not enough to judge the picture")
    return sorted(rows, key=lambda r: r["t"])


def overlap(box, face):
    x = min(box[0] + box[2], face[0] + face[2]) - max(box[0], face[0])
    y = min(box[1] + box[3], face[1] + face[3]) - max(box[1], face[1])
    return max(0, x) * max(0, y) / (face[2] * face[3]) if x > 0 and y > 0 and face[2] * face[3] else 0.0


def words(s):
    return len(re.findall(r"[^\W_]{2,}", s))


def lines_on_screen(rows, fps):
    """Text lines followed across samples: same place, nearly the same letters."""
    live, done = [], []
    for r in rows:
        nxt = []
        for item in r.get("text", []):
            best = next((l for l in live if l not in nxt and abs(l["box"][0] - item["box"][0]) < 0.03
                         and abs(l["box"][1] - item["box"][1]) < 0.03
                         and difflib.SequenceMatcher(None, l["s"].lower(), item["s"].lower()).ratio() > 0.7), None)
            if best is None:
                best = {"s": item["s"], "t0": r["t"], "n": 0, "box": item["box"], "c": item["c"], "drift": 0.0}
            best["drift"] = max(best["drift"], abs(best["box"][1] - item["box"][1]) if best["n"] else 0.0)
            best.update(t1=r["t"], n=best["n"] + 1, box=item["box"], c=min(best["c"], item["c"]))
            if len(item["s"]) > len(best["s"]):
                best["s"] = item["s"]
            nxt.append(best)
        done += [l for l in live if l not in nxt]
        live = nxt
    return done + live


def is_set_text(l):
    """Text laid over the film, as far as sampling can tell: read with full confidence twice or more, and still."""
    return l["n"] > 1 and l["c"] >= 0.99 and l["drift"] <= DRIFT and words(l["s"]) > 0


def is_subtitle(l):
    """Speech, not a title: centred at the foot of the frame, or written as speech (a dash, a sentence's end) lower down."""
    x, y, w, _ = l["box"]
    spoken = l["s"].lstrip()[:1] in "-–—" or l["s"].rstrip()[-1:] in ".?!…"
    return abs(x + w / 2 - 0.5) < 0.15 and (y > 0.7 or (y > 0.5 and spoken))


def blocks(lines, fps):
    """Lines that share the screen as one card are read together: the reading time is for all of their words."""
    out = []
    for l in sorted(lines, key=lambda x: (x["t0"], x["box"][1])):
        for b in out:
            if abs(b["t0"] - l["t0"]) <= 1 / fps and abs(b["t1"] - l["t1"]) <= 1 / fps:
                b["s"] += " / " + l["s"]
                b["h"] = min(b["h"], l["box"][3])
                break
        else:
            out.append({"t0": l["t0"], "t1": l["t1"], "s": l["s"], "h": l["box"][3], "still": l["n"]})
    return out


def text_findings(rows, fps, size):
    w, h = size
    out = []
    for r in rows:                                          # text over a face
        for face in r["faces"]:
            for item in r.get("text", []):
                cover = overlap(item["box"], face)
                if cover >= FACE_OVERLAP and words(item["s"]):
                    out.append(finding("text-on-face", "high", r["t"], r["t"], f"“{item['s'][:40]}” covers {cover:.0%} of a face"))
    lines = [l for l in lines_on_screen(rows, fps) if is_set_text(l)]
    for b in blocks([l for l in lines if not is_subtitle(l)], fps):
        n, held = words(b["s"]), b["t1"] - b["t0"] + 1 / fps       # the longest it can have been up
        need = reading_time(n)
        if n >= 3 and held < need:
            out.append(finding("text-too-brief", "high" if held < need / 2 else "note", b["t0"], b["t1"],
                               f"{n} words up for at most {held:.1f} s, reading them takes {need:.1f} s: “{b['s'][:70]}”"))
    for l in lines:
        held = l["t1"] - l["t0"] + 1 / fps
        if is_subtitle(l) and len(l["s"]) / held > SUBTITLE_CPS:
            out.append(finding("text-too-brief", "note", l["t0"], l["t1"],
                               f"subtitle at {len(l['s']) / held:.0f} characters a second: “{l['s'][:60]}”"))
    for l in lines:
        size_px = l["box"][3] * h
        if size_px < MIN_TEXT * min(w, h) and words(l["s"]) >= 2:
            out.append(finding("text-too-small", "note", l["t0"], l["t1"], f"about {size_px:.0f} px high: “{l['s'][:60]}”"))
    return merge(out)


def face_findings(rows):
    out = []
    for r in rows:
        for x, y, fw, fh, *_ in r["faces"]:
            sides = [n for n, cut in (("top", y <= 0.002), ("left", x <= 0.002), ("right", x + fw >= 0.998)) if cut]
            if sides and fh >= 0.08:
                out.append(finding("face-cut", "note", r["t"], r["t"], f"a face touches the {' and '.join(sides)} edge"))
    return merge(out)


def merge(found, gap=1.01):
    out = []
    for f in sorted(found, key=lambda x: (x["kind"], x["t"])):
        p = out[-1] if out else None
        if p and p["kind"] == f["kind"] and f["t"] - p["t_end"] <= gap and f["kind"] in ("text-on-face", "face-cut", "text-too-small"):
            p["t_end"] = max(p["t_end"], f["t_end"])
            p["level"] = "high" if "high" in (p["level"], f["level"]) else "note"
        else:
            out.append(dict(f))
    return out


def changes(old, new, fps, tol=6):
    """Ranges (s) of NEW whose picture is not in OLD at the same time, nor shifted by the difference in length."""
    shift = len(new) - len(old)

    def same(f, i):
        return 0 <= i < len(old) and max(abs(p - q) for p, q in zip(f, old[i])) <= tol
    tail = len(new)                              # the common ending, when a fix changed the length
    while shift and tail > 0 and same(new[tail - 1], tail - 1 - shift):
        tail -= 1
    differs = [i for i, f in enumerate(new) if i < tail and not same(f, i)]
    return [[round(a / fps, 2), round((b + 1) / fps, 2)] for a, b in runs(differs, gap=max(1, round(fps / 2)))]


def clock(t):
    return f"{int(t // 60)}:{t % 60:05.2f}"


def inspect(path, use_vision=True, rows=None, against=None):
    w, h, fps, duration, whole = probe(path)
    frames = read_frames(path, fps, duration)
    found = panel_findings(frames, fps) + repeated(frames, fps)
    if whole > duration * 1.05 and whole > duration + 0.5:
        found.append(finding("picture-ends", "high", duration, whole, f"the picture stops {whole - duration:.1f} s before the sound"))
    skipped = []
    if rows is None and use_vision:
        if sys.platform == "darwin":
            rows = vision(path, duration)
        else:
            use_vision = False
    if rows is not None:
        found += text_findings(rows, VISION_FPS, (w, h)) + face_findings(rows)
    else:
        skipped = ["text over faces, reading time and size, and cut faces (Apple Vision did not run)"]
    found.sort(key=lambda f: (f["level"] != "high", f["t"]))
    since = None
    if against:
        _, _, old_fps, old_duration, _ = probe(against)
        if abs(old_fps - fps) > 0.01:
            raise QAError(f"--against runs at {old_fps:.2f} fps and the export at {fps:.2f}: not comparable frame by frame")
        ranges = changes(read_frames(against, fps, old_duration), frames, fps)
        since = {"file": str(against), "changed": ranges, "changed_s": round(sum(b - a for a, b in ranges), 2)}
        for f in found:
            f["changed"] = any(f["t"] <= b and f["t_end"] >= a for a, b in ranges)
    return {"schema": "splice87.picture-qa/1", "file": str(path), "size": [w, h], "duration_s": duration, "since": since,
            "frames": len(frames), "vision_samples": len(rows or []), "findings": found,
            "not_judged": [*skipped, *NOT_JUDGED]}


def render(rep):
    out = [f"# Picture QA: {Path(rep['file']).name}", ""]
    if rep.get("since"):
        s = rep["since"]
        out += [f"Changed since {Path(s['file']).name}: {s['changed_s']:.1f} s of {rep['duration_s']:.0f} s"
                + (" at " + ", ".join(f"{clock(a)}–{clock(b)}" for a, b in s["changed"][:40]) if s["changed"] else ""), ""]
    for level, title in (("high", "Look at these before anyone else does"), ("note", "Worth a look")):
        rows = [f for f in rep["findings"] if f["level"] == level]
        out += [f"## {title} ({len(rows)})", ""]
        out += [f"- {clock(f['t'])}" + (f"–{clock(f['t_end'])}" if f["t_end"] > f["t"] else "") + f" {f['kind']}: {f['detail']}"
                + (" [as in the earlier export]" if f.get("changed") is False else "")
                for f in rows] + [""]
    return "\n".join([*out, "## Not judged by this tool", "", *(f"- {x}" for x in rep["not_judged"])]) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("export")
    ap.add_argument("--out", required=True)
    ap.add_argument("--no-vision", action="store_true")
    ap.add_argument("--against", help="the export reviewed before this one")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not Path(a.export).is_file():
        ap.error(f"no such export: {a.export}")
    try:
        rep = inspect(a.export, use_vision=not a.no_vision, against=a.against)
    except (QAError, OSError, subprocess.SubprocessError) as e:
        print(f"picture_qa: {e}", file=sys.stderr)
        return 1
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = out / f"{Path(a.export).stem}.picture-qa"
    Path(f"{stem}.json").write_text(json.dumps(rep, indent=1, ensure_ascii=False) + "\n")
    Path(f"{stem}.md").write_text(render(rep))
    print(json.dumps(rep, indent=1, ensure_ascii=False) if a.json else render(rep).rstrip())
    return 2 if any(f["level"] == "high" for f in rep["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
