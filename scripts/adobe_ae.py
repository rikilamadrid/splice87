#!/usr/bin/env python3
"""Constrained native After Effects packages. Building a package does not run Adobe."""
import argparse
import hashlib
import json
import math
import re
import shutil
import struct
import time
import zlib
from pathlib import Path

import adobe_ae_composite as composite
import adobe_ae_craft as craft

LEGACY_RECIPES = ('kinetic_type', 'lower_third', 'route_map', 'parallax')
RECIPES = LEGACY_RECIPES + tuple(craft.CRAFT) + composite.COMPOSITE


def number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f'{name} must be a finite number in {low}..{high}')
    return value


def string(value, name, limit=200):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ValueError(f'{name} must be nonempty text (up to {limit} characters, no controls)')
    return value


AE_SEALED = ('composition.aep', 'ae-evidence.json', 'poster.png')   # files a leased run seals; native-verified needs them


def validate(recipe, content=None, style=None):
    if recipe not in RECIPES:
        raise ValueError('unknown recipe')
    if recipe in composite.COMPOSITE:
        return composite.validate(recipe, content, style)
    content, style = dict(content or {}), dict(style or {})
    allowed = {'title', 'subtitle', 'label', 'width', 'height', 'duration', 'fps', 'points', 'route_kind', 'version', 'alpha_template'}
    if recipe in craft.lab.COUNTS:
        allowed -= {'points', 'route_kind'}
        if recipe == 'interval_diagram':
            allowed.add('minutes')
    if set(content) - allowed:
        raise ValueError('unknown content fields: ' + ', '.join(sorted(set(content) - allowed)))
    result = {'title': 'CUT FROM A DIFFERENT FRAME', 'subtitle': 'SPLICE87 / MOTION STUDY', 'width': 640,
              'height': 360, 'duration': 3, 'fps': 24, 'points': [[.15, .65], [.45, .35], [.82, .55]],
              'route_kind': 'symbolic', 'version': 'v01', 'alpha_template': 'Lossless with Alpha'}
    if recipe in craft.CRAFT:
        title, subtitle, label = craft.DEFAULT_TEXT[recipe]
        result.update(craft.DEFAULT_SIZE, title=title, subtitle=subtitle, label=label or 'SPLICE87')
        if recipe in craft.lab.COUNTS:
            result['duration'] = 6
    result.update(content)
    for key in ('title', 'subtitle', 'alpha_template'):
        string(result[key], key)
    for key, low, high in [('width', 64, 4096), ('height', 64, 4096), ('duration', 1, 30), ('fps', 1, 60)]:
        number(result[key], key, low, high)
    for key in ('width', 'height', 'fps'):
        if int(result[key]) != result[key]:
            raise ValueError(key + ' must be an integer')
    if not isinstance(result['version'], str) or not re.fullmatch(r'v\d{2,4}', result['version']):
        raise ValueError('version must be v01-style explicit attribution')
    if result['route_kind'] != 'symbolic':
        raise ValueError('this diagram recipe only supports explicitly symbolic routes, not geographic maps')
    points = result['points']
    if not isinstance(points, list) or not 2 <= len(points) <= 16:
        raise ValueError('points must contain 2..16 normalized positions')
    for p in points:
        if not isinstance(p, list) or len(p) != 2:
            raise ValueError('points must be [x,y] pairs')
        for n in p:
            number(n, 'point', .05, .95)
    if set(style) - {'foreground', 'accent', 'font', 'font_text', 'font_label', 'plate'}:
        raise ValueError('supported style fields: foreground, accent, font, font_text, font_label, plate')
    if 'plate' in style and recipe != 'lower_third_reveal':
        raise ValueError('plate is only supported by lower_third_reveal')
    result['foreground'] = style.get('foreground', craft.PAPER if recipe in craft.CRAFT else '#F3EFE4')
    result['accent'] = style.get('accent', craft.SAFELIGHT_LIT if recipe in craft.CRAFT else '#FE6038')
    for key in ('foreground', 'accent'):
        if not isinstance(result[key], str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', result[key]):
            raise ValueError(key + ' must be #RRGGBB')
        result[key] = [int(result[key][i:i+2], 16) / 255 for i in (1, 3, 5)]
    if recipe in craft.CRAFT and result['title'] != ' '.join(result['title'].split()):
        raise ValueError('title must use single spaces and no leading or trailing space')
    result['font'] = string(style.get('font', craft.DISPLAY_FONT if recipe in craft.CRAFT else 'ArialMT'), 'font', 100)
    if recipe in craft.CRAFT:
        if recipe in craft.lab.COUNTS:
            result.pop('points')
            result.pop('route_kind')
        result['font_text'] = string(style.get('font_text', craft.TEXT_FONT), 'font_text', 100)
        result['font_label'] = string(style.get('font_label', craft.LABEL_FONT), 'font_label', 100)
        if recipe == 'lower_third_reveal':
            plate = style.get('plate')
            if plate is not None and not (isinstance(plate, str) and re.fullmatch(r'#[0-9a-fA-F]{6}', plate)):
                raise ValueError('plate must be #RRGGBB or omitted')
            result['plate'] = None if plate is None else [int(plate[i:i+2], 16) / 255 for i in (1, 3, 5)]
        string(result['label'], 'label', 24)
        result['recipe'] = recipe
        craft.check_text(result)
        return result
    result.pop('label', None)
    result['recipe'] = recipe
    return result


def _generate_diagnostic_jsx(config, output):
    """Only JSON literals enter this fixed program; no expressions from caller."""
    c = dict(config)
    c['directory'] = str(Path(output).resolve())
    return '/* SPLICE87_GENERATED_AE_V1 */\n(function () {\nvar C = ' + json.dumps(c, ensure_ascii=True, allow_nan=False) + ';\n' + r'''
var stage='preflight';
function quote(s){var q=String.fromCharCode(34),b=String.fromCharCode(92),v=String(s),o=q;for(var j=0;j<v.length;j++){var n=v.charCodeAt(j),c=v.charAt(j);if(n===34||n===92)o+=b+c;else if(n<32)o+=b+'u'+('0000'+n.toString(16)).slice(-4);else o+=c;}return o+q;}
try {
var root = new Folder(C.directory);
var projectFile = new File(root.fsName + '/composition.aep');
var poster = new File(root.fsName + '/poster.png');
var movie = new File(root.fsName + '/composition.mov');
var evidence = new File(root.fsName + '/ae-evidence.json');
if (projectFile.exists || poster.exists || movie.exists || evidence.exists) throw Error('Output already exists; use a new version directory');
if (!app.project || app.project.file !== null || app.project.numItems !== 0) throw Error('Requires an empty unsaved AE project; leave existing work untouched');
function tr(layer, key) { return layer.property('ADBE Transform Group').property(key); }
function keys(p, times, values) {
 p.setValuesAtTimes(times, values);
 for(var j=1;j<=p.numKeys;j++) {
  var dims = (p.value instanceof Array) ? p.value.length : 1;
  // Spatial properties use a single temporal ease.
  if(p.isSpatial) dims=1;
  var a=[]; for(var k=0;k<dims;k++) a.push(new KeyframeEase(0,66));
  p.setTemporalEaseAtKey(j,a,a);
 }
}
function text(comp, name, value, size, pos, color) {
 var l=comp.layers.addText(value); l.name=name;
 var p=l.property('ADBE Text Properties').property('ADBE Text Document'), d=p.value;
 d.font=C.font; d.fontSize=size; d.fillColor=color; d.applyFill=true; d.applyStroke=false;
 d.justification=ParagraphJustification.LEFT_JUSTIFY; p.setValue(d);
 tr(l,'ADBE Position').setValue(pos); return l;
}
stage='create-composition';
var comp=app.project.items.addComp('SPLICE87_'+C.recipe,C.width,C.height,1,C.duration,C.fps);
comp.bgColor=[0.04,0.04,0.04];
var W=C.width,H=C.height,D=C.duration;
stage='create-animated-layers';
var title=text(comp,'Title / editable',C.title,W*.048,[W*.08,H*.5],C.foreground);
var sub=text(comp,'Context / editable',C.subtitle,W*.019,[W*.08,H*.63],C.accent);
keys(tr(sub,'ADBE Opacity'),[0,D*.28,D*.8,D],[0,100,100,0]);
if(C.recipe==='kinetic_type') {
 keys(tr(title,'ADBE Position'),[0,D*.25,D*.78,D],[[W*.08,H*.62],[W*.08,H*.5],[W*.08,H*.5],[W*.08,H*.43]]);
 keys(tr(title,'ADBE Opacity'),[0,D*.15,D*.82,D],[0,100,100,0]);
 keys(tr(title,'ADBE Scale'),[0,D*.25,D*.8],[[94,94],[100,100],[103,103]]);
} else if(C.recipe==='lower_third') {
 tr(title,'ADBE Position').setValue([W*.08,H*.8]); tr(sub,'ADBE Position').setValue([W*.08,H*.9]);
 var mask=title.property('ADBE Mask Parade').addProperty('ADBE Mask Atom'), shape=new Shape();
 shape.vertices=[[-W,-H],[W,-H],[W,H],[-W,H]];shape.closed=true;
 mask.property('ADBE Mask Shape').setValue(shape);
 keys(tr(title,'ADBE Position'),[0,D*.22,D*.8,D],[[W*.02,H*.8],[W*.08,H*.8],[W*.08,H*.8],[W*.12,H*.8]]);
 keys(tr(title,'ADBE Opacity'),[0,D*.12,D*.85,D],[0,100,100,0]);
} else if(C.recipe==='route_map') {
 tr(title,'ADBE Position').setValue([W*.08,H*.17]); tr(sub,'ADBE Position').setValue([W*.08,H*.25]);
 var route=comp.layers.addShape(); route.name='Symbolic route / editable path';
 tr(route,'ADBE Anchor Point').setValue([0,0]); tr(route,'ADBE Position').setValue([0,0]);
 var contents=route.property('ADBE Root Vectors Group');
 var path=contents.addProperty('ADBE Vector Shape - Group'), s=new Shape(), vertices=[];
 for(var i=0;i<C.points.length;i++) vertices.push([C.points[i][0]*W,C.points[i][1]*H]);
 s.vertices=vertices;s.closed=false;path.property('ADBE Vector Shape').setValue(s);
 var stroke=contents.addProperty('ADBE Vector Graphic - Stroke');
 stroke.property('ADBE Vector Stroke Color').setValue(C.accent);stroke.property('ADBE Vector Stroke Width').setValue(W*.007);
 var trim=contents.addProperty('ADBE Vector Filter - Trim');
 keys(trim.property('ADBE Vector Trim End'),[0,D*.7],[0,100]);
 for(var i=0;i<vertices.length;i++) {
  var label=text(comp,'Stop '+(i+1),'0'+(i+1),W*.025,[vertices[i][0],vertices[i][1]+H*.07],C.foreground);
  keys(tr(label,'ADBE Opacity'),[i/(vertices.length-1)*D*.7,i/(vertices.length-1)*D*.7+D*.12],[0,100]);
 }
} else if(C.recipe==='parallax') {
 title.threeDLayer=true;sub.threeDLayer=true;
 tr(title,'ADBE Position').setValue([W*.08,H*.5,0]);tr(sub,'ADBE Position').setValue([W*.08,H*.63,100]);
 var camera=comp.layers.addCamera('Editable 2.5D camera',[W/2,H/2]);
 keys(tr(camera,'ADBE Position'),[0,D],[[W/2,H/2,-W],[W/2+W*.025,H/2,-W*.9]]);
 camera.property('ADBE Camera Options Group').property('ADBE Camera Zoom').setValue(W);
}
stage='configure-render-queue';
var rq=app.project.renderQueue.items.add(comp), om=rq.outputModule(1), found=false;
for(var i=0;i<om.templates.length;i++) if(om.templates[i]===C.alpha_template) found=true;
if(!found) throw Error('Required alpha output template unavailable: '+C.alpha_template+'; inspect templates manually');
om.applyTemplate(C.alpha_template);om.file=movie;
stage='save-project';
app.project.save(projectFile);
stage='save-poster';
comp.saveFrameToPng(D*.5,poster);
stage='native-file-readback';
if(!new File(projectFile.fsName).exists || new File(projectFile.fsName).length===0 || !new File(poster.fsName).exists || comp.numLayers<2) throw Error('Native save/read-back failed');
// Simple fixed-schema JSON avoids depending on ExtendScript JSON support.
stage='write-native-evidence';
evidence.encoding='UTF-8';if(!evidence.open('w'))throw Error('Cannot write evidence');
evidence.write('{"status":"native-created","title_position_keys":'+tr(title,'ADBE Position').numKeys+',"title_opacity_keys":'+tr(title,'ADBE Opacity').numKeys+',"layers":'+comp.numLayers+',"width":'+comp.width+',"height":'+comp.height+',"fps":'+comp.frameRate+',"duration":'+comp.duration+',"queued":true,"rendered":false}');
evidence.close();
} catch(e) {
 // Do not rethrow into Adobe's modal script error UI. Python verifies this report.
 try {
  var failure=new File(C.directory+'/ae-error.json');
  if(!failure.exists){failure.encoding='UTF-8';if(failure.open('w')){
   failure.write('{"status":"native-failed","stage":'+quote(stage)+',"line":'+(Number(e.line)||0)+',"message":'+quote(e.message)+'}');failure.close();
  }}
 } catch(reportError) {}
}
})();
'''


def generate_jsx(config, output, diagnostics=True):
    program = _generate_diagnostic_jsx(config, output)
    if diagnostics:
        program = program.replace('SPLICE87_GENERATED_AE_V1', 'SPLICE87_GENERATED_AE_V3', 1)
        poster = "stage='save-poster';\ncomp.saveFrameToPng(D*.5,poster);\nstage='native-file-readback';\n"
        program = program.replace(poster, '')
        program = program.replace("if(!new File(projectFile.fsName).exists || new File(projectFile.fsName).length===0 || !new File(poster.fsName).exists || comp.numLayers<2) throw Error('Native save/read-back failed');\n", '')
        program = program.replace('evidence.close();\n} catch(e)', "evidence.close();\nstage='save-poster';\ncomp.saveFrameToPng(D*.5,poster);\n} catch(e)")
        return program
    # Preserve the immutable first-generation program for already observed fixtures.
    lines = program.splitlines(keepends=True)
    lines = [line for line in lines if not line.startswith("stage='") and not line.startswith("var stage='") and not line.startswith('function quote(s)')]
    program = ''.join(lines)
    program = program.replace('try {\nvar root = new Folder(C.directory);', 'var root = new Folder(C.directory);', 1)
    begin = program.index('} catch(e) {')
    program = program[:begin] + '})();\n'
    program = program.replace('if(!new File(projectFile.fsName).exists || new File(projectFile.fsName).length===0 || !new File(poster.fsName).exists || comp.numLayers<2)', 'if(!projectFile.exists || projectFile.length===0 || !poster.exists || comp.numLayers<2)')
    return program


def package_source(config, output, manifest):
    if config['recipe'] in composite.COMPOSITE:
        if manifest.get('generator_version') != composite.GENERATOR:
            raise ValueError('compositing recipes use generator 5')
        # Regenerating the source re-binds every media file: a changed copy or video refuses the package.
        return composite.jsx(config, output, composite.check_media(output, manifest, config))
    if config['recipe'] in craft.CRAFT:
        if manifest.get('generator_version') != 4:
            raise ValueError('designed recipes use generator 4')
        return craft.jsx(config, output)
    version = manifest.get('generator_version', 1)
    if type(version) is not int or version not in (1, 2, 3):
        raise ValueError('unsupported AE generator version')
    if version == 2:
        return _generate_diagnostic_jsx(config, output).replace('SPLICE87_GENERATED_AE_V1', 'SPLICE87_GENERATED_AE_V2', 1)
    return generate_jsx(config, output, diagnostics=(version == 3))


def inspection_jsx(config, output):
    """Fixed current-project observation; no mutation, save, close, or recovery claim."""
    c = dict(config, directory=str(Path(output).resolve()))
    return '(function(){var C=' + json.dumps(c, ensure_ascii=True) + ';' + r'''
var report=new File(C.directory+'/ae-inspection.json');
if(report.exists) return;
function quote(s){var q=String.fromCharCode(34),b=String.fromCharCode(92),v=String(s),o=q;for(var j=0;j<v.length;j++){var n=v.charCodeAt(j),c=v.charAt(j);if(n===34||n===92)o+=b+c;else if(n<32)o+=b+'u'+('0000'+n.toString(16)).slice(-4);else o+=c;}return o+q;}
function write(value){report.encoding='UTF-8';if(report.open('w')){report.write(value);report.close();}}
try {
 var expected=new File(C.directory+'/composition.aep');
 if(!app.project||!app.project.file||app.project.file.fsName!==expected.fsName) throw Error('Active project differs from expected generated AEP');
 if(typeof app.project.dirty!=='boolean'||app.project.dirty!==false)throw Error('Current project is dirty or cleanliness is unknown; saved-project observation refused');
 var comp=null;
 for(var i=1;i<=app.project.numItems;i++) if(app.project.item(i) instanceof CompItem && app.project.item(i).name==='SPLICE87_'+C.recipe){if(comp)throw Error('Ambiguous comp');comp=app.project.item(i);}
 if(!comp)throw Error('Expected recipe comp missing');
 if(comp.width!==C.width||comp.height!==C.height||Math.abs(comp.duration-C.duration)>.0001||Math.abs(comp.frameRate-C.fps)>.0001)throw Error('Comp settings differ');
 var title=comp.layer('Title / editable');
 if(!title)throw Error('Expected title layer missing');
 var tr=title.property('ADBE Transform Group');
 var queued=false,outputMatches=false;
 if(app.project.renderQueue.numItems===1){var q=app.project.renderQueue.item(1);queued=q.comp.id===comp.id;var f=q.outputModule(1).file;outputMatches=!!f&&f.fsName===new File(C.directory+'/composition.mov').fsName;}
 write('{"status":"observed","clean":true,"app_version":'+quote(app.version)+',"project_matches":true,"recipe":'+quote(C.recipe)+',"layers":'+comp.numLayers+',"width":'+comp.width+',"height":'+comp.height+',"duration":'+comp.duration+',"fps":'+comp.frameRate+',"title_position_keys":'+tr.property('ADBE Position').numKeys+',"title_opacity_keys":'+tr.property('ADBE Opacity').numKeys+',"queued":'+queued+',"queue_output_matches":'+outputMatches+'}');
} catch(e){write('{"status":"inspection-failed","line":'+(Number(e.line)||0)+',"message":'+quote(e.message)+'}');}
})();
'''


def prepare_inspection(package):
    """Write a probe for the root operator under its retained uncertain lease; do not run."""
    out = Path(package).resolve()
    request = json.loads((out / 'request.json').read_text())
    config = validate(request['recipe'], request['content'], request['style'])
    if config['recipe'] in composite.COMPOSITE or config['recipe'] in craft.CRAFT:
        raise ValueError('designed and compositing recipes need their own native evidence; no recovery observation')
    target = out / 'inspect.jsx'
    if (out / 'ae-inspection.json').exists() or (out / 'ae-inspection.json').is_symlink():
        raise ValueError('inspection report already exists; preserve it')
    with target.open('x', encoding='utf-8') as stream:
        stream.write(inspection_jsx(config, out))
    return target


def build(recipe, out, content=None, style=None, project=None):
    config = validate(recipe, content, style)
    if recipe in composite.COMPOSITE and not project:
        raise ValueError('compositing recipes need --project: their media must live under the production root')
    out = Path(out).resolve()
    root = Path(project).resolve() if project else out.parent
    try:
        rel = out.relative_to(root)
    except ValueError:
        raise ValueError('output must be inside production root') from None
    if out.exists():
        raise ValueError('output directory already exists; choose a new version')
    if recipe in composite.COMPOSITE:
        return _build_composite(recipe, config, out, root, rel, content, style)
    out.mkdir(parents=True, exist_ok=False)
    designed = recipe in craft.CRAFT
    (out / 'build.jsx').write_text(craft.jsx(config, out) if designed else generate_jsx(config, out), encoding='utf-8')
    (out / 'request.json').write_text(json.dumps({'recipe': recipe, 'content': content or {}, 'style': style or {}}, indent=2) + '\n')
    package = {'schema': 'splice87/adobe-package/1', 'app': 'after-effects', 'script': 'build.jsx',
               'generator_version': 4 if designed else 3,
               'script_sha256': hashlib.sha256((out / 'build.jsx').read_bytes()).hexdigest(),
               'outputs': ['composition.aep', 'poster.png', 'ae-evidence.json', 'native-verification.json'],
               'evidence': 'ae-evidence.json', 'status': 'package-only'}
    (out / 'package.json').write_text(json.dumps(package, indent=2) + '\n')
    sidecar = {'kind': 'splice87/derived-asset', 'version': config['version'], 'app': 'after-effects',
               'editable_sources': [(rel / 'composition.aep').as_posix(), (rel / 'build.jsx').as_posix(),
                                    (rel / 'request.json').as_posix(), (rel / 'package.json').as_posix()],
               'inputs': [], 'outputs': [(rel / 'composition.mov').as_posix(), (rel / 'poster.png').as_posix()],
               'generator': 'adobe_ae.py ' + ('0.2' if designed else '0.1'), 'status': 'package-only', 'recipe': recipe}
    (out / 'composition.mov.splice87.json').write_text(json.dumps(sidecar, indent=2) + '\n')
    return out


def _build_composite(recipe, config, out, root, rel, content, style):
    """Media recipes need an explicit production root: every input is resolved, bounded and bound there."""
    if out == root:
        raise ValueError('output must be a subdirectory of the production root')
    for m in config['media']:  # refuse before creating anything
        composite.inside(root, m['path'], m['role'])
    out.mkdir(parents=True, exist_ok=False)
    try:
        media = composite.prepare_media(config, out, root)
        manifest = {'schema': 'splice87/adobe-package/1', 'app': 'after-effects', 'script': 'build.jsx',
                    'generator_version': composite.GENERATOR, 'root_relative': rel.as_posix(), 'media': media}
        source = package_source(config, out, manifest)
        (out / 'build.jsx').write_text(source, encoding='utf-8')
        (out / 'request.json').write_text(json.dumps({'recipe': recipe, 'content': content or {}, 'style': style or {}}, indent=2) + '\n')
        manifest.update({'script_sha256': hashlib.sha256(source.encode('utf-8')).hexdigest(),
                         'outputs': ['composition.aep', 'poster.png', 'ae-evidence.json', 'native-verification.json'],
                         'evidence': 'ae-evidence.json', 'status': 'package-only'})
        (out / 'package.json').write_text(json.dumps(manifest, indent=2) + '\n')
        sidecar = {'kind': 'splice87/derived-asset', 'version': config['version'], 'app': 'after-effects',
                   'editable_sources': [(rel / n).as_posix() for n in ('composition.aep', 'build.jsx', 'request.json', 'package.json')],
                   'inputs': [m['source'] for m in media] + [(rel / m['copy']).as_posix() for m in media if m['copy']],
                   'outputs': [(rel / 'composition.mov').as_posix(), (rel / 'poster.png').as_posix()],
                   'generator': 'adobe_ae.py 0.3 (compositing)', 'status': 'package-only', 'recipe': recipe}
        (out / 'composition.mov.splice87.json').write_text(json.dumps(sidecar, indent=2) + '\n')
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)  # a half-built package must not look like a version
        raise
    return out


