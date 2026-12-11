#!/usr/bin/env python3
"""Compositing recipes (AE generator 5, PS subject and smart layout, Premiere hand-off): synthetic fixtures only.

Images are generated here, the "video" is a QuickTime header with padding; nothing launches Adobe or reads
personal media. Native behaviour is the root operator's runbook (docs/adobe-validation.md).
"""
import hashlib
import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from adobe_attest import sign_transport  # noqa: E402
import adobe_ae as ae
import adobe_ae_composite as comp
import adobe_common
import adobe_handoff as handoff
import adobe_ps_layout as layout
import adobe_ps_subject as subject
import adobe_qa as qa


def failure_handler(script):
    """The JSX catch block (between the catch and its finally) of a generated Photoshop builder."""
    match = re.search(r'\}\s*catch\s*\(error\)\s*\{(.*?)\}\s*finally\s*\{', script, re.S)
    assert match, 'generated JSX has no catch(error) ... finally block'
    return match.group(1)


def png(path, w=64, h=48, alpha=False, colour=(0x80, 0x40, 0x20), cutout=False):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    px = bytes(colour) + (b'\xff' if alpha else b'')
    if cutout:      # left third fully transparent, the rest opaque: what a real isolated subject looks like
        clear = bytes(colour) + b'\x00'
        raw = b''.join(b'\x00' + clear * (w // 3) + px * (w - w // 3) for _ in range(h))
    else:
        raw = b''.join(b'\x00' + px * w for _ in range(h))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6 if alpha else 2, 0, 0, 0))
                     + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))
    return path


def movie(path, pad=256):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00qt  ' + bytes(pad))
    return path


def psd_header(path, w, h):
    path.write_bytes(b'8BPS\x00\x01' + bytes(6) + b'\x00\x04' + struct.pack('>II', h, w) + b'\x00\x08\x00\x03' + bytes(64))


REQUESTS = {
    'photo_collage': {'photos': [{'path': 'src/a.png', 'x': .3, 'y': .5, 'width': .3, 'rotation': -3, 'enter': 'settle'},
                                 {'path': 'src/b.png', 'x': .7, 'y': .5, 'width': .3}], 'beat': .5},
    'registered_pair': {'photo': 'src/a.png', 'cutout': 'src/cut.png', 'pivot': [.5, .35],
                        'type_between': {'text': 'HOME', 'size': .3}},
    'mask_reveal': {'media': 'src/clip.mov', 'direction': 'down', 'shape': 'rounded', 'feather': 12, 'media_in': 1},
    'track_matte': {'media': 'src/clip.mov', 'text': 'CUBA', 'matte_type': 'alpha'},
    'footage_window': {'photo': 'src/a.png', 'footage': 'src/clip.mov', 'window': [.3, .3, .6, .6]},
}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'production'
        png(self.root / 'src/a.png')
        png(self.root / 'src/b.png', 40, 60)
        png(self.root / 'src/cut.png', alpha=True)
        movie(self.root / 'src/clip.mov')

    def build(self, recipe, name=None, content=None):
        return ae.build(recipe, self.root / 'graphics' / (name or recipe), content=content or REQUESTS[recipe], project=self.root)


