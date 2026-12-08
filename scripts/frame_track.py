#!/usr/bin/env python3
"""Subject-aware reframing and whole-shot visibility analysis (SPLICE87 skill). Standard library.

For every shot of a plan whose crop is one-dimensional (a portrait source filling a landscape frame: vertical
position; a landscape source filling a portrait frame: horizontal position; a landscape band in a stack:
asymmetric top/bottom crop) it follows the subject through the WHOLE used window and proposes framing:

  1. detections: timed person/face boxes inside the source window (from --detections, or --detect runs
     scripts/vision_dense.swift on macOS; boxes are normalised, top-left origin, display orientation),
  2. tracking: starts from a seed point (e.g. where attribute evidence placed the protagonist) or the most
     prominent person, then links boxes frame to frame by overlap and nearness,
  3. target: the subject's box widened to nearby people (the action), with a little headroom; when the
     subject is taller than the visible band, the head and upper body lead instead,
  4. motion: leading gaps hold the first detection (a centre fallback makes an artificial whip), ~1 s
     smoothing, a speed limit (0.35 visible widths per second), then at most 4 keyframes, to be eased; keys are
     kept --key-margin px (24) inside the crop limit, because Premiere's eased (bezier) interpolation can overshoot
     between two keys that sit close to the limit and uncover a black edge mid-shot,
  5. visibility: coverage = share of sampled frames with the subject inside the crop. When the subject cannot
     fit, the upper body (top 45 %) must be inside instead. Below --min-coverage (0.8) the shot is marked
     "recompose": use a full-frame or paper composition rather than cropping the subject out.

  6. window search (--search): when a shot cannot keep its subject in the crop, scan the whole clip for the window
     of the same length that keeps it best and, when that beats the current window, suggest its in-point (edit the
     intent's "at"; check the suggested coverage, which can still be below --min-coverage); detections that cover
     the whole clip are needed (with --detect they are computed and cached).

Usage:
  frame_track.py PLAN.json OUT.json --detections DETS.jsonl [--fps 5] [--seeds SEEDS.json] [--min-coverage 0.8] [--search]
                 [--key-margin 24]
  frame_track.py PLAN.json OUT.json --detect [--cache DIR] ...      # macOS: runs vision_dense.swift per shot

DETS.jsonl lines: {"clip": "A", "t": 12.4, "w": 540, "h": 960, "humans": [[x, y, w, h], ...], "faces": [[x, y, w, h, q], ...]}
SEEDS.json: {"A@3.000": [0.5, 0.3]}  (clip@rec_in -> normalised x, y)
Output per "clip@rec_in": {axis, coverage, fits, verdict: ok|low|recompose, static | keys [[t_rec, px], ...]
(apply with set_clip_transform at each time, then set_keyframe_interpolation ease), band: crop [top, bottom] %
and y}. Numbers only.
"""
import argparse, hashlib, json, os, shutil, subprocess, sys
from pathlib import Path

SPEED = 0.35          # visible widths per second
UPPER_BODY = 0.45     # share of a person box that is head and torso
KEY_MARGIN = 24       # px kept between an eased key and the crop limit (bezier ease can overshoot past the keys)


def iou(p, q):
    ax, ay, aw, ah = p[:4]
    bx, by, bw, bh = q[:4]
    ix = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0, min(ay + ah, by + bh) - max(ay, by))
    i = ix * iy
    u = aw * ah + bw * bh - i
    return i / u if u > 0 else 0


def track(frames, seed=None):
    """One box per frame (or None): the subject, followed by overlap and nearness."""
    path, cur = [], None
    for fr in frames:
        hs = fr.get('humans') or []
        if not hs:
            path.append(None)
            continue
        if cur is None:
            if seed:
                cur = min(hs, key=lambda h: abs(h[0] + h[2] / 2 - seed[0]) + abs(h[1] + h[3] / 4 - seed[1]))
            else:
                cur = max(hs, key=lambda h: h[2] * h[3] * (1.2 - abs(h[0] + h[2] / 2 - 0.5)))
        else:
            best = max(hs, key=lambda h: iou(h, cur) - 0.5 * (abs(h[0] - cur[0]) + abs(h[1] - cur[1])))
            if not (iou(best, cur) > 0.05 or (abs(best[0] - cur[0]) < 0.15 and abs(best[1] - cur[1]) < 0.15)):
                path.append(None)        # subject not found in this frame: unverified, never a stale box
                continue
            cur = best
        path.append(cur)
    return path


