#!/usr/bin/env python3
"""Shared space reservations and graphics-version retention. Everything else lives elsewhere on purpose:

  volume tiers, gates, estimates, inventory, duplicates, stale-scratch hygiene  -> scripts/storage.py
  budgeted, self-deleting job scratch folders                                    -> scripts/scratch.py
  workload estimates for Adobe jobs, hold / restore, content-addressed reuse      -> scripts/storage_plan.py

What this module adds is what none of those had:

* reserve / release: one locked ledger of space claimed per volume. A claim that would leave less than the
  headroom after every other live claim is refused, so concurrent agents cannot each pass a free-space check
  and then together fill the disk. Claims of dead processes expire. scratch.job_dir reserves its budget here.
  A claim records the reserving process (pid and start time, as session.py records lease holders) and its harness. It
  expires when session.proc_status shows the reserving process positively gone (absent, an exited zombie, or a pid
  reused by a process with another start time), whether or not its harness lives, or after CLAIM_TTL.
  A claim written before start times were recorded is legacy: kept while its pid exists, reported as unverified.
* graphics_retention: older versions of the same graphic (name_v01, name_v02 ...) beyond the newest `keep`,
  minus every version an editable project references (Premiere by exact path through storage.referenced_paths;
  After Effects, Photoshop and script files by file name). A plan only: nothing moves or is deleted.
"""
import argparse
import contextlib
import fcntl
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

import storage
import storage_plan as sp

CLAIM_TTL = 24 * 3600


def _claimant():
    """Both identities of a claim: the reserving process itself (pid, pid_started), which decides whether the claim is
    live, and the harness that owns it (harness: {pid, pid_started, harness} from session.environment, None outside a
    harness), recorded for reporting. A job killed mid-run frees its space at once even while its harness lives; a
    detached job that outlives its harness keeps its reservation."""
    import session
    me = session.proc(os.getpid())
    env = session.environment()
    harness = ({'pid': env['pid'], 'pid_started': env.get('pid_started'), 'harness': env.get('harness')}
               if env.get('pid') else None)
    return {'pid': os.getpid(), 'pid_started': me[1] if me else None, 'harness': harness}


def liveness(row):
    """live | unverified | dead for a claim, judged by session.proc_status on the reserving process's recorded pid and
    start time (never the harness: a gone job's claim expires though its harness lives).
    A pid reused by another process is dead, so it can neither keep a claim nor be mistaken for its owner. A legacy
    claim without a start time is kept while its pid exists (it cannot be told apart from a reuse): unverified."""
    import session
    try:
        pid = int(row.get('pid'))
    except (TypeError, ValueError):
        return 'dead'
    if pid <= 0:
        return 'dead'
    started = row.get('pid_started')
    state = session.proc_status(pid, started)['state']
    if state in ('absent', 'zombie', 'reused'):
        return 'dead'
    return 'live' if started else 'unverified'


@contextlib.contextmanager
def _ledger():
    path = sp.home() / 'reservations.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path) + '.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            data = json.loads(path.read_text()) if path.exists() else []
        except ValueError:
            data = []
        box = {'rows': [r for r in data if time.time() - r.get('at', 0) < CLAIM_TTL and liveness(r) != 'dead']}
        yield box
        tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
        tmp.write_text(json.dumps(box['rows'], indent=2) + '\n')
        os.replace(tmp, path)


