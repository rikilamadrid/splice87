#!/usr/bin/env python3
"""Smart-object photo layouts for Photoshop: thumbnails and covers whose photographs stay replaceable.

One to three photographs are placed as embedded Smart Objects (the Place event, `Plc `), scaled to cover their
frame in a fixed template and cropped by a layer mask, never by deleting pixels. Treatments stay
non-destructive and per photograph:
  duotone   a Gradient Map adjustment layer (ink to paper) clipped to the photograph
  halftone  a Color Halftone Smart Filter on the Smart Object plus the clipped two-ink Gradient Map
  levels    a Levels adjustment layer clipped to the photograph
  none
Type is editable (label, headline, optional credit). Templates: thumbnail 1280x720, portrait 1080x1350,
story 1080x1920. Photographs are copied into the package and hashed. Building never launches Adobe.
"""
import argparse
import hashlib
import json
import re
import shutil
import struct
from pathlib import Path

import adobe_ps as cover
from adobe_ps_collage import digest, image_dimensions

VERSION = '0.1'
TEMPLATES = {
    'thumbnail': (1280, 720, {1: [[.38, 0, 1, 1]], 2: [[.38, 0, .69, 1], [.69, 0, 1, 1]],
                               3: [[.38, 0, 1, .5], [.38, .5, .69, 1], [.69, .5, 1, 1]]}, [.06, .30, .34]),
    'portrait': (1080, 1350, {1: [[0, .36, 1, 1]], 2: [[0, .36, .5, 1], [.5, .36, 1, 1]],
                               3: [[0, .36, 1, .68], [0, .68, .5, 1], [.5, .68, 1, 1]]}, [.075, .1, .85]),
    'story': (1080, 1920, {1: [[0, .4, 1, 1]], 2: [[0, .4, 1, .7], [0, .7, 1, 1]],
                            3: [[0, .4, 1, .6], [0, .6, 1, .8], [0, .8, 1, 1]]}, [.075, .12, .85]),
}
TREATMENTS = ('none', 'duotone', 'halftone', 'levels')
DEFAULT = {'template': 'thumbnail', 'photos': None, 'title': 'ON THE ROAD', 'label': 'SPLICE87 / FILM',
           'credit': '', 'background': '15130F', 'ink': '1E2A44', 'paper': 'EDE6D6', 'accent': 'E0654A',
           'type_colour': 'F1ECE1', 'levels': [12, 240, 1.0], 'halftone_radius': 8,
           'font': 'AvenirNextCondensed-DemiBold', 'font_text': 'AvenirNext-Medium', 'version': 'v01'}


def _hex(v, name):
    if not isinstance(v, str) or not re.fullmatch(r'[0-9A-Fa-f]{6}', v):
        raise ValueError(name + ' must be a six-digit RGB hex colour')
    return v.upper()


