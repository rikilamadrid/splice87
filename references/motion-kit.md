# Motion kit

`scripts/motion_kit.py` turns one **art direction** per film (a style file) plus a small **content** JSON into a finished, editable graphic: a renderer spec (the editable source), a ProRes 4444 movie with alpha, a cue sheet, an SFX stem, a preview contact sheet and a `native_build` package. Choose a component, give content, and every graphic of the film belongs together; another film gets another look. Never hand-write a 200-line renderer spec for something the kit covers; the property reference for the renderer underneath is `references/motion-vocabulary.md`, and when and why to use graphics is `references/motion-design.md`.

## Choose by narrative job

| Job | Component | One idea per beat |
|---|---|---|
| Name the film, a part or an idea | `title` | the title, then (1.6 s later) the sub line |
| Name a person or thing on screen | `lower_third` (alias `label`) | plate or underline sweep, by family |
| Say where and when | `location` | place, then date and coordinates; optional locator globe |
| A running chapter clock | `date_ticker` | steps every 8-12 s, digits roll |
| A journey or a link between places | `route_map` | base, highlight, markers, route, labels |
| Arrive at a place from space | `globe_zoom` | globe turns, cross-fades to relief at the region; `region_span_deg` is the degrees visible across the frame's long side when it stops (default 24, 7 for a city; relief softens below about 15); an explicit `highlight: []` means no country fill and no border emphasis |
| Which countries the story is about | `region_highlight` | borders trace on, fill rises, area names |
| Point at something in footage or a still | `annotate` | arrow, circle, underline, bracket, box; handwritten notes |
| The sentence that matters in a scan | `document` | zoom to it, highlighter bars, pen circle, typed label |
| Hold one photograph | `photo_card` | lands with a settle, slow 5-10 % push |
| Play footage inside a print or crop | `photo_card` / `photo_stack` slot `{"video": ...}` | see Footage in photo slots |
| Set spoken words as they are said | `kinetic_words` | see Kinetic words |
| Build a set of photographs | `photo_stack` (alias `contact_sheet`) | one card every 1.5-3 s; optional lift of one |
| Compose photographs as a page | `photo_stack` layout `editorial`, `split`, `scrapbook`, `polaroid-row`, `comic` | see Photo compositions |
| Open a window in a map onto footage | `map_window` | the movie has a transparent hole; footage on the track below shows |
| Start a part | `chapter` | ghost number, title, rule, sub |
| Land a number | `counter` | roll with an expo ease, unit, label |
| Set a title behind a photograph's subject | `type_behind` | photo, then the title, then the cut-out on top; slow parallax |
| Give a photograph depth | `cutout_depth` | the cut-out scales apart from its photograph (2.5D) |

`motion_kit.py components` prints every content schema. Content is small: `{"text": "...", "sub": "..."}` for a title, `{"places": [{"name": "Lima", "lon": -77.04, "lat": -12.05}, {"name": "Cusco"}], "route_kind": "symbolic", "highlight": ["Peru"]}` for a route map, `{"image": "scan.png", "focus_rect": [0.1, 0.3, 0.8, 0.1], "highlight_rects": [[0.12, 0.31, 0.5, 0.03]]}` for a document (rects are fractions of the image). `bg: "ground"` turns an overlay (title, lower third, location, ticker, annotate) into an opaque card; maps, cards, chapters and counters are opaque on the style's ground by default.

## Families and the style file

`motion_kit.py families` lists the starting points; a family is a seed, never a template. `--seed N` swaps fonts (2-3 options per role), moves hues, grain, push and draw time inside the family's constraints, so two films of one family still differ.

| Family | For | Look |
|---|---|---|
| `night-atlas` | geopolitics, night, tension | navy ground, graded grey relief, glowing subject, warm counter-party, yellow route, condensed caps |
| `sand-relief` | travel, deserts, rivers, history of a place | sunlit gold relief, saturated water, serif, haze and tilt-shift |
| `archive-desk` | family archives, documents | paper, sepia, typewriter and old-style serif, coral highlighter, taped prints |
| `field-notebook` | personal journeys, slow travel | off-white paper, graphite map, pen annotations with boil, stepped motion |
| `clean-editorial` | explainers, data, modern cities | flat cream land and cyan water, DIN/Avenir, crisp lines, no texture |
| `travel-journal` | holidays, family trips, short vertical travel | warm relief, polaroids, hand script, gentle handheld |

```
motion_kit.py style --family night-atlas --seed 7 --name "Film title" --out editing/art-direction.json
```

