#!/usr/bin/env python3
"""Check experimental Film School lessons and Motion Lab inputs offline. No Adobe or project access.

Use creative_recipes.py study BRIEF.json for an editorial problem and
story_review.py qa PLAN.json --school-notes NOTES.json for advisory questions.
"""
import argparse
import json
import math
from pathlib import Path
from typing import NamedTuple

import creative_recipes
import technique_search
import transition_select

ROOT = Path(__file__).resolve().parents[1]
SCHOOL = Path('references/creative-lab/film-school')
EXAMPLES = Path('examples/motion/film-school')
LAB = {'typography': 'type_stagger', 'transition': 'mask_reveal', 'map': 'island_locator',
       'collage': 'photo_collage', 'diagram': 'interval_diagram', 'titles': 'departure_title'}


class Lesson(NamedTuple):
    skill: str
    cards: str
    needs: str
    intents: str
    recipe: str
    control: str


# An exercise addresses one viewer problem. Recipe feasibility and shot matching
# stay with Creative Lab. Empty recipe means an editorial or review decision.
LESSONS = {
    'essay': Lesson('editorial-story', 'ST2 ST4', 'script plan', 'contrast emotion reveal memory', '',
                    'Read the argument without the summary. Identify the strongest objection a shot can establish.'),
    'ending': Lesson('editorial-story', 'ST2 ST6 ED7', 'plan', 'emotion reveal contrast comic memory', '',
                     'End on the last necessary action. Compare the callback only if it revises the opening idea.'),
    'performance': Lesson('music-and-sound', 'ED7 SD3', 'script', 'emotion reveal comic contrast continuity', '',
                          'Mark one listener and the operative word. Compare two intentions on the same line without music.'),
    'reaction': Lesson('editorial-story', 'ST2 ED6 ED7', 'video', 'emotion reveal comic', '',
                       'Keep the unbroken reaction through the change of mind.'),
    'bridge': Lesson('conceptual-transitions', 'ED1 ED2 ED3 ED10', 'video', '', 'edit.transition-select',
                     'Play the outgoing tail over a straight cut.'),
    'analogy': Lesson('graphic-metaphor', 'ED4 ED5 ST6', 'video|photo|graphics', 'time-jump memory contrast place-change',
                      'edit.transition-select', 'Cut without registration. Ask what changed between the two objects.'),
    'sequence': Lesson('motion-principles', 'MO1 MO2 MO3', 'graphics', 'reveal contrast rhythm', '',
                       'Hold the final diagram. Can the viewer still explain the order?'),
    'emphasis': Lesson('kinetic-type', 'GR2 GR7 MO6', 'graphics', 'introduce reveal rhythm', 'title.lifecycle',
                       'Place a static title on the same baseline.'),
    'occlusion': Lesson('ae-compositing', 'PH6 MO6 GR4', 'graphics photo|video', 'introduce reveal memory', '',
                        'Remove the matte. Test whether depth clarifies the subject.'),
    'phrase': Lesson('music-and-sound', 'MU3 MU4 SD3', 'music dialogue|ambience|video', 'rhythm emotion reveal continuity', '',
                     'Use the same picture with only production sound.'),
    'proof': Lesson('archive-evidence', 'ST4 GR5 ST7', 'archive provenance', 'reveal time-jump', 'document.read-along',
                    'Show the full dated source, including the qualifier.'),
    'relationship': Lesson('photo-collage', 'PH1 PH4 PH6', 'photos>=2', 'memory reveal introduce', 'photo.editorial',
                           'Hold the strongest photograph alone.'),
    'orientation': Lesson('cinematic-maps', 'MP1 MP3 MP5', 'places>=2 provenance', 'place-change time-jump', 'map.route',
                          'Use only the place slug. Omit the route if location is enough.'),
    'continuity': Lesson('color-science', 'GR1 GR3', 'video|photo', 'continuity contrast memory', '',
                         'Compare a neutral managed transform with the proposed trim.'),
    'study': Lesson('reference-analysis', 'ED6 MO1', 'reference', '', '',
                    'Keep the source rhythm out of the first paper cut.'),
    'review': Lesson('creative-qc', 'ST2 ED6 SD3', 'plan', '', '',
                     'Compare against the strongest earlier approved passage at matched level.'),
}


