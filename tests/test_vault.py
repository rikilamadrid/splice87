#!/usr/bin/env python3
"""Synthetic, offline vault roundtrip and safety checks; no real disks are touched."""
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent))
from fe_testkit import ModuleEnv  # noqa: E402
# applied while this module's tests run (setUpModule), never at import: see fe_testkit
ENV = ModuleEnv.temp_home()  # never the real journal
ENV.install(globals())
import contextlib
import gzip
import importlib.util
import io
import os
import json
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('vault', ROOT / 'scripts/vault.py')
V = importlib.util.module_from_spec(spec)
spec.loader.exec_module(V)


class VaultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mount_patch = patch.object(V.os.path, 'ismount', return_value=True)
        mount_patch.start()
        self.addCleanup(mount_patch.stop)
        # these tests exercise transfer mechanics on a source that holds a synthetic .prproj; the lifecycle
        # gate itself is covered in test_lifecycle.py
        gate_patch = patch.object(V, 'lifecycle_gate', return_value=None)
        gate_patch.start()
        self.addCleanup(gate_patch.stop)
        self.root = Path(self.tmp.name).resolve()
        self.disk = self.root / 'volume'
        self.disk.mkdir()
        self.source = self.root / 'source'
        self.source.mkdir()
        (self.source / 'original.bin').write_bytes(b'original synthetic source')
        (self.source / 'empty').mkdir()
        (self.source / 'nested').mkdir()
        (self.source / 'nested' / 'edit.prproj').write_bytes(b'synthetic project bytes')
        self.identity = {'mount_point': str(self.disk), 'volume_uuid': 'synthetic-volume-uuid'}
        self.online = True
        def inspector(path):
            if not self.online:
                raise V.VaultError('volume disconnected')
            return dict(self.identity)
        self.config = self.root / 'config' / 'vault.json'
        self.vault = V.Vault(self.config, inspector=inspector)
        self.vault.register(self.disk)

    def test_copy_first_roundtrip_with_checksums_and_empty_directory(self):
        before = V.sha256(self.source / 'original.bin')
        result = self.vault.archive(self.source, 'films/fixture-v01')
        self.assertEqual(result['file_count'], 2)
        self.assertTrue(result['originals_retained'])
        self.assertEqual(V.sha256(self.source / 'original.bin'), before)
        self.assertEqual(self.vault.verify('films/fixture-v01')['status'], 'verified')
        restored = self.root / 'restored'
        self.vault.restore('films/fixture-v01', restored)
        self.assertEqual(V.sha256(restored / 'original.bin'), before)
        self.assertTrue((restored / 'empty').is_dir())
        self.assertEqual((restored / 'nested/edit.prproj').read_bytes(), b'synthetic project bytes')
        self.assertTrue((self.disk / 'films/fixture-v01/data/original.bin').exists())
        self.vault.restore('films/fixture-v01', restored)
        self.assertEqual(self.vault.archive(self.source, 'films/fixture-v01')['status'], 'archived')

    def test_absent_and_swapped_volume_fail_without_creating_paths(self):
        missing = self.root / 'not-mounted'
        with self.assertRaises(V.VaultError):
            self.vault.register(missing)
        self.assertFalse(missing.exists())
        self.online = False
        with self.assertRaisesRegex(V.VaultError, 'disconnected'):
            self.vault.archive(self.source, 'blocked')
        self.assertFalse((self.disk / 'films').exists())
        self.online = True
        self.identity['volume_uuid'] = 'different-disk'
        with self.assertRaisesRegex(V.VaultError, 'swapped'):
            self.vault.status()
        self.assertFalse((self.disk / 'films').exists())

    def test_sentinel_mismatch_blocks_and_registration_is_idempotent(self):
        first = self.vault.register(self.disk)
        self.assertEqual(first['vault_id'], self.vault.status()['vault_id'])
        marker = self.disk / V.MARKER
        doc = json.loads(marker.read_text())
        doc['vault_id'] = 'another-vault'
        marker.write_text(json.dumps(doc))
        with self.assertRaisesRegex(V.VaultError, 'marker'):
            self.vault.status()
        with self.assertRaisesRegex(V.VaultError, 'another vault'):
            self.vault.register(self.disk)

    def test_resume_partial_transfer(self):
        real_copy = self.vault.copy_entries
        def interrupted(source, destination, entries, dirs, symlinks=()):
            real_copy(source, destination, entries[:1], dirs, symlinks)
            raise V.VaultError('simulated interruption')
        with patch.object(self.vault, 'copy_entries', side_effect=interrupted):
            with self.assertRaisesRegex(V.VaultError, 'interruption'):
                self.vault.archive(self.source, 'partial')
        partial = self.disk / 'partial/data/nested/edit.prproj'
        self.assertTrue(partial.exists())
        # A hard-killed process may leave its tool temporary outside payload; resume ignores it.
        orphan = self.disk / 'partial/.vault-copy-interrupted'
        orphan.write_bytes(b'incomplete staging bytes')
        inode = partial.stat().st_ino
        self.assertEqual(self.vault.archive(self.source, 'partial')['status'], 'archived')
        self.assertEqual(partial.stat().st_ino, inode)
        self.assertEqual(self.vault.verify('partial')['file_count'], 2)

    def test_conflicts_and_changed_source_are_never_overwritten(self):
        self.vault.archive(self.source, 'conflict')
        archived = self.disk / 'conflict/data/original.bin'
        archived.write_bytes(b'tampered')
        with self.assertRaisesRegex(V.VaultError, 'conflict'):
            self.vault.archive(self.source, 'conflict')
        self.assertEqual(archived.read_bytes(), b'tampered')
        with self.assertRaisesRegex(V.VaultError, 'integrity'):
            self.vault.verify('conflict')
        (self.source / 'original.bin').write_bytes(b'new source edition')
        with self.assertRaisesRegex(V.VaultError, 'changed source'):
            self.vault.archive(self.source, 'conflict')
        self.assertEqual(archived.read_bytes(), b'tampered')

    def test_restore_conflict_preflight_preserves_every_file(self):
        self.vault.archive(self.source, 'restore')
        dest = self.root / 'restore'
        dest.mkdir()
        (dest / 'original.bin').write_bytes(b'unrelated local original')
        with self.assertRaisesRegex(V.VaultError, 'conflict'):
            self.vault.restore('restore', dest)
        self.assertFalse((dest / 'nested').exists())
        self.assertEqual((dest / 'original.bin').read_bytes(), b'unrelated local original')

    def test_source_and_destination_symlinks_and_traversal_are_rejected(self):
        (self.root / 'outside').write_bytes(b'outside')
        (self.source / 'link').symlink_to(self.root / 'outside')
        with self.assertRaisesRegex(V.VaultError, 'symlink'):
            self.vault.archive(self.source, 'links')
        (self.source / 'link').unlink()
        outside = self.root / 'outside'
        outside.unlink()
        outside.mkdir()
        (self.disk / 'links').symlink_to(outside, target_is_directory=True)
        with self.assertRaises(V.VaultError):
            self.vault.archive(self.source, 'links')
        self.assertEqual(list(outside.iterdir()), [])
        for value in ('../escape', '/absolute', 'C:/escape', 'foo\\bar'):
            with self.assertRaises(V.VaultError):
                V.safe_relative(value)

    def test_data_extra_files_and_symlinks_fail_verification(self):
        self.vault.archive(self.source, 'verify')
        data = self.disk / 'verify/data'
        (data / 'extra').write_text('untracked')
        with self.assertRaisesRegex(V.VaultError, 'file count'):
            self.vault.verify('verify')
        (data / 'extra').unlink()
        (data / 'extra').symlink_to(self.source / 'original.bin')
        with self.assertRaisesRegex(V.VaultError, 'symlink'):
            self.vault.verify('verify')

    def test_internal_symlinks_preserved_external_adapter_explicitly_excluded(self):
        (self.source / 'AGENTS.md').symlink_to('original.bin')
        adapter = self.source / 'adapter'
        (self.root / 'global-skill').mkdir()
        adapter.symlink_to(self.root / 'global-skill')
        with self.assertRaisesRegex(V.VaultError, 'explicit --exclude'):
            self.vault.archive(self.source, 'adapters')
        self.vault.archive(self.source, 'adapters', exclude=['adapter'])
        manifest = json.loads((self.disk / 'adapters/manifest.json').read_text())
        self.assertEqual(manifest['symlinks'], [{'path': 'AGENTS.md', 'target': 'original.bin'}])
        self.assertEqual(manifest['exclusions'][0]['path'], 'adapter')
        self.assertEqual(manifest['exclusions'][0]['target'], str(self.root / 'global-skill'))
        restored = self.root / 'restored-links'
        self.vault.restore('adapters', restored)
        self.assertTrue((restored / 'AGENTS.md').is_symlink())
        self.assertEqual((restored / 'AGENTS.md').read_bytes(), b'original synthetic source')
        self.assertFalse((restored / 'adapter').exists())
        self.assertEqual(self.vault.verify('adapters')['status'], 'verified')

    def test_excluding_internal_link_target_is_refused(self):
        (self.source / 'AGENTS.md').symlink_to('original.bin')
        with self.assertRaisesRegex(V.VaultError, 'excluded|dangling'):
            self.vault.archive(self.source, 'excluded-target', exclude=['original.bin'])
        self.assertFalse((self.disk / 'excluded-target').exists())

    def test_verify_detects_missing_empty_directory_and_dangling_link(self):
        (self.source / 'AGENTS.md').symlink_to('original.bin')
        self.vault.archive(self.source, 'structure')
        data = self.disk / 'structure/data'
        (data / 'empty').rmdir()
        with self.assertRaisesRegex(V.VaultError, 'directory'):
            self.vault.verify('structure')
        (data / 'empty').mkdir()
        (data / 'AGENTS.md').unlink()
        (data / 'AGENTS.md').symlink_to('absent.bin')
        with self.assertRaises(V.VaultError):
            self.vault.verify('structure')

    def test_unreadable_source_walk_fails_closed(self):
        def unreadable(*args, **kwargs):
            if kwargs.get('onerror'):
                kwargs['onerror'](PermissionError('synthetic unreadable folder'))
            return iter(())
        with patch.object(V.os, 'walk', side_effect=unreadable):
            with self.assertRaisesRegex(V.VaultError, 'unreadable'):
                self.vault.archive(self.source, 'unreadable')
        self.assertFalse((self.disk / 'unreadable').exists())

    def test_identity_cache_keeps_mount_checks_and_inspects_uuid_at_boundaries(self):
        with patch.object(self.vault, 'inspector', wraps=self.vault.inspector) as inspect:
            self.vault.archive(self.source, 'cached')
        self.assertLessEqual(inspect.call_count, 3)
        with self.assertRaisesRegex(V.VaultError, 'disconnected'):
            with self.vault.locked():
                with patch.object(V.os.path, 'ismount', return_value=False):
                    self.vault.connected()

    def test_unrelated_archive_folder_is_not_adopted(self):
        folder = self.disk / 'unrelated'
        folder.mkdir(parents=True)
        (folder / 'personal.txt').write_text('retain')
        with self.assertRaisesRegex(V.VaultError, 'unrelated data'):
            self.vault.archive(self.source, 'unrelated')
        self.assertEqual((folder / 'personal.txt').read_text(), 'retain')

    def test_volume_inspector_requires_real_mount_uuid(self):
        completed = subprocess.CompletedProcess([], 0, plistlib.dumps({'MountPoint': str(self.disk), 'VolumeUUID': 'TEST-UUID'}))
        with patch.object(V.sys, 'platform', 'darwin'), patch.object(V.subprocess, 'run', return_value=completed), \
                patch.object(V.os.path, 'ismount', return_value=True):
            self.assertEqual(V.volume_identity(self.disk)['volume_uuid'], 'test-uuid')
        with patch.object(V.sys, 'platform', 'darwin'), patch.object(V.subprocess, 'run', return_value=completed), \
                patch.object(V.os.path, 'ismount', return_value=False):
            with self.assertRaisesRegex(V.VaultError, 'not mounted'):
                V.volume_identity(self.disk)
        missing_uuid = subprocess.CompletedProcess([], 0, plistlib.dumps({'MountPoint': str(self.disk)}))
        with patch.object(V.sys, 'platform', 'darwin'), patch.object(V.subprocess, 'run', return_value=missing_uuid):
            with self.assertRaisesRegex(V.VaultError, 'UUID'):
                V.volume_identity(self.disk)
        linux = subprocess.CompletedProcess([], 0, json.dumps({'filesystems': [{'target': str(self.disk), 'uuid': 'linux-uuid'}]}))
        with patch.object(V.sys, 'platform', 'linux'), patch.object(V.subprocess, 'run', return_value=linux), \
                patch.object(V.os.path, 'ismount', return_value=True):
            self.assertEqual(V.volume_identity(self.disk)['volume_uuid'], 'linux-uuid')

    def test_read_only_premiere_dependency_scan_gzip_and_xml(self):
        media = self.root / 'media clip.mov'
        media.write_bytes(b'synthetic media')
        project = self.source / 'scan.prproj'
        xml = ('<Project><FilePath>' + str(media) + '</FilePath><RelativePath>../missing.wav</RelativePath>'
               '<ActualMediaFilePath>C:\\source\\clip.mp4</ActualMediaFilePath>'
               '<PathURL>' + media.as_uri() + '</PathURL></Project>').encode()
        project.write_bytes(gzip.compress(xml))
        before = project.read_bytes()
        report = V.dependencies(project)
        self.assertEqual(report['dependency_count'], 4)
        self.assertEqual(report['missing_count'], 2)
        self.assertEqual(project.read_bytes(), before)
        plain = self.source / 'plain.prproj'
        plain.write_bytes(xml)
        self.assertEqual(V.dependencies(plain)['missing_count'], 2)
        output = self.root / 'dependency-report.json'
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(V.main(['dependencies', str(project), '--output', str(output)]), 0)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(V.main(['dependencies', str(project), '--output', str(output)]), 1)
        self.assertEqual(project.read_bytes(), before)


    # ------------------------------------------------------------ journal and ops
    def journal_events(self):
        return [json.loads(l) for l in (self.config.parent / V.JOURNAL).read_text().splitlines()]

    def test_operations_journal_records_finish_failure_and_interruption(self):
        self.vault.archive(self.source, 'journal')
        self.vault.verify('journal')
        with self.assertRaises(V.VaultError):
            self.vault.verify('absent-archive')
        events = self.journal_events()
        self.assertEqual([e['event'] for e in events if e['operation'] == 'archive'], ['started', 'finished'])
        self.assertIn('vault.py archive', events[0]['resume'])
        pending = self.vault.journal.unfinished()
        self.assertEqual([(o['operation'], o['state']) for o in pending], [('verify', 'failed')])
        # A hard-killed process leaves only its start record; a dead PID reads as interrupted.
        self.vault.journal.append({'op_id': 'crashed', 'operation': 'restore', 'event': 'started', 'at': V.now(),
                                   'pid': 999999999, 'host': V.socket.gethostname(), 'args': {'archive': 'journal'},
                                   'resume': 'vault.py restore ...'})
        states = {o['operation']: o['state'] for o in self.vault.journal.unfinished()}
        self.assertEqual(states['restore'], 'interrupted')
        # A later successful run of the same operation resolves the earlier failure.
        (self.disk / 'absent-archive').mkdir()
        self.vault.archive(self.source, 'absent-archive')
        self.vault.verify('absent-archive')
        self.assertNotIn('verify', {o['operation'] for o in self.vault.journal.unfinished()})
        with open(self.config.parent / V.JOURNAL, 'a') as torn:
            torn.write('{"op_id": "torn"')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(V.main(['ops', '--config', str(self.config)]), 0)
        self.assertEqual(json.loads(out.getvalue())['operations'][0]['operation'], 'restore')

    def test_every_command_fails_cleanly_when_disconnected_without_creating_paths(self):
        self.vault.archive(self.source, 'present')
        plan = self.root / 'plan.json'
        self.vault.reclaim_plan(self.source, 'present', plan)
        confirm_code = json.loads(plan.read_text())['token']
        shutil.move(str(self.disk), str(self.root / 'unplugged'))
        calls = {'status': lambda: self.vault.status(), 'verify': lambda: self.vault.verify('present'),
                 'archive': lambda: self.vault.archive(self.source, 'other'),
                 'restore': lambda: self.vault.restore('present', self.root / 'r'),
                 'reclaim-plan': lambda: self.vault.reclaim_plan(self.source, 'present', self.root / 'p2.json'),
                 'reclaim-apply': lambda: self.vault.reclaim_apply(plan, confirm_code, trash_dir=self.root)}
        for name, call in calls.items():
            with self.subTest(name), self.assertRaisesRegex(V.VaultError, 'disconnected'):
                call()
        self.assertFalse(self.disk.exists())
        self.assertFalse((self.root / 'r').exists())
        self.assertTrue((self.source / 'original.bin').exists())
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(V.main(['status', '--config', str(self.config)]), 1)
        self.assertIn('Film Vault disconnected', err.getvalue())
        self.assertIn('no substitute folder', err.getvalue())
        # A plain folder recreated at the path is not a mounted volume and is never used.
        self.disk.mkdir()
        with patch.object(V.os.path, 'ismount', return_value=False):
            with self.assertRaisesRegex(V.VaultError, 'not a mounted volume'):
                self.vault.status()
        with self.assertRaisesRegex(V.VaultError, 'marker is missing'):
            self.vault.status()
        self.assertEqual(list(self.disk.iterdir()), [])
        with self.assertRaisesRegex(V.VaultError, 'no Film Vault registered'):
            V.Vault(self.root / 'none/vault.json').status()

    def test_disconnect_mid_operation_is_reported_as_resumable(self):
        real = self.vault.copy_entries
        def unplug(*args, **kwargs):
            shutil.move(str(self.disk), str(self.root / 'gone'))
            raise FileNotFoundError('synthetic I/O failure')
        with patch.object(self.vault, 'copy_entries', side_effect=unplug):
            with self.assertRaisesRegex(V.VaultError, 'rerun the same command to resume'):
                self.vault.archive(self.source, 'midway')
        self.assertFalse(self.disk.exists())
        self.assertEqual(self.vault.journal.unfinished()[0]['state'], 'failed')

    # ------------------------------------------------------------ relink
    def make_project(self, old_root, gzip_it=True):
        clip = f'{old_root}/footage/clip 01.mov'
        xml = ('<?xml version="1.0" encoding="UTF-8"?>\n<PremiereData Version="3">'
               f'<Media><FilePath>{clip}</FilePath><ActualMediaFilePath>{clip}</ActualMediaFilePath>'
               f'<RelativePath>../footage/clip 01.mov</RelativePath></Media>'
               f'<Media><PathURL>file://{V.urllib.parse.quote(old_root + "/audio/score & mix.wav")}</PathURL></Media>'
               '<Media><FilePath>/Elsewhere/library/sfx.wav</FilePath></Media>'
               '<Media><FilePath>C:\\\\Editing\\\\clip.mp4</FilePath></Media>'
               '<Title>Kept &amp; unchanged</Title></PremiereData>').encode()
        project = self.root / 'restored/edit.prproj'
        project.parent.mkdir(exist_ok=True)
        project.write_bytes(gzip.compress(xml) if gzip_it else xml)
        return project

    def test_relink_rewrites_a_copy_and_reports_every_reference(self):
        new_root = self.root / 'restored'
        (new_root / 'footage').mkdir(parents=True)
        (new_root / 'footage/clip 01.mov').write_bytes(b'clip')
        project = self.make_project('/Volumes/Old Drive/Old Production')
        before = project.read_bytes()
        output = self.root / 'restored/edit relinked v01.prproj'
        result = self.vault.relink(project, '/Volumes/Old Drive/Old Production', str(new_root), output)
        self.assertEqual(project.read_bytes(), before)
        self.assertEqual(result['verification'], 'offline')
        self.assertIn('not been reopened in Premiere', result['limitations'][0])
        self.assertEqual(result['rewritten_count'], 3)
        self.assertEqual(result['unmatched_count'], 2)
        self.assertEqual(len(result['relative']), 1)
        self.assertEqual(result['missing_after_rewrite'], [new_root.as_uri().replace('%20', '%20') + '/audio/score%20%26%20mix.wav'])
        text = gzip.decompress(output.read_bytes()).decode()
        self.assertIn(f'<FilePath>{new_root}/footage/clip 01.mov</FilePath>', text)
        self.assertNotIn('Old Production', text)
        self.assertIn('Kept &amp; unchanged', text)
        self.assertIn('/Elsewhere/library/sfx.wav', text)
        self.assertEqual(V.dependencies(output)['missing_count'], 4)  # wav, sfx, Windows path, relative from new folder
        with self.assertRaisesRegex(V.VaultError, 'already exists'):
            self.vault.relink(project, '/Volumes/Old Drive/Old Production', str(new_root), output)
        with self.assertRaisesRegex(V.VaultError, 'in place|already exists'):
            self.vault.relink(project, '/a', '/b', project)
        plain = self.make_project('/old', gzip_it=False)
        out2 = self.root / 'plain-relinked.prproj'
        self.assertFalse(self.vault.relink(plain, '/old', '/new', out2)['gzip'])
        self.assertIn(b'<FilePath>/new/footage/clip 01.mov</FilePath>', out2.read_bytes())

    def test_relink_publishes_on_a_volume_without_hard_links_or_exclusive_rename(self):
        # native acceptance 2026-12-11: macOS exFAT refuses both (ENOTSUP); the relinked copy must still be written
        import errno
        import exclusive_publish as EP
        new_root = self.root / 'restored'
        (new_root / 'footage').mkdir(parents=True)
        project = self.make_project('/Volumes/Old Drive/Old Production')
        output = new_root / 'edit relinked.prproj'
        nolink = OSError(errno.ENOTSUP, 'Operation not supported')
        with patch.object(EP.os, 'link', side_effect=nolink), patch.object(EP, 'rename_exclusive', side_effect=nolink):
            self.vault.relink(project, '/Volumes/Old Drive/Old Production', str(new_root), output)
            self.assertIn(f'<FilePath>{new_root}/footage/clip 01.mov</FilePath>',
                          gzip.decompress(output.read_bytes()).decode())
            self.assertEqual([p.name for p in new_root.iterdir() if p.name.startswith('.')], [])
            with self.assertRaisesRegex(V.VaultError, 'already exists'):
                self.vault.relink(project, '/Volumes/Old Drive/Old Production', str(new_root), output)

    def test_relink_preserves_url_options_and_refuses_paths_that_escape_the_restore(self):
        old = '/old'
        restored = self.root / 'Restored #1'
        restored.mkdir()
        source = self.root / 'references.prproj'
        output = self.root / 'relinked.prproj'
        (restored / 'clip.mov').write_bytes(b'clip')
        template = '<PremiereData><Media><PathURL>{}</PathURL></Media></PremiereData>'
        source.write_text(template.format('file:///old/clip.mov?media=1#video'))
        self.vault.relink(source, old, str(restored), output)
        self.assertIn('Restored%20%231/clip.mov?media=1#video', output.read_text())
        output.unlink()

        (restored / 'alias.mov').symlink_to(self.root / 'outside.mov')
        for raw in ('file:///old/%2E%2E/outside.mov', 'file:///old/alias.mov'):
            source.write_text(template.format(raw))
            with self.assertRaisesRegex(V.VaultError, 'escapes'):
                self.vault.relink(source, old, str(restored), output)
            self.assertFalse(output.exists())

    def test_relink_refuses_projects_on_the_vault(self):
        self.vault.archive(self.source, 'relink-archive')
        archived = self.disk / 'relink-archive/data/nested/edit.prproj'
        with self.assertRaisesRegex(V.VaultError, 'inside the vault'):
            self.vault.relink(archived, '/a', '/b', self.root / 'out.prproj')
        project = self.make_project('/old')
        with self.assertRaisesRegex(V.VaultError, 'inside the vault'):
            self.vault.relink(project, '/old', '/new', self.disk / 'out.prproj')
        self.assertFalse((self.disk / 'out.prproj').exists())

    # ------------------------------------------------------------ reclaim
    def reclaim_fixture(self):
        clip = self.source / 'footage/clip.mov'
        clip.parent.mkdir()
        clip.write_bytes(b'camera original')
        (self.source / 'footage/loose.mov').write_bytes(b'unreferenced take')
        (self.source / 'footage/._loose.mov').write_bytes(b'appledouble')
        project = self.source / 'nested/edit.prproj'
        project.write_bytes(gzip.compress(f'<P><FilePath>{clip}</FilePath></P>'.encode()))
        self.vault.archive(self.source, 'reclaim')
        (self.source / 'original.bin').write_bytes(b'ORIGINAL synthetic source')  # same size, new bytes
        (self.source / 'new-notes.txt').write_text('not archived')
        trash = self.root / 'Trash'
        trash.mkdir()
        return clip, trash

    def plan(self, name='plan.json', **kw):
        path = self.root / name
        return path, self.vault.reclaim_plan(self.source, 'reclaim', path, **kw)['token']

    def test_reclaim_plan_lists_only_identical_unreferenced_files_and_changes_nothing(self):
        clip, _ = self.reclaim_fixture()
        plan_path, confirm_code = self.plan()
        plan = json.loads(plan_path.read_text())
        self.assertEqual([c['path'] for c in plan['candidates']], ['footage/loose.mov'])
        reasons = {e['path']: e['reason'] for e in plan['excluded']}
        self.assertIn('checksum differs', reasons['original.bin'])
        self.assertIn('not in the verified archive', reasons['new-notes.txt'])
        self.assertIn('referenced by a Premiere project', reasons['footage/clip.mov'])
        self.assertIn('Premiere project', reasons['nested/edit.prproj'])
        self.assertIn('AppleDouble', reasons['footage/._loose.mov'])
        self.assertEqual(plan['logical_bytes'], len(b'unreferenced take'))
        self.assertIn('APFS', plan['apfs_caveat'])
        self.assertTrue(clip.exists())
        with self.assertRaisesRegex(V.VaultError, 'already exists'):
            self.plan()
        everything = json.loads(self.plan('all.json', include_project_media=True)[0].read_text())
        refs = {c['path']: c['prproj_referenced_by'] for c in everything['candidates']}
        self.assertEqual(refs['footage/clip.mov'], [str(self.source / 'nested/edit.prproj')])
        self.assertIn('nested/edit.prproj', refs)
        self.assertEqual(self.vault.reclaim_plan(self.source, 'reclaim', self.root / 'only.json', only=['nested'],
                                                 include_project_media=True)['file_count'], 1)

    def test_reclaim_plan_scans_extra_project_roots_for_references(self):
        self.reclaim_fixture()
        later = self.root / 'Later Production'
        later.mkdir()
        loose = self.source / 'footage/loose.mov'
        (later / 'reuse.prproj').write_bytes(f'<P><FilePath>{loose}</FilePath></P>'.encode())
        plan_path, _ = self.plan(project_roots=[later])
        plan = json.loads(plan_path.read_text())
        self.assertEqual(plan['candidates'], [])
        self.assertEqual(plan['reference_scan']['projects_scanned'], 2)

    def test_reclaim_plan_matches_references_across_case_and_unicode_forms(self):
        # A project may store a path with different case or Unicode normalization than the
        # file on a case-insensitive macOS volume; it must still protect that file.
        import unicodedata
        self.reclaim_fixture()
        name = unicodedata.normalize('NFD', 'Café.mov')
        (self.source / 'footage' / name).write_bytes(b'accented take')
        self.vault.archive(self.source, 'reclaim-2')
        stored = unicodedata.normalize('NFC', str(self.source / 'FOOTAGE' / 'LOOSE.MOV'))
        accented = unicodedata.normalize('NFC', str(self.source / 'footage' / 'Café.mov'))
        (self.source / 'nested/edit.prproj').write_bytes(
            f'<P><FilePath>{stored}</FilePath><FilePath>{accented}</FilePath></P>'.encode())
        path = self.root / 'folded.json'
        self.vault.reclaim_plan(self.source, 'reclaim-2', path)
        plan = json.loads(path.read_text())
        candidates = {unicodedata.normalize('NFC', c['path']) for c in plan['candidates']}
        self.assertFalse(candidates & {'footage/loose.mov', 'footage/Café.mov'})
        reasons = {unicodedata.normalize('NFC', e['path']): e['reason'] for e in plan['excluded']}
        self.assertIn('referenced by a Premiere project', reasons['footage/loose.mov'])
        self.assertIn('referenced by a Premiere project', reasons['footage/Café.mov'])

    def test_reclaim_token_is_keyed_and_plan_edits_are_refused(self):
        self.reclaim_fixture()
        plan_path, confirm_code = self.plan()
        with self.assertRaisesRegex(V.VaultError, 'token'):
            self.vault.reclaim_apply(plan_path, 'wrong', trash_dir=self.root / 'Trash')
        edited = json.loads(plan_path.read_text())
        edited['candidates'].append(dict(edited['candidates'][0], path='original.bin'))
        key = b'guess'
        edited['token'] = V.plan_token(edited, key)  # recomputing without the private key does not help
        tampered = self.root / 'tampered.json'
        tampered.write_text(json.dumps(edited))
        with self.assertRaisesRegex(V.VaultError, 'edited'):
            self.vault.reclaim_apply(tampered, edited['token'], trash_dir=self.root / 'Trash')
        other = V.Vault(self.root / 'other-home/vault.json', inspector=self.vault.inspector)
        with self.assertRaisesRegex(V.VaultError, 'key missing'):
            other.reclaim_apply(plan_path, confirm_code, trash_dir=self.root / 'Trash')
        self.assertTrue((self.source / 'footage/loose.mov').exists())

    def test_reclaim_apply_reverifies_and_moves_to_trash(self):
        clip, trash = self.reclaim_fixture()
        plan_path, confirm_code = self.plan(include_project_media=True)
        (self.source / 'nested/edit.prproj').write_bytes(b'saved again')
        result = self.vault.reclaim_apply(plan_path, confirm_code, trash_dir=trash)
        self.assertEqual((result['trashed'], result['skipped']), (2, 1))
        self.assertFalse(clip.exists())
        parked = trash / f'Film Vault reclaim {confirm_code}/footage/clip.mov'
        self.assertEqual(parked.read_bytes(), b'camera original')
        self.assertTrue((self.disk / 'reclaim/data/footage/clip.mov').is_file())
        self.assertEqual((self.source / 'nested/edit.prproj').read_bytes(), b'saved again')
        actions = [e for e in self.journal_events() if e['event'] == 'action']
        self.assertEqual({a['action'] for a in actions}, {'trashed', 'skipped'})
        again = self.vault.reclaim_apply(plan_path, confirm_code, trash_dir=trash)
        self.assertEqual(again['already_done'], 2)

    def test_reclaim_reuses_journalled_digests_only_for_unchanged_files(self):
        clip, trash = self.reclaim_fixture()
        journal = V.HashJournal(self.root / 'digests.jsonl')
        plan_path, confirm_code = self.plan('j.json', include_project_media=True, hasher=journal)
        first = journal.hashed
        self.assertGreater(first, 0)
        again = V.HashJournal(self.root / 'digests.jsonl')
        self.plan('j2.json', include_project_media=True, hasher=again)
        self.assertEqual(again.hashed, 0)                       # nothing changed: every digest reused
        self.assertGreater(again.reused, 0)
        clip.write_bytes(b'camera originaX')                    # same size, new bytes, new ctime: hashed again
        apply_journal = V.HashJournal(self.root / 'digests.jsonl')
        result = self.vault.reclaim_apply(plan_path, confirm_code, trash_dir=trash, hasher=apply_journal)
        self.assertTrue(clip.exists())                          # changed since the plan: never moved (caught by its
                                                                # signature before any digest is consulted)
        self.assertGreaterEqual(result['skipped'], 1)

    def test_reclaim_apply_rescans_project_references(self):
        # issue #12: references are read again at apply time, not taken from the plan
        _, trash = self.reclaim_fixture()
        plan_path, confirm_code = self.plan()
        loose = self.source / 'footage/loose.mov'
        later = self.source / 'later.prproj'
        later.write_bytes(gzip.compress(f'<P><FilePath>{loose}</FilePath></P>'.encode()))
        with self.assertRaisesRegex(V.VaultError, 'after the plan'):
            self.vault.reclaim_apply(plan_path, confirm_code, trash_dir=trash)
        self.assertTrue(loose.exists())
        # a project copied in with an older modification time is not caught by age: its reference still protects
        created = V.dt.datetime.fromisoformat(json.loads(plan_path.read_text())['created_at']).timestamp()
        os.utime(later, (created - 60, created - 60))
        result = self.vault.reclaim_apply(plan_path, confirm_code, trash_dir=trash)
        self.assertEqual((result['trashed'], result['skipped']), (0, 1))
        self.assertTrue(loose.exists())
        skipped = [e for e in self.journal_events() if e.get('action') == 'skipped']
        self.assertIn('at apply time', skipped[-1]['reason'])

    def test_reclaim_apply_skips_when_vault_copy_no_longer_matches(self):
        _, trash = self.reclaim_fixture()
        plan_path, confirm_code = self.plan()
        (self.disk / 'reclaim/data/footage/loose.mov').write_bytes(b'damaged vault')
        result = self.vault.reclaim_apply(plan_path, confirm_code, trash_dir=trash)
        self.assertEqual((result['trashed'], result['skipped']), (0, 1))
        self.assertTrue((self.source / 'footage/loose.mov').exists())

    def test_reclaim_apply_detects_a_write_during_verification(self):
        _, trash = self.reclaim_fixture()
        plan_path, confirm_code = self.plan()
        loose = self.source / 'footage/loose.mov'
        real = V.sha256
        def racing(path):
            digest = real(path)
            if Path(path) == loose:
                loose.write_bytes(b'NEW UNARCHIVED WORK')  # in place, after the local hash
            return digest
        with patch.object(V, 'sha256', racing):
            result = self.vault.reclaim_apply(plan_path, confirm_code, permanent=True)
        self.assertEqual((result['removed'], result['skipped']), (0, 1))
        self.assertEqual(loose.read_bytes(), b'NEW UNARCHIVED WORK')

    def test_reclaim_apply_trash_location_and_cross_device_handling(self):
        _, trash = self.reclaim_fixture()
        plan_path, confirm_code = self.plan()
        with self.assertRaisesRegex(V.VaultError, 'trash-dir') as caught:
            self.vault.reclaim_apply(plan_path, confirm_code, trash_dir=self.root / 'no-trash')
        self.assertNotIn('--permanent', str(caught.exception))
        # A Trash reached through a symlinked ancestor is resolved first.
        alias = self.root / 'alias'
        alias.symlink_to(self.root)
        real_link = V.os.link
        def exdev(a, b):
            raise OSError(V.errno.EXDEV, 'Invalid cross-device link')
        with patch.object(V.os, 'link', exdev):
            result = self.vault.reclaim_apply(plan_path, confirm_code, trash_dir=alias / 'Trash')
        self.assertEqual((result['trashed'], result['skipped']), (0, 1))
        self.assertTrue((self.source / 'footage/loose.mov').exists())
        result = self.vault.reclaim_apply(plan_path, confirm_code, trash_dir=alias / 'Trash')
        self.assertEqual(result['trashed'], 1)

    def test_default_trash_uses_the_source_volume(self):
        mount = self.root / 'External'
        (mount / '.Trashes').mkdir(parents=True)
        source = mount / 'Film'
        source.mkdir()
        devices = {str(self.root / 'home/.Trash'): 1}
        (self.root / 'home/.Trash').mkdir(parents=True)
        with patch.object(V.sys, 'platform', 'darwin'), patch.object(V.Path, 'home', return_value=self.root / 'home'), \
                patch.object(V, '_device', side_effect=lambda p: devices.get(str(p), 2)), \
                patch.object(V.os.path, 'ismount', side_effect=lambda p: Path(p) == mount):
            trash = V.default_trash(source)
        self.assertEqual(trash, mount / '.Trashes' / str(os.getuid()))
        self.assertEqual(trash.stat().st_mode & 0o777, 0o700)

    def test_reclaim_apply_permanent_only_when_requested(self):
        _, _ = self.reclaim_fixture()
        plan_path, confirm_code = self.plan()
        result = self.vault.reclaim_apply(plan_path, confirm_code, permanent=True)
        self.assertEqual(result['removed'], 1)
        self.assertFalse((self.source / 'footage/loose.mov').exists())
        self.assertEqual(list((self.source / 'footage').glob('.vault-reclaim-*')), [])
        self.assertTrue((self.disk / 'reclaim/data/footage/loose.mov').is_file())

    # ------------------------------------------------------------ QA regressions
    def test_archive_inside_another_envelope_is_refused(self):
        self.vault.archive(self.source, 'films/one')
        other = self.root / 'other'
        other.mkdir()
        (other / 'x').write_bytes(b'x')
        with self.assertRaisesRegex(V.VaultError, 'inside another archive'):
            self.vault.archive(other, 'films/one/data/nested')
        with self.assertRaisesRegex(V.VaultError, 'nonempty'):
            self.vault.archive(other, 'films')
        self.assertEqual(self.vault.verify('films/one')['status'], 'verified')

    def test_relink_decodes_entities_and_refuses_vault_targets(self):
        project = self.root / 'entities.prproj'
        project.write_text('<?xml version="1.0"?><P><FilePath>/old/Rick&apos;s clip.mov</FilePath>'
                           '<FilePath>/old/A &amp; B.mov</FilePath><FilePath>/old/caf&#233;.mov</FilePath></P>')
        out = self.root / 'entities-relinked.prproj'
        result = V.relink(project, '/old', '/new', out)
        import xml.etree.ElementTree as ET
        self.assertEqual([e.text for e in ET.parse(out).iter('FilePath')],
                         ["/new/Rick's clip.mov", '/new/A & B.mov', '/new/café.mov'])
        self.assertEqual(result['rewritten'][0]['new'], "/new/Rick's clip.mov")
        with self.assertRaisesRegex(V.VaultError, 'points into the vault'):
            self.vault.relink(project, '/old', str(self.disk / 'films'), self.root / 'into-vault.prproj')
        self.assertFalse((self.root / 'into-vault.prproj').exists())

    def test_restore_stages_inside_destination(self):
        self.vault.archive(self.source, 'staged')
        dest = self.root / 'staged-restore'
        seen = []
        real = V.tempfile.mkstemp
        def spy(*a, **k):
            seen.append(Path(k['dir']))
            return real(*a, **k)
        with patch.object(V.tempfile, 'mkstemp', side_effect=spy):
            self.vault.restore('staged', dest)
        self.assertTrue(all(d == dest / V.STAGING for d in seen if d.name == V.STAGING or d == dest.parent))
        self.assertNotIn(dest.parent, seen)
        self.assertFalse((dest / V.STAGING).exists())

