"""Voice Lab prosody worker: measures how a narration (or a real recording) shapes its sentences.

Runs in the engine environment (it needs numpy), started by `voice_lab.py prosody`. Input: a job JSON with items,
each a 16 kHz mono WAV, the words a local whisper.cpp heard with their times, the script's sentences (with the words
meant to be stressed) and optional join times. Output: per-sentence and overall measurements. Measurements only:
none of this is listening, and no number here approves or rejects a take.

Per sentence
- closure_st: pitch of the sentence's last word (its final third) against the sentence's median, in semitones.
  Negative is a fall (a closed statement); near zero or positive is a sentence that does not end.
- reset_st: pitch at the start of the next sentence against the end of this one. A positive reset is how a listener
  hears a new thought begin.
- gap_s: silence from this sentence's last word to the next sentence's first.
- emphasis: for each intended word, its prominence rank among the sentence's words (1 = most prominent), from its
  pitch peak and level against the sentence.
Overall: words per phrase and phrase length (speech between silences of 150 ms or more), pitch spread, and for each
join a level and pitch step across it, or "in silence" when the join falls in a pause.
"""
import difflib
import json
import re
import statistics as st
import sys
import wave

import numpy as np

SR = 16000
HOP = 160            # 10 ms
WIN = 640            # 40 ms
FMIN, FMAX = 65, 400


def load(path):
    with wave.open(path, "rb") as w:
        if w.getframerate() != SR or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError(f"{path}: expected 16 kHz mono 16-bit")
        x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    return x


