#!/usr/bin/env python3
"""Photo and footage compositing recipes for After Effects (generator 5).

photo_collage     N photographs placed as editable layers, staggered on a beat grid, optional paper ground.
registered_pair   a photograph and its alpha cutout registered pixel for pixel, scaling apart about a pinned
                  pivot (2.5D parallax, cutout lift), with an optional word set between them.
mask_reveal       an animated rectangle / rounded / elliptical mask reveals a photo or footage layer
                  (up, down, left, right, iris), feathered.
track_matte       footage seen through type or a shape (alpha or luma track matte), editable matte layer.
footage_window    a video plays inside a photograph's window region; the window grows to full frame.

Typed data in, fixed ExtendScript out. Media must already live under the production root: images are
copied into the package and hashed; a video is referenced in place and hashed. The generated script is
regenerated and compared before run, verify and render; a changed copy or video refuses the package.
Building a package never launches Adobe.
"""
import hashlib
import json
import math
import re
import shutil
import struct
from pathlib import Path, PurePosixPath

COMPOSITE = ('photo_collage', 'registered_pair', 'mask_reveal', 'track_matte', 'footage_window')
GENERATOR = 5
FPS = (23.976, 24, 25, 29.97, 30, 50, 59.94, 60)
IMAGE_EXT = ('.png', '.jpg', '.jpeg')
VIDEO_EXT = ('.mov', '.mp4', '.m4v')
MAX_IMAGE_BYTES = 32 * 1024**2
MAX_VIDEO_BYTES = 4 * 1024**3
MAX_PHOTOS = 12
ENTRIES = ('rise', 'drop', 'slide_left', 'slide_right', 'settle', 'fade')
DIRECTIONS = ('up', 'down', 'left', 'right', 'iris')
SHAPES = ('rect', 'rounded', 'ellipse')
DISPLAY_FONT = 'AvenirNextCondensed-DemiBold'
INK = '#F1ECE1'
PAPER = '#EDE6D6'
ACCENT = '#E0654A'
COMMON = {'width': 1920, 'height': 1080, 'duration': 6, 'fps': 25, 'version': 'v01',
          'alpha_template': 'Lossless with Alpha'}
FIELDS = {
    'photo_collage': {'photos', 'beat', 'entry', 'start', 'paper', 'layout'},
    'registered_pair': {'photo', 'cutout', 'pivot', 'photo_scale', 'cutout_scale', 'move', 'type_between'},
    'mask_reveal': {'media', 'direction', 'shape', 'roundness', 'feather', 'reveal', 'origin', 'media_in'},
    'track_matte': {'media', 'matte', 'text', 'size', 'matte_type', 'rect', 'roundness', 'matte_scale', 'media_in'},
    'footage_window': {'photo', 'footage', 'window', 'push', 'footage_in', 'photo_fade', 'feather'},
}


# ------------------------------------------------------------------ validation

def _num(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f'{name} must be a finite number in {low}..{high}')
    return value


