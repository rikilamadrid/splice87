# Independent creative review

Technical QA (`references/delivery-qa.md`) says whether the file is correct. This review says whether the film works. Run it on a rendered export at stage 8 (rough cut), stage 9 (fine cut) and before stage 13, or whenever the director asks for a second opinion.

## Who reviews, and with what

A reviewer that did not make the cut: a fresh sub-agent, or a new session in either harness. The reviewer is read-only: it never touches Premiere or the project files. It writes its own measurements into a folder of its own, `.film-editor/qa/review-vNN-<who>/`, and one review file, `editing/creative-review-vNN.md` (copy `assets/templates/creative-review.md`).

Give the reviewer exactly this, and nothing else:

- the export;
- the brief, and an extract containing only the chosen treatment (not the alternatives, not the recommendation);
- a timeline read-out written by the editor: every clip with timeline in and out, source in, track, transitions and audio levels, **including any cuts or fades that are already inside a source clip**;
- the cut list from that read-out as a plain file of times, for `--cuts-file`;
- the director's requirements (`intent.py list --project ROOT`): what the director asked for, never how the editor answered it;
- this file.

Do not give it `decisions.md`, the editor's reasoning, or earlier measurement folders. It should react to the film, not to the intentions.

## Review scenes before assembly and presentation

Before full assembly, review rendered picture-and-sound studies for the opening, one demanding story relationship, each signature technique and a late scene. Record the setup, action, point of view and payoff as separate source intervals. Check direction of movement, eyelines, hand and prop continuity, and cause and effect. For an excerpt from an existing edit, inspect the first and last included frame and the adjacent frames when authorized. Keep privacy exclusions in the production's restricted requirements ledger.

Compare trims from the same take for replayed actions or gestures. Verify a separate high-speed take visually and preserve the intended cadence of location sound across retiming. Keep music, dialogue, location, ambience and effects editable. Compare meaningful events at the same narrative moment across versions. A location event that drops below its preceding graphic can need a listening check even when integrated loudness passes.

Before presentation, review chapters sampled throughout each rendered edition. Check the opening promise, the payoff, changes in energy, geographic orientation, title holds, and whether photographs and live motion each serve the scene. Evaluate portrait framing and timing in the portrait render. Record exact approved study and export revisions, source clocks, checked times, and who watched or listened. Keep creative notes distinct from decoder measurements and model-inferred observations.

For an archival extension, inspect the newly included decoded source range for cuts, fades and unrelated shots. Confirm the last intended source frame and the first excluded frame, then compare the affected edit with the actual render. Include the final visible picture under any closing graphic. Record an intentional internal cut in the read-out.

For production listening acceptance, name the exact export and have a person listen through the complete edition. Record who listened and when, with timecodes for source audibility, music recession and return, changes in dynamics, and continuity between scenes. Use the foreground map or aligned stems to check a duck against the planned event. A programme loudness reading describes the mix as a whole. Hearing the source clearly in context and the effectiveness of the transition require listening.

### Coverage and identification

- Start with a question and a time window. Use known positions, dates, source clocks, waveform events or scene clues to shortlist original recordings. Inspect frames across the full candidate interval and corroborate them with source audio evidence, such as a matching audible event, alignment against a verified recording, or the director's timecoded listening confirmation. Log the evidence for each stream. If the selects lack coverage, use `archive_coverage.py` and search the original collection within the narrowed interval. Widen the search when the evidence warrants it.
- Record the source identity, in and out, evidence, and confidence in the private project record. Separate inaccessible or absent media from a clip that was examined but remains unidentified. A thumbnail, detector label or filename is a lead. Keep song titles unresolved until the song manifest supports the exact excerpt. Confirm faces and source identity through authorised evidence and director corrections. Keep frames, recordings and identifying notes inside the private production.

### Musical progression

- Give each musical passage a story job. Mark the phrase, visible action and source sound that lead into the turn, plus the point where anticipation pays off. Select a phrase boundary, accent or resolved action for each important cut. Use beat synchrony for deliberate hits and leave room for a reaction or gesture to finish. Review the lead-in, hit and release together.
- Preserve authentic location sound where it carries action, atmosphere or identity. Align multicamera audio to a shared cue and check it again near the end of the used take for drift. Make sound bridges across cuts with motivated J- or L-cuts and aligned room tone. Record intended silent intervals with their purpose and boundaries. Inspect the stems and export waveform for unexpected gaps or missing source audio, and use listening to judge audibility and continuity.