def validate(content):
    """`photos` arrive as [{treatment, focus_x, focus_y}] (paths are build arguments, not content)."""
    if not isinstance(content, dict) or set(content) - set(DEFAULT):
        raise ValueError('supported layout fields: ' + ', '.join(sorted(DEFAULT)))
    spec = dict(DEFAULT, **content)
    if spec['template'] not in TEMPLATES:
        raise ValueError('template must be one of ' + ', '.join(TEMPLATES))
    photos = spec['photos'] if spec['photos'] is not None else [{}]
    if not isinstance(photos, list) or not 1 <= len(photos) <= 3:
        raise ValueError('photos must describe 1..3 photographs')
    clean = []
    for i, p in enumerate(photos):
        if not isinstance(p, dict) or set(p) - {'treatment', 'focus_x', 'focus_y'}:
            raise ValueError('each photo is {treatment, focus_x, focus_y}')
        t = p.get('treatment', 'none')
        if t not in TREATMENTS:
            raise ValueError('treatment must be one of ' + ', '.join(TREATMENTS))
        fx, fy = p.get('focus_x', .5), p.get('focus_y', .5)
        for v in (fx, fy):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
                raise ValueError('focus must be 0..1')
        clean.append({'treatment': t, 'focus_x': fx, 'focus_y': fy})
    spec['photos'] = clean
    for key in ('background', 'ink', 'paper', 'accent', 'type_colour'):
        spec[key] = _hex(spec[key], key)
    for key, limit in (('title', 40), ('label', 40), ('credit', 120), ('font', 80), ('font_text', 80)):
        v = spec[key]
        if not isinstance(v, str) or len(v) > limit or any(ord(c) < 32 for c in v) or (key != 'credit' and not v.strip()):
            raise ValueError(key + ' must be bounded text without control characters')
    if spec['title'] != ' '.join(spec['title'].split()) or not 1 <= len(spec['title'].split()) <= 5:
        raise ValueError('title needs 1-5 words, single spaces')
    lv = spec['levels']
    if (not isinstance(lv, list) or len(lv) != 3 or any(isinstance(v, bool) for v in lv) or type(lv[0]) is not int
            or type(lv[1]) is not int or not 0 <= lv[0] < lv[1] - 1 <= 254 or not isinstance(lv[2], (int, float)) or not .1 <= lv[2] <= 9.99):
        raise ValueError('levels must be [black 0..253, white above black+1 ..255, gamma 0.1..9.99]')
    r = spec['halftone_radius']
    if type(r) is not int or not 4 <= r <= 127:
        raise ValueError('halftone_radius must be an integer 4..127 pixels')
    if not isinstance(spec['version'], str) or not re.fullmatch(r'v\d{2,4}', spec['version']):
        raise ValueError('version must be explicit, e.g. v01')
    return spec


def frames(spec):
    w, h, table, _ = TEMPLATES[spec['template']]
    return [[round(x0 * w, 2), round(y0 * h, 2), round(x1 * w, 2), round(y1 * h, 2)] for x0, y0, x1, y1 in table[len(spec['photos'])]]


def expected(spec):
    """Layers after reopen: transparent base, colour field, photos, adjustments, rule, label, headline (+ credit)."""
    adjustments = sum(1 for p in spec['photos'] if p['treatment'] != 'none')
    text = 3 if spec['credit'] else 2
    return {'layers': 2 + len(spec['photos']) + adjustments + 1 + text, 'smart_objects': len(spec['photos']),
            'clipped': adjustments, 'smart_filters': [1 if p['treatment'] == 'halftone' else 0 for p in spec['photos']],
            'text_layers': text}


def generate(spec, out, copies):
    w, h, _, text = TEMPLATES[spec['template']]
    data = dict(spec, out=str(Path(out).resolve()), inputs=[str(Path(c).resolve()) for c in copies],
                width=w, height=h, frames=frames(spec), text_box=text)
    return ('#target photoshop\n/* SPLICE87_PS_SMART_LAYOUT */\n(function () {\nvar C = '
            + json.dumps(data, ensure_ascii=True, sort_keys=True) + ';\n' + BODY)


