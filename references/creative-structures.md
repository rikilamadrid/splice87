# Creative structures

Use this at stages 4, 6 and 11, when a film needs an organising idea of its own rather than a sequence of good shots: a short vertical film, a year told through mostly vertical phone footage, a film about one person growing. Each structure below was used in a personal production and approved by its director. They are mechanisms to borrow, not looks to copy, and each has a "not when".

The rule that governs all of them: **a composition needs a reason the audience can feel.** If you cannot say in one sentence why two moments share the frame, cut them one after the other instead.

## 1. Counting structures

A short film organised by a count that the picture itself performs. A film about someone turning four can count to four: section one shows one image, section two two images, section three three, section four four. The count is the hook, the structure and the ending at once.

**Grammar.**
- Each count is **one musical cell** (a bar or a phrase of the cue) and **one bigger composition** than the last: a full-frame single, then two panels, three, four. The audience learns the rule in the first two cells and anticipates the rest.
- Panels enter on the cell's beats (a reveal per beat), then the full composition **holds** long enough to read (about 0.8 s at least after the last panel arrives).
- Numbers are optional; the picture is already counting. When the count is shown, follow `motion-design.md`, "Panel-synchronised counting reveals": one number per panel landing on that panel's first frame, at the seams toward the centre, only on the first appearance of each configuration. `count_structure`'s per-section `cards` suit a single word or numeral per section, placed small in the negative space; per-panel numbers come from that recipe (`count_reveal.py` is planned in `docs/roadmap.md`), timed from the returned `sections`.
- One panel carries the sound. The others are muted; the music carries the cell.
- **Looping:** in a Reel, the last count can cut back to the first single on a matching beat, so the loop restarts the count. Use it only when the return reads as the count starting again, not as a repeat.
- The count can grow more than once (count, rest, count again bigger) but never shrinks by accident. A shrinking count reads as a mistake unless it is the ending's point (e.g. back to one, the person alone).

**Vertical (9:16):** 1 = full-frame single, 2 = two full-width bands (2 × 960), 3 = three bands (3 × 640), 4 = a 2 × 2 grid of 9:16 tiles.
**Horizontal (16:9):** 1 = single, 2 = diptych, 3 = triptych, 4 = quad.

**How here.** `scripts/layouts.py count_structure(groups, cues, size)` lays out the sections against the cue's bar or phrase markers (from `music_analysis.py`) and returns `edit_build` items, with optional over-cards for the count words; `layouts.py count SPEC.json` does the same from a file and warns when the count does not grow or a composition does not hold. Pick each group's clips for the same reason throughout (the same gesture, the same place, the same person at different times); four random clips are not a count. Then `frame_track.py` on every band, and `layouts.py check` on the intent.

**Not when.** The material does not have enough strong moments to fill 1 + 2 + 3 + 4 panels (ten moments for one pass) without weak fillers. The film is long: a counting device wears out after about a minute; in a long film, use it once as a chapter. The count has no relation to the subject (a count that means nothing is a template).

## 2. Motivated collage grammar

Multi-panel compositions earn their place when the relationship between the panels is the content. Name the relationship before building one.

| Composition | Relationship | Typical source | Build |
|---|---|---|---|
| **Diptych of complements** | two halves of one moment: question and answer, giver and receiver, two angles of one event | two clips from the same few minutes | `layouts.diptych`, second panel a beat later |
| **Same gesture, months apart** | growth: the same action (first steps / running; holding a cup; a song) at two ages | two clips found by gesture across the year | diptych, earlier on the left; hold both together long enough to compare |
| **Anticipation → action → reaction** | one moment unfolding, from one clip around a laugh or a cheer | `action_events.py` onset; three windows of the same clip | `layouts.sequence`, the middle panel carries the sound |
| **Event triptych** | three views of one event (a party, a match): the place, the person, the reaction | three clips of the event | `layouts.triptych`, revealed left to right on phrases |
| **Four seasons** | a year in one frame | one strong clip per season | `layouts.quad`, one panel per beat, in season order |

**Rules.**
- One audible panel. Reveal on phrases or beats, never all at once, then release to a full-frame shot.
- Order panels in reading order by time or cause (left to right, top to bottom).
- Compositions are a spice. In a seven-minute film, a handful of collages lands; dozens become wallpaper. An independent review once flagged "too many stacks" in a cut that used them as filler for vertical clips.
- A lone vertical clip on a plate is not a composition. Give it a partner with a reason, an offset with type in its negative space, or the full frame through a subject-aware crop.

**Not when.** The panels are equally busy (the eye cannot choose); the moment needs the whole frame (a first word, a face reacting); the relationship needs explaining.

## 3. Seasonal graphic identities

A year-long film can be organised by seasons or movements, each with its own graphic identity, so the audience always knows where in the year they are without a title saying so.