def wait_for_native_files(output, timeout=30, poll=.1):
    """Wait for asynchronous native saves, never retry or drive an application.

    This is only a live-dispatch callback aid. Offline verification never waits.
    Require all expected files nonempty with unchanged size/mtime over two polls.
    """
    from adobe_common import AdobeError
    number(timeout, 'native file timeout', .001, 60)
    number(poll, 'native file poll interval', .001, 1)
    out = Path(output)
    deadline = time.monotonic() + timeout
    previous = None
    names = ('composition.aep', 'poster.png', 'ae-evidence.json')
    while True:
        if (out / 'ae-error.json').exists():
            raise AdobeError('Native script reported an error; inspect ae-error.json without replaying')
        current = {}
        for name in names:
            path = out / name
            if path.is_symlink():
                raise AdobeError('Native output must not be a symlink: ' + name)
            try:
                stat = path.stat()
                if path.is_file() and stat.st_size > 0:
                    current[name] = (stat.st_size, stat.st_mtime_ns)
            except FileNotFoundError:
                pass
        if len(current) == len(names) and current == previous:
            return current
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AdobeError('Native file visibility timed out; result uncertain, inspect outputs and keep lease; never replay')
        previous = current
        time.sleep(min(poll, remaining))


def run_package(package):
    from adobe_common import AdobeError, run_script
    out = Path(package).resolve()
    try:
        request = json.loads((out / 'request.json').read_text())
        if set(request) != {'recipe', 'content', 'style'}:
            raise ValueError('invalid recipe request')
        config = validate(request['recipe'], request['content'], request['style'])
        manifest = json.loads((out / 'package.json').read_text())
        expected = package_source(config, out, manifest).encode('utf-8')
        if (out / 'build.jsx').is_symlink() or (out / 'build.jsx').read_bytes() != expected:
            raise ValueError('generated script differs from validated recipe; build a fresh package')
        manifest = json.loads((out / 'package.json').read_text())
        if manifest.get('schema') != 'splice87/adobe-package/1' or manifest.get('script_sha256') != hashlib.sha256(expected).hexdigest() or manifest.get('app') != 'after-effects':
            raise ValueError('package manifest mismatch')
        for name in ('composition.aep', 'poster.png', 'composition.mov', 'ae-evidence.json', 'ae-error.json', 'native-verification.json'):
            if (out / name).exists() or (out / name).is_symlink():
                raise ValueError('output already exists: ' + name)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise AdobeError('Invalid AE package: ' + str(exc)) from exc
    verified = {}

    def readback():
        from adobe_common import atomic_json, diagnose, native_status, try_seal
        wait_for_native_files(out)
        verified.update(verify_native(out, config))
        try_seal(out, 'after-effects', hashlib.sha256(expected).hexdigest(), list(AE_SEALED))
        atomic_json(out / 'native-verification.json', {
            'schema': 1, 'app': 'after-effects',
            'status': native_status(out, 'after-effects', hashlib.sha256(expected).hexdigest(), AE_SEALED),
            'project_sha256': hashlib.sha256((out / 'composition.aep').read_bytes()).hexdigest(),
            'script_sha256': hashlib.sha256(expected).hexdigest(),
            'config': config, 'evidence': verified,
            'seal_problem': diagnose(out, 'after-effects', hashlib.sha256(expected).hexdigest(), AE_SEALED)})

    def pre_dispatch():
        if (out / 'build.jsx').is_symlink() or (out / 'build.jsx').read_bytes() != expected:
            raise AdobeError('Generated script changed after validation; refused before dispatch')

    result = run_script('after-effects', out / 'build.jsx', out, verify=readback, pre_dispatch=pre_dispatch)
    return {'status': 'native-created', 'rendered': False, 'evidence': verified, 'transport': result}


