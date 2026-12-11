# Motion design

Use this when a film needs titles, chapter cards, lower thirds, maps, split screens, animated photographs, borders or textures. Read `references/premiere.md` first for what the connector can do. Background, sources and the renderer comparison: `~/.splice87/research/motion-design.md`.

Graphics serve the film. One idea per graphic. If removing it loses nothing, remove it. "None" is a valid motion-graphics vocabulary for a treatment.

## Choose the simplest tool that works

1. **Native Premiere element**, editable in the timeline: fades, position and scale keyframes on clips, split screens by cropping and positioning, photo moves, `.mogrt` templates if the director has one. Verified in `references/premiere.md`: static position and scale through `set_clip_transform`, and volume keyframes. Unverified there: transform and opacity keyframes through `time`, and cropping (no crop tool is listed). Test either on a sandbox clone before relying on it.
2. **Static PNG plus Premiere keyframes:** the connector's `add_text` title, or a still rendered here, moved and faded in Premiere. Keep its full spec in `editing/titles.md`.
3. **The native renderer** (`scripts/motion_render.swift`) when the animation is inside the graphic: masked text reveals, per-letter stagger, tracking animation, line draws, animated plates, photo windows.
4. **Remotion**, not installed. Ask the director before installing it, and only if a wanted graphic needs dense kinetic type, 3D or perspective, tile maps or an existing SVG or Lottie asset, or a native spec has failed twice. Motion Canvas is rejected: no command-line render and no alpha movie export.

## The native renderer

Nothing to install; it uses macOS frameworks through the Swift already on this Mac.

```
swift scripts/motion_render.swift SPEC.json --still 48 --png OUT/stills        # check one frame first
swift scripts/motion_render.swift SPEC.json --mov OUT/name_1920x1080.mov       # ProRes 4444 with alpha; refuses an existing file
swift scripts/motion_render.swift SPEC.json --size 1080x1920 --mov OUT/name_1080x1920.mov
swift scripts/motion_render.swift SPEC.json --png OUT/png                      # PNG sequence fallback
```

