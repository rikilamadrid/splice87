# Motion vocabulary

The editorial-graphics vocabulary of `scripts/motion_render.swift`: documentary maps, annotations, archival photographs and documents, in the tradition of explainer documentaries. Every primitive is parameterised (colours, fonts, sizes, timing, eases); none is a preset look, so each production sets its own art direction. `references/motion-design.md` covers when and why to use graphics; this file is the property reference. One spec renders at any `--size`.

```
swiftc -O -o motion_render scripts/motion_render.swift          # compile once for repeated renders
./motion_render SPEC.json --png DIR | --mov FILE.mov [--replace] | --still N --png DIR
                          [--size WxH] [--cues FILE.json] [--manifest FILE.json] [--check [--strict]]
```

Example specs, one per primitive, are in `examples/motion/` (fictional shapes; run `examples/motion/make_assets.sh` once to generate the two small images with ffmpeg).

## Conventions

- Positions and `rect` are frame fractions, (0,0) top left. Pixel sizes are for a 1080 short side and scale with the output.
- Animated offsets (`x`, `y`, `cardX`, `cardY`, camera `x`/`y`) are in screen pixels, positive right and down.
- Rotation is degrees, positive clockwise, about the layer's centre. `rotation` is static; animate `rot` (it replaces `rotation`).
- `animate` keys: `{"f": frame, "v": value, "ease": name}`; eases as before (`outBack` gives the settle with overshoot).
- Every layer is drawn between save and restore; clip, alpha, blend, shadow, dash, transform and text position never leak.
- Output is deterministic: the same frame always gives the same pixels (noise is seeded). Unknown fields are ignored; a missing image or GeoJSON, a bad colour, ease, blend or layer type fails before any frame is rendered.

## Common layer properties

| property | meaning |
|---|---|
| `id` | name used in the cue sheet, manifest and safe-area report |
| `opacity` / `animate.opacity` | 0..1 |
| `rotation` / `animate.rot` | degrees about the layer centre (text: its box; geo: the frame) |
| `blend` | `normal` `multiply` `screen` `overlay` `softLight`; a blended layer is drawn on its own surface, then composited as a group |
| `z` | camera depth, default 1 (textures default 0) |
| `effects` | `{glow, blur, shadow}`: see Effects |
| `pitch` | perspective tilt of this layer: see Pitch |
| `sfx` | `{event, cue, gain, on}` sound-design tag copied into the cue sheet (`on` limits it to one event name) |

## Camera and motion blur (spec level)

```json
"camera": {"animate": {"x": [...], "y": [...], "zoom": [...], "rot": [...]},
           "handheld": {"amp": 3, "freq": 1.5, "seed": 4, "rotAmp": 0.2}, "step": 2},
"motionBlur": {"samples": 8, "shutter": 0.5}
```

- Camera `x`/`y` are px at 1080 (the picture moves the opposite way), `zoom` is about the frame centre, `rot` rolls the camera clockwise (the picture turns the other way).
- Applied to every layer scaled by its `z`: 0 is fixed (HUD, titles); under 1 moves less (background); over 1 moves more (foreground parallax). Zoom is scaled as `1 + (zoom - 1) * z`.
- `handheld`: smooth seeded noise, `amp` px, `freq` Hz. `step` (also allowed at spec level) holds the camera for n frames, a stop-motion feel.
- `motionBlur`: n sub-frames across `shutter` (fraction of a frame, centred on the frame), averaged premultiplied. Costs n renders; grain keeps the frame's seed.

## path

`points` (fractions, 2 or more), `smooth` (Catmull-Rom, else polyline), `width` (4), `color`, `cap` (`round` `butt` `square`), `dash` ([on, off] px), animate `draw` (end, 0..1 by length) and `start` (trim start, so a stroke can travel and leave; dashes stay anchored), `arrow` (`end` `start` `both`) with `arrowSize` (px) and `arrowStyle` (`filled` default, `open`): the head rides the drawn tip along the tangent. `wobble` (px), `wobbleWave` (px, default 28), `seed`, `boil` (frames; re-seeds the wobble every n, 0 or absent = static). Also animatable `x`, `y`. Use it for arrows, underlines, brackets, leader lines, scribbles.