def expected_shape(config):
    """(layers, title position keys, title opacity keys) the native project must have."""
    if config['recipe'] in composite.COMPOSITE:
        return composite.expected_layers(config), None, None
    if config['recipe'] in craft.CRAFT:
        return craft.expected(config)
    layers = len(config['points']) + 3 if config['recipe'] == 'route_map' else (3 if config['recipe'] == 'parallax' else 2)
    keys = 4 if config['recipe'] in ('kinetic_type', 'lower_third') else 0
    return layers, keys, keys


def verify_native(out, config):
    """Called while transport still holds the app lease; output evidence is local."""
    from adobe_common import AdobeError
    out = Path(out)
    try:
        failure = None
        if (out / 'ae-error.json').exists():
            failure = json.loads((out / 'ae-error.json').read_text())
            if not (out / 'ae-inspection.json').is_file():
                raise ValueError('native stage ' + str(failure.get('stage')) + ': ' + str(failure.get('message')) + ' (line ' + str(failure.get('line')) + ')')
        primary = out / 'ae-evidence.json'
        observed = failure is not None or not primary.exists()
        evidence = json.loads((out / ('ae-inspection.json' if observed else 'ae-evidence.json')).read_text())
        if failure is not None:
            evidence['original_native_error'] = failure
            evidence['recovery_scope'] = 'subsequent exact current-project observation and independent output checks; original error preserved'
        if observed and (evidence.get('status') != 'observed' or evidence.get('project_matches') is not True or evidence.get('queue_output_matches') is not True or evidence.get('clean') is not True):
            raise ValueError('inspection does not establish exact native project and queue identity')
        layers, pos_keys, opa_keys = expected_shape(config)
        if evidence.get('status') != ('observed' if observed else 'native-created') or evidence.get('layers') != layers or evidence.get('queued') is not True:
            raise ValueError('native readback missing required values')
        for field in ('width', 'height', 'fps', 'duration'):
            actual = evidence.get(field)
            if isinstance(actual, bool) or not isinstance(actual, (int, float)) or not math.isfinite(actual) or abs(actual - config[field]) > (.002 if field == 'fps' else .0001):
                raise ValueError('native readback mismatches requested ' + field)
        if config['recipe'] in composite.COMPOSITE:
            if observed:
                raise ValueError('compositing recipes need their own native evidence, not a recovery observation')
            manifest = json.loads((out / 'package.json').read_text())
            composite.verify_evidence(evidence, config, manifest.get('media'))
        for field, expected_keys in (('title_position_keys', pos_keys), ('title_opacity_keys', opa_keys)):
            if expected_keys is not None and evidence.get(field) != expected_keys:
                raise ValueError('native animation key count mismatch: ' + field)
        if config['recipe'] in craft.CRAFT:
            if observed:
                raise ValueError('designed recipes need their own native evidence, not a recovery observation')
            craft.verify_craft(evidence, config)
        project = out / 'composition.aep'
        if project.is_symlink() or not project.is_file() or project.stat().st_size < 12:
            raise ValueError('native project missing or empty')
        png = out / 'poster.png'
        if png.is_symlink():
            raise ValueError('poster must not be a symlink')
        with png.open('rb') as f:
            header = f.read(33)
        if len(header) != 33 or header[:8] != b'\x89PNG\r\n\x1a\n' or header[8:16] != b'\x00\x00\x00\rIHDR':
            raise ValueError('invalid poster PNG header')
        if struct.unpack('>II', header[16:24]) != (config['width'], config['height']):
            raise ValueError('poster dimensions mismatch')
        if zlib.crc32(header[12:29]) & 0xffffffff != struct.unpack('>I', header[29:33])[0]:
            raise ValueError('poster IHDR checksum mismatch')
        return evidence
    except (ValueError, TypeError, OSError) as exc:
        raise AdobeError('Adobe returned but native verification failed: ' + str(exc)) from exc


