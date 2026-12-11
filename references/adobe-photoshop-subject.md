# Photoshop subject isolation and smart-object layouts

Status: **experimental**. Offline tests cover validation, input binding, script generation, tamper refusal and
report checks on synthetic images. Neither recipe has run in Photoshop yet; the root operator's native runbook is
in [the validation record](../docs/adobe-validation.md). Only the root operator runs `run`, under the Photoshop
lease and the storage floor. Build never opens an application.

## `subject_isolate`: `scripts/adobe_ps_subject.py`

The subject of a photograph on an **editable layer mask**, saved as `subject.psd` (document at the photograph's
exact pixel size, photograph layer plus mask) and `subject.png` (RGBA cutout at the same size, so it registers
with the original in AE `registered_pair`).

```sh
python3 scripts/adobe_ps_subject.py build --project ROOT --input ROOT/photos/a.jpg --out ROOT/graphics/subject_v01 [--content c.json]
python3 scripts/adobe_ps_subject.py build --project ROOT --input ROOT/photos/a.jpg --mask ROOT/cutouts/a.png \
    --out ROOT/graphics/subject_v02 --content external.json     # {"mode": "external_mask", "feather": 4}
python3 scripts/adobe_ps_subject.py run|verify --project ROOT --out ROOT/graphics/subject_v01
```

- `mode: select_subject` (default): Photoshop's Select Subject through `executeAction(stringIDToTypeID('autoCutout'))`,
  refused when it selects nothing; optional `contract` (px) on the selection; then a layer mask from the selection.
- `mode: external_mask`: a mask made elsewhere (the Apple Vision foreground mask: grey PNG, or a cutout PNG with
  alpha whose transparency becomes the mask) of identical pixel size is pasted **into the layer mask**, so it stays a
  mask you can paint, choke or feather in Photoshop rather than baked pixels. `contract` is refused here: choke at
  the generator or in Photoshop.
- `feather` (px) is the mask's own Properties feather: non-destructive and read back after reopening.

The script reopens the PSD and reports layer count, size, `hasUserMask`, the mask feather and the mask's bounds;
`verify` requires a mask that selects something, the requested feather, a PSD header at the photograph's size and an
RGBA PNG. The bounding-box fraction is recorded, not judged: hair, glass and motion blur still need a person.

## `smart_object_layout`: `scripts/adobe_ps_layout.py`

One to three photographs placed as **embedded Smart Objects** (Photoshop's Place event, `Plc `) in a fixed template, scaled to
cover their frame and cropped by a layer mask, with editable type. Replace Contents swaps a photograph without
rebuilding the layout.

| Template | Size | Photo frames (1 / 2 / 3 photos) | Text |
|---|---|---|---|
| `thumbnail` | 1280x720 | right 62 % / two columns / one wide plus two | left column |
| `portrait` | 1080x1350 | lower 64 % / two columns / one plus two | top band |
| `story` | 1080x1920 | lower 60 % / stacked rows | top band |

Per-photograph `treatment`, all non-destructive: `duotone` (Gradient Map adjustment layer, `ink` to `paper`, clipped
to the photograph), `halftone` (Color Halftone as a Smart Filter on the Smart Object plus the clipped two-ink
Gradient Map, the "one ink" look), `levels` (clipped Levels, `levels: [black, white, gamma]`), `none`. Also
`focus_x/focus_y` per photograph, `title` (1-5 words), `label`, `credit`, colours, fonts, `halftone_radius`.

```sh
python3 scripts/adobe_ps_layout.py build --project ROOT --input ROOT/photos/a.jpg --input ROOT/photos/b.jpg \
    --out ROOT/graphics/thumb_v01 --content thumb.json
python3 scripts/adobe_ps_layout.py run|verify --project ROOT --out ROOT/graphics/thumb_v01
```

After reopening the PSD the script counts Smart Objects, masked Smart Objects, clipped Gradient Map/Levels layers,
Smart Filters per Smart Object (`smartObject.filterFX`) and text layers; `verify` requires the exact numbers the
request implies, then writes `layout.png.splice87.json` and `native-verification.json`.

## Binding and limits

Inputs must resolve inside the production root; each is copied into the package and hashed, the original is
re-hashed before `run`, and an edited script or changed copy refuses the package. Fresh output directories only.
Font substitution, text overflow, platform safe areas and the taste of a treatment need visual review. Use the
production's Swift tools (a Core Image print treatment, an Apple Vision cutout) instead when a flat still is all the film needs: these
recipes earn their place when the editable PSD is the deliverable.
