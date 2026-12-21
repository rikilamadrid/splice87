"""Offline checks for Film School. No Adobe, leases, media, downloads or rendering."""
import contextlib
import copy
from email.message import Message
from html.parser import HTMLParser
import io
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import adobe_ae as ae
import adobe_ae_lab as lab
import adobe_qa
import creative_recipes
import film_school as school
import motion_lifecycle
import story_review


sys.path.insert(0, str(school.ROOT / 'tools'))
import film_school_reader as reader
import visual_review as viewer


FIXTURES = school.ROOT / school.EXAMPLES


def read(name):
    return json.loads((FIXTURES / (name + '.json')).read_text())


def proposal(**overrides):
    return school.study(dict(read('analogy'), **overrides), creative_recipes.load())


class EditorialDecisions(unittest.TestCase):
    def test_inventory_and_sources(self):
        manifest = school.check()
        self.assertEqual(len(manifest['skills']), 13)
        self.assertEqual(set(manifest['jobs']), set(school.LESSONS))
        self.assertEqual(len(manifest['lab']), 6)
        self.assertFalse(manifest['native_evidence'])
        self.assertEqual(manifest['lab']['collage']['required_media'],
                         ['sources/clock.png', 'sources/gate.png', 'sources/ticket.png'])
        self.assertEqual(manifest['lab']['transition']['required_media'], ['sources/closed-gate.png'])
        self.assertEqual(set(p.parent.name for p in (school.ROOT / school.SCHOOL).glob('*/SKILL.md')),
                         {l.skill for l in school.LESSONS.values()})

    def test_illustrator_only_for_reusable_components_with_source(self):
        manifest = school.check()
        self.assertEqual(manifest['illustrator']['boards'], 2)
        self.assertEqual(manifest['illustrator']['layers'], 8)
        brief = dict(job='sequence', intent='reveal', before='One signal', after='Two linked marks')
        for materials in ('graphics', 'graphics,components=2', 'graphics,vector-master,components=1',
                          'vector-master,components=2'):
            self.assertNotIn('vector_study', school.study(dict(brief, has=materials), []))
        choice = school.study(dict(brief, has='graphics,vector-master,components=2'), [])
        self.assertEqual(choice['decision'], 'compare-only')
        self.assertFalse(choice['vector_study']['native_evidence'])
        self.assertTrue(choice['vector_study']['reference'].endswith('#illustrator-plates'))

    def test_lesson_contract_and_local_links(self):
        for path in (school.ROOT / school.SCHOOL).rglob('*.md'):
            body = path.read_text()
            if path.name == 'SKILL.md':
                self.assertIn('name: ' + path.parent.name + '\n', body)
                for section in ('**Experimental**', '## Principle and decision', '## Reference and traps',
                                '## Exercise and acceptance', '../casebook.md#', '../motion-lab.md#native-validation'):
                    self.assertIn(section, body, path.name)
                self.assertRegex(body, r'(?im)^## .*recipe$')
                self.assertRegex(body, r'\d\d:\d\d.*casebook\.md#')
            for link in re.findall(r'\]\(([^)\s]+)\)', body):
                if link.startswith(('https://', 'http://')):
                    continue
                target, _, anchor = link.partition('#')
                dest = (path.parent / target).resolve() if target else path
                self.assertTrue(dest.is_file() and school.ROOT in dest.parents, (path, link))
                if anchor:
                    headings = re.findall(r'^#+ (.+)$', dest.read_text(), re.M)
                    anchors = [re.sub(r'[^\w -]', '', h.lower()).replace(' ', '-') for h in headings]
                    self.assertIn(anchor, anchors, (path, link))

    def test_each_job_has_an_achievable_comparison(self):
        bridge = {'out': {'kind': 'video', 'place': 'ticket office'},
                  'in': {'kind': 'video', 'place': 'pier', 'audio': 'ambience'}}
        jobs = {
            'essay': ('contrast', 'script,plan', None),
            'ending': ('reveal', 'plan', None),
            'performance': ('emotion', 'script', None),
            'reaction': ('emotion', 'video', None),
            'bridge': ('place-change', 'video', bridge),
            'analogy': ('time-jump', 'video,photo', read('analogy')['join']),
            'sequence': ('reveal', 'graphics', None),
            'emphasis': ('introduce', 'graphics', None),
            'occlusion': ('reveal', 'photo,graphics', None),
            'phrase': ('rhythm', 'music,dialogue', None),
            'proof': ('reveal', 'archive,provenance', None),
            'relationship': ('memory', 'photos=2', None),
            'orientation': ('place-change', 'places=2,provenance', None),
            'continuity': ('continuity', 'video', None),
            'study': ('reveal', 'reference', None),
            'review': ('continuity', 'plan', None),
        }
        self.assertEqual(set(jobs), set(school.LESSONS))
        for job, (intent, has, join) in jobs.items():
            with self.subTest(job=job):
                result = proposal(job=job, intent=intent, has=has, join=join)
                self.assertEqual(result['decision'], 'compare-only')
                self.assertEqual(Path(result['skill']).parent.name, school.LESSONS[job].skill)
                self.assertEqual(proposal(job=job, intent=intent, has='', join=join)['decision'], 'keep-control')
                if job == 'bridge':
                    self.assertEqual(result['join'], 'j-cut')

    def test_voice_direction_uses_the_existing_lesson_before_commissioning(self):
        brief = read('performance')
        result = school.study(brief, creative_recipes.load())
        self.assertEqual(result['decision'], 'compare-only')
        self.assertEqual(Path(result['skill']).parent.name, school.LESSONS['phrase'].skill)
        self.assertIsNone(result['comparison'])
        for missing in (dict(has='music'), dict(intent='place-change'), dict(job='essay')):
            self.assertEqual(school.study(dict(brief, **missing), creative_recipes.load())['decision'],
                             'keep-control')
        for field in ('tone', 'intent'):
            with self.assertRaises(ValueError):
                school.study({**brief, field: []}, creative_recipes.load())

    def test_bridge_needs_observed_material_and_cannot_bypass_meaning(self):
        observed = {'out': {'kind': 'video', 'place': 'quay'}, 'in': {'kind': 'video', 'place': 'pier'}}
        for brief in (dict(job='bridge', join={'out': {}, 'in': {}}),
                      dict(job='bridge', join=dict(observed, out={'kind': 'video'})),
                      dict(job='bridge', link=None), dict(has='video'), dict(used=['edit.transition-select'])):
            with self.subTest(brief=brief):
                self.assertEqual(proposal(**brief)['decision'], 'keep-control')
        self.assertEqual(proposal(job='bridge', join=observed)['join'], 'dissolve')

    def test_only_explicit_study_routes_to_lessons(self):
        with contextlib.redirect_stdout(io.StringIO()) as result:
            self.assertEqual(creative_recipes.main(['study', str(FIXTURES / 'analogy.json')]), 0)
        data = json.loads(result.getvalue())
        self.assertEqual(data['decision'], 'compare-only')
        self.assertEqual(data['join'], 'match-graphic')
        self.assertIn('ED4', data['cards'])
        self.assertTrue(data['skill'].endswith('/graphic-metaphor/SKILL.md'))
        self.assertEqual(data['status'], 'experimental')
        normal = creative_recipes.find(creative_recipes.load(), 'time-jump', has={'video': 1})
        self.assertTrue(normal)
        self.assertFalse(any('skill' in row for row in normal))

    def test_visual_rhyme_alone_is_insufficient(self):
        j = read('analogy')['join']
        for bad in (dict(link=''), dict(intent='emotion'), dict(join=None), dict(has='music'),
                    dict(join=dict(j, **{'in':dict(j['in'], shape='rectangle')})),
                    dict(join=dict(j, **{'in':dict(j['in'], subject={'x': .22, 'y': .45})})),
                    dict(join=dict(j, **{'in':dict(j['in'], subject={'x': .61})}))):
            with self.subTest(bad=bad):
                result = proposal(**bad)
                self.assertEqual(result['decision'], 'keep-control')
                self.assertTrue(result['missing'])
                self.assertNotIn('skill', result)
                self.assertNotIn('join', result)

    def test_specific_questions_require_their_material(self):
        inputs = [
            ('proof', 'reveal', 'archive', 'provenance'),
            ('orientation', 'place-change', 'places=2', 'provenance'),
            ('relationship', 'memory', 'photo', 'photos=2'),
            ('phrase', 'emotion', 'music', 'ambience'),
            ('occlusion', 'introduce', 'graphics', 'video'),
        ]
        for job, intent, has, missing in inputs:
            with self.subTest(job=job):
                args = dict(job=job, intent=intent, has=has, join=None)
                self.assertEqual(proposal(**args)['decision'], 'keep-control')
                args['has'] += ',' + missing
                self.assertEqual(proposal(**args)['decision'], 'compare-only')

    def test_places_are_not_a_track_and_words_need_speech(self):
        for intent in ('time-jump', 'place-change'):
            base = dict(job='orientation', intent=intent, has='places=2,provenance', join=None)
            self.assertIsNone(proposal(**base)['comparison'])
            base['has'] += ',track'
            self.assertEqual(proposal(**base)['comparison'], 'map.route')
        base = dict(job='emphasis', intent='rhythm', has='graphics', join=None)
        self.assertEqual(proposal(**base)['decision'], 'keep-control')
        base['has'] += ',dialogue'
        self.assertEqual(proposal(**base)['comparison'], 'type.kinetic-words')

    def test_refuse_vague_belief_reuse_and_conflicting_observations(self):
        for args in (dict(after=''), dict(before=read('analogy')['after']), dict(job='show-off'),
                     dict(intent='whip'), dict(join={'out': {}, 'in': {}, 'intent': 'memory'}),
                     dict(join={'out': 3, 'in': {}})):
            with self.assertRaises(ValueError):
                proposal(**args)
        again = dict(job='relationship', intent='memory', has='photos=3', used=['photo.editorial'], link=None)
        self.assertEqual(proposal(**again)['decision'], 'keep-control')
        again['reprise'] = 'The second photograph now exposes the missing date.'
        self.assertEqual(proposal(**again)['decision'], 'compare-only')


