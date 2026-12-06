# Backends: the production model and capability contract

SPLICE 87 describes a film once, in an application-independent **production**, and decides per element which
**backend** realises it. Premiere is one backend, not the definition of the film. The Premiere adapter delegates execution and lease checks to `native_build.py` and `session.py`. Existing native plans use their established track allocation.

## The production (`references/production.schema.json`, `scripts/production_model.py`)

The format is the neutral edit list the independence benchmark generators consume: tracks, media, clips (in, duration,
fit, keyframed photo moves, `subject_track` reframing), titles with an `entrance` / hold / `exit` lifecycle (the
`motion_lifecycle` vocabulary), shapes, maps, transitions (`overlay`, `mask` mattes), music (fades, `duck`), SFX
(`cue`, `anchor_t`, `relation`, as in `sound_plan` / `sfx_cues`), markers (`av_timeline` event ids, referenced by
`anchor_event`), `variants` (a 9:16 edit is composed on its own, never a crop) and `deliveries`. `version` is optional:
a file without one is a legacy edit list read as version 1, and `production_model.py wrap` prints it with the field.

Each element can record how it is realised: `editability` (`native`, `native-parametric`, `rendered-overlay`, `baked`),
`editable_source` (path, engine, sha256: required for a rendered overlay, because cleanup must keep it), `backend`,
and `provenance.class` (`adapted`, `original`, `learned-idea`, the `LICENSES/THIRD-PARTY.md` conventions).

```sh
python3 scripts/production_model.py validate EDIT.json     # exit 0 valid, 1 problems, 2 unreadable
python3 scripts/production_model.py describe EDIT.json     # counts, operations, editability, variants
```

### Exact timing and revisions

New productions can declare `rate: {"numerator": 30000, "denominator": 1001}`. Timeline placement uses integer
`start_frame` and `duration_frames`; a source range can use `in_frame` and `out_frame` on the media asset's
optional `rate`. Sections, markers, fades and keyframes can also carry frame indexes. A supplied seconds value must
agree with its frame index. Legacy benchmark edits retain off-grid times as seconds and validation reports each one.

Use a stable ID for each asset, track and element. Exact productions require SHA-256 for each asset and unique IDs across
the timeline and its variants. The two benchmark edit lists remain readable with scope-qualified keys. Each record from
`elements()` provides the element, its scope and stable key, exact placement where available, operation requirements and a
content digest. `diff()` identifies additions, removals, content changes and placement moves. `readback()` applies the same
comparison to a backend's observed project state. The caller must collect observed values and preserve a verifiable mapping
from application IDs to production IDs.

## Backend manifests (`references/backends/*.json`)

`premiere-native`, `fablecut`, `kdenlive-mlt`, `web-render`, `kit-swift`, `ffmpeg-composite`, `resolve-import`. Each
lists supported operations (with its execution route, editability, technical validation status and evidence) and unsupported
operations (with the reason), dependencies with how to detect them, native editing and rendering capabilities,
manual interventions, resources, portability and licence notes. An operation a manifest does not mention is
"untested", never assumed.

Validation status, used per capability and never claimed without evidence: `researched` (read about, nothing run),
`implemented` (code exists, not exercised), `fake-connector-tested` (connector simulation), `synthetic-tested` (passes on generated fixtures), `render-validated`
(a rendered output that was checked), `native-tested` (a real-application test on production-like work),
`production-proven` (used in a delivered film and reviewed). Director approval has its own `director-approved` evidence; it does not change technical status. A round trip on synthetic media is at most
`synthetic-tested`; when in doubt a status is downgraded. No capability is production-proven yet.

Every manifest has a `role`: `editor` (premiere-native, fablecut, kdenlive-mlt), `engine` (kit-swift, web-render),
`compositor` (ffmpeg-composite) or `import` (resolve-import), consistent with its `kind`. Only an editor can be the
primary or recorded backend; the rest take the elements an editor hands off (`role` is validated).
An editor manifest with `editable_workflow: false` can be chosen explicitly for rendering. Automatic selection
requires an available editable workflow. The plan reports `primary.mode` as `edit` or `render`.

What the evidence supports today (details in each manifest):

- **premiere-native**: the only native-tested editor (capability matrix, live sandbox validation); the duck and SFX
  placement are only implemented. No native text or
  shape layers: titles and maps are overlays rendered by an engine.
- **fablecut**: render-validated on the 45 s synthetic benchmark in 16:9 and 9:16 (native titles, shapes, transitions,
  matte, audio). Opening the project in the editor and the UI save round trip are synthetic-tested only, as are
  markers, the route polyline, the counter and SFX sync. Hand editing in the UI and bit-reproducibility are not
  demonstrated.
- **kdenlive-mlt**: the headless `melt` render is render-validated. Opening the project for hand editing is not
  reliable (the GUI crashed in the audio path in 3 of 5 opens); treat it as a render recipe. The duck was never
  confirmed audible.
