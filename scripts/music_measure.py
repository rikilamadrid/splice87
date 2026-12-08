#!/usr/bin/env python3
"""Music splice and segment measurements (SPLICE87 skill; promoted
from a production tool, unchanged in behaviour). ffmpeg + Python stdlib only.
Use it to design music edits: loudness and band balance either side of a splice, chroma similarity
with the natural continuation, and the strongest onset within +-80 ms to put the join just before it.

Audio never leaves this machine. Nothing here is a listening judgement.

Usage:
  music_measure.py TRACK SEGMENTS_JSON OUT_JSON
SEGMENTS_JSON: {"segments": [[src_in, src_out], ...], "splices": [[src_out_A, src_in_B], ...]}

Measures:
  - whole track: integrated LUFS, LRA, true peak (ebur128), short-term loudness per second;
  - per segment: integrated, max/median short-term, crest factor (peak-RMS, astats),
    band RMS relative to full band (<120 Hz, 2-5 kHz, >8 kHz);
  - per splice: 2 s before / after short-term loudness and band balance, chroma
    (12 pitch classes, Goertzel) cosine similarity, and the strongest onset within
    +-80 ms of each side (to put the join just before the transient).
"""
import array, json, math, re, subprocess, sys

SR = 11025


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def ebur(track, ss=None, t=None):
    cmd = ['ffmpeg', '-hide_banner', '-nostats', '-loglevel', 'verbose']
    if ss is not None:
        cmd += ['-ss', f'{ss:.3f}', '-t', f'{t:.3f}']
    cmd += ['-i', track, '-map', '0:a', '-af', 'ebur128=peak=true', '-f', 'null', '-']
    err = run(cmd).stderr
    st = []
    for m in re.finditer(r't: *([\d.]+) .*?M: *(-?[\d.]+) S: *(-?[\d.]+)', err):
        st.append((float(m.group(1)), float(m.group(2)), float(m.group(3))))
    summ = err[err.rfind('Summary:'):]
    g = lambda pat: float(re.search(pat, summ, re.S).group(1)) if re.search(pat, summ, re.S) else None
    return dict(I=g(r'I:\s+(-?[\d.]+) LUFS'), LRA=g(r'LRA:\s+([\d.]+) LU'),
                TP=g(r'True peak:\s+Peak:\s+(-?[\d.]+)'), frames=st)


def astats(track, ss, t, af=''):
    chain = (af + ',' if af else '') + 'pan=mono|c0=0.5*c0+0.5*c1,astats=metadata=0'
    err = run(['ffmpeg', '-hide_banner', '-nostats', '-ss', f'{ss:.3f}', '-t', f'{t:.3f}', '-i', track,
               '-map', '0:a', '-af', chain, '-f', 'null', '-']).stderr
    pk = re.search(r'Peak level dB: (-?[\d.inf]+)', err)
    rm = re.search(r'RMS level dB: (-?[\d.inf]+)', err)
    f = lambda m: float(m.group(1)) if m and 'inf' not in m.group(1) else -120.0
    return f(pk), f(rm)


def pcm(track, ss, t):
    p = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{max(0, ss):.4f}', '-t', f'{t:.4f}', '-i', track,
                        '-map', '0:a', '-af', f'aresample={SR},pan=mono|c0=0.5*c0+0.5*c1',
                        '-f', 's16le', '-ac', '1', '-'], capture_output=True, check=True)
    a = array.array('h'); a.frombytes(p.stdout)
    return a


def chroma(a):
    n = len(a)
    if n == 0:
        return [0] * 12
    w = [0.5 - 0.5 * math.cos(2 * math.pi * i / (n - 1)) for i in range(n)]
    x = [a[i] * w[i] for i in range(0, n)]
    out = [0.0] * 12
    for midi in range(40, 89):  # E2..E6
        f = 440 * 2 ** ((midi - 69) / 12)
        k = 2 * math.cos(2 * math.pi * f / SR)
        s1 = s2 = 0.0
        for v in x[::1]:
            s0 = v + k * s1 - s2
            s2, s1 = s1, s0
        out[midi % 12] += s1 * s1 + s2 * s2 - k * s1 * s2
    tot = math.sqrt(sum(v * v for v in out)) or 1
    return [v / tot for v in out]


def cos(a, b):
    return round(sum(x * y for x, y in zip(a, b)), 3)