BODY = r'''
var psd=new File(C.out+'/layout.psd'), png=new File(C.out+'/layout.png'), report=new File(C.out+'/layout-report.json');
if(psd.exists || png.exists || report.exists)throw Error('Output exists; use a fresh version');
var previousUnits=app.preferences.rulerUnits, previousDialogs=app.displayDialogs;
var doc=null, stage='initialise';
function c2t(s){return charIDToTypeID(s);} function s2t(s){return stringIDToTypeID(s);}
function colour(hex){var c=new SolidColor();c.rgb.hexValue=hex;return c;}
function rgb(hex){return [parseInt(hex.substr(0,2),16),parseInt(hex.substr(2,2),16),parseInt(hex.substr(4,2),16)];}
function unclip(l){if(l.grouped)l.grouped=false;return l;} // a layer added above a clipped one would join its group
function polygon(name,pts,hex){var l=unclip(doc.artLayers.add());l.name=name;doc.selection.select(pts);doc.selection.fill(colour(hex));doc.selection.deselect();return l;}
function type(name,value,font,x,y,size,hex,tracking){
 var l=unclip(doc.artLayers.add());l.kind=LayerKind.TEXT;l.name=name;var t=l.textItem;
 t.contents=value;t.font=font;t.size=UnitValue(size,'px');t.color=colour(hex);
 t.position=[UnitValue(x,'px'),UnitValue(y,'px')];if(tracking){try{t.tracking=tracking;}catch(e){}}return l;}
function placeEmbedded(path){ // the Place event ('Plc ') embeds; the placeEmbedded string event is refused by Photoshop 28
 var d=new ActionDescriptor();d.putPath(c2t('null'),new File(path));
 d.putEnumerated(c2t('FTcs'),c2t('QCSt'),c2t('Qcsa'));
 var o=new ActionDescriptor();o.putUnitDouble(c2t('Hrzn'),c2t('#Pxl'),0);o.putUnitDouble(c2t('Vrtc'),c2t('#Pxl'),0);
 d.putObject(c2t('Ofst'),c2t('Ofst'),o);executeAction(c2t('Plc '),d,DialogModes.NO);return doc.activeLayer;}
function maskTo(x0,y0,x1,y1){doc.selection.select([[x0,y0],[x1,y0],[x1,y1],[x0,y1]]);
 var d=new ActionDescriptor(),r=new ActionReference();d.putClass(c2t('Nw  '),c2t('Chnl'));
 r.putEnumerated(c2t('Chnl'),c2t('Chnl'),c2t('Msk '));d.putReference(c2t('At  '),r);
 d.putEnumerated(c2t('Usng'),c2t('UsrM'),c2t('RvlS'));executeAction(c2t('Mk  '),d,DialogModes.NO);doc.selection.deselect();}
function stop(hex,loc){var s=new ActionDescriptor(),c=new ActionDescriptor(),v=rgb(hex);
 c.putDouble(c2t('Rd  '),v[0]);c.putDouble(c2t('Grn '),v[1]);c.putDouble(c2t('Bl  '),v[2]);
 s.putObject(c2t('Clr '),c2t('RGBC'),c);s.putEnumerated(c2t('Type'),c2t('Clry'),c2t('UsrS'));
 s.putInteger(c2t('Lctn'),loc);s.putInteger(c2t('Mdpn'),50);return s;}
function clippedAdjustment(name,kind,body){ // kind: GdMp or Lvls; Grup=true clips it to the layer below
 var d=new ActionDescriptor(),r=new ActionReference();r.putClass(c2t('AdjL'));d.putReference(c2t('null'),r);
 var a=new ActionDescriptor();a.putString(c2t('Nm  '),name);a.putBoolean(c2t('Grup'),true);
 a.putObject(c2t('Type'),c2t(kind),body);d.putObject(c2t('Usng'),c2t('AdjL'),a);
 executeAction(c2t('Mk  '),d,DialogModes.NO);return doc.activeLayer;}
function gradientMap(name){
 var g=new ActionDescriptor(),cl=new ActionList(),tl=new ActionList(),gm=new ActionDescriptor();
 g.putString(c2t('Nm  '),'SPLICE87 two inks');g.putEnumerated(c2t('GrdF'),c2t('GrdF'),c2t('CstS'));g.putDouble(c2t('Intr'),4096);
 cl.putObject(c2t('Clrt'),stop(C.ink,0));cl.putObject(c2t('Clrt'),stop(C.paper,4096));g.putList(c2t('Clrs'),cl);
 for(var i=0;i<2;i++){var t=new ActionDescriptor();t.putUnitDouble(c2t('Opct'),c2t('#Prc'),100);t.putInteger(c2t('Lctn'),i*4096);t.putInteger(c2t('Mdpn'),50);tl.putObject(c2t('TrnS'),t);}
 g.putList(c2t('Trns'),tl);gm.putObject(c2t('Grad'),c2t('Grdn'),g);
 return clippedAdjustment(name,'GdMp',gm);}
function levels(name){
 var lv=new ActionDescriptor();lv.putEnumerated(s2t('presetKind'),s2t('presetKindType'),s2t('presetKindDefault'));
 var l=clippedAdjustment(name,'Lvls',lv);
 var d=new ActionDescriptor(),r=new ActionReference();r.putEnumerated(c2t('AdjL'),c2t('Ordn'),c2t('Trgt'));d.putReference(c2t('null'),r);
 var body=new ActionDescriptor(),list=new ActionList(),ch=new ActionDescriptor(),cr=new ActionReference(),inp=new ActionList();
 body.putEnumerated(s2t('presetKind'),s2t('presetKindType'),s2t('presetKindCustom'));
 cr.putEnumerated(c2t('Chnl'),c2t('Chnl'),c2t('Cmps'));ch.putReference(c2t('Chnl'),cr);
 inp.putInteger(C.levels[0]);inp.putInteger(C.levels[1]);ch.putList(c2t('Inpt'),inp);ch.putDouble(c2t('Gmm '),C.levels[2]);
 list.putObject(c2t('LvlA'),ch);body.putList(c2t('Adjs'),list);d.putObject(c2t('T   '),c2t('Lvls'),body);
 executeAction(c2t('setd'),d,DialogModes.NO);return l;}
function composite(){ // target the layer's pixels again: after maskTo() the new layer mask is the target channel
 var d=new ActionDescriptor(),r=new ActionReference();r.putEnumerated(c2t('Chnl'),c2t('Chnl'),c2t('RGB '));
 d.putReference(c2t('null'),r);executeAction(c2t('slct'),d,DialogModes.NO);}
function colorHalftone(){ // on a Smart Object this becomes a Smart Filter (re-editable, removable)
 composite(); // without this the filter is applied destructively to the frame mask (dots along the frame edge)
 var d=new ActionDescriptor();d.putInteger(c2t('Rds '),C.halftone_radius);
 d.putInteger(c2t('Ang1'),108);d.putInteger(c2t('Ang2'),162);d.putInteger(c2t('Ang3'),90);d.putInteger(c2t('Ang4'),45);
 executeAction(c2t('ClrH'),d,DialogModes.NO);}
function info(){var r=new ActionReference();r.putEnumerated(c2t('Lyr '),c2t('Ordn'),c2t('Trgt'));return executeActionGet(r);}
function smartFilters(){var d=info(),k=s2t('smartObject');if(!d.hasKey(k))return -1;var so=d.getObjectValue(k);
 return so.hasKey(s2t('filterFX'))?so.getList(s2t('filterFX')).count:0;}
try {
 app.preferences.rulerUnits=Units.PIXELS;app.displayDialogs=DialogModes.NO;
 var W=C.width,H=C.height;
 stage='create document';
 doc=app.documents.add(W,H,72,'SPLICE87 — Smart Layout',NewDocumentMode.RGB,DocumentFill.TRANSPARENT);
 polygon('01 / Colour field',[[0,0],[W,0],[W,H],[0,H]],C.background);
 for(var i=0;i<C.inputs.length;i++){
  var f=C.frames[i],p=C.photos[i],n=(i+2<10?'0':'')+(i+2);
  stage='place smart object '+(i+1);doc.activeLayer=doc.layers[0];
  var so=unclip(placeEmbedded(C.inputs[i]));so.name=n+' / Photo '+(i+1)+' (Smart Object — replace contents)';
  if(so.kind!==LayerKind.SMARTOBJECT)throw Error('Placed photograph is not a Smart Object');
  var b=so.bounds,iw=b[2].as('px')-b[0].as('px'),ih=b[3].as('px')-b[1].as('px'),fw=f[2]-f[0],fh=f[3]-f[1];
  var s=Math.max(fw/iw,fh/ih)*100;so.resize(s,s,AnchorPosition.TOPLEFT);b=so.bounds;
  var sw=b[2].as('px')-b[0].as('px'),sh=b[3].as('px')-b[1].as('px');
  so.translate(UnitValue(f[0]-b[0].as('px')-(sw-fw)*p.focus_x,'px'),UnitValue(f[1]-b[1].as('px')-(sh-fh)*p.focus_y,'px'));
  stage='frame mask '+(i+1);maskTo(f[0],f[1],f[2],f[3]);
  if(p.treatment==='halftone'){stage='halftone smart filter '+(i+1);colorHalftone();}
  if(p.treatment==='halftone'||p.treatment==='duotone'){stage='gradient map '+(i+1);gradientMap(n+'a / Two inks (clipped gradient map)');}
  if(p.treatment==='levels'){stage='levels '+(i+1);levels(n+'a / Levels (clipped)');}
 }
 stage='graphic rule and type';var tb=C.text_box,m=W*tb[0],ty=H*tb[1];
 var land=W>H,size=Math.min(W*(land?.055:.1),H*.11);
 polygon('90 / Accent rule',[[m,ty-size*1.9],[m+W*.08,ty-size*1.9],[m+W*.08,ty-size*1.9+Math.max(3,H*.006)],[m,ty-size*1.9+Math.max(3,H*.006)]],C.accent);
 type('91 / Label (editable type)',C.label,C.font_text,m,ty-size*1.2,Math.min(W*.018,H*.03),C.accent,120);
 type('92 / Headline (editable type)',C.title,C.font,m,ty+size*.2,size,C.type_colour,10);
 if(C.credit)type('93 / Credit (editable type)',C.credit,C.font_text,m,H-W*.04,Math.min(W*.012,H*.022),C.type_colour,40);
 stage='save PSD';var count=doc.layers.length;
 var options=new PhotoshopSaveOptions();options.layers=true;options.embedColorProfile=true;
 doc.saveAs(psd,options,true,Extension.LOWERCASE);
 stage='save PNG';doc.saveAs(png,new PNGSaveOptions(),true,Extension.LOWERCASE);
 doc.close(SaveOptions.DONOTSAVECHANGES);doc=null;
 stage='reopen PSD';doc=app.open(psd);
 if(doc.layers.length!==count||doc.width.as('px')!==W||doc.height.as('px')!==H)throw Error('PSD reopen mismatch');
 var sos=0,clipped=0,texts=0,masks=0,filters=[];
 for(var j=doc.layers.length-1;j>=0;j--){var ly=doc.layers[j];doc.activeLayer=ly;
  if(ly.kind===LayerKind.TEXT)texts++;
  if(ly.kind===LayerKind.SMARTOBJECT){sos++;filters.push(smartFilters());if(info().getBoolean(s2t('hasUserMask')))masks++;}
  if((ly.kind===LayerKind.GRADIENTMAP||ly.kind===LayerKind.LEVELS)&&ly.grouped===true)clipped++;}
 stage='write report';report.encoding='UTF8';if(!report.open('w'))throw Error('Cannot write report');
 report.write('{"status":"saved","reopened":true,"template":"'+C.template+'","layers":'+count+',"width":'+W+',"height":'+H+',"smart_objects":'+sos+',"masked_smart_objects":'+masks+',"clipped_adjustments":'+clipped+',"smart_filters":['+filters.join(',')+'],"text_layers":'+texts+'}');
 report.close();doc.close(SaveOptions.DONOTSAVECHANGES);doc=null;
} catch(error){
 try{var failure=new File(C.out+'/layout-error.txt');if(!failure.exists && failure.open('w')){
  failure.write('stage='+stage+'\nline='+error.line+'\nmessage='+error.message);failure.close();}}catch(ignored){}
 // Close the document this failed build created, without saving: a failure leaves no state in Photoshop.
 if(doc!==null){try{doc.close(SaveOptions.DONOTSAVECHANGES);}catch(ignored){}doc=null;}
 throw error;
} finally {
 app.preferences.rulerUnits=previousUnits;app.displayDialogs=previousDialogs;
}
})();
'''


