# Workflows

How SPLICE87 approaches a production, with requests that work well. The examples are synthetic. The workflow itself was used to make a real travel film: a 5-minute YouTube film and a 90-second Reel from about 90 phone clips, landscape and portrait, 24 and 30 fps, some HLG.

## The shape of every production

| Phase | Stages | What happens | You decide |
|---|---|---|---|
| Discovery | 1 Brief | What the film is for, who it's for, its length, platforms and feeling | the brief |
| Analysis | 2–3 Ingest, catalogue | Technical catalogue (local), then a shot catalogue with moments and qualities | what's worth keeping |
| Direction | 4 Treatments, 5 Music | Three treatments that differ in kind; music chosen and mapped into phrases and sections | the treatment and the music |
| Story | 6 Paper edit | Shot-by-shot structure with reasons, opening and ending designed on purpose | the paper edit |
| Editing | 7 Rough, 9 Fine | Built in Premiere on versioned sequences, checked after each change | each cut |
| Review | 8 Review, 12 QA | An independent review of the export, with notes kept apart from measurements | what to change |
| Finish | 10 Colour and sound, 11 Platforms | Grade, mix by function, platform versions from the best material for each frame | the final look and mix |
| Delivery | 13 Export | Verified exports, publication package, handover | release |

You can enter at any stage ("we're at fine cut") or say "resume". The agent backfills only what that stage needs.

## Travel reel (vertical, short-form)

> Turn my weekend in Lisbon into a 45-second vertical reel. Unhurried, warm, a little playful. Portrait clips first; reframe landscape only when a moment is worth it.

The agent catalogues the footage and favours native portrait clips (it does not reframe everything). It proposes three treatments, for example observational with ambient sound, a music-led arc, or a photographic sequence. Then it maps the chosen music's phrases, writes a paper edit with a designed opening and a loop decision, and builds a 1080×1920 30 fps sequence in Premiere. Each export is checked with `verify_export.py --platform reel`.

## Footage from Apple Photos

> The trip footage is in my Photos library, 14 to 16 June. Bring in the originals, but don't touch anything outside those days.

The agent runs `photos_import.py inspect` with that date window and reports what it found: how many videos and photos, the total size, and how many originals live only in iCloud and would be downloaded. Nothing is exported until you agree. `import` then exports unedited originals of exactly that selection into `00 - Source/photos/`, checks each file's size against the library, records a SHA-256 manifest in `.film-editor/ingest/` and makes the files read-only. Items outside the window are never pulled in, and running it again imports only what is missing. Analysis continues from that folder as usual.

## Revisiting a published film

> Review my YouTube channel and recommend films worth revisiting. Then restore the 2018 vacation film faithfully and make a reel from it.

The agent catalogues the channel from metadata only, ranks candidates with reasons, searches the folders you name for the originals (fingerprints against a copy), records your authorisation before any download, and measures the chosen film. A faithful restoration is planned and previewed as a before/after split; the reel is a separate creative plan recomposed for the vertical frame. In Premiere, a clean original-reference sequence sits next to each versioned remaster. Details: [YouTube Archive & Creative Remastering](youtube-archive.md).

## Multi-format production (YouTube film and Reel)

> The 5-minute YouTube cut is approved. Make the Reel from the same material, not a shortened version of the film.

Each deliverable gets its own sequence and its own structure. The Reel is built for its frame and its first seconds, not trimmed down from the film. Shared decisions (grade, titles, music edits) carry over. Platform loudness targets and safe areas differ and are checked per file.

## Vertical footage in a horizontal film

Phone years are mostly vertical. Don't drop each vertical clip alone on a plate: give every vertical moment a composition with a reason.
1. Run `frame_track.py --detect` on the plan. Shots whose subject stays in the 16:9 crop (`ok`) play full screen with eased keyframes.
2. For shots marked `recompose`, try `--search` first. A different window of the same clip often holds the subject.
3. Otherwise compose them with `layouts.py`:
   - a **diptych** of two complementary moments (two angles of the same event, or the same gesture months apart);
   - a **triptych** of three views of one event;
   - a **sequence** of three windows of one clip around a laugh or cheer (`action_events.py` onsets), revealed on the beat;
   - an **offset** single on the section's ground, with a date or place caption in the negative space.
4. Give each section its own ground (chapter `paper`), so the plates follow the story's seasons or places instead of repeating one colour, and put captions on their own card `track`.
5. Check the compositions with `layouts.py check`, and verify the export with `render_match.py`.

Three habits that carry over between productions:
- **Sound-led openings and endings:** open on the strongest natural-sound event of the year (an `action_events.py` laughter or cheer peak with the most motion), and end on a voice or a reaction rather than on a graphic alone.
- **An independent vertical structure:** give the vertical film its own organising idea (a count, a question, a single gesture repeated), not a trimmed version of the horizontal film. `references/creative-structures.md` describes counting structures, motivated collages and seasonal identities, and `layouts.py count_structure` lays a count out against the cue.
- **A persistent identity-review manifest:** keep every flagged window (film, time, clip, why it is uncertain) in a file the director reviews next to the export. Attribute answers such as "girl" or "boy" are evidence about a face, not about who the person is, so they never remove footage the director chose on their own.

For a vertical film, use **bands** (2 × 960, 3 × 640) and 2 × 2 **tiles** for 9:16 sources. A band is a crop, so run `frame_track.py` on band shots too: it chooses the asymmetric crop that keeps the subject in the strip.

## Creative experiments

> Show me three different openings for the film, each under 15 seconds, then we'll pick one.

Experiments are cloned sequences with version numbers. The number of options you asked for is kept. Rejected ideas stay in the archive with notes. The ledger in `editing/creative-continuity.md` records what works, so a later revision never loses a strength without your say.

## Motion design and typography

> Design a title system for the film: one title card, location labels and an end card. Show me two directions first.

The agent drafts a style sheet (one typeface family, one easing family, one direction logic). It renders studies with the Swift renderer and places them in Premiere as ProRes with alpha, then checks entry and exit frames in the export.

## Colour pipeline

> Some iPhone clips look washed out after export. Check the pipeline.

The agent reads the colour tags with ffprobe and finds HLG sources in a Rec.709 SDR timeline. It applies Premiere's SDR Conform per source, re-exports, and confirms BT.709 tags in the file. Settings are per source, not one universal grade.

## Sound

> The music jumps in too loud after the quiet street scene.

The agent names the focus of the passage, measures both sides, and designs the entry (where the phrase starts, the fade length and curve, where the music sits under the scene). Then it measures the passage in context with `audio_qa.py --start/--end`. It reports measurements as measurements; whether it sounds right is your call, and your comments are logged to refine your sonic profile.

## Delivery

> Export the latest version for YouTube and Instagram and tell me if anything is wrong.

The agent exports with verified presets to new file names (it never overwrites). It runs `verify_export.py` (size, rate, colour tags, duration, black frames, loudness, true peak) and the audio gate, and lists FAILs, WARNs and what needs a human look.

## In development

Documentary editing from large personal libraries, Apple Photos discovery by place and person, transcription-led story discovery and films that grow incrementally over a year are being developed in a real production and are not available yet. See the [Roadmap](roadmap.md).
