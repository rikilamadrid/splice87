# Map cards

Geography comes from Natural Earth (public domain; `scripts/geodata.py fetch`). Coordinates must come from the content,
EXIF GPS, or `geodata.py place`, and are never guessed. Routes are **actual** only when the trip's real path is known
(GPS, tickets, the director's word); otherwise they are **symbolic** (dashed by default, flagged in the manifest, and
captioned if the difference matters).

## MP1 · Does this need a map?
- **Use a map when it answers a question the viewer has now:**
  - where are we;
  - how far;
  - which way;
  - what is next to what;
  - what changed over time.
- **A map decorates (leave it out) when:**
  - the place is obvious from the footage;
  - the viewer doesn't need orientation;
  - a map has already been used for the same job in the last minute.
- **Rule of thumb:** a travel film gets at most one map per new region plus one for the overall journey.

## MP2 · Map languages (six starting families, each varied per film)
1. **Night atlas:** a dark relief with black seas, one glowing subject and a warm counter (Georgia 0:35–1:20 [obs]).
2. **Sunlit relief:** sand/gold relief with saturated water, haze and tilt-shift pitch (Nile 0:37 [obs]).
3. **Archive paper:** an old-map or paper ground, ink outlines, sepia fills (Utah 0:51 [obs]).
4. **Field notebook:** a graphite outline map, hand labels and stepped motion.
5. **Clean editorial:** flat cream land and cyan water, labels off the base and added deliberately (Maps,
   Mapbox method [obs]).
6. **Travel journal:** warm, with dashed routes, polaroid inserts and hand script.

Built from the style's `map` block (`relief` raster graded with `rasterAdjust`, `glow`, `pitch`, `graticule`, label
style).
A separate map **treatment** (minimal-editorial, analogue-atlas, topographic, documentary, vintage-postcard,
contemporary-infographic) can be chosen per film from family, film type, tone and purpose: `references/motion-kit.md`, Map treatments.

## MP3 · Reveal order on a map
- **The order:** base, then ghost outline or highlight, then markers, then fills, then connectors and routes, then
  labels last (WorstWar 0:09.9 [obs]).
- **Cadence:** one new element every 1.5–3 s; the previous element dims when a new focus arrives.
- **Build:** K `route_map` and `region_highlight` follow this order by default.

## MP4 · Map camera grammar
- **The moves:**
  - push-in 3–4 s with an ease-out;
  - snap reset < 1 s when the subject changes;
  - creep push 8–12 s while held (about 1.1×→1.3×, gentler than the reference's 2×);
  - route-follow (the camera rides the line's head; CIA 1:03 [obs]);
  - one continuous camera for a whole map passage when the map IS the story (WorstWar shots of 28–62 s [obs]).
- **Build:** K components set the camera from the content's bounds. R `camera` or geo `cx`/`cy`/`zoom`, plus `pitch` for
  depth.
- **Leave out when:** handheld or step camera on clean-editorial maps.

## MP5 · Routes: actual vs symbolic
- **What:** a line drawn by length at constant screen speed, with a travelling head and markers settling as the line
  reaches them.
- **Timing:** 2.5–6 s depending on length; never faster than the viewer can read the places.
- **Honesty:** symbolic routes are dashed and declared; a flight is an arc only if declared symbolic, while a train or
  road follows the real line if known.
- **SFX:** a `pen-draw` for the stroke (paper palette) or nothing (digital-minimal), plus a `pin` for each marker.

## MP6 · Map ↔ footage transitions
- **Ways in and out:**
  - a hard cut that preserves framing (the map frames the place where the next shot was filmed);
  - a dissolve onto the exact place (Cyprus [obs]);
  - a circular or rounded window opening in the map with footage behind it, then closing back to the same map framing
    (WorstWar 0:14, 3:47 [obs]).
- **Build:** K `map_window` with `handoff` checks the declared footage location against its marker and can close back to that map. Record how the footage location was verified in `footage_place.evidence`. Use N for the cut or dissolve, with the same verified place on both sides.
- **Leave out when:** the window effect is used more than twice per film.

## MP7 · Globe to place
- **What:** an orthographic globe turns to the region, then cross-fades to relief at the region, and the final framing
  cuts to an establishing wide.
- **Timing:** 6–9 s total (the Melilla globe-to-coast move took about 9 s [obs]).
- **Build:** K `globe_zoom`.
- **Use when:** the first establishing of a far country, or the opening of a travel film.
- **Leave out when:** used more than once per film (use MP4 moves for later places).

## MP8 · Region highlight and comparison
- **What:** a border traces itself (`borderDraw`), then the subject's fill glows in (`hi` 0→1), with tracked area labels.
  For comparisons: subject vs counter colours, or two regions side by side.
- **Build:** K `region_highlight`.
- **Leave out when:** highlighting political borders in a personal film where politics is not the subject (show
  terrain and places instead).

## MP9 · Maps in vertical
- **How:**
  - rotate the framing so the route or river runs vertically (NileShort [obs]);
  - keep labels in the middle 60 % height;
  - captions at 74–80 % height;
  - an inset map in a rounded window over footage instead of full-frame when the face matters.
- **Build:** K `--vertical`; `--check --strict`.
