# Adobe creative departments

Premiere is production headquarters. Use these departments without being asked when a film needs the effect; pass the film's art direction (palette, fonts) and the production root. Only the root operator drives the applications, one at a time under the per-app lease, and only capabilities marked verified in the Studio registry (`assets/studio/registry/`) may be promised. Pick the smallest tool whose editability and craft serve the scene.

| Narrative need | Department / recipe | Why / restraint |
|---|---|---|
| A place or person named over a shot, readable on any picture | AE `lower_third_reveal` (verified; `plate` option for busy photographs) | Mask-driven reveal with a hairline rule, label, title and context line; transparent ProRes-alpha movie to lay on V2. Check against the actual shot. Prefer this over `lower_third`. |
| A statement where the key word must land last | AE `type_stagger` (verified) | Lead words arrive one after another, the final word in the accent colour at a larger size. 2 to 5 words. Prefer this over `kinetic_type`. |
| A chapter or title card that needs depth | AE `parallax_depth` (verified) | Nine layers under a 3D camera; the foreground moves several times farther than the distant layers. Use as a chapter card, not under dialogue. |
| A cover, poster frame or end card from a licensed or public-domain photograph | PS `adobe_ps_editorial.py` (verified) | Photograph on a layer mask, clipped soft-light wash, bracket, label, two-level headline, credit. 16:9 (1920x1080), 4:5, square, portrait. Editable PSD plus PNG. |
| A sentence must arrive in time, not merely appear | AE `kinetic_type` | Editable native position/scale/opacity keys; start with one typographic idea. This is a basic study, not a per-character animator system. |
| Identify a place/person without breaking a shot | AE `lower_third` | Editable masked title; test full entry/exit over the actual shot. |
| Explain a relationship or symbolic journey | AE `route_map` | Native shape and trim-path keys. Explicitly symbolic; no geographic provenance or map projection is implied. Use existing geodata/motion kit for geographic routes. |
| Depth clarifies a layered composition | AE `parallax` | Native camera and 3D text; for photographic depth use `registered_pair`. |
| Reusable cover typography and graphic structure | PS `editorial_cover` | Six authored layers (seven total with the transparent base), including two editable text layers. Does not perform photo cutouts, masks or retouching. |
| Controlled delivery evidence | delivery journal | Record an observed external job; unknown progress stays unknown. Decode and measure independently. |
| Prints arriving on the beat, a contact strip | AE `photo_collage` (experimental) | Editable per-photo keys on a beat grid. **Not when** Premiere box items with position/scale/rotation keys (print cards rendered at box size) already do it: they are equal and stay in the timeline. |
| A subject lifting off its photograph, 2.5D parallax, a word between photo and cutout | AE `registered_pair` (experimental) + PS `subject_isolate` or the Vision cutout | Registered pair scaling about a pinned face. **Not when** the move is a single push with no word between: two Premiere tracks with identical keys give the same frame. |
| A rounded, feathered or iris reveal | AE `mask_reveal` (experimental) | **Not when** a hard-edged wipe is enough: Premiere Crop keyframes over a cover-fit are native and equal. |
| Footage inside the letters of a title | AE `track_matte` (experimental) | Real track matte from editable type or a shape. No Premiere-native equivalent in the connector's reach. |
| From an archive print into its moment | AE `footage_window` (experimental) | Video locked inside the print's window, pushing to full frame. **Not when** a cut or dissolve tells it as well. |
| Any AE overlay into a Premiere 26 film | `adobe_handoff.py` after `adobe_render.py` | No Dynamic Link (Premiere 26 vs AE 27): rendered alpha movie on V2+, exact sequence frame rate and size, Rec. 709. |
| A cutout that needs hand refinement or a PSD deliverable | PS `subject_isolate` (experimental) | Subject on an editable layer mask (Select Subject, or an Apple Vision mask pasted into the mask) plus a registered RGBA PNG. **Not when** the Vision cutout is already clean: use it directly. |
| A thumbnail or cover that must stay editable | PS `smart_object_layout` (experimental) | Smart Objects, clipped Gradient Map / Levels, Color Halftone Smart Filter, editable type; 1280x720, 1080x1350, 1080x1920. **Not when** a flat still from the Swift print tools suffices. |

Use existing technique cards for the editorial reason, existing visual families for identity, and existing sound cue tools for motivated accents. Neither an animation nor a department assignment automatically warrants a whoosh. These recipes do not synthesize or place sound.

`adobe_recipe.py APP RECIPE --style editing/art-direction.json --project ROOT --out ROOT/graphics/NAME_v01 [--content JSON]` maps motion-kit `palette.ink`, `palette.accent`, `palette.ground` and `type.display.font` into typed recipe fields. Motion timing/easing, texture, map language and label fonts are **not yet translated**; avoid claiming full visual-family fidelity. It prepares a package only. The app-specific `run` command is separate and lease guarded.

Experimental rows are built and unit-tested but not yet run in the application: offer them only after the root operator's native runbook in `docs/adobe-validation.md` has passed and the registry says verified. Details: `references/adobe-ae-compositing.md`, `references/adobe-photoshop-subject.md`.

Never promise a capability from a prepared JSX file. Check [the capability matrix](../docs/adobe-capabilities.md), application evidence and render evidence. Native AEP is not MOGRT. Alpha-capable codec is not proof of correct alpha compositing. A saved PSD is not proof of production readability. Keep the existing delivery, independent creative review and audio gates.

### Illustrator · experimental

Choose an [editable Illustrator study](creative-lab/film-school/motion-lab.md#illustrator-plates) when the story needs reusable parts, exact vector marks, global color edits, an expression sheet or a diagram with independently moving pieces. Preserve existing source art and Grease Pencil performances. Use the Studio command for offline preparation. Running, displaying, transferring or approving an asset are separate decisions. Never open an occupied workspace. The [admission and proof sequence](creative-lab/film-school/motion-lab.md#illustrator-admission-and-proof) is restricted to the authorised operator.