def reserve(agent, production, nbytes, volume='/', io_limit=None, space_override=False, expected_device=None,
            floor_gib=0):
    """Claim space on a volume before an expensive job; returns a token for release()."""
    if not (isinstance(nbytes, (int, float)) and 0 < nbytes < 1 << 50):
        raise ValueError('Reservation must be a positive number of bytes')
    if io_limit is not None and (type(io_limit) is not int or io_limit < 1):
        raise ValueError('Per-device I/O limit must be a positive integer')
    p = Path(volume).resolve()
    while not p.exists():
        p = p.parent
    who = _claimant()
    with _ledger() as led:
        dev = os.stat(p).st_dev       # one disk, however it is reached: claims are keyed by device, not by path text
        if expected_device is not None and dev != expected_device:
            raise OSError(f'The reserved path moved to a different device: {p}')
        on_device = [r for r in led['rows'] if r.get('dev') == dev]
        if io_limit is not None and sum(bool(r.get('io')) for r in on_device) >= io_limit:
            raise ValueError(f'The device already has {io_limit} I/O-intensive job(s) reserved')
        claimed = sum(r['bytes'] for r in on_device)
        free = shutil.disk_usage(p).free
        headroom = max(sp.HEADROOM, floor_gib * sp.GiB)
        if free - claimed - nbytes < headroom and not space_override:
            raise ValueError('Not enough room: %.1f GiB free, %.1f GiB already reserved by other jobs, %.1f GiB asked, '
                             '%.1f GiB headroom kept' % (free / sp.GiB, claimed / sp.GiB, nbytes / sp.GiB, headroom / sp.GiB))
        token = uuid.uuid4().hex
        led['rows'].append({'token': token, 'agent': agent, 'production': production, 'bytes': int(nbytes),
                            'volume': str(p), 'dev': dev, **who, 'at': time.time(),
                            'io': io_limit is not None})
    return token


@contextlib.contextmanager
def claim(agent, production, nbytes, volume='/'):
    """reserve() for the length of a with-block; released even when the job fails."""
    token = reserve(agent, production, nbytes, volume)
    try:
        yield token
    finally:
        release(token)


def release(token):
    with _ledger() as led:
        led['rows'] = [r for r in led['rows'] if r['token'] != token]


def claims():
    """The live claims, each with its identity check: live (pid and start time match) or unverified (legacy)."""
    with _ledger() as led:
        return [{**r, 'identity': liveness(r)} for r in led['rows']]


def _project_names(production):
    blob = b''
    for pattern in ('*.aep', '*.psd', '*.psb', '*.jsx'):
        for p in Path(production).rglob(pattern):
            if not p.is_symlink() and p.is_file() and p.stat().st_size <= 512 * sp.MiB:
                blob += p.read_bytes().lower() + b'\0'
    return blob


def graphics_retention(production, keep=1):
    """Plan: the bytes of older graphic versions that no editable project references."""
    prod = Path(production)
    premiere = storage.referenced_paths(prod)
    names = _project_names(prod)
    families = {}
    for d in (prod / 'graphics').rglob('*'):
        m = re.fullmatch(r'(.+)_v(\d+)', d.name) if d.is_dir() and not d.is_symlink() else None
        if m:
            families.setdefault((d.parent, m.group(1)), []).append((int(m.group(2)), d))
    plan, kept = [], []
    for _family, versions in sorted(families.items(), key=lambda kv: str(kv[0])):
        for _n, d in sorted(versions, key=lambda v: -v[0])[keep:]:
            movies = [f for f in d.glob('*.mov') if f.is_file() and not f.is_symlink()]
            used = [f.name for f in movies if storage.norm(f) in premiere or storage.norm(f.resolve()) in premiere
                    or f.name.lower().encode() in names]
            (kept if used else plan).append({'folder': str(d), 'bytes': sum(f.stat().st_size for f in movies),
                                             **({'referenced': used} if used else {})})
    return {'releasable_bytes': sum(x['bytes'] for x in plan), 'folders': len(plan), 'protected': kept, 'plan': plan}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('graphics'); p.add_argument('production'); p.add_argument('--keep', type=int, default=1)
    p = sub.add_parser('reserve'); p.add_argument('--agent', required=True); p.add_argument('--production', required=True)
    p.add_argument('--gib', type=float, required=True); p.add_argument('--volume', default='/')
    p = sub.add_parser('release'); p.add_argument('token')
    sub.add_parser('list')
    a = parser.parse_args()
    try:
        out = {'graphics': lambda: graphics_retention(a.production, a.keep),
               'reserve': lambda: {'token': reserve(a.agent, a.production, int(a.gib * sp.GiB), a.volume)},
               'release': lambda: release(a.token) or {'released': a.token},
               'list': lambda: {'claims': claims()}}[a.cmd]()
    except (ValueError, OSError) as exc:
        parser.exit(2, str(exc) + '\n')
    print(json.dumps(out, indent=2))


if __name__ == '__main__':
    main()
