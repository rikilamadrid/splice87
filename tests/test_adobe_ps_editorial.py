import json
import re
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import adobe_ps_editorial as ed


def failure_handler(script):
    """The JSX catch block (between the catch and its finally) of a generated Photoshop builder."""
    match = re.search(r'\}\s*catch\s*\(error\)\s*\{(.*?)\}\s*finally\s*\{', script, re.S)
    assert match, 'generated JSX has no catch(error) ... finally block'
    return match.group(1)


def png(path, w=64, h=48):
    def chunk(kind, data):
        body = kind + data
        return struct.pack('>I', len(data)) + body + struct.pack('>I', zlib.crc32(body) & 0xffffffff)
    raw = b''.join(b'\x00' + b'\x80\x40\x20' * w for _ in range(h))
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
                     + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


class EditorialCoverTests(unittest.TestCase):
    def test_build_is_fixed_and_hashed(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            png(root / 'photo.png')
            package = ed.build(root / 'photo.png', root / 'cover_v01', root, {'credit': 'Test credit'})
            script = (root / 'cover_v01' / 'build.jsx').read_text()
            for needle in ('hasUserMask', 'BlendMode.SOFTLIGHT', 'grouped=true', 'Credit line', 'reopen PSD'):
                self.assertIn(needle, script)
            # A failed build closes the document it created, without saving, before rethrowing:
            # a failure leaves no state in Photoshop.
            handler = failure_handler(script)
            self.assertIn('doc.close(SaveOptions.DONOTSAVECHANGES)', handler.replace(' ', ''))
            self.assertLess(handler.index('DONOTSAVECHANGES'), handler.index('throw error'))
            self.assertIn('doc!==null', handler.replace(' ', ''))
            self.assertEqual(ed.load(root / 'cover_v01', root)['script_sha256'], package['script_sha256'])
            (root / 'cover_v01' / 'build.jsx').write_text(script + '// edited')
            with self.assertRaises(ValueError):
                ed.load(root / 'cover_v01', root)

    def test_input_copy_is_bound_by_hash(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            png(root / 'photo.png')
            ed.build(root / 'photo.png', root / 'c', root)
            png(root / 'c' / 'input.png', 65, 48)
            with self.assertRaises(ValueError):
                ed.load(root / 'c', root)

    def test_validation_rejects_unsafe_or_unsupported_values(self):
        for bad in ({'title': 'ONE'}, {'width': 999, 'height': 999}, {'accent': 'red'}, {'wash_opacity': 120},
                    {'focus_x': 2}, {'unknown': 1}, {'label': 'x\ny'}, {'version': 'one'}):
            with self.assertRaises(ValueError, msg=str(bad)):
                ed.validate(bad)

    def test_output_must_stay_inside_the_production_root(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as other:
            root = Path(d)
            png(root / 'photo.png')
            with self.assertRaises(ValueError):
                ed.build(root / 'photo.png', Path(other) / 'c', root)


if __name__ == '__main__':
    unittest.main()


class ReviewRegressionTests(unittest.TestCase):
    def test_resize_is_code_not_comment(self):
        lines = [ln for ln in open(ed.__file__).read().splitlines() if 'photo.resize(' in ln]
        self.assertTrue(lines)
        for ln in lines:
            self.assertEqual(ln.split('photo.resize(')[0].count('//'), 0, 'resize must not sit behind a // comment')

    def test_title_whitespace_rejected(self):
        import adobe_ae
        with self.assertRaises(ValueError):
            adobe_ae.validate('type_stagger', {'title': 'CUT FROM '})
