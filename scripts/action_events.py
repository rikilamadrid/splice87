#!/usr/bin/env python3
"""Audio-event-driven footage discovery (SPLICE87 skill). Standard library; ffmpeg for audio and motion.

Many of the best moments (a goal, a basket, a punchline) happen late in a recording, where a poster frame or a
contact sheet never looks. This script finds them from sound:

  1. sound events per clip: Apple SoundAnalysis confidences per 0.75 s hop (cheering, applause, crowd, shout,
     clapping, laughter, ...), from --events (sound_events.swift output) or computed with --analyse (macOS),
  2. excitement = cheer + applause + crowd + shout + clapping; peaks above 0.6 are events. The event time is the
     ONSET of the rise (where excitement first reaches half the peak, within 4 s), roughly when the ball goes in.
     The proposed window is onset - 3.0 s ... onset + 1.6 s: the attempt, the make and the first reaction.
     Laughter peaks above 0.35 are listed separately (humour moments; window onset - 1.5 ... onset + 2.5),
  3. optional motion energy (--motion: ffmpeg frame difference at 10 fps) to rank busy windows,
  4. optional --draft-run N: a montage run of the N best cheer events as edit_build.py items, with accelerating
     lengths (2.2 s down to 1.3 s), the onset placed 60 % into each shot, and a longer breathing last shot.

Usage:
  action_events.py MEDIA.json OUT.json --events SOUND_EVENTS.jsonl [--pre 3.0] [--post 1.6] [--motion]
  action_events.py MEDIA.json OUT.json --analyse [--cache DIR] ...           # macOS: runs sound_events.swift
  action_events.py MEDIA.json OUT.json --events F --draft-run 6 --draft OUT_ITEMS.json

MEDIA.json: {"A": "/path/clip_a.mov", ...}. Sound events lines: {"clip": "A", "events": [{"t": 3.0, "c": {"cheering": 0.8}}]}.
Events are candidates, not facts: verify the picture (vlm_client.py scan, or the director) before cutting on them.
Numbers only; nothing leaves the machine.
"""
import argparse, hashlib, json, os, shutil, subprocess, sys, tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from delivery import sha

CHEER = ('cheering', 'applause', 'crowd', 'shout', 'clapping', 'children_shouting', 'whoop', 'cheer', 'yell')
LAUGH = ('laughter', 'giggling', 'belly_laugh', 'chuckle_chortle', 'baby_laughter')
THRESH = {'cheer': 0.6, 'laugh': 0.35}


def find_events(events, dur=None, pre=3.0, post=1.6, motion=None):
    """events: [{"t", "c": {label: conf}}] for one clip -> sorted candidate events."""
    merged = {}
    for e in events:                     # one entry per time: the highest confidence per label
        c = merged.setdefault(round(float(e['t']), 3), {})
        for k, v in e['c'].items():
            c[k] = max(c.get(k, 0), v)
    series = sorted((t, sum(c.get(k, 0) for k in CHEER), sum(c.get(k, 0) for k in LAUGH)) for t, c in merged.items())
    out = []
    for kind, idx in (('cheer', 1), ('laugh', 2)):
        vals = [(s[0], s[idx]) for s in series]
        taken = []
        for i, (t, v) in enumerate(vals):
            if v < THRESH[kind]:
                continue
            if any(abs(t - u) <= 1.5 and w > v for u, w in vals):      # a local maximum within 1.5 s
                continue
            if any(abs(t - u) <= 1.5 for u in taken):                   # equal neighbouring peaks: keep the first
                continue
            taken.append(t)
            onset = t
            for j in range(i, -1, -1):
                if vals[j][1] < v / 2 or t - vals[j][0] > 4:
                    break
                onset = vals[j][0]
            lo, hi = (pre, post) if kind == 'cheer' else (1.5, 2.5)
            a = max(0.0, onset - lo)
            b = onset + hi if dur is None else min(float(dur), onset + hi)
            ev = {'kind': kind, 't': round(onset, 2), 'peak': round(t, 2), 'score': round(v, 3),
                  'window': [round(a, 2), round(b, 2)]}
            if motion:
                m = [x for k, x in enumerate(motion) if a <= k / 10 <= b]
                ev['motion'] = round(sum(m) / len(m), 2) if m else 0
            out.append(ev)
    return sorted(out, key=lambda e: -e['score'])


def run_lengths(n, first=2.2, last=1.3):
    if n <= 1:
        return [first]
    return [round(first + (last - first) * i / (n - 1), 2) for i in range(n)]


def draft_run(res, n, breathe=2.8, land=0.6):
    """A montage run of the best cheer events: accelerating, the last make given room to breathe."""
    best = sorted(((c, e) for c, evs in res.items() for e in evs if e['kind'] == 'cheer'), key=lambda x: -x[1]['score'])[:n]
    best.sort(key=lambda x: x[1]['score'])                   # build towards the strongest make
    lens = run_lengths(len(best))
    if best:
        lens[-1] = breathe
    items = []
    for (clip, e), L in zip(best, lens):
        items.append({'clip': clip, 'len': L, 'at': round(max(0.0, e['t'] - land * L), 2), 'mode': 'action',
                      'audio': 'sync', 'note': f"cheer onset {e['t']}s (score {e['score']}): verify the make"})
    return items


