import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import adobe_common as A
import session


class Transport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = patch.dict(os.environ, {'FILM_EDITOR_HOME': str(self.root / 'home')})
        self.home.start()
        self.env = patch.object(session, 'environment', return_value={'harness': 'synthetic-root'})
        self.env.start()
        self.auth = patch.object(session, 'require_authorised', return_value=True)
        self.auth_mock = self.auth.start()
        self.disk = patch.object(A, 'storage_check')
        self.disk.start()
        self.grace = patch.object(A, 'READINESS_EVIDENCE_GRACE', 0.2)   # the marker search after a readiness timeout
        self.grace.start()

    def tearDown(self):
        self.grace.stop(); self.disk.stop(); self.auth.stop(); self.env.stop(); self.home.stop(); self.tmp.cleanup()

    def test_normal_release_and_same_app_conflict(self):
        with A.application_operation('photoshop', self.root):
            lease = self.root / 'home/leases/photoshop.json'
            self.assertEqual(json.loads(lease.read_text())['state'], 'running')
            with self.assertRaises(A.AdobeError):
                with A.application_operation('photoshop', self.root):
                    self.fail('double operator')
        self.assertFalse(lease.exists())

    def test_ambiguous_failure_cannot_be_retried(self):
        with self.assertRaises(RuntimeError):
            with A.application_operation('after-effects', self.root):
                raise RuntimeError('client lost')
        lease = self.root / 'home/leases/after-effects.json'
        self.assertEqual(json.loads(lease.read_text())['state'], 'uncertain')
        with self.assertRaises(A.AdobeError):
            with A.application_operation('after-effects', self.root):
                self.fail('must not steal')

    def test_storage_floor(self):
        self.disk.stop()
        with patch.object(A.shutil, 'disk_usage') as disk:
            disk.return_value.free = A.FLOOR + 100
            with self.assertRaises(A.AdobeError):
                with A.application_operation('photoshop', self.root):
                    self.fail('low disk')
        self.assertFalse((self.root / 'home/leases/photoshop.json').exists())
        self.disk.start()

    def test_no_environment_override_of_the_floor(self):
        with patch.dict(os.environ, {'SPLICE87_ADOBE_FLOOR_GIB': '30'}):
            self.disk.stop()
            try:
                with patch.object(A.shutil, 'disk_usage') as disk:
                    disk.return_value.free = 45 * 1024**3
                    with self.assertRaises(A.AdobeError):
                        A.storage_check(self.root)       # an unsized job still needs 60 GiB
                    A.storage_check(self.root, 0, 20 * 1024**3)  # a job sized to its workload passes
            finally:
                self.disk.start()

    def test_unregistered_operator_does_not_claim(self):
        self.auth_mock.return_value = False
        with self.assertRaises(A.AdobeError):
            with A.application_operation('photoshop', self.root):
                self.fail('unauthorised')

    def test_script_cannot_escape_package(self):
        with self.assertRaises(A.AdobeError):
            A.run_script('photoshop', self.root / 'outside.jsx', self.root / 'package')

    def test_verification_failure_retains_application_lease(self):
        import subprocess
        script = self.root / 'build.jsx'
        script.write_text('fixed generated program')
        def failed_readback():
            lease = self.root / 'home/leases/photoshop.json'
            self.assertEqual(json.loads(lease.read_text())['state'], 'running')
            raise A.AdobeError('native readback missing')
        with patch.object(A.subprocess, 'run', side_effect=lambda command, **kw: subprocess.CompletedProcess(command,0,'true' if 'get running' in command[2] else 'returned','')):
            with self.assertRaisesRegex(A.AdobeError, 'readback'):
                A.run_script('photoshop',script,self.root,verify=failed_readback)
        lease = self.root / 'home/leases/photoshop.json'
        self.assertEqual(json.loads(lease.read_text())['state'], 'uncertain')

    def test_uncertain_lease_records_how_osascript_ended(self):
        # The cause is recorded at the point of failure: `returned` only when every osascript call came back.
        import subprocess
        script = self.root / 'build.jsx'
        script.write_text('fixed generated program')
        lease = self.root / 'home/leases/photoshop.json'
        def jsx_threw(command, **kw):
            running = 'get running' in command[2]
            return subprocess.CompletedProcess(command, 0 if running else 1, 'true' if running else '',
                                               'execution error: Adobe Photoshop got an error: General Photoshop error occurred. (8800)')
        with patch.object(A.subprocess, 'run', side_effect=jsx_threw):
            with self.assertRaisesRegex(A.AdobeError, 'refused/failed'):
                A.run_script('photoshop', script, self.root)
        cause = json.loads(lease.read_text())['cause']
        self.assertEqual(cause['osascript'], 'returned')
        self.assertEqual([(c['stage'], c['state'], c['returncode']) for c in cause['calls']],
                         [('readiness running-state', 'returned', 0), ('script', 'returned', 1)])
        self.assertIn('refused/failed', cause['error'])
        lease.unlink()

        def timed_out(command, **kw):
            if 'get running' in command[2]:
                return subprocess.CompletedProcess(command, 0, 'true', '')
            raise subprocess.TimeoutExpired(command, kw.get('timeout'))
        with patch.object(A.subprocess, 'run', side_effect=timed_out):
            with self.assertRaisesRegex(A.AdobeError, 'timed out'):
                A.run_script('photoshop', script, self.root)
        cause = json.loads(lease.read_text())['cause']
        self.assertEqual((cause['osascript'], cause['calls'][-1]['state']), ('timeout', 'timeout'))
        lease.unlink()

        with self.assertRaises(RuntimeError):
            with A.application_operation('photoshop', self.root):
                raise RuntimeError('client lost')        # no osascript call was seen to return
        self.assertEqual(json.loads(lease.read_text())['cause']['osascript'], 'unknown')

    def test_an_apple_event_timeout_or_an_indefinite_exit_is_a_timeout(self):
        # osascript exits 1 after its own AppleEvent wait (-1712, about 120 s) while the JSX may still be running;
        # a nonzero exit with no definite error number shows no completion either. Neither is ever `returned`.
        import subprocess
        script = self.root / 'build.jsx'
        script.write_text('fixed generated program')
        lease = self.root / 'home/leases/photoshop.json'
        for stderr in ('execution error: Adobe Photoshop got an error: AppleEvent timed out. (-1712)',
                       'execution error: (-1712)', 'osascript: killed', ''):
            with self.subTest(stderr=stderr):
                def jsx(command, **kw):
                    running = 'get running' in command[2]
                    return subprocess.CompletedProcess(command, 0 if running else 1, 'true' if running else '', stderr)
                with patch.object(A.subprocess, 'run', side_effect=jsx):
                    with self.assertRaises(A.AdobeError):
                        A.run_script('photoshop', script, self.root)
                cause = json.loads(lease.read_text())['cause']
                self.assertEqual(cause['osascript'], 'timeout')
                self.assertEqual((cause['calls'][-1]['state'], cause['calls'][-1]['returncode']), ('timeout', 1))
                self.assertEqual(cause['calls'][-1]['stderr'], stderr)
                lease.unlink()
        self.assertEqual(A.call_outcome(1, 'not authorized to send Apple events to Adobe Photoshop. (-1743)'), 'returned')
        self.assertEqual(A.call_outcome(0, ''), 'returned')

    def test_idle_probe_is_read_only_and_never_launches(self):
        import subprocess
        seen = []
        def stopped(command, **kw):
            seen.append(command)
            return subprocess.CompletedProcess(command, 0, 'false', '')
        with patch.object(A.subprocess, 'run', side_effect=stopped):
            self.assertEqual(A.idle_probe('photoshop')['running'], False)
        self.assertEqual(len(seen), 1, 'a stopped application gets no further event')
        def busy(command, **kw):
            if 'get running' in command[2]:
                return subprocess.CompletedProcess(command, 0, 'true', '')
            self.assertIn('get frontmost', command[2])
            self.assertNotIn('javascript', command[2].lower())
            self.assertNotIn('DoScript', command[2])
            return subprocess.CompletedProcess(command, 1, '', 'AppleEvent timed out. (-1712)')
        with patch.object(A.subprocess, 'run', side_effect=busy):
            self.assertEqual(A.idle_probe('after-effects')['idle'], False)
        def photoshop(command, **kw):
            if 'get running' in command[2]:
                return subprocess.CompletedProcess(command, 0, 'true', '')
            # asked of Photoshop itself, so only its own event loop can answer
            self.assertIn('tell application id "com.adobe.Photoshop" to count documents', command[2])
            self.assertNotIn('System Events', command[2])
            self.assertNotIn('javascript', command[2].lower())
            return subprocess.CompletedProcess(command, 0, '2', '')
        with patch.object(A.subprocess, 'run', side_effect=photoshop):
            self.assertEqual(A.idle_probe('photoshop')['idle'], True)

    def test_cold_application_never_dispatches_recipe(self):
        import subprocess
        script = self.root / 'build.jsx'; script.write_text('composition mutation')
        with patch.object(A.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, 'false', '')) as run:
            with self.assertRaisesRegex(A.AdobeError, 'not already running'):
                A.run_script('after-effects', script, self.root)
            self.assertEqual(run.call_count, 1)
            self.assertIn('get running', run.call_args.args[0][2])
        self.assertEqual(json.loads((self.root / 'home/leases/after-effects.json').read_text())['state'], 'uncertain')

    def test_automation_denial_cannot_be_mistaken_for_a_cold_application_or_retried(self):
        import subprocess
        script = self.root / 'build.jsx'
        script.write_text('composition mutation')
        denied = subprocess.CompletedProcess([], 1, '', 'not authorized to send Apple events (-1743)')
        with patch.object(A.subprocess, 'run', return_value=denied) as run:
            with self.assertRaisesRegex(A.AdobeError, 'Automation.*1743'):
                A.run_script('after-effects', script, self.root)
            self.assertEqual(run.call_count, 1)
        self.assertFalse((self.root / 'transport.json').exists())
        self.assertEqual(json.loads((self.root / 'home/leases/after-effects.json').read_text())['state'], 'uncertain')

    def test_exit_zero_without_marker_never_dispatches_recipe(self):
        import subprocess
        script = self.root / 'build.jsx'; script.write_text('composition mutation')
        def process(command, **kw):
            return subprocess.CompletedProcess(command, 0, 'true' if 'get running' in command[2] else '0', '')
        with patch.object(A.subprocess, 'run', side_effect=process) as run:
            with self.assertRaisesRegex(A.AdobeError, 'no readiness marker'):
                A.run_script('after-effects', script, self.root)
            self.assertEqual(run.call_count, 2)
            self.assertNotEqual(run.call_args.args[0][-1], str(script))
        self.assertFalse((self.root / 'transport.json').exists())

    def test_readiness_marker_required_before_recipe_inside_lease(self):
        import subprocess
        script = self.root / 'build.jsx'; script.write_text('composition mutation')
        calls = []
        def process(command, **kw):
            calls.append(command)
            lease = self.root / 'home/leases/after-effects.json'
            self.assertEqual(json.loads(lease.read_text())['state'], 'running')
            if 'get running' in command[2]:
                return subprocess.CompletedProcess(command, 0, 'true', '')
            if 'readiness-' in command[-1]:
                probe = Path(command[-1])
                self.assertIn('app.project.numItems', probe.read_text())
                self.assertNotIn('newProject', probe.read_text())
                probe.with_suffix('.json').write_text(json.dumps({'schema': 1, 'app': 'after-effects', 'version': '27.0x78', 'items': 0, 'saved': False}))
            return subprocess.CompletedProcess(command, 0, '0', '')
        with patch.object(A.subprocess, 'run', side_effect=process):
            A.run_script('after-effects', script, self.root)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[-1][-1], str(script.resolve()))
        report = json.loads((self.root / 'transport.json').read_text())
        self.assertEqual(report['readiness']['version'], '27.0x78')
        self.assertFalse((self.root / 'home/leases/after-effects.json').exists())

        original_receipt = (self.root / 'transport.json').read_bytes()
        lifecycle_script = self.root / 'lifecycle-close.jsx'
        lifecycle_script.write_text('fixture lifecycle command')
        with patch.object(A.subprocess, 'run', side_effect=process):
            A.run_script('after-effects', lifecycle_script, self.root, separate_receipt=True)
        self.assertEqual((self.root / 'transport.json').read_bytes(), original_receipt)
        lifecycle_receipt = json.loads((self.root / 'lifecycle-close-transport.json').read_text())
        self.assertNotEqual(lifecycle_receipt['script_sha256'], report['script_sha256'])

    def test_malformed_readiness_or_timeout_never_retries(self):
        import subprocess
        for mode in ('malformed', 'timeout'):
            with self.subTest(mode=mode):
                def process(command, **kw):
                    if 'get running' in command[2]:
                        return subprocess.CompletedProcess(command, 0, 'true', '')
                    if mode == 'timeout':
                        raise subprocess.TimeoutExpired(command, 30)
                    Path(command[-1]).with_suffix('.json').write_text('{bad json')
                    return subprocess.CompletedProcess(command, 0, '0', '')
                with patch.object(A.subprocess, 'run', side_effect=process) as run:
                    with self.assertRaises(A.AdobeError):
                        A.readiness_probe('after-effects', self.root)
                    self.assertEqual(run.call_count, 2)

    def test_application_path_preserves_premiere_contract(self):
        self.assertEqual(session.application_lease_path('premiere'), session.PREMIERE_LEASE)
        self.assertEqual(session.application_lease_path('after-effects').name, 'after-effects.json')
        with self.assertRaises(ValueError):
            session.application_lease_path('../unknown')

    def test_separate_apps_may_hold_separate_leases(self):
        with A.application_operation('photoshop', self.root):
            with A.application_operation('after-effects', self.root):
                self.assertEqual(len(list((self.root/'home/leases').glob('*.json'))), 2)