class StreamingHashAndResumableJournal(unittest.TestCase):
    """Long verifications hash in bounded memory and can resume without trusting a changed file."""
    def test_streaming_digest_matches_hashlib_across_chunk_boundaries(self):
        import hashlib
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'big.bin'
            data = os.urandom(V.HASH_CHUNK * 2 + 123)
            f.write_bytes(data)
            self.assertEqual(V.sha256(f), hashlib.sha256(data).hexdigest())
            (Path(d) / 'empty').write_bytes(b'')
            self.assertEqual(V.sha256(Path(d) / 'empty'), hashlib.sha256(b'').hexdigest())

    def test_an_interrupted_run_reuses_only_unchanged_recent_digests(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / 'a.mov', Path(d) / 'b.mov'
            a.write_bytes(b'one' * 1000)
            b.write_bytes(b'two' * 1000)
            jpath = Path(d) / 'j' / 'journal.jsonl'
            clock = [1000.0]
            j1 = V.HashJournal(jpath, max_age_s=3600, now=lambda: clock[0])
            ha, hb = j1(a), j1(b)
            self.assertEqual((j1.hashed, j1.reused), (2, 0))
            with jpath.open('a') as f:
                f.write('{"path": "torn')                      # an interruption mid-write
            b.write_bytes(b'TWO' * 1000)                         # same size, new content
            j2 = V.HashJournal(jpath, max_age_s=3600, now=lambda: clock[0] + 10)
            self.assertEqual(j2(a), ha)
            self.assertNotEqual(j2(b), hb)                       # changed file: hashed again, never trusted
            self.assertEqual(j2(b), V.sha256(b))
            self.assertEqual((j2.reused, j2.hashed), (2, 1))     # a reused; b hashed once, then reused
            j3 = V.HashJournal(jpath, max_age_s=3600, now=lambda: clock[0] + 7200)
            j3(a)
            self.assertEqual((j3.reused, j3.hashed), (0, 1))     # too old: hashed again

    def test_verify_files_uses_the_given_hasher(self):
        calls = []
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d).resolve() / 'env'
            (folder / 'data').mkdir(parents=True)
            f = folder / 'data' / 'x.bin'
            f.write_bytes(b'abc')
            doc = {'entries': [{'path': 'x.bin', 'size': 3, 'sha256': V.sha256(f)}], 'directories': [],
                   'file_count': 1, 'total_bytes': 3}
            vault = V.Vault.__new__(V.Vault)
            def hasher(p):
                calls.append(Path(p).name)
                return V.sha256(p)
            self.assertEqual(V.Vault.verify_files(vault, folder, doc, check_identity=False, hasher=hasher)['status'],
                             'verified')
            self.assertEqual(calls, ['x.bin'])