def verify_package(package):
    """Verify already observed generated outputs offline; never touches app or leases."""
    from adobe_common import AdobeError, atomic_json
    out = Path(package).resolve()
    try:
        request = json.loads((out / 'request.json').read_text())
        if set(request) != {'recipe', 'content', 'style'}:
            raise ValueError('invalid recipe request')
        config = validate(request['recipe'], request['content'], request['style'])
        manifest = json.loads((out / 'package.json').read_text())
        expected = package_source(config, out, manifest).encode('utf-8')
        script = out / 'build.jsx'
        if script.is_symlink() or script.read_bytes() != expected:
            raise ValueError('generated source differs from typed recipe')
        manifest = json.loads((out / 'package.json').read_text())
        digest = hashlib.sha256(expected).hexdigest()
        if manifest.get('schema') != 'splice87/adobe-package/1' or manifest.get('app') != 'after-effects' or manifest.get('script_sha256') != digest:
            raise ValueError('package manifest mismatch')
        evidence = verify_native(out, config)
        from adobe_common import diagnose, native_status
        record = {'schema': 1, 'app': 'after-effects', 'status': native_status(out, 'after-effects', digest, AE_SEALED),
                  'project_sha256': hashlib.sha256((out / 'composition.aep').read_bytes()).hexdigest(),
                  'script_sha256': digest, 'config': config, 'evidence': evidence,
                  'seal_problem': diagnose(out, 'after-effects', digest, AE_SEALED),
                  'scope': 'saved native outputs and exact current-project observation; no render or reopen claim'}
        target = out / 'native-verification.json'
        if target.is_symlink():
            raise ValueError('verification record must not be a symlink')
        if target.exists():
            previous = json.loads(target.read_text())
            if any(previous.get(k) != record[k] for k in ('project_sha256', 'script_sha256', 'config')):
                raise ValueError('native source changed since its previous verification')
        atomic_json(target, record)
        return record
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise AdobeError('Native package verification failed: ' + str(exc)) from exc


