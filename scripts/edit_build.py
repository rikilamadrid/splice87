#!/usr/bin/env python3
"""Editorial intent -> resolved edit plan -> Premiere FCP7 XML (SPLICE87 skill). Standard library + ffmpeg/ffprobe.

Local and deterministic. The intent says what each shot is for; this script resolves in/out points, framing,
gains, music and cards into a plan, validates every source range against the media, and writes:
  OUT/<name>.plan.json    the resolved plan (input to render_match.py and frame_track.py)
  OUT/<name>.xml          FCP7 XML for Premiere's import (centre-only Basic Motion; see below)
  OUT/<name>.edl.md       a readable edit list (clip ids and times only)
  OUT/<name>.native.json  positions and crops to apply natively with set_clip_transform, then read back

Usage:
  edit_build.py INTENT.json OUT_DIR [--scores F.jsonl] [--speech F.json] [--loudness F.json] [--strict]
  edit_build.py --validate PLAN.json [--fps 30]    # re-probe every source range of an existing plan

INTENT (times in seconds):
{"name": "Trip YT v001", "size": [1920, 1080], "fps": 30,
 "media": {"A": "/path/clip_a.mov", "B": "/path/clip_b.mov"},      # ids used below (or give "path" per item)
 "paper": "/path/paper_1920x1080.mov",                             # optional background under paper/tile shots
                                                                   # (a chapter may set its own "paper": a ground per section)
 "master_gain_db": 0, "peak_ceiling_db": -3, "card_track": 3,
 "chapters": [{"name": "Opening",
   "music": {"path": "/path/cue.wav", "gain_db": -8, "src_in": 0, "offset": 0, "tail": 0, "fade_in": 0, "fade_out": 1.2},
   "items": [
     {"card": "/path/title.mov", "len": 3.0, "over": false},       # over: true lays it over the next shot instead
                                                                   # ("delay": s after that shot starts; "track": N for a
                                                                   #  second graphics layer, e.g. captions under titles)
     {"clip": "A", "len": 4.0, "mode": "action|broll|hold|dialogue", "frame": "auto|fill|fit|paper",
      "x": 0.5, "at": null, "audio": "auto|sync|bed|mute", "gain": 0, "trim": 0,
      "a_lead": 0.0, "v_delay": 0.0, "crop": [top, bottom], "crop_lr": [left, right], "note": "why"},
     {"len": 3.0, "stack": [                                       # a diptych/triptych: one tile per track
        {"clip": "A", "track": 2, "fit_h": 0.6, "x": 0.25, "y": 0.5, "delay": 0.0, "audio": "sync"},
        {"clip": "B", "track": 3, "fit_h": 0.6, "x": 0.75, "y": 0.5, "delay": 0.4, "audio": "mute"}]}]}]}

Rules it applies:
- "at" forces the source in-point; otherwise the window with the best mean --scores is chosen ("dialogue" keeps
  whole speech runs from --speech, with len as a cap). A requested out-point beyond the media end is never
  written: the window is shifted back and a warning recorded (--strict makes it an error).
- Gains: sync sound is normalised towards -20 LUFS (from --loudness), beds sit 12 dB lower, then every audible
  window is capped so its sample peak stays under peak_ceiling_db (peak cap per shot); "trim" applies after the cap.
- a_lead starts the shot's sound early (J-cut, sound bridge); v_delay starts its picture late (the sound leads).
- Music: placed at chapter start + offset, ducked 13 dB under sync shots, faded in/out, peak-capped.
- Stack tiles: fit_h scales a tile to a fraction of the frame height, placed at x,y (fractions). Only one tile
  should be audible (a warning otherwise). Delayed tiles keep sync: Premiere shifts their source in by the delay.
- FCP XML Basic Motion "center" is unreliable in Premiere (its vertical offset scales with the source), so the
  XML carries scale only and native.json carries positions/crops for set_clip_transform.
- Track allocation: Premiere's XML import keeps overlapping clips on the track they were written to, so one hides
  the other. Every video clip or card that would overlap another on its track moves up to the next free track
  (reported as a NOTE and in plan "tracks"), and overlapping audible sound (a J-cut's lead, two audible tiles, a
  music tail) goes on its own stereo lane: sync lanes first, then music lanes.

--scores lines: {"clip": "A", "t": 1.5, "score": 0.8, "salient_y": 0.4}   (salient_y top-down, optional)
--speech: {"A": [[t0, t1], ...]}     --loudness: {"A": -23.5}  (integrated LUFS of the clip)
"""
import argparse, json, math, os, re, subprocess, sys, urllib.parse, uuid
from xml.sax.saxutils import escape

TICKS = 254016000000


def need(tool):
    from shutil import which
    if not which(tool):
        sys.exit(f"missing dependency: {tool} (install ffmpeg, e.g. `brew install ffmpeg`)")