def smooth(vals, k):
    out = []
    for i in range(len(vals)):
        w = [v for v in vals[max(0, i - k): i + k + 1] if v is not None]
        out.append(sum(w) / len(w) if w else None)
    return out


def hold_gaps(vals):
    """Leading gaps take the first real value, later gaps the previous one."""
    first = next((v for v in vals if v is not None), None)
    out, prev = [], first
    for v in vals:
        prev = v if v is not None else prev
        out.append(prev)
    return out


def limit_speed(vals, per_step, lo, hi):
    out, prev = [], None
    for c in vals:
        if prev is not None:
            c = max(prev - per_step, min(prev + per_step, c))
        c = min(max(c, lo), hi)
        out.append(c)
        prev = c
    return out


def reduce_keys(points, n=4):
    """At most n points: the ends plus the points furthest from a straight interpolation."""
    if len(points) <= n:
        return points
    keep = [0, len(points) - 1]
    while len(keep) < n:
        keep.sort()
        best, bi = -1.0, None
        for a, b in zip(keep, keep[1:]):
            (ta, va), (tb, vb) = points[a], points[b]
            for i in range(a + 1, b):
                t, v = points[i]
                lin = va + (vb - va) * ((t - ta) / (tb - ta) if tb > ta else 0)
                if abs(v - lin) > best:
                    best, bi = abs(v - lin), i
        if bi is None or best < 1.0:
            break
        keep.append(bi)
    return [points[i] for i in sorted(keep)]


def clamp_keys(keys, centre, limit, margin=KEY_MARGIN):
    """Keep eased keys at least `margin` px inside the crop limit (centre +/- limit is where the source edge meets the
    frame edge). Eased interpolation overshoots between keys; a key that touches the limit uncovers black rows."""
    m = max(0.0, limit - margin)
    return [[t, round(min(max(v, centre - m), centre + m), 1)] for t, v in keys]


def axis_for(shot, W, H, aspect):
    if shot['frame'] == 'band':
        return 'band'
    if shot['frame'] != 'fill':
        return None
    if W > H and aspect > 1.0:
        return 'y'
    if H > W and aspect < 1.0:
        return 'x'
    return None