def text(value):
    return isinstance(value, str) and bool(value.strip())


def number(value):
    try:
        return type(value) in (float, int) and math.isfinite(value)
    except OverflowError:
        return False


def study(brief, recipes):
    """Brief to a single counterfactual, never to an apply command."""
    fields = {'job', 'intent', 'before', 'after', 'has', 'tone', 'format', 'used', 'join', 'link', 'reprise'}
    if not isinstance(brief, dict) or set(brief) - fields:
        raise ValueError('expected one study brief with known fields')
    job, intent = brief.get('job'), brief.get('intent')
    if not text(job) or job not in LESSONS or not text(intent) or intent not in transition_select.INTENTS:
        raise ValueError('choose a Film School job and a transition_select intent')
    lesson = LESSONS[job]
    if not all(text(brief.get(k)) for k in ('before', 'after')) or (
            brief['before'].strip().casefold() == brief['after'].strip().casefold()):
        raise ValueError('name distinct viewer beliefs before and after the edit')
    tone, fmt = brief.get('tone', 'neutral'), brief.get('format', 'horizontal')
    used = brief.get('used', [])
    if (not text(tone) or tone not in transition_select.TONES or fmt not in ('horizontal', 'vertical')
            or not isinstance(used, list) or not all(text(x) for x in used) or not isinstance(brief.get('has', ''), str)):
        raise ValueError('bad tone, format, used list or has string')
    has = creative_recipes.parse_has(brief.get('has'))
    missing = [need for need in lesson.needs.split() if not creative_recipes.need_met(need, has)]
    if lesson.intents and intent not in lesson.intents.split():
        missing.append('different narrative job for ' + intent)
    recipe = lesson.recipe
    if job == 'orientation' and not has.get('track'):
        recipe = ''  # Verified endpoints alone warrant at most a locator.
    if job == 'emphasis' and intent == 'rhythm':
        recipe = 'type.kinetic-words'
    if recipe:
        matches = creative_recipes.find([r for r in recipes if r['id'] == recipe],
                                        intent, tone, has, fmt, used)
        if not matches and not missing:
            missing.append('no existing recipe fits this intent, format and material')
        if recipe in used and not text(brief.get('reprise')):
            missing.append('why a recurrence changes meaning')
    join = brief.get('join')
    result = dict(status='experimental', before=brief['before'], after=brief['after'],
                  control=lesson.control, missing=missing, decision='keep-control')
    if job in ('analogy', 'bridge'):
        if not isinstance(join, dict):
            missing.append('outgoing and incoming observations')
        else:
            if join.get('intent', intent) != intent or join.get('tone', tone) != tone:
                raise ValueError('join and brief disagree')
            try:
                selected = transition_select.choose(dict(join, intent=intent, tone=tone))
            except (transition_select.JoinError, AttributeError, TypeError, OverflowError) as exc:
                raise ValueError('invalid shot evidence for join') from exc
            # A time jump alone lets the general selector consider a dissolve.
            # In a study we need actual evidence on both sides before comparing.
            graphic = job == 'analogy' or selected['choice'] == 'match-graphic'
            for side in ('out', 'in'):
                shot = join[side]
                kind = shot.get('kind')
                if kind not in ('video', 'photo', 'graphic', 'graphics', 'map'):
                    missing.append(side + ' picture kind')
                elif not has.get('graphics' if kind in ('graphic', 'map') else kind):
                    missing.append(side + ' source in the material list')
                if not (any(text(shot.get(k)) for k in ('place', 'date', 'shape', 'action', 'audio', 'gaze'))
                        or number(shot.get('luma')) or number(shot.get('hue')) or shot.get('subject')
                        or shot.get('motion') or shot.get('occluder') is True):
                    missing.append(side + ' shot observation')
                if graphic:
                    point = shot.get('subject') or {}
                    if (not text(shot.get('shape')) or
                            not all(number(point.get(k)) and 0 <= point[k] <= 1 for k in ('x', 'y'))):
                        missing.append(side + ' shape and measured position')
            if graphic:
                if job != 'analogy':
                    missing.append('use the analogy study for a graphic match')
                if not text(brief.get('link')):
                    missing.append('shared meaning beyond shape')
                if selected['choice'] != 'match-graphic':
                    missing.append('graphic match did not win the existing join comparison')
            elif selected['choice'] == 'map' and not has.get('provenance'):
                missing.append('source verification for both places')
            elif selected['choice'] == 'cut':
                missing.append('no motivated departure from a straight cut')
            if not missing:
                result['join'] = selected['choice']
    if not missing:
        result.update(decision='compare-only', skill=str(SCHOOL / lesson.skill / 'SKILL.md'),
                      cards=lesson.cards.split(), comparison=recipe or None)
        if (job in ('orientation', 'sequence', 'emphasis', 'occlusion', 'analogy')
                and has.get('vector-master') and has.get('components', 0) >= 2
                and not (job == 'orientation' and has.get('track'))):
            # A drawing dependency, never an apply command or permission to replace a performance.
            result['vector_study'] = dict(app='illustrator', status='experimental',
                                          reference=str(SCHOOL / 'motion-lab.md') + '#illustrator-plates',
                                          native_evidence=False)
    return result


