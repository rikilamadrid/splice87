#!/usr/bin/env python3
"""Premiere hand-off check for a rendered After Effects alpha movie. Offline: never drives Premiere or AE.

With --plan-illustrator, compare a prepared or verified drawing with an intended full frame. This writes nothing
and always reports plan-only. It does not import, approve or dispatch work.

Premiere 26 and After Effects 27 cannot Dynamic Link, so the interchange is a rendered file: QuickTime
Animation (qtrle) or ProRes 4444 with alpha, placed at 100 % on a video track above the picture it overlays.
This reads the bound render evidence (adobe_render.py) and checks what decides whether that placement is
clean: an alpha-carrying codec and pixel format, the sequence frame rate exactly (29.97 is not 30), the
sequence frame size, and colour tags Premiere will read as Rec. 709. It writes premiere-handoff.json with
the result and the placement steps. A pass is not a Premiere import: that still needs the connector.
"""
import argparse
import hashlib
import json
import math
import subprocess
from fractions import Fraction
from pathlib import Path

from adobe_common import AdobeError, atomic_json

ALPHA_FORMATS = ('rgba', 'argb', 'bgra', 'abgr', 'yuva', 'gbrap')
REC709 = ('bt709', 'unknown', 'unspecified', '', None)


def probe_movie(path):
    result = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(path)],
                            capture_output=True, text=True, timeout=60)
    if result.returncode or result.stderr.strip():
        raise AdobeError('The interchange movie could not be probed: ' + result.stderr.strip()[-180:])
    return json.loads(result.stdout)


def rate(value):
    """A frame rate from '30000/1001', '29.97', 25 ... as a Fraction; NTSC decimals snap to their exact ratio."""
    try:
        if isinstance(value, str) and '/' in value:
            num, den = value.split('/', 1)
            r = Fraction(int(num), int(den))
        else:
            f = float(value)
            if not math.isfinite(f):
                raise ValueError
            r = Fraction(f).limit_denominator(1001)
    except (ValueError, ZeroDivisionError, TypeError, OverflowError):
        raise ValueError('frame rate must be a number or a ratio such as 30000/1001') from None
    if r <= 0:
        raise ValueError('frame rate must be positive')
    for ntsc in (24, 30, 60):  # 29.97, 2997/100 and 30000/1001 are the same NTSC rate
        if r.denominator != 1 and abs(float(r) - ntsc * 1000 / 1001) < .006:
            return Fraction(ntsc * 1000, 1001)
    return r