### Layout and motion grammar per family

A family differs in layout and motion, not only in palette and font. These defaults live under `kit` and `motion` in the style file; edit them per film, and `--seed N` swaps some of them for the family's alternatives. Content can override most per graphic (`align`, `reveal`, `ornament`, `style`, `layout`, `from`, `route_style`).

| Family | Title (align / reveal / ornament / sub) | Location | Photo card `from: auto` (rotated by `index`) | Stack | Map: marker / route / camera / labels | Annotate | Timing |
|---|---|---|---|---|---|---|---|
| `night-atlas` | centred / tracking settle / none / small tracked caps | inline rule (place, rule, date) | slide, fade-up | contact strip | cross-hair / solid glow / creep / tracked caps | clean vector | fast in, long hold (tempo 0.7, hold 1.35) |
| `sand-relief` | lower-left / mask-up / long rule / large sentence-case serif sub | stacked block | fade-up, slide, drop | fan | dot+ring / dotted beads / drift / spaced serif | pen | slow, soft (1.3, 1.15) |
| `archive-desk` | left / typewriter / double rule / small sub | typewriter stamp | tape-on, drop | pile | numbered badge / double line / creep / typed caps | pen/hand | even (1.0, 1.0) |
| `field-notebook` | left / hand-written / scribble underline / italic sub | tag plate | tape-on, slide | grid | pin / dashed pen / stepped / hand | pen/hand with boil | stepped on 2s |
| `clean-editorial` | left / stagger-words / accent bar above / tracked caps sub | stacked block | fade-up, slide | grid | numbered badge / solid / creep / plates | clean vector | crisp (0.8, 0.85), sharp ease |
| `travel-journal` | centred / hand script / three dots / italic sub | typewriter stamp | develop (warm wash), drop, fade-up | fan | pin / dashed / drift / spaced serif | marker | soft, bouncy (outBack, 1.15, 1.1) |

Keys: `kit.title_align` (left, center, lower-left), `title_reveal` (mask-up, tracking, type, stagger-words, hand), `title_ornament` (none, rule, bar, dots, scribble, double), `title_sub_case` and `title_sub_ratio` (case and scale of the sub against the title), `title_scale`; `location_style` (block, inline-rule, plate, stamp); `photo_from` (list for `from: auto`; entrances drop, slide, fade-up, tape, develop); `stack_layout` (pile, grid, strip, fan; also stack, row); `marker` (dot-ring, pin, crosshair, badge); `route_style` (dashed, solid, solid-glow, beads, double); `camera` (creep, drift, stepped); `map.labels` (tracked-caps, serif-spaced, mono-caps, plate, hand); `annotation.style` (pen, clean, marker); `motion.tempo`, `motion.hold`, `enter`/`settle`/`exit`. A film's photo cards pass `index` (0, 1, 2...) so five cards do not all arrive the same way; without it the file name decides. A symbolic route is never drawn as a solid line (solid and double become long dashes) so it cannot read as the path taken.

The style file (`type`, `palette`, `map`, `texture`, `motion`, `annotation`, `photo`, `sound`, `kit`) is plain JSON: edit it, and every later graphic follows. `palette` entries can be used by role name (`subject`, `accent`...). `style` refuses a style whose hash (palette, type, map) equals the previous film's in `FILM_EDITOR_HOME/style-history.jsonl`; `--allow-same` is the director's explicit word. Every `style` run also **appends one line to that history file in the data home** (`~/.splice87` unless `FILM_EDITOR_HOME` is set), so a test, a study or a sandboxed run must either export `FILM_EDITOR_HOME` to a temp directory or pass `--no-history`, which neither reads nor writes the history (and so skips the identical-style check). Relief maps are graded per family with `map.rasterAdjust`, never shipped as the raw raster.

## Map treatments

A **treatment** is the cartographic language of a film's maps, chosen separately from the identity family (`scripts/map_treatments.py`). The family keeps the film's type, motion, photos and sound; the treatment sets the map's palette roles (ground, land, water, ink; the story colours keep the film's hues), label style, texture, line weights and motion tempo hints. Natural Earth only (public domain), existing renderer features only.