class AfterEffectsCompositingPackages(Fixture):
    def test_every_recipe_builds_a_bound_generator_5_package(self):
        for recipe in comp.COMPOSITE:
            out = self.build(recipe)
            script = (out / 'build.jsx').read_text()
            self.assertIn('SPLICE87_GENERATED_AE_V5', script)
            self.assertIn('app.project.file !== null', script)
            self.assertNotIn('app.newProject', script)
            self.assertNotIn('app.project.close', script)
            manifest = json.loads((out / 'package.json').read_text())
            self.assertEqual(manifest['generator_version'], 5)
            self.assertEqual(manifest['root_relative'], 'graphics/' + recipe)
            self.assertEqual(manifest['script_sha256'], hashlib.sha256(script.encode()).hexdigest())
            config = ae.validate(recipe, REQUESTS[recipe])
            self.assertEqual(ae.package_source(config, out, manifest), script, recipe)
            with self.assertRaises(ValueError):
                ae.package_source(config, out, dict(manifest, generator_version=4))
            sidecar = json.loads((out / 'composition.mov.splice87.json').read_text())
            self.assertTrue(all(not Path(p).is_absolute() for p in sidecar['inputs'] + sidecar['outputs']))

    def test_generation_is_deterministic(self):
        out = self.build('registered_pair')
        manifest = json.loads((out / 'package.json').read_text())
        config = ae.validate('registered_pair', REQUESTS['registered_pair'])
        media = comp.check_media(out, manifest, config)
        self.assertEqual(comp.jsx(config, out, media), comp.jsx(config, out, media))
        self.assertEqual(comp.validate('registered_pair', REQUESTS['registered_pair']), config)

    def test_recipe_specific_native_ingredients(self):
        def src(recipe):
            return (self.build(recipe) / 'build.jsx').read_text()
        self.assertIn('ADBE Rotate Z', src('photo_collage'))
        pair = src('registered_pair')
        for needle in ('ADBE Anchor Point', 'Type between / editable', 'AlphaMode.STRAIGHT', 'identical dimensions'):
            self.assertIn(needle, pair)
        reveal = src('mask_reveal')
        for needle in ('ADBE Mask Shape', 'ADBE Mask Feather', 'inTangents', 'startTime'):
            self.assertIn(needle, reveal)
        matte = src('track_matte')
        for needle in ('setTrackMatte', 'TrackMatteType', 'mt.enabled=false'):
            self.assertIn(needle, matte)
        window = src('footage_window')
        self.assertIn('The window falls outside the frame', window)
        self.assertIn('shorter than in-point', window)

    def test_images_are_copied_and_video_is_hashed_in_place(self):
        out = self.build('footage_window')
        manifest = json.loads((out / 'package.json').read_text())
        roles = {m['role']: m for m in manifest['media']}
        self.assertEqual(roles['photo']['copy'], 'media/photo.png')
        self.assertTrue((out / 'media/photo.png').is_file())
        self.assertIsNone(roles['footage']['copy'])
        self.assertEqual(roles['footage']['sha256'], hashlib.sha256((self.root / 'src/clip.mov').read_bytes()).hexdigest())

    def test_validation_refuses_bad_requests(self):
        bad = [
            ('photo_collage', {'photos': []}),
            ('photo_collage', {'photos': [{'path': 'src/a.png'}]}),  # free layout needs x, y, width
            ('photo_collage', {'photos': [{'path': 'src/a.png', 'x': .5, 'y': .5, 'width': .3, 'enter': 'spin'}]}),
            ('photo_collage', {'photos': [{'path': 'src/a.png'}] * 12, 'layout': 'strip', 'beat': 1, 'duration': 6}),
            ('photo_collage', {'photos': [{'path': 'src/a.png', 'x': .5}], 'layout': 'strip'}),
            ('photo_collage', {'photos': [{'path': 'src/a.png'}], 'layout': 'strip', 'paper': 'yes'}),
            ('registered_pair', {'photo': 'src/a.png', 'cutout': 'src/a.jpg'}),
            ('registered_pair', {'photo': 'src/a.png', 'cutout': 'src/cut.png', 'photo_scale': [100, 103], 'cutout_scale': [101, 110]}),
            ('registered_pair', {'photo': 'src/a.png', 'cutout': 'src/cut.png', 'photo_scale': [100, 110], 'cutout_scale': [100, 104]}),
            ('registered_pair', {'photo': 'src/a.png', 'cutout': 'src/cut.png', 'type_between': {'text': 'X' * 40}}),
            ('mask_reveal', {'media': 'src/clip.mov', 'shape': 'ellipse', 'direction': 'down'}),
            ('mask_reveal', {'media': 'src/clip.mov', 'shape': 'rect', 'roundness': .1}),
            ('mask_reveal', {'media': 'src/a.png', 'media_in': 2}),
            ('mask_reveal', {'media': 'src/clip.mov', 'reveal': [2, 2]}),
            ('track_matte', {'media': 'src/clip.mov'}),
            ('track_matte', {'media': 'src/clip.mov', 'matte': 'shape', 'text': 'NO'}),
            ('track_matte', {'media': 'src/clip.mov', 'text': 'OK', 'matte_type': 'silhouette'}),
            ('footage_window', {'photo': 'src/a.png', 'footage': 'src/clip.mov', 'window': [.5, .5, .52, .9]}),
            ('footage_window', {'photo': 'src/clip.mov', 'footage': 'src/clip.mov', 'window': [.1, .1, .5, .5]}),
            ('mask_reveal', {'media': 'src/clip.mov', 'fps': 23.98}),
            ('mask_reveal', {'media': 'src/clip.mov', 'unknown': 1}),
        ]
        for recipe, content in bad:
            with self.assertRaises(ValueError, msg=f'{recipe} {content}'):
                ae.validate(recipe, content)
        with self.assertRaises(ValueError):
            ae.validate('mask_reveal', {'media': 'src/clip.mov'}, {'font_label': 'X'})
        self.assertEqual(ae.validate('mask_reveal', {'media': 'src/clip.mov', 'fps': 29.97})['fps'], 29.97)

    def test_out_of_root_inputs_are_refused(self):
        outside = Path(self.tmp.name) / 'elsewhere'
        png(outside / 'private.png')
        (self.root / 'src/link.png').symlink_to(outside / 'private.png')
        for path in ('/etc/hosts.png', '../elsewhere/private.png', 'src/../../elsewhere/private.png', '~/x.png', 'src\\a.png'):
            with self.assertRaises(ValueError, msg=path):
                ae.validate('mask_reveal', {'media': path})
        with self.assertRaises(ValueError):
            self.build('mask_reveal', 'escape', {'media': 'src/link.png'})
        self.assertFalse((self.root / 'graphics/escape').exists())
        with self.assertRaises(ValueError):
            self.build('mask_reveal', 'missing', {'media': 'src/none.png'})
        with self.assertRaises(ValueError):  # media recipes need an explicit production root
            ae.build('mask_reveal', self.root / 'graphics/x', content={'media': 'src/a.png'})
        with self.assertRaises(ValueError):  # output outside the root
            ae.build('mask_reveal', outside / 'pkg', content={'media': 'src/a.png'}, project=self.root)

    def test_cutout_must_carry_alpha_and_match_the_photo(self):
        png(self.root / 'src/flat.png')
        with self.assertRaises(ValueError):
            self.build('registered_pair', 'flat', dict(REQUESTS['registered_pair'], cutout='src/flat.png'))
        png(self.root / 'src/small_cut.png', 32, 24, alpha=True)
        with self.assertRaises(ValueError):
            self.build('registered_pair', 'size', dict(REQUESTS['registered_pair'], cutout='src/small_cut.png'))
        self.assertFalse((self.root / 'graphics/size').exists(), 'a refused build leaves no half package')
        (self.root / 'src/fake.mov').write_bytes(b'not a movie at all, padded' * 4)
        with self.assertRaises(ValueError):
            self.build('track_matte', 'fake', {'media': 'src/fake.mov', 'text': 'X'})

    def test_tampering_refuses_run_verify_and_render(self):
        import adobe_render
        for target in ('script', 'copy', 'video', 'manifest'):
            out = self.build('footage_window', 'tamper_' + target)
            if target == 'script':
                (out / 'build.jsx').write_text((out / 'build.jsx').read_text() + '\n// edited')
            elif target == 'copy':
                png(out / 'media/photo.png', 64, 48, colour=(1, 2, 3))
            elif target == 'video':
                movie(self.root / 'src/clip.mov', pad=300)
            else:
                m = json.loads((out / 'package.json').read_text())
                m['media'][0]['source'] = 'src/b.png'
                (out / 'package.json').write_text(json.dumps(m))
            with patch.object(adobe_common, 'run_script', side_effect=AssertionError('must not dispatch')):
                with self.assertRaises(adobe_common.AdobeError, msg=target):
                    ae.run_package(out)
            with self.assertRaises(adobe_common.AdobeError, msg=target):
                ae.verify_package(out)
            with self.assertRaises((adobe_common.AdobeError, ValueError), msg=target):
                adobe_render.render(out)
            movie(self.root / 'src/clip.mov')  # restore the shared fixture

    def test_moved_package_is_refused(self):
        out = self.build('mask_reveal')
        moved = self.root / 'elsewhere' / 'mask_reveal'
        moved.parent.mkdir()
        shutil.move(str(out), moved)
        with self.assertRaises(adobe_common.AdobeError):
            ae.verify_package(moved)

    def test_inspection_recovery_is_refused_for_compositing(self):
        out = self.build('track_matte')
        with self.assertRaises(ValueError):
            ae.prepare_inspection(out)

    def test_lifecycle_guard_knows_the_project_items(self):
        config = ae.validate('photo_collage', REQUESTS['photo_collage'])
        src = ae.lifecycle_jsx(config, self.root, 'reopen', 'lifecycle-' + '0' * 32 + '.json')
        data = json.loads(src[src.index('var C=') + 6:src.index(';\nvar report')])
        self.assertFalse(data['expect_title'])
        self.assertEqual(data['expect_items'], 1 + 2 + 2)  # comp + two photographs + Solids folder and paper solid
        self.assertEqual(data['expect_layers'], 3)

    @unittest.skipUnless(shutil.which('node'), 'node parses the generated ExtendScript as JavaScript')
    def test_generated_scripts_parse(self):
        for recipe in comp.COMPOSITE:
            out = self.build(recipe, 'parse_' + recipe)
            probe = out / 'parse.js'
            probe.write_text((out / 'build.jsx').read_text())
            r = subprocess.run(['node', '--check', str(probe)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, recipe + r.stderr)


def evidence_for(recipe, config, manifest):
    media = [{'role': m['role'], 'width': (m['dimensions'] or [1920, 1080])[0], 'height': (m['dimensions'] or [1920, 1080])[1],
              'has_alpha': bool(m['alpha']), 'straight': True if m['alpha'] else None,
              'duration': 30 if m['kind'] == 'video' else None} for m in manifest['media']]
    facts = {'media': media}
    if recipe == 'photo_collage':
        facts.update(paper=config['paper_ground'], photos=[
            {'position_keys': 2, 'scale_keys': 2, 'rotation_keys': 2, 'opacity_keys': 2,
             'first_key': config['start'] + i * config['beat']} for i in range(len(config['photos']))])
    elif recipe == 'registered_pair':
        facts.update(anchor=[[32, 16.8, 0]] * 2, position=[[960, 324, 0]] * 2, position_keys=[0, 0],
                     photo_scale=config['photo_scale'], cutout_scale=config['cutout_scale'],
                     index={'cutout': 1, 'type_between': 2, 'photo': 3})
    elif recipe == 'mask_reveal':
        facts.update(mask_keys=2, masks=1, mask_mode_add=True, direction=config['direction'], shape=config['shape'],
                     vertices=8 if config['shape'] == 'rounded' else 4, feather=config['feather'])
    elif recipe == 'track_matte':
        facts.update(track_matte=config['matte_type'], matte_is_track_matte=True, matte_enabled=False,
                     matte_scale_keys=2, matte_kind=config['matte'])
    else:
        facts.update(k=3.2, photo_scale=[100, 320], footage_scale=[50, 160], position_keys=[2, 2],
                     positions=[[[700, 400, 0], [960, 540, 0]]] * 2, masks=1, index={'footage': 1, 'photo': 2})
    return {'status': 'native-created', 'layers': comp.expected_layers(config), 'items': comp.expected_items(config),
            'width': config['width'], 'height': config['height'], 'fps': config['fps'], 'duration': config['duration'],
            'queued': True, 'rendered': False, 'composite': facts}


class NativeReadback(Fixture):
    def native(self, recipe, mutate=None):
        self.n = getattr(self, 'n', 0) + 1
        out = self.build(recipe, 'native_%s_%d' % (recipe, self.n))
        config = ae.validate(recipe, REQUESTS[recipe])
        manifest = json.loads((out / 'package.json').read_text())
        ev = evidence_for(recipe, config, manifest)
        if mutate:
            mutate(ev)
        (out / 'ae-evidence.json').write_text(json.dumps(ev))
        (out / 'composition.aep').write_bytes(b'SYNTHETIC AEP FIXTURE ONLY')
        ihdr = b'IHDR' + struct.pack('>IIBBBBB', config['width'], config['height'], 8, 6, 0, 0, 0)
        (out / 'poster.png').write_bytes(b'\x89PNG\r\n\x1a\n' + struct.pack('>I', 13) + ihdr + struct.pack('>I', zlib.crc32(ihdr) & 0xffffffff))
        sign_transport(out, 'after-effects')
        return out

    def test_matching_evidence_verifies_offline(self):
        for recipe in comp.COMPOSITE:
            record = ae.verify_package(self.native(recipe))
            self.assertEqual(record['status'], 'native-verified', recipe)

    def test_evidence_must_prove_the_composite(self):
        flaws = {
            'photo_collage': lambda e: e['composite']['photos'][1].update(first_key=2.0),
            'registered_pair': lambda e: e['composite'].update(index={'cutout': 2, 'type_between': 1, 'photo': 3}),
            'mask_reveal': lambda e: e['composite'].update(mask_keys=0),
            'track_matte': lambda e: e['composite'].update(matte_enabled=True),
            'footage_window': lambda e: e['composite'].update(footage_scale=[50, 100]),
        }
        for recipe, flaw in flaws.items():
            with self.assertRaises(adobe_common.AdobeError, msg=recipe):
                ae.verify_package(self.native(recipe, flaw))
        with self.assertRaises(adobe_common.AdobeError):
            ae.verify_package(self.native('mask_reveal', lambda e: e.update(items=5)))
        with self.assertRaises(adobe_common.AdobeError):
            ae.verify_package(self.native('registered_pair', lambda e: e['composite'].update(anchor=[[1, 1, 0], [2, 1, 0]])))

    def test_equal_but_wrong_registered_pivot_refuses(self):
        for key, wrong in [('anchor', [32, 18]), ('position', [960, 400])]:
            with self.subTest(key=key):
                out = self.native('registered_pair', lambda e: e['composite'].update({key: [wrong, wrong]}))
                with self.assertRaisesRegex(adobe_common.AdobeError, 'requested pivot'):
                    ae.verify_package(out)


class FrameQa(unittest.TestCase):
    def frame(self, w, h, fill):
        data = bytearray(w * h * 4)
        for y in range(h):
            for x in range(w):
                if fill(x, y):
                    data[(y * w + x) * 4:(y * w + x) * 4 + 4] = b'\x80\x80\x80\xff'
        return bytes(data)

    def test_registered_pivot_cropped_out_is_not_measurable(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp)
            (package / 'package.json').write_text(json.dumps({'media': [
                {'role': 'photo', 'dimensions': [1920, 1080]},
            ]}))
            config = {'width': 1080, 'height': 1920, 'pivot': [.15, .5]}
            with self.assertRaisesRegex(adobe_common.AdobeError, 'outside the visible frame'):
                qa.registered_pair(package / 'unused.mov', config, package)

    def test_measures(self):
        f = self.frame(10, 10, lambda x, y: y < 5)
        self.assertAlmostEqual(qa.coverage(f, 10, 10), .5)
        self.assertEqual(qa.centroid(f, 10, 10), (4.5, 2.0))
        self.assertAlmostEqual(qa.changed(f, self.frame(10, 10, lambda x, y: True)), .5)
        self.assertEqual(qa.coverage(f, 10, 10, paper=(0x80, 0x80, 0x80)), 0)

    def test_mask_reveal_down_passes_and_up_fails(self):
        config = ae.validate('mask_reveal', {'media': 'src/clip.mov', 'direction': 'down', 'duration': 3, 'fps': 25})
        w, h = 32, 18

        def fake(movie, cfg, idx):
            out = {}
            for i in idx:
                p = max(0, min(1, (i / cfg['fps'] - cfg['reveal'][0]) / (cfg['reveal'][1] - cfg['reveal'][0])))
                out[i] = self.frame(w, h, lambda x, y, p=p: y < p * h)
            return w, h, out
        with patch.object(qa, 'frames', fake):
            self.assertTrue(qa.mask_reveal(None, config)['passed'])
            self.assertFalse(qa.mask_reveal(None, dict(config, direction='up'))['passed'])

    def test_every_compositing_recipe_has_a_check(self):
        self.assertEqual(set(qa.COMPOSITE_CHECKS), set(comp.COMPOSITE))


class PremiereHandoff(unittest.TestCase):
    def setUp(self):
        self.probes = {}
        probe = patch.object(handoff, 'probe_movie', side_effect=lambda path: self.probes[path.resolve()])
        self.probe = probe.start()
        self.addCleanup(probe.stop)

    def package(self, **video):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        (d / 'composition.mov').write_bytes(b'synthetic movie bytes')
        stream = {'codec_type': 'video', 'codec_name': 'qtrle', 'pix_fmt': 'argb', 'width': 1920, 'height': 1080,
                  'avg_frame_rate': '25/1'}
        stream.update(video)
        self.probes[(d / 'composition.mov').resolve()] = {'streams': [stream]}
        (d / 'render-evidence.json').write_text(json.dumps({
            'state': 'rendered-and-decoded', 'output_sha256': hashlib.sha256(b'synthetic movie bytes').hexdigest(),
            'probe': {'streams': [stream], 'format': {'duration': '6'}}}))
        return d

    def test_ready_when_codec_rate_size_and_colour_fit(self):
        result = handoff.check(self.package(), '25', (1920, 1080))
        self.assertEqual(result['status'], 'ready', result['problems'])
        self.assertIn('Rec. 709', result['colour_note'])

    def test_refusals(self):
        cases = [({'avg_frame_rate': '30/1'}, '30000/1001'),
                 ({'codec_name': 'prores', 'profile': 'HQ', 'pix_fmt': 'yuv422p10le'}, '25'),
                 ({'color_primaries': 'bt2020'}, '25'),
                 ({'width': 1280, 'height': 720}, '25')]
        for video, fps in cases:
            self.assertEqual(handoff.check(self.package(**video), fps, (1920, 1080))['status'], 'refused', video)
        prores = self.package(codec_name='prores', profile='4444', pix_fmt='yuva444p10le', avg_frame_rate='30000/1001')
        self.assertEqual(handoff.check(prores, '29.97', (1920, 1080))['status'], 'ready')

    def test_changed_movie_is_refused(self):
        d = self.package()
        (d / 'composition.mov').write_bytes(b'something else')
        with self.assertRaises(adobe_common.AdobeError):
            handoff.check(d, '25', (1920, 1080))

    def test_unmatched_probe_claim_is_refused_even_when_file_hash_matches(self):
        d = self.package()
        self.probes[(d / 'composition.mov').resolve()]['streams'][0]['width'] = 1280
        result = handoff.check(d, '25', (1280, 1080))
        self.assertEqual(result['status'], 'refused')
        self.assertTrue(any('render metadata' in p for p in result['problems']))

    def test_rates(self):
        self.assertEqual(handoff.rate('29.97'), handoff.rate('30000/1001'))
        self.assertEqual(handoff.rate('2997/100'), handoff.rate('30000/1001'))
        self.assertEqual(handoff.rate('23.976'), handoff.rate('24000/1001'))
        self.assertNotEqual(handoff.rate('30'), handoff.rate('29.97'))
        with self.assertRaises(ValueError):
            handoff.rate('fast')


class PhotoshopSubject(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        png(self.root / 'photo.png', 64, 48)
        png(self.root / 'mask.png', 64, 48, alpha=True)

    def test_select_subject_package(self):
        out = self.root / 's'
        package = subject.build(self.root / 'photo.png', out, self.root, {'feather': 3, 'contract': 2})
        script = (out / 'build.jsx').read_text()
        for needle in ("s2t('autoCutout')", 'RvlS', 'userMaskFeather', 'hasUserMask', 'contract(', 'reopen PSD'):
            self.assertIn(needle, script)
        # A failed build closes the document it created, without saving, before rethrowing:
        # a failure leaves no state in Photoshop.
        handler = failure_handler(script)
        self.assertIn('doc.close(SaveOptions.DONOTSAVECHANGES)', handler.replace(' ', ''))
        self.assertLess(handler.index('DONOTSAVECHANGES'), handler.index('throw error'))
        self.assertIn('doc!==null', handler.replace(' ', ''))
        self.assertEqual(subject.load(out, self.root)['script_sha256'], package['script_sha256'])
        (out / 'build.jsx').write_text(script + '// edited')
        with self.assertRaises(ValueError):
            subject.load(out, self.root)

    def test_external_mask_package(self):
        out = self.root / 'e'
        subject.build(self.root / 'photo.png', out, self.root, {'mode': 'external_mask', 'feather': 4}, self.root / 'mask.png')
        script = (out / 'build.jsx').read_text()
        for needle in ("selectChannel('Msk ')", 'doc.paste()', "loadSelection('Trsp')", 'RvlA'):
            self.assertIn(needle, script)
        self.assertTrue(json.loads((out / 'package.json').read_text())['inputs']['mask']['alpha'])
        png(out / 'mask.png', 64, 48, alpha=True, colour=(9, 9, 9))
        with self.assertRaises(ValueError):
            subject.load(out, self.root)

    def test_refusals(self):
        for bad in ({'mode': 'magic'}, {'feather': -1}, {'contract': 500}, {'mode': 'external_mask', 'contract': 2}, {'x': 1}):
            with self.assertRaises(ValueError, msg=str(bad)):
                subject.validate(bad)
        with self.assertRaises(ValueError):
            subject.build(self.root / 'photo.png', self.root / 'a', self.root, {}, self.root / 'mask.png')
        with self.assertRaises(ValueError):
            subject.build(self.root / 'photo.png', self.root / 'b', self.root, {'mode': 'external_mask'})
        png(self.root / 'small.png', 32, 24)
        with self.assertRaises(ValueError):
            subject.build(self.root / 'photo.png', self.root / 'c', self.root, {'mode': 'external_mask'}, self.root / 'small.png')
        with tempfile.TemporaryDirectory() as other:
            png(Path(other) / 'p.png')
            with self.assertRaises(ValueError):
                subject.build(Path(other) / 'p.png', self.root / 'd', self.root)
            with self.assertRaises(ValueError):
                subject.build(self.root / 'photo.png', Path(other) / 'out', self.root)

    def test_verify_reads_the_app_report(self):
        out = self.root / 'v'
        subject.build(self.root / 'photo.png', out, self.root, {'feather': 2})
        report = {'status': 'saved', 'reopened': True, 'mode': 'select_subject', 'layers': 2, 'width': 64, 'height': 48,
                  'has_mask': True, 'mask_feather': 2, 'subject_bounds': [10, 5, 40, 44]}
        (out / 'subject-report.json').write_text(json.dumps(report))
        psd_header(out / 'subject.psd', 64, 48)
        png(out / 'subject.png', 64, 48, alpha=True, cutout=True)
        sign_transport(out, 'photoshop')
        sidecar = subject.verify(out, self.root)
        self.assertIn('photo.png', sidecar['inputs'])
        self.assertEqual(json.loads((out / 'native-verification.json').read_text())['status'], 'native-verified')
        for bad in ({'subject_bounds': None}, {'has_mask': False}, {'mask_feather': 0}, {'layers': 3}):
            (out / 'subject-report.json').write_text(json.dumps(dict(report, **bad)))
            with self.assertRaises(ValueError, msg=str(bad)):
                subject.verify(out, self.root)
        (out / 'subject-report.json').write_text(json.dumps(report))
        png(out / 'subject.png', 64, 48)  # RGB: no cutout alpha
        with self.assertRaises(ValueError):
            subject.verify(out, self.root)


class PhotoshopSmartLayout(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        png(self.root / 'a.png')
        png(self.root / 'b.png', 40, 60)

    def content(self, template='thumbnail'):
        return {'template': template, 'photos': [{'treatment': 'halftone'}, {'treatment': 'levels', 'focus_y': .3}]}

    def test_templates_build(self):
        for template in layout.TEMPLATES:
            out = self.root / template
            layout.build([self.root / 'a.png', self.root / 'b.png'], out, self.root, self.content(template))
            script = (out / 'build.jsx').read_text()
            for needle in ("c2t('Plc ')", "'GdMp'", "'Lvls'", "c2t('ClrH')", "c2t('Grup'),true", 'LayerKind.SMARTOBJECT'):
                self.assertIn(needle, script, template)
            # Photoshop 28 refuses the string event "placeEmbedded" ("The command <unknown> is not currently
            # available", native run 2026-12-11); the Place event embeds the same Smart Object.
            self.assertNotIn("s2t('placeEmbedded')", script, template)
            # Color Halftone must target the Smart Object's composite channel, not the frame mask maskTo() leaves
            # targeted (native run 2026-12-11: the filter halftoned the mask and no Smart Filter was read back).
            self.assertIn("c2t('RGB ')", script, template)
            body = script.split('function colorHalftone(){', 1)[1]
            self.assertLess(body.index('composite();'), body.index("c2t('ClrH')"), template)
            self.assertEqual(layout.load(out, self.root)['content']['template'], template)
            # A failed build closes the document it created, without saving, before rethrowing:
            # a failure leaves no state in Photoshop.
            handler = failure_handler(script)
            self.assertIn('doc.close(SaveOptions.DONOTSAVECHANGES)', handler.replace(' ', ''))
            self.assertLess(handler.index('DONOTSAVECHANGES'), handler.index('throw error'))
            self.assertIn('doc!==null', handler.replace(' ', ''))

    def test_refusals(self):
        for bad in ({'template': 'banner'}, {'photos': []}, {'photos': [{'treatment': 'sepia'}]}, {'levels': [200, 100, 1]},
                    {'halftone_radius': 2}, {'title': 'ONE  TWO'}, {'ink': 'blue'}, {'what': 1}):
            with self.assertRaises(ValueError, msg=str(bad)):
                layout.validate(bad)
        with self.assertRaises(ValueError):  # two photos described, one given
            layout.build([self.root / 'a.png'], self.root / 'x', self.root, self.content())
        with tempfile.TemporaryDirectory() as other:
            png(Path(other) / 'p.png')
            with self.assertRaises(ValueError):
                layout.build([Path(other) / 'p.png'], self.root / 'y', self.root)

    def test_tamper_and_verify(self):
        out = self.root / 'v'
        layout.build([self.root / 'a.png', self.root / 'b.png'], out, self.root, self.content())
        spec = layout.load(out, self.root)['content']
        want = layout.expected(spec)
        report = {'status': 'saved', 'reopened': True, 'template': 'thumbnail', 'layers': want['layers'], 'width': 1280,
                  'height': 720, 'smart_objects': 2, 'masked_smart_objects': 2, 'clipped_adjustments': 2,
                  'smart_filters': [1, 0], 'text_layers': 2}
        (out / 'layout-report.json').write_text(json.dumps(report))
        psd_header(out / 'layout.psd', 1280, 720)
        png(out / 'layout.png', 1280, 720)
        layout.verify(out, self.root)
        (out / 'layout-report.json').write_text(json.dumps(dict(report, smart_filters=[0, 0])))
        with self.assertRaises(ValueError):
            layout.verify(out, self.root)
        png(out / 'photo_02.png', 41, 60)
        with self.assertRaises(ValueError):
            layout.load(out, self.root)


class SyntheticFixture(unittest.TestCase):
    @unittest.skipUnless(shutil.which('ffmpeg'), 'the runbook fixture renders a test-pattern movie with ffmpeg')
    def test_runbook_fixture_builds_every_package(self):
        import adobe_demo
        with tempfile.TemporaryDirectory() as d, patch.object(adobe_demo, 'storage_check'):
            report = adobe_demo.compositing(Path(d) / 'fixture')
            self.assertEqual(len(report['packages']), 11)
            for recipe in comp.COMPOSITE:
                out = Path(d) / 'fixture' / (recipe + '_v01')
                manifest = json.loads((out / 'package.json').read_text())
                request = json.loads((out / 'request.json').read_text())
                config = ae.validate(recipe, request['content'], request['style'])
                self.assertEqual(ae.package_source(config, out, manifest), (out / 'build.jsx').read_text())


class RecipeMapping(Fixture):
    def test_art_direction_maps_to_compositing_style(self):
        import adobe_recipe
        style = {'palette': {'ink': '#112233', 'accent': '#E0654A', 'ground': '#EDE6D6'}, 'type': {'display': {'font': 'Futura-Bold'}}}
        out = adobe_recipe.prepare('after-effects', 'mask_reveal', style, {'media': 'src/clip.mov'},
                                   self.root / 'graphics/mapped', self.root)
        request = json.loads((Path(out) / 'request.json').read_text())
        self.assertEqual(request['style'], {'ink': '#112233', 'accent': '#E0654A', 'paper': '#EDE6D6', 'font': 'Futura-Bold'})


class VerificationCannotBeForged(Fixture):
    """A hand-written or copied report must not establish native-verified."""

    def test_subject_full_canvas_selection_and_opaque_png_do_not_pass(self):
        import tempfile as tf
        with tf.TemporaryDirectory() as d:
            root = Path(d)
            png(root / 'photo.png', 64, 48)
            out = root / 'v'
            subject.build(root / 'photo.png', out, root, {'feather': 2})
            base = {'status': 'saved', 'reopened': True, 'mode': 'select_subject', 'layers': 2, 'width': 64, 'height': 48,
                    'has_mask': True, 'mask_feather': 2}
            psd_header(out / 'subject.psd', 64, 48)
            sign_transport(out, 'photoshop')
            png(out / 'subject.png', 64, 48, alpha=True, cutout=True)
            (out / 'subject-report.json').write_text(json.dumps(dict(base, subject_bounds=[0, 0, 64, 48])))
            png(out / 'subject.png', 64, 48, alpha=True)       # select-all: RGBA but every pixel opaque
            with self.assertRaisesRegex(ValueError, 'nothing was isolated'):
                subject.verify(out, root)
            png(out / 'subject.png', 64, 48, alpha=True, cutout=True)   # a tight crop whose box fills the frame is fine
            self.assertEqual(subject.verify(out, root)['kind'], 'splice87/derived-asset')
            (out / 'subject-report.json').write_text(json.dumps(dict(base, subject_bounds=[10, 5, 40, 44])))
            png(out / 'subject.png', 64, 48, alpha=True, colour=(1, 2, 3))
            with self.assertRaisesRegex(ValueError, 'nothing was isolated'):
                subject.verify(out, root)
            png(out / 'subject.png', 64, 48, alpha=True, cutout=True)
            self.assertEqual(subject.verify(out, root)['kind'], 'splice87/derived-asset')

    def test_subject_report_is_only_inspected_without_a_signed_transport(self):
        import tempfile as tf
        with tf.TemporaryDirectory() as d:
            root = Path(d)
            png(root / 'photo.png', 64, 48)
            out = root / 'v'
            subject.build(root / 'photo.png', out, root, {'feather': 2})
            psd_header(out / 'subject.psd', 64, 48)
            png(out / 'subject.png', 64, 48, alpha=True, cutout=True)
            (out / 'subject-report.json').write_text(json.dumps({
                'status': 'saved', 'reopened': True, 'mode': 'select_subject', 'layers': 2, 'width': 64, 'height': 48,
                'has_mask': True, 'mask_feather': 2, 'subject_bounds': [10, 5, 40, 44]}))
            subject.verify(out, root)                          # a person typed this report: no transport.json at all
            self.assertEqual(json.loads((out / 'native-verification.json').read_text())['status'], 'native-inspected')
            (out / 'transport.json').write_text(json.dumps({'app': 'photoshop', 'state': 'returned'}))
            subject.verify(out, root)
            self.assertEqual(json.loads((out / 'native-verification.json').read_text())['status'], 'native-inspected')
            other = sign_transport(out, 'photoshop', script_sha256='0' * 64)   # signed, but for a different script
            subject.verify(out, root)
            self.assertEqual(json.loads((out / 'native-verification.json').read_text())['status'], 'native-inspected')


if __name__ == '__main__':
    unittest.main()
