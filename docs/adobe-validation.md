# Adobe validation evidence — 2026-12-02

This candidate is an initial implementation, not completion of the full Adobe roadmap. All media used here is synthetic typography and graphic structure.

| Scope | Observed result |
|---|---|
| Photoshop 28 / macOS text bridge | Fixed generated JSX executed through AppleScript `do javascript` with UTF-8 code text. File-object variants failed before creating a document and are not used. |
| Editable Photoshop asset | 1280×720 PSD saved, closed and reopened in Photoshop; seven total layers (six authored layers plus the transparent base) and dimensions read back. Two text layers retain editable type. PSD/PNG headers independently matched dimensions. |
| Photoshop exported appearance | Synthetic cover PNG inspected visually; complete two-line headline, caption and graphic panel visible. Small public preview under `assets/adobe/previews/`. This is a layout study, not a production thumbnail or photo treatment. |
| AE native creation and render (2026-12-02, AE 27.0.0.78) | `lower_third_reveal`, `type_stagger`, `parallax_depth` built natively from typed requests: layer, keyframe and mask readback matched the recipe; `parallax_depth` closed and reopened clean. aerender output (QuickTime Animation with alpha) fully decoded; `adobe_qa.py` measured the claimed behaviour in decoded frames (mask widens then closes, words arrive one after another, foreground moves far more than the distant sun). Earlier first-run timeout was resolved by the readiness probe and lease flow. |
| Photoshop editorial cover (Photoshop 28.0) | `adobe_ps_editorial.py`: public-domain photograph on a layer mask, clipped soft-light wash, bracket and four text layers, 1920x1080 and 4:5; PSD saved and reopened with mask, clip and text layers read back; photo bounds proven to cover its window. |
| Media Encoder UXP panel | Not run: AME 27.0.0.72 never connects to UXP Developer Tools and has no Plugins preference. Code independently reviewed; unit-tested with a host double. |
| Delivery journal | Synthetic MP4 independently probed, fully decoded and passed through existing `verify_export.py`; interruption, corruption, stale results and duplicate output reservations tested. No AME queue job submitted by the implementation. |
| Premiere integration | Not tested: no Premiere import, queue_export to AME, Dynamic Link or Venice end-to-end run yet (Premiere was occupied by production sessions). Existing delivery QA and FFmpeg tools unchanged. |
| Storage / privacy | Approximately 3 MiB synthetic fixture package at the initial checkpoint; no footage libraries or production files. Internal free space remained above 60 GiB. Generated code/metadata only in public changes, plus a small synthetic preview. |

Reproduce offline checks with `python3 -m unittest discover -s tests -p 'test_adobe*.py'`. They never launch Adobe. Native commands are in the app references and require the sole root operator, registered environment and application leases. A prepared package is not evidence that an Adobe application created an asset.

Known gaps: advanced type animators, tracking/roto, geographic AE maps, MOGRT, native PSD import into AE/Premiere, verified alpha compositing in Premiere, automated AME batch submission and progress callbacks. Photo/footage compositing in AE and subject isolation and smart-object layouts in Photoshop are implemented but **experimental** until the runbook below passes. See the later Illustrator inventory and separate rehearsal below. Motion-kit integration currently translates palette/display font only.

## Illustrator follow-up · 21 December 2026

