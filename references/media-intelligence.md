# Media intelligence: triage, boundaries, transcription and deep review

Load this for large or long-running productions: a year of family footage, a documentary, any library too big to view clip by clip. It turns a catalogue (`references/media-sources.md`) into selects: poster triage, subject roles, a recording window with event exclusions, a coverage report, local transcription and adaptive deep sheets. Stage 2 and 3 of the workflow, at scale.

## Status

Every capability here is optional. "Validated" means the production version of the tool did the job in one private long-form production (evidence key I in `references/capability-matrix.md`); the generalised scripts in this repository are tested on synthetic fixtures only. "Experimental" means synthetic tests only.

| Capability | Status |
|---|---|
| Catalogue, stable ids, change detection, privacy rule holds, `probe` | Validated in production |
| Photos metadata through osxphotos; on-demand iCloud originals | Validated in production with osxphotos (query, and export through PhotoKit). The unified path (`photos_kit index` for discovery, `photos_kit export` for fetch) is tested with a fake helper only and has not yet run against a real library |
| Poster triage sheets, triage notes and fetch priority, subject roles, window, exclusions, coverage | Validated in production |
| Labelled contact sheets (`contact_sheet.swift`), adaptive deep sheets, visual-note caching (method) | Validated in production |
| Local transcription with uncertainty flags | Validated in production; no whisper model is run in this repository's tests (a fake `whisper-cli` is) |
| Status dashboard | Validated in production; configurable title and paths experimental |
| Folder source, `posters`, manual `privacy --hold/--release`, `evidence`, `dupes` | Experimental |
| Visual search (`visual_search.py`: Vision labels, multi-concept ranking, feature-print similarity, scene-change keyframes, library index across productions, moved/missing tracking, `dupes`) | Validated on non-private images only: run for real on this Mac against one public-domain photograph, its crops and re-encodes, and synthetic ffmpeg clips, as a folder plus a synthetic production in one library index (`docs/evidence/visual-search.json`). Not yet run on a personal library. Tested everywhere with a fake helper |

## Ground rules

- **Evidence is labelled.** Say whether a judgement comes from a poster, a deep sheet, a transcript (and its confidence), a measurement or the director. A poster is one frame: it can suggest who is present, never what happened.
- **Uncertain stays uncertain.** An unrecognised person is `uncertain`, not the subject. A low-confidence transcript line is quoted as uncertain, never tidied into words nobody said.
- **Rules never overwrite decisions.** A role set by the director or by deep review is kept through every later run.
- **Privacy first.** Held assets are never viewed. Viewing is approved per project and per environment (below).
- **Measurements and priorities inform; they never decide.** A low-priority clip can hold the moment of the film.

## Pipeline

| Step | Command | Output |
|---|---|---|
| 1. Catalogue | `media_catalog.py discover` (A) | `.film-editor/catalog/catalog.sqlite` |
| 2. Posters | Photos previews, or `media_catalog.py posters` | `assets.poster` |
| 3. Triage sheets | `triage_sheets.py CAT` (default output `.film-editor/analysis/triage`) | `sheet_NNN.jpg`, `index.json`, codes V0001… |
| 4. Triage notes | a reviewer per sheet (permitted visual review or the director) | `.film-editor/analysis/triage-notes/sheet_NNN.json` |
| 5. Merge | `triage_merge.py CAT NOTES --config CONFIG --fetch-list FETCH.txt` | `assets.triage`, `priority`, `visual` rows |
| 6. Boundaries | `boundaries.py apply CAT CONFIG` | window, exclusions, roles, priority |
| 7. Fetch | `media_catalog.py fetch --ids-file FETCH.txt` (C) | managed originals |
| 8. Measure | `media_catalog.py probe`, `analyze_footage.py` on the managed folder | technical columns, shots |
| 9. Transcribe | `transcribe.py CAT` (default output `.film-editor/transcripts`) | `segments` |
| 10. Deep sheets | `deep_sheets.py CAT --analysis .film-editor/analysis` (default output `.film-editor/analysis/deep`) | timestamped sheets |
| 11. Moments | deep review notes → `moments` (tier, in/out, why, dialogue) | selects |
| 12. Report | `boundaries.py coverage CAT CONFIG --md editing/coverage.md`, `status_page.py` | coverage, dashboard |