# Optional observation sheet keyed to the exact paper edit. Keep the edit schema,
# finding format, pacing / dwell metrics and final approval path in story_review.
NOTE_FIELDS = set('origin detail source_id reprise transition reason reveal type_role type_cue curve timing '
                  'audio_edge step_lu sound_reason turn_end effects loss'.split())


def archive_window(item):
    # Source seconds in the plan, before any native frame snapping. Package
    # src_in/src_out belong to --pkg files, outside the plan observation sheet.
    if 'src_in' in item or 'src_out' in item:
        raise ValueError('use plan sourceIn/sourceOut for ' + str(item['id']))
    if item.get('freeze_at') is not None:
        start = item['freeze_at']
        # A freeze reuses one point in a clip. Do not assign the whole timeline hold.
        if not number(start) or start < 0:
            raise ValueError('bad archive freeze for ' + str(item['id']))
        return start, math.nextafter(start, math.inf), False
    if item.get('kind') in ('img', 'photo') or item.get('still'):
        return 0, 0, True
    start, end = item.get('sourceIn'), item.get('sourceOut')
    if start is None:
        start = 0
    if end is None and number(start):
        end = start + (item['t1'] - item['t0'])
    if not number(start) or not number(end) or start < 0 or start >= end:
        raise ValueError('bad archive window for ' + str(item['id']))
    return start, end, False


def supervise(pictures, graphics, sheet, finding):
    """Test declared dependencies in a revision of an argument. Never infer a performance."""
    fields = {'question', 'first_read', 'revision', 'challenge', 'answer', 'lines', 'music', 'protect'}
    if not isinstance(sheet, dict) or set(sheet) != fields:
        raise ValueError('use the complete supervision example or omit supervision')
    if not all(text(sheet[k]) for k in ('question', 'first_read', 'revision', 'challenge', 'answer')):
        raise ValueError('give a question, two readings and two picture ids')
    if not all(isinstance(sheet[k], list) for k in ('lines', 'music', 'protect')):
        raise ValueError('supervision lines, music and protect must be lists')
    shots = {str(p['id']): p for p in pictures}
    if not shots or any(not number(p.get('t0')) or not number(p.get('t1'))
                        or p['t0'] >= p['t1'] for p in pictures):
        raise ValueError('supervision requires timed pictures')
    start = min(p['t0'] for p in pictures)
    end = max(p['t1'] for p in pictures)
    warnings = []

    def shot(key):
        if not text(key) or key not in shots:
            raise ValueError('supervision needs an existing picture id')
        return shots[key]

    def span(row, required, optional=()):
        if (not isinstance(row, dict) or not required <= set(row)
                or set(row) - required - set(optional)):
            raise ValueError('unknown or missing supervision cue fields')
        a, b = row['t0'], row['t1']
        if not number(a) or not number(b) or not start <= a < b <= end:
            raise ValueError('give a positive cue interval within the paper edit')
        return a, b

    def warn(code, msg, picture, at):
        warnings.append(finding(code, 'warn', msg, str(picture['id']), at))

    challenge, answer = shot(sheet['challenge']), shot(sheet['answer'])
    if answer['t0'] < challenge['t1']:
        warn('early-answer', 'Give the contrary evidence a full reading before the return.', answer, answer['t0'])
    if sheet['revision'].strip().casefold() == sheet['first_read'].strip().casefold():
        warn('unchanged-reading', 'What changed about the opening idea? Test ending on the action.', answer, answer['t0'])

    cues = []
    times = {'t0', 't1'}
    for line in sheet['lines']:
        a, b = span(line, times | {'evidence', 'known_at', 'basis'}, ('qualifier_at',))
        evidence = shot(line['evidence'])
        known = line['known_at']
        if not number(known) or not evidence['t0'] <= known < evidence['t1']:
            raise ValueError('mark the first legible evidence inside its source shot')
        if line['basis'] not in ('record', 'interpretation', 'reconstruction'):
            raise ValueError('identify the basis of each assertion')
        if 'qualifier_at' in line and (not number(line['qualifier_at'])
                                      or not start <= line['qualifier_at'] <= end):
            raise ValueError('qualifier_at must be a sequence time')
        if a < known:
            warn('claim-before-evidence', 'Can the viewer see the basis yet? Try a question until the evidence lands.',
                 evidence, a)
        if line['basis'] != 'record' and ('qualifier_at' not in line or line['qualifier_at'] > a):
            warn('late-qualifier', 'Signal inference or reconstruction before the assertion starts.', evidence, a)
        cues.append(('speech', a, b))
    for music in sheet['music']:
        cues.append(('music', *span(music, times)))
    for g in graphics:
        if g.get('role') == 'title':
            cues.append(('title', g['t0'], g['t1']))
    for keep in sheet['protect']:
        a, b = span(keep, times | {'shot', 'listen_for', 'yield'})
        target = shot(keep['shot'])
        layers = keep['yield']
        if (not target['t0'] <= a < b <= target['t1'] or not text(keep['listen_for'])
                or not isinstance(layers, list) or not layers
                or any(k not in ('music', 'speech', 'title') for k in layers)):
            raise ValueError('name the protected event, its in-shot interval and layers to withhold')
        for layer, left, right in cues:
            if layer in layers and left < b and right > a:
                warn('covered-beat', f'Try removing {layer} from the protected interval. Compare in context.',
                     target, max(a, left))
    return warnings