```json
{"id":"a","type":"path","points":[[0.1,0.8],[0.4,0.5],[0.8,0.6]],"smooth":true,"width":8,"color":"#e8c25a","arrow":"end","wobble":2,"boil":3,
 "animate":{"draw":[{"f":0,"v":0},{"f":40,"v":1,"ease":"inOutCubic"}]}}
```

### Same-topology path morph

The path's `points` are its frame-zero shape. Add `morph` targets to interpolate corresponding vertices in
order. A target's `f` is an integer after frame zero and before the end of the spec. Frames must increase
strictly. The final target holds. Each segment uses its destination's `ease`. Use `linear` (the default),
`inCubic`, `outCubic` or `inOutCubic`.

```json
{"type":"path","points":[[0.2,0.65],[0.5,0.4],[0.8,0.65]],"width":16,"color":"#e8c25a",
 "morph":[{"f":24,"points":[[0.25,0.5],[0.5,0.2],[0.75,0.5]],"ease":"inOutCubic"}]}
```

Use the same number of normalized `[x,y]` points in every shape and match the positions in the list to the
same parts of the contour. For a closed outline, explicitly repeat the first point at the end of each shape.
The renderer interpolates before smoothing and drawing or trimming the stroke. Preview intermediate frames for
crossings or collapsed segments. This workflow covers a single stroked path with fixed connectivity. Filled
shape changes, holes and automatic vertex matching require a different workflow.

## ellipse