| Treatment | For | Look |
|---|---|---|
| `minimal-editorial` | explainers, interviews, neutral orientation | near-white flat map, thin borders, tracked caps, small push |
| `analogue-atlas` | history, family archives, slow personal films | cream paper, engraved water lines (a generated hatch under the land), ink outlines, serif labels, graticule, cased route |
| `topographic` | nature, expeditions, overland travel | Natural Earth hillshade banded into steps with contour-like edge lines, multiplied over pale land and blue water |
| `documentary` | geopolitics, investigations, tense films | dark ground, dimmed relief, glowing subject edge and route, crosshairs, long creep |
| `vintage-postcard` | holidays, nostalgic travel | warm duotone relief over faded teal sea, postal red and blue, stamp labels (typed caps on a paper plate in a ruled border), deckled border |
| `contemporary-infographic` | explainers, data, comparisons | solid fills, ground-coloured borders, heavy sans plates, no texture, crisp tempo |

```
motion_kit.py treatments                                              # the list
motion_kit.py treatments --family archive-desk --tone nostalgic      # the motivated default, the runner-up and why
motion_kit.py style --family travel-journal --film-type travel --tone calm --map-treatment auto --out editing/art-direction.json
```

- **Where it is set.** `map.treatment` in the style: a name, `auto` (chosen at render time from the style's family, `film_type` and `motion.tone` plus the content's `purpose`) or unset (the family's own map, as before). `style --map-treatment auto` fixes the choice once for the film and records `map.treatment_reasons`. Content `"treatment"` overrides one graphic. Applies to `route_map`, `region_highlight`, `globe_zoom` and `map_window`.
- **Selection.** `choose_treatment(family, film_type, tone, purpose)` scores a small table (family, film type, tone and purpose each vote) and returns the winner, the runner-up and the reasons: archive-desk or nostalgic leans analogue-atlas or vintage-postcard; explainer or neutral leans minimal-editorial or contemporary-infographic; night-atlas or tense leans documentary; nature or `purpose: terrain` leans topographic. Unknown inputs are reported, not guessed.
- **Consistent, not identical.** One film keeps one treatment for all its maps unless a graphic's `purpose` differs; content `"index"` picks a small variant (hatch direction, marker, glow radius, tint, deckle) so consecutive maps are not copies.
- **Vertical is composed.** Each treatment has its own 9:16 rules (label scale 1.06-1.16, side order: stacked above/below for most), on top of the kit's own vertical framing; the view and the label layout differ from the horizontal, never a crop.
- **Honesty.** A treatment never changes geography: views, borders, highlighted names, places, routes and markers are identical under every treatment (tested); a symbolic route stays dashed. The manifest carries `map_treatment` (name, variant, reasons when chosen) and the attribution. **Topographic is not an elevation map**: the kit has Natural Earth shaded relief, not elevation, so it bands the hillshade and traces the band edges with ffmpeg (blur, quantise, edge detect) into `FILM_EDITOR_HOME/cache/geodata-derived/`, named by the source raster's SHA-256; the manifest says "stepped shading, not elevation contours". Never caption heights from it.
- **Not built.** No urban treatment or satellite imagery. Natural Earth stops at populated-place points and country and coast lines. OpenStreetMap data would bring attribution duties for public map outputs and separate ODbL obligations for public use of derivative databases. [OpenStreetMap licence notes](backends.md#licences-and-provenance-licensesregistryjson-scriptslicencespy).
- **Options.** A treatment can be tuned without changing geography: `treatment_options` in the content, or `style --map-option KEY=VALUE` (stored in `map.options`). Whitelisted and range-checked: `highlight_alpha`, `highlight_width`, `border_alpha`, `glow`, `glow_radius`, `glow_intensity` (0..2, default 1.5), `label_scale` (0.5..3, default 1: a multiplier on the treatment's label size, place names, sub-lines and highlighted region names alike, for a vertical frame or a label that must clear a size floor), `sub_scale` (0.4..1.5, default 1: a multiplier on the sub-lines only, the coordinates or dates under a name, to set the hierarchy against `label_scale`), `graticule`, `graticule_alpha`, `relief_brightness`, `relief_contrast`, `relief_saturation`, `relief_tint`, `relief_steps`, `border_double` (true: the archival double stroke, a thin feathered companion line a few pixels inside the subject's heavy border, after old printed atlases; regions too small for two lines keep one; the quieter counter-party keeps one). An unknown key or an out-of-range value is refused; the manifest records the options applied. The `route_map` content also takes `region_label_dy` (a number from -0.3 to 0.3, a fraction of the frame height, default 0): the highlighted region's name slides by that much, down when positive and up when negative, to leave room around a marker. Anything else (a string, a boolean, a value outside the range) is refused; the kit warns when the moved name leaves the frame or lands on another label or marker box.
- **Map ↔ footage (`map_window` with `handoff`).** Supply `"footage_place": {"name": "Porto", "evidence": "GPS matched to the selected source range"}` alongside `map` and `"handoff": true`. The editor verifies the filming location before rendering. The kit checks that the name identifies the map marker, copies the evidence reference into the manifest, and opens the iris over that marker. An optional `handoff.anchor` must resolve to the same marker, by name or by its exact `[lon, lat]`. A single-place locator skips the route beat.
- Set `open_at_s` after the labels have had time to read. A `handoff` object accepts `grow_s` (at least 0.6 s), `start_radius`, `feather_px`, `ease`, `labels_out_s` (0.5 s), `rim` (off) and `drift_px` ([0, 0]). The labels fade before the iris opens. Drift moves the map and iris together. By default the overlay ends fully transparent. To return to the map, set `close_at_s` at least 0.5 s after `full_at_s`. The iris closes onto the same marker, and labels that faded out fade back in. For footage-to-map by itself, trim the overlay's in-point to `close_at_s`. The manifest's `window` records the marker, evidence reference and timings. In the edit, place the verified footage below the overlay over the recorded interval.
- **Delayed-bearing orbit.** `globe_zoom` and `region_highlight` take `"orbit": true` (22 degrees, delay 0.33) or `{"deg": 8..35 either way, "delay": 0.25..0.4}`: the camera rolls as the arrival push completes, starting that share of the move late, so the place is brought out rather than spun. Every label becomes a billboard (its anchor follows the map; its type stays upright) and rasters are drawn past the frame so no corner empties. `route_map` and map windows refuse it (a turning route disorients). The manifest records `orbit`.
- Older inputs without `footage_place` can regenerate their original one-way overlay. The manifest flags the footage location as unverified. Supply the verified place before including that transition in an edit.

## Scrim

Overlay text (title, location, lower third, ticker, annotate) sits on a scrim: a feathered rounded rectangle that hugs the measured text block plus padding (64 x 40 px at 1080), blur 26, fading in and out with the text, never a round pool. Default opacity 0.55: 0.38-0.45 measured 3.3-3.9:1 against a bright facade, short of the 4.5:1 the test requires (`test_ink_pool_makes_overlay_text_legible_over_a_bright_frame`), so it was raised only as far as the test needs. `scrim: false` removes it; `scrim: "ground"` uses the style's ground colour (opacity 0.62) with dark ink, for a light family over dark footage (tested over a dark frame, 4.5:1).

## Render

```
motion_kit.py render route_map --style editing/art-direction.json --content c.json --out graphics/route_v01 [--vertical | --size 1920x1080] [--sfx] [--seq-in 62.5] [--spec-only]
motion_kit.py preview graphics/route_v01
```

Output folder (new each time; bump `_vNN`, a render never replaces a file Premiere may have cached): `spec.json` (the editable source; never edited by the kit afterwards), `route_v01.mov`, `cues.json`, `manifest.json`, `preview.jpg` (six labelled frames), `package.json`, and with `--sfx` `sfx.wav` + `sfx.audio.json`. Originals are copied into `assets/`, never referenced. Every render runs the strict title-safe check first (`--check --strict`); a violation refuses the render. Render horizontal and vertical versions of each graphic: layout is built per orientation (vertical captions sit at 74-80 % height, maps get bigger labels).

The renderer is compiled once into `FILM_EDITOR_HOME/cache/motion_render-<sha>` (macOS with swiftc; `FE_MOTION_BIN` points at a prebuilt one). The storage gate (`storage.py`, job `package`) runs before a movie is written.

## Place the output with `native_build`

`package.json` is a `native_build` package spec: pass it with `--pkg graphics/route_v01/package.json`. Its `graphics_layers` entry has `role: gfx`, `seq_in`/`seq_out` (set `--seq-in` at render time, or edit them) and `src_in`/`src_out`. With `--sfx` the `audio` item (role `secondary sfx`, the SFX track) is in the same file: copy it into the plan's `audio[]`, at a level that sits 12-20 dB under dialogue (`references/sfx-vocabulary.md`). A `map_window` movie carries the hole: put the footage on the track below; the map returns to the same framing when the window closes.

## Timing the kit already applies

Reveal order on maps: base, highlight, markers, route, labels. A new element every 1.5-3 s (`motion.arrival_gap_s`). Eased arrivals use the style's `enter`/`settle`; exits follow the lifecycle below. A slow push (`motion.push`, 3-8 %) on anything held; the creep is muted in the SFX stem (a push is felt, not heard), only a real camera move under 4 s gets `air-soft`. Route draw 2.5-6 s, scaled by length. Photos held 4-7 s with a 5-10 % push. Documents: zoom to the sentence in about 1 s, flat highlighter bars, the rest blurred and dimmed, a pen circle.

## Lifecycle: entrance, hold, exit (`scripts/motion_lifecycle.py`)

Every text layer and drawn rule of a graphic has an entrance, a hold and an exit, chosen together rather than an
entrance followed by a fade. The **exit's relation to the entrance** carries meaning: *mirror* undoes it (rise → drop,
type → unwrite, sweep → sweep-out, words → scatter, tracking → tracking-out): closed, calm, formal. *Pass-through*
continues its direction (rise → lift; rules retract in their drawing direction): momentum, travel, energy. *Soft* is a
plain fade: memory, restraint. *Hard* is a one-frame out on a beat or a joke, only for small labels unless asked.
The soft relation has a textured variant, `dissolve`: the layer is eaten away through a fixed noise texture in 8-14
frames with a long ease tail and clears before the exit ends (paper, archive and atlas looks; never a clean corporate
one). It is asked for by name (style `kit.exit` or content `"exit": "dissolve"`); the renderer's `animate.dissolve`
(0 whole, 1 gone, with `dissolveScale` and `dissolveSoft`) works on any layer.

The **tone** decides tempo and the preferred relation: `calm` (0.85 s, mirror), `nostalgic` (1.0 s, soft), `neutral`
(0.6 s, mirror), `energetic` (0.42 s, pass-through), `comedic` (0.32 s, pass-through; may cut a label hard), `tense`
(0.9 s, mirror, letterspacing widens in the hold). Set it once per film in art-direction.json `motion.tone` (or
`kit.tone`), or per graphic with content `"tone"`. Content `"exit"` forces an exit name or relation; `"exit": "legacy"`
restores the old uniform fade. Content `"index"` (the graphic's place in the film) varies the choice deterministically:
every third graphic takes the tone's second relation and every fourth reverses its stagger order.

**Holds** longer than 3 s on a title get the tone's hold behaviour (breathe: a 1.8 % scale over the hold; widen:
letterspacing opens 2 % of the size); labels always hold still. **Choreography**: mirror exits leave last-in first-out
(subtitle and rule before the title), pass-through first-in first-out, 0.12 s apart; a stagger is shortened so the
last word still has 45 % of the exit to move, and every layer is gone by the graphic's exit time. Text plates close
after their text starts to leave.

Checks: `motion_lifecycle.py audit spec.json` reports layers still on screen at the last frame, holds shorter than the
reading time (1.0 s + 0.3 s a word), exits that overrun the graphic or start before the entrance ends; the result is
also in each render's manifest (`lifecycle.audit`). `motion_lifecycle.py variety plan.json` reports an enter/exit pair
used by more than 40 % of a film's graphics, or by two consecutive graphics of the same role.
`motion_lifecycle.py choose --enter rise --tone calm --words 4 --hold-s 3` explains a choice.

Renderer support: text layers take `exitX`/`exitY`/`exitOpacity`, staggered by `exitStagger` frames per `exitBy` unit
(glyph, word, line) in `exitOrder` (forward, reverse, center, edges), independently of the entrance stagger.
Status: **K** (kit tests and rendered frames, `tests/test_motion_lifecycle.py`); native After Effects equivalents
are not yet written, and no production has used it.

## Procedural backdrops

Content `"backdrop"` on an opaque graphic (title or kinetic words with `bg: ground`, chapter, counter, photo pages) puts a seeded moving ground under it: `gradient`, `blobs`, `halftone`, `sunburst`, `grid` or `stripes`, as a kind name or `{kind, seed?, amount? (0-1, 0.35), speed? (0-3)}`. The seed defaults to the style's seed plus the graphic's `index`, so a film's cards differ and a re-render is identical. Colours come from the palette (ground tinted towards accent, subject or ink), and `amount` is capped so the ink keeps 4.5:1 and the muted ink 3:1 against every colour the backdrop makes (the manifest's `backdrop` records the cap and the worst contrast). Frames are written to `backdrop/` beside the spec with `backdrop.json` (kind, seed, parameters, the command to regenerate); maps, documents and subject compositions refuse a backdrop. `scripts/backdrops.py render --kind K --seed S OUT.mov` renders a plate on its own. Status: **K** (`tests/test_comic_backdrops.py`); taste is the director's.

