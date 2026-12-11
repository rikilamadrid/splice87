#!/usr/bin/env python3
"""Apple Photos import tests with a fake osxphotos. No Photos library, personal fixtures or network."""
import contextlib
import datetime
import errno
import io
import json
import time
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import importlib.util

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('photos_import', ROOT / 'scripts/photos_import.py')
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)


def asset(uuid, name, date, data, movie=False, cloud=False, live=None, size=None):
    return {'uuid': uuid, 'original_filename': name, 'filename': name, 'date': date, 'ismovie': movie,
            'isphoto': not movie, 'path': None if cloud else f'/library/originals/{name}', 'ismissing': cloud,
            'iscloudasset': True, 'incloud': True, 'live_photo': live is not None, 'intrash': False,
            'original_filesize': len(data) if size is None else size,
            '_data': data, '_live': live}


class FakeOsxphotos:
    """Answers --version, query --json and export like osxphotos 0.78, from an in-memory library."""

    def __init__(self, library, fail_export=(), notice=True, local_tz=None):
        self.library = {a['uuid']: a for a in library}
        self.fail_export = set(fail_export)
        self.notice = notice
        self.local_tz = local_tz  # when set, filter dates as osxphotos does: naive bound = this Mac's zone, '<' end
        self.calls = []
        self.exported_uuids = []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        out = ''
        if cmd[1] == '--version':
            out = 'osxphotos, version 0.78.1\n'
        elif cmd[1] == 'query':
            rows = [{k: v for k, v in a.items() if not k.startswith('_')} for a in self.library.values()]
            if self.local_tz is not None:
                def b(flag):
                    if flag not in cmd:
                        return None
                    d = datetime.datetime.fromisoformat(cmd[cmd.index(flag) + 1])
                    return d if d.tzinfo else d.replace(tzinfo=self.local_tz)
                lo, hi = b('--from-date'), b('--to-date')
                rows = [r for r in rows if (lo is None or datetime.datetime.fromisoformat(r['date']) >= lo)
                        and (hi is None or datetime.datetime.fromisoformat(r['date']) < hi)]
            out = ('A new version of osxphotos is available\n' if self.notice else '') + json.dumps(rows)
        elif cmd[1] == 'export':
            dest = Path(cmd[2])
            uuids = Path(cmd[cmd.index('--uuid-from-file') + 1]).read_text().split()
            self.exported_uuids.append(uuids)
            report = []
            for u in uuids:
                a = self.library[u]
                if u in self.fail_export:
                    report.append({'uuid': u, 'filename': str(dest / a['original_filename']), 'exported': False,
                                   'missing': True})
                    continue
                f = dest / a['original_filename']
                f.write_bytes(a['_data'])
                Path(str(f) + '.json').write_text(json.dumps([{'SourceFile': f.name}]))
                report.append({'uuid': u, 'filename': str(f), 'exported': True})
                report.append({'uuid': u, 'filename': str(f) + '.json', 'exported': True})
                if a['_live'] is not None and '--skip-live' not in cmd:
                    lv = dest / (Path(a['original_filename']).stem + '.mov')
                    lv.write_bytes(a['_live'])
                    report.append({'uuid': u, 'filename': str(lv), 'exported': True})
            Path(cmd[cmd.index('--report') + 1]).write_text(json.dumps(report))
        return subprocess.CompletedProcess(cmd, 0, out, '')

    def exports(self):
        return [c for c in self.calls if c[1] == 'export']


LIBRARY = [
    asset('AAAA1111-0000-0000-0000-000000000001', 'IMG_0001.MOV', '2025-06-14T10:00:00-07:00', b'video-one', movie=True),
    asset('AAAA1111-0000-0000-0000-000000000002', 'IMG_0002.HEIC', '2025-06-14T11:00:00-07:00', b'photo-two',
          cloud=True, live=b'live-part'),
    asset('AAAA1111-0000-0000-0000-000000000003', 'IMG_0003.MOV', '2025-06-15T09:30:00-07:00', b'video-three-cloud',
          movie=True, cloud=True),
]
OUTSIDE = asset('BBBB2222-0000-0000-0000-000000000009', 'IMG_0999.MOV', '2025-07-02T08:00:00-07:00', b'outside', movie=True)
WINDOW = ['--from-date', '2025-06-14', '--to-date', '2025-06-16']


class PhotosTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.addCleanup(lambda: [p.chmod(0o644) for p in self.root.rglob('*') if p.is_file()])

    def run_cli(self, fake, *args):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(P, 'RUN', fake), patch.object(P, 'find_osxphotos', return_value='/fake/osxphotos'), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = P.main([*args, '--project', str(self.root)])
        return rc, (json.loads(out.getvalue()) if out.getvalue() else None), err.getvalue()

    def manifest(self):
        return json.loads((self.root / P.MANIFEST).read_text())

    def test_no_hardlinks_copy_keeps_other_files_and_cleans_failed_copy(self):
        staged = self.root / "seed.jpg"
        staged.write_bytes(b"original")
        dest = self.root / "copies"
        dest.mkdir()
        final = dest / staged.name
        def partial_copy(source, target, _digest):
            target.write(source.read(2))
            raise OSError(errno.ENOSPC, "synthetic full volume")

        with patch.object(P.os, "link", side_effect=OSError(errno.ENOTSUP, "no hardlinks")):
            with patch.object(P.exclusive_publish, "_copy_blocks", side_effect=partial_copy), \
                    self.assertRaises(OSError):
                P.publish(self.root, dest.name, staged, "abcdef01", set())
            self.assertFalse(final.exists())
            self.assertEqual(list(dest.iterdir()), [])            # the hidden partial went with the failure
            self.assertEqual(P.publish(self.root, dest.name, staged, "abcdef01", set())["bytes"], 8)
            self.assertEqual(final.read_bytes(), staged.read_bytes())

        final.chmod(0o644)
        final.unlink()
        def race(*_args):
            final.write_bytes(b"another owner")
            raise OSError(errno.ENOTSUP, "no hardlinks")

        with patch.object(P.os, "link", side_effect=race), self.assertRaises(FileExistsError):
            P.publish(self.root, dest.name, staged, "abcdef01", set())
        self.assertEqual(final.read_bytes(), b"another owner")

    def test_missing_osxphotos_is_a_clear_block_and_never_installs(self):
        with patch.dict(os.environ, {'FILM_EDITOR_OSXPHOTOS': ''}), patch.object(P.shutil, 'which', return_value=None), \
                patch.object(P, 'RUN', side_effect=AssertionError('no subprocess without osxphotos')):
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                rc = P.main(['inspect', '--project', str(self.root), *WINDOW])
        self.assertEqual(rc, 1)
        self.assertIn('missing dependency: osxphotos', err.getvalue())
        self.assertIn('never', err.getvalue())

    def test_primary_uses_the_original_name_when_companion_has_the_same_size(self):
        class CompanionFirst(FakeOsxphotos):
            def __call__(self, cmd, **kw):
                result = super().__call__(cmd, **kw)
                if cmd[1] == 'export':
                    report = Path(cmd[cmd.index('--report') + 1])
                    report.write_text(json.dumps(list(reversed(json.loads(report.read_text())))))
                return result

        rc, imported, err = self.run_cli(CompanionFirst([LIBRARY[1]]), 'import', *WINDOW)
        self.assertEqual(rc, 0, err)
        photo, = imported['assets']
        self.assertEqual((self.root / photo['local_path']).read_bytes(), b'photo-two')
        self.assertEqual((self.root / photo['companions'][0]['local_path']).read_bytes(), b'live-part')

        altered = dict(LIBRARY[1], uuid='AAAA1111-0000-0000-0000-000000000057', _data=b'short')
        rc, imported, err = self.run_cli(CompanionFirst([altered]), 'import', *WINDOW)
        self.assertEqual(rc, 2, err)
        self.assertTrue(any(row['uuid'] == altered['uuid'] and 'size differs' in row['reason']
                            for row in imported['unresolved_assets']))

    def test_inspect_is_read_only_and_reports_what_it_would_download(self):
        fake = FakeOsxphotos(LIBRARY)
        rc, report, _ = self.run_cli(fake, 'inspect', *WINDOW)
        self.assertEqual(rc, 0)
        self.assertEqual(report['counts']['assets'], 3)
        self.assertEqual((report['counts']['photos'], report['counts']['videos']), (1, 2))
        self.assertEqual(report['cloud_only']['count'], 2)
        self.assertEqual(report['would_download'], {'count': 2, 'bytes': len(b'photo-two') + len(b'video-three-cloud')})
        self.assertEqual(report['bytes']['total'], sum(len(a['_data']) for a in LIBRARY))
        self.assertEqual(report['tool']['osxphotos'], '0.78.1')
        self.assertEqual(fake.exports(), [])
        self.assertFalse((self.root / '00 - Source').exists())
        query = next(c for c in fake.calls if c[1] == 'query')
        self.assertIn('--from-date', query)
        self.assertIn('--json', query)

    def test_unbounded_selection_is_refused(self):
        rc, _, err = self.run_cli(FakeOsxphotos(LIBRARY), 'inspect', '--keyword', 'Trip')
        self.assertEqual(rc, 1)
        self.assertIn('date window', err)

    def test_album_and_keyword_pass_through(self):
        fake = FakeOsxphotos(LIBRARY)
        self.run_cli(fake, 'inspect', '--album', 'Summer Trip', '--keyword', 'Beach', '--only-movies')
        query = next(c for c in fake.calls if c[1] == 'query')
        self.assertEqual(query[query.index('--album') + 1], 'Summer Trip')
        self.assertEqual(query[query.index('--keyword') + 1], 'Beach')
        self.assertIn('--only-movies', query)

    def test_import_exports_exact_selection_verifies_hashes_and_locks_files(self):
        fake = FakeOsxphotos(LIBRARY + [OUTSIDE])  # a library that leaks an item outside the window
        rc, doc, _ = self.run_cli(fake, 'import', *WINDOW)
        self.assertEqual(rc, 0)
        self.assertEqual(sorted(fake.exported_uuids[0]), sorted(a['uuid'] for a in LIBRARY))
        export = fake.exports()[0]
        for flag in ('--skip-edited', '--download-missing', '--use-photokit', '--uuid-from-file'):
            self.assertIn(flag, export)
        self.assertEqual(export[export.index('--sidecar') + 1], 'json')
        self.assertEqual(len(doc['assets']), 3)
        self.assertNotIn(OUTSIDE['uuid'], {a['uuid'] for a in doc['assets']})
        self.assertFalse((self.root / '00 - Source/photos/IMG_0999.MOV').exists())
        by = {a['uuid']: a for a in doc['assets']}
        for a in LIBRARY:
            e = by[a['uuid']]
            path = self.root / e['local_path']
            self.assertEqual(path.read_bytes(), a['_data'])
            self.assertEqual(e['sha256'], P.digest(path))
            self.assertEqual((e['bytes'], e['library_bytes']), (len(a['_data']), len(a['_data'])))
            self.assertTrue(e['size_verified'])
            self.assertEqual(e['capture_date'], a['date'])
            self.assertFalse(path.stat().st_mode & 0o222)
            self.assertTrue((self.root / e['sidecar_path']).is_file())
        live = by[LIBRARY[1]['uuid']]
        self.assertTrue(live['downloaded_from_icloud'])
        self.assertEqual(len(live['companions']), 1)
        self.assertFalse(live['companions'][0]['size_verified'])
        self.assertFalse(by[LIBRARY[0]['uuid']]['downloaded_from_icloud'])
        self.assertEqual(sorted(p.name for p in (self.root / '00 - Source/photos').iterdir()),
                         ['IMG_0001.MOV', 'IMG_0002.HEIC', 'IMG_0002.mov', 'IMG_0003.MOV'])
        self.assertEqual(self.manifest()['import_status'], 'complete')
        self.assertEqual(list((self.root / '.film-editor/ingest').glob('staging-*')), [])

    def test_rerun_is_idempotent_and_exports_only_new_assets(self):
        fake = FakeOsxphotos(LIBRARY[:2])
        self.assertEqual(self.run_cli(fake, 'import', *WINDOW)[0], 0)
        first = self.manifest()['assets']
        again = FakeOsxphotos(LIBRARY[:2])
        rc, doc, _ = self.run_cli(again, 'import', *WINDOW)
        self.assertEqual(rc, 0)
        self.assertEqual(again.exports(), [])
        self.assertEqual(doc['assets'], first)
        grown = FakeOsxphotos(LIBRARY)
        rc, doc, _ = self.run_cli(grown, 'import', *WINDOW)
        self.assertEqual(rc, 0)
        self.assertEqual(grown.exported_uuids, [[LIBRARY[2]['uuid']]])
        self.assertEqual(len(doc['assets']), 3)

    def test_size_mismatch_is_not_imported(self):
        bad = asset('CCCC3333-0000-0000-0000-000000000004', 'IMG_0004.MOV', '2025-06-14T12:00:00-07:00',
                    b'truncated', movie=True, size=999)
        rc, doc, _ = self.run_cli(FakeOsxphotos(LIBRARY[:1] + [bad]), 'import', *WINDOW)
        self.assertEqual(rc, 2)
        self.assertEqual([a['uuid'] for a in doc['assets']], [LIBRARY[0]['uuid']])
        self.assertFalse((self.root / '00 - Source/photos/IMG_0004.MOV').exists())
        self.assertIn('size differs', doc['unresolved_assets'][0]['reason'])

    def test_failed_icloud_download_is_unresolved_and_retried_later(self):
        rc, doc, _ = self.run_cli(FakeOsxphotos(LIBRARY, fail_export={LIBRARY[2]['uuid']}), 'import', *WINDOW)
        self.assertEqual(rc, 2)
        self.assertEqual(doc['unresolved_assets'][0]['uuid'], LIBRARY[2]['uuid'])
        retry = FakeOsxphotos(LIBRARY)
        rc, doc, _ = self.run_cli(retry, 'import', *WINDOW)
        self.assertEqual(rc, 0)
        self.assertEqual(retry.exported_uuids, [[LIBRARY[2]['uuid']]])
        self.assertEqual(doc['unresolved_assets'], [])
        self.assertEqual(len(doc['assets']), 3)

    def test_existing_different_file_is_never_overwritten(self):
        dest = self.root / '00 - Source/photos'
        dest.mkdir(parents=True)
        (dest / 'IMG_0001.MOV').write_bytes(b'someone else')
        rc, doc, _ = self.run_cli(FakeOsxphotos(LIBRARY[:1]), 'import', *WINDOW)
        self.assertEqual(rc, 0)
        self.assertEqual((dest / 'IMG_0001.MOV').read_bytes(), b'someone else')
        self.assertEqual(doc['assets'][0]['local_path'], '00 - Source/photos/IMG_0001_AAAA1111.MOV')

    def test_stale_staging_is_cleaned_only_when_name_and_marker_match(self):
        ingest = self.root / '.film-editor/ingest'
        stale, no_marker, other = (ingest / 'photos-staging-abcd1234', ingest / 'photos-staging-wxyz5678',
                                   ingest / 'my-notes')
        for d in (stale, no_marker, other):
            d.mkdir(parents=True)
            (d / 'keep.txt').write_text('x')
        (stale / P.STAGING_MARKER).write_text('m')
        (other / P.STAGING_MARKER).write_text('m')
        old = time.time() - P.STALE_STAGING_SECONDS - 60
        os.utime(stale / P.STAGING_MARKER, (old, old))
        recent = ingest / 'photos-staging-live0001'      # a concurrent run's folder: too recent to touch
        recent.mkdir()
        (recent / P.STAGING_MARKER).write_text('m')
        rc, _, _ = self.run_cli(FakeOsxphotos(LIBRARY[:1]), 'import', *WINDOW)
        self.assertEqual(rc, 0)
        self.assertFalse(stale.exists())
        self.assertTrue((no_marker / 'keep.txt').exists())
        self.assertTrue((other / 'keep.txt').exists())
        self.assertTrue(recent.exists())
        self.assertEqual([p.name for p in ingest.glob('photos-staging-*') if p not in (no_marker, recent)], [])

    def test_taken_names_leave_only_that_asset_unresolved(self):
        dest = self.root / '00 - Source/photos'
        dest.mkdir(parents=True)
        (dest / 'IMG_0001.MOV').write_bytes(b'other one')
        (dest / 'IMG_0001_AAAA1111.MOV').write_bytes(b'other two')
        rc, doc, _ = self.run_cli(FakeOsxphotos(LIBRARY), 'import', *WINDOW)
        self.assertEqual(rc, 2)
        self.assertEqual([u['uuid'] for u in doc['unresolved_assets']], [LIBRARY[0]['uuid']])
        self.assertIn('refusing overwrite', doc['unresolved_assets'][0]['reason'])
        self.assertEqual(len(doc['assets']), 2)
        self.assertEqual((dest / 'IMG_0001.MOV').read_bytes(), b'other one')

    def test_osxphotos_duplicate_rename_gets_a_uuid_suffixed_name(self):
        class Renaming(FakeOsxphotos):
            def __call__(self, cmd, **kw):
                p = super().__call__(cmd, **kw)
                if cmd[1] == 'export':
                    rep = Path(cmd[cmd.index('--report') + 1])
                    rows = json.loads(rep.read_text())
                    for r in rows:
                        old = Path(r['filename'])
                        if old.name == 'IMG_0001.MOV':
                            new = old.with_name('IMG_0001 (1).MOV')
                            old.rename(new)
                            r['filename'] = str(new)
                    rep.write_text(json.dumps(rows))
                return p
        rc, doc, _ = self.run_cli(Renaming(LIBRARY[:1]), 'import', *WINDOW)
        self.assertEqual(rc, 0)
        self.assertEqual(doc['assets'][0]['local_path'], '00 - Source/photos/IMG_0001_AAAA1111.MOV')

    def test_changed_original_blocks_rerun(self):
        self.run_cli(FakeOsxphotos(LIBRARY[:1]), 'import', *WINDOW)
        f = self.root / '00 - Source/photos/IMG_0001.MOV'
        f.chmod(0o644)
        f.write_bytes(b'changed')
        rc, _, err = self.run_cli(FakeOsxphotos(LIBRARY[:1]), 'import', *WINDOW)
        self.assertEqual(rc, 1)
        self.assertIn('refusing overwrite', err)
        self.assertEqual(f.read_bytes(), b'changed')

    def test_verify_detects_changes(self):
        self.run_cli(FakeOsxphotos(LIBRARY), 'import', *WINDOW)
        rc, result, _ = self.run_cli(FakeOsxphotos([]), 'verify')
        self.assertEqual((rc, result['status'], result['files'], result['ok']), (0, 'verified', 4, 4))
        f = self.root / '00 - Source/photos/IMG_0003.MOV'
        f.chmod(0o644)
        f.write_bytes(b'video-three-clouX')
        rc, result, _ = self.run_cli(FakeOsxphotos([]), 'verify')
        self.assertEqual((rc, result['status']), (1, 'failed'))
        self.assertTrue(any(p['problem'] == 'changed' for p in result['problems']))

    def test_symlinked_destination_is_refused(self):
        with tempfile.TemporaryDirectory() as outside:
            (self.root / '00 - Source').symlink_to(outside, target_is_directory=True)
            rc, _, err = self.run_cli(FakeOsxphotos(LIBRARY), 'import', *WINDOW)
            self.assertEqual(rc, 1)
            self.assertIn('symlink', err)
            self.assertEqual(list(Path(outside).iterdir()), [])

    def test_naive_window_is_capture_local_even_when_mac_is_in_another_zone(self):
        madrid = datetime.timezone(datetime.timedelta(hours=2))
        evening_abroad = asset('DDDD4444-0000-0000-0000-000000000005', 'IMG_0005.MOV', '2025-06-15T21:00:00-04:00',
                               b'last-evening', movie=True)  # 03:00 on the 16th in Madrid, still the 15th where shot
        next_morning = asset('DDDD4444-0000-0000-0000-000000000006', 'IMG_0006.MOV', '2025-06-16T08:00:00-04:00',
                             b'day-after', movie=True)
        before = asset('DDDD4444-0000-0000-0000-000000000007', 'IMG_0007.MOV', '2025-06-13T23:30:00+09:00',
                       b'day-before', movie=True)
        fake = FakeOsxphotos([evening_abroad, next_morning, before], local_tz=madrid)
        rc, doc, _ = self.run_cli(fake, 'import', *WINDOW)
        self.assertEqual(rc, 0)
        self.assertEqual([a['uuid'] for a in doc['assets']], [evening_abroad['uuid']])
        query = next(c for c in fake.calls if c[1] == 'query')
        self.assertLess(query[query.index('--from-date') + 1], '2025-06-14')
        self.assertGreater(query[query.index('--to-date') + 1], '2025-06-16')

    def test_window_guard_handles_naive_and_aware_bounds(self):
        start, end = P.bound('2025-06-14', 'f'), P.bound('2025-06-16', 't')
        self.assertTrue(P.in_window('2025-06-15T23:59:00-07:00', start, end))
        self.assertFalse(P.in_window('2025-06-16T00:00:00+02:00', start, end))
        self.assertFalse(P.in_window('not a date', start, end))
        aware = P.bound('2025-06-14T00:00:00+00:00', 'f')
        self.assertTrue(P.in_window('2025-06-14T01:00:00+00:00', aware, None))


if __name__ == '__main__':
    unittest.main()
