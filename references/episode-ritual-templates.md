# Episode ritual templates

`scripts/episode_rituals/` animates the recurring rituals of an episodic series, so each episode opens, travels, resolves and closes the same recognisable way while the content changes. Six parametric templates share one engine. Each template takes a palette, texts, fonts, a cue sheet and art callbacks from the production's private scripts. The repository holds no production's art, names, cue names or fonts, only neutral placeholders.

| Template | Module | What happens | Typical length |
|---|---|---|---|
| Opening (`opening`) | `opening.py` | Two circles meet, the intersection fills with gold, the spark is born and the title lands on four notes; the hold breathes (last-hit ripple, glint, slow push), never a freeze. | 5–8 s |
| Board → world (`board_to_world`) | `board_world.py` | The last chalk stroke lands, chalk turns to paint, and paint blooms from the drawing until the explanation's world fills the screen. | 2.5–4 s, then the world continues |
| Overlap resolution (`overlap_resolution`) | `overlap_resolution.py` | The starting point appears left and the destination right. Numbered findings light up in the gold intersection, a link travels the whole chain, and the spark crowns it. | 10–12 s |
| Archive (`archive`) | `archive_ritual.py` | A drawer opens and the record card is filed. The drawer closes, the brass number plate lands, and the artefact settles into its lit niche. | 8–10 s |
| Overlap findings (`findings`) | `overlap_findings.py` | Two ends left and right; each finding gets a large moment of its own, then flies into a slot in the intersection. A link threads the chain and the spark resolves it. Any frame size. | about 3.4 s per finding plus 3 s hold |
| Credits (`credits`) | `credits_cards.py` | End credits as still, readable cards on a bar grid (title, roles, sources, note, closing lockup), no crawl. | per card |

Use them when a series needs a ritual that stays recognisable across episodes and is driven by sound cues. Don't use them for character acting: use a character performance renderer or a native rig instead. Don't use them for one-off explanatory graphics either: use the [motion kit](motion-kit.md) or a native compositor.

## Engine

