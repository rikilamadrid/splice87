# Backends: the production model and capability contract

SPLICE87 describes a film once, in an application-independent **production**, and decides per element which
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

### One status vocabulary in every record

The words are defined once, in `scripts/backends/__init__.py` (`TECHNICAL_STATUS`; `director-approved` is a separate
axis, never a technical word). `backend_plan.py`, `build_receipt.py`, `independent_build.py` and the adapters all import
that definition; an unknown word is rejected (`StatusError`, a manifest problem, a refused choice file, an argparse
error), never guessed.

| Record | Field | How it is set |
|---|---|---|
| Capability record (each op, `native_editing` and `rendering` entry, and the manifest overall) | `status` (the shipped manifests spell the per-capability word `validation`; both are read, and two that disagree are an error) | evidence in the manifest; `normalize_capabilities()` gives every record an explicit `status` |
| Backend selection (`editing/backend.json`) | `status`, `status_basis: "manifest"` | what the selected backend's capability record supports when `select` ran; history entries keep theirs |
| Plan output (`plan --json`) | `primary.status`, `elements[].status` | the capability record that resolved each element. The old field name `validation` stays in `plan --json` as a deprecated alias of `status` for one release |
| Build receipt (`splice87.build-receipt/2`) | `status`, `status_basis` | what the caller's evidence supports (`--status`, default none asserted = `researched`), capped at the backend's manifest status (`--status production-proven` on a `render-validated` backend records `render-validated`; a backend with no manifest records `researched`); a run that did not succeed is capped at `implemented` |
| Independent build result and pointer | `status`, `status_basis: "run-evidence"`, `outcome` | the weakest of what the run proved and the backend's manifest status. `outcome` keeps the old labels (`synthetic-tested`, `draft-validated`, `render-validated`, `failed`); a proxy draft is `synthetic-tested`, a failed run `implemented` |
| Premiere adapter build | `status` | the adapter cannot tell a real application from a simulated connector, so it claims `fake-connector-tested` unless the caller passes `evidence="native-tested"` for a real, leased run; capped by the manifest and by failure |

