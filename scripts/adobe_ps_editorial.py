#!/usr/bin/env python3
"""Editorial photo cover for Photoshop: one reusable layout system for covers, thumbnails and photo collages.

A typed spec and one photograph go in. A layered, editable PSD comes out: photograph on a layer mask, a clipped
tone-wash layer (blend mode, not baked in), the SPLICE87 bracket, a tracked label, a two-level headline with
an accent word, and a credit line. The source image is copied into the package and hashed; nothing is fetched.
Building a package never launches Adobe.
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
DEFAULT = {'width': 1280, 'height': 720, 'title': 'THE SAME CANAL', 'label': 'VENICE / THEN AND NOW',
           'credit': '', 'background': '15130F', 'ink': 'F1ECE1', 'accent': 'E0654A', 'wash_opacity': 35,
           'focus_x': 0.5, 'focus_y': 0.5, 'font': 'AvenirNextCondensed-DemiBold', 'font_text': 'AvenirNext-Medium',
           'font_label': 'AvenirNextCondensed-Medium', 'version': 'v01'}
SIZES = {(1280, 720), (1920, 1080), (1080, 1350), (1080, 1920), (1280, 1280)}


def validate(content):
    if not isinstance(content, dict) or set(content) - set(DEFAULT):
        raise ValueError('unsupported editorial cover fields')
    spec = dict(DEFAULT, **content)
    if (spec['width'], spec['height']) not in SIZES:
        raise ValueError('size must be one of ' + ', '.join('%dx%d' % s for s in sorted(SIZES)))
    for key in ('background', 'ink', 'accent'):
        if not isinstance(spec[key], str) or not re.fullmatch(r'[0-9A-Fa-f]{6}', spec[key]):
            raise ValueError(key + ' must be a six-digit RGB hex colour')
    for key, limit in (('title', 40), ('label', 40), ('credit', 160), ('font', 80), ('font_text', 80), ('font_label', 80)):
        value = spec[key]
        if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value) or (key != 'credit' and not value.strip()):
            raise ValueError(key + ' must be bounded text without control characters')
    if spec['title'] != ' '.join(spec['title'].split()):
        raise ValueError('title must use single spaces and no leading or trailing space')
    if not 2 <= len(spec['title'].split()) <= 5:
        raise ValueError('title needs 2-5 words: the last one becomes the accent word')
    for key, low, high in (('wash_opacity', 0, 100), ('focus_x', 0, 1), ('focus_y', 0, 1)):
        if isinstance(spec[key], bool) or not isinstance(spec[key], (int, float)) or not low <= spec[key] <= high:
            raise ValueError('%s must be %s..%s' % (key, low, high))
    if not re.fullmatch(r'v\d{2,4}', spec['version']):
        raise ValueError('version must be explicit, e.g. v01')
    return spec


def window(spec):
    """Top-left of the photograph window; the photograph must cover from here to the far corner."""
    w, h = spec['width'], spec['height']
    if h > w * 1.1:
        return 0, h * .46
    if abs(h - w) < 2:
        return 0, h * .38
    return w * .42, 0


def generate(spec, out, copied):
    data = dict(spec, out=str(Path(out).resolve()), input=str(Path(copied).resolve()))
    return '#target photoshop\n/* SPLICE87_PS_EDITORIAL */\n(function () {\nvar C = ' + json.dumps(data, ensure_ascii=True) + ';\n' + r'''
var psd=new File(C.out+'/cover.psd'), png=new File(C.out+'/cover.png'), report=new File(C.out+'/editorial-report.json');
if(psd.exists || png.exists || report.exists)throw Error('Output exists; use a fresh version');
var previousUnits=app.preferences.rulerUnits, previousDialogs=app.displayDialogs;
var doc=null, source=null, stage='initialise';
function colour(hex){var c=new SolidColor();c.rgb.hexValue=hex;return c;}
function polygon(name,pts,hex){
 var l=doc.artLayers.add();l.name=name;doc.selection.select(pts);doc.selection.fill(colour(hex));doc.selection.deselect();return l;
}
function type(name,value,font,x,y,size,hex,tracking){
 var l=doc.artLayers.add();l.kind=LayerKind.TEXT;l.name=name;var t=l.textItem;
 t.contents=value;t.font=font;t.size=UnitValue(size,'px');t.color=colour(hex);
 t.position=[UnitValue(x,'px'),UnitValue(y,'px')];
 if(tracking){try{t.tracking=tracking;}catch(e){}}return l;
}
try {
 app.preferences.rulerUnits=Units.PIXELS;app.displayDialogs=DialogModes.NO;
 var W=C.width,H=C.height,portrait=H>W*1.1,square=Math.abs(H-W)<2;
 var m=W*.075, px=portrait||square?0:W*.42;            // photo window left edge (landscape: right 58%)
 var py=portrait?H*.46:0, pw=W-px, ph=H-py;           // portrait/square: photo on the lower part
 if(square){py=H*.38;ph=H-py;}
 stage='create document';
 doc=app.documents.add(W,H,72,'SPLICE87 — Editorial Photo Cover',NewDocumentMode.RGB,DocumentFill.TRANSPARENT);
 stage='colour field';
 polygon('01 / Colour field',[[0,0],[W,0],[W,H],[0,H]],C.background);
 stage='photograph';
 source=app.open(new File(C.input));
 source.activeLayer.duplicate(doc,ElementPlacement.PLACEATBEGINNING);
 source.close(SaveOptions.DONOTSAVECHANGES);source=null;app.activeDocument=doc;
 var photo=doc.activeLayer;photo.name='02 / Photograph (editable, masked)';
 var b=photo.bounds,iw=b[2].as('px')-b[0].as('px'),ih=b[3].as('px')-b[1].as('px');
 if(iw<=0||ih<=0)throw Error('Photograph has empty visible bounds');
 var s=Math.max(pw/iw,ph/ih)*114; // percent: 14% overscan crops the scan's paper border
 photo.resize(s,s,AnchorPosition.TOPLEFT);b=photo.bounds;
 var fw=b[2].as('px')-b[0].as('px'),fh=b[3].as('px')-b[1].as('px');
 photo.translate(UnitValue(px-b[0].as('px')-(fw-pw)*C.focus_x,'px'),UnitValue(py-b[1].as('px')-(fh-ph)*C.focus_y,'px'));
 stage='photograph mask';
 doc.selection.select([[px,py],[W,py],[W,H],[px,H]]);
 var d=new ActionDescriptor(),r=new ActionReference();
 d.putClass(charIDToTypeID('Nw  '),charIDToTypeID('Chnl'));
 r.putEnumerated(charIDToTypeID('Chnl'),charIDToTypeID('Chnl'),charIDToTypeID('Msk '));
 d.putReference(charIDToTypeID('At  '),r);d.putEnumerated(charIDToTypeID('Usng'),charIDToTypeID('UsrM'),charIDToTypeID('RvlS'));
 executeAction(charIDToTypeID('Mk  '),d,DialogModes.NO);doc.selection.deselect();
 stage='tone wash (clipped, blend mode)';
 var wash=polygon('03 / Tone wash (clipped to photograph)',[[0,0],[W,0],[W,H],[0,H]],C.accent);
 wash.blendMode=BlendMode.SOFTLIGHT;wash.opacity=C.wash_opacity;wash.grouped=true;
 stage='bracket';
 var t=W*.02,bx=px-W*.03,by=H*.14,bw=W*.12,bh=H*.7;
 if(portrait||square){bx=m;by=py-H*.05;bw=W*.2;bh=H*.2;t=W*.018;}
 polygon('04 / Bracket mark',[[bx,by],[bx+bw,by],[bx+bw,by+t],[bx+t,by+t],[bx+t,by+bh-t],[bx+bw,by+bh-t],[bx+bw,by+bh],[bx,by+bh]],C.accent);
 stage='typography';
 var words=C.title.split(' '),hero=words.pop(),lead=words.join(' ');
 var lead_size=Math.min(W*(portrait?.085:.052),H*.11),hero_size=lead_size*2.15;
 var ty=portrait?H*.12:(square?H*.12:H*.40);
 type('05 / Label (tracked caps)',C.label,C.font_label,m,ty-lead_size*1.25,Math.min(W*.0185,H*.03),C.accent,160);
 type('06 / Headline lead (editable type)',lead,C.font,m,ty,lead_size,C.ink,20);
 type('07 / Headline accent word (editable type)',hero,C.font,m,ty+hero_size*.92,hero_size,C.accent,0);
 if(C.credit)type('08 / Credit line',C.credit,C.font_text,m,H-m*.55,Math.min(W*.0125,H*.022),C.ink,40);
 stage='save PSD';var count=doc.layers.length;
 var options=new PhotoshopSaveOptions();options.layers=true;options.embedColorProfile=true;
 doc.saveAs(psd,options,true,Extension.LOWERCASE);
 stage='save PNG';doc.saveAs(png,new PNGSaveOptions(),true,Extension.LOWERCASE);
 doc.close(SaveOptions.DONOTSAVECHANGES);doc=null;
 stage='reopen PSD';doc=app.open(psd);
 if(doc.layers.length!==count||doc.width.as('px')!==W||doc.height.as('px')!==H)throw Error('PSD reopen mismatch');
 var hasMask=false,clipped=false,textLayers=0,blend='',pb=null;
 for(var i=0;i<doc.layers.length;i++){var ly=doc.layers[i];
  if(ly.kind===LayerKind.TEXT)textLayers++;
  if(ly.name.indexOf('02 /')===0){doc.activeLayer=ly;var ref=new ActionReference();
   ref.putProperty(charIDToTypeID('Prpr'),stringIDToTypeID('hasUserMask'));
   ref.putEnumerated(charIDToTypeID('Lyr '),charIDToTypeID('Ordn'),charIDToTypeID('Trgt'));
   hasMask=executeActionGet(ref).getBoolean(stringIDToTypeID('hasUserMask'));
   var q=ly.bounds;pb=[q[0].as('px'),q[1].as('px'),q[2].as('px'),q[3].as('px')];}
  if(ly.name.indexOf('03 /')===0){clipped=ly.grouped===true;blend=String(ly.blendMode);}}
 if(!hasMask||!clipped)throw Error('Saved mask or clipped wash missing after reopen');
 stage='write report';report.encoding='UTF8';if(!report.open('w'))throw Error('Cannot write report');
 report.write('{"status":"saved","layers":'+count+',"text_layers":'+textLayers+',"width":'+W+',"height":'+H+',"photo_mask":'+hasMask+',"wash_clipped":'+clipped+',"wash_blend":"'+blend+'","photo_bounds":['+pb.join(",")+'],"reopened":true}');report.close();
 doc.close(SaveOptions.DONOTSAVECHANGES);doc=null;
} catch(error){
 try{var failure=new File(C.out+'/editorial-error.txt');if(!failure.exists && failure.open('w')){
  failure.write('stage='+stage+'\nline='+error.line+'\nmessage='+error.message);failure.close();}}catch(ignored){}
 // Close the document this failed build created, without saving: a failure leaves no state in Photoshop.
 if(doc!==null){try{doc.close(SaveOptions.DONOTSAVECHANGES);}catch(ignored){}doc=null;}
 throw error;
} finally {
 if(source!==null)try{source.close(SaveOptions.DONOTSAVECHANGES);}catch(ignored){}
 app.preferences.rulerUnits=previousUnits;app.displayDialogs=previousDialogs;
}
})();
'''


def build(source, out, project, content=None):
    project, source, out = Path(project).resolve(), Path(source).resolve(), Path(out).resolve()
    spec = validate(content or {})
    source_rel = cover.relative(source, project)
    cover.relative(out, project)
    width, height, kind = image_dimensions(source)
    source_hash = digest(source)
    out.mkdir(parents=True, exist_ok=False)
    copied = out / ('input.' + kind)
    shutil.copyfile(source, copied)
    if digest(copied) != source_hash:
        raise ValueError('input changed while copying')
    jsx = generate(spec, out, copied)
    (out / 'build.jsx').write_text(jsx)
    package = {'schema': 'splice87/ps-editorial/1', 'app': 'photoshop', 'content': spec, 'input': source_rel,
               'copy': copied.name, 'input_sha256': source_hash, 'input_dimensions': [width, height],
               'script_sha256': hashlib.sha256(jsx.encode()).hexdigest()}
    (out / 'package.json').write_text(json.dumps(package, indent=2) + '\n')
    return package


def load(out, project):
    out, project = Path(out).resolve(), Path(project).resolve()
    cover.relative(out, project)
    p = json.loads((out / 'package.json').read_text())
    fields = {'schema', 'app', 'content', 'input', 'copy', 'input_sha256', 'input_dimensions', 'script_sha256'}
    if not isinstance(p, dict) or set(p) != fields or p['schema'] != 'splice87/ps-editorial/1' or p['app'] != 'photoshop':
        raise ValueError('unsupported editorial package')
    if p['copy'] not in ('input.png', 'input.jpg') or not isinstance(p['input'], str) or Path(p['input']).is_absolute():
        raise ValueError('invalid input reference')
    spec = validate(p['content'])
    if spec != p['content']:
        raise ValueError('package must contain complete validated content')
    copied = (out / p['copy']).resolve()
    if copied.parent != out or copied.is_symlink() or digest(copied) != p['input_sha256']:
        raise ValueError('input copy changed')
    dims = image_dimensions(copied)
    if list(dims[:2]) != p['input_dimensions']:
        raise ValueError('input dimensions mismatch')
    expected = generate(spec, out, copied)
    if (out / 'build.jsx').read_text() != expected or hashlib.sha256(expected.encode()).hexdigest() != p['script_sha256']:
        raise ValueError('generated script changed')
    return p


SEALED = ('cover.psd', 'cover.png', 'editorial-report.json')   # files a leased run seals; native-verified needs them


def verify(out, project):
    from adobe_common import diagnose, native_status, try_seal
    out, project = Path(out).resolve(), Path(project).resolve()
    p = load(out, project)
    report = json.loads((out / 'editorial-report.json').read_text())
    w, h = p['content']['width'], p['content']['height']
    expected_text = 4 if p['content']['credit'] else 3
    if (report.get('status') != 'saved' or report.get('reopened') is not True or report.get('photo_mask') is not True
            or report.get('wash_clipped') is not True or report.get('text_layers') != expected_text
            or (report.get('width'), report.get('height')) != (w, h) or report.get('layers') != expected_text + 5):  # + transparent base layer
        raise ValueError('Photoshop report does not match the editorial recipe: ' + json.dumps(report))
    px, py = window(p['content'])
    bounds = report.get('photo_bounds')
    if (not isinstance(bounds, list) or len(bounds) != 4 or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in bounds)
            or bounds[0] > px + 1 or bounds[1] > py + 1 or bounds[2] < w - 1 or bounds[3] < h - 1):
        raise ValueError('photograph does not cover its window (not scaled to fit): ' + str(bounds))
    with (out / 'cover.psd').open('rb') as f:
        head = f.read(26)
    if len(head) != 26 or head[:6] != b'8BPS\0\1' or struct.unpack('>II', head[14:22]) != (h, w):
        raise ValueError('PSD signature/dimensions mismatch')
    if image_dimensions(out / 'cover.png')[:2] != (w, h):
        raise ValueError('PNG dimensions mismatch')
    try_seal(out, 'photoshop', p['script_sha256'], list(SEALED))   # only inside the leased run
    sidecar = {'kind': 'splice87/derived-asset', 'version': p['content']['version'], 'app': 'photoshop',
               'editable_sources': [cover.relative(out / name, project) for name in ('cover.psd', 'build.jsx', 'package.json')],
               'inputs': [p['input'], cover.relative(out / p['copy'], project)],
               'outputs': [cover.relative(out / 'cover.png', project)], 'generator': 'adobe_ps_editorial.py ' + VERSION,
               'verification': 'app PSD reopen with layer-mask, clipped wash and text-layer readback; header checks'}
    for name in ('cover.png.splice87.json', 'native-verification.json'):
        if (out / name).is_symlink():
            raise ValueError(name + ' must not be a symlink')
    (out / 'cover.png.splice87.json').write_text(json.dumps(sidecar, indent=2) + '\n')
    (out / 'native-verification.json').write_text(json.dumps({'schema': 1, 'app': 'photoshop', 'status': native_status(out, 'photoshop', p['script_sha256'], SEALED),
        'psd_sha256': digest(out / 'cover.psd'), 'script_sha256': p['script_sha256'], 'report': report,
        'seal_problem': diagnose(out, 'photoshop', p['script_sha256'], SEALED)}, indent=2) + '\n')
    return sidecar


def run(out, project):
    from adobe_common import run_script
    out, project = Path(out).resolve(), Path(project).resolve()
    p = load(out, project)
    cover.relative(project / p['input'], project)  # the recorded original must stay inside the root
    if digest(project / p['input']) != p['input_sha256']:
        raise ValueError('original input changed since preparation')
    results = []
    run_script('photoshop', out / 'build.jsx', out, verify=lambda: results.append(verify(out, project)))
    return results[0]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='command', required=True)
    for command in ('build', 'run', 'verify'):
        p = subs.add_parser(command)
        p.add_argument('--out', required=True, type=Path)
        p.add_argument('--project', required=True, type=Path)
        if command == 'build':
            p.add_argument('--input', required=True, type=Path)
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
