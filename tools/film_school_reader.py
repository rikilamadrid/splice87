#!/usr/bin/env python3
"""Build a static, self-contained reader from the experimental curriculum. No network or host access."""
import argparse
from html import escape
import json
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
BOOK = ROOT / 'references/creative-lab/film-school'
EXAMPLES = ROOT / 'examples/motion/film-school'
CHAPTERS = ('storyboards', 'field-guide', 'casebook', 'motion-lab', 'handoff', 'audit')
INK = '#172e2d'


def slug(text):
    return re.sub(r'[^\w -]', '', text.lower()).replace(' ', '-')


def key(path):
    if path.name == 'SKILL.md':
        return path.parent.name
    if path.suffix == '.json':
        return 'data-' + path.stem
    return path.stem


def link(label, target, source):
    title = inline(label, source)
    if target.startswith('https://'):
        return f'<a rel="noreferrer noopener" href="{escape(target)}">{title}</a>'
    name, _, fragment = target.partition('#')
    if ':' in name or name.startswith(('/', chr(92))):
        return title
    path = (source.parent / name).resolve() if name else source
    included = (path == source or path.parent == EXAMPLES and path.suffix == '.json'
                or path.parent == BOOK and path.name in {p + '.md' for p in CHAPTERS}
                or path.parent.parent == BOOK and path.name == 'SKILL.md')
    if included:
        href = key(path) + ('-' + fragment if fragment else '')
        return f'<a href="#{escape(href)}">{title}</a>'
    # Other repository references are cues to consult a checkout. Never read or serve those paths.
    return f'<span class="source" title="Repository reference">{title}</span>'


# Only the constructs used in this curriculum. Escape raw markup and never interpret image embeds.
TOKEN = re.compile(r'`([^`]+)`|\[([^\]]+)\]\(([^)\s]+)\)|\*\*([^*]+)\*\*|\*([^*]+)\*')


def inline(text, source):
    result, start = [], 0
    for m in TOKEN.finditer(text):
        result.append(escape(text[start:m.start()]))
        code, label, href, bold, em = m.groups()
        if code:
            result.append('<code>' + escape(code) + '</code>')
        elif href:
            result.append(link(label, href, source))
        elif bold:
            result.append('<strong>' + inline(bold, source) + '</strong>')
        else:
            result.append('<em>' + escape(em) + '</em>')
        start = m.end()
    return ''.join(result) + escape(text[start:])


def table(lines, source):
    rows = [[s.strip() for s in line.strip('|').split('|')] for line in lines]
    if len(rows) < 3 or not all(re.fullmatch(r':?-+:?', cell) for cell in rows[1]):
        raise ValueError('unrecognised table in ' + source.name)
    if any(len(row) != len(rows[0]) for row in rows):
        raise ValueError('inconsistent table in ' + source.name)

    def cells(row, tag):
        return '<tr>' + ''.join(f'<{tag}>{inline(s, source)}</{tag}>' for s in row) + '</tr>'

    return ('<div class="table" tabindex="0"><table><thead>' + cells(rows[0], 'th') + '</thead><tbody>'
            + ''.join(cells(row, 'td') for row in rows[2:]) + '</tbody></table></div>')


def panel_nodes(name):
    """Split the original three-up drawing for small screens. No scripts or external references."""
    if not re.fullmatch(r'[a-z-]+', name):
        raise ValueError('invalid storyboard name')
    path = EXAMPLES / (name + '.svg')
    if path.is_symlink() or path.resolve().parent != EXAMPLES or path.stat().st_size > 32768:
        raise ValueError('expected a small original storyboard')
    xml = path.read_text(encoding='utf-8')
    if '<!' in xml or '<?' in xml:
        raise ValueError('expected plain SVG shapes')
    sheet = ET.fromstring(xml)
    attributes = set('class x y cx cy d fill stroke font-family font-size font-style font-weight height width '
                     'letter-spacing overflow r rx ry role stroke-dasharray stroke-linecap stroke-width '
                     'transform viewBox'.split())
    for node in sheet.iter():
        node.tag = node.tag.removeprefix('{http://www.w3.org/2000/svg}')
        if node.tag not in {'svg', 'g', 'title', 'text', 'rect', 'path', 'ellipse', 'circle'}:
            raise ValueError('unsupported SVG element')
        if 'class' in node.attrib and (node.tag != 'text' or node.get('class') != 'film-name'):
            raise ValueError('only title lettering may be toggled')
        if set(node.attrib) - attributes or any(
                k in ('fill', 'stroke') and not re.fullmatch(r'none|#[a-fA-F0-9]{6}', v)
                for k, v in node.attrib.items()):
            raise ValueError('unsupported SVG attribute')
    panels = sheet.findall('svg')
    if sheet.tag != 'svg' or len(panels) != 3:
        raise ValueError('a study needs exactly three compositions')
    for panel in panels:
        if panel.get('viewBox') != '0 0 320 180' or not panel.findtext('title', '').strip():
            raise ValueError('each composition needs its own view and description')
        for attr in ('x', 'y', 'width', 'height'):
            panel.attrib.pop(attr, None)
    return panels


