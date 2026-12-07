#!/usr/bin/env python3
"""Offline AME package/controller checks. Node mocks UXP/AME; never loads Adobe."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import adobe_ame as A
import session


class Preparation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.job = self.root / 'job'
        self.job.mkdir()
        (self.job / 'source.mov').write_bytes(b'SYNTHETIC source fixture')
        (self.job / 'preset.epr').write_text('<SYNTHETIC PRESET/>')
        for target, name, value in [(A, 'storage_check', None), (A, 'data_home', self.root / 'runtime'),
                                     (session, 'environment', {'pid': 42, 'harness': 'mock-root'}),
                                     (session, 'require_authorised', True)]:
            mock = patch.object(target, name, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def prepare(self):
        return A.prepare(self.job, 'synthetic-v01', 'source.mov', 'preset.epr')

    def test_prepare_does_not_launch_install_or_copy_media(self):
        before = set(self.job.iterdir())
        with patch.object(subprocess, 'run', side_effect=AssertionError('No process expected')):
            data = self.prepare()
        self.assertEqual(data['state'], 'prepared-only')
        self.assertEqual(set(self.job.iterdir()) - before, {self.job / 'ame-request.json'})
        self.assertFalse((self.root / 'runtime').exists())
        with self.assertRaises(A.AdobeError):
            self.prepare()

    def test_traversal_symlink_and_existing_output_refused(self):
        with self.assertRaises(A.AdobeError):
            A.prepare(self.job, 'synthetic-v01', '../source.mov', 'preset.epr')
        (self.job / 'link.mov').symlink_to(self.job / 'source.mov')
        with self.assertRaises(A.AdobeError):
            A.prepare(self.job, 'synthetic-v01', 'link.mov', 'preset.epr')
        (self.job / 'synthetic-v01.mp4').write_bytes(b'APPROVED')
        with self.assertRaises(A.AdobeError):
            self.prepare()
        self.assertEqual((self.job / 'synthetic-v01.mp4').read_bytes(), b'APPROVED')

    def test_arm_persists_lease_and_cannot_reclaim_or_replay(self):
        self.prepare()
        result = A.arm(self.job)
        self.assertEqual(result['state'], 'armed-not-submitted')
        lease = json.loads((self.root / 'runtime/leases/media-encoder.json').read_text())
        self.assertEqual(lease['generation'], result['generation'])
        self.assertEqual(lease['state'], 'armed')
        with self.assertRaises(A.AdobeError):
            A.arm(self.job)
        self.assertEqual(A.inspect(self.job)['state'], 'not-submitted')

    def test_preset_drift_refuses_before_claim(self):
        self.prepare()
        (self.job / 'preset.epr').write_text('CHANGED')
        with self.assertRaises(A.AdobeError):
            A.arm(self.job)
        self.assertFalse((self.root / 'runtime').exists())

    def test_existing_application_lease_never_taken_over(self):
        self.prepare()
        leases = self.root / 'runtime/leases'
        leases.mkdir(parents=True)
        lease = leases / 'media-encoder.json'
        lease.write_text('{"state":"uncertain","holder":"another-root"}')
        before = lease.read_bytes()
        with self.assertRaises(A.AdobeError):
            A.arm(self.job)
        self.assertEqual(before, lease.read_bytes())
        self.assertFalse((self.job / 'ame-authorization.json').exists())

    def test_arm_refuses_a_real_data_home_before_creating_a_folder_or_a_lock(self):
        import splice_home
        self.prepare()
        fake = self.root / 'fakehome'
        with patch.object(splice_home, 'real_homes', return_value=[fake / '.splice87', fake / '.film-editor']), \
                patch.object(A, 'data_home', return_value=fake / '.splice87'):
            with self.assertRaises(RuntimeError):
                A.arm(self.job)
        self.assertFalse(fake.exists(), 'nothing may be created under the real home, not even the lock')
        self.assertFalse((self.job / 'ame-authorization.json').exists())

    def test_unregistered_operator_does_not_arm(self):
        self.prepare()
        with patch.object(session, 'require_authorised', return_value=False):
            with self.assertRaises(A.AdobeError):
                A.arm(self.job)
        self.assertFalse((self.root / 'runtime').exists())

    def test_plugin_package_is_reviewable_and_uninstalled(self):
        out = self.root / 'candidate'
        data = A.package(out)
        self.assertEqual(data['state'], 'uninstalled-candidate')
        manifest = json.loads((out / 'manifest.json').read_text())
        self.assertEqual(manifest['host'], {'app': 'ame', 'minVersion': '27.0.0'})
        self.assertEqual(manifest['requiredPermissions'], {'localFileSystem': 'request'})
        self.assertEqual(set(data['sha256']), set(A.FILES))
        with self.assertRaises(A.AdobeError):
            A.package(out)

    def test_observations_require_matching_generation(self):
        self.prepare()
        A.arm(self.job)
        event = {'kind': 'splice87/ame-observation', 'id': 'synthetic-v01',
                 'generation': 'wrong-root', 'state': 'host_done', 'detail': {}}
        (self.job / 'ame-event-000001.json').write_text(json.dumps(event))
        with self.assertRaises(A.AdobeError):
            A.inspect(self.job)


@unittest.skipUnless(shutil.which('node'), 'Node required for mocked UXP controller tests')
class JavascriptController(unittest.TestCase):
    def test_mock_host_contract_and_failure_cases(self):
        script = r"""
