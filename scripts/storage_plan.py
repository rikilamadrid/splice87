#!/usr/bin/env python3
"""Workload-aware storage planning for Adobe and render work: estimate, report, hold, restore.

The old rule was one number (retain 60 GiB) for every job. That is safe but blind: it blocks a 2 MB
still as hard as a 700 MB alpha render, and says nothing about where the space goes. This module
replaces it with an evidence-based requirement per workload:

    required free = OS_HEADROOM + 1.25 x (estimated output bytes + estimated scratch bytes)

Only the ProRes 4444 rate was measured (ffprobe on this skill's own 1080p30 renders). The other rates are
published or assumed figures and the overhead multipliers are allowances, not measurements; each is labelled. The 60 GiB floor still applies to any job that does not declare a workload.
Where the big files go is configurable and personal, so volumes are read from a private file
(the data home's `storage.json`, never part of the repository) or environment variables.

Nothing is deleted here. `hold` moves superseded files into a manifest-backed holding folder on the same
volume and `restore` puts them back; emptying a holding folder is a separate, human decision.
"""
import argparse
import contextlib
import ctypes
import errno
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
import time
import uuid
from pathlib import Path

GiB = 1024 ** 3
MiB = 1024 ** 2
HEADROOM = 20 * GiB          # macOS needs room for swap, purgeable space and Adobe's own working files
LEGACY_FLOOR = 60 * GiB      # kept for any job that declares no workload
MARGIN = 1.25                # estimate error allowance

# Measured bytes per second at 1920x1080, 30 fps (ffprobe on rendered files). Scaled by pixels x fps.
BASE_PIXELS_FPS = 1920 * 1080 * 30
RATES = {
    'prores4444_alpha': 43.0 * MiB,   # MEASURED: a 688 MB, 15.9 s render is 43.3 MB/s (41.3 MiB/s); rounded up
    'prores422hq': 22.0 * MiB,        # ASSUMED from Apple's published ~147 Mb/s (18 MiB/s), with margin; unmeasured here
    'prores422proxy': 5.5 * MiB,      # ASSUMED, unmeasured
    'h264_delivery': 1.2 * MiB,       # ASSUMED ~10 Mb/s delivery rate, unmeasured
}
# ALLOWANCES (unmeasured): what a workload writes besides the rendered file (cache, scratch), as a multiple of the output.
OVERHEAD = {'prores4444_alpha': 0.25, 'prores422hq': 0.25, 'prores422proxy': 0.1, 'h264_delivery': 0.5}


def home():
    """The data home, resolved exactly as everything else does (FILM_EDITOR_HOME, SPLICE87_HOME, ~/.splice87)."""
    from splice_home import data_home
    return data_home()


def volumes():
    """Configured production, scratch and media-cache folders (all optional, private, outside the repo)."""
    path = home() / 'storage.json'
    found = {}
    if path.is_file():
        data = json.loads(path.read_text())
        found = {k: str(v) for k, v in data.items() if k in ('production', 'scratch', 'media_cache')}
    for key in ('production', 'scratch', 'media_cache'):
        value = os.environ.get('SPLICE87_' + key.upper())
        if value:
            found[key] = value
    return found


# Jobs with no meaningful duration: an AE/Photoshop script that builds a project or a still. Output is a
# project/PSD; scratch is Photoshop's or After Effects' working space (bounded by the application's own
# preference, which the director sets). Values are deliberately generous for a single card or cover.
FIXED = {'script_light': (512 * MiB, 1 * GiB)}


def estimate(workload, seconds=0, width=1920, height=1080, fps=30):
    if workload in FIXED:
        out, scratch = FIXED[workload]
        return {'workload': workload, 'output_bytes': out, 'scratch_bytes': scratch, 'seconds': 0,
                'basis': 'fixed allowance for a script job that renders no movie'}
    if not (seconds > 0 and width > 0 and height > 0 and fps > 0):
        raise ValueError('seconds, size and fps must be positive')
    if workload not in RATES:
        raise ValueError('Unknown workload %r; choose from %s' % (workload, ', '.join(sorted(RATES))))
    scale = (width * height * fps) / BASE_PIXELS_FPS
    out = RATES[workload] * seconds * scale
    return {'workload': workload, 'output_bytes': int(out), 'scratch_bytes': int(out * OVERHEAD[workload]),
            'seconds': seconds, 'basis': 'measured 1080p30 rate scaled by pixels x fps'}


def required_free(est):
    """Bytes that must stay free on the volume that receives the work."""
    out, scratch = est['output_bytes'], est['scratch_bytes']
    if not all(isinstance(v, (int, float)) and v == v and 0 <= v < 1 << 50 for v in (out, scratch)):
        raise ValueError('Estimate must hold finite, non-negative output_bytes and scratch_bytes')
    return int(HEADROOM + (out + scratch) * MARGIN)


def check(path, est=None):
    """Raise ValueError unless `path`'s volume can take the estimated work and keep its headroom."""
    p = Path(path).resolve()
    while not p.exists():
        p = p.parent
    free = shutil.disk_usage(p).free
    need = LEGACY_FLOOR if est is None else required_free(est)
    return {'free_bytes': free, 'required_bytes': need, 'ok': free >= need, 'volume': str(p)}


def digest_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(MiB), b''):
            h.update(chunk)
    return h.hexdigest()


def spec_key(spec_path, kit_version=''):
    """Content address of a render: same spec bytes and same kit version give the same movie."""
    return hashlib.sha256(Path(spec_path).read_bytes() + b'\0' + kit_version.encode()).hexdigest()


def reuse(key, library_roots):
    """A finished render with this key: the manifest must name the movie and its size and hash must match."""
    for root in library_roots:
        for manifest in Path(root).glob('*/manifest.json'):
            try:
                data = json.loads(manifest.read_text())
                movie = manifest.parent / data['movie']
                if data.get('spec_key') != key or movie.parent != manifest.parent or movie.is_symlink() or not movie.is_file():
                    continue
                if movie.stat().st_size == data['movie_bytes'] and digest_file(movie) == data['movie_sha256']:
                    return movie
            except (OSError, ValueError, KeyError, TypeError):
                continue
    return None


def record_render(movie, key):
    """Write the manifest that makes a finished render reusable; call only after the render is complete and decoded."""
    movie = Path(movie)
    data = {'spec_key': key, 'movie': movie.name, 'movie_bytes': movie.stat().st_size, 'movie_sha256': digest_file(movie)}
    path = movie.parent / 'manifest.json'
    old = json.loads(path.read_text()) if path.exists() else {}
    old.update(data)
    tmp = path.with_name('manifest.json.part')
    tmp.write_text(json.dumps(old, indent=2) + '\n')
    os.replace(tmp, path)
    return data


