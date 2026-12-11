#!/usr/bin/env python3
"""Subject isolation in Photoshop: the subject on an editable layer mask, plus a PNG cutout with alpha.

Two typed modes, one package shape:
  select_subject  Photoshop's own Select Subject (ActionDescriptor `autoCutout`), optional contract of the
                  selection, then a layer mask from the selection.
  external_mask   a mask produced elsewhere (an Apple Vision foreground mask: grey, or a cutout PNG with alpha)
                  pasted into the photograph's layer mask, so refinement stays non-destructive in Photoshop.
Feather is the mask's own Properties feather (non-destructive). Output: subject.psd (photograph + layer mask,
document at the photograph's exact size), subject.png (RGBA cutout at the same size: a registered cutout
for AE `registered_pair`). The photograph (and mask) are copied into the package and hashed; nothing else is
read. Building never launches Adobe; `run` is root-only under the Photoshop lease.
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
from adobe_ae_composite import png_has_alpha

VERSION = '0.1'
DEFAULT = {'mode': 'select_subject', 'feather': 0, 'contract': 0, 'version': 'v01'}


def validate(content):
    if not isinstance(content, dict) or set(content) - set(DEFAULT):
        raise ValueError('supported subject fields: ' + ', '.join(sorted(DEFAULT)))
    spec = dict(DEFAULT, **content)
    if spec['mode'] not in ('select_subject', 'external_mask'):
        raise ValueError('mode must be select_subject or external_mask')
    for key, high in (('feather', 250), ('contract', 100)):
        v = spec[key]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= high:
            raise ValueError(f'{key} must be 0..{high} pixels')
    if spec['mode'] == 'external_mask' and spec['contract']:
        raise ValueError('contract applies to Select Subject; choke an external mask where it is generated or in Photoshop')
    if not isinstance(spec['version'], str) or not re.fullmatch(r'v\d{2,4}', spec['version']):
        raise ValueError('version must be explicit, e.g. v01')
    return spec


def generate(spec, out, photo, mask=None, mask_alpha=False, dims=None):
    data = dict(spec, out=str(Path(out).resolve()), input=str(Path(photo).resolve()),
                mask=None if mask is None else str(Path(mask).resolve()), mask_alpha=bool(mask_alpha), dims=dims)
    return ('#target photoshop\n/* SPLICE87_PS_SUBJECT */\n(function () {\nvar C = '
            + json.dumps(data, ensure_ascii=True, sort_keys=True) + ';\n' + BODY)


BODY = r'''
var psd=new File(C.out+'/subject.psd'), png=new File(C.out+'/subject.png'), report=new File(C.out+'/subject-report.json');
if(psd.exists || png.exists || report.exists)throw Error('Output exists; use a fresh version');
var previousUnits=app.preferences.rulerUnits, previousDialogs=app.displayDialogs;
var doc=null, source=null, maskDoc=null, stage='initialise';
function c2t(s){return charIDToTypeID(s);} function s2t(s){return stringIDToTypeID(s);}
function colour(hex){var c=new SolidColor();c.rgb.hexValue=hex;return c;}
function target(){var r=new ActionReference();r.putEnumerated(c2t('Lyr '),c2t('Ordn'),c2t('Trgt'));return r;}
function makeMask(how){ // how: RvlS (reveal selection) or RvlA (reveal all)
 var d=new ActionDescriptor(),r=new ActionReference();
 d.putClass(c2t('Nw  '),c2t('Chnl'));r.putEnumerated(c2t('Chnl'),c2t('Chnl'),c2t('Msk '));
 d.putReference(c2t('At  '),r);d.putEnumerated(c2t('Usng'),c2t('UsrM'),c2t(how));
 executeAction(c2t('Mk  '),d,DialogModes.NO);
}
function selectChannel(id){var d=new ActionDescriptor(),r=new ActionReference();
 r.putEnumerated(c2t('Chnl'),c2t('Chnl'),c2t(id));d.putReference(c2t('null'),r);
 if(id==='Msk ')d.putBoolean(c2t('MkVs'),false);executeAction(c2t('slct'),d,DialogModes.NO);}
function loadSelection(id){ // id: Trsp (layer transparency) or Msk (layer mask)
 var d=new ActionDescriptor(),s=new ActionReference(),r=new ActionReference();
 s.putProperty(c2t('Chnl'),c2t('fsel'));d.putReference(c2t('null'),s);
 r.putEnumerated(c2t('Chnl'),c2t('Chnl'),c2t(id));d.putReference(c2t('T   '),r);
 executeAction(c2t('setd'),d,DialogModes.NO);}
function maskFeather(px){var d=new ActionDescriptor(),l=new ActionDescriptor();
 d.putReference(c2t('null'),target());l.putUnitDouble(s2t('userMaskFeather'),c2t('#Pxl'),px);
 d.putObject(c2t('T   '),c2t('Lyr '),l);executeAction(c2t('setd'),d,DialogModes.NO);}
function layerInfo(){var r=new ActionReference();r.putEnumerated(c2t('Lyr '),c2t('Ordn'),c2t('Trgt'));return executeActionGet(r);}
function bounds(sel){var b=sel.bounds;return [b[0].as('px'),b[1].as('px'),b[2].as('px'),b[3].as('px')];}
try {
 app.preferences.rulerUnits=Units.PIXELS;app.displayDialogs=DialogModes.NO;
 stage='open isolated photograph copy';source=app.open(new File(C.input));
 var W=source.width.as('px'),H=source.height.as('px');
 if(W!==C.dims[0]||H!==C.dims[1])throw Error('Photograph size differs from its header');
 stage='create document';
 doc=app.documents.add(W,H,source.resolution,'SPLICE87 — Subject',NewDocumentMode.RGB,DocumentFill.TRANSPARENT);
 app.activeDocument=source;source.activeLayer.duplicate(doc,ElementPlacement.PLACEATBEGINNING);
 source.close(SaveOptions.DONOTSAVECHANGES);source=null;app.activeDocument=doc;
 var photo=doc.activeLayer;photo.name='01 / Photograph (subject on layer mask)';
 var b=photo.bounds;if(b[0].as('px')<0||b[1].as('px')<0||b[2].as('px')>W||b[3].as('px')>H)throw Error('Photograph is not registered to the canvas');
 if(C.mode==='select_subject'){
  stage='select subject';
  var d=new ActionDescriptor();d.putBoolean(s2t('sampleAllLayers'),false);
  executeAction(s2t('autoCutout'),d,DialogModes.NO);
  try{bounds(doc.selection);}catch(empty){throw Error('Select Subject found no subject');}
  if(C.contract>0){stage='contract selection';doc.selection.contract(UnitValue(C.contract,'px'));}
  stage='mask from selection';makeMask('RvlS');doc.selection.deselect();
 } else {
  stage='open isolated mask copy';maskDoc=app.open(new File(C.mask));
  if(maskDoc.width.as('px')!==W||maskDoc.height.as('px')!==H)throw Error('Mask size differs from the photograph');
  if(C.mask_alpha){ // a cutout with alpha: its transparency becomes white-on-black
   stage='mask from cutout alpha';var cut=maskDoc.activeLayer;
   if(cut.isBackgroundLayer)throw Error('Cutout has no transparency');
   var bw=maskDoc.artLayers.add();bw.name='bw';maskDoc.selection.selectAll();maskDoc.selection.fill(colour('000000'));
   maskDoc.activeLayer=cut;loadSelection('Trsp');maskDoc.activeLayer=bw;maskDoc.selection.fill(colour('FFFFFF'));
   maskDoc.selection.deselect();
  }
  stage='copy mask';maskDoc.selection.selectAll();maskDoc.selection.copy(true);
  maskDoc.close(SaveOptions.DONOTSAVECHANGES);maskDoc=null;app.activeDocument=doc;
  stage='paste into layer mask';doc.activeLayer=photo;makeMask('RvlA');selectChannel('Msk ');
  doc.paste();doc.selection.deselect();selectChannel('RGB ');
 }
 if(C.feather>0){stage='mask feather (non-destructive)';maskFeather(C.feather);}
 stage='save PSD';var count=doc.layers.length;
 var options=new PhotoshopSaveOptions();options.layers=true;options.embedColorProfile=true;
 doc.saveAs(psd,options,true,Extension.LOWERCASE);
 stage='save PNG';var po=new PNGSaveOptions();po.interlaced=false;doc.saveAs(png,po,true,Extension.LOWERCASE);
 doc.close(SaveOptions.DONOTSAVECHANGES);doc=null;
 stage='reopen PSD';doc=app.open(psd);
 if(doc.layers.length!==count||doc.width.as('px')!==W||doc.height.as('px')!==H)throw Error('PSD reopen mismatch');
 var found=null;for(var i=0;i<doc.layers.length;i++)if(doc.layers[i].name.indexOf('01 /')===0)found=doc.layers[i];
 if(!found)throw Error('Photograph layer missing after reopen');
 doc.activeLayer=found;var info=layerInfo();
 var hasMask=info.getBoolean(s2t('hasUserMask'));
 var fk=s2t('userMaskFeather'),feather=0;
 if(info.hasKey(fk))feather=info.getType(fk)===DescValueType.UNITDOUBLE?info.getUnitDoubleValue(fk):info.getDouble(fk);
 stage='measure mask';loadSelection('Msk ');var sb=null;try{sb=bounds(doc.selection);}catch(none){sb=null;}
 doc.selection.deselect();
 stage='write report';report.encoding='UTF8';if(!report.open('w'))throw Error('Cannot write report');
 report.write('{"status":"saved","reopened":true,"mode":"'+C.mode+'","layers":'+count+',"width":'+W+',"height":'+H+',"has_mask":'+hasMask+',"mask_feather":'+feather+',"subject_bounds":'+(sb?'['+sb.join(',')+']':'null')+'}');
 report.close();doc.close(SaveOptions.DONOTSAVECHANGES);doc=null;
} catch(error){
 try{var failure=new File(C.out+'/subject-error.txt');if(!failure.exists && failure.open('w')){
  failure.write('stage='+stage+'\nline='+error.line+'\nmessage='+error.message);failure.close();}}catch(ignored){}
 // Close the document this failed build created, without saving: a failure leaves no state in Photoshop.
 if(doc!==null){try{doc.close(SaveOptions.DONOTSAVECHANGES);}catch(ignored){}doc=null;}
 throw error;
} finally {
 // Isolated input copies close here; the generated document is closed in the catch.
 if(source!==null)try{source.close(SaveOptions.DONOTSAVECHANGES);}catch(ignored){}
 if(maskDoc!==null)try{maskDoc.close(SaveOptions.DONOTSAVECHANGES);}catch(ignored){}
 app.preferences.rulerUnits=previousUnits;app.displayDialogs=previousDialogs;
}
})();
'''


def _copy(source, out, name):
    w, h, kind = image_dimensions(source)
    sha = digest(source)
    copied = out / (name + '.' + kind)
    shutil.copyfile(source, copied)
    if digest(copied) != sha:
        raise ValueError(name + ' changed while copying')
    return {'source': None, 'copy': copied.name, 'sha256': sha, 'dimensions': [w, h], 'alpha': kind == 'png' and png_has_alpha(copied)}


def build(photo, out, project, content=None, mask=None):
    project, photo, out = Path(project).resolve(), Path(photo).resolve(), Path(out).resolve()
    spec = validate(content or {})
    if not project.is_dir():
        raise ValueError('project root must exist')
    photo_rel = cover.relative(photo, project)
    cover.relative(out, project)
    if (mask is None) != (spec['mode'] == 'select_subject'):
        raise ValueError('external_mask needs --mask; select_subject takes none')
    mask_rel = None
    if mask is not None:
        mask = Path(mask).resolve()
        mask_rel = cover.relative(mask, project)
        if image_dimensions(mask)[:2] != image_dimensions(photo)[:2]:
            raise ValueError('mask and photograph must have identical pixel dimensions')
    image_dimensions(photo)
    out.mkdir(parents=True, exist_ok=False)
    try:
        inputs = {'photo': dict(_copy(photo, out, 'input'), source=photo_rel)}
        if mask is not None:
            inputs['mask'] = dict(_copy(mask, out, 'mask'), source=mask_rel)
        jsx = generate(spec, out, out / inputs['photo']['copy'], mask and out / inputs['mask']['copy'],
                       mask is not None and inputs['mask']['alpha'], inputs['photo']['dimensions'])
        (out / 'build.jsx').write_text(jsx)
        package = {'schema': 'splice87/ps-subject/1', 'app': 'photoshop', 'content': spec, 'inputs': inputs,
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
            or p['schema'] != 'splice87/ps-subject/1' or p['app'] != 'photoshop':
        raise ValueError('unsupported subject package')
    spec = validate(p['content'])
    if spec != p['content']:
        raise ValueError('package must contain complete validated content')
    inputs = p['inputs']
    roles = {'photo'} if spec['mode'] == 'select_subject' else {'photo', 'mask'}
    if not isinstance(inputs, dict) or set(inputs) != roles:
        raise ValueError('package inputs do not match its mode')
    for role, entry in inputs.items():
        stem = 'input' if role == 'photo' else 'mask'
        if not isinstance(entry, dict) or entry.get('copy') not in (stem + '.png', stem + '.jpg'):
            raise ValueError('invalid input copy for ' + role)
        if not isinstance(entry.get('source'), str) or Path(entry['source']).is_absolute():
            raise ValueError(role + ' must be project-relative')
        cover.relative(project / entry['source'], project)
        copied = (out / entry['copy'])
        if copied.is_symlink() or copied.resolve().parent != out or digest(copied) != entry.get('sha256'):
            raise ValueError(role + ' copy changed')
        if list(image_dimensions(copied)[:2]) != entry.get('dimensions'):
            raise ValueError(role + ' dimensions mismatch')
    mask = inputs.get('mask')
    expected = generate(spec, out, out / inputs['photo']['copy'], mask and out / mask['copy'],
                        bool(mask and mask['alpha']), inputs['photo']['dimensions'])
    if (out / 'build.jsx').is_symlink() or (out / 'build.jsx').read_text() != expected \
            or hashlib.sha256(expected.encode()).hexdigest() != p['script_sha256']:
        raise ValueError('generated subject script changed')
    return p


MIN_CLEAR = .002      # a real cutout leaves at least 0.2 % of the frame transparent ...
MIN_SOLID = .002      # ... and keeps at least 0.2 % of it visible (partly or fully opaque)


def alpha_profile(png, width=192):
    """(fraction of transparent pixels, fraction of visible pixels) of an RGBA PNG, sampled at reduced size.

    Transparent: alpha 8 or less. Visible: any alpha above 8, so glass, smoke and soft edges count as kept."""
    import shutil
    import subprocess
    if not shutil.which('ffmpeg'):
        raise ValueError('ffmpeg is needed to sample the cutout alpha; the subject cannot be verified without it')
    w, h = image_dimensions(png)[:2]
    sh = max(1, round(h * width / w))
    try:
        r = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', str(png), '-vf', 'scale=%d:%d:flags=area' % (width, sh),
                            '-f', 'rawvideo', '-pix_fmt', 'rgba', '-'], capture_output=True, timeout=60)
    except subprocess.TimeoutExpired as exc:
        raise ValueError('sampling the subject PNG timed out') from exc
    if r.returncode or len(r.stdout) != width * sh * 4:
        raise ValueError('could not decode the subject PNG to sample its alpha')
    alpha = r.stdout[3::4]
    n = len(alpha)
    return sum(1 for a in alpha if a <= 8) / n, sum(1 for a in alpha if a > 8) / n


SEALED = ('subject.psd', 'subject.png', 'subject-report.json')   # files a leased run seals; native-verified needs them


def verify(out, project):
    from adobe_common import diagnose, native_status, try_seal
    out, project = Path(out).resolve(), Path(project).resolve()
    p = load(out, project)
    report = json.loads((out / 'subject-report.json').read_text())
    w, h = p['inputs']['photo']['dimensions']
    spec = p['content']
    if (report.get('status') != 'saved' or report.get('reopened') is not True or report.get('has_mask') is not True
            or report.get('mode') != spec['mode'] or report.get('layers') != 2 or (report.get('width'), report.get('height')) != (w, h)):
        raise ValueError('Photoshop report does not match the subject recipe: ' + json.dumps(report))
    feather = report.get('mask_feather')
    if isinstance(feather, bool) or not isinstance(feather, (int, float)) or abs(feather - spec['feather']) > .01:
        raise ValueError('mask feather readback differs from the request')
    sb = report.get('subject_bounds')
    if (not isinstance(sb, list) or len(sb) != 4 or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in sb)
            or not (0 <= sb[0] < sb[2] <= w and 0 <= sb[1] < sb[3] <= h)):
        raise ValueError('the layer mask selects nothing: no subject isolated')
    with (out / 'subject.psd').open('rb') as f:
        head = f.read(26)
    if len(head) != 26 or head[:6] != b'8BPS\0\1' or struct.unpack('>II', head[14:22]) != (h, w):
        raise ValueError('PSD signature/dimensions mismatch')
    dims = image_dimensions(out / 'subject.png')
    if dims[:2] != (w, h) or dims[2] != 'png' or not png_has_alpha(out / 'subject.png'):
        raise ValueError('subject PNG must be RGBA at the photograph size')
    clear, solid = alpha_profile(out / 'subject.png')
    if clear < MIN_CLEAR:
        raise ValueError('nothing was isolated: only %.2f%% of the PNG is transparent (a select-all or an opaque export); '
                         'need at least %g%%' % (clear * 100, MIN_CLEAR * 100))
    if solid < MIN_SOLID:
        raise ValueError('the cutout keeps almost nothing: only %.2f%% of the PNG is opaque; need at least %g%%'
                         % (solid * 100, MIN_SOLID * 100))
    for name in ('subject.png.splice87.json', 'native-verification.json'):
        if (out / name).is_symlink():
            raise ValueError(name + ' must not be a symlink')
    coverage = (sb[2] - sb[0]) * (sb[3] - sb[1]) / (w * h)
    try_seal(out, 'photoshop', p['script_sha256'], list(SEALED))   # only inside the leased run
    sidecar = {'kind': 'splice87/derived-asset', 'version': spec['version'], 'app': 'photoshop',
               'editable_sources': [cover.relative(out / n, project) for n in ('subject.psd', 'build.jsx', 'package.json')],
               'inputs': [e['source'] for e in p['inputs'].values()] + [cover.relative(out / e['copy'], project) for e in p['inputs'].values()],
               'outputs': [cover.relative(out / 'subject.png', project)], 'generator': 'adobe_ps_subject.py ' + VERSION,
               'verification': 'app PSD reopen with layer-mask, feather and mask-bounds readback; RGBA PNG at source size; '
                               'cutout quality needs a person'}
    (out / 'subject.png.splice87.json').write_text(json.dumps(sidecar, indent=2) + '\n')
    (out / 'native-verification.json').write_text(json.dumps({
        'schema': 1, 'app': 'photoshop', 'status': native_status(out, 'photoshop', p['script_sha256'], SEALED), 'recipe': 'subject_isolate', 'mode': spec['mode'],
        'psd_sha256': digest(out / 'subject.psd'), 'png_sha256': digest(out / 'subject.png'),
        'script_sha256': p['script_sha256'], 'subject_bbox_fraction': round(coverage, 4), 'report': report,
        'seal_problem': diagnose(out, 'photoshop', p['script_sha256'], SEALED)}, indent=2) + '\n')
    return sidecar


def run(out, project):
    from adobe_common import run_script
    out, project = Path(out).resolve(), Path(project).resolve()
    p = load(out, project)
    for role, entry in p['inputs'].items():  # the recorded originals must be unchanged and inside the root
        original = project / entry['source']
        cover.relative(original, project)
        if digest(original) != entry['sha256']:
            raise ValueError(role + ' original changed since preparation; build a fresh version')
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
            p.add_argument('--input', required=True, type=Path, help='photograph (PNG/JPEG) under the production root')
            p.add_argument('--mask', type=Path, help='external_mask only: grey mask or alpha cutout PNG, same size')
            p.add_argument('--content', type=Path)
    a = parser.parse_args(argv)
    try:
        if a.command == 'build':
            result = build(a.input, a.out, a.project, json.loads(a.content.read_text()) if a.content else {}, a.mask)
        elif a.command == 'run':
            result = run(a.out, a.project)
        else:
            result = verify(a.out, a.project)
        print(json.dumps(result, indent=2))
    except (ValueError, OSError, KeyError, RuntimeError) as exc:
        parser.exit(1, str(exc) + '\n')


if __name__ == '__main__':
    main()