def lifecycle_jsx(config, output, action, report_name):
    """Close/reopen only a clean saved synthetic project with exact native identity."""
    if action not in ('close', 'reopen'):
        raise ValueError('unsupported fixture lifecycle action')
    if not re.fullmatch(r'lifecycle-[0-9a-f]{32}\.json', report_name):
        raise ValueError('invalid lifecycle report name')
    layers, pos_keys, opa_keys = expected_shape(config)
    if config['recipe'] in composite.COMPOSITE:
        items = composite.expected_items(config)
    else:
        items = 3 if config['recipe'] == 'parallax_depth' else 1  # comp + Solids folder + sky solid
    c = dict(config, directory=str(Path(output).resolve()), action=action, report=report_name,
             expect_layers=layers, expect_pos_keys=pos_keys, expect_opa_keys=opa_keys,
             expect_title=pos_keys is not None, expect_items=items)
    return '(function(){var C=' + json.dumps(c, ensure_ascii=True) + ';' + r'''
var report=new File(C.directory+'/'+C.report);
if(report.exists)return;
function quote(s){var q=String.fromCharCode(34),b=String.fromCharCode(92),v=String(s),o=q;for(var j=0;j<v.length;j++){var n=v.charCodeAt(j),c=v.charAt(j);if(n===34||n===92)o+=b+c;else if(n<32)o+=b+'u'+('0000'+n.toString(16)).slice(-4);else o+=c;}return o+q;}
function write(v){report.encoding='UTF-8';if(report.open('w')){report.write(v);report.close();}}
var stage='guard-current-project';
try {
 var expected=new File(C.directory+'/composition.aep');
 function guard(){
  if(!app.project||!app.project.file||app.project.file.fsName!==expected.fsName)throw Error('Different current project; fixture lifecycle refused');
  if(typeof app.project.dirty!=='boolean'||app.project.dirty!==false)throw Error('Project dirty state is unknown or changed; fixture lifecycle refused');
  if(app.project.numItems!==C.expect_items)throw Error('Unexpected extra project items');
  var comp=null;for(var n=1;n<=app.project.numItems;n++){var it=app.project.item(n);if(it instanceof CompItem&&it.name==='SPLICE87_'+C.recipe){comp=it;}}
  if(!comp||comp.name!=='SPLICE87_'+C.recipe||comp.width!==C.width||comp.height!==C.height||Math.abs(comp.duration-C.duration)>.0001||Math.abs(comp.frameRate-C.fps)>.0001)throw Error('Fixture comp identity differs');
  if(comp.numLayers!==C.expect_layers)throw Error('Fixture layer count differs');
  if(C.expect_title){
  var title=comp.layer('Title / editable');
  if(!title)throw Error('Fixture title missing');
  var tr=title.property('ADBE Transform Group');
  if(tr.property('ADBE Position').numKeys!==C.expect_pos_keys||tr.property('ADBE Opacity').numKeys!==C.expect_opa_keys)throw Error('Fixture animation keys differ');
  }
  if(app.project.renderQueue.numItems!==1)throw Error('Unexpected render queue items');
  var q=app.project.renderQueue.item(1),f=q.outputModule(1).file;
  if(q.comp.id!==comp.id||!f||f.fsName!==new File(C.directory+'/composition.mov').fsName)throw Error('Fixture queue identity differs');
  return comp;
 }
 guard();
 stage='close-clean-fixture';
 if(app.project.close(CloseOptions.DO_NOT_SAVE_CHANGES)===false)throw Error('Fixture project refused close');
 if(app.project&&(app.project.file!==null||app.project.numItems!==0))throw Error('Another project remains after close');
 if(C.action==='reopen'){
  stage='reopen-same-fixture';app.open(expected);
  stage='validate-reopened-fixture';var comp=guard();
  write('{"status":"reopened","closed_first":true,"project_matches":true,"queue_output_matches":true,"clean":true,"recipe":'+quote(C.recipe)+',"layers":'+comp.numLayers+',"width":'+comp.width+',"height":'+comp.height+',"duration":'+comp.duration+',"fps":'+comp.frameRate+'}');
 }else{write('{"status":"closed","empty_project":true,"saved_changes":false}');}
}catch(e){write('{"status":"lifecycle-failed","stage":'+quote(stage)+',"line":'+(Number(e.line)||0)+',"message":'+quote(e.message)+'}');}
})();
'''


