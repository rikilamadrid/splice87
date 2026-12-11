#!/usr/bin/env python3
"""Offline, resumable Google Takeout film ingestion. Originals are copied byte for byte.

inspect TAKEOUT --project ROOT: validate every ZIP (paths, CRCs, sizes), without extracting.
Ingestion: TAKEOUT --project ROOT [--thumbnails]: inspect first, then hash/deduplicate, probe,
    reconcile JSON/CSV metadata, and atomically checkpoint a local archive manifest.
Exit 0 complete; 1 blocked/invalid; 2 imported with unresolved media or metadata.
No account, network, Premiere, transcoding or uploads. Needs ffprobe for import;
--thumbnails also needs ffmpeg. Metadata variants that cannot be matched stay unresolved.
"""
import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exclusive_publish  # noqa: E402
import storage  # noqa: E402

MEDIA = {'.mp4', '.mov', '.m4v', '.mkv', '.webm', '.avi', '.mpg', '.mpeg', '.3gp', '.mts', '.m2ts', '.wmv', '.flv'}
MAX_METADATA = 32 * 1024 * 1024
VIDEO_ID = re.compile(r'^[A-Za-z0-9_-]{11}$')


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
    """Reject symlink escapes in existing output ancestors, including partial resumes."""
    path = root / relative
    if not path.resolve().is_relative_to(root):
        raise ValueError(f'output escapes project through a symlink: {relative}')
    current = path
    while current != root:
        if current.is_symlink():
            raise ValueError(f'symlink output is not accepted: {relative}')
        current = current.parent
    return path


def check_member(info):
    name = info.filename
    p = PurePosixPath(name)
    mode = (info.external_attr >> 16) & 0xffff
    if ('\\' in name or '\x00' in name or p.is_absolute() or '..' in p.parts
            or re.match(r'^[A-Za-z]:', name) or any(ord(c) < 32 for c in name)):
        raise ValueError(f'unsafe ZIP member path: {name!r}')
    if stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)):
        raise ValueError(f'non-regular ZIP member: {name!r}')
    if info.flag_bits & 1:
        raise ValueError(f'encrypted ZIP member: {name!r}')
    if info.file_size > max(1, info.compress_size) * 10000:
        raise ValueError(f'excessive compression ratio: {name!r}')