def analyse(shot, frames, W, H, fps, seed=None, min_cov=0.8, key_margin=KEY_MARGIN):
    if not frames:
        return None
    aspect = frames[0]['h'] / frames[0]['w']
    axis = axis_for(shot, W, H, aspect)
    if axis is None:
        return None
    ax = 'y' if axis in ('y', 'band') else 'x'
    i0, i1 = (1, 3) if ax == 'y' else (0, 2)
    if axis == 'band':
        L = W * aspect
        ct, cb = [c / 100 for c in (shot.get('crop') or [0, 0])]
        vis = max(0.05, 1 - ct - cb)
    else:
        L = (W * aspect) if ax == 'y' else (H / aspect)
        vis = (H if ax == 'y' else W) / L
    path = track(frames, seed)
    cents, boxes = [], []
    for fr, b in zip(frames, path):
        if b is None:
            cents.append(None)
            boxes.append(None)
            continue
        near = [h for h in fr['humans'] if h is not b and abs((h[0] + h[2] / 2) - (b[0] + b[2] / 2)) < 0.25
                and abs((h[1] + h[3] / 2) - (b[1] + b[3] / 2)) < 0.25]
        lo = min([b[i0]] + [h[i0] for h in near])
        hi = max([b[i0] + b[i1]] + [h[i0] + h[i1] for h in near])
        if hi - lo > vis * 0.9:               # too big to fit: favour the subject's head and upper body
            c = b[1] + min(b[3], vis) * 0.5 if ax == 'y' else b[0] + b[2] / 2
        else:
            c = (lo + hi) / 2 - (0.06 * vis if ax == 'y' else 0)
        cents.append(c)
        boxes.append(b)
    if all(c is None for c in cents):
        return {'axis': axis, 'coverage': None, 'frames': 0, 'verdict': 'no-subject',
                'note': 'no person detected in the window: framing unverified'}
    pos = limit_speed(smooth(hold_gaps(cents), max(1, int(round(fps)))), SPEED * vis / fps, vis / 2, 1 - vis / 2)
    sizes = sorted(b[i1] for b in boxes if b is not None)
    subj = sizes[len(sizes) // 2]
    fits = subj <= vis * 0.9
    ok = n = 0
    for c, b in zip(pos, boxes):
        if b is None:
            continue
        n += 1
        s0 = b[i0]
        s1 = s0 + b[i1] * (1.0 if fits else UPPER_BODY)
        ok += 1 if (s0 >= c - vis / 2 - 0.01 and s1 <= c + vis / 2 + 0.01) else 0
    cov = round(ok / n, 3)
    rec = {'axis': axis, 'coverage': cov, 'frames': n, 'sampled': len(frames), 'subj': round(subj, 3),
           'vis': round(vis, 3), 'fits': fits, 'rule': 'whole subject' if fits else 'upper body',
           'verdict': 'ok' if cov >= 0.9 else ('low' if cov >= min_cov else 'recompose')}
    if rec['verdict'] == 'recompose':
        rec['note'] = 'subject outside the crop for much of the shot: use a full-frame or paper composition'
    if axis == 'band':
        c = sum(pos) / len(pos)
        top = min(max(0.0, c - vis / 2), 1 - vis)
        bottom = max(0.0, 1 - vis - top)
        # Premiere's crop keeps the clip's anchor: move the clip so the kept strip sits where the band was
        dy = ((ct + (1 - ct - cb) / 2) - (top + vis / 2)) * L
        rec.update({'crop': [round(top * 100, 2), round(bottom * 100, 2)], 'y': round(shot['y'] + dy, 1)})
        return rec
    px = (lambda c: H / 2 + (0.5 - c) * L) if ax == 'y' else (lambda c: W / 2 + (0.5 - c) * L)
    rng = (max(pos) - min(pos)) * L
    rec['range_px'] = round(rng, 1)
    if rng < 40:
        rec['static'] = round(px(sum(pos) / len(pos)), 1)
    else:
        pts = [[round(shot['rec_in'] + (fr['t'] - shot['src_in']), 3), round(px(c), 1)] for fr, c in zip(frames, pos)]
        rec['keys'] = clamp_keys(reduce_keys(pts, 4), H / 2 if ax == 'y' else W / 2,
                                 (L - (H if ax == 'y' else W)) / 2, key_margin)
        rec['interpolation'] = 'ease'
        rec['key_margin'] = key_margin
    return rec


def swift_tool(name, cache):
    if sys.platform != 'darwin' or not shutil.which('swiftc'):
        sys.exit(f'missing dependency: {name} needs macOS with swiftc (Xcode Command Line Tools); '
                 f'pass --detections instead')
    src = Path(__file__).with_name(f'{name}.swift')
    exe = Path(cache) / f'{name}-{hashlib.sha256(src.read_bytes()).hexdigest()[:10]}'
    if not exe.exists():
        exe.parent.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(['swiftc', '-O', str(src), '-o', str(exe)], capture_output=True, text=True)
        if r.returncode:
            sys.exit(f'{name}.swift failed to compile:\n{r.stderr[-600:]}')
    return str(exe)


def detect(shot, fps, cache):
    exe = swift_tool('vision_dense', cache)
    out = Path(cache) / f"{hashlib.sha1(shot['path'].encode()).hexdigest()[:12]}_{shot['src_in']:.2f}_{shot['src_out']:.2f}_{fps}.jsonl"
    if not out.exists():
        lst = out.with_suffix('.txt')
        lst.write_text(f"{shot.get('clip')}\t{shot['path']}\t{shot['src_in']:.3f}\t{shot['src_out']:.3f}\t{fps}\n")
        subprocess.run([exe, str(lst), str(out)], capture_output=True)
    return [json.loads(x) for x in open(out)] if out.exists() else []


def probe_duration(path):
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', path],
                       capture_output=True, text=True)
    return float(r.stdout.strip() or 0)