def clone(src, dst):
    """Copy-on-write clone (APFS) so a reused render costs no extra space; falls back to a normal copy."""
    import subprocess
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() or dst.is_symlink():
        raise ValueError('Clone target exists: %s' % dst)
    tmp = dst.with_name('.' + dst.name + '.part')
    if subprocess.run(['cp', '-c', '--', str(src), str(tmp)], capture_output=True).returncode:
        shutil.copy2(src, tmp)
    os.rename(tmp, dst)
    return dst


CATEGORIES = (
    ('source', ('00 Source', 'Source', 'footage', 'media')),
    ('graphics', ('graphics',)),
    ('exports-superseded', ('exports/superseded',)),
    ('exports', ('exports',)),
    ('proxies', ('proxies', 'Proxy')),
    ('cache', ('cache', '.cache', 'Media Cache')),
    ('music', ('music',)),
)


def size_of(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def report(production):
    """Bytes by category for one production folder; first matching category wins, the rest is 'other'."""
    prod = Path(production)
    rows, seen = {}, set()
    for name, parts in CATEGORIES:
        for part in parts:
            sub = prod / part
            if sub.is_dir() and not sub.is_symlink() and sub not in seen:
                if any(str(sub).startswith(str(s) + os.sep) for s in seen):
                    continue
                rows[name] = rows.get(name, 0) + size_of(sub)
                seen.add(sub)
    total = size_of(prod)
    counted = sum(rows.values())
    # exports includes exports/superseded; show them separately
    if 'exports' in rows and 'exports-superseded' in rows:
        rows['exports'] -= rows['exports-superseded']
    rows['other'] = max(0, total - counted)
    return {'production': str(prod), 'total_bytes': total, 'by_category': rows}


def retention_report(production, keep=2, film=None, now=None, also_scan=()):
    """The one retention engine: what is kept and what a hold may release, as a dry run. Never touches a file.

    Two kinds of evidence feed one set of candidates, both filtered by cleanup's own protected set (film-level
    approved/final/keep, lifecycle deliverables, delivery.json, hard links, Premiere references of this and other
    productions, inputs of retained versions):
      * edition QA sidecars (digest-matched, per format), releasable only from exports/superseded;
      * versions.json `validated` records (sha256 of a master that still exists and still matches): the newest
        verified version is `current`, the `keep_rollback` before it are `rollback`, everything newer is `in-flight`,
        approved/final/kept/deliverable versions are `approved`; the rest is `superseded` and only its derived files
        (cleanup.category_of: exports, builds, renders) can be candidates, never a source kind.
    Result keys: candidates, retained, dependency_blockers (as before) plus versions {film: [{version, key, role, why}]},
    kept_versions {film: [n]}, superseded_versions {film: [n]}, masters (current/rollback, verified now),
    protected {rel: reason}, archive_root, holding. A native sequence step reads kept_versions/superseded_versions."""
    import cleanup
    import storage

    root = Path(production).resolve(strict=True)
    if keep < 2:
        raise ValueError('Retain at least the latest validated edition and one rollback per format')
    try:
        versions = cleanup.load_versions(root) or {}
        lifecycle = cleanup.lifecycle_doc(root)
        pol = storage.load_policy()
        ctx = cleanup.Context(root, pol, None, None, (), (), None, lifecycle, versions, also_scan)
    except cleanup.Refused as e:
        raise ValueError(str(e)) from e
    protected_versions = _protected_numbers(versions, lifecycle)
    # what is kept is computed once, over ALL films; every candidate of every source is vetoed against it
    state = version_state(root, keep, None, versions, lifecycle)
    kept = kept_keys(root, state, versions, lifecycle, creative_keys=ctx.approved_artifacts)
    owners = _artifact_films(root, versions)
    package = root / 'exports' / 'delivery.json'
    declared_delivery = set()
    if os.path.lexists(package):
        problem = delivery_problem(root)
        if problem:
            ctx.blockers.append(problem)
        else:
            doc = cleanup._load_json(package)
            # Keep declarations even if the spelling does not resolve on a case-sensitive filesystem.
            for name in cleanup._json_strings(doc):
                declared_delivery.update(cleanup.keys_of(root / name))
    delivery = {cleanup.fold(path) for path in ctx.delivery}
    delivery_folders = {cleanup.fold(path) for path in ctx.delivery_folders}
    superseded = 'exports/superseded/'
    evidence, retained, releasable = {}, [], []
    for rel in sorted(ctx.files):
        if not rel.startswith('exports/') or Path(rel).suffix.casefold() not in cleanup.VIDEO:
            continue
        file = root / rel
        found = []
        for side in (file.parent / (file.stem + '.qa.json'), file.parent / 'qa' / (file.stem + '.qa.json'),
                     root / 'exports' / 'qa' / (file.stem + '.qa.json')):
            if side.relative_to(root).as_posix() not in ctx.files:
                continue
            qa = cleanup._load_json(side)
            if not isinstance(qa, dict) or not isinstance(qa.get('edition'), dict):
                continue
            edition = qa['edition']
            fmt, version = edition.get('format'), cleanup.version_num(edition.get('version'))
            results = qa.get('results')
            if (not isinstance(fmt, str) or not fmt.strip() or version is None or not isinstance(results, list)
                    or not results or any(not isinstance(result, dict) or result.get('level') == 'FAIL' for result in results)
                    or not any(result.get('check') == 'decode' and result.get('level') == 'PASS' for result in results)
                    or not isinstance(qa.get('sha256'), str) or len(qa['sha256']) != 64
                    or storage.sha256_file(file) != qa['sha256']):
                continue
            found.append((fmt.strip().casefold(), version, qa['sha256']))
        if len(set(found)) != 1:
            retained.append({'path': rel, 'reason': 'no unambiguous digest-matched edition QA'})
            continue
        fmt, version, digest = found[0]
        attributed, sources, _ = ctx.attribution(rel)
        if sources and attributed != version:
            retained.append({'path': rel, 'reason': 'edition QA disagrees with production version records'})
            continue
        film_of = None
        if state['roles']:                       # version records exist: an edition counts per film, never across films
            owning = set().union(*(owners.get(k, set()) for k in cleanup.keys_of(root / rel)))
            if len(owning) != 1:
                retained.append({'path': rel, 'reason': 'edition QA cannot be attributed to one recorded film'})
                continue
            film_of = next(iter(owning))
        row = dict(path=rel, version=version, format=fmt, sha256=digest, bytes=ctx.files[rel]['size'], film=film_of)
        evidence.setdefault((fmt, film_of), []).append(row)

    for group in sorted(evidence, key=str):
        fmt = group[0]
        rows = evidence[group]
        versions_with_hashes = {}
        for row in rows:
            versions_with_hashes.setdefault(row['version'], set()).add(row['sha256'])
        newest = sorted((n for n, hashes in versions_with_hashes.items() if len(hashes) == 1), reverse=True)[:keep]
        for row in rows:
            rel = row['path']
            key = cleanup.fold(rel)
            if row['version'] in newest:
                reason = 'latest or rollback edition'
            elif len(versions_with_hashes[row['version']]) > 1:
                reason = 'conflicting content for this edition version'
            elif kept.hit(cleanup.keys_of(root / rel)):
                reason = 'approved or selected delivery artifact'     # a kept version, the delivery package or a validated master names it
            elif (row['version'] in protected_versions or key in delivery or cleanup.keys_of(root / rel) & declared_delivery
                  or any(key.startswith(p + '/') for p in delivery_folders)):
                reason = 'approved or selected delivery artifact'
            elif ctx.blockers or not (ctx.main_projects or ctx.independent_projects):
                reason = 'project dependencies unavailable'
            elif ctx.referenced(rel) or ctx.retained_ref(rel, inputs_only=True) or ctx.files[rel]['nlink'] > 1:
                reason = 'referenced or shared asset'
            elif not rel.startswith(superseded):
                reason = 'outside the superseded export folder'
            else:
                releasable.append(row)
                continue
            retained.append(dict(row, reason=reason))
    for row in releasable:
        row['source'] = 'edition-qa'
    report = {'dry_run': True, 'candidates': releasable, 'retained': retained, 'dependency_blockers': list(ctx.blockers),
              'missing_media': dict(ctx.independent_missing)}   # {independent project: [referenced paths not found]}
    _add_version_evidence(root, report, versions, lifecycle, ctx, film, now or time.time(), also_scan, state, kept)
    return report


HOLDING = '.film-editor/retention-hold'          # the one reversible store: storage_plan.hold / restore
PLANS = '.film-editor/retention-plans'           # plans written by `plan`; hold and purge refer to them by id
RECENT_SECONDS = 15 * 60
SOURCE_DIRS = {'footage', 'originals', 'original', 'source', 'sources', 'camera', 'raw', 'takeout', 'music', 'soundtrack',
               'photos', 'photo', 'stills', 'assets', 'stock', 'src', 'references', 'reference'}
DERIVED_AUDIO_DIRS = {'exports', 'renders', 'mix', 'mixes', 'bounces', 'build', 'builds'}
UNPROTECTIVE = ('no unambiguous digest-matched edition QA', 'outside the superseded export folder')


class Refused(Exception):
    pass


def _number(value):
    import cleanup
    if isinstance(value, bool):
        return None
    return cleanup.version_num(value)


def _protected_numbers(versions, lifecycle):
    """Version numbers cleanup protects: film-level approved/final/keep and the lifecycle deliverables."""
    found = set()
    for row in (versions.get('films') or {}).values():
        if not isinstance(row, dict):
            continue
        found.update(_number(row.get(k)) for k in ('approved', 'final'))
        keep = row.get('keep')
        found.update(_number(n) for n in (keep if isinstance(keep, list) else [keep]))
    found.update(_number(n) for n in lifecycle.get('deliverables', []) or [])
    return {n for n in found if n is not None}


def _verify_master(root, rec):
    """(ok, why) for a version's validated record: the master exists, is a regular file and still has its sha256."""
    val = rec.get('validated')
    if not isinstance(val, dict) or not isinstance(val.get('sha256'), str) or len(val['sha256']) != 64:
        return None, 'no validated sha256'
    master = Path(str(val.get('master') or ''))
    if not master.is_absolute():
        master = Path(root) / master
    if master.is_symlink() or not master.is_file():
        return False, 'validated master is missing or a symlink'
    try:
        if digest_file(master) != val['sha256']:
            return False, 'validated master changed since it was validated'
    except OSError as e:
        return False, 'validated master unreadable (%s)' % e.strerror
    return True, str(master)


def version_state(production, keep=2, film=None, versions=None, lifecycle=None, verify=True):
    """Roles of every recorded version, newest first, per film key. Only reads versions.json, the lifecycle record and
    (to verify) the current and rollback masters. Returns {roles, masters, kept, superseded}."""
    import cleanup
    root = Path(production).resolve(strict=True)
    versions = cleanup.load_versions(root) if versions is None else versions
    lifecycle = cleanup.lifecycle_doc(root) if lifecycle is None else lifecycle
    out = {'roles': {}, 'masters': [], 'kept': {}, 'superseded': {}}
    if not versions:
        return out
    protected = _protected_numbers(versions, lifecycle)
    dkeys, dnumbers = _delivered(root)
    try:
        rollback = int((versions.get('retention') or {}).get('keep_rollback', max(1, keep - 1)))
    except (TypeError, ValueError):
        rollback = max(1, keep - 1)
    rollback = max(1, rollback)
    for fkey, fdoc in (versions.get('films') or {}).items():
        if film and fkey != film or not isinstance(fdoc, dict) or not isinstance(fdoc.get('versions'), dict):
            continue
        vs = sorted(((_number(k), k, rec if isinstance(rec, dict) else {}) for k, rec in fdoc['versions'].items()
                     if _number(k) is not None), key=lambda t: -t[0])
        found, unverified = [], {}
        for n, k, rec in vs:
            if len(found) >= 1 + rollback:
                break
            if not isinstance(rec.get('validated'), dict):
                continue
            ok, why = _verify_master(root, rec) if verify else (True, '')
            if ok:
                found.append(n)
                out['masters'].append(dict(film=fkey, version=n, key=k, path=why, sha256=rec['validated']['sha256'],
                                           role='current' if len(found) == 1 else 'rollback'))
            elif ok is False:
                unverified[n] = why
        current = found[0] if found else None
        roll = set(found[1:])
        rows = []
        for n, k, rec in vs:
            if n == current:
                role, why = 'current', 'the newest validated version (master verified)'
            elif n in roll:
                role, why = 'rollback', 'the validated version before the current one (master verified)'
            elif n in unverified:
                role, why = 'unverified', 'validated, but ' + unverified[n] + ': kept'
            elif n in protected or rec.get('approved') is True:
                role, why = 'approved', 'approved, final, kept or a lifecycle deliverable'
            elif n in dnumbers or _names(root, rec) & dkeys:
                role, why = 'approved', 'named by the delivery package (exports/delivery.json)'
            elif current is None or n > current:
                role, why = 'in-flight', 'newer than the current validated version, or nothing is validated yet'
            else:
                role, why = 'superseded', 'older than v%02d and not its rollback' % current
            rows.append(dict(version=n, key=k, role=role, why=why))
        out['roles'][fkey] = rows
        out['kept'][fkey] = sorted(r['version'] for r in rows if r['role'] != 'superseded')
        out['superseded'][fkey] = sorted(r['version'] for r in rows if r['role'] == 'superseded')
        out['current'] = out.get('current', {})
        out['current'][fkey] = current
    return out


def _names(root, rec):
    import cleanup
    out = set()
    for a in _artifact_strings(rec):
        out.update(cleanup.keys_of(Path(a) if a.startswith('/') else Path(root) / a))
    return out


def _artifact_strings(rec):
    return [a for a in (rec.get('artifacts') or []) if isinstance(a, str)]


class Kept(set):
    """Keys of what is kept, plus folder prefixes: a kept FOLDER keeps every path under it, also paths that have since
    moved away. `hit(keys)` is the only membership test to use."""

    def hit(self, keys):
        keys = set(keys)
        return bool(keys & self) or any(k.startswith(f + '/') for k in keys for f in self)


def kept_keys(production, state=None, versions=None, lifecycle=None, creative_keys=None, also_scan=()):
    """Case- and NFC-folded keys (cleanup.keys_of, realpaths included) of everything a kept version names (its validated
    master included) and the delivery package names. Pure path arithmetic: works for files that have since been moved."""
    import cleanup
    root = Path(production).resolve(strict=True)
    versions = cleanup.load_versions(root) if versions is None else versions
    lifecycle = cleanup.lifecycle_doc(root) if lifecycle is None else lifecycle
    state = state or version_state(root, versions=versions, lifecycle=lifecycle, verify=False)
    keys = Kept()
    if creative_keys is None:
        import storage

        related = cleanup.other_productions(root, storage.load_policy(), also_scan)
        creative_keys, problems = cleanup.creative_approval_keys(root, related)
        if problems:
            raise Refused("creative approval evidence is unavailable: " + "; ".join(problems))
    keys.update(creative_keys)

    def add(text):
        if isinstance(text, str) and text and len(text) < 1024 and '\n' not in text:
            keys.update(cleanup.keys_of(Path(text) if text.startswith('/') else root / text))
    for fkey, rows in state['roles'].items():
        recs = versions['films'][fkey]['versions']
        for r in rows:
            rec = recs[r['key']]
            if r['role'] != 'superseded':
                if isinstance(rec.get('validated'), dict):
                    add(rec['validated'].get('master'))
                for a in _artifact_strings(rec):
                    add(a)
    package = root / 'exports' / 'delivery.json'
    if os.path.lexists(package) and not package.is_symlink():
        for name in cleanup._json_strings(cleanup._load_json(package) or {}):
            add(name)
    return keys


def _artifact_films(root, versions):
    """{path key: {film}} for every artifact any version of any film names (cleanup.keys_of, realpaths included).
    A folder artifact owns the files inside it; each distinct folder is walked once (memoised by folded key) and a
    folder outside the production is never walked (an external reference: only its own key is recorded)."""
    import cleanup
    out, walked = {}, {}
    real_root = os.path.realpath(root)
    for fkey, fdoc in (versions.get('films') or {}).items():
        if not isinstance(fdoc, dict) or not isinstance(fdoc.get('versions'), dict):
            continue
        for rec in fdoc['versions'].values():
            for a in _artifact_strings(rec if isinstance(rec, dict) else {}):
                for q in cleanup._resolve_ref(a, root, root):
                    keysets = [cleanup.keys_of(q)]
                    if q.is_dir() and not q.is_symlink():
                        real = os.path.realpath(q)
                        if real == real_root or real.startswith(real_root + os.sep):
                            memo = cleanup.fold(q)
                            if memo not in walked:
                                walked[memo] = [cleanup.keys_of(Path(d) / n)
                                                for d, _dn, names in os.walk(q) for n in names]
                            keysets += walked[memo]
                    for keys in keysets:
                        for k in keys:
                            out.setdefault(k, set()).add(fkey)
    return out


def _input_keys(root, vctx):
    """{key: source} of everything a spec, build plan or derived-asset record of ANY version (superseded included)
    uses as an input, photo or editable source. These are never released."""
    import cleanup
    out = {}
    for rec in vctx.records:
        if rec['source'] == cleanup.VERSIONS_FILE:
            continue
        for k in rec['inputs']:
            out.setdefault(k, rec['source'])
        for r in set(rec.get('editable', ())) | set(rec.get('editable_inputs', ())):
            for k in cleanup.keys_of(root / r):
                out.setdefault(k, rec['source'])
        doc = cleanup._load_json(root / rec['source'])
        if isinstance(doc, dict):
            base = (root / rec['source']).parent
            for field in ('inputs', 'photos', 'editable_sources', 'editable_source', 'sources'):
                for text in cleanup._json_strings(doc.get(field) or []):
                    for q in cleanup._resolve_ref(text, base, root):
                        for k in cleanup.keys_of(q):
                            out.setdefault(k, rec['source'])
    return out


DELIVERY_UNREADABLE = 'delivery package is unreadable or has an unknown format'


def delivery_problem(production):
    """DELIVERY_UNREADABLE when exports/delivery.json exists but cannot be trusted (unreadable, oversized, a symlink,
    not JSON, not the delivery-package format), else None. An unreadable package names nothing, so every consumer
    must treat it as a blocker and keep what it cannot rule out, never as an empty package."""
    import cleanup
    package = Path(production) / 'exports' / 'delivery.json'
    if not os.path.lexists(package):
        return None
    doc = cleanup._load_json(package) if not package.is_symlink() else None
    if (not isinstance(doc, dict) or doc.get('kind') != 'film-editor/delivery-package'
            or not isinstance(doc.get('master'), str) or not doc['master'].strip()
            or not isinstance(doc.get('exports'), list) or not doc['exports']
            or any(not isinstance(row, dict) or not isinstance(row.get('file'), str) or not row['file'].strip()
                   for row in doc['exports'])):
        return DELIVERY_UNREADABLE
    return None


def _delivered(root):
    """(keys, version numbers) of what exports/delivery.json names."""
    import cleanup
    package = Path(root) / 'exports' / 'delivery.json'
    keys, numbers = set(), set()
    if os.path.lexists(package) and not package.is_symlink():
        for text in cleanup._json_strings(cleanup._load_json(package) or {}):
            if isinstance(text, str) and 0 < len(text) < 1024 and '\n' not in text:
                keys.update(cleanup.keys_of(Path(text) if text.startswith('/') else Path(root) / text))
                if '.' in Path(text).name:
                    n = cleanup.version_num(Path(text).name)
                    if n is not None:
                        numbers.add(n)
    return keys, numbers


def _source_kind(rel):
    import cleanup
    p = Path(rel)
    ext = p.suffix.casefold()
    dirs = {x.casefold() for x in p.parts[:-1]}
    if ext in cleanup.EDITABLE_EXT or ext in cleanup.CAMERA or ext in cleanup.ARCHIVES:
        return 'an editable, camera or archive source'
    if dirs & SOURCE_DIRS:
        return 'in a source folder (%s)' % ', '.join(sorted(dirs & SOURCE_DIRS))
    if ext in cleanup.AUDIO and not dirs & DERIVED_AUDIO_DIRS:
        return 'audio outside an export, render or mix folder'
    return None


def _in_working_tree(root, p):
    q = p.parent
    while q != root and root in q.parents:
        if (q / '.git').exists():
            return True
        q = q.parent
    return (root / '.git').exists()


def configured_archive(production):
    """The configured archive-role root's folder for this production, or None. Never invented."""
    try:
        import production_roots
        for r in production_roots.configured():
            if r['role'] == 'archive':
                return Path(r['path']) / Path(production).resolve().name
    except Exception:
        pass
    return None


def _shown(table, film):
    return {f: v for f, v in table.items() if not film or f == film}


def _add_version_evidence(root, report, versions, lifecycle, ctx, film, now, also_scan, state, kept):
    """Add the versions.json evidence. `kept` (everything any kept version of ANY film, the delivery package or a
    validated master names) vetoes every candidate of every source; --film only picks which film's superseded
    versions may be released. Each film is judged by its own kept numbers, so v01 of one film never protects or
    exposes v01 of another."""
    import cleanup
    report.update(versions=_shown(state['roles'], film), kept_versions=_shown(state['kept'], film),
                  superseded_versions=_shown(state['superseded'], film), masters=state['masters'], protected={},
                  archive_root=str(configured_archive(root) or '') or None, holding=HOLDING)
    cur = state.get('current') or {}
    if film:                                      # edition-QA candidates of other films are not this request's business
        report['candidates'] = [c for c in report['candidates'] if c.get('film') in (None, film)]
    wanted = [f for f, n in cur.items() if n is not None and (not film or f == film)]
    deliverables = {n for n in (_number(x) for x in lifecycle.get('deliverables', []) or []) if n is not None}
    candidates, retained = [], []
    seen = set(row['path'] for row in report['candidates'])
    key_cache = {}

    def keys_of(path):
        k = str(path)
        if k not in key_cache:
            key_cache[k] = cleanup.keys_of(path)
        return key_cache[k]
    for fkey in wanted:
        numbers = set(state['kept'][fkey]) | deliverables
        # ONE scan (files, projects, other productions, records) serves the edition-QA pass and every film
        vctx = ctx.for_approved(numbers, operation='approve-version')
        classes = vctx.classify_all()
        blockers = report['dependency_blockers']
        blockers += [b for b in vctx.blockers if b not in blockers]
        no_project = 'no Premiere project found in the production: its references are unknown'
        if not (vctx.main_projects or vctx.independent_projects) and no_project not in blockers:
            blockers.append(no_project)
        input_keys = _input_keys(root, vctx)
        fold_index = {}
        for rel in vctx.files:
            fold_index.setdefault(cleanup.fold(rel), []).append(rel)
        recs = versions['films'][fkey]['versions']
        for r in state['roles'][fkey]:
            if r['role'] != 'superseded':
                continue
            rels = set()
            for a in _artifact_strings(recs[r['key']]):
                for q in cleanup._resolve_ref(a, root, root):
                    rel = cleanup._rel_in(root, q)
                    if rel is None:
                        continue
                    key = cleanup.fold(rel)
                    for k, names in fold_index.items():
                        if k == key or k.startswith(key + '/'):
                            rels.update(names)
            for rel in sorted(rels):
                why = None
                info, c = vctx.files[rel], classes[rel]
                p = root / rel
                keys = keys_of(p)
                if kept.hit(keys):
                    why = 'also an artifact of a kept version, the delivery package or a validated master'
                elif c['class'] != cleanup.REDUNDANT or c['category'] not in cleanup.VERSION_CATS:
                    why = 'protected by cleanup (%s: %s)' % (c['class'], c['reason'])
                elif c['version'] != cleanup.vlabel(r['version']):
                    why = 'attributed to %s, not to the superseded %s' % (c['version'], cleanup.vlabel(r['version']))
                elif _source_kind(rel):
                    why = 'never held: ' + _source_kind(rel)
                elif keys & set(input_keys):
                    why = 'an input, photo or editable source of ' + input_keys[next(iter(keys & set(input_keys)))]
                elif info['nlink'] > 1:
                    why = 'shared (hard-linked) asset'
                elif _in_working_tree(root, p):
                    why = 'inside a git working tree (engineering work)'
                elif now - info['mtime_ns'] / 1e9 < RECENT_SECONDS:
                    why = 'modified in the last 15 minutes'
                elif vctx.blockers or not (vctx.main_projects or vctx.independent_projects):
                    why = 'project dependencies unavailable'
                if why:
                    retained.append(dict(path=rel, reason=why, version=r['version'], film=fkey, source='versions-record'))
                    report['protected'].setdefault(rel, why)
                elif rel not in seen:
                    seen.add(rel)
                    candidates.append(dict(path=rel, version=r['version'], film=fkey, format=fkey, bytes=info['size'],
                                           category=c['category'], source='versions-record', mtime_ns=info['mtime_ns']))
    vetoed = {cleanup.fold(row['path']) for row in report['retained'] if not row['reason'].startswith(UNPROTECTIVE)}
    for x in [x for x in candidates if cleanup.fold(x['path']) in vetoed]:
        retained.append(dict(x, reason='kept by the edition-QA evidence'))
        report['protected'][x['path']] = 'kept by the edition-QA evidence'
    report['candidates'] = [x for x in report['candidates'] + candidates if cleanup.fold(x['path']) not in vetoed]
    report['retained'] = report['retained'] + retained


def retention_kept(production, keep=2, film=None):
    """For a native (Premiere sequence) step: {film: {'kept': [n], 'superseded': [n], 'roles': {n: role}}}. A sequence
    named for version n may be removed only when n is in `superseded`; anything else (including a name with no
    version) stays. Reads versions.json and verifies the current and rollback masters; touches nothing."""
    st = version_state(production, keep, film)
    return {f: {'kept': st['kept'][f], 'superseded': st['superseded'][f], 'roles': {r['version']: r['role'] for r in rows}}
            for f, rows in st['roles'].items()}


# ---- plan, guard, hold, purge: the only code that moves or deletes ----

def guard(production):
    """Refusals that apply to anything that moves files. A lease is refused unless it is mine, free or stale; an
    unreadable lease, a failed check and an unusable volume are refusals too."""
    problems = []
    try:
        import production_roots
        problems += production_roots.guard(str(production))
    except Exception as e:
        problems.append('production root check failed: %s' % e)
    try:
        import session
        path = session.lease_path(production)
        if os.path.lexists(path) and session.load(path) is None:
            problems.append('the project lease file is unreadable: not moving anything')
        else:
            state, lease = session.lease_state(path, session.environment())
            if state not in ('mine', 'free', 'stale'):
                problems.append('another session holds this project lease (%s): %s' % (state, session.describe((lease or {}).get('holder'))))
    except Exception as e:
        problems.append('the lease could not be checked (%s: %s)' % (type(e).__name__, e))
    return problems


def make_plan(production, keep=2, film=None, now=None, also_scan=()):
    """A hold plan from the engine's candidates, with a hash and a signature per file and the masters it relies on."""
    root = Path(production).resolve(strict=True)
    try:
        rep = retention_report(root, keep, film, now, also_scan)
    except ValueError as e:
        raise Refused(str(e))
    hold = []
    for c in rep['candidates']:
        p = root / c['path']
        st = os.lstat(p)
        hold.append(dict(c, path=c['path'], bytes=st.st_size, mtime_ns=st.st_mtime_ns, sha256=digest_file(p),
                         film=c.get('film'), version=c.get('version')))
    return dict(plan_id=time.strftime('%Y%m%dT%H%M%S-') + uuid.uuid4().hex[:8], project=str(root), keep=keep, film=film,
                at=time.strftime('%Y-%m-%dT%H:%M:%S'), hold=hold, bytes=sum(h['bytes'] for h in hold),
                masters=rep.get('masters', []), protected=rep.get('protected', {}),
                versions=rep.get('versions', {}), blockers=rep['dependency_blockers'],
                archive_root=rep.get('archive_root'))


def _plans_dir(root):
    return Path(root) / PLANS


def write_plan(plan):
    d = _plans_dir(plan['project'])
    if d.is_symlink() or d.parent.is_symlink():
        raise Refused('the plans folder is a symlink')
    d.mkdir(parents=True, exist_ok=True)
    path = d / (plan['plan_id'] + '.json')
    tmp = path.with_name(path.name + '.part')
    tmp.write_text(json.dumps(plan, indent=1))
    os.replace(tmp, path)
    return path


def load_plan(production, plan_id):
    """A plan previously written by `make_plan` + `write_plan` for THIS production, by id only (never an arbitrary path)."""
    root = Path(production).resolve(strict=True)
    if not isinstance(plan_id, str) or not plan_id or '/' in plan_id or plan_id.startswith('.'):
        raise Refused('a retention plan id is required (the id printed by `retention.py plan`)')
    path = _plans_dir(root) / (plan_id + '.json')
    if path.is_symlink() or not path.is_file():
        raise Refused('no retention plan %s for %s: run `retention.py plan` first' % (plan_id, root.name))
    plan = json.loads(path.read_text())
    if plan.get('plan_id') != plan_id or os.path.realpath(plan.get('project', '')) != str(root):
        raise Refused('plan %s does not belong to this production' % plan_id)
    return plan, path


def apply_hold(production, plan_id, yes=False, now=None, also_scan=()):
    """Move a written plan's files to the holding folder. Everything is re-derived first: each file must still be a
    candidate of the engine now, unchanged since the plan. Reversible with restore()."""
    if not yes:
        raise Refused('pass --yes to move the files; nothing moved')
    import cleanup
    root = Path(production).resolve(strict=True)
    plan, path = load_plan(root, plan_id)
    if problems := guard(root):
        raise Refused('; '.join(problems))
    with cleanup.versions_locked(root):
        fresh = {cleanup.fold(c['path']): c for c in retention_report(root, plan.get('keep', 2), plan.get('film'), now,
                                                                       also_scan)['candidates']}
        holding = root / HOLDING
        if holding.is_symlink() or (holding.parent.is_symlink()):
            raise Refused('the holding folder is a symlink')
        paths, meta = [], {}
        for h in plan['hold']:
            p = root / h['path']
            if p.is_symlink() or not p.is_file():
                raise Refused('%s changed since the plan: make a new plan' % h['path'])
            st = os.lstat(p)
            if st.st_size != h['bytes'] or st.st_mtime_ns != h['mtime_ns']:
                raise Refused('%s changed since the plan: make a new plan' % h['path'])
            if cleanup.fold(h['path']) not in fresh:
                raise Refused('%s is no longer a retention candidate (a version was approved or kept, or it is referenced): '
                              'make a new plan' % h['path'])
            if not os.path.realpath(p).startswith(os.path.realpath(root) + os.sep):
                raise Refused('%s resolves outside the production' % h['path'])
            paths.append(p)
            meta[str(Path(os.path.abspath(p)))] = dict(plan_id=plan_id, sha256=h['sha256'], version=h.get('version'),
                                                       film=h.get('film'), source=h.get('source'))
        hold(paths, holding, meta)
        plan['applied'] = time.strftime('%Y-%m-%dT%H:%M:%S')
        write_plan(plan)
        return dict(held=len(paths), bytes=sum(h['bytes'] for h in plan['hold']), holding=str(holding), plan_id=plan_id)


def held_entries(production):
    """Manifest entries currently in the retention store (what `purge --plan` can still delete, per plan id)."""
    root = Path(production).resolve(strict=True)
    manifest = root / HOLDING / 'manifest.json'
    try:
        return _settle(root / HOLDING, json.loads(manifest.read_text())) if manifest.is_file() else []
    except (OSError, ValueError):
        return []


def restore_held(production):
    """Put held files back (the one recovery path), refusing any manifest entry that points outside the production."""
    root = Path(production).resolve(strict=True)
    return restore(root / HOLDING, within=root)


def _device(path):
    return os.stat(path).st_dev


def purge(production, plan_id, archive_root=None, yes=False, device_of=_device, now=None, also_scan=()):
    """Delete held files of one applied plan, but only those an independent copy holds identically.

    Before anything is deleted: the plan and its application are on record; the lease and volume guards pass; the
    archive is a real folder (not a symlink) outside the production; a validated current version exists and every
    current and rollback master of the plan exists and still matches its recorded sha256. Per file: nothing is
    deleted if a kept version, the delivery package or a saved Premiere project names it now, if the held entry or any
    part of the archive path below the archive root is a symlink, if the copy is on the production's device or inside
    the production or the same file, or if the copy's sha256 differs from the held file's (and from the hash recorded
    at hold time)."""
    import cleanup
    import storage
    root = Path(production).resolve(strict=True)
    archive_root = Path(archive_root) if archive_root else configured_archive(root)
    if archive_root is None:
        raise Refused('no archive root: name one with --archive-root or configure an archive-role storage root')
    if not yes:
        raise Refused('pass --yes to delete; nothing deleted')
    plan, _ = load_plan(root, plan_id)
    if not plan.get('applied'):
        raise Refused('plan %s was never applied (hold it first); nothing deleted' % plan_id)
    if problems := guard(root):
        raise Refused('; '.join(problems))
    if archive_root.is_symlink() or not archive_root.is_dir():
        raise Refused('archive root %s is not an available folder (a symlink is refused)' % archive_root)
    real_archive, real_root = Path(os.path.realpath(archive_root)), Path(os.path.realpath(root))
    if real_archive == real_root or real_root in real_archive.parents or real_archive in real_root.parents:
        raise Refused('the archive must be outside the production')
    if device_of(real_archive) == device_of(real_root):
        raise Refused('the archive is on the same volume as the production: that is not an independent copy')
    holding = root / HOLDING
    manifest = holding / 'manifest.json'
    if holding.is_symlink() or holding.parent.is_symlink() or not manifest.is_file():
        return dict(deleted=0, kept=0, reason='nothing is held', skipped={})
    with cleanup.versions_locked(root), _locked(holding):
        if problems := guard(root):
            raise Refused('; '.join(problems))
        state = version_state(root, plan.get('keep', 2), None)
        if not any(m['role'] == 'current' for m in state['masters']):
            raise Refused('no verified validated current version: nothing is deleted until the film is recoverable from a '
                          'validated master')
        for m in plan.get('masters') or []:
            mp = Path(m['path'])
            if mp.is_symlink() or not mp.is_file() or digest_file(mp) != m['sha256']:
                raise Refused('the %s master of %s no longer matches its validated sha256 (%s): nothing deleted'
                              % (m['role'], cleanup.vlabel(m['version']), m['path']))
        if problem := delivery_problem(root):
            raise Refused(problem)
        project_references, independent_references, commission_references = set(), set(), set()
        try:
            for prod in (root, *cleanup.other_productions(root, storage.load_policy(), also_scan)):
                if os.path.lexists(prod / '.film-editor' / 'commissions'):   # delegated work (commission.py), read now
                    import commission
                    try:
                        commission_references |= cleanup.commission_reference_keys(prod)
                    except (commission.Refused, KeyError, TypeError) as exc:
                        raise Refused(f'cannot read the commission records of {prod.name} ({exc}): nothing deleted')
                projects = list(cleanup.project_files(prod, include_unverified_projects=True))
                independent = False
                for project in projects:
                    if cleanup.independent_project_artifact(project.relative_to(prod)):
                        # an MLT, Kdenlive or FableCut project: its media inventory, or a refusal if it is unreadable
                        references, parsed, error, _ = cleanup.independent_refs(project)
                        if not parsed:
                            raise Refused('%s: %s' % (cleanup.unknown_independent_dependencies(prod.name), error))
                        independent_references.update(references)
                        independent = independent or cleanup.fold(project.relative_to(prod)) != cleanup.INDEPENDENT_DIR
                        continue
                    if not stat.S_ISREG(project.lstat().st_mode):
                        raise Refused(f'Premiere project {project} is not a regular file: its references are unknown')
                    references, parsed, error = cleanup.project_refs(project)
                    if not parsed:
                        raise Refused(f'cannot read the Premiere project {project} ({error}): its references are unknown')
                    project_references.update(references)
                if (prod == root and not independent
                        and not cleanup.project_classes((p.relative_to(root).as_posix() for p in projects), root)[1]):
                    raise Refused('no main Premiere project found in the production: its references are unknown')
        except (cleanup.Refused, OSError) as exc:
            raise Refused(f'cannot check project dependencies: {exc}') from exc
        kept = kept_keys(root, state, also_scan=also_scan)
        entries = _settle(holding, json.loads(manifest.read_text()))
        deleted, left, skipped = 0, [], {}
        real_holding = os.path.realpath(holding)
        for e in entries:
            why = None
            if e.get('plan_id') != plan_id:
                left.append(e)
                continue
            name = Path(str(e['held'])).name
            held = holding / name
            original = Path(e['original'])
            try:
                rel = original.relative_to(real_root) if original.is_absolute() else None
            except ValueError:
                rel = None
            role = next((r['role'] for r in state['roles'].get(e.get('film') or '*', []) if r['version'] == e.get('version')), None)
            copy = (real_archive / rel) if rel is not None else None
            path_keys = cleanup.keys_of(original) | cleanup.keys_of(held) if rel is not None else set()
            if held.is_symlink() or not held.is_file() or os.path.realpath(held) != os.path.join(real_holding, name):
                why = 'held entry is missing, not a regular file, or a symlink'
            elif rel is None:
                why = 'the recorded original is outside the production'
            elif role != 'superseded':
                why = 'its version is no longer superseded (%s)' % role
            elif project_references & path_keys:
                why = 'a saved Premiere project references it now'
            elif independent_references & path_keys:
                why = 'a saved independent editor project (MLT, Kdenlive or FableCut) references it now'
            elif commission_references & path_keys:
                why = 'a commission (delegated animation work) references it now'
            elif kept.hit(path_keys):
                why = 'a kept version, creative approval or the delivery package names it now'
            elif any(os.path.islink(real_archive.joinpath(*rel.parts[:i + 1])) for i in range(len(rel.parts))):
                why = 'a symlink on the archive path'
            elif not copy.is_file() or copy.is_symlink():
                why = 'no archive copy'
            elif not str(Path(os.path.realpath(copy))).startswith(str(real_archive) + os.sep) or \
                    real_root in Path(os.path.realpath(copy)).parents:
                why = 'the archive copy resolves outside the archive or inside the production'
            elif device_of(copy) == device_of(real_root):
                why = 'the archive copy is on the production volume'
            elif os.path.samefile(copy, held):
                why = 'the archive copy is the held file itself'
            elif copy.stat().st_size != held.stat().st_size:
                why = 'the archive copy differs in size'
            else:
                digest = digest_file(held)
                if e.get('sha256') and digest != e['sha256']:
                    why = 'the held file changed since it was held'
                elif digest_file(copy) != digest:
                    why = 'the archive copy differs in content'
            if why:
                skipped[str(rel) if rel is not None else name] = why
                left.append(e)
                continue
            held.unlink()
            deleted += 1
            _write_manifest(manifest, left + entries[entries.index(e) + 1:])
        _write_manifest(manifest, left)
        return dict(deleted=deleted, kept=len(skipped), skipped=skipped,
                    reason='kept files have no verified independent copy or are protected now' if skipped else '')


def retention_plan(production, keep=2):
    """List candidate paths for callers that pass them to hold."""
    root = Path(production).resolve(strict=True)
    return [dict(row, path=str(root / row['path'])) for row in retention_report(root, keep)['candidates']]


def publish_output(src, out):
    """Move a finished file without replacing an existing destination, including on exFAT."""
    try:
        os.link(src, out)
    except OSError as e:
        if e.errno == errno.EXDEV and os.stat(src).st_dev != Path(out).parent.stat().st_dev:
            with tempfile.TemporaryDirectory(prefix='.publish-', dir=Path(out).parent) as scratch:
                staged = Path(scratch) / 'complete'
                with open(src, 'rb') as source, staged.open('xb') as target:
                    shutil.copyfileobj(source, target, MiB)
                    target.flush()
                    os.fsync(target.fileno())
                publish_output(staged, out)
        elif e.errno in (errno.EXDEV, errno.ENOTSUP, errno.EPERM, errno.ENOSYS):
            try:
                rename_exclusive(src, out)
            except OSError as r:
                if r.errno not in (errno.ENOTSUP, errno.EINVAL, errno.ENOSYS, errno.EPERM):
                    raise
                _copy_exclusive(src, out)    # exFAT refuses the no-replace rename too: copy, verify, then remove
            return
        else:
            raise
    os.unlink(src)


def _copy_exclusive(src, out):
    """Exclusive-create copy (never replaces OUT), checked by size and SHA-256 before the source is removed."""
    try:
        with open(src, 'rb') as source, open(out, 'xb') as target:
            shutil.copyfileobj(source, target, MiB)
            target.flush()
            os.fsync(target.fileno())
        if os.stat(out).st_size != os.stat(src).st_size or _sha_stream(out) != _sha_stream(src):
            raise OSError(errno.EIO, 'copy does not match its source', os.fspath(out))
    except FileExistsError:
        raise
    except BaseException:
        with contextlib.suppress(OSError):
            if Path(out).exists() and os.stat(out).st_ino != os.stat(src).st_ino:
                os.unlink(out)
        raise
    os.unlink(src)


def _sha_stream(f):
    h = hashlib.sha256()
    with open(f, 'rb') as fh:
        for b in iter(lambda: fh.read(MiB), b''):
            h.update(b)
    return h.hexdigest()


def rename_exclusive(src, out):
    """Use the OS's no-replace rename when a filesystem has no hard links."""
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == 'darwin' and hasattr(libc, 'renamex_np'):
        result = libc.renamex_np(os.fsencode(src), os.fsencode(out), 4)  # RENAME_EXCL
    elif sys.platform.startswith('linux') and hasattr(libc, 'renameat2'):
        result = libc.renameat2(-100, os.fsencode(src), -100, os.fsencode(out), 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise OSError(errno.ENOTSUP, 'exclusive rename is unavailable', os.fspath(out))
    if result != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), os.fspath(out))


