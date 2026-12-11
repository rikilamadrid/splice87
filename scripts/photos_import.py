#!/usr/bin/env python3
"""Apple Photos ingestion through osxphotos: inspect a selection, import originals byte for byte, verify.

inspect --project ROOT SELECTION: read-only query of the Photos library. Reports counts, the photo/video
    split, total size, and how many originals are cloud-only (what import WOULD download). Downloads nothing.
import  --project ROOT SELECTION: export unedited originals of exactly that selection into the project's
    source folder (default '00 - Source/photos'), downloading iCloud-only originals through Photos. Each file
    is checked against the library's original size, hashed (SHA-256), published without overwriting anything
    and made read-only. Re-running imports only what is missing.
verify  --project ROOT: re-hash every file in the manifest.
inspect --photos-index also reports selected assets already present in the project by name and size, from the
    cached PhotoKit index (photos_verify.py index); read-only.
SELECTION: --from-date / --to-date (ISO 8601; --to-date is exclusive; a date without offset means the capture's
    local calendar time, wherever it was taken), --album (repeatable), optional
    --keyword (repeatable), --only-movies / --only-photos, --library PATH. A date window or an album is required.
Exit 0 complete; 1 blocked/invalid/verification failed; 2 imported with unresolved assets.
osxphotos is optional and never installed here (FILM_EDITOR_OSXPHOTOS may point at a binary). macOS only.
Manifest: ROOT/.film-editor/ingest/photos-manifest.json. Originals in Photos are never modified.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exclusive_publish  # noqa: E402

INSTALL = ('missing dependency: osxphotos. Apple Photos import needs osxphotos on macOS, which this skill never '
           'installs. If you want it: `uv tool install osxphotos` or `python3 -m pip install --user osxphotos` '
           '(https://github.com/RhetTbull/osxphotos), or set FILM_EDITOR_OSXPHOTOS to its path.')
MANIFEST = '.film-editor/ingest/photos-manifest.json'
SIDECARS = {'.json', '.xmp', '.aae'}
STAGING_PREFIX = 'photos-staging-'
STAGING_MARKER = '.film-editor-photos-staging'
STAGING_NAME = re.compile(r'^photos-staging-[A-Za-z0-9_]{8}$')
STALE_STAGING_SECONDS = 6 * 3600
DUPLICATE_SUFFIX = re.compile(r' \(\d+\)$')
RUN = subprocess.run  # injectable: tests replace it with a fake osxphotos


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for data in iter(lambda: f.read(1024 * 1024), b''):
            h.update(data)
    return h.hexdigest()


def atomic_json(path, doc):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.checkpoint-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def safe_output(root, relative):
    """Reject absolute paths, '..' and symlinks anywhere between the project root and the output."""
    path = root / relative
    if not path.resolve().is_relative_to(root):
        raise ValueError(f'output escapes project (path or symlink): {relative}')
    current = path
    while current != root:
        if current.is_symlink():
            raise ValueError(f'symlink output is not accepted: {relative}')
        current = current.parent
    return path


def find_osxphotos():
    env = os.environ.get('FILM_EDITOR_OSXPHOTOS')
    if env:
        return env if os.path.isfile(env) and os.access(env, os.X_OK) else None
    return shutil.which('osxphotos')


def need_osxphotos():
    exe = find_osxphotos()
    if not exe:
        raise ValueError(INSTALL)
    return exe


def call(cmd, timeout=None, **kw):
    p = RUN([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout, **kw)
    if p.returncode:
        tail = (p.stderr or p.stdout or '').strip().splitlines()[-3:]
        raise ValueError(f'osxphotos failed (exit {p.returncode}): {" | ".join(tail)}')
    return p.stdout or ''


def json_list(text):
    """osxphotos may print an update notice before its JSON; decode from the first '['."""
    start = text.find('[')
    if start < 0:
        raise ValueError('osxphotos returned no JSON list')
    value, _ = json.JSONDecoder().raw_decode(text[start:])
    if not isinstance(value, list):
        raise ValueError('osxphotos returned JSON that is not a list')
    return value


def tool_version(exe):
    try:
        m = re.search(r'version\s+([0-9][\w.]*)', call([exe, '--version'], timeout=60))
        return m.group(1) if m else None
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None


def bound(text, name):
    try:
        return dt.datetime.fromisoformat(text) if text else None
    except ValueError:
        raise ValueError(f'{name} must be ISO 8601, e.g. 2025-06-01 or 2025-06-01T09:00:00-07:00') from None


# osxphotos reads a naive bound as this Mac's local time; the guard below reads it as the capture's own wall
# clock (a trip abroad keeps its calendar days). Widening a naive bound by the largest possible offset gap
# (UTC+14 vs UTC-12) lets osxphotos return every candidate; the guard then keeps exactly the window.
PAD = dt.timedelta(hours=26)


def in_window(date_text, start, end):
    """Second, local guard on the library's own date filter: nothing outside the window is imported.
    A naive bound is compared with the capture's local wall-clock time; an aware bound with the instant."""
    if not (start or end):
        return True
    try:
        when = dt.datetime.fromisoformat(str(date_text))
    except ValueError:
        return False
    for b, ok in ((start, lambda w, b: w >= b), (end, lambda w, b: w < b)):
        if b is None:
            continue
        w = when if (b.tzinfo is None) == (when.tzinfo is None) else (
            when.replace(tzinfo=None) if b.tzinfo is None else when.replace(tzinfo=b.tzinfo))
        if not ok(w, b):
            return False
    return True