class Review(unittest.TestCase):
    def run_qa(self, version, with_notes=True):
        args = ['qa', str(FIXTURES / ('paper-' + version + '.json')), '--json']
        if with_notes:
            args.extend(['--school-notes', str(FIXTURES / ('notes-' + version + '.json'))])
        with contextlib.redirect_stdout(io.StringIO()) as result:
            rc = story_review.main(args)
        return rc, json.loads(result.getvalue())

    def test_deliberate_weaknesses_and_revision(self):
        rc, plain = self.run_qa('a', False)
        self.assertEqual(rc, 0)
        self.assertNotIn('school', plain)
        rc, a = self.run_qa('a')
        self.assertEqual(rc, 0)
        self.assertEqual({row['code'] for row in a['findings']},
                         {'monotone-pacing', 'generic-design', 'anonymous-type', 'effect-without-purpose',
                          'unmotivated-join', 'audio-edge', 'mechanical-motion', 'lost-turn',
                          'archive-repeat', 'slideshow'})
        self.assertEqual(sum(f['code'] == 'archive-repeat' for f in a['findings']), 2)
        self.assertTrue(all(f['severity'] == 'warn' and f['t'] is not None for f in a['findings']))
        rc, b = self.run_qa('b')
        self.assertEqual((rc, b['findings']), (0, []))
        self.assertEqual(a['school'], b['school'])
        self.assertNotIn('approved', b)

    def review(self, notes, pictures=None):
        pictures = pictures if pictures is not None else [{'id': 'a', 't0': 0, 't1': 2}]
        return school.review(pictures, [], {'plan_sha256': 'x', 'items': notes}, 'x', story_review.finding, story_review.PANEL_ROLES)

    def test_reject_stale_unknown_or_malformed_observations(self):
        with self.assertRaises(ValueError):
            school.review([], [], read('notes-a'), 'changed', story_review.finding, story_review.PANEL_ROLES)
        for notes in ({'orphan': {}}, {'a': {'step_lu': math.nan}}, {'a': {'audio_edge': 'ok'}},
                      {'a': {'approved': True}}, {'a': {'effects': 'glow'}}, {'a': {'reason': '  '}}):
            with self.assertRaises(ValueError):
                self.review(notes)
        self.assertEqual(self.review({})[0]['code'], 'school-unassessed')

    def test_range_overlap_and_meaningful_return(self):
        p = [{'id': 'a', 't0': 0, 't1': 2, 'sourceIn': 7, 'sourceOut': 9},
             {'id': 'b', 't0': 2, 't1': 4, 'sourceIn': 9, 'sourceOut': None}]
        n = dict(origin='archive', source_id='same-negative', audio_edge='continuous')
        notes = {'a':n, 'b':dict(n)}
        self.assertEqual(self.review(notes, p), [])
        p[1]['sourceIn'] = 8.5
        self.assertEqual(self.review(notes, p)[0]['code'], 'archive-repeat')
        notes['b']['reprise'] = 'Now the timestamp contradicts the witness.'
        self.assertEqual(self.review(notes, p), [])

    def test_frozen_frame_only_reuses_the_observed_source_point(self):
        n = dict(origin='archive', source_id='quay', audio_edge='silent')
        a = dict(id='a', t0=0, t1=2, sourceIn=7, sourceOut=9)
        b = dict(id='b', t0=2, t1=5, freeze_at=9)
        notes = {'a': n, 'b': n}
        self.assertEqual(self.review(notes, [a, b]), [])
        self.assertEqual(self.review(notes, [a, dict(b, freeze_at=8.5)])[0]['code'], 'archive-repeat')
        for bad in (dict(b, freeze_at=-1), dict(a, src_in=8), dict(a, sourceOut=6)):
            with self.assertRaises(ValueError):
                self.review({bad['id']: n}, [bad])

    def test_panels_are_not_a_slideshow(self):
        notes = {str(i): dict(origin='camera', audio_edge='silent') for i in range(3)}
        for extra in ({'group': 'proof'}, {'role': 'grid'}, {'role': 'right'}, {'under_picture': True}):
            panels = [dict(id=str(i), kind='img', t0=i, t1=i+1, **extra) for i in range(3)]
            self.assertEqual(self.review(notes, panels), [])

    def test_deliberate_abrupt_change_and_constant_speed(self):
        n = dict(origin='camera', curve='linear', audio_edge='intentional', step_lu=-5, effects=['mask'])
        self.assertEqual({f['code'] for f in self.review({'a': n})},
                         {'audio-edge', 'mechanical-motion', 'effect-without-purpose'})
        n.update(timing='Second hand advances at a steady rate.', sound_reason='The door closes.',
                 loss='The minute hand would cross the credit.')
        self.assertEqual(self.review({'a': n}), [])


