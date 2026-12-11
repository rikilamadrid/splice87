#!/usr/bin/env python3
"""motion_render.swift tests (macOS): geo projection and wrap, route draw, the title-after-geo-labels regression,
frame fit in horizontal and vertical. Renders tiny stills and reads them back through ffmpeg. Skips without
swift/swiftc, ffmpeg or macOS.

Manual proof that the title test catches the bug it guards (not run in CI): compile the script from commit c6c7a4a
(before the text-position reset) with MOTION_RENDER_PREFIX_SCRIPT=<that file> and run this test; it must fail
test_title_does_not_move_after_geo_labels."""
import atexit
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/motion_render.swift'

# nothing runs at import: availability is checked in setUpClass and the build folder is made on first use
UNAVAILABLE = next((f'motion_render tests need macOS with swift and ffmpeg ({tool} not available)' for tool in ('swiftc', 'ffmpeg')
                    if platform.system() != 'Darwin' or not shutil.which(tool)), None)
BIN_DIR = None


def compile_renderer(source):
    global BIN_DIR
    if UNAVAILABLE:
        raise unittest.SkipTest(UNAVAILABLE)
    if BIN_DIR is None:
        BIN_DIR = Path(tempfile.mkdtemp(prefix='fe-motion-bin-'))
        atexit.register(shutil.rmtree, BIN_DIR, ignore_errors=True)
    out = BIN_DIR / (Path(source).stem + f'-{abs(hash(str(source)))}')
    r = subprocess.run(['swiftc', '-O', str(source), '-o', str(out)], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f'cannot compile {source}:\n{r.stderr}')
    return out


class Frame:
    """Decoded RGB frame with colour-matched bounding boxes."""

    def __init__(self, png, w, h):
        raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(png), '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
                             capture_output=True, check=True).stdout
        assert len(raw) == w * h * 3, (len(raw), w, h)
        self.w, self.h, self.raw = w, h, raw

    def bbox(self, test):
        xs, ys, n = [], [], 0
        for y in range(self.h):
            row = self.raw[y * self.w * 3:(y + 1) * self.w * 3]
            for x in range(self.w):
                if test(row[x * 3], row[x * 3 + 1], row[x * 3 + 2]):
                    xs.append(x); ys.append(y); n += 1
        return (min(xs), min(ys), max(xs), max(ys), n) if n else None


RED = lambda r, g, b: r > 160 and g < 80 and b < 80          # the title colour #FF0000 on a dark background
YELLOW = lambda r, g, b: r > 200 and g > 200 and b < 90      # the route
MAGENTA = lambda r, g, b: r > 200 and g < 60 and b > 200     # land fill
LIME = lambda r, g, b: g > 200 and r < 90 and b < 90         # marker dots and labels

SQUARE = [[-5, -5], [5, -5], [5, 5], [-5, 5], [-5, -5]]


def feature(name, ring):
    return {'type': 'Feature', 'properties': {'ADMIN': name}, 'geometry': {'type': 'Polygon', 'coordinates': [ring]}}


