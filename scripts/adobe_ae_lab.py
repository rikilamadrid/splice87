#!/usr/bin/env python3
"""Motion Lab studies for the existing AE craft generator. No host or transport calls.

The fixture uses the studio's fictional geography. A map identifies two places,
never a travelled track. All graphics are editable overlays. Timing is in frames.
"""
import json
import math
from pathlib import Path
from types import SimpleNamespace

import motion_lifecycle

# Same contract as adobe_ae_craft.CRAFT. The generic verifier counts Title keys.
COUNTS = {'departure_title': (6, 4, 4), 'interval_diagram': (8, 0, 4), 'island_locator': (10, 0, 4)}
DEFAULTS = {
    'departure_title': ('LAST CROSSING', 'SIX MINUTES LATE', 'PIER 04'),
    'interval_diagram': ('TRANSFER', 'WALK', 'WAIT'),
    'island_locator': ('Northland', 'Eastmark', 'FICTIONAL ISLES'),
}
ISLES = Path(__file__).resolve().parents[1] / 'examples/motion/assets/fictional-isles.geojson'


def islands():
    features = json.loads(ISLES.read_text(encoding='utf-8'))['features']
    return {f['properties']['ADMIN']: f['geometry']['coordinates'][0][:-1] for f in features}


def check(c):
    name = c['recipe']
    if c['width'] < 960 or c['width'] * 9 != c['height'] * 16:
        raise ValueError('lab plates require 16:9 at 960px or wider; recompose portrait separately')
    if not 5 <= c['duration'] <= 12 or c['fps'] not in (24, 25, 30, 50, 60):
        raise ValueError('lab plates need 5..12 seconds at 24, 25, 30, 50 or 60 fps')
    frames = c['duration'] * c['fps']
    if abs(frames - round(frames)) > 1e-6:
        raise ValueError('duration must be a whole number of frames')
    if any(c[k] != ' '.join(c[k].split()) for k in ('subtitle', 'label')):
        raise ValueError('use single spaces without padding on each line')
    if c['accent'] == c['foreground']:
        raise ValueError('use a distinct accent for the second state')
    if name == 'interval_diagram':
        minutes = c.setdefault('minutes', [6, 42])
        if (not isinstance(minutes, list) or len(minutes) != 2 or
                any(type(v) is not int or not 1 <= v <= 999 for v in minutes)):
            raise ValueError('minutes requires two positive integer durations up to 999')
        if min(minutes) / max(minutes) < .04:
            raise ValueError('smaller interval would disappear at phone size; use numbers alone')
        if c['label'].casefold() == c['subtitle'].casefold():
            raise ValueError('give each interval a different label')
    if name == 'island_locator':
        names = islands()
        if (c['label'] != 'FICTIONAL ISLES' or c['title'] not in names or c['subtitle'] not in names
                or c['title'] == c['subtitle']):
            raise ValueError('use two distinct names in fictional-isles.geojson and retain FICTIONAL ISLES')
    else:
        limits = (18, 30, 18) if name == 'departure_title' else (16, 10, 10)
        for key, limit in zip(('title', 'subtitle', 'label'), limits):
            if len(c[key]) > limit:
                raise ValueError(f'{key} exceeds {limit} characters. Shorten the copy.')
    check_reading(c, cues(c))


def check_reading(c, frames):
    # At each new beat allow time to read that information and everything still
    # to come. Include the number and unit in each diagram row.
    first, middle, last = (len(c[k].split()) for k in ('label', 'title', 'subtitle'))
    if c['recipe'] == 'interval_diagram':
        first, middle, last = middle, last + 2, first + 2
    for arrival, words in ((1, first + middle + last), (3, middle + last), (5, last)):
        readable = (frames[7] - frames[arrival]) / c['fps']
        if readable + 1e-6 < motion_lifecycle.reading_time(words):
            raise ValueError(f'insufficient reading time after frame {frames[arrival]}. '
                             'Shorten the copy or extend the hold.')


def atlas(w, h, start, end):
    # Reuse the production projection. Keep the four coasts fixed across both beats.
    from motion_kit import Proj, fit_view
    land = islands()
    if len(land) != 4:
        raise ValueError('fixture coast count changed')
    lons, lats = zip(*(point for ring in land.values() for point in ring))
    view, _ = fit_view(SimpleNamespace(W=w, H=h), lons, lats, (.4, .11, .13, .13))
    projection = Proj(view, w, h)

    def xy(lon, lat):
        x, y = projection.pt(lon, lat)
        return [round(x * w, 2), round(y * h, 2)]

    coasts = {k: [xy(*p) for p in ring] for k, ring in land.items()}
    # A vertex mean is inside these four invented, near-convex silhouettes only.
    dots = [[round(sum(dim) / len(dim), 2) for dim in zip(*coasts[n])] for n in (start, end)]
    return dict(coasts=coasts, dots=dots)


