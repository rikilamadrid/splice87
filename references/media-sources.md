# Media sources and the persistent catalogue

Load this when footage lives in a photo library (Apple Photos) or a large, growing folder, when a film grows over months (incremental ingestion), or before fetching originals from iCloud. For what happens after discovery (triage, roles, transcription, deep review), see `references/media-intelligence.md`. For importing one bounded selection (an event, an album) see `references/footage-analysis.md` §0.

## One Apple Photos subsystem

Every Photos operation goes through one helper, `scripts/photos_kit.swift` (`status`, `index`, `hash`, `export`), compiled once per source version into the data folder's `cache/bin/` by `scripts/swift_tools.py`, and one Python module, `scripts/photos_lib.py` (the helper, the private index, matching, export). Three entry points use them:

| Need | Tool | Photos access |
|---|---|---|
| A small, bounded selection copied into the project with a manifest | `photos_import.py` (osxphotos) | osxphotos query and export |
| Proof that local originals also exist in Photos, byte for byte | `photos_verify.py` | PhotoKit index and hash |
| A large or growing library: catalogue, triage from previews, originals fetched on demand | `media_catalog.py` (this file) | PhotoKit index and export; osxphotos optional for richer metadata |

They share the index (`cache/photos/index.json` in the data folder): an index built by one is reused by the others until it is stale (24 h, or the library changed).

## Ground rules

- **Sources are read-only.** Nothing writes to a Photos library or a source folder. The PhotoKit helper only reads metadata and exports originals; osxphotos is run only with `query` here. Never use an osxphotos command or option that changes the library (`import`, `batch-edit`, `timewarp`, `push-exif`, `add-locations`, `sync`, export options that add to albums, set keywords or run post-commands), never open the library database yourself, and never hardlink, symlink or reference files inside the `.photoslibrary` package from a project or from Premiere. Every writer refuses a destination inside a `.photoslibrary` package.
- **Optional, detected, never assumed.** The folder source needs nothing. The Photos source needs macOS with `swiftc` (Xcode Command Line Tools) for the PhotoKit helper; osxphotos is optional enrichment. If neither is available, `media_catalog.py` stops with `missing dependency: …` and the install hint. Ask the director before installing anything.
- **Lazy.** Read metadata first, process what is local, and download only what the selection needs (stages A to E below).
- **Privacy holds win.** A held asset is never drawn on a sheet or viewed in a session (see "Privacy holds").
- **Private by default.** The catalogue, index, posters, sheets and transcripts hold names, dates and places. They live in `<project>/.film-editor/` or the data folder (0600 files, 0700 folders), never in the skill repository (`media_catalog.py` refuses a path inside it) and never in a shared document.
- **Storage.** Fetching originals is a large import: `fetch` prints an estimate first, runs the storage gate (`references/storage.md`) and re-checks a free-space floor before every file.

## Installing and permissions

| Tool | Install (after the director agrees) | Licence | Check |
|---|---|---|---|
| Xcode Command Line Tools (`swiftc`) | `xcode-select --install` | Apple | `swiftc --version` |
| osxphotos (optional enrichment) | `uv tool install osxphotos` | MIT | `osxphotos version` |