def lin(db):
    return 0.0 if db <= -96 else round(10 ** (db / 20.0), 6)


_probe = {}


def probe(path):
    if path in _probe:
        return _probe[path]
    p = subprocess.run(['ffprobe', '-v', 'error', '-show_entries',
                        'stream=codec_type,channels,sample_rate,width,height,duration:stream_side_data=rotation'
                        ':stream_tags=rotate:format=duration', '-of', 'json', path], capture_output=True, text=True)
    if p.returncode != 0:
        raise SystemExit(f"cannot probe {path}: {p.stderr.strip()[-200:]}")
    j = json.loads(p.stdout)
    v = next((s for s in j['streams'] if s['codec_type'] == 'video'), None)
    a = next((s for s in j['streams'] if s['codec_type'] == 'audio'), None)
    rot = 0
    if v:
        for sd in v.get('side_data_list', []) or []:
            if 'rotation' in sd:
                rot = int(float(sd['rotation']))
        if 'rotate' in (v.get('tags') or {}):
            rot = int(v['tags']['rotate'])
    w, h = (v['width'], v['height']) if v else (0, 0)
    dw, dh = (h, w) if abs(rot) in (90, 270) else (w, h)
    durs = [float(s['duration']) for s in j['streams'] if s.get('duration') not in (None, 'N/A')]
    dur = min(durs) if durs else float(j['format'].get('duration', 0))
    r = {'dur': dur, 'w': w, 'h': h, 'dw': dw, 'dh': dh, 'rot': rot,
         'ach': int(a['channels']) if a else 0, 'sr': int(a.get('sample_rate', 48000)) if a else 48000,
         'video': v is not None}
    _probe[path] = r
    return r


class Peaks:
    """Sample peak (dBFS) of a source window, measured with ffmpeg and cached beside the outputs."""

    def __init__(self, cache):
        self.cache = cache
        self.d = json.load(open(cache)) if cache and os.path.exists(cache) else {}

    def __call__(self, path, a, b):
        k = f'{os.path.abspath(path)}|{a:.3f}|{b:.3f}'
        if k not in self.d:
            r = subprocess.run(['ffmpeg', '-nostdin', '-v', 'info', '-ss', str(max(0, a)), '-t', str(max(0.05, b - a)),
                                '-i', path, '-vn', '-af', 'astats=measure_overall=Peak_level:measure_perchannel=none',
                                '-f', 'null', '-'], capture_output=True, text=True)
            m = re.findall(r'Peak level dB: (-?[\d.]+|-inf)', r.stderr)
            self.d[k] = max([float(x) if x != '-inf' else -96.0 for x in m] or [-96.0])
            if self.cache:
                json.dump(self.d, open(self.cache, 'w'))
        return self.d[k]


class Data:
    """Optional local evidence: per-frame scores, speech times and clip loudness, keyed by clip id."""

    def __init__(self, media, scores=None, speech=None, loudness=None):
        self.media = media
        self.frames = {}
        if scores:
            for line in open(scores):
                if line.strip():
                    d = json.loads(line)
                    self.frames.setdefault(d['clip'], []).append((float(d['t']), float(d.get('score', 0)),
                                                                  d.get('salient_y')))
        for v in self.frames.values():
            v.sort()
        self._speech = json.load(open(speech)) if speech else {}
        self._lufs = json.load(open(loudness)) if loudness else {}

    def path(self, item):
        if item.get('path'):
            return item['path']
        cid = item['clip']
        if cid not in self.media:
            raise SystemExit(f"clip {cid!r} is not in the intent's media map")
        return self.media[cid]

    def speech(self, cid):
        return [tuple(x) for x in self._speech.get(cid, [])]

    def loud(self, cid):
        return self._lufs.get(cid)


def choose_in(data, cid, dur, L, mode, at, fps=30, warn=None):
    """Return (src_in, src_out), always inside [0, dur - 1 frame]."""
    end = dur - 1.0 / fps
    if at is not None:
        if at + L > end + 1e-6 and warn is not None:
            warn.append(f"{cid}: requested out-point {at + L:.2f}s is beyond the media end ({dur:.2f}s); "
                        f"window shifted back")
        L = min(L, end)
        s = math.floor(min(max(at, 0.0), max(0.0, end - L)) * 1000) / 1000
        return s, round(s + L, 3)
    lo, hi = min(0.25, dur / 4), max(0.3, min(end, dur - 0.15))
    L = min(L, hi - lo)
    if mode == 'dialogue':
        segs = [(a, b) for a, b in data.speech(cid) if b > a]
        best = None
        for i in range(len(segs)):            # the run of whole segments with most speech that fits the cap
            for j in range(i, len(segs)):
                a, b = segs[i][0] - 0.5, segs[j][1] + 0.7
                if b - a <= L + 0.01:
                    cov = sum(y - x for x, y in segs[i:j + 1])
                    if best is None or cov > best[0]:
                        best = (cov, a, b)
        if best:
            a, b = max(lo, best[1]), min(hi, best[2])
            if b - a < min(L, 2.5):           # pad short lines up to a readable hold
                pad = (min(L, 2.5) - (b - a)) / 2
                a, b = max(lo, a - pad), min(hi, b + pad)
            return round(a, 3), round(b, 3)
    fr = data.frames.get(cid, [])
    if not fr:
        s = max(lo, (dur - L) / 2)
        s = min(s, max(0.0, end - L))
        return round(s, 3), round(s + L, 3)
    best, s = None, lo
    while s + L <= hi + 1e-6:
        inside = [sc for t, sc, _ in fr if s - 0.2 <= t <= s + L + 0.2] or \
                 [min(fr, key=lambda x: abs(x[0] - (s + L / 2)))[1]]
        val = sum(inside) / len(inside) - (0.05 if s < 0.6 else 0)
        if best is None or val > best[0] + 1e-9:
            best = (val, s)
        s += 0.25
    s = best[1] if best else lo
    return round(s, 3), round(s + L, 3)