def selection_args(sel):
    args = []
    if sel.get('library'):
        args += ['--library', sel['library']]
    if sel.get('from_date'):
        args += ['--from-date', sel['from_date']]
    if sel.get('to_date'):
        args += ['--to-date', sel['to_date']]
    for a in sel.get('albums') or []:
        args += ['--album', a]
    for k in sel.get('keywords') or []:
        args += ['--keyword', k]
    if sel.get('media') == 'videos':
        args.append('--only-movies')
    elif sel.get('media') == 'photos':
        args.append('--only-photos')
    return args


def cloud_only(asset):
    return not asset.get('path') or bool(asset.get('ismissing'))


def summary(a):
    return {'uuid': a['uuid'], 'original_filename': a.get('original_filename') or a.get('filename'),
            'capture_date': a.get('date'), 'media_type': 'video' if a.get('ismovie') else 'photo',
            'library_bytes': a.get('original_filesize'), 'live_photo': bool(a.get('live_photo')),
            'cloud': {'cloud_only': cloud_only(a), 'iscloudasset': a.get('iscloudasset'), 'incloud': a.get('incloud')}}


def query(exe, sel):
    start, end = bound(sel.get('from_date'), '--from-date'), bound(sel.get('to_date'), '--to-date')
    if not (start or end or sel.get('albums')):
        raise ValueError('choose a date window (--from-date/--to-date) or an --album; '
                         'an unbounded selection would pull in the whole library')
    if start and end and (start.tzinfo is None) == (end.tzinfo is None) and end <= start:
        raise ValueError('--to-date must be after --from-date (it is exclusive)')
    wide = dict(sel)
    if start and start.tzinfo is None:
        wide['from_date'] = (start - PAD).isoformat()
    if end and end.tzinfo is None:
        wide['to_date'] = (end + PAD).isoformat()
    rows = json_list(call([exe, 'query', *selection_args(wide), '--json'], timeout=1800))
    kept, outside, seen = [], [], set()
    for r in rows:
        if not isinstance(r, dict) or not r.get('uuid') or r['uuid'] in seen or r.get('intrash'):
            continue
        seen.add(r['uuid'])
        (kept if in_window(r.get('date'), start, end) else outside).append(r)
    return kept, outside


def load_manifest(root):
    location = safe_output(root, MANIFEST)
    if not location.exists():
        return location, {'schema_version': 1, 'source_kind': 'apple-photos', 'assets': [], 'selections': [],
                          'unresolved_assets': [], 'stats': {}}
    doc = json.loads(location.read_text())
    if doc.get('schema_version') != 1:
        raise ValueError('unsupported existing photos manifest schema')
    return location, doc


def check_existing(root, entry):
    """True if every recorded file is intact; raises rather than ever re-exporting over a changed original."""
    for f in [entry, *entry.get('companions', [])]:
        path = safe_output(root, f['local_path'])
        if not path.is_file() or path.stat().st_size != f['bytes'] or digest(path) != f['sha256']:
            raise ValueError(f'existing original missing or changed; refusing overwrite: {f["local_path"]}')
    return True