## Photo compositions and photo lifecycle

A film's photographs should not all get the same paper, border and push. Besides pile, grid, strip and fan,
`photo_stack` has five designed layouts (images as paths or `{image, focus, caption}`):

| Layout | Images | Look | Entrance → exit (mirror / pass-through) |
|---|---|---|---|
| `editorial` | 2-3, hero first | asymmetric hero and supporting crops, no borders or shadows, flat ground, optional `caption` in the negative space; only the hero pushes (4 %), no camera move | fade-up and scale → sink and recede (lift-away) |
| `split` | 2 | then and now side by side (stacked when vertical), `labels` or the images' captions | slide in from each side → slide-back (lift-away) |
| `scrapbook` | 2-5 | prints at 3-7° with tape, overlapping, a handwritten `note` | tape → peel (tape off first) |
| `polaroid-row` | 2-5 | square polaroids developing in turn, each caption on its own typed card | develop → fade-to-paper |
| `comic` | 2-6 | a comic page: panels in tiers inside title-safe, a `gutter` (12-48, default 26) apart, read left to right then down (vertical: at most two a tier); each image may carry `caption` (a narration box, top left), `balloon` `{text, at: [x, y]}` (the speaker's point in panel fractions: the balloon sits on the other side, never over it, its tail pointing at them) and `sfx` (a sound word); lettering that does not fit its panel is refused; flat ground unless `ground` | one panel a beat, scale → recede; lettering leaves before its panel |

**Subject focus.** An image's `focus` box `[x, y, w, h]` (fractions of the image, e.g. a face from `reframe.py`) is
kept whole in every crop, also at the end of a push: a window that would cut it is narrowed or shortened and the push
is capped (`fit_focus`). Scrapbook cards and the note are moved off earlier cards' focus boxes. `[fx, fy]` is the
photo_card point. Content `ground` (`flat`, `paper`) overrides a layout's ground; `bg: transparent` works as before.

**Photo lifecycle.** Cards leave by their own entrance and the graphic's tone (`motion_lifecycle.py vocabulary`
lists `photo_exits`): drop → lift-away (mirror) or fall (pass-through), slide → slide-back or slide-through,
fade-up → sink, scale → recede, fan swing → swing-back or swing-out, tape → peel, develop → fade-to-paper, soft →
fade; a cut only when asked (`photo_exit`). Stack cards leave last-in first-out (pass-through first-in first-out),
a lifted `focus` card last, the whole stack within 1.2 s, and every card is gone on the last rendered frame.
`"exit": "legacy"` restores the plain fade. The choice is in the manifest (`lifecycle.graphic`, `kind: photo`) and
the audit reports photographs still on screen at the end or leaving after the graphic.