def salient_y(data, cid, a, b):
    ys = [y for t, _, y in data.frames.get(cid, []) if y is not None and a - 0.3 <= t <= b + 0.3]
    return sorted(ys)[len(ys) // 2] if ys else 0.5


def resolve(intent, data, peaks):
    W, H = intent['size']
    fps = intent.get('fps', 30)
    snap = lambda s: round(round(s * fps) / fps, 6)
    ceiling, master = intent.get('peak_ceiling_db', -3.0), intent.get('master_gain_db', 0.0)
    t = 0.0
    shots, cards, music, paper, warn = [], [], [], [], []
    pending_over = []

    def norm_gain(cid):
        lu = data.loud(cid)
        return max(-6.0, min(12.0, -20.0 - lu)) if lu is not None else 0.0

    def capped(gain, path, a, b):
        return min(gain + master, ceiling - peaks(path, a, b))

    def lay_over(t0):
        for ov in pending_over:
            d0 = ov.get('delay', 0.0)
            cards.append({'path': ov['card'], 'rec_in': snap(t0 + d0), 'rec_out': snap(t0 + d0 + ov['len']),
                          'src_in': ov.get('src_in', 0), 'track': ov.get('track')})
        pending_over.clear()

    for ch in intent['chapters']:
        ch_start = t
        ground = ch.get('paper', intent.get('paper'))      # a chapter may carry its own ground (e.g. per season)
        for it in ch['items']:
            if 'stack' in it:
                t0, dmax = t, 0
                audible = [s for s in it['stack'] if s.get('audio', 'bed') != 'mute']
                if len(audible) > 1:
                    warn.append(f"stack at {t0:.2f}s: {len(audible)} audible tiles; keep one audible tile")
                for sub in it['stack']:
                    cid = sub.get('clip', sub.get('path'))
                    p = data.path(sub)
                    pr = probe(p)
                    s_in, s_out = choose_in(data, cid, pr['dur'], it['len'], sub.get('mode', 'action'), sub.get('at'),
                                            fps, warn)
                    d = snap(min(it['len'], s_out - s_in))
                    s_out = round(s_in + d, 3)
                    dmax = max(dmax, d)
                    crop, crop_lr = [0.0, 0.0], list(sub.get('crop_lr', [0.0, 0.0]))
                    if 'fit_h' in sub:      # collage tile: a fraction of the frame height, placed at x,y
                        scale = 100 * (H * sub['fit_h']) / pr['dh']
                    else:                   # band: full width, cropped top/bottom to band_h
                        scale = 100 * W / pr['dw']
                        band_h = sub.get('band_h', H / 3)
                        shown = pr['dh'] * scale / 100
                        c = round(max(0.0, (shown - band_h) / shown / 2 * 100), 3)
                        crop = list(sub.get('crop', [c, c]))
                    audio = sub.get('audio', 'bed')
                    gain = {'sync': norm_gain(cid), 'bed': norm_gain(cid) - 12, 'mute': -96}[audio] + sub.get('gain', 0)
                    if audio != 'mute':
                        gain = capped(gain, p, s_in, s_out)
                    y = sub.get('y', 0.5)
                    shots.append({'clip': cid, 'path': p, 'src_in': s_in, 'src_out': s_out, 'rec_in': t0,
                                  'rec_out': snap(t0 + d), 'frame': 'tile' if 'fit_h' in sub else 'band',
                                  'scale': round(scale, 3), 'x': round(sub.get('x', 0.5) * W, 1),
                                  'y': round(y * H if y <= 1.0 else y, 1), 'mode': sub.get('mode', 'action'),
                                  'audio': audio, 'gain_db': round(gain, 1), 'note': sub.get('note', it.get('note', '')),
                                  'track': sub['track'], 'probe': pr, 'v_delay': sub.get('delay', 0.0), 'a_lead': 0.0,
                                  'crop': crop, 'crop_lr': crop_lr})
                if ground:
                    paper.append((t0, snap(t0 + dmax), ground))
                lay_over(t0)
                t = snap(t0 + dmax)
                continue
            if 'card' in it:
                if it.get('over'):
                    pending_over.append(it)
                    continue
                d = snap(it['len'])
                cards.append({'path': it['card'], 'rec_in': t, 'rec_out': snap(t + d), 'src_in': it.get('src_in', 0),
                              'track': it.get('track')})
                t = snap(t + d)
                continue
            cid = it.get('clip', it.get('path'))
            p = data.path(it)
            pr = probe(p)
            mode = it.get('mode', 'action')
            s_in, s_out = choose_in(data, cid, pr['dur'], it['len'], mode, it.get('at'), fps, warn)
            d = snap(s_out - s_in)
            s_out = round(s_in + d, 3)
            portrait = pr['dh'] > pr['dw']
            frame = it.get('frame', 'auto')
            if frame == 'auto':
                frame = 'paper' if (portrait and W > H and mode in ('hold', 'dialogue')) else 'fill'
            fit = 100 * min(W / pr['dw'], H / pr['dh'])
            fill = 100 * max(W / pr['dw'], H / pr['dh'])
            x, y = W / 2, H / 2
            if frame == 'fill':
                scale = fill
                if portrait and W > H:     # vertical crop: keep the salient subject
                    sy = it.get('y', salient_y(data, cid, s_in, s_out))
                    hh = pr['dh'] * scale / 100
                    y = min(max(H / 2 + (0.5 - sy) * hh, H - hh / 2), hh / 2)
                elif not portrait and H > W:
                    ww = pr['dw'] * scale / 100
                    x = min(max(W / 2 + (0.5 - it.get('x', 0.5)) * ww, W - ww / 2), ww / 2)
            elif frame == 'paper':
                scale = fit * it.get('paper_scale', 0.9)
                x = W * it.get('x', 0.5)
            else:
                scale = fit
            if frame == 'paper' and ground:
                paper.append((snap(t + it.get('v_delay', 0.0)), snap(t + d), ground))
            audio = it.get('audio', 'auto')
            if audio == 'auto':
                talk = any(b > s_in and a < s_out for a, b in data.speech(cid))
                audio = 'sync' if (mode == 'dialogue' or (mode == 'hold' and talk)) else 'bed'
            lead = min(it.get('a_lead', 0.0), max(0.0, s_in - 0.05))
            if lead < it.get('a_lead', 0.0) - 1e-6:
                warn.append(f"{cid}: a_lead {it['a_lead']}s needs source before {s_in:.2f}s; reduced to {lead:.2f}s")
            gain = {'sync': norm_gain(cid), 'bed': norm_gain(cid) - 12, 'mute': -96}[audio] + it.get('gain', 0)
            if audio != 'mute':
                gain = capped(gain, p, s_in - lead, s_out)
            gain += it.get('trim', 0.0)   # post-cap trim, e.g. where sync and music sum too hot
            shots.append({'clip': cid, 'path': p, 'src_in': s_in, 'src_out': s_out, 'rec_in': t, 'rec_out': snap(t + d),
                          'frame': frame, 'scale': round(scale, 3), 'x': round(x, 1), 'y': round(y, 1), 'mode': mode,
                          'audio': audio, 'gain_db': round(gain, 1), 'note': it.get('note', ''),
                          'track': 2 if frame == 'paper' else 1, 'probe': pr,
                          'v_delay': it.get('v_delay', 0.0), 'a_lead': round(lead, 3),
                          'crop': list(it.get('crop', [0.0, 0.0])), 'crop_lr': list(it.get('crop_lr', [0.0, 0.0]))})
            lay_over(t)
            t = snap(t + d)
        if 'music' in ch:
            m = ch['music']
            md = probe(m['path'])['dur']
            si = m.get('src_in', 0)
            ln = min(md - si, t - ch_start - m.get('offset', 0) + m.get('tail', 0)) if m.get('fit', True) else md - si
            mg = min(m.get('gain_db', 0) + master, ceiling - peaks(m['path'], si, si + ln))
            music.append({'path': m['path'], 'src_in': si, 'rec_in': round(ch_start + m.get('offset', 0), 6),
                          'rec_out': snap(ch_start + m.get('offset', 0) + ln), 'gain_db': round(mg, 2),
                          'fade_out': m.get('fade_out', 1.2), 'fade_in': m.get('fade_in', 0.0)})
    merged = []
    for a, b, g in paper:
        if merged and abs(merged[-1][1] - a) < 1e-6 and merged[-1][2] == g:
            merged[-1][1] = b
        else:
            merged.append([a, b, g])
    return {'name': intent['name'], 'size': [W, H], 'fps': fps, 'duration': t, 'card_track': intent.get('card_track', 3),
            'shots': shots, 'cards': cards, 'music': music, 'paper_ranges': merged, 'paper': intent.get('paper'),
            'warnings': warn}


def _free(occ, a, b, eps=1e-6):
    return all(b <= x0 + eps or a >= x1 - eps for x0, x1 in occ)


def allocate_tracks(plan):
    """Give every overlapping clip its own track (Premiere's XML import stacks overlaps on one track, so one hides
    the other). Video: shots, then cards, keep their requested track when it is free over their range, otherwise
    move up to the next free one. Audio: audible shots and music get the first free stereo lane."""
    CT = plan.get('card_track', 3)
    occ, moves = {1: [(r[0], r[1]) for r in plan.get('paper_ranges', [])]}, []
    items = [('shot', x, x['rec_in'] + x.get('v_delay', 0), x['rec_out'], x['track']) for x in plan['shots']]
    items += [('card', c, c['rec_in'], c['rec_out'], c.get('track') or CT) for c in plan['cards']]
    for kind, x, a, b, want in items:
        tr = want
        while not _free(occ.setdefault(tr, []), a, b):
            tr += 1
        occ[tr].append((a, b))
        if tr != want:
            name = x.get('clip') if kind == 'shot' else os.path.basename(x['path'])
            moves.append({'kind': kind, 'name': name, 'rec_in': round(a, 3), 'from': want, 'to': tr})
        x['track'] = tr

    def lanes(spans):
        occ = []
        for x, a, b, key in spans:
            ln = next((i for i, o in enumerate(occ) if _free(o, a, b)), len(occ))
            if ln == len(occ):
                occ.append([])
            occ[ln].append((a, b))
            x[key] = ln
        return max(1, len(occ))

    sync = [(x, x['rec_in'] - x.get('a_lead', 0), x['rec_out'], 'a_lane') for x in plan['shots']
            if x['audio'] != 'mute' and (x.get('probe') or {}).get('ach', 1)]
    mus = [(m, m['rec_in'], m['rec_out'], 'lane') for m in plan['music']]
    plan['tracks'] = {'video_moves': moves, 'sync_lanes': lanes(sync), 'music_lanes': lanes(mus)}
    return plan


def validate_plan(plan, fps=None):
    """Every source range must lie inside its media: an out-point past the end renders black."""
    fps = fps or plan.get('fps', 30)
    problems = []
    for i, s in enumerate(plan['shots'], 1):
        dur = probe(s['path'])['dur']
        a = s['src_in'] - s.get('a_lead', 0.0)
        if a < -1e-6:
            problems.append(f"shot {i} ({s['clip']}): source in {a:.3f}s is before the media start")
        if s['src_out'] > dur - 1.0 / fps + 1e-3:
            problems.append(f"shot {i} ({s['clip']}): source out {s['src_out']:.3f}s is beyond the media end "
                            f"({dur:.3f}s, last frame {dur - 1.0 / fps:.3f}s)")
        if s['src_out'] - s['src_in'] < 1.0 / fps - 1e-6:
            problems.append(f"shot {i} ({s['clip']}): empty source range")
    for c in plan.get('cards', []):
        dur = probe(c['path'])['dur']
        if c['src_in'] + (c['rec_out'] - c['rec_in']) > dur + 1e-3:
            problems.append(f"card {os.path.basename(c['path'])}: needs {c['rec_out'] - c['rec_in']:.2f}s, has {dur:.2f}s")
    return problems


def music_keys(m, shots):
    """Absolute dB keyframes for a music clip: duck under shots with sync sound, fade in and out."""
    base = m['gain_db']
    duck = base - 13
    keys = [(m['rec_in'], base if m['fade_in'] <= 0 else -60)]
    if m['fade_in'] > 0:
        keys.append((m['rec_in'] + m['fade_in'], base))
    for s in shots:
        if s['audio'] != 'sync':
            continue
        a, b = s['rec_in'] - s.get('a_lead', 0.0), s['rec_out']
        if b <= m['rec_in'] or a >= m['rec_out']:
            continue
        keys += [(max(m['rec_in'], a - 0.5), base), (max(m['rec_in'], a), duck), (min(m['rec_out'], b), duck),
                 (min(m['rec_out'], b + 0.6), base)]
    end = m['rec_out']
    keys += [(end - m['fade_out'], base), (end, -60)]
    keys = sorted(set((round(t, 3), v) for t, v in keys if m['rec_in'] <= t <= end), key=lambda x: x[0])
    out = []
    for t, v in keys:          # overlapping ducks: keep the lower value at equal times
        if out and abs(out[-1][0] - t) < 1e-3:
            out[-1] = (t, min(out[-1][1], v))
        else:
            out.append((t, v))
    return out


def xml(plan):
    W, H = plan['size']
    fps = plan['fps']
    f = lambda s: int(round(s * fps))
    files, cid = {}, [0]

    def nid(p):
        cid[0] += 1
        return f'{p}-{cid[0]}'

    def file_el(path):
        if path in files:
            return f'<file id="{files[path]}"/>'
        pr = probe(path)
        fid = f'file-{len(files) + 1}'
        files[path] = fid
        url = 'file://localhost' + urllib.parse.quote(os.path.abspath(path))
        med = ''
        if pr['video']:
            med += (f'<video><samplecharacteristics><rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate>'
                    f'<width>{pr["w"]}</width><height>{pr["h"]}</height><pixelaspectratio>square</pixelaspectratio>'
                    f'</samplecharacteristics></video>')
        if pr['ach']:
            med += (f'<audio><samplecharacteristics><depth>16</depth><samplerate>{pr["sr"]}</samplerate>'
                    f'</samplecharacteristics><channelcount>{pr["ach"]}</channelcount></audio>')
        return (f'<file id="{fid}"><name>{escape(os.path.basename(path))}</name><pathurl>{url}</pathurl>'
                f'<rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate><duration>{f(pr["dur"])}</duration>'
                f'<media>{med}</media></file>')

    def times(rin, rout, sin):
        sout = sin + (rout - rin)
        return (f'<rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate><start>{f(rin)}</start><end>{f(rout)}</end>'
                f'<in>{f(sin)}</in><out>{f(sin) + f(rout) - f(rin)}</out>'
                f'<pproTicksIn>{int(round(sin * TICKS))}</pproTicksIn><pproTicksOut>{int(round(sout * TICKS))}</pproTicksOut>')

    def motion(scale):
        # Centre only: Premiere scales the vertical offset of FCP "center" by a source-dependent factor,
        # so positions go to native.json and are applied with set_clip_transform.
        return ('<filter><effect><name>Basic Motion</name><effectid>basic</effectid><effectcategory>motion</effectcategory>'
                '<effecttype>motion</effecttype><mediatype>video</mediatype>'
                f'<parameter authoringApp="PremierePro"><parameterid>scale</parameterid><name>Scale</name><valuemin>0</valuemin>'
                f'<valuemax>1000</valuemax><value>{scale}</value></parameter>'
                '<parameter authoringApp="PremierePro"><parameterid>center</parameterid><name>Center</name>'
                '<value><horiz>0</horiz><vert>0</vert></value></parameter></effect></filter>')

    def levels(val, keys, rin, sin):
        kx = ''.join(f'<keyframe><when>{f(t - rin) + f(sin)}</when><value>{lin(db)}</value></keyframe>' for t, db in keys)
        return ('<filter><effect><name>Audio Levels</name><effectid>audiolevels</effectid><effectcategory>audiolevels</effectcategory>'
                '<effecttype>audiolevels</effecttype><mediatype>audio</mediatype><parameter authoringApp="PremierePro">'
                f'<parameterid>level</parameterid><name>Level</name><valuemin>0</valuemin><valuemax>3.98109</valuemax>'
                f'<value>{lin(val)}</value>{kx}</parameter></effect></filter>')

    CT = plan.get('card_track', 3)
    top = max([CT] + [x['track'] for x in plan['shots']] + [c.get('track') or CT for c in plan['cards']])
    vt = {k: [] for k in range(1, max(4, top + 1))}
    tracks = plan.get('tracks') or {}
    at = {'sync': [([], []) for _ in range(tracks.get('sync_lanes', 1))],
          'music': [([], []) for _ in range(tracks.get('music_lanes', 1))]}
    for rng in plan.get('paper_ranges', []):
        a, b = rng[0], rng[1]
        g = rng[2] if len(rng) > 2 else plan.get('paper')             # plans written before per-chapter grounds
        if g:
            vt[1].append((a, f'<clipitem id="{nid("pv")}"><name>paper</name><enabled>TRUE</enabled>'
                             f'<duration>{f(probe(g)["dur"])}</duration>{times(a, b, 0.0)}{file_el(g)}'
                             f'<sourcetrack><mediatype>video</mediatype><trackindex>1</trackindex></sourcetrack></clipitem>'))
    for s in plan['shots']:
        vid = nid('cv')
        pr = probe(s['path'])
        aids = [nid('ca'), nid('ca')] if pr['ach'] and s['audio'] != 'mute' else []
        link = ''.join(f'<link><linkclipref>{x}</linkclipref><mediatype>{"video" if x == vid else "audio"}</mediatype></link>'
                       for x in [vid] + aids)
        vt[s['track']].append((s['rec_in'], f'<clipitem id="{vid}"><name>{escape(str(s["clip"]))}</name><enabled>TRUE</enabled>'
            f'<duration>{f(pr["dur"])}</duration>{times(s["rec_in"] + s["v_delay"], s["rec_out"], s["src_in"] + s["v_delay"])}'
            f'{file_el(s["path"])}<sourcetrack><mediatype>video</mediatype><trackindex>1</trackindex></sourcetrack>'
            f'{motion(s["scale"])}{link}<comments><mastercomment1>{escape(s["note"])}</mastercomment1></comments></clipitem>'))
        if aids:
            fi = 0.12 if s['audio'] == 'sync' else 0.3
            ain, asrc = s['rec_in'] - s['a_lead'], s['src_in'] - s['a_lead']
            fl = max(fi, s['a_lead'] * 0.8)
            keys = [(ain, -60), (ain + fl, s['gain_db']), (s['rec_out'] - fi, s['gain_db']), (s['rec_out'], -60)]
            for side, aid in enumerate(aids):
                srctrack = 1 if pr['ach'] == 1 else side + 1
                at['sync'][s.get('a_lane', 0)][side].append(f'<clipitem id="{aid}" premiereChannelType="stereo"><name>{escape(str(s["clip"]))}</name>'
                    f'<enabled>TRUE</enabled><duration>{f(pr["dur"])}</duration>{times(ain, s["rec_out"], asrc)}{file_el(s["path"])}'
                    f'<sourcetrack><mediatype>audio</mediatype><trackindex>{srctrack}</trackindex></sourcetrack>'
                    f'{levels(s["gain_db"], keys, ain, asrc)}{link}</clipitem>')
    for c in plan['cards']:
        pr = probe(c['path'])
        vt[c.get('track') or CT].append((c['rec_in'], f'<clipitem id="{nid("tv")}"><name>{escape(os.path.basename(c["path"]))}</name><enabled>TRUE</enabled>'
            f'<duration>{f(pr["dur"])}</duration>{times(c["rec_in"], c["rec_out"], c["src_in"])}{file_el(c["path"])}'
            f'<sourcetrack><mediatype>video</mediatype><trackindex>1</trackindex></sourcetrack></clipitem>'))
    for m in plan['music']:
        keys = music_keys(m, plan['shots'])
        m['keys'] = keys
        ids = [nid('ma'), nid('ma')]
        link = ''.join(f'<link><linkclipref>{x}</linkclipref><mediatype>audio</mediatype></link>' for x in ids)
        for side, aid in enumerate(ids):
            at['music'][m.get('lane', 0)][side].append(f'<clipitem id="{aid}" premiereChannelType="stereo"><name>{escape(os.path.basename(m["path"]))}</name>'
                f'<enabled>TRUE</enabled><duration>{f(probe(m["path"])["dur"])}</duration>{times(m["rec_in"], m["rec_out"], m["src_in"])}'
                f'{file_el(m["path"])}<sourcetrack><mediatype>audio</mediatype><trackindex>{side + 1}</trackindex></sourcetrack>'
                f'{levels(m["gain_db"], keys, m["rec_in"], m["src_in"])}{link}</clipitem>')
    vxml = ''.join('<track>' + ''.join(x for _, x in sorted(vt[k], key=lambda z: z[0])) +
                   '<enabled>TRUE</enabled><locked>FALSE</locked></track>' for k in sorted(vt))
    axml = ''
    for name in ('sync', 'music'):
        for lane in at[name]:
            for side in (0, 1):
                axml += (f'<track PannerCurrentValue="0.5" PannerName="Balance" currentExplodedTrackIndex="{side}" '
                         f'totalExplodedTrackCount="2" premiereTrackType="Stereo">{"".join(lane[side])}'
                         f'<enabled>TRUE</enabled><locked>FALSE</locked><outputchannelindex>{side + 1}</outputchannelindex></track>')
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4">'
            f'<sequence id="seq-1" explodedTracks="true"><uuid>{uuid.uuid4()}</uuid><duration>{f(plan["duration"])}</duration>'
            f'<rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate><name>{escape(plan["name"])}</name><media>'
            f'<video><format><samplecharacteristics><rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate>'
            f'<width>{W}</width><height>{H}</height><pixelaspectratio>square</pixelaspectratio>'
            f'<fielddominance>none</fielddominance></samplecharacteristics></format>{vxml}</video>'
            '<audio><numOutputChannels>2</numOutputChannels><format><samplecharacteristics><depth>16</depth>'
            '<samplerate>48000</samplerate></samplecharacteristics></format>'
            '<outputs><group><index>1</index><numchannels>1</numchannels><downmix>0</downmix><channel><index>1</index></channel></group>'
            '<group><index>2</index><numchannels>1</numchannels><downmix>0</downmix><channel><index>2</index></channel></group></outputs>'
            f'{axml}</audio></media>'
            f'<timecode><rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate><string>00:00:00:00</string><frame>0</frame>'
            '<displayformat>NDF</displayformat></timecode></sequence></xmeml>\n')


