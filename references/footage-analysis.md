# Footage and music analysis

Load this for stage 2 (ingestion and technical analysis), stage 3 (visual review and shot catalogue) and stage 5 (music analysis).

## Ground rules

- **Measurements inform; they never decide.** No clip is rejected, hidden or deleted because of a number. A soft, shaky or dark shot may be the most honest moment in the film. Flag it, explain the measurement, and let story value and the director decide.
- **Local only.** The scripts read the footage through ffprobe/ffmpeg and write only to `<project root>/.film-editor/`. `analyze_footage.py` refuses a cache inside the footage folder; keep every script's output dir under `.film-editor/`. It stops if free space is below `--min-free-gb` (default 2 GB).
- **Viewing is a separate permission.** Opening a frame, contact sheet or audio file in any agent session (Claude Code or Codex) sends it to a cloud model. Do it only if `editing/state.md` records "Cloud visual review: allowed" for this project and this environment. Otherwise work from numbers plus the director's notes (see "Visual review" below).
- **Originals stay untouched.** No proxies, transcodes, renames or copies unless the director asks.
- **Walk the originals before trusting an index.** Search every mounted original-media root recursively, folder by folder, before relying on catalogues, Apple Photos or old edits; mark each event the brief names as found or blocked. A failed access (no library permission, an unmounted drive) is a blocker to retry, never an empty result, and what each source covered is recorded so the next session does not repeat or skip it.
- **Anchor a remembered moment to a verified event.** Use the nearest verified event's time window and file-number range, search the raw folders around it, view candidates at full resolution, and report the match with its runners-up.

## Workspace

```
<project root>/
  editing/                 documents (brief, catalogue, paper edit, logs, state.md)
  .film-editor/analysis/   analyze_footage.py output (cache, frames, sheets, catalogue)
  .film-editor/music/      music_analysis.py output
  .film-editor/qa/         verify_export.py output
  .film-editor/frames/     Premiere export_frame PNGs (always pass outputPath here)
  exports/                 renders, never overwritten
```

`SKILL_DIR` below means the directory this skill is installed in.

## 0. Sourcing from Apple Photos (stage 2, optional)

