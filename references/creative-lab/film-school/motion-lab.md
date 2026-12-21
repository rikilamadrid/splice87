# Motion Lab | Last Crossing

**Experimental. Phase 1 provides typed recipe inputs and source code. Zero native exercises have been validated.** The exercises use a fictional rehearsal and stay outside production. Use the existing [admission and handoff](handoff.md) before touching a host.

## What the viewer should discover

In this staged story, an expired ticket has been punched. A ticket promised a crossing. The gate is closed. Six minutes of walking have bought forty-two minutes of waiting. The strongest ending might be a hand dropping the ticket, with no title. A real film needs its own material, causality and identity. Verify cancellation, the actual clock reading and elapsed time independently before making any factual claim. A hole alone cannot prove cancellation.

The visual idea comes from a punched ticket. A small paired notch identifies a departure, a vertical registration mark becomes the zero of the comparison, and the round hole returns as a clock. Use ink-dark negative space, off-white type and one vermilion accent for what changes. Keep the accent associated with the second fact. Do not put six plates back to back in a film. They answer different questions.

## The cut

**Phase 2, native Premiere.** Use original staged footage of a hand at a gate and a dial, a fictional ticket, and original sound. No person needs to be identifiable. Set a disposable 1280×720, 24 fps progressive, square-pixel, SDR Rec.709 sequence with 48 kHz audio. Keep CAMERA / DOC / AE bins separate from SOURCE AUDIO / ORIGINAL SCORE / PROOFS. Version A and duplicate B before changes. Log the actual settings and media identities. Frame numbers are zero-based, end exclusive.

| Frames | A, control | B, trial | Reserved sound |
|---|---|---|---|
| 0–60 | Hold on the stopped hand through the grip release. If necessary, move both versions together. | Identical frames. | Location bed continuous. Leave the mechanical latch in sync. |
| 60–126 | Ticket establishes scheduled time, then the punch. Preserve issuer and date. | Identical frames. | No illustration sound on the paper. Keep the gate tail. |
| 126–240 | Cut to the unadjusted dial. Hold to frame 240 exclusive. | Use the same clock frames. Change only registration of the dial to the punch. After the picture comparison, try a separate Premiere text layer from 150 to 234. Keep the six-second AE title exercise intact on its own sequence. | Compare the same audio first. In a separate sound pass, lead the tick from 120 and withdraw the musical pulse. |

The [intentionally weak](../../../examples/motion/film-school/paper-a.json) and [revised](../../../examples/motion/film-school/paper-b.json) paper plans are **QC fixtures**. They change multiple problems at once. For the native A/B above, change *one variable per pass*. A label in a fixture is not proof of a performance. If a gesture or source is missing, record the gap and do a different independent plate.

## Six plates

One versioned package per independent study. Each input below is 144 frames. Use the Premiere sequence for context, editorial timing, audio and final assembly. Each AEP remains a source. The generated alpha movie is an interchange when justified. No flattened generation path, media bundle or template installation is required.

| Family and input | Editable design | Test and kill criterion |
|---|---|---|
| [Typography · type_stagger](../../../examples/motion/film-school/type_stagger.json) | Reuse the text animator. “WE MISSED IT BY” sets up “SIX”. The context names minutes. | Inspect 14, 34, 39 and 82. Compare a static setting. Cut the stagger if reading the unit lags or the lead runs off screen. |
| [Transition · mask_reveal](../../../examples/motion/film-school/mask_reveal.json) | A rectangular mask carrying a newly closed gate crosses in the same direction as the outgoing barrier. | Frames 36–48. Check 35, 42, 48, 49 at the actual cut. Reject for an early sliver, a seam or a stronger straight cut. |
| [Map · island_locator](../../../examples/motion/film-school/island_locator.json) | Four editable coast paths, two pins, a legend mark and three live labels. Existing [fictional islands](../../../examples/motion/assets/fictional-isles.geojson), existing projection. Change endpoint names only among these islands. | Coasts at 14, origin at 32, destination at 58. Compare a slug. Verify order and lack of an invented track. Retain the fictional label. Never use this fixture as geography for a real film. |
| [Collage · photo_collage](../../../examples/motion/film-school/photo_collage.json) | Three linked images, free positions and individual entrance keys. Reuse the existing AE compositor. | Arrivals 6–18, 36–48, 66–78. Compare a full photograph. Drop any print which hides a fact or adds none. Inspect the final pose at 78 and 143. |
| [Diagram · interval_diagram](../../../examples/motion/film-school/interval_diagram.json) | One common zero, two separate bars and five editable labels. Change `minutes` and the row names together. A 6 vs 42 minute example yields about 97 and 678 px at 1280. | First bar at 32, second at 58. Read the actual displayed units. Reject for misleading lengths, lost baseline or a moving hold. Compare static numbers. |
| [Titles · departure_title](../../../examples/motion/film-school/departure_title.json) | Two approaching notch shapes, three text layers, one animated mask and a rule whose width follows the title by expression. | Pier at 14, title at 32, consequence at 58. Hold through 130. Gone at 141. Change copy in a fresh request and check rule, mask, safe area and reading time. |

