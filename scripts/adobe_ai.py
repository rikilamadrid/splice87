#!/usr/bin/env python3
"""Experimental Illustrator plates. Build offline. Only run dispatches, in a cleared scratch window."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import struct
import sys

import adobe_common as adobe

APP = 'illustrator'
GENERATOR = 'adobe_ai.py 0.1'
TEMPLATE = Path(__file__).resolve().parents[1] / 'assets/adobe/illustrator-build.jsx'
INPUTS = ('build.jsx', 'package.json')
OUTPUTS = ('artwork.ai', 'board.png', 'illustrator-report.json', 'board.png.splice87.json')
LIMIT = 768 * 1024
SWAP_MB = 4096


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def fields(obj, keys, extra=()):
    required = set(keys.split())
    require(type(obj) is dict and required <= set(obj) <= required.union(extra), 'expected only ' + keys)


def number(n, low, high):
    require(type(n) in (float, int) and low <= n <= high and math.isfinite(n), 'invalid geometry or scale')


def label(value):
    require(isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 _.+-]{0,62}', value)
            and value == value.strip(), 'use a short, stable component name')
    return value


def unique(values, maximum):
    require(type(values) is list and 1 <= len(values) <= maximum, 'invalid component count')
    require(len({label(v).casefold() for v in values}) == len(values), 'component names must be distinct')


def contours(data, transform=(1, 0, 0, 1, 0, 0)):
    """Adapt trusted individual outlines from the episode path parser. No SVG/XML/file importer.

    Return one editable path per contour. Do not separate compound fills with counters or holes.
    """
    from episode_rituals import core
    require(isinstance(data, str) and 0 < len(data) <= 32768 and
            not core._TOK.sub('', data).strip(' \t\r\n,'), 'invalid path data')
    require(len(transform) == 6, 'expected a 2D affine transform')
    a, b, c, d, e, f = transform

    def xy(x, y):
        value = [round(a*x + c*y + e, 4), round(b*x + d*y + f, 4)]
        for coord in value:
            number(coord, -4096, 8192)
        return value

    result, nodes = [], []

    def finish(closed):
        if closed and len(nodes) > 2 and nodes[-1][:2] == nodes[0][:2]:
            nodes[0][2:4] = nodes.pop()[2:4]
        require(2 <= len(nodes) <= 512, 'empty or excessive contour')
        compact = [n[:2] if n[:2]*3 == n else n for n in nodes]
        result.append({'closed': closed, 'nodes': compact})

    try:
        commands = core.parse_svg_path(data)
    except (IndexError, ArithmeticError) as err:
        raise ValueError('incomplete path') from err
    for cmd in commands:
        if cmd[0] == 'M':
            if nodes:
                finish(False)
            nodes = [xy(*cmd[1:]) * 3]
            continue
        require(nodes, 'move before drawing each contour')
        if cmd[0] == 'Z':
            finish(True)
            nodes = []
            continue
        end = xy(*cmd[-2:])
        anchor = end * 3
        if cmd[0] == 'C':
            nodes[-1][4:] = xy(*cmd[1:3])
            anchor[2:4] = xy(*cmd[3:5])
        if cmd[0] == 'Q':
            ctrl = xy(*cmd[1:3])
            for point, begin in ((nodes[-1], 4), (anchor, 2)):
                point[begin:begin+2] = [round((point[i] + 2*ctrl[i])/3, 4) for i in (0, 1)]
        nodes.append(anchor)
    if nodes:
        finish(False)
    require(result, 'no path data')
    return result


def validate(spec):
    """Board coordinates in points from top left. Cubic handles are absolute, never executable strings."""
    fields(spec, 'width height boards palette symbols layers')
    for axis in ('width', 'height'):
        require(type(spec[axis]) is int and 160 <= spec[axis] <= 4096, 'invalid artboard size')
    unique(spec['boards'], 6)
    require((spec['width'] + 32) * len(spec['boards']) <= 15000, 'artboards exceed bounded canvas')
    colors, symbols, layers = spec['palette'], spec['symbols'], spec['layers']
    require(type(colors) is dict and type(symbols) is dict and len(symbols) <= 24, 'invalid swatches or symbols')
    unique(list(colors), 80)
    for code in colors.values():
        require(isinstance(code, str) and re.fullmatch(r'[A-Fa-f0-9]{6}', code), 'expected six RGB digits')
    if symbols:
        unique(list(symbols), 24)
    require(type(layers) is list and 1 <= len(layers) <= 96, 'expected named layers')
    seen, uses, points, count = set(), set(), 0, 0

    def items(group, definition=False):
        nonlocal points, count
        require(type(group) is list and 1 <= len(group) <= 256, 'invalid group size')
        names = []
        for obj in group:
            count += 1
            require(type(obj) is dict, 'expected a drawing item')
            names.append(label(obj.get('name')))
            kind = obj.get('kind')
            if kind == 'path':
                fields(obj, 'kind name nodes closed', ('fill', 'stroke', 'weight', 'opacity'))
                require(type(obj['closed']) is bool, 'closed must be boolean')
                require('fill' in obj or 'stroke' in obj, 'invisible path')
                require(('weight' in obj) == ('stroke' in obj), 'stroke and weight go together')
                if 'stroke' in obj:
                    number(obj['weight'], .05, 96)
                if 'opacity' in obj:
                    number(obj['opacity'], 1, 100)
                nodes = obj['nodes']
                require(type(nodes) is list and 2 <= len(nodes) <= 512, 'invalid path length')
                points += len(nodes)
                for node in nodes:
                    require(type(node) is list and len(node) in (2, 6), 'anchor or anchor plus two handles')
                    for val in node:
                        number(val, -4096, 8192)
            else:
                require(not definition, 'symbol definitions contain only paths')
                if kind == 'type':
                    fields(obj, 'kind name x y text font size fill')
                    require(type(obj['text']) is str and 0 < len(obj['text']) <= 100 and obj['text'].isprintable()
                            and obj['text'].strip(), 'use one visible line per text frame')
                    require(type(obj['font']) is str and re.fullmatch(r'[A-Za-z0-9_.-]{1,90}', obj['font']),
                            'supply a PostScript font name')
                    number(obj['size'], 5, 400)
                else:
                    require(kind == 'instance', 'unsupported vector component')
                    fields(obj, 'kind name x y symbol')
                    require(label(obj['symbol']) in symbols, 'undefined symbol')
                    uses.add(obj['symbol'])
                for axis, extent in (('x', 'width'), ('y', 'height')):
                    number(obj[axis], 0, spec[extent])
            for role in ('fill', 'stroke'):
                if role in obj:
                    require(label(obj[role]) in colors, 'undefined global swatch')
        unique(names, 256)

    for group in symbols.values():
        items(group, definition=True)
    for layer in layers:
        fields(layer, 'board name items')
        require(label(layer['board']) in spec['boards'], 'invalid board')
        seen.add(layer['board'])
        items(layer['items'])
    unique([layer['name'] for layer in layers], 96)
    require(uses == set(symbols) and seen == set(spec['boards']), 'remove unused symbols or blank boards')
    require(0 < points <= 12000 and count <= 1000, 'use a bounded vector study')
    require(len(json.dumps(spec, ensure_ascii=True)) <= LIMIT // 2, 'oversize recipe')
    return spec


def board_copy(spec, board, size):
    """Select one artboard and scale all coordinates uniformly. Preserve the author's palette and master."""
    from copy import deepcopy
    validate(spec)
    require(board in spec['boards'], 'select a named artboard')
    w, h = size
    require(all(type(n) is int and 160 <= n <= 4096 for n in size), 'invalid artboard size')
    require(w * spec['height'] == h * spec['width'], 'different aspect ratio, recompose by hand')
    result = deepcopy(spec)
    result.update(width=w, height=h, boards=[board])
    result['layers'] = [row for row in result['layers'] if row['board'] == board]
    items = [obj for row in result['layers'] for obj in row['items']]
    used = {obj['symbol'] for obj in items if obj['kind'] == 'instance'}
    result['symbols'] = {key: value for key, value in result['symbols'].items() if key in used}

    def scale(value):
        return round(value * w / spec['width'], 6)

    for obj in items + [part for paths in result['symbols'].values() for part in paths]:
        if obj['kind'] == 'path':
            obj['nodes'] = [[scale(coord) for coord in node] for node in obj['nodes']]
        for key in ('x', 'y', 'weight', 'size'):
            if key in obj:
                obj[key] = scale(obj[key])
    return validate(result)


