# Integrations

SPLICE87 installs none of these and grants no permissions. Each one is something you install, license and permit yourself.

## Adobe Premiere Pro and prmcp

| | |
|---|---|
| Purpose | Native timeline editing: sequences, clips, trims, speed, keyframes and easing, transitions, effects, captions, markers, frame export, exports |
| Required | For any Premiere work; not for analysis, planning or export QA |
| Platforms | macOS **tested**; Windows untested |
| Install | Premiere from Adobe. [prmcp](https://github.com/zahediamrei/prmcp) per its README (Node.js server plus a signed CEP panel). Then `session.py connector` and `session.py link` ([Getting started](getting-started.md#3-connect-premiere-pro)) |
| Permissions | Premiere loads the panel; your agent asks you to approve the MCP server; the project's deny list blocks ten tools |
| Privacy | The connector is local (WebSocket on `localhost:8095`). Whatever it returns to the agent goes to your agent's model provider. That includes rendered frames if `export_frame` is asked to return an image, which the skill avoids by default |
| Status | **Tested** on Premiere 26.3. Per-technique status: [`capability-matrix.md`](../references/capability-matrix.md) |
| Limits | Premiere's Legacy and Essential Graphics title text can't be scripted (use `.mogrt` templates, `add_text` or the Swift renderer). `undo` is unreliable for scripted edits, so the skill uses checkpoints. Only one server can hold the panel's port, so one session edits at a time |

prmcp is MIT-licensed, by zahediamrei, based on antipaster/Adobe-Premiere-Pro-MCP. It is not bundled or modified here. Some users harden their connector install further, for example by removing tools server-side. The skill's deny list does not depend on that.

## Natural Earth (geography for maps)

| | |
|---|---|
| Purpose | Country, coastline, lake, river and populated-place vectors and shaded-relief rasters for `motion_kit.py` maps |
| Required | Only for map components |
| Platforms | Any (data files) |
| Install | `python3 scripts/geodata.py fetch` (SHA-256 pinned downloads into `FILM_EDITOR_HOME/geodata`; about 110 MB with rasters) |
| Licence | Public domain (naturalearthdata.com); no attribution required, recorded in each graphic's manifest |
| Status | **Tested** (1:110m, 1:50m vectors; 1:50m relief rasters) |
| Limits | 1:50m is coarse below city scale: for a city route use a lawful historical or own plan image with the route declared symbolic. OSM tile servers are never used for rendering (their policy forbids bulk use) |

## ffmpeg and ffprobe

| | |
|---|---|
| Purpose | Probing and measuring media: catalogue, frames and contact sheets, loudness and spectral measurement, music analysis, export QA |
| Required | Yes, for every analysis and QA script |
| Platforms | macOS and Linux **tested** |
| Install | `brew install ffmpeg` (macOS), your package manager on Linux |
| Permissions | Read access to the media folders you name |
| Privacy | Local only. Outputs, such as downscaled JPEGs and JSON, stay on disk unless the agent reads them (see [Privacy](privacy.md)) |
| Status | **Tested** |
| Limits | A script that needs ffmpeg and can't find it stops with `missing dependency` and does nothing else |

## Swift (macOS)

| | |
|---|---|
| Purpose | `motion_render.swift` renders titles and graphics from an editable JSON spec to PNG sequences and ProRes 4444 with straight alpha. `ocr_frames.swift` detects on-frame text with Apple's Vision framework. `vision_dense.swift` gives timed person and face boxes (Vision) for reframing and subject checks; `sound_events.swift` gives a sound-event timeline (SoundAnalysis: cheering, applause, laughter, ...) for finding moments. All on-device |
| Required | Optional; needed for rendered motion graphics |
| Platforms | macOS only |
| Install | Xcode command-line tools (`xcode-select --install`) |
| Permissions | None beyond file access |
| Privacy | Local only |
| Status | **Tested**: renders verified frame-accurate in Premiere 26.3; the detectors used in two personal productions. Not available on Linux: the scripts that call them accept precomputed JSON instead |
| Limits | Missing fonts fall back silently in CoreText; the renderer prints a warning |

## Local vision-language model (llama.cpp)

| | |
|---|---|
| Purpose | Attribute questions on face crops (child or adult, age band, glasses) for per-window subject verdicts, and focused per-frame questions (looking direction, an object held up) for eyelines, cutaways and event checks (`scripts/vlm_client.py`) |
| Required | Optional. Everything else works without it |
| Platforms | Any platform llama.cpp supports; validated on macOS (Apple silicon) |
| Install | You install llama.cpp (for example `brew install llama.cpp`) and download a vision GGUF with its mmproj file (validated: Qwen2.5-VL-7B Q4_K_M, about 5 GB) into `~/.splice87/models`. Run `llama-server` bound to 127.0.0.1. Weights are never bundled |
| Permissions | None beyond file access; the server listens on loopback only |
| Privacy | Local only: frames and crops go to a process on this machine. Answers refer to people by role, never by name |
| Status | **Tested** in two personal productions, sharing one server. Identity recognition by the model is **unreliable** and not offered; attributes are |
| Limits | About 27 s per multi-frame item on a laptop. A shared server belongs to whoever started it: the client waits for idle slots, waits while it is down, and never stops it |

## yt-dlp (YouTube archive and acquisition)

| | |
|---|---|
| Purpose | Metadata discovery of a channel, playlist or video (`scripts/yt_archive.py`) and authorised acquisition of the best streams without re-encoding (`scripts/yt_acquire.py fetch`) |
| Required | Optional. Without it: the Data API backend for metadata, `--from-json` for saved metadata, and `yt_acquire.py import` for files you already have |
| Platforms | macOS **tested**; Linux by design (CI uses a fake executable) |
| Install | You install it: `brew install yt-dlp` or `python3 -m pip install --user yt-dlp`. YouTube extraction also needs a JavaScript runtime that yt-dlp supports (for example `brew install deno`). Point `FILM_EDITOR_YTDLP` at a specific binary if needed |
| Licence | yt-dlp is released under the Unlicense (public domain). It is not bundled or modified here |
| Permissions | Network access to YouTube; write access to the project's `00 - Source/` and `FILM_EDITOR_HOME/archives/` |
| Privacy | Always run with `--ignore-config` and `--no-cookies-from-browser`: no browser cookies, no user config. Downloads go only to your project; provenance records the tool version |
| Status | **Tested**: 2026.08.19 on macOS, discovery and a 1080p acquisition of an openly licensed film |
| Limits | Refuses DRM, private, members-only and sign-in-only videos (use a Studio or Takeout download). YouTube can rate-limit or ask for sign-in: the tool stops and says so |

## YouTube Data API v3

| | |
|---|---|
| Purpose | Discovery without yt-dlp: uploads playlist, dates, durations, captions flag, licence, definition |
| Required | Optional |
| Install | Create an API key in Google Cloud Console; set `FILM_EDITOR_YOUTUBE_API_KEY` (or `YOUTUBE_API_KEY`), or put `{"api_key": "…"}` in `FILM_EDITOR_HOME/youtube.json` with mode 600 |
| Privacy | The key is redacted from every message and log, never written to archives |
| Status | **Tested against a mock server** (pagination, errors, redaction); not exercised against Google in this release |
| Limits | No stream formats, so no `fetch` from it; `/c/` custom URLs cannot be resolved (use the @handle) |

## Apple Photos (PhotoKit, optional osxphotos)

One subsystem: every Photos operation goes through the PhotoKit helper `scripts/photos_kit.swift` (`status`, `index`, `hash`, `export`; compiled once into the data folder) and `scripts/photos_lib.py`, which share one private index. Entry points: `photos_import.py` (a bounded selection, osxphotos), `photos_verify.py` (byte identity) and `media_catalog.py` (a large library catalogued and fetched on demand).

| | |
|---|---|
| Purpose | Bring a production's footage and photos out of a Photos library by date window, album and optional keyword (`scripts/photos_import.py`): `inspect` reports counts, the photo/video split, total size and how many originals are iCloud-only, without downloading; `import` exports unedited originals of exactly that selection into the project, downloading iCloud-only originals through Photos; `verify` re-hashes them. `scripts/photos_verify.py` (PhotoKit through `scripts/photos_kit.swift`, no osxphotos) indexes the library, matches local originals by name and size, and verifies them byte for byte by streaming each original into SHA-256 without writing a file; the result is `photos-verified` evidence (another copy on the same account, not an independent backup) |
| Required | Optional. Without it, copy files out of Photos yourself (File → Export Unmodified Original) and analyse that folder |
| Platforms | macOS only |
| Install | You install it: `uv tool install osxphotos` or `python3 -m pip install --user osxphotos`. Point `FILM_EDITOR_OSXPHOTOS` at a specific binary if needed. The script never installs it |
| Licence | osxphotos is MIT-licensed, by Rhet Turnbull. It is not bundled or modified here |
| Permissions | macOS asks you to allow your terminal to access Photos (and, for iCloud downloads, to control Photos). Write access to the project's `00 - Source/photos/` and `.film-editor/ingest/` |
| Privacy | Local, except that iCloud-only originals are downloaded by Photos from your own iCloud library. The manifest records identifiers, filenames, capture dates, sizes, hashes and cloud status; people, places and descriptions stay in the JSON sidecars inside the project. Nothing goes into this repository |
| Status | **Tested with a mocked osxphotos** (`tests/test_photos.py`) and a fake PhotoKit tool (`tests/test_photos_verify.py`; the Swift tool is compiled in tests, never run against a library). The command sequence it automates (query, then export with `--skip-edited --download-missing --use-photokit`, size check against the library, SHA-256, read-only) was used by hand in a personal production with osxphotos 0.78.1 |
| Limits | A date window or an album is required: the whole library is never selected. `--to-date` is exclusive. iCloud downloads are slow (in one production, about 60 assets and 1.6 GB took about 7 minutes) and need Photos running and signed in. Byte identity is checked against the library's `original_filesize`; Live Photo video and RAW companions have no library size, so they are hashed but marked unverified. Burst frames other than the key photo are not exported with `--download-missing`. `photos_verify.py` reads file sizes through an undocumented PhotoKit key (unknown sizes cannot be verified), never requests authorization, downloads iCloud-only originals into the Photos library while verifying (it stops at a free-space floor), and is incomplete under limited access |

## Media catalogue and on-demand iCloud originals (`media_catalog.py`)

| | |
|---|---|
| Purpose | Catalogue a large or growing Photos library (or folder) in one private SQLite file with stable ids and change detection; triage from Photos' own previews; fetch only selected originals as read-only managed copies (`references/media-sources.md`) |
| Required | Optional. Photos discovery needs macOS with `swiftc` (Xcode Command Line Tools); osxphotos adds people, albums, keywords, places and Photos' sound labels when installed. The folder source needs nothing |
| Permissions | Photos access for the app running the agent (never requested by the tool); Full Disk Access only for the osxphotos enrichment |
| Privacy | The catalogue, index, posters, sheets and transcripts are private (`<project>/.film-editor/` or the data folder; refused inside this repository). iCloud-only originals are downloaded by Photos from your own library, only for the selection |
| Status | **Tested with a fake PhotoKit helper and a fake osxphotos** (`tests/test_media_intelligence.py`); the Swift helper is compiled in tests and only asked for refusals. The production that validated the workflow used osxphotos for discovery and export; the unified `photos_kit` index and export path has not yet run against a real library |
| Limits | Index dates use this Mac's time zone unless osxphotos enriches them; deleted assets are not detected; moving the library changes ids. Fetch stops at a free-space floor (exit 4), records iCloud failures for retry and never marks anything missing |

## whisper.cpp (local transcription)

| | |
|---|---|
| Purpose | Timestamped multilingual transcription of catalogued videos with confidence and flags (`scripts/transcribe.py`), and lyric matching for song identification (`scripts/song_manifest.py`). Both use one discovery (`scripts/whisper_local.py`) |
| Required | Optional |
| Install | You install it: `brew install whisper-cpp` (MIT) and download a ggml model into the data folder's `models/` (default `ggml-large-v3-turbo.bin`). `FILM_EDITOR_WHISPER_MODEL` and `FILM_EDITOR_WHISPER_CLI` point elsewhere |
| Privacy | Audio is extracted to a temporary file, transcribed locally and deleted; transcripts stay in `<project>/.film-editor/transcripts/` and the catalogue |
| Status | **Tested with a fake `whisper-cli`**; validated on real speech in one private production. No model is run in CI |
| Limits | Accuracy drops on mixed-language and children's speech, distance and wind; low-confidence lines are flagged `uncertain`, never cleaned up |

## In development

These are being built during a long-form documentary production and are planned for the next minor release. They are **not available in this release**; see the [Roadmap](roadmap.md).

| Integration | Intended purpose | Planned shape |
|---|---|---|
| Dialogue search over transcripts | Find a phrase, a name or laughter across transcripts and jump to the timecode | `media_catalog.py query` on `segments` works today; a dedicated tool is not built |

## Adobe creative departments (Phase 3 candidate)

[Capability discovery](adobe-capabilities.md) records installed versions and supported interfaces. Bounded AE and Photoshop recipes use a local AppleScript bridge; there is no new resident connector and no changes to the Premiere connector. [Creative routing](../references/adobe-routing.md) explains when to use each department. [Operational evidence](adobe-validation.md) distinguishes offline packages from native files and rendered output.

Photoshop's synthetic layered cover was saved and reopened in Photoshop 28. Three designed After Effects recipes (mask-reveal lower third, staggered type, depth parallax) and an editorial Photoshop photo cover are verified natively; Premiere interoperability and Media Encoder delivery are still being validated. The [delivery journal](../references/adobe-delivery.md) tracks externally submitted jobs and independently verifies outputs; automatic AME queue management remains unavailable. Premiere 26 versus AE/AME 27 prevents assuming Dynamic Link compatibility. No application preference, plugin installation or global skill installation is performed by these tools.
