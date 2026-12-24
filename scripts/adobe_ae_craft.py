#!/usr/bin/env python3
"""Designed After Effects recipes (generator 4), including opt-in studies from adobe_ae_lab.

Typed data in, fixed ExtendScript out: only JSON literals from a validated config enter the program.
Layout numbers live here once; the JSX and the frame-content QA both read them. Motion values follow
references/motion-design.md (entrances decelerate, exits accelerate, left-aligned type on a margin,
one dominant element, size ratio at least 1.5, no rotation or bounce).
Building a package never launches Adobe.
"""
import json
import re
from pathlib import Path

import adobe_ae_lab as lab

CRAFT = {
    # recipe: (layers, title position keys, title opacity keys)
    'lower_third_reveal': (4, 4, 4),
    'type_stagger': (4, 2, 2),
    'parallax_depth': (9, 0, 2),
    **lab.COUNTS,
}
DISPLAY_FONT = 'AvenirNextCondensed-DemiBold'
TEXT_FONT = 'AvenirNext-Medium'
LABEL_FONT = 'AvenirNextCondensed-Medium'
PAPER = '#F1ECE1'
SAFELIGHT_LIT = '#E0654A'
DEFAULT_SIZE = {'width': 1280, 'height': 720, 'duration': 4, 'fps': 24}
DEFAULT_TEXT = {
    **lab.DEFAULTS,
    'lower_third_reveal': ('MARIA ROSSI', 'Gondolier, Cannaregio', 'CHAPTER 01'),
    'type_stagger': ('CUT FROM A DIFFERENT FRAME', 'SPLICE87 / MOTION STUDY', ''),
    'parallax_depth': ('THE SAME CANAL', 'Venice, then and now', ''),
}


def check_text(config):
    recipe = config['recipe']
    if recipe in lab.COUNTS:
        return lab.check(config)
    if recipe == 'type_stagger':
        words = config['title'].split()
        if not 2 <= len(words) <= 6 or len(config['title']) > 40:
            raise ValueError('type_stagger title needs 2-6 words and at most 40 characters')
    elif len(config['title']) > 32:
        raise ValueError('title is limited to 32 characters for this recipe')
    if len(config['subtitle']) > 48:
        raise ValueError('subtitle is limited to 48 characters for this recipe')
    if len(config.get('label', '')) > 24:
        raise ValueError('label is limited to 24 characters')


def layout(config):
    """Pixel layout derived from the config; shared by the JSX and by frame QA."""
    W, H, D = config['width'], config['height'], config['duration']
    if config['recipe'] in lab.COUNTS:
        return lab.layout(config)
    m = round(W * .075, 2)
    if config['recipe'] == 'lower_third_reveal':
        title, ctx, label = round(W * .044, 2), round(W * .0245, 2), round(W * .0145, 2)
        rule_y = round(H * .70, 2)
        return {'margin': m, 'title_size': title, 'ctx_size': ctx, 'label_size': label,
                'rule_y': rule_y, 'rule_len': round(W * .1, 2), 'rule_h': max(2, round(H * .004, 2)),
                'title_base': round(rule_y + title * 1.35, 2), 'ctx_base': round(rule_y + title * 1.35 + ctx * 1.7, 2),
                'label_base': round(rule_y - label * 1.1, 2),
                't': {'rule_in': [0, .42], 'title_in': [.12, .75], 'ctx_in': [.2, .85], 'label_in': [.35, .65],
                      'exit': [round(D - .55, 3), round(D - .15, 3)]}}
    if config['recipe'] == 'type_stagger':
        lead, hero, ctx = round(W * .05, 2), round(W * .13, 2), round(W * .021, 2)
        lead_base = round(H * .40, 2)
        return {'margin': m, 'lead_size': lead, 'hero_size': hero, 'ctx_size': ctx,
                'lead_base': lead_base, 'hero_base': round(lead_base + hero * .92, 2), 'ctx_base': round(H * .80, 2),
                'rule_y': round(H * .22, 2), 'rule_len': round(W * .07, 2), 'rule_h': max(2, round(H * .005, 2)),
                't': {'rule_in': [0, .4], 'lead_in': [.15, 1.0], 'hero_in': [.55, 1.4], 'ctx_in': [1.1, 1.6],
                      'exit': [round(D - .45, 3), round(D - .1, 3)]}}
    return {'margin': m, 'title_size': round(W * .058, 2), 'ctx_size': round(W * .022, 2),
            'title_base': round(H * .50, 2), 'ctx_base': round(H * .59, 2),
            'cam_from': [-.02, 0, -1.0], 'cam_to': [.02, 0, -.93],
            'z': {'sky': 2600, 'sun': 2400, 'far': 1700, 'mid': 900, 'near': 300, 'fg': -150, 'title': 0, 'ctx': 30},
            't': {'title_in': [.2, 1.1]}}