def package(spec, folder, version, host):
    validate(spec)
    require(type(version) is str and re.fullmatch(r'v\d{2,4}', version), 'use an explicit asset version')
    require(type(host) is str and re.fullmatch(r'\d{1,3}(?:\.\d{1,3}){1,3}', host), 'pin the observed app version')
    settings = {'art': spec, 'folder': str(folder), 'host': host}
    # JSON string quoting is the only bridge for content. No imported JSX, URLs or file fields.
    source = TEMPLATE.read_text(encoding='utf-8').rstrip() + '(' + json.dumps(settings, ensure_ascii=True) + ');\n'
    meta = dict(schema=1, app=APP, version=version, expected_version=host, state='prepared', generator=GENERATOR,
                content=spec, script_sha256=hashlib.sha256(source.encode()).hexdigest())
    return meta, source.encode(), (json.dumps(meta, indent=1) + '\n').encode()


def location(out, project):
    root, path = Path(project).resolve(strict=True), Path(out).absolute()
    require(root.is_dir() and not path.is_symlink() and path.parent.resolve(strict=True) == root,
            'select a direct child of the existing project directory')
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,78}', path.name), 'invalid package name')
    resolved = root / path.name
    require(not any(c in str(resolved) for c in '%#?\\\r\n:'), 'ambiguous Illustrator file path')
    return resolved