def search_window(shot, frames, W, H, fps, seed, min_cov, step=0.5):
    """Best window of the shot's length elsewhere in the clip: the in-point whose crop keeps the subject inside for
    the largest share of the window (frames without any subject count against it). Returns {at, coverage} or None."""
    L = shot['src_out'] - shot['src_in']
    if not frames or L <= 0:
        return None
    end = frames[-1]['t']; best = None; t = max(0.0, frames[0]['t'])
    while t + L <= end + 1e-6:
        win = [f for f in frames if t - 1e-3 <= f['t'] <= t + L + 1e-3]
        if len(win) >= 3:
            r = analyse({**shot, 'src_in': t, 'src_out': t + L}, win, W, H, fps, seed, min_cov)
            if r and r.get('coverage') is not None:
                score = r['coverage'] * r['frames'] / len(win)
                if best is None or score > best['coverage'] + 1e-9:
                    best = {'at': round(t, 2), 'coverage': round(score, 3)}
        t += step
    return best


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('plan'); ap.add_argument('out')
    ap.add_argument('--detections', help='JSONL of timed detections (clip, t, w, h, humans, faces)')
    ap.add_argument('--detect', action='store_true', help='run scripts/vision_dense.swift (macOS) for each shot')
    ap.add_argument('--cache', default='.film-editor/vision/dense', help='detection cache for --detect')
    ap.add_argument('--fps', type=float, default=5.0, help='detection rate inside each window (default 5)')
    ap.add_argument('--seeds'); ap.add_argument('--min-coverage', type=float, default=0.8)
    ap.add_argument('--search', action='store_true',
                    help='for low/recompose/no-subject shots, scan the whole clip for the window of the same length that '
                         'keeps the subject in the crop best, and report it as "suggest": {at, coverage} when it '
                         'beats the current window')
    ap.add_argument('--step', type=float, default=0.5, help='window step for --search (s)')
    ap.add_argument('--key-margin', type=float, default=KEY_MARGIN,
                    help='px between an eased key and the crop limit (default 24; 0 = off)')
    a = ap.parse_args()
    if not (a.detections or a.detect):
        ap.error('give --detections FILE or --detect')
    plan = json.load(open(a.plan))
    seeds = json.load(open(a.seeds)) if a.seeds else {}
    dets = {}
    if a.detections:
        for line in open(a.detections):
            if line.strip():
                d = json.loads(line)
                dets.setdefault(d['clip'], []).append(d)
    W, H = plan['size']
    res = {}
    for s in plan['shots']:
        if s['frame'] not in ('fill', 'band'):
            continue
        if a.detect:
            frames = detect(s, a.fps, a.cache)
        else:
            frames = sorted((d for d in dets.get(s.get('clip'), []) if s['src_in'] - 1e-3 <= d['t'] <= s['src_out'] + 1e-3),
                            key=lambda d: d['t'])
        key = f"{s.get('clip')}@{s['rec_in']:.3f}"
        rec = analyse(s, frames, W, H, a.fps, seeds.get(key), a.min_coverage, a.key_margin)
        if rec:
            if a.search and rec['verdict'] != 'ok':
                if a.detect:
                    whole = detect({**s, 'src_in': 0.0, 'src_out': probe_duration(s['path'])}, a.fps, a.cache)
                else:
                    whole = sorted(dets.get(s.get('clip'), []), key=lambda d: d['t'])
                best = search_window(s, whole, W, H, a.fps, seeds.get(key), a.min_coverage, a.step)
                # compare like with like: the window score counts frames without a subject against the window
                cur = (rec['coverage'] or 0.0) * rec['frames'] / max(1, rec.get('sampled', len(frames)))
                if best and best['coverage'] > cur + 1e-9:
                    rec['suggest'] = best
            res[key] = rec
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    json.dump(res, open(a.out, 'w'), indent=1)
    low = {k: v['coverage'] for k, v in res.items() if v['verdict'] in ('low', 'recompose', 'no-subject')}
    print(f"{len(res)} shots analysed · keyframed {sum(1 for v in res.values() if 'keys' in v)} · "
          f"static {sum(1 for v in res.values() if 'static' in v)} · band crops {sum(1 for v in res.values() if 'crop' in v)} · "
          f"needs attention {len(low)}")
    for k, v in res.items():
        if v['verdict'] != 'ok':
            print(f"  {v['verdict'].upper():10} {k}: coverage {v['coverage']} ({v.get('rule', '')})"
                  + (f" · try at {v['suggest']['at']} s (coverage {v['suggest']['coverage']})" if v.get('suggest') else ''))
    return 0


if __name__ == '__main__':
    sys.exit(main())
