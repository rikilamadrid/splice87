# Blender Animation Studio pilot

Use this optional pilot when the director asks to validate the Blender department. The pilot makes a 48-frame Grease Pencil fixture, reopens its native scene in a fresh process, and creates a verified alpha plate with an application-independent handoff. It uses no Adobe application and leaves existing editor selection alone.

**Evidence status:** generated fixtures exercise the controller, alpha and frame checks. Run the separate native Blender acceptance before claiming host rendering, a portable editable shot or production readiness.

## First use

Supply the Blender 5.2.5 executable or its macOS application path, and use Python 3.11+ with FFmpeg and ffprobe. The executable is an optional dependency supplied by the operator. Run in an approved idle window on a disposable project inside a registered external active production root. Use a recognized studio session with its verified project lease and registered storage policy. The skill uses no global Blender configuration for the fixture.

```sh
python3 scripts/blender_pilot.py check --blender "$BLENDER_PATH"
python3 scripts/blender_pilot.py probe --blender "$BLENDER_PATH"
python3 scripts/blender_pilot.py run --blender "$BLENDER_PATH" --project "$PILOT_PROJECT" --job ink-24
```

`check` reads executable metadata. `probe` explicitly calls the binary for its version. `run` requires the pinned build and writes to the job’s folder under `.film-editor/independent/blender-phase1/`. The fixture has one camera, two drawing layers and frames 1–48. The native scene is self-contained. Record any relocatability or artist editing observations against its exact revision.

Rerun the same job after a recoverable interruption. The pilot binds Blender, the adapter, the native scene and frame settings to the checkpoint. It reuses decodable frames with their expected hashes, regenerates damaged or missing frames, and refuses a different job identity. A new approved version or frame rate uses a new job ID.

## Evidence and handoff

- `fixture.blend` contains the editable scene. The controller reads the orthographic camera, range, Grease Pencil layer keys and external dependencies in a fresh Blender process.
- `frames/` holds 48 decoded and hashed RGBA PNGs. The verifier checks a held stroke, solid and half-opacity fill, an explicit empty drawing and a repositioned return.
- `plate.mov` is a ProRes 4444 alpha plate. FFprobe verifies exact frame timestamps and the decoder checks sampled alpha and composites over black, gray and white.
- `handoff.json` is the canonical timeline document. Its media digest selects the plate and its `editable_source` records the native scene and digest. The independent MLT adapter can plan the V3 rendered overlay at 24 fps. A separate job with `--rate 30000/1001` checks exact rational timestamps and the neutral handoff. The current direct MLT adapter requires an integer timeline rate.
- `checkpoint.json` and `receipt.json` record identity, reused or rendered frames and available execution metrics. Bind any subsequent director approval to the actual verified artifact revision.

For first acceptance, relocate a verified native copy under another approved directory, perform a small editable change and reopen it. Complete a cold and warm pass and then an interrupted pass with a deliberately damaged PNG. Compare the decoded results at the same build and settings, then review the alpha plate over actual editorial picture. Resource metrics, native editability and host performance stay at their measured evidence level.

The controller is MIT licensed with this repository. The embedded Blender adapter and its notices are in [assets/blender](../assets/blender/). Blender and any third-party input retain their own licences. Keep private characters, scripts, voices and production assets outside this repository.

[Backend contract](backends.md) · [Storage and scratch](storage.md) · [Animation Studio roadmap](https://github.com/rikilamadrid/splice87/issues/102)
