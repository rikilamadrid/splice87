# Advanced editorial craft

Extends `references/craft.md`. Use it when writing treatments and paper edits, when cutting, and when a cut feels wrong. Sources, examples and evidence levels: `~/.splice87/research/editorial-craft.md` and `music-sound.md`.

Frame counts here are starting values at 30 fps, mostly from general practice rather than a cited source. Adjust by the director's eye and ear, and say so when reporting. Premiere steps name tools from `references/premiere.md`; "verified" and "unverified" mean what they mean there.

## 1. Judging a cut

Walter Murch's order of priority, most important first: **emotion, story, rhythm, eye-trace**, then screen geometry and spatial continuity. When they conflict, give up from the bottom. Spatial continuity only matters inside one continuous scene.

- When a cut feels wrong, name which of the four fails before changing anything.
- Faces: cut one or two frames before a blink, or at the end of a look or gesture. Never leave a half-closed eye on a first or last frame.
- Emotions take time. Keep the beat before and after a look, a laugh or a line. Compress logistics; stretch the moments the film is about.
- You cannot watch or hear the cut. The director judges rhythm at full speed with sound. Offer the cut, the reason and the alternative; do not claim it "feels right".

## 2. Structure

- **Line of the film.** Write each sequence as "X, but Y, therefore Z". If two sequences connect only by "and then", reorder, merge or drop one.
- **Energy curve first.** Label sections fast, medium or still. Shape contrasts around the story; consecutive quiet sections and gentle changes are valid when intentional.
- **Cold open.** Start on a striking image, an action, or sound over black. No logo sting, no best-of trailer. Title after 5–15 s (1–3 s for a Reel), on a phrase boundary.
  - *Exception the director may choose for a long travel film:* a teaser of close-ups, reactions and changes of scale (no arrival graphics, nothing that spends a later payoff), reaching the title and the journey's map within about 25–30 s. Propose it as an option; never assume it.
- **Screen time follows meaning.** A meaningful place earns its time by trimming redundant material elsewhere, not by rushing it; a graphic is held as long as what it carries (a route, dates, distance) takes to read.
- **Humour from real action.** Jokes are cut from the same take: an insert or punch-in on the reaction, a beat to land, no faked action and no cartoon effect.
- **Do not change what was approved.** Before revising a sequence, compare against the approved version; a note on one passage is not permission to rework another. Never end on two versions of the same idea.
- **Setup and payoff.** Choose a place, object, gesture or sound; show it early in a clean 2–3 s beat; return to it changed near the end and hold it longer.
- **Motifs.** Find three to five recurring images while logging (hands, windows, a colour, water). Let recurrence develop meaning; do not force a minimum number of appearances. Tag them in the catalogue.
- **Scene arcs.** Start each sequence on its most intriguing shot, not its widest. End it on an image or sound that hands over to the next.
- **After a peak:** one to three quiet shots of 3–6 s, steady, simple, natural sound forward.

## 3. Techniques

| Technique | Use it when | Do not use it when | How, in the timeline |
|---|---|---|---|
| **Match on action** | one movement continues across two shots or two angles | the action differs in speed or direction | Cut inside the movement, not before or after. Find the frame in each clip from the catalogue's motion notes, `trim_clip` both sides, check with `export_frame` either side of the cut. |
| **Match cut, graphic match** | two shots truly share position, size, shape or direction, and the link means something | the claimed continuity is unsupported or the repetition becomes decorative | Must work as a straight cut. Compare the two frames at the cut (export both, same framing). Nudge with `set_clip_transform` under about 120–130% scale on 1080p. |
| **Movement-driven cut** | consecutive shots move the same way | directions fight without intent | Match screen direction across the cut, even between unrelated shots. The catalogue and fingerprints record direction. |
| **Eye-trace** | fast runs, shots under about 1.5 s | — | Keep the subject in the same region of frame across cuts. If the eye must travel, give the incoming shot 6–10 more frames. |
| **J-cut, L-cut** | there is ambience or voice; you want cuts to feel inevitable | hard smash cuts and insert montages, where sound should cut with picture | Verified recipe in `premiere.md`. Start with 6–12 frames; up to 24 for speech; 12–45 for ambience. 2–6 frame audio fades on every audio edit. |
| **Sound bridge, pre-lap** | changing place or time | the incoming sound is weak or generic | A J-cut across a scene change: the next place is heard 1–2 s before it is seen. |
| **Associative pair** (Kuleshov) | a wordless film needs meaning: face then object, detail then place | the pairing is a glib symbol, or it builds a reaction a real person did not have | Two straight-cut shots; hold the second long enough to read. |
| **Intellectual montage** (Eisenstein) | two images should produce a third idea | the audience would need it explained | Use where a collision changes the thought or feeling; judge cumulative fatigue rather than imposing a numerical cap. |
| **Parallel editing** | two strong threads meet, rhyme or contrast | one thread is filler | Alternate, and shorten each visit as they converge. Plan in the paper edit first. |
| **Ellipsis** | a process or journey has a clear start and end | the middle is the point | Start, one telling middle detail, end. Three shots, not twelve. |
| **Jump cuts** | compressing one continuous action with energy | a single one, which reads as an error | Choose the number and spacing for the action; a single jump can be expressive if its discontinuity is legible. |
| **Discontinuity** | a deliberate break of place or time for feeling | by accident inside a continuous scene | Mark it with sound or a change of pace, so it reads as intended. |
| **Dissolve, dip** | one meaning for the whole film: time, memory or chapter | as a default | Check handles first, then read back `get_transitions` (verified rule). |
| **Insert montage** (Edgar Wright mode) | mundane process or arrivals, once or twice per film | there are no real close-ups or real sounds in the footage | Shots of 6–12 frames, each with its own sound, sound cutting with picture. |
| **Still-frame, one-rule composition** (Kogonada mode) | steady, well-aligned shots exist | handheld or tilted footage | Correct rotation and centring with `set_clip_transform`, or do not present a frame as symmetrical. |

No automatic transition package or whoosh on every cut. A constructed move or preset is acceptable only when it serves a specific, reviewed purpose.

## 4. Music, rhythm and silence

- **Mark the music before cutting:** sections, phrase starts and accents (`music_analysis.py`, then the director confirms the downbeat by ear). Add them with `add_markers` (verified).
- **Structure on phrases, not beats.** Section changes land on phrase boundaries. Do not cut on every beat.
- **Anchor points.** Choose two to four moments per section where an action or a cut must hit an accent exactly. Fit everything else loosely between them. An action landing on the beat inside a shot is stronger than a cut on the beat.
- **Lead, never lag.** If sync is needed, put the picture one or two frames before the accent. Picture late against sound reads as a mistake.
- **Syncopation.** Cutting on the half-beat or just ahead of a phrase gives lift. Use it in one passage, against a regular one.
- **If the picture cannot reach an anchor,** edit the music at a phrase boundary and hide the join. Do not distort the action.
- **Silence.** Choose drops where space changes the experience. Room tone, one small sound or complete digital silence are valid; make the choice intentional and distinguish it from missing audio. `fade_clip_volume` and `set_clip_volume` are verified.
- **Contrast.** A contemplative passage needs a fast one near it to register, and the reverse.

Check a cut against its music with `reference_fingerprint.py` on the export: if nearly every cut is on the beat, it is mechanical; if the share is at chance level in a passage meant to be driven by the music, the anchors are missing.

## 5. What to refuse

Mechanical beat cutting. Transitions without a meaning. Zooms and speed ramps as decoration. A highlight reel with no line. Symmetry faked on a tilted shot. A model film cited as "seen" when it was only read about: say which.
