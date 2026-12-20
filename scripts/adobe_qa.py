#!/usr/bin/env python3
"""Frame-content QA for rendered designed recipes: measures what is on screen, never approves taste.

Decodes a few frames of the rendered transparent MOV at reduced size (ffmpeg, raw RGBA) and checks the
claimed behaviour: a mask reveal that widens then closes, depth layers that move by different amounts,
words that arrive one after another; for compositing recipes, a reveal that grows from its edge, photographs
that land on their beats, a pinned pivot, picture only inside a matte, and a window that ends as the footage. Results are measurements; a person still judges the result.
"""
import argparse
import json
import subprocess
from pathlib import Path

import adobe_ae
import adobe_ae_composite as composite
from adobe_common import AdobeError, atomic_json

SCALE_W = 320


def frames(movie, config, indices):
    w = SCALE_W
    h = round(config['height'] * w / config['width'])
    select = '+'.join('eq(n\\,%d)' % i for i in sorted(set(indices)))
    cmd = ['ffmpeg', '-nostdin', '-v', 'error', '-i', str(movie), '-vf', "select='%s',scale=%d:%d" % (select, w, h),
           '-vsync', '0', '-f', 'rawvideo', '-pix_fmt', 'rgba', '-']
    data = subprocess.run(cmd, capture_output=True, timeout=120, check=True).stdout
    size = w * h * 4
    ordered = sorted(set(indices))
    if len(data) != size * len(ordered):
        raise AdobeError('Could not decode the requested frames')
    return w, h, {i: data[k * size:(k + 1) * size] for k, i in enumerate(ordered)}


def alpha_extent(frame, w, h, y0, y1, threshold=96, colour=None, tol=48):
    """Left and right visible extent in rows y0..y1; with a colour, only pixels near it count (ignores a plate)."""
    left, right = None, None
    for y in range(max(0, y0), min(h, y1)):
        row = frame[y * w * 4:(y + 1) * w * 4]
        for x in range(w):
            o = x * 4
            if row[o + 3] > threshold and (colour is None or all(abs(row[o + k] - colour[k]) <= tol for k in range(3))):
                left = x if left is None else min(left, x)
                right = x if right is None else max(right, x)
    return None if left is None else (left, right)


def lower_third(movie, config):
    layout = adobe_ae.craft.layout(config)
    fps = config['fps']
    scale = SCALE_W / config['width']
    band = (int((layout['title_base'] - layout['title_size'] * 1.05) * scale), int((layout['title_base'] + layout['title_size'] * .3) * scale))
    t = layout['t']
    marks = [t['title_in'][0], t['title_in'][0] + (t['title_in'][1] - t['title_in'][0]) * .55, t['title_in'][1] + .05, t['exit'][0] - .1,
             t['exit'][0] + (t['exit'][1] - t['exit'][0]) * .4, t['exit'][1] - .02]
    idx = [round(m * fps) for m in marks]
    w, h, fr = frames(movie, config, idx)
    ink = tuple(round(v * 255) for v in config['foreground'])  # count text pixels only, never the plate
    extents = [alpha_extent(fr[i], w, h, band[0], band[1], 24, ink, 90) for i in idx]
    widths = [0 if e is None else e[1] - e[0] for e in extents]
    lefts = [None if e is None else e[0] for e in extents]
    ok = (widths[1] > widths[0] + 2 and widths[2] >= widths[1] and widths[3] >= widths[2] - 2
          and lefts[4] is not None and lefts[3] is not None and lefts[4] > lefts[3] + 2)
    return {'check': 'mask reveal opens left-to-right and closes left-to-right', 'frames': idx,
            'title_band_width_px_at_320': widths, 'left_edge_px_at_320': lefts, 'passed': bool(ok)}


def top_profile(frame, w, h, colour, tol=14):
    profile = []
    for x in range(w):
        top = h
        for y in range(h):
            o = (y * w + x) * 4
            if frame[o + 3] > 200 and all(abs(frame[o + k] - colour[k]) <= tol for k in range(3)):
                top = y
                break
        profile.append(top)
    return profile