def present_in_project(root, assets, max_age_hours=24.0):
    """Read-only: which selected assets already have a file in the project with the same name and size, using the
    cached PhotoKit index (photos_verify.py index) when it is fresh. It never queries Photos itself."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import photos_lib as PL
    doc, stale = PL.load_index(max_age_hours)
    if doc is None or stale:
        return {'status': 'no-index' if doc is None else 'stale', 'reasons': stale,
                'note': 'run `photos_verify.py index --refresh` to compare the selection with the project'}
    resources = PL.by_asset(doc['resources'])
    local = {}
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d != '.film-editor' and not d.startswith('.')]
        for n in names:
            p = Path(folder) / n
            if not p.is_symlink():
                local.setdefault((n.casefold(), p.stat().st_size), p.relative_to(root).as_posix())
    hits = []
    for a in assets:
        rows = resources.get(a['uuid']) or [{'name': a.get('original_filename') or '', 'size': a.get('original_filesize')}]
        found = sorted({local[(r['name'].casefold(), r['size'])] for r in rows
                        if r.get('size') and (r['name'].casefold(), r['size']) in local})
        if found:
            hits.append({'uuid': a['uuid'], 'paths': found})
    return {'status': 'fresh', 'count': len(hits), 'assets': hits, 'index_created_at': doc['created_at'],
            'note': 'name and size only (not a hash); `photos_verify.py verify` confirms byte identity'}


def inspect(root, sel, exe=None, use_index=False):
    exe = exe or need_osxphotos()
    assets, outside = query(exe, sel)
    _, manifest = load_manifest(root)
    done = {a['uuid'] for a in manifest['assets']}
    todo = [a for a in assets if a['uuid'] not in done]
    usage = shutil.disk_usage(root)
    reserve = max(1024 ** 3, usage.total // 20)
    need_bytes = sum(int(a.get('original_filesize') or 0) for a in todo)
    report = {'checked_at': now(), 'status': 'ready', 'tool': {'osxphotos': tool_version(exe)},
              'selection': sel, 'errors': [],
              'counts': {'assets': len(assets), 'photos': sum(not a.get('ismovie') for a in assets),
                         'videos': sum(bool(a.get('ismovie')) for a in assets),
                         'live_photos': sum(bool(a.get('live_photo')) for a in assets),
                         'already_imported': len(assets) - len(todo), 'to_import': len(todo),
                         'excluded_outside_window': len(outside)},
              'bytes': {'total': sum(int(a.get('original_filesize') or 0) for a in assets), 'to_import': need_bytes},
              'cloud_only': {'count': sum(cloud_only(a) for a in assets),
                             'bytes': sum(int(a.get('original_filesize') or 0) for a in assets if cloud_only(a))},
              'would_download': {'count': sum(cloud_only(a) for a in todo),
                                 'bytes': sum(int(a.get('original_filesize') or 0) for a in todo if cloud_only(a))},
              'storage': {'free_bytes': usage.free, 'reserve_bytes': reserve,
                          'required_bytes_lower_bound': need_bytes},
              'assets': [summary(a) for a in assets],
              'excluded_outside_window': [{'uuid': a['uuid'], 'capture_date': a.get('date')} for a in outside]}
    if use_index:
        report['present_in_project'] = present_in_project(root, assets)
    if not assets:
        report['errors'].append('The selection matched no assets in the Photos library; nothing to import.')
    if any(a.get('original_filesize') is None for a in todo):
        report['errors'].append('The library did not report original sizes; byte-identity cannot be verified.')
    if usage.free - need_bytes < reserve:
        report['errors'].append('Insufficient disk space including the safety reserve; nothing exported.')
    if report['errors']:
        report['status'] = 'blocked'
    return report, assets


def target_name(root, dest, name, uuid, sha, owned):
    """Original filename when free; a uuid-suffixed name on a clash. Never an existing different file."""
    p = Path(name)
    for candidate in (name, f'{p.stem}_{uuid[:8]}{p.suffix}'):
        path = safe_output(root, f'{dest}/{candidate}')
        if not path.exists() and not path.is_symlink():
            return path, False
        if path.is_file() and str(path.relative_to(root)) not in owned and digest(path) == sha:
            return path, True  # an identical earlier copy (e.g. an interrupted run) is adopted, not rewritten
    raise ValueError(f'{name}: destination names are taken by different files; refusing overwrite')


def clean_stale_staging(ingest_dir):
    """Remove staging folders a killed import left behind: only real directories whose name matches the
    pattern AND that hold this tool's marker file. Anything else in the folder is left alone."""
    removed = []
    for path in sorted(ingest_dir.glob(STAGING_PREFIX + '*')):
        marker = path / STAGING_MARKER
        if (STAGING_NAME.match(path.name) and path.is_dir() and not path.is_symlink()
                and marker.is_file() and not marker.is_symlink()
                and time.time() - marker.stat().st_mtime > STALE_STAGING_SECONDS):   # never a concurrent run's folder
            shutil.rmtree(path, ignore_errors=True)
            removed.append(path.name)
    return removed


