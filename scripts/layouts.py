#!/usr/bin/env python3
"""Multi-clip composition layouts for edit_build stacks (SPLICE87 skill). Standard library.

Helpers that return edit_build items, so compositions are chosen for a story reason and built consistently:

  diptych(a, b, length)           two complementary moments side by side; the second enters a beat later
  triptych([a, b, c], length)     three panels revealed left to right (three views of one event)
  sequence(clip, length, peak)    anticipation -> action -> reaction from ONE clip: three windows around an
                                  event peak (laughter/cheer onset from action_events.py), revealed per beat
  quad([a, b, c, d], length)      four panels, one per beat (e.g. four seasons)
  offset(clip, length, side)      a vertical frame off-centre on a ground, leaving negative space for type
  bands([a, b, ...], length)      full-width strips stacked vertically (vertical films: 2 x 960, 3 x 640 ...)
  tiles([a, b, c, d], length)     a 2 x 2 grid of 9:16 tiles (vertical films)
  count_structure(groups, cues)   a counting film: section k shows k panels (1 single, 2, 3, 4), each section a
                                  bigger composition and one musical cell long, laid against cue markers

A clip argument is an id or (id, in_point). Panel sizes are fractions of the frame height (fit_h); a 9:16 source at
fit_h f is f*H tall and f*H*9/16 wide. check() verifies that panels stay inside the frame and do not overlap,
given each source's display aspect (h/w). Pair compositions with frame_track.py: a band whose subject leaves the
strip is "recompose", and frame_track --search proposes a better window in the same clip.

Usage:
  layouts.py check INTENT.json [--aspect A=1.7778 ...]   # aspects default from ffprobe of the intent's media paths
  layouts.py count SPEC.json [--out ITEMS.json]          # SPEC: {"size": [W, H], "groups": [["A"], ["B", "C"], ...],
                                                         #        "cues": [0, 2.4, 4.8, ...], "cards": [...], "beat": 0.25,
                                                         #        "fps": 30}
"""
import json, subprocess, sys

PORTRAIT = 16 / 9          # display aspect h/w of a 9:16 source


def _clip(c):
    return (c[0], c[1]) if isinstance(c, (tuple, list)) else (c, None)


def _sub(c, track, **kw):
    cid, at = _clip(c)
    d = {'clip': cid, 'track': track, **kw}
    if at is not None:
        d['at'] = round(at, 3)
    return d


def diptych(a, b, length, beat=0.5, fit_h=0.86, x=(0.34, 0.66), voice=0, note=''):
    return {'len': length, 'note': note, 'stack': [
        _sub(c, 2 + i, fit_h=fit_h, x=x[i], y=0.5, delay=0.0 if i == 0 else beat,
             audio='sync' if i == voice else 'mute') for i, c in enumerate((a, b))]}


def triptych(clips, length, beat=0.5, fit_h=0.82, voice=0, note=''):
    return {'len': length, 'note': note, 'stack': [
        _sub(c, 2 + i, fit_h=fit_h, x=(0.22, 0.5, 0.78)[i], y=0.5, delay=round(i * beat, 3),
             audio='sync' if i == voice else 'mute') for i, c in enumerate(clips)]}


def sequence(clip, length, peak, duration, beat=0.5, spacing=1.6, lead=3.0, note=''):
    """Three windows of one clip around an event peak: before (anticipation), at (action), after (reaction).
    The middle panel carries the sound. Windows are clamped inside the clip."""
    ats = [max(0.25, min(duration - length - 0.4, peak - lead + k * spacing)) for k in range(3)]
    return triptych([(clip, a) for a in ats], length, beat=beat, voice=1, note=note or 'anticipation · action · reaction')


def quad(clips, length, beat=0.5, fit_h=0.74, y=0.47, note=''):
    return {'len': length, 'note': note, 'stack': [
        _sub(c, 2 + i, fit_h=fit_h, x=0.125 + 0.25 * i, y=y, delay=round(i * beat, 3), audio='mute')
        for i, c in enumerate(clips)]}


def offset(clip, length, side='right', scale=0.9, **kw):
    cid, at = _clip(clip)
    d = {'clip': cid, 'len': length, 'frame': 'paper', 'paper_scale': scale, 'x': 0.62 if side == 'right' else 0.38, **kw}
    if at is not None:
        d['at'] = at
    return d


