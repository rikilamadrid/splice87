# Photoshop editable cover workflow

`adobe_ps.py` prepares a bounded Photoshop ExtendScript program, not an arbitrary-script endpoint.
It creates a six-authored-layer RGB editorial layout with editable headline and caption, a colour field,
accent rail and separate collage panels. The synthetic demonstration uses no external media.
Use Photoshop for a graphic that needs editable type and layered art direction; keep a plain
Premiere title in Premiere when that is all the story requires.

## Commands

Run from the SPLICE87 checkout. Choose a new output directory under an existing production root:

```sh
python3 scripts/adobe_ps.py build --project /path/to/production --out /path/to/production/graphics/cover_v01 --version v01
python3 scripts/adobe_ps.py run --project /path/to/production --out /path/to/production/graphics/cover_v01
python3 scripts/adobe_ps.py verify --project /path/to/production --out /path/to/production/graphics/cover_v01
```

Build does not open Photoshop and does not create a PSD. `run` requires the shared Adobe runner,
its exclusive Photoshop lease and sufficient storage. It checks that the generated program
matches the built-in recipe before submitting it. Stop for macOS Automation permission if requested;
never retry an ambiguous app timeout or permission error blindly.

`--content content.json` accepts only `width`, `height`, `title`, `subtitle`, `font`, `background`,
`ink` and `accent`. Dimensions are integers from 320 to 4096 pixels; colours are six-digit RGB hex.
Text is bounded and JSON-encoded as data. Defaults are 1280×720. Use 1080×1920 for a vertical
cover study; the recipe is an editorial layout starter, not a platform safe-area verifier.
Long text can exceed its layout area, so visual review remains mandatory. Font names are PostScript
names; use a locally available font and check actual rendered type.

## Files and verification

- `build.jsx`: reproducible editable recipe.
- `package.json`: validated content, explicit version and generated-script SHA-256.
- `cover.psd`: layered Photoshop document, written only by Photoshop.
- `cover.png`: flattened raster for a Premiere/After Effects import or publication review.
- `photoshop-report.json`: app-side save/reopen report, layer count and dimensions.
- `cover.png.splice87.json`: C2 relative dependency sidecar, written after verification.

The app creates a fresh document, saves a layered PSD and PNG, reopens the PSD and checks layer
count/dimensions. It restores ruler and dialog preferences and closes only its own document. On
failure it closes that document without saving, so a failed build leaves no state in Photoshop;
the stage and line are in the local error file. The same holds for the collage, editorial cover,
subject and smart layout builders. Existing output files are
refused. Inputs and open user documents are never edited.

Offline verification checks the app report and PSD/PNG signatures and dimensions. This is a
structural check, not a full PSD parser, pixel decoder, visual approval or proof against fabricated
reports. Offline tests intentionally use tiny fabricated headers and make no live app claims.
Only observed application execution can promote this recipe from experimental to verified.
Importing the PNG into Premiere still follows `session.py startup` and project/sequence guards;
a saved PSD alone is not evidence that a film integration succeeded.

## Photographic collage

For a bounded PNG/JPEG input, editable photo composition and a geometric non-destructive layer mask,
use the separate [Photoshop collage recipe](adobe-photoshop-collage.md). The root operator has verified
native save/reopen and mask readback using a synthetic graphic input in Photoshop 28; this does not
establish subject cutout quality or performance on personal photographs.

## Limits and expansion

The cover recipe implements synthetic graphic layout and editable typography. Subject cutouts and smart-object
layouts are separate experimental recipes (`references/adobe-photoshop-subject.md`). This one does not claim masks,
subject cutouts, smart objects, photograph compositing, texture treatments, PSD import readback in
Premiere, or advanced Photoshop workflows. The cutout-looking collage panel is separate rectangular
raster layers, not a subject segmentation mask. Add those operations as typed recipes with synthetic
app tests before advertising them. Photoshop's modern UXP scripting is a documented alternative;
this local macOS prototype uses its installed AppleScript/ExtendScript interface without installing
a plugin or changing application preferences permanently.

Sources: [Adobe Photoshop extensibility overview](https://developer.adobe.com/photoshop/),
[Adobe UXP scripting](https://developer.adobe.com/photoshop/uxp/ps_reference/media/uxpscripting/).