def stable_name(staged, original_filename):
    """osxphotos renames a duplicate to 'IMG_0001 (1).JPG'; use the deterministic 'IMG_0001_<uuid8>.JPG' instead."""
    stem = staged.stem
    if DUPLICATE_SUFFIX.search(stem) and not DUPLICATE_SUFFIX.search(Path(original_filename or '').stem):
        return DUPLICATE_SUFFIX.sub('', stem) + staged.suffix
    return staged.name


def publish(root, dest, staged, uuid, owned, original_filename=None):
    sha, size = digest(staged), staged.stat().st_size
    name = stable_name(staged, original_filename)
    if name != staged.name:  # duplicate rename: the uuid-suffixed name is the first choice, not just the fallback
        p = Path(name)
        name = f'{p.stem}_{uuid[:8]}{p.suffix}'
    path, adopted = target_name(root, dest, name, uuid, sha, owned)
    if not adopted:
        try:
            os.link(staged, path)  # exclusive: fails rather than replace anything
        except FileExistsError:
            raise
        except OSError:  # volumes without hard links, including exFAT: never a partial file under the final name
            exclusive_publish.publish_copy(staged, path)
            if digest(path) != sha:
                path.unlink()
                raise ValueError(f'copy of {staged.name} does not match the exported file')
    path.chmod(0o444)
    owned.add(str(path.relative_to(root)))
    return {'local_path': str(path.relative_to(root)), 'bytes': size, 'sha256': sha}


def report_rows(path, assets):
    rows = json.loads(path.read_text()) if path.is_file() else []
    by_uuid = {}
    stems = {}
    for a in assets:
        stems.setdefault(Path(a.get('original_filename') or a.get('filename') or '').stem.lower(), []).append(a['uuid'])
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict) or not r.get('filename'):
            continue
        uuid = r.get('uuid')
        if not uuid:  # older osxphotos: fall back to an unambiguous original-filename match only
            match = stems.get(re.sub(r' \(\d+\)$', '', Path(r['filename']).stem).lower(), [])
            uuid = match[0] if len(match) == 1 else None
        if uuid:
            by_uuid.setdefault(uuid, []).append(r)
    return by_uuid