class Supervision(unittest.TestCase):
    def setUp(self):
        self.plan = read('paper-cup')
        self.notes = read('notes-cup')
        self.rev = self.notes['supervision']
        self.pictures, self.graphics = story_review.plan_items(self.plan)

    def flags(self):
        return school.review(self.pictures, self.graphics, self.notes,
                             story_review.sha256_file(FIXTURES / 'paper-cup.json'),
                             story_review.finding, story_review.PANEL_ROLES)

    def test_revision_and_unnecessary_closing_line(self):
        self.assertEqual(self.flags(), [])
        line = self.rev['lines'][0]
        self.rev['lines'].append(dict(line, t0=18, t1=19.5, qualifier_at=17.75))
        self.rev['music'].append(dict(t0=9, t1=11))
        self.rev['answer'] = 'pause'
        self.rev['revision'] = self.rev['first_read'].upper()
        self.assertEqual([(i['code'], i['item'], i['t']) for i in self.flags()],
                         [('early-answer', 'pause', 8), ('unchanged-reading', 'pause', 8),
                          ('covered-beat', 'pause', 10), ('covered-beat', 'circle', 18)])
        self.assertTrue(all(i['severity'] == 'warn' for i in self.flags()))

    def test_lines_need_readable_evidence_and_timed_qualification(self):
        line = self.rev['lines'][0]
        line.update(t0=3, t1=5, qualifier_at=4.5)
        self.assertEqual([i['code'] for i in self.flags()], ['claim-before-evidence', 'late-qualifier'])
        line.update(t0=4.25, qualifier_at=4.25)
        self.assertFalse(self.flags())
        del line['qualifier_at']
        self.assertEqual(self.flags()[0]['code'], 'late-qualifier')
        line['basis'] = 'reconstruction'
        self.assertEqual(self.flags()[0]['code'], 'late-qualifier')
        line['basis'] = 'record'
        self.assertFalse(self.flags())

    def test_adjacent_music_and_intersecting_title(self):
        self.rev['music'] = [dict(t0=9, t1=10), dict(t0=11, t1=18)]
        self.graphics.append(dict(id='label', role='title', text='Objects', t0=17, t1=18))
        self.notes['items']['label'] = dict(origin='design', detail='Pencil', type_role='name', type_cue='draw')
        self.assertFalse(self.flags())
        self.graphics[0]['t1'] = 18.5
        self.assertEqual(self.flags()[0]['code'], 'covered-beat')
        self.assertIn('title', self.flags()[0]['message'])

    def test_sheet_is_optional_and_cannot_refer_to_other_edits(self):
        original = copy.deepcopy(self.rev)
        for override in ({'challenge': 'typo'}, {'lines': False}, {'approval': True},
                         {'lines': [dict(original['lines'][0], known_at=5)]},
                         {'lines': [dict(original['lines'][0], qualifier_at=math.nan)]},
                         {'music': [{'t0': True, 't1': 11}]}, {'music': [{'t0': 18, 't1': 24}]},
                         {'protect': [dict(original['protect'][0], t1=14)]},
                         {'protect': [dict(original['protect'][0], **{'yield': ['fx']})]}):
            self.notes['supervision'] = dict(original, **override)
            with self.subTest(override=override), self.assertRaises(ValueError):
                self.flags()
        del self.notes['supervision']
        self.assertFalse(self.flags())


