# Optional procedural web backend

A third way to make a graphic, next to the motion kit (Swift renderer) and Adobe: a small HTML page that draws any
moment t, rendered frame by frame in the Google Chrome already on this Mac. It never replaces the other two, and no
other SPLICE87 feature needs it.

## Install (optional)

Needs Node.js 20+, `playwright-core` (pinned in `scripts/web/package.json`) and Google Chrome, or a Chromium already in
a Playwright cache. Nothing downloads a browser.

```sh
npm ci --prefix scripts/web          # optional; node_modules is never committed
python3 scripts/web_render.py check  # exit 0 ready; exit 3 with this hint when something is missing
```

`SPLICE_WEB_BROWSER=/path/to/chrome` picks another executable; `SPLICE_WEB_GPU=1` uses the GPU (faster, but pixels are
only guaranteed identical with the default software raster).

## Isolation

Pages are untrusted code. Chrome runs with its sandbox. A local page is served on loopback from its own folder only
(paths and symlinks leading outside it are refused) and every other request is aborted: no network, no `file://`
reads, so fonts and images must sit in the page folder or be system fonts. An `http(s)` page needs `--allow-remote`
and can then reach only its own origin. The runner lives in its own process group: on a failure it closes Chrome and
kills ffmpeg, and a Python-side timeout stops the whole group.

## Page contract

| Global | Meaning |
|---|---|
| `window.READY = true` | set once fonts and images are loaded |
| `window.render(t)` | draw time t (seconds) completely, whatever was drawn before: no clocks, no animation frames, no CSS transitions |
| `window.DUR` | length in seconds |
| `window.EV` | timed events `[{t, kind, id, label?}]` in the kinds of `timeline.md` |
| `window.TEXTS(t)` | readable text on screen at t: `[{id, text, x0, y0, x1, y1, pass?}]`, viewport pixels; report a line only while it can be read |

`Math.random` is seeded by the runner. Parameters come from the query string (`--q 'k=v&k2=v2'`). Keep pages
self-contained: system fonts, no network.

## Commands

```sh
python3 scripts/web_render.py stills PAGE 1.5 4.2 --out /tmp/look --size 960x540
python3 scripts/web_render.py render PAGE --out graphics/name_v01 [--alpha] [--fps 30] [--size 1920x1080] [--q ...]
python3 scripts/web_render.py events PAGE --timeline editing/page.timeline.json
python3 scripts/web_render.py readcheck PAGE
```

`render` writes `<name>.mov` (ProRes 4444 with alpha with `--alpha`, otherwise ProRes 422 HQ), `manifest.json`,
`events.json` (the page's events as a timeline) and `package.json`, the same `native_build` package shape the motion
kit writes (a `graphics_layers` entry with role gfx), so the movie goes into Premiere or After Effects like kit
graphics. It refuses a used output folder (bump `_vNN`), passes the storage gate and claims its space in the shared
resource ledger while it renders, then runs `readcheck` and records any problem as a warning.

`readcheck` uses `motion_lifecycle.reading_time` (1.0 s + 0.3 s a word), the one reading-time rule in SPLICE87,
on the first stretch each text is fully in frame, and reports text that never fits the frame or leaves the title-safe
area (5 % a side). `pass: true` marks text not meant to be read (it is listed, not timed).

## Demonstrations (original pages)

- `assets/web/kinetic-swiss/`: Swiss-grid kinetic typography: 12-column grid, flush-left type rising through masks,
  hard-cut colour fields; `words=Every frame|has a job;Cut on|the beat`, `alpha=1` for type only.
- `assets/web/crt-overlay/`: a transparent CRT layer for footage: scanlines, phosphor glow, vignette, a slow roll band,
  grain, optional glitches (`glitch=2.5,5.2`), an OSD label, power-on; render with `--alpha`. `bg=1` draws a test
  pattern behind it for previews only.

## Provenance

All code here is original SPLICE87 code (MIT). The page contract follows the public idea of the lemo-opuscar render
tools (MIT code, SecondFirst Pty Ltd t/a LemoLab, inspected at commit 439b98a); no code, documentation text, prompts,
fonts, music, voices or other assets were copied, so no third-party notice is needed. `playwright-core` (Apache-2.0)
is installed on demand and not redistributed; Chrome is the user's own installation.

## Limits

One browser renders frames in sequence: about 6-20 frames a second at 640x360 with software raster, slower at 1080p.
An overlay cannot distort the footage beneath it. WebGL pages are not covered by the determinism guarantee. No web
render has been imported into Premiere in a recorded validation yet.