macOS permissions: the PhotoKit helper needs **Photos** access for the app that runs the agent (Terminal, iTerm, the harness's host app). It never asks: `photos_verify.py status` reads the permission, and without it `discover` and `fetch` stop with "no Photos access". osxphotos reads the library database, which needs **Full Disk Access**. These are security settings: explain why, and let the director grant them in System Settings > Privacy & Security. Never change them yourself. If the osxphotos enrichment fails, discovery continues from the index alone and says so.

### Compare Photos authorization in the actual execution context

If a previously working local integration reports denied, record which compiled helper is in use. When the host offers an approval path for read-only execution outside its command sandbox, compare the status of the same helper there before requesting any macOS permission change. A successful comparison isolates the execution context. Reuse that approved route for narrowly scoped discovery and export. Verify recovery with one selected original exported to the production, measured against Photos' recorded size and a recorded SHA-256 for the local copy. An existing copy can corroborate identity by checksum. The status check alone establishes authorization.

## Workspace

```
<project root>/
  editing/production-config.json        private production config (references/media-intelligence.md)
  .film-editor/catalog/catalog.sqlite   the catalogue (one SQLite file)
  .film-editor/posters/                 poster frames for folder sources
  .film-editor/analysis/triage/         triage sheets (default output of triage_sheets.py)
  .film-editor/analysis/deep/           deep sheets (default output of deep_sheets.py)
  .film-editor/transcripts/             cached whisper output (default output of transcribe.py)
  02 - Footage from Photos/             managed copies of fetched originals (read-only files)
```

The managed folder's name follows the `NN - Footage…` pattern, so `storage.py` classifies it as permanent source and never proposes deleting it.

## Lazy staged access

Catalogue `status` reports enumeration, retrieval, metadata probes, sample decoding and visual inspection independently. Unknown Photos locality remains unknown. Retrieval verifies the local managed copy. `media_catalog.py decode CATALOG` proves that one picture frame decoded from each eligible local asset, with no intermediate media files. A successful sample does not establish that the whole file decodes or that anyone inspected its content.

| Stage | What happens | Command | Network / disk |
|---|---|---|---|
| **A. Metadata** | One catalogue row per asset from the PhotoKit index: capture date, original file name and size, media type, duration, iCloud-only flag. With osxphotos installed, also people, albums, labels and keywords, place, favourite, hidden, Photos' search info (sound labels such as Speech or Laughter, actions) and the path of Photos' own local preview | `discover --source photos [--from DATE --to DATE] [--videos-only] [--via auto\|index\|osxphotos] [--refresh]` | none; seconds to minutes |
| **B. Local analysis** | Work that needs no original: poster triage sheets from the local previews, recording window, exclusions, privacy rules, priorities | `triage_sheets.py`, `triage_merge.py`, `boundaries.py apply`, `privacy` | none |
| **C. On-demand originals** | Export only the selected originals through `photos_kit export`, including iCloud-only ones; edits and Live Photo movies are never exported (originals only) | `fetch --dest DIR --ids-file FETCH.txt [--limit N] [--dry-run]` | iCloud download; estimate, storage gate and floor first |
| **D. Selection** | Technical analysis, local transcription, deep sheets, moments | `probe`, `analyze_footage.py`, `transcribe.py`, `deep_sheets.py` | local only |
| **E. Managed media for Premiere** | Import into Premiere from the managed folder only; each copy is named `YYYYMMDD_HHMMSS_<uuid8>.ext` and made read-only | Premiere `import_media` on files in `02 - Footage from Photos/` | none |

Index dates are read in this Mac's time zone; osxphotos enrichment replaces them with the capture's own offset. `--to` is exclusive.

### Fetch

PhotoKit publishes verified-size files with an exclusive same-directory rename. The standalone Photos importer keeps an exclusive-copy route for volumes without hard links, including exFAT. Its manifest records the selection source, retrieval route, identity evidence and local SHA-256 per original.

`fetch --dry-run` prints the plan (`to_fetch`, `estimated_gb`, `already_present`, `free_gb`, `floor_gb`, `fits`) and runs the storage gate without asking Photos for anything. Report it to the director ("47 originals, about 12 GB, 80 GB free") and fetch in batches they agree to. Then:

- **Gate and floor.** The storage gate (`import` job) refuses a volume in a refused tier (`--storage-override` only on the director's word). Before every file, the free space of the destination and of the Photos library's volume (Photos keeps a downloaded iCloud original in its library too) must stay above `--floor-gb` (default: the storage policy's warning tier); below it the run stops cleanly (exit 4) and resumes next time.
- **Export and mount recovery.** The catalogue pins the destination directory for the batch. PhotoKit writes a hidden temporary file there, checks its size against the original, makes it read-only (0444) and publishes it with an exclusive rename. The catalogue hashes the opened file and checks that both directory and file still have the same identity before recording completion. If either changes, restore the working volume and rerun the batch. Previously verified copies are reused.
- **Resumable, verified by hash.** A file already at a managed copy's name is adopted only when its SHA-256 matches the one recorded when it was fetched, or, with no recorded hash, a fresh stream of the original from Photos (`photos_kit hash`; network ~ its size, counted in the estimate as `to_verify_by_hash`). Otherwise the asset is marked `fetch_state='conflict'` with the reason, and both the existing file and the original are left as they are: move or rename the file, then fetch again. A copy recorded as fetched but gone or resized goes back to pending (`--recheck` also compares its SHA-256).
- **iCloud unavailable.** A network, iCloud, throttling or timeout failure is recorded (`fetch_state='error'`, `fetch_error`) and retried by the next run. An id Photos no longer resolves is recorded as `not-found: …` (rediscover with `--refresh`). Nothing is ever marked missing or deleted.
- **Exit codes.** 0 done, 1 done with errors or conflicts, 2 storage refused or changed, 3 no Photos access, 4 floor reached.

The folder source (`discover --source fs --dir DIR`) skips stages C and E: originals are used in place, read-only (`fetch_state='done'`, `local_path` is the original). It has no previews, so `media_catalog.py posters --dest <project>/.film-editor/posters` extracts one downscaled frame per video (and uses photos in place) for triage sheets. It refuses a destination inside the source folder.

## Stable identifiers and change detection

- `photos:<library hash>:<Photos uuid>`: the library hash is the first 10 hex characters of the SHA-1 of the library's real path (`--library` or `SPLICE87_PHOTOS_LIBRARY`, default `~/Pictures/Photos Library.photoslibrary`). The uuid is the same whether the row came from the index or from osxphotos, so enrichment never duplicates an asset. Moving or renaming the library changes the hash, which would re-catalogue everything as new: keep the library path stable for a production.
- `fs:<sha1 of the absolute path>`: a renamed or moved file becomes a new asset, and the old row stays, stale (rediscovery does not detect deletions yet).
- Rediscovery is idempotent: known ids are updated (`last_seen`), never duplicated. An asset whose source fingerprint changed (the PhotoKit resources' names and sizes, osxphotos' fingerprint and adjustments, or size and modification time for files) is marked `changed=1`, and its fetch, probe, technical, transcription and visual states go back to `pending`, so the next runs redo only that asset. Fingerprints from the index and from osxphotos are never compared with each other.
- Every command appends to the `runs` table, which the status page shows.

## Duplicates and Photos evidence

- `media_catalog.py dupes CATALOG` lists exact duplicates (the same managed-copy hash) and candidates with the same file name and size, typically a folder file that is also in Photos. Candidates are not proof: `photos_verify.py verify` compares SHA-256.
- `media_catalog.py evidence CATALOG --project ROOT` copies `photos_verify.py` results into `assets.photos_evidence` (`photos-verified <date>`) for catalogued files inside the project that are unchanged since verification. Query it like any column; `status` counts it. The evidence class means another copy on the same Apple account, not an independent backup.

## Privacy holds

`assets.privacy` is `ok`, `hold` (from rules) or `manual` (from the director, or a triage note marked sensitive).

- Rule holds: `privacy CATALOG --hold-albums "Private,Medical" --hold-words "bath,hospital"` (albums, labels and captions come from the osxphotos enrichment). Hidden items in Photos are always held, and the PhotoKit index never lists them. A rule pass recomputes rule holds from the lists given, so pass the complete lists every time (record them in `editing/state.md`).
- Manual holds: `privacy CATALOG --hold V0042,V0043 --reason "director: private"`. A release (`--release V0042 --reason "<the director's words, date>"`) is only on the director's word and outlasts later rule passes.
- Everything that produces viewable material (`triage_sheets.py`, `deep_sheets.py`) takes only `privacy='ok'`. Local processing of held assets (fetch, probe, transcription) is allowed, but their frames, captions, people, places and transcripts are never read into a session.
- `fetch` skips assets hidden in Photos, and the fetch list from `triage_merge.py` has only `privacy='ok'` assets; fetch a held asset only by explicit id when the director asks.

## Command reference

```bash
CAT="<project root>/.film-editor/catalog/catalog.sqlite"
python3 -I "$SKILL_DIR/scripts/media_catalog.py" discover "$CAT" --source photos --from 2031-03-01 --to 2032-03-08 --videos-only
python3 -I "$SKILL_DIR/scripts/media_catalog.py" discover "$CAT" --source fs --dir "<footage dir>"
python3 -I "$SKILL_DIR/scripts/media_catalog.py" fetch "$CAT" --dest "<project root>/02 - Footage from Photos" --ids-file FETCH.txt --dry-run
python3 -I "$SKILL_DIR/scripts/media_catalog.py" fetch "$CAT" --dest "<project root>/02 - Footage from Photos" --ids-file FETCH.txt --limit 50
python3 -I "$SKILL_DIR/scripts/media_catalog.py" probe "$CAT"
python3 -I "$SKILL_DIR/scripts/media_catalog.py" status "$CAT"
python3 -I "$SKILL_DIR/scripts/media_catalog.py" query "$CAT" "SELECT code, created, duration, photos_evidence FROM assets WHERE kind='video' LIMIT 20"
```

`query` is read-only. Change the catalogue through the scripts; the only hand-written rows are deep-review notes and moments (`references/media-intelligence.md`, "Visual-note caching").

## Incremental ingestion

For a film that grows over time, rerun `discover` with the same window (`--refresh` when the index is stale), then the downstream steps. Each is cached: triage sheets redraw only when their contents change, triage notes are needed only for new codes, `fetch` and `probe` take only pending assets, `transcribe.py` and `deep_sheets.py` reuse their caches. Codes are assigned in capture order and never reused, so earlier notes stay valid.