const assert = require('node:assert/strict');
const {Controller, checkRequest} = require(process.argv[1]);
const crypto = require('node:crypto');
const {sha256} = require(require('node:path').join(require('node:path').dirname(process.argv[1]), 'sha256.js'));
const hash = text => crypto.createHash('sha256').update(text).digest('hex');
for (const length of [0, 1, 3, 55, 56, 63, 64, 65, 1024, 65536]) {
    const bytes = crypto.randomBytes(length);
    assert.equal(sha256(new Uint8Array(bytes)), crypto.createHash('sha256').update(bytes).digest('hex'));
}
function fixture() {
    const path = '/synthetic/job';
    const stamp = 1700000000000;
    const request = {kind: 'splice87/ame-file-job', schema: 1, id: 'synthetic-v01',
        source: 'source.mov', preset: 'preset.epr', output: 'synthetic-v01.mp4',
        source_size: 12, source_mtime_ms: stamp, preset_size: 12, preset_mtime_ms: stamp,
        source_sha256: hash('S'.repeat(12)), preset_sha256: hash('P'.repeat(12))};
    const auth = {kind: 'splice87/ame-authorization', schema: 1, generation: 'c'.repeat(32),
        workspace: path, request};
    const files = new Map([
        ['ame-request.json', JSON.stringify(request)], ['ame-authorization.json', JSON.stringify(auth)],
        ['source.mov', 'S'.repeat(12)], ['preset.epr', 'P'.repeat(12)]]);
    function entry(name) {
        return {isFile: true, name, nativePath: path + '/' + name,
            getMetadata: async () => ({size: files.get(name).length, dateModified: new Date(stamp)}),
            read: async (options) => options.format === 'binary' ? new Uint8Array(Buffer.from(files.get(name))) : files.get(name),
            write: async value => {files.set(name, value);}};
    }
    const folder = {nativePath: path,
        getEntry: async name => {if (!files.has(name)) throw new Error('Missing ' + name); return entry(name);},
        getEntries: async () => [...files.keys()].map(entry),
        createFile: async (name, options) => {
            assert.equal(options.overwrite, false);
            if (files.has(name)) throw new Error('Existing file');
            return entry(name); // Matches UXP's delayed file creation until write.
        }};
    const callbacks = {}, calls = [];
    let value = 0;
    const job = {STATUS_WAITING: 0, STATUS_ENCODING: 1, STATUS_DONE: 2, STATUS_DONE_WARNING: 3,
        STATUS_FAILED: 4, STATUS_PAUSED: 5, STATUS_STOPPED: 6, STATUS_SKIPPED: 7, STATUS_INVALID: 8,
        getStatus: () => value, getEncodeProgress: () => 37,
        getEncodeProgressMessage: () => 'Encoding', getErrorText: () => value === 4 ? 'Codec failed' : '',
        getLogOutput: () => '{"warning":"synthetic"}', getOutputFilePath: () => path + '/' + request.output};
    const instance = {getStatus: () => 0, subscribeToEvent: () => true,
        addEventListener: (id, callback) => {callbacks[id] = callback;}};
    const queue = {RENDER_QUEUE_STOPPED: 0, NEXT_JOB_ENCODING_EVENT: 'next', MEDIA_ITEM_CREATED_EVENT: 'created',
        ENCODE_COMPLETE_EVENT: 'complete', AUDIO_PREPROGRESS_VALUE_CHANGED: 'audio',
        getInstance: () => instance, getJob: () => job,
        enqueueFile: async (...args) => {calls.push(args); return {result: 0, jobId: 'host-id',
            jobGroupId: 'group-id', outputPath: path + '/' + request.output};}};
    const io = {utf8: 'utf8', binary: 'binary', lstat: async () => ({isSymbolicLink: () => false, isFile: () => true})};
    const app = {RenderQueue: queue};
    return {controller: new Controller(app, folder, io), folder, app, io, files, request, auth,
        job, instance, queue, callbacks, calls, setStatus: v => {value = v;}};
}
(async () => {
    let f = fixture();
    const result = await f.controller.enqueue();
    assert.equal(result.state, 'waiting');
    assert.equal(f.calls.length, 1);
    assert.deepEqual(f.calls[0], ['/synthetic/job/source.mov', '/synthetic/job/preset.epr', '/synthetic/job/synthetic-v01.mp4']);
    assert.equal(result.progress, 37);
    await assert.rejects(() => f.controller.enqueue(), /already attempted/);
    assert.equal(f.calls.length, 1);
    // Host progress/failure is observed and persisted, never confused with output QA.
    f.setStatus(f.job.STATUS_FAILED);
    const failed = await f.controller.observe();
    assert.equal(failed.state, 'host_failed');
    assert.equal(failed.error, 'Codec failed');
    assert.match(failed.scope, /independent delivery QA/);
    const eventCount = [...f.files.keys()].filter(x => x.startsWith('ame-event-')).length;
    f.callbacks.complete({jobId: 'unrelated-id'});
    for (let i = 0; i < 5; i++) await new Promise(resolve => setImmediate(resolve));
    await f.controller.serial;
    assert.equal([...f.files.keys()].filter(x => x.startsWith('ame-event-')).length, eventCount);
    f.callbacks.complete({jobId: 'host-id'});
    for (let i = 0; i < 5; i++) await new Promise(resolve => setImmediate(resolve));
    await f.controller.serial;
    assert.ok([...f.files.keys()].filter(x => x.startsWith('ame-event-')).length > eventCount, 'matching job callback must record an observation');
    // Reload recovers IDs but still refuses duplicate submission.
    let reload = new Controller(f.app, f.folder, f.io);
    assert.equal((await reload.load()).job_id, 'host-id');
    await assert.rejects(() => reload.enqueue(), /already attempted/);
    assert.equal(f.calls.length, 1);
    // Any ambiguous enqueue leaves a durable attempt/uncertain receipt and no retry.
    f = fixture();
    f.queue.enqueueFile = async () => {f.calls.push('maybe-mutated'); throw new Error('lost response');};
    await assert.rejects(() => f.controller.enqueue(), /lost response/);
    assert(f.files.has('ame-submission-attempt.json'));
    assert([...f.files.values()].some(value => value.includes('"state": "uncertain"')));
    await assert.rejects(() => f.controller.enqueue(), /already attempted/);
    assert.equal(f.calls.length, 1);
    // Output and input containment guards are applied before any host mutation.
    f = fixture(); f.files.set('synthetic-v01.mp4', 'APPROVED');
    await assert.rejects(() => f.controller.enqueue(), /Output already exists/); assert.equal(f.calls.length, 0);
    f = fixture(); f.request.source = '../source.mov';
    assert.throws(() => checkRequest(f.request), /Unsafe/);
    f = fixture(); f.io.lstat = async () => ({isSymbolicLink: () => true, isFile: () => true});
    await assert.rejects(() => f.controller.enqueue(), /nonsymlink/); assert.equal(f.calls.length, 0);
    f = fixture(); f.io.lstat = async () => ({isFile: () => true});
    await assert.rejects(() => f.controller.enqueue(), /nonsymlink/); assert.equal(f.calls.length, 0);
    f = fixture(); f.instance.getStatus = () => 2;
    await assert.rejects(() => f.controller.enqueue(), /must be stopped/); assert.equal(f.calls.length, 0);
    f = fixture(); f.files.set('source.mov', 'changed-file-size');
    await assert.rejects(() => f.controller.enqueue(), /Input changed/); assert.equal(f.calls.length, 0);
    f = fixture(); f.files.set('source.mov', 'X'.repeat(12));
    await assert.rejects(() => f.controller.enqueue(), /fingerprint changed/); assert.equal(f.calls.length, 0);
    // No queue start, stop, pause, remove or project/Dynamic Link APIs exist in the double.
    // A test that accidentally calls one would throw instead of touching another job.
    console.log('Mock UXP/AME controller: bounded enqueue, progress, failure, replay and guards passed');
})().catch(error => {console.error(error); process.exitCode = 1;});
"""
        result = subprocess.run(['node', '-e', script, str(A.TEMPLATE / 'controller.js')],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('guards passed', result.stdout)


if __name__ == '__main__':
    unittest.main()