def inspect(source, root):
    source = Path(source).expanduser().resolve()
    archives = [source] if source.is_file() and source.suffix.lower() == '.zip' else sorted(
        p for p in source.rglob('*') if p.is_file() and p.suffix.lower() == '.zip') if source.is_dir() else []
    usage = shutil.disk_usage(root)
    report = {'checked_at': now(), 'input': str(source), 'status': 'ready', 'archives': [], 'errors': [],
              'storage': {'free_bytes': usage.free, 'total_bytes': usage.total,
                          'reserve_bytes': max(1024 ** 3, usage.total // 20)},
              'compressed_bytes': 0, 'uncompressed_bytes': 0, 'media_bytes': 0, 'media_members': 0}
    if not archives:
        report['status'] = 'blocked'
        report['errors'].append('No ZIP files found. Place Google Takeout ZIPs in the input folder, then retry.')
    for path in archives:
        item = {'path': str(path), 'name': path.name, 'bytes': path.stat().st_size, 'members': [], 'integrity': 'failed',
                'mtime_ns': path.stat().st_mtime_ns}
        report['compressed_bytes'] += item['bytes']
        try:
            with zipfile.ZipFile(path) as z:
                infos = z.infolist()
                if len(infos) > 1000000:
                    raise ValueError('too many ZIP members')
                names = set()
                for info in infos:
                    check_member(info)
                    if info.filename in names:
                        raise ValueError(f'duplicate ZIP member name: {info.filename}')
                    names.add(info.filename)
                    item['members'].append({'name': info.filename, 'bytes': info.file_size,
                                            'crc32': f'{info.CRC:08x}', 'directory': info.is_dir()})
                    report['uncompressed_bytes'] += info.file_size
                    if PurePosixPath(info.filename).suffix.lower() in MEDIA and not info.is_dir():
                        report['media_bytes'] += info.file_size
                        report['media_members'] += 1
                # Test every member; don't stop at the first corrupt archive or extract anything yet.
                bad = z.testzip()
                if bad:
                    raise ValueError(f'CRC check failed: {bad}')
            item['sha256'] = digest(path)
            item['integrity'] = 'verified'
        except (OSError, ValueError, RuntimeError, NotImplementedError, zipfile.BadZipFile) as e:
            report['errors'].append(f'{path.name}: {e}')
        report['archives'].append(item)
    # Conservative upper bound: unique media may be smaller after content deduplication.
    report['storage']['required_bytes_upper_bound'] = report['media_bytes'] + 64 * 1024 ** 2
    if usage.free - report['storage']['required_bytes_upper_bound'] < report['storage']['reserve_bytes']:
        report['errors'].append('Insufficient disk space including the safety reserve; no media extracted.')
    if report['errors']:
        report['status'] = 'blocked'
    return report


def key(s):
    return re.sub(r'[^a-z0-9]', '', str(s).lower())


def flatten(value, prefix=''):
    out = {}
    for k, v in value.items():
        if isinstance(v, dict):
            for name, x in flatten(v, str(k)).items():
                out.setdefault(name, x)
        else:
            out.setdefault(key(k), v)
    return out


def first(row, *names):
    return next((row[key(n)] for n in names if row.get(key(n)) not in (None, '')), None)


def normalized(row, member, archive, index=None):
    r = flatten(row)
    ident = first(r, 'video id', 'videoId')
    url = first(r, 'video url', 'url', 'link')
    if not ident:
        possible = first(r, 'id')
        ident = possible if isinstance(possible, str) and VIDEO_ID.fullmatch(possible) else None
    if not ident and isinstance(url, str):
        m = re.search(r'(?:youtube\.com/watch\?v=|youtu\.be/)([A-Za-z0-9_-]{11})(?:[&#?]|$)', url)
        ident = m.group(1) if m else None
    ident = ident if isinstance(ident, str) and VIDEO_ID.fullmatch(ident) else None
    title = first(r, 'title', 'video title')
    published = first(r, 'published at', 'published', 'publish time', 'time published', 'time created', 'upload date', 'creation time')
    if published is not None:
        # Keep original date text, never infer a date from the filename or ZIP timestamp.
        published = str(published)
    categories = first(r, 'categories', 'category', 'tags')
    if isinstance(categories, str):
        categories = [categories]
    return {'video_id': ident, 'title': str(title) if title is not None else None, 'published': published,
            'description': first(r, 'description'), 'categories': categories if isinstance(categories, list) else [],
            'filename': first(r, 'filename', 'file name', 'video filename', 'original filename'),
            'source': {'archive_sha256': archive, 'member': member, 'row': index}, 'raw': row}


def metadata_records(report):
    records, unresolved = [], []
    for archive in report['archives']:
        with zipfile.ZipFile(archive['path']) as z:
            for item in archive['members']:
                name = item['name']
                suffix = PurePosixPath(name).suffix.lower()
                if item['directory'] or suffix not in {'.json', '.csv'}:
                    continue
                provenance = {'archive_sha256': archive['sha256'], 'member': name}
                if item['bytes'] > MAX_METADATA:
                    unresolved.append(dict(provenance, reason='metadata exceeds 32 MiB limit'))
                    continue
                try:
                    text = z.read(name).decode('utf-8-sig')
                    if suffix == '.csv':
                        rows = list(csv.DictReader(io.StringIO(text)))
                    else:
                        obj = json.loads(text)
                        rows = obj if isinstance(obj, list) else [obj]
                    for i, row in enumerate(rows):
                        if isinstance(row, dict):
                            records.append(normalized(row, name, archive['sha256'], i))
                        else:
                            unresolved.append(dict(provenance, reason='metadata row is not an object', row=i))
                except (UnicodeError, ValueError, csv.Error) as e:
                    unresolved.append(dict(provenance, reason=f'unreadable metadata: {e}'))
    return records, unresolved


def filename_id(name):
    stem = PurePosixPath(name).stem
    if VIDEO_ID.fullmatch(stem):
        return stem
    m = re.search(r'\[([A-Za-z0-9_-]{11})\]$', stem)
    return m.group(1) if m else None


def metadata_for(name, records, all_names):
    base = PurePosixPath(name).name
    stem = PurePosixPath(name).stem
    ident = filename_id(name)
    matches = []
    for r in records:
        rp = PurePosixPath(r['source']['member'])
        sidecar = (rp.parent == PurePosixPath(name).parent and
                   rp.name in {base + '.json', stem + '.json', base + '.csv', stem + '.csv'})
        explicit_file = r['filename'] in {name, base}
        id_match = ident and r['video_id'] == ident
        title_match = (r['title'] == stem and sum(PurePosixPath(n).stem == stem for n in all_names) == 1)
        if sidecar or explicit_file or id_match or title_match:
            matches.append(r)
    merged = {'video_id': ident, 'title': None, 'published': None, 'description': None, 'categories': []}
    conflicts = []
    for field in merged:
        values = []
        for r in matches:
            value = r.get(field)
            if value not in (None, '', []) and value not in values:
                values.append(value)
        if len(values) == 1 and (merged[field] is None or merged[field] == [] or merged[field] == values[0]):
            merged[field] = values[0]
        elif len(values) > 1 or (values and merged[field] not in (None, [], values[0])):
            conflicts.append(field)
            merged[field] = None if field != 'categories' else []
    return merged, matches, conflicts


def merge_metadata(old, meta, matched, member_name):
    """Fill empty fields from matched metadata; never overwrite. Returns conflicting field names."""
    conflicts = []
    if old.get('video_id') and meta.get('video_id') and old['video_id'] != meta['video_id']:
        # A different identity means this metadata may describe another video: apply none of it.
        detail = {'field': 'video_id', 'existing': old['video_id'], 'incoming': meta['video_id'],
                  'sources': [r['source'] for r in matched if r.get('video_id') == meta['video_id']], 'applied': False}
        old.setdefault('metadata_conflicts', [])
        if detail not in old['metadata_conflicts']:
            old['metadata_conflicts'].append(detail)
        if not old.get('title'):
            old['title'] = PurePosixPath(member_name).stem
            old['title_source'] = 'filename'
        for field in ('published', 'description', 'video_id'):
            old.setdefault(field, None)
        old.setdefault('url', None)
        old.setdefault('metadata_sources', [])
        return ['video_id']
    # A filename is a labelled fallback, not recovered title metadata. Upgrade only the
    # unmodified fallback; a manually edited title must survive even if its label is stale.
    fallback = (old.get('title_source') == 'filename' and old.get('title') ==
                PurePosixPath(old.get('original_filename') or member_name).stem)
    if old.get('title_source') == 'filename' and old.get('title') and not fallback:
        old['title_source'] = 'editorial'
    if meta.get('title') and (not old.get('title') or fallback):
        old['title'] = meta['title']
        old['title_source'] = 'metadata'
    # Other existing editorial or metadata values are never silently replaced.
    for field, value in meta.items():
        if not old.get(field) and value not in (None, '', []):
            old[field] = value
        elif value not in (None, '', []) and old.get(field) not in (None, value, []):
            conflicts.append(field)
            detail = {'field': field, 'existing': old.get(field), 'incoming': value,
                      'sources': [r['source'] for r in matched if r.get(field) == value]}
            old.setdefault('metadata_conflicts', [])
            if detail not in old['metadata_conflicts']:
                old['metadata_conflicts'].append(detail)
    if not old.get('title'):
        old['title'] = PurePosixPath(member_name).stem
        old['title_source'] = 'filename'
    old.setdefault('published', None)
    old.setdefault('description', None)
    old.setdefault('video_id', None)
    old['url'] = f'https://www.youtube.com/watch?v={old["video_id"]}' if old.get('video_id') else None
    old.setdefault('metadata_sources', [])
    for r in matched:
        if r not in old['metadata_sources']:
            old['metadata_sources'].append(r)
    return conflicts


def existing_matches(record, films):
    """Films imported from earlier parts that a later metadata record describes (sidecar, filename, ID, title)."""
    rp = PurePosixPath(record['source']['member'])
    found = []
    for film in films:
        members = [PurePosixPath(m['member']) for m in film.get('source_members', [])]
        names = {film.get('original_filename'), *(m.name for m in members)} - {None}
        sidecar = any(rp.parent == m.parent and rp.name in {m.name + '.json', m.stem + '.json', m.name + '.csv', m.stem + '.csv'}
                      for m in members)
        explicit = record.get('filename') in names
        ident = record.get('video_id') and record['video_id'] in {film.get('video_id'), *(filename_id(n) for n in names)}
        stems = {PurePosixPath(n).stem for n in names}
        title = record.get('title') and (record['title'] in stems or
                                         (record['title'] == film.get('title') and film.get('title_source') != 'filename'))
        if sidecar or explicit or ident or title:
            found.append(film)
    return found


def reconcile_existing(manifest, records, used):
    """Apply metadata arriving in a later part to films imported from earlier parts.

    Returns (new unresolved findings, source members now described). Ambiguous matches are
    reported, not applied."""
    unresolved, described = [], set()
    for r in records:
        tag = json.dumps(r['source'], sort_keys=True)
        if tag in used:
            continue
        films = existing_matches(r, manifest['films'])
        if not films:
            continue
        used.add(tag)
        if len(films) > 1:
            unresolved.append(dict(r['source'], reason='ambiguous metadata match across parts; not applied',
                                   film_ids=sorted(f['id'] for f in films)))
            continue
        film = films[0]
        names = {film.get('original_filename'), *(PurePosixPath(m['member']).name for m in film.get('source_members', []))} - {None}
        if r.get('filename') and r['filename'] not in names and PurePosixPath(r['filename']).name not in names:
            unresolved.append(dict(r['source'], reason='metadata names a different file; not applied', film_id=film['id']))
            continue
        meta = {k: r.get(k) for k in ('video_id', 'title', 'published', 'description', 'categories')}
        conflicts = merge_metadata(film, meta, [r], film.get('original_filename') or film['source_members'][0]['member'])
        if conflicts:
            unresolved.append(dict(r['source'], reason='conflicting metadata', film_id=film['id'], fields=sorted(set(conflicts))))
        described |= {(m['archive_sha256'], m['member']) for m in film.get('source_members', [])}
    stale = lambda u: (u.get('archive_sha256'), u.get('member')) in described and str(u.get('reason', '')).startswith('no matching')
    manifest['unresolved_assets'] = [u for u in manifest['unresolved_assets'] if not stale(u)]
    return unresolved, stale


def probe(path):
    p = subprocess.run(['ffprobe', '-v', 'error', '-show_format', '-show_streams', '-of', 'json', str(path)],
                       capture_output=True, text=True, timeout=120)
    if p.returncode:
        raise ValueError('ffprobe could not read a valid media stream')
    obj = json.loads(p.stdout)
    video = next((s for s in obj.get('streams', []) if s.get('codec_type') == 'video'), None)
    if video is None:
        raise ValueError('no video stream')
    audio = next((s for s in obj.get('streams', []) if s.get('codec_type') == 'audio'), {})
    duration = obj.get('format', {}).get('duration') or video.get('duration')
    return {'duration': float(duration) if duration else None, 'width': video.get('width'), 'height': video.get('height'),
            'video_codec': video.get('codec_name'), 'audio_codec': audio.get('codec_name'),
            'fps': video.get('avg_frame_rate'), 'probe': obj}


def empty_manifest():
    return {'schema_version': 1, 'films': [], 'archives': [], 'unresolved_assets': [], 'duplicates': [], 'stats': {}}


def import_bare(root, path, part, batch):
    """A Takeout part that arrived as one bare media file (a part holding a single oversize file is not zipped).
    Byte-preserving import into 00 - Source/takeout/<sha256><ext>, recorded as a verified archive entry for its part
    number so completeness counts it; its metadata reconciles from the other parts by filename."""
    root = Path(root).resolve()
    path = Path(path)
    location = safe_output(root, '.film-editor/archive/manifest.json')
    manifest = json.loads(location.read_text()) if location.exists() else empty_manifest()
    st = path.stat()
    sha = digest(path)
    if path.stat().st_size != st.st_size or path.stat().st_mtime_ns != st.st_mtime_ns:
        raise ValueError(f'{path.name} changed while it was hashed; wait for the download to settle')
    suffix = path.suffix.lower()
    film = next((f for f in manifest['films'] if f['sha256'] == sha), None)
    target = safe_output(root, f'00 - Source/takeout/{sha}{suffix}')
    if film is None:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if digest(target) != sha:
                raise ValueError(f'existing original differs; refusing overwrite: {target.name}')
        else:
            fd, temporary = tempfile.mkstemp(prefix='.import-', dir=target.parent)
            try:
                with os.fdopen(fd, 'wb') as out, path.open('rb') as src:
                    shutil.copyfileobj(src, out, 1024 * 1024)
                    out.flush()
                    os.fsync(out.fileno())
                if digest(temporary) != sha:
                    raise ValueError(f'copy of {path.name} does not match its SHA-256; nothing imported')
                exclusive_publish.publish(temporary, target)   # exclusive, also on exFAT
                target.chmod(0o444)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        film = {'id': f'takeout-{sha[:16]}', 'sha256': sha, 'bytes': st.st_size, 'local_path': str(target.relative_to(root)),
                'source_members': [{'archive_sha256': None, 'archive_name': None, 'bare_part': part, 'member': path.name,
                                    'bytes': st.st_size}],
                'production_status': 'archived', 'categories': [], 'editions': [], 'thumbnail_path': None,
                'imported_at': now(), 'source_kind': 'takeout', 'original_filename': path.name}
        try:
            film.update(probe(target))
        except (ValueError, OSError, subprocess.TimeoutExpired) as e:
            film['probe_error'] = str(e)
        manifest['films'].append(film)
    entry = {'name': path.name, 'path': str(path), 'bytes': st.st_size, 'mtime_ns': st.st_mtime_ns, 'sha256': sha,
             'integrity': 'verified', 'kind': 'bare-media', 'part': part, 'batch': batch, 'members': []}
    manifest['archives'] = [a for a in manifest['archives'] if a.get('sha256') != sha] + [entry]
    manifest['updated_at'] = now()
    atomic_json(location, manifest)
    return film, entry


def ingest(report, root, thumbnails=False):
    root = Path(root).resolve()
    location = safe_output(root, '.film-editor/archive/manifest.json')
    manifest = json.loads(location.read_text()) if location.exists() else empty_manifest()
    if manifest.get('schema_version') != 1:
        raise ValueError('unsupported existing manifest schema')
    if report['status'] != 'ready':
        manifest['import_status'] = 'blocked'
        manifest['import_errors'] = report['errors']
        manifest['updated_at'] = now()
        atomic_json(location, manifest)
        return manifest, 1
    if not shutil.which('ffprobe') or (thumbnails and not shutil.which('ffmpeg')):
        raise ValueError('ffprobe is required; --thumbnails also requires ffmpeg (no dependencies installed automatically)')
    for a in report['archives']:
        current = Path(a['path']).stat()
        if current.st_size != a['bytes'] or current.st_mtime_ns != a['mtime_ns']:
            raise ValueError('ZIP changed after inspection; inspect again before importing')
    records, unresolved = metadata_records(report)
    media = [(a, i) for a in report['archives'] for i in a['members']
             if not i['directory'] and PurePosixPath(i['name']).suffix.lower() in MEDIA]
    names = [i['name'] for _, i in media]
    if not media and not (manifest['films'] and records):
        report['errors'].append('ZIPs contain no recognized video files; check that Takeout included YouTube videos.')
        report['status'] = 'blocked'
        return ingest(report, root, thumbnails)
    used_metadata = set()
    by_hash = {f['sha256']: f for f in manifest['films']}
    for archive, item in media:
        source = {'archive_sha256': archive['sha256'], 'archive_name': archive['name'], 'member': item['name'],
                  'bytes': item['bytes'], 'crc32': item['crc32']}
        old = next((f for f in manifest['films'] if source in f.get('source_members', [])), None)
        if old:
            path = safe_output(root, old['local_path'])
            if not path.is_file() or digest(path) != old['sha256']:
                raise ValueError(f'existing original missing or changed; refusing overwrite: {old["local_path"]}')
        meta, matched, conflicts = metadata_for(item['name'], records, names)
        for r in matched:
            used_metadata.add(json.dumps(r['source'], sort_keys=True))
        if not old:
            target_dir = safe_output(root, '00 - Source/takeout')
            target_dir.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix='.import-', dir=target_dir)
            try:
                h = hashlib.sha256()
                with os.fdopen(fd, 'wb') as out, zipfile.ZipFile(archive['path']) as z, z.open(item['name']) as src:
                    for data in iter(lambda: src.read(1024 * 1024), b''):
                        h.update(data)
                        out.write(data)
                    out.flush()
                    os.fsync(out.fileno())
                sha = h.hexdigest()
                old = by_hash.get(sha)
                if old:
                    path = safe_output(root, old['local_path'])
                    if not path.is_file() or digest(path) != sha:
                        raise ValueError(f'existing original missing or changed: {old["local_path"]}')
                    if source not in old['source_members']:
                        old['source_members'].append(source)
                    dup = {'sha256': sha, 'film_id': old['id'], 'source': source}
                    if dup not in manifest['duplicates']:
                        manifest['duplicates'].append(dup)
                else:
                    path = safe_output(root, f'00 - Source/takeout/{sha}{PurePosixPath(item["name"]).suffix.lower()}')
                    if path.exists():
                        if digest(path) != sha:
                            raise ValueError(f'existing original differs; refusing overwrite: {path.name}')
                    else:
                        # Exclusive hard link publication: never overwrites an original, even on an interrupted resume.
                        exclusive_publish.publish(temporary, path)   # exclusive, also on exFAT
                        path.chmod(0o444)
                    old = {'id': f'takeout-{sha[:16]}', 'sha256': sha, 'bytes': item['bytes'],
                           'local_path': str(path.relative_to(root)), 'source_members': [source],
                           'production_status': 'archived', 'categories': [], 'editions': [], 'thumbnail_path': None,
                           'imported_at': now(), 'source_kind': 'takeout', 'original_filename': PurePosixPath(item['name']).name}
                    try:
                        old.update(probe(path))
                    except (ValueError, OSError, subprocess.TimeoutExpired) as e:
                        old['probe_error'] = str(e)
                    manifest['films'].append(old)
                    by_hash[sha] = old
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        conflicts += merge_metadata(old, meta, matched, item['name'])
        if conflicts:
            unresolved.append(dict(source, reason='conflicting metadata', fields=sorted(set(conflicts))))
        if not matched:
            unresolved.append(dict(source, reason='no matching JSON/CSV metadata; filename preserved without invented title or date'))
        if old.get('probe_error'):
            unresolved.append(dict(source, reason=old['probe_error']))
        if thumbnails and not old.get('probe_error') and not old.get('thumbnail_path'):
            thumb = safe_output(root, f'.film-editor/archive/thumbs/{old["id"]}.jpg')
            thumb.parent.mkdir(parents=True, exist_ok=True)
            p = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-n', '-ss', str(min(10, (old.get('duration') or 0) * .3)),
                                '-i', str(path), '-frames:v', '1', '-vf', 'scale=960:-2', '-q:v', '3', str(thumb)],
                               capture_output=True, timeout=120)
            if thumb.is_file() and thumb.stat().st_size:
                old['thumbnail_path'] = str(thumb.relative_to(root))
                old['thumbnail_timecode_seconds'] = min(10, (old.get('duration') or 0) * .3)
            else:
                unresolved.append(dict(source, reason='thumbnail generation failed'))
        manifest['updated_at'] = now()
        atomic_json(location, manifest)
    later, stale = reconcile_existing(manifest, records, used_metadata)
    unresolved = [u for u in unresolved if not stale(u)] + later
    for r in records:
        if json.dumps(r['source'], sort_keys=True) not in used_metadata:
            unresolved.append(dict(r['source'], reason='metadata not matched to media'))
    # Keep unresolved history from archives absent in this scan, replace current-scan findings.
    scanned = {a['sha256'] for a in report['archives']}
    unresolved += [u for u in manifest['unresolved_assets'] if u.get('archive_sha256') not in scanned]
    manifest['unresolved_assets'] = list({json.dumps(u, sort_keys=True): u for u in unresolved}.values())
    existing = {a['sha256']: a for a in manifest['archives']}
    existing.update({a['sha256']: a for a in report['archives']})
    manifest['archives'] = list(existing.values())
    manifest['stats'] = {'films': len(manifest['films']), 'duplicates': len(manifest['duplicates']),
                         'unresolved_assets': len(manifest['unresolved_assets']),
                         'original_media_bytes': sum(f['bytes'] for f in manifest['films']),
                         'archive_bytes': sum(a['bytes'] for a in manifest['archives'])}
    manifest['import_status'] = 'complete_with_unresolved' if unresolved else 'complete'
    manifest.pop('import_errors', None)
    atomic_json(location, manifest)
    return manifest, 2 if unresolved else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=['inspect', 'import'])
    parser.add_argument('takeout', type=Path)
    parser.add_argument('--project', required=True, type=Path)
    parser.add_argument('--thumbnails', action='store_true')
    storage.add_override(parser)
    args = parser.parse_args(argv)
    root = args.project.expanduser().resolve()
    if not root.is_dir():
        parser.error('project root must already be a directory')
    if args.command == 'import':        # extraction: vault-first placement and the tier gate
        storage.gate_or_exit(root, 'extract', override=args.storage_override)
    lock = None
    try:
        out = safe_output(root, '.film-editor/archive')
        out.mkdir(parents=True, exist_ok=True)
        # OS lock releases automatically on interruption; no stale lock guessing needed.
        import fcntl
        lock = safe_output(root, '.film-editor/archive/.import.lock').open('a')
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        report = inspect(args.takeout, root)
        atomic_json(out / 'inspection.json', report)
        if args.command == 'inspect':
            result, code = report, 0 if report['status'] == 'ready' else 1
        else:
            result, code = ingest(report, root, args.thumbnails)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return code
    except (OSError, ValueError, zipfile.BadZipFile, subprocess.TimeoutExpired) as e:
        print(f'BLOCKED: {e}', file=sys.stderr)
        return 1
    finally:
        if lock:
            lock.close()


if __name__ == '__main__':
    sys.exit(main())