`rect`, `stroke`, `width`, `fill`, animate `draw` (0..1), `startAngle` (degrees clockwise from 12 o'clock), `cw` (default true), `overshoot` (turns past the start, e.g. 0.12: a hand-drawn loop), `drift` (radius growth over the stroke, default 0.06 with overshoot), `wobble`, `wobbleWave`, `boil`, `seed`, `cap`.

```json
{"type":"ellipse","rect":[0.3,0.35,0.4,0.3],"stroke":"#ff5a4a","width":8,"overshoot":0.12,"wobble":2,"animate":{"draw":[{"f":0,"v":0},{"f":30,"v":1,"ease":"outCubic"}]}}
```

## rect

`rect`, `color` (fill), `radius` (px), `stroke` + `strokeWidth` (outline; with no `color` it is outline only), `skew` (degrees, tops lean right when positive: a highlighter sweep), animate `reveal` (0..1) with `revealFrom` (`left` default, `right`, `top`, `bottom`, `center`). Animatable `x`, `y`, `scale`.

```json
{"type":"rect","rect":[0.28,0.44,0.44,0.12],"color":"#ffe14d","skew":-8,"radius":6,"blend":"multiply","animate":{"reveal":[{"f":0,"v":0},{"f":20,"v":1}]}}
```

## photo

An image on a print: `image`, `rect` (the whole card, border included), `fit` (`cover` default, `contain`), `focus` [fx, fy] (the point of the image, 0..1 from top left, kept in view when cropping; with `contain` it positions the image), `border` px (all sides) and `borderBottom` px (default: `border`, plus room for the caption), `borderColor` (also the letterbox colour), `shadow` `{blur, offset:[x,y], opacity, color}` (the offset is not rotated with the card), `caption` with `captionFont`, `captionSize`, `captionColor`, `captionAlign` (shrinks to fit the card, never clips), `rotation`.

Moving footage in the window: `frames` (a 1-based image sequence, `"dir/%05d.jpg"`), `frameStart` (the render frame showing frame 1) and `frameCount`; before `frameStart` frame 1 shows, after the last frame it holds. The sequence follows the integer render frame (not the camera `step`), so footage plays in real time; `image` stays the poster.

Animatable inside the window: `scale`, `x`, `y` (a push or drift). Whole card: `cardX`, `cardY` (px), `cardScale`, `rot`. A drop-in that settles: `cardY` from -900 to 0 with `outBack`, `rot` from -14 to -4.

```json
{"id":"card","type":"photo","image":"plate.png","rect":[0.3,0.12,0.4,0.62],"border":26,"caption":"Archive plate","shadow":{"blur":34,"offset":[10,22],"opacity":0.4},
 "animate":{"cardY":[{"f":0,"v":-900},{"f":16,"v":0,"ease":"outBack"}],"rot":[{"f":0,"v":-14},{"f":18,"v":-4,"ease":"outBack"}]}}
```

## image

A plain picture in a window: `image`, `rect` (the window, fixed), `scale` (1 = the picture just covers the window; it never shows letterbox), `opacity`, `rotation`. Animatable `x`, `y` and `scale`.

`x` and `y` move the **picture inside the window**, in the same px-at-1080p units as everywhere else (positive `y` moves the picture up); they never move the window, which stays at `rect` and clips. Before this was fixed (Unreleased) the window moved by `x`/`y` as well, so a drift travelled twice as far and its clip edge slid with it. A spec that animated `x`/`y` on an `image` layer and was tuned against the old picture now drifts half as far: double the keys to get the old travel back, and check the picture still covers the window (a drift larger than the overscan of `scale` shows the window's background at an edge). To move the window itself use a `rect` with keyed position, or a `photo` layer (`cardX`, `cardY`).

## Scrim under type on footage (`study_compose.py`, video item `scrim`)

EXPERIMENTAL (render-validated only). A black gradient between the footage and a kit overlay, so type stays readable on a bright shot without a plate. It is a property of a `video` item in a study_compose spec, not of a kit layer: `"scrim": {"side": "bottom", "strength": 0.5, "from": 0.3, "from_s": 0.5, "to_s": 7.3, "ramp_s": 0.5}`.

- `side` (`bottom` default, `top`, `left`, `right`), `strength` (0 to 0.9, the darkest the gradient gets) and `from` (0 to 1, how far across the frame the gradient starts) shape it in space.
- `from_s` and `to_s` (seconds inside the clip, default the whole clip) are the window in which it is there, and `ramp_s` (default 0.5 s) is the ease in at `from_s` and out at `to_s`. Give them the times the type is on screen, so the picture is not greyed before the title arrives or after it has left. Leaving them out keeps the whole-clip scrim with no ramps.
- The window must sit inside the clip and be at least two ramps long, or the render is refused. The values used are written to the compose record.

## texture

`kind`: `paper` (static, cached: `color`, `amount` 0..1, `seed`; fibres, fine noise and low-frequency mottling), `grain` (re-seeded every frame: `amount` strength, `size` px; mid-grey noise under `overlay`/`softLight`/`multiply`/`screen`, signed light and dark specks under `normal`), `vignette` (`amount`, `softness`, `color`), `image` (`image`, `mode` `tile` | `stretch`, `tileScale`). Pair with `blend`. All procedural, no assets.

```json
{"type":"texture","kind":"paper","color":"#e9dfc6","amount":0.55},
{"type":"texture","kind":"grain","amount":0.5,"blend":"overlay"},
{"type":"texture","kind":"vignette","amount":0.55,"softness":0.7}
```

## text (additions)

`lines` (array, instead of `text`) with `leading` (line height as a multiple of size, 1.2); `maxWidth` (fraction of the frame width: the type scales down to fit, never clips, and the renderer warns when it does); `staggerBy` (`glyph` default, `word`, `line`) with `stagger`; animate `chars` (characters visible, for a typewriter) with `cursor` (a string such as `_` or `|`) and `cursorBlink` (frames); `case` (`upper`, `none`); `box` `{color, padding:[x,y], radius, revealFrom}` is a label plate behind the text, revealed by animate `boxReveal` (0..1). Animatable `scale`, `rot`, `reveal`, `fade`, `tracking`.

```json
{"id":"t","type":"text","lines":["The border was drawn","in one afternoon"],"align":"left","position":[0.12,0.45],"maxWidth":0.76,
 "box":{"color":"#1c6b5a","padding":[28,16],"radius":10},"animate":{"boxReveal":[{"f":0,"v":0},{"f":16,"v":1}]}}
```

## geo (additions)

| property | meaning |
|---|---|
| `projection` | `equirect` (default) or `ortho`: a globe centred on `cx`/`cy`, far hemisphere culled, `zoom` scales the radius (1 = 90% of the frame height) |
| `sphere` | `{fill, stroke, width}` the globe disc (ortho) |
| `graticule` | `{step, color, width, over}` lines every `step` degrees; `over: true` draws above the land |
| `raster` | `{image, bounds:[west,south,east,north], opacity}` an image placed by its bounds in the same camera, under the vectors; equirect only. Animate `rasterOpacity` to cross-fade satellite to map |
| `routes` | `[{points, color, dash, curve, width, drawKey, kind}]`; `drawKey` defaults to `draw`, `draw2`, `draw3`..; `kind` `actual` (default) or `symbolic` (dashed by default, recorded as symbolic in the cue sheet and manifest). The single `route` still works. On a globe routes follow great circles |
| `areaLabels` | `[{at, text, f, dur, size, tracking, color, font}]` letter-spaced names that fade in, tracking settling |
| animate `hi` | 0..1 blends `fill` to `highlightColor` on the `highlight` countries instead of popping |
| `highlightGlow` | `{color, radius, intensity}` a glow behind the highlighted countries, over the basemap |
| `routeGlow` | `{color, radius, intensity}` a glow behind each route (neon line) |
| `rasterAdjust` | `{saturation, brightness, contrast, tint}` re-colours the raster: saturation 1 = unchanged, brightness added (0..1 of white), contrast about mid-grey, `tint` multiplies (a hex colour). One relief image can look sand-gold, grey-pink or dark blue. Assumes an opaque raster |
| animate `borderDraw` | 0..1 traces the highlighted outlines on (`highlightStroke`, `highlightWidth`) |

```json
{"type":"geo","projection":"ortho","geojson":"isles.geojson","view":[0,5,1],"sphere":{"fill":"#10283c"},"graticule":{"step":15,"color":"#6f9bb844"},
 "fill":"#2d4b3e","highlight":["Eastmark"],"highlightColor":"#d9a441","routes":[{"points":[[-12,22],[22,10]],"kind":"symbolic"}],
 "animate":{"hi":[{"f":0,"v":0},{"f":30,"v":1}],"draw":[{"f":0,"v":0},{"f":40,"v":1}]}}
```

## Effects (any layer)

The layer is drawn on its own surface, then processed on the CPU (vImage box passes, no GPU: identical output every run), then composited with its `blend`.

- `effects.glow` `{color, radius, intensity, core, coreColor}`: an outer glow from the layer's own alpha (`radius` px at 1080 is the blur sigma; `intensity` above 1 repeats the glow to brighten it). `core` (0..1) adds a wash of `coreColor` (default white) inside the shape for a neon core. Use on highlighted regions, neon route lines, titles.
- `effects.blur` (px) or animate `blur`: blurs the whole layer; animate it for rack focus and depth separation.
- `effects.shadow` `{blur, offset:[x,y], opacity, color}`: a drop shadow for any layer.

```json
{"type":"text","text":"Glow","effects":{"glow":{"color":"#ff2080","radius":14,"intensity":2,"core":0.5}},"animate":{"blur":[{"f":0,"v":12},{"f":20,"v":0}]}}
```

## Pitch and tilt-shift (map camera pitch)

`pitch` on a layer, or at spec level (the whole composited frame, background laid down again behind it): degrees, or `{"deg", "animate":[keys], "distance", "tiltShift", "haze"}`; a layer may also animate `pitch` in its own `animate`. The frame tilts about its horizontal centre line: the far (top) edge recedes and narrows, the bottom stays on the frame edge. `distance` is the camera distance in frame heights (default 1.5; smaller is stronger perspective).

- `tiltShift` `{focus, width, maxBlur}`: the miniature depth-of-field look. `focus` (0..1 from the top, default 0.65) is the centre of the sharp band, `width` its height as a fraction of the frame (0.25), `maxBlur` the blur in px at 1080 (12) reached away from the band. Works without tilt (`deg` 0).
- `haze` `{color, amount, reach}`: a wash toward the horizon (top), fading out `reach` of the way down (0.6), only over drawn pixels.

```json
"pitch": {"deg": 45, "animate": [{"f":0,"v":0},{"f":40,"v":45,"ease":"inOutCubic"}], "tiltShift": {"focus": 0.6, "width": 0.2, "maxBlur": 10}, "haze": {"color": "#a0b0c0", "amount": 0.5}}
```

## Safe-area check

`--check` prints, per text layer and frame range, any glyph box outside title-safe (90% of the frame, or `"safe": 0.9` in the spec) at the rendered `--size`, accounting for scale, rotation, per-glyph motion, the label plate and the camera. `--strict` implies `--check` and exits 2 on any violation (nothing is rendered). Run it for the horizontal and the vertical version of every graphic. `maxWidth` text passes in both.

```
VIOLATION text layer "t1" frames 0-59: glyph box x -12..388, y 130..180 outside title-safe (left by 36 px)
title-safe check: 1 violation(s)
```

## Cue sheet (`--cues FILE.json`)

The contract with sound-design placement. Stable: new fields may be added, existing ones keep their meaning. Frames are the spec's frames (not scaled by `--size`).

```json
{"version": 1, "fps": 30, "frames": 90, "size": [1920, 1080],
 "events": [{"frame": 10, "t": 0.3333, "layer": "arrow", "index": 0, "type": "path", "event": "draw-start",
             "sfx": {"event": "pen-stroke", "cue": "draw", "gain": -8}}]}
```

Each event: `frame` (number), `t` (seconds), `layer` (the layer `id`, or null), `index` (position in `layers`, -1 for the camera), `type` (layer type or `camera`), `event`, optional `sfx` (the layer's tag; limited by `sfx.on`), and extras. Sorted by frame, then layer index, then event name.

| event | layers | frame | extras |
|---|---|---|---|
| `draw-start`, `draw-end` | path, ellipse; geo routes and `borderDraw` | start and end of each run of movement in `draw` (`start` is not a draw) / the route's `drawKey` / `borderDraw` | geo route: `route` (0-based), `kind` (`actual` / `symbolic`); borderDraw: `what: "borderDraw"` |
| `marker` | geo | the marker's `f` (0 if absent) | `label` |
| `land` | photo, image, text, ellipse, rect | last key of `cardY`, `cardScale`, `y`, `scale` where the motion settles (staggered text: plus the stagger of its last unit); one event per distinct frame | `props` |
| `reveal-start` | text, rect | start of each run where `reveal` (or the text `boxReveal`) increases | `what: "box"` for the plate |
| `exit` | any | the key at which `opacity` or `fade` reaches 0 after being above 0 | |
| `camera-move-start`, `camera-move-end` | camera | start and end of each merged run of movement in camera `x`/`y`/`zoom`/`rot` (handheld excluded) | |

## Manifest (`--manifest FILE.json`)

`{version, size, fps, frames, layers:[{index, type, layer, routes:[{index, kind, drawKey, points}], asset}], assets, fonts, warnings}`: what the render used, including route kinds and any `maxWidth` or font warnings.

## Photo compositing techniques (and where to build them)

Techniques proven in a production, named so that a plan can ask for them; pick the cheapest tool that gives an equal frame.

| technique | how | build it in |
|---|---|---|
| registered pair | a photograph and its alpha cutout as full-image layers with identical scale/centre keys: out-of-bounds, lift, ink pass (halftone between photo and true-colour cutout) | Premiere, two tracks with identical keys; AE `registered_pair` when the layers must scale apart |
| 2.5D parallax | the cutout scales 2-5 % more than its photograph about a pinned face | AE `registered_pair` (anchor at the pivot) |
| type between | a word on a layer between the photograph and its cutout | AE `registered_pair` with `type_between` |
| crop reveal | reveal down/up/right = animate Crop Bottom/Top/Right from (100 - opposite base crop) to the base cover-fit crop | Premiere Crop keys (hard edge); AE `mask_reveal` for rounded, feathered or iris edges |
| footage in letters | footage through a text or shape matte | AE `track_matte` |
| print to moment | footage inside a print's window, pushing to full frame | AE `footage_window` |
| beat collage, contact strip | prints landing on a beat grid, or in an equal-width strip | Premiere box items; AE `photo_collage` when the collage must stay one editable comp |
| freeze to print | a freeze-frame hold that shrinks to a printed card, a mount PNG with the same keys underneath | Premiere (freeze hold plus re-based motion keys) |

Keep picture tiers fixed (paper/mounts, footage/base photos, ink/insets/type, cutouts/prints/labels) so z-order never depends on start order. The AE recipes and their honest status are in `references/adobe-ae-compositing.md`.

## Limits

`raster` is equirect only; on a globe it is ignored with a warning. Large world rasters (e.g. 10800x5400 shaded relief) are decoded once, kept as a half-size pyramid (adjusted per level on first use) and only the visible crop is drawn each frame: about 1 s to decode, a few ms per 1080p frame after. Halve very large files for 4K-wide renders only if memory matters (the full decode is about 230 MB). The camera is 2D (zoom, pan, roll). Ortho land outlines are clipped at the horizon; very large polygons that wrap the whole visible side may fill imperfectly. `contain` photos need a `borderColor` that suits the letterbox.