@contextlib.contextmanager
def _locked(holding):
    """Exclusive lock on a holding folder's manifest across hold, restore and purge (no-op if the folder is absent)."""
    import fcntl
    holding = Path(holding)
    if not holding.is_dir():
        yield
        return
    fd = os.open(holding, os.O_RDONLY)          # the folder itself is the lock: no stray file in the store
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _settle(holding, entries):
    """Resolve entries written before their rename (`pending`) after a crash: the file moved (keep the entry), or it
    never did (drop the entry). Anything ambiguous stays pending and blocked."""
    out = []
    for e in entries:
        if e.get('pending'):
            held, orig = Path(holding) / Path(str(e['held'])).name, Path(e['original'])
            if held.is_file() and not os.path.lexists(orig):
                e = {k: v for k, v in e.items() if k != 'pending'}
            elif not os.path.lexists(held) and os.path.lexists(orig):
                continue
        out.append(e)
    return out


def _write_manifest(manifest, entries):
    tmp = manifest.with_name('manifest.json.part')
    tmp.write_text(json.dumps(entries, indent=2) + '\n')
    os.replace(tmp, manifest)


def hold(paths, holding, meta=None):
    """Move files into a manifest-backed holding folder on the same volume. Fully reversible.

    Every path is validated before anything moves. The manifest lists each file (as `pending`) BEFORE its rename and
    is rewritten after it, so a crash never leaves a held file the manifest does not know. A held name is unique, so
    nothing already held is overwritten. The manifest is locked for the whole operation."""
    holding = Path(holding).resolve()
    holding.mkdir(parents=True, exist_ok=True)
    manifest = holding / 'manifest.json'
    todo, seen = [], set()
    for raw in paths:
        p = Path(os.path.abspath(raw))
        if p in seen:
            raise ValueError('Path listed twice: %s' % p)
        seen.add(p)
        if p.is_symlink() or not p.is_file():
            raise ValueError('Only regular files can be held: %s' % p)
        if os.stat(p).st_dev != os.stat(holding).st_dev:
            raise ValueError('Holding folder must be on the same volume as %s' % p)
        if holding in p.parents:
            raise ValueError('File is already inside the holding folder: %s' % p)
        todo.append(p)
    with _locked(holding):
        entries = _settle(holding, json.loads(manifest.read_text())) if manifest.exists() else []
        for p in todo:
            target = holding / ('%s-%s-%s' % (hashlib.sha256(str(p).encode()).hexdigest()[:8], uuid.uuid4().hex[:8], p.name))
            entry = dict((meta or {}).get(str(p), {}), original=str(p), held=target.name, bytes=p.stat().st_size,
                         at=int(time.time()), pending=True)
            entries.append(entry)
            _write_manifest(manifest, entries)
            try:
                os.rename(p, target)
            except BaseException:
                if not os.path.lexists(target):
                    entries.remove(entry)
                    _write_manifest(manifest, entries)
                raise
            entry.pop('pending')
            _write_manifest(manifest, entries)
    return entries