The three new designs share an existing v4 prelude, font contract, queue setup and evidence writer. Their own code is in [adobe_ae_lab.py](../../../scripts/adobe_ae_lab.py). The frame schedule is snapped at 24, 25, 30, 50 or 60 fps. New plates are 16:9 only. After each reveal the builder budgets `motion_lifecycle.reading_time` for that information and all remaining lines, including numerals and units. Confirm the result in context with a cold reader. Recompose for portrait. Do not silently round a sequence timebase. For a real locator, follow [cinematic maps](cinematic-maps/SKILL.md) with verified data. For title revisions regenerate the package with new content and version. The expression resizes the rule, the script measures the mask when built.

### Four source stills for Phase 2

Use original, rights-cleared close-ups made for the lab. Keep the primary PSDs, full resolution originals and permissions. Do not browse production archives. These are **missing by design** until the first supervised exercise. No proxy should be presented as a native proof.

| Input under the disposable root | Photoshop master | Readability requirement |
|---|---|---|
| `sources/closed-gate.png` | 1280×720 opaque gate plate, separate edge and grade. | The left-to-right closing edge carries the cut. Use a fully opaque replacement at the end. |
| `sources/clock.png` | Square face, original below a linked Smart Object and an editable edge mask. | The hands and the relevant minute survive the overlap on the left. |
| `sources/gate.png` | Vertical 4:5 crop of the gate detail. Keep the obstruction on its own mask. | The closed gap is legible above the ticket. |
| `sources/ticket.png` | 3:2 invented stub with live issuer, schedule, date and mask for the hole. | Issuer and the word “scheduled” must survive. No real boarding pass or personal data. |