def review(pictures, graphics, sheet, digest, finding, panel_roles):
    if (not isinstance(sheet, dict) or set(sheet) - {'supervision'} != {'plan_sha256', 'items'}
            or sheet['plan_sha256'] != digest or not isinstance(sheet['items'], dict)):
        raise ValueError('school notes require items and the exact plan_sha256')
    notes = sheet['items']
    items = sorted(pictures + graphics, key=lambda x: x['t0'])
    keys = [str(x['id']) for x in items if x.get('id') is not None]
    if (not items or len(set(keys)) != len(items) or set(notes) - set(keys)
            or any(not text(key) for key in keys)):
        raise ValueError('school review requires distinct item ids and no orphan notes')
    picture_ids = {str(x['id']) for x in pictures}
    warnings, archive = [], {}
    for item in items:
        key = str(item['id'])
        n = notes.get(key, {})
        if not isinstance(n, dict) or set(n) - NOTE_FIELDS:
            raise ValueError('unknown school observation for ' + key)
        for k, v in n.items():
            if k in ('step_lu', 'turn_end'):
                if not number(v):
                    raise ValueError('expected finite seconds or LU for ' + key)
            elif k == 'effects':
                if not isinstance(v, list) or not all(text(effect) for effect in v):
                    raise ValueError('effects must be a list of names')
            elif not text(v):
                raise ValueError('omit empty notes for ' + key)
        if (n.get('origin') not in (None, 'camera', 'archive', 'generated', 'template', 'design')
                or n.get('audio_edge') not in (None, 'continuous', 'intentional', 'untreated', 'silent')
                or n.get('transition', 'cut') not in transition_select.T):
            raise ValueError('unknown source, audio edge or transition for ' + key)

        def flag(code, message):
            warnings.append(finding(code, 'warn', message, key, item['t0']))

        if 'origin' not in n or (key in picture_ids and 'audio_edge' not in n):
            flag('school-unassessed', 'Identify the source and inspect the sound across this edit.')
        if n.get('origin') in ('generated', 'template', 'design') and 'detail' not in n:
            flag('generic-design', 'Name the detail that only belongs to this film. Try the source alone.')
        if n.get('transition', 'cut') != 'cut' and 'reason' not in n:
            flag('unmotivated-join', 'What changes here? Compare with a straight cut and the same audio.')
        if n.get('origin') == 'archive':
            asset = n.get('source_id')
            if not asset:
                flag('archive-unidentified', 'Record the archive identity across crops and renamed copies.')
            else:
                start, end, still = archive_window(item)
                earlier = archive.setdefault(asset, [])
                overlap = next((other for a, b, photo, other in earlier
                                if still or photo or min(b, end) > max(a, start)), None)
                if overlap and 'reprise' not in n:
                    flag('archive-repeat', f'Overlaps {overlap}. Supply new evidence or explain the changed meaning.')
                earlier.append((start, end, still, key))
        if (item.get('text') or item.get('role') in ('title', 'caption', 'lower-third', 'lower_third', 'label')):
            if 'type_role' not in n or 'type_cue' not in n:
                flag('anonymous-type', 'Name the reading order and the physical or editorial cue for this type.')
        if n.get('curve') in ('linear', 'default', 'uniform') and 'timing' not in n:
            flag('mechanical-motion', 'Compare arrival velocity with the action. Explain constant speed if intentional.')
        if (n.get('audio_edge') == 'untreated' or
                (n.get('audio_edge') == 'intentional' or abs(n.get('step_lu', 0)) >= 3) and 'sound_reason' not in n):
            flag('audio-edge', 'Inspect both handles and the local audio QA window. Reserve listening for a human.')
        if 'turn_end' in n and (n['turn_end'] > item['t1'] or n['turn_end'] < item['t0']):
            flag('lost-turn', 'The stated change of thought lies outside the cut. Compare a longer reaction.')
        if n.get('effects') and 'loss' not in n:
            flag('effect-without-purpose', 'Disable the treatment. What information or feeling disappears?')

    run = 0
    last = None
    for shot in sorted(pictures, key=lambda x: x['t0']):
        key = str(shot['id'])
        still = shot.get('kind') in ('img', 'photo') or shot.get('still') or shot.get('freeze_at') is not None
        if (not still or 'reveal' in notes.get(key, {})
                or shot.get('role') in panel_roles or shot.get('group') is not None
                or shot.get('role') == 'background' or shot.get('under_picture')):
            run, last = 0, None
            continue
        run = run + 1 if last is not None and abs(shot['t0'] - last) < .05 else 1
        last = shot['t1']
        if run == 3:
            warnings.append(finding('slideshow', 'warn', 'Three stills without a new observation. '
                                    'Keep one, or reveal the relationship.', key, shot['t0']))
    if 'supervision' in sheet:
        warnings.extend(supervise(pictures, graphics, sheet['supervision'], finding))
    return warnings


