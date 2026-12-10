#!/usr/bin/env python3
"""Proxy screening of voice takes: measurements, not listening. Standard library + ffmpeg/ffprobe.
Guidance: references/voice-casting-direction.md (Proxy screening).

  voice_screen.py TAKE.wav [TAKE.wav ...] [--script TEXT | --script-file F] [--transcript T.json ...]
  voice_screen.py --manifest TAKES.json [--json OUT.json] [--silence-db -40] [--min-pause 0.12] [--max-wer 0.15]

For each take: duration (ffprobe), integrated loudness, loudness range and true peak (ffmpeg ebur128), the silence
structure (ffmpeg silencedetect: leading and trailing silence, internal pauses, their count, mean and longest), the
active speech span, an approximate syllable rate from the script, and, when a transcript is supplied, the word error
rate against the script with the substituted, deleted and inserted words listed.

The transcript comes from outside (a local ASR such as Whisper run in its own environment). Accepted shapes:
{"text": "..."}, {"segments": [{"text": "..."}]} or {"words": [{"word": "..."}]}; a plain .txt file is read as text.

Manifest: {"takes": [{"id": "03-t2", "line": "03", "file": "takes/03-t2.wav", "script": "...",
                      "transcript": "asr/03-t2.json", "external": {"f0_median_hz": 182.0}}]}
Relative paths resolve against the manifest's folder. "external" is passed through untouched and labelled as such:
pitch (F0) is not measured here because it would need a non-stdlib dependency; compute it elsewhere (for example
parselmouth in a project venv) and pass the numbers in.

Flags name things worth a listen (off-script words, clipping, a very long pause, no speech found); they never rank,
pick or approve a take. Exit 0 when every take was measured, 1 when any could not be, 2 on usage errors.
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

BANNER = ("MEASUREMENTS, NOT LISTENING: these numbers are proxies. They cannot hear accent, intention, comic timing, "
          "naturalness or chemistry. The director decides after a blind listen.")
VOWELS = re.compile(r"[aeiouyáéíóúàèìòùâêîôûäëïöüæøå]+", re.I)


class ScreenError(Exception):
    pass


def need_tools():
    missing = [t for t in ("ffmpeg", "ffprobe") if not shutil.which(t)]
    if missing:
        sys.exit(f"missing dependency: {', '.join(missing)} not found on PATH. Install ffmpeg (macOS: brew install ffmpeg) and retry.")


def run(cmd):
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)


def probe_duration(path):
    r = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)])
    if r.returncode != 0:
        raise ScreenError(f"ffprobe could not read {path}: {r.stderr.strip()[-200:]}")
    try:
        return float(json.loads(r.stdout)["format"]["duration"])
    except (KeyError, ValueError, TypeError) as error:
        raise ScreenError(f"no duration for {path}") from error


def analyse_audio(path, silence_db, min_pause):
    r = run(["ffmpeg", "-hide_banner", "-nostats", "-nostdin", "-i", str(path), "-af",
             f"ebur128=peak=true,silencedetect=n={silence_db}dB:d={min_pause}", "-f", "null", "-"])
    if r.returncode != 0:
        raise ScreenError(f"ffmpeg could not decode {path}: {r.stderr.strip()[-200:]}")
    return parse_ffmpeg(r.stderr)


def parse_ffmpeg(err):
    out = {}
    summary = err[err.rfind("Summary:"):] if "Summary:" in err else ""
    for key, pat in (("integrated_lufs", r"I:\s+(-?[\d.]+|-inf) LUFS"), ("lra_lu", r"LRA:\s+(-?[\d.]+) LU"),
                     ("true_peak_dbtp", r"Peak:\s+(-?[\d.]+|-inf) dBFS")):
        m = re.search(pat, summary)
        if m:
            out[key] = None if m.group(1) == "-inf" else float(m.group(1))
    starts = [float(x) for x in re.findall(r"silence_start:\s*(-?[\d.]+)", err)]
    ends = [float(x) for x in re.findall(r"silence_end:\s*(-?[\d.]+)", err)]
    out["silences"] = [(max(0.0, s), ends[i] if i < len(ends) else None) for i, s in enumerate(starts)]
    return out


def pause_structure(silences, duration):
    """Leading/trailing silence, internal pauses and the active span from silencedetect intervals."""
    spans = [(s, duration if e is None else e) for s, e in silences]
    lead = tail = 0.0
    internal = []
    for s, e in spans:
        if s <= 0.02:
            lead = e
        elif e >= duration - 0.02:
            tail = duration - s
        else:
            internal.append(round(e - s, 3))
    if spans and lead >= duration - 0.02:
        return {"speech_found": False, "lead_silence_s": round(duration, 3), "tail_silence_s": 0.0,
                "pauses": 0, "pause_mean_s": 0.0, "pause_max_s": 0.0, "pause_list_s": [], "active_s": 0.0}
    active = max(0.0, duration - lead - tail)
    return {"speech_found": True, "lead_silence_s": round(lead, 3), "tail_silence_s": round(tail, 3),
            "pauses": len(internal), "pause_mean_s": round(sum(internal) / len(internal), 3) if internal else 0.0,
            "pause_max_s": max(internal) if internal else 0.0, "pause_list_s": internal, "active_s": round(active, 3)}


def normalise_words(text):
    text = unicodedata.normalize("NFD", text.lower())
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    text = re.sub(r"[^\w\s']+", " ", text.replace("-", " "))
    return text.split()


def word_errors(reference, hypothesis):
    """Levenshtein alignment over words: WER and the edits that make it up."""
    r, h = normalise_words(reference), normalise_words(hypothesis)
    n, m = len(r), len(h)
    d = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        d[i][0] = i
    for j in range(m + 1):
        d[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (r[i - 1] != h[j - 1]))
    subs, dels, ins = [], [], []
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0 and r[i - 1] == h[j - 1] and d[i][j] == d[i - 1][j - 1]:
            i, j = i - 1, j - 1
        elif i > 0 and d[i][j] == d[i - 1][j] + 1:
            dels.append(r[i - 1])
            i -= 1
        elif j > 0 and d[i][j] == d[i][j - 1] + 1:
            ins.append(h[j - 1])
            j -= 1
        else:
            subs.append([r[i - 1], h[j - 1]])
            i, j = i - 1, j - 1
    return {"wer": round(d[n][m] / max(1, n), 3), "reference_words": n, "substitutions": subs[::-1],
            "deletions": dels[::-1], "insertions": ins[::-1]}


def read_transcript(path):
    path = Path(path)
    raw = path.read_text()
    if path.suffix.lower() != ".json":
        return raw.strip()
    data = json.loads(raw)
    if isinstance(data, str):
        return data
    if data.get("text"):
        return data["text"].strip()
    if data.get("segments"):
        return " ".join(s.get("text", "").strip() for s in data["segments"]).strip()
    if data.get("words"):
        return " ".join(str(w.get("word", w.get("w", ""))).strip() for w in data["words"]).strip()
    raise ScreenError(f"{path}: no text, segments or words")


def syllables(text):
    return len(VOWELS.findall(text))


def screen_take(take, silence_db=-40.0, min_pause=0.12, max_wer=0.15, long_pause=1.0):
    path = Path(take["file"])
    result = {"id": take.get("id") or path.stem, "line": take.get("line"), "file": str(path)}
    try:
        duration = probe_duration(path)
        audio = analyse_audio(path, silence_db, min_pause)
    except (ScreenError, subprocess.TimeoutExpired) as error:
        result["error"] = str(error)
        return result
    result["duration_s"] = round(duration, 3)
    for key in ("integrated_lufs", "lra_lu", "true_peak_dbtp"):
        result[key] = audio.get(key)
    result.update(pause_structure(audio["silences"], duration))
    flags = []
    if not result["speech_found"]:
        flags.append("no speech found above the silence threshold")
    if result.get("true_peak_dbtp") is not None and result["true_peak_dbtp"] > -1.0:
        flags.append(f"true peak {result['true_peak_dbtp']} dBTP (possible clipping)")
    if result["pause_max_s"] > long_pause:
        flags.append(f"internal pause of {result['pause_max_s']} s")
    script = take.get("script")
    if script:
        speaking = result["active_s"] - sum(result["pause_list_s"])
        result["syllables_per_s"] = round(syllables(script) / speaking, 2) if speaking > 0.1 else None
    if script and take.get("transcript_text") is not None:
        result["transcript"] = take["transcript_text"]
        result.update(word_errors(script, take["transcript_text"]))
        if result["wer"] > max_wer:
            flags.append(f"off-script: WER {result['wer']} (listen for hallucinated or dropped words)")
    elif script:
        result["wer"] = None
        flags.append("no transcript: script match not checked")
    if take.get("external"):
        result["external"] = {"source": "supplied, not measured by voice_screen", **take["external"]}
    result["flags"] = flags
    return result


def load_manifest(path):
    path = Path(path)
    data = json.loads(path.read_text())
    takes = data.get("takes") if isinstance(data, dict) else data
    if not isinstance(takes, list) or not takes:
        raise ScreenError(f"{path}: expected {{\"takes\": [...]}}")
    base = path.resolve().parent
    out = []
    for t in takes:
        t = dict(t)
        if "file" not in t:
            raise ScreenError(f"{path}: every take needs a file")
        t["file"] = str(Path(t["file"]) if Path(t["file"]).is_absolute() else base / t["file"])
        if t.get("transcript"):
            tp = Path(t["transcript"])
            tp = tp if tp.is_absolute() else base / tp
            t["transcript_text"] = read_transcript(tp) if tp.exists() else t["transcript"]
        out.append(t)
    return out


def fmt(v, spec):
    return "-" if v is None else format(v, spec)


def table(results):
    head = f"{'take':<16} {'dur s':>6} {'LUFS':>6} {'TP':>5} {'lead':>5} {'tail':>5} {'pauses':>6} {'max':>5} {'syl/s':>5} {'WER':>5}  flags"
    rows = [head, "-" * len(head)]
    for r in results:
        if "error" in r:
            rows.append(f"{r['id']:<16} ERROR {r['error']}")
            continue
        rows.append(f"{r['id'][:16]:<16} {r['duration_s']:>6.2f} {fmt(r['integrated_lufs'], '6.1f'):>6} "
                    f"{fmt(r['true_peak_dbtp'], '5.1f'):>5} {r['lead_silence_s']:>5.2f} {r['tail_silence_s']:>5.2f} "
                    f"{r['pauses']:>6} {r['pause_max_s']:>5.2f} {fmt(r.get('syllables_per_s'), '5.1f'):>5} "
                    f"{fmt(r.get('wer'), '5.2f'):>5}  {'; '.join(r['flags'])}")
    return "\n".join(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("takes", nargs="*", help="take files (or use --manifest)")
    ap.add_argument("--manifest")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--script", help="script text for every positional take")
    g.add_argument("--script-file")
    ap.add_argument("--transcript", action="append", default=[],
                    help="transcript file per positional take, in the same order")
    ap.add_argument("--json", help="write the results as JSON")
    ap.add_argument("--silence-db", type=float, default=-40.0)
    ap.add_argument("--min-pause", type=float, default=0.12, help="shortest silence counted as a pause, seconds")
    ap.add_argument("--long-pause", type=float, default=1.0, help="flag internal pauses longer than this, seconds")
    ap.add_argument("--max-wer", type=float, default=0.15, help="flag takes whose WER exceeds this")
    args = ap.parse_args(argv)
    if bool(args.manifest) == bool(args.takes):
        ap.error("give take files or --manifest, not both")
    if args.transcript and len(args.transcript) != len(args.takes):
        ap.error("give one --transcript per take, in order")
    need_tools()
    try:
        if args.manifest:
            takes = load_manifest(args.manifest)
        else:
            script = Path(args.script_file).read_text().strip() if args.script_file else args.script
            takes = []
            for i, f in enumerate(args.takes):
                t = {"file": f, "script": script}
                if args.transcript:
                    t["transcript_text"] = read_transcript(args.transcript[i])
                takes.append(t)
    except (ScreenError, OSError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    results = [screen_take(t, args.silence_db, args.min_pause, args.max_wer, args.long_pause) for t in takes]
    print(BANNER)
    print()
    print(table(results))
    if args.json:
        Path(args.json).write_text(json.dumps({"notice": BANNER, "settings": {
            "silence_db": args.silence_db, "min_pause_s": args.min_pause, "max_wer": args.max_wer,
            "long_pause_s": args.long_pause}, "takes": results}, ensure_ascii=False, indent=2) + "\n")
    return 1 if any("error" in r for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
