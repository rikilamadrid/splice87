"""Render any ritual template: a background pass and a transparent content pass per frame.

The opaque H.264 master is content over background; the optional ProRes 4444 carries the content alone with
alpha, for compositing. Both are written under temporary names in the output folder and renamed only after
`encode.verify` confirms the decoded frame count, size, fps and (for ProRes) the alpha channel. Templates implement
`draw_background(canvas, t)`, `draw(canvas, t)` (content), and expose `W`, `H`, `fps`, `duration`; they may set
`self._clock` through `frame()`.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from . import _deps

np = _deps.require("numpy")

from . import encode as E
from . import raster as R


def _content(tpl, fb, t):
    c = fb.begin()
    tpl._clock = t
    tpl.draw(c, t)
    return fb.rgba()


def _background(tpl, fb, t):
    c = fb.begin()
    tpl._clock = t
    tpl.draw_background(c, t)
    return fb.rgba()


def still(tpl, t, out, scale=1.0, alpha=False):
    fb = R.FrameBuffer(tpl.W, tpl.H, scale)
    fg = _content(tpl, fb, t)
    if alpha:
        img = fg
    else:
        bg = _background(tpl, R.FrameBuffer(tpl.W, tpl.H, scale), t)
        img = np.dstack([R.over(fg, bg), np.full(fg.shape[:2], 255, np.uint8)])
    skia = _deps.require("skia")
    skia.Image.fromarray(np.ascontiguousarray(img), colorType=skia.kRGBA_8888_ColorType).save(str(out))
    return Path(out)


def _partial(path):
    """Temporary name in the same folder (same extension, so ffmpeg picks the same muxer)."""
    path = Path(path)
    return path.with_name(f".{path.stem}.partial-{os.getpid()}{path.suffix}")


def render(tpl, out_mp4, out_alpha=None, scale=1.0, audio=None, t0=0.0, t1=None, progress=True):
    """Render to temporary names, verify (decoded frames, size, fps, alpha), then rename into place.

    A failed or unverified render leaves nothing under the final names and raises RuntimeError."""
    t1 = tpl.duration if t1 is None else t1
    fb = R.FrameBuffer(tpl.W, tpl.H, scale)
    fbb = R.FrameBuffer(tpl.W, tpl.H, scale)
    n = int(round((t1 - t0) * tpl.fps))
    finals = [(Path(out_mp4), {"codec": "h264", "alpha": False})]
    if out_alpha:
        finals.append((Path(out_alpha), {"codec": "prores", "alpha": True}))
    temps = [_partial(f) for f, _ in finals]
    start = time.time()
    try:
        w = E.Writer(temps[0], fb.pw, fb.ph, tpl.fps, out_alpha=temps[1] if out_alpha else None, audio=audio)
        try:
            for i in range(n):
                t = t0 + i / tpl.fps
                fg = _content(tpl, fb, t)
                bg = _background(tpl, fbb, t)
                w.write(np.ascontiguousarray(R.over(fg, bg)), np.ascontiguousarray(fg) if out_alpha else None)
                if progress and i % 48 == 0:
                    print(f"  {Path(out_mp4).name}: {i}/{n} frames, {time.time() - start:.1f}s", flush=True)
        finally:
            w.close()
        checks = []
        for tmp, (final, kind) in zip(temps, finals):
            v = E.verify(tmp, {"frames": n, "width": fb.pw, "height": fb.ph, "fps": tpl.fps, **kind})
            v["path"] = str(final)
            checks.append(v)
        bad = [c for c in checks if not c["ok"]]
        if bad:
            raise RuntimeError("render failed verification: " + "; ".join(
                f"{Path(c['path']).name}: {', '.join(c.get('mismatches') or []) or c.get('decode_errors')}"
                for c in bad))
        for tmp, (final, _) in zip(temps, finals):
            os.replace(tmp, final)
    finally:
        for tmp in temps:
            if tmp.exists():
                tmp.unlink()
    return {"frames": n, "seconds": round(time.time() - start, 1), "verify": checks}
