#!/usr/bin/env python3
"""Typed, source-preserving Photoshop photographic collage with an optional layer mask."""
import argparse
import hashlib
import json
import re
from pathlib import Path
import shutil
import struct
import sys

import adobe_ps as cover

VERSION = "0.1"
MAX_INPUT_BYTES = 32 * 1024**2
DEFAULT = {"width": 1280, "height": 720, "title": "A DIFFERENT\nFRAME", "subtitle": "SPLICE87 / PHOTO STUDY",
           "background": "162C35", "ink": "F1E8D8", "accent": "ED6B42", "font": "Helvetica-Bold", "mask": True}


def digest(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def image_dimensions(path):
    """Bound input and inspect PNG/JPEG headers without installing an image decoder."""
    path = Path(path)
    if not path.is_file() or not 24 <= path.stat().st_size <= MAX_INPUT_BYTES:
        raise ValueError("input must be a nonempty PNG/JPEG no larger than 32 MiB")
    with path.open("rb") as handle:
        data = handle.read(MAX_INPUT_BYTES + 1)
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        width, height = struct.unpack(">II", data[16:24])
        kind = "png"
    elif data[:2] == b"\xff\xd8":
        position, dims = 2, None
        while position < len(data):
            if data[position] != 255:
                raise ValueError("invalid JPEG marker")
            while position < len(data) and data[position] == 255:
                position += 1
            if position >= len(data):
                break
            marker = data[position]
            position += 1
            if marker in (0xDA, 0xD9):
                break
            if marker in (0x01, *range(0xD0, 0xD8)):
                continue
            if position + 2 > len(data):
                break
            length = int.from_bytes(data[position:position + 2], "big")
            if length < 2 or position + length > len(data):
                raise ValueError("invalid JPEG segment")
            if marker in (0xC0, 0xC1, 0xC2):
                if length < 8:
                    raise ValueError("invalid JPEG dimensions")
                height, width = struct.unpack(">HH", data[position + 3:position + 7])
                dims = width, height
                break
            position += length
        if dims is None:
            raise ValueError("JPEG must use a supported baseline/progressive frame")
        width, height = dims
        kind = "jpg"
    else:
        raise ValueError("input must have a PNG or JPEG signature")
    if not 16 <= width <= 8192 or not 16 <= height <= 8192 or width * height > 40_000_000:
        raise ValueError("input dimensions must be 16..8192 and no more than 40 megapixels")
    return width, height, kind


def validate(content):
    if not isinstance(content, dict) or set(content) - set(DEFAULT):
        raise ValueError("unsupported collage content fields")
    spec = dict(DEFAULT, **content)
    if type(spec["mask"]) is not bool:
        raise ValueError("mask must be boolean")
    checked = cover.validate({k: v for k, v in spec.items() if k != "mask"})
    return dict(checked, mask=spec["mask"])


def generate(spec, out, copied):
    data = dict(spec, out=str(Path(out).resolve()), input=str(Path(copied).resolve()))
    return '#target photoshop\n(function () {\nvar C = ' + json.dumps(data, ensure_ascii=True) + ';\n' + r'''
var psd=new File(C.out+'/collage.psd'), png=new File(C.out+'/collage.png'), report=new File(C.out+'/collage-report.json');
if(psd.exists || png.exists || report.exists)throw Error('Output exists; use a fresh version');
var previousUnits=app.preferences.rulerUnits, previousDialogs=app.displayDialogs;
var doc=null, source=null, stage='initialise';
function colour(hex){var c=new SolidColor();c.rgb.hexValue=hex;return c;}
function rectangle(name,x,y,w,h,hex){
 var l=doc.artLayers.add();l.name=name;
 doc.selection.select([[x,y],[x+w,y],[x+w,y+h],[x,y+h]]);
 doc.selection.fill(colour(hex));doc.selection.deselect();return l;
}
function type(name,value,x,y,size){
 var l=doc.artLayers.add();l.kind=LayerKind.TEXT;l.name=name;
 l.textItem.contents=value.split(String.fromCharCode(10)).join(String.fromCharCode(13));l.textItem.font=C.font;l.textItem.size=UnitValue(size,'px');
 l.textItem.position=[UnitValue(x,'px'),UnitValue(y,'px')];l.textItem.color=colour(C.ink);return l;
}
try {
 app.preferences.rulerUnits=Units.PIXELS;app.displayDialogs=DialogModes.NO;
 stage='create document';
 doc=app.documents.add(C.width,C.height,72,'SPLICE87 — Photo Collage',NewDocumentMode.RGB,DocumentFill.TRANSPARENT);
 var W=C.width,H=C.height;
 rectangle('01 / Colour field',0,0,W,H,C.background);
 rectangle('02 / Offset paper',W*.40,H*.10,W*.53,H*.74,C.accent);
 stage='open isolated input copy';source=app.open(new File(C.input));
 source.activeLayer.duplicate(doc,ElementPlacement.PLACEATBEGINNING);
 source.close(SaveOptions.DONOTSAVECHANGES);source=null;app.activeDocument=doc;
 var photo=doc.activeLayer;photo.name='03 / Photograph — editable layer';
 var b=photo.bounds, pw=b[2].as('px')-b[0].as('px'), ph=b[3].as('px')-b[1].as('px');
 if(pw<=0 || ph<=0)throw Error('Photograph has empty visible bounds');
 var scale=Math.min(W*.53/pw,H*.70/ph)*100;
 photo.resize(scale,scale,AnchorPosition.TOPLEFT);b=photo.bounds;
 photo.translate(UnitValue(W*.36-b[0].as('px'),'px'),UnitValue(H*.14-b[1].as('px'),'px'));
 if(C.mask){
  stage='geometric reveal selection mask';
  doc.selection.select([[W*.38,H*.16],[W*.88,H*.16],[W*.88,H*.81],[W*.38,H*.81]]);
  var descriptor=new ActionDescriptor(), destination=new ActionReference();
  descriptor.putClass(charIDToTypeID('Nw  '),charIDToTypeID('Chnl'));
  destination.putEnumerated(charIDToTypeID('Chnl'),charIDToTypeID('Chnl'),charIDToTypeID('Msk '));
  descriptor.putReference(charIDToTypeID('At  '),destination);
  descriptor.putEnumerated(charIDToTypeID('Usng'),charIDToTypeID('UsrM'),charIDToTypeID('RvlS'));
  executeAction(charIDToTypeID('Mk  '),descriptor,DialogModes.NO);doc.selection.deselect();
 }
 stage='editable typography';
 type('04 / Headline',C.title,W*.07,H*.42,Math.min(W*.038,H*.10));
 type('05 / Caption',C.subtitle,W*.07,H*.90,Math.min(W*.012,H*.025));
 stage='save PSD';var count=doc.layers.length;
 var options=new PhotoshopSaveOptions();options.layers=true;options.embedColorProfile=true;
 doc.saveAs(psd,options,true,Extension.LOWERCASE);
 stage='save PNG';doc.saveAs(png,new PNGSaveOptions(),true,Extension.LOWERCASE);
 doc.close(SaveOptions.DONOTSAVECHANGES);doc=null;
 stage='reopen PSD';doc=app.open(psd);
 if(doc.layers.length!==count || doc.width.as('px')!==W || doc.height.as('px')!==H)throw Error('PSD reopen mismatch');
 var maskPresent=false;
 for(var i=0;i<doc.layers.length;i++)if(doc.layers[i].name==='03 / Photograph — editable layer'){
  doc.activeLayer=doc.layers[i];var ref=new ActionReference();
  ref.putProperty(charIDToTypeID('Prpr'),stringIDToTypeID('hasUserMask'));
  ref.putEnumerated(charIDToTypeID('Lyr '),charIDToTypeID('Ordn'),charIDToTypeID('Trgt'));
  maskPresent=executeActionGet(ref).getBoolean(stringIDToTypeID('hasUserMask'));
 }
 if(maskPresent!==C.mask)throw Error('Saved layer mask state mismatch');
 stage='write report';report.encoding='UTF8';if(!report.open('w'))throw Error('Cannot write report');
 report.write('{"status":"saved","layers":'+count+',"width":'+W+',"height":'+H+',"mask":'+maskPresent+'}');report.close();
 doc.close(SaveOptions.DONOTSAVECHANGES);doc=null;
} catch(error){
 try{var failure=new File(C.out+'/collage-error.txt');if(!failure.exists && failure.open('w')){
 failure.write('stage='+stage+'\nline='+error.line+'\nmessage='+error.message);failure.close();}}catch(ignored){}
 // Close the document this failed build created, without saving: a failure leaves no state in Photoshop.
 if(doc!==null){try{doc.close(SaveOptions.DONOTSAVECHANGES);}catch(ignored){}doc=null;}
 throw error;
} finally {
 // Isolated input copies close here; the generated document is closed in the catch.
 if(source!==null)try{source.close(SaveOptions.DONOTSAVECHANGES);}catch(ignored){}
 app.preferences.rulerUnits=previousUnits;app.displayDialogs=previousDialogs;
}
})();
'''


def build(source, out, project, content=None, version="v01"):
    project, source, out = Path(project).resolve(), Path(source).resolve(), Path(out).resolve()
    spec = validate(content or {})
    source_rel, _ = cover.relative(source, project), cover.relative(out, project)
    if not isinstance(version, str) or not re.fullmatch(r'v\d{2,}', version):
        raise ValueError("version must be explicit, e.g. v01")
    width, height, kind = image_dimensions(source)
    source_hash = digest(source)
    if not project.is_dir():
        raise ValueError("project root must exist")
    out.mkdir(parents=True, exist_ok=False)
    copied = out / ("input." + kind)
    shutil.copyfile(source, copied)
    if digest(copied) != source_hash:
        raise ValueError("input changed while copying; inspect the prepared package")
    jsx = generate(spec, out, copied)
    (out / "build.jsx").write_text(jsx)
    package = {"schema": "splice87/ps-collage/1", "version": version, "app": "photoshop",
               "content": spec, "input": source_rel, "copy": copied.name,
               "input_sha256": source_hash, "input_dimensions": [width, height],
               "script_sha256": hashlib.sha256(jsx.encode()).hexdigest()}
    (out / "package.json").write_text(json.dumps(package, indent=2) + "\n")
    return package


def load(out, project):
    out, project = Path(out).resolve(), Path(project).resolve()
    cover.relative(out, project)
    p = json.loads((out / 'package.json').read_text())
    fields = {'schema','version','app','content','input','copy','input_sha256','input_dimensions','script_sha256'}
    if not isinstance(p, dict) or set(p) != fields or p['schema'] != 'splice87/ps-collage/1' or p['app'] != 'photoshop':
        raise ValueError('unsupported collage package')
    if not isinstance(p['version'], str) or not re.fullmatch(r'v\d{2,}', p['version']):
        raise ValueError('invalid version')
    for key in ('input_sha256','script_sha256'):
        if not isinstance(p[key], str) or not re.fullmatch(r'[a-f0-9]{64}',p[key]):
            raise ValueError('invalid package hash')
    if p['copy'] not in ('input.png','input.jpg'):
        raise ValueError('unsupported input copy')
    if not isinstance(p['input'], str) or Path(p['input']).is_absolute():
        raise ValueError('input must be project-relative')
    original = (project / p['input']).resolve()
    cover.relative(original, project)
    copied = (out / p['copy']).resolve()
    if copied.parent != out:
        raise ValueError('input copy escaped package')
    spec = validate(p['content'])
    if spec != p['content']:
        raise ValueError('package must contain complete validated content')
    dims = image_dimensions(copied)
    if list(dims[:2]) != p['input_dimensions'] or 'input.' + dims[2] != p['copy']:
        raise ValueError('input dimensions/type mismatch')
    if digest(copied) != p['input_sha256']:
        raise ValueError('input copy changed')
    expected = generate(spec,out,copied)
    if (out/'build.jsx').read_text() != expected or hashlib.sha256(expected.encode()).hexdigest()!=p['script_sha256']:
        raise ValueError('generated collage script changed')
    return p


def verify(out, project):
    out, project = Path(out).resolve(), Path(project).resolve()
    p = load(out, project)
    report = json.loads((out/'collage-report.json').read_text())
    w,h = p['content']['width'],p['content']['height']
    if (report.get('status')!='saved' or report.get('layers',0)<5 or report.get('mask') is not p['content']['mask']
            or (report.get('width'),report.get('height'))!=(w,h)):
        raise ValueError('collage app report mismatch')
    with (out/'collage.psd').open('rb') as f:
        head=f.read(26)
    if len(head)!=26 or head[:6]!=b'8BPS\0\1' or struct.unpack('>II',head[14:22])!=(h,w):
        raise ValueError('collage PSD signature/dimensions mismatch')
    if image_dimensions(out/'collage.png')[:2]!=(w,h):
        raise ValueError('collage PNG dimensions mismatch')
    sidecar={'kind':'splice87/derived-asset','version':p['version'],'app':'photoshop',
             'editable_sources':[cover.relative(out/name,project) for name in ('collage.psd','build.jsx','package.json')],
             'inputs':[p['input'],cover.relative(out/p['copy'],project)],
             'outputs':[cover.relative(out/'collage.png',project)],'generator':'adobe_ps_collage.py '+VERSION,
             'verification':'app PSD reopen and layer-mask readback; header checks; visual approval required'}
    (out/'collage.png.splice87.json').write_text(json.dumps(sidecar,indent=2)+'\n')
    return sidecar


def run(out, project):
    from adobe_common import run_script
    out=Path(out).resolve();project=Path(project).resolve()
    p=load(out,project)
    if digest(project/p['input'])!=p['input_sha256']:
        raise ValueError('original input changed since preparation')
    results=[]
    run_script('photoshop',out/'build.jsx',out,verify=lambda:results.append(verify(out,project)))
    return results[0]


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    subs=parser.add_subparsers(dest='command',required=True)
    for command in ('build','run','verify'):
        p=subs.add_parser(command);p.add_argument('--out',required=True,type=Path);p.add_argument('--project',required=True,type=Path)
        if command=='build':
            p.add_argument('--input',required=True,type=Path);p.add_argument('--content',type=Path);p.add_argument('--version',default='v01')
    a=parser.parse_args(argv)
    try:
        if a.command=='build':
            result=build(a.input,a.out,a.project,json.loads(a.content.read_text()) if a.content else {},a.version)
        elif a.command=='run':result=run(a.out,a.project)
        else:result=verify(a.out,a.project)
        print(json.dumps(result,indent=2))
    except (ValueError,OSError,KeyError,RuntimeError) as e:
        parser.exit(1,str(e)+'\n')


if __name__=='__main__':main()
