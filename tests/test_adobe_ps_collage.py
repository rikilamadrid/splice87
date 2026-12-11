#!/usr/bin/env python3
"""Synthetic offline collage validation; no Adobe app access."""
import json
import re
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import adobe_ps_collage as collage


def failure_handler(script):
    """The JSX catch block (between the catch and its finally) of a generated Photoshop builder."""
    match = re.search(r'\}\s*catch\s*\(error\)\s*\{(.*?)\}\s*finally\s*\{', script, re.S)
    assert match, 'generated JSX has no catch(error) ... finally block'
    return match.group(1)


def png(path,w=32,h=24):
    def chunk(name,data):
        return struct.pack('>I',len(data))+name+data+struct.pack('>I',zlib.crc32(name+data)&0xffffffff)
    path.write_bytes(b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',w,h,8,2,0,0,0))+
                     chunk(b'IDAT',zlib.compress((b'\0'+b'\x90\x50\x20'*w)*h))+chunk(b'IEND',b''))


class CollageTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.source=self.root/'photo.png';png(self.source)
        self.out=self.root/'graphics'/'collage_v01'

    def build(self,**kwargs):
        return collage.build(self.source,self.out,self.root,**kwargs)

    def fixture_outputs(self):
        self.build()
        (self.out/'collage.psd').write_bytes(b'8BPS\0\1'+b'\0'*6+struct.pack('>HIIHH',4,720,1280,8,3))
        png(self.out/'collage.png',1280,720)
        (self.out/'collage-report.json').write_text(json.dumps({'status':'saved','layers':5,'width':1280,'height':720,'mask':True}))

    def test_build_preserves_source_and_bundles_copy(self):
        original=self.source.read_bytes();p=self.build()
        self.assertEqual(self.source.read_bytes(),original)
        self.assertEqual((self.out/'input.png').read_bytes(),original)
        self.assertEqual(p['input'],'photo.png')
        self.assertFalse((self.out/'collage.psd').exists())
        self.assertEqual(collage.load(self.out,self.root),p)
        script=(self.out/'build.jsx').read_text()
        # A failed build closes the document it created, without saving, before rethrowing:
        # a failure leaves no state in Photoshop.
        handler = failure_handler(script)
        self.assertIn('doc.close(SaveOptions.DONOTSAVECHANGES)', handler.replace(' ', ''))
        self.assertLess(handler.index('DONOTSAVECHANGES'), handler.index('throw error'))
        self.assertIn('doc!==null', handler.replace(' ', ''))

    def test_rejects_bad_inputs_before_output_creation(self):
        for data in (b'invalid',b'\x89PNG\r\n\x1a\n'+b'\0'*4+b'IHDR'+struct.pack('>II',10000,10000)):
            self.source.write_bytes(data)
            with self.assertRaises(ValueError):self.build()
            self.assertFalse(self.out.exists())

    def test_jpeg_dimensions(self):
        source=self.root/'image.jpg'
        source.write_bytes(b'\xff\xd8\xff\xc0'+struct.pack('>HBHHB',8,8,30,40,1)+b'\0'*14)
        self.assertEqual(collage.image_dimensions(source),(40,30,'jpg'))

    def test_unknown_content_and_mask_expression_rejected(self):
        for content in ({'script':'arbitrary()'},{'mask':'true'},{'width':True}):
            with self.assertRaises(ValueError):self.build(content=content)
        self.assertFalse(self.out.exists())

    def test_rejects_source_outside_project(self):
        with tempfile.TemporaryDirectory() as external:
            path=Path(external)/'photo.png';png(path)
            with self.assertRaises(ValueError):collage.build(path,self.out,self.root)

    def test_modified_script_never_runs(self):
        self.build();(self.out/'build.jsx').write_text('arbitrary();')
        with patch('adobe_common.run_script') as transport:
            with self.assertRaises(ValueError):collage.run(self.out,self.root)
            transport.assert_not_called()

    def test_modified_input_never_runs(self):
        self.build();png(self.source,33,24)
        with patch('adobe_common.run_script') as transport:
            with self.assertRaises(ValueError):collage.run(self.out,self.root)
            transport.assert_not_called()

    def test_version_and_schema_never_reach_app(self):
        original=self.build()
        for field,value in (('version','bad'),('app','after-effects'),('schema',1),('copy','../photo.png')):
            (self.out/'package.json').write_text(json.dumps(dict(original,**{field:value})))
            with patch('adobe_common.run_script') as transport:
                with self.assertRaises(ValueError):collage.run(self.out,self.root)
                transport.assert_not_called()

    def test_callback_and_relative_sidecar(self):
        self.fixture_outputs()
        def transport(app,script,out,verify):
            self.assertEqual(app,'photoshop');self.assertFalse((out/'collage.png.splice87.json').exists())
            verify();self.assertTrue((out/'collage.png.splice87.json').exists())
            return 'returned'
        with patch('adobe_common.run_script',side_effect=transport):result=collage.run(self.out,self.root)
        self.assertEqual(result['inputs'],['photo.png','graphics/collage_v01/input.png'])
        self.assertEqual(result['editable_sources'][0],'graphics/collage_v01/collage.psd')

    def test_mask_mismatch_rejected(self):
        self.fixture_outputs()
        report=self.out/'collage-report.json';p=json.loads(report.read_text());p['mask']=False;report.write_text(json.dumps(p))
        with self.assertRaises(ValueError):collage.verify(self.out,self.root)

    def test_no_overwrite(self):
        self.build()
        with self.assertRaises(FileExistsError):self.build()


if __name__=='__main__':unittest.main()