class ReadingRoom(unittest.TestCase):
    def test_curriculum_and_storyboards_are_local_and_navigable(self):
        class Audit(HTMLParser):
            def handle_starttag(inner, tag, attrs):
                tags.append(tag)
                fields = dict(attrs)
                self.assertFalse(any(n.startswith('on') or n in ('src', 'srcset', 'action') for n in fields))
                if 'id' in fields:
                    self.assertNotIn(fields['id'], ids)
                    ids.add(fields['id'])
                if 'href' in fields:
                    links.add(fields['href'])

        tags, ids, links = [], set(), set()
        page = reader.reader()
        parsed = Audit()
        parsed.feed(page)
        parsed.close()
        self.assertFalse(set(tags) & {'script', 'iframe', 'object', 'form', 'embed', 'image', 'img', 'link'})
        self.assertNotRegex(page, r'(?i)@import|url\(')
        self.assertEqual(tags.count('figure'), 9 + 6 * 3)
        self.assertEqual(tags.count('figcaption'), tags.count('figure'))
        self.assertEqual(tags.count('details'), len(list(FIXTURES.glob('*.json'))))
        self.assertGreaterEqual(tags.count('textarea'), 4)
        self.assertIn('storyboards-listening-worksheet', ids)
        self.assertTrue(all(lesson.skill in ids for lesson in school.LESSONS.values()))
        self.assertFalse([h for h in links if not h.startswith('https://')
                          and not (h.startswith('#') and h[1:] in ids)])
        self.assertNotIn(str(school.ROOT), page)

    def test_plate_reuses_recipe_layers_cubics_and_shared_marks(self):
        import xml.etree.ElementTree as ET
        source = json.loads((FIXTURES / 'vector-locator.json').read_text())
        sheet = ET.fromstring('<root>' + reader.vector_board(source, 'Locator', 'location')
                              + reader.vector_board(source, 'Legend', 'key') + '</root>')
        self.assertEqual(len(sheet.findall('.//g[@data-layer]')), 8)
        self.assertEqual([x.get('href') for x in sheet.findall('.//use')],
                         ['#location-symbol-0', '#location-symbol-0', '#key-symbol-0'])
        self.assertEqual(len(sheet.findall('.//text[@data-fill="Signal"]')), 1)
        curve = sheet.find('.//path[@data-item="Centre"]').get('d')
        self.assertEqual(curve.count('C'), 4)
        self.assertTrue(curve.endswith('20.0 14.0Z'))
        self.assertIn('id="plate-swatch"', reader.reader())

    def test_preview_only_accepts_typed_data_and_escapes_text(self):
        source = json.loads((FIXTURES / 'vector-locator.json').read_text())
        source['layers'][-1]['items'][-1]['text'] = '<script>unsafe</script>'
        result = reader.vector_board(source, 'Legend', 'key')
        self.assertNotIn('<script>', result)
        self.assertIn('&lt;script&gt;', result)
        with self.assertRaises(ValueError):
            reader.vector_board(source, 'Legend', 'bad" onload="bad')
        source['palette']['Signal'] = 'url(#bad)'
        with self.assertRaises(ValueError):
            reader.vector_board(source, 'Legend', 'key')

    def test_six_art_studies_reuse_the_same_editable_drawings(self):
        names = {path.stem for path in FIXTURES.glob('*.svg')}
        self.assertEqual(len(names), 6)
        chapter = reader.BOOK / 'storyboards.md'
        page = reader.markup(chapter, chapter.read_text())
        self.assertEqual(page.count('class="triptych"'), len(names))
        labels = set()
        for name in names:
            self.assertIn(f'id="storyboards-{name}"', page)
            panels = reader.panel_nodes(name)
            self.assertEqual(len(panels), 3)
            for style in ('no-name', 'predict'):
                self.assertIn(f'id="{style}-{name}" aria-controls="panels-{name}"', page)
                self.assertIn(f'for="{style}-{name}"', page)
            display = [t.text.lower() for p in panels for t in p.iter('text') if t.get('class') == 'film-name']
            self.assertEqual(list(dict.fromkeys(display)), name.split('-'))
            for panel in panels:
                self.assertNotIn('x', panel.attrib)
                self.assertEqual(panel.get('viewBox'), '0 0 320 180')
                self.assertEqual(panel.get('role'), 'img')
                label = panel.findtext('title')
                self.assertNotIn(label, labels)
                labels.add(label)
                self.assertIn('<title>' + label + '</title>', page)
        self.assertEqual(len(labels), 18)

    def test_an_edit_must_account_for_every_frame_and_match_its_drawing(self):
        chapter = reader.BOOK / 'storyboards.md'
        source = chapter.read_text()
        for original, changed in (('036–108', '035–108'), ('036–108', '037–108'),
                                  ('108–144', '108–145'), ('108–144', '108–143'),
                                  ('low-water.svg', 'carbon-copy.svg')):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                reader.markup(chapter, source.replace(original, changed, 1))

    def test_title_and_supporting_labels_fit_their_clean_reading_windows(self):
        source = (reader.BOOK / 'storyboards.md').read_text()
        inspected = 0
        for path in FIXTURES.glob('*.svg'):
            study = source.split('/' + path.name + ')', 1)[1].split('**Try in', 1)[0]
            rows = re.findall(r'^\| [^|\n]+ · (\d+)–(\d+) \| ([^|]+) \|', study, re.M)
            self.assertEqual(len(rows), 3)
            for panel, (first, last, action) in zip(reader.panel_nodes(path.stem), rows):
                # Include secondary labels. A ghost impression counts again conservatively.
                words = sum(len(t.text.split()) for t in panel.iter('text'))
                if not words:
                    continue
                lo, hi = int(first), int(last)
                hold = re.search(r'Read f(\d+)–(\d+)', action)
                if hold:
                    lo, hi = int(hold[1]), int(hold[2])
                self.assertTrue(int(first) <= lo < hi <= int(last))
                self.assertGreaterEqual(hi - lo, math.ceil(24 * motion_lifecycle.reading_time(words)), path.name)
                inspected += 1
        self.assertEqual(inspected, 9)

    def test_record_sleeve_remains_square_in_a_wide_frame(self):
        page = reader.reader()
        sleeve = reader.panel_nodes('in-reply')[1].find('svg')
        self.assertEqual(sleeve.get('width'), sleeve.get('height'))
        self.assertEqual(int(sleeve.get('x')) * 2 + int(sleeve.get('width')), 320)
        self.assertEqual(sleeve.get('viewBox'), '0 0 180 180')
        # The nested square must not inherit the wide frame sizing rules.
        self.assertNotRegex(page, r'(?:^|[\s}])svg\s*\{[^}]*width\s*:')

    def test_only_local_inert_shapes_enter_the_reader(self):
        with self.assertRaises(ValueError):
            reader.panel_nodes('../other')
        original = (FIXTURES / 'low-water.svg').read_text()
        for part in ('<script/>', '<image/>', '<g onload="x"/>', '<rect fill="url(#external)"/>'):
            with self.subTest(part=part), patch.object(Path, 'read_text',
                                                       return_value=original.replace('<title>', part + '<title>', 1)):
                with self.assertRaises(ValueError):
                    reader.panel_nodes('low-water')

    def test_escaped_text_and_stale_board(self):
        source = reader.BOOK / 'storyboards.md'
        text = reader.markup(source, '<script>bad</script> [link](file:///x)')
        self.assertNotIn('<script>', text)
        self.assertNotIn('href=', text)
        with self.assertRaises(ValueError):
            reader.markup(source, source.read_text().replace('ring · 000–048', 'ring · 000–049'))

    def test_registration_is_explicit_and_versioned(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lib = viewer.Library(root / 'state', create=True)
            self.assertEqual(viewer.Library(root / 'state').route, lib.route)
            page = root / 'view.html'
            page.write_text('<h1>Local</h1>')
            other = root / 'v2.html'
            other.write_text('<h1>New</h1>')
            lib.add('study', page, '<Private>')
            self.assertEqual(lib.page('study'), page.read_text())
            self.assertIn('&lt;Private&gt;', lib.page(''))
            self.assertNotIn(str(root), lib.page(''))
            for name in ('../view', 'a/b', 'index.html', ''):
                with self.assertRaises(ValueError):
                    lib.add(name, page, '')
            with self.assertRaises(ValueError):
                lib.add('study', other, '')
            with self.assertRaises(ValueError):
                lib.add('file', lib.reference('study'), '')
            link = root / 'link.html'
            link.symlink_to(page)
            with self.assertRaises(ValueError):
                lib.add('alias', link, '')

    def test_private_viewer_requests_without_a_socket(self):
        class Library:
            route = '/test-only/'

            @staticmethod
            def page(name):
                if name != 'study':
                    raise ValueError('missing')
                return '<h1>Read</h1>'

        def request(path, host=viewer.HOST, origin=None, client='127.0.0.1'):
            handler = object.__new__(viewer.Review)
            handler.command = 'GET'
            handler.path = path
            handler.server = SimpleNamespace(library=Library())
            handler.client_address = (client, 1)
            handler.headers = Message()
            handler.headers['Host'] = host
            if origin:
                handler.headers['Origin'] = origin
            result = []
            handler.respond = lambda status, body: result.append((status, body))
            handler.do_GET()
            return result[0]

        path = Library.route + 'study'
        self.assertEqual(request(path), (200, b'<h1>Read</h1>'))
        self.assertEqual(request('/'), (404, b''))
        self.assertEqual(request(Library.route + '../view'), (404, b''))
        self.assertEqual(request(Library.route + 'other'), (404, b''))
        self.assertEqual(request(path, host='other.invalid'), (403, b''))
        self.assertEqual(request(path, origin='https://other.invalid'), (403, b''))
        self.assertEqual(request(path, client='192.0.2.1'), (403, b''))
        self.assertEqual(viewer.ADDRESS[0], '127.0.0.1')
        self.assertIn("script-src 'none'", viewer.CSP)


class MotionLab(unittest.TestCase):
    def config(self, recipe):
        return ae.validate(recipe, read(recipe))

    def test_existing_demo_keeps_its_original_scope(self):
        import adobe_demo
        self.assertEqual(adobe_demo.DEMO_RECIPES,
                         ae.LEGACY_RECIPES + ('lower_third_reveal', 'type_stagger', 'parallax_depth'))
        self.assertTrue(set(lab.COUNTS).isdisjoint(adobe_demo.DEMO_RECIPES))

    def test_build_inputs_and_frame_boundaries(self):
        for name in lab.COUNTS:
            with self.subTest(recipe=name):
                self.assertEqual(ae.validate(name)['duration'], 6)
                c = self.config(name)
                design = lab.layout(c)
                self.assertEqual(design['frame'], [3,14,20,32,42,58,68,130,141])
                for fps in (24,25,30,50,60):
                    c = ae.validate(name, {'fps':fps, 'duration':5})
                    keys = lab.layout(c)['frame']
                    self.assertEqual(sorted(set(keys)), keys)
                    self.assertLess(keys[-1]+1, fps*5)
                for bad in ({'width':720, 'height':1280}, {'duration':4}, {'duration':5.001},
                            {'fps':23}, {'expression':'alert(1)'}, {'route_kind':'geographic'},
                            {'points':[[.1,.2],[.4,.6]]}):
                    with self.assertRaises(ValueError):
                        ae.validate(name, bad)
        self.assertEqual(ae.validate('type_stagger')['duration'], 4)

    def test_budget_reading_time_after_last_reveal(self):
        copy = {'subtitle': 'THE BOAT HAS ALREADY LEFT'}
        with self.assertRaisesRegex(ValueError, 'reading time'):
            ae.validate('departure_title', dict(copy, duration=5))
        self.assertEqual(ae.validate('departure_title', dict(copy, duration=6))['subtitle'], copy['subtitle'])
        with self.assertRaisesRegex(ValueError, 'reading time'):
            ae.validate('interval_diagram', {'label': 'THE WAIT', 'duration': 5})
        with self.assertRaises(ValueError):
            ae.validate('interval_diagram', {'label': ' WALK '})
        self.assertEqual(lab.cues(ae.validate('island_locator', {'duration': 131/24}))[7], 117)

    def test_only_explicit_physical_values(self):
        for bad in ([-1, 5], [1, 999], [True, 4], ['6',42], [6.0,12], [1], None):
            with self.assertRaises(ValueError):
                ae.validate('interval_diagram', {'minutes':bad})
        for bad in ({'title':'Madrid'}, {'label':'Verified'}, {'title':'Eastmark'}):
            with self.assertRaises(ValueError):
                ae.validate('island_locator', bad)
        with self.assertRaises(ValueError):
            ae.validate('departure_title', {'minutes':[1, 2]})

    def test_map_registration_swaps_names_without_moving_land(self):
        a = lab.layout(self.config('island_locator'))
        b = lab.layout(ae.validate('island_locator', {'title':'Eastmark', 'subtitle':'Northland'}))
        self.assertEqual(a['coasts'], b['coasts'])
        self.assertEqual(a['dots'], b['dots'][::-1])
        for ring in a['coasts'].values():
            self.assertTrue(all(.38 < x / 1280 < .91 and .10 < y / 720 < .90 for x, y in ring))
        self.assertLess(a['dots'][0][0], a['dots'][1][0])
        self.assertLess(a['dots'][0][1], a['dots'][1][1])

    def test_fixed_source_regeneration_and_no_freeform_expressions(self):
        for recipe in lab.COUNTS:
            c = self.config(recipe)
            js = ae.package_source(c, 'fixture', {'generator_version': 4})
            self.assertEqual(js, ae.craft.jsx(c, 'fixture'))
            with self.assertRaises(ValueError):
                ae.package_source(c, 'fixture', {'generator_version': 3})
            self.assertIn('app.project.file !== null', js)
            self.assertNotIn('app.newProject', js)
            self.assertNotIn('app.project.close', js)
            self.assertNotIn('renderQueue.render(', js)
            self.assertNotIn('eval(', js)
            self.assertNotIn('callSystem(', js)
        odd = '");alert(1);//'
        js = ae.craft.jsx(ae.validate('departure_title', {'title':odd}), 'fixture')
        self.assertIn(json.dumps(odd), js)
        with self.assertRaises(ValueError):
            ae.validate('departure_title', style={'expression': odd})

    @unittest.skipUnless(shutil.which('node'), 'syntax parser unavailable')
    def test_parse_generated_programs_without_executing_them(self):
        for name in school.LAB.values():
            config = self.config(name)
            if name in ae.composite.COMPOSITE:
                # Syntax-only stand-ins for linked file metadata. No file or host access.
                sources = [dict(m, file=m['path'], dimensions=[1280, 720], alpha=False) for m in config['media']]
                code = ae.composite.jsx(config, 'fixture', sources)
            else:
                code = ae.craft.jsx(config, 'fixture')
            parsed = subprocess.run(['node', '--check'], input=code, capture_output=True, text=True, timeout=6)
            self.assertEqual(parsed.returncode, 0, parsed.stderr)

    def test_native_facts_must_match_values_not_just_key_counts(self):
        # Plain in-memory unit inputs to the recipe-specific predicate. No attestations.
        for name in lab.COUNTS:
            c = self.config(name)
            facts = dict(copy=[c['title'], c['subtitle'], c['label']], face=c['font'], arrival=90,
                         departure=90, opacities=[0,100,100,0], opacity_frames=[14,32,130,141], second_frame=58)
            if name == 'departure_title':
                facts.update(measure=610.7, word_width=610.7, mask_keys=4, link=True)
            elif name == 'interval_diagram':
                facts.update(bar_widths=[96.914,678.4], values=['6 MIN','42 MIN'],
                             comparison_frame=58, opacity_frames=[3,14,130,141], second_frame=32)
            else:
                geometry = lab.layout(c)
                facts.update(coasts=[[k,v] for k,v in geometry['coasts'].items()], pins=geometry['dots'])
            ae.craft.verify_craft({'craft':facts}, c)
            for k in facts:
                broken = copy.deepcopy(facts)
                del broken[k]
                with self.assertRaises(ValueError, msg=k):
                    ae.craft.verify_craft({'craft':broken}, c)
            if name == 'departure_title':
                facts['measure'] -= 30
            elif name == 'interval_diagram':
                facts['bar_widths'].reverse()
            else:
                facts['coasts'][0][1][0][0] += 3
            with self.assertRaises(ValueError):
                ae.craft.verify_craft({'craft':facts}, c)

    @staticmethod
    def mask(*areas):
        # Minimal alpha buffers for the pixel predicates. Never encode or write.
        a = bytearray(320*180*4)
        for x0,x1,y0,y1,alpha in areas:
            for y in range(y0,y1):
                for x in range(x0,x1):
                    a[(320*y+x)*4+3] = alpha
        return bytes(a)

    def qa(self, recipe, first, held, gone=None):
        blank = self.mask()
        def sample(movie, config, indices):
            return 320,180,dict(zip(indices, (blank, first, held, held, gone or blank)))
        with patch.object(adobe_qa, 'frames', side_effect=sample), patch.object(subprocess, 'run', side_effect=AssertionError):
            return adobe_qa.lab_plate(None, self.config(recipe))['passed']

    def test_diagram_detects_distorted_data_and_missing_exit(self):
        short_bar = (86,110,77,85,255)
        a = self.mask(short_bar)
        b = self.mask(short_bar, (86,256,118,127,255))
        self.assertTrue(self.qa('interval_diagram', a,b))
        self.assertFalse(self.qa('interval_diagram', a,b,b))
        self.assertFalse(self.qa('interval_diagram', a,self.mask(short_bar,(86,190,118,127,255))))

    def test_title_measure_and_delay(self):
        line, rule, late = (26,202,79,97,255), (26,202,110,112,255), (26,140,126,133,255)
        a, b = self.mask(line,rule), self.mask(line,rule,late)
        self.assertTrue(self.qa('departure_title', a,b))
        self.assertFalse(self.qa('departure_title', a,self.mask(line,late)))
        self.assertFalse(self.qa('departure_title', b,b))

    def test_map_missing_or_premature_pin(self):
        coast = (151,275,37,110,61)
        a, b = (183,187,52,56,255), (252,256,75,79,255)
        origin, destination = (26,81,75,84,255), (26,81,111,121,255)
        first = self.mask(coast,origin,a)
        held = self.mask(coast,origin,a,destination,b)
        self.assertTrue(self.qa('island_locator', first,held))
        self.assertFalse(self.qa('island_locator', held,held))
        self.assertFalse(self.qa('island_locator', first,self.mask(coast,origin,a,destination,(210,214,78,83,255))))


if __name__ == '__main__':
    unittest.main()