def fixture_lifecycle(package, action):
    """Root operator only: validated own-fixture lifecycle, never an arbitrary project."""
    from adobe_common import AdobeError, run_script
    import uuid
    out = Path(package).resolve()
    native = verify_package(out)  # fixed source, observed metadata and prior AEP SHA
    config = native['config']
    token = uuid.uuid4().hex
    report_name = 'lifecycle-' + token + '.json'
    script = out / ('lifecycle-' + token + '.jsx')
    with script.open('x', encoding='utf-8') as stream:
        stream.write(lifecycle_jsx(config, out, action, report_name))
    checked = {}

    def readback():
        try:
            if hashlib.sha256((out / 'composition.aep').read_bytes()).hexdigest() != native['project_sha256']:
                raise ValueError('fixture file changed during lifecycle')
            target = out / report_name
            if target.is_symlink():
                raise ValueError('lifecycle marker must not be a symlink')
            report = json.loads(target.read_text())
            if action == 'close':
                if report.get('status') != 'closed' or report.get('empty_project') is not True or report.get('saved_changes') is not False:
                    raise ValueError('clean fixture close not observed: ' + str(report))
            else:
                if report.get('status') != 'reopened' or any(report.get(k) is not True for k in ('closed_first', 'project_matches', 'queue_output_matches', 'clean')):
                    raise ValueError('exact fixture reopen not observed: ' + str(report))
                for key in ('width', 'height', 'duration', 'fps'):
                    value = report.get(key)
                    if type(value) not in (int, float) or not math.isfinite(value) or abs(value - config[key]) > .0001:
                        raise ValueError('reopened fixture settings mismatch: ' + key)
            checked.update(report)
        except (ValueError, OSError, TypeError) as exc:
            raise AdobeError('Fixture lifecycle uncertain: ' + str(exc)) from exc

    def pre_dispatch():
        if hashlib.sha256((out / 'composition.aep').read_bytes()).hexdigest() != native['project_sha256']:
            raise AdobeError('Fixture file changed before lifecycle dispatch; refused')

    run_script('after-effects', script, out, verify=readback, pre_dispatch=pre_dispatch, separate_receipt=True)
    return {'action': action, 'report': checked, 'report_file': report_name,
            'project_sha256': native['project_sha256'], 'scope': 'only the exact clean generated synthetic fixture'}



