"""Private continuity snapshots against isolated ledgers, Git checkouts and process observations."""

import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import session
import session_checkpoint as checkpoint


class Recovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for name, value in (('DATA', self.root / 'data'), ('PREMIERE_LEASE', self.root / 'data/premiere.json')):
            patcher = mock.patch.object(session, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.owner = dict(harness='claude-code', pid=10, pid_started='original', thread_id=None)
        self.replacement = dict(harness='codex', pid=11, pid_started='new', thread_id='new-thread')
        self.path = checkpoint.location('continuity')

    def save(self, who=None, **args):
        return checkpoint.snapshot(self.path, who or self.owner, identity='Harness', initiative='production acceptance',
                                   boundary='integration', next_operation='Check the merged candidate', **args)

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.root), *args], check=True, capture_output=True, text=True).stdout.strip()

    def test_recovery_rechecks_git_paths_and_keeps_private_content_out_of_the_checkpoint(self):
        self.git('init', '-q')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.com', 'commit', '--allow-empty', '-qm', 'Fixture')
        artifact = self.root / 'probe.txt'
        artifact.write_text('private content')
        doc = self.save(worktree=self.root, verified=self.git('rev-parse', 'HEAD'), artifacts=[artifact])
        self.assertIn('?? probe.txt', doc['git']['changes'])
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertNotIn('private content', self.path.read_text())
        artifact.write_text('changed')
        (self.root / 'in-progress.txt').touch()
        state = checkpoint.inspect(doc, self.owner)
        self.assertFalse(state['worktree_matches'])
        self.assertFalse(state['artifacts'][str(artifact)])
        self.assertIn('?? in-progress.txt', state['git']['changes'])

    def test_live_and_uncertain_owner_require_reconciliation_before_replacement(self):
        old = self.save()
        with mock.patch.object(session, 'proc_status', return_value={'state': 'alive'}):
            with self.assertRaisesRegex(ValueError, 'still live'):
                self.save(self.replacement, handoff_from=old['recorded_at'])
        with mock.patch.object(session, 'proc_status', return_value={'state': 'unknown'}):
            with self.assertRaisesRegex(ValueError, 'ownership is unverified'):
                self.save(self.replacement)
            new = self.save(self.replacement, handoff_from=old['recorded_at'])
        self.assertEqual(new['owner']['harness'], 'codex')

    def test_recovery_checks_completed_ledger_artifacts_and_reused_pids(self):
        project = self.root / 'production'
        project.mkdir()
        asset = project / 'review.dat'
        asset.write_text('original')
        evidence = session.phase_evidence(project, ['review.dat'])
        session.save(session.tasks_path(project), {'tasks': {'proof': {'status': 'running', 'phase': {
            'runs': {'proof.01': {'status': 'done', 'worker_id': 'test', 'evidence': evidence}}}}}})
        with mock.patch.object(session, 'proc_status', return_value={'state': 'alive', 'started': 'old'}):
            doc = self.save(project=project, pids=[13])
        asset.write_text('new content')
        with mock.patch.object(session, 'proc_status', return_value={'state': 'reused'}):
            observed = checkpoint.inspect(doc, self.replacement)
        self.assertEqual(observed['processes'], {13: 'reused'})
        self.assertFalse(observed['production']['tasks'][0]['runs'][0]['evidence_matches'])
        self.assertEqual(observed['owner'], 'exited')

    def test_allowance_has_provenance_and_does_not_transfer(self):
        self.assertIsNone(checkpoint.allowance()['percent_remaining'])
        with self.assertRaises(ValueError):
            checkpoint.allowance(4)
        usage = checkpoint.allowance(0, 'test account display')
        project = self.root
        self.path = checkpoint.location(project=project)
        self.save(project=project, usage=usage)
        self.save(project=project)  # a normal checkpoint must retain the fresh observation
        self.assertEqual(checkpoint.current_allowance(project, self.owner)['mode'], 'handoff')
        self.assertEqual(checkpoint.current_allowance(project, self.replacement)['mode'], 'periodic-checkpoints')


if __name__ == '__main__':
    unittest.main()