### Composition in the delivery frame

- Start every panel and crop with the subject or action it is meant to show. Check subject and face visibility, eyeline, headroom and the placement of annotations through the used range. Inspect photographs and live footage at their actual output scale. Re-stage vertical edits for a phone and reserve safe areas for platform controls. In widescreen, use negative space for balance, scale or an information layer that serves the scene.
- Plan virtual camera views from one recording around distinct shot sizes, details or points of attention. Give each collage panel a visible role and time its entry, hold and exit to the passage. During review, compare active panels at the same time and flag repeated identical views, near-identical reframes, poor crops, or subjects hidden by masks or titles. In a multicamera edit, verify shared event alignment on both picture and sound before judging the cuts.

### Art direction in motion

- Choose references that fit the material and identify what to learn from each, such as type hierarchy, print texture or motion cadence. Build a distinct system for the film and prove the hardest graphic in a short rendered study. Era frames can orient the viewer. Annotations can sit beside a visible subject. Use full-canvas animated typographic masking, a waveform title tied to the verified excerpt, or a monochrome-to-colour change on a musical accent when it serves a specific beat in the story.
- Inspect the animation at entry, its intended reading hold and exit. Check hierarchy, contrast, overlapping titles, collisions with faces or platform controls, and empty areas with no compositional purpose. Check at phone size in each applicable orientation. Treat proximity to the actual subject and legibility across the hold as part of the proof.

### Story and revision checks

- Check the opening promise, the chronology or cues that explain deliberate jumps, and the final visual or musical callback. Give the ending room to resolve. Plan YouTube around progression and payoff across chapters. Give Instagram an immediately legible opening, a coherent short arc and a finish suited to the portrait composition. Trim generic commentary, repetitive spectacle and graphics that repeat what the viewer already understands.
- Recheck changed windows and their lead-in and aftermath in the actual render. Compare approved strengths against the version that best demonstrates each one in `editing/creative-continuity.md`, including when the latest request concerns a different track or layer. Record the version, orientation, timecode, what the evidence supports, and any pending human review. Keep the approved artifacts and decisions in the project.
- Technical QA establishes file and measurable timeline properties. Creative review establishes whether the composition, pacing, typography, music and story work together. Use sequence frames and measurements for supported observations, and ask an authorised person to assess movement, performance or musical feel when local analysis cannot. Resolve a finding in a small repeatable proof before rebuilding the full edition when the change can be isolated.

## What the reviewer can actually perceive

State this at the top of every review, because it limits every judgement below it.

| Evidence | How | Allowed when |
|---|---|---|
| Measurements of the export | `scripts/reference_fingerprint.py EXPORT .film-editor/qa/review-vNN-<who> --label vNN --review --cuts-file CUTS` (shots, pacing by fifth, quiet moments, loudness, picture changes against the beat) | always |
| Frames, contact sheet, and text read from them (`--frames --ocr`) | the files written by those options; `INDEX.md` gives each tile's time | only if the director has approved visual review for this project **in this environment** (recorded in `editing/state.md`), or the material is synthetic or licensed. Text read from personal frames is content from those frames and follows the same rule |
| The edit itself | the timeline read-out | always |
| Sound | cannot be heard. Loudness, quiet moments and beat positions are measured; everything else is the director's to judge | — |
| Motion and performance | cannot be watched. Inferred from frames and measurements only | — |

Never write as if you watched or listened. Say "the frames show", "the measurements show", "I cannot assess".

## First, reconcile the shot list

The script's cut detection is approximate: it misses cuts between similar pictures and invents some in fast action. Before using any number:

1. Compare the script's shots with the read-out's clips and with the frames. Build a verified shot table (start, end, length, what it is) and work from that.
2. Look for what a clip brings with it from its source: a cut inside the clip, a fade that has already started when the clip is cut off, a dissolve. The viewer sees these as part of the film. The report flags some interrupted fades; frames sampled every few tenths of a second around each cut find the rest.
3. If the music is a short repeating loop, bars and phrases mean nothing, whatever the analysis says. Say so.

## Questions

Answer each with an observation, its evidence and, where possible, a time in seconds. Assess originality, contemporary editorial composition, playfulness, art direction, rhythm and identity through specific moments and their effect. Use technical counts to support observations about timing or readability. Leave judgments about musical impact, comic timing and motion open when the evidence is limited to frames or measurements. "Cannot assess" is a valid answer.