**Treatment variety.** Every photo render's manifest carries `treatment` (component, layout, entrance, exit,
border, background). A production keeps the list in film order, either as `editing/photo-treatments.json`
(`{"photos": [{"id": "...", "component": ..., ...}]}`) or simply the render folders, and runs
`motion_lifecycle.py variety --photos` on the JSON list or the manifests in film order (a shell glob sorts by
name) before review: it reports two
consecutive identical treatments and any treatment used by more than 40 % of the photo graphics (at least three).
Status: **K** (`tests/test_photo_compositions.py`, rendered stills checked); no production has used it yet.
## Footage in photo slots

Photographs need not be the only content of a composition. Any slot of `photo_card` (content `video` instead of
`image`) and of `photo_stack` (every layout: editorial, split, scrapbook, polaroid-row, pile, grid...) takes a clip:
`{"video": "clip.mov", "in": 12.4, "focus": [x, y, w, h], "caption": "...", "audio": false}`.

- **Same frame as a still.** Border, tape, tilt, entrance, exit and the inner push are the photograph's; the crop is a
  cover fit that keeps the `focus` box whole (`fit_focus`). Only the picture inside the window moves.
- **Timing.** The clip starts at `in` on the frame its card starts to arrive and plays in real time (the renderer steps
  it with the integer render frame, never the family's stepped camera); frames are decoded at the graphic's fps (a clip
  at another rate is resampled and the manifest says so). A clip shorter than its slot holds its last frame, warned.
  A lifted `focus` card shares its original's timing.
- **Output.** Still one ProRes 4444 with alpha: the renderer's `photo` layer reads a frame sequence (`frames`
  `"assets/clip-.../%05d.jpg"`, `frameStart`, `frameCount`; the `image` is the poster at `in`), decoded with ffmpeg
  into the render's `assets/` (JPEG, long edge at most 1600 px, roughly 0.1-0.3 MB a frame) only after the storage
  gate and a resource claim sized for them; the manifest reports `footage_bytes` and each slot's `frames_bytes`. Each slot
  decodes its own frames, so one clip and in-point used twice plays twice from each card's entrance. The clip is only read.
