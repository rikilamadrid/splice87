# Workflow: the 13 stages

Each stage lists its purpose, inputs, steps, outputs, the gate (what the director approves before moving on) and which reference to load. Templates live in `assets/templates/`. Copy one into `<project root>/editing/` the first time it's needed. Keep `editing/state.md` current at the end of every stage and session.

Conventions:
- **Workspace:** documents go in `editing/`. Machine output goes in `.film-editor/` (`analysis/`, `music/`, `qa/`, `frames/`), never inside the footage folder.
- **Sequences:** `{PROJ} {DELIV} {stage} v{NN}[ {variant}]`, for example `LIS YT rough v03` or `LIS REEL fine v02 opening-B`. An approved sequence gets ` APPROVED` appended and is never edited again.
- **Exports:** `exports/{PROJ}_{DELIV}_{stage}_v{NN}_{YYYYMMDD}.mp4`, never overwritten.

## 1. Discovery and creative brief

- **Purpose:** agree what the film is for and how it should feel before touching footage.
- **Inputs:** the director's intent, the project `CLAUDE.md` (deliverables, constraints), the creative profile.
- **Steps:** ask only what you can't infer: audience, feeling at the end, the story in one sentence, must-have moments, things to avoid, music direction and licensing context, deliverables and lengths. Propose answers from the profile and context, and let the director correct them.
- **Start of project: a brief radar pass.** Spend one focused pass (minutes, not hours) on `references/creative-radar.md`: pick two or three principles that suit this footage and this brief, and note in the brief how each will be reinterpreted, not copied. Refresh an entry only if it is stale or missing; never claim to have watched a work you only read about.
- **Creative direction (default, minutes not hours):** run `scripts/creative_direction.py init --project <root> --film-type <type>`. Then draft the creative direction from the brief and the first look at the material: promise, protagonist, story spine, visual, musical and sound identity, and where photographs, maps, graphics and history could serve. The director corrects it; nothing is final yet.
- **Output:** `editing/brief.md`, a new `editing/state.md`, `editing/creative-direction.md` (draft), and `editing/creative-continuity.md` from `assets/templates/creative-continuity.md`.
- **Gate:** the director approves the brief.
- **Load:** `references/craft.md` (storytelling, platforms), `references/creative-radar.md`.

## 2. Ingestion and technical analysis

- **Purpose:** know the material objectively: formats, orientation, rates, quality signals, near-duplicates, usable segments.
- **Inputs:** footage folder path (read-only) and free disk space.
- **Steps:** check free space. Run `scripts/analyze_footage.py <footage> <project>/.film-editor/analysis`; results are cached, so re-runs are cheap. Summarise orientation split, frame-rate mix (flag non-standard and VFR clips), HDR or rotation issues, sound quality, and near-duplicate groups. Decide sequence settings to match the deliverables, not the majority of clips. Profile the sources' audio once with `scripts/audio_profile.py <footage> --project <root>` (cached by path, size and mtime: loudness, floor, bands, wind and rumble indicators, clipping, phase, quiet and energetic passages). Import into Premiere bins only when editing begins (stage 7) and only with the director's agreement.
- **Output:** `.film-editor/analysis/catalogue.md`, `catalogue.json` and contact sheets.
- **Gate:** none. Report the findings and any technical risks.
- **Load:** `references/footage-analysis.md`.

## 3. Visual analysis and shot catalogue

- **Purpose:** turn measurements into editorial knowledge: what each shot shows and what it could do in the story.
- **Inputs:** stage 2 output, and the cloud-visual-review permission recorded in `state.md`.
- **Steps:**
  - Without visual permission: build the catalogue from measurements, file names, metadata and the director's notes. Ask them to describe or tag key shots, or to grant permission for this project.
  - With permission: review the downscaled contact sheets and representative frames in `.film-editor/`, never full-resolution originals. Describe content, shot size, composition, movement intent, light and emotional value.
  - In both cases, mark which columns are measured and which are judged. Flag weak technical shots that carry strong emotion; don't drop them.
- **Output:** `editing/footage-catalogue.md`, with its "visual review basis" line filled in.
- **Gate:** the director confirms the selects, the must-haves and any shots to exclude.
- **Load:** `references/footage-analysis.md`, `references/craft.md`.

## 4. Creative treatment proposals