1. **Arc.** Is there a coherent emotional progression: a beginning, a turn, an ending? Does intensity have a shape, or is it flat?
2. **Opening.** What promise do the first seconds make? Identify the first image, sound and text. Judging from available evidence, do their composition and timing create curiosity, identity and rhythm? What job does any establishing shot, location title or fade perform?
3. **Holds.** Is each shot held long enough to read, and no longer? List shots under about 0.7 s whose content needs reading, and long shots where nothing develops.
4. **Pacing.** Where do a hold, pause, surprise or change of density shape attention or humour? In a short study, compare individual shot lengths. Flag stretches whose repeated lengths or predictable joins flatten the intended rhythm.
5. **Transitions and vocabulary.** Does every transition, move, speed change or composition the viewer sees have a reason (time, memory, chapter, a match, a reveal), including those inherited from source clips? List each one and its apparent reason. Is the vocabulary varied where the film needs variety and plain where a cut is best? Are moves eased (no linear starts and stops) and enlargements within the source's resolution? Flag template-like devices (`editorial-vocabulary.md`, "Restraint").
6. **Music and picture.** Does music support the edit or drive it? Count the editor's cuts on the beat against all of them; if nearly all are on the grid, say so; if a planned hit misses its accent, say by how much.
7. **Art direction.** How do framing, photographs, type, graphic movement and colour form a distinctive composition? Identify one choice that belongs to this film. If a graphic feels like a preset, identify a change to hierarchy, framing or timing that would give it a role. Check whether entries and exits finish cleanly.
8. **Typography.** Do hierarchy, scale and position serve the image and its tone? Check coherence and legibility through size, contrast, time on screen and safe areas for each format.
9. **Sound design.** From the timeline read-out and measurements: are tracks organised by function, is each place's bed continuous across its cuts, does music enter, recede and leave on phrases, do personal moments lead, does every effect have a job? Run `audio_qa.py EXPORT --compare PREVIOUS` and attach its timestamped problem list. Challenge creative choices as well as compliance. Mark everything perceptual for the director's ears (see "Audio review" below).
10. **Voice.** Which human gesture, tactile detail, unexpected connection or playful beat gives the film its own point of view? Where does its editorial language feel contemporary and specific? Identify any moment that feels interchangeable with a generic travel montage.
11. **Ending.** Which action, image, photograph, sound, emotion or callback gives the final moment its meaning? Is it prepared and given room? Does the YouTube cut deliver on the opening’s promise? If a Reel loops, what does the return add? Mark sound and motion judgments that need direct viewing.
12. **Excess.** Unnecessary shots, effects or repetitions: list candidates to cut, with the reason.

13. **Continuity.** Using `editing/creative-continuity.md` and the previous version's read-out, has any approved element disappeared (a title card, a sequence, a sound moment, a technique)? List each with its old and new time.

Then two more sections: where the film departs from the brief and the chosen treatment, and whether each departure is an improvement; and the limits of the material, meaning what no edit of this footage and this music could achieve.

## Creative criteria (rendered result, not plans)

Judge the export, not the plan. For each criterion, name the evidence: sampled frames, measurement, or the director's ears.
- **Narrative:** the opening makes a promise, and the ending pays it off (ST1, ST2, ST6). Sections progress, with no plateau longer than the film can afford.
- **Rhythm:** the measured shot lengths per section (`reference_fingerprint.py`) match the paper edit's rhythm lines, and contrast is planned (ED6).
- **Techniques in the render:** every card chosen in `editing/creative-direction.md` is visible or audible at a timecode you can name. A technique missing from the render is a finding. So is one used without a job.
- **Graphics:** typography hierarchy, legibility at phone size, no clipping (`--check --strict` per orientation), compositional balance and negative space, one idea per beat, and motion that eases and settles rather than presets.
- **Geography:** places and routes match their sources (graphic manifests: symbolic routes declared). Maps clarify, not decorate (MP1).
- **Photographs:** each still has a job (PH1). Movement serves the image (PH2). Photo and footage pairs are the same moment or place (PH5).
- **Music:** the identity holds, and nothing in the film is the default chamber or generic library sound. Cues enter, turn and leave on phrases (MU3). Rights are cleared for everything exported.
- **Sound:** graphic SFX land on their cues and are tactile, not loud. Ambience is continuous. J- and L-bridges are present where planned. Silence is placed.
- **Originality:** the look differs from the director's previous film (`style-history.jsonl`) unless the director asked for continuity. Nothing reads as a copied reference style.
- **Horizontal and vertical:** each version is re-staged for its frame (VT1–VT3), not cropped.