def build(spec, out, project, version, host):
    folder = location(out, project)
    meta, source, manifest = package(spec, folder, version, host)
    require(max(len(source), len(manifest)) <= LIMIT, 'oversize prepared package')
    folder.mkdir(mode=0o700, exist_ok=False)
    for filename, data in zip(INPUTS, (source, manifest)):
        with (folder / filename).open('xb') as f:
            f.write(data)
    return meta


def read(path, limit=LIMIT):
    require(not path.is_symlink() and path.is_file() and path.stat().st_nlink == 1
            and 0 < path.stat().st_size <= limit, 'expected a small regular file: ' + path.name)
    return path.read_bytes()


def package_files(folder):
    import storage
    return {p.name for p in folder.iterdir()
            if not (p.name in ('._build.jsx', '._package.json') and not p.is_symlink() and p.is_file()
                    and storage.is_appledouble(p))}


def check(out, project, fresh=False):
    folder = location(out, project)
    require(folder.is_dir(), 'missing package')
    if fresh:
        require(package_files(folder) == set(INPUTS), 'use a fresh directory, never overwrite a run')
    data = read(folder / 'package.json')
    doc = json.loads(data)
    require(type(doc) is dict, 'invalid manifest')
    meta, source, manifest = package(doc.get('content'), folder, doc.get('version'), doc.get('expected_version'))
    require(data == manifest and read(folder / 'build.jsx') == source, 'package differs from regenerated recipe')
    return meta


def report_for(meta):
    spec = meta['content']
    items = [obj for layer in spec['layers'] for obj in layer['items']]
    return {'schema': 1, 'app': APP, 'version': meta['expected_version'], 'status': 'reopened',
            'artboards': spec['boards'], 'layers': [layer['name'] for layer in reversed(spec['layers'])],
            'globals': len(spec['palette']), 'definitions': len(spec['symbols']),
            'paths': sum(o['kind'] == 'path' for o in items),
            'live_text': sum(o['kind'] == 'type' for o in items),
            'instances': sum(o['kind'] == 'instance' for o in items), 'documents_after': 0}


