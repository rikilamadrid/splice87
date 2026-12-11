# Character acting and voice direction

Build a shot around a change of thought. Write what the character wants at the start, what they notice, what they try to hide, and what they do when that fails. Pick one pose for each change. Keep the shot readable at delivery size and with the sound muted before refining secondary motion.

## Block the performance

| Principle | Apply it to the shot |
| --- | --- |
| Squash and stretch | Preserve perceived mass and approved design limits when emphasizing effort, impact or recovery. |
| Anticipation | Give the audience a preparatory eye move, weight shift or breath. Vary its length with the surprise. |
| Staging | Use pose silhouette, negative space, camera and overlap to direct attention to one action at a time. |
| Straight ahead and pose to pose | Establish intention, contact and landing poses first, then draw irregular details in sequence where they help. |
| Follow-through and overlapping action | Offset a loose or weighted part behind the action that moves it. Let each mass settle on its own beat. |
| Slow in and out | Space drawings to describe force and decisiveness. Hold a finished thought when an ease would blur it. |
| Arcs | Track a joint, eye or prop through a motivated path. Correct sliding contact in the previous and following keys. |
| Secondary action | Let a glance, hand or prop strengthen the main beat. Simplify the background during a small reaction. |
| Timing | Put a measurable length on attention, hesitation and release. Compare a shorter and longer pause with the same dialogue and cut. |
| Exaggeration | Clarify the mental or physical change. Return to the model sheet after the accent. |
| Solid drawing | Preserve volume, support, perspective and line of action across views. Check a silhouette and the join between drawings. |
| Appeal | Make the choices feel particular to the character. Separate the leads by tempo, posture, restraint and what they find funny. |

Use a 24 fps exposure sheet with planned output frame, drawing or pose ID, active character, gaze target, contact point, intent, dialogue start and sound cue. Hold the body through a meaningful eye movement. Shift the head or body when the decision changes. Use twos for a held or stylized passage if frame inspection supports it. Keep a faster exposure for a readable contact, snap or blink when the scene needs one. Compare blocking in silhouette, then test the exact shot at its delivery size.

UPA’s use of graphic space and Hanna-Barbera’s repeatable staging are useful references for choosing what to leave still. Design the silhouettes, sets and compositions from the production's own brief. Use the existing approval gate for new views, elastic extremes or shape substitutions. [UPA production drawings at MoMA](https://www.moma.org/calendar/exhibitions/2434) · [Animation principles in computer animation](https://dl.acm.org/doi/10.1145/37402.37407) · [OpenToonz exposure sheet](https://opentoonz.readthedocs.io/en/latest/working_in_xsheet.html)

## Cast and direct the voice

Write the same short scene for each audition. It should include a setup, an interruption, a held reaction and a payoff. Ask a performer for a plain conversational take and a more restrained take, then ask for one pickup in context. Record takes as isolated, dry WAV files and preserve breaths, pauses and spontaneous reactions in the review. Judge clarity and emotional intention in performance before processing the sound.

For Spanish, audition in the intended dialect and record words, names and regional choices that must remain consistent. Blind-review takes at matched loudness. Use the same transcript, editorial duration and scoring for human and generated takes. Score intelligibility, character specificity, spontaneity, response to the partner, and timing. Record consent, scope, model or performer, revision and expiry. Treat cloning, hosted inference and commercial use as distinct permissions. Record real runtime and cost from authorized tests.