def jsx(config, output):
    c = dict(config)
    c['directory'] = str(Path(output).resolve())
    c['layout'] = layout(config)
    return ('/* SPLICE87_GENERATED_AE_V4 */\n(function () {\nvar C = '
            + json.dumps(c, ensure_ascii=True, allow_nan=False) + ';\n' + PRELUDE + BODY[config['recipe']] + POSTLUDE)


def hexrgb(value):
    return [int(value[i:i + 2], 16) / 255 for i in (1, 3, 5)]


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
var W=C.width,H=C.height,D=C.duration,L=C.layout,F={};
function tr(l,k){return l.property('ADBE Transform Group').property(k);}
// infl: per key [in, out] influence. Speed is always 0 so every key is a clean ease stop.
function ease(p,times,values,infl,isShape){
 for(var i=0;i<times.length;i++)p.setValueAtTime(times[i],values[i]);
 var dims=isShape?1:(p.isSpatial?1:((p.value instanceof Array)?p.value.length:1));
 for(var j=1;j<=p.numKeys;j++){var pair=infl[Math.min(j-1,infl.length-1)],a=[],b=[];
  for(var k=0;k<dims;k++){a.push(new KeyframeEase(0,pair[0]));b.push(new KeyframeEase(0,pair[1]));}
  p.setTemporalEaseAtKey(j,a,b);}
}
var IN_HOLD_OUT=[[16,16],[90,33],[33,90],[16,16]]; // decelerate in, accelerate out
var FADE=[[33,33],[33,33],[33,33],[33,33]];
function addText(comp,name,value,font,size,pos,color,tracking){
 var l=comp.layers.addText(value);l.name=name;
 var p=l.property('ADBE Text Properties').property('ADBE Text Document'),d=p.value;
 d.font=font;d.fontSize=size;d.fillColor=color;d.applyFill=true;d.applyStroke=false;
 d.justification=ParagraphJustification.LEFT_JUSTIFY;
 if(tracking){try{d.tracking=tracking;}catch(e1){}}
 p.setValue(d);tr(l,'ADBE Position').setValue(pos);return l;
}
function polyLayer(comp,name,verts,color){
 var l=comp.layers.addShape();l.name=name;
 tr(l,'ADBE Anchor Point').setValue([0,0]);
 var c=l.property('ADBE Root Vectors Group'),path=c.addProperty('ADBE Vector Shape - Group'),s=new Shape();
 s.vertices=verts;s.closed=true;path.property('ADBE Vector Shape').setValue(s);
 var fill=c.addProperty('ADBE Vector Graphic - Fill');fill.property('ADBE Vector Fill Color').setValue(color);
 return l;
}
function rectLayer(comp,name,w,h,color){return polyLayer(comp,name,[[0,-h/2],[w,-h/2],[w,h/2],[0,h/2]],color);}
function maskReveal(layer,t,rect,feather){
 // Animated rectangular mask: opens left to right, closes left to right (edge follows the motion).
 var m=layer.property('ADBE Mask Parade').addProperty('ADBE Mask Atom'),mp=m.property('ADBE Mask Shape');
 function shp(x0,x1){var s=new Shape();s.vertices=[[x0,rect.y0],[x1,rect.y0],[x1,rect.y1],[x0,rect.y1]];s.closed=true;return s;}
 ease(mp,[t[0],t[1],t[2],t[3]],[shp(rect.x0,rect.x0),shp(rect.x0,rect.x1),shp(rect.x0,rect.x1),shp(rect.x1,rect.x1)],IN_HOLD_OUT,true);
 if(feather){try{m.property('ADBE Mask Feather').setValue([feather,0]);}catch(e2){}}
 return mp.numKeys;
}
function textRect(layer,size){var r=layer.sourceRectAtTime(0,false),pad=size*.12;
 return {x0:r.left-pad,x1:r.left+r.width+pad,y0:r.top-pad,y1:r.top+r.height+size*.22};}