def check(package, sequence_fps, sequence_size):
    out = Path(package).resolve()
    evidence = json.loads((out / 'render-evidence.json').read_text())
    movie = out / 'composition.mov'
    if evidence.get('state') != 'rendered-and-decoded' or movie.is_symlink() or not movie.is_file():
        raise AdobeError('No decoded native render; run adobe_render.py first')
    with movie.open('rb') as handle:
        if hashlib.file_digest(handle, 'sha256').hexdigest() != evidence.get('output_sha256'):
            raise AdobeError('The movie differs from the rendered and decoded one; render again')
    target = out / 'premiere-handoff.json'
    if target.is_symlink():
        raise AdobeError('premiere-handoff.json must not be a symlink')
    probe = probe_movie(movie)
    video = next((s for s in probe.get('streams', []) if s.get('codec_type') == 'video'), None)
    if not video:
        raise AdobeError('Render evidence has no video stream')
    want = rate(sequence_fps)
    width, height = sequence_size
    checks, problems = [], []

    def record(name, ok, detail):
        checks.append({'check': name, 'passed': bool(ok), 'detail': detail})
        if not ok:
            problems.append(name + ': ' + detail)

    codec, profile, pix = video.get('codec_name', ''), str(video.get('profile', '')), video.get('pix_fmt', '')
    alpha_codec = codec in ('qtrle', 'png') or (codec == 'prores' and '4444' in profile)
    record('alpha codec', alpha_codec, f'{codec} {profile}'.strip() + ' (need QuickTime Animation, PNG or ProRes 4444)')
    record('alpha pixel format', any(k in pix for k in ALPHA_FORMATS), pix or 'unknown')
    raw = video.get('avg_frame_rate') or video.get('r_frame_rate')
    got = rate(raw) if raw not in (None, '', '0/0') else None
    record('frame rate', got == want, f'render {float(got) if got else "unknown"} fps, sequence {float(want):.3f} fps'
           + ('' if got == want else ' (a mismatch drops or repeats frames; rebuild the package at the sequence rate)'))
    size = (video.get('width'), video.get('height'))
    record('frame size', size == (width, height), f'render {size[0]}x{size[1]}, sequence {width}x{height}'
           + ('' if size == (width, height) else ' (place at 100 % only when sizes match; rebuild at the sequence size)'))
    reported = next((s for s in (evidence.get('probe') or {}).get('streams', []) if s.get('codec_type') == 'video'), {})
    fields = ('codec_name', 'profile', 'pix_fmt', 'width', 'height', 'avg_frame_rate', 'r_frame_rate',
              'color_primaries', 'color_transfer', 'color_space')
    changed = [key for key in fields if video.get(key) != reported.get(key)]
    record('render metadata', not changed, 'matches recorded evidence' if not changed else 'different fields: ' + ', '.join(changed))
    tags = {k: video.get(k) for k in ('color_primaries', 'color_transfer', 'color_space')}
    tagged_other = {k: v for k, v in tags.items() if v not in REC709}
    record('colour', not tagged_other, 'untagged or Rec. 709' if not tagged_other else 'tagged ' + json.dumps(tagged_other)
           + ' (Premiere will not read it as Rec. 709; re-render with a Rec. 709 working space)')
    untagged = all(v in REC709[1:] for v in tags.values())
    result = {'schema': 1, 'status': 'ready' if not problems else 'refused', 'movie': movie.name,
              'output_sha256': evidence['output_sha256'], 'sequence': {'fps': f'{want.numerator}/{want.denominator}',
                                                                       'width': width, 'height': height},
              'checks': checks, 'problems': problems,
              'colour_note': 'untagged: Premiere assumes Rec. 709; confirm against a graded shot' if untagged else 'tagged Rec. 709',
              'placement': [
                  'Import composition.mov into the production (connector import_media); keep the .aep beside it as the editable source.',
                  'Place it on a video track above the picture it overlays (V2 or higher), starting on the intended frame.',
                  'Leave Motion at 100 % scale and centred; do not scale-to-frame (sizes already match).',
                  'Alpha: QuickTime Animation and ProRes 4444 from AE are straight alpha; if edges show a halo, set Interpret Footage > Alpha to straight.',
                  'Verify with export_frame at the busiest frame of the overlay and with verify_export.py on the exported film.',
              ],
              'scope': 'offline metadata check of the decoded render; Premiere import and on-picture approval are separate'}
    with movie.open('rb') as handle:
        if hashlib.file_digest(handle, 'sha256').hexdigest() != evidence['output_sha256']:
            raise AdobeError('The interchange movie changed during hand-off verification')
    atomic_json(target, result)
    return result


