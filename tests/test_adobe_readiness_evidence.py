#!/usr/bin/env python3
"""Display sleep must not cause false Adobe readiness failures or permanently orphaned operation leases, and no
existing safety rule may weaken: a lease is released only on proof, never on time alone.

Synthetic only: osascript is mocked, the broker runs on a fake idle host in a throwaway home, no power assertion is
taken.

    python3 tests/test_adobe_readiness_evidence.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import adobe_common as A  # noqa: E402
import power_assertion as P  # noqa: E402
import resource_broker as RB  # noqa: E402
import session  # noqa: E402

READY = {'schema': 1, 'app': 'after-effects', 'version': '27.0x78', 'items': 0, 'saved': False}
HOLDER = {'pid': 1, 'pid_started': 'Thu Jan  1 00:00:00 1970', 'account': 'a', 'config_dir': '~/.c',
          'workstation': 'w', 'harness': 'claude-code', 'thread_id': None}


def dead_pid():
    p = subprocess.Popen(['true'])
    p.wait()
    return p.pid


class Evidence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        patches = [patch.dict(os.environ, {'FILM_EDITOR_HOME': str(self.root / 'home')}),
                   patch.object(session, 'environment', return_value={'harness': 'synthetic-root'}),
                   patch.object(session, 'require_authorised', return_value=True),
                   patch.object(A, 'storage_check'),
                   patch.object(A, 'READINESS_EVIDENCE_GRACE', 0.3),
                   patch.object(A, 'INTERACTIVE_WAIT_S', 0)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        self.script = self.root / 'build.jsx'
        self.script.write_text('composition mutation')
        self.lease_path = self.root / 'home/leases/after-effects.json'

    def lease(self):
        return json.loads(self.lease_path.read_text())

    def test_a_late_readiness_with_its_marker_finishes_on_evidence_and_dispatches_nothing(self):
        seen = {}

        def process(command, **kw):
            if 'get running' in command[2]:
                return subprocess.CompletedProcess(command, 0, 'true', '')
            if 'readiness-' in command[-1]:
                seen['timeout'] = kw.get('timeout')
                rec = self.lease()                     # the call is on disk before it goes out
                seen['persisted'] = rec['osascript'][-1]['state']
                seen['operation'] = rec.get('operation')
                Path(command[-1]).with_suffix('.json').write_text(json.dumps(READY))
                raise subprocess.TimeoutExpired(command, kw.get('timeout'))
            self.fail('a composition script was dispatched after a late readiness')
        with patch.object(A.subprocess, 'run', side_effect=process):
            with self.assertRaisesRegex(A.AdobeError, 'answered late'):
                A.run_script('after-effects', self.script, self.root)
        self.assertEqual(seen['timeout'], A.READINESS_SCRIPT_TIMEOUT)
        self.assertGreaterEqual(A.READINESS_SCRIPT_TIMEOUT, 90)
        self.assertEqual(seen['persisted'], 'dispatched')
        self.assertEqual(seen['operation']['pid'], os.getpid())
        lease = self.lease()
        self.assertEqual((lease['state'], lease['cause']['osascript']), ('uncertain', 'returned'))
        self.assertEqual(lease['cause']['calls'][-1]['evidence']['report']['version'], '27.0x78')
        self.assertIsNone(session.own_release_refusal(dict(lease, holder=HOLDER), HOLDER, lease['generation']))
        self.assertIn('readiness_evidence', session.own_release_basis(lease))

    def test_a_marker_that_appears_after_the_grace_still_proves_completion_at_release_time(self):
        def process(command, **kw):
            if 'get running' in command[2]:
                return subprocess.CompletedProcess(command, 0, 'true', '')
            raise subprocess.TimeoutExpired(command, kw.get('timeout'))
        with patch.object(A.subprocess, 'run', side_effect=process):
            with self.assertRaisesRegex(A.AdobeError, 'timed out'):
                A.run_script('after-effects', self.script, self.root)
        lease = dict(self.lease(), holder=HOLDER)
        self.assertEqual(lease['cause']['osascript'], 'timeout')
        self.assertIn('timed out', session.own_release_refusal(lease, HOLDER, lease['generation']))
        marker = Path(lease['cause']['calls'][-1]['marker'])
        marker.write_text('{"schema": 1, "app": "after-effects"}')            # malformed: still no proof
        self.assertIn('timed out', session.own_release_refusal(lease, HOLDER, lease['generation']))
        marker.write_text(json.dumps(READY))
        self.assertIsNone(session.own_release_refusal(lease, HOLDER, lease['generation']))

    def test_a_timeout_during_the_build_script_is_never_released_on_readiness_evidence(self):
        def process(command, **kw):
            if 'get running' in command[2]:
                return subprocess.CompletedProcess(command, 0, 'true', '')
            if 'readiness-' in command[-1]:
                Path(command[-1]).with_suffix('.json').write_text(json.dumps(READY))
                return subprocess.CompletedProcess(command, 0, '', '')
            raise subprocess.TimeoutExpired(command, kw.get('timeout'))
        with patch.object(A.subprocess, 'run', side_effect=process):
            with self.assertRaisesRegex(A.AdobeError, 'timed out; result uncertain'):
                A.run_script('after-effects', self.script, self.root)
        lease = dict(self.lease(), holder=HOLDER)
        self.assertEqual(lease['cause']['osascript'], 'timeout')
        self.assertIsNone(A.late_readiness_evidence(lease))
        self.assertIn('may still be executing', session.own_release_refusal(lease, HOLDER, lease['generation']))

    def test_a_marker_outside_the_operation_folder_is_not_evidence(self):
        elsewhere = self.root / 'other' / 'readiness-x.json'
        elsewhere.parent.mkdir()
        elsewhere.write_text(json.dumps(READY))
        lease = {'app': 'after-effects', 'project': str(self.root / 'pkg'),
                 'cause': {'osascript': 'timeout', 'calls': [
                     {'stage': 'readiness script', 'state': 'timeout', 'marker': str(elsewhere)}]}}
        self.assertIsNone(A.late_readiness_evidence(lease))

    def test_a_running_lease_left_by_a_dead_operation_process_is_released_only_on_proof(self):
        base = {'holder': HOLDER, 'generation': 'g', 'state': 'running', 'app': 'after-effects',
                'project': str(self.root)}
        live = RB.process_table()[os.getpid()]['started']
        returned = [{'stage': 'readiness running-state', 'state': 'returned', 'returncode': 0},
                    {'stage': 'script', 'state': 'returned', 'returncode': 0}]
        in_flight = dict(base, operation={'pid': os.getpid(), 'pid_started': live}, osascript=returned)
        self.assertIn('in flight', session.own_release_refusal(in_flight, HOLDER, 'g'))
        gone = {'pid': dead_pid(), 'pid_started': 'Thu Jan  1 00:00:00 1970'}
        self.assertIsNone(session.own_release_refusal(dict(base, operation=gone, osascript=returned), HOLDER, 'g'))
        dispatched = returned[:1] + [{'stage': 'script', 'state': 'dispatched'}]
        self.assertIn('does not show osascript returned',
                      session.own_release_refusal(dict(base, operation=gone, osascript=dispatched), HOLDER, 'g'))
        self.assertIn('does not show osascript returned',            # nothing recorded is not proof (aerender)
                      session.own_release_refusal(dict(base, operation=gone), HOLDER, 'g'))
        self.assertIn('records no operation process', session.own_release_refusal(base, HOLDER, 'g'))

    def test_an_operation_reserves_interactive_resources_and_a_deferral_leaves_no_lease(self):
        with A.application_operation('photoshop', self.root) as record:
            st = RB.Broker().status()
            self.assertEqual([(r['job_key'], r['class']) for r in st['reservations']],
                             [('adobe-photoshop', 'interactive')])
            self.assertEqual(record['reservation'], st['reservations'][0]['id'])
            self.assertIsNone(record['power']['assertion'])            # never a real assertion in a unit test
        self.assertEqual(RB.Broker().status()['reservations'], [])
        fake = self.root / 'critical.json'
        fake.write_text(json.dumps({'pressure': 4}))
        with patch.dict(os.environ, {'RESOURCE_BROKER_FAKE_HOST': str(fake)}):
            with self.assertRaisesRegex(A.AdobeError, 'nothing was sent \\(host resources\\)'):
                with A.application_operation('photoshop', self.root):
                    self.fail('admitted under critical pressure')
        self.assertFalse((self.root / 'home/leases/photoshop.json').exists())


class Power(unittest.TestCase):
    def test_display_state_parsing(self):
        self.assertEqual(P.parse_display('"IOPowerManagement" = {"CurrentPowerState"=1}'), 'awake')
        self.assertEqual(P.parse_display('"CurrentPowerState"=0\n"CurrentPowerState"=0'), 'asleep')
        self.assertEqual(P.parse_display('', '"CurrentPowerState" = 4'), 'awake')
        self.assertEqual(P.parse_display('', '"CurrentPowerState" = 1'), 'asleep')
        self.assertEqual(P.parse_display('', ''), 'unknown')

    def test_waiting_for_the_display_is_bounded_and_reported(self):
        states = iter(['asleep', 'asleep', 'awake'])
        t = [0.0]
        r = P.wait_awake(10, state=lambda: next(states), sleep=lambda s: t.__setitem__(0, t[0] + s),
                         clock=lambda: t[0])
        self.assertEqual((r['before'], r['after']), ('asleep', 'awake'))
        t[0] = 0.0
        r = P.wait_awake(3, state=lambda: 'asleep', sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
        self.assertEqual(r['after'], 'asleep')
        self.assertLessEqual(r['waited_s'], 3.5)

    def test_the_assertion_is_scoped_to_the_operation_process(self):
        with P.held(enabled=False) as rec:
            self.assertIsNone(rec['assertion'])
        self.assertEqual(P.FLAGS, ('-d', '-i', '-u'))
        with patch.object(P.subprocess, 'Popen') as popen:
            popen.return_value.poll.return_value = None
            with P.held(pid=4242, enabled=True) as rec:
                self.assertEqual(popen.call_args.args[0], [P.CAFFEINATE, '-d', '-i', '-u', '-w', '4242'])
                self.assertEqual(rec['for_pid'], 4242)
            popen.return_value.terminate.assert_called_once()


if __name__ == '__main__':
    unittest.main()