stage='create-composition';
var comp=app.project.items.addComp('SPLICE87_'+C.recipe,W,H,1,D,C.fps);
comp.bgColor=[0.082,0.075,0.059];
var PAPER=C.foreground,ACCENT=C.accent;
stage='create-animated-layers';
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
var title=comp.layer('Title / editable');
var facts={status:'native-created',layers:comp.numLayers,width:comp.width,height:comp.height,fps:comp.frameRate,duration:comp.duration,queued:true,rendered:false,
 title_position_keys:tr(title,'ADBE Position').numKeys,title_opacity_keys:tr(title,'ADBE Opacity').numKeys,craft:F};
evidence.encoding='UTF-8';if(!evidence.open('w'))throw Error('Cannot write evidence');
evidence.write(ser(facts));evidence.close();
stage='save-poster';
comp.saveFrameToPng(L.poster_time!==undefined?L.poster_time:D*.5,poster);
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

BODY = dict(lab.BODY)

BODY['lower_third_reveal'] = r'''
var T=L.t,m=L.margin;
var rule=rectLayer(comp,'Accent rule',L.rule_len,L.rule_h,ACCENT);
tr(rule,'ADBE Position').setValue([m,L.rule_y]);
ease(tr(rule,'ADBE Scale'),[T.rule_in[0],T.rule_in[1],T.exit[0],T.exit[1]],[[0,100],[100,100],[100,100],[0,100]],IN_HOLD_OUT);
var label=addText(comp,'Label / editable',C.label,C.font_label,L.label_size,[m,L.label_base],ACCENT,120);
ease(tr(label,'ADBE Opacity'),[T.label_in[0],T.label_in[1],T.exit[0],T.exit[1]],[0,100,100,0],FADE);
var ctx=addText(comp,'Context / editable',C.subtitle,C.font_text,L.ctx_size,[m,L.ctx_base],PAPER,0);
var title=addText(comp,'Title / editable',C.title,C.font,L.title_size,[m,L.title_base],PAPER,20);
if(C.plate){ // legibility scrim under the text, measured from the text itself, sent to the bottom
 var tr0=textRect(title,L.title_size),cr0=textRect(ctx,L.ctx_size),pad=L.title_size*.7;
 var right=m+Math.max(tr0.x1,cr0.x1)+pad,top=L.label_base-L.label_size*1.9,bottom=L.ctx_base+L.ctx_size*.9;
 var plate=polyLayer(comp,'Plate / scrim',[[-pad,top],[right-m,top],[right-m,bottom],[-pad,bottom]],C.plate);
 tr(plate,'ADBE Position').setValue([m,0]);plate.moveToEnd();
 ease(tr(plate,'ADBE Opacity'),[T.rule_in[0],T.rule_in[1]+.2,T.exit[0],T.exit[1]],[0,82,82,0],FADE);F.plate=true;
}
var rise=L.title_size*.6, crise=L.ctx_size*.9;
var tt=[T.title_in[0],T.title_in[1],T.exit[0],T.exit[1]],ct=[T.ctx_in[0],T.ctx_in[1],T.exit[0],T.exit[1]];
// Each line rises from behind its own animated mask edge.
F.title_mask_keys=maskReveal(title,tt,textRect(title,L.title_size),L.title_size*.18);
F.context_mask_keys=maskReveal(ctx,ct,textRect(ctx,L.ctx_size),L.ctx_size*.18);
ease(tr(title,'ADBE Position'),tt,[[m,L.title_base+rise],[m,L.title_base],[m,L.title_base],[m,L.title_base-L.title_size*.12]],IN_HOLD_OUT);
ease(tr(title,'ADBE Opacity'),tt,[0,100,100,0],FADE);
ease(tr(ctx,'ADBE Position'),ct,[[m,L.ctx_base+crise],[m,L.ctx_base],[m,L.ctx_base],[m,L.ctx_base-L.ctx_size*.1]],IN_HOLD_OUT);
ease(tr(ctx,'ADBE Opacity'),ct,[0,100,100,0],FADE);
F.masked_layers=2;F.eases='easeOut in, easeIn out';F.title_size=L.title_size;F.context_size=L.ctx_size;
L.poster_time=T.exit[0]-.2;
'''