def illustrator_plan(package, project, sequence_fps, sequence_size, frames):
    """Plan a full-frame handoff from one typed drawing without starting an application or probing media."""
    import adobe_ai as ai
    if type(frames) is not int or frames < 1:
        raise ValueError('supply the intended duration in whole frames')
    width, height = sequence_size
    if any(type(n) is not int or not 16 <= n <= 8192 for n in (width, height)):
        raise ValueError('invalid delivery raster')
    fps = rate(sequence_fps)
    folder = ai.location(package, project)
    meta = ai.check(folder, project)
    spec = meta['content']
    state, digest = 'recipe-only', None
    if ai.package_files(folder) != set(ai.INPUTS):
        # A partial, moved or unsealed source is an error. Never quietly revert to the plan.
        source = folder / ai.OUTPUTS[0]
        digest = hashlib.sha256(ai.read(source, 24 * 1024**2)).hexdigest()
        state = ai.verify(folder, project)['evidence']
        if (state != 'native-verified' or ai.check(folder, project) != meta
                or hashlib.sha256(ai.read(source, 24 * 1024**2)).hexdigest() != digest):
            raise AdobeError('source changed during the Illustrator handoff')

    x, y = Fraction(width, spec['width']), Fraction(height, spec['height'])
    one = len(spec['boards']) == 1
    boards = []
    for board in spec['boards']:
        layers = [row for row in spec['layers'] if row['board'] == board]
        items = [obj for row in layers for obj in row['items']]
        boards.append(dict(name=board, top_to_bottom=[row['name'] for row in reversed(layers)],
                           fonts=sorted({obj['font'] for obj in items if obj['kind'] == 'type'}),
                           instances=sum(obj['kind'] == 'instance' for obj in items)))
    holds = []
    if not one:
        holds.append('Prepare and verify a single-board derivative. Keep the master and its key together.')
    if x != y:
        holds.append('Recompose to the delivery aspect ratio before import. Do not stretch or silently crop.')
    if state == 'recipe-only':
        holds.append('No native source proof. Complete Illustrator save, reopen and verification first.')
    ae = ['Import as Composition – Retain Layer Sizes. Compare layer names and registration at frame zero.',
          'Preserve the source. Set pivots on the copy, then test continuous rasterization and effects order.']
    ps = ['Place Linked as a Smart Object. Keep texture and masks independent of the source.',
          'Update a spare linked copy, reopen the PSD and check mask alignment at delivery size.']
    pr = ['Inspect a final-size still over light and dark. Premiere rasterizes the illustration.',
          'For motion use the verified AE interchange with matching frame rate, duration and alpha.']
    if (x, y) != (1, 1):
        pr.insert(0, 'Hold direct still import. Prepare a final-size artboard before rasterization.')
    return dict(status='plan-only', source_evidence=state, source_sha256=digest, script_sha256=meta['script_sha256'],
                asset_version=meta['version'], boards=boards, source_points=[spec['width'], spec['height']],
                sequence_px=[width, height], fps=str(fps), frames=frames, duration_seconds=str(frames / fps),
                nominal_scale=str(x) if x == y else None, holds=holds,
                receiving_checks={'after-effects': ae, 'photoshop': ps, 'premiere': pr},
                scope='No destination has been tested. Each import requires its own admission and review.')


def size_arg(value):
    try:
        w, h = (int(v) for v in value.lower().split('x'))
    except ValueError:
        raise argparse.ArgumentTypeError('size must look like 1920x1080') from None
    if not (16 <= w <= 8192 and 16 <= h <= 8192):
        raise argparse.ArgumentTypeError('size out of range')
    return w, h


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--package', required=True)
    p.add_argument('--sequence-fps', required=True, help='e.g. 25, 29.97 or 30000/1001')
    p.add_argument('--sequence-size', required=True, type=size_arg, help='e.g. 1920x1080')
    p.add_argument('--plan-illustrator', type=Path, metavar='PROJECT', help='only plan a vector handoff from this project')
    p.add_argument('--frames', type=int, help='whole-frame duration for the Illustrator comparison')
    a = p.parse_args(argv)
    try:
        if a.plan_illustrator is not None:
            plan = illustrator_plan(a.package, a.plan_illustrator, a.sequence_fps, a.sequence_size, a.frames)
            print(json.dumps(plan, indent=2))
            return 0
        if a.frames is not None:
            p.error('--frames requires --plan-illustrator')
        result = check(a.package, a.sequence_fps, a.sequence_size)
    except (AdobeError, OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        p.exit(2, str(exc) + '\n')
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result['status'] == 'ready' else 1)


if __name__ == '__main__':
    main()