- **web-render**, **kit-swift**, **ffmpeg-composite**: engines. They produce rendered overlays or baked joins and
  stems, editable only through retained sources. A whole-film ffmpeg composite is not built.
- **resolve-import**: researched only. Free-edition scripting has been unavailable since Resolve 21.1, so it is a
  manual import target: a person imports the FCP7 XML by hand. It is never driven and cannot be selected.

## Discovery and planning (`scripts/backend_plan.py`)

```sh
python3 scripts/backend_plan.py discover [--json] [--versions]
python3 scripts/backend_plan.py plan --production EDIT.json [--prefer ID] [--change-backend "reason"] [--assume ID,ID]
python3 scripts/backend_plan.py select ID --project ROOT [--change-backend "reason"]
python3 scripts/backend_plan.py show --project ROOT
```

`discover` reads PATH, the application folders (`/Applications`, `~/Applications`, or `SPLICE87_APP_DIRS`) and the
environment (`SPLICE_WEB_BROWSER`, `SPLICE87_FABLECUT_DIR`) with `shutil.which` and path checks: it runs no program.
Plain `discover`, `plan`, `select` and `splice.py doctor` use local metadata without launching executables.
Plain doctor reports the installed skill version and cached release, and a UUID-pinned root remains unverified
until `doctor --deep` checks the volume. `splice.py update` checks release currency.
Versions are opt-in (`discover --versions`, `doctor --deep`): a bounded `--version` on command line tools, cached per
resolved path, never a `/usr/bin` Command Line Tools shim (running one can open the installer) and never a GUI app's own
executable (Kdenlive's bundled `melt` is). `doctor --deep` also asks which Adobe apps run (`pgrep`), walks the process
tree (`ps`) and starts the browser probe. It cannot tell whether the Premiere connector is up: `session.py
preflight` does that, and launches Premiere.

`plan` is negotiation, not a lowest common denominator. The primary backend (an editor) takes every
operation it can realise itself; the rest go to the best available engine as an overlay the primary places; whatever
no one can do is refused with the reason each backend gave. Operations below `--min-validation` (default
`implemented`) are not offered, and an element whose recorded `editability` would drop is refused rather than
degraded. An element's own `backend` is honoured (the primary, or an engine that can do it) or refused with the reason.
A status below `synthetic-tested` still resolves (exit 0) with a `warnings` entry, printed as `WARNING`. Exit 0 all
resolved, 4 some refused, 3 refused outright. `--assume` plans for a backend you have not installed yet and says so;
an unknown id is refused.

A production's backend is recorded in `editing/backend.json`, written only by `select`. `plan` never writes. A
different recorded backend is never replaced silently: `select` and `plan --prefer` both refuse unless
`--change-backend "reason"` is given, and the reason and the old choice are kept in `history`. `select` holds an
`fcntl.flock` on `editing/.backend.lock` across the whole read-check-write, writes a temp file in the same folder
(mode 0644, fsync, replace, removed on error), so two concurrent selects cannot both pass the check. If the recorded backend is
not installed, `plan` refuses; it does not fall back to another.

`splice.py doctor` shows the discovered backends in plain words (ready, not installed and why it matters, a recommended
strategy) and runs no program unless `--deep` (without it, "running" is reported as unknown and a live lease holder shows as held); `splice.py status` shows the production's selected backend when one is recorded.

## Backend execution and measurement

The `scripts/backends/` protocol exposes `capabilities`, `plan`, `build` and `verify`. Enumerated routes cover structured
project construction, application scripting, MCP, timeline interchange, reproducible external rendering, manual execution
and unavailable operations. Existing manifests that omit routes remain readable and surface a missing route in planning.
Unsupported adapter elements return a reason and available alternatives.

The Premiere mapping handles explicit tracks, basic still and moving-picture clips, and audio edits expressible in
the existing native PLAN. It reports unsupported creative features for negotiation. Fake-connector checks cover rational
rate, source trim and track index through the native builder. Real application behavior and save/reopen await a disposable
project. The adapter runs each build through `build_receipt.py` and records its native report, receipt and saved project path.
Use the normal generation-checked Premiere leases for execution. Existing PLAN invocations remain available.

`build_receipt.py run` wraps an executable command and writes the shared version 2 receipt. It records wall time, process
exit status, child CPU and peak RSS, sampled process-tree memory, pressure and swap, watched files and journal activity.
The optional macOS gate checks available resources and conflicting workloads. Reported backend counts and reopening results
carry their provenance. The wrapper can report surviving processes in its own job group. A detached session or a backend
server that was already running needs separate evidence. `compare` accepts version 1 and version 2 receipts.

## Independent adapters (`scripts/independent_build.py`)

FableCut and Kdenlive/MLT build a canonical production directly. Each project is written as one structured file, with no
per-clip calls.

Which route for which job (the hybrid workflow validated on a 220 s real-media film):

| Job | Route | Why |
|---|---|---|
| An existing production, or the director works in Premiere | Premiere (default) | nothing migrates silently; a change of backend needs a recorded reason |
| Editable timeline for creative work and director review | FableCut, with `--proxies` for camera footage | editable project that survives save and reopen; drafts from proxies ran about 5× faster than from originals on the same section |
| The master | Kdenlive/MLT `--render` from the original media | original quality and fast (220 s in about 133 s); refuses proxies |
| Edits made in FableCut | `independent_build.py import`, then rebuild the MLT master | one-way, mapped fields only; anything else refuses |
| Sophisticated graphics, animation and sound | Creative Lab engines, brought in as rendered overlays with their `editable_source` | both backends composite them; never counted as native |

Setting up: Kdenlive (free) provides `melt`; SPLICE 87 finds it in a standard Kdenlive installation. FableCut is a
free MIT browser editor: clone https://github.com/ronak-create/FableCut (1.23.1 is the tested version; no `npm install`
needed), set `SPLICE87_FABLECUT_DIR` to the checkout, and have `node` on the path. `backend_plan.py discover` says what
is ready.

