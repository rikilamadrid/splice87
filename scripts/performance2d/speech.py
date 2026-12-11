"""From a dialogue take to performance events: syllables, stress, visemes and accent beats.

Word timestamps give where each word sits; the loudness envelope gives where its syllables actually peak;
the text gives which syllable is stressed and which vowel shapes the mouth. Spanish rules are built in
(orthographic stress and diphthongs); other languages fall back to vowel groups. Standard library only.
"""
import json
import re
import unicodedata

VOWELS = "aeiouáéíóúü"
STRONG = "aeoáéóíú"            # accented i/u break a diphthong (hiatus)
ACCENTED = "áéíóú"
CLOSURE = set("mbpv")
LABIODENTAL = set("f")


def _norm(word):
    return re.sub(r"[^a-záéíóúüñ]", "", word.lower())


def syllables_es(word):
    """Approximate Spanish syllable nuclei: list of (vowel_group, onset_consonants)."""
    w = _norm(word)
    if not w:
        return []
    groups = []
    i = 0
    onset = ""
    while i < len(w):
        ch = w[i]
        if ch in VOWELS:
            g = ch
            j = i + 1
            while j < len(w) and w[j] in VOWELS:
                a, b = g[-1], w[j]
                # two strong vowels, or an accented weak vowel, make a hiatus (two syllables)
                if (a in STRONG and b in STRONG) or b in "íú" or a in "íú":
                    break
                g += b
                j += 1
            groups.append((g, onset))
            onset = ""
            i = j
        else:
            onset += ch
            i += 1
    # 'qu' and 'gu' + e/i: the u is silent
    fixed = []
    for g, on in groups:
        if on.endswith(("q", "g")) and g.startswith("u") and len(g) > 1 and g[1] in "eiéí":
            g = g[1:]
        fixed.append((g, on))
    return fixed


def stress_index_es(word):
    w = _norm(word)
    syl = syllables_es(w)
    if not syl:
        return -1
    for k, (g, _) in enumerate(syl):
        if any(c in ACCENTED for c in g):
            return k
    if len(syl) == 1:
        return 0
    return len(syl) - 2 if w[-1] in "aeiouns" else len(syl) - 1


def vowel_of(group):
    base = unicodedata.normalize("NFD", group)
    base = "".join(c for c in base if unicodedata.category(c) != "Mn")
    for v in "aoeiu":        # strongest vowel shapes the mouth
        if v in base:
            return v
    return base[:1] or "a"


def viseme_for(vowel, onset, level):
    """A small Spanish viseme family: rest, MBP, FV, A, E, I, O, U, with a size from loudness."""
    if vowel == "a":
        v = "A" if level > 0.45 else "E"
    elif vowel == "e":
        v = "E"
    elif vowel == "i":
        v = "I"
    elif vowel == "o":
        v = "O"
    else:
        v = "U"
    return v


class Syllable:
    __slots__ = ("t0", "t", "t1", "vowel", "onset", "stressed", "level", "pitch", "word", "line")

    def __init__(self, **kw):
        for k in self.__slots__:
            setattr(self, k, kw.get(k))

    def as_dict(self):
        return {k: getattr(self, k) for k in self.__slots__}


def _get(d, *names, default=None):
    for n in names:
        if n in d and d[n] is not None:
            return d[n]
    return default


def load_cues(path_or_obj):
    """Read a dialogue cue file into [{"who", "start", "end", "text", "words": [{"w", "start", "end"}], ...}].

    Accepts common shapes: a list of lines, or {"lines": [...]}/{"lineas": [...]}/{"cues": [...]}, with
    English or Spanish keys (character/personaje/speaker, start/inicio, end/fin, text/texto, words/palabras).
    """
    obj = path_or_obj
    if isinstance(path_or_obj, str):
        with open(path_or_obj, encoding="utf-8") as fh:
            obj = json.load(fh)
    lines = obj if isinstance(obj, list) else _get(obj, "lines", "lineas", "líneas", "cues", "replicas", "réplicas", default=[])
    offset = 0.0 if isinstance(obj, list) else float(_get(obj, "offset", "desfase", default=0.0) or 0.0)
    out = []
    for i, ln in enumerate(lines):
        who = _get(ln, "character", "personaje", "speaker", "who", "rol", "role", default="?")
        st = float(_get(ln, "start", "inicio", "inicio_s", "start_s", "t0", default=0.0)) + offset
        en = float(_get(ln, "end", "fin", "fin_s", "end_s", "t1", default=st)) + offset
        words = []
        for w in _get(ln, "words", "palabras", default=[]) or []:
            words.append({"w": str(_get(w, "word", "palabra", "text", "texto", "w", default="")),
                          "start": float(_get(w, "start", "start_s", "inicio", "inicio_s", "t0", default=st - offset)) + offset,
                          "end": float(_get(w, "end", "end_s", "fin", "fin_s", "t1", default=en - offset)) + offset})
        text = _get(ln, "text", "texto", "line", default=" ".join(w["w"] for w in words))
        rec = {"index": i, "who": str(who), "start": st, "end": en, "text": text, "words": words}
        for k, v in ln.items():
            if k not in rec and not isinstance(v, (list, dict)):
                rec.setdefault("meta", {})[k] = v
        out.append(rec)
    out.sort(key=lambda r: r["start"])
    return out


def words_from_text(text, start, end, feats=None):
    """Spread a line's words over its voiced spans when a take has no word timestamps."""
    toks = [t for t in re.findall(r"[\wáéíóúüñÁÉÍÓÚÜÑ]+", text or "")]
    if not toks:
        return []
    spans = feats.onsets(start, end) if feats else [(start, end)]
    spans = [s for s in spans if s[1] - s[0] > 0.05] or [(start, end)]
    total = sum(b - a for a, b in spans)
    weights = [max(1, len(syllables_es(t))) for t in toks]
    W = float(sum(weights))
    out = []
    acc = 0.0
    for t, wgt in zip(toks, weights):
        a = acc / W * total
        acc += wgt
        b = acc / W * total
        out.append({"w": t, "start": _span_time(spans, a), "end": _span_time(spans, b)})
    return out