def check():
    """Verify local references and validate request data without touching media."""
    import adobe_ae
    cards = technique_search.load_cards()
    recipes = {r['id'] for r in creative_recipes.load()}
    for lesson in LESSONS.values():
        if not (ROOT / SCHOOL / lesson.skill / 'SKILL.md').is_file():
            raise ValueError('missing lesson ' + lesson.skill)
        if lesson.recipe and lesson.recipe not in recipes:
            raise ValueError('missing Creative Lab recipe ' + lesson.recipe)
        for key in lesson.cards.split():
            if not cards.get(key, {}).get('text'):
                raise ValueError('missing technique card ' + key)
        for need in lesson.needs.split():
            creative_recipes.need_met(need, {})
    checks = {}
    for family, recipe in LAB.items():
        path = EXAMPLES / (recipe + '.json')
        config = adobe_ae.validate(recipe, json.loads((ROOT / path).read_text()))
        media = [entry['path'] for entry in config.get('media', [])]
        checks[family] = dict(recipe=recipe, content=str(path), frames=round(config['duration'] * config['fps']),
                              required_media=media)
    import adobe_ai
    vector = EXAMPLES / 'vector-locator.json'
    art = adobe_ai.validate(json.loads((ROOT / vector).read_text()))
    return dict(status='experimental', native_evidence=False, jobs=list(LESSONS),
                illustrator=dict(content=str(vector), boards=len(art['boards']), layers=len(art['layers'])),
                skills=sorted({lesson.skill for lesson in LESSONS.values()}), lab=checks)


if __name__ == '__main__':
    argparse.ArgumentParser(description=__doc__).parse_args()
    print(json.dumps(check(), indent=2))
