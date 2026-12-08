#!/usr/bin/env python3
"""Shot-by-shot rendered-content QA (SPLICE87 skill). Standard library + ffmpeg.

Does each shot of an export show the source the plan says it should, framed the way the plan says?
For sample times inside every shot it builds the EXPECTED picture locally (the source frame at the matching
source time, auto-rotated, scaled, cropped and positioned per the plan on a black canvas) and correlates it with
the exported frame inside the shot's visible area (grayscale, reduced size). A sideways, mis-scaled,
mis-positioned, wrongly cropped or wrong clip gives a low correlation; verify_export.py cannot see these.

It also scans the edges of each exported frame: a black or letterbox border where the plan says the shot
covers that edge (a missing fill, a crop that left a band, a rotated source) is reported.

Telling motion from framing (--offset-scan N): for each LOW shot, the midpoint is re-correlated with the source
time shifted by -N..+N frames. A clear peak means the geometry is right and the content is time-sensitive:
"offset" when the peak passes --min at a non-zero shift (variable frame rate, a sync or in-point slip of that many
frames), "motion" when it peaks but stays low (fast motion, motion blur, a busy ground). A flat, low curve means
"framing": wrong position, scale, crop, rotation or clip. Fix framing; look at motion before changing anything.

Usage:
  render_match.py PLAN.json EXPORT.mp4 [--min 0.6] [--samples 3] [--div 8] [--track TRACK.json]
                  [--edge 0.02] [--offset-scan N] [--json OUT.json]

PLAN is edit_build.py's plan.json (or any JSON with "size" and "shots" carrying path, src_in, rec_in, rec_out,
scale, x, y and optionally v_delay, crop [top, bottom] %, crop_lr [left, right] %, and keyframed positions as
"keys": {"x": [[t_rec, px], ...], "y": [[t_rec, px], ...]}). --track merges frame_track.py's output (keyed
"clip@rec_in") so keyframed reframes are checked at their interpolated positions.
Exit 1 when a shot is below --min or an unexpected black edge is found. Prints numbers only; no image leaves
the machine.
"""
import argparse, json, math, os, shutil, subprocess, sys


def gray(cmd, w, h):
    raw = subprocess.run(cmd + ['-f', 'rawvideo', '-pix_fmt', 'gray', '-'], capture_output=True).stdout
    return raw if len(raw) == w * h else None


def interp(keys, t):
    if not keys:
        return None
    if t <= keys[0][0]:
        return keys[0][1]
    for (t0, v0), (t1, v1) in zip(keys, keys[1:]):
        if t0 <= t <= t1:
            return v0 + (v1 - v0) * ((t - t0) / (t1 - t0) if t1 > t0 else 0)
    return keys[-1][1]


def crops(s):
    if isinstance(s.get('crop'), (int, float)):                 # older plans: one symmetric value
        ct = cb = s['crop'] / 100
    elif s.get('crop_asym'):
        ct, cb = s['crop_asym'][0] / 100, s['crop_asym'][1] / 100
    else:
        ct, cb = [c / 100 for c in (s.get('crop') or [0, 0])]
    cl, cr = [c / 100 for c in (s.get('crop_lr') or [0, 0])]
    return ct, cb, cl, cr


def expected_filter(s, x, y, W, H, w, h):
    sw = s['scale'] / 100
    ct, cb, cl, cr = crops(s)
    # Premiere's crop keeps the clip's anchor: the visible strip stays where it was, so pad back to full size.
    f = (f"scale=trunc(iw*{sw}/2)*2:trunc(ih*{sw}/2)*2,"
         f"crop=iw:ih*(1-{ct}-{cb}):0:ih*{ct},pad=iw:ih/(1-{ct}-{cb}):0:ih/(1-{ct}-{cb})*{ct}:black,"
         f"crop=iw*(1-{cl}-{cr}):ih:iw*{cl}:0,pad=iw/(1-{cl}-{cr}):ih:iw/(1-{cl}-{cr})*{cl}:0:black,"
         f"pad=width=max(iw\\,{W}*4):height=max(ih\\,{H}*4):x=({W}*2-iw/2):y=({H}*2-ih/2):color=black,"
         f"crop={W}:{H}:({W}*2-{x:.2f}):({H}*2-{y:.2f}),scale={w}:{h}")
    return f


def corr(e, a, idx):
    xs = [e[i] for i in idx]
    ys = [a[i] for i in idx]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    cov = sum((p - mx) * (q - my) for p, q in zip(xs, ys))
    vx = math.sqrt(sum((p - mx) ** 2 for p in xs))
    vy = math.sqrt(sum((q - my) ** 2 for q in ys))
    return cov / (vx * vy) if vx > 0 and vy > 0 else 0.0


def edge_problems(e, a, w, h, frac, dark=24):
    """Edges that are black in the export although the expected shot covers them."""
    n = max(1, int(round(min(w, h) * frac)))
    strips = {'top': [(x, y) for y in range(n) for x in range(w)],
              'bottom': [(x, y) for y in range(h - n, h) for x in range(w)],
              'left': [(x, y) for x in range(n) for y in range(h)],
              'right': [(x, y) for x in range(w - n, w) for y in range(h)]}
    out = []
    for name, px in strips.items():
        exp = sum(e[y * w + x] for x, y in px) / len(px)
        got = sum(a[y * w + x] for x, y in px) / len(px)
        if got < dark and exp >= dark:
            out.append(name)
    return out