def build(sources, out, project, content=None):
    project, out = Path(project).resolve(), Path(out).resolve()
    spec = validate(content or {})
    sources = [Path(s).resolve() for s in sources]
    if len(sources) != len(spec['photos']):
        raise ValueError('give one --input per photo in content.photos (default: one)')
    if not project.is_dir():
        raise ValueError('project root must exist')
    rels = [cover.relative(s, project) for s in sources]
    cover.relative(out, project)
    for s in sources:
        image_dimensions(s)
    out.mkdir(parents=True, exist_ok=False)
    try:
        inputs, copies = [], []
        for i, (s, rel) in enumerate(zip(sources, rels)):
            w, h, kind = image_dimensions(s)
            sha = digest(s)
            copied = out / ('photo_%02d.%s' % (i + 1, kind))
            shutil.copyfile(s, copied)
            if digest(copied) != sha:
                raise ValueError('input changed while copying')
            inputs.append({'source': rel, 'copy': copied.name, 'sha256': sha, 'dimensions': [w, h]})
            copies.append(copied)
        jsx = generate(spec, out, copies)
        (out / 'build.jsx').write_text(jsx)
        package = {'schema': 'splice87/ps-smart-layout/1', 'app': 'photoshop', 'content': spec, 'inputs': inputs,
                   'script_sha256': hashlib.sha256(jsx.encode()).hexdigest()}
        (out / 'package.json').write_text(json.dumps(package, indent=2) + '\n')
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    return package