- `core.py` uses only the standard library. It holds easing, damped springs (`spring(t, t0, start, end, freq, damping)` overshoots and settles instead of interpolating) and exposure on twos (`on_twos`, `drawing_index`). It also holds seeded noise and the hand-drawn wobble that boils per drawing, palettes (`Palette.from_dict`, hex-validated) and cue sheets (`load_cues`, `{"cues": [{"id", "t", "fin_t"}]}` merged with defaults). It covers Venn geometry (`venn_centres`, `lens_width`, `lens_half_height`) and SVG path data (`parse_svg_path`, with relative commands and arcs).
- `raster.py` needs skia-python and numpy. It draws hand-drawn circles with squash and stretch, the four-point spark (set `raster.SPARK_D` to a production's master shape), trims for stroke reveals and path booleans. Its paper, grain, gouache, chalk and halftone textures come from Perlin noise and displacement. It sets variable-font type from files (`font(path, size, wght=…, SOFT=…)`) and handles RGBA frame buffers.
- `render.py` renders a background pass and a transparent content pass for each frame. The opaque H.264 yuv420p master composites the content over the background. The optional ProRes 4444 (`yuva444p`) carries the content alone with alpha, for compositing in an editor.
- `encode.py` covers the ffmpeg writers, `verify(path, expect)` and `contact_sheet()`. `verify` decodes the whole file and compares the decoded frame count, width, height, fps, codec and alpha channel with `expect`; any difference is listed in `mismatches`. `render.render()` writes both masters under temporary names in the output folder, verifies them against what it rendered and renames them only then, so a failed render leaves nothing under the final names.
- `validate.py` (standard library) checks the template id, the keys a production must supply, value types and ranges, and the cue sheet. `python -m episode_rituals check --template … --params p.json [--cues c.json]` prints `{"ok": false, "errors": […]}` and exits 2 on any error; `preview` and `timings` validate the values present before rendering.
- `ae_outlines.py` and `ae_build.jsx` set approved type in After Effects without installing fonts: glyphs become outlines and native shape layers, rendered with `aerender`.

Install skia-python and numpy in a project virtual environment, never globally (`python3 -m pip install skia-python numpy`; `python3 scripts/optional_extras.py` reports them, and a missing one refuses with that command). Raster rendering is light: about 0.1–0.3 s per 1080p frame on Apple silicon, well under 1 GB of memory. Still run it with `nice` and one render at a time.

## Parameters

Every template takes `size`, `fps`, `seed`, `palette` (`left`, `right`, `gold`, `spark`, plus `highlight`, `bg`, `ink` and `paper`), `fonts` (`sans`, `serif`, optional `serif_italic`, as file paths) and `cues`. Missing or malformed values raise `ValueError` before anything renders.

- **Opening.** `variant.entry` is `slide` (the circles hop in on alternating plucks, kiss with a squash and merge), `rise` (two moons rise and meet) or `draw` (an ink line draws them, paint washes in and the letters are stamped). `variant.look` is `flat`, `ink` or `night`. `variant.layout` is `side` (the Venn slides left and a two-level name and tagline sit at its right) or `below`. `title` takes `kicker`, `name` and `tagline`. `venn.ratio` is centre distance over radius. `highlight_d` is an optional brush reflection, as SVG data in a radius-113 circle. The cue ids are `circles_enter`, `circles_touch`, `intersection_fill`, `spark`, `title` and `last_hit`; a production whose sound sheet uses other names maps them in its private scripts; `title_notes` overrides the four note times. `tail` (`breath`, `ripple`, `bob`, `push`) sets the hold's motion; every value returns to the master at rest. `hit_times()` exports the timings for the sound team.
- **Board → world.** `strokes` lists SVG path data in board units, each with `width`, `paint`, `paint_width`, `fill` and a `t` reveal window. Give the board `color`, `rail`, `chalk` and `units`. Set `focal`, `cues.chalk`, `cues.paint` and `cues.full`, then `world_ground`, `push` and `rim`. The world is a callback `world(canvas, t)` that draws inside the bloom. If the world draws the same object at the focal point, the cut is invisible. The painted strokes stay on top until `full`.
- **Overlap resolution.** `labels` takes the left, right and centre titles and texts plus an optional `kicker`. `stations` holds 1–4 items of `{year, text, ref}`. Set `ground`, `ratio` and `radius`. The cue ids are `left`, `right`, `chain`, `motif`, `spark` and `end`. Art comes from `left_art(canvas, x, y, size, k)` and `right_art(...)`. Links are solid because they show a documented sequence. Draw hypotheses in your own art with dashes. Hold the finished chain for at least 4 s.
- **Archive ritual.** `texts` takes `heading`, `status`, `plate`, `title`, `subtitle`, `tab` and `corner`. Keep a "proposal" status and corner tag on screen until the archive is approved. Pass `colors`. The cue ids are `drawer_open`, `card`, `drawer_close`, `plate`, `motif` and `end`. `camera` starts close on the drawer and tilts up to the niche before the plate lands. Art comes from `artefact(canvas, cx, cy, size, k, rot_deg)` and `card(canvas, x, y, w, h)`.
- **Overlap findings.** `discoveries` holds 1–4 items of `{label, title, line, ref}`. `labels` takes the end titles and texts plus optional `kicker`, `title` and `corner`. Pass `colors`. Timing comes from `timing` or explicit `cues` (`left`, `right`, `dN` when finding N is shown large, `lN` when it lands, `link`, `spark`, `end`). Art comes from `left_art`, `right_art` and `icon_art[i](canvas, x, y, size, k, a)`. `render.still()` at any time reuses the exact animation state, for covers and carousel slides.
- **Credits.** `cards` lists `title`, `roles`, `list`, `note` and `closing` cards; give `bar` and `bars` per card to sit them on the music. Keep source lists on screen at least 12 s. `mark(canvas, x, y, size, k)` draws the production's logo, or `lockup(canvas, t_local)` replaces the closing card's stacked texts.

## Workflow

1. Read the sound team's cue sheet first and sync to it. If there is none yet, publish `hit_times()` for them.
2. Make two or three genuinely different style frames with `render.still()` at half size, then a half-size motion test of each. Choose by character and by fidelity to the approved master at rest, not by effects.
3. Read the contact sheets and dense strips (every third frame) over the fast actions. Check silhouettes at contact, text collisions, and whether anything hidden off-frame is wasting time. Iterate, then render at 1920×1080. Add the ProRes 4444 alpha when the piece will be composited.
4. Run `check` on the production's parameters before rendering. `render()` verifies its own masters; verify any file made another way with `encode.verify(path, expect)`, and keep a contact sheet next to the render.
5. Keep the production's shapes (spark, reflections), palettes, art and fonts in its private scripts, and set them at import (`raster.SPARK_D = …`). The private scripts are the editable source. Rerunning them regenerates every piece.

```sh
python -m episode_rituals preview --template board_to_world --sans Sans.ttf --serif Serif.ttf --out board.mp4 --scale 0.5
python -m episode_rituals timings --template opening --sans Sans.ttf --serif Serif.ttf --cues cues.json
python3 tests/test_episode_rituals.py   # core tests anywhere; renders when skia-python, numpy and ffmpeg are present
```

## Limits

These are rendered masters, not native projects. To adjust a piece, edit the script and rerender. After Effects, Blender or a human compositor can take the alpha masters, but there is no `.aep` or `.blend`. The type is set from font files, and text stays live only in the scripts. Chalk, gouache and screen-print textures are procedural approximations, not scanned media. Reading-order and legibility checks are visual, so review stills at delivery size. Treat output as `experimental` until an independent reviewer accepts a piece.
