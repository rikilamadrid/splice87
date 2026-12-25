"""Voice Lab continuity worker: joins generated clips into one reading, and measures whether a reading starts again.

Runs in the engine environment (it needs numpy; it never loads a speech model), started by scripts/voice_continuity.py:

  <engine python> continuity_worker.py JOB.json RESULT.json

JOB.json {"assemble": [{"out", "pieces": [{"id", "file", "gain_db", "gap_s", "trim_db"}]}], "measure": [{"id", "audio",
"words": [[start, end, text]], "units": [{"id", "text"}] or null, "joins_by_gap_s": null or seconds}]}

assemble: every clip is cut to its audible part (`trim_db` under its loud parts; a soft cut keeps breaths), faded at the
edges and placed after `gap_s` of silence. The result lists where each clip landed.

measure: the sentences of a reading, timed by aligning its script to a local transcription, and what happens at every
boundary between two of them. A boundary is a "join" where two units (paragraphs) meet, whether or not two generated
clips meet there, so one uninterrupted reading is measured at the same places as a stitched one; every other boundary
is "inside". For a genuine recording without a script, `joins_by_gap_s` calls the longer pauses joins.
- pitch_restart_st / level_restart_db: the first 200 ms of voiced sound (500 ms of speech) after the pause against the
  last before it. Positive is a voice that starts again higher or louder.
- pitch_step_st / level_step_db / rate_step: whole sentence against whole sentence.
- gap_s and breath (at least 100 ms of unvoiced noise well above the pause's own floor).
- drift: the last third of the reading against the first.
Measurements, not listening: they admit a reading to a listening test and never approve it.
"""
import json
import re
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import prosody_worker as P  # noqa: E402

SR = 48000
HEAD_S, TAIL_S = 0.06, 0.16
FADE_IN_S, FADE_OUT_S = 0.012, 0.07


def read(path, sr=SR):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-ac", "1", "-ar", str(sr), "-f", "f32le",
                          "-"], check=True, capture_output=True, timeout=600).stdout
    return np.frombuffer(raw, "<f4").astype(np.float64)


def write24(path, x, sr=SR):
    v = np.clip(np.round(x * (2 ** 23 - 1)), -(2 ** 23), 2 ** 23 - 1).astype("<i4")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(3)
        w.setframerate(sr)
        w.writeframes(v.view(np.uint8).reshape(-1, 4)[:, :3].tobytes())


def audible(x, sr, under_db):
    """(start, end) samples of the audible part: `under_db` below the clip's loud parts."""
    h = sr // 100
    n = len(x) // h
    if n < 5:
        return 0, len(x)
    e = 20 * np.log10(np.sqrt((x[:n * h].reshape(n, h) ** 2).mean(1)) + 1e-9)
    on = np.flatnonzero(e > np.percentile(e, 95) - under_db)
    return (max(0, int(on[0] * h - HEAD_S * sr)), min(len(x), int((on[-1] + 1) * h + TAIL_S * sr))) if len(on) else (0, len(x))


def assemble(job):
    out, at, places = [], 0, []
    for k, p in enumerate(job["pieces"]):
        x = read(p["file"])
        a, b = audible(x, SR, float(p.get("trim_db") or 45))
        x = x[a:b] * 10 ** (float(p.get("gain_db") or 0) / 20)
        i, o = min(len(x), int(FADE_IN_S * SR)), min(len(x), int(FADE_OUT_S * SR))
        x[:i] *= np.linspace(0, 1, i)
        x[len(x) - o:] *= np.linspace(1, 0, o)
        gap = int(round(float(p.get("gap_s") or 0) * SR)) if k else int(0.3 * SR)
        out += [np.zeros(gap), x]
        at += gap
        places.append({"id": p["id"], "start": round(at / SR, 3), "end": round((at + len(x)) / SR, 3)})
        at += len(x)
    write24(job["out"], np.concatenate(out + [np.zeros(int(0.4 * SR))]))
    return {"out": job["out"], "places": places, "seconds": round(at / SR + 0.4, 3)}


def syllables(text):
    n = 0
    for w in re.findall(r"[^\W\d_][\w'’]*|\d+", text.lower()):
        c = len(re.findall(r"[aeiouyáéíóúü]+", w))
        n += max(1, c - (1 if c > 1 and re.search(r"[^aeiouyl]e$", w) else 0))
    return n


def split_sentences(words):
    out, cur = [], []
    for w in words:
        cur.append(w)
        if re.search(r"[.!?…][\"'”’)*]*$", w[2]):
            out.append(cur)
            cur = []
    return out + ([cur] if cur else [])