def load(out, project):
    out, project = Path(out).resolve(), Path(project).resolve()
    cover.relative(out, project)
    p = json.loads((out / 'package.json').read_text())
    if not isinstance(p, dict) or set(p) != {'schema', 'app', 'content', 'inputs', 'script_sha256'} \
            or p['schema'] != 'splice87/ps-smart-layout/1' or p['app'] != 'photoshop':
        raise ValueError('unsupported smart layout package')
    spec = validate(p['content'])
    if spec != p['content']:
        raise ValueError('package must contain complete validated content')
    if not isinstance(p['inputs'], list) or len(p['inputs']) != len(spec['photos']):
        raise ValueError('package inputs do not match content.photos')
    copies = []
    for i, e in enumerate(p['inputs']):
        if not isinstance(e, dict) or e.get('copy') not in ('photo_%02d.png' % (i + 1), 'photo_%02d.jpg' % (i + 1)):
            raise ValueError('invalid input copy')
        if not isinstance(e.get('source'), str) or Path(e['source']).is_absolute():
            raise ValueError('inputs must be project-relative')
        cover.relative(project / e['source'], project)
        copied = out / e['copy']
        if copied.is_symlink() or copied.resolve().parent != out or digest(copied) != e.get('sha256'):
            raise ValueError('input copy changed')
        if list(image_dimensions(copied)[:2]) != e.get('dimensions'):
            raise ValueError('input dimensions mismatch')
        copies.append(copied)
    expected_jsx = generate(spec, out, copies)
    if (out / 'build.jsx').is_symlink() or (out / 'build.jsx').read_text() != expected_jsx \
            or hashlib.sha256(expected_jsx.encode()).hexdigest() != p['script_sha256']:
        raise ValueError('generated layout script changed')
    return p


