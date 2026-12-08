#!/usr/bin/env python3
"""Synthetic package tests; never launch Adobe or read personal media."""
import hashlib
import json
import os
import shutil
import subprocess
import struct
import zlib
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import adobe_ae as ae
sys.path.insert(0, str(Path(__file__).resolve().parent))
from adobe_attest import sign_transport  # noqa: E402


class DesignedRecipeTests(unittest.TestCase):
    def test_designed_recipes_build_fixed_packages(self):
        with tempfile.TemporaryDirectory() as d:
            for recipe in ae.craft.CRAFT:
                out = ae.build(recipe, Path(d) / recipe, project=d)
                script = (out / 'build.jsx').read_text()
                self.assertIn('SPLICE87_GENERATED_AE_V4', script)
                self.assertIn('app.project.file !== null', script)
                self.assertNotIn('app.newProject', script)
                package = json.loads((out / 'package.json').read_text())
                self.assertEqual(package['generator_version'], 4)
                config = ae.validate(recipe)
                self.assertEqual(ae.package_source(config, out, package), script)
                with self.assertRaises(ValueError):
                    ae.package_source(config, out, dict(package, generator_version=3))

    def test_recipe_specific_craft(self):
        with tempfile.TemporaryDirectory() as d:
            lower = (ae.build('lower_third_reveal', Path(d) / 'a', project=d) / 'build.jsx').read_text()
            self.assertIn('ADBE Mask Atom', lower)
            self.assertIn('ADBE Mask Feather', lower)
            parallax = (ae.build('parallax_depth', Path(d) / 'b', project=d) / 'build.jsx').read_text()
            self.assertIn('addCamera', parallax)
            self.assertIn('NO_AUTO_ORIENT', parallax)
            kinetic = (ae.build('type_stagger', Path(d) / 'c', project=d) / 'build.jsx').read_text()
            self.assertIn('ADBE Text Animator', kinetic)
            self.assertIn('ADBE Text Percent Offset', kinetic)

    def test_text_limits_and_fonts(self):
        with self.assertRaises(ValueError):
            ae.validate('type_stagger', {'title': 'ONE'})
        with self.assertRaises(ValueError):
            ae.validate('lower_third_reveal', {'title': 'X' * 40})
        self.assertEqual(ae.validate('lower_third_reveal')['font'], 'AvenirNextCondensed-DemiBold')

    def test_craft_evidence_must_prove_the_craft(self):
        config = ae.validate('lower_third_reveal')
        with self.assertRaises(ValueError):
            ae.craft.verify_craft({'craft': {'title_mask_keys': 2}}, config)
        ae.craft.verify_craft({'craft': {'title_mask_keys': 4, 'context_mask_keys': 4, 'masked_layers': 2}}, config)
        flat = {'craft': {'camera_position_keys': 2, 'layer_z': [1, 1, 1, 1, 1, 1, 1], 'three_d_layers': 9,
                          'camera_z': [-1, -2], 'camera_x': [0, 1]}}
        with self.assertRaises(ValueError):
            ae.craft.verify_craft(flat, ae.validate('parallax_depth'))


