#!/usr/bin/env python3
"""Prepare tiny, entirely synthetic Adobe demonstration packages. Never launches apps.

--compositing also generates the synthetic media for the compositing runbook (docs/adobe-validation.md):
a textured procedural "photograph", its registered alpha cutout and grey mask (a drawn figure, not a person),
a short ffmpeg test-pattern movie, and one package per compositing recipe and Photoshop subject/layout recipe.
"""
import argparse
import json
import math
from pathlib import Path
import struct
import zlib
from adobe_common import storage_check
import adobe_ae
import adobe_ps
import adobe_ps_collage
import subprocess


# Keep the general demonstration stable. Film School exercises are explicit,
# one at a time, and compositing recipes have their own media runbook.
DEMO_RECIPES = adobe_ae.LEGACY_RECIPES + tuple(
    name for name in adobe_ae.craft.CRAFT if name not in adobe_ae.craft.lab.COUNTS)


def landscape(path):
    w,h=960,720
    rows=[]
    for y in range(h):
        row=bytearray()
        for x in range(w):
            t=y/h
            if y>h*.64+60*math.sin(x/210): rgb=(30+int(x/w*12),58+int(x/w*8),67)
            elif y>h*.47+50*math.sin(x/180+1):rgb=(69,101,110)
            else:rgb=(int(236-75*t),int(175+15*t),int(123+50*t))
            if (x-w*.72)**2+(y-h*.25)**2 < 64**2:rgb=(247,221,167)
            row.extend(rgb)
        rows.append(b'\0'+row)
    def chunk(k,d):return struct.pack('>I',len(d))+k+d+struct.pack('>I',zlib.crc32(k+d)&0xffffffff)
    Path(path).write_bytes(b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',w,h,8,2,0,0,0))+
                          chunk(b'IDAT',zlib.compress(b''.join(rows)))+chunk(b'IEND',b''))


def prepare(out):
    out=Path(out).resolve()
    storage_check(out)
    out.mkdir(parents=True,exist_ok=False)
    landscape(out/'synthetic-landscape.png')
    adobe_ps.build({},out/'cover_v01',out)
    adobe_ps_collage.build(out/'synthetic-landscape.png',out/'collage_v01',out)
    for recipe in DEMO_RECIPES:
        adobe_ae.build(recipe,out/(recipe+'_v01'),project=out)
    report={'kind':'splice87/adobe-synthetic-demo','scope':'prepared only; no native documents or renders yet',
            'source':'procedural geometric landscape; no photos or personal media',
            'packages':['cover_v01','collage_v01']+[r+'_v01' for r in DEMO_RECIPES]}
    (out/'demo.json').write_text(json.dumps(report,indent=2)+'\n')
    return report


def write_png(path, w, h, pixel, channels):
    """pixel(x, y) -> tuple of `channels` bytes; colour type 0 (grey), 2 (RGB) or 6 (RGBA)."""
    kind = {1: 0, 3: 2, 4: 6}[channels]
    rows = []
    for y in range(h):
        row = bytearray(b'\0')
        for x in range(w):
            row.extend(pixel(x, y))
        rows.append(bytes(row))
    def chunk(k, d): return struct.pack('>I', len(d)) + k + d + struct.pack('>I', zlib.crc32(k + d) & 0xffffffff)
    Path(path).write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, kind, 0, 0, 0))
                           + chunk(b'IDAT', zlib.compress(b''.join(rows), 6)) + chunk(b'IEND', b''))


def figure(x, y, w, h):
    """A drawn standing figure (head and rounded body), centred a little left: the synthetic 'subject'."""
    cx = w * .42
    head = (x - cx) ** 2 + (y - h * .30) ** 2 < (h * .09) ** 2
    body = abs(x - cx) < w * .11 * (1 - max(0, (h * .45 - y) / (h * .1))) and h * .40 < y < h * .98
    return head or body