def diagnose(scan, rmin, peak_gap=0.15):
    """scan: {frame_offset: r}. Returns (diagnosis, best_offset, best_r)."""
    if not scan:
        return 'unknown', None, None
    best = max(scan, key=lambda k: (scan[k], -abs(k)))
    vals = sorted(scan.values())
    med = vals[len(vals) // 2]
    if scan[best] >= rmin:
        return ('offset' if best != 0 else 'ok'), best, scan[best]
    if scan[best] - med >= peak_gap:
        return 'motion', best, scan[best]
    return 'framing', best, scan[best]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('plan'); ap.add_argument('export')
    ap.add_argument('--min', type=float, default=0.6, help='lowest acceptable correlation per shot (default 0.6)')
    ap.add_argument('--samples', type=int, default=1, help='sample times per shot (1 = midpoint; 3 = 25/50/75 %%)')
    ap.add_argument('--div', type=int, default=8, help='analysis size divisor (default 1/8 of the frame)')
    ap.add_argument('--track', help="frame_track.py output to merge (positions keyed 'clip@rec_in')")
    ap.add_argument('--edge', type=float, default=0.02, help='edge strip as a fraction of the short side (0 = off)')
    ap.add_argument('--offset-scan', type=int, default=0, metavar='N',
                    help='for LOW shots, re-correlate the midpoint with the source shifted by -N..+N frames and say '
                         'whether the problem is timing/motion or framing (default 0 = off)')
    ap.add_argument('--json', help='write the per-shot report here')
    a = ap.parse_args()
    if not shutil.which('ffmpeg'):
        sys.exit('missing dependency: ffmpeg (install ffmpeg, e.g. `brew install ffmpeg`)')
    plan = json.load(open(a.plan))
    track = json.load(open(a.track)) if a.track else {}
    W, H = plan['size']
    fps = plan.get('fps', 30)
    w, h = max(16, W // a.div), max(16, H // a.div)
    rows = []
    for i, s in enumerate(plan['shots'], 1):
        key = f"{s.get('clip', s.get('code'))}@{s['rec_in']:.3f}"
        tr = track.get(key, {})
        keys = dict(s.get('keys') or {})
        if 'keys' in tr:
            keys[tr['axis']] = tr['keys']
        start = s['rec_in'] + s.get('v_delay', 0)
        n = max(1, a.samples)
        ts = [start + (s['rec_out'] - start) * (k + 1) / (n + 1) for k in range(n)]
        rs, edges = [], set()

        def pos(t):
            x = interp(keys.get('x'), t)
            y = interp(keys.get('y'), t)
            x = x if x is not None else (tr['static'] if tr.get('axis') == 'x' and 'static' in tr else s['x'])
            y = y if y is not None else (tr['static'] if tr.get('axis') == 'y' and 'static' in tr else s['y'])
            return x, y

        def frames_at(t, shift=0.0):
            st = s['src_in'] + (t - s['rec_in']) + shift   # delayed pictures keep source sync
            x, y = pos(t)
            e = gray(['ffmpeg', '-v', 'error', '-ss', f'{max(0.0, st):.3f}', '-i', s['path'], '-frames:v', '1',
                      '-vf', expected_filter(s, x, y, W, H, w, h)], w, h)
            g = gray(['ffmpeg', '-v', 'error', '-ss', f'{t:.3f}', '-i', a.export, '-frames:v', '1',
                      '-vf', f'scale={w}:{h}'], w, h)
            if e is None or g is None:
                return None, None, None
            idx = [j for j in range(w * h) if e[j] > 8]
            return (e, g, idx) if len(idx) >= 50 else (None, None, None)

        for t in ts:
            e, g, idx = frames_at(t)
            if e is None:
                continue
            rs.append(corr(e, g, idx))
            if a.edge > 0:
                edges.update(edge_problems(e, g, w, h, a.edge))
        r = round(min(rs), 3) if rs else None
        row = {'shot': i, 'clip': s.get('clip', s.get('code')), 'rec_in': s['rec_in'], 'r': r,
               'black_edges': sorted(edges)}
        if a.offset_scan > 0 and (r is None or r < a.min):
            tm = start + (s['rec_out'] - start) / 2
            scan = {}
            for k in range(-a.offset_scan, a.offset_scan + 1):
                e, g, idx = frames_at(tm, k / fps)
                if e is not None:
                    scan[k] = round(corr(e, g, idx), 3)
            d, k, rb = diagnose(scan, a.min)
            row['offset_scan'] = {'frames': {str(k2): v for k2, v in scan.items()}, 'best_offset': k, 'best_r': rb,
                                  'diagnosis': d}
        rows.append(row)
    nums = sorted(x['r'] for x in rows if x['r'] is not None)
    bad = [x for x in rows if x['r'] is None or x['r'] < a.min]
    edge = [x for x in rows if x['black_edges']]
    med = nums[len(nums) // 2] if nums else float('nan')
    print(f'shots {len(rows)} · median r {med:.3f} · below {a.min}: {len(bad)} · black edges: {len(edge)}')
    for x in sorted(bad, key=lambda z: (z['r'] is not None, z['r'] or 0)):
        sc = x.get('offset_scan')
        why = (f" · scan: {sc['diagnosis']} (best {sc['best_offset']:+d} f, r {sc['best_r']})"
               if sc and sc['best_offset'] is not None else '')
        print(f"  LOW   shot {x['shot']} {x['clip']} at {x['rec_in']:.2f}s: r {x['r']}{why}")
    for x in edge:
        print(f"  EDGE  shot {x['shot']} {x['clip']} at {x['rec_in']:.2f}s: black {', '.join(x['black_edges'])}")
    if a.json:
        os.makedirs(os.path.dirname(os.path.abspath(a.json)), exist_ok=True)
        json.dump({'min': a.min, 'median_r': med if nums else None, 'shots': rows}, open(a.json, 'w'), indent=1)
    return 1 if bad or edge else 0


if __name__ == '__main__':
    sys.exit(main())