def edl_md(plan):
    L = [f'# {plan["name"]}: resolved edit', '',
         f'Duration {plan["duration"]:.2f} s · {len(plan["shots"])} shots · {len(plan["cards"])} cards · '
         f'{len(plan["music"])} music clips', '',
         '| # | rec in | rec out | clip | src in | src out | frame | scale | mode | audio dB | note |',
         '|---|---|---|---|---|---|---|---|---|---|---|']
    for i, s in enumerate(plan['shots'], 1):
        L.append(f'| {i} | {s["rec_in"]:.2f} | {s["rec_out"]:.2f} | {s["clip"]} | {s["src_in"]:.2f} | {s["src_out"]:.2f} | '
                 f'{s["frame"]} | {s["scale"]:.1f} | {s["mode"]} | {s["audio"]} {s["gain_db"]:+.1f} | {s["note"]} |')
    L += ['', '## Music', ''] + [f'- {os.path.basename(m["path"])}: {m["rec_in"]:.2f}–{m["rec_out"]:.2f} '
                                 f'(src {m["src_in"]:.2f}), {len(m.get("keys", []))} level keys' for m in plan['music']]
    L += ['', '## Cards', ''] + [f'- {os.path.basename(c["path"])}: {c["rec_in"]:.2f}–{c["rec_out"]:.2f}' for c in plan['cards']]
    if plan.get('warnings'):
        L += ['', '## Warnings', ''] + [f'- {w}' for w in plan['warnings']]
    return '\n'.join(L) + '\n'