## Audio review

An independent audio reviewer gets the export, the previous export, the mix plan files (foreground map, sound design, music, processing) and the brief. It writes, in this order:

1. **"I cannot listen."** Everything below is measurement, read-out or inference.
2. **Timestamped problem list** from `audio_qa.py` on the export, each item marked: confirm (fix), probably designed (ask), or false positive (why).
3. **Matched-loudness A/B** against the previous version (`--compare`), per section, with what changed and whether the plan says it should have.
4. **Plan versus result:** places where the export departs from the foreground map, music plan or processing notes (a bed that stops at a cut, a recession that did not happen, an effect without a job).
5. **Challenges:** creative decisions it would question (music too constant, a personal moment buried, a silence that feels like a dropout, too many accents), with a suggested change.
6. **For the director's ears:** the few moments that matter most to hear, with times.

## Output

- **Evidence used** (the table above, filled in), and the verified shot table.
- **What works** — three to five specific things, so they are protected in the next pass.
- **Observations** — a table: time, observation, evidence, suggested action, and priority (must fix, should try, optional).
- **Departures from the brief and treatment**, and **limits of the material**.
- **Questions for the director** — things only the director can settle by watching and listening.
- **No score.** Do not rate the film out of ten or produce a single number. Artistic quality is not reducible to one, and a score hides the specific notes that matter.

## After the review

The editor reads the review with the director. The director decides which notes to take. Accepted notes go into `editing/review-notes.md` and are applied on a new sequence version; rejected ones are recorded with the reason, so the next review does not raise them again. Notes about the tools or this procedure go to `~/.splice87/HANDOFF.md`.

## Director-feedback compliance

Before a revision is shown, report every active requirement in the ledger (`intent.py check --project ROOT --plan|--production ... [--readback|--render] --out editing/compliance-vNN.json`). For each one, give the requirement, the affected source, the correction made, the timeline location, the evidence and what remains uncertain. Give each the level its evidence supports, and no higher:

1. **planned**: the plan or production does it.
2. **implemented**: the build ran.
3. **readback-verified**: the editor's timeline readback (`--readback`) does it.
4. **render-verified** requires direct evidence from the exported artifact for that requirement. A successful build
   receipt from `--render` corroborates execution and leaves the checklist at its plan or readback level.
5. **creatively reviewed**: the independent reviewer saw it in the export and wrote so in `creative-review-vNN.md`.
6. **director-approved**: only the director's word.

Use `story_review.py review-init --project ROOT --export FILE --reviewer NAME --author NAME --out RECORD.json` to include the active hard requirements. The independent reviewer records `pass` or `fail`, the observed `at` timecodes, and notes for each evaluated requirement. Set `basis` to `creative-review` for a judgment or `render-measurement` for a measured property of the export. `intent.py check --review RECORD.json --export FILE` reports those observations, and definitive delivery reads the same record under `creative_review.record`. A changed instruction or export needs fresh evidence. An exact opening observation records compliance for its instruction and scope. Film approval remains the director’s decision.

A hard violation blocks acceptance. Hard requirements needing creative judgment may be pending during a review draft. A definitive delivery requires a checked observation. Missing media identity or lineage still needs its own evidence, and a creative observation cannot clear a mechanical source violation. Judge preferences such as tone, humour and pacing in the review. Sound measurements support the review. Record listening findings only after someone has listened.


## Exact creative artifact approvals

Use `story_review.py approve-artifact` to record an explicit director decision for a concept, style frame,
opening study, creative direction, or complete film. Pass `--project`, `--scope`, the stable `--concept` ID,
`--version`, `--artifact`, `--approved-by`, and one `--dependency` per source needed to reproduce the preview.
The record stores relative paths, the approved scope and hashes of the exact bytes. Give a regenerated result
a new version and preserve the original decision.

`story_review.py check-approval RECORD --project ROOT --scope SCOPE` checks the same scope and all referenced
bytes. A dependency change invalidates that decision for the changed material. The old record and its listed
sources remain protected during cleanup, reversible holds and purge, including dependencies shared with
other scanned productions. Portable manifests include approval records and their recorded
dependencies, with links outside the copied production flagged. The complete-film lifecycle and delivery
checks remain separate from this artifact decision.
