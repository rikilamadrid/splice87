"""Small offline Illustrator checks. No application, scheduler tick, real reservation or Adobe lock."""
import contextlib
import copy
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import adobe_ai as ai
import adobe_common as common
import adobe_scheduler as scheduler
import app_lifecycle
import host_memory
import resource_broker
import session

FIXTURE = ROOT / 'examples/motion/film-school/vector-locator.json'
HOST = '31.0.1'


class Plate(unittest.TestCase):
    def setUp(self):
        store = tempfile.TemporaryDirectory()
        self.addCleanup(store.cleanup)
        self.root = Path(store.name).resolve()
        self.out = self.root / 'plate-v01'
        self.spec = json.loads(FIXTURE.read_text())
        self.adobe = patch.object(common, 'osascript', side_effect=AssertionError('no Adobe event'))
        self.adobe.start()
        self.addCleanup(self.adobe.stop)

    def build(self):
        return ai.build(self.spec, self.out, self.root, 'v01', HOST)

    def test_build_offline_and_check_without_host(self):
        with patch.object(common, 'application_operation', side_effect=AssertionError('no lease')):
            meta = self.build()
            self.assertEqual(ai.check(self.out, self.root, fresh=True), meta)
            self.assertEqual(ai.package_files(self.out), set(ai.INPUTS))
            self.assertEqual(meta['state'], 'prepared')
            self.assertEqual(len(meta['content']['boards']), 2)
            self.assertEqual(len(meta['content']['layers']), 8)
            self.assertEqual(ai.report_for(meta)['instances'], 3)
            with self.assertRaises((ValueError, FileExistsError)):
                self.build()
            with self.assertRaises((ValueError, FileNotFoundError)):
                ai.verify(self.out, self.root)

    def test_vector_handoff_is_offline_and_flags_board_and_raster_choices(self):
        import adobe_handoff as handoff
        meta = self.build()
        with patch.object(handoff, 'probe_movie', side_effect=AssertionError('no media probe')), \
                patch.object(common, 'application_operation', side_effect=AssertionError('no app')):
            plan = handoff.illustrator_plan(self.out, self.root, '24', (1920, 1080), 240)
        self.assertEqual((plan['status'], plan['source_evidence']), ('plan-only', 'recipe-only'))
        self.assertEqual((plan['duration_seconds'], plan['nominal_scale']), ('10', '2'))
        self.assertEqual(plan['script_sha256'], meta['script_sha256'])
        self.assertIsNone(plan['source_sha256'])
        self.assertEqual(plan['boards'][0]['top_to_bottom'][0], '06 Heading')
        self.assertEqual(plan['boards'][1]['fonts'], ['HelveticaNeue-Bold'])
        self.assertTrue(any('single-board' in s for s in plan['holds']))
        self.assertEqual(set(plan['receiving_checks']), {'after-effects', 'photoshop', 'premiere'})
        self.assertIn('Hold direct still', plan['receiving_checks']['premiere'][0])
        self.assertEqual(ai.package_files(self.out), set(ai.INPUTS))

    def test_vector_handoff_refuses_partial_evidence_and_never_approves_a_crop(self):
        import adobe_handoff as handoff
        self.build()
        plan = handoff.illustrator_plan(self.out, self.root, '23.976', (1080, 1920), 240)
        self.assertIsNone(plan['nominal_scale'])
        self.assertEqual(plan['duration_seconds'], '1001/100')
        self.assertTrue(any('crop' in s for s in plan['holds']))
        with self.assertRaises(ValueError):
            handoff.illustrator_plan(self.out, self.root, '24', (1920, 1080), 0)
        (self.out / 'artwork.ai').write_bytes(b'unverified')
        with self.assertRaises((FileNotFoundError, ValueError)):
            handoff.illustrator_plan(self.out, self.root, '24', (1920, 1080), 240)

    def test_offline_handoff_cannot_initialise_another_installation(self):
        import adobe_handoff as handoff
        meta = self.build()
        (self.out / 'artwork.ai').write_bytes(b'synthetic')
        (self.out / ai.OUTPUTS[3]).write_text(json.dumps(ai.sidecar(self.out, meta)))
        (self.out / 'transport.json').write_text('{}')
        with patch.object(ai, 'inspect', return_value={}), patch.object(common, 'data_home', return_value=self.root), \
                patch.object(common, 'attested', side_effect=AssertionError('no local key')):
            with self.assertRaisesRegex(ValueError, 'original installation'):
                handoff.illustrator_plan(self.out, self.root, '24', (1920, 1080), 240)
        self.assertFalse((self.root / 'attest.key').exists())

    def test_delivery_copy_keeps_global_links_curves_and_live_type_on_one_board(self):
        original = copy.deepcopy(self.spec)
        single = ai.board_copy(self.spec, 'Legend', (1920, 1080))
        self.assertEqual(self.spec, original)
        self.assertEqual(single['boards'], ['Legend'])
        self.assertEqual(len(single['layers']), 2)
        self.assertEqual(single['palette'], original['palette'])
        pin, title, caption = single['layers'][-1]['items']
        self.assertEqual((pin['x'], pin['y'], pin['symbol']), (190, 516, 'Beacon'))
        self.assertEqual((title['size'], title['text']), (80, 'Listening station'))
        self.assertEqual(caption['fill'], 'Water')
        self.assertEqual(single['symbols']['Beacon'][1]['nodes'][0],
                         [2 * n for n in self.spec['symbols']['Beacon'][1]['nodes'][0]])
        with self.assertRaisesRegex(ValueError, 'aspect ratio'):
            ai.board_copy(self.spec, 'Locator', (1080, 1920))
        with self.assertRaisesRegex(ValueError, 'named artboard'):
            ai.board_copy(self.spec, 'Missing', (960, 540))

    def test_delivery_copy_scales_strokes_and_drops_only_unused_symbols(self):
        path = self.spec['layers'][-2]['items'][0]
        path.update(stroke='Signal', weight=1.5, opacity=75)
        del self.spec['layers'][-1]['items'][0]
        single = ai.board_copy(self.spec, 'Legend', (1440, 810))
        self.assertFalse(single['symbols'])
        part = single['layers'][0]['items'][0]
        self.assertEqual((part['weight'], part['opacity'], part['stroke']), (2.25, 75, 'Signal'))

    def test_geometry_reuses_curve_parser(self):
        parts = ai.contours('M0 0q3 6 6 0T12 0 M2 3h7v8z', (2, 0, 0, 2, 1, 2))
        self.assertEqual(len(parts), 2)
        self.assertEqual(parts[0]['nodes'][0], [1, 2, 1, 2, 5, 10])
        self.assertEqual(parts[0]['nodes'][1], [13, 2, 9, 10, 17, -6])
        self.assertFalse(parts[0]['closed'])
        self.assertTrue(parts[1]['closed'])
        circle = ai.contours('M10 0A10 10 0 0 1 -10 0A10 10 0 0 1 10 0Z')[0]
        self.assertEqual(len(circle['nodes']), 4)
        self.assertNotEqual(circle['nodes'][0][2:4], circle['nodes'][0][:2])
        for bad in ('M2 3', 'M0 0 C1 1', '<svg>', 'L2 3', 'M0 0h1 foo'):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                ai.contours(bad)

    def test_allow_only_recognised_input_metadata(self):
        self.build()
        # A stray sidecar, even with valid magic, can belong to a prior output.
        stray = self.out / '._artwork.ai'
        stray.write_bytes(bytes.fromhex('00051607'))
        with self.assertRaises(ValueError):
            ai.check(self.out, self.root, fresh=True)
        stray.unlink()
        companion = self.out / '._package.json'
        if not companion.exists():
            companion.write_text('unrelated')
            with self.assertRaises(ValueError):
                ai.check(self.out, self.root, fresh=True)

    def test_strict_data_no_paths_no_eval(self):
        def mutate(path, value):
            data = copy.deepcopy(self.spec)
            target = data
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            return data
        for path, value in [(('width',), True), (('height',), float('nan')), (('boards',), ['A', 'a']),
                            (('layers', 1, 'name'), '01 Sea'), (('layers', 0, 'board'), 'Outside'),
                            (('layers', 0, 'items', 0, 'nodes'), [[0, 0], [float('inf'), 0]]),
                            (('layers', 0, 'items', 0, 'stroke'), 'Other'),
                            (('layers', 0, 'items', 0, 'file'), '/tmp/path'),
                            (('layers', 2, 'items', 0, 'symbol'), 'Broken'),
                            (('symbols', 'Unused'), self.spec['symbols']['Beacon']),
                            (('symbols', 'Beacon', 0, 'kind'), 'type'), (('palette', 'Night'), '0000'),
                            (('layers', 4, 'items', 0, 'font'), '../font'),
                            (('layers', 4, 'items', 0, 'text'), 'a\nb'),
                            (('script',), 'arbitrary')]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                ai.validate(mutate(path, value))

    def test_safely_quoted_label_and_fixed_transport(self):
        self.spec['layers'][4]['items'][0]['text'] = 'Lumière “été” "); stop(); //'
        self.build()
        src = (self.out / 'build.jsx').read_text()
        self.assertIn(r'\"' + '); stop(); //', src)
        for word in ('eval(', '#target', '$.evalFile', 'userInteractionLevel', '.preferences', '.anchor =',
                     '.activate(', '.executeMenuCommand(', 'app.quit('):
            self.assertNotIn(word, src)
        for word in ('ColorModel.PROCESS', 'new SpotColor()', 'doc.symbols.add', 'doc.symbolItems.add',
                     'frame.duplicate().createOutline()', 'frame.translate(', 'app.documents.length === 0',
                     'doc = app.open(nativeFile)', 'doc.fullName.fsName', 'options.pdfCompatible = true'):
            self.assertIn(word, src)
        if shutil.which('node'):
            subprocess.run(['node', '--check'], input=src, text=True, capture_output=True, check=True)

    def test_reject_relocation_tamper_collision_symlink(self):
        self.build()
        clone = self.root / 'copy'
        shutil.copytree(self.out, clone)
        with self.assertRaises(ValueError):
            ai.check(clone, self.root)
        filename = self.out / 'build.jsx'
        data = filename.read_bytes()
        filename.write_bytes(data+b'\n')
        with self.assertRaises(ValueError):
            ai.check(self.out, self.root)
        filename.write_bytes(data)
        (self.out / 'artwork.ai').touch()
        with self.assertRaises(ValueError):
            ai.check(self.out, self.root, fresh=True)
        with self.assertRaises(ValueError):
            ai.check(self.out, self.root.parent)
        # Replacing even an identical file with a link must never change the write destination.
        if self.root.stat().st_dev == Path('/').stat().st_dev:
            filename.unlink()
            filename.symlink_to(clone / 'build.jsx')
            with self.assertRaises(ValueError):
                ai.check(self.out, self.root)

    def test_fresh_permission_required_before_any_probe(self):
        self.build()
        with patch.object(ai, 'preflight') as check, patch.object(common, 'run_script') as transport:
            with self.assertRaises(ValueError):
                ai.run(self.out, self.root)
            check.assert_not_called()
            transport.assert_not_called()

    def test_no_unsealed_or_incomplete_native_pass(self):
        meta = self.build()
        with patch.object(common, 'attested', return_value=False), patch.object(ai, 'inspect', return_value={}):
            record = ai.sidecar(self.out, meta)
            self.assertEqual(record['editable_sources'][0], self.out.name + '/artwork.ai')
            self.assertEqual(record['outputs'], [self.out.name + '/board.png'])
            (self.out / ai.OUTPUTS[3]).write_text(json.dumps(record))
            (self.out / 'transport.json').write_text('{}')
            with self.assertRaisesRegex(ValueError, 'artifact seal'):
                ai.verify(self.out, self.root)
        expected = ai.report_for(meta)
        for field in ('live_text', 'globals', 'definitions', 'instances', 'paths', 'documents_after', 'artboards',
                      'version', 'layers', 'status'):
            (self.out / ai.OUTPUTS[2]).write_text(json.dumps({**expected, field: None}))
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'structure'):
                ai.inspect(self.out, meta)

    def test_discovery_uses_existing_bundle_inventory(self):
        root = self.root / 'Adobe Illustrator 2027/Adobe Illustrator.app/Contents'
        root.mkdir(parents=True)
        (root / 'Info.plist').write_bytes(plistlib.dumps(dict(CFBundleIdentifier='com.adobe.illustrator',
                                                             CFBundleShortVersionString=HOST)))
        found = app_lifecycle.discover(self.root)['illustrator']
        self.assertEqual(found['bundle'], common.APPS['illustrator'])
        self.assertEqual(found['version'], HOST)
        self.assertIn('Adobe Illustrator', host_memory.DEFAULT_APPS)
        self.assertIn('Adobe Illustrator', resource_broker.ADOBE_APPS)

    def test_swap_cap_is_strict_and_no_unknown_pressure(self):
        for swap, pressure, level in [(None, 1, 'ok'), (0, None, 'ok'), (4096, 1, 'ok'), (4097, 1, 'stop'),
                                      (4095, 2, 'warn'), (0, 1, 'warn'), (float('nan'), 1, 'ok')]:
            with self.subTest(swap=swap, pressure=pressure), self.assertRaises(ValueError):
                ai.require_memory(host_memory.Verdict(level, [], dict(pressure=pressure, swap_used_mb=swap)))
        ai.require_memory(host_memory.Verdict('ok', [], dict(pressure=1, swap_used_mb=4095.9)))

    def test_coordinator_does_not_override_priority(self):
        self.build()
        with patch.object(ai, 'preflight'), patch.object(session, 'environment', return_value={}), \
                patch.object(session, 'require_authorised', return_value=True), \
                patch.object(scheduler, 'illustrator_window', return_value='busy'), \
                patch.object(common, 'run_script') as transport:
            with self.assertRaisesRegex(ValueError, 'busy'):
                ai.run(self.out, self.root, coordinator_clear=True)
            transport.assert_not_called()

    def test_occupied_workspace_does_not_send_jsx(self):
        self.build()
        with patch.object(common, '_attestation_key'), \
                patch.object(common, 'application_operation', return_value=contextlib.nullcontext({})), \
                patch.object(common, 'readiness_probe', return_value={'documents': 2}), \
                patch.object(ai, 'preflight'), patch.object(session, 'environment', return_value={}), \
                patch.object(session, 'require_authorised', return_value=True), \
                patch.object(scheduler, 'illustrator_window', return_value=None):
            with self.assertRaisesRegex(ValueError, 'deferred'):
                ai.run(self.out, self.root, coordinator_clear=True)
        self.assertEqual(ai.package_files(self.out), set(ai.INPUTS))

    def test_readiness_only_uses_version_and_count(self):
        results = [SimpleNamespace(returncode=0, stdout=value) for value in ('true', HOST+'|2')]
        with patch.object(common, 'osascript', side_effect=results) as run, \
                patch('power_assertion.wait_awake', return_value={}):
            r = common.readiness_probe(ai.APP, self.out, lease={})
            self.assertEqual(r['documents'], 2)
            self.assertEqual(r['version'], HOST)
            query = run.call_args.args[2][-1]
            self.assertIn('count documents', query)
            self.assertNotIn('document 1', query)
            self.assertNotIn('do javascript', query)

    def test_occupied_host_wins_even_with_an_empty_app_queue(self):
        other = dict(id='active', job_key='adobe-after-effects', **{'class': 'interactive'})
        request = dict(job_key='adobe-illustrator', ticket='next')
        with patch.object(resource_broker, 'capacity', return_value={}):
            for state in ('pending', 'reservations'):
                data = dict(pending=[], reservations=[])
                data[state].append(other)
                self.assertEqual(resource_broker.decide(data, request, {}, {})[0], 'wait')

    def test_priority_change_after_empty_readiness_never_dispatches(self):
        self.build()
        with patch.object(common, '_attestation_key'), \
                patch.object(common, 'application_operation', return_value=contextlib.nullcontext({})), \
                patch.object(common, 'readiness_probe', return_value={'documents': 0, 'version': HOST}), \
                patch.object(ai, 'preflight'), patch.object(session, 'environment', return_value={}), \
                patch.object(session, 'require_authorised', return_value=True), \
                patch.object(scheduler, 'illustrator_window', side_effect=[None, 'production needs the host']):
            with self.assertRaisesRegex(ValueError, 'production needs the host'):
                ai.run(self.out, self.root, coordinator_clear=True)
        self.assertEqual(ai.package_files(self.out), set(ai.INPUTS))

    def test_recovery_requires_an_empty_document_count(self):
        for count, idle in [('2', False), ('0', True), ('unknown', False)]:
            responses = [SimpleNamespace(returncode=0, stdout=value) for value in ('true', count)]
            with patch.object(common.subprocess, 'run', side_effect=responses):
                self.assertIs(common.idle_probe(ai.APP)['idle'], idle)

    def test_broker_unavailable_never_takes_an_illustrator_lease(self):
        with patch.object(common, 'storage_check'), patch.object(session, 'environment', return_value={}), \
                patch.object(session, 'require_authorised', return_value=True), \
                patch.object(scheduler, 'op_gate', return_value=None), patch.object(common, '_leased') as lease, \
                patch.object(resource_broker, 'reservation', side_effect=OSError('unavailable')) as reserve:
            with self.assertRaises(common.AdobeError), common.application_operation(ai.APP, self.root):
                self.fail('unexpected admission')
            lease.assert_not_called()
            self.assertEqual(reserve.call_args.kwargs['wait_max'], 0)

    def test_scheduler_uses_existing_queue_without_tick_or_preemption(self):
        self.assertIn(ai.APP, scheduler.OP_APPS)
        self.assertIn(ai.APP, session.RECOVERABLE_APPS)
        with patch.object(session, 'DATA', self.root), patch.object(session, 'PREMIERE_LEASE', self.root/'editing'), \
                patch.object(session, 'locked', side_effect=lambda *a, **k: contextlib.nullcontext()), \
                patch.object(scheduler, 'tick', side_effect=AssertionError('never tick')):
            queue = scheduler.queue_path()
            queue.parent.mkdir()
            self.assertIsNone(scheduler.op_gate(ai.APP, {}, self.out))
            self.assertEqual(session.application_lease_path(ai.APP), self.root / 'leases/illustrator.json')
            for raw in ('{', '{}', '{"requests":[{"state":"waiting"}]}',
                        '{"requests":[{"state":"granted","apps":["photoshop"]}]}'):
                queue.write_text(raw)
                self.assertTrue(scheduler.op_gate(ai.APP, {}, self.out))
                self.assertEqual(queue.read_text(), raw)
            queue.write_text('{"requests":[]}')
            session.PREMIERE_LEASE.touch()
            self.assertIn('premiere', scheduler.op_gate(ai.APP, {}, self.out))
            self.assertTrue(session.PREMIERE_LEASE.exists())


if __name__ == '__main__':
    unittest.main()