def restore(holding, within=None):
    """Put held files back. Never overwrites; each entry succeeds or stays listed, independently."""
    holding = Path(holding).resolve()
    with _locked(holding):
        return _restore(holding, within)


def _restore(holding, within):
    manifest = holding / 'manifest.json'
    entries = _settle(holding, json.loads(manifest.read_text()))
    _write_manifest(manifest, entries)
    left, done = [], 0
    for e in entries:
        src, dst = holding / Path(str(e['held'])).name, Path(e['original'])
        if not dst.is_absolute() or os.path.lexists(dst) or src.is_symlink() or not src.is_file() or (
                within is not None and not str(os.path.realpath(dst.parent)).startswith(str(Path(within).resolve()) + os.sep)):
            left.append(e)
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.rename(src, dst)
            done += 1
        except OSError:
            left.append(e)
        _write_manifest(manifest, left + entries[entries.index(e) + 1:])
    _write_manifest(manifest, left)
    return {'restored': done, 'blocked': len(left)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('estimate'); p.add_argument('--workload', required=True); p.add_argument('--seconds', type=float, required=True)
    p.add_argument('--size', default='1920x1080'); p.add_argument('--fps', type=float, default=30); p.add_argument('--path', default='.')
    p = sub.add_parser('report'); p.add_argument('production')
    p = sub.add_parser('retention'); p.add_argument('production'); p.add_argument('--keep', type=int, default=2)
    p.add_argument('--report', action='store_true', help='include retained files, digest evidence and blockers')
    sub.add_parser('volumes')
    a = parser.parse_args()
    try:
        if a.cmd == 'estimate':
            w, h = map(int, a.size.split('x'))
            est = estimate(a.workload, a.seconds, w, h, a.fps)
            out = dict(est, required_free_bytes=required_free(est), **check(a.path, est))
        elif a.cmd == 'report':
            out = report(a.production)
        elif a.cmd == 'retention':
            out = (retention_report if a.report else retention_plan)(a.production, a.keep)
        else:
            out = volumes()
    except (ValueError, OSError) as exc:
        parser.exit(2, str(exc) + '\n')
    print(json.dumps(out, indent=2))


if __name__ == '__main__':
    main()