def art_board(name, rows, source):
    if (len(rows) != 5 or rows[0] != '| Panel · frames | Picture and type | Sound and cut |'
            or rows[1] != '|---|---|---|'):
        raise ValueError('give each composition a frame range, picture and sound')
    panels = []
    end = 0
    for node, row in zip(panel_nodes(name), rows[2:]):
        beat, picture, sound = [s.strip() for s in row.strip('|').split('|')]
        label, frames = beat.split(' · ')
        first, last = map(int, frames.split('–'))
        if not (first == end < last <= 144 and label and picture and sound):
            raise ValueError('missing beat or gap in ' + name)
        end = last
        panels.append(f'<figure>{ET.tostring(node, encoding="unicode")}<figcaption>'
                      f'<span><b>{escape(label)}</b> f {escape(frames)}</span>'
                      f'<span>{inline(picture, source)}</span><span>{inline(sound, source)}</span>'
                      '</figcaption></figure>')
    if end != 144:
        raise ValueError('each genre study needs a full six seconds')
    controls = ''.join(
        f'<input class="{style}" type="checkbox" autocomplete="off" id="{style}-{name}" aria-controls="panels-{name}">'
        f'<label for="{style}-{name}">{label}</label>'
        for style, label in [('no-name', 'Hide title lettering'), ('predict', 'Hide final panel')])
    return (f'<section class="study" aria-label="{escape(name.replace("-", " "))} study">{controls}'
            f'<div class="triptych" id="panels-{name}">' + ''.join(panels)
            + '<p class="question">What do you expect to see next?<br>Which sound should carry over?</p></div></section>')


def markup(source, text):
    lines = re.sub(r'\A---\n.*?\n---\n', '', text, count=1, flags=re.S).splitlines()
    out, i, heading = [], 0, None
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line:
            continue
        if source == BOOK / 'storyboards.md' and line.startswith('!['):
            image = re.fullmatch(r'!\[[^]]+\]\(\.\./\.\./\.\./examples/motion/film-school/([a-z-]+)\.svg\)', line)
            if not image or image[1] != heading or lines[i:i+1] != ['']:
                raise ValueError('match each board to its original drawing')
            i += 1
            start = i
            while i < len(lines) and lines[i].startswith('|'):
                i += 1
            out.append(art_board(heading, lines[start:i], source))
        elif line.startswith('```'):
            end = lines.index('```', i)
            out.append('<pre><code>' + escape('\n'.join(lines[i:end])) + '</code></pre>')
            i = end + 1
        elif line.startswith('|'):
            start = i - 1
            while i < len(lines) and lines[i].startswith('|'):
                i += 1
            rows = lines[start:i]
            if source == BOOK / 'storyboards.md' and line.startswith('| Shot ·'):
                out.append(board(rows[2:]))
            out.append(table(rows, source))
        elif line.startswith('#'):
            level, _, title = line.partition(' ')
            h = 'h' + str(len(level))
            heading = slug(title)
            anchor = key(source) + '-' + heading
            out.append(f'<{h} id="{escape(anchor)}">{inline(title, source)}</{h}>')
            if anchor == 'motion-lab-test-the-shared-mark':
                out.append(locator_study())
        elif re.match(r'^(\d+\.|-)\s+', line):
            ordered = line[0].isdigit()
            tag, pattern = ('ol', r'^\d+\. ') if ordered else ('ul', r'^- ')
            offset = ' start="' + line.split('.')[0] + '"' if ordered else ''
            out.append(f'<{tag}{offset}>')
            i -= 1
            while i < len(lines) and re.match(pattern, lines[i]):
                out.append('<li>' + inline(re.sub(pattern, '', lines[i]), source) + '</li>')
                i += 1
            out.append(f'</{tag}>')
        else:
            out.append('<p>' + inline(line, source) + '</p>')
    return '\n'.join(out)