def inspect(folder, meta):
    expected = report_for(meta)
    report = json.loads(read(folder / OUTPUTS[2], 16384))
    require(report == expected and all(type(report[k]) is type(v) for k, v in expected.items()),
            'saved/reopened structure does not match the plate')
    native = read(folder / OUTPUTS[0], 24 * 1024**2)
    require(native.startswith(b'%PDF-') and b'%%EOF' in native[-1024:]
            and (b'/AIPrivateData' in native or b'/Illustrator' in native), 'expected a PDF-compatible AI file')
    png = read(folder / OUTPUTS[1], 6 * 1024**2)
    require(png.startswith(b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR') and len(png) > 40 and
            png.endswith(b'\x00\x00\x00\x00IEND\xaeB\x60\x82'), 'expected an intact board preview')
    w, h = struct.unpack('>II', png[16:24])
    spec = meta['content']
    scale = min(1, 960 / max(spec['width'], spec['height']))
    require(all(got and abs(got - spec[key] * scale) <= 1 for got, key in [(w, 'width'), (h, 'height')]),
            'first artboard export has unexpected dimensions')
    return report


def sidecar(folder, meta):
    def relative(name):
        return (Path(folder.name) / name).as_posix()
    return dict(kind='splice87/derived-asset', version=meta['version'], app=APP,
                editable_sources=[relative(name) for name in (OUTPUTS[0], *INPUTS)],
                inputs=[], outputs=[relative(OUTPUTS[1])], generator=GENERATOR,
                verification='Reopened Illustrator structure and first-board PNG. Creative review pending.')


def verify(out, project):
    folder = location(out, project)
    meta = check(folder, project)
    report = inspect(folder, meta)
    require(json.loads(read(folder / OUTPUTS[3])) == sidecar(folder, meta), 'dependency record mismatch')
    read(folder / 'transport.json')
    # A read-only handoff must never initialise local credentials on another machine.
    key = adobe.data_home() / 'attest.key'
    require(key.is_file() and not key.is_symlink(), 'cannot verify the artifact seal without the original installation')
    require(adobe.attested(folder, APP, meta['script_sha256'], INPUTS + OUTPUTS),
            'no valid leased dispatch and artifact seal')
    return dict(report, evidence='native-verified', creative_approval='pending')


def preflight(folder, version, gate):
    """No fallback to local disk, alternate app, simulated reservation or missing pressure measurement."""
    import app_lifecycle
    import scratch
    from splice_home import data_home

    require(sys.platform == 'darwin' and not app_lifecycle.fake_boundary(), 'requires the native macOS boundary')
    info = app_lifecycle.discover().get(APP, {})
    require(info.get('bundle') == adobe.APPS[APP] and info.get('version') == version, 'unexpected Illustrator build')
    require(Path(info['executable']).is_file() and len(app_lifecycle.running(info)) == 1,
            'require one already-running Illustrator process')
    destination = scratch.scratch_choice()
    require(destination['source'] == 'storage-roots' and (destination['root'] or {}).get('kind') == 'external',
            'configure the existing external scratch role')
    scratch.require_available(destination)
    base = destination['path'].resolve(strict=True)
    require(folder.is_relative_to(base) and base.stat().st_dev != Path.home().stat().st_dev
            and folder.stat().st_dev == base.stat().st_dev, 'use a disposable project on mounted external scratch')
    common = Path.home() / 'Library/Application Support/Adobe/Common'
    for name in ('Media Cache', 'Media Cache Files', 'Peak Files'):
        cache = common / name
        require(cache.is_dir() and cache.stat().st_dev == base.stat().st_dev, 'check Adobe cache routing')
    adobe.storage_check('/', reserve=2 * 1024**3, need=100 * 1024**3)
    require(data_home().is_dir(), 'use the registered workstation')
    require_memory(gate.observe())


def require_memory(verdict):
    used = verdict.sample.get('swap_used_mb')
    require(verdict.level == 'ok' and verdict.sample.get('pressure') == 1 and type(used) in (float, int)
            and 0 <= used < SWAP_MB, 'defer until memory pressure is normal and swap is below 4 GB')


def run(out, project, *, coordinator_clear=False):
    """One explicit, non-waiting operation. The flag records a human handover, it cannot grant one."""
    require(coordinator_clear is True, 'obtain fresh coordinator clearance for an empty Illustrator window')
    import adobe_scheduler
    import host_memory
    import session
    folder = location(out, project)
    meta = check(folder, project, fresh=True)
    gate = host_memory.MemoryGate(host_memory.Policy(swap_stop_mb=SWAP_MB),
                                  sampler=host_memory.sample_host, focus=('Adobe Illustrator',))
    preflight(folder, meta['expected_version'], gate)
    env = session.environment()
    require(session.require_authorised(env), 'requires the registered harness')
    require(APP in adobe_scheduler.OP_APPS and APP in session.RECOVERABLE_APPS, 'missing Illustrator admission')
    reason = adobe_scheduler.illustrator_window(env, folder)
    require(reason is None, reason)
    result, deferred = [], []

    def final_check(readiness):
        try:
            recheck(readiness)
        except (ValueError, RuntimeError, OSError) as exc:
            deferred.append(str(exc))
            return False
        return True

    def recheck(readiness):
        require(readiness['version'] == meta['expected_version'] and readiness['documents'] == 0,
                'unexpected live version or occupied workspace')
        preflight(folder, meta['expected_version'], gate)
        busy = adobe_scheduler.illustrator_window(env, folder)
        require(busy is None, busy)
        require(check(folder, project, fresh=True) == meta, 'recipe changed during admission')

    def confirm():
        require(meta == check(folder, project), 'recipe changed in flight')
        inspect(folder, meta)
        with (folder / OUTPUTS[3]).open('x', encoding='utf-8') as stream:
            json.dump(sidecar(folder, meta), stream, indent=2)
            stream.write('\n')
        adobe.seal_artifacts(folder, APP, meta['script_sha256'], INPUTS + OUTPUTS)
        result.append(verify(folder, project))

    adobe.run_script(APP, folder / INPUTS[0], folder, pre_dispatch=final_check, verify=confirm)
    require(not deferred, 'deferred before script dispatch: ' + ' '.join(deferred))
    require(len(result) == 1, 'deferred, Illustrator has open documents or verification did not finish')
    return result[0]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='operation', required=True)
    for name in ('build', 'check', 'run', 'verify'):
        p = commands.add_parser(name)
        p.add_argument('--project', type=Path, required=True)
        p.add_argument('--out', type=Path, required=True)
        if name == 'build':
            p.add_argument('--spec', type=Path, required=True)
            p.add_argument('--version', required=True)
            p.add_argument('--host-version', required=True)
            from adobe_handoff import size_arg
            p.add_argument('--board', help='prepare a separate full-frame copy of this artboard')
            p.add_argument('--board-size', type=size_arg, help='same aspect ratio, e.g. 1920x1080')
        elif name == 'run':
            p.add_argument('--coordinator-clear', action='store_true', required=True,
                           help='confirm actual current clearance for this specific rehearsal')
    args = parser.parse_args(argv)
    try:
        if args.operation == 'build':
            spec = json.loads(read(args.spec))
            require((args.board is None) == (args.board_size is None), 'supply --board and --board-size together')
            if args.board is not None:
                spec = board_copy(spec, args.board, args.board_size)
            result = build(spec, args.out, args.project, args.version, args.host_version)
        elif args.operation == 'run':
            result = run(args.out, args.project, coordinator_clear=args.coordinator_clear)
        elif args.operation == 'check':
            result = check(args.out, args.project, fresh=True)
        else:
            result = verify(args.out, args.project)
        print(json.dumps({key: value for key, value in result.items() if key != 'content'}, indent=2))
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as error:
        print('Illustrator stopped: ' + str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
