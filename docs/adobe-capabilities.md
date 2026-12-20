# Adobe capability discovery

Read-only discovery: 2026-12-02. This report separates an installed interface from an operation proven in an application. It contains no production media. The initial discovery did not launch, script, save or render in any Adobe application.

## Evidence levels

- **Verified discovery**: directly inspected installed bundle metadata, dictionaries or connector source. This does not prove a creative operation works.
- **Experimental**: an official documented integration path exists, but this discovery has no local execution evidence.
- **Unsupported here**: unavailable in this configuration, or deliberately excluded from the automated contract. This is not a claim that Adobe itself lacks the feature.

Operational evidence produced later belongs in the implementation's test and demonstration report; it must name the exact tested scope rather than upgrading every operation in an application.

## Installed applications

Versions came from each application's `Contents/Info.plist`; dictionary observations came from XML inspection in `Contents/Resources`. These are reproducible without Apple Events or application launch.

| Application | Installed version / build | Verified discovery |
|---|---|---|
| Premiere Pro 2026 | 26.3.0 / 26.3.0.93 | Existing prmcp CEP bridge; AppleScript dictionary also present |
| After Effects 2027 | 27.0.0 / 27.0.0.78 | `ae.sdef` exposes `DoScript`, `DoScriptFile`; `aerender` executable and Render Engine installed |
| Photoshop 2027 | 28.0.0 / 28.0.0 | `Photoshop.sdef` exposes `do javascript` accepting code or a file |
| Media Encoder 2027 | 27.0.0 / 27.0.0.72 | No `.sdef` discovered; this does not exclude CEP, ExtendScript or UXP |
| UXP Developer Tools | 2.4.0 / 2.4.0.2 | Installed; developer connection and plugin loading not tested |
| Illustrator 2027 | 31.0.1 / 31.0.1 · later inventory, 21 December 2026 | `com.adobe.illustrator` with AppleScript enabled. `Adobe Illustrator.sdef` declares `do javascript` (`miscDjxM`) for text or a file. |

## Integration decisions

Premiere remains headquarters and retains its hardened prmcp client, startup gate and lease. Do not fork that connector to recreate timeline operations. The existing connector source exposes `get_export_presets`, direct `export_sequence`, and `queue_export`. Its queue implementation calls `app.encoder.encodeSequence` and optionally `startBatch`, returning an ID and output path. It does **not** establish completion, progress or independent output QA.

For After Effects, start with bounded, repository-owned ExtendScript recipes invoked through the installed AppleScript interface, plus native project save/readback and `aerender`. This avoids a new resident server or panel for deterministic builds. Adobe documents ExtendScript and the script file/network permission; do not silently change that preference. Adobe's [script guide](https://helpx.adobe.com/after-effects/desktop/automate-in-after-effects/automate-animation/scripts.html) and [automated rendering guide](https://helpx.adobe.com/after-effects/desktop/render-and-export/automate-rendering/automated-rendering-network-rendering.html) establish the supported mechanisms. A dictionary declaration alone does not establish a successful bridge call.