# Paper thumbnails only. These lines show composition, eyeline and screen direction.
# They are never used as production plates. Keep every editorial caption in the Markdown.
RING = '<path stroke-width="9" stroke="#92a8a0" d="M183 48 A53 53 0 1 0 229 94"/>'
CUP = ('<path fill="#f6f3eb" d="M-34 -40 H34 L29 40 H-29 Z M34 -28 C65 -34 64 7 32 12"/>'
       '<path d="M-24 40 l12 -16 -4 -9 14 -14" stroke="#a03620"/>')
PEN = '<path d="M0 0 L9 -4 H96 V4 H9 Z" fill="#a03620" stroke="#a03620"/>'
BOX = '<path fill="#d2c7af" d="M-8 108 H119 V190 H-8 M119 108 L91 86 H-8"/>'
HAND = '<path fill="#bdcfc5" d="M340 25 L227 35 L172 67 L205 87 L246 65 L340 82"/>'
DESK = '<path d="M0 145 H320" stroke-width="2"/>'
SHOTS = {
    'ring': RING + '<path d="M175 69 q-17 26 0 26 q17 0 0 -26" fill="#a03620" stroke="none"/>',
    'leak': DESK + f'<g transform="translate(168 52) scale(2.2)">{CUP}</g>'
            '<path stroke="#a03620" d="M115 139 q-27 4 -39 7 M100 138 l-22 -5"/>',
    'box': BOX + HAND + f'<g transform="translate(167 85) rotate(-23)">{CUP}</g>'
           '<path stroke="#a03620" d="M128 56 H58 l13 -10 M58 56 l13 10"/>',
    'pause': BOX + f'<g transform="translate(120 84) rotate(-7)">{CUP}</g>'
             '<path fill="#bdcfc5" d="M69 -10 L100 29 Q72 73 83 92 L59 77 L50 54 L21 -10"/>'
             '<path stroke="#a03620" d="M292 123 H228 l13 -10 M228 123 l13 10"/>',
    'holder': DESK + f'<g transform="translate(163 102)"><g transform="rotate(-102)">{PEN}</g>'
              f'<g transform="rotate(-69)">{PEN}</g>{CUP}</g>',
    'circle': RING + '<path d="M183 48 A53 53 0 0 1 229 94" stroke="#a03620"/>'
              f'<g transform="translate(229 94) rotate(-43)">{PEN}</g>'
              '<circle cx="29" cy="145" r="44" fill="#f6f3eb"/><path d="M28 148 L4 87" stroke-width="8"/>',
    'gate': '<path stroke-width="12" d="M56 0 V180 M127 0 V180 M199 0 V180 M-5 76 H220"/>'
            + HAND + '<rect x="162" y="65" width="70" height="22" rx="8" fill="#a03620"/>',
    'stamp': '<path fill="#f6f3eb" d="M48 38 H265 V142 H48 Z"/>'
             '<path d="M70 62 H136 M70 76 H117 M70 110 H173 M70 122 H100"/>'
             '<circle fill="#a03620" cx="198" cy="79" r="12"/>',
    'clock': '<circle fill="#f6f3eb" cx="195" cy="81" r="72"/>'
             '<path d="M195 17 V25 M195 137 V145 M131 81 H139 M251 81 H259"/>'
             '<path stroke-width="6" stroke="#a03620" d="M195 32 V81 L225 98"/>',
}


def board(rows):
    panels = []
    shots = [row.strip('|').split('|')[0].strip().split(' · ') for row in rows]
    example = 'paper-cup' if shots[0][0] == 'ring' else 'paper-b'
    plan = json.loads((EXAMPLES / (example + '.json')).read_text(encoding='utf-8'))
    cuts = [(v['id'], f"{round(v['t0'] * plan['fps']):03}–{round(v['t1'] * plan['fps']):03}")
            for v in plan['video'] if v['kind'] != 'mov']
    if cuts != [tuple(s) for s in shots]:
        raise ValueError('storyboard and paper edit disagree for ' + example)
    for name, frames in shots:
        panels.append(f'<figure><svg viewBox="0 0 320 180" role="img" aria-label="{name} composition">'
                      f'<g fill="none" stroke="{INK}" stroke-width="3" stroke-linecap="round" '
                      f'stroke-linejoin="round">{SHOTS[name]}</g></svg>'
                      f'<figcaption><b>{name}</b><span>f {frames}</span></figcaption></figure>')
    return '<div class="strip">' + ''.join(panels) + '</div>'