Known limits of the independent route (as of 1.19):
- Editor changes come back one way, by `import`; there is no live synchronisation, and unmapped edits refuse.
- For edited VFR archive footage, check the selected source window and inspect the actual rendered boundary frames.
  In a disposable MLT fixture, the approved time window passed source inspection and a structurally valid render still
  included one picture from the adjacent shot. Trimming to the checked source PTS before cadence conversion resolved
  that video-only fixture. Keep the original and register derivative lineage. An audio-bearing conform needs its own
  sync and sound evidence before use.
- The final loudness step is one static gain (`build --render --master`, below). Balance is not mastered: music masking
  speech, abrupt jumps or one hot event are reported as advice and fixed in the production (music and SFX `gain_db`,
  fades, ducks), then rebuilt. MLT has no per-clip gain for camera sound yet, and voice masking is measured only with
  stems (`audio_qa.py --stems`).
- Kdenlive is a render route: opening the generated `.kdenlive` in the Kdenlive GUI for hand editing is not verified,
  and MLT skips markers (recorded as skipped).
- FableCut exports from original camera media are slow (3.5 fps measured); use `--proxies` for drafts and MLT for the
  master. A missing font is substituted (`check` warns).

Commands:

    independent_build.py check --production P.json --sources DIR [--backend B] [--variant V]
    independent_build.py build --production P.json --sources DIR --project PROJ --artifacts DIR [--render] ...
    independent_build.py build ... --backend kdenlive-mlt --render --master [--destination youtube|reel|square|none]
                               [--target LUFS] [--tp dBTP] [--short-term-max LUFS] [--limiter] [--bitrate 192k]

- **Backend choice is explicit.** Pass `--backend`, or record the choice with `backend_plan.py select`. A build that
  disagrees with the recorded choice is refused. Changing it requires `select --change-reason`.
- **Negotiation covers every element.** `check` reports native elements, rendered overlays (never counted as native),
  refusals with reasons, and explicit skips. It also checks whole plans, including media kinds, digests and source
  windows. Any refusal stops `build` before anything is written. Missing title fonts produce a warning.
- **FableCut** (`scripts/backends/fablecut.py`) maps clips, scale and pan keyframes, titles with entrance and exit,
  crossfades, music with fades and ducking, SFX, markers, and rendered overlay clips that keep their `editable_source`. Each build imports the project into an isolated FableCut data
  folder, saves it, restarts the server, reopens it and reads it back. `--render` runs the server's headless export.
- **Kdenlive/MLT** (`scripts/backends/kdenlive_mlt.py`) writes a `.kdenlive` project and reads its frames back. It maps
  V1 clips (fit or cover for video, animated stills), V2 titles with slide-up and fade, crossfades, music with
  fades and ducking, SFX, and rendered overlays on V3 (alpha ProRes and other alpha movies from the Creative Lab engines, each keeping its `editable_source`). Entries that would overlap in one lane are an error, never shifted. Markers are recorded as skipped: this route renders and has no verified editable GUI
  workflow. `--render` uses the `melt` bundled with Kdenlive (or `--melt`/`SPLICE87_MELT`).
- **Each step is a measured process.** Staging and rendering each run under `build_receipt.run`, and the render waits on
  the shared gate. The result, `ARTIFACTS/<name>-<time>/<name>.result.json`, records negotiation, staging readback,
  receipts and an ffprobe check of size and duration. Its pointer is `PROJ/.film-editor/independent/<name>.json`.