class RenderCase(unittest.TestCase):
    renderer = None

    @classmethod
    def setUpClass(cls):
        if cls.renderer is None:
            cls.renderer = compile_renderer(SCRIPT)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='fe-motion-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def render(self, layers, still=0, size=(480, 270), frames=30, binary=None, name='spec'):
        spec = {'size': list(size), 'fps': 30, 'frames': frames, 'background': '#000000', 'layers': layers}
        sp = self.tmp / f'{name}.json'
        sp.write_text(json.dumps(spec))
        out = Path(tempfile.mkdtemp(dir=self.tmp))
        r = subprocess.run([str(binary or self.renderer), str(sp), '--still', str(still), '--png', str(out),
                            '--size', f'{size[0]}x{size[1]}'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return Frame(out / f'still_{still:04d}.png', *size)

    def geojson(self, features, name='land.geojson'):
        (self.tmp / name).write_text(json.dumps({'type': 'FeatureCollection', 'features': features}))
        return name


class GeoTests(RenderCase):
    def test_projection_places_a_square_where_the_camera_says(self):
        gj = self.geojson([feature('Near', [[x + 15, y] for x, y in SQUARE])])
        # zoom 2 on a 270 px frame: 5.4 px per degree; centre (15, 0) is the frame centre
        f = self.render([{'type': 'geo', 'geojson': gj, 'view': [15, 0, 2], 'fill': '#FF00FF'}])
        x0, y0, x1, y1, n = f.bbox(MAGENTA)
        ppd = 270 * 2 / 100
        self.assertAlmostEqual((x0 + x1 + 1) / 2, 240, delta=1.5)
        self.assertAlmostEqual((y0 + y1 + 1) / 2, 135, delta=1.5)
        self.assertAlmostEqual(x1 - x0 + 1, 10 * ppd, delta=2)
        self.assertAlmostEqual(y1 - y0 + 1, 10 * ppd, delta=2)

    def test_latitude_scales_longitude_by_cosine_of_the_view_centre(self):
        gj = self.geojson([feature('North', [[x, y + 60] for x, y in SQUARE])])
        f = self.render([{'type': 'geo', 'geojson': gj, 'view': [0, 60, 2], 'fill': '#FF00FF'}])
        x0, y0, x1, y1, _ = f.bbox(MAGENTA)
        self.assertAlmostEqual(x1 - x0 + 1, 10 * 5.4 * 0.5, delta=2)      # cos 60 = 0.5
        self.assertAlmostEqual(y1 - y0 + 1, 10 * 5.4, delta=2)

    def test_antimeridian_square_is_drawn_in_a_pacific_view(self):
        # a ring that crosses 180 the long way round in the file: 170E to 170W
        gj = self.geojson([feature('Fiji', [[170, -10], [-170, -10], [-170, 10], [170, 10], [170, -10]])])
        f = self.render([{'type': 'geo', 'geojson': gj, 'view': [180, 0, 2], 'fill': '#FF00FF'}])
        box = f.bbox(MAGENTA)
        self.assertIsNotNone(box, 'the antimeridian square was skipped in a Pacific-centred view')
        x0, y0, x1, y1, _ = box
        self.assertAlmostEqual(x1 - x0 + 1, 20 * 5.4, delta=2)          # 20 degrees wide, contiguous, not a smear
        self.assertAlmostEqual((x0 + x1 + 1) / 2, 240, delta=1.5)
        self.assertAlmostEqual(y1 - y0 + 1, 20 * 5.4, delta=2)

    def test_antimeridian_square_is_not_smeared_across_an_atlantic_view(self):
        gj = self.geojson([feature('Fiji', [[170, -10], [-170, -10], [-170, 10], [170, 10], [170, -10]])])
        f = self.render([{'type': 'geo', 'geojson': gj, 'view': [0, 0, 1], 'fill': '#FF00FF'}])
        self.assertIsNone(f.bbox(MAGENTA))      # wrapped rings are skipped rather than painted across the frame

    def test_camera_animation_pans_with_cx(self):
        gj = self.geojson([feature('Near', [[x + 15, y] for x, y in SQUARE])])
        layer = {'type': 'geo', 'geojson': gj, 'view': [0, 0, 2], 'fill': '#FF00FF',
                 'animate': {'cx': [{'f': 0, 'v': 0}, {'f': 10, 'v': 15}]}}
        early = self.render([layer], still=0).bbox(MAGENTA)
        late = self.render([layer], still=10).bbox(MAGENTA)
        self.assertAlmostEqual((early[0] + early[2] + 1) / 2, 240 + 15 * 5.4, delta=2)
        self.assertAlmostEqual((late[0] + late[2] + 1) / 2, 240, delta=2)

    def test_highlighted_country_uses_the_highlight_colour(self):
        gj = self.geojson([feature('A', [[x - 8, y] for x, y in SQUARE]), feature('B', [[x + 8, y] for x, y in SQUARE])])
        f = self.render([{'type': 'geo', 'geojson': gj, 'view': [0, 0, 2], 'fill': '#FF00FF', 'highlight': ['B'],
                          'highlightColor': '#00FF00'}])
        left, right = f.bbox(MAGENTA), f.bbox(LIME)
        self.assertLess(left[2], 240)
        self.assertGreater(right[0], 240)

    def test_route_draw_zero_shows_nothing_and_one_reaches_the_end(self):
        route = {'type': 'geo', 'view': [0, 0, 2], 'route': [[-20, 0], [20, 0]], 'curve': 0, 'routeColor': '#FFFF00',
                 'width': 40, 'animate': {'draw': [{'f': 0, 'v': 0}, {'f': 10, 'v': 1}]}}
        self.assertIsNone(self.render([route], still=0).bbox(YELLOW))
        full = self.render([route], still=10).bbox(YELLOW)
        x0, _, x1, _, _ = full
        self.assertLessEqual(x0, 240 - 20 * 5.4 + 2)
        self.assertGreaterEqual(x1, 240 + 20 * 5.4 - 2)                  # the end marker is at +20 degrees
        half = self.render([route], still=5).bbox(YELLOW)
        self.assertAlmostEqual(half[2], 240, delta=8)                    # linear draw, head near the middle

    def test_markers_appear_with_their_own_frame(self):
        layer = {'type': 'geo', 'view': [0, 0, 2], 'color': '#00FF00', 'routeColor': '#00FF00',
                 'markers': [{'at': [0, 0], 'label': 'HERE', 'f': 5}]}
        self.assertIsNone(self.render([layer], still=4).bbox(LIME))
        self.assertIsNotNone(self.render([layer], still=20).bbox(LIME))


class TitleTests(RenderCase):
    TITLE = {'type': 'text', 'text': 'CHAPTER ONE', 'font': 'Helvetica Neue', 'size': 90, 'color': '#FF0000',
             'position': [0.5, 0.78], 'align': 'center'}

    def geo_with_labels(self):
        gj = self.geojson([feature('Near', [[x, y] for x, y in SQUARE])])
        return {'type': 'geo', 'geojson': gj, 'view': [0, 10, 3], 'fill': '#202020', 'color': '#00FF00',
                'routeColor': '#00FF00', 'route': [[-6, 4], [6, 9]],
                'markers': [{'at': [-6, 4], 'label': 'ORIGIN', 'sub': 'start'}, {'at': [6, 9], 'label': 'DEST', 'sub': 'end', 'align': 'left'}]}

    def title_boxes(self, binary=None):
        alone = self.render([self.TITLE], size=(960, 540), binary=binary, name='alone').bbox(RED)
        after = self.render([self.geo_with_labels(), self.TITLE], size=(960, 540), binary=binary, name='after')
        return alone, after.bbox(RED), after

    def assert_same_box(self, binary=None):
        alone, after, frame = self.title_boxes(binary)
        self.assertIsNotNone(alone)
        self.assertIsNotNone(frame.bbox(LIME), 'the geo labels did not render, so the test proves nothing')
        self.assertIsNotNone(after, 'the title vanished after geo labels')
        for a, b in zip(alone[:4], after[:4]):
            self.assertAlmostEqual(a, b, delta=1, msg=f'title moved after geo labels: {alone} vs {after}')

    def test_title_does_not_move_after_geo_labels(self):
        self.assert_same_box()

    def test_title_in_frame_horizontal_and_vertical(self):
        for size in [(480, 270), (1080, 1920)]:
            with self.subTest(size=size):
                x0, y0, x1, y1, _ = self.render([self.TITLE], size=size).bbox(RED)
                self.assertGreaterEqual(x0, 4)
                self.assertGreaterEqual(y0, 4)
                self.assertLessEqual(x1, size[0] - 5)
                self.assertLessEqual(y1, size[1] - 5)
                self.assertAlmostEqual((x0 + x1 + 1) / 2, size[0] / 2, delta=size[0] * 0.01)
                self.assertAlmostEqual((y0 + y1 + 1) / 2, size[1] * 0.78, delta=size[1] * 0.05)

    def test_text_left_and_right_aligned_stay_inside_the_frame(self):
        for align, pos in (('left', 0.05), ('right', 0.95)):
            with self.subTest(align=align):
                t = dict(self.TITLE, align=align, position=[pos, 0.5])
                x0, _, x1, _, _ = self.render([t], size=(1080, 1920)).bbox(RED)
                self.assertGreaterEqual(x0, 0)
                self.assertLessEqual(x1, 1079)


class PhotoOrientationTests(RenderCase):
    def test_a_photo_stored_sideways_is_drawn_upright(self):
        # native build 2026-12-11: a phone JPEG stored sideways (EXIF orientation 6) rendered rotated in studies
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import jpeg_fixtures as J
        stored = J.halves(cols=8, rows=4)                          # stored 64x32: red left half, blue right half
        for orientation, red_first in ((1, 'x'), (6, 'y')):       # 6: rotate 90 degrees clockwise to display
            with self.subTest(orientation=orientation):
                name = f'side{orientation}.jpg'
                (self.tmp / name).write_bytes(J.jpeg(stored, exif_payload=J.exif(orientation=orientation)))
                f = self.render([{'type': 'photo', 'image': name, 'rect': [0, 0, 1, 1], 'fit': 'contain', 'border': 0}],
                                size=(270, 270), name=f'photo{orientation}')
                red, blue = f.bbox(RED), f.bbox(lambda r, g, b: b > 160 and r < 80 and g < 80)
                self.assertIsNotNone(red)
                self.assertIsNotNone(blue)
                picture = (min(red[0], blue[0]), min(red[1], blue[1]), max(red[2], blue[2]), max(red[3], blue[3]))
                wide = picture[2] - picture[0] > picture[3] - picture[1]
                self.assertEqual(wide, orientation == 1, picture)
                axis = 0 if red_first == 'x' else 1
                self.assertLess(red[axis + 2], blue[axis], (red, blue))   # red wholly left of (or above) blue


@unittest.skipUnless(os.environ.get('MOTION_RENDER_PREFIX_SCRIPT'), 'set MOTION_RENDER_PREFIX_SCRIPT to the pre-fix script to prove the title test catches it')
class PreFixProof(TitleTests):
    """Runs the title comparison against an older renderer; expected to FAIL on c6c7a4a, so it is opt-in."""

    @classmethod
    def setUpClass(cls):
        cls.renderer = compile_renderer(os.environ['MOTION_RENDER_PREFIX_SCRIPT'])
        super().setUpClass()


if __name__ == '__main__':
    unittest.main(verbosity=2)
