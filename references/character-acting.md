# Character acting driven by the voice

In dialogue animation the voice track is the performance's spine. The animator's job is to show the thinking that produces each line, and the thinking of whoever is listening. This reference turns an approved voice track and its cues into acting choices. Principles, exposure sheets and staging comparisons are in `references/animation-acting.md`; the 2D rig and motion vocabulary are in `expressive-2d-animation.md` where the expressive 2D engine has been merged; casting and the cues file are in `references/voice-casting-direction.md`; the gates are in `references/creative-quality-gates.md`.

## Listen first, then thumbnail

1. Play the line ten times before drawing. Mark where the thought changes, where the character decides, where they are surprised, and the one word the line hangs on.
2. Thumbnail one pose per thought, not one per word. A five-second line usually has two or three key poses.
3. Pose to the emphasis, not to every stressed syllable. Accent the main word with the head, hands or brows; let the others ride.
4. Act the subtext. "Sure, that will work" said by a nervous inventor is a held smile and a glance at the machine.

## Key poses

- Each key pose reads in silhouette and states one attitude.
- Change the line of action between key poses. A pose that only moves the mouth is not a new pose.
- Arrive at a key pose a few frames before the word it supports (often 2–4 frames at 24 fps): the audience reads the picture before the sound.
- Hold a pose long enough to read (8–12 frames at minimum), and keep it alive with breath or a small drift rather than a dead freeze.

## Listening is acting

The character who is not talking usually carries the scene's comedy.

- Give the listener a reaction for every line that changes their situation: a blink, a glance, a weight shift, a held breath.
- React to meaning, not to sound: the reaction starts when the listener understands, which may be the last word or a beat after.
- Plan the listener's response before the speaker finishes. In an overlap (the cue's `overlap_previous_s`), the interrupter's anticipation begins before their first word.
- Let one character hold still while the other moves. Two characters moving at once split the audience's attention.

## Eye acting

- The eyes lead: eyes move first, then head, then body, staggered by a few frames.
- A change of thought is a change of gaze. Eye darts mark thinking, a held stare marks a decision.
- Blink on a change of thought, at the start of a head turn, or to punctuate a realisation. Avoid metronomic blinking.
- Aim the gaze precisely: at a partner's eyes, at an object, or away for an inner thought. Track the target through a camera move.

## Anticipation and follow-through

- Every significant action gets an anticipation, sized to the surprise. A big laugh starts with a small intake; a recoil starts with a freeze.
- After the action, loose parts (hair, ears, coat, antennae) follow through and settle on their own beat.
- Speech has anticipation too: an inhale, an opened mouth, a lifted brow before the first word.
- Overlapping action keeps a pose alive; secondary action (a hand fiddling with a tool) supports the main action without competing.

## Personality-specific physicality

Each character should be recognisable from movement alone:

| Axis | Choose for each character |
| --- | --- |
| Tempo | Quick and darting, steady, or slow to start and hard to stop |
| Centre | Leads with the head, the chest, the hands or the belly |
| Restraint | Big gestures, small precise ones, or almost none |
| Habit | One signature gesture used sparingly (adjusting glasses, tapping a tool) |
| Reaction to failure | Collapses, laughs it off, gets defensive, gets curious |

Write these into the character's acting sheet beside the voice description, and keep the voice and the body telling the same story: a voice described as quick should not move slowly.

## Comedic timing

- Comedy lives in the pause before the reaction and the hold after the punchline. Read the gap in the cues before animating across it.
- The take: anticipation, a hold on the reaction pose long enough to land (often 12–24 frames), then release.
- Rule of three: set up, reinforce, break the pattern on the third.
- Cut or hold on the face that tells the joke. The reaction shot often beats the line.
- Do not animate over a laugh beat: give the audience room.
- A smaller reaction often plays bigger than a large one in deadpan comedy.

## Voice drives animation: the pipeline

1. **Lock the voice.** Use the approved takes and the scene mix with its cues JSON (`scripts/dialogue_assemble.py`). Check the cue file's `mix_sha256` against the mix you are timing to.
2. **Read the cues.** Per line: start and end in scene time, the gap or overlap before it, and word timestamps. The longest gaps are where reactions live; overlaps are interruptions to anticipate.
3. **Exposure sheet.** Lay lines and words on the sheet at the production frame rate (frame = round(seconds × fps)). Mark accents, breaths, gaps and overlaps.
4. **Key poses to thoughts.** Place key poses a few frames ahead of the words they support; place listener reactions in the gaps.
5. **Eyes and blinks.** Layer gaze changes and blinks on the thought changes.
6. **Mouth.** Generate a first pass of mouth shapes from the stem (for example a phonetic lip-sync tool), map them to the character's own mouth set, then correct closures (m, b, p), rounded vowels and held syllables by hand. Shapes lead the sound by about one frame.
7. **Body and secondary motion.** Add follow-through and overlapping action last.
8. **Review with sound at delivery size.** Check sync, readability and whether the listener's reactions land. Then the acting and lip-sync gates in `references/creative-quality-gates.md`.

When a line is re-recorded, regenerate the cues and re-time from the new file: never nudge old timings to fit a new performance by eye.