- **Purpose:** offer distinct directions before committing.
- **Inputs:** brief, catalogue, profile, the reference library (`~/.splice87/library/INDEX.md`), and any reference the director names for this film.
- **Steps:** if the director gives a reference, fingerprint it first (`references/creative-reference.md`). Write three treatments that differ in kind, not just tempo: give each a different dominant language (`references/creative-languages.md`). Fill every field of `assets/templates/treatments.md`, including reference influences, editing grammar, pacing curve, motion graphics vocabulary and suitability for the footage. Each treatment names the technique cards it would use and the ones it would leave out (`creative_direction.py suggest`, `technique_search.py --ids`), and a seed family for its look. Recommend one and say why. For a substantial new creative identity, [compare style frames and make an animated study](creative-lab/creative-studies.md). If the director requests several animated options, keep the requested option count and render each from its own source.
- **Output:** `editing/treatments.md`.
- **Gate:** resolve the treatment and, where a study is used, how the chosen identity works in motion. Follow the production mode's approval point. Fix the film's look in `editing/art-direction.json` and complete `editing/creative-direction.md`.
- **Load:** `references/craft.md`, `references/creative-languages.md`, `references/creative-reference.md`; `references/motion-design.md` if graphics are part of a treatment.

## 5. Soundtrack selection and music analysis

- **Purpose:** choose music that serves the treatment, and map its structure for cutting.
- **Inputs:** the chosen treatment, the musical identity in `editing/creative-direction.md`, and candidate tracks, either supplied by the director or found by the agent.
- **Music supervision (`references/techniques/music.md`):**
  - Write the identity first, then search, with spotting (thinking vs feeling cues, where music stops).
  - The agent may propose tracks from licence-clear catalogues (CC BY or CC0, verified on each track page; never NC or ND for publication) and download candidates as **temp**, with the licence evidence recorded.
  - Nothing is **cleared** for publication until the director approves the track and its licence evidence (track page, licence, date snapshot, attribution text) is in `editing/music-cues.md`.
  - Never default to chamber music or generic library beds.
- **Steps:** for each candidate, run `scripts/music_analysis.py <track> <project>/.film-editor/music` and note tempo, confidence, phrases, sections and loudness. `scripts/audio_profile.py <track>` adds a cached profile with quiet and energetic passages, timbre shifts and harsh bands, which help choose entry and exit points. Judge fit by arc and phrasing, not BPM alone. Record licensing for the target platforms; flag anything unclear. Listening to audio in the cloud needs the same permission as frames; otherwise rely on the director's ear and the measurements. Confirm the downbeat by ear before cutting to the grid.
- **Output:** `.film-editor/music/<track>.music.json` and `.markers.json`, with the music choice and licence noted in `editing/decisions.md`.
- **Confirm the map:** render `scripts/click_track.py` for the chosen track and have the director confirm the bar start and phrases by ear. Until they do, the map is provisional.
- **Gate:** the director approves the track, or the shortlist to test as variants in stage 7.
- **Load:** `references/footage-analysis.md` (music section), `references/sound-and-music.md`.

## 6. Story structure and paper edit