def best_shift(a, b, limit=24):
    """Horizontal shift of a ridge: the move of its highest point (well conditioned, unlike correlation of smooth curves)."""
    def peak(profile):
        lo, hi = int(len(profile) * .15), int(len(profile) * .85)
        window = profile[lo:hi]
        return lo + window.index(min(window))
    return peak(b) - peak(a)


def centroid_x(frame, w, h, colour, tol=10, region=None, edge=None):
    xs = []
    x0, x1, y0, y1 = region or (0, w, 0, h)
    for y in range(y0, y1):
        for x in range(x0, x1):
            o = (y * w + x) * 4
            if frame[o + 3] > 200 and all(abs(frame[o + k] - colour[k]) <= tol for k in range(3)):
                xs.append(x)
    if not xs:
        return None
    return max(xs) if edge == 'right' else sum(xs) / len(xs)


def parallax(movie, config):
    last = round(config['duration'] * config['fps']) - 2
    w, h, fr = frames(movie, config, [1, last])
    a, b = fr[1], fr[last]
    layers = {}
    for name, colour in (('far ridge', (0x5C, 0x7F, 0x7C)), ('mid ridge', (0x2F, 0x54, 0x56)), ('near ridge', (0x16, 0x28, 0x2A))):
        layers[name] = best_shift(top_profile(a, w, h, colour), top_profile(b, w, h, colour))
    sun_region = (int(w * .6), w, 0, int(h * .5))  # right side only: the title uses the same paper colour
    sun0, sun1 = centroid_x(a, w, h, (0xF1, 0xEC, 0xE1), 10, sun_region), centroid_x(b, w, h, (0xF1, 0xEC, 0xE1), 10, sun_region)
    layers['sun'] = None if sun0 is None or sun1 is None else round(sun1 - sun0, 1)
    bar = (0, int(w * .45), int(h * .3), int(h * .41))  # the bracket's top arm; the title starts lower
    accent = tuple(round(v * 255) for v in config['accent'])  # the bracket takes the film's accent colour
    fg0 = centroid_x(a, w, h, accent, 16, bar, 'right')
    fg1 = centroid_x(b, w, h, accent, 16, bar, 'right')
    layers['foreground bracket'] = None if fg0 is None or fg1 is None else round(fg1 - fg0, 1)
    values = [layers['far ridge'], layers['mid ridge'], layers['near ridge']]
    fg = layers['foreground bracket']
    # Ridge peaks mix truck and dolly (dolly expands from the centre), so they are informational.
    # Depth is judged by the extremes: the foreground bracket must move clearly more than the sun.
    sun = layers['sun']
    ok = fg is not None and sun is not None and abs(fg) >= 3 * max(abs(sun), 1) and abs(fg) >= 10
    return {'check': 'nearer layers move farther than distant layers', 'frames': [1, last],
            'horizontal_shift_px_at_320': layers, 'ridge_values_informational': True, 'passed': bool(ok)}


def type_stagger(movie, config):
    layout = adobe_ae.craft.layout(config)
    fps, scale = config['fps'], SCALE_W / config['width']
    t = layout['t']
    start, end = t['lead_in'][0], t['lead_in'][1] + .15
    idx = [round((start + (end - start) * k / 9) * fps) for k in range(10)]
    w, h, fr = frames(movie, config, idx)
    y0, y1 = int((layout['lead_base'] - layout['lead_size'] * 1.0) * scale), int((layout['lead_base'] + layout['lead_size'] * .3) * scale)
    ink = tuple(round(v * 255) for v in config['foreground'])
    extents = [alpha_extent(fr[i], w, h, y0, y1, 128, ink, 70) for i in idx]
    seen = [e for e in extents if e]
    rights = [e[1] for e in seen]
    lefts = [e[0] for e in seen]
    steps = sum(1 for p, q in zip(rights, rights[1:]) if q > p + 3)
    words = len(config['title'].split()) - 1
    ok = (len(seen) >= 3 and steps >= min(2, max(1, words - 1)) and max(lefts) - min(lefts) <= 4
          and rights[-1] > rights[0] * 1.5)
    return {'check': 'lead words arrive one after another: right edge advances in steps, left edge fixed', 'frames': idx,
            'right_edge_px_at_320': [None if e is None else e[1] for e in extents],
            'left_edge_px_at_320': [None if e is None else e[0] for e in extents], 'steps': steps, 'passed': bool(ok)}


