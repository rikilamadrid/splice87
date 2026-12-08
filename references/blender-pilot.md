# Blender Animation Studio pilot

Use this optional pilot when the director asks to validate the Blender department. The pilot makes a 48-frame Grease Pencil fixture, reopens its native scene in a fresh process, and creates a verified alpha plate with an application-independent handoff. It uses no Adobe application and leaves existing editor selection alone.

**Evidence status.** Blender 5.2.5 on Apple Silicon authored, reopened, relocated and edited the generated scene. The controller verified all 48 frames at 24 and 30000/1001 fps, recovered a stopped render with a damaged frame, and passed an actual 24 fps overlay render in MLT 7.43.0. These results cover the generated fixture and tested build. Run the acceptance case on each intended Blender build before choosing it for production.

## First use

Supply the Blender 5.2.5 executable or its macOS application path and the matching separately supplied GPL Phase 1 adapter file. Use Python 3.11+ with FFmpeg and ffprobe. Run in an approved idle window on a disposable project inside a registered external active production root. Use a recognized studio session with its verified project lease and registered storage policy. The skill uses no global Blender configuration for the fixture.

```sh
python3 scripts/blender_pilot.py check --blender "$BLENDER_PATH"
python3 scripts/blender_pilot.py probe --blender "$BLENDER_PATH"
python3 scripts/blender_pilot.py run --blender "$BLENDER_PATH" --adapter "$PHASE1_ADAPTER" --project "$PILOT_PROJECT" --job ink-24
```

`check` reads executable metadata. `probe` explicitly calls the binary for its version. `run` checks the adapter SHA-256 against its pinned value and writes to the job’s folder under `.film-editor/independent/blender-phase1/`. The fixture has one camera, two drawing layers and frames 1–48. The native scene is self-contained. Record any relocatability or artist editing observations against its exact revision.

Rerun the same job after a recoverable interruption. The pilot binds Blender, the adapter, the native scene and frame settings to the checkpoint. It reuses decodable frames with their expected hashes, regenerates damaged or missing frames, and refuses a different job identity. A new approved version or frame rate uses a new job ID.

## Evidence and handoff

- `fixture.blend` contains the editable scene. The controller reads the orthographic camera, range, Grease Pencil layer keys and external dependencies in a fresh Blender process.
- `frames/` holds 48 decoded and hashed RGBA PNGs. The verifier checks a held stroke, solid and half-opacity fill, an explicit empty drawing and a repositioned return.
- `plate.mov` is a ProRes 4444 alpha plate. FFprobe verifies exact frame timestamps and the decoder checks sampled alpha and composites over black, gray and white.
- `handoff.json` is the canonical timeline document. Its media digest selects the plate and its `editable_source` records the native scene and digest. The independent MLT adapter can plan the V3 rendered overlay at 24 fps. A separate job with `--rate 30000/1001` checks exact rational timestamps and the neutral handoff. The current direct MLT adapter requires an integer timeline rate.
- `checkpoint.json` and `receipt.json` record identity, reused or rendered frames and available execution metrics. Bind any subsequent director approval to the actual verified artifact revision.

For first acceptance, relocate a verified native copy under another approved directory, perform a small editable change and reopen it. Complete a cold and warm pass and then an interrupted pass with a deliberately damaged PNG. Compare the decoded results at the same build and settings, then review the alpha plate over actual editorial picture. Resource metrics, native editability and host performance stay at their measured evidence level.

The controller is MIT licensed with this repository. Download `splice87-blender-phase1-adapter.zip` from the matching SPLICE87 release and extract it. Set `PHASE1_ADAPTER` to the extracted `phase1.py`. The archive contains the separate adapter's GPL-3.0-or-later notice and licence. Blender runs the script in a separate process. Keep private characters, scripts, voices and production assets outside this repository. [Blender licensing and bpy scripts](https://www.blender.org/about/license/)

[Backend contract](backends.md) · [Storage and scratch](storage.md) · [Animation Studio roadmap](https://github.com/rikilamadrid/splice87/issues/102)