def textured(x, y, w, h):
    """Procedural landscape with fine texture, so frame measurements have something to measure."""
    t = y / h
    grain = ((x * 7 + y * 13) % 17) * 3 + (((x // 6) + (y // 6)) % 2) * 14
    if figure(x, y, w, h):
        return (178 - grain // 2, 74 + grain // 3, 52)
    # Give the native QA downscale visible background detail outside the pinned subject.
    detail = 22 if ((x // 14) + (y // 18)) % 2 else -22
    if y > h * (.62 + .05 * math.sin(x / 90)):
        return (40 + grain + detail, 70 + grain // 2 + detail, 62 + detail)
    return (int(220 - 90 * t) - grain // 3 + detail, int(190 - 40 * t) + detail,
            int(150 + 60 * t) - grain // 4 + detail)


def compositing(out, ffmpeg='ffmpeg'):
    """Synthetic media plus one package per compositing recipe; nothing is run."""
    import adobe_ps_layout
    import adobe_ps_subject
    out = Path(out).resolve()
    storage_check(out)
    out.mkdir(parents=True, exist_ok=False)
    media = out / 'media'
    media.mkdir()
    w, h = 1200, 800
    write_png(media / 'photo.png', w, h, lambda x, y: textured(x, y, w, h), 3)
    write_png(media / 'photo_b.png', 800, 1000, lambda x, y: textured(y, x, 1000, 800), 3)
    write_png(media / 'cutout.png', w, h, lambda x, y: textured(x, y, w, h) + ((255,) if figure(x, y, w, h) else (0,)), 4)
    write_png(media / 'mask.png', w, h, lambda x, y: (255,) if figure(x, y, w, h) else (0,), 1)
    subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=1920x1080:rate=25:duration=12',
                    '-c:v', 'prores_ks', '-profile:v', '1', '-pix_fmt', 'yuv422p10le', str(media / 'clip.mov')],
                   check=True, timeout=300)
    requests = {
        'photo_collage': {'photos': [{'path': 'media/photo.png'}, {'path': 'media/photo_b.png'}, {'path': 'media/photo.png'}],
                          'layout': 'strip', 'beat': .5},
        'registered_pair': {'photo': 'media/photo.png', 'cutout': 'media/cutout.png', 'pivot': [.42, .3],
                            'photo_scale': [100, 103], 'cutout_scale': [100, 108], 'type_between': {'text': 'HOME', 'y': .45}},
        'mask_reveal': {'media': 'media/clip.mov', 'direction': 'down', 'shape': 'rounded', 'feather': 24, 'reveal': [.5, 2]},
        'track_matte': {'media': 'media/clip.mov', 'text': 'ROAD', 'size': .5},
        'footage_window': {'photo': 'media/photo.png', 'footage': 'media/clip.mov', 'window': [.6, .2, .85, .45], 'push': [1, 4]},
    }
    for recipe, content in requests.items():
        (out / (recipe + '.json')).write_text(json.dumps(content, indent=2) + '\n')
        adobe_ae.build(recipe, out / (recipe + '_v01'), content=content, project=out)
    adobe_ps_subject.build(media / 'photo.png', out / 'subject_select_v01', out, {'feather': 2})
    adobe_ps_subject.build(media / 'photo.png', out / 'subject_external_v01', out, {'mode': 'external_mask', 'feather': 2}, media / 'mask.png')
    adobe_ps_subject.build(media / 'photo.png', out / 'subject_cutout_v01', out, {'mode': 'external_mask'}, media / 'cutout.png')
    for template in adobe_ps_layout.TEMPLATES:
        adobe_ps_layout.build([media / 'photo.png', media / 'photo_b.png'], out / ('layout_%s_v01' % template), out,
                              {'template': template, 'photos': [{'treatment': 'halftone'}, {'treatment': 'levels'}]})
    report = {'kind': 'splice87/adobe-synthetic-compositing', 'scope': 'prepared only; no native documents or renders yet',
              'source': 'procedural textured landscape, a drawn figure and an ffmpeg test pattern; no photos or personal media',
              'packages': sorted(p.name for p in out.iterdir() if p.is_dir() and p.name != 'media')}
    (out / 'demo.json').write_text(json.dumps(report, indent=2) + '\n')
    return report


def main():
    p=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter);p.add_argument('--out',required=True)
    p.add_argument('--compositing',action='store_true',help='synthetic media and packages for the compositing runbook')
    a=p.parse_args()
    try:print(json.dumps(compositing(a.out) if a.compositing else prepare(a.out),indent=2))
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as e:p.exit(2,str(e)+'\n')


if __name__=='__main__':main()