Use the selected performance as the time reference. Map phones to the character's own editable visemes, retain held syllables and pauses, and check accent closures against the export. Rhubarb's language-independent recognizer can propose cue intervals for a Spanish scratch pass. Correct closures and rounded vowels by hand. Characters without a speaking mouth can perform the same intention with eyes, posture and gesture. [Rhubarb recognizers and cues](https://github.com/DanielSWolf/rhubarb-lip-sync/blob/v1.14.0/README.adoc) · [Piper voice metadata](https://huggingface.co/rhasspy/piper-voices)

## Acceptance and handoff

Review a short ensemble exchange through the complete pipeline. Open the saved native scene and revise one pose, one mouth event and one camera cut. Render from the saved version and apply the existing export, rights and delivery gates. Pass the technique when an independent reviewer can identify each character in silhouette, explain the turn and payoff, and confirm the conversation feels responsive at the intended size with the final mix. Have a separate reviewer judge intelligibility, Spanish cadence and sync. Record where a measurable cue aligns, and where the acting still needs work.

Keep the original masters, a versioned rig, exposure sheet, locked audio takes, the editable project, timecoded notes and exact export hashes. Confirm the external production root and bound the test budget. Creative approval applies to the specific version and evidence. A commission can exchange revision, status, approved evidence and blocker types with the upstream planner without exposing scripts, media or private paths.

## Voice identity across episodes

Keep a versioned Voice Bible beside the visual model sheets. Give each role a stable ID, canon revision, playable reference take, dialect range, timbre and resonance, comfortable register, phrasing, characteristic words, pause patterns, reaction range and what the character does while listening. Mark casting targets as proposals. An identity can carry across an episode only through an approved take, its documented use and its continuing authorization.

Keep one receipt per take, with role and take IDs, locked script revision, IPA or plain-language pronunciation notes, scene context, sample rate, exact waveform digest, edit origin and allowed use. Store the actor agreement or synthetic model/voice revision, configuration, source reference and licence provenance as a separate private consent record. Keep the approved reference bytes, rather than relying on a rerender to reconstruct the performance. A tool-neutral shot may reference waveform and time range even if the preferred provider changes. Match the baseline identity again before replacing the reference.

For A/B review, hold text and loudness constant when testing voices. Hold the voice fixed when testing pace or reaction gaps. Do a second pass with listeners blinded to the source before discussing provider settings. Ask which character they recognize, what each person inferred, and whether the pause or overlap changes the reaction. Compare the full scene and the isolated stems. Record word changes, missing breaths, disguised edits, interruptions and retry time. Keep technique qualification separate from performer consent and creative casting.

## Compare staging and ensemble timing

When comparing visual directions, keep the setup, impact, reaction and sound cues fixed. Recut one direction with another direction’s staging while preserving the original drawings. Compare whether the cause remains legible, the reaction enters on the right beat, and the environment can still establish place. Keep the wide and recut studies as distinct candidates.

In the ensemble pass, note who owns the focus when an interruption starts. Test the smallest overlap that sounds intentional when heard at conversational level. Keep an observation clear of the line that explains it. Inspect the listener’s eyes and support through a held beat before adding another gesture. Mark an amplitude-driven mouth pass as blocking and retain the independent voice track and editable cue timing for a later phoneme pass.

## Investigation as a scene

Put the question in an action or a missing piece of evidence. Stage two explanations that would produce different observations. Let a character choose a small test, change one relevant condition and make the result visible before anybody explains it. Keep the observation, inference and unknowns distinct in the script and the episode fact record. Let the characters disagree according to their methods. A correction can earn the joke when a reaction shows the earlier assumption failing. Carry the reveal with camera, prop design and sound. Add a diagram or reconstruction where it lets the audience inspect evidence they could not otherwise see.

## Tie on-screen references to spoken claims

For reference-driven stories, time each badge to the approved spoken claim in the dialogue master. Record the first and exclusive last sample, a reference number and the source it identifies. Separate an in-character joke or a correction from the factual statement. Keep the complete ordered bibliography in the companion description. An empty interval produces no badge. Review title-safe placement against captions and physical action.

`scripts/spoken_citations.py` converts those sample intervals to frame timestamps and supplies an editable SVG badge for a 1600 × 900 compositor. Reference timing uses the first frame timestamp at or after speech onset. Fade samples are counted in frames and kept inside the claim. Check the first and last visible decoded frames, including adjacent cuts, and re-time the badge after any dialogue edit. Use independently staged mute tests with the same interaction and exposure timings before spending effort on lip shapes.

## Keep recurring locations spatially consistent

Lock the approved environment plate by source path and digest. Record which views and layers are authoritative, which are proposals, and which angles cannot be recovered from the approved material. `scripts/plate_registration.py` validates the source and computes the exact aspect-preserving placement. Use that same transform for the background, contact anchors and original-pixel foreground mattes. Keep editable characters and props in separate layers. A constrained crop can establish a recurring insert. It carries the parent view’s perspective, and should never be identified as a new reverse angle or a complete native room.

Inspect the unchanged plate alongside a decoded composition. Compare architecture, prop positions, eyelines, screen direction and light before varying the action. Record uncertain geometry as open instead of inferring it from a painted reference.

## Package bitmap replacement drawings

`scripts/pencil2d_exposures.py SPEC.json SHOT.pclx` packages a local exposure sheet as a Pencil2D bitmap project. The JSON names the camera `width` and `height`, `fps`, total `frames` and bottom-to-top `layers`. Each layer has a unique `name` and `exposures` with a zero-based `frame` and a relative PNG `asset`. Optional `x` and `y` offsets position cropped drawings from the camera's top left. Start each layer at frame zero and add a new exposure only when the drawing or placement changes. An optional relative WAV `audio` gives the project a reference mix. Preserve the source drawings and separate stems alongside the package.

The packer validates placement and exposure order and preserves an existing project of the same name. The archive is verified at the format level. Before accepting native editability in a production, open the exact file in the application, alter an exposed drawing, save a new version, reopen it and render the changed range. Compare that output against the intended staging and timing. A preview composed from the archive can support a creative review while native acceptance is pending.

## Qualify a controlled acting comparison

Use `python3 scripts/performance_compare.py BASELINE.mp4 CANDIDATE.mp4` on two short, already rendered versions of the same shot when the change is in the picture. Keep the staging, framing and sound plan fixed. A receipt records distinct file hashes, declared picture geometry and timing, the audio stream clock and the SHA-256 of decoded signed 16-bit PCM. The command opens no editing application and writes its JSON to standard output. It reads local MOV-family clips of at most 60 seconds and decodes only one audio stream with a bounded subprocess. Keep receipts with the private production.

A match establishes that the listed controls agree. Declared frame counts and rates come from container metadata. The receipt cannot prove that the visual change is isolated, that pictures open natively or that the acting works. Check source clocks and decoded frames separately where timing is critical. A different audio hash can reflect re-encoding. Use one pinned PCM master if a natural audition requires a comparison. For voice comparisons, keep text and direction fixed, document gain matching, preserve differences in pause length when the performer chose them, and review unidentified takes before revealing the providers.

Use the [private performance review sheet](../assets/templates/animation-performance-review.md) to record observations and requests for revision before applying the existing [independent creative review](creative-review.md). Record the approval against exact versions. Promote native editability after a change, save, reopen and new render from that exact native project.

## Separate authored acting from explanatory graphics

Compare candidate libraries against the pinned [animation source survey](animation-tool-research.md) and [voice source survey](voice-tool-research.md). Their reviewed status describes the cited revisions. Recheck terms and provenance before installing an optional provider.

Choose one editable shot source for the characters. Use replacement drawings where the line or volume changes with attitude. Use a reusable native articulation only when it moves convincingly through the approved range. Store the articulation groups, eye targets and blink exposures, approved expression and viseme drawings, object contact anchors, pose library, and scene scale in the source package. Make a separate practice library of walk, listen, think, react, draw, explain, laugh and contact clips. Each clip starts and ends in a documented character-specific pose so that an editor can reuse the entrance or exit. Rehearse a handful of contact frames at delivery scale before packaging a walk or prop hand-off.

Keep diagrams, maps, text and illustration transitions editable as their own plate or scene, governed by the same frame clock. Procedural layout fits comparisons of data and tightly timed labels. Reserve expressive redraws for decisions, gesture, reaction and changes of mass. Pass through the whiteboard or an object when its visual relationship clarifies the question, then preserve a reference on the way back. Premiere or an independent editor assembles the locked plates and sound under the existing backend contract.

### Progressive benchmark

- **Chemistry.** Hold blocking and dialogue while comparing replacement drawings against the baseline. Review who owns the beat, whether listeners respond before speaking and whether the physical exchange is legible muted.
- **Blackboard.** Block walk, stance and gaze, then time point, first stroke, erasure and reveal on the locked dialogue clock. Verify a spectator can recover the mechanism before the narration names it. Inspect contact at the board and moving chalk.
- **Journey and return.** Use a shared shape, movement or sound to cross into an explanation and out again. Test the causal explanation with a reviewer who has not read the script. Reserve sound effects for a useful event or intentional comic beat.

For a new engine, record code and weight revision, commercial permissions and source-reuse scope before testing. Register private references and rights separately from reusable code. For a heavy benchmark, repeat the host and storage checks just before starting, take the existing applicable leases, run one bounded job and record runtime, peak RSS, swap, storage activity and the listening or view result. Use existing evidence and mock or synthetic regression fixtures while an active production prevents a native acceptance run.

## Measure the gates without passing them

`scripts/animation_gates.py` measures the evidence behind the Animation Studio gates. It can block a candidate; it never passes one.

- `mouth-keys` converts a Rhubarb Lip Sync JSON into editable frame-indexed mouth keys bound to the audio digest. The output is labelled an uncorrected first pass until a person corrects it and signs `corrected_by`.
- `sync` compares at least three named closures or releases with audio targets a person marked by sample. The working aim is ±1 frame and the hard diagnostic limit ±2 frames. An uncorrected cue file, a missing marker, other audio or fewer than three events block. Intelligibility, acting, room tone and separated stems remain listening checks.
- `revision` decodes a clean-copy revision and its parent frame by frame (lossless media) and verifies that only the declared frame ranges changed, for example a gesture delayed four frames or a recoloured swatch. Opening, editing and rerendering the native scene is the operator's part.
- `viewers` tallies recorded brief-blind answers for the exact delivered revision digest. Viewers who saw the brief, answered another revision or appear twice are not counted. The answers themselves are the evidence.

## Delegate a shot through a local commission

`scripts/commission.py` records delegated animation work on the registered production root: a manifest with the brief revision and digest, pinned root-relative dependencies, criteria, deliverable types, budget and authorized operations, plus an authority record naming reviewers and the retry, delivery and publication permissions. Each revision is one job. A claimed job may be taken over only when the authority allows it and the claimant has shown no heartbeat (`commission.py heartbeat`) for `retry.stall_seconds`. Claims, commits, status publication, revisions and deliveries are replay-safe; status entries carry an idempotency key and a monotonic version, so a worker interrupted between commit and publication is recovered by publishing again. Delivery refuses stale approvals, undeclared inputs, a lost or replaced root and destinations beyond the authorized scope, and verifies delivered files by digest, removing a copy that does not match. An upgraded asset is a new pinned dependency: `status` reports whether every earlier revision still reopens with its own bytes, and cleanup and retention purge protect every path a commission references. A commission review is a reviewer's decision on delegated work, not the director's approval of a film.