def _span_time(spans, x):
    for a, b in spans:
        if x <= b - a:
            return a + x
        x -= b - a
    return spans[-1][1]


def syllable_events(line, feats=None):
    """Timed syllables of one line, nuclei snapped to loudness peaks when audio features are given."""
    words = line["words"] or words_from_text(line["text"], line["start"], line["end"], feats)
    out = []
    for w in words:
        syl = syllables_es(w["w"])
        if not syl:
            continue
        si = stress_index_es(w["w"])
        a, b = w["start"], max(w["end"], w["start"] + 0.06)
        n = len(syl)
        even = [a + (k + 0.45) * (b - a) / n for k in range(n)]
        times = even
        if feats is not None:
            pk = feats.peaks(a, b, min_gap=max(0.06, (b - a) / (n + 1) * 0.8))
            if len(pk) >= n:
                best = sorted(sorted(pk, key=lambda p: -p[0])[:n], key=lambda p: p[1])
                times = [p[1] for p in best]
            elif pk:
                times = [min(pk, key=lambda p: abs(p[1] - e))[1] if abs(min(pk, key=lambda p: abs(p[1] - e))[1] - e) < (b - a) / n * 0.5 else e for e in even]
        for k, ((g, onset), t) in enumerate(zip(syl, times)):
            lv = feats.level_at(t) if feats else 0.7
            pitch = feats.pitch[feats.index(t)] if feats and feats.pitch else 0.0
            t0 = a + k * (b - a) / n
            t1 = a + (k + 1) * (b - a) / n
            out.append(Syllable(t0=t0, t=t, t1=t1, vowel=vowel_of(g), onset=onset, stressed=(k == si), level=lv,
                                pitch=pitch, word=w["w"], line=line.get("index")))
    return out


def accents(syls, top=0.35, min_gap=0.45):
    """The strongest stressed syllables (beats for a hand, a nod, a pupil flare), spaced apart."""
    if not syls:
        return []
    score = []
    pitches = sorted(s.pitch for s in syls if s.pitch)
    pmed = pitches[len(pitches) // 2] if pitches else 0.0
    for s in syls:
        sc = s.level + (0.35 if s.stressed else 0.0) + (0.25 * (s.pitch / pmed - 1.0) if pmed and s.pitch else 0.0)
        score.append((sc, s))
    score.sort(key=lambda x: -x[0])
    keep = []
    limit = max(1, int(len([s for s in syls if s.stressed]) * (1.0 - top) + 1))
    for sc, s in score:
        if not s.stressed and sc < 0.9:
            continue
        if all(abs(s.t - k.t) >= min_gap for k in keep):
            keep.append(s)
        if len(keep) >= limit:
            break
    return sorted(keep, key=lambda s: s.t)


def pitch_peak(syls):
    """The syllable carrying the line's highest pitch (where a pose should hit)."""
    voiced = [s for s in syls if s.pitch]
    return max(voiced, key=lambda s: s.pitch) if voiced else (max(syls, key=lambda s: s.level) if syls else None)


def viseme_keys(syls, line_end, rest="rest", close_gap=0.16):
    """(time, viseme, openness) keys for a mouth: closures on m/b/p onsets, vowel shapes on nuclei, rest in gaps."""
    keys = []
    prev_end = None
    for s in syls:
        if prev_end is not None and s.t0 - prev_end > close_gap:
            keys.append((prev_end + 0.03, rest, 0.0))
        on = s.onset[-1:] if s.onset else ""
        if on in CLOSURE:
            keys.append((max(s.t0, s.t - 0.09), "MBP", 0.0))
        elif on in LABIODENTAL:
            keys.append((max(s.t0, s.t - 0.08), "FV", 0.2))
        keys.append((s.t - 0.035, viseme_for(s.vowel, s.onset, s.level), min(1.0, 0.35 + s.level * (1.25 if s.stressed else 0.9))))
        prev_end = s.t1
    if syls:
        keys.append((line_end + 0.02, rest, 0.0))
    keys.sort(key=lambda k: k[0])
    return keys


def syllables_from_audio(line, feats, seed=0):
    """Syllables from loudness peaks alone (a scratch take without text or word timings). Brighter peaks
    read as front vowels, darker as rounded, the loudest as open; the strongest third are stressed."""
    pk = feats.peaks(line["start"], line["end"], min_gap=0.11)
    if not pk:
        return []
    levels = sorted(lv for lv, _ in pk)
    cut = levels[int(len(levels) * 0.66)] if len(levels) > 2 else levels[-1]
    out = []
    for k, (lv, t) in enumerate(pk):
        br = feats.bright[feats.index(t)] if feats.bright else 0.5
        if lv > 0.75:
            v = "a"
        elif br > 0.55:
            v = "i" if br > 0.7 else "e"
        elif br < 0.3:
            v = "u" if lv < 0.4 else "o"
        else:
            v = "a" if (k + seed) % 3 == 0 else "e"
        on = "m" if (k + seed) % 7 == 3 else ""
        t0 = max(line["start"], t - 0.08)
        t1 = min(line["end"], t + 0.1)
        out.append(Syllable(t0=t0, t=t, t1=t1, vowel=v, onset=on, stressed=lv >= cut, level=lv,
                            pitch=feats.pitch[feats.index(t)] if feats.pitch else 0.0, word="", line=line.get("index")))
    return out
