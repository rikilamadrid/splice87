#!/usr/bin/env python3
"""Prepare/review a bounded AME27 UXP candidate; never launches or installs Adobe.

prepare writes a file job in an existing selected work folder without copying media.
arm is the sole-root coordination action: claims a persistent AME lease and writes
one authorization. It does not submit. The experimental panel enqueues once, and
never starts/stops a queue. There is deliberately no automatic lease release.
"""
import argparse
import fcntl
import hashlib
import json
import re
import shutil
import sys
import uuid
from pathlib import Path

from adobe_common import AdobeError, atomic_json, storage_check
from splice_home import data_home, refuse_real_state

TEMPLATE = Path(__file__).resolve().parents[1] / 'assets/adobe/ame-uxp'
FILES = ('manifest.json', 'index.html', 'controller.js', 'panel.js', 'sha256.js')
SLUG = re.compile(r'[a-z0-9][a-z0-9_-]{0,47}')
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}')
KEYS = {'kind', 'schema', 'id', 'source', 'preset', 'output', 'source_size',
        'source_mtime_ms', 'preset_size', 'preset_mtime_ms', 'source_sha256', 'preset_sha256'}


def digest(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            value.update(chunk)
    return value.hexdigest()


def workspace(path):
    root = Path(path).resolve()
    if not root.is_dir():
        raise AdobeError('An existing dedicated job folder is required')
    return root


def regular(root, name, suffix):
    if not isinstance(name, str) or not NAME.fullmatch(name) or '..' in name or not name.endswith(suffix):
        raise AdobeError('Inputs must be simple .mov/.epr filenames directly in the job folder')
    path = root / name
    if path.is_symlink() or not path.is_file() or path.resolve().parent != root:
        raise AdobeError('Input must be a regular nonsymlink file in the job folder')
    return path


def validate(root, data):
    if not isinstance(data, dict) or set(data) != KEYS or data['kind'] != 'splice87/ame-file-job' or data['schema'] != 1:
        raise AdobeError('Unrecognized file request')
    if not isinstance(data['id'], str) or not SLUG.fullmatch(data['id']) or data['output'] != data['id'] + '.mp4':
        raise AdobeError('Invalid job ID/output')
    for key, suffix, limit in [('source', '.mov', 256 * 1024**2), ('preset', '.epr', 1024**2)]:
        path = regular(root, data[key], suffix)
        size = path.stat().st_size
        if not 0 < size <= limit:
            raise AdobeError('Candidate limited to a source up to 256 MiB and preset up to 1 MiB')
        if data[key + '_size'] != size or digest(path) != data[key + '_sha256'] or abs(
                path.stat().st_mtime_ns / 1e6 - data[key + '_mtime_ms']) > 2:
            raise AdobeError('Input changed since preparation')
    output = root / data['output']
    if output.exists() or output.is_symlink():
        raise AdobeError('Output exists; choose a fresh job folder/version')
    return data


def prepare(folder, job_id, source, preset):
    root = workspace(folder)
    if not isinstance(job_id, str) or not SLUG.fullmatch(job_id):
        raise AdobeError('Job ID must be a bounded lowercase slug')
    source_path = regular(root, source, '.mov')
    preset_path = regular(root, preset, '.epr')
    request_path = root / 'ame-request.json'
    if request_path.exists() or request_path.is_symlink():
        raise AdobeError('Request already exists; use a fresh folder')
    storage_check(root, reserve=128 * 1024**2)
    request = {'kind': 'splice87/ame-file-job', 'schema': 1, 'id': job_id,
               'source': source, 'preset': preset, 'output': job_id + '.mp4'}
    for key, path in [('source', source_path), ('preset', preset_path)]:
        stat = path.stat()
        request.update({key + '_size': stat.st_size, key + '_mtime_ms': stat.st_mtime_ns / 1e6,
                        key + '_sha256': digest(path)})
    validate(root, request)
    # Exclusive publication is intentional: preparation never replaces another request.
    with request_path.open('x') as f:
        json.dump(request, f, indent=2)
        f.write('\n')
    return {'state': 'prepared-only', 'workspace': str(root), 'request': request,
            'note': 'No lease, plugin installation, developer setting or application operation occurred'}


def arm(folder):
    import session
    root = workspace(folder)
    env = session.environment()
    if not session.require_authorised(env):
        raise AdobeError('Only the registered root operator may arm AME work')
    request_bytes = (root / 'ame-request.json').read_bytes()  # one read: parse and hash the same bytes
    request = validate(root, json.loads(request_bytes))
    for name in ['ame-authorization.json', 'ame-submission-attempt.json']:
        if (root / name).exists() or (root / name).is_symlink():
            raise AdobeError('Existing authorization/attempt must be reconciled, never replayed')
    for key in ('source', 'preset'):
        (root / request[key]).chmod(0o444)  # the binding must hold until the host reads the files
    reserve = max(512 * 1024**2, request['source_size'] * 2)
    storage_check(root, reserve=reserve)
    storage_check('/', reserve=reserve)
    leases = data_home() / 'leases'
    refuse_real_state(leases)      # before anything is created: a test never takes a real application lease (#70)
    leases.mkdir(parents=True, exist_ok=True)
    path = leases / 'media-encoder.json'
    with (leases / 'media-encoder.operation.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise AdobeError('Another AME operation holds the application lock') from exc
        if path.exists() or path.is_symlink():
            raise AdobeError('AME lease exists; coordinate with its operator, never reclaim by age/PID')
        generation = uuid.uuid4().hex
        record = {'holder': env, 'project': str(root), 'generation': generation, 'app': 'media-encoder',
                  'claimed_at': session.now(), 'state': 'armed', 'transport': 'experimental-ame-uxp',
                  'request_sha256': hashlib.sha256(request_bytes).hexdigest()}
        atomic_json(path, record)
        # Failure after claiming deliberately leaves a lease for inspection.
        try:
            authorization = {'kind': 'splice87/ame-authorization', 'schema': 1,
                             'workspace': str(root), 'generation': generation, 'request': request}
            with (root / 'ame-authorization.json').open('x') as f:
                json.dump(authorization, f, indent=2)
                f.write('\n')
        except BaseException:
            record['state'] = 'uncertain'
            atomic_json(path, record)
            raise
    return {'state': 'armed-not-submitted', 'generation': generation, 'workspace': str(root),
            'note': 'Persistent AME lease stays held through queueing, render, QA and explicit root reconciliation'}


def inspect(folder):
    root = workspace(folder)
    request = json.loads((root / 'ame-request.json').read_text())
    authorization = json.loads((root / 'ame-authorization.json').read_text()) if (root / 'ame-authorization.json').exists() else None
    events = []
    for path in sorted(root.glob('ame-event-*.json')):
        if path.is_symlink() or not re.fullmatch(r'ame-event-\d{6}\.json', path.name) or path.stat().st_size > 64 * 1024:
            raise AdobeError('Unrecognized observation file')
        event = json.loads(path.read_text())
        if (not authorization or event.get('generation') != authorization['generation'] or
                event.get('id') != request['id'] or event.get('kind') != 'splice87/ame-observation'):
            raise AdobeError('Observation generation/job does not match root authorization')
        events.append(event)
    latest = events[-1] if events else None
    return {'state': latest['state'] if latest else ('uncertain' if (root / 'ame-submission-attempt.json').exists() else 'not-submitted'),
            'progress': latest['detail'].get('progress') if latest else None,
            'job_id': latest.get('job_id') if latest else None, 'events': events,
            'output_exists': (root / request['output']).is_file(),
            'scope': 'Recorded host observations, possibly stale. No independent output verification or current host contact'}


def qa(folder):
    """File-job output QA: inputs unchanged since authorization, output decodes, codec/size/duration sane."""
    import subprocess
    root = workspace(folder)
    request = validate_for_qa(root)
    out = root / request['output']
    if out.is_symlink() or not out.is_file() or out.stat().st_size == 0:
        raise AdobeError('Output missing or empty; no completion claim')
    probe = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(out)],
                           capture_output=True, text=True, timeout=60)
    if probe.returncode:
        raise AdobeError('ffprobe failed: ' + probe.stderr[-300:])
    info = json.loads(probe.stdout)
    video = next((s for s in info['streams'] if s.get('codec_type') == 'video'), None)
    if not video or video.get('codec_name') != 'h264':
        raise AdobeError('Output has no H.264 video stream')
    src = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json',
                                     str(root / request['source'])], capture_output=True, text=True, timeout=60, check=True).stdout)
    sv = next(s for s in src['streams'] if s.get('codec_type') == 'video')
    if (video['width'], video['height']) != (sv['width'], sv['height']):
        raise AdobeError('Output dimensions differ from the source')
    d_out, d_src = float(info['format']['duration']), float(src['format']['duration'])
    if abs(d_out - d_src) > 0.25:
        raise AdobeError('Output duration %.2f s differs from source %.2f s' % (d_out, d_src))
    decode = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-i', str(out), '-f', 'null', '-'],
                            capture_output=True, text=True, timeout=600)
    if decode.returncode:
        raise AdobeError('Output full decode failed: ' + decode.stderr[-300:])
    result = {'state': 'qa-passed', 'output': request['output'], 'sha256': digest(out), 'size_bytes': out.stat().st_size,
              'codec': video['codec_name'], 'width': video['width'], 'height': video['height'],
              'duration': d_out, 'inputs_unchanged': True,
              'scope': 'technical measurements of this file only; not proof of how the host ran'}
    atomic_json(root / 'ame-output-qa.json', result)
    return result