def vector_board(spec, board, prefix):
    """Display a typed plate without running JSX. The live font metrics remain a native check."""
    sys.path.insert(0, str(ROOT / 'scripts'))
    try:
        import adobe_ai
    finally:
        sys.path.pop(0)
    adobe_ai.validate(spec)
    if board not in spec['boards'] or not re.fullmatch('[a-z][a-z0-9-]*', prefix):
        raise ValueError('invalid plate reference')

    def pair(values):
        return ' '.join(map(str, values))

    def path(obj):
        pts = obj['nodes']
        commands = ['M' + pair(pts[0][:2])]
        for a, b in zip(pts, pts[1:] + (pts[:1] if obj['closed'] else [])):
            right = a[4:] or a[:2]
            left = b[2:4] or b[:2]
            if right == a[:2] and left == b[:2]:
                commands.append('L' + pair(b[:2]))
            else:
                commands.append('C' + pair(right + left + b[:2]))
        return ''.join(commands) + ('Z' if obj['closed'] else '')

    def paint(obj, role):
        if role not in obj:
            return f' {role}="none"'
        k = obj[role]
        return f' {role}="#{spec["palette"][k]}" data-{role}="{escape(k)}"'

    def shape(obj):
        name = escape(obj['name'])
        tag = f'data-item="{name}"'
        if obj['kind'] == 'instance':
            ref = symbols[obj['symbol']]
            return f'<use {tag} x="{obj["x"]}" y="{obj["y"]}" href="#{ref}"/>'
        if obj['kind'] == 'type':
            return (f'<text {tag} x="{obj["x"]}" y="{obj["y"]}" dominant-baseline="hanging" '
                    f'font-size="{obj["size"]}" font-family="{escape(obj["font"])},Helvetica,sans-serif" '
                    f'{paint(obj, "fill")}>{escape(obj["text"])}</text>')
        return (f'<path {tag} d="{path(obj)}"{paint(obj, "fill")}{paint(obj, "stroke")} '
                f'stroke-width="{obj.get("weight", 1)}" opacity="{obj.get("opacity", 100) / 100}"/>')

    symbols = {}
    parts = [f'<svg viewBox="0 0 {spec["width"]} {spec["height"]}" role="img" aria-label="{escape(board)}" '
             'stroke-linecap="round" stroke-linejoin="round"><defs>']
    for i, (name, paths) in enumerate(spec['symbols'].items()):
        # Require the anchor bounds to contain each handle. Then their centre is also the ink geometry centre.
        points = [node for obj in paths for node in obj['nodes']]
        offsets = []
        for axis in (0, 1):
            values = [p[axis] for p in points]
            lo, hi = min(values), max(values)
            if any(not lo <= v <= hi for p in points for v in p[axis::2]):
                raise ValueError('reader cannot centre this symbol from its anchors')
            offsets.append(-(lo + hi) / 2)
        ref = symbols[name] = f'{prefix}-symbol-{i}'
        parts.append(f'<g id="{ref}" transform="translate({pair(offsets)})">'
                     + ''.join(map(shape, paths)) + '</g>')
    parts.append('</defs>')
    for row in spec['layers']:
        if row['board'] == board:
            parts.append(f'<g data-layer="{escape(row["name"])}">' + ''.join(map(shape, row['items'])) + '</g>')
    return ''.join(parts) + '</svg>'


def locator_study():
    source = EXAMPLES / 'vector-locator.json'
    if source.is_symlink() or source.resolve().parent != EXAMPLES or source.stat().st_size > 32768:
        raise ValueError('use the original locator')
    spec = json.loads(source.read_text(encoding='utf-8'))
    controls = [('reply', 'Withhold the answer'), ('swatch', 'Change the signal colour'),
                ('mark', 'Rotate the shared mark'), ('type', 'Hide the heading')]
    switches = ''.join(f'<input type="checkbox" autocomplete="off" id="plate-{k}" aria-controls="plates">'
                       f'<label for="plate-{k}">{v}</label>' for k, v in controls)
    return ('<div class="study plate">' + switches + '<div id="plates">'
            + vector_board(spec, 'Locator', 'plate-map') + vector_board(spec, 'Legend', 'plate-key')
            + '</div><p>Browser study from the two recipe boards. Check font metrics and links again in Illustrator. '
              'The controls change this view only.</p></div>')