class ExclusiveJsonWithoutHardLinks(unittest.TestCase):
    """exFAT has no hard links (Errno 45): an exclusive JSON write falls back to an exclusive create."""
    def test_exclusive_write_falls_back_and_still_never_overwrites(self):
        import errno as _errno
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / 'plan.json'
            with patch.object(V.os, 'link', side_effect=OSError(_errno.ENOTSUP, 'Operation not supported')):
                V.write_json(target, {'a': 1}, exclusive=True)
                self.assertEqual(json.loads(target.read_text()), {'a': 1})
                with self.assertRaises(FileExistsError):
                    V.write_json(target, {'a': 2}, exclusive=True)
            self.assertEqual(json.loads(target.read_text()), {'a': 1})
            self.assertEqual([x.name for x in Path(d).iterdir()], ['plan.json'])   # no temp file left


class RenamedVolume(unittest.TestCase):
    """The vault volume is renamed (same UUID, new mount point): found by UUID, then relinked on request."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = patch.object(V.os.path, 'ismount', return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.base = Path(self.tmp.name).resolve()
        self.old, self.new = self.base / 'Volumes' / 'Film Vault', self.base / 'Volumes' / 'Archive 2048'
        self.old.mkdir(parents=True)
        self.uuid = '9d14829d-0000-4beb-89ed-000000000001'
        self.mounted = {'path': self.old}
        self.inspector = lambda path: {'mount_point': str(self.mounted['path']), 'volume_uuid': self.uuid}
        self.locator = lambda uuid: str(self.mounted['path']) if uuid == self.uuid else None
        self.home = self.base / 'home'
        self.config = self.home / 'vault.json'
        (self.old / 'Archive').mkdir()
        V.Vault(self.config, inspector=self.inspector).register(self.old / 'Archive')
        self.vault = V.Vault(self.config, inspector=self.inspector, locator=self.locator)
        src = self.base / 'Productions' / 'Film A'
        (src / 'exports').mkdir(parents=True)
        (src / 'exports' / 'master.mov').write_bytes(b'master')
        self.vault.archive(src / 'exports' / 'master.mov', 'Relocated/Film A')
        moved = self.old / 'Archive' / 'Relocated/Film A/data/master.mov'
        (src / 'exports' / 'master.mov').unlink()
        (src / 'exports' / 'master.mov').symlink_to(moved)                 # a relocated file
        self.policy = self.home / 'storage-policy.json'
        self.policy.write_text(json.dumps({'paths': {'scratch': str(self.old / 'Scratch')},
                                           'production_roots': [str(self.base / 'Productions')]}))
        (self.old / 'Archive' / 'Relocated/Film A/lifecycle.json').write_text(
            json.dumps({'note': str(self.old / 'Archive' / 'Relocated/Film A')}))
        self.src = src
        self.old.rename(self.new)                                           # the director renames the volume
        self.mounted['path'] = self.new

    def test_vault_is_found_by_uuid_under_its_new_name(self):
        root, cfg = self.vault.connected()
        self.assertEqual(root, self.new / 'Archive')
        self.assertEqual(cfg['moved']['from'], str(self.old))
        self.assertEqual(self.vault.verify('Relocated/Film A')['status'], 'verified')
        self.assertFalse(self.old.exists())                                 # no substitute folder was created

    def test_unmounted_uuid_says_so(self):
        self.mounted['path'] = None
        with self.assertRaisesRegex(V.VaultError, 'is not mounted anywhere'):
            V.Vault(self.config, inspector=self.inspector, locator=lambda u: None).connected()

    def test_storage_preflight_explains_the_rename(self):
        S = importlib.util.module_from_spec(importlib.util.spec_from_file_location('storage', ROOT / 'scripts/storage.py'))
        sys.path.insert(0, str(ROOT / 'scripts'))
        S.__spec__.loader.exec_module(S)
        v = S.vault_check(self.config, self.inspector, self.locator)
        self.assertEqual(v['state'], 'connected')
        self.assertIn('relink-mount --from "%s" --to "%s"' % (self.old, self.new), v['why'])

    def test_relink_mount_dry_run_then_apply(self):
        dry = V.relink_mount(self.config, self.old, self.new, scan=[self.base / 'Productions'],
                             json_files=[self.policy], inspector=self.inspector)
        self.assertFalse(dry['applied'])
        self.assertEqual((dry['json_files'], dry['symlinks'], dry['missing_targets']), (3, 1, []))
        self.assertEqual(json.loads(self.config.read_text())['mount_point'], str(self.old))   # nothing changed
        res = V.relink_mount(self.config, self.old, self.new, apply=True, scan=[self.base / 'Productions'],
                             json_files=[self.policy], inspector=self.inspector)
        self.assertTrue(res['applied'])
        cfg = json.loads(self.config.read_text())
        self.assertEqual((cfg['root'], cfg['mount_point']), (str(self.new / 'Archive'), str(self.new)))
        self.assertEqual(json.loads(self.policy.read_text())['paths']['scratch'], str(self.new / 'Scratch'))
        link = self.src / 'exports' / 'master.mov'
        self.assertEqual(link.read_bytes(), b'master')
        self.assertTrue(os.readlink(link).startswith(str(self.new)))
        self.assertEqual(json.loads((self.new / 'Archive/Relocated/Film A/lifecycle.json').read_text())['note'],
                         str(self.new / 'Archive/Relocated/Film A'))
        self.assertEqual(self.vault.verify('Relocated/Film A')['status'], 'verified')    # manifest still valid
        log = (self.home / V.RELINK_MOUNT_LOG).read_text().splitlines()
        self.assertEqual(len(log), 4)
        self.assertTrue(list(self.home.glob('vault.json.pre-relink-mount.*')))
        root, cfg = V.Vault(self.config, inspector=self.inspector).connected()
        self.assertNotIn('moved', cfg)

    def test_relink_mount_ignores_an_empty_leftover_old_folder(self):
        self.old.mkdir(parents=True)                    # macOS can leave the empty mount-point folder behind
        with patch.object(V.os.path, 'ismount', side_effect=lambda p: Path(p) != self.old):
            res = V.relink_mount(self.config, self.old, self.new, inspector=self.inspector)
        self.assertFalse(res['applied'])
        self.assertTrue(self.old.is_dir())              # left alone, never removed

    def test_relink_mount_skips_links_in_protected_productions(self):
        pol = json.loads(self.policy.read_text())
        pol['protected_productions'] = ['Film A']
        self.policy.write_text(json.dumps(pol))
        with patch.dict(os.environ, {'FILM_EDITOR_STORAGE_POLICY': str(self.policy)}):
            res = V.relink_mount(self.config, self.old, self.new, apply=True, scan=[self.base / 'Productions'],
                                 inspector=self.inspector)
        self.assertEqual(res['symlinks'], 0)
        self.assertEqual(len(res['protected_skipped']), 1)
        self.assertTrue(os.readlink(self.src / 'exports' / 'master.mov').startswith(str(self.old)))   # untouched

    def test_locate_volume_is_cached_briefly(self):
        V._LOCATE_CACHE.clear()
        with patch.object(V, '_locate_volume', return_value='/Volumes/X') as m:
            self.assertEqual((V.locate_volume('U-1'), V.locate_volume('u-1')), ('/Volumes/X', '/Volumes/X'))
        self.assertEqual(m.call_count, 1)
        V._LOCATE_CACHE.clear()

    def test_relink_mount_is_idempotent(self):
        kw = dict(scan=[self.base / 'Productions'], json_files=[self.policy], inspector=self.inspector)
        V.relink_mount(self.config, self.old, self.new, apply=True, **kw)
        again = V.relink_mount(self.config, self.old, self.new, **kw)
        self.assertEqual((again['json_files'], again['symlinks'], again['changes']), (0, 0, []))
        self.assertTrue(V.relink_mount(self.config, self.old, self.new, apply=True, **kw)['applied'])
        self.assertEqual(len((self.home / V.RELINK_MOUNT_LOG).read_text().splitlines()), 4)   # nothing new logged

    def test_relink_mount_refusals(self):
        with self.assertRaisesRegex(V.VaultError, 'not the registered volume'):
            V.relink_mount(self.config, self.old, self.new,
                           inspector=lambda p: {'mount_point': str(self.new), 'volume_uuid': 'other'})
        self.old.mkdir(parents=True)
        (self.old / 'something').write_text('x')
        with self.assertRaisesRegex(V.VaultError, 'still exists'):
            V.relink_mount(self.config, self.old, self.new, inspector=self.inspector)
        (self.old / 'something').unlink()
        self.old.rmdir()
        (self.new / 'Archive/Relocated/Film A/data/master.mov').unlink()
        with self.assertRaisesRegex(V.VaultError, 'missing on'):
            V.relink_mount(self.config, self.old, self.new, apply=True, scan=[self.base / 'Productions'],
                           inspector=self.inspector)
        self.assertEqual(json.loads(self.config.read_text())['mount_point'], str(self.old))   # nothing changed


if __name__ == '__main__':
    unittest.main()