def ingest(root, sel, dest='00 - Source/photos', skip_live=False, exe=None):
    exe = exe or need_osxphotos()
    report, assets = inspect(root, sel, exe)
    ingest_dir = safe_output(root, '.film-editor/ingest')
    atomic_json(ingest_dir / 'photos-inspection.json', report)
    clean_stale_staging(ingest_dir)
    location, manifest = load_manifest(root)
    manifest['selections'].append({'at': now(), 'selection': sel, 'osxphotos': report['tool']['osxphotos'],
                                   'assets': report['counts']['assets']})
    if report['status'] != 'ready' and not (report['counts']['assets'] and not report['counts']['to_import']):
        manifest.update(import_status='blocked', import_errors=report['errors'], updated_at=now())
        atomic_json(location, manifest)
        return manifest, 1
    known = {a['uuid']: a for a in manifest['assets']}
    for uuid in {a['uuid'] for a in assets} & set(known):
        check_existing(root, known[uuid])
    todo = [a for a in assets if a['uuid'] not in known]
    unresolved = []
    if todo:
        safe_output(root, dest).mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=ingest_dir))
        try:
            (staging / STAGING_MARKER).write_text('created by photos_import.py; safe to delete\n')
            uuids = staging / 'uuids.txt'
            uuids.write_text(''.join(a['uuid'] + '\n' for a in todo))
            out = staging / 'export'
            out.mkdir()
            cmd = [exe, 'export', out, '--uuid-from-file', uuids, '--skip-edited', '--download-missing',
                   '--use-photokit', '--sidecar', 'json', '--report', staging / 'report.json', '--no-progress']
            if sel.get('library'):
                cmd += ['--library', sel['library']]
            if skip_live:
                cmd.append('--skip-live')
            print(f'Exporting {len(todo)} originals ({sum(int(a.get("original_filesize") or 0) for a in todo) / 1e9:.2f} GB, '
                  f'{sum(cloud_only(a) for a in todo)} from iCloud); this can take several minutes.', file=sys.stderr)
            try:
                call(cmd)
            except ValueError as e:  # partial exports are still verified and kept; the rest stays unresolved
                unresolved.append({'reason': str(e)})
            rows = report_rows(staging / 'report.json', todo)
            owned = {f['local_path'] for a in manifest['assets'] for f in [a, *a.get('companions', [])]}
            for asset in todo:
                files = [Path(r['filename']) for r in rows.get(asset['uuid'], [])
                         if Path(r['filename']).suffix.lower() not in SIDECARS]
                files = [f for f in dict.fromkeys(files) if f.is_file() and f.resolve().is_relative_to(out.resolve())]
                base = summary(asset)
                expected = asset.get('original_filesize')
                original = base['original_filename']
                named = [f for f in files if stable_name(f, original).casefold() == (original or '').casefold()]
                compatible = named or [f for f in files if f.suffix.casefold() == Path(original or '').suffix.casefold()]
                candidates = [f for f in compatible if f.stat().st_size == expected]
                if len(candidates) != 1:
                    if not files:
                        reason = 'not exported (iCloud download failed or the original is unavailable)'
                    elif not candidates:
                        reason = f'size differs from the library original ({expected} bytes); not imported'
                    else:
                        reason = 'multiple exported files have the original byte count and no unique original filename'
                    unresolved.append({'uuid': asset['uuid'], 'original_filename': base['original_filename'],
                                       'reason': reason})
                    continue
                primary = candidates[0]
                try:
                    entry = dict(base, **publish(root, dest, primary, asset['uuid'], owned, original),
                                 size_verified=True, downloaded_from_icloud=base['cloud']['cloud_only'],
                                 imported_at=now(), source_kind='apple-photos', companions=[])
                    for f in files:
                        if f != primary:  # live-photo video or RAW pair: hashed, but the library gives no size
                            entry['companions'].append(dict(publish(root, dest, f, asset['uuid'], owned, original),
                                                            size_verified=False))
                except (OSError, ValueError) as e:  # only this asset stays unresolved
                    unresolved.append({'uuid': asset['uuid'], 'original_filename': original, 'reason': str(e)})
                    continue
                sidecar = None
                for cand in (primary.with_name(primary.name + '.json'), primary.with_suffix('.json')):
                    if cand.is_file():
                        side = safe_output(root, f'.film-editor/ingest/sidecars/{asset["uuid"]}.json')
                        side.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(cand, side)
                        sidecar = str(side.relative_to(root))
                        break
                entry['sidecar_path'] = sidecar
                entry['provenance'] = {'selection': 'osxphotos metadata', 'retrieval': 'osxphotos PhotoKit export',
                                       'identity': 'library UUID, original filename and original byte count' if named
                                       else 'one export row for this UUID matched the original byte count',
                                       'local_integrity': 'SHA-256 of published bytes'}
                manifest['assets'].append(entry)
                known[asset['uuid']] = entry
                manifest['updated_at'] = now()
                atomic_json(location, manifest)  # checkpoint after each published asset
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    current = {a['uuid'] for a in assets}
    manifest['unresolved_assets'] = unresolved + [u for u in manifest['unresolved_assets']
                                                  if u.get('uuid') and u['uuid'] not in current]
    manifest['stats'] = {'assets': len(manifest['assets']),
                         'videos': sum(a['media_type'] == 'video' for a in manifest['assets']),
                         'photos': sum(a['media_type'] == 'photo' for a in manifest['assets']),
                         'bytes': sum(a['bytes'] + sum(c['bytes'] for c in a.get('companions', []))
                                      for a in manifest['assets']),
                         'downloaded_from_icloud': sum(bool(a.get('downloaded_from_icloud')) for a in manifest['assets']),
                         'unresolved_assets': len(manifest['unresolved_assets'])}
    manifest['import_status'] = 'complete_with_unresolved' if unresolved else 'complete'
    manifest.pop('import_errors', None)
    manifest['updated_at'] = now()
    atomic_json(location, manifest)
    return manifest, 2 if unresolved else 0