def cues(c):
    fps = c['fps']
    frames = round(c['duration'] * fps)
    # First 3 seconds tell the story. A longer plate gives the editor more still hold.
    cue = [round(n * fps / 24) for n in (3, 14, 20, 32, 42, 58, 68)]
    cue.extend([frames - round(.58 * fps), frames - round(.125 * fps)])
    return cue


def layout(c):
    w, h, fps = c['width'], c['height'], c['fps']
    cue = cues(c)
    result = dict(frame=cue, poster_time=cue[6] / fps)
    if c['recipe'] == 'interval_diagram':
        result['widths'] = [round(.53 * w * x / max(c['minutes']), 3) for x in c['minutes']]
    if c['recipe'] == 'island_locator':
        result.update(atlas(w, h, c['title'], c['subtitle']))
    return result


# Appended only to the new recipes. The v4 prelude supplies addText, rectLayer,
# polyLayer, maskReveal, tr, ease and the empty-project / no-overwrite checks.
COMMON = r'''
var T=[],q;
for(q=0;q<L.frame.length;q++)T.push(L.frame[q]/C.fps);
var m=W*.08;
function span(a,b){return [T[a],T[b],T[7],T[8]];}
function appear(l,a,b,level){
 var p=tr(l,'ADBE Opacity');
 ease(p,span(a,b),[0,level,level,0],IN_HOLD_OUT);return p;
}
function caption(n,text,font,size,x,y,color,tracking,a,b,maxRight){
 var l=addText(comp,n,text,font,H*size,[x,y],color,tracking);
 appear(l,a,b,100);
 var doc=l.property('ADBE Text Properties').property('ADBE Text Document').value;
 var r=l.sourceRectAtTime(T[6],false);
 if(doc.font!==font||doc.text!==text||r.width<=0||r.height<=0||
    x+r.left<W*.06||x+r.left+r.width>maxRight||y+r.top<H*.06||y+r.top+r.height>H*.94)
     throw Error('Check font or safe text box: '+n);
 return l;
}
function block(n,x,y,w,h,color,a,b){
 var l=rectLayer(comp,n,w,h,color);
 tr(l,'ADBE Position').setValue([x,y]);appear(l,a,b,100);return l;
}
function widthAt(l,t){
 var v=l.property('ADBE Root Vectors Group').property(1).property('ADBE Vector Shape').value.vertices;
 return (v[1][0]-v[0][0])*tr(l,'ADBE Scale').valueAtTime(t,false)[0]/100;
}
function grow(l,a,b){
 var p=tr(l,'ADBE Scale');
 ease(p,[T[a],T[b]],[[0,100],[100,100]],[[16,16],[90,33]]);
}
function source(l){return l.property('ADBE Text Properties').property('ADBE Text Document').value;}
var title,second,label;
'''

READBACK = r'''
stage='lab-readback';
var p=tr(title,'ADBE Opacity');
F.copy=[source(title).text,source(second).text,source(label).text];
F.face=source(title).font;
F.opacity_frames=[];F.opacities=[];
for(q=1;q<=p.numKeys;q++){
 F.opacity_frames.push(Math.round(p.keyTime(q)*comp.frameRate));
 F.opacities.push(p.keyValue(q));
}
F.arrival=p.keyInTemporalEase(2)[0].influence;
F.departure=p.keyOutTemporalEase(3)[0].influence;
F.second_frame=Math.round(tr(second,'ADBE Opacity').keyTime(2)*comp.frameRate);
'''

TITLE = r'''
// A pair of clipped ticket corners meets at the registration mark.
// The strip below the departure expands with the actual setting of the type.
label=caption('Pier / editable',C.label,C.font_label,.053,m,H*.29,ACCENT,140,0,1,W*.90);
title=caption('Title / editable',C.title,C.font,.144,m,H*.555,PAPER,10,1,3,W*.92);
second=caption('Outcome / editable',C.subtitle,C.font_text,.058,m,H*.757,PAPER,0,4,5,W*.92);
var y=H*.555,tt=span(1,3);
ease(tr(title,'ADBE Position'),tt,[[m,y+H*.045],[m,y],[m,y],[m,y-H*.02]],IN_HOLD_OUT);
maskReveal(title,tt,textRect(title,H*.144),0);
var rule=block('Measure / follows title',m,H*.615,W,H*.007,ACCENT,1,3);
grow(rule,1,3);
var scale=tr(rule,'ADBE Scale');
scale.expression='var r=thisComp.layer("Title / editable").sourceRectAtTime(time,false); [value[0]*r.width/thisComp.width,100]';
F.measure=widthAt(rule,T[6]);F.word_width=title.sourceRectAtTime(T[6],false).width;
F.link=scale.expressionEnabled&&!scale.expressionError;
F.mask_keys=title.property('ADBE Mask Parade').property(1).property('ADBE Mask Shape').numKeys;
function notch(n,s){
 var z=H*.022,l=polyLayer(comp,n,[[0,0],[z*1.6,s*z],[z*1.6,-s*z]],ACCENT);
 var x=W*.92;
 ease(tr(l,'ADBE Position'),[T[0],T[1]],[[x,H*(.29+s*.12)],[x,H*(.29+s*.026)]],[[16,16],[90,33]]);
 appear(l,0,1,100);
}
notch('Ticket / upper',-1);notch('Ticket / lower',1);
'''

