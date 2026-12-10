#!/usr/bin/env python3
"""Evidence-based song identification and on-screen song-title consistency.

Standard library only (plus ffmpeg and whisper.cpp's whisper-cli for `transcribe`). No network calls: candidate
lyrics come from the caller. See references/song-manifest.md.

  song_manifest.py validate MANIFEST.json
  song_manifest.py transcribe CLIP --in S --out S [--in S --out S ...] [--candidates LYRICS.json]
                   [--model PATH] [--language auto] [--project ROOT] [--json]
  song_manifest.py check --manifest MANIFEST.json --plan PLAN.json [--plan PLAN.json ...] [--allow-probable] [--json]

A manifest lists, per source clip, the song segments heard in it (source in/out seconds), each with a status
(verified | probable | unresolved), a confidence in [0, 1] and the evidence it rests on (lyrics, melody,
recognition, setlist, visual, tempo, chronology). `check` maps every on-screen song title in native-builder plans
to the audio under it and reports titles whose audio is another song, titles over unresolved (or, without
--allow-probable, probable) songs, titles over audio no segment covers, and one clip segment titled differently in
two sequences.

`transcribe --project ROOT` records the model file it ran (name, size, SHA-256, declared source and licence) in
ROOT/.film-editor/model_provenance.json for the production's build provenance (model_provenance.py).

Exit codes: 0 ok, 2 invalid manifest or consistency problems, 1 usage or tool error.
"""
import argparse
import difflib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

SCHEMA = 1
KIND = "film-editor/song-manifest"
STATUSES = ("verified", "probable", "unresolved")
EVIDENCE_TYPES = ("lyrics", "melody", "recognition", "setlist", "visual", "tempo", "chronology")
VERIFIED_MIN_CONFIDENCE = 0.8
VERIFIED_MIN_EVIDENCE_TYPES = 2
sys.path.insert(0, str(Path(__file__).resolve().parent))
import whisper_local as W  # noqa: E402  (whisper.cpp discovery shared with transcribe.py)
DEFAULT_MODEL = W.DEFAULT_MODEL   # relative to the data home (~/.splice87), resolved at call time


class ManifestError(Exception):
    pass


# ---------------------------------------------------------------- schema