**Experimental.** Bundle and scripting dictionary inspection identified Illustrator 31.0.1. An independent native session reported a text-anchor setter failure. The [plate rehearsal](../references/creative-lab/film-school/motion-lab.md#illustrator-plates) measures the ink bounds of a disposable duplicate instead. This does not certify the new transport or any creative asset.

The offline suite checks deterministic generation, path handles, global references, strict component types, missing coordinator clearance, file collisions, priority, broker refusal, an occupied workspace and the swap threshold. No native verdict can be produced by those tests. Require sealed, reopened layer and artboard readback for the exact build, a small first-board export, manual edit checks and release of the operation lease. Record any recovery drill on synthetic state. Never create an outage on the production machine. Each receiving application and creative sign-off has its own pending result.

## Offline recovery and interchange

`python3 tests/test_offline_recovery.py` exercises a disposable path repair and the connector-free fallback on generated media. It leaves the original working project bytes intact, resolves URL-escaped restored references, catalogues the restored footage, and produces FCP XML and a labelled FFmpeg plan preview. The fixture compares decoded preview frames around the alpha overlay and verifies the XML refers to both render and footage. `adobe_handoff.py` probes the actual QuickTime bytes against the recorded render metadata and refuses a frame-rate mismatch or a changed movie. The mock Automation-denial check in `tests/test_adobe_common.py` confirms the recipe is never dispatched after the denied readiness call.

This evidence establishes offline path repair, readable files, XML references and the FFmpeg composite. Reopening the repaired project, Premiere interpretation of the XML and alpha, native Photoshop/After Effects interchange and AME queue recovery still require a disposable project and the corresponding application leases.

## Native validation runbook: compositing recipes (root operator only)

Scope: AE `photo_collage`, `registered_pair`, `mask_reveal`, `track_matte`, `footage_window` (generator 5), the
Premiere alpha hand-off, and PS `subject_isolate` (three modes) and `smart_object_layout` (three templates).
Status before this runbook: offline unit tests only (`tests/test_adobe_compositing.py`); no application run.
Specialist agents never run these steps. One application operation at a time; never retry an uncertain one.

### 0. Preconditions

1. Registered root harness (`scripts/session.py` identity); no other holder in `~/.splice87/leases/` and no
   `uncertain` lease for After Effects or Photoshop. Log the claim in the private coordination file.
2. After Effects 27 and Photoshop 28 already running, startup dialogs dismissed, macOS Automation permission
   granted, AE "Allow Scripts to Write Files and Access Network" on. AE has an **empty, unsaved** project.
3. Storage: `adobe_common.storage_check` must pass on the work folder and on `/` (60 GiB free after the estimate,
   for a job that declares no workload; scripted AE/PS jobs and AE renders declare theirs and need about 22 GiB, see `docs/storage.md`).
   The synthetic fixture is about 60 MB; each 1920x1080 6 s Animation render is about 1-2 GB.
4. Work folder outside every production and outside the repository, e.g.
   `WORK=~/.splice87/adobe-work/compositing-$(date +%Y%m%d)`; it must not exist yet.

### 1. Synthetic fixture (no application)

```sh
python3 scripts/adobe_demo.py --compositing --out "$WORK"
```

Expected: `$WORK/demo.json` lists 11 packages; `$WORK/media/` holds `photo.png` (1200x800, textured procedural
landscape with a drawn figure), `photo_b.png`, `cutout.png` (same size, alpha only on the figure), `mask.png`
(grey) and `clip.mov` (ffmpeg testsrc2, 1920x1080, 25 fps, 12 s, ProRes 422 LT). No personal media.

### 2. After Effects, per recipe (repeat a-g for each of the five, one at a time)

```sh
P="$WORK/registered_pair_v01"
python3 scripts/adobe_ae.py run --package "$P"                       # a. native creation under the AE lease
python3 scripts/adobe_ae.py reopen --package "$P"                    # b. exact fixture close + reopen
python3 scripts/adobe_ae.py close --package "$P"                     # c. back to an empty project
python3 scripts/adobe_render.py --package "$P"                       # d. aerender, alpha, full decode
python3 scripts/adobe_qa.py --package "$P"                           # e. decoded-frame measurement
python3 scripts/adobe_handoff.py --package "$P" --sequence-fps 25 --sequence-size 1920x1080   # f. hand-off metadata
```

g. Look at `poster.png` and three decoded frames (start, middle, end of the move) at full size.

Expected evidence and pass criteria:

| Step | Evidence | Pass |
|---|---|---|
| a | `composition.aep`, `poster.png`, `ae-evidence.json`, `native-verification.json`; no `ae-error.json`; lease released | `native-verification.json` `status: native-verified` (the callback checked layers, project items, imported sizes, straight alpha on PNG cutouts, and the recipe facts below) |
| b, c | `lifecycle-*.json` | `status: reopened` with `project_matches`, `queue_output_matches`, `clean` true; then `status: closed`, `empty_project` true |
| d | `render-evidence.json`, `aerender.log` | `state: rendered-and-decoded`; 1920x1080, 25 fps, 6 s, alpha pixel format |
| e | `content-qa.json` | `passed: true` (exit 0) |
| f | `premiere-handoff.json` | `status: ready` |
| g | the frames | a person sees the claimed effect with no edge halo, jump or wrong stacking |

Recipe facts checked in (a) and measurements in (e):

- `photo_collage`: 3 photograph layers + paper solid, 6 project items; every photograph has 2 position, scale,
  rotation and opacity keys and its first key at `0.2 + i x 0.5` s. QA: picture empty of photographs before the
  first beat, and each landing changes more than 0.3 % of pixels.
- `registered_pair`: photo, word, cutout (top to bottom), equal anchors and positions, no position keys, scale
  100->103 and 100->108 % of cover-fit. Readback compares each layer to the requested source pivot and its
  position after cover-fit. QA: the pivot patch (the figure's head) changes less than half as much as
  the picture 30 % away. Visual: the cutout stays on its figure at frame 0; the word passes behind the figure where they overlap.
- `mask_reveal`: one mask, 2 keys, 8 vertices (rounded), feather 24 px; video starts at its own 0 s. QA: coverage
  grows in at least 3 steps to 97 % or more, and halfway its centroid is in the top half (`down`).
- `track_matte`: `track_matte: alpha`, `matte_is_track_matte` true, matte layer disabled, 2 matte scale keys;
  `matte_api` records `setTrackMatte` (or `legacy-adjacent` on an older build: note which). QA: 1-80 % coverage.
- `footage_window`: footage above photo, one mask, identical position keys, both scales multiplied by the same
  factor `k`. QA: at the end of the push the frame covers 97 % or more and differs from the decoded source frame by
  under 20 levels on average.

Watch for: an "Interpret Footage" dialog on import (stop; record it; the recipe sets straight alpha only after a
silent import), a missing `Lossless with Alpha` template, fonts substituted in the word or matte.

For the real-photo acceptance pass, use a disposable, licensed photograph and its full-size cutout with a
visible, textured pivot and a documented right to process it. Record the source dimensions, image and cutout
digests, chosen pivot, comp dimensions and intended appearance. Inspect the render at registration, midway
and after the push. Check the subject edge, type occlusion and relative motion. Repeat in portrait if the
accepted capability includes portrait. A pivot that falls outside the frame after cover-fit needs a different
crop or pivot before it can be measured.

### 3. Photoshop

```sh
# one command at a time; read each result before the next; never loop or retry
python3 scripts/adobe_ps_subject.py run --project "$WORK" --out "$WORK/subject_select_v01"
python3 scripts/adobe_ps_subject.py run --project "$WORK" --out "$WORK/subject_external_v01"
python3 scripts/adobe_ps_subject.py run --project "$WORK" --out "$WORK/subject_cutout_v01"
python3 scripts/adobe_ps_layout.py run --project "$WORK" --out "$WORK/layout_thumbnail_v01"
python3 scripts/adobe_ps_layout.py run --project "$WORK" --out "$WORK/layout_portrait_v01"
python3 scripts/adobe_ps_layout.py run --project "$WORK" --out "$WORK/layout_story_v01"
ffmpeg -v error -i "$WORK/subject_cutout_v01/subject.png" -i "$WORK/media/mask.png" \
  -filter_complex "[0]alphaextract[a];[a][1]psnr" -f null -               # external alpha survives the round trip
```

| Package | Evidence | Pass |
|---|---|---|
| `subject_select_v01` | `subject.psd`, `subject.png`, `subject-report.json`, `native-verification.json`, sidecar | `has_mask` true, `mask_feather` 2, 2 layers, non-empty `subject_bounds`; RGBA PNG at 1200x800. Select Subject on a drawn figure may select more or less than the figure: record the bounds and look; this step proves the operation and its readback, not segmentation quality |
| `subject_external_v01` | same | as above with feather 2; the mask matches `mask.png` (visual, soft edge) |
| `subject_cutout_v01` | same | the PNG alpha equals the cutout's alpha: PSNR above 40 dB in the command above |
| `layout_*_v01` | `layout.psd`, `layout.png`, `layout-report.json`, `native-verification.json`, sidecar | 2 Smart Objects, both masked; 2 clipped adjustments (Gradient Map, Levels); `smart_filters` `[1, 0]`; 2 text layers; size 1280x720, 1080x1350, 1080x1920. Visual: halftone dots in two inks on photo 1, levels on photo 2, type legible; Replace Contents on a Smart Object keeps crop and treatments |

Prove editability on separate disposable copies of the saved documents. In Photoshop, change a mask or replace
a Smart Object, save, reopen and inspect that change and the retained crop or treatments. In After Effects,
change one transform key or the timing of an editable layer, save and reopen the copied AEP, and render it to
a separate location. Record the updated property, changed frames and the original and revised file digests.
Keep this operator evidence with the private validation record.

### 4. Premiere hand-off (optional; only with a free Premiere and its own startup lease)

In a scratch project (never a production's), import `mask_reveal_v01/composition.mov` and `clip.mov`, put the
clip on V1 and the overlay on V2 at 0 s in a 1920x1080 25 fps sequence, `export_frame` at 1.25 s, and confirm the
reveal composites with alpha (edges clean, nothing black where alpha is 0). Record it; do not save anything else.

### 5. Recording

Per recipe that passed every row: set its registry entry (`assets/studio/registry/ae-*.json`, `ps-*.json`) to
`verified` with an evidence line naming the app build, date, fixture and measured values; update the matrix in
`docs/adobe-capabilities.md` and `docs/adobe-continuation.md`; add a sub-300 KB synthetic preview if wanted. A
recipe that failed any row stays `experimental` with the failure recorded. Keep `$WORK` until review, then delete
it. An uncertain lease is resolved by inspection and recorded, never by replay; a fix gets a fresh version folder.