BODY['type_stagger'] = r'''
var T=L.t,m=L.margin,words=C.title.split(/\s+/),hero=words.pop(),lead=words.join(' ');
var rule=rectLayer(comp,'Accent rule',L.rule_len,L.rule_h,ACCENT);
tr(rule,'ADBE Position').setValue([m,L.rule_y]);
ease(tr(rule,'ADBE Scale'),[T.rule_in[0],T.rule_in[1],T.exit[0],T.exit[1]],[[0,100],[100,100],[100,100],[0,100]],IN_HOLD_OUT);
var ctx=addText(comp,'Context / editable',C.subtitle,C.font_text,L.ctx_size,[m,L.ctx_base],ACCENT,160);
ease(tr(ctx,'ADBE Opacity'),[T.ctx_in[0],T.ctx_in[1],T.exit[0],T.exit[1]],[0,100,100,0],FADE);
function stagger(layer,t0,t1,rise){
 // Range-selector animator: whole words arrive one after another, rising and fading in.
 var an=layer.property('ADBE Text Properties').property('ADBE Text Animators').addProperty('ADBE Text Animator');
 an.property('ADBE Text Animator Properties').addProperty('ADBE Text Position 3D').setValue([0,rise,0]);
 an.property('ADBE Text Animator Properties').addProperty('ADBE Text Opacity').setValue(0);
 var sel=an.property('ADBE Text Selectors').addProperty('ADBE Text Selector');
 sel.property('ADBE Text Percent Start').setValue(0);sel.property('ADBE Text Percent End').setValue(100);
 try{sel.property('ADBE Text Range Advanced').property('ADBE Text Range Type2').setValue(3);}catch(e3){}
 try{sel.property('ADBE Text Range Advanced').property('ADBE Text Range Shape').setValue(2);}catch(e4){}
 try{sel.property('ADBE Text Range Advanced').property('ADBE Text Levels Max Ease').setValue(70);}catch(e5){}
 var off=sel.property('ADBE Text Percent Offset');
 ease(off,[t0,t1],[0,100],[[16,16],[90,90]]);
 return {animators:layer.property('ADBE Text Properties').property('ADBE Text Animators').numProperties,offset_keys:off.numKeys};
}
var heroL=addText(comp,'Emphasis / editable',hero,C.font,L.hero_size,[m,L.hero_base],ACCENT,0);
var title=addText(comp,'Title / editable',lead,C.font,L.lead_size,[m,L.lead_base],PAPER,30);
F.title=stagger(title,T.lead_in[0],T.lead_in[1],L.lead_size*.7);
F.emphasis=stagger(heroL,T.hero_in[0],T.hero_in[1],L.hero_size*.45);
// Slow continuous drift on the lead line, linear (the only linear motion); exit fade on both.
tr(title,'ADBE Position').setValuesAtTimes([0,D],[[m,L.lead_base],[m,L.lead_base-L.lead_size*.12]]);
ease(tr(title,'ADBE Opacity'),[T.exit[0],T.exit[1]],[100,0],[[33,33],[33,33]]);
ease(tr(heroL,'ADBE Opacity'),[T.exit[0],T.exit[1]],[100,0],[[33,33],[33,33]]);
F.hero_word=hero;F.lead_words=lead.split(/\s+/).length;F.size_ratio=L.hero_size/L.lead_size;
L.poster_time=T.exit[0]-.2;
'''