Use [Photoshop non-destructive editing](https://helpx.adobe.com/photoshop/desktop/create-manage-layers/create-layer-compositions/non-destructive-editing-techniques.html). For vector art supplied later, [release Illustrator objects to layers](https://helpx.adobe.com/illustrator/desktop/manage-layers/create-and-organize-layers/release-objects-to-separate-layers.html), move the intended layers to the top level and check [AE layer-size and registration options](https://helpx.adobe.com/after-effects/desktop/import-files/import-still-images/preparing-importing-still-images.html). Keep the original AI. The Illustrator path below is experimental. Keep the existing AE fixture in native shapes for comparison.

## Illustrator plates

**Experimental.** An Illustrator plate is an editable drawing that a film needs to revise, reuse or animate. Start with the hardest revision. If two marks must always change together, make them instances of one symbol. If two limbs move independently, give each a top-level layer. If a single line of type in Premiere already solves the shot, leave it there.

**Rehearsal.** Two listening stations share a call. The viewer must locate both without inferring travel. Compare the original place slug with [the fictional locator and key](../../../examples/motion/film-school/vector-locator.json). This uses the same invented landforms as the AE locator. Editorial coordinates are in points from the upper left. One board is 960 × 540. The second board holds the key. A name, a symbol and a swatch serve different purposes.

| Proposed time at 24 fps | What changes | Listen and decide |
|---|---|---|
| 00:00–00:02 · f000–047 | Hold the original wide shot. The first call precedes the cut. | A short, dry click gives us a location. Can the shot alone tell us where? |
| 00:02–00:04 · f048–095 | Cut to the four coasts. Reveal one station and its label together. Keep the coast still. | Hold the line open. No sweep across the map. |
| 00:04–00:06 · f096–143 | A second station answers. The shared mark returns at its actual position. | Change the room around the second click. Can a listener distinguish the two ends? |
| 00:06–00:08 · f144–191 | Let “Two sites. One call.” resolve. Keep both anchors and the qualification visible. | Leave room to read. A connecting stroke would invent a journey. |
| 00:08–00:10 · f192–239 | Cut back to the same wide when the receiver goes down. | Keep the clack dry. Drop the whole insert if it adds no understanding. |

These are proposed beats for a rehearsal. They do not document an executed timeline.

### Test the shared mark

In the HTML reader, withhold the answer and cover the heading. Let someone point to the first station. Reveal the second, then ask what happened. If the answer is “somebody sailed across”, reconsider the staging before animating. Toggle the signal colour and rotate the beacon. All three station marks, including the key, should change together. Only the signal colour should also change the second line of type. These are browser comparisons drawn from the same recipe. Recheck actual global swatches, symbol edits and live type on a disposable native copy.

### Draw for the next department

1. **Shape and identity.** Establish the silhouette, line weight, light direction and smallest use size from an approved reference. Set up a paper tone, ink and a single emphasis role. Keep palette names semantic. Two identical RGB values can belong to distinct roles. Test [global process swatches](https://helpx.adobe.com/illustrator/using/using-creating-swatches.html) on a copy by changing one value. A linked fill and stroke should follow. The locked identity colors must hold.
2. **Expressions.** Trace the approved construction once. Fix the registration cross, foot line, eye count, hinges and occlusions. Keep three comparable views at the same scale. Name them by playable actions such as listen, reconsider, answer. Change the smallest part that shifts the thought. Cover the captions and compare at viewing size. Preserve the Grease Pencil rig, timing and drawing exposures. Return a performance to the animator whenever a blink, smear, foreshortening or moving line needs a fresh drawing.
3. **Props and diagrams.** Make one [symbol](https://helpx.adobe.com/mena_en/illustrator/desktop/manage-objects/traces-mockups-symbols/create-and-place-symbols.html) for a repeated fixed detail. Use separate paths for moving endpoints. Lay out rest, displacement and return before easing. Label slow motion and scale changes. In a map, keep the projection, dated boundary, attribution and coordinates outside the decorative drawing. Never infer a route from two endpoints.
4. **Type.** Set one live frame per phrase using the exact licensed PostScript name. Inspect accents, counters, tracking and optical alignment in the intended language. Measure an outlined duplicate, remove it and translate the live frame by the difference in bounds. Keep a second, clearly identified outline copy only when a delivery requires one. Direct text anchor assignment failed on the observed host.
5. **Depth.** Split foreground occluder, moving part and background only where the shot reveals a surface. Draw the missing surface. Keep light, shadow and texture continuous with adjacent footage. An illustration based on a historical image must be identified as a reconstruction where viewers could mistake it for evidence.

### Prepare a disposable drawing

The [typed builder](../../../scripts/adobe_ai.py) accepts board names, palette, symbols and ordered layers. A path node is `[x,y]` or `[x,y,inX,inY,outX,outY]` with absolute handles. A symbol instance uses the centre of its geometry. A live text frame uses the upper left of its visible glyphs. Layers and items are supplied back to front. The existing episode path parser can convert approved single contours. Preserve compound holes in the native master. Unsupported masks, gradients, variable-width strokes and compound outlines require a manual comparison in Illustrator. No raw JSX, URLs or document imports enter the drawing recipe.

Set `LAB` to a fresh, existing disposable directory in the configured external scratch role. Choose a version from bundle discovery. The example uses the observed version. Preparation and checking do not contact Adobe.

```sh
python3 -B scripts/adobe_ai.py build --project "$LAB" --out "$LAB/locator-v01" --spec examples/motion/film-school/vector-locator.json --version v01 --host-version 31.0.1
python3 -B scripts/adobe_ai.py check --project "$LAB" --out "$LAB/locator-v01"
```

Keep the directory private. Packages contain authoring material and absolute coordinates for this machine. Rebuild under a new version after any change. Never double-click the generated script. [Adobe describes the warning for external scripts](https://helpx.adobe.com/illustrator/using/automation-scripts.html). Keep it enabled.

### Illustrator admission and proof

Only the authorised root can use the native verb after a fresh, specific coordinator handover and the [storage, swap, ownership and cache checks](handoff.md#before-any-native-operation). The installed operator must understand Illustrator admission and recovery, or the coordinator must approve using the isolated implementation for this rehearsal. Stay off other applications. A background rehearsal never implies permission to activate a window, record the desktop or leave work open. If a review document is open, defer. Do not query its contents.

The operator confirms that the intended Illustrator build is already running with no documents, no pending dialogue, no overlapping Adobe lease and no competing request. Verify the font before starting. The CLI flag records that confirmation. It provides no authority. The isolated path uses the existing operation gate, resource broker, app lease and generation-specific recovery. It does not start a waiter or run a queue tick. Do not invoke this block as a test of availability.

```sh
python3 -B scripts/adobe_ai.py run --project "$LAB" --out "$LAB/locator-v01" --coordinator-clear
python3 -B scripts/adobe_ai.py verify --project "$LAB" --out "$LAB/locator-v01"
```

Expect one PDF-compatible `artwork.ai`, one small first-board `board.png`, a dependency sidecar and a sealed report. Compare two board names, eight top-level layers, six paths outside symbols, eight live text frames, five linked process colors, one definition and three instances before and after reopening. Check handles, point order, coverage at the edge, swatch linkage and missing type. Require an empty workspace after closing only the saved fixture. On a timeout, stop. Preserve the exact operation record for [session recovery](../../environments.md). Never clear a lease by filename or retry on uncertainty.

A sealed readback proves only that particular operation. A second, supervised visual check on a copy changes one global color, edits one symbol and moves one path handle while preserving its endpoints. Undo each change. Reject a local color, an expanded instance, a raster substitution, a cropped accent or altered registration. Save an approved derivative in the production dependency manifest only after review.

### Transfer one board at a time

Use the existing handoff tool before booking a receiving app. This read-only comparison takes a whole-frame count and exact sequence rate. It checks each board separately against the intended full frame. It can read a fresh recipe. Once any outputs exist it requires sealed, unchanged Illustrator evidence.

```sh
python3 -B scripts/adobe_handoff.py --plan-illustrator "$LAB" --package "$LAB/locator-v01" --sequence-size 1920x1080 --sequence-fps 24 --frames 240
```

For the locator, expect two boards, scale `2` and a hold on direct still import. Separate the chosen board before the animation test. Check the original AI and key together if either mark changes. A successful command prints a plan only. The destination still needs its own native proof.

Use `--board Locator --board-size 1920x1080` on the offline `build` command with a fresh `--out "$LAB/locator-hd-v01"`. This derives one delivery board from the recipe and scales paths, handles, live type, strokes and symbol geometry. The master stays intact. A different aspect ratio requires a separate composition decision. A change made by hand in the AI master must travel with the native derivative. Never regenerate over that change from the earlier recipe.

| Destination | Native method | Reject if |
|---|---|---|
| After Effects | Save a dedicated single-board copy with [PDF compatibility](https://helpx.adobe.com/illustrator/using/saving-artwork.html). Release objects to layers, promote moving parts to the top level and import as [Composition with retained layer sizes](https://helpx.adobe.com/after-effects/desktop/import-files/import-still-images/preparing-importing-still-images.html). Set pivots with Pan Behind, compensate position and compare frame zero against the source. Test continuous rasterization at the largest zoom. | Layer order, alpha, mattes or effects change. Test the switch both ways. Converting a copy to shapes is justified only by path animation. |
| Photoshop | Place the AI board as a linked Smart Object. Keep texture, light and masks above it. Use [the supported handoff](https://helpx.adobe.com/illustrator/desktop/save-and-export/export-files-to-different-formats/use-illustrator-artwork-in-photoshop.html). Reopen the PSD, change a sacrificial source color and confirm the linked refresh. | The source is missing, a mask drifts or a rasterized PSD is the only master. Preserve the AI dependency. |
| Premiere | Use a direct [Illustrator still](https://helpx.adobe.com/premiere/desktop/organize-media/import-files/import-photoshop-and-illustrator-files.html) only for a static, final-size element. Premiere rasterizes it. For animated parts use the separately verified AE handoff, preserve the original AI and inspect edges over black and white. | The still is enlarged beyond its useful resolution, a layer import is assumed, or a duplicate sequence changes sound or approved timings. |

Validate each receiving app in its own admitted window. Record version, source hash, expected and actual frame count, source and destination color settings, discrepancies, the control comparison and the founder decision. An Illustrator pass leaves all three receiving workflows experimental.

## Colour and sound

Work from [clip interpretation](https://helpx.adobe.com/premiere/desktop/correct-color/set-up-color-management/color-management-using-clip-modify.html) and [sequence output](https://helpx.adobe.com/premiere/desktop/correct-color/set-up-color-management/configuring-sequence-color-management.html). Put the title over an ink Premiere matte, then over white and mid-grey in the same verification sequence. Use a neutral reference patch at the same level both sides of the edit, read the same interior pixels in RGB Parade and Waveform and reimport the proof. Record input profile, override if any, working space, output, tags and alpha interpretation. An unknown tag needs review. The 2 IRE comparison in [colour science](color-science/SKILL.md) applies only to this lab exercise.

Use the studio's Music Producer for an original motif with a removable pulse. Preserve dry originals, consent and stems. No stock cue or cloned voice is required. Try [a Premiere split edit](https://helpx.adobe.com/ca/premiere/desktop/edit-projects/trim-clips/perform-j-cuts-and-l-cuts.html) against continuous ambience. Record the local level step and true peak. Compare with and without the accent at matched level. Ask a listener to locate the loss on sound alone and flag clicks, masked words or a false sync cue. Leave the verdict unknown if unheard.

## Native validation

**Future root operator only.** No proof is cleared by this document. The [handoff](handoff.md) controls admission. Require a disposable external project root, clean application state, the approved studio transport, capacity and a real coordinator window. Never run raw JSX. The following is the bounded path after admission. Each command is separate so the operator can stop at any boundary.

1. Recheck `python3 -B scripts/film_school.py`, the branch diff and the exact installed host/transport contract. Start with **interval_diagram**. It needs no external stills. Assign `LAB` to the admitted disposable root. Choose a new version and generation folder under it. A package is just instructions until the native step.
2. From the isolated checkout run the existing package builder for this **one** plate.

```sh
P="${LAB:?Set the admitted disposable root}/graphics/interval_diagram_v01"
python3 -B scripts/adobe_ae.py build interval_diagram --project "$LAB" --out "$P" --content examples/motion/film-school/interval_diagram.json
```

3. Review the request, inputs, source hash, expected alpha template, fonts, disk routes and active project identity. Then follow [the existing validation runbook](../../../docs/adobe-validation.md) for the exact package. The stages are `adobe_ae.py run --package "$P"`, native verification, exact fixture `reopen` and `close` while unchanged, one `adobe_render.py --package "$P"` after admission, `adobe_qa.py --package "$P"` and `adobe_handoff.py --package "$P" --sequence-fps 24 --sequence-size 1280x720`. Use each via `python3 -B scripts/` from this checkout. Repeat only for independently justified plates. Never rerender a matching verified package. On an uncertain result preserve the journal and stop. A changed input needs a new package.
4. Require the exact signed native evidence and clean reopen. Check the stage-specific facts and the visible frames against the table. Preserve masks, text, controls, geometry and keys. Housekeeping must not delete the AEP, input documents, dependencies or sidecars. Keep the approved source unchanged when testing a revision.
5. [Dynamic Link requires matching major versions](https://helpx.adobe.com/premiere/desktop/use-premiere-with-other-apps/working-with-other-adobe-applications/share-assets-between-after-effects-and-premiere-using-dynamic-link.html). Use checked alpha interchange for Premiere 26 and AE 27. Prevent ambiguous imports of identically named `composition.mov` files. Use uniquely named verified staging copies with the source hash and sidecar provenance when the connector requires them. Place at 100%, re-read actual path, sequence, frame rate, duration, transparency, cue marks and audio routing.
6. Assemble only the required native comparison. Assess the exact proof at speed and phone size. One small comparison can address several lessons **only with a separate timed finding per lesson**. Do not equate sealed transport with creative quality. Run [creative review](../../creative-review.md), the existing independent review record and the applicable audio and proof gates. The founder alone makes the creative decision.

### What changes the status

Keep individual skills **experimental** until each has a native, replayable short comparison satisfying its own exercise. Keep the results in the existing private review and evidence records.

| Evidence | Required detail |
|---|---|
| Identity | Skill and recipe, revision, approved question, baseline and one changed variable, relevant sequence IDs and export hash. |
| Editability | Actual app versions, AEP or Premiere project, source links, reopen result, layer/key/marker or track readback, package and dependency hashes. |
| Perceptual test | Playback timestamps, human viewer/listener, answer to the skill's question, strongest prior moment, test result and any remaining risk. |
| Authority | Independent review against the precise export and founder's explicit decision, including scope. Use `story_review.py approve-artifact` only for an actual decision on a supported scope, with all dependencies. |
| Promotion | A separate reviewed change can route just the validated use case. Keep other uses experimental. An amended source, setting or output reopens the corresponding checks. |

Do not silently enable a study, a skill folder, a style default, a registry capability or an installed runtime. No unattended scheduler is part of this lab.