SEALED = ('layout.psd', 'layout.png', 'layout-report.json')   # files a leased run seals; native-verified needs them


def verify(out, project):
    from adobe_common import diagnose, native_status, try_seal
    out, project = Path(out).resolve(), Path(project).resolve()
    p = load(out, project)
    spec = p['content']
    report = json.loads((out / 'layout-report.json').read_text())
    w, h = TEMPLATES[spec['template']][:2]
    want = expected(spec)
    if (report.get('status') != 'saved' or report.get('reopened') is not True or report.get('template') != spec['template']
            or (report.get('width'), report.get('height')) != (w, h) or report.get('layers') != want['layers']
            or report.get('smart_objects') != want['smart_objects'] or report.get('masked_smart_objects') != want['smart_objects']
            or report.get('clipped_adjustments') != want['clipped'] or report.get('text_layers') != want['text_layers']
            or report.get('smart_filters') != want['smart_filters']):
        raise ValueError('Photoshop report does not match the smart layout: ' + json.dumps(report))
    with (out / 'layout.psd').open('rb') as f:
        head = f.read(26)
    if len(head) != 26 or head[:6] != b'8BPS\0\1' or struct.unpack('>II', head[14:22]) != (h, w):
        raise ValueError('PSD signature/dimensions mismatch')
    if image_dimensions(out / 'layout.png')[:2] != (w, h):
        raise ValueError('PNG dimensions mismatch')
    for name in ('layout.png.splice87.json', 'native-verification.json'):
        if (out / name).is_symlink():
            raise ValueError(name + ' must not be a symlink')
    try_seal(out, 'photoshop', p['script_sha256'], list(SEALED))   # only inside the leased run
    sidecar = {'kind': 'splice87/derived-asset', 'version': spec['version'], 'app': 'photoshop',
               'editable_sources': [cover.relative(out / n, project) for n in ('layout.psd', 'build.jsx', 'package.json')],
               'inputs': [e['source'] for e in p['inputs']] + [cover.relative(out / e['copy'], project) for e in p['inputs']],
               'outputs': [cover.relative(out / 'layout.png', project)], 'generator': 'adobe_ps_layout.py ' + VERSION,
               'verification': 'app PSD reopen with Smart Object, mask, clipped adjustment, Smart Filter and text readback; '
                               'header checks; visual approval required'}
    (out / 'layout.png.splice87.json').write_text(json.dumps(sidecar, indent=2) + '\n')
    (out / 'native-verification.json').write_text(json.dumps({
        'schema': 1, 'app': 'photoshop', 'status': native_status(out, 'photoshop', p['script_sha256'], SEALED), 'recipe': 'smart_object_layout',
        'psd_sha256': digest(out / 'layout.psd'), 'script_sha256': p['script_sha256'], 'report': report,
        'seal_problem': diagnose(out, 'photoshop', p['script_sha256'], SEALED)}, indent=2) + '\n')
    return sidecar