def verify(root):
    location = safe_output(root, MANIFEST)
    if not location.is_file():
        raise ValueError('no photos manifest in this project; run import first')
    _, manifest = load_manifest(root)
    result = {'checked_at': now(), 'files': 0, 'ok': 0, 'problems': []}
    for a in manifest['assets']:
        for f in [a, *a.get('companions', [])]:
            result['files'] += 1
            path = safe_output(root, f['local_path'])
            if not path.is_file():
                problem = 'missing'
            elif path.stat().st_size != f['bytes'] or digest(path) != f['sha256']:
                problem = 'changed'
            else:
                result['ok'] += 1
                if path.stat().st_mode & 0o222:
                    result['problems'].append({'uuid': a['uuid'], 'local_path': f['local_path'],
                                               'problem': 'writable (expected read-only)', 'severity': 'warning'})
                continue
            result['problems'].append({'uuid': a['uuid'], 'local_path': f['local_path'], 'problem': problem,
                                       'severity': 'error'})
    result['status'] = 'failed' if any(p['severity'] == 'error' for p in result['problems']) else 'verified'
    return result, 1 if result['status'] == 'failed' else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=['inspect', 'import', 'verify'])
    parser.add_argument('--project', required=True, type=Path)
    parser.add_argument('--from-date')
    parser.add_argument('--to-date', help='exclusive upper bound')
    parser.add_argument('--album', action='append', default=[])
    parser.add_argument('--keyword', action='append', default=[])
    media = parser.add_mutually_exclusive_group()
    media.add_argument('--only-movies', action='store_true')
    media.add_argument('--only-photos', action='store_true')
    parser.add_argument('--library', help='Photos library path (default: the system library)')
    parser.add_argument('--dest', default='00 - Source/photos', help='source folder relative to the project root')
    parser.add_argument('--skip-live', action='store_true', help='do not export the video part of Live Photos')
    parser.add_argument('--photos-index', action='store_true',
                        help='inspect: also report selected assets already in the project by name and size '
                             '(uses the cached PhotoKit index from photos_verify.py; read-only)')
    args = parser.parse_args(argv)
    root = args.project.expanduser().resolve()
    if not root.is_dir():
        parser.error('project root must already be a directory')
    sel = {'from_date': args.from_date, 'to_date': args.to_date, 'albums': args.album, 'keywords': args.keyword,
           'media': 'videos' if args.only_movies else 'photos' if args.only_photos else 'all',
           'library': args.library}
    lock = None
    try:
        out = safe_output(root, '.film-editor/ingest')
        out.mkdir(parents=True, exist_ok=True)
        import fcntl
        lock = safe_output(root, '.film-editor/ingest/.photos.lock').open('a')
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.command == 'verify':
            result, code = verify(root)
        elif args.command == 'inspect':
            result, _ = inspect(root, sel, use_index=args.photos_index)
            atomic_json(out / 'photos-inspection.json', result)
            code = 0 if result['status'] == 'ready' else 1
        else:
            result, code = ingest(root, sel, args.dest.strip('/'), args.skip_live)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return code
    except BlockingIOError:
        print('BLOCKED: another photos import holds this project', file=sys.stderr)
        return 1
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        print(f'BLOCKED: {e}', file=sys.stderr)
        return 1
    finally:
        if lock:
            lock.close()


if __name__ == '__main__':
    sys.exit(main())