def motion_curve(path, cache):
    if cache and os.path.exists(cache):
        return json.load(open(cache))
    r = subprocess.run(['ffmpeg', '-v', 'info', '-i', path, '-an', '-vf',
                        'fps=10,scale=160:-2,format=gray,tblend=all_mode=difference,signalstats,'
                        'metadata=print:key=lavfi.signalstats.YAVG', '-f', 'null', '-'], capture_output=True, text=True)
    vals = [float(x.split('=')[1]) for x in r.stderr.splitlines() if 'lavfi.signalstats.YAVG=' in x]
    if cache:
        json.dump(vals, open(cache, 'w'))
    return vals


def duration(path):
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', path],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return None


def analyse(media, cache):
    if sys.platform != 'darwin' or not shutil.which('swiftc'):
        sys.exit('missing dependency: --analyse needs macOS with swiftc (Xcode Command Line Tools); '
                 'pass --events from another sound classifier instead')
    src = Path(__file__).with_name('sound_events.swift')
    exe = Path(cache) / f"sound_events-{hashlib.sha256(src.read_bytes()).hexdigest()[:10]}"
    os.makedirs(cache, exist_ok=True)
    if not exe.exists():
        r = subprocess.run(['swiftc', '-O', str(src), '-o', str(exe)], capture_output=True, text=True)
        if r.returncode:
            sys.exit(f'sound_events.swift failed to compile:\n{r.stderr[-600:]}')
    out = Path(cache) / 'sound_events.jsonl'
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        scratch = Path(tmp)
        wav, listing, one = (scratch / n for n in ('clip.wav', 'input.txt', 'analysis.jsonl'))
        result = scratch / 'sound_events.jsonl'
        with result.open('w') as destination:
            for clip, raw in media.items():
                path = Path(raw).resolve()
                try:
                    before = sha(path)
                    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-i', path, '-vn',
                                    '-ac', '1', '-ar', '16000', '-y', wav], check=True)
                    listing.write_text(f'{clip}\t{wav}\n')
                    one.unlink(missing_ok=True)
                    subprocess.run([exe, listing, one], check=True)
                    rows = [json.loads(line) for line in one.read_text().splitlines() if line.strip()]
                    if len(rows) != 1 or rows[0].get('clip') != clip or sha(path) != before:
                        raise ValueError('incomplete analysis or source changed during analysis')
                    destination.write(json.dumps(dict(rows[0], media_sha256=before)) + '\n')
                except (OSError, ValueError, subprocess.CalledProcessError) as e:
                    print(f'{clip}: {e}', file=sys.stderr)
                finally:
                    wav.unlink(missing_ok=True)
        os.replace(result, out)
    return str(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('media'); ap.add_argument('out')
    ap.add_argument('--events', help='sound_events JSONL ({"clip", "events": [...]})')
    ap.add_argument('--analyse', action='store_true', help='compute sound events with sound_events.swift (macOS)')
    ap.add_argument('--cache', default='.film-editor/audio_events')
    ap.add_argument('--pre', type=float, default=3.0); ap.add_argument('--post', type=float, default=1.6)
    ap.add_argument('--motion', action='store_true', help='add mean motion energy per window (ffmpeg)')
    ap.add_argument('--draft-run', type=int, default=0, metavar='N', help='draft a montage run of the N best cheers')
    ap.add_argument('--draft', help='where to write the drafted edit_build items (JSON)')
    a = ap.parse_args()
    media = json.load(open(a.media))
    if a.analyse:
        a.events = analyse(media, a.cache)
    if not a.events:
        ap.error('give --events FILE or --analyse')
    sounds = {}
    for line in open(a.events):
        if line.strip():
            d = json.loads(line)
            sounds[d.get('clip', d.get('code'))] = d['events']
    have_ff = bool(shutil.which('ffprobe'))
    res = {}
    for clip, path in media.items():
        dur = duration(path) if have_ff and os.path.exists(path) else None
        mot = None
        if a.motion and shutil.which('ffmpeg') and os.path.exists(path):
            os.makedirs(os.path.join(a.cache, 'motion'), exist_ok=True)
            mot = motion_curve(path, os.path.join(a.cache, 'motion',
                                                  hashlib.sha1(os.path.abspath(path).encode()).hexdigest()[:12] + '.json'))
        res[clip] = find_events(sounds.get(clip, []), dur, a.pre, a.post, mot)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    json.dump(res, open(a.out, 'w'), indent=1)
    n = sum(len(v) for v in res.values())
    print(f"{len(res)} clips, {n} events ({sum(1 for v in res.values() for e in v if e['kind'] == 'cheer')} cheer, "
          f"{sum(1 for v in res.values() for e in v if e['kind'] == 'laugh')} laugh) -> {a.out}")
    if a.draft_run:
        items = draft_run(res, a.draft_run)
        dst = a.draft or os.path.splitext(a.out)[0] + '.run.json'
        json.dump(items, open(dst, 'w'), indent=1)
        print(f'drafted a run of {len(items)} shots -> {dst} (candidates: verify each make before cutting)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
