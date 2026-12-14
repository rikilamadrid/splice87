# Music-led multicamera studies

Use `scripts/music_composition.py` for a short independent render of camera choices, musical timing, collage and type. Each panel can be a different recording or a virtual camera cut from the same recording. Source files are read-only and the renderer publishes to a new MP4 after measuring its duration. Keep the plan and all assets with the production so revisions remain reproducible.

## Align the recordings

Choose a distinctive audible event shared by the reference recording and the second camera. Measure a passage surrounding the event.

```sh
python3 scripts/music_composition.py sync reference.mov camera-b.mov --at 15 --span 6 --limit 2
```

The measured offset is added to the reference time when seeking into the camera. A result of 0.18 means the camera's event comes 180 ms later in its file. The result uses 10 ms onset bins and refuses ambiguous matches. Check another event near the end for drift before committing the camera alignment. For a common nonzero trim, add the reference in-point to each camera offset. Align to production sound before adding a separate score.

## Write and render a study

Start with `examples/music-composition.json`. Set the audio master and optionally its `music_start` in-point. Provide the timeline's beat times in seconds, beginning at zero and ending at the delivery boundary. Choose the beat indices where views change. Use one view for a cut or two or three simultaneous views for a collage. The renderer snaps beats to the output frame grid.

- A view has a source file, a time offset, a normalized source-space center and a zoom. Choose distinct centers and shot sizes for virtual cameras. Reframe each panel in the delivery aspect ratio and check its actual composition across the whole shot.
- `color_beats` names the first and last beat of a monochrome-to-colour transition within a cut. `point` marks a point of interest in normalized output coordinates.
- Set `waveform` to draw the master audio waveform at its actual render time. Supply a grayscale or black-and-white `type_mask` image the size of the canvas to reveal footage through a title. With both on the same cut, the waveform moves through the glyphs. Use an opaque black canvas and white glyphs for the mask. The existing `motion_render.swift` still output can produce the matte from an editable title spec.
- Keep relative paths in the plan. Outputs go to the requested existing directory, and intermediates go to budgeted SPLICE87 scratch.

```sh
python3 scripts/music_composition.py render /path/to/plan.json /path/to/studies/music-v01.mp4
```

Review the cut at full size and phone size. Compare shared events in both panels, inspect the action throughout each crop, and check the title's readability and the transition against the intended musical accent. The generated plan and renderer are independent of Premiere. The render can be used as evidence for a native edit.

The synthetic example is exercised with `python3 -m unittest tests.test_music_composition`. It generates its own media and verifies source-offset recovery, panel colours, the colour ramp, spatial annotation, the animated waveform within the type mask, and the final A/V streams.