def validate(doc):
    """Problems with a song manifest (empty when valid). Hand-written: the skill is stdlib only."""
    errs = []
    if not isinstance(doc, dict):
        return ["not a JSON object"]
    if doc.get("schema") != SCHEMA:
        errs.append(f"schema must be {SCHEMA}")
    if doc.get("kind") != KIND:
        errs.append(f"kind must be {KIND!r}")
    songs = doc.get("songs", [])
    if not isinstance(songs, list):
        errs.append("songs must be a list")
        songs = []
    names = set()
    for i, s in enumerate(songs):
        if not isinstance(s, dict) or not isinstance(s.get("title"), str) or not s["title"].strip():
            errs.append(f"songs[{i}] needs a title")
            continue
        if not isinstance(s.get("aliases", []), list):
            errs.append(f"songs[{i}].aliases must be a list")
        names.add(norm(s["title"]))
    clips = doc.get("clips")
    if not isinstance(clips, list):
        return errs + ["clips must be a list"]
    seen = set()
    for ci, c in enumerate(clips):
        where = f"clips[{ci}]"
        if not isinstance(c, dict) or not isinstance(c.get("src"), str) or not c["src"]:
            errs.append(f"{where} needs src")
            continue
        if c["src"] in seen:
            errs.append(f"{where}: src {c['src']!r} listed twice")
        seen.add(c["src"])
        segs = c.get("segments")
        if not isinstance(segs, list):
            errs.append(f"{where}.segments must be a list")
            continue
        prev_out = None
        for si, s in enumerate(segs):
            w = f"{where}.segments[{si}]"
            if not isinstance(s, dict):
                errs.append(f"{w} is not an object")
                continue
            a, b = s.get("src_in"), s.get("src_out")
            if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (a, b)) or a < 0 or b <= a:
                errs.append(f"{w}: src_in/src_out must be numbers with 0 <= src_in < src_out")
                continue
            if prev_out is not None and a < prev_out:
                errs.append(f"{w} overlaps or precedes the previous segment (segments are sorted, non-overlapping)")
            prev_out = b
            st, song, conf = s.get("status"), s.get("song"), s.get("confidence")
            if st not in STATUSES:
                errs.append(f"{w}: status must be one of {STATUSES}")
            if not isinstance(conf, (int, float)) or isinstance(conf, bool) or not 0 <= conf <= 1:
                errs.append(f"{w}: confidence must be a number in [0, 1]")
                conf = None
            ev = s.get("evidence", [])
            if not isinstance(ev, list):
                errs.append(f"{w}.evidence must be a list")
                ev = []
            types = set()
            for ei, e in enumerate(ev):
                if not isinstance(e, dict) or e.get("type") not in EVIDENCE_TYPES:
                    errs.append(f"{w}.evidence[{ei}].type must be one of {EVIDENCE_TYPES}")
                    continue
                if not isinstance(e.get("detail"), str) or not e["detail"].strip():
                    errs.append(f"{w}.evidence[{ei}] needs a detail (what was observed)")
                types.add(e["type"])
            if st in ("verified", "probable"):
                if not isinstance(song, str) or not song.strip():
                    errs.append(f"{w}: a {st} segment names its song")
                elif not names:
                    errs.append(f"{w}: names {song!r} but songs[] is empty (list every song, with its aliases)")
                elif norm(song) not in names:
                    errs.append(f"{w}: song {song!r} is not in songs[]")
                if not ev:
                    errs.append(f"{w}: a {st} segment needs evidence")
            if st == "verified":
                if conf is not None and conf < VERIFIED_MIN_CONFIDENCE:
                    errs.append(f"{w}: verified needs confidence >= {VERIFIED_MIN_CONFIDENCE}")
                if len(types) < VERIFIED_MIN_EVIDENCE_TYPES:
                    errs.append(f"{w}: verified needs at least {VERIFIED_MIN_EVIDENCE_TYPES} independent evidence types "
                                f"(has {sorted(types) or 'none'})")
            if st == "unresolved" and song not in (None, ""):
                errs.append(f"{w}: an unresolved segment names no song (use candidates[])")
            if not isinstance(s.get("candidates", []), list):
                errs.append(f"{w}.candidates must be a list")
    return errs


def load(path):
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        raise ManifestError(f"{path}: cannot read the song manifest ({e})")
    errs = validate(doc)
    if errs:
        raise ManifestError(f"{path} is invalid: " + "; ".join(errs))
    return doc


def norm(text):
    """Comparison key for titles and lyrics: accents, case and punctuation folded."""
    t = unicodedata.normalize("NFKD", str(text or ""))
    t = "".join(ch for ch in t if not unicodedata.combining(ch)).casefold()
    return re.sub(r"[^\w]+", " ", t).strip()


def song_key(doc, title):
    """The canonical song a title or segment names (aliases resolved), as a norm() key."""
    k = norm(title)
    for s in doc.get("songs", []):
        if k == norm(s["title"]) or k in {norm(a) for a in s.get("aliases", [])}:
            return norm(s["title"])
    return k


# ---------------------------------------------------------------- transcription + lyric matching

def words(text):
    return norm(text).split()