class AfterEffectsPackageTests(unittest.TestCase):
    def test_native_recipes_preserve_editability(self):
        with tempfile.TemporaryDirectory() as d:
            for recipe in ae.LEGACY_RECIPES:
                out = ae.build(recipe, Path(d) / recipe, project=d)
                script = (out / 'build.jsx').read_text()
                self.assertIn('app.project.file !== null', script)
                self.assertNotIn('app.newProject', script)
                self.assertNotIn('app.project.close', script)
                self.assertIn('ADBE Text Document', script)
                self.assertIn('ADBE Vector Trim End', script)
                self.assertIn('ADBE Camera Zoom', script)
                self.assertIn('comp.saveFrameToPng', script)
                self.assertIn('title_position_keys', script)
                package = json.loads((out / 'package.json').read_text())
                self.assertEqual(package['script_sha256'], hashlib.sha256((out / 'build.jsx').read_bytes()).hexdigest())
                self.assertFalse((out / 'composition.aep').exists())
                sidecar = json.loads((out / 'composition.mov.splice87.json').read_text())
                self.assertEqual(sidecar['status'], 'package-only')
                self.assertEqual(sidecar['editable_sources'][0], recipe + '/composition.aep')
                with self.assertRaises(ValueError):
                    ae.build(recipe, out)

    def test_rejects_bad_inputs_before_creating_directory(self):
        invalid = [{'width': float('nan')}, {'duration': float('inf')}, {'fps': True}, {'width': 640.5},
                   {'title': '\n'}, {'version': '../v01'}, {'points': [[0, 0], [1, 1]]},
                   {'points': 'code'}, {'route_kind': 'geographic'}, {'execute': 'alert(1)'}]
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / 'bad'
            for content in invalid:
                with self.subTest(content=content), self.assertRaises(ValueError):
                    ae.build('kinetic_type', out, content)
                self.assertFalse(out.exists())

    def test_script_data_is_not_executable_source(self):
        value = 'A"; alert(1); // \\ café \u2028 finish'
        cfg = ae.validate('kinetic_type', {'title': value})
        script = ae.generate_jsx(cfg, '/tmp/synthetic')
        self.assertIn(json.dumps(value, ensure_ascii=True), script)
        self.assertNotIn('\u2028', script)
        self.assertNotIn('eval(', script)

    def test_tampering_refused_before_transport(self):
        import unittest.mock as mock
        import adobe_common
        with tempfile.TemporaryDirectory() as d:
            out = ae.build('kinetic_type', Path(d) / 'asset')
            (out / 'build.jsx').write_text('alert("tampered")')
            manifest = json.loads((out / 'package.json').read_text())
            manifest['script_sha256'] = hashlib.sha256((out / 'build.jsx').read_bytes()).hexdigest()
            (out / 'package.json').write_text(json.dumps(manifest))
            with mock.patch.object(adobe_common, 'run_script') as transport:
                with self.assertRaises(adobe_common.AdobeError):
                    ae.run_package(out)
                transport.assert_not_called()

    def test_route_labels_stay_inside_duration(self):
        points = [[.1 + i*.04, .5] for i in range(16)]
        script = ae.generate_jsx(ae.validate('route_map', {'points': points}), '/tmp/synthetic')
        self.assertIn('i/(vertices.length-1)*D*.7+D*.12', script)
        self.assertNotIn('i*D*.15', script)

    def native_fixture(self, out, config):
        evidence = {'status': 'native-created', 'layers': 2, 'queued': True,
                    'width': config['width'], 'height': config['height'], 'duration': config['duration'],
                    'fps': config['fps'], 'title_position_keys': 4, 'title_opacity_keys': 4}
        (out / 'ae-evidence.json').write_text(json.dumps(evidence))
        (out / 'composition.aep').write_bytes(b'synthetic-not-real-aep')
        ihdr = b'IHDR' + struct.pack('>IIBBBBB', config['width'], config['height'], 8, 6, 0, 0, 0)
        (out / 'poster.png').write_bytes(b'\x89PNG\r\n\x1a\n' + struct.pack('>I', 13) + ihdr + struct.pack('>I', zlib.crc32(ihdr)))
        sign_transport(out, 'after-effects')    # what a real leased run leaves behind
        return evidence

    def test_readback_runs_inside_transport_callback(self):
        import unittest.mock as mock
        import adobe_common
        with tempfile.TemporaryDirectory() as d:
            out = ae.build('kinetic_type', Path(d) / 'asset')
            config = ae.validate('kinetic_type')
            def run(app, script, package, verify, **kwargs):
                self.native_fixture(out, config)
                verify()
                return 'returned'
            with mock.patch.object(adobe_common, 'run_script', side_effect=run):
                self.assertEqual(ae.run_package(out)['evidence']['fps'], 24)
            native = json.loads((out / 'native-verification.json').read_text())
            self.assertEqual(native['project_sha256'], hashlib.sha256((out / 'composition.aep').read_bytes()).hexdigest())

    def test_readback_rejects_mismatches_and_corrupt_poster(self):
        import adobe_common
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            config = ae.validate('kinetic_type')
            evidence = self.native_fixture(out, config)
            for field in ('width', 'height', 'duration', 'fps', 'title_position_keys', 'title_opacity_keys', 'layers'):
                broken = dict(evidence); broken[field] += 1
                (out / 'ae-evidence.json').write_text(json.dumps(broken))
                with self.assertRaises(adobe_common.AdobeError):
                    ae.verify_native(out, config)
            (out / 'ae-evidence.json').write_text(json.dumps(evidence))
            (out / 'poster.png').write_bytes(b'not png')
            with self.assertRaises(adobe_common.AdobeError):
                ae.verify_native(out, config)

    def test_inspection_is_explicit_probe_only_and_preserves_reports(self):
        with tempfile.TemporaryDirectory() as d:
            out = ae.build('kinetic_type', Path(d) / 'asset')
            target = ae.prepare_inspection(out)
            script = target.read_text()
            self.assertIn('app.project.file.fsName!==expected.fsName', script)
            self.assertIn('queue_output_matches', script)
            for forbidden in ('app.project.save', 'app.project.close', 'app.newProject', 'items.add', '.render()'):
                self.assertNotIn(forbidden, script)
            self.assertFalse((out / 'ae-inspection.json').exists())
            with self.assertRaises(FileExistsError):
                ae.prepare_inspection(out)

    def test_diagnostics_fail_verification_without_modal_retry(self):
        import adobe_common
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            config = ae.validate('kinetic_type')
            self.native_fixture(out, config)
            (out / 'ae-error.json').write_text(json.dumps({'status': 'native-failed', 'stage': 'native-file-readback', 'line': 100, 'message': 'test failure'}))
            with self.assertRaisesRegex(adobe_common.AdobeError, 'native-file-readback'):
                ae.verify_native(out, config)
            source = ae.generate_jsx(config, out, diagnostics=True)
            self.assertIn("stage='save-poster'", source)
            self.assertIn("stage='write-native-evidence'", source)
            self.assertIn("catch(e)", source)
            self.assertNotIn('throw e;', source)
            self.assertNotIn('alert(', source)

    def test_observed_package_verification_preserves_observed_status(self):
        with tempfile.TemporaryDirectory() as d:
            out = ae.build('kinetic_type', Path(d) / 'asset')
            config = ae.validate('kinetic_type')
            evidence = self.native_fixture(out, config)
            (out / 'ae-evidence.json').unlink()
            evidence.update(status='observed', project_matches=True, queue_output_matches=True, clean=True)
            (out / 'ae-inspection.json').write_text(json.dumps(evidence))
            record = ae.verify_package(out)
            self.assertEqual(record['evidence']['status'], 'observed')
            self.assertFalse((out / 'ae-evidence.json').exists())
            self.assertEqual(record['project_sha256'], hashlib.sha256((out / 'composition.aep').read_bytes()).hexdigest())
            evidence['queue_output_matches'] = False
            (out / 'ae-inspection.json').write_text(json.dumps(evidence))
            import adobe_common
            with self.assertRaises(adobe_common.AdobeError):
                ae.verify_package(out)

    @unittest.skipUnless(shutil.which('node'), 'Node needed for isolated fake Adobe runtime')
    def test_lifecycle_guards_execute_without_any_real_adobe_access(self):
        for action, dirty, mismatch in [('close', False, False), ('reopen', False, False), ('close', True, False), ('reopen', False, True)]:
            with self.subTest(action=action, dirty=dirty, mismatch=mismatch), tempfile.TemporaryDirectory() as d:
                cfg = ae.validate('kinetic_type')
                report_name = 'lifecycle-' + 'a'*32 + '.json'
                harness = """
const fs=require('fs'); const root=ROOT, dirty=DIRTY, mismatch=MISMATCH;
global.File=function(p){this.fsName=p;this.exists=fs.existsSync(p);this.open=()=>true;this.write=s=>fs.writeFileSync(p,s);this.close=()=>{}};
global.CompItem=function(){};
const comp=new CompItem();Object.assign(comp,{name:'SPLICE87_kinetic_type',width:640,height:360,duration:3,frameRate:24,numLayers:2,id:1});
comp.layer=()=>({property:()=>({property:()=>({numKeys:4})})});
let closes=0,opens=0;
const project={file:new File(root+(mismatch?'/other.aep':'/composition.aep')),dirty:dirty,numItems:1,item:()=>comp,
 renderQueue:{numItems:1,item:()=>({comp:comp,outputModule:()=>({file:new File(root+'/composition.mov')})})},
 close:()=>{closes++;app.project=null;return true;}};
global.app={project:project,open:()=>{opens++;app.project=project;}};
global.CloseOptions={DO_NOT_SAVE_CHANGES:1};
""".replace('ROOT', json.dumps(str(Path(d).resolve()))).replace('DIRTY', json.dumps(dirty)).replace('MISMATCH', json.dumps(mismatch))
                script = ae.lifecycle_jsx(cfg, d, action, report_name)
                result = subprocess.run(['node', '-e', harness+script+"console.log(JSON.stringify({closes,opens}));"], capture_output=True, text=True, check=True)
                counts = json.loads(result.stdout)
                report = json.loads((Path(d)/report_name).read_text())
                if dirty or mismatch:
                    self.assertEqual(report['status'], 'lifecycle-failed')
                    self.assertEqual(counts, {'closes': 0, 'opens': 0})
                else:
                    self.assertEqual(report['status'], 'closed' if action == 'close' else 'reopened')
                    self.assertEqual(counts, {'closes': 1, 'opens': int(action == 'reopen')})

    def test_lifecycle_requires_native_marker_and_unchanged_file(self):
        import adobe_common
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            out = ae.build('kinetic_type', Path(d) / 'asset')
            self.native_fixture(out, ae.validate('kinetic_type'))
            def run(app, script, package, verify, pre_dispatch=None, separate_receipt=False):
                self.assertTrue(separate_receipt)
                if pre_dispatch:
                    pre_dispatch()
                verify()  # No fake marker: exit zero must not become completion.
            with patch.object(adobe_common, 'run_script', side_effect=run):
                with self.assertRaisesRegex(adobe_common.AdobeError, 'uncertain'):
                    ae.fixture_lifecycle(out, 'close')

    def test_generator_versions_preserve_old_program_and_enable_diagnostics(self):
        cfg = ae.validate('kinetic_type')
        legacy = ae.package_source(cfg, '/tmp/synthetic', {})
        current = ae.package_source(cfg, '/tmp/synthetic', {'generator_version': 2})
        self.assertIn('SPLICE87_GENERATED_AE_V1', legacy)
        self.assertNotIn("stage='save-poster'", legacy)
        self.assertIn('projectFile.length===0', legacy)
        self.assertIn('SPLICE87_GENERATED_AE_V2', current)
        self.assertIn('new File(projectFile.fsName).length===0', current)
        self.assertIn("stage='save-poster'", current)
        with self.assertRaises(ValueError):
            ae.package_source(cfg, '/tmp/synthetic', {'generator_version': 4})

    def test_v3_records_comp_before_poster_and_defers_file_validation(self):
        cfg = ae.validate('lower_third')
        source = ae.package_source(cfg, '/tmp/synthetic', {'generator_version': 3})
        self.assertIn('SPLICE87_GENERATED_AE_V3', source)
        self.assertLess(source.index('evidence.close();'), source.index('comp.saveFrameToPng'))
        self.assertNotIn('Native save/read-back failed', source)
        self.assertNotIn('projectFile.length', source)
        v2 = ae.package_source(cfg, '/tmp/synthetic', {'generator_version': 2})
        self.assertLess(v2.index('comp.saveFrameToPng'), v2.index('evidence.close();'))
        self.assertIn('Native save/read-back failed', v2)

    def test_observation_recovery_preserves_original_error_and_requires_identity(self):
        import adobe_common
        with tempfile.TemporaryDirectory() as d:
            out = ae.build('kinetic_type', Path(d) / 'asset')
            config = ae.validate('kinetic_type')
            evidence = self.native_fixture(out, config)
            failure = {'status': 'native-failed', 'stage': 'native-file-readback', 'line': 85, 'message': 'early visibility'}
            (out / 'ae-error.json').write_text(json.dumps(failure))
            evidence.update(status='observed', project_matches=True, queue_output_matches=True, clean=True)
            (out / 'ae-inspection.json').write_text(json.dumps(evidence))
            result = ae.verify_package(out)
            self.assertEqual(result['evidence']['status'], 'observed')
            self.assertEqual(result['evidence']['original_native_error'], failure)
            self.assertEqual(json.loads((out / 'ae-error.json').read_text()), failure)
            evidence['project_matches'] = False
            (out / 'ae-inspection.json').write_text(json.dumps(evidence))
            with self.assertRaises(adobe_common.AdobeError):
                ae.verify_package(out)

    def test_live_wait_accepts_late_poster_after_two_stable_polls(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            self.native_fixture(out, ae.validate('kinetic_type'))
            poster = (out / 'poster.png').read_bytes()
            (out / 'poster.png').unlink()
            sleeps = []
            def later(seconds):
                sleeps.append(seconds)
                if len(sleeps) == 1:
                    (out / 'poster.png').write_bytes(poster)
            with patch.object(ae.time, 'sleep', side_effect=later), patch.object(subprocess, 'run', side_effect=AssertionError('No app/process calls')):
                observed = ae.wait_for_native_files(out)
            self.assertEqual(len(observed), 3)
            self.assertEqual(len(sleeps), 2)

    def test_live_wait_timeout_keeps_uncertain_lease_and_no_completion(self):
        import adobe_common
        import session
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            with patch.dict(os.environ, {'FILM_EDITOR_HOME': str(out / 'home')}), patch.object(session, 'environment', return_value={'harness': 'synthetic-root'}), patch.object(session, 'require_authorised', return_value=True), patch.object(adobe_common, 'storage_check'), patch.object(ae.time, 'monotonic', side_effect=[0, 0, .02]), patch.object(ae.time, 'sleep'):
                with self.assertRaisesRegex(adobe_common.AdobeError, 'visibility timed out'):
                    with adobe_common.application_operation('after-effects', out):
                        ae.wait_for_native_files(out, timeout=.01)
                lease = out / 'home/leases/after-effects.json'
                self.assertEqual(json.loads(lease.read_text())['state'], 'uncertain')
            self.assertFalse((out / 'native-verification.json').exists())

    def test_offline_verification_never_waits(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            out = ae.build('kinetic_type', Path(d) / 'asset')
            self.native_fixture(out, ae.validate('kinetic_type'))
            with patch.object(ae, 'wait_for_native_files', side_effect=AssertionError('Offline verify must not wait')):
                self.assertEqual(ae.verify_package(out)['status'], 'native-verified')

    @unittest.skipUnless(shutil.which('node'), 'Node needed for isolated fake Adobe runtime')
    def test_inspection_dirty_or_unknown_project_is_observation_failure_only(self):
        for dirty in (True, None):
            with self.subTest(dirty=dirty), tempfile.TemporaryDirectory() as d:
                root = str(Path(d).resolve())
                harness = """
const fs=require('fs');const root=ROOT;
global.File=function(p){this.fsName=p;this.exists=fs.existsSync(p);this.open=()=>true;this.write=s=>fs.writeFileSync(p,s);this.close=()=>{}};
global.app={project:{file:new File(root+'/composition.aep'),dirty:DIRTY,
 save:()=>{throw Error('Unexpected save mutation');},close:()=>{throw Error('Unexpected close mutation');}}};
""".replace('ROOT', json.dumps(root)).replace('DIRTY', json.dumps(dirty))
                source = ae.inspection_jsx(ae.validate('kinetic_type'), root)
                subprocess.run(['node', '-e', harness+source], check=True, capture_output=True)
                report = json.loads((Path(d)/'ae-inspection.json').read_text())
                self.assertEqual(report['status'], 'inspection-failed')
                self.assertIn('dirty or cleanliness is unknown', report['message'])
                self.assertNotIn('project_matches', report)
                self.assertFalse((Path(d)/'composition.aep').exists())

    def test_observed_report_missing_clean_is_rejected(self):
        import adobe_common
        with tempfile.TemporaryDirectory() as d:
            out = ae.build('kinetic_type', Path(d) / 'asset')
            evidence = self.native_fixture(out, ae.validate('kinetic_type'))
            (out / 'ae-evidence.json').unlink()
            evidence.update(status='observed', project_matches=True, queue_output_matches=True)
            (out / 'ae-inspection.json').write_text(json.dumps(evidence))
            with self.assertRaises(adobe_common.AdobeError):
                ae.verify_package(out)

    def test_outside_root_and_style_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                ae.build('lower_third', Path(d) / 'out', project=Path(d) / 'project')
        for style in [{'accent': 'red'}, {'font': '\n'}, {'expression': 'code'}]:
            with self.assertRaises(ValueError):
                ae.validate('lower_third', style=style)


if __name__ == '__main__':
    unittest.main()