Records written before the vocabulary load at the lowest status, `researched`, with `status_basis: "legacy-default"`
and are never upgraded; `draft-validated` loads as `synthetic-tested` and `failed` as `implemented`
(`legacy-alias`). A status can only be lowered by a cap, never raised by a reader.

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
- **kdenlive-mlt**: the headless `melt` render is render-validated. Tested on Kdenlive 26.08.3 with its bundled
  MLT 7.43.0 (the minimum recorded in `kdenlive-mlt.json`): a generated project opens, plays, saves and reopens without
  crashing (one synthetic fixture, #115), but a GUI save hides camera sound on video tracks and rewrites the dissolve,
  so treat the project as a render recipe and rebuild instead of saving from the GUI. Projects written before the
  track mixer filters were disabled, or any project whose audio track balance is moved, crash Kdenlive 26.08.3 in
  `mlt_frame_get_audio`. That is recorded as a GUI caveat on MLT 7.43.0 (keep track balance centred), shown as a NOTE
  by `doctor --deep`; `independent_build.py check --project` asks for a rebuild of a project written before 1.32.
  Kdenlive 25.12.2 (MLT 7.37.0) could not open the project on macOS. The duck was never confirmed audible.
- **web-render**, **kit-swift**, **ffmpeg-composite**: engines. They produce rendered overlays or baked joins and
  stems, editable only through retained sources. A whole-film ffmpeg composite is not built.
- **resolve-import**: researched only. Free-edition scripting has been unavailable since Resolve 21.1, so it is a
  manual import target: a person imports the FCP7 XML by hand. It is never driven and cannot be selected.

## Licences and provenance (`LICENSES/registry.json`, `scripts/licences.py`)

One machine-readable registry records every third-party engine, tool, data set, font and asset the skill can use:
licence, how well that licence is known (`licence_status`), where it came from, how it is distributed and what the
claim rests on (`evidence`). SPLICE87 bundles no engine and no third-party media; the only bundled third-party files
are the two OFL font families under `docs/branding/fonts/` and the style records adapted from Lemo-Opuscar.

| `licence_status` | Meaning |
|---|---|
| `verified` | the upstream licence or agreement was read; `evidence` says how and when |
| `documented` | the repository states it (a manifest, a notice file, a script constant); the upstream terms were not re-read |
| `unverified` | no licence fact is recorded and none is invented; the entry says what is and is not known |

```sh
python3 scripts/licences.py check        # exit 1 when a backend, a backend dependency or a shipped asset has no entry
python3 scripts/licences.py unverified   # the gaps, in plain words
python3 scripts/licences.py assets --production EDIT.json [--backend ID]   # what a build would record
```

`check` also refuses to bundle anything it cannot vouch for: an entry with `distribution: bundled` needs a
`verified` or `documented` licence whose SPDX identifiers (`spdx`) are all on the redistributable list (MIT, Apache-2.0,
BSD-2/3-Clause, ISC, 0BSD, Zlib, BSL-1.0, Unlicense, OFL-1.1, CC0-1.0, public domain, CC-BY with its `attribution`
recorded). An asset the skill ships must have a `bundled` entry. Kdenlive is recorded as GPL
per file (REUSE: GPL-2.0-only, GPL-3.0-only, GPL-3.0-or-later) and MLT as LGPL-2.1-or-later with some GPL modules (the
upstream licence folders and headers, read 2026-12-07); neither is bundled or linked.

`distribution` records what SPLICE87 ships or how it obtains a dependency. A verified licence can describe an
external prerequisite, including Adobe's applications and Apple's macOS frameworks and SDK. The published agreements
identify the terms for those products. The installed release and applicable agreement govern each installation.
The licence for upstream llama.cpp covers its code. The upstream Whisper large-v3-turbo and Silero VAD v5.1.2 ggml
releases have their own entries. User-selected VLM servers and weights, local transcription or VAD files of
unknown origin, and system fonts still need the exact release and its source to identify the applicable licence.

OpenStreetMap's database is covered by ODbL 1.0 and stays outside the bundle. Public map outputs require attribution.
Public use of a derivative database or an output made from it also invokes share-alike and access obligations.
Consult the OSM Foundation's film and video attribution guidance and check the terms of any third-party tiles.
[ODbL 1.0 §§4.2–4.6](https://opendatacommons.org/licenses/odbl/1-0/)
· [OSM Foundation attribution guidance](https://osmfoundation.org/wiki/Licence/Attribution_Guidelines#TV,_film,_or_video_productions).

`check` fails when: a backend manifest has no entry for what it uses, or one of its `dependencies` is not covered; a
file under `bundled_roots` (or any font, image, audio or video file anywhere) is covered by no entry, or by two; an
`unverified` entry states a licence instead of saying so; a bundled font lacks its licence file. Adding a backend or a
bundled asset therefore means adding its entry in the same change.

Per production, a build receipt carries a `provenance` block (`splice87.provenance/1`): the engines used with their
registry licences, every media asset the built scope uses with `source`, `licence` and `provenance_class` exactly as the
production's own `media[].provenance` recorded them (`unverified` and the missing keys listed when it did not say),
the title fonts (bundled or system), and the registry digest. `independent_build.py build` writes it into the result
record and the stage receipt; the Premiere adapter writes it into its build result and receipt. A build warns about
unverified assets; `--require-provenance` refuses before anything is written (and before a first-build backend choice
is recorded). Only the director can supply an asset's licence: the skill never fills one in.

User-supplied analysis models follow the system-font policy: they are recorded per production, never verified. When
transcription (`transcribe.py`, `song_manifest.py transcribe --project`) runs a whisper/ggml model, or `vlm_client.py`
gets an answer from a local VLM server, the production's `.film-editor/model_provenance.json` (`model_provenance.py`)
records the model's file name, size and SHA-256, or the endpoint's `scheme://host:port` and the model id the server
reported (never credentials, a path or a query). The source and licence are what the director declared (a sidecar
`<model file>.provenance.json` with `source` and `licence`, or `model_provenance.py declare`), otherwise
`user-supplied, unverified`. With the production root (`independent_build.py --project`, the Premiere adapter,
`licences.py assets --project`) the provenance block lists them under `models`, under the registry entries
`whisper-models` and `local-vlm-server`. A recorded but unverified model only warns, like a system font. A
transcript whose model has no record is an unrecorded use: it warns, and `--require-provenance` refuses it, as it
refuses an asset with no recorded source. Drafts built without the flag are not affected. `transcribe.py` records
its model on every run, cached or not. For transcripts made before recording existed, `model_provenance.py declare
--project ROOT --model PATH` (or `--file NAME --sha256 HEX` when the file is gone) creates the entry. A ledger that
cannot be read is reported as such; the rest of the provenance block is kept.

## Production safety (`safety` in each manifest, `scripts/backends/safety.py`)

Every manifest carries a `safety` block that says what protects a production built through that backend. Four parts,
each with its own `status` (same vocabulary, never above the manifest's overall status) and `evidence`:

| Part | Declares |
|---|---|
| `lease` | `project` (needs the project lease, `.film-editor/lease.json`), `application` (`null` or `"premiere"`), `recovery: "zombie-aware"`, `enforced_by`, `note` |
| `checkpoint` | `kind`: `native-journal` (Premiere's operation journal), `project-file` (the one structured project file, FableCut and MLT) or `none` |
| `readback` | how the result is read back and compared (`production_model.readback` for the editors) |
| `retention` | `keeps`, a subset of `project-file`, `journal`, `editable-sources`, `receipts`: what cleanup and archiving must not remove |

Premiere uses the existing application leases (the machine-wide Premiere lease plus the project lease). FableCut and
Kdenlive/MLT use project-only leases. The engines declare the project lease and a checkpoint; `resolve-import` declares
none and is `researched`. A manifest with no valid `safety` block fails validation and its backend cannot build.

There is no second lease system. `backends.safety.hold(manifest, project)` takes the project lease for the length of an
independent build. It passes the same gates as `session.py claim` (`session.claim_gates`, called by both: an authorised
environment, no other session open in the project, no uncleared handoff leftovers; `--outstanding-cleared` is
`hold(outstanding_cleared=True)` and the clearing is logged by `session.claim_aftermath`), then `session.claim_one`. It
releases only what it took, and only when no other build of the same session is still using the lease: each hold
registers a nonce in `.film-editor/lease.holds/` and the last one to leave releases (a registration whose process is
gone is ignored and pruned). The folder's `.lock` file is never unlinked (a lock file that comes and goes lets two holds
lock two different inodes), and a holder checks after `flock` that it locked the file now at that path. The `took` marker records that a hold took
the lease: a hold that finds the lease already its own with no live build registered discards a stale marker, and every
`claim_one` clears it (a claim is a new owner), so a build that died cannot make a later build release the operator's
lease. Cleanup treats a live registration as a blocker (`lease_blockers`). The project path is resolved first, so a link or relative path names one lease. A live holder, or native
operations in flight that nobody has confirmed, refuse it; a stale or zombie holder goes through the same recovery path
as `session.py recover` (#69, #89). An application lease is verified, never claimed. Without a harness session no lease
can be owned, so nothing is written: a free lease passes (reported `checked-only`) and a held one refuses. `plan`
prints a `leases:` line and the weakest production-safety status among the backends it uses.

Retention is `researched` for every backend: the manifest says what must be kept, but no retention code reads it yet.
Retention code should call `backends.safety.retention_keeps(root)` (the recorded backend, or the one implied by
existing Premiere work) and honour `keeps`.

Tests never take a real lease (#70). Under test, `splice_home` isolates to a temporary home, and
`splice_home.refuse_real_state(path)` (called by `session.py` and `adobe_common.py` before any lease or index write)
raises if a write targets the real home (arming an AME lease checks it before creating anything). Being under test exports
`SPLICE87_TEST_ISOLATION=1` whether or not `FILM_EDITOR_HOME` is set, so child processes of a test are guarded too. The
comparison folds case on macOS and compares device and inode of the nearest existing ancestor, so `~/.Splice87/...`
cannot slip through. An inherited `SPLICE87_ALLOW_REAL_HOME=1` is ignored under unittest; the opt-out for a native run
needs `SPLICE87_NATIVE=1` as well.
`tests/test_backend_safety.py` also lints lease-touching test modules for the isolation guard.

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
executable (Kdenlive's bundled `melt` is). A dependency's `versions` record turns the detected version into a warning in
`discover --versions` and `doctor --deep` when it is below `minimum` or listed in `known_bad` (a version that breaks the
generated project or its render), and into a NOTE when it has a scoped `caveats` entry (a limit of a working version). `doctor --deep` also asks which Adobe apps run (`pgrep`), walks the process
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
Absent tool-call and render-pass counts stay `null` with reasons. The
[Benchmark 001 decision record](../docs/independence/benchmark-001-scoring.md#measurement-gaps) traces the historical
estimates and the evidence used for the hybrid route.

## Independent adapters (`scripts/independent_build.py`)

FableCut and Kdenlive/MLT build a canonical production directly. Each project is written as one structured file, with no
per-clip calls.

The recorded backend (`editing/backend.json`) is the production's editor. The record also lists the `renderers` that
may build the same production without a change of backend: for FableCut, `kdenlive-mlt`, so the hybrid flow below
(edit in FableCut, master from Kdenlive/MLT) needs no `--change-backend`. A renderer must be rendering (`build
--render`, `check --render`): an MLT build with no render would be a second editable project, which is a migration and
is refused. A renderer is never recorded as the production's backend, and the record is not rewritten. Kdenlive/MLT as
the recorded backend has no renderers; Premiere productions (recorded, or implied by a `.prproj` or native build
journal) have none. The record is written only after the stage succeeded, so a failed first build leaves the
production unrecorded. A render of someone else's editor (`kdenlive-mlt` with `--render`) on a production with no record
writes nothing: the editor is only ever recorded by an editing build or by `backend_plan.py select`, so an MLT master
rendered first does not stop FableCut from editing the production afterwards. The adapters' direct `build()` applies the
same rule (including the implied Premiere choice): `kdenlive_mlt.build()` on a FableCut production is refused unless
it is called with `rendering=True`.

Which route for which job (the hybrid workflow validated on a 220 s real-media film):

| Job | Route | Why |
|---|---|---|
| An existing production, or the director works in Premiere | Premiere (default) | nothing migrates silently; a change of backend needs a recorded reason |
| Editable timeline for creative work and director review | FableCut, with `--proxies` for camera footage | editable project that survives save and reopen; drafts from proxies ran about 5× faster than from originals on the same section |
| The master | Kdenlive/MLT `--render` from the original media | original quality and fast (220 s in about 133 s); refuses proxies |
| Edits made in FableCut | `independent_build.py import`, then rebuild the MLT master | one-way, mapped fields only; anything else refuses |
| Sophisticated graphics, animation and sound | Creative Lab engines, brought in as rendered overlays with their `editable_source` | both backends composite them; never counted as native |

Setting up: Kdenlive (free) provides `melt`; SPLICE87 finds it in a standard Kdenlive installation. FableCut is a
free MIT browser editor: clone https://github.com/ronak-create/FableCut (1.23.1 is the tested version; no `npm install`
needed), set `SPLICE87_FABLECUT_DIR` to the checkout, and have `node` on the path. `backend_plan.py discover` says what
is ready.

Known limits of the independent route (as of 1.19):
- Editor changes come back one way, by `import`; there is no live synchronisation, and unmapped edits refuse.
- Source boundaries are conformed from the decoded stream, not trusted from frame arithmetic (below). The MLT route
  alone, on the disposable VFR fixture, leaked one picture from the adjacent shot at the end of a clip while its
  structural render check passed. The conform removes that leak on synthetic media. It is `synthetic-tested` and
  `render-validated` on generated files only; nothing about real camera files, editing lists beyond ffmpeg's reading of
  them, or a listening review is claimed. Retimed ranges, 10-bit-or-higher intermediates and FableCut are the stated limits.
- The final loudness step is one static gain (`build --render --master`, below). Balance is not mastered: music masking
  speech, abrupt jumps or one hot event are reported as advice and fixed in the production (music and SFX `gain_db`,
  fades, ducks), then rebuilt. MLT has no per-clip gain for camera sound yet, and voice masking is measured only with
  stems (`audio_qa.py --stems`).
- Kdenlive is a render route: the generated `.kdenlive` opens and plays in Kdenlive 26.08.3, but hand editing is not
  verified and a GUI save drops camera sound on video tracks (#115). MLT skips markers (recorded as skipped).
- FableCut exports from original camera media are slow (3.5 fps measured); use `--proxies` for drafts and MLT for the
  master. A missing font is substituted (`check` warns).

Commands:

    independent_build.py check --production P.json --sources DIR [--backend B] [--variant V]
    independent_build.py build --production P.json --sources DIR --project PROJ --artifacts DIR [--render] ...
    independent_build.py build ... [--conform auto|off] [--conform-spec SPEC.json]
    independent_build.py build ... --backend kdenlive-mlt --render --master [--destination youtube|reel|square|none]
                               [--target LUFS] [--tp dBTP] [--short-term-max LUFS] [--limiter] [--bitrate 192k]

- **Backend choice is explicit.** Pass `--backend`, or record the choice with `backend_plan.py select`. A build that
  disagrees with the recorded choice is refused. Changing it requires `select ID --change-backend "reason"`. The first
  explicit build records its backend (through `select`), so the next build with another one is a refused change, not a
  silent one. A production that already has Premiere work (a `.prproj` or a native build journal) and no recorded
  choice counts as Premiere's: `select`, `plan` and this command refuse to move it without a reason.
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
- **Source conform (`scripts/source_conform.py`, on by default for every video clip).** A backend that trims by
  frame number over frame rate can pick the wrong picture when the source has a non-zero stream start, an audio stream
  that starts apart from the picture, a variable cadence or a rate unlike the timeline. The conform reads the decoded
  picture timestamps (`analyze_footage.py picture_table`, the same evidence as `source-window`) and decides:
  1. Source time 0 is the first presented picture; audio is placed against that origin, so audio that starts earlier or
     later than the picture is measured, never assumed.
  2. The unit is the picture displayed at an instant (last timestamp at or before it). A trim within the tolerance of a
     picture is that picture. The tolerance is one video-timebase tick, never more than a quarter of the shortest picture
     interval or of a timeline slot, and a source whose timebase cannot represent half a picture interval (for example a
     video timescale of 30 at 30 fps) is refused with a remux hint instead of being guessed at. A trim between
     pictures is ambiguous and the build is refused with both neighbours and the millisecond distances. `--conform-spec` can record the explicit choice `between_frames: display`.
  3. A range whose first or last picture lies outside a `confirmed_shot` is refused unless the spec records
     `allow_cross_shot: true` with a `reason` (the v1.21.0 intentional cross-shot mechanism, kept verbatim in the evidence).
  4. Retimed ranges (`speed`, `reverse`, `freeze`, remap, hold) are refused with the reason and alternatives, not approximated.
  5. VFR and mixed-rate sources map slot by slot (timeline slot k shows the picture displayed at in + k/rate); repeated
     and skipped source pictures are counted in the evidence.
  Picture times come from the demuxer's packet timestamps when they are valid and the earliest packet in presentation
  order is a keyframe (no decode, so a long 4K file costs seconds) and from the decoder otherwise (an open-GOP HEVC or
  H.264 stream copy-cut into MPEG-TS keeps leading pictures in its packets that the decoder never presents); the table is cached by file identity and handed to the conform subprocess, so a
  build probes and hashes each source once. The nominal rate is measured over the whole span (a 1 ms Matroska timebase
  does not make 29.97 fps look like 30.3). A clip whose source is already constant-rate at the timeline rate with zero origins
  passes through unchanged. Any other clip is rendered as an all-intra constant-rate segment (video re-encoded at CRF 8,
  audio PCM, bit depth and chroma kept: 8-bit and 10-bit 4:2:0, 4:2:2 and 4:4:4; any other pixel format is refused with its
  name) holding exactly the
  intended pictures and `frames x sample rate / rate` audio samples with both streams starting at zero. The segment is
  checked against the source (picture by picture including the pictures just outside the range, sample count, timestamps)
  before use. The canonical production is not
  edited: the build reads a derived production in the artifacts folder that swaps only those clips' media, links (or, across
  devices, copies) only the media it still reads, and keeps the original digests. Evidence goes to `<name>.conform.json`. `check` lists the plan and refusals without writing.
  `--conform off` skips all of this and records `{"mode": "off"}`; drafts from `--proxies` are not conformed. With it
  there is no readback either, and `intent.py`'s receipt note says so plainly (the boundary pictures and sound were not
  checked) rather than describing the receipt as successful or verified.
  After `--render`, the export is read back (`<name>.conform-verify.json`). The export must be constant at the timeline
  rate. For the first and last picture of every clip (inward past titles, overlays and transitions, with the offset
  recorded) the source picture is put through the clip's own fit (contain or cover to the export size) and reduced to a
  32x18 RGB signature with each picture's channel means removed (so a brightness or colour shift is not a different
  picture). Each boundary gets one of three outcomes. `verified`: the intended picture is clearly the nearest. `failed`: another
  picture of the range's surroundings matches within tolerance, or, for a plain clip whose fit is modelled, nothing in the
  source resembles the export picture at all (wrong material, another shot, a black frame, an undeclared reframe).
  `unverified`: a look-alike neighbour cannot be told apart (`indistinguishable_neighbours`, so a one-picture slip cannot
  be excluded), the clip declares an effect, grade, blend, opacity, crop, scale, offset, rotation or other transform the signature does not
  model (a poor match then proves nothing; neutral values such as scale 1, opacity 100 %, rotation 0, offset or crop 0
  declare nothing), or a title, overlay or transition covers every picture of it. Camera-sound clips must correlate with the
  source audio envelope within the stated tolerance (default one timeline frame; `source_conform.py verify
  --audio-tolerance-ms`, 1 ms resolution); windows that are too quiet or mixed with music or SFX are `unverified`.
  A `failed` boundary or an audio offset beyond tolerance fails the build: exit 1, outcome `failed` (status `implemented`; the render receipt is restamped `implemented`), `render.ok` false
  (so `intent.py` no longer reads the render as successful) and `--master` is not run. Unverified boundaries do not fail
  the build, but `render.conform_check` lists them (`unverified_count`, per-clip statuses) and the outcome and status are
  `synthetic-tested` instead of `render-validated` until nothing is unverified; `intent.py`'s receipt note names the
  unverified count instead of calling such a render successful. Measured on generated media through the
  real MLT 7.43 render: the raw route's last picture of a VFR clip was the next shot's first picture; the conformed route
  delivered exactly the intended pictures (one-for-one against the fixture's own picture numbers), a 0 ms audio lag at 1 ms
  resolution, and AAC audio running about 18 ms beyond the picture. Status `synthetic-tested` and `render-validated` on
  synthetic files only (`tests/test_source_conform.py`). Stand-alone: `source_conform.py range|analyze|verify`.
- **Each step is a measured process.** Staging and rendering each run under `build_receipt.run`, and the render waits on
  the shared gate (free memory and no competing render process). If the process list cannot be read on two consecutive
  polls (a sandbox that refuses `ps`), the gate fails closed at once with outcome `sweep_unavailable` and the reason in
  the receipt instead of waiting out its 600 s timeout, and the render does not start. `build_receipt.py run` exits 69
  for that outcome (75 for a gate timeout, 127 only when the command itself cannot start). The result, `ARTIFACTS/<name>-<time>/<name>.result.json`, records negotiation, staging readback,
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
- **Status uses fixed words.** `status` is always a word of the one vocabulary above. A staged build is
  `synthetic-tested`, an output that passes the check is `render-validated`, and a proxy export that passes it stays
  `synthetic-tested` with `outcome: "draft-validated"` and `"master": false` in the record and its pointer.
  Neither is native-tested, production-proven or director-approved. Keep keyframed video, other
  transitions and other title moves on a creative route such as web_render or an overlay that keeps its
  `editable_source`.

The generators used by both adapters are `tools/independence/fablecut_project.py` and `kdenlive_project.py` (with
`kdenlive_readback.py`).
