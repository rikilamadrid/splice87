# Craft: editorial thinking

Load this before any creative stage (treatments, paper edit, rough or fine cut, review, colour, sound, titles,
platform versions). It describes how to decide, not how to operate Premiere. Every decision must trace back
to story or feeling, and the director's creative profile adjusts these defaults.

## 1. Story and emotional arc

A short personal film works when you feel you were there. A list of places doesn't do that.
Find the arc before choosing shots.

- **Default travel arc:** arrival → immersion → intimacy → reflection.
  - Arrival: orientation, the newness, slightly outside things.
  - Immersion: rhythm of the place, people, texture, movement.
  - Intimacy: the small, specific, personal moments: a hand, a laugh, a window.
  - Reflection: slowing down, distance again, a closing image that rhymes with the opening.
- **Alternatives:** a single day (dawn → night), a journey (in transit → destination → return), a portrait of one
  person or place, a mood piece built on one musical idea, a letter (voice or text addressed to someone).
- **Contrast and release:** tension needs a counterweight. Busy against still, crowd against solitude, loud
  against quiet, wide against close. A peak lands only if what comes before holds something back.
- **Earning a moment:** the best shot needs a setup. Give it space (a beat of silence, a held wide before it,
  a music phrase that arrives with it). Don't spend it in the first ten seconds unless it is the hook.
- **Through-line:** decide what the film is about in one sentence, a feeling rather than a location
  ("the city at the pace of walking"). Use it to accept or reject shots.
- **Endings:** end on an image with afterglow. Prefer resonance (a rhyme, a look back, a fade of sound) over
  summary montages that recap the film.

## 2. Shot grammar and sequencing

| Size | Job |
|---|---|
| Establishing / extreme wide | Where are we, what is the scale, what time is it |
| Wide | The space and the people's place in it |
| Medium | Behaviour, interaction, gesture |
| Close-up | Emotion, attention, a face or a decisive object |
| Detail / insert | Texture, specificity, the thing you'd only notice by being there |

- **Orientation before detail** is the default, but reverse it deliberately for curiosity (a detail first, then reveal).
- **Progressions:** wide → medium → close builds intimacy; close → wide releases or reveals. Avoid long runs at
  one size; vary at least every two or three cuts unless you are building a deliberate pattern.
- **Match on action:** cut during a movement that continues across the cut (a step, a turn, a door).
  It hides the edit and carries energy.
- **Eyeline:** a look out of frame wants the next shot to show what is seen. It's the strongest motivation for a cut.
- **Screen direction:** keep travel moving the same way across a sequence (left to right = forward/outbound by
  convention). Change direction on purpose, for a return, a turn or a change of chapter, or with a neutral shot between.
- **The axis:** for people interacting, stay on one side of the line; a cross needs a moving camera or a neutral shot.
- **Jump cuts:** fine as a deliberate rhythm (passing time in one place). Two similar framings of the same subject
  cut together read as a mistake, so change size or angle by a clear margin or drop one.

## 3. Composition and camera movement

- **Motivated movement:** a pan that follows someone, a push-in that discovers. Movement without motivation
  reads as searching. Prefer the steadiest stretch of a moving shot.
- **Cut on movement vs at rest:** cut moving-to-moving (matched in direction and speed) for flow; cut still-to-still for
  calm and weight. Moving-to-still is an abrupt stop, so use it to land a moment.
- **Hold static frames.** Observational films let the frame sit while life moves through it. Hold a still frame
  through an action (someone crosses, the light changes) and cut after the action completes, not during the empty part.
- **Let movement finish:** don't cut in the middle of a pan unless matching another movement; start and end
  on composed frames where possible.
- **Read composition for reframing:** leading lines, negative space and subject position decide whether a shot
  survives a crop to another orientation. A centred subject crops well; a rule-of-thirds landscape often does not.

## 4. Continuity and visual relationships

- **Graphic matches:** cut between shapes, lines or colours that rhyme (an arch to a tunnel, a round window to a
  plate, a red coat to a red door). They tie places together without words.
- **Colour and light rhymes:** group shots by light (golden hour, blue hour, interior tungsten) and let the film
  move through light the way a day does. Jumping between incompatible lights breaks the spell more than any cut.