CHECKS = {'lower_third_reveal': lower_third, 'parallax_depth': parallax, 'type_stagger': type_stagger}


# ------------------------------------------------------------------ compositing recipes (generator 5)

def coverage(frame, w, h, paper=None, threshold=128, tol=24):
    """Fraction of pixels that carry picture: opaque, and (on a paper ground) not the paper colour."""
    hit = 0
    for o in range(0, w * h * 4, 4):
        if frame[o + 3] > threshold and (paper is None or any(abs(frame[o + k] - paper[k]) > tol for k in range(3))):
            hit += 1
    return hit / (w * h)


def lab_plate(movie, config):
    """Check separately visible changes in decoded alpha. Never infer typography quality."""
    design = adobe_ae.craft.layout(config)
    cue = design['frame']
    idx = [0, cue[3] + 1, cue[6], cue[7] - 1, cue[8] + 1]
    w, h, samples = frames(movie, config, idx)
    first, held, last = (samples[i] for i in idx[1:4])
    coverage_at = [round(coverage(samples[i], w, h), 5) for i in idx]
    checks = {'clear_ends': coverage_at[0] == coverage_at[-1] == 0,
              'first_read': coverage_at[1] > .001, 'second_read': coverage_at[2] > coverage_at[1],
              'rest': changed(held, last) < .001}

    def pixels(frame, x0, x1, y0, y1):
        return sum(frame[(y * w + x) * 4 + 3] > 128
                   for y in range(round(h*y0), round(h*y1)) for x in range(round(w*x0), round(w*x1)))

    extra = {}
    if config['recipe'] == 'interval_diagram':
        # Isolate each bar from the shared baseline and from all four labels.
        lengths = [pixels(held, .27, .81, y-.01, y+.01) /
                   (round(h*(y+.01)) - round(h*(y-.01))) for y in (.45, .68)]
        extra['bar_width_px'] = lengths
        checks['scale'] = all(abs(px - wanted * w / config['width']) <= 2
                              for px, wanted in zip(lengths, design['widths']))
        checks['ordered'] = pixels(first, .27, .81, .44, .46) > 0 and not pixels(first, .27, .81, .67, .69)
    elif config['recipe'] == 'island_locator':
        def marked(frame, dot):
            x, y = dot[0] / config['width'], dot[1] / config['height']
            return pixels(frame, x-.01, x+.01, y-.018, y+.018) >= 4
        a, b = design['dots']
        checks['registered'] = marked(first, a) and not marked(first, b) and marked(held, a) and marked(held, b)
        checks['coasts'] = coverage(first, w, h, threshold=32) - coverage_at[1] > .01
        checks['labels'] = (pixels(first, .06, .385, .365, .50) > 0
                            and not pixels(first, .06, .385, .575, .72)
                            and pixels(held, .06, .385, .575, .72) > 0)
    else:
        ext = alpha_extent(held, w, h, round(h*.60), round(h*.63), threshold=70)
        title = alpha_extent(held, w, h, round(h*.35), round(h*.58))
        checks['measure'] = bool(ext and title and abs((title[1]-title[0]) - (ext[1]-ext[0])) <= 4)
        checks['outcome'] = not pixels(first, .06, .94, .66, .88) and pixels(held, .06, .94, .66, .88) > 0
    return {'check': 'ordered reveals, stable hold and clear handles', 'frames': idx,
            'coverage': coverage_at, 'checks': checks, 'passed': all(checks.values()), **extra}


CHECKS.update(dict.fromkeys(adobe_ae.craft.lab.COUNTS, lab_plate))


def changed(a, b, tol=24):
    """Fraction of pixels whose colour or alpha changed between two frames."""
    n = len(a) // 4
    hit = sum(1 for o in range(0, len(a), 4) if abs(a[o + 3] - b[o + 3]) > 64 or any(abs(a[o + k] - b[o + k]) > tol for k in range(3)))
    return hit / n


def centroid(frame, w, h, threshold=128):
    sx = sy = n = 0
    for y in range(h):
        for x in range(w):
            if frame[(y * w + x) * 4 + 3] > threshold:
                sx += x
                sy += y
                n += 1
    return None if not n else (sx / n, sy / n)