def bands(clips, length, H=1920, beat=0.25, voice=None, note=''):
    n = len(clips); h = H // n
    return {'len': length, 'note': note, 'stack': [
        _sub(c, 2 + i, y=h * i + h // 2, band_h=h, delay=round(i * beat, 3), audio='sync' if i == voice else 'mute')
        for i, c in enumerate(clips)]}


def tiles(clips, length, beat=0.25, note=''):
    pos = [(0.25, 0.25), (0.75, 0.25), (0.25, 0.75), (0.75, 0.75)]
    return {'len': length, 'note': note, 'stack': [
        _sub(c, 2 + i, fit_h=0.5, x=x, y=y, delay=round(i * beat, 3), audio='mute') for i, (c, (x, y)) in enumerate(zip(clips, pos))]}


def count_structure(groups, cues, size=(1080, 1920), beat=None, voice=0, cards=None, card_track=None, hold=0.8,
                    note='', fps=30):
    """A counting structure: one section per count, each a bigger composition and one musical cell long.

    groups: one list of clips per section; its length is the section's panel count (1-4). The idea is that the
            count grows (1, 2, 3, 4); a count that shrinks or repeats is reported, not refused.
    cues:   section boundaries in seconds from the cue markers (bar or phrase onsets of the music): len(groups) + 1
            values, increasing. Lengths are the gaps, so every section lands on its cell.
    size:   frame size. Vertical (H > W): 2 and 3 are full-width bands, 4 is a 2 x 2 tile grid. Horizontal: 2 is a
            diptych, 3 a triptych, 4 a quad. 1 is always a full-frame single.
    beat:   reveal step between panels; default fits the reveals into the first half of each section.
    voice:  the audible panel (index in the group); the others are muted.
    cards:  optional card files, one per section (e.g. the count's word), laid over the section's start.
    hold:   seconds the full composition should hold after its last panel enters (a warning otherwise).
    fps:    the sequence frame rate. Section lengths are whole frames taken from the cue boundaries snapped to
            frames (relative to the first cue), so rounding never accumulates: every section starts within half a
            frame of its cue, however many sections there are.

    Returns {'items': edit_build items, 'sections': [{count, start, len, beat}], 'warnings': [...]}. A loop (the end
    cutting back to the start) is an editorial choice: end the last section on a cue that matches the first."""
    W, H = size
    if len(cues) != len(groups) + 1:
        raise ValueError(f'need {len(groups) + 1} cue times for {len(groups)} sections, got {len(cues)}')
    if any(b <= a for a, b in zip(cues, cues[1:])):
        raise ValueError('cue times must increase')
    if cards is not None and len(cards) != len(groups):
        raise ValueError('give one card per section')
    items, sections, warns = [], [], []
    for k, (g, a, b) in enumerate(zip(groups, cues, cues[1:])):
        n = len(g)
        L = round((round((b - cues[0]) * fps) - round((a - cues[0]) * fps)) / fps, 6)
        if L <= 0:
            raise ValueError(f'section {k + 1}: cues {a} and {b} fall on the same frame at {fps} fps')
        if not 1 <= n <= 4:
            raise ValueError(f'section {k + 1}: {n} panels; a count section has 1 to 4')
        if k and n <= len(groups[k - 1]):
            warns.append(f'section {k + 1}: {n} panels after {len(groups[k - 1])}; the count does not grow here')
        bt = beat if beat is not None else round(min(0.5, L / 2 / max(1, n - 1)) if n > 1 else 0.0, 3)
        if L - (n - 1) * bt < hold:
            warns.append(f'section {k + 1}: the full {n}-panel composition holds {L - (n - 1) * bt:.2f}s '
                         f'(< {hold}s); lengthen the cell or shorten the beat')
        v = min(voice, n - 1)
        if n == 1:
            cid, at = _clip(g[0])
            it = {'clip': cid, 'len': L, 'frame': 'fill', 'audio': 'sync', 'note': note or 'count 1'}
            if at is not None:
                it['at'] = at
        elif H > W:
            it = bands(g, L, H=H, beat=bt, voice=v, note=note) if n < 4 else tiles(g, L, beat=bt, note=note)
        else:
            it = (diptych(g[0], g[1], L, beat=bt, voice=v, note=note) if n == 2 else
                  triptych(g, L, beat=bt, voice=v, note=note) if n == 3 else quad(g, L, beat=bt, note=note))
        if 'stack' in it:
            for i, sub in enumerate(it['stack']):
                sub['audio'] = 'sync' if i == v else 'mute'
            it['note'] = note or f'count {n}'
        if cards:
            c = {'card': cards[k], 'len': L, 'over': True}
            if card_track:
                c['track'] = card_track
            items.append(c)
        items.append(it)
        sections.append({'count': n, 'start': round(cues[0] + round((a - cues[0]) * fps) / fps, 6), 'len': L,
                         'beat': bt})
    return {'items': items, 'sections': sections, 'warnings': warns}


def _id(s):
    return s.get('clip', s.get('path'))          # edit_build accepts a media id or a direct path per panel


def rects(stack, W, H, aspects):
    """Screen rectangles (x0, y0, x1, y1) of a stack's panels; aspects: clip -> display h/w."""
    out = []
    for s in stack:
        a = aspects.get(_id(s), PORTRAIT)
        if 'fit_h' in s:
            h = s['fit_h'] * H; w = h / a
            cx, cy = s['x'] * W, (s['y'] * H if s['y'] <= 1 else s['y'])
        else:                                   # band: full width, cropped to band_h
            w = W; h = min(s.get('band_h', 608), W * a)
            cx, cy = W / 2, (s['y'] * H if s['y'] <= 1 else s['y'])
        out.append((cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2))
    return out


def check(stack, W, H, aspects, tol=1.0):
    """Problems with a composition: panels outside the frame, overlapping panels, more than one audible panel,
    two panels on one track."""
    probs = []
    R = rects(stack, W, H, aspects)
    for s, (x0, y0, x1, y1) in zip(stack, R):
        if x0 < -tol or y0 < -tol or x1 > W + tol or y1 > H + tol:
            probs.append(f"{_id(s)}: panel leaves the frame ({x0:.0f},{y0:.0f})-({x1:.0f},{y1:.0f})")
    for i in range(len(R)):
        for j in range(i + 1, len(R)):
            a, b = R[i], R[j]
            if min(a[2], b[2]) - max(a[0], b[0]) > tol and min(a[3], b[3]) - max(a[1], b[1]) > tol:
                probs.append(f"{_id(stack[i])} / {_id(stack[j])}: panels overlap")
    if sum(1 for s in stack if s.get('audio') == 'sync') > 1:
        probs.append('more than one audible panel')
    tracks = [s.get('track') for s in stack]
    if len(set(tracks)) < len(tracks):
        probs.append('two panels share a video track (they would hide each other; edit_build moves one up)')
    return probs


def _aspect(path):
    j = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                                   'stream=width,height:stream_side_data=rotation:stream_tags=rotate', '-of', 'json', path],
                                  capture_output=True, text=True).stdout or '{}')
    st = (j.get('streams') or [{}])[0]
    w, h = st.get('width', 9), st.get('height', 16)
    rot = int((st.get('tags') or {}).get('rotate', 0) or 0)
    for sd in st.get('side_data_list', []) or []:
        rot = int(sd.get('rotation', rot))
    return (w / h) if abs(rot) in (90, 270) else (h / w)


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ('-h', '--help'):
        print(__doc__); sys.exit(0)
    if len(sys.argv) >= 3 and sys.argv[1] == 'count':
        spec = json.load(open(sys.argv[2]))
        r = count_structure(spec['groups'], spec['cues'], tuple(spec.get('size', (1080, 1920))), spec.get('beat'),
                            spec.get('voice', 0), spec.get('cards'), spec.get('card_track'), spec.get('hold', 0.8),
                            fps=spec.get('fps', 30))
        for w in r['warnings']:
            print('WARN ', w)
        for sec in r['sections']:
            print(f"count {sec['count']}: {sec['start']:.2f}s +{sec['len']:.2f}s, reveal every {sec['beat']:.2f}s")
        if '--out' in sys.argv:
            json.dump(r, open(sys.argv[sys.argv.index('--out') + 1], 'w'), indent=1)
        sys.exit(0)
    if len(sys.argv) < 3 or sys.argv[1] != 'check':
        print(__doc__); sys.exit(2)
    intent = json.load(open(sys.argv[2])); W, H = intent['size']
    aspects = {}
    for i, a in enumerate(sys.argv):
        if a == '--aspect':
            k, v = sys.argv[i + 1].split('='); aspects[k] = float(v)
    media = intent.get('media', {})
    n = bad = 0
    for ch in intent['chapters']:
        for it in ch['items']:
            if 'stack' not in it:
                continue
            for s in it['stack']:
                cid = _id(s)
                if cid not in aspects and (cid in media or 'path' in s):
                    aspects[cid] = _aspect(media.get(cid, s.get('path')))
            n += 1
            for p in check(it['stack'], W, H, aspects):
                bad += 1; print(f"{ch.get('name', '?')}: {p}")
    print(f'{n} compositions checked, {bad} problems')
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