- **Sound.** Muted in the graphic. `"audio": true` on a slot adds a `native_build` audio item with `role: location`
  (source in/out matching the frames, `t0` from `--seq-in`) to `package.json`: authentic sound, separate and editable.
- **Provenance.** `manifest.json` `footage`: per slot the layer, source, `in`/`out`, frames, where it plays in the
  graphic, whether it held its last frame and its audio state.
- Keep moving slots few (one or two per composition) and steady; a busy clip in a small polaroid reads as noise.
Status **K**: `tests/test_footage_compositions.py` (frame-coded synthetic clips; exact clip frames at sampled graphic
frames in rendered stills and in the movie); no production yet.

## Kinetic words

`kinetic_words` sets a line's words on screen as they are said:
`{"words": [{"w": "never", "t0": 1.20, "t1": 1.45}, ...], "emphasis": ["never"], "max_on_screen": 4}` (graphic seconds),
or `{"transcript": "t.json", "from": 12.0, "to": 18.5}` (graphic time 0 is `from`).

- **Word timing.** `transcribe.py` keeps whisper.cpp's full JSON (`-oj -ojf`) in its cache
  (`<project>/.film-editor/transcripts/<asset>.json`): its tokens carry offsets, merged here into words at each
  leading space, joining a character whisper.cpp split across tokens (an older cache that lost those bytes takes
  the word from the segment text). These are whisper.cpp's per-token estimates, not a forced alignment (the manifest's `kinetic.timing`
  says so): check onsets by ear on the cut, or pass a corrected words list. Segment-only timing is refused.