def patch_diff(a, b, w, h, cx, cy, r=3):
    total = n = 0
    for y in range(max(0, int(cy) - r), min(h, int(cy) + r + 1)):
        for x in range(max(0, int(cx) - r), min(w, int(cx) + r + 1)):
            o = (y * w + x) * 4
            total += sum(abs(a[o + k] - b[o + k]) for k in range(3)) / 3
            n += 1
    return total / n if n else 0.0


def _index(config, t):
    last = round(config['duration'] * config['fps']) - 1
    return max(0, min(last, round(t * config['fps'])))


def mask_reveal(movie, config, package=None):
    t0, t1 = config['reveal']
    marks = [t0, t0 + (t1 - t0) * .25, t0 + (t1 - t0) * .5, t0 + (t1 - t0) * .75, t1 + 2 / config['fps']]
    idx = [_index(config, m) for m in marks]
    w, h, fr = frames(movie, config, idx)
    cov = [round(coverage(fr[i], w, h), 4) for i in idx]
    grows = all(b >= a - .005 for a, b in zip(cov, cov[1:])) and sum(1 for a, b in zip(cov, cov[1:]) if b > a + .01) >= 3
    probe = fr[idx[1] if config['direction'] == 'iris' else idx[2]]
    c = centroid(probe, w, h)
    d = config['direction']
    if c is None:
        side = False
    elif d == 'down':
        side = c[1] < h * .5
    elif d == 'up':
        side = c[1] > h * .5
    elif d == 'right':
        side = c[0] < w * .5
    elif d == 'left':
        side = c[0] > w * .5
    else:
        side = abs(c[0] - config['origin'][0] * w) < w * .15 and abs(c[1] - config['origin'][1] * h) < h * .15
    ok = cov[0] < .05 and grows and cov[-1] >= .97 and side
    return {'check': 'the mask opens from its edge (or origin) in the requested direction until the frame is full',
            'frames': idx, 'coverage': cov, 'probe_centroid_px_at_320': c and [round(v, 1) for v in c],
            'direction': d, 'passed': bool(ok)}


def photo_collage(movie, config, package=None):
    fps = config['fps']
    marks = [max(0, config['start'] - 1 / fps)] + [config['start'] + i * config['beat'] + config['entry'] + 1 / fps
                                                   for i in range(len(config['photos']))]
    idx = [_index(config, m) for m in marks]
    w, h, fr = frames(movie, config, idx)
    paper = tuple(round(v * 255) for v in config['paper']) if config['paper_ground'] else None
    cov = [round(coverage(fr[i], w, h, paper), 4) for i in idx]
    steps = [round(changed(fr[a], fr[b]), 4) for a, b in zip(idx, idx[1:])]
    ok = cov[0] < .01 and all(s > .003 for s in steps) and cov[-1] > .02
    return {'check': 'nothing before the first beat; every photograph changes the picture when it lands',
            'frames': idx, 'coverage': cov, 'changed_per_beat': steps, 'paper_ground': paper is not None, 'passed': bool(ok)}


def registered_pair(movie, config, package):
    media = {m['role']: m for m in json.loads((Path(package) / 'package.json').read_text())['media']}
    W, H = config['width'], config['height']
    _, (px, py) = composite.registered_pivot(config, media['photo']['dimensions'])
    if not (0 <= px < W and 0 <= py < H):
        raise AdobeError('The requested pivot is outside the visible frame after cover-fit')
    a, b = _index(config, config['move'][0] + 1 / config['fps']), _index(config, config['move'][1] - 1 / config['fps'])
    w, h, fr = frames(movie, config, [a, b])
    s = w / W
    pivot = patch_diff(fr[a], fr[b], w, h, px * s, py * s)
    ring = [(px * s + dx * w, py * s + dy * h) for dx, dy in ((-.3, 0), (.3, 0), (0, -.3), (0, .3))]
    ring = [(min(w - 4, max(3, x)), min(h - 4, max(3, y))) for x, y in ring]
    edge = sum(patch_diff(fr[a], fr[b], w, h, x, y) for x, y in ring) / len(ring)
    ok = edge >= 3 and pivot <= edge * .5
    return {'check': 'the pivot stays pinned while the picture away from it moves (scale about the pivot)',
            'frames': [a, b], 'pivot_px_at_320': [round(px * s, 1), round(py * s, 1)],
            'pivot_change': round(pivot, 2), 'away_change': round(edge, 2), 'passed': bool(ok),
            'note': 'needs a textured photograph; a flat image measures nothing'}


