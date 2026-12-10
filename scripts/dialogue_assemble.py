#!/usr/bin/env python3
"""Assemble per-line dialogue WAVs into a scene mix from a timing plan, and write the cues that drive animation.
Standard library + ffmpeg/ffprobe. Guidance: references/voice-casting-direction.md (Dialogue assembly) and
references/character-acting.md (voice drives animation).

  dialogue_assemble.py PLAN.json --out SCENE.wav --cues SCENE-cues.json [--sample-rate 48000] [--timeline-only]

Plan:
  {"scene": "S01", "head_s": 1.0, "tail_s": 1.5,
   "lines": [
     {"id": "01", "character": "A", "file": "stems/01-A.wav", "text": "..."},
     {"id": "02", "character": "B", "file": "stems/02-B.wav", "text": "...", "gap_s": 0.35},
     {"id": "03", "character": "A", "file": "stems/03-A.wav", "text": "...", "overlap_s": 0.25,
      "words": [{"word": "...", "start": 0.12, "end": 0.40}]},
     {"id": "04", "character": "C", "file": "stems/04-C.wav", "words_file": "asr/04-C.json"}]}

Each line after the first starts gap_s after the previous line ends, or overlap_s before it ends (an interruption);
neither means gap_s = 0.4. The first line starts at head_s; the mix runs tail_s past the latest end. Relative paths
resolve against the plan's folder. Word timestamps are in stem time (seconds from the start of the line's own file);
"words" or "words_file" (a JSON list, or {"words": [...]}, or Whisper-style {"segments": [{"words": [...]}]}) are
passed through, offset into scene time, with the stem times kept.

The mix is a plain sum (no normalisation, no limiter, mono at --sample-rate, 24-bit WAV): set loudness afterwards with
the mastering step (scripts/audio_master.py). The cues JSON records the plan's digest, each stem's SHA-256 and the
mix's SHA-256, so a cue file can be matched to the exact audio it describes. --timeline-only writes the cues without
rendering (no mix hash).

Timing is a creative choice: this tool places what the plan says and reports it; it never judges whether a pause lands.
Exit 0 ok, 1 render failed, 2 plan error.
"""
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

SCHEMA = "splice87.dialogue-cues/1"
DEFAULT_GAP = 0.4


class PlanError(Exception):
    pass


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def need_tools():
    missing = [t for t in ("ffmpeg", "ffprobe") if not shutil.which(t)]
    if missing:
        sys.exit(f"missing dependency: {', '.join(missing)} not found on PATH. Install ffmpeg (macOS: brew install ffmpeg) and retry.")


def duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise PlanError(f"ffprobe could not read {path}: {r.stderr.strip()[-200:]}")
    return float(json.loads(r.stdout)["format"]["duration"])


def load_words(line, base):
    words = line.get("words")
    if words is None and line.get("words_file"):
        wf = Path(line["words_file"])
        data = json.loads((wf if wf.is_absolute() else base / wf).read_text())
        if isinstance(data, dict) and "segments" in data:
            words = [w for s in data["segments"] for w in s.get("words", [])]
        else:
            words = data.get("words", []) if isinstance(data, dict) else data
    out = []
    for w in words or []:
        start = w.get("start", w.get("start_s", w.get("s")))
        end = w.get("end", w.get("end_s", w.get("e")))
        if start is None or end is None:
            raise PlanError(f"line {line.get('id')}: every word needs start and end")
        out.append({"word": str(w.get("word", w.get("w", ""))).strip(), "start": float(start), "end": float(end),
                    **({"probability": w["probability"]} if "probability" in w else {})})
    return out


def timeline(plan, base, durations):
    """Place every line; durations maps line index -> seconds. Pure: no I/O."""
    lines = plan.get("lines")
    if not isinstance(lines, list) or not lines:
        raise PlanError("the plan needs a non-empty \"lines\" list")
    head = float(plan.get("head_s", 1.0))
    tail = float(plan.get("tail_s", 1.5))
    if head < 0 or tail < 0:
        raise PlanError("head_s and tail_s cannot be negative")
    placed = []
    for i, line in enumerate(lines):
        if "file" not in line:
            raise PlanError(f"line {i + 1} has no file")
        if "gap_s" in line and "overlap_s" in line:
            raise PlanError(f"line {line.get('id', i + 1)}: give gap_s or overlap_s, not both")
        d = durations[i]
        if i == 0:
            start, gap, overlap = head, None, None
        else:
            prev_end = placed[-1]["end_s"]
            if "overlap_s" in line:
                overlap = float(line["overlap_s"])
                if overlap <= 0:
                    raise PlanError(f"line {line.get('id', i + 1)}: overlap_s must be positive")
                if overlap >= placed[-1]["end_s"] - placed[-1]["start_s"]:
                    raise PlanError(f"line {line.get('id', i + 1)}: overlap_s {overlap} is longer than the previous line")
                start, gap = prev_end - overlap, None
            else:
                gap = float(line.get("gap_s", DEFAULT_GAP))
                if gap < 0:
                    raise PlanError(f"line {line.get('id', i + 1)}: gap_s cannot be negative (use overlap_s)")
                start, overlap = prev_end + gap, None
        start = round(start, 6)
        words = load_words(line, base)
        placed.append({
            "index": i + 1,
            "id": str(line.get("id", f"{i + 1:02d}")),
            "character": line.get("character"),
            "text": line.get("text"),
            "file": line["file"],
            "start_s": round(start, 3),
            "end_s": round(start + d, 3),
            "duration_s": round(d, 3),
            "gap_before_s": None if gap is None else round(gap, 3),
            "overlap_previous_s": None if overlap is None else round(overlap, 3),
            "words": [{"word": w["word"], "start_s": round(start + w["start"], 3), "end_s": round(start + w["end"], 3),
                       "stem_start_s": w["start"], "stem_end_s": w["end"],
                       **({"probability": w["probability"]} if "probability" in w else {})} for w in words],
        })
    total = max(p["end_s"] for p in placed) + tail
    return placed, round(total, 3)