- **Onset.** Each word is its own layer, visible from its onset frame (`round(t0 x fps)`), settling over 4 frames.
- **Phrases.** A new phrase starts on a pause of 0.6 s or more, after a sentence or clause end, when the line block is
  full (2 lines horizontal, 3 vertical) or at `max_on_screen` words. Words keep their place in the phrase (centred as a
  whole; no reflow); a one-line phrase's scrim grows with its words.
- **Clearing.** A phrase leaves by the lifecycle (tone, mirror or pass-through, words choreographed) and is gone on the
  frame the next phrase's first word appears, so at most `max_on_screen` words are ever visible (checked every frame).
  If the next phrase follows at once the exit is shortened, or cut.
- **Reading rule.** A phrase is read as one unit (`readGroup`; the audit checks 1.0 s + 0.3 s a word from its first
  word to its first exit, and every word at least 0.3 s after it arrives). Speech faster than that is reported (`kinetic.short_holds`, warnings, audit), not slowed:
  lower `max_on_screen` or let the cut breathe.
- **Emphasis.** Words (or word indices) in `emphasis` are 1.3x (`kit.kinetic.emphasis_scale`), in a heavier cut of the
  display face (`kit.kinetic.emphasis_font`) and the subject colour (contrast-checked), with a small scale settle.
- **Orientation.** Horizontal: 108 px, lines up to 60 % of the width, low (72 % height). Vertical: 132 px, lines up to
  78 %, mid-frame (42 %), clear of platform UI. `position` upper, middle or lower overrides.
Status **K**: `tests/test_footage_compositions.py` (onsets within one frame, max on screen, audit, transcript parsing,
both orientations; rendered onset frame on macOS). No beat-timed words yet.

## Subject-aware photographs (type_behind, cutout_depth)

`scripts/subject_mask.py isolate IMAGE` (or `--video CLIP --at S`) makes the subject matte and a registered RGBA
cut-out with Apple Vision (`scripts/subject_mask.swift`: foreground instance masks on macOS 14+, person segmentation
as the fallback), cached by content hash under `FILM_EDITOR_HOME/cache/subject_mask/`; the original is only read. The
report gives the mask source (`vision-instance`, `vision-person`, or `supplied` for a cut-out made elsewhere and
measured with `subject_mask.py check`), coverage, box, faces and the edge ratio (soft matte pixels per subject pixel;
above 0.20 it warns of a fine-edge risk: hair, fur). No subject, or coverage under 1 % or over 90 %, is refused (exit 2);
a cut-out without real transparency is refused. A refusal that followed a Vision error is not cached; `--refresh` reruns.