def track_matte(movie, config, package=None):
    idx = [_index(config, 1 / config['fps']), _index(config, config['duration'] * .5)]
    w, h, fr = frames(movie, config, idx)
    cov = [round(coverage(fr[i], w, h), 4) for i in idx]
    ok = all(.01 <= c <= .8 for c in cov)
    return {'check': 'picture only inside the matte: neither empty nor the full frame', 'frames': idx,
            'coverage': cov, 'passed': bool(ok)}


def source_frame(path, t, w, h):
    cmd = ['ffmpeg', '-nostdin', '-v', 'error', '-ss', '%.4f' % t, '-i', str(path), '-frames:v', '1', '-vf',
           'scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d' % (w, h, w, h), '-f', 'rawvideo', '-pix_fmt', 'rgba', '-']
    data = subprocess.run(cmd, capture_output=True, timeout=120, check=True).stdout
    if len(data) != w * h * 4:
        raise AdobeError('Could not decode the source footage frame')
    return data


def footage_window(movie, config, package):
    manifest = json.loads((Path(package) / 'package.json').read_text())
    footage = [m for m in composite.check_media(package, manifest, config) if m['role'] == 'footage'][0]['file']
    t = min(config['push'][1] + 2 / config['fps'], config['duration'] - 1 / config['fps'])
    i = _index(config, t)
    w, h, fr = frames(movie, config, [i])
    ref = source_frame(footage, config['footage_in'] + i / config['fps'], w, h)
    frame = fr[i]
    diff = sum(abs(frame[o + k] - ref[o + k]) for o in range(0, len(frame), 4) for k in range(3)) / (w * h * 3)
    cov = coverage(frame, w, h)
    ok = cov >= .97 and diff < 20
    return {'check': 'after the push the window fills the frame with the footage (compared with the decoded source)',
            'frames': [i], 'coverage': round(cov, 4), 'mean_abs_difference_to_source': round(diff, 2), 'passed': bool(ok)}


COMPOSITE_CHECKS = {'mask_reveal': mask_reveal, 'photo_collage': photo_collage, 'registered_pair': registered_pair,
                    'track_matte': track_matte, 'footage_window': footage_window}


def run(package):
    out = Path(package).resolve()
    request = json.loads((out / 'request.json').read_text())
    config = adobe_ae.validate(request['recipe'], request['content'], request['style'])
    if config['recipe'] not in CHECKS and config['recipe'] not in COMPOSITE_CHECKS:
        raise AdobeError('No frame-content check for this recipe')
    render = json.loads((out / 'render-evidence.json').read_text())
    movie = out / 'composition.mov'
    if render.get('state') != 'rendered-and-decoded' or movie.is_symlink() or not movie.is_file():
        raise AdobeError('Render evidence missing; render natively first')
    import hashlib
    actual = hashlib.sha256(movie.read_bytes()).hexdigest()
    if actual != render.get('output_sha256'):
        raise AdobeError('The movie differs from the rendered and decoded one; render again')
    previous = out / 'content-qa.json'
    if previous.is_symlink() or (previous.exists() and json.loads(previous.read_text()).get('output_sha256') != actual):
        raise AdobeError('content-qa.json belongs to a different render; use a fresh package')
    if config['recipe'] in COMPOSITE_CHECKS:
        result = COMPOSITE_CHECKS[config['recipe']](movie, config, out)
    else:
        result = CHECKS[config['recipe']](movie, config)
    result.update({'schema': 1, 'recipe': config['recipe'], 'output_sha256': render['output_sha256'],
                   'scope': 'measurements of decoded frames at 320 px wide; creative judgement is separate'})
    atomic_json(out / 'content-qa.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package', required=True)
    args = parser.parse_args()
    try:
        result = run(args.package)
    except (AdobeError, OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(2, str(exc) + '\n')
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result['passed'] else 1)


if __name__ == '__main__':
    main()