def f0_and_level(x):
    """Autocorrelation pitch per 10 ms frame (NaN when unvoiced) and frame level in dBFS."""
    lo, hi = SR // FMAX, SR // FMIN
    n = max(0, (len(x) - WIN) // HOP)
    f0 = np.full(n, np.nan)
    lev = np.full(n, -120.0)
    for i in range(n):
        fr = x[i * HOP:i * HOP + WIN]
        fr = fr - fr.mean()
        rms = float(np.sqrt(np.mean(fr * fr)))
        lev[i] = 20 * np.log10(rms + 1e-9)
        if rms < 0.008:
            continue
        spec = np.fft.rfft(fr, 2 * WIN)
        ac = np.fft.irfft(spec * np.conj(spec))[:WIN]
        ac = ac / (ac[0] + 1e-12)
        seg = ac[lo:hi]
        k = int(np.argmax(seg))
        if seg[k] > 0.45:
            f0[i] = SR / (lo + k)
    return f0, lev


def semis(a, b):
    return 12.0 * np.log2(a / b)


def norm(w):
    return re.sub(r"[^\w']+", "", w.lower())


def align(script_words, heard):
    """Map each script word to the time of the word whisper heard, by sequence alignment of normalised words."""
    a = [norm(w) for w in script_words]
    b = [norm(h[2]) for h in heard]
    times = [None] * len(a)
    sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    for blk in sm.get_matching_blocks():
        for k in range(blk.size):
            times[blk.a + k] = (heard[blk.b + k][0], heard[blk.b + k][1])
    for i, t in enumerate(times):          # fill gaps by interpolation between known neighbours
        if t is None:
            prev = next((times[j] for j in range(i - 1, -1, -1) if times[j]), None)
            nxt = next((times[j] for j in range(i + 1, len(times)) if times[j]), None)
            if prev and nxt:
                times[i] = (prev[1], nxt[0])
    return times


def frames(f0, a, b):
    s = f0[max(0, int(a * 100)):max(0, int(b * 100))]
    return s[~np.isnan(s)]


def analyse(item):
    x = load(item["audio"])
    f0, lev = f0_and_level(x)
    voiced = f0[~np.isnan(f0)]
    if len(voiced) < 20:
        return {"id": item["id"], "error": "too little voiced speech to measure"}
    med = float(np.median(voiced))
    sents = item["sentences"]
    words, owner, targets = [], [], []
    for si, s in enumerate(sents):
        ws = s["text"].split()
        for w in ws:
            words.append(w)
            owner.append(si)
        targets.append({norm(t) for t in s.get("emphasis", [])})
    times = align(words, item["words"])
    out = []
    for si, s in enumerate(sents):
        idx = [i for i, o in enumerate(owner) if o == si and times[i]]
        if not idx:
            out.append({"sentence": si, "text": s["text"], "matched": False})
            continue
        start, end = times[idx[0]][0], times[idx[-1]][1]
        body = frames(f0, start, end)
        last = frames(f0, *times[idx[-1]])
        rec = {"sentence": si, "text": s["text"], "start": round(start, 2), "end": round(end, 2), "matched": True}
        if len(body) >= 5 and len(last) >= 3:
            tail = np.median(last[-max(3, len(last) // 3):])
            rec["closure_st"] = round(float(semis(tail, np.median(body))), 2)
            rec["_tail"] = float(tail)
        # prominence of each word: pitch peak (st over sentence median) + level (dB over sentence median) / 3
        prom = []
        bmed = np.median(body) if len(body) else med
        lv = lev[int(start * 100):int(end * 100)]
        lmed = float(np.median(lv)) if len(lv) else -40
        rates = [(times[i][1] - times[i][0]) / max(1, len(norm(words[i]))) for i in idx]
        rmed = float(np.median(rates)) or 0.05
        for i, rate in zip(idx, rates):
            fr = frames(f0, *times[i])
            ll = lev[int(times[i][0] * 100):max(int(times[i][0] * 100) + 1, int(times[i][1] * 100))]
            # stress = pitch peak (st) + level (dB / 3) + lengthening (3 per doubling of time per letter)
            p = ((float(semis(np.max(fr), bmed)) if len(fr) else 0.0) + (float(np.max(ll)) - lmed) / 3.0
                 + 3.0 * float(np.log2(max(rate, 1e-3) / rmed)))
            prom.append((p, norm(words[i])))
        ranks = sorted(prom, key=lambda z: -z[0])
        if targets[si]:
            rec["emphasis"] = {t: next((r + 1 for r, z in enumerate(ranks) if z[1] == t), None) for t in targets[si]}
            rec["emphasis_best_rank"] = min((v for v in rec["emphasis"].values() if v), default=None)
        rec["most_prominent"] = ranks[0][1] if ranks else None
        out.append(rec)
    for a, b in zip(out, out[1:]):
        if a.get("matched") and b.get("matched"):
            a["gap_s"] = round(b["start"] - a["end"], 2)
            head = frames(f0, b["start"], b["start"] + 0.3)
            if "_tail" in a and len(head) >= 3:
                a["reset_st"] = round(float(semis(np.median(head[:max(3, len(head) // 2)]), a["_tail"])), 2)
    for r in out:
        r.pop("_tail", None)
    # phrases: speech between silences >= 150 ms (level 30 dB under the loud frames)
    valid = lev[lev > -100]
    loud = np.percentile(valid, 95) if len(valid) else -20
    floor = np.percentile(valid, 10) if len(valid) else -90
    thr = max(loud - 30, floor + 0.35 * (loud - floor))   # a noisy room must not count as speech
    speech = lev > thr
    runs, cur, gap = [], 0, 0
    for v in speech:
        if v:
            cur += 1 + gap if cur else 1
            gap = 0
        elif cur:
            gap += 1
            if gap >= 15:
                runs.append(cur)
                cur, gap = 0, 0
    if cur:
        runs.append(cur)
    runs = [r / 100 for r in runs if r >= 25]
    nwords = len(words)
    joins = []
    for t in item.get("joins", []):
        k = int(t * 100)
        if k < 6 or k > len(lev) - 6:
            continue
        before, after = lev[k - 5:k], lev[k:k + 5]
        if max(before.max(), after.max()) < thr:
            joins.append({"t": round(t, 2), "in_silence": True})
            continue
        fb, fa = f0[k - 5:k], f0[k:k + 5]
        fb, fa = fb[~np.isnan(fb)], fa[~np.isnan(fa)]
        joins.append({"t": round(t, 2), "in_silence": False,
                      "level_step_db": round(float(after.mean() - before.mean()), 1),
                      "pitch_step_st": round(float(semis(np.median(fa), np.median(fb))), 2)
                      if len(fb) and len(fa) else None})
    closures = [r["closure_st"] for r in out if "closure_st" in r]
    resets = [r["reset_st"] for r in out if "reset_st" in r]
    emph = [r["emphasis_best_rank"] for r in out if r.get("emphasis")]
    return {"id": item["id"], "sentences": out, "summary": {
        "sentences": len(sents), "matched": sum(1 for r in out if r.get("matched")),
        "closure_st_median": round(st.median(closures), 2) if closures else None,
        "closed_share": round(sum(1 for c in closures if c <= -1.0) / len(closures), 2) if closures else None,
        "reset_st_median": round(st.median(resets), 2) if resets else None,
        "reset_share": round(sum(1 for r in resets if r >= 1.0) / len(resets), 2) if resets else None,
        "emphasis_hit_share": round(sum(1 for e in emph if e == 1) / len(emph), 2) if emph else None,
        "emphasis_top2_share": round(sum(1 for e in emph if e and e <= 2) / len(emph), 2) if emph else None,
        "phrases": len(runs), "phrase_s_mean": round(sum(runs) / len(runs), 2) if runs else None,
        "words_per_phrase": round(nwords / len(runs), 1) if runs else None,
        "pitch_spread_st": round(float(np.std(semis(voiced, med))), 2),
        "joins": len(joins), "joins_in_speech": sum(1 for j in joins if not j["in_silence"]),
        "join_level_step_db_max": max((abs(j["level_step_db"]) for j in joins if not j["in_silence"]), default=None),
    }, "joins": joins}


def main(job_path, result_path):
    job = json.load(open(job_path))
    res = []
    for it in job["items"]:
        try:
            res.append(analyse(it))
        except Exception as e:  # noqa: BLE001 - one bad item must not lose the others
            res.append({"id": it.get("id"), "error": f"{type(e).__name__}: {e}"})
    json.dump({"ok": True, "items": res}, open(result_path, "w"), indent=1)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