Run steps 1, 5, 6 and 12 again after every new batch; everything is cached and idempotent. Default outputs sit next to the catalogue in `<project>/.film-editor/`; the catalogue, poster, fetch, sheet and transcript writers refuse paths inside the skill repository or a `.photoslibrary` package.

## Production config

Copy `assets/templates/production-config.example.json` to `<project root>/editing/production-config.json` and fill it with the director. It names people and events, so it stays private.

- `subject`: `key` (the field name in triage notes), `name`, `description` (what a reviewer should look for), `not_subject` (people whose own footage is not this film's focus) and `not_subject_role` (the role name for their footage), optional `reference_codes` (clips where identity is certain).
- `window`: `start` and `end` as local capture dates, inclusive, plus `end_note` for intended exceptions.
- `exclusions`: events already used elsewhere, derived renders, material without consent. Each has an `id`, `reason`, `type`, `codes` (or `ids`) and a `status`.
- `subject_roles` and `role_weights`: every role needs a weight; `role_rules.companion_words` and `coverage.relevant_roles` are optional.

## Poster triage

One labelled poster per asset, 30 per sheet, drawn from local previews before any download. Sheets are rendered by `scripts/contact_sheet.swift` (CoreGraphics, compiled once into the data folder's `cache/bin/` by `swift_tools.py`): unlike the ffmpeg tiles of `analyze_footage.py` and `photo_ingest.py`, it always labels each cell, without depending on ffmpeg's drawtext. Each cell shows the code, capture date (MM-DD), duration and Photos sound letters (S speech, b babble, L laughter, C cheering, A applause). Sheets are drawn only for `privacy='ok'` assets inside the window and not excluded.

A reviewer writes one JSON list per sheet, named after it:

```json
[{"code": "V0012", "alex": "yes", "others": ["Sam"], "potential": 4, "categories": ["everyday", "home"],
  "fetch": "should", "sensitive": false, "description": "kitchen, both children at the table, morning light"}]
```

- The subject field (named after `subject.key`): `yes` only when identifying features are visible; `likely`, `unclear` or `no` otherwise. Never infer identity from context alone.
- `others`: people visible, by name only when certain (otherwise "adult woman", "child").
- `potential` 0–5: editorial promise visible in the frame. `fetch`: `must`, `should`, `maybe` or `no`.
- `sensitive: true` for nudity or bathing, medical or distress moments, other people's children without consent, and screens or documents with personal data. It sets a manual hold.
- Describe what is visible, briefly. A poster is a hint, not a selection.

Sub-agents may review sheets in parallel, one sheet each; they only write note files, and the root session runs `triage_merge.py` (one catalogue writer).

**Priority** (`triage_merge.py`): fetch weight (must 4, should 2.5, maybe 1) + 0.6 × potential + subject presence (yes 1.5, likely 1, unclear 0.3) + speech 0.8 + laughter 0.8 + cheering 0.3 (Photos sound labels) + 0.5 for clips of 8 s or more + 0.7 for favourites. `boundaries.py apply` recomputes it with the role weight instead of subject presence, and sets −9 outside the window or for exclusions. The fetch list takes priority ≥ `--threshold` (default 4.0); tune it to the disk budget and report the size.

## Subject roles

| Role | Meaning |
|---|---|
| primary | the subject is the focus |
| interaction | the subject with the not-subject person or others |
| present | the subject present, not the focus |
| heard | the subject heard, not seen |
| context | places, home, recurring activities that support the story |
| `not_subject_role` | the not-subject person's own footage |
| unrelated | adults' outings, work, accidental recordings |
| uncertain | identity not established: needs review |

Rules derive a role from the triage note: yes or likely with a companion → interaction (likely without a named not-subject person → uncertain); yes alone → primary; likely alone → uncertain; no with a named not-subject person → their role; no with a fetch of must or should, or a b-roll, beautiful, travel or everyday category → context; otherwise unrelated. Rules touch only roles with `role_basis` empty or `rule:*`. Record a decision with `boundaries.py set-role CAT V0042 present --basis "deep review 2031-05-02"` or `--basis "director: <words>"`; later runs keep it. `present` and `heard` usually come from deep review or transcripts.

## Recording window and event exclusions

The window uses the capture date in the capture's local time zone (the first 10 characters of `created`), so a late-evening clip abroad stays on its own day. Assets outside it keep their catalogue rows and analysis; they just drop out of sheets, deep review and priorities.

An exclusion's `status` says how sure it is: `confirmed by the director`, `inferred from posters`, or `uncertain - ask the director`. Exclude while uncertain, list uncertain exclusions for the director, and update the status when they answer. Never delete or hide the assets.

## Coverage report

`boundaries.py coverage` prints a Markdown table by month inside the window: videos, minutes, photos, excluded, `<subject>-relevant` (roles in `coverage.relevant_roles`), uncertain, `<not-subject>-focus`, fetched, transcribed, deep-reviewed, essential and strong moments, and dialogue selects. Use it to find thin months before structuring the film, to show the director where to look for more material, and to balance the cut; a busy month is not automatically an important one.

## Visual search (label vocabulary, Apple Vision)

When OCR was recorded during indexing, `visual_search.py query "building" --visible-text "Central Arcade"` can narrow context by visible signage. Label confidences and recognized text are locators for a permitted review of the frame.

When a library is too big to view clip by clip, or the director describes a shot to find ("the boats on the canal"), index it and query before opening anything. `scripts/visual_search.py` runs Apple's on-device Vision framework through `scripts/visual_index.swift` (compiled once into the data folder's `cache/bin/` by `swift_tools.py`). No model is downloaded, nothing is installed, nothing is uploaded and no URL is opened: the script and helper import no network library and call no URL.

```bash
V="python3 -I $SKILL_DIR/scripts/visual_search.py"
$V index FOOTAGE_DIR PHOTOS_DIR --library            # the persistent library index, every production at once
$V index --catalog "$CAT" --library                  # catalogue assets, privacy holds honoured
$V query "boats on the water near buildings" --library [--source "Venice Film"]
$V explain "gondolier on the canal" --library        # which labels each word became, and which words had none
$V similar 42 --library                              # more like frame 42 (or CLIP@SECONDS, or an image file)
$V dupes --library                                   # exact and near-duplicate groups; nothing is deleted
```

- **Where.** `--library` keeps one index in the data home (`<data home>/visual-library/`, `FILM_EDITOR_HOME` or `~/.splice87`) across every production and folder ever added; each file is tagged with its production (the nearest folder with `.film-editor/` or `CLAUDE.md`) or the folder given, and results show it. Without `--library` the index is per production: `<project>/.film-editor/visual-index/`, beside a catalogue, or `--index DIR`. Indexes are never written inside the skill repository, a Photos library package or a Film Vault (registered root or vault marker); vault media can be indexed read-only. The SQLite file and thumbnails are mode 0600 in 0700 folders.
- **Index.** Videos are sampled at scene changes (ffmpeg scene score, `--scene 0.3`) plus a floor interval, thinned to `--max-frames` (12) per file; a keyframe within feature-print distance 0.2 of the previous kept one is dropped. A photograph is one frame. Each frame stores Vision's labels with confidences, a 768-value feature print, a 512 px thumbnail, and optionally a face count (`--faces`) and recognised text (`--ocr`).
- **Incremental.** A file is skipped while path, size and mtime are unchanged; otherwise its SHA-256 decides. A file gone from a folder being indexed is marked `missing` (row and frames kept, out of the results, listed by `status`); a new file with a missing file's hash is recorded as moved, without re-analysis; a missing file that returns is restored. Each file commits on its own, so an interrupted run resumes; a `--limit` run marks nothing missing. With `--catalog`, held assets are never indexed, and an asset held after indexing loses its frames and thumbnails.
- **Query.** The text is split into concepts, and each is mapped to Vision's own vocabulary (`labels` lists it, 1303 identifiers on macOS 26): an exact label, a word inside a label (`water` → `water_body`), a compound (`boat` → `sailboat`), adjacent words (`blue sky` → `blue_sky`), plural stems and a small synonym table (`building` → `structure`, `apartment`, `cityscape`…) that only points at labels the vocabulary has. Frames matching every concept come first (AND); if none does, partial matches follow (OR), ranked by weighted coverage (a concept few frames match weighs more), then by confidence. The best frame per clip is shown with production, file, time and thumbnail (`--frames` for every frame).
- **Words with no label.** A word Vision has no label for (`gondolier`, `singing`, a landmark, a name) is not searched. `query` and `explain` say so for each one. For those words, fall back to contact-sheet review (triage or deep sheets) or ask the director. Never treat "no results" as "not in the library".
- **Similar and duplicates.** `similar` ranks frames by Euclidean distance between feature prints: visually alike (composition, colour, texture), not the same place or person. `dupes` lists exact groups (same SHA-256) and near groups (any frame pair closer than `--threshold`, default 0.5). In the evidence run, re-encodes, resizes, a light crop, a grade and a mirror of the photograph lay at 0.03–0.47 from it, other framings of the same scene at 0.57–0.81, and unrelated images at 0.86–1.20. Groups are candidates for the director. Nothing is deleted or moved.

Limits. This is label-vocabulary search, not open-vocabulary (CLIP-style) search. It cannot find what the taxonomy has no word for, relations ("a dog left of a boy"), actions, counts or colours. Confidences are low and uneven: in the evidence run the gondolas scored `boat` 0.27 and 0.09, a solid blue test card scored `water` 0.08, and `building` came only through `structure`. The near-duplicate threshold was measured on one photograph. `dupes` compares frames pairwise in pure Python, which is fine for thousands of frames and slow for hundreds of thousands. Labels describe sampled stills, not motion or sound. A hit is a place to look, so confirm it in the clip before it goes into a plan. Faces are counted, never recognised. Thumbnails and labels are private material under the processing policy below: keep them local, and show them to a session only with visual review allowed for that environment. Needs macOS with swiftc, and ffmpeg for video.

## Adaptive deep sheets

For a fetched, permitted clip, `deep_sheets.py` samples timestamps from three sources: shot boundaries from `analyze_footage.py` (start + 0.4 s), dialogue segment starts (+ 0.3 s), and a grid that loosens with duration (1.5 s up to 15 s, 2.5 s up to 60 s, 5 s beyond). Boundary and dialogue frames take at most 60 % of `--max-frames` (default 24); grid frames within 0.7 s of them are dropped and the rest thinned evenly. Long clips get a sheet each; short ones are packed together. Each cell reads `CODE @ m:ss.s` with the nearest transcript line. The `.json` beside each sheet lists codes, timestamps and transcript lines with flags. Packs rebuild only when their inputs change.

## Visual-note caching

Every look is stored once in the catalogue's `visual` table (`asset_id`, `t0`, `t1`, `note`, `people`, `tags`, `scores`, `reviewer`, `sheet`, `created`). Poster notes use `reviewer='poster-triage'` and are replaced on re-import. For deep review, write one row per observed passage with its time range, set `visual_state='done'`, and record the environment in `reviewer`. Before viewing a sheet, check for existing notes and an unchanged digest; do not view the same material twice. Selects go to `moments` with tier (`essential`, `strong`, `useful`), in/out, categories, why, and any dialogue quoted from `segments`. No script writes deep-review rows or moments yet: the root session inserts them with Python's `sqlite3` (one writer at a time, parameterised statements, `updated` set on change), after the reviewer's notes are checked.

## Local transcription

For acoustic context, run `action_events.py --analyse` with catalogue IDs as clip keys. The generated `sound_events.jsonl` records the SHA-256 of the original media used. `media_catalog.py sound CATALOG --asset ID --sha256 HASH --events SOUND.jsonl` checks that digest and adds the time, label and classifier confidence to the catalogue's `segments` table. Search with `media_catalog.py query CATALOG "SELECT asset_id,t0,conf FROM segments WHERE kind='sound' AND text='laughter'"`. This evidence describes classifier samples. Accuracy, runtime and licensing for any additional model need separate evaluation on authorized data before promotion.

Optional. Needs whisper.cpp (`brew install whisper-cpp`, MIT) and a ggml model in the data folder's `models/` (default `~/.splice87/models/ggml-large-v3-turbo.bin`, about 1.6 GB; the Silero VAD model `ggml-silero-v5.1.2.bin` is optional and reduces hallucinated text in silence). The same discovery serves `song_manifest.py` (`scripts/whisper_local.py`): `--model`, else `FILM_EDITOR_WHISPER_MODEL`; `--whisper-cli`, else `FILM_EDITOR_WHISPER_CLI`, else `whisper-cli`. Both are installations: ask first, check disk, and let the director download the model. Without them, `transcribe.py` stops with `missing dependency`.

```bash
python3 -I "$SKILL_DIR/scripts/transcribe.py" "$CAT" --ids-file FETCH.txt [--lang auto] [--prompt "Alex, Sam"]
```

Audio is extracted to a temporary WAV, transcribed locally and deleted; nothing is written next to the media. Language is detected per file; pass `--lang` when a clip is known to be in one language. `--prompt` biases recognition towards names and vocabulary. The raw output is cached per asset with the managed file's hash and the model's SHA-256.

The model that ran (and the VAD model, when used) is recorded in `<project>/.film-editor/model_provenance.json`: file name, size, SHA-256, and the source and licence the director declared in `<model file>.provenance.json`, else `user-supplied, unverified`. The build's provenance block carries it (`references/backends.md`). `python3 -I "$SKILL_DIR/scripts/model_provenance.py" show --project ROOT` lists what the production used.

Uncertainty rules:

- A segment's confidence is the mean token probability. Below 0.55 it is flagged `uncertain`. Quote it with a `[?]` mark and the timecode, never as a clean line.
- `hallucination-pattern` (subtitle credits, "thanks for watching", music tags) and `non-speech` segments are not dialogue. A loop of identical lines is collapsed and flagged `repetition`.
- Mixed-language speech, children's speech, distance and wind lower accuracy. Treat transcripts as a way to find moments, not as a record of what was said.
- Before a line becomes a caption, title or structural beat, the director confirms it by ear.

## Processing policy and per-environment approvals

Local processing (catalogue, posters, sheets, fetch, probe, analysis, transcription) is part of normal work. What reaches a session is decided separately:

| Material | In an agent session |
|---|---|
| Technical metadata (dates, durations, formats, states, priorities) | normal work |
| Posters, triage and deep sheets, frames | only with "Cloud visual review: allowed" for this environment |
| Descriptive metadata (people, places, albums, captions) and transcript text | only with an approval for this environment that names them |
| Held assets: frames, captions, people, transcripts | never |
| Original video and audio | never sent |

Record each approval in `editing/state.md` with the environment, scope, date and the director's words, for example: `Cloud visual review: allowed (Claude Code, personal profile; downscaled posters and sheets; 2031-03-04, "fine for this film")` and `Audio: local only`. A yes in one environment does not carry to another (`references/environments.md`). Without visual approval, give the director the sheet paths and build notes from their words, as in `references/footage-analysis.md`.

## Status page

`status_page.py <project root> --config editing/production-config.json` writes `.film-editor/STATUS.html`: counts per stage, privacy holds, moments, triage sheets, exports, recent runs and the resume point. `--loop 60` keeps it fresh. It is for the director's browser only; it includes the resume point and moment titles, so never publish or upload it.

## Provenance

These tools were first written inside one private long-form documentary production (a year of a family Photos library) and then generalised in a contribution branch with a capability ledger: names, paths, codes, dates and media were removed, and the configuration example is synthetic (subject "Alex", sibling "Sam", invented dates and codes). On integration into SPLICE87 the Photos parts were unified with the existing subsystem: discovery reads the shared PhotoKit index (osxphotos became optional enrichment), fetch calls `photos_kit export` instead of osxphotos' export, Swift helpers compile through `swift_tools.py`, and transcription shares `whisper_local.py` with `song_manifest.py`.

Behaviour changes from the production tools: names, roles and companion words come from the production config; the status page title comes from `--title`, the config's `production` or the folder name; missing tools stop with `missing dependency: …`; triage sheets draw only `privacy='ok'` (the production tool also drew manual holds); `privacy --hold/--release`, `posters`, `evidence` and `dupes` are new; `boundaries.py set-role` refuses a `rule:` basis and exits non-zero when nothing matched; coverage and the status page fall back to the probed duration.

Still open (discovered, no code): an importer for deep-review notes and moments (the production wrote those rows directly), a dedicated dialogue search over transcripts (`query` on `segments` works), and deleted-asset detection and library-move re-keying (rediscovery never marks an asset missing, and moving a Photos library changes its id prefix).