The JSON spec is the editable source of the graphic. Keep it in `<project root>/graphics/<name>/` next to its renders, and record it in `editing/titles.md`. To change a graphic, edit the spec and render to a **new file name** for each revision (`name_v02_1920x1080.mov`), then import it fresh and replace the clip in Premiere. A render overwritten in place is not picked up: in the 2026-11-26 sandbox the stale render reached `export_sequence` itself, not just frame exports, so check a revised graphic in the exported file (`scripts/title_hold.py` for a title's hold and exit). Relinking to the same name is untested. Never paint over a render.

`--mov` refuses a path where a file already exists; `--replace` overrides that for an earlier render of the same graphic that has not been imported (the new movie is swapped in only when complete). The renderer refuses any output (`--mov`, `--png`, `--still`) inside a folder whose name contains "footage", also through a symlink.

Spec in brief (full list in the script header):

- `size`, `fps`, `frames`, `background` (`null` for transparent), `layers`.
- Positions are fractions of the frame from the top left. Sizes and offsets are pixels at a 1080-pixel short side and scale with the output.
- Layers: `text` (font, size, tracking, color, position, align, `stagger` in frames per letter, `mask` to reveal by sliding from behind its own box), `line` (from, to, width), `rect` (plates and bars), `image` (a photo inside a fixed window).
- `animate`: keyframes for `opacity`, `fade`, `x`, `y`, `scale`, `reveal`, `draw`, `tracking`, each `{"f": frame, "v": value, "ease": name}`. Eases: `linear`, `inCubic`, `outCubic`, `inOutCubic`, `outQuart`, `outExpo`, `outBack`, or `bezier(x1,y1,x2,y2)`.
- **Exits: use `fade`.** On staggered text `opacity`, `x` and `y` are delayed per letter, so an exit written with them finishes late (stagger × letter count frames after its last key) and can run past the end of the graphic. `fade` applies to the whole layer and is never staggered. The first sandbox card had exactly this fault: label and rule faded, the title did not.
- A worked example: `~/Movies/_prmcp-sandbox/graphics/chapter-card/chapter-card.json`.

Checked on 2026-11-26 in the sandbox: a 96-frame 1920×1080 card renders to PNG and ProRes together in 4.9 s on the first run, which includes compiling the script; quote timings only after the first compile, and per resolution. The movie is ProRes 4444, `yuva444p12le`, tagged BT.709, exactly 30 fps and 96 frames, and matches the PNG sequence frame for frame (alpha and colour, 67 dB or better). Alpha is straight. Missing fonts fall back silently in CoreText; the script prints a warning, so read its output.

Checked in Premiere 26.3 on 2026-11-26 (sandbox sequence, card on V2 over picture): the movie imports as "Straight Alpha", composites with clean edges, is frame-accurate (Premiere's frame at 1.5 s matches renderer frame 30 because the card starts at 0.5 s on the timeline: sequence time minus clip start, times 30) and keeps its colours within one code value (`#C9A46A` read back as `#C8A36A`). Do not make ProRes alpha with FFmpeg for Premiere without testing: an Adobe bug report (acknowledged, reported on Premiere 26.5.2 and 27.1 beta on macOS 27; not tested here on 26.3) says such files import opaque on Apple Silicon.

Not checked yet:

- A full patch card (white, black, mid grey, saturated colours, a soft 50% shape) through import and H.264 export. Only two colours over black were compared.
- PNG sequence import through the connector (`importAsNumberedStills`). If used, set the clip's frame rate to 30 with Interpret Footage.
- The portrait and square renders inside portrait and square sequences.

Limits: no blur, glow, 3D, path animation or tile maps. One line per text layer; stack lines as separate layers. Use one delivery format (ProRes or PNG) per film, because Premiere may treat stills and video differently in colour.

## Maps: the `geo` layer

For geography that carries the story: a country highlighted, a journey drawn across a map, a camera move from world to region. Not for decoration, and not when a still map the director provides says it better.

```json
{"type":"geo","geojson":"countries.geojson","view":[10,20,1],"fill":"#1c1c1c","stroke":"#333333","highlight":["Chile"],"highlightColor":"#C9A46A",
 "route":[[-70.6,-33.4],[-43.2,-22.9],[2.3,48.9]],"curve":0.18,"routeColor":"#C9A46A","color":"#F2EDE4","width":3,"dash":[6,6],
 "markers":[{"at":[-70.6,-33.4],"label":"ORIGIN","sub":"start"},{"at":[2.3,48.9],"label":"DESTINATION","align":"left","f":60}],
 "labelFont":"Helvetica Neue","labelSize":26,
 "animate":{"cx":[{"f":0,"v":10},{"f":90,"v":-40,"ease":"inOutCubic"}],"zoom":[{"f":0,"v":1},{"f":90,"v":2.5}],"draw":[{"f":10,"v":0},{"f":80,"v":1}]}}
```

- **Data.** `geojson` is a file of Polygon or MultiPolygon features (Natural Earth 1:110m or 1:50m countries work), relative to the spec or absolute. Names for `highlight` are read from `ADMIN`, `NAME`, `name` or `admin`. Keep the file with the spec; it must be openly licensed. A missing or non-GeoJSON file stops the render.
- **Camera.** `view` is `[centre lon, centre lat, zoom]`; zoom 1 puts 100 degrees of latitude in the frame height, so zoom 2 shows 50. Animate `cx`, `cy` and `zoom` for pans and pushes (`inOutCubic` reads as a camera). `opacity` fades the layer.
- **Route.** Arcs between consecutive `[lon, lat]` points; `curve` lifts them to the left of travel (0 = straight). `draw` 0..1 traces the route by projected length, so the speed on screen is constant whatever the segment lengths; a solid head dot travels with it. `dash` is `[on, off]` in pixels at a 1080 short side. `routeColor` (falls back to `color`).
- **Markers.** A dot, a ring that settles onto it, a label and an optional smaller `sub` line, with a soft halo in the background colour so labels survive over light land. A marker appears at its own `f` (default 0); it is not tied to the route head, so give each a frame matching the draw. `align` is `right` (default) or `left` of the dot.
- **Projection.** Equirectangular, longitude scaled by cos(latitude of the view centre), so a regional view keeps its shapes; it is not Mercator or any equal-area projection and distorts near the poles. Longitude wraps the shortest way round, so a Pacific-centred view (`cx` near 180) draws a world, a route or a country that crosses the antimeridian.
- **Limits.** Rings that still jump more than 0.8 frame widths after wrapping (a polygon that crosses the antimeridian the long way in a view centred far from it) are skipped, not smeared; split such countries at 180 in the data if they must show. Holes depend on ring winding (all rings go into one nonzero-fill path; untested), labels are not kept inside the frame, no tile or satellite maps, no labels for countries. Every marker label needs a font that exists; check the console for a fallback warning.
- **Titles after a map.** Text layers draw correctly after a geo layer; `tests/test_motion_render.py` guards it (an earlier version left the text position moved by the last marker label, so a following title was missing or offset). Keep that test passing when touching the renderer.

## Art direction: fix once per film

Write a short style sheet in `editing/titles.md` before making any graphic, then derive every graphic from it:

- At most two typefaces and three sizes. Choose the typeface first; it should belong to the world of the film.
- Off-white (about 235–245, not 255), near-black, and one accent colour taken from the footage.
- One reveal style, one family of easing curves, one direction logic. Match a graphic's direction to the movement in the shot under it.
- Margins and a grid for each format.
- Decide graphics against the music: entrances land on a beat, a phrase or a cut. An ease-out entrance starts on the beat; it does not end on it.

Build the title, one lower third and one marker first and show the director stills before animating the rest.

## Motion defaults at 30 fps

Starting points from general practice, to tune by eye with the director. They are not measured from any designer's work.

| Item | Default |
|---|---|
| Entrance | 15–20 frames, `outCubic` or `outQuart` |
| Exit | 10–12 frames, `inCubic`, or cut with the shot |
| Move from A to B, full-frame wipe | 20–30 frames, `inOutCubic` |
| Opacity-only change | 6–9 frames |
| Stagger | 2–3 frames between lines, 2 between words, 1 between letters; whole cascade 15 frames at most |
| Text slide | 24–60 px, from behind a mask |
| Photo push | 3–6% scale over the whole clip, linear |
| Hold after settling | at least 45 frames, or words ÷ 3 seconds plus 15 frames |
| Overshoot (`outBack`) | an optional playful accent; assess readability and tone |

These are restrained starting values, not aesthetic prohibitions. Anticipation, overshoot and elastic type can express humour or rhythm when motivated; preserve reading time and a coherent motion vocabulary.

## Layout and legibility

| Format | Keep text inside | Sizes |
|---|---|---|
| 16:9, 1920×1080 | 96 px from the sides, 80 px from top and bottom; nothing essential in the lowest 120 px or the bottom-right corner | title 96–160 px, lower-third name 44–56, minimum 28 |
| 9:16, 1080×1920 | x 90–990, y 270–1250; titles inside the central 1080×1350 | title 90–140 px on stacked lines, minimum 40 |
| 1:1, 1080×1080 | 72 px margins | as 16:9, checked at phone size |

The 9:16 figures are a cautious reading of third-party guides, because Instagram publishes no official safe zones. Check the Reel in the app preview. Every component of one film (titles, state or chapter cards, stamps, maps) uses this **one** mask: a component keeping its own constants is how a card ends up at 80–98 % of the height, in the caption zone.

**Nothing before the entrance.** No part of a layer, including its shadow, glow or ink pool, is drawn before its entrance or after its exit; a blurred shadow of unrevealed text reads as a ghost. Check exported frames just before each entrance, and check every overlay on the export over its whole on-screen time, across cuts, against faces and signs.

Recompose for each format; never scale a 16:9 graphic into 9:16. `--size` renders the same spec at another shape, which is right for centred single lines only. The sandbox chapter card at 104 px nearly touches the edges at 1080 wide: for portrait, give it its own spec with stacked lines or a smaller size. Legibility comes from a darker shot, a better placement, or a soft local scrim shaped to the letters with a fine contour (see "Text on footage" below), not from offset drop shadows, boxes, bands or heavy strokes.

## Element recipes

| Element | Use when | Avoid when | Restrained default |
|---|---|---|---|
| Title, chapter card | the film has parts, or needs a name | it would interrupt a moment | small tracked label, thin rule drawing 26 frames, title rising from a mask with 1-frame letter stagger; over black or a held shot |
| Kinetic typography | words carry the idea and there is no voice | there is speech or busy picture | one phrase at a time, word stagger, cut with the music's phrases |
| Lower third | a person or place needs naming once | everyone is already known | two lines, left aligned on the grid, optional thin plate; 18 frames in, hold, 12 out |
| Location marker, map | geography is part of the story | it is decoration | a dot with one small `outBack` pop and a label; routes as a line draw over a still map the director provides |
| Split screen, multi-panel | two things happen at once, or a comparison | to fit more footage in | native Premiere crop and position; panels on the grid, equal gutters, `inOutCubic` 24 frames |
| Animated photographs, contact sheets | stills are part of the material | the still adds no change of viewpoint, time or meaning | `image` layer in a fixed window, 3–6% push, straight cuts between photos |
| Graphic match transition | two shots share a shape or direction | the match is forced | usually a straight cut on the matching frames; a graphic only if a shape must bridge them |
| Film borders, textures | the treatment is analogue or archival | as a default look | a purposeful border or lawful texture; evaluate scale, intensity and consistency within the chosen passage |
| Text reveal, mask | any title | — | `mask: true` with a `y` slide, or `reveal` for a wipe |
| Logo, brand graphic | a brand film with supplied assets | personal films | the supplied artwork as an `image` layer, fade and small scale settle |
| Product, software demo graphic | pointing at part of a screen | — | `rect` highlight and a `line` callout drawing on, then a label |

Rows that say "native Premiere" are built in Premiere, not rendered. Generated graphics go to a video track above the picture, on their own track so they are easy to replace.

## Text on footage: local ink pool, phone-size maths, measured contrast

Use for titles, cards, dates and captions over footage that can be bright, in films watched on phones. Not needed on a flat designed ground. If a title still fails on a very bright shot, change the placement or the shot first.

**The device.** Each word carries a small pool of the film's dark ink colour (a warm near-black): blur the glyph alpha, gain it, blur again, so the pool is shaped like the letters and fades within about one x-height. No offset and no hard edge, so it is not a shadow, box or band. Add a 1–2 px soft contour (alpha dilated 1 px, lightly blurred) to hold hairlines after phone compression. If a face has no bold cut, build weight by drawing the ink 8–9 times at sub-pixel offsets (about 0.6 px for small caps, 0.85–1.15 px for display), more at small sizes. In a collage, clip the pool to the panel the text belongs to. Raise pool and contour strength when a worst frame fails. The renderer has no blur or stroke, so the layers are pre-rendered with ffmpeg (dilation, gblur) from the glyph alpha and placed as `image` layers.

**Phone-size maths** (inferred viewing sizes: a phone about 390 pt wide, 3×): 16:9 inline is 0.203 pt per frame pixel at 1920 px; 9:16 full screen is 0.361 pt per pixel at 1080 px. Measure the face's real glyph height (small caps can be only about 0.35 em, a didone italic x-height about 0.45 em); a label at 30 px of such a face is under 2.5 pt tall. Starting targets: small-caps captions at least about 3.3 pt (about 46 px at 16:9), labels about 3.8 pt (54 px), display x-height at least 8 pt. Tracking about 0.085 em reads better at small size than 0.15–0.2 em. Instagram publishes no safe zones: keep ink inside about x 60–960 and y 250 to 1500 and above the right-hand button column; check in the app preview. On 16:9 keep text out of the lowest 120 px (desktop progress bar) and flag any exception.

**Entrances readable from frame 3.** The whole word arrives at once (no per-letter mask, which leaves it incomplete for a third of a second); soft to sharp in about 10 frames at 30 fps (two pre-blurred stages then the vector ink), with a 6–16 px eased move. The pool arrives 3 frames before the letters, and on exit the letters fade 4 frames before the pool. Exits are 8–12 frame fades that finish inside the clip or on a shot change.

**Measure on the real export, numbers only.** (1) Recover the background by un-compositing the old graphic from the export: where alpha < 0.92, B = (E − a·Y_old)/(1 − a) in gamma space; inpaint pixels where old text was ever opaque; report the reconstruction error (about 0.3 code values on a clean export). (2) Composite the new graphic over B in gamma space. (3) Scale 16:9 to 1170×658 (390 pt at 3×); measure 9:16 at 1080×1920. (4) Core = graphic pixels with alpha ≥ 0.6 and luma ≥ 200; ring = 2–5 px outside, excluding the graphic's own antialiased edge. (5) WCAG = (L_core median + .05)/(L_ring p90 + .05) and APCA |Lc| with text = core median, background = ring p90; use every second frame after the entrance and report the minimum as well as the median. (6) Apple Vision OCR (`scripts/ocr_frames.swift`) on phone-pixel crops at entrance +2/+4/+6/+10 frames. Acceptance used: small text Lc ≥ 60 and WCAG ≥ 4.5 at the median, large display Lc ≥ 45, legible within 3–4 frames, held clear of faces by measured clearance. **OCR limit:** Vision under-reads small tracked small caps at 11–16 phone px (it failed on labels that measured Lc 85–90), so use contrast as the primary metric there and OCR for display words and numbers.

**Pitfalls.** A bright opening shot (sky, window) is the worst case for a title: measure the title on its actual shot. Re-measure on the final export after any content change (a pass predicted from an earlier cut failed once the footage behind it got brighter). Use flat brightness plates (luma 150/200/250) as labelled proxies when footage does not exist yet. Clip a scrim at a boundary that must stay clear (for example just above a face) and measure the gap on the graphic's own alpha. Check installed font styles; do not request a bold that would be faked.

*Measured:* contrast, frames to legible, OCR, bboxes, glyph heights. *Inferred:* phone sizes, UI zones, gamma-space compositing, behaviour after H.264 (re-check on the delivery export).

## Panel-synchronised counting reveals (collage grammar)

Use in a short vertical film that builds a visible grammar of 1, 2, 3, 4 panels and wants a playful, elegant count. Only on the **first appearance of each configuration**; later reappearances get no numbers. A diptych shown before the counted first appearance spends the grammar.

1. One graphic per configuration, one number per panel, each landing on its own panel's first frame. Existing panel stagger (for example +8, +15, +22 frames, hard cuts) is the rhythm; do not retime panels unless the music needs it.
2. **Placement: numbers gather toward the frame's centre at the seams.** Each number sits inside its panel, about 64 px from the panel edge, hugging the seam nearest the centre (panels above centre just above their lower seam, others just below their upper seam). Four tiles form a 2×2 cluster at the cross-hair.
3. **Choose the zone by face tracks.** Run local face detection over each panel's real frames and tabulate hits per candidate zone. In the production, top-of-panel zones had faces in 50–100 % of frames and seam zones in none.
4. Clip each number's ink pool to its own panel.
5. Motion: drop 14 px with a tiny outBack settle, sharp by +10 frames, hold the last number at least 1.5 s, exit in order 3 frames apart with a 10-frame fade; 75–90 frames at 30 fps.
6. **Timing table.** Drive everything from one JSON (per configuration: track, duration, exit frames and stagger; per panel: word, screen rect, clip, `start_frame`). When the beat grid moves, edit it, move the panels identically in the NLE and re-render under a new tag (never overwriting). Publish an accents JSON per number (`t_cut_s`, `t_land_s` about +10 frames, `t_exit_s`, `frame`) for the sound editor.
7. Measure each number like any text.