def run(out, project):
    from adobe_common import run_script
    out, project = Path(out).resolve(), Path(project).resolve()
    p = load(out, project)
    for e in p['inputs']:
        original = project / e['source']
        cover.relative(original, project)
        if digest(original) != e['sha256']:
            raise ValueError('original input changed since preparation; build a fresh version')
    results = []
    run_script('photoshop', out / 'build.jsx', out, verify=lambda: results.append(verify(out, project)))
    return results[0]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subs = parser.add_subparsers(dest='command', required=True)
    for command in ('build', 'run', 'verify'):
        p = subs.add_parser(command)
        p.add_argument('--out', required=True, type=Path)
        p.add_argument('--project', required=True, type=Path)
        if command == 'build':
            p.add_argument('--input', required=True, type=Path, action='append', help='photograph; repeat in content.photos order')
            p.add_argument('--content', type=Path)
    a = parser.parse_args(argv)
    try:
        if a.command == 'build':
            result = build(a.input, a.out, a.project, json.loads(a.content.read_text()) if a.content else {})
        elif a.command == 'run':
            result = run(a.out, a.project)
        else:
            result = verify(a.out, a.project)
        print(json.dumps(result, indent=2))
    except (ValueError, OSError, KeyError, RuntimeError) as exc:
        parser.exit(1, str(exc) + '\n')


if __name__ == '__main__':
    main()