def validate_for_qa(root):
    """Re-validate the request bytes and re-hash inputs, but allow the finished output to exist."""
    request = json.loads((root / 'ame-request.json').read_text())
    if not isinstance(request, dict) or set(request) != KEYS or request['kind'] != 'splice87/ame-file-job':
        raise AdobeError('Unrecognized file request')
    for key, suffix in (('source', '.mov'), ('preset', '.epr')):
        path = regular(root, request[key], suffix)
        if path.stat().st_size != request[key + '_size'] or digest(path) != request[key + '_sha256']:
            raise AdobeError(key + ' changed since preparation; the output cannot be attributed to it')
    return request


def package(out):
    target = Path(out).resolve()
    if target.exists() or target.is_symlink():
        raise AdobeError('Plugin destination must be fresh')
    storage_check(target, reserve=10 * 1024**2)
    target.mkdir(parents=True)
    for name in FILES:
        shutil.copyfile(TEMPLATE / name, target / name)
    return {'state': 'uninstalled-candidate', 'directory': str(target),
            'sha256': {name: digest(target / name) for name in FILES},
            'note': 'No application launch, install or Developer Mode change'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('package'); p.add_argument('--out', required=True)
    p = sub.add_parser('prepare'); p.add_argument('--folder', required=True); p.add_argument('--id', required=True)
    p.add_argument('--source', required=True); p.add_argument('--preset', required=True)
    for name in ['arm', 'inspect', 'qa']:
        sub.add_parser(name).add_argument('--folder', required=True)
    args = parser.parse_args()
    try:
        if args.command == 'prepare':
            value = prepare(args.folder, args.id, args.source, args.preset)
        elif args.command == 'package':
            value = package(args.out)
        else:
            value = globals()[args.command](args.folder)
        print(json.dumps(value, indent=2))
    except (AdobeError, OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(2, 'BLOCKED: ' + str(exc) + '\n')


if __name__ == '__main__':
    main()