def lyric_score(transcript, lyrics):
    """How well a transcript matches a song's lyrics, in [0, 1]: the best fuzzy match of the transcript against
    any lyric window of the same length, blended with the share of the transcript's content words found in the
    lyrics. Whisper mishears sung words, so neither alone is enough."""
    t, l = words(transcript), words(lyrics)
    if not t or not l:
        return 0.0
    n = len(t)
    best = 0.0
    step = max(1, n // 4)
    for i in range(0, max(1, len(l) - n + 1), step):
        best = max(best, difflib.SequenceMatcher(None, t, l[i:i + n]).ratio())
    if len(l) < n:
        best = max(best, difflib.SequenceMatcher(None, t, l).ratio())
    content = [w for w in t if len(w) >= 3]
    vocab = set(l)
    overlap = sum(1 for w in content if w in vocab) / len(content) if content else 0.0
    # a word or two matches almost any lyric: confidence grows with the transcript, full from 6 content words
    support = min(1.0, len(content) / 6)
    return round((0.6 * best + 0.4 * overlap) * support, 3)


def rank_candidates(transcript, candidates):
    """[{song, score}] best first. candidates: {song title: lyrics text} supplied by the caller."""
    return sorted(({"song": s, "score": lyric_score(transcript, ly)} for s, ly in candidates.items()),
                  key=lambda r: -r["score"])


def whisper_command(wav, out_prefix, model, language="auto", binary="whisper-cli"):
    return [binary, "-m", str(model), "-f", str(wav), "-l", language, "-oj", "-of", str(out_prefix), "-np"]


def extract_window(clip, t_in, t_out, wav):
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{t_in:.3f}", "-t", f"{t_out - t_in:.3f}",
           "-i", str(clip), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise ManifestError(f"ffmpeg could not extract {t_in}-{t_out} s of {clip}: {r.stderr.strip()[-300:]}")


def transcribe_window(clip, t_in, t_out, model=None, language="auto", binary=None, runner=subprocess.run):
    """Transcript text of one clip window with whisper.cpp. The model path is configurable
    (FILM_EDITOR_WHISPER_MODEL, else DEFAULT_MODEL); the binary is FILM_EDITOR_WHISPER_CLI or whisper-cli."""
    model = W.model_path(model)
    binary = W.cli(binary)
    if not model.is_file():
        raise ManifestError(f"whisper model not found: {model} (download a ggml model, or pass --model)")
    if runner is subprocess.run and not W.cli_found(binary):
        raise ManifestError(f"{binary} not found: {W.CLI_HINT}")
    with tempfile.TemporaryDirectory(prefix="fe-whisper-") as td:
        wav, prefix = Path(td) / "window.wav", Path(td) / "window"
        extract_window(clip, t_in, t_out, wav)
        r = runner(whisper_command(wav, prefix, model, language, binary), capture_output=True, text=True)
        if r.returncode != 0:
            raise ManifestError(f"whisper-cli failed on {clip} {t_in}-{t_out} s: {(r.stderr or '').strip()[-300:]}")
        try:
            j = json.loads(Path(f"{prefix}.json").read_text())
        except (OSError, ValueError) as e:
            raise ManifestError(f"whisper-cli wrote no readable JSON ({e})")
    return " ".join((seg.get("text") or "").strip() for seg in j.get("transcription", [])).strip()


def lyrics_evidence(clip, windows, candidates, **kw):
    """Per window: transcript, ranked candidates and a ready `lyrics` evidence item for the best match. The
    evidence is a suggestion: a song becomes verified only with a second, independent kind of evidence."""
    out = []
    for t_in, t_out in windows:
        text = transcribe_window(clip, t_in, t_out, **kw)
        ranked = rank_candidates(text, candidates) if candidates else []
        best = ranked[0] if ranked else None
        item = {"src_in": t_in, "src_out": t_out, "transcript": text, "candidates": ranked}
        if best and best["score"] > 0:
            item["evidence"] = {"type": "lyrics", "confidence": best["score"],
                                "detail": f"whisper transcript matches {best['song']!r} lyrics (score {best['score']:.2f}): "
                                          f"\"{text[:120]}\""}
        out.append(item)
    return out


# ---------------------------------------------------------------- title consistency

TITLE_ROLES = ("title", "song-title", "song_title", "songtitle")


def _span(t, keys=(("t0", "t1"), ("seq_in", "seq_out"), ("start", "end"))):
    for a, b in keys:
        if t.get(a) is not None and t.get(b) is not None:
            return float(t[a]), float(t[b])
    return None


def _plan_titles(plan):
    """On-screen song titles: plan.titles[] and plan.graphics[] entries with a `song` (or `text`), video items with a
    `song` (or role "title" and `text`), and the graphics_layers[] of the plan's package specs (`packages`, attached
    by load_plans) whose role is a title role or that carry a `song`. Spans may be t0/t1, seq_in/seq_out or
    start/end. Returns (titles, problems): a title layer with no song recorded, or with no span, is a problem."""
    out, probs = [], []

    def add(t, where, title_role):
        song = t.get("song") or (t.get("text") if title_role else None)
        span = _span(t)
        if not song:
            if title_role:
                probs.append({"kind": "unrecorded-title", "where": where,
                              "why": f"{where} is a title with no song recorded (add \"song\": the title it shows)"})
            return
        if span is None:
            probs.append({"kind": "unrecorded-title", "where": where, "why": f"{where} names {song!r} but has no time span"})
            return
        out.append({"song": song, "t0": span[0], "t1": span[1], "where": where})

    for key in ("titles", "graphics"):
        for i, t in enumerate(plan.get(key) or []):
            add(t, f"{key}[{i}]", key == "titles" or str(t.get("role") or "").lower() in TITLE_ROLES or t.get("kind") == "song")
    for i, v in enumerate(plan.get("video") or []):
        if v.get("song") or v.get("role") in TITLE_ROLES:
            add(v, f"video[{i}]", v.get("role") in TITLE_ROLES)
    for name, spec in plan.get("_packages", []):
        for i, g in enumerate(spec.get("graphics_layers") or []):
            if g.get("song") or str(g.get("role") or "").lower() in TITLE_ROLES:
                add(g, f"{name} graphics_layers[{i}]", str(g.get("role") or "").lower() in TITLE_ROLES)
    return out, probs


def _audio_items(plan):
    auds = sorted(plan.get("audio") or [], key=lambda a: 0 if a.get("role") in (None, "spine", "music") else 1)
    clips = [v for v in plan.get("video") or [] if v.get("kind") in (None, "clip") and not v.get("song")
             and v.get("role") not in TITLE_ROLES]
    return auds, clips


def _source_ranges(plan, t0, t1):
    """The programme audio under [t0, t1): [(src, source in, source out, sequence in, sequence out)], audio items
    first (spine and music first), else the picture clips' linked audio. Uncovered time is returned with src None."""
    auds, clips = _audio_items(plan)
    cuts = sorted({t0, t1, *[float(x) for it in auds + clips for x in (it["t0"], it["t1"]) if t0 < float(x) < t1]})
    out = []
    for a, b in zip(cuts, cuts[1:]):
        mid = (a + b) / 2
        it = next((x for x in auds if float(x["t0"]) <= mid < float(x["t1"])), None) or \
            next((x for x in clips if float(x["t0"]) <= mid < float(x["t1"])), None)
        if it is None:
            out.append((None, None, None, a, b))
            continue
        s_in = float(it.get("sourceIn") or 0)
        out.append((it["src"], s_in + a - float(it["t0"]), s_in + b - float(it["t0"]), a, b))
    return out


def _clip_of(doc, src):
    """The manifest clip for a plan src: an exact match, else a unique basename match. (clip, problem)."""
    exact = [c for c in doc["clips"] if c["src"] == src]
    if exact:
        return exact[0], None
    base = [c for c in doc["clips"] if os.path.basename(c["src"]) == os.path.basename(src)]
    if len(base) == 1 and ("/" not in src or "/" not in base[0]["src"]):
        return base[0], None
    if len(base) > 1:
        return None, ("ambiguous-clip", f"{src} matches several manifest clips by name ({', '.join(c['src'] for c in base)}); "
                                        "use the same src in the plan and the manifest")
    return None, ("unknown-clip", f"{src} is not in the song manifest")


def _segments_in(clip, a, b):
    """(index, segment) intersecting source [a, b), and the uncovered source time."""
    hits, covered = [], 0.0
    for i, sg in enumerate(clip["segments"]):
        lo, hi = max(a, sg["src_in"]), min(b, sg["src_out"])
        if hi > lo + 1e-6:
            hits.append((i, sg))
            covered += hi - lo
    return hits, max(0.0, (b - a) - covered)


def plan_extent(plan):
    if plan.get("duration") is not None:
        return float(plan["duration"])
    items = list(plan.get("audio") or []) + [v for v in plan.get("video") or []
                                             if not v.get("song") and v.get("role") not in TITLE_ROLES]
    ends = [float(v["t1"]) for v in items if v.get("t1") is not None]
    for _, spec in plan.get("_packages", []):
        for layer in spec.get("graphics_layers") or []:
            if layer.get("role") not in TITLE_ROLES and not layer.get("song"):
                span = _span(layer)
                if span:
                    ends.append(span[1])
    return max(ends, default=0.0)


def factual_problems(plan, seq, duration):
    problems, ranges = [], {}
    for i, marker in enumerate(plan.get("markers") or []):
        if marker.get("type") != "chapter":
            continue
        t, length = marker.get("time", marker.get("t")), marker.get("duration", 0)
        if (type(t) not in (int, float) or type(length) not in (int, float)
                or not (math.isfinite(t) and math.isfinite(length) and 0 <= t < duration and 0 <= length <= duration - t)):
            problems.append(dict(kind="chapter-bounds", sequence=seq, title=None, where=f"markers[{i}]",
                                 why=f"chapter time or duration is outside the {duration:g}s sequence"))
    clips = sorted(enumerate(plan.get("video") or []), key=lambda row: float(row[1].get("t0", 0)))
    for i, clip in clips:
        if clip.get("kind", "clip") != "clip" or not clip.get("src") or clip.get("freeze_at") is not None:
            continue
        t0, t1 = float(clip["t0"]), float(clip["t1"])
        src_in = float(clip.get("sourceIn") or 0)
        src_out = clip.get("sourceOut")
        src_out = float(src_out) if src_out is not None else src_in + t1 - t0
        if not (math.isfinite(src_in) and math.isfinite(src_out) and src_out > src_in):
            continue
        key = (clip.get("path") or clip["src"], round(src_in, 4), round(src_out, 4))
        placements = ranges.setdefault(key, set())
        if (t0, t1) in placements:
            continue
        reason = clip.get("repeat_reason")
        if placements and not (isinstance(reason, str) and reason.strip()):
            problems.append(dict(kind="duplicate-range", sequence=seq, title=None, where=f"video[{i}]",
                                 why=f"{clip['src']} repeats {src_in:g}–{src_out:g}s without a repeat_reason"))
        placements.add((t0, t1))
    return problems


def check(doc, plans, allow_probable=False, allow_no_titles=False):
    """plans: {sequence name: plan dict}. Every segment of the audio under each title's whole span must be that
    song. Problems: [{kind, sequence, title, why, ...}]. No titles at all is a problem unless allow_no_titles."""
    problems, titled, count = [], {}, 0
    for seq, plan in plans.items():
        duration = plan_extent(plan)
        problems.extend(factual_problems(plan, seq, duration))
        titles, probs = _plan_titles(plan)
        problems.extend(dict(p, sequence=seq, title=None) for p in probs)
        for t in titles:
            count += 1
            base = {"sequence": seq, "title": t["song"], "where": t["where"], "t0": t["t0"], "t1": t["t1"]}
            if not (math.isfinite(duration) and 0 <= t["t0"] < t["t1"] <= duration):
                kind = "no-audio" if 0 <= duration <= t["t0"] < t["t1"] < math.inf else "title-bounds"
                problems.append(dict(base, kind=kind, why=f"title is outside the {duration:g}s sequence"))
                continue
            for src, a, b, qa, qb in _source_ranges(plan, t["t0"], t["t1"]):
                if src is None:
                    problems.append(dict(base, kind="no-audio", why=f"no audio under the title at {qa:.2f}-{qb:.2f} s"))
                    continue
                clip, why = _clip_of(doc, src)
                if clip is None:
                    problems.append(dict(base, kind=why[0], src=src, why=why[1]))
                    continue
                hits, gap = _segments_in(clip, a, b)
                if gap > 0.05:
                    problems.append(dict(base, kind="no-segment", src=clip["src"], src_time=round(a, 3),
                                         why=f"{clip['src']} {a:.2f}-{b:.2f} s is not fully in manifest segments ({gap:.2f} s uncovered)"))
                for idx, seg in hits:
                    info = dict(base, src=clip["src"], segment=idx, src_time=round(max(a, seg["src_in"]), 3),
                                status=seg["status"], manifest_song=seg.get("song"))
                    if seg["status"] == "unresolved":
                        problems.append(dict(info, kind="unresolved", why=f"{clip['src']} segment {idx} is unresolved"))
                    elif song_key(doc, seg["song"]) != song_key(doc, t["song"]):
                        problems.append(dict(info, kind="mismatch",
                                             why=f"titled {t['song']!r} but the audio at {max(a, seg['src_in']):.2f} s is "
                                                 f"{seg['song']!r} ({seg['status']})"))
                    elif seg["status"] == "probable" and not allow_probable:
                        problems.append(dict(info, kind="probable",
                                             why=f"{seg['song']!r} is only probable (confidence {seg['confidence']})"))
                    titled.setdefault((clip["src"], idx), []).append((seq, t["song"]))
    for (clip, idx), uses in titled.items():
        keys = {song_key(doc, s) for _, s in uses}
        if len(keys) > 1:
            problems.append({"kind": "inconsistent", "src": clip, "segment": idx,
                             "titles": [{"sequence": q, "title": s} for q, s in uses],
                             "why": f"{clip} segment {idx} is titled differently: "
                                    + "; ".join(f"{q}: {s!r}" for q, s in uses)})
    if count == 0 and not allow_no_titles and not problems:
        problems.append({"kind": "no-titles", "sequence": ", ".join(plans) or "-", "title": None, "where": "-",
                         "why": "no song titles found in the plans or their package specs; if the film shows none, say "
                                "so explicitly (--no-titles)"})
    return problems


def load_plans(paths, packages=None):
    """{sequence name: plan}. packages: {plan path: [package spec paths]} (native_build.py --pkg), plus any the plan
    lists under "packages" (paths relative to the plan)."""
    plans = {}
    for p in paths:
        try:
            plan = json.loads(Path(p).read_text())
        except (OSError, ValueError) as e:
            raise ManifestError(f"{p}: cannot read the plan ({e})")
        specs = [Path(p).parent / x for x in plan.get("packages") or []] + [Path(x) for x in (packages or {}).get(str(p), [])]
        plan["_packages"] = []
        for sp in specs:
            try:
                plan["_packages"].append((Path(sp).name, json.loads(Path(sp).read_text())))
            except (OSError, ValueError) as e:
                raise ManifestError(f"{sp}: cannot read the package spec ({e})")
        name = plan.get("name") or Path(p).stem
        if name in plans:
            raise ManifestError(f"two plans are named {name!r}")
        plans[name] = plan
    return plans


def export_check(manifest, plan_paths, allow_probable=False, packages=None, sequence=None, allow_no_titles=False):
    """For finishing and export: [] when every song title is consistent, else readable problem lines. With
    `sequence`, one of the plans must be that sequence's (its "name", else its file name without .json)."""
    plans = load_plans(plan_paths, packages)
    lines = []
    if sequence is not None and sequence not in plans:
        lines.append(f"no plan for the exported sequence {sequence!r} (plans: {', '.join(plans)}): pass the plan it was "
                     "built from (its \"name\" must be the sequence name)")
    for p in check(load(manifest), plans, allow_probable, allow_no_titles):
        lines.append(p["why"] if p["kind"] in ("inconsistent", "no-titles") else
                     f"{p['sequence']}: {p['title']!r} ({p['where']}): {p['why']}")
    return lines


# ---------------------------------------------------------------- CLI

class Ordered(argparse.Action):
    """--plan and --pkg in command-line order, so each --pkg belongs to the --plan before it."""
    def __call__(self, parser, namespace, values, option_string=None):
        items = list(getattr(namespace, self.dest, None) or [])
        items.append((option_string.lstrip("-"), values))
        setattr(namespace, self.dest, items)


def split_items(items):
    plans, pkgs = [], {}
    for kind, path in items or []:
        if kind == "plan":
            plans.append(path)
        elif not plans:
            raise ManifestError("--pkg must follow the --plan it belongs to")
        else:
            pkgs.setdefault(plans[-1], []).append(path)
    if not plans:
        raise ManifestError("give at least one --plan")
    return plans, pkgs


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("validate")
    s.add_argument("manifest")
    s = sub.add_parser("transcribe", help="whisper.cpp on clip windows, matched to caller-supplied lyrics")
    s.add_argument("clip")
    s.add_argument("--in", dest="t_in", type=float, action="append", required=True)
    s.add_argument("--out", dest="t_out", type=float, action="append", required=True)
    s.add_argument("--candidates", help='JSON {"Song title": "lyrics text", ...}')
    s.add_argument("--model")
    s.add_argument("--language", default="auto")
    s.add_argument("--project", help="production root: record the model's provenance there")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("check", help="on-screen song titles against the manifest")
    s.add_argument("--manifest", required=True)
    s.add_argument("--plan", action=Ordered, dest="items", required=True, help="a native-builder plan (repeatable)")
    s.add_argument("--pkg", action=Ordered, dest="items", help="a package spec of the --plan before it (repeatable)")
    s.add_argument("--allow-probable", action="store_true")
    s.add_argument("--no-titles", action="store_true", help="the plans deliberately show no song titles")
    s.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "validate":
            errs = validate(json.loads(Path(a.manifest).read_text()))
            print("valid" if not errs else "INVALID:\n  " + "\n  ".join(errs))
            return 0 if not errs else 2
        if a.cmd == "transcribe":
            if len(a.t_in) != len(a.t_out):
                raise ManifestError("give one --out per --in")
            cands = json.loads(Path(a.candidates).read_text()) if a.candidates else {}
            res = lyrics_evidence(a.clip, list(zip(a.t_in, a.t_out)), cands, model=a.model, language=a.language)
            if a.project and res:
                import model_provenance as MP
                MP.note(a.project, MP.model_record(W.model_path(a.model), "transcription", a.project), "song_manifest")
            if a.json:
                print(json.dumps(res, indent=1, ensure_ascii=False))
            else:
                for r in res:
                    print(f"{r['src_in']:.2f}-{r['src_out']:.2f}: \"{r['transcript']}\"")
                    for c in r["candidates"][:3]:
                        print(f"    {c['score']:.2f}  {c['song']}")
            return 0
        if a.cmd == "check":
            plans, pkgs = split_items(a.items)
            probs = check(load(a.manifest), load_plans(plans, pkgs), a.allow_probable, a.no_titles)
            if a.json:
                print(json.dumps(probs, indent=1, ensure_ascii=False))
            else:
                for p in probs:
                    print(f"{p['kind'].upper():<13} {p['why']}" + (f"  [{p['sequence']} {p['where']}]" if "sequence" in p else ""))
                print("song titles : " + ("CONSISTENT" if not probs else f"{len(probs)} problems"))
            return 0 if not probs else 2
    except (ManifestError, OSError, ValueError) as e:
        print(f"song_manifest: {e}", file=sys.stderr)
        return 1 if not isinstance(e, ManifestError) or "invalid" not in str(e) else 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
