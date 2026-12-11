# Photoshop photographic collage and mask study

Use this recipe when an editorial cover needs an actual photograph, editable typography and a
revisable crop. It creates a new layered PSD, a flattened PNG and the input dependency sidecar.
It preserves the original photograph and places an isolated copy into the new composition.
The copied photograph's layer is resized for layout; a geometric layer mask optionally hides
edges without deleting the masked pixels. This is a geometric crop, not subject segmentation.

## Run

The input must be an existing PNG or JPEG under the production root, at most 32 MiB,
16–8192 pixels on each side and at most 40 megapixels. The dimensions are checked from headers;
Photoshop performs the actual image decoding. The recipe copies the input once into its fresh
output directory, compares SHA-256, and never saves changes to the source photograph.

```sh
python3 scripts/adobe_ps_collage.py build --project /path/to/production --input /path/to/production/source/photo.png --out /path/to/production/graphics/collage_v01 --version v01
python3 scripts/adobe_ps_collage.py run --project /path/to/production --out /path/to/production/graphics/collage_v01
python3 scripts/adobe_ps_collage.py verify --project /path/to/production --out /path/to/production/graphics/collage_v01
```

Only the root application operator runs the second command, through the shared Adobe runner's
Photoshop lease and 60 GiB free-storage gate. A failed operation is not retried blindly.
Build does not open an app. Fresh output directories and explicit versions prevent overwrites.

`--content` accepts a JSON file with the same bounded layout fields as [the cover recipe](adobe-photoshop.md),
plus a boolean `mask` (default `true`). Set `{"mask":false}` for an unmasked layer study. The geometric
layout is intentionally fixed; unknown fields, caller-supplied expressions and scripts are rejected.
Run regenerates the entire trusted script, checks package metadata, copied-input integrity and the
original input checksum before touching the app. A modified input requires a new package version.

## What is checked

The generated script creates a colour field, offset paper, a photograph layer and two editable
text layers. It closes the isolated source copy without saving, saves a layered PSD and PNG,
reopens the PSD, checks dimensions and layer count, and reads `hasUserMask` on the saved photo
layer. Mask creation uses Photoshop's ActionDescriptor reveal-selection channel command.
The app report is `collage-report.json`; errors write local `collage-error.txt` with the failing
stage and line. Temporary ruler and dialog preferences are restored. An unfinished generated
document is closed without saving, so a failure leaves no state in Photoshop; existing user
documents are untouched.

Python verification runs while the application lease is held. It checks the app report plus
PSD/PNG signatures and dimensions, then writes `collage.png.splice87.json` with project-relative
editable sources and both original and copied input dependencies. The sidecar is structural
evidence, not visual approval. Repeated offline verification can run after app execution.

## Evidence and limits

Offline tests cover input bounds, source immutability, copy integrity, package validation,
script tampering refusal, callback ordering, relative dependencies and mask-state mismatch.
Native execution was observed by the root operator in Photoshop 28 on 2026-12-02 using a synthetic
graphic input: six saved/reopened PSD layers and `mask:true` in the app report, including saved-layer
`hasUserMask` readback. This verifies the geometric mask operation on that fixture. It does not claim
subject segmentation or validation on personal photographs. The initial text-bearing synthetic input
also showed overlapping headline content, so the default headline now uses an explicit line break;
layout still requires visual review. Mark each expanded live recipe separately in the capability matrix.

This recipe does not perform automatic subject cutouts (see `references/adobe-photoshop-subject.md`), semantic selection, face-aware framing,
photo retouching or smart-object workflows. The photo layer remains editable raster content;
resizing that copied layer is a raster transform. The crop can be revised through the saved
mask, and the original/copy dependencies permit rebuilding at a different scale. Human review
must check image suitability, crop, font substitution, text overflow and platform safe areas.