- **The final audio master (`--master`, Kdenlive/MLT only, `scripts/audio_master.py`).** `--short-term-max LUFS`
  enforces an optional maximum over the measured three-second windows. The master reduces static gain to respect
  the ceiling, remeasures the encoded audio, and reports any integrated loudness shortfall. A requested ceiling that
  cannot be measured or met prevents delivery. Use this option when the production has such a limit. After the render check, a
  separate measured step (`master.receipt.json`) measures the render (integrated, short-term maximum, LRA, true peak,
  sample peak and clipped samples, layout, A/V durations), applies one static gain toward the destination's target
  (delivery-qa.md: YouTube −16.5, Reel and square −16; true peak ≤ −2 dBTP; `--target`/`--tp` override), copies the
  video bit-exact (packet MD5 compared) and encodes the audio once (AAC 48 kHz stereo). When the gain would pass the
  true-peak ceiling it is reduced and the shortfall reported; nothing limits unless `--limiter` is given, and that
  limiter is reported and refused when the loudness range moves by more than 1 LU. The delivered file is measured again
  and only those numbers are recorded. The unmastered render stays as `<name>.unmastered.mp4`; `<name>.mp4` is the
  deliverable and `<name>.master.json` its record (input and output sha256, before, parameters, ffmpeg commands, after,
  tool versions, and `audio_qa.py` balance advice). The result records `render.master_audio`; a refused or rejected
  master fails the build (exit 1), a delivered master outside the accepted range exits 6. Digital silence, more than
  two channels, a failed measurement or a duration change beyond one AAC frame are refused or rejected. `--master` with
  FableCut or `--proxies` is refused: a draft is never a master. Status: synthetic-tested (`tests/test_audio_master.py`)
  and exercised once end to end on a 16 s synthetic production through melt: −26.6 → −16.6 LUFS, LRA 2.6 → 2.5 LU,
  true peak −14.3 → −4.2 dBTP, video packets identical. Measured by automated analysis; nobody has listened.
- **Editing proxies (FableCut only, `scripts/proxies.py`).** `build --proxies DIR` stages the editor with
  constant-frame-rate H.264/AAC proxies (at most 1080p, GOP 15, `yuv420p`, audio kept) of the camera video. Proxies sit
  in `DIR/<source sha256>/` and are reused, never copied twice. The canonical production still names the originals. The
  result record says `"media": "proxy"` and lists, per source, the source and proxy digests, rate, frame count and
  first/last-timestamp check. The proxy keeps the source clock (offset 0, verified to under one frame), so `in`/`in_frame`
  address the same picture; VFR and other-rate sources are resampled with ffmpeg's `fps` filter (nearest frame).
  Images and audio pass through. A proxy is never a master: Kdenlive/MLT refuses `--proxies`, and a final render uses the
  original media. Status: implemented and synthetic-tested (mocked ffmpeg), plus render-validated as a draft on one 220 s plan (mixed
  4K, NTSC, VFR and 640x360 sources, 1080p default edition, loaded machine). Proxies took 13 s and 58 MB; the staged
  editor read back identical after save, restart and reopen. The headless export took 182 s wall (36 frames/s,
  578 s CPU, 110 MB) and A/V sync held at 92.000 s. Original media on a 20 s range of the same plan ran at 3.5
  frames/s (171 s), so the 220 s original export is about 30 min. The export is a draft, not a master.
- **Editor changes come back through `independent_build.py import`** (`scripts/backends/fablecut_import.py`). It reads
  the project FableCut saved (the live `project.json` of the active project; a missing project index refuses) against the
  exact staged plan, and writes a canonical revision plus `<out>.import.json` (changes and `production_model.diff`).
  Mapped: clip start, trim and duration (trims on the media's own frame grid, `out` kept equal to in + duration),
  title text, position, size, colour and timing, and SFX start and gain. Everything else refuses the whole import with
  the element named: an added or removed clip, a key the editor added (transition, keyframe, volume, effect), music,
  media, markers, an off-grid time, or a `--production` other than the one the project was built from. The input is
  never modified. This is a one-way import of editor edits, not live synchronisation. Status: synthetic-tested and
  exercised on the 220 s fixture: a title edited and saved through FableCut, restarted and reopened, came back as
  exactly the independently written canonical revision; the MLT master from the originals then differed from the
  baseline master only inside that title's window (1–4 s), with identical audio.
- **Status uses fixed words.** A staged build is `synthetic-tested`, an output that passes the check is
  `render-validated`, and a proxy export that passes it is `draft-validated` (`"master": false` in the record and its
  pointer). Neither is native-tested, production-proven or director-approved. Keep keyframed video, other
  transitions and other title moves on a creative route such as web_render or an overlay that keeps its
  `editable_source`.

The generators used by both adapters are `tools/independence/fablecut_project.py` and `kdenlive_project.py` (with
`kdenlive_readback.py`).