class Attestation(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import adobe_attest
        self.sign = adobe_attest.sign_transport

    def test_signed_and_sealed_transport_makes_native_verified(self):
        (self.out / 'subject.psd').write_bytes(b'PSD')
        self.sign(self.out, 'photoshop', 'a' * 64)
        self.assertEqual(A.native_status(self.out, 'photoshop', 'a' * 64), 'native-verified')

    def test_swapping_an_output_or_report_after_the_run_breaks_it(self):
        (self.out / 'subject.psd').write_bytes(b'REAL PSD')
        (self.out / 'subject-report.json').write_text('{"status": "saved"}')
        self.sign(self.out, 'photoshop', 'a' * 64)
        self.assertEqual(A.native_status(self.out, 'photoshop', 'a' * 64), 'native-verified')
        (self.out / 'subject.psd').write_bytes(b'SWAPPED PSD')
        self.assertEqual(A.native_status(self.out, 'photoshop', 'a' * 64), 'native-inspected')
        (self.out / 'subject.psd').write_bytes(b'REAL PSD')
        self.assertEqual(A.native_status(self.out, 'photoshop', 'a' * 64), 'native-verified')
        (self.out / 'subject-report.json').write_text('{"status": "hand written"}')
        self.assertEqual(A.native_status(self.out, 'photoshop', 'a' * 64), 'native-inspected')

    def test_required_files_must_be_in_the_sealed_set(self):
        (self.out / 'subject.psd').write_bytes(b'PSD')
        self.sign(self.out, 'photoshop', 'a' * 64)
        self.assertIsNone(A.diagnose(self.out, 'photoshop', 'a' * 64, ('subject.psd',)))
        self.assertIn('not sealed: subject.png', A.diagnose(self.out, 'photoshop', 'a' * 64, ('subject.psd', 'subject.png')))
        self.assertEqual(A.native_status(self.out, 'photoshop', 'a' * 64, ('subject.png',)), 'native-inspected')

    def test_a_signed_run_without_sealed_outputs_is_not_enough(self):
        self.sign(self.out, 'photoshop', 'a' * 64)          # no output files existed when it was signed
        self.assertEqual(A.native_status(self.out, 'photoshop', 'a' * 64), 'native-inspected')

    def test_sealing_needs_the_lease_of_the_run(self):
        (self.out / 'subject.psd').write_bytes(b'PSD')
        self.sign(self.out, 'photoshop', 'a' * 64, seal=False)
        home = Path(self.tmp.name) / 'home'
        (home / 'leases').mkdir(parents=True)
        with patch.object(A, 'data_home', return_value=home):
            self.assertFalse(A.try_seal(self.out, 'photoshop', 'a' * 64, ['subject.psd']))          # no lease: afterwards, outside a run
            self.assertIn('never sealed', A.diagnose(self.out, 'photoshop', 'a' * 64))               # and it says why
            (home / 'leases' / 'photoshop.json').write_text(json.dumps({'state': 'running', 'generation': 'other-run'}))
            self.assertFalse(A.try_seal(self.out, 'photoshop', 'a' * 64, ['subject.psd']))          # someone else's lease
            (home / 'leases' / 'photoshop.json').write_text(json.dumps({'state': 'running', 'generation': 'test-generation'}))
            self.assertTrue(A.try_seal(self.out, 'photoshop', 'a' * 64, ['subject.psd']))
        self.assertEqual(A.native_status(self.out, 'photoshop', 'a' * 64), 'native-verified')

    def test_everything_else_is_only_inspected(self):
        self.assertEqual(A.native_status(self.out, 'photoshop', 'a' * 64), 'native-inspected')       # no transport at all
        (self.out / 'subject.psd').write_bytes(b'PSD')
        rec = self.sign(self.out, 'photoshop', 'a' * 64)
        self.assertEqual(A.native_status(self.out, 'after-effects', 'a' * 64), 'native-inspected')   # other application
        self.assertEqual(A.native_status(self.out, 'photoshop', 'b' * 64), 'native-inspected')       # other script
        rec['attestation']['sig'] = '0' * 64
        (self.out / 'transport.json').write_text(json.dumps(rec))
        self.assertEqual(A.native_status(self.out, 'photoshop', 'a' * 64), 'native-inspected')       # forged signature
        rec = self.sign(self.out, 'photoshop', 'a' * 64)
        rec['attestation']['payload']['generation'] = 'someone-else'
        (self.out / 'transport.json').write_text(json.dumps(rec))
        self.assertEqual(A.native_status(self.out, 'photoshop', 'a' * 64), 'native-inspected')       # edited payload
        (self.out / 'transport.json').write_text('{"app": "photoshop", "state": "returned"}')
        self.assertEqual(A.native_status(self.out, 'photoshop', 'a' * 64), 'native-inspected')       # hand-written

    def test_empty_or_truncated_key_is_refused_never_used(self):
        import adobe_attest
        home = Path(self.tmp.name) / 'home2'
        home.mkdir()
        (home / 'attest.key').write_bytes(b'')
        with patch.object(A, 'data_home', return_value=home), patch.object(A, '_attestation_key', adobe_attest.REAL_KEY_FUNCTION):
            with self.assertRaises(A.AdobeError):
                A._attestation_key()
            self.assertFalse(A.attested(self.out, 'photoshop', 'a' * 64))     # fails closed, no signature accepted

    def test_real_key_is_created_private_and_stable(self):
        import adobe_attest
        home = Path(self.tmp.name) / 'home'
        with patch.object(A, 'data_home', return_value=home), patch.object(A, '_attestation_key', adobe_attest.REAL_KEY_FUNCTION):
            k1 = A._attestation_key()
            self.assertEqual(len(k1), 32)
            self.assertEqual((home / 'attest.key').stat().st_mode & 0o777, 0o600)
            self.assertEqual(A._attestation_key(), k1)


if __name__ == '__main__':
    unittest.main()