def onset(track, t_src, win=0.08):
    """Strongest energy rise (5 ms hops) within +-win of t_src; returns (offset s, rise dB).
    Decodes with 0.5 s pre-roll so decoder start-up never reads as an onset."""
    pre = 0.5
    a = pcm(track, t_src - pre, 2 * pre)
    hop = int(SR * 0.005)
    e = [10 * math.log10(sum(v * v for v in a[i:i + hop]) / hop + 1) for i in range(0, len(a) - hop, hop)]
    lo, hi = int((pre - win) / 0.005), int((pre + win) / 0.005)
    best, bi = -99, lo
    for i in range(max(lo, 4), min(hi, len(e))):
        d = e[i] - max(e[i - 4:i])
        if d > best:
            best, bi = d, i
    return round(bi * 0.005 - pre, 3), round(best, 1)


BANDS = {'low_lt120': 'lowpass=f=120,lowpass=f=120', 'presence_2k_5k': 'highpass=f=2000,lowpass=f=5000,highpass=f=2000,lowpass=f=5000',
         'air_gt8k': 'highpass=f=8000,highpass=f=8000'}


def bands(track, ss, t):
    _, full = astats(track, ss, t)
    r = {'full_rms_db': full}
    for k, af in BANDS.items():
        r[k + '_rel_db'] = round(astats(track, ss, t, af)[1] - full, 1)
    return r


def main():
    if len(sys.argv) < 4 or sys.argv[1] in ('-h', '--help'):
        print(__doc__)
        sys.exit(0 if sys.argv[1:2] in (['-h'], ['--help']) else 2)
    track, segf, outf = sys.argv[1:4]
    spec = json.load(open(segf))
    whole = ebur(track)
    st_per_s = [round(s, 1) for (tt, m, s) in whole['frames'] if abs(tt - round(tt)) < 0.051]
    res = dict(track=track, integrated_lufs=whole['I'], lra_lu=whole['LRA'], true_peak_dbtp=whole['TP'],
               short_term_lufs_per_s=st_per_s, segments=[], splices=[])
    pk, rm = astats(track, 0, 10000)
    res['crest_factor_db_whole'] = round(pk - rm, 1)
    res['whole_bands'] = bands(track, 0, 10000)
    for a, b in spec['segments']:
        e = ebur(track, a, b - a)
        sts = sorted(s for (tt, m, s) in e['frames'] if tt >= 3.0 and s > -70)
        pk, rm = astats(track, a, b - a)
        seg = dict(src_in=a, src_out=b, integrated_lufs=e['I'], true_peak_dbtp=e['TP'],
                   short_term_max=sts[-1] if sts else None, short_term_median=sts[len(sts) // 2] if sts else None,
                   crest_factor_db=round(pk - rm, 1), peak_db=pk, rms_db=rm)
        seg.update(bands(track, a, b - a))
        res['segments'].append(seg)
    for out_t, in_t in spec.get('splices', []):
        pre = ebur(track, max(0, out_t - 3), 3)
        post = ebur(track, in_t, 3)
        lastS = [s for (tt, m, s) in pre['frames']][-1] if pre['frames'] else None
        postS = [s for (tt, m, s) in post['frames']][-1] if post['frames'] else None
        ca = chroma(pcm(track, out_t, 2))   # what the song would have played next
        cb = chroma(pcm(track, in_t, 2))    # what the edit plays instead
        cpre = chroma(pcm(track, out_t - 2, 2))
        names = 'C C# D D# E F F# G G# A A# B'.split()
        top = lambda c: [names[i] for i in sorted(range(12), key=lambda i: -c[i])[:3]]
        res['splices'].append(dict(
            out_src=out_t, in_src=in_t,
            short_term_before=lastS, short_term_after=postS,
            bands_before=bands(track, out_t - 2, 2), bands_after=bands(track, in_t, 2),
            chroma_cosine_vs_natural_continuation=cos(ca, cb), chroma_cosine_natural_baseline=cos(cpre, ca),
            chroma_top_natural_next=top(ca), chroma_top_incoming=top(cb),
            short_term_natural_next=([s for (tt, m, s) in ebur(track, out_t, 3)['frames']] or [None])[-1],
            onset_near_out=onset(track, out_t), onset_near_in=onset(track, in_t)))
    json.dump(res, open(outf, 'w'), indent=1)
    print(json.dumps({k: v for k, v in res.items() if k != 'short_term_lufs_per_s'}, indent=1))


if __name__ == '__main__':
    import shutil as _shutil
    _missing = [t for t in ("ffmpeg", "ffprobe") if not _shutil.which(t)]
    if _missing and not {"-h", "--help"} & set(sys.argv[1:]):
        sys.exit(f"missing dependency: {', '.join(_missing)} not found on PATH. Install ffmpeg (macOS: brew install ffmpeg) and retry.")
    main()