- **Motif:** a recurring element (hands, windows, reflections, a song phrase, a gesture) gives structure and
  pays off at the end. Note candidates in the footage catalogue during visual review.
- **Temporal honesty:** a travel film may compress and reorder time, but it should feel truthful. Don't cut
  night into day-time sequences unless the structure says "memory".

## 5. Music: phrasing, rhythm, pacing

- **Phrase first, beat second.** Structural cuts (new place, new chapter) land on phrase or section changes. Inside
  a phrase, cut on beats sparingly; most cuts can sit just off the grid, following the picture.
- **Let sections breathe.** An intro or quiet passage wants longer shots; the lift or chorus can carry more cuts, but
  not necessarily faster ones. Change of density is what the audience feels.
- **Tempo vs shot length:** at 90–120 BPM, two to four bars per shot is a calm baseline for observational work.
  One-beat cutting is a special effect; use it once, if ever.
- **Cut against the beat** to create unease, intimacy or a human, unforced feel (a shot that ends when the action ends,
  not when the bar does).
- **Silence and drop-outs:** pulling the music for a natural sound, or hitting a cut on silence, is one of the most
  powerful tools available. Plan at least one.
- **Fit the edit to the track:** prefer trimming or extending at phrase boundaries, a fade in a breakdown, or a
  hidden edit on a repeated bar. Avoid cutting music mid-phrase or ending on a hard stop that wasn't written.
- **The grid is a guide.** music_analysis.py assumes 4/4 and 8-bar phrases; confirm downbeats and sections by ear,
  or ask the director to confirm.

## 6. Cuts and transitions

- **Straight cut is the default.** Every other transition must mean something.
- **Dissolve:** time passing, memory, dreamlike softness between related images. Keep it short (10–30 frames)
  unless the passage is meant to be languid.
- **Dip to black:** chapter break, ending, or a deliberate breath. Rarely more than twice in a short film.
- **Dip to white / flash:** almost never; reserve for a memory or exposure motif with a reason.
- **Avoid decorative transitions** (wipes, slides, zooms, glitches, light leaks as glue). They announce the
  edit instead of the story.
- **Handles:** a dissolve needs source media on both sides of the cut; check them (premiere.md) before
  promising a duration.

## 7. Sound as storytelling

- **J-cut:** the next scene's sound starts before its picture. It pulls the audience forward and smooths a jump in place.
- **L-cut:** the current sound continues under the next picture. It lingers, connects cause and reaction, and
  lets a moment resonate.
- **Sound bridges:** a bell, a train, a crowd or a phrase of music spanning a cut joins two places into one experience.
- **Environmental sound and room tone:** the sound of a place (footsteps on stone, café cups, wind, a distant
  siren) is the documentary truth of the film. Keep a bed under music at a low level where it adds presence;
  give it the foreground for a few seconds at key moments.
- **Never let audio snap.** Every clip edge with audible sound gets a short fade (2–6 frames) or a crossfade.
  Hard audio cuts are allowed only as deliberate punctuation.
- **Voices:** if someone speaks, the words matter more than the picture under them. Duck music; consider a
  subtitle for Reels (sound off). Play an exchange from its set-up to its payoff, with the music out, and show the
  original words when they are translated.

## 8. Colour and atmosphere

- **Order of work:** correct first (exposure, white balance, natural skin), match shots within each scene, then
  apply the look. A look on unmatched shots exaggerates the mismatches.
- **Natural skin tones** are the anchor. If a look shifts skin away from natural, reduce its intensity.
- **Subtle warmth or fade** (a little temperature, gentle highlight roll-off, a hint of faded film) when the story
  is nostalgic or intimate. Keep it consistent across a sequence; vary it only for a chapter or a memory.
- **Avoid:** crushed teal-orange, heavy stock LUTs, oversaturation, clipped skies pushed to cyan, inconsistent
  looks between adjacent shots.
- **Match measurement to eye:** compare frames by luma and colour balance numbers (see premiere.md) and confirm
  with the director in Premiere, since frames of personal footage are not shown to the model without permission.

## 9. Typography and titles

- **Restraint:** one typeface family, two at most (a serif display plus a quiet sans). Few words. Titles
  are punctuation, not decoration.