def render(paths, placed, total, out, sample_rate):
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-y"]
    for p in paths:
        cmd += ["-i", str(p)]
    chains, labels = [], []
    for i, p in enumerate(placed):
        delay_ms = int(round(p["start_s"] * 1000))
        chains.append(f"[{i}:a]aresample={sample_rate},aformat=sample_fmts=fltp:channel_layouts=mono,"
                      f"adelay={delay_ms}:all=1[a{i}]")
        labels.append(f"[a{i}]")
    chains.append(f"{''.join(labels)}amix=inputs={len(placed)}:normalize=0:duration=longest,"
                  f"apad=whole_dur={total},atrim=0:{total}[out]")
    cmd += ["-filter_complex", ";".join(chains), "-map", "[out]", "-ar", str(sample_rate), "-ac", "1",
            "-c:a", "pcm_s24le", str(out)]
    r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[-400:])


def assemble(plan_path, out=None, cues_path=None, sample_rate=48000, timeline_only=False):
    plan_path = Path(plan_path)
    raw = plan_path.read_bytes()
    plan = json.loads(raw)
    base = plan_path.resolve().parent
    paths = []
    for line in plan.get("lines") or []:
        f = Path(line.get("file", ""))
        f = f if f.is_absolute() else base / f
        if not f.is_file():
            raise PlanError(f"stem not found: {line.get('file')}")
        paths.append(f)
    durations = [duration(p) for p in paths]
    placed, total = timeline(plan, base, durations)
    for p, path in zip(placed, paths):
        p["file_sha256"] = sha256(path)
    cues = {"schema": SCHEMA, "scene": plan.get("scene"), "plan_sha256": hashlib.sha256(raw).hexdigest(),
            "sample_rate": sample_rate, "duration_s": total, "head_s": float(plan.get("head_s", 1.0)),
            "tail_s": float(plan.get("tail_s", 1.5)), "mix": None, "mix_sha256": None,
            "note": "start_s/end_s are scene time; words are offset from stem time (kept as stem_start_s/stem_end_s). "
                    "A line overlaps when its start_s is before the previous end_s.",
            "lines": placed}
    if not timeline_only:
        if out is None:
            raise PlanError("--out is required unless --timeline-only")
        render(paths, placed, total, out, sample_rate)
        cues["mix"] = str(out)
        cues["mix_sha256"] = sha256(out)
    if cues_path:
        Path(cues_path).write_text(json.dumps(cues, ensure_ascii=False, indent=2) + "\n")
    return cues


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("plan")
    ap.add_argument("--out", help="scene mix WAV")
    ap.add_argument("--cues", help="cues JSON (start/end per line, word timestamps in scene time)")
    ap.add_argument("--sample-rate", type=int, default=48000)
    ap.add_argument("--timeline-only", action="store_true", help="compute and write cues without rendering")
    args = ap.parse_args(argv)
    if not args.timeline_only and not args.out:
        ap.error("--out is required unless --timeline-only")
    need_tools()
    try:
        cues = assemble(args.plan, args.out, args.cues, args.sample_rate, args.timeline_only)
    except (PlanError, OSError, json.JSONDecodeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except RuntimeError as error:
        print(f"render failed: {error}", file=sys.stderr)
        return 1
    for p in cues["lines"]:
        rel = (f"overlap {p['overlap_previous_s']:.2f}s" if p["overlap_previous_s"] is not None
               else f"gap {p['gap_before_s']:.2f}s" if p["gap_before_s"] is not None else "head")
        print(f"{p['id']:<6} {str(p['character'] or ''):<10} {p['start_s']:>7.3f} → {p['end_s']:>7.3f}  {rel}")
    print(f"scene {cues['duration_s']:.3f} s" + (f" → {cues['mix']}" if cues["mix"] else " (timeline only)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