`type_behind` content: `{"text": "Summer road", "image": "photos/a.jpg"}` (Vision runs) or with `"subject":
report.json` (refused if `image` is given and is not the report's source) or `"cutout": "a-cut.png"` (RGBA, same
pixel size). Layers: photograph, title (the kit lifecycle: tone, exit,
index), cut-out on top, which scales `depth` (0.025) more than the photograph's `push` (0.04) about the largest face,
so the subject lifts without uncovering itself. Placement searches positions and alignments for a block that passes
about 30 % behind the subject, never crosses a face region (`faces`, a `detections` JSONL from `vision_dense.swift`, the frame nearest `detections_t`, or
the faces Vision found; without any, the top quarter of the subject box is assumed and the manifest says so) and keeps
at least 35 % readable in a horizontal frame and 55 % in a vertical one (warned under 50 % and 65 %; 40 % read poorly
on a phone, #50; thresholds in `motion_lifecycle.BEHIND_READABLE`); below that, or a `text_y` over a face, the render is refused. The ink is chosen against the
measured photograph. `cutout_depth` is the same move without text (`depth` 0.04). The manifest's `honesty.subject`
records mask source, coverage, edge ratio, fine-edge risk, face region, readable and hidden text ratios and contrast.
Status **K** (`tests/test_subject_mask.py`; real Vision only on a generated figure): no real photograph or production
yet.

## Honesty rules

- **Never invent geography.** Every place needs coordinates in the content or a unique match in Natural Earth populated places (`geodata.py place`); an ambiguous name stops the render with the candidates. The manifest records where each coordinate came from.
- **Routes are symbolic unless you give the path.** `route_kind: symbolic` (the default) draws a dashed arc between the places in order and the manifest flags it; call it "the route", never "the path they took". `route_kind: actual` needs the real points.
- Borders are Natural Earth's (public domain, de facto lines, disputed areas as it draws them); check any border the story depends on. The manifest carries the attribution.
- Sounds are designed and generated: never present them as location audio (`references/sfx-vocabulary.md` section 5).
- The kit does not make photographs or documents: it frames what you give it. Captions and highlighted sentences are the editor's claim; verify them against the source.

## Geodata

`geodata.py fetch` downloads Natural Earth (110m and 50m countries, 50m coastline, lakes, rivers, 10m populated places, the 50m SR and grey relief rasters) into `FILM_EDITOR_HOME/geodata`, each pinned by SHA-256; `status [--verify]` reports what is there; `place "Name" [--country X]` resolves coordinates. 110m is used for world and continent views, 50m for regional ones. Relief is 30 px per degree: beyond roughly 3x zoom it softens (tight city views want a different map source).

## Known limits

No rotated maps (north is always up); map pitch is the tilt-shift and haze only, not a perspective tilt, so labels stay registered. `rounded` and `torn` photo frames are drawn as prints. Label placement estimates text width, so crowded places can still touch the route line: read the preview, and move or shorten a label in the content (`label`, `side`). A counter is many layers (one per displayed value). Fonts are macOS system fonts; a missing font falls back and is reported in the manifest warnings.

## National parks passport

Use the passport when an editorial sequence marks a documented park visit. Put the real entrance sign on screen long enough to read when the archive has it. Land the stamp in available picture space or follow the sign with a short stamp card.

Copy the fictional example at [assets/templates/passport-stamp.json](../assets/templates/passport-stamp.json) into the production graphics folder. Set the official designation at the time of the visit, the park name, and the most precise verified visit date. Use a null date when evidence supports the place alone. Record park and date evidence in the private production. National parks, monuments, recreation areas and tribal parks have distinct designations.

Replace the example landform with a silhouette drawn from the actual feature, with top-left-origin x/y points on a 552 by 320 design surface. The illustrative area is approximately x 62–490 and y 112–217. Keep several visually legible strokes. Adjust ink and paper to the film palette.

Run the macOS Alpha PNG renderer from the skill folder:

    swift scripts/passport_stamp.swift /path/to/production/park.json /path/to/production/park.png

Keep the JSON with the production. Animate the PNG with an image layer in the motion renderer or as an editable Premiere or After Effects layer. Verify the sign and stamp remain individually legible through the reveal and check the smallest intended delivery. When extending the reusable template, use fictional examples and keep personal dates, routes and footage in the private production.