BODY['parallax_depth'] = r'''
var Z=L.z,cx=W/2,cy=H/2,m=L.margin;
function place(l,dx,dy,z,extra){var s=(z+W)/W;l.threeDLayer=true;
 tr(l,'ADBE Position').setValue([cx+dx*s,cy+dy*s,z]);tr(l,'ADBE Scale').setValue([s*100,s*100,s*100]);return s;}
function rgb(h){return [parseInt(h.substr(1,2),16)/255,parseInt(h.substr(3,2),16)/255,parseInt(h.substr(5,2),16)/255];}
// Sky: dusk gradient on an oversized solid, deepest in the scene.
var sky=comp.layers.addSolid(rgb('#2A2622'),'Sky / backdrop',W*2,H*2,1);
try{var ramp=sky.property('ADBE Effect Parade').addProperty('ADBE Ramp');
 ramp.property('ADBE Ramp-0001').setValue([W,0]);ramp.property('ADBE Ramp-0002').setValue(rgb('#1B2528'));
 ramp.property('ADBE Ramp-0003').setValue([W,H*1.1]);ramp.property('ADBE Ramp-0004').setValue(rgb('#C4733F'));F.sky_gradient=true;}catch(e6){F.sky_gradient=false;}
place(sky,0,0,Z.sky);
var sun=polyLayer(comp,'Sun',(function(){var v=[],r=W*.052,i;for(i=0;i<40;i++){v.push([Math.cos(i/40*6.2832)*r,Math.sin(i/40*6.2832)*r]);}return v;})(),rgb('#F1ECE1'));
place(sun,W*.2,-H*.13,Z.sun);
function ridge(name,z,base,a1,p1,ph1,a2,p2,ph2,color){
 var v=[],n=60,i,x;
 for(i=0;i<=n;i++){x=-W*.95+i/n*W*1.9;v.push([x,base+a1*Math.sin(6.2832*x/p1+ph1)+a2*Math.sin(6.2832*x/p2+ph2)]);}
 v.push([W*.95,H*.9]);v.push([-W*.95,H*.9]);
 var l=polyLayer(comp,name,v,rgb(color));place(l,0,0,z);return l;}
ridge('Ridge far',Z.far,H*.07,H*.035,W*.9,.4,H*.012,W*.31,1.1,'#5C7F7C');
ridge('Ridge mid',Z.mid,H*.17,H*.05,W*1.1,2.0,H*.016,W*.37,.2,'#2F5456');
ridge('Ridge near',Z.near,H*.29,H*.045,W*.8,4.1,H*.02,W*.27,2.6,'#16282A');
// Foreground bracket (the SPLICE87 mark): close to the lens, bleeding off the left edge.
var bw=W*.17,bh=H*.72,bt=W*.03;
var fg=polyLayer(comp,'Foreground bracket',[[-bw/2,-bh/2],[bw/2,-bh/2],[bw/2,-bh/2+bt],[-bw/2+bt,-bh/2+bt],[-bw/2+bt,bh/2-bt],[bw/2,bh/2-bt],[bw/2,bh/2],[-bw/2,bh/2]],ACCENT);
place(fg,-W*.5+bw*.38,H*.2,Z.fg);
var ctx=addText(comp,'Context / editable',C.subtitle,C.font_text,L.ctx_size,[m,L.ctx_base],ACCENT,100);
var title=addText(comp,'Title / editable',C.title,C.font,L.title_size,[m,L.title_base],PAPER,20);
title.threeDLayer=true;ctx.threeDLayer=true;
tr(title,'ADBE Position').setValue([m,L.title_base,Z.title]);tr(ctx,'ADBE Position').setValue([m,L.ctx_base,Z.ctx]);
ease(tr(title,'ADBE Opacity'),[L.t.title_in[0],L.t.title_in[1]],[0,100],[[16,16],[90,90]]);
ease(tr(ctx,'ADBE Opacity'),[L.t.title_in[0]+.25,L.t.title_in[1]+.25],[0,100],[[16,16],[90,90]]);
var cam=comp.layers.addCamera('Editable 2.5D camera',[cx,cy]);
cam.autoOrient=AutoOrientType.NO_AUTO_ORIENT;
cam.property('ADBE Camera Options Group').property('ADBE Camera Zoom').setValue(W);
var cp=tr(cam,'ADBE Position'),a=L.cam_from,b=L.cam_to;
ease(cp,[0,D],[[cx+a[0]*W,cy+a[1]*H,a[2]*W],[cx+b[0]*W,cy+b[1]*H,b[2]*W]],[[60,60],[60,60]]);
var zs=[],three=0;for(var q=1;q<=comp.numLayers;q++){var lq=comp.layer(q);if(lq.threeDLayer){three++;if(!(lq instanceof CameraLayer))zs.push(tr(lq,'ADBE Position').value[2]);}}
F.camera_position_keys=cp.numKeys;F.camera_z=[cp.keyValue(1)[2],cp.keyValue(2)[2]];F.camera_x=[cp.keyValue(1)[0],cp.keyValue(2)[0]];
F.three_d_layers=three;F.layer_z=zs;F.zoom=W;
L.poster_time=D*.7;
'''