def worksheet():
    prompts = ['Version, range, listening order and device', 'Last word heard and moment attention changes',
               'First distraction, location and time', 'Final sound and surviving room',
               'Measured separately', 'Preferred take, one repair and what remains unheard']
    return ('<section class="notes"><h3>Listening notes</h3><p>Temporary writing space. Nothing is submitted '
            'or saved here. Keep evidence in the existing private review record.</p>'
            + ''.join(f'<label>{q}<textarea autocomplete="off" rows="2" spellcheck="false"></textarea></label>'
                      for q in prompts) + '</section>')


def page(title, intro, chapters, jumps):
    css = Path(__file__).with_suffix('.css').read_text(encoding='utf-8')
    toc, articles = [], []
    for i, (name, label, content) in enumerate(chapters, 1):
        if not re.fullmatch(r'[a-z0-9-]+', name):
            raise ValueError('invalid chapter id')
        toc.append(f'<a href="#{name}"><b>{i:02}</b>{escape(label)}</a>')
        articles.append(f'<article id="{name}"><header><span class="eyebrow">{i:02} / {escape(label)}</span>'
                        f'<a href="#contents">Contents ↑</a></header>{content}'
                        '<footer><a href="#cover">Back to the cover</a><a href="#contents">Contents</a></footer>'
                        '</article>')
    links = ''.join(f'<a href="#{escape(dest)}">{escape(label)}</a>' for dest, label in jumps)
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{escape(title)} · SPLICE87</title>'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">'
            f'<style>{css}</style></head><body><div class="shell"><aside id="contents">'
            '<a class="mark" href="#cover">SPLICE<i>87</i></a><p class="eyebrow">Film School / contents</p>'
            f'<nav class="toc">{"".join(toc)}</nav></aside><main><header id="cover">'
            '<div class="eyebrow">Film School &nbsp; / &nbsp; private study</div>'
            f'<h1>{escape(title)}</h1><p class="sub">{escape(intro)}</p><div class="links">{links}'
            '<a href="#contents">Contents</a></div></header>' + ''.join(articles) + '</main></div></body></html>')


def reader():
    chapters = []
    paths = [BOOK / (name + '.md') for name in CHAPTERS] + sorted(BOOK.glob('*/SKILL.md'))
    for src in paths:
        if src.is_symlink() or BOOK not in src.resolve().parents:
            raise ValueError('Use only the canonical curriculum')
        body = markup(src, src.read_text(encoding='utf-8'))
        if key(src) == 'storyboards':
            body += worksheet()
        chapters.append((key(src), key(src).replace('-', ' ').capitalize(), body))
    data = []
    for src in sorted(EXAMPLES.glob('*.json')):
        if src.is_symlink():
            raise ValueError('Use the fictional examples in this checkout')
        source = escape(src.read_text(encoding='utf-8'))
        data.append(f'<details id="{key(src)}"><summary>{escape(src.name)}</summary>'
                    f'<pre><code>{source}</code></pre></details>')
    chapters.append(('examples', 'Exercise data', '<h1>Exercise data</h1>' + ''.join(data)))
    return page('Six films on paper',
                'A tide mark, a signature, a horn, an empty chair, a baton and a leaf. '
                'Six title studies explore how an object can give a film its own visual language.',
                chapters, [('storyboards-six-films-on-paper', 'Six boards'), ('field-guide-choose-an-identity', 'Preflight'),
                           ('casebook-art-direction-from-the-subject', 'Art direction'), ('storyboards-the-leaky-cup', 'Essay'),
                           ('storyboards-listening-worksheet', 'Listen'), ('field-guide', 'Guide'),
                           ('motion-lab-test-the-shared-mark', 'Vector proof'),
                           ('casebook-decisions-from-completed-films', 'Six lessons'), ('handoff', 'Handoff')])


if __name__ == '__main__':
    argparse.ArgumentParser(description=__doc__).parse_args()
    sys.stdout.buffer.write(reader().encode('utf-8'))