For Photoshop, the installed `do javascript` interface supports a small local JSX adapter without another connector. Keep new-document operations isolated from existing documents and restore changed preferences. UXP is the modern alternative: Adobe documents standalone `.psjs` files and debugging through UDT. It requires a different runtime/API from ExtendScript; do not send UXP code to the legacy JavaScript bridge. See [Photoshop developer options](https://developer.adobe.com/photoshop/) and [UXP scripting](https://developer.adobe.com/photoshop/uxp/ps_reference/media/uxpscripting/).

For Media Encoder, reuse the Premiere queue tool where compatible. A persistent local delivery journal can record submission, uncertain interruption, failure and independently verified completion, but cannot invent host progress. Adobe now documents a [Media Encoder UXP API](https://developer.adobe.com/media-encoder/uxp/) in **public beta**. Its [Render Queue API](https://developer.adobe.com/media-encoder/uxp/media-encoder-api/render-queue/) starts at 27.0 and offers enqueue, job lookup, queue events, start/stop/pause and job logs. This is an experimental route for richer control, subject to [developer setup](https://developer.adobe.com/media-encoder/uxp/get-started/developer-tools/) and local testing. Do not install a plugin or enable developer mode silently.

For Illustrator, [Adobe’s developer overview](https://developer.adobe.com/illustrator/) describes JavaScript and AppleScript scripting. The macOS adapter passes a checked, generated program as UTF-8 text through the existing transport. The dictionary’s `do script` plays an action and is unsuitable for this bridge. Leave external script warnings enabled. Preserve the editable AI and dependencies as the master. See [the Illustrator rehearsal](../references/creative-lab/film-school/motion-lab.md#illustrator-plates).

## Compatibility

The installed Premiere is 26.x; AE and AME are 27.x. Adobe's [published Dynamic Link guidance](https://helpx.adobe.com/archive/en/after-effects/cc/2015/after_effects_reference.pdf) restricts linking to matching major releases, and an [After Effects engineering response](https://community.adobe.com/bug-reports-528/dynamic-link-from-ae-to-me-1215881) reiterates the constraint. Therefore Premiere↔AE and Premiere↔AME Dynamic Link are **unsupported by the current integration policy**, inferred from the version mismatch; no failed link attempt was performed. Matching AE↔AME major numbers make it a candidate, not a verified working link. Updates or side-by-side installation require director approval and coordination with the primary harness.

Use a rendered interchange asset for the initial Premiere path: a transparent movie or image sequence where needed, plus the editable `.aep`/`.psd` and dependency sidecar. Actual codec/alpha interpretation, duration, frame rate, colour and placement still need native import/export evidence. File-based interchange avoids assuming Dynamic Link compatibility.

## Operation matrix at discovery

| Operation | Status | Evidence / remaining proof |
|---|---|---|
| Locate versions, AE/PS script dictionaries and AE renderer | Verified discovery | Installed metadata and XML inspected |
| Native AE comp creation, editable text/shapes, keyframes, save | **Native-verified** (AE 27.0.0.78) | `adobe_ae.py build/run`: created, saved, readback of layers/keys; `parallax_depth` also closed and reopened natively |
| Mask-reveal lower third, staggered kinetic type | **Native-verified** | `lower_third_reveal` (with `plate`), `type_stagger`: rendered with alpha, decoded, frame-measured (`adobe_qa.py`). Legacy `kinetic_type`, `lower_third` also native. Geographic route diagrams, compositing of footage: not done |
| Camera movement, depth, parallax and 2.5D | **Native-verified** | `parallax_depth`: foreground moved 25 px vs 3 px for the sun in measured frames |
| Photo/footage compositing in AE (collage, registered photo/cutout pair, mask reveal, track matte, footage window) | Experimental | `adobe_ae_composite.py` (generator 5): media bound by hash under the production root, recipe facts in native readback, frame QA in `adobe_qa.py`; unit-tested only, native runbook in `adobe-validation.md` pending |
| Automatic subject isolation (Photoshop Select Subject; external Vision mask into a layer mask) | Experimental | `adobe_ps_subject.py`: mask, feather and mask-bounds readback after PSD reopen; unit-tested only |
| Smart Objects, Smart Filters, clipped adjustment layers in PS | Experimental | `adobe_ps_layout.py`: embedded Smart Objects through the Place event (`Plc `), Color Halftone Smart Filter, clipped Gradient Map / Levels, three templates; unit-tested only |
| Tracking, Roto Brush | Unsupported here | No bounded implemented/trusted automated contract demonstrated; retain manual specialist workflow |
| AE render queue / aerender | **Native-verified** | `adobe_render.py`: QuickTime Animation with alpha, ffprobe and full decode |
| Reusable `.aep` animation systems | Experimental | Parameterized recipe plus reopen test required |
| `.mogrt` packaging/import | Experimental | Do not equate editable AEP with a Premiere Motion Graphics template |
| Layered PSD, editable type, graphic layouts, masks | **Native-verified** (Photoshop 28.0) | `adobe_ps_editorial.py` (photo on layer mask, clipped wash, text layers, 16:9/4:5), PSD saved and reopened with readback. Automatic cutouts/retouching: not done |
| Premiere queue submission | Verified discovery | Existing connector source, not a locally completed AME job |
| AME queue/progress/error management through UXP | Experimental, **blocked** | Panel code reviewed and unit-tested; AME 27.0.0.72 never connects to UXP Developer Tools, so never loaded |
| AME watched folder | Experimental | Must use dedicated folder/preset; never repurpose a production source folder |
| Delivery completion / interrupted-job recovery | Unit-tested only | `adobe_delivery.py` journal, `adobe_ame.py qa`, `--ame-folder` binding: synthetic files only; no real AME job |
| Premiere 26 ↔ AE/AME 27 Dynamic Link | Unsupported here | Version-policy mismatch; no direct test attempted |
| AE 27 ↔ AME 27 Dynamic Link | Experimental | Matching major version only; application test required |
| Photoshop / AE assets into Premiere | Not tested | Premiere round trip (rendered ProRes alpha, PNG) pending a free Premiere; `adobe_handoff.py` checks codec, exact frame rate, size and colour tags offline and writes the placement steps |
| Illustrator authoring | Experimental | Typed RGB drawing, layers, global process colors, symbols, live type, AI save and first-board inspection. This runner needs its own native proof. Transfers are independently gated. |

## Creative routing and Studio contract

Use AE when temporal typography, layered compositing or depth carries the story; keep simple titles in Premiere or the existing motion kit. Use PS when a reusable layered image, graphic treatment or manual mask is the required editable source. Use AME for controlled delivery derivatives and batches, while preserving direct Premiere export and FFmpeg QA/fallback. Choose Illustrator for shared marks, multi-pose sheets and separately art-directed vector parts. Keep the approved drawing and performance rig available. Use the existing geodata and projection source for real maps.

Recipes should consume the existing art-direction palette/type/easing and technique-card IDs rather than establish another style library. Preserve sound cue timing as a separate output; animation does not imply a mandatory sound effect. Publish capability entries under `assets/studio/registry/` using the shared status/evidence fields; mark only demonstrated operations `working` or `verified`. Every derived asset needs its version, editable source, input dependencies and outputs in the shared `.splice87.json` format. Never include machine-specific paths, account details or private footage in public evidence.

## What makes a capability "verified" (and what is still experimental)

A status of `native-verified` is written only for a signed, sealed run. `adobe_common.run_script` records in `transport.json` an HMAC (keyed with a per-installation secret in the data home, mode 0600) over the application, the exact script hash and the lease generation. While the application lease is still held, the verifier then seals the produced files (project or PSD, PNG, the application's report) by their hashes (`seal_artifacts`; it refuses outside a leased run). `adobe_common.native_status` returns `native-verified` only when the signature is valid and every sealed file is unchanged, and otherwise `native-inspected`; the After Effects renderer refuses a package without it. A hand-written report, a swapped output, a copied folder or a record for a different script therefore cannot establish a capability as verified. This proves provenance, not correctness (the application's own readback must still match), and it does not stop someone who reads the installation key.

Promotion in the registry from `experimental` to `verified` additionally needs the runbook rows in `docs/adobe-validation.md` to pass on the root operator's machine. Still experimental, and what each needs:

| Capability | Needs before `verified` |
|---|---|
| AE `photo_collage`, `registered_pair`, `mask_reveal`, `track_matte`, `footage_window` | Runbook section 2 per recipe: build and run under the AE lease, readback of recipe facts including mask vertices and key values (the current readback checks counts and echoed config fields), aerender with alpha, `adobe_qa.py` frame QA, a person's visual approval |
| Photoshop subject isolation | Runbook section 3 on a real photograph: Select Subject result judged by a person; the checks now reject a full-canvas selection and a PNG that is not a cutout, but cutout quality is a person's call |
| Photoshop smart-object layouts | Runbook section 3: reopen with the Smart Object, mask, clipped adjustment and Smart Filter readback, then visual approval |
| Premiere alpha hand-off | A free Premiere and its own startup lease: import the decoded AE render and confirm alpha and placement. Not done: no Premiere lease may be taken during a production |
| Media Encoder (file job, delivery journal) | A real queued job observed to completion, with the output decoded independently |
| Media Encoder UXP panel | **Blocked**: AME 27.0.0.72 never connects to UXP Developer Tools, so the panel was never loaded |
| Premiere and AME delivery round trips | Not validated; do not promise them |