All Photos work goes through one subsystem: the PhotoKit helper `scripts/photos_kit.swift` (status, index, hash, export; compiled once into the data folder's `cache/bin/`) and `scripts/photos_lib.py`, which share one private index. Pick the entry point by the job: `photos_import.py` for one bounded selection copied in with a manifest (below), `photos_verify.py` to prove local originals also exist in Photos (below), and `media_catalog.py` for a large or growing library catalogued from metadata, triaged from Photos' own previews and fetched on demand (`references/media-sources.md`).

When the footage lives in a Photos library, bring in only the production's originals before analysis. `scripts/photos_import.py` drives osxphotos (optional, macOS; never install it yourself: if it is missing the script says so, and you ask the director). Always inspect first:

```bash
python3 -I "$SKILL_DIR/scripts/photos_import.py" inspect --project "<project root>" --from-date 2025-06-14 --to-date 2025-06-16
```

Selection: `--from-date`/`--to-date` (ISO 8601; `--to-date` is exclusive, so name the day after the event; a date without an offset is the capture's local calendar time, wherever it was taken), `--album` (repeatable; folder albums as `Folder/Album`), optional `--keyword`, `--only-movies` or `--only-photos`, `--library PATH`. A date window or an album is required. `inspect` is read-only and downloads nothing. Report to the director: asset count, videos and photos, total size, how many originals are iCloud-only (`would_download`), anything already imported, and items the library returned outside the window (`excluded_outside_window`, which includes captures up to about a day either side because the library query is widened for time zones; they are never imported). Then wait for a yes.

```bash
python3 -I "$SKILL_DIR/scripts/photos_import.py" import --project "<project root>" --from-date 2025-06-14 --to-date 2025-06-16
python3 -I "$SKILL_DIR/scripts/photos_import.py" verify --project "<project root>"
```

`import` exports unedited originals of exactly the inspected UUIDs (`--skip-edited --download-missing --use-photokit`, JSON sidecars) into `00 - Source/photos/` (`--dest` to change), then for each asset checks the exported size against the library's `original_filesize`, hashes it, publishes it without overwriting anything (an existing different file keeps its name; the new one gets a UUID suffix), and makes it read-only. The manifest is `.film-editor/ingest/photos-manifest.json` (UUID, filename, capture date, media type, sizes, SHA-256, cloud status, companions, sidecar path); sidecars go to `.film-editor/ingest/sidecars/`, keeping the source folder media-only. Live Photo videos and RAW pairs are kept as companions, hashed but marked `size_verified: false` because the library reports no size for them (`--skip-live` leaves Live Photo videos out). Exit 0 complete, 2 with unresolved assets (a failed iCloud download or a size mismatch: nothing is published for that asset, and a re-run retries only those), 1 blocked.

Plan for time: iCloud downloads go through Photos, which must be open and signed in; in one production about 60 assets and 1.6 GB took about 7 minutes. Check `storage.py estimate` first for large selections. Run `verify` before analysis and at handoff. Analyse `00 - Source/photos/` like any footage folder.

### Verify originals in Apple Photos (PhotoKit)

`scripts/photos_verify.py` checks, byte for byte, whether local originals (a production's sources, or any folder) also exist in Photos. It uses `scripts/photos_kit.swift` (compiled on first use and cached in the data folder; no osxphotos). Read-only towards the library: it never edits, deletes or imports.

- **Authorization.** `photos_verify.py status` reads the permission and never asks for it (a dialog cannot be answered unattended). No access: stop and ask the director to allow the terminal in System Settings → Privacy & Security → Photos. *Limited* access hides assets, so say the results are incomplete.
- **Commands.** `index [--refresh]` (metadata only, no download; cached, stale after 24 h or when the library changes); `match --project ROOT [--sources]` or `--path ...` (strong = same name and size, weak = size only, none; no network: use it for duplicate detection before importing); `verify --project ROOT [--sources] [--limit N] [--dry-run]` (strong candidates only, `--include-weak` for size-only ones; `--expect-manifest JSON` uses known hashes instead of reading local files). `photos_import.py inspect --photos-index` also reports selected assets already in the project by name and size.
- **Budget.** `verify` hashes one original at a time from Photos into SHA-256 and writes no file, but iCloud-only originals are downloaded (network ≈ bytes verified; a failed file is retried whole) and Photos keeps them in its library (internal disk grows about as much). Always `--dry-run` first and report the estimate. It re-checks a free-space floor before every file (`--floor-gb`, default the storage policy's warning tier, 60 GB) and stops cleanly; re-running resumes and never re-hashes an unchanged verified file.
- **Results.** verified / mismatch / unverified (not found, size unknown) / error (network, iCloud, throttling, timeout: retried next run, never a mismatch) / skipped. Exit 0 done, 2 mismatches, 3 no access (the run stops), 4 floor reached.
- **Evidence.** A verified file carries the evidence class `photos-verified`: another accessible copy on the same Apple account, **not an independent backup** (sync can propagate a deletion), weaker than `second-independent-copy`. Cleanup shows it next to protected originals and never removes an original because of it.
- **Privacy.** The index (data folder `cache/photos/`) and results (`<project>/.film-editor/photos-verify/results.jsonl`, or the data folder for loose paths) hold identifiers and file names: private (0600), never committed, never quoted in shared documents.

## 1. Technical analysis (stage 2)

Check disk first (`df -h <project root>`). Budget about 6 JPEGs × 30–60 KB per clip, plus small JSON files.

```bash
python3 -I "$SKILL_DIR/scripts/analyze_footage.py" "<footage dir>" "<project root>/.film-editor/analysis"
```

Options: `--only NAME` restricts to files whose name contains NAME; `--force` re-analyses even if cached; `--no-frames` skips JPEGs (fastest, nothing to view); `--min-free-gb N`.

Caching: each clip's result is stored in `analysis/clips/<key>.json`, keyed by relative path, size and modification time. Re-runs reuse it, so analysis happens once per clip. A changed file is re-analysed. The catalogue, ranks, duplicate groups and contact sheets are rebuilt from the cache on every run, in seconds. Speed in testing was about 2 s for 5 short 1080p clips. Expect minutes, not hours, for a typical trip.

Outputs:

| File | Use |
|---|---|
| `catalogue.md` | Objective table; start the footage catalogue from it |
| `catalogue.json` | Everything, machine-readable; `summary` holds orientation and fps counts, non-standard fps, HDR suspects and duplicate groups |
| `clips/*.json` | Per-clip detail: per-shot boundaries, candidate segments, audio |
| `frames/*.jpg` | Up to 6 representative frames per clip, 480 px long side |
| `sheets/sheet_NN.jpg` + `sheets/index.md` | Unlabelled 6×5 contact sheets (this ffmpeg has no drawtext); `index.md` maps cell number to file |

## 2. What the measurements mean

| Measurement | Source | How to read it |
|---|---|---|
| Display size, orientation, rotation | ffprobe, display matrix | Orientation is after rotation metadata. iPhone portrait clips are often 1920×1080 coded with 90° rotation; Premiere honours it (verified) |
| fps, `fps_nonstandard`, VFR suspicion | r/avg frame rate | Non-standard rates (for example 600/19) and VFR need conforming care in Premiere; check motion cadence on those clips |
| Colour tags, `hdr_suspected` | ffprobe | HDR (PQ/HLG/BT.2020) in an SDR Rec.709 timeline needs tone mapping; flag it before the rough cut |
| `blur_median`, Sharp% | blurdetect at 4 fps | Sharp% ranks clips within this project (100 = sharpest). Relative, not absolute |
| Luma avg/p10/p90, exposure flags | signalstats | `dark` < 45, `bright` > 190 (8-bit); "near clip" means p90 ≥ 233 or p10 ≤ 17 |
| `shake_rms_pct`, Steady% | global motion on 160 px frames at 6 fps | High-frequency jitter in % of frame per 1/6 s. Steady% is project-relative |
| `pan_speed_pct_s`, movement | smoothed global motion | `static` < 1.5 %/s, `slow move` < 6, `fast move` above. Intentional pans and walks read as movement, not shake |
| Shots | scdet cuts | Splits a clip where the picture changes abruptly (whip pans, lighting jumps, in-camera cuts) |
| Candidate segments | sharpness + exposure + jitter penalty | Up to three 2–4 s windows per clip that are technically cleanest. A starting point for in/out points, not a selection |
| Crop band | gradient energy | Detail share inside the centred band kept when cropping to the other orientation, against that band's area share (0.32 for 16:9 ↔ 9:16). Detail share well above area share = central subject, safer crop |
| Dup group | dHash at 1 fps | Clips sharing at least half their hashes within Hamming 10: retakes, same spot, same framing |
| Audio LUFS, true peak, silence | ebur128, silencedetect | Usefulness of the native sound (ambience, voices); silence total marks unusable or intentionally quiet audio |

### Caveats established in testing

- **Very dark clips can rank "sharp".** Low contrast fools blurdetect. Treat Sharp% on clips flagged `dark` as unknown.
- **Moving subjects read as camera movement.** A locked-off shot of traffic, crowds or water can show `fast move` or jitter. Shake numbers are evidence for a look, not a verdict.
- **Exposure flags fire on intentional contrast.** Night streets, backlight, silhouettes and test patterns all set "near clip" flags. Decide by eye, or by the director's word.
- **Duplicate groups mean similar, not redundant.** Groups gather same-location takes; choosing between them is editorial. Synthetic tests grouped every clip cut from one texture, which is the intended behaviour.
- **Candidate segments favour stillness.** They will miss the one great moment inside a messy take. Always read them alongside the director's notes.
- Measurements on very short clips (< 1 s) are thin; say so rather than ranking them.
- **Capture dates are not all equal.** Container dates on transferred or re-exported files are processing times. A camera whose clock was never set is rejected as date evidence, not corrected. Check each camera against another device at the same event and record the offset per trip; prefer the camera original and its QuickTime creation date.

## 3. Visual review and shot catalogue (stage 3)

The catalogue separates two kinds of column:

- **Objective** (from the scripts): file, duration, size, fps, rotation, Sharp%, Steady%, movement, exposure, audio, duplicates, candidate segments, crop band.
- **Subjective** (from looking): content, shot size (ELS/LS/MS/CU/ECU/detail), camera movement intent, light and mood, emotional or narrative value, suitable formats, rating, notes.

Never fill a subjective column from numbers alone. Mark it `?` until someone has looked.

**With cloud visual review allowed** (recorded in `state.md`, scoped to this project): view `sheets/sheet_NN.jpg` first (cheap: 30 clips per image), then individual `frames/*.jpg` only where a sheet is ambiguous. Describe what is visible, not what is assumed.

**Without permission** (the default): give the director the paths to `sheets/` and `index.md` and ask for brief notes per clip or per group (what it is, do they like it, any must-use moments). Alternatively, ask them to tag clips with Premiere label colours or bin names, then read those back with `get_project_items`. Build the subjective columns from their words only, and state the source in the catalogue.

Either way, fill `assets/templates/footage-catalogue.md` in `editing/`, keeping script output and human judgement visibly separate.

### Deeper, optional analysis for films about people and events

For subject identity per used window, whole-shot framing, sound-event discovery of late moments (cheers, laughter) and focused per-frame questions, see `references/subject-and-action.md`. The tools are local: `scripts/frame_sample.py` (one decode pass per clip on a time grid), `scripts/vision_dense.swift` and `scripts/sound_events.swift` (Apple Vision and SoundAnalysis, macOS), `scripts/action_events.py`, `scripts/frame_track.py`, `scripts/subject_qa.py`, and `scripts/vlm_client.py` for an optional local VLM. A catalogue kept in SQLite with WAL must be copied with `sqlite3 SRC ".backup DST"` or opened read-only, never by copying the `.sqlite` file alone.

## 4. Music analysis (stage 5)

```bash
python3 -I "$SKILL_DIR/scripts/music_analysis.py" "<track>" "<project root>/.film-editor/music"
```

Options: `--beats-per-bar 3` for waltz time; `--bars-per-phrase 4` for short phrases; `--bpm-range 50 200`.

Outputs `<track>.music.json` (bpm, beat period, first beat, beats, bars, phrases, loudness sections with LUFS, integrated LUFS) and `<track>.markers.json`, ready for `add_markers` (phrase markers in yellow, section markers in orange; beats are omitted to keep the timeline readable). Only place markers on a duplicate working sequence.

Accuracy in testing (synthetic tracks at 92 and 120 BPM, up to 3 min): tempo within 0.05 BPM; grid within 12 ms (under half a frame at 30 fps), with no drift over 3 minutes. Run time is under a second.

Caveats:

- **Meter and downbeat are assumed, not detected.** The grid assumes 4/4 and 8-bar phrases from the first strong beat. Confirm the downbeat by ear (or ask the director); if it is off, shift by whole beats.
- **Off-beat lock.** Bright off-beat hats can pull a grid half a beat out. The script settles beat against off-beat using kick and bass energy, which worked in testing. On music without a low-end pulse, check whether markers land on the off-beat and shift by half a beat if so.
- **`tempo_confidence` below about 1.5 means no usable grid.** That covers rubato, ambient and beatless music, and long intros. Cut to phrasing and feel instead.
- Section boundaries are loudness changes of at least 4 LU, snapped to bars. They are useful landmarks, not musical form; verse and chorus labels need a listener.
- Never send the track to an external service. The session cannot really listen; at most it could receive audio, which is the cloud permission in `editing/state.md`. Musical judgement comes from the director plus these numbers.

Use the grid to support pacing, not to impose it. Cutting on every beat reads as a montage cliché; see `references/craft.md` for phrasing.