def expected(config):
    """(layers, title position keys, title opacity keys) for a craft recipe."""
    layers, pos, opa = CRAFT[config['recipe']]
    return (layers + 1 if config.get('plate') else layers), pos, opa


def verify_craft(evidence, config):
    craft = evidence.get('craft')
    if not isinstance(craft, dict):
        raise ValueError('native readback lacks designed-recipe facts')
    recipe = config['recipe']
    if recipe in lab.COUNTS:
        lab.verify(craft, config)
    elif recipe == 'lower_third_reveal':
        if bool(config.get('plate')) != (craft.get('plate') is True):
            raise ValueError('legibility plate readback does not match the request')
        if craft.get('title_mask_keys') != 4 or craft.get('context_mask_keys') != 4 or craft.get('masked_layers') != 2:
            raise ValueError('mask reveal not present on title and context')
    elif recipe == 'type_stagger':
        if craft.get('hero_word') != config['title'].split()[-1]:
            raise ValueError('accent word readback does not match the title')
        for part in ('title', 'emphasis'):
            fact = craft.get(part)
            if not isinstance(fact, dict) or fact.get('animators') != 1 or fact.get('offset_keys') != 2:
                raise ValueError('text animator stagger missing on ' + part)
    else:
        zs = craft.get('layer_z')
        cz, cx = craft.get('camera_z'), craft.get('camera_x')
        if (craft.get('camera_position_keys') != 2 or not isinstance(zs, list) or len(set(zs)) < 7
                or not isinstance(craft.get('three_d_layers'), int) or craft['three_d_layers'] < 8 or not isinstance(cz, list) or cz[0] == cz[1]
                or not isinstance(cx, list) or cx[0] == cx[1]):
            raise ValueError('camera depth parallax facts missing or flat')
    return craft