DIAGRAM = r'''
title=caption('Title / editable',C.title,C.font,.089,m,H*.225,PAPER,10,0,1,W*.91);
function row(n,text,idx,y,color,a,b){
 var x=W*.27;
 var l=caption(n,text,C.font_label,.052,m,y+H*.016,color,50,a,b,W*.255);
 var bar=block(n+' / interval',x,y,L.widths[idx],H*.048,color,a,b);
 grow(bar,a,b);
 var v=caption(n+' / minutes',String(C.minutes[idx])+' MIN',C.font_text,.043,W*.822,y+H*.016,color,0,a,b,W*.94);
 F.bar_widths.push(widthAt(bar,T[6]));F.values.push(source(v).text);
 return l;
}
F.bar_widths=[];F.values=[];
block('Common zero',W*.264,H*.566,W*.002,H*.41,PAPER,0,1);
second=row('First / editable',C.subtitle,0,H*.45,PAPER,2,3);
label=row('Second / editable',C.label,1,H*.68,ACCENT,4,5);
F.comparison_frame=Math.round(tr(label,'ADBE Opacity').keyTime(2)*comp.frameRate);
'''

MAP = r'''
// Two geographically registered observations with a stationary frame of reference.
F.coasts=[];F.pins=[];
for(var island in L.coasts){
 if(!L.coasts.hasOwnProperty(island))continue;
 var land=polyLayer(comp,'Coast / '+island,L.coasts[island],PAPER);
 tr(land,'ADBE Position').setValue([0,0]);appear(land,0,1,24);
 var outline=land.property('ADBE Root Vectors Group').property(1).property('ADBE Vector Shape').value;
 F.coasts.push([island,outline.vertices]);
}
function pin(n,i,color,a,b){
 var r=H*.016,l=polyLayer(comp,n,[[0,-r],[r,0],[0,r],[-r,0]],color);
 tr(l,'ADBE Position').setValue(L.dots[i]);appear(l,a,b,100);
 F.pins.push(tr(l,'ADBE Position').valueAtTime(T[6],false));
}
pin('Origin',0,PAPER,1,3);pin('Destination',1,ACCENT,4,5);
label=caption('Scope / editable',C.label,C.font_label,.043,m,H*.30,PAPER,85,0,1,W*.385);
title=caption('Title / editable',C.title,C.font,.074,m,H*.47,PAPER,10,1,3,W*.385);
second=caption('Destination / editable',C.subtitle,C.font,.074,m,H*.68,ACCENT,10,4,5,W*.385);
var pair=block('Read down / no track',m,H*.54,W*.048,H*.005,ACCENT,3,4);
grow(pair,3,4);
'''

BODY = {name: COMMON + body + READBACK for name, body in
        [('departure_title', TITLE), ('interval_diagram', DIAGRAM), ('island_locator', MAP)]}


def matches(actual, expected):
    if isinstance(expected, list):
        return (isinstance(actual, list) and len(actual) == len(expected)
                and all(matches(a, b) for a, b in zip(actual, expected)))
    if type(expected) in (float, int):
        return type(actual) in (float, int) and math.isfinite(actual) and abs(actual - expected) < .01
    return type(expected) is type(actual) and actual == expected


def verify(facts, c):
    design = layout(c)
    f = design['frame']
    expected = dict(copy=[c['title'], c['subtitle'], c['label']], face=c['font'],
                    opacity_frames=[f[0 if c['recipe'] == 'interval_diagram' else 1],
                                    f[1 if c['recipe'] == 'interval_diagram' else 3], f[7], f[8]],
                    opacities=[0, 100, 100, 0], arrival=90, departure=90, second_frame=f[5])
    if c['recipe'] == 'departure_title':
        width = facts.get('word_width')
        if type(width) not in (int, float) or not 0 < width <= .86 * c['width']:
            raise ValueError('invalid native title bounds')
        expected.update(link=True, mask_keys=4, measure=width)
    elif c['recipe'] == 'interval_diagram':
        expected.update(bar_widths=design['widths'], values=[str(v) + ' MIN' for v in c['minutes']],
                        second_frame=f[3], comparison_frame=f[5])
    else:
        expected.update(pins=design['dots'])
        coasts = facts.get('coasts')
        if (not isinstance(coasts, list) or len(coasts) != len(design['coasts'])
                or any(not isinstance(p, list) or len(p) != 2 or not isinstance(p[0], str) for p in coasts)
                or set(p[0] for p in coasts) != set(design['coasts'])
                or any(not matches(pts, design['coasts'][name]) for name, pts in coasts)):
            raise ValueError('coast geometry differs from projected fixture')
    for key, wanted in expected.items():
        if not matches(facts.get(key), wanted):
            raise ValueError('native Motion Lab readback differs: ' + key)
