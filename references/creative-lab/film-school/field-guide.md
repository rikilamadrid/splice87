# SPLICE87 Film School

**Experimental, local to this branch.** This is an opt-in teaching layer inside Creative Lab. No new editor, agent service, skill installation, production gate or automatic style selection. The [audit](audit.md) identifies what already exists. The [handoff](handoff.md) separates offline work from future native acceptance.

**Start on paper.** [Six visual studies](storyboards.md#six-films-on-paper) · [Identity rehearsal](#choose-an-identity) · [Listening worksheet](storyboards.md#listening-worksheet) · [Six lessons from finished films](casebook.md#decisions-from-completed-films) · [Supervision check](#supervise-an-argument) · [Native handoff](handoff.md)

## Reusable vector artwork

[Illustrator plates](motion-lab.md#illustrator-plates) cover a single revisable drawing. When the evidence includes a cleared master and two reusable parts, add `vector-master,components=2` to the existing `has` list. A suitable comparison may include `vector_study`. This field is optional teaching advice. The approved rig, direct cut and live footage remain the controls. Keep the account, private references and any native files local.

## One decision before one effect

An editor writes two sentences about the **viewer**. “The ticket still looks usable. Now the viewer realises the whole crossing has been missed.” Name the evidence, the least elaborate cut that can make the point and the discovery that would justify doing more. Pick one row. Read its short lesson. Use [the casebook](casebook.md) only for the relevant example.

| Job in the brief | Viewer problem | Minimum material beyond a before/after and intent | Lesson |
|---|---|---|---|
| `essay` | A conclusion gets ahead of its best objection | Script and plan | [Editorial story](editorial-story/SKILL.md#supervise-the-script) |
| `ending` | The summary repeats the image | Plan and a proposed last action | [Editorial story](editorial-story/SKILL.md#supervise-the-script) |
| `performance` | A read has emphasis but no clear listener | Script for direction on paper | [Music and sound](music-and-sound/SKILL.md#direct-a-voice-before-choosing-a-cue) |
| `reaction` | The decision disappears between lines | Video and a documented change | [Editorial story](editorial-story/SKILL.md) |
| `bridge` | The viewer loses the next place or emotional thread | Video and two-sided join observations | [Conceptual transitions](conceptual-transitions/SKILL.md) |
| `analogy` | Two objects should carry one argument | Picture, both centres, matching shape and a semantic link | [Graphic metaphor](graphic-metaphor/SKILL.md) |
| `sequence` | A comparison needs to be understood in order | Graphics and verified values | [Motion principles](motion-principles/SKILL.md) |
| `emphasis` | The wrong word attracts attention | Graphic setting and, for rhythm, dialogue | [Kinetic type](kinetic-type/SKILL.md) |
| `occlusion` | Foreground and background compete with the message | Graphics and a photo or clip | [AE compositing](ae-compositing/SKILL.md) |
| `phrase` | The score obscures a turn | Music with dialogue, ambience or footage | [Music and sound](music-and-sound/SKILL.md) |
| `proof` | A claim needs an accountable source | Archive and provenance | [Archive evidence](archive-evidence/SKILL.md) |
| `relationship` | One still cannot explain what changed | Two or more photos | [Photo collage](photo-collage/SKILL.md) |
| `orientation` | The audience cannot place two events | Two places and provenance. A verified track is separate. | [Cinematic maps](cinematic-maps/SKILL.md) |
| `continuity` | Two sources disagree in colour | Video or photo and a technical record | [Colour science](color-science/SKILL.md) |
| `study` | A reference works for unclear reasons | A lawful reference or published account | [Reference analysis](reference-analysis/SKILL.md) |
| `review` | A cut passes technical checks yet feels generic | A plan, then independent playback evidence | [Creative QC](creative-qc/SKILL.md) |

## Choose an identity

**Before commissioning a graphic, describe the film with its logo hidden.** Start from three existing observations, a material, a gesture and a sound. Protect the one moment that must play without interference. Use this five-minute rehearsal in the existing creative direction notes. Nothing needs to be generated.

| Time | Decision | Evidence to keep |
|---|---|---|
| 0–1 min | Name what only this film could supply. Trade the opening with another film in the same genre. | One physical detail that makes the swap fail. If any shot could host it, go back to the material. |
| 1–2 min | Draw the protected action at entry, midpoint and exit. Shade the area it occupies across all three. | A stable margin for type, or a decision to wait for the next shot. Reserve caption space. Recompose for vertical. |
| 2–3 min | Choose a display voice from the subject and a restrained reading face. Assign a ground, ink and a single accent to a named action. | One real letterform or object behind the choice. Confirm a neutral reading without colour. Keep documentary colours intact. |
| 3–4 min | Write what the opening promises, where the title becomes readable and which action reclaims the screen. | First and last clean frames, a sound that carries the handoff and a reason for any transition. |
| 4–5 min | Hide the effect. Compare the direct cut with the same sound. Ask a reader to name the action and what changed. | One gain that justifies the treatment, or the decision to stay with the shot. Preserve any approved version. |

Example for [Low water](storyboards.md#low-water) — the rust line stays fixed while steps return. The name borrows its baseline. The boat owns the first clean frame after the title. If the audience sees a decorative underline and misses the change of tide, remove the line.

Put the choice and the rejected option in `editing/creative-direction.md`. Use the existing [cross-film identity comparison](../README.md#creative-identity-across-films) and `editing/art-direction.json` for production records. A similar palette can be justified. A different palette alone cannot make repeated staging original. [Compare the six title studies](storyboards.md#six-films-on-paper).

### At a production boundary

The v1.36.0 baseline includes `creative_identity.py`, [independent creative review](../../creative-review.md), [proof review](../../../scripts/review_gate.py) and [Adobe coordination](../../adobe-scheduling.md). These are separate from the experimental Film School lessons, paper checks and native studies on this branch.

Use the questions only on an unresolved choice in a scheduled review. Do not start a parallel test, reopen a signed-off edit or break a production hold. Keep the current runtime pinned through live work. At a saved boundary with operations complete and leases handed back, the production and release owners can compare the approved release with the active version, review relevant compatibility and rollback notes and agree any change. Never upgrade merely to read this guide. A capability requires its own [native evidence and founder decision](handoff.md#evidence-and-integration).

## Offline rehearsal

From the isolated checkout, these commands read only the source and fictional data. They do not initialise a production, check a lock or use a renderer.

```sh
D=examples/motion/film-school
python3 -B scripts/film_school.py
python3 -B scripts/creative_recipes.py study "$D/performance.json"
python3 -B scripts/creative_recipes.py study "$D/analogy.json"
python3 -B scripts/technique_search.py --ids ED4,ED5,ST6
python3 -B scripts/story_review.py qa "$D/paper-a.json" --school-notes "$D/notes-a.json" --json
python3 -B scripts/story_review.py qa "$D/paper-b.json" --school-notes "$D/notes-b.json" --json
python3 -B scripts/story_review.py qa "$D/paper-cup.json" --school-notes "$D/notes-cup.json" --json
```

Start with [the performance brief](../../../examples/motion/film-school/performance.json) if you have only a script. `has` describes available material. Do not paste the script, voice reference or personal details into a public example. For a paper argument use `job` `essay` with `has` `script,plan`. For a callback use `ending` and `plan`. Each returns to an existing lesson and proposes a reading test before recording.

For a visual comparison start from [the analogy example](../../../examples/motion/film-school/analogy.json). Supply `job`, existing `intent`, distinct `before` and `after`, and a Creative Lab `has` string. Counts use `photos=2` or `places=2`. `provenance` and `track` are editor declarations that still need source verification. Optional `format`, `tone` and `used` (recipe IDs in order) use the existing vocabulary. Reuse requires a `reprise` explaining what is different this time. For joins supply [existing transition evidence](../transitions.md) in `join.out` and `join.in`. Give each side a `kind` consistent with `has` and at least one observation, such as a direction, sound or shape. Count a map or graphic as `graphics`. If a graphic match wins, use `analogy` and explain the shared meaning in `link`. A matching shape alone is insufficient.

A successful `study` returns **compare-only** with a single lesson, existing card IDs, control and optional recipe pointer. This is a question for the editor. A null recipe means the comparison uses editorial judgement directly. An existing recipe is a craft reference, never a dispatch instruction. In this initiative use the native implementation in the lesson. **keep-control** (exit 1) lists missing conditions. Malformed input exits 2. A reported comparison cannot activate a skill or grant approval. Existing `find` and default `qa` remain unchanged.

## Review a paper edit

Use the existing story plan's `video` items with stable, unique IDs and times in seconds. Supply the separate [notes example](../../../examples/motion/film-school/notes-a.json). Bind `plan_sha256` to the bytes actually inspected, using `shasum -a 256 PLAN.json`. A changed plan requires fresh observations. Keep both private when using real material. The sheet covers the plan only. Reconcile any separate graphics packages and the actual export independently. Each item ID maps to an object. Omit unknown optional fields.

| Field | Observation | What to challenge |
|---|---|---|
| `origin`, `detail` | `camera`, `archive`, `generated`, `template` or `design`, and one specific detail | A generated image or preset without a film-specific anchor. Check generic AI aesthetics, inconsistent objects and unsupported detail by eye. The code cannot detect AI authorship. |
| `transition`, `reason` | Transition vocabulary name on the incoming shot, and what the join conveys | Any departure from a cut without a stated reason. Confirm the handles separately. |
| `source_id`, `reprise` | Stable original archive ID across aliases, and a new reading on a return | Repeated still or overlapping source intervals. Use plan `sourceIn` and `sourceOut` in seconds. Absent marks imply a normal-speed excerpt starting at zero. A `freeze_at` counts as one source instant. Inspect the actual frame grid and retimed sources separately. |
| `reveal` | What the next still lets the audience discover | Three consecutive full-frame stills with no declared discovery. Deliberate tableaux deserve review too. |
| `type_role`, `type_cue` | Reading priority and moment in the film | Interchangeable type without a hierarchy or cue. Existing dwell and safe-area findings remain intact. |
| `curve`, `timing` | Motion description and why the spacing fits | `linear`, `default` or `uniform` movement without a reason. A clock can justify linear movement. |
| `audio_edge`, `step_lu`, `sound_reason` | `continuous`, `silent`, `intentional` or `untreated`. Optional signed local change in LU and purpose. | Untreated edges, unexplained intentional changes or changes of at least 3 LU in either direction. A quiet intentional cut may be right. Use the existing audio report and human playback. |
| `turn_end` | Sequence second at which the critical thought finishes | A turn lost outside its editorial window. Existing story checks also report pacing extremes and five equal lengths. |
| `effects`, `loss` | List of treatment names and what disappears in a bypass test | A layer that adds no meaning. Keep the look if the story genuinely depends on it. |

The deliberately weak ten-second fixture yields **11 warnings**, including two archive returns. The revised fixture yields **zero warnings**. Compare how one source-specific detail, a new relationship and actual time to read change the plan. These are unit examples. Missing source or picture-edge notes produce an unassessed warning. Other missing observations stay unknown. A false or flattering note cannot be disproved by a JSON check. Read every result as advisory and preserve existing technical failures.

### Read the revision

| Point in the weak cut | What changed in the revision | Remaining question for native review |
|---|---|---|
| 00.00 s · Unspecified title treatment, glow and particles compete with the opening picture. | Hold the hand first. The proposed title moves to 06.25–09.75 s, with 2.625 s of readable hold for two words. | Do we need the title once a viewer understands the loss? |
| 02.00 s · A whip and untreated audio change of 4.7 LU introduce the gate. | Begin at the gate. Use continuous location sound into the ticket at 02.50 s. | Is the latch audible without adding an accent? |
| 04.00 s · Third still. A linear move runs over the ticket, but the stated discovery at 06.40 s misses the cut at 06.00 s. | Give the ticket 02.50–05.25 s. The proposed discovery at 04.75 s leaves 12 frames before the cut. | Can a reader actually identify the scheduled time and punch in this span? A note alone cannot establish that. |
| 06.00 and 08.00 s · Clock and gate repeat their first use. All five stills last two seconds. | Return to neither still. Cut to the live dial at 05.25 s. Give its movement 4.75 s. | Does the graphic match explain the time lost? Compare with the same unregistered dial. |

## Supervise an argument

Use the [two storyboards](storyboards.md) for a narration-led essay and a documentary counterexample. Start with the [six production lessons](casebook.md#decisions-from-completed-films). Work in the existing [editorial](editorial-story/SKILL.md), [sound](music-and-sound/SKILL.md), [archive](archive-evidence/SKILL.md) and [QC](creative-qc/SKILL.md) lessons. No voice, scoring or design work is necessary to decide whether an argument survives.

The optional `supervision` object in [the cup notes](../../../examples/motion/film-school/notes-cup.json) tests one particular structure, an opening interpretation challenged by an action before an answering image. Omit the object for other structures. Times use sequence seconds with exclusive out points. Keep editorial notes private. Assertions and musical spans describe only the cues declared here. Use `sound_plan.py` for the actual mix.

| Required part when present | What to supply | What can go wrong |
|---|---|---|
| `question`, `first_read`, `revision` | The driving question and two genuinely different readings | Identical wording is flagged. A paraphrase needs human review. |
| `challenge`, `answer` | Two picture IDs from the bound plan | Starting the return before the contrary evidence clears triggers `early-answer`. Try a complete hold. |
| `lines` | One row per assertion. Give `t0` and `t1` for its spoken proposition, `evidence` as a picture ID, `known_at` as its first intelligible moment and `basis` as `record`, `interpretation` or `reconstruction`. | If the words run ahead, consider a question. Give the last two categories a `qualifier_at` when the perspective becomes clear, no later than the assertion. This cannot verify wording or truth. |
| `music`, `protect` | Give music ranges as `t0` and `t1`. For each protected range include those times, a `shot` ID, `listen_for` and a `yield` list chosen from `speech`, `music` and `title`. Empty lists for unused sections are fine. | Overlaps with declared speech and score or plan graphics with role `title` mark a `covered-beat`. The lead-in to a spoken assertion is outside its range. Check breaths, other graphics and actual masking by ear and eye. |

The cup revision has no declared conflict. Move the answer to `pause`, repeat the first reading as the revision, add music from 9 to 11 s and a second assertion with `t0` 18, `t1` 19.5, `evidence` `leak`, `known_at` 4.25, `basis` `interpretation` and `qualifier_at` 17.75. Expect four advisories at 8, 8, 10 and 18 s. Revert one choice at a time. If the audience still needs a speech explaining the final image, return to shot selection. A clean sheet cannot rescue it.

## Private browser review

The self-contained reader is built from these Markdown files and fictional JSON examples. The sketches are composition notes. They never enter a native project. Use the existing studio `local-v1` viewer first. Keep the access path, registration directory and generated pages outside Git. Set `PRIVATE` to an existing owner-only directory outside the checkout and `VIEWER` to the existing viewer's private state directory. Use a fresh name for a new edition.

```sh
umask 077
set -C
python3 -B tools/film_school_reader.py > "${PRIVATE:?}/study-01.html" &&
python3 -B tools/visual_review.py --state "${VIEWER:?}" add study-01 "$PRIVATE/study-01.html" --title "Film School · study 01"
```

Return the printed `http://127.0.0.1:8787/…` link to the intended local reviewer. Do not open a tab, expose a directory, publish the URL or put recordings in the page. The viewer allows only explicitly registered HTML and makes no edit or upload endpoint available. The worksheet has unsaved local fields. Copy a decision into the private review record. External citations open only on a reader's click. Dotted terms refer to other files in the checkout.

The [viewer source](../../../tools/visual_review.py) accepts the same private route and registration format. The `add` command contacts only an existing viewer. On a separate host **without** a viewer, an authorised operator may use `python3 -B tools/visual_review.py --state "${VIEWER:?}" serve` in the foreground. This binds only IPv4 loopback, uses a private directory outside the checkout and refuses an occupied port. Keep the existing service and its local library intact.

## Where a validated technique will enter a film

Use the [existing orchestrator](../../orchestration.md) and its task ledger. Keep the root as sole Adobe operator. These are instructions for a later approved integration. No current project or agent configuration is changed.

| Stage and existing owner | Input → action | Existing record and stop condition |
|---|---|---|
| 1–4 · story editor / researcher | Read intent, verify provenance, describe a specific change of understanding. Choose a job and a control. | Record a card chosen and a card omitted in `editing/creative-direction.md`. If a fact is missing, narrow the claim or keep the control. |
| 4–6 · art director / motion designer | Name the visual anchor, establish the flat reading, then plan the smallest movement. | Use `editing/art-direction.json` and the existing [study workflow](../creative-studies.md). A PSD, AI or AEP stays editable. Block an unproven technique from production. |
| 5–7 · music editor / sound designer | Mark a phrase, foreground sound, source handles and a place where music can leave. | Use the [audiovisual timeline](../timeline.md) and `sound_plan.py`. If the cue masks testimony, test silence or the location bed. |
| 7–11 · root editor | On a versioned Premiere sequence, compare the simple cut and the tested device on the same material. | Preserve source ranges, `editing/paper-edit.md`, decisions and readback. Protect the best prior version in `editing/creative-continuity.md`. |
| 8–12 · independent reviewer | Check the paper flags, then the actual strongest moments and risks against the precise export. | Record timed evidence via [creative review](../../creative-review.md). Keep unheard or unseen judgements open. |
| Founder and release owner | Founder accepts, revises or rejects a version in scope. Release owner reviews evidence before enabling a validated capability. | Keep `story_review.py` artifact bindings, existing intent, review and delivery gates. No inherited approval for a different cut. |

**First film evaluation.** At the next *eligible* story beat compare one control to one candidate. Record first correct description of the turn, readable seconds after entry, unsupported archive returns, local LU step and unnecessary treatments removed. Compare the same range before and after revision. Use the proof to decide which single technique earns further use. A stronger control is a useful outcome.