def _text(value, name, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ValueError(f'{name} must be nonempty text (up to {limit} characters, no controls)')
    return value


def _hex(value, name):
    if not isinstance(value, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', value):
        raise ValueError(name + ' must be #RRGGBB')
    return [round(int(value[i:i + 2], 16) / 255, 6) for i in (1, 3, 5)]


def _pair(value, name, low, high):
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError(name + ' must be a [a, b] pair')
    return [_num(v, name, low, high) for v in value]


def _span(value, name, duration):
    a, b = _pair(value, name, 0, duration)
    if b - a < .1:
        raise ValueError(name + ' must last at least 0.1 s and end after it starts')
    return [a, b]


def media_path(value, name, kinds):
    """A production-relative POSIX path: no absolute path, no '..', no backslash, an allowed suffix."""
    if not isinstance(value, str) or not value or len(value) > 400 or any(ord(c) < 32 for c in value) or '\\' in value:
        raise ValueError(name + ' must be a production-relative path')
    p = PurePosixPath(value)
    if p.is_absolute() or '..' in p.parts or value.startswith('~') or str(p) != value.rstrip('/'):
        raise ValueError(name + ' must be a normalised path inside the production root (no absolute path, no ..)')
    allowed = (IMAGE_EXT if 'image' in kinds else ()) + (VIDEO_EXT if 'video' in kinds else ())
    if p.suffix.lower() not in allowed:
        raise ValueError(name + ' must end in one of ' + ', '.join(allowed))
    return value


def _kind(path):
    return 'video' if PurePosixPath(path).suffix.lower() in VIDEO_EXT else 'image'


def validate(recipe, content=None, style=None):
    if recipe not in COMPOSITE:
        raise ValueError('unknown compositing recipe')
    content, style = dict(content or {}), dict(style or {})
    unknown = set(content) - set(COMMON) - FIELDS[recipe]
    if unknown:
        raise ValueError('unknown content fields: ' + ', '.join(sorted(unknown)))
    if set(style) - {'font', 'ink', 'paper', 'accent'}:
        raise ValueError('supported style fields: font, ink, paper, accent')
    c = dict(COMMON)
    c.update({k: v for k, v in content.items() if k in COMMON})
    for key, low, high in (('width', 64, 4096), ('height', 64, 4096), ('duration', 1, 30)):
        _num(c[key], key, low, high)
    for key in ('width', 'height'):
        if int(c[key]) != c[key]:
            raise ValueError(key + ' must be an integer')
        c[key] = int(c[key])
    if isinstance(c['fps'], bool) or c['fps'] not in FPS:
        raise ValueError('fps must be one of ' + ', '.join(str(f) for f in FPS))
    if not isinstance(c['version'], str) or not re.fullmatch(r'v\d{2,4}', c['version']):
        raise ValueError('version must be v01-style explicit attribution')
    _text(c['alpha_template'], 'alpha_template', 200)
    c['font'] = _text(style.get('font', DISPLAY_FONT), 'font', 100)
    c['ink'] = _hex(style.get('ink', INK), 'ink')
    c['paper'] = _hex(style.get('paper', PAPER), 'paper')
    c['accent'] = _hex(style.get('accent', ACCENT), 'accent')
    c['recipe'] = recipe
    D = c['duration']
    media = []
    if recipe == 'photo_collage':
        photos = content.get('photos')
        if not isinstance(photos, list) or not 1 <= len(photos) <= MAX_PHOTOS:
            raise ValueError(f'photos must list 1..{MAX_PHOTOS} photographs')
        layout = content.get('layout', 'free')
        if layout not in ('free', 'strip'):
            raise ValueError('layout must be free or strip')
        c['layout'] = layout
        c['beat'] = _num(content.get('beat', .5), 'beat', .1, 4)
        c['entry'] = _num(content.get('entry', .6), 'entry', .1, 2)
        c['start'] = _num(content.get('start', .2), 'start', 0, D)
        if c['entry'] > c['beat'] * 4:
            raise ValueError('entry may last at most four beats')
        paper = content.get('paper', True)
        if type(paper) is not bool:
            raise ValueError('paper must be true or false (its colour is style.paper)')
        c['paper_ground'] = paper
        n = len(photos)
        if c['start'] + (n - 1) * c['beat'] + c['entry'] > D - .25:
            raise ValueError('the last photograph must have settled 0.25 s before the end: shorten the beat or lengthen the duration')
        gap = .02
        strip_w = (.9 - gap * (n - 1)) / n
        placed = []
        for i, p in enumerate(photos):
            if not isinstance(p, dict) or set(p) - {'path', 'x', 'y', 'width', 'rotation', 'enter'}:
                raise ValueError('each photo is {path, x, y, width, rotation, enter}')
            path = media_path(p.get('path'), f'photos[{i}].path', ('image',))
            if layout == 'strip':
                if set(p) & {'x', 'y', 'width', 'rotation'}:
                    raise ValueError('strip layout places photographs itself; give only path and enter')
                x, y, w, rot = .05 + strip_w / 2 + i * (strip_w + gap), .5, strip_w, 0
            else:
                missing = {'x', 'y', 'width'} - set(p)
                if missing:
                    raise ValueError(f'photos[{i}] needs ' + ', '.join(sorted(missing)))
                x = _num(p['x'], 'x', -.25, 1.25)
                y = _num(p['y'], 'y', -.25, 1.25)
                w = _num(p['width'], 'width', .05, 1.5)
                rot = _num(p.get('rotation', 0), 'rotation', -45, 45)
            enter = p.get('enter', 'rise')
            if enter not in ENTRIES:
                raise ValueError('enter must be one of ' + ', '.join(ENTRIES))
            placed.append({'x': round(x, 6), 'y': round(y, 6), 'width': round(w, 6), 'rotation': rot, 'enter': enter})
            media.append({'role': 'photo_%02d' % (i + 1), 'path': path, 'kind': 'image'})
        c['photos'] = placed
    elif recipe == 'registered_pair':
        media.append({'role': 'photo', 'path': media_path(content.get('photo'), 'photo', ('image',)), 'kind': 'image'})
        cutout = media_path(content.get('cutout'), 'cutout', ('image',))
        if PurePosixPath(cutout).suffix.lower() != '.png':
            raise ValueError('cutout must be a PNG with alpha')
        media.append({'role': 'cutout', 'path': cutout, 'kind': 'image'})
        c['pivot'] = _pair(content.get('pivot', [.5, .4]), 'pivot', 0, 1)
        c['photo_scale'] = _pair(content.get('photo_scale', [100, 103]), 'photo_scale', 100, 150)
        c['cutout_scale'] = _pair(content.get('cutout_scale', [100, 107]), 'cutout_scale', 100, 160)
        if c['photo_scale'][0] != c['cutout_scale'][0]:
            raise ValueError('photo and cutout must start at the same scale (they are registered)')
        if c['cutout_scale'][1] / c['cutout_scale'][0] < c['photo_scale'][1] / c['photo_scale'][0]:
            raise ValueError('the cutout must grow at least as much as the photograph (it is nearer)')
        c['move'] = _span(content.get('move', [0, D]), 'move', D)
        tb = content.get('type_between')
        if tb is not None:
            if not isinstance(tb, dict) or set(tb) - {'text', 'x', 'y', 'size', 'colour', 'in'}:
                raise ValueError('type_between is {text, x, y, size, colour, in}')
            c['type_between'] = {'text': _text(tb.get('text'), 'type_between.text', 32),
                                 'x': _num(tb.get('x', .5), 'type_between.x', 0, 1),
                                 'y': _num(tb.get('y', .5), 'type_between.y', 0, 1),
                                 'size': _num(tb.get('size', .3), 'type_between.size', .03, .6),
                                 'colour': _hex(tb.get('colour', '#F1ECE1'), 'type_between.colour'),
                                 'in': _span(tb.get('in', [.3, 1.1]), 'type_between.in', D)}
        else:
            c['type_between'] = None
    elif recipe == 'mask_reveal':
        path = media_path(content.get('media'), 'media', ('image', 'video'))
        media.append({'role': 'media', 'path': path, 'kind': _kind(path)})
        c['direction'] = content.get('direction', 'down')
        if c['direction'] not in DIRECTIONS:
            raise ValueError('direction must be one of ' + ', '.join(DIRECTIONS))
        c['shape'] = content.get('shape', 'rect')
        if c['shape'] not in SHAPES:
            raise ValueError('shape must be one of ' + ', '.join(SHAPES))
        if c['shape'] == 'ellipse' and c['direction'] != 'iris':
            raise ValueError('an elliptical mask only opens as an iris')
        c['roundness'] = _num(content.get('roundness', .04 if c['shape'] == 'rounded' else 0), 'roundness', 0, .5)
        if c['shape'] != 'rounded' and c['roundness']:
            raise ValueError('roundness applies to the rounded shape only')
        c['feather'] = _num(content.get('feather', 0), 'feather', 0, 200)
        c['reveal'] = _span(content.get('reveal', [0.2, 1.2]), 'reveal', D)
        c['origin'] = _pair(content.get('origin', [.5, .5]), 'origin', 0, 1)
        c['media_in'] = _num(content.get('media_in', 0), 'media_in', 0, 36000)
    elif recipe == 'track_matte':
        path = media_path(content.get('media'), 'media', ('image', 'video'))
        media.append({'role': 'media', 'path': path, 'kind': _kind(path)})
        c['matte'] = content.get('matte', 'text')
        if c['matte'] not in ('text', 'shape'):
            raise ValueError('matte must be text or shape')
        c['matte_type'] = content.get('matte_type', 'alpha')
        if c['matte_type'] not in ('alpha', 'luma'):
            raise ValueError('matte_type must be alpha or luma')
        if c['matte'] == 'text':
            c['text'] = _text(content.get('text'), 'text', 24)
            c['size'] = _num(content.get('size', .42), 'size', .08, .9)
            if 'rect' in content or 'roundness' in content:
                raise ValueError('rect and roundness belong to a shape matte')
        else:
            if 'text' in content or 'size' in content:
                raise ValueError('text and size belong to a text matte')
            r = content.get('rect', [.2, .2, .8, .8])
            if not isinstance(r, list) or len(r) != 4:
                raise ValueError('rect must be [x0, y0, x1, y1] frame fractions')
            r = [_num(v, 'rect', 0, 1) for v in r]
            if r[2] - r[0] < .05 or r[3] - r[1] < .05:
                raise ValueError('rect must be at least 5 % of the frame on each side')
            c['rect'] = r
            c['roundness'] = _num(content.get('roundness', .03), 'roundness', 0, .5)
        c['matte_scale'] = _pair(content.get('matte_scale', [100, 108]), 'matte_scale', 25, 400)
        c['media_in'] = _num(content.get('media_in', 0), 'media_in', 0, 36000)
    else:  # footage_window
        media.append({'role': 'photo', 'path': media_path(content.get('photo'), 'photo', ('image',)), 'kind': 'image'})
        media.append({'role': 'footage', 'path': media_path(content.get('footage'), 'footage', ('video',)), 'kind': 'video'})
        w = content.get('window')
        if not isinstance(w, list) or len(w) != 4:
            raise ValueError('window must be [x0, y0, x1, y1] fractions of the photograph')
        w = [_num(v, 'window', 0, 1) for v in w]
        if w[2] - w[0] < .05 or w[3] - w[1] < .05:
            raise ValueError('window must be at least 5 % of the photograph on each side')
        c['window'] = w
        c['push'] = _span(content.get('push', [.5, max(.6, D - .5)]), 'push', D)
        c['footage_in'] = _num(content.get('footage_in', 0), 'footage_in', 0, 36000)
        fade = content.get('photo_fade', True)
        if type(fade) is not bool:
            raise ValueError('photo_fade must be true or false')
        c['photo_fade'] = fade
        c['feather'] = _num(content.get('feather', 2), 'feather', 0, 100)
    if c.get('media_in') and media[0]['kind'] == 'image':
        raise ValueError('media_in applies to video only')
    c['media'] = media
    return c


# ------------------------------------------------------------------ media binding

def digest(path):
    with Path(path).open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def png_has_alpha(path):
    """Colour type 4/6, or a tRNS chunk before the image data."""
    with Path(path).open('rb') as f:
        data = f.read(1024 * 64)
    if data[:8] != b'\x89PNG\r\n\x1a\n':
        return False
    if len(data) > 25 and data[25] in (4, 6):
        return True
    pos = 8
    while pos + 8 <= len(data):
        length = struct.unpack('>I', data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        if kind == b'tRNS':
            return True
        if kind == b'IDAT':
            return False
        pos += 12 + length
    return False


def video_header(path):
    path = Path(path)
    size = path.stat().st_size
    if not path.is_file() or not 16 <= size <= MAX_VIDEO_BYTES:
        raise ValueError('video must be a nonempty QuickTime/MP4 file no larger than 4 GiB')
    with path.open('rb') as f:
        head = f.read(12)
    if head[4:8] not in (b'ftyp', b'moov', b'wide', b'mdat', b'free', b'skip', b'pnot'):
        raise ValueError('video must be a QuickTime or ISO-BMFF movie (no ftyp/moov atom found)')
    return size


def inside(root, rel, name):
    """Resolve a production-relative path; refuse anything that lands outside the root (symlinks included)."""
    root = Path(root).resolve()
    target = (root / rel).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise ValueError(name + ' resolves outside the production root') from None
    if not target.is_file():
        raise ValueError(name + ' does not exist under the production root: ' + rel)
    return target


def prepare_media(config, out, root):
    """Copy images into the package, hash a video in place. Returns the manifest media list."""
    from adobe_ps_collage import image_dimensions
    entries = []
    for m in config['media']:
        source = inside(root, m['path'], m['role'])
        if m['kind'] == 'image':
            if source.stat().st_size > MAX_IMAGE_BYTES:
                raise ValueError(m['role'] + ' is larger than 32 MiB')
            w, h, kind = image_dimensions(source)
            alpha = kind == 'png' and png_has_alpha(source)
            if m['role'] == 'cutout' and not alpha:
                raise ValueError('cutout PNG has no alpha channel')
            entries.append({'role': m['role'], 'source': m['path'], 'kind': 'image', 'sha256': digest(source),
                            'bytes': source.stat().st_size, 'dimensions': [w, h], 'alpha': alpha,
                            'copy': 'media/%s.%s' % (m['role'], kind)})
        else:
            size = video_header(source)
            entries.append({'role': m['role'], 'source': m['path'], 'kind': 'video', 'sha256': digest(source),
                            'bytes': size, 'dimensions': None, 'alpha': None, 'copy': None})
    if config['recipe'] in ('registered_pair',):
        dims = {e['role']: e['dimensions'] for e in entries}
        if dims['photo'] != dims['cutout']:
            raise ValueError('photo and cutout must have identical pixel dimensions to register')
    if config['recipe'] == 'footage_window' and entries[0]['dimensions'] is None:
        raise ValueError('footage_window needs a still photograph')
    (out / 'media').mkdir()
    for e in entries:
        if e['copy']:
            source = inside(root, e['source'], e['role'])
            shutil.copyfile(source, out / e['copy'])
            if digest(out / e['copy']) != e['sha256']:
                raise ValueError(e['role'] + ' changed while copying; inspect the prepared package')
    return entries


def root_of(out, manifest):
    rel = manifest.get('root_relative')
    if not isinstance(rel, str) or not rel or PurePosixPath(rel).is_absolute() or '..' in PurePosixPath(rel).parts:
        raise ValueError('package lacks a valid production-root binding')
    parts = PurePosixPath(rel).parts
    out = Path(out).resolve()
    if tuple(out.parts[-len(parts):]) != parts:
        raise ValueError('package moved relative to its production root')
    return out.parents[len(parts) - 1]


def check_media(out, manifest, config):
    """Every media file the script will import: same roles and sources as the request, unchanged bytes."""
    out = Path(out).resolve()
    media = manifest.get('media')
    if not isinstance(media, list) or len(media) != len(config['media']):
        raise ValueError('package media list does not match the request')
    root = root_of(out, manifest)
    files = []
    for want, have in zip(config['media'], media):
        if not isinstance(have, dict) or have.get('role') != want['role'] or have.get('source') != want['path'] or have.get('kind') != want['kind']:
            raise ValueError('package media does not match the request: ' + str(want['role']))
        if not isinstance(have.get('sha256'), str) or not re.fullmatch(r'[0-9a-f]{64}', have['sha256']):
            raise ValueError('invalid media hash')
        if have['kind'] == 'image':
            if have.get('copy') not in ('media/%s.png' % want['role'], 'media/%s.jpg' % want['role']):
                raise ValueError('unexpected media copy name')
            target = out / have['copy']
            if target.is_symlink() or target.resolve().parent != (out / 'media').resolve():
                raise ValueError('media copy escaped the package')
        else:
            if have.get('copy') is not None:
                raise ValueError('a video is referenced in place, never copied')
            target = inside(root, have['source'], have['role'])
        if not target.is_file() or digest(target) != have['sha256']:
            raise ValueError(have['role'] + ' changed since the package was built; build a fresh version')
        files.append(dict(have, file=str(target)))
    return files


# ------------------------------------------------------------------ program

def jsx(config, output, media):
    c = dict(config)
    c['directory'] = str(Path(output).resolve())
    c['media'] = [{'role': m['role'], 'kind': m['kind'], 'file': m['file'], 'alpha': m['alpha'],
                   'dimensions': m['dimensions']} for m in media]
    return ('/* SPLICE87_GENERATED_AE_V5 */\n(function () {\nvar C = '
            + json.dumps(c, ensure_ascii=True, allow_nan=False, sort_keys=True) + ';\n' + PRELUDE + BODY[config['recipe']] + POSTLUDE)


PRELUDE = r'''
var stage='preflight';
function quote(s){var q=String.fromCharCode(34),b=String.fromCharCode(92),v=String(s),o=q;for(var j=0;j<v.length;j++){var n=v.charCodeAt(j),c=v.charAt(j);if(n===34||n===92)o+=b+c;else if(n<32)o+=b+'u'+('0000'+n.toString(16)).slice(-4);else o+=c;}return o+q;}
function ser(v){if(v===null||v===undefined)return 'null';if(typeof v==='number')return isFinite(v)?String(Math.round(v*1000)/1000):'null';if(typeof v==='boolean')return v?'true':'false';if(typeof v==='string')return quote(v);if(v instanceof Array){var a=[];for(var i=0;i<v.length;i++)a.push(ser(v[i]));return '['+a.join(',')+']';}var o=[];for(var k in v)o.push(quote(k)+':'+ser(v[k]));return '{'+o.join(',')+'}';}
try {
var root = new Folder(C.directory);
var projectFile = new File(root.fsName + '/composition.aep');
var poster = new File(root.fsName + '/poster.png');
var movie = new File(root.fsName + '/composition.mov');
var evidence = new File(root.fsName + '/ae-evidence.json');
if (projectFile.exists || poster.exists || movie.exists || evidence.exists) throw Error('Output already exists; use a new version directory');
if (!app.project || app.project.file !== null || app.project.numItems !== 0) throw Error('Requires an empty unsaved AE project; leave existing work untouched');
var W=C.width,H=C.height,D=C.duration,F={media:[]},POSTER=D*.5;
function tr(l,k){return l.property('ADBE Transform Group').property(k);}
function ease(p,times,values,infl,isShape){
 for(var i=0;i<times.length;i++)p.setValueAtTime(times[i],values[i]);
 var dims=isShape?1:(p.isSpatial?1:((p.value instanceof Array)?p.value.length:1));
 for(var j=1;j<=p.numKeys;j++){var pair=infl[Math.min(j-1,infl.length-1)],a=[],b=[];
  for(var k=0;k<dims;k++){a.push(new KeyframeEase(0,pair[0]));b.push(new KeyframeEase(0,pair[1]));}
  p.setTemporalEaseAtKey(j,a,b);}
}
var ARRIVE=[[16,16],[90,90]], PUSH=[[40,40],[70,70]];
function entry(role){for(var i=0;i<C.media.length;i++)if(C.media[i].role===role)return C.media[i];throw Error('No media for '+role);}
function imp(role){
 // Import one bound media file as footage. Stills keep straight alpha only when they carry it.
 var m=entry(role),f=new File(m.file);
 if(!f.exists)throw Error('Media file missing: '+role);
 var io=new ImportOptions(f);
 if(!io.canImportAs(ImportAsType.FOOTAGE))throw Error('After Effects cannot import '+role+' as footage');
 io.importAs=ImportAsType.FOOTAGE;
 var it=app.project.importFile(io);it.name=role;
 if(m.kind==='image'){
  if(m.dimensions&&(it.width!==m.dimensions[0]||it.height!==m.dimensions[1]))throw Error('Imported '+role+' size differs from its header');
  if(it.mainSource.hasAlpha)it.mainSource.alphaMode=AlphaMode.STRAIGHT;
 } else if(!it.hasVideo) throw Error(role+' has no video stream');
 F.media.push({role:role,width:it.width,height:it.height,has_alpha:it.mainSource.hasAlpha,
  straight:it.mainSource.hasAlpha?(it.mainSource.alphaMode===AlphaMode.STRAIGHT):null,
  duration:m.kind==='video'?it.duration:null,frame_rate:m.kind==='video'?it.frameRate:null});
 return it;
}
function add(item,name,offset){
 var l=comp.layers.add(item);l.name=name;
 if(item.mainSource instanceof FileSource&&!item.mainSource.isStill){
  if(item.duration<(offset||0)+D-.0001)throw Error(name+' is shorter than in-point + duration');
  l.startTime=-(offset||0);
 }
 l.inPoint=0;l.outPoint=D;return l;
}
function cover(item,w,h){return Math.max(w/item.width,h/item.height);}
function rectShape(x0,y0,x1,y1){var s=new Shape();s.vertices=[[x0,y0],[x1,y0],[x1,y1],[x0,y1]];s.closed=true;return s;}
function roundShape(x0,y0,x1,y1,r){
 r=Math.max(0,Math.min(r,(x1-x0)/2,(y1-y0)/2));var k=.5523*r,s=new Shape();
 s.vertices=[[x0+r,y0],[x1-r,y0],[x1,y0+r],[x1,y1-r],[x1-r,y1],[x0+r,y1],[x0,y1-r],[x0,y0+r]];
 s.inTangents=[[-k,0],[0,0],[0,-k],[0,0],[k,0],[0,0],[0,k],[0,0]];
 s.outTangents=[[0,0],[k,0],[0,0],[0,k],[0,0],[-k,0],[0,0],[0,-k]];
 s.closed=true;return s;
}
function ellipseShape(cx,cy,rx,ry){var k=.5523,s=new Shape();
 s.vertices=[[cx,cy-ry],[cx+rx,cy],[cx,cy+ry],[cx-rx,cy]];
 s.inTangents=[[-k*rx,0],[0,-k*ry],[k*rx,0],[0,k*ry]];
 s.outTangents=[[k*rx,0],[0,k*ry],[-k*rx,0],[0,-k*ry]];
 s.closed=true;return s;}
function addText(name,value,size,pos,colour){
 var l=comp.layers.addText(value);l.name=name;
 var p=l.property('ADBE Text Properties').property('ADBE Text Document'),d=p.value;
 d.font=C.font;d.fontSize=size;d.fillColor=colour;d.applyFill=true;d.applyStroke=false;
 d.justification=ParagraphJustification.CENTER_JUSTIFY;p.setValue(d);
 var r=l.sourceRectAtTime(0,false);
 tr(l,'ADBE Anchor Point').setValue([r.left+r.width/2,r.top+r.height/2]);
 tr(l,'ADBE Position').setValue(pos);return l;
}
stage='create-composition';
var comp=app.project.items.addComp('SPLICE87_'+C.recipe,W,H,1,D,C.fps);
comp.bgColor=[0.082,0.075,0.059];
stage='build-composite';
'''

POSTLUDE = r'''
stage='configure-render-queue';
var rq=app.project.renderQueue.items.add(comp),om=rq.outputModule(1),found=false;
for(var i=0;i<om.templates.length;i++) if(om.templates[i]===C.alpha_template) found=true;
if(!found) throw Error('Required alpha output template unavailable: '+C.alpha_template+'; inspect templates manually');
om.applyTemplate(C.alpha_template);om.file=movie;
stage='save-project';
app.project.save(projectFile);
stage='write-native-evidence';
var order=[];for(var q=1;q<=comp.numLayers;q++)order.push(comp.layer(q).name);
var facts={status:'native-created',layers:comp.numLayers,items:app.project.numItems,width:comp.width,height:comp.height,fps:comp.frameRate,duration:comp.duration,
 queued:true,rendered:false,layer_order:order,composite:F};
evidence.encoding='UTF-8';if(!evidence.open('w'))throw Error('Cannot write evidence');
evidence.write(ser(facts));evidence.close();
stage='save-poster';
comp.saveFrameToPng(Math.min(POSTER,D-1/C.fps),poster);
} catch(e) {
 try {
  var failure=new File(C.directory+'/ae-error.json');
  if(!failure.exists){failure.encoding='UTF-8';if(failure.open('w')){
   failure.write('{"status":"native-failed","stage":'+quote(stage)+',"line":'+(Number(e.line)||0)+',"message":'+quote(e.message)+'}');failure.close();
  }}
 } catch(reportError) {}
}
})();
'''

BODY = {}

BODY['photo_collage'] = r'''
if(C.paper_ground){var ground=comp.layers.addSolid(C.paper,'Paper ground',W,H,1);F.paper=true;}else{F.paper=false;}
var OFF={rise:[0,H*.08,1,0],drop:[0,-H*.08,1,0],slide_left:[W*.1,0,1,0],slide_right:[-W*.1,0,1,0],settle:[0,0,1.12,4],fade:[0,0,1,0]};
F.photos=[];
for(var i=0;i<C.photos.length;i++){
 var p=C.photos[i],role='photo_'+(i<9?'0':'')+(i+1),it=imp(role);
 var l=add(it,role+' / photograph (editable)');
 var s=W*p.width/it.width*100,o=OFF[p.enter],t0=C.start+i*C.beat,t1=t0+C.entry,x=p.x*W,y=p.y*H;
 ease(tr(l,'ADBE Position'),[t0,t1],[[x+o[0],y+o[1]],[x,y]],ARRIVE);
 ease(tr(l,'ADBE Scale'),[t0,t1],[[s*o[2],s*o[2]],[s,s]],ARRIVE);
 ease(tr(l,'ADBE Rotate Z'),[t0,t1],[p.rotation+o[3],p.rotation],ARRIVE);
 ease(tr(l,'ADBE Opacity'),[t0,Math.min(t1,t0+C.entry*.5)],[0,100],ARRIVE);
 F.photos.push({role:role,position_keys:tr(l,'ADBE Position').numKeys,scale_keys:tr(l,'ADBE Scale').numKeys,
  rotation_keys:tr(l,'ADBE Rotate Z').numKeys,opacity_keys:tr(l,'ADBE Opacity').numKeys,
  first_key:tr(l,'ADBE Opacity').keyTime(1),settled:tr(l,'ADBE Position').keyTime(2),scale:s});
}
F.beat=C.beat;
POSTER=C.start+(C.photos.length-1)*C.beat+C.entry+.05;
'''

BODY['registered_pair'] = r'''
var pi=imp('photo'),ci=imp('cutout');
if(pi.width!==ci.width||pi.height!==ci.height)throw Error('Photo and cutout must have identical dimensions to register');
if(!ci.mainSource.hasAlpha)throw Error('Cutout has no alpha channel');
var photo=add(pi,'Photo / registered base');
var word=null,T=C.type_between;
if(T){word=addText('Type between / editable',T.text,H*T.size,[T.x*W,T.y*H],T.colour);
 ease(tr(word,'ADBE Opacity'),[T['in'][0],T['in'][1]],[0,100],ARRIVE);
 ease(tr(word,'ADBE Position'),[T['in'][0],T['in'][1]],[[T.x*W,T.y*H+H*T.size*.25],[T.x*W,T.y*H]],ARRIVE);}
var cut=add(ci,'Cutout / registered, nearer');
// Pin the pivot (a face): anchor at the pivot pixel, position where a centred cover-fit puts it, scale about it.
var base=cover(pi,W,H)*100,ax=C.pivot[0]*pi.width,ay=C.pivot[1]*pi.height;
var px=W/2+(ax-pi.width/2)*base/100,py=H/2+(ay-pi.height/2)*base/100;
var M=C.move,pairs=[[photo,C.photo_scale],[cut,C.cutout_scale]];
for(var i=0;i<2;i++){var l=pairs[i][0],k=pairs[i][1];
 tr(l,'ADBE Anchor Point').setValue([ax,ay]);tr(l,'ADBE Position').setValue([px,py]);
 ease(tr(l,'ADBE Scale'),[M[0],M[1]],[[base*k[0]/100,base*k[0]/100],[base*k[1]/100,base*k[1]/100]],PUSH);}
function rel(l){var sc=tr(l,'ADBE Scale');return [sc.keyValue(1)[0]/base*100,sc.keyValue(2)[0]/base*100];}
F.anchor=[tr(photo,'ADBE Anchor Point').value,tr(cut,'ADBE Anchor Point').value];
F.position=[tr(photo,'ADBE Position').value,tr(cut,'ADBE Position').value];
F.position_keys=[tr(photo,'ADBE Position').numKeys,tr(cut,'ADBE Position').numKeys];
F.photo_scale=rel(photo);F.cutout_scale=rel(cut);
F.index={photo:photo.index,cutout:cut.index,type_between:word?word.index:null};
POSTER=M[1]-.05;
'''

BODY['mask_reveal'] = r'''
var it=imp('media'),l=add(it,'Media / masked reveal',C.media_in);
var s=cover(it,W,H);tr(l,'ADBE Scale').setValue([s*100,s*100]);tr(l,'ADBE Position').setValue([W/2,H/2]);
// The frame, in the layer's own pixels (the mask lives in layer space).
var x0=it.width/2-W/2/s,x1=it.width/2+W/2/s,y0=it.height/2-H/2/s,y1=it.height/2+H/2/s,e=.5/s;
var ox=x0+C.origin[0]*(x1-x0),oy=y0+C.origin[1]*(y1-y0),r=C.roundness*Math.min(W,H)/s;
function shp(a,b,c,d,grow){
 if(C.shape==='ellipse'){var R=0;var cs=[[x0,y0],[x1,y0],[x1,y1],[x0,y1]];
  for(var i=0;i<4;i++)R=Math.max(R,Math.sqrt(Math.pow(cs[i][0]-ox,2)+Math.pow(cs[i][1]-oy,2)));
  return grow?ellipseShape(ox,oy,R,R):ellipseShape(ox,oy,e,e);}
 return C.shape==='rounded'?roundShape(a,b,c,d,r):rectShape(a,b,c,d);}
var from,pad=C.shape==='rounded'?r:0,X0=x0-pad,X1=x1+pad,Y0=y0-pad,Y1=y1+pad;
if(C.direction==='down')from=shp(X0,Y0,X1,Y0+e);
else if(C.direction==='up')from=shp(X0,Y1-e,X1,Y1);
else if(C.direction==='right')from=shp(X0,Y0,X0+e,Y1);
else if(C.direction==='left')from=shp(X1-e,Y0,X1,Y1);
else from=shp(ox-e,oy-e,ox+e,oy+e,false);
var to=C.direction==='iris'?shp(X0,Y0,X1,Y1,true):shp(X0,Y0,X1,Y1);
var m=l.property('ADBE Mask Parade').addProperty('ADBE Mask Atom');m.name='Reveal / editable';
var mp=m.property('ADBE Mask Shape');
ease(mp,[C.reveal[0],C.reveal[1]],[from,to],ARRIVE,true);
if(C.feather)m.property('ADBE Mask Feather').setValue([C.feather/s,C.feather/s]);
F.mask_keys=mp.numKeys;F.masks=l.property('ADBE Mask Parade').numProperties;F.mask_mode_add=m.maskMode===MaskMode.ADD;
F.feather=m.property('ADBE Mask Feather').value[0]*s;F.direction=C.direction;F.shape=C.shape;
F.vertices=mp.keyValue(1).vertices.length;
POSTER=(C.reveal[0]+C.reveal[1])/2;
'''

BODY['track_matte'] = r'''
var it=imp('media'),l=add(it,'Media / seen through the matte',C.media_in);
var s=cover(it,W,H);tr(l,'ADBE Scale').setValue([s*100,s*100]);tr(l,'ADBE Position').setValue([W/2,H/2]);
var mt;
if(C.matte==='text'){mt=addText('Matte / editable type',C.text,H*C.size,[W/2,H/2],[1,1,1]);}
else{var R=C.rect,w=(R[2]-R[0])*W,h=(R[3]-R[1])*H;
 mt=comp.layers.addShape();mt.name='Matte / editable shape';
 var g=mt.property('ADBE Root Vectors Group'),path=g.addProperty('ADBE Vector Shape - Group');
 path.property('ADBE Vector Shape').setValue(roundShape(-w/2,-h/2,w/2,h/2,C.roundness*Math.min(W,H)));
 g.addProperty('ADBE Vector Graphic - Fill').property('ADBE Vector Fill Color').setValue([1,1,1]);
 tr(mt,'ADBE Anchor Point').setValue([0,0]);tr(mt,'ADBE Position').setValue([(R[0]+R[2])/2*W,(R[1]+R[3])/2*H]);}
ease(tr(mt,'ADBE Scale'),[0,D],[[C.matte_scale[0],C.matte_scale[0]],[C.matte_scale[1],C.matte_scale[1]]],PUSH);
var kind=C.matte_type==='luma'?TrackMatteType.LUMA:TrackMatteType.ALPHA,api='setTrackMatte';
if(typeof l.setTrackMatte==='function'){l.setTrackMatte(mt,kind);}
else{api='legacy-adjacent';if(mt.index!==l.index-1)mt.moveBefore(l);l.trackMatteType=kind;}
mt.enabled=false; // a matte works with its video switch off; it must not also draw itself
F.matte_api=api;F.track_matte=l.trackMatteType===TrackMatteType.LUMA?'luma':(l.trackMatteType===TrackMatteType.ALPHA?'alpha':'other');
F.matte_is_track_matte=mt.isTrackMatte===true;F.matte_enabled=mt.enabled;F.matte_scale_keys=tr(mt,'ADBE Scale').numKeys;
F.matte_kind=C.matte;
POSTER=D*.5;
'''

BODY['footage_window'] = r'''
var pi=imp('photo'),fi=imp('footage');
var photo=add(pi,'Photo / window frame'),foot=add(fi,'Footage / inside the window',C.footage_in);
var sp=cover(pi,W,H),w=C.window;
var wcx=(w[0]+w[2])/2*pi.width,wcy=(w[1]+w[3])/2*pi.height;
var pcx=W/2+(wcx-pi.width/2)*sp,pcy=H/2+(wcy-pi.height/2)*sp;
var ww=(w[2]-w[0])*pi.width*sp,wh=(w[3]-w[1])*pi.height*sp;
if(pcx-ww/2<-1||pcx+ww/2>W+1||pcy-wh/2<-1||pcy+wh/2>H+1)throw Error('The window falls outside the frame of the cover-fitted photograph');
// One push for both layers: the window and the footage share position keys and proportional scale keys,
// so the footage stays locked inside the window until the window fills the frame.
var k=Math.max(W/ww,H/wh),f0=Math.max(ww/fi.width,wh/fi.height),P=C.push;
tr(photo,'ADBE Anchor Point').setValue([wcx,wcy]);
tr(foot,'ADBE Anchor Point').setValue([fi.width/2,fi.height/2]);
var layers=[[photo,sp],[foot,f0]];
for(var i=0;i<2;i++){var l=layers[i][0],b=layers[i][1]*100;
 ease(tr(l,'ADBE Position'),[P[0],P[1]],[[pcx,pcy],[W/2,H/2]],PUSH);
 ease(tr(l,'ADBE Scale'),[P[0],P[1]],[[b,b],[b*k,b*k]],PUSH);}
var hw=ww/f0/2,hh=wh/f0/2,m=foot.property('ADBE Mask Parade').addProperty('ADBE Mask Atom');m.name='Window / editable';
m.property('ADBE Mask Shape').setValue(rectShape(fi.width/2-hw,fi.height/2-hh,fi.width/2+hw,fi.height/2+hh));
if(C.feather)m.property('ADBE Mask Feather').setValue([C.feather/f0,C.feather/f0]);
if(C.photo_fade)ease(tr(photo,'ADBE Opacity'),[P[0]+(P[1]-P[0])*.7,P[1]],[100,0],PUSH);
function ks(l){var p=tr(l,'ADBE Scale');return [p.keyValue(1)[0],p.keyValue(2)[0]];}
F.k=k;F.photo_scale=ks(photo);F.footage_scale=ks(foot);
F.position_keys=[tr(photo,'ADBE Position').numKeys,tr(foot,'ADBE Position').numKeys];
F.positions=[[tr(photo,'ADBE Position').keyValue(1),tr(photo,'ADBE Position').keyValue(2)],[tr(foot,'ADBE Position').keyValue(1),tr(foot,'ADBE Position').keyValue(2)]];
F.masks=foot.property('ADBE Mask Parade').numProperties;F.photo_fade=C.photo_fade;F.index={photo:photo.index,footage:foot.index};
POSTER=P[1]+.05;
'''


# ------------------------------------------------------------------ native readback

def expected_layers(config):
    r = config['recipe']
    if r == 'photo_collage':
        return len(config['photos']) + (1 if config['paper_ground'] else 0)
    if r == 'registered_pair':
        return 3 if config['type_between'] else 2
    return {'mask_reveal': 1, 'track_matte': 2, 'footage_window': 2}[r]


def expected_items(config):
    """Project items: the comp, each imported file, and a Solids folder plus solid for the paper ground."""
    paper = 2 if config['recipe'] == 'photo_collage' and config['paper_ground'] else 0
    return 1 + len(config['media']) + paper


def _close(a, b, tol=.01):
    return isinstance(a, (int, float)) and not isinstance(a, bool) and math.isfinite(a) and abs(a - b) <= tol


def registered_pivot(config, dimensions):
    """Return the chosen source pixel and its position after centred cover-fit."""
    iw, ih = dimensions
    width, height = config['width'], config['height']
    fit = max(width / iw, height / ih)
    ax, ay = config['pivot'][0] * iw, config['pivot'][1] * ih
    return (ax, ay), (width / 2 + (ax - iw / 2) * fit, height / 2 + (ay - ih / 2) * fit)


def verify_evidence(evidence, config, media):
    """Readback must prove the composite, not just that a comp exists."""
    if evidence.get('layers') != expected_layers(config):
        raise ValueError('native layer count does not match the recipe')
    if evidence.get('items') != expected_items(config):
        raise ValueError('native project item count does not match the recipe')
    f = evidence.get('composite')
    if not isinstance(f, dict):
        raise ValueError('native readback lacks compositing facts')
    seen = f.get('media')
    if not isinstance(seen, list) or [m.get('role') for m in seen if isinstance(m, dict)] != [m['role'] for m in config['media']]:
        raise ValueError('imported media do not match the request')
    for want, got in zip(media or [], seen):
        if want['kind'] == 'image' and [got.get('width'), got.get('height')] != want['dimensions']:
            raise ValueError('imported ' + want['role'] + ' dimensions differ from the bound file')
        if want['kind'] == 'image' and want['alpha'] and got.get('straight') is not True:
            raise ValueError(want['role'] + ' alpha was not interpreted as straight')
    r, fps = config['recipe'], config['fps']
    if r == 'photo_collage':
        photos = f.get('photos')
        if not isinstance(photos, list) or len(photos) != len(config['photos']):
            raise ValueError('collage photograph layers missing')
        for i, p in enumerate(photos):
            if any(p.get(k) != 2 for k in ('position_keys', 'scale_keys', 'rotation_keys', 'opacity_keys')):
                raise ValueError('collage entry keys missing on photograph %d' % (i + 1))
            if not _close(p.get('first_key'), config['start'] + i * config['beat'], 1 / fps):
                raise ValueError('photograph %d does not enter on its beat' % (i + 1))
        if f.get('paper') is not config['paper_ground']:
            raise ValueError('paper ground readback does not match the request')
    elif r == 'registered_pair':
        dimensions = [seen[0].get('width'), seen[0].get('height')]
        if not all(isinstance(d, int) and not isinstance(d, bool) and d > 0 for d in dimensions):
            raise ValueError('registered photograph dimensions missing')
        anchor, position = registered_pivot(config, dimensions)
        for key, expected in (('anchor', anchor), ('position', position)):
            vectors = f.get(key)
            if not isinstance(vectors, list) or len(vectors) != 2 or not all(
                isinstance(v, list) and len(v) in (2, 3) and _close(v[0], expected[0]) and _close(v[1], expected[1])
                and (len(v) == 2 or _close(v[2], 0)) for v in vectors
            ):
                raise ValueError('photo and cutout are not registered at the requested pivot (' + key + ')')
        if f.get('position_keys') != [0, 0]:
            raise ValueError('the pivot must stay pinned (no position keys)')
        for key in ('photo_scale', 'cutout_scale'):
            got = f.get(key)
            if not isinstance(got, list) or len(got) != 2 or not all(_close(g, w, .05) for g, w in zip(got, config[key])):
                raise ValueError(key + ' readback differs from the request')
        idx = f.get('index') or {}
        if not isinstance(idx.get('cutout'), int) or not isinstance(idx.get('photo'), int) or not idx['cutout'] < idx['photo']:
            raise ValueError('the cutout must sit above its photograph')
        if config['type_between'] and not (isinstance(idx.get('type_between'), int) and idx['cutout'] < idx['type_between'] < idx['photo']):
            raise ValueError('the word must sit between the photograph and its cutout')
    elif r == 'mask_reveal':
        if f.get('mask_keys') != 2 or f.get('masks') != 1 or f.get('mask_mode_add') is not True:
            raise ValueError('animated reveal mask missing')
        if f.get('direction') != config['direction'] or f.get('shape') != config['shape']:
            raise ValueError('reveal direction/shape readback differs')
        if f.get('vertices') != (8 if config['shape'] == 'rounded' else 4):
            raise ValueError('mask vertex count differs from its shape')
        if not _close(f.get('feather'), config['feather'], .5):
            raise ValueError('mask feather readback differs')
    elif r == 'track_matte':
        if f.get('track_matte') != config['matte_type'] or f.get('matte_is_track_matte') is not True:
            raise ValueError('track matte not set on the media layer')
        if f.get('matte_enabled') is not False or f.get('matte_scale_keys') != 2 or f.get('matte_kind') != config['matte']:
            raise ValueError('matte layer state differs from the recipe')
    else:
        k = f.get('k')
        ps, fs = f.get('photo_scale'), f.get('footage_scale')
        if isinstance(k, bool) or not isinstance(k, (int, float)) or not math.isfinite(k) or k < 1:
            raise ValueError('window push factor missing')
        if not (isinstance(ps, list) and isinstance(fs, list) and len(ps) == 2 and len(fs) == 2 and ps[0] > 0 and fs[0] > 0
                and _close(ps[1] / ps[0], k, .001) and _close(fs[1] / fs[0], k, .001)):
            raise ValueError('photo and footage do not push by the same factor')
        pos = f.get('positions')
        if f.get('position_keys') != [2, 2] or not isinstance(pos, list) or len(pos) != 2 or pos[0] != pos[1]:
            raise ValueError('photo and footage positions are not locked together')
        idx = f.get('index') or {}
        if f.get('masks') != 1 or not (isinstance(idx.get('footage'), int) and isinstance(idx.get('photo'), int) and idx['footage'] < idx['photo']):
            raise ValueError('footage must be masked to the window and sit above the photograph')
        vid = [m for m in seen if m.get('role') == 'footage']
        if not vid or not isinstance(vid[0].get('duration'), (int, float)) or vid[0]['duration'] + 1e-4 < config['footage_in'] + config['duration']:
            raise ValueError('footage is shorter than its in-point plus the duration')
    return f