def main():
    p = argparse.ArgumentParser(description=__doc__)
    s = p.add_subparsers(dest='command', required=True)
    b = s.add_parser('build')
    b.add_argument('recipe', choices=RECIPES)
    b.add_argument('--out', required=True)
    b.add_argument('--project')
    b.add_argument('--content')
    b.add_argument('--style')
    r = s.add_parser('run', help='Execute generated package through the shared guarded Adobe transport')
    r.add_argument('--package', required=True)
    i = s.add_parser('inspect', help='Prepare fixed read-only inspection JSX; root runs manually under retained lease')
    i.add_argument('--package', required=True)
    v = s.add_parser('verify', help='Verify saved/observed generated outputs offline; no application or lease access')
    v.add_argument('--package', required=True)
    for action in ('close', 'reopen'):
        lifecycle = s.add_parser(action, help='Root-only lifecycle of the exact clean generated fixture')
        lifecycle.add_argument('--package', required=True)
    args = p.parse_args()
    try:
        if args.command == 'build':
            content = json.loads(Path(args.content).read_text()) if args.content else None
            style = json.loads(Path(args.style).read_text()) if args.style else None
            print(json.dumps({'status': 'package-only', 'directory': str(build(args.recipe, args.out, content, style, args.project))}))
        elif args.command in ('close', 'reopen'):
            print(json.dumps(fixture_lifecycle(args.package, args.command)))
        elif args.command == 'verify':
            print(json.dumps(verify_package(args.package)))
        elif args.command == 'inspect':
            print(json.dumps({'status': 'probe-only', 'script': str(prepare_inspection(args.package))}))
        else:
            print(json.dumps(run_package(args.package)))
    except (ValueError, OSError, RuntimeError) as exc:
        p.exit(2, str(exc) + '\n')


if __name__ == '__main__':
    main()