def native_ops(plan):
    W, H = plan['size']
    ops = []
    for s in plan['shots']:
        crop, lr = s.get('crop', [0, 0]), s.get('crop_lr', [0, 0])
        if abs(s['x'] - W / 2) > 0.5 or abs(s['y'] - H / 2) > 0.5 or any(crop) or any(lr):
            ops.append({'track': s['track'], 'start': round(s['rec_in'] + s.get('v_delay', 0), 4), 'clip': s['clip'],
                        'x': s['x'], 'y': s['y'], 'cropTop': crop[0], 'cropBottom': crop[1],
                        'cropLeft': lr[0], 'cropRight': lr[1]})
    return ops


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('intent', nargs='?')
    ap.add_argument('out', nargs='?')
    ap.add_argument('--scores'); ap.add_argument('--speech'); ap.add_argument('--loudness')
    ap.add_argument('--strict', action='store_true', help='treat warnings (shifted windows, extra audible tiles) as errors')
    ap.add_argument('--validate', metavar='PLAN', help='check the source ranges of an existing plan.json and exit')
    ap.add_argument('--fps', type=float)
    a = ap.parse_args()
    need('ffprobe')
    if a.validate:
        plan = json.load(open(a.validate))
        probs = validate_plan(plan, a.fps)
        for p in probs:
            print('FAIL ', p)
        print(f'{len(plan["shots"])} shots checked, {len(probs)} problem(s)')
        return 1 if probs else 0
    if not (a.intent and a.out):
        ap.error('INTENT and OUT_DIR are required (or --validate PLAN)')
    need('ffmpeg')
    intent = json.load(open(a.intent))
    os.makedirs(a.out, exist_ok=True)
    data = Data(intent.get('media', {}), a.scores, a.speech, a.loudness)
    plan = allocate_tracks(resolve(intent, data, Peaks(os.path.join(a.out, '.peaks.json'))))
    for w in plan['warnings']:
        print('WARN ', w)
    for mv in plan['tracks']['video_moves']:
        print(f"NOTE  {mv['kind']} {mv['name']} at {mv['rec_in']:.2f}s overlaps on V{mv['from']}: moved to V{mv['to']}")
    if plan['tracks']['sync_lanes'] > 1 or plan['tracks']['music_lanes'] > 1:
        print(f"NOTE  overlapping sound on separate stereo lanes: sync {plan['tracks']['sync_lanes']}, "
              f"music {plan['tracks']['music_lanes']}")
    probs = validate_plan(plan)
    for p in probs:
        print('FAIL ', p)
    if probs or (a.strict and plan['warnings']):
        return 1
    base = os.path.join(a.out, re.sub(r'[^A-Za-z0-9_.-]+', '_', plan['name']))
    x = xml(plan)
    for s in plan['shots']:
        s.pop('probe', None)
    json.dump(plan, open(base + '.plan.json', 'w'), indent=1)
    open(base + '.xml', 'w').write(x)
    open(base + '.edl.md', 'w').write(edl_md(plan))
    ops = native_ops(plan)
    json.dump(ops, open(base + '.native.json', 'w'), indent=1)
    print(f'{plan["name"]}: {plan["duration"]:.2f} s, {len(plan["shots"])} shots -> {base}.xml '
          f'(native position/crop ops: {len(ops)})')
    return 0


if __name__ == '__main__':
    sys.exit(main())