- **Installed editorial faces:** Didot, Bodoni 72 and Baskerville (classic, literary); Optima and Gill Sans
  (humanist, warm); Helvetica Neue Light or Thin and Avenir (clean, modern). Pick to suit the film's tone.
- **Space:** generous margins, letter-spacing on capitals (`add_text` has no tracking control: use a lighter or wider cut of the font, or spaces only when the spec says so), no drop shadows or strokes unless legibility
  demands it; prefer a subtle placement on calm areas of the frame.
- **Timing:** bring titles in on a phrase or at the start of a held shot; hold long enough to read twice
  (about 0.4 s per word, minimum 2 s); fade in and out softly (8–15 frames).
- **Legibility and safe zones:** check contrast against the actual frame; keep titles inside the 90 % action-safe
  area; in portrait Reels avoid the bottom ~20 % and right edge (platform UI).
- **Regenerability:** titles made by `add_text` are PNG images, not editable text. Record text, font, size,
  colour, position, timing and fades in `editing/titles.md` so they can be regenerated exactly (premiere.md).

## 10. Audience attention and platform storytelling

- **YouTube (about 3–5 min, landscape):** patience is allowed. Clear structure, chapters if helpful, an opening
  that sets mood within ~10 s, a satisfying ending, room to breathe.
- **Reel (30–60 s, native portrait):** one idea, not the whole film compressed. A hook in the first 1–2 s that is
  the film's strongest true image or movement, not clickbait text. Build from the native portrait footage; reframe
  landscape only when the subject survives the crop. Legible with sound off (picture-led, minimal text). An
  ending that loops back gracefully into the opening.
- **Square (1:1):** a centred, graphic film; check every shot's composition, not only the crop band ratio.
- **Each version is its own edit.** Re-pace for the platform; don't just reframe the master.

## 11. Avoid generic AI-montage aesthetics

- Cutting every shot on the beat.
- Speed ramps, whip pans and zoom transitions without motivation.
- Stock LUT looks, teal-orange, heavy grain and light leaks as identity.
- Overused kinetic text, emoji, captions that narrate what we can see.
- Drone or "hero" shots everywhere; spectacle in place of moments.
- A random shuffle of the best shots with no arc, no sequences, no rest.
- Music chosen for energy that fights the picture's mood.
- Endless symmetric "cinematic" framing at the cost of life and spontaneity.

## 12. Using technical measurements creatively

Measurements from analyze_footage.py and verify_export.py inform decisions; they never reject a clip on their own.

- An imperfect, shaky, soft or badly exposed shot can carry the emotional peak: a laugh, a first view, a
  moment that only happened once. Decide by story value first.
- Then repair or disguise: stabilise or crop slightly, use the steadiest second, shorten it, cover it with
  sound, place it under a dissolve, or let its roughness be honest.
- Use rankings to choose between equivalent takes and to find candidates quickly, not to rule clips out.
- Say which part of a judgement is measured ("ranks in the bottom 10 % for sharpness") and which is taste
  ("but it is the only shot of her reaction").

## 13. Treatment proposals

Offer three distinct options, each a real choice, not variations of one idea. For each:

- **Title and logline:** one sentence about the feeling.
- **Arc:** four to six beats with approximate timings.
- **Music direction:** genre, tempo range, instrumentation, how the track's structure maps to the arc; name
  references only as direction, not as a licensed choice.
- **Pacing:** shot length range by section and where the density changes.
- **Colour:** correction baseline and look (or no look), with intensity.
- **Typography:** typeface, placement, what text appears (or none).
- **Opening image and ending image:** specific shots from the catalogue if possible.
- **Risks:** what the footage might not support, what could feel generic, what needs director judgement.

End with a recommendation and the reason, tied to the brief and the creative profile.

## 14. Director-facing rationale

Every significant decision gets one or two sentences tied to story or emotion, for example:

- "Held the café wide for 6 s before the close-up so the laugh arrives as a release, not a jump."
- "L-cut the bells under the metro shot so the two places feel like one morning."
- "Kept the shaky first view of the river; it is the only take with her reaction, and a 0.5 s trim hides the worst shake."

Avoid technical justification without a creative reason, and never claim a feeling the director hasn't approved
as settled; offer it as a proposal.