def measure(item):
    x = read(item["audio"], P.SR).astype(np.float32)
    f0, lev = P.f0_and_level(x)
    voiced = f0[~np.isnan(f0)]
    if len(voiced) < 20:
        return {"id": item["id"], "error": "too little voiced speech to measure"}
    med = float(np.median(voiced))
    f0[(f0 > med * 1.9) | (f0 < med * 0.52)] = np.nan          # octave slips
    top = float(np.percentile(lev, 95))
    speech = lev > top - 30
    sents = []                                                 # (unit index, text, start, end)
    if item.get("units"):
        flat = [(ui, s) for ui, u in enumerate(item["units"]) for s in u["sentences"]]
        words, owner = [], []
        for si, (_, s) in enumerate(flat):
            words += s.split()
            owner += [si] * len(s.split())
        times = P.align(words, item["words"])
        for si, (ui, s) in enumerate(flat):
            t = [times[i] for i, o in enumerate(owner) if o == si and times[i]]
            sents.append((ui, s, t[0][0], t[-1][1]) if t else (ui, s, None, None))
    else:
        sents = [(0, " ".join(w[2] for w in s), s[0][0], s[-1][1]) for s in split_sentences(item["words"])]
    lost = [s for _, s, a, _ in sents if a is None]
    sents = [s for s in sents if s[2] is not None and s[3] > s[2]]

    def pause(a, b):
        """The longest run without speech around the boundary, in frames."""
        lo, hi = max(0, int(a * 100) - 25), min(len(speech), int(b * 100) + 25)
        best, i = (int(a * 100), max(int(a * 100), int(b * 100))), lo
        size = 0
        while i < hi:
            if speech[i]:
                i += 1
                continue
            j = i
            while j < hi and not speech[j]:
                j += 1
            if j - i > size:
                best, size = (i, j), j - i
            i = j
        return best, size

    def edge(frames, arr, n, last):
        v = arr[frames]
        v = v[~np.isnan(v)] if arr is f0 else v[speech[frames]]
        return (v[-n:] if last else v[:n]) if len(v) else None
    power = lambda v: float(10 * np.log10(np.mean(10 ** (v / 10))))  # noqa: E731
    bounds, cuts = [], [max(0, int(sents[0][2] * 100))] if sents else []
    for s, t in zip(sents, sents[1:]):
        (a, b), n = pause(s[3], t[2])
        cuts += [a, b]
        before, after = slice(max(0, a - 150), a), slice(b, b + 150)
        fb, fa = edge(before, f0, 20, True), edge(after, f0, 20, False)
        lb, la = edge(before, lev, 50, True), edge(after, lev, 50, False)
        inner = slice(a + 2, max(a + 2, b - 2))
        hiss = (lev[inner] > np.percentile(lev[inner], 15) + 8) & np.isnan(f0[inner]) if n > 12 else np.array([])
        run = most = 0
        for z in hiss:
            run = run + 1 if z else 0
            most = max(most, run)
        gap = n / 100
        by_gap = item.get("joins_by_gap_s")
        bounds.append({"at": round(b / 100, 2), "kind": ("join" if gap >= by_gap else "inside") if by_gap else
                       ("join" if s[0] != t[0] else "inside"),
                       "words": s[1].split()[-1] + " | " + " ".join(t[1].split()[:3]), "gap_s": round(gap, 2),
                       "breath": bool(most >= 10),
                       "pitch_restart_st": round(float(P.semis(np.median(fa), np.median(fb))), 2)
                       if fa is not None and fb is not None and min(len(fa), len(fb)) >= 5 else None,
                       "level_restart_db": round(power(la) - power(lb), 2) if la is not None and lb is not None else None})
    cuts.append(min(len(lev), int(sents[-1][3] * 100) + 10) if sents else 0)
    rows = []
    for (ui, s, _, _), a, b in zip(sents, cuts[::2], cuts[1::2]):
        q = slice(a, max(a + 1, b))
        f, on = f0[q][~np.isnan(f0[q])], speech[q]
        rows.append({"unit": ui, "text": s, "start": a / 100, "end": b / 100,
                     "pitch_hz": round(float(np.median(f)), 1) if len(f) >= 8 else None,
                     "level_db": round(power(lev[q][on]), 2) if on.sum() >= 15 else None,
                     "rate": round(syllables(s) / (on.sum() / 100), 2) if on.sum() >= 15 else None})
    for k, b in enumerate(bounds):
        s, t = rows[k], rows[k + 1]
        b["pitch_step_st"] = round(float(P.semis(t["pitch_hz"], s["pitch_hz"])), 2) if s["pitch_hz"] and t["pitch_hz"] else None
        b["level_step_db"] = round(t["level_db"] - s["level_db"], 2) if None not in (s["level_db"], t["level_db"]) else None
        b["rate_step"] = round(t["rate"] - s["rate"], 2) if None not in (s["rate"], t["rate"]) else None
    third = len(lev) // 3
    head, tail = slice(0, third), slice(len(lev) - third, len(lev))
    drift = {"pitch_st": round(float(P.semis(np.nanmedian(f0[tail]), np.nanmedian(f0[head]))), 2),
             "level_db": round(power(lev[tail][speech[tail]]) - power(lev[head][speech[head]]), 2)}
    for key, rnd in (("rate", 2),):
        r = [z[key] for z in rows if z[key]]
        n = max(1, len(r) // 3)
        drift[key] = round(float(np.mean(r[-n:]) - np.mean(r[:n])), rnd) if r else None
    return {"id": item["id"], "seconds": round(len(x) / P.SR, 2), "pitch_hz": round(med, 1), "sentences": rows,
            "sentences_not_found": lost, "boundaries": bounds, "drift": drift}


def main(job_path, result_path):
    job, res = json.loads(Path(job_path).read_text()), {"assemble": [], "measure": []}
    for kind, fn in (("assemble", assemble), ("measure", measure)):
        for it in job.get(kind) or []:
            try:
                res[kind].append(fn(it))
            except Exception as e:  # noqa: BLE001 - one bad item must not lose the others
                res[kind].append({"id": it.get("id"), "out": it.get("out"), "error": f"{type(e).__name__}: {e}"[:400]})
    Path(result_path).write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