- **Purpose:** design the cut on paper, where changes are cheap.
- **Inputs:** treatment, catalogue, music map.
- **Steps:** split the film into beats or sections aligned with the music phrases. Assign clips with in/out points from the candidate segments, adjusted for story. Note sound for each section (who leads: music, voice, ambience or silence; the place's bed; bridges and J/L-cuts), the transition or vocabulary choice at each important join and why (`references/editorial-vocabulary.md`; a plain cut is often right), and titles. Check total length against the deliverable target. Plan the portrait or square version where native footage serves it better.
- **Creative-direction gate:** `scripts/creative_direction.py check --project <root>` must print READY before the paper edit is presented.
- **Output:** `editing/paper-edit.md` (with a rhythm line per section, a spotting table and the graphics list by kit component), plus `editing/titles.md` if there are titles.
- **Gate:** the director approves the paper edit.
- **Load:** `references/craft.md`.

## 7. Rough cut in Premiere

- **Purpose:** get the structure on a timeline quickly and faithfully to the paper edit. **Build early:** the first real timeline should exist in the first editing session (a plan built with `native_build.py`, which journals every step and resumes with `--resume` after an interruption). Prefer visible, incremental progress in Premiere over long preparation outside it; revisions are surgical (`native_build.py --update`), not rebuilds (see "Execution safeguards").
- **Inputs:** approved paper edit, the open project confirmed by identity check. Where the production mode requires sign-off on an animated study, obtain it before building the full rough cut. Carry its approved choices into the rest of the film.
- **Steps:**
  1. Back up the `.prproj` with a dated copy.
  2. Create the bins and import the selects.
  3. Create the sequence with the deliverable's settings and the name `{PROJ} {DELIV} rough v01`.
  4. Lock the music and ambience tracks once they're placed, and place the music above the audio tracks that linked clip audio will use.
  5. Place shots section by section. Take a checkpoint before each section and re-read the timeline after it.
  6. Add phrase markers from the music map.
  7. Use straight cuts first. Transitions come later and only where motivated. Place kit graphics (`motion_kit.py render … --sfx --seq-in`) from their `package.json` with their SFX stem on the SFX track; a graphic's source spec stays editable in `graphics/`.
  8. **Audio loop inside cutting** (`references/audio-aware-editing.md` §6): before inserting, moving or changing a sound, name the passage's focus and measure its context. Design the transition from both sides, never just at the visual cut. Then measure the affected passage in a short local render with `audio_qa.py FILE --start A --end B`, correct and re-measure. A notice (≥ 3 LU local rise) must be designed; an investigate (≥ 6 LU) must be justified or fixed.
- **Output:** the rough sequence and a log entry in `editing/decisions.md`.
- **Gate:** the director reviews it in Premiere.
- **Load:** `references/premiere.md` (required), `references/craft.md`.

## 8. Director review

- **Purpose:** capture the director's notes precisely and turn them into actions.
- **Inputs:** the sequence under review, plus the director's notes (spoken, typed or as Premiere markers, read with `get_markers`).
- **Steps:** record each note with its timecode. Classify it as a project decision or a candidate permanent preference, and ask before promoting a preference to the profile. Propose a response for each note; for contested choices, offer variants (see the experimentation loop below).
- **Keep the director's word in the ledger** (`scripts/intent.py`, stored in `editing/brief.json`, so it survives compaction, new sessions, delegation, restarts and a backend change). Every rejection, must-have, person correction or standing instruction becomes a requirement: `intent.py add --kind exclusion|inclusion|protagonist|participant|sound|tone|humour|pacing|geography|format|treatment --text "..." --source "review of vNN"`. Use `--hard` for what the director stated as a rule ("never", "must", "not that clip"); a matter of taste stays a preference. Rejected footage gets `--media FILE` (and `--range A-B` when only part was rejected): it is then refused by its size and SHA-256 wherever it appears, under any name, as a freeze frame or inside a rendered composition. When a note contradicts an earlier one, `intent.py supersede ID` keeps both, with the newer in force. People: `intent.py participant --id P2 --label ... --confirmed-by director`. An unconfirmed person is never a named introduction or hero shot. Ask the director only about consequential ambiguities.
- **Check the edition runtime on the file that will be delivered.** For a strict maximum use `intent.py add --project ROOT --kind format --hard --scope edition:instagram --max-duration 180 --text "Portrait must be at most three minutes"`. Use `edition:instagram` or `edition:youtube` as declared in the delivery package. Use `--scope film` for the master. `delivery.py check` probes each applicable file and refuses any amount over the limit. Keep the requested readable holds in the edit and inspect the titles on the rendered edition at a realistic viewing size.
- **"Find something better" goes back to the original archive**, not only to the selects already made. Run it in six steps:
  1. Record the note and anything it rejects (`intent.py add`).
  2. Read the coverage (`archive_coverage.py report CATALOG --project ROOT`): what share of the library has been looked at, what is not local, and what was used in the last recorded version.
  3. Rediscover (`archive_coverage.py rediscover CATALOG --project ROOT --want "<the note in plain words>"`). Inspect the listed unexplored original ranges first when the director asks for stronger material. Prior use is checked by source range across recorded versions. Review unused selects and matching notes separately. Excluded ranges are withheld while safe neighboring ranges remain available.
  4. Look at the stretches it points to (`visual_search.py query`, deep sheets, transcripts) and index what was never indexed. A director screenshot can be queried with `visual_search.py similar SCREENSHOT --project ROOT`. Treat matches as candidate locations and confirm the original moving footage. Inspect the exact source range and record what makes the moment important to the story. Use director-confirmed annotations for named identities.
  5. Propose the new material with its evidence (where it is, what it shows, why it answers the note). Say plainly when the archive has nothing better.
  6. After the revision, record the version's uses (`archive_coverage.py record ... --version vNN`), so the next report is true.
- **Check edited archive boundaries before building.** Run `analyze_footage.py source-window FILE START END`
  for excerpts and freeze selections near an existing cut. Times are relative to the first presented video frame.
  Pass `--confirmed-shot START END` using verified shot boundaries from the source. It reports exact source PTS
  for the selected first and last frames and their neighbors. It refuses to pass a range outside the confirmed
  shot unless an intentional cross-shot excerpt was explicitly selected with `--allow-cross-shot`.
  Preserve the source hash and JSON in the production evidence. The independent build (`independent_build.py`) now
  conforms each clip's range from the same decoded timestamps (`source_conform.py`, `references/backends.md`): it
  refuses an ambiguous trim or retimed range with evidence, accepts an intentional cross-shot excerpt only with a
  recorded reason (`--conform-spec`), and after `--render` reads the export back for the first and last intended
  picture and the audio offset. Other routes still need their backend trims and exported boundary frames checked
  separately; the source probe alone cannot verify either.
- **Verify derivatives.** Motion Kit records the named movie's digest and source identities. A render beside a
  manifest, a legacy movie without a recorded digest, or an intermediate with missing lineage is unverified.
  Rebuild it from known sources or register verified lineage before using it with a hard exclusion.

- **Output:** `editing/review-notes.md` and the requirements ledger (`intent.py list`).
- **Second opinion:** review representative picture-and-sound studies before full assembly, then run an independent chapter review on each rendered edition before picture lock (`references/creative-review.md`). The director decides which notes to take.
- **Gate:** the director confirms the action list.
- **Verify before showing the revision:** `intent.py check --project ROOT --plan PLAN.json` (or `--production`) must report no hard violation. Then verify what the editor actually holds with `--readback` where available, and inspect the relevant picture or sound in the export. Attach the build result with `--render` as execution evidence. Use `story_review.py review-init --project ROOT` with the exact export to include the hard instructions. Attach the reviewed record to `intent.py check --review RECORD.json --export FILE` and to the final delivery package. Report each note at the level its direct evidence supports, with its timeline location. A note is not done because the plan meant to do it. Builders refuse hard violations before touching an editor, and a definitive delivery is blocked by one.
- **Load:** `references/craft.md` as needed; `references/creative-review.md` for the review.

## 9. Fine cut

- **Purpose:** apply the notes and refine rhythm, continuity, motivated cuts and J/L-cuts.
- **Inputs:** approved action list and the latest sequence.
- **Steps:** clone to the next version (`fine v01`), apply the notes, and refine trims on movement and gesture. Shape sound transitions with the audio loop (`references/audio-aware-editing.md` §5–6: technique chosen from both sides, measured in context). Add only motivated transitions and moves from `references/editorial-vocabulary.md`, eased, after checking handles. Verify after each edit. Before closing the version, check `editing/creative-continuity.md`: nothing approved has been lost. Repeat stages 8 and 9 until the director approves.
- **Output:** the fine sequence, which gets ` APPROVED` appended when the director approves it.
- **Gate:** the director approves picture lock.
- **Load:** `references/premiere.md`, `references/craft.md`.

## 10. Colour and sound design

- **Purpose:** give the film a consistent atmosphere and a warm, comfortable, immersive sound world. Sound is a discipline equal to picture, not a finishing touch.
- **Inputs:** the locked cut, colour direction from the treatment, the profile, the foreground map.
- **Steps:**
  1. Clone the locked cut first (`grade v01`), because an approved sequence is never edited.
  2. **Colour:** balance shots first (Lumetri Basic, addressed by property index), then apply the look. Keep skin tones natural. Measure consistency locally (frames saved with `returnImage:false`, then compared with ffmpeg) and test treatments as variants.
  3. **Sound** (`references/sound-design.md`, `references/sound-mixing.md`, `references/sfx-vocabulary.md`): graphic sounds come from each graphic's cue sheet (`sfx_cues.py`), never hand-sprinkled whooshes; a timeline organised by function (DIA, LOC, AMB, SFX, MUS); continuous beds so cuts are not heard; music that enters, recedes and leaves on phrases; personal moments leading; SFX only with a job; corrective processing per source; gentle automation; loudness last, as a gain change.
  4. **Audio gate (equal to the picture gate):** `audio_qa.py` on the reference mix (with `--stems` for masking) and on the export. Technical findings are corrected automatically; judgement findings are fixed or marked designed with a reason (`references/audio-aware-editing.md` §8); a matched-loudness A/B against the previous version; an independent audio review; the director listens. A film is not finished because its picture is cut and its loudness passes.
- **Output:** the graded and mixed sequence, with settings logged in `editing/decisions.md`, and the audio QA report.
- **Gate:** the director approves the look and the mix.
- **Load:** `references/premiere.md`, `references/craft.md`, `references/sound-design.md`, `references/sound-mixing.md`, `references/audio-aware-editing.md`, `references/delivery-qa.md`, `~/.splice87/sonic-profile.md`.

## 11. Platform adaptations

- **Purpose:** make each deliverable work natively, not just fit the frame.
- **Inputs:** approved master and the deliverables table.
- **Steps:** create a sequence for each deliverable (landscape, portrait, square) at its spec. Prefer native portrait footage for the portrait version and reframe landscape shots only where it serves the shot. Re-pace for the platform: a faster hook, length limits, safe zones for titles and UI. Regenerate titles for each frame size from `editing/titles.md`.
- **Output:** a sequence per deliverable, plus `editing/export-spec.md`.
- **Gate:** the director approves each version.
- **Load:** `references/delivery-qa.md`, `references/craft.md` (platform storytelling), `references/premiere.md`.

## 12. Technical and editorial QA

- **Purpose:** catch problems before delivery, using independent evidence rather than Premiere's own reports.
- **Inputs:** a candidate export of each deliverable.
- **Steps:** export to a new versioned file. Run `scripts/verify_export.py` and the pre-delivery audio gate, `scripts/audio_qa.py EXPORT --platform youtube|reel`, against the spec. Correct technical audio findings automatically. Every judgement finding gets a fix or a `designed` reason. Check the result against `~/.splice87/sonic-profile.md`. Also check the timeline: gaps, offline media, framing and scale, transition durations, title legibility, colour consistency, abrupt audio cuts, clipping, and licensing status. **Continuity check:** compare against the previous delivered version using `editing/creative-continuity.md` and confirm that no approved element (a title card, a sequence, a sound moment, a technique) has disappeared; any removal needs the director's explicit instruction. **Creative QA (`references/creative-review.md`):** confirm in the rendered export, from sampled frames and measurements, that every technique chosen in `editing/creative-direction.md` actually appears, and that nothing was used only because it was available:
- every graphic passes `motion_render --check --strict` in each delivered orientation;
- map places and routes match their sources (each manifest's honesty flags);
- graphic SFX land on their cues;
- the measured rhythm (`reference_fingerprint.py`) matches the paper edit's rhythm lines.
Report failures with timecodes and fix them on a new version.
- **Output:** a report in `.film-editor/qa/` and the QA result recorded in `editing/export-spec.md`.
- **Gate:** every check passes, or the director accepts the remaining issues in writing.
- **Load:** `references/delivery-qa.md`.

## 13. Final exports and handover

- **Purpose:** deliver final files and leave the project easy to reopen.
- **Inputs:** the QA-passed versions.
- **Steps:** make the final exports, never overwriting earlier files. Hash them. Save the project only with the director's approval, after a dated backup. List sequences, licences, title specs and open items. Clean up only temporary files the agent created, and only with agreement.
- **Default cover assets:** every finished video gets one YouTube thumbnail (16:9) and one Instagram cover (vertical), each built on a real frame of the finished film, with the source frame and timecode recorded, verified by local measurement (`references/publication.md` sections 0, 3b, 3c). Skip only if the director has explicitly disabled it; record that in `editing/state.md`.
- **Publication package:** for each film going public, in addition, make three thumbnail concepts (cinematic, editorial, contemporary) from real footage or photographs, a contact sheet, an independent reviewer's pick, three title options plus a recommendation, the description, and a rights note that keeps creative approval apart from publication rights. Follow `references/publication.md`.
- **Output:** files in `exports/`, `exports/thumbnails/` (thumbnails, editable sources, `YouTube Metadata.md`), plus `editing/handover.md`. Record the film's look with `creative_direction.py record --project <root> --film <name>`, so the next film doesn't silently repeat it.
- **Gate:** the director accepts the delivery, including the two cover assets (or a recorded opt-out). Publication also needs the rights note resolved.
- **Load:** `references/delivery-qa.md`, `references/publication.md`.

Gate: `scripts/delivery.py check --project <root>` reports `delivery: COMPLETE` (the package in
`references/publication.md` §7), then the director's approval is recorded with `lifecycle.py set approved`.

## Entering mid-way

Find the stage's minimum inputs and backfill them in the lightest way that works:

| Entering at | Minimum needed | Quick backfill |
|---|---|---|
| 3–4 | analysis catalogue | run stage 2 (cached, fast) |
| 5 | brief, or a one-line intent | ask for three lines of intent |
| 6 | chosen direction, selects | a short treatment paragraph, approved verbally |
| 7 | paper edit, or the director's spoken structure | write a minimal paper edit from what they say |
| 8–10 | an existing sequence | identity check; clone it as `vNN+1` before editing |
| 11–13 | an approved master | confirm which sequence is the master; mark it ` APPROVED` only on the director's word |

Record backfilled items in `state.md` as "provisional".

## Resuming

Read `editing/state.md`, run the identity check, then `get_sequences`, and confirm that the active sequence and its last checkpoint still exist. If Premiere shows changes outside prmcp (the `changedOutsidePrmcp` flag, or timeline differences), describe them and treat the director's manual edits as intended. Restate the stage, the open decisions and the next action in three lines, then continue.

## Execution safeguards

Premiere work is slow, blocks on dialogs and can be interrupted. Each of these exists because a real production lost work without it (mechanics in `premiere.md` §6b):

- **Verify the connector before expensive work.** `session.py preflight` ready, panel connected, no modal dialog, before any analysis or build that depends on Premiere.
- **Open the canonical project early.** Identity check (name, path, no other project open) at the start, not at the first failure.
- **Build real timelines early.** A first native build of the rough cut as soon as the paper edit exists; polish an existing sequence rather than planning in the abstract.
- **Make incremental, visible progress in Premiere.** The director watches the sequence grow; every build writes a journal, and `editing/state.md` names the sequence and the step.
- **Reuse imports.** Existing project items are reused by name, path and size; imports go in small batches with their own timeout. Never import the same file twice.
- **Checkpoint.** `create_checkpoint` before every structural edit (`--update` does it itself); a checkpoint restore renumbers every clip.
- **Resume by reconcile.** After a timeout or an interruption run `--resume`, which reads Premiere's real state and continues; never re-run a build from scratch, never repeat a step that cannot be verified.
- **Make surgical revisions.** A minor revision is `native_build.py --update` on a clone (only the changed items), not a full rebuild.
- **Avoid redundant renders.** Do not export, re-export or regenerate stills and graphics whose inputs have not changed; reuse the previous render and say so.
- **Fail fast on connector unavailability or modal dialogs.** Exit 3, 4, 5 or 7 stops the work: tell the director what to look at (a dialog, the panel, the lease), and do not retry or work around it. Chained commands stop at the first non-zero exit.

## Direct instructions

Do the instruction within the current stage's safety rules (identity check, checkpoint, verify) without re-running earlier stages. If it conflicts with an approved decision or would touch an ` APPROVED` sequence, say so and offer a variant. Log any change to the cut in `decisions.md`.

## Experimentation loop

Use this for three alternate openings, pacing variants, soundtrack tests, colour treatments or alternate endings.

1. Name the question and what will be compared.
2. Clone the base sequence once per variant: `{PROJ} {DELIV} {stage} v{NN} {variant}`, for example `opening-A`, `opening-B`, `pace-tight`, `music-2` or `grade-warm`.
3. Change only what the question is about. Keep everything else identical so the comparison is fair.
4. Give each variant a marker at the point of difference, with a one-line description.
5. The director reviews the variants side by side in Premiere. Export short comparison clips only if they ask for them.
6. Record the choice in `decisions.md`. Keep rejected variants until handover unless they want them deleted.

Mechanics and recovery are in `references/premiere.md`.

## Revisions are cumulative (permanent rule)

Every revision builds on the previous version. Improving one aspect (sound, rhythm, an ending) never authorises removing successful elements elsewhere.

- Keep `editing/creative-continuity.md` (template in `assets/templates/`): what the director liked, what they asked to change, what they rejected, techniques worth preserving, and outstanding feedback. Update it after every note and every delivery.
- When a brief replaces a section (a new ending, a new music track), carry the approved elements of the old section into the new one unless the director asked for them to go. If an element truly cannot survive, say so before delivery and offer how to keep it.
- Before delivery, compare the new version with the previous one against the ledger and record the result in the delivery note.

**Strengthened after a Reel lost its accelerating photo sequence and its SFX in later rounds:**
- **New feedback is additive.** Treat it that way unless the director explicitly asks for something to be removed or replaced. A note about one element ("lower the music", "new graphics") never licenses rebuilding a neighbouring element.
- **Keep a cumulative positive ledger.** Every element they praised, and every element that survived several rounds without complaint, is an *established strength*. Record it in the ledger with its film, time range, the version where it was best, and how it was built (plate file, script, EDL rows, SFX events), so it can be restored exactly.
- **Compare against the best earlier version, not only the previous one.** Before delivery, check each established strength against the version where it was best (frames, timing, SFX present and audible). If it is weaker or missing, restore it or flag it in the delivery note.
- **Technical work never costs a creative strength.** A remix, a soundtrack change, a loudness fix, a graphics overhaul or a new transition must not remove or dilute an established strength. Find the way that keeps it.
- **Audible, not just present.** For designed SFX and tactile sounds, continuity means perceptible in context (measure the passage), not merely still on the timeline.
- **Delegated editors** receive the ledger, the list of established strengths and their best versions in their brief, and must report "kept / improved / changed and why" for each.

## New footage for an approved film

When the director brings new material to a film they have approved, the film grows; it is not rebuilt.

1. **Inventory first.** List the new assets with capture date, duration, orientation and source; check them against the film's scope (dates, events, exclusions) exactly as the original selection was checked, from the originals' metadata.
2. **Find duplicates and near-duplicates** against everything already catalogued (same file under another name, an edited copy, a burst, a second phone at the same moment): by content hash, then by capture time and duration, then by a picture comparison. A duplicate of a shot in the cut is not new material.
3. **Analyse only what is new** (incremental: cached results for known assets are reused) and place each new moment in the existing structure: which section, which slot, which composition.
4. **Protect human corrections.** Everything the director changed by hand (a trim, a reframe, a mix move, a replaced shot), and every established strength in `editing/creative-continuity.md`, is fixed. Rebuilding from the plan must not undo them: build the new version as a clone, and diff it against the approved version shot by shot.
5. **Replace only if better, and say why.** A new moment replaces an approved one only when it serves the same slot better (stronger action, clearer subject, better sound), and the change is listed for the director with both versions. Otherwise it goes into a free slot, extends a section that was thin, or waits in a "new and strong, not used" list.
6. **Keep the timing system.** New material is cut to the same cells, anchors and markers; if a section has to grow, it grows by whole bars or phrases, and the downstream music edit is checked.
7. Deliver as the next version with a short change list (added, replaced and why, untouched), and run the full QA (render match, subject QA, audio gate) on the whole film, not only the changed shots.

## Feedback loop

For every note, decide:

- **Project decision:** it applies to this film. Log it in `decisions.md` with the scope `project`.
- **Continuity:** every note also goes into `editing/creative-continuity.md` (liked, change, rejected, preserve, outstanding).
- **Listening feedback:** when the director comments on how a passage sounds (painful, too loud, too quiet, distracting, choppy, unnatural, or good), record it with `audio_qa.py feedback FILE --start A --end B --note "their words"`. Then interpret the measured relationship to its context and update `~/.splice87/sonic-profile.md` when it repeats (`references/audio-aware-editing.md` §9).
- **Profile candidate:** it sounds like lasting taste ("I never want…", "I always prefer…"). Log it with the scope `profile-candidate` and ask whether to keep it for future projects. Change `~/.splice87/creative-profile.md` only after a yes, noting the date and the source project.

When a note conflicts with the profile, the note wins for this project. Never change the profile silently.