- **A ground colour per section.** Paper plates and compositions sit on that section's ground (chapter `paper` in `edit_build`), taken from the footage of that season (the colour of autumn leaves, winter light, a summer sea), not from a palette preset. Keep one family: same lightness and saturation, different hue.
- **One recurring motif** that measures time. A ring of the year that fills progressively (the past arc faint, the current point bright) is one example; a growing line or a calendar strip are others. It appears at each section change and nowhere else.
- **Small-capital dates in the negative space** of an offset or a collage, quiet and late (after the picture has registered), on their own card track. A date is information the picture cannot give; a caption that names what is visible is not.
- Fix the system once in the style sheet (`motion-design.md`, "Art direction"): typeface, sizes, the ground colours, the motif's geometry and its timing against the music.

**Not when.** The film is short or not organised by time; the grounds would compete with colourful footage; the motif would need explaining. Do not reproduce another film's signature treatment: borrow the system thinking, not its look (`creative-reference.md`).

## 4. Independent vertical storytelling

A vertical film is its own film with its own organising idea, not a cut-down of the horizontal one.

- Choose the idea first: a count (§1), a question and its answer, one gesture repeated, a single day. The horizontal film's chapter structure rarely survives 90 seconds.
- Build from native vertical footage. Bands and tiles let landscape and vertical moments share a 9:16 frame without pillarboxing.
- Its opening is its own hook (the first second carries the idea), and its ending is a loop or a reaction, not the horizontal film's ending trimmed.
- It may share moments with the horizontal film, but not its order or its music edit. Measure overlap with the horizontal film's shot list and keep it a minority.

**Not when.** The director asked for a straight adaptation (a trailer for the long film); then say so in the treatment.

**Chronology-bound journeys.** When the film's story *is* its route (a road trip in order), the vertical version may keep the horizontal order. It still needs its own hook (fast, 1–3 s shots), its own music edit, its own composition and map scale (closer regional maps, bigger stamps) and its own loop ending; up to about 3 minutes is acceptable when the director asks for it. Say in the treatment that the order is shared and why.

## 5. Multi-panel subject-aware framing

A panel is a crop; it can lose its subject like any crop.

- **Track per panel.** Run `frame_track.py` on every band and tile, not only on full-frame shots. A band gets an **asymmetric** top/bottom crop with a compensating position that keeps the subject in the strip.
- **Window search.** When a panel's subject leaves the crop (`low`, `recompose`, `no-subject`), `frame_track.py --search` scans the clip for a window of the same length that keeps it; otherwise replace the panel.
- **Eased-key margin.** Premiere's eased (bezier) interpolation can overshoot between two keys close to the crop limit and uncover black rows mid-shot. `frame_track.py` keeps keys 24 px inside the limit (`--key-margin`); `render_match.py`'s edge scan catches anything that still leaks.
- Judge identity per used window (`subject-and-action.md` §1): in a collage, each panel is its own window.

## 6. Incremental incorporation of new footage

When the director brings new footage to an approved film, the film grows without losing what was approved. See `workflow.md`, "New footage for an approved film".

## 7. Reserved: photocopier, editorial grid and split-flap techniques

Placeholder. Three graphic techniques (a photocopier look for stills and archival material, an editorial grid
system for multi-panel compositions and type, and split-flap board transitions for counts, places and dates) are
being validated in a production. They land here, with when to use them and when not, once they have been used in a
finished film, generalised and tested. Until then, do not propose them as established recipes.

## 8. Concert films: concert first

**What.** A concert film is the music, seen. Long musical passages carry it: 10–20 s and more on one moment, cut on
the music's own structure (phrase, verse, chorus, a solo's entry, the band's breath), not on every beat. Titles
are short, 1–2 s: a song name, a place, a time, on a downbeat or a phrase start. Graphics are punctuation: they
mark a section or a song change and leave, they do not run over the music as a second film.

**Why.** The audience came for the performance. Interruptions (a title every few bars, a graphic system always on
screen, cuts on every kick) break the one thing a concert recording can give: the feeling of being there through
a whole passage.

**How.**
- Build the cut from the audio spine first: pick the passages that hold musically, place them whole, then decide
  where picture may change inside each one (a phrase boundary, a visual event that answers the music).
- Lengths follow the platform but the passages stay long: a 5–7 min long-form film is a handful of whole passages;
  a 90–120 s vertical film is two or three, not a montage of fragments.
- A title appears for 1–2 s on a structural point and is gone before the next phrase; a recurring title system
  (one place, one typeface) reads faster than a new design per song.
- Graphics enter at section changes and exit on a downbeat; a frame or panel system that stays for a whole song
  counts as an interruption unless the director chose it.

**When not.** A documentary about the band, the trip or the people is a different film: the concert is then one
voice among others and can be cut as such. Ask which film it is.

## How to propose them

In the treatment (stage 4), offer a structure as one of the directions, with a 10–20 second study of its first two cells or compositions, and say which moments would fill it. Record the chosen system (counts and cells, collage list with their relationships, grounds and motif) in `editing/paper-edit.md` so later rounds keep it.
