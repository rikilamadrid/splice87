# YouTube Archive & Creative Remastering

Build a private library of your old films from Google Takeout, browse it locally, and choose one film at a time
for a faithful restoration, creative remaster or director's cut. The primary workflow needs no Google sign-in,
yt-dlp or API key. Optional URL discovery and authorised source acquisition remain available.

You talk to SPLICE87 in plain language. The commands below are the reproducible tools the agent runs for you.

## Google Takeout: private local import

Download all ZIP parts from your Takeout export into `<project>/Takeout/`. Use a dedicated production folder outside
the SPLICE87 repository. Install SPLICE87 with the README quick start; Python 3.11+, ffmpeg and ffprobe are
the media dependencies. Commands below run from the installed skill directory; paths may contain spaces when quoted.

```sh
python3 scripts/takeout_import.py inspect "/path/My Archive/Takeout" --project "/path/My Archive"
python3 scripts/takeout_import.py import "/path/My Archive/Takeout" --project "/path/My Archive" --thumbnails
python3 scripts/archive_catalogue.py --project "/path/My Archive"
```

`inspect` inventories every ZIP, checks member paths and integrity, and estimates expanded storage against available
disk space before extraction. `import` repeats the safety preflight, preserves the media bytes without transcoding,
calculates SHA-256 checksums, deduplicates byte-identical media, reconciles supported metadata, and gathers technical
characteristics with ffprobe. It records archive/member provenance and unresolved metadata rather than inventing
missing titles, dates or YouTube IDs. A filename may be displayed as a fallback label; it is not a recovered title.
Supported metadata is UTF-8 (optional BOM) JSON objects/lists of objects or header-based CSV, up to 32 MiB per
metadata member. Matching uses exact sidecar basenames, explicit filenames, explicit IDs or unique exact titles.
A filename title fallback is marked `title_source: filename`. Dates are never derived from ZIP timestamps.
ZIPs are retained. Re-running the same import resumes from the manifest and verifies existing sources; it does not
overwrite original media. `--thumbnails` creates derived real-frame images, never replacements for originals.

Import exit codes are 0 complete, 1 blocked and 2 completed with unresolved assets.
An empty directory, invalid ZIP or unsafe archive is a blocked import, not a successful archive with zero films.
Unsupported metadata layouts and ambiguous associations require reconciliation; a successful checksum does not prove
that a missing Takeout part was delivered or that the uploaded film matches a camera master. Do not remove ZIPs just
because import completed.

| Local output | Purpose |
|---|---|
| `00 - Source/takeout/` | Preserved exported media, no unnecessary re-encoding |
| `.film-editor/archive/manifest.json` | Resumable film records, checksums, source members, archive inventory, duplicates, unresolved assets and production state |
| `.film-editor/archive/thumbs/` | Derived thumbnails made from actual media frames |
| `catalogue/index.html` | Standalone responsive local film collection |
| `editing/state.md` | Agent-maintained resume point, active decisions and verification evidence |

Open `catalogue/index.html` in your browser. It contains search, sorting, year/category/quality/status filters,
film details, local previews, original YouTube links when known, technical information, statistics and collections
based on available metadata. No remote fonts, analytics or CDN are required. Browser codec support varies: a file
that ffprobe can read may still need a later derived preview for browser playback. Keep the original unchanged.
The catalogue is a generated view; regenerate after manifest changes. It is private only while you keep it local.
If a local HTTP server is needed, bind explicitly to loopback and stop it after use:

```sh
python3 -m http.server 8765 --bind 127.0.0.1 --directory "/path/My Archive"
# Browse http://127.0.0.1:8765/catalogue/ ; Ctrl-C stops serving.
```

The server exposes files under the selected project to processes on this machine. Do not bind to all interfaces,
publish this folder, or commit its contents. Exact duplicates are identified by checksum; near-duplicates and
alternate edits need later visual comparison. Missing dates stay undated; collections do not manufacture genres.

For triage, inspect metadata, real thumbnails and a few representative frames. Offer five candidates only when at
least five actual films are available, state the evidence behind each recommendation, and avoid exhaustive
transcription or full-archive analysis. Importing and browsing do not authorise remastering or uploading.

## Choose one film before remastering

After the director selects a film:

1. Create an isolated production under the archive project conventions. Record the original film ID and SHA-256,
   source path and selected creative mode; keep `editions` linked to the original manifest record.
2. Investigate camera originals, projects and master exports in folders the director names. A Takeout export is the
   exported source, not proof that the camera original has been recovered. Preserve the provenance of the chosen source.
3. Analyse the **complete original** and build a shot/story assessment. `--quick` is useful for triage, not a substitute
   for this complete-film pass. Measurements support judgement; they do not identify emotional value automatically.
4. Propose distinct treatments and short, labelled experiments. Get the director's creative selection before the full
   cut. Keep original-reference and alternate sequences alongside the chosen version.
5. Build editable Premiere sequences through the connector, with the correct project, lease, checkpoints and readbacks.
   Run independent creative and technical review, incorporate feedback and retain versioned exports.
6. Prepare the publishing package and obtain final approval. Publishing itself is separate; no uploader or OAuth
   automation is supplied by this release.

The manifest's `production_status` and `editions` support tracking, but do not claim automatic approval, export
registration or publishing. Keep each edition's mode, version, source hash, project, master, thumbnail and package
paths in the production record; update the manifest deliberately after verifying those files.

Each approved edition should include the final master, editable project and assets, a real-frame YouTube thumbnail
with frame timecode, title, description, credits, music-rights assessment and technical/audio QA. Follow
`references/publication.md` for cover/thumbnail direction and `references/delivery-qa.md` for export gates.
Finished films follow the default YouTube thumbnail and Instagram cover policy unless explicitly disabled.
Instagram video editions are requested separately, with their own framing and QA.

## How it fits together

```mermaid
flowchart LR
  yt[(Your YouTube channel)] -- metadata only --> arch[yt_archive.py<br/>archive manifest<br/>search · recommend]
  disk[(Your disks:<br/>camera footage, projects,<br/>masters, Takeout)] -- read-only search --> acq
  arch --> acq[yt_acquire.py<br/>find originals · fetch · import<br/>provenance]
  acq --> src[(00 - Source/<br/>read-only)]
  src --> rem[remaster.py<br/>assess · plan · preview · build]
  rem -- FFmpeg --> prev[Labelled previews]
  rem -- FCP XML + apply list --> pr[Premiere via the connector<br/>lease holder only]
  pr --> exp[exports/ + verify_export.py]
```

| Layer | Where it lives |
|---|---|
| Archive manifest, details, recommendations, analysis proxies | `~/.splice87/archives/youtube/<name>/` (or `--archive DIR`) |
| Acquired YouTube copy, recovered masters and Takeout files | `<project>/00 - Source/youtube/<id>/`, `<project>/00 - Source/recovered/<id>/`, `<project>/00 - Source/takeout/` (read-only) |
| Source ledger, assessment, frames, plans, previews, Premiere package | `<project>/.film-editor/remaster/<id>/` |
| Final exports | `<project>/exports/` (versioned, never overwritten) |

## Supported inputs

A channel URL (`https://www.youtube.com/@name`, `/channel/UC…`, `/c/…`, `/user/…`, optionally with `/videos`,
`/shorts` or `/streams`), a bare `@handle`, a playlist URL, a video URL (`watch?v=`, `youtu.be/`, `/shorts/`, `/live/`,
`/embed/`), an 11-character video ID, or a collection of any of these (several arguments, or `--from-file list.txt`).
Every input is validated and rebuilt into a canonical URL; other hosts, credentials in URLs and anything that looks
like a command-line option are refused.

## Archive discovery

```sh
python3 scripts/yt_archive.py discover @yourhandle --tabs videos,shorts --details 200
python3 scripts/yt_archive.py list --sort oldest
python3 scripts/yt_archive.py list --any "travel trip vacation" --year 2018
python3 scripts/yt_archive.py recommend --for remaster --top 10
```

- **Metadata only.** Nothing is downloaded to build the catalogue. Per video: ID, URL, title, description, date,
  duration, thumbnail URL, resolutions, codecs, frame rates and audio formats, captions and automatic-caption
  languages, chapters, the public most-replayed heatmap, licence, availability.
- **Pagination and caching.** Channels and playlists are read page by page (`--page-size`, `--limit`); details are
  cached per video and only missing ones are fetched; `--incremental` stops at the first page you already have;
  `--refresh` re-reads details.
- **Duplicates.** The same video found through several inputs is one record; likely re-uploads (near-identical title
  and duration) are flagged.
- **Graceful failure.** A private or removed video, a rate limit or a network error is recorded against that video or
  page and the rest continues (exit code 2 for a partial result).
- **Recommendations** weigh technical improvement (resolution, age, measured problems), storytelling potential
  (length, chapters, replayed moments, audience resonance within your archive), short-form potential, source
  availability and a theme, with reasons and an effort estimate. They are measured proxies to start a conversation,
  not verdicts. Progressive levels: metadata → lightweight preview analysis (a small proxy) → deep analysis of the
  chosen film → acquisition and editing.

## Source acquisition and recovery

Priority: **original camera footage → original project or master export → YouTube Studio / Google Takeout download →
authorised YouTube download**. A YouTube copy is a re-encoded delivery file and is never treated as the master.

```sh
# Look for originals on the disks you name (read-only)
python3 scripts/yt_acquire.py find-sources VIDEO_ID --project "/path/My Remaster" --search "/Volumes/Archive" ~/Movies
# Register what you already have (in place, hashed; --copy makes an APFS clone)
python3 scripts/yt_acquire.py import "/Volumes/Archive/2018/trip_master.mov" --video-id VIDEO_ID --project "/path/My Remaster" --kind master
# Authorise once (scoped to your channel), then fetch the best available streams without re-encoding
python3 scripts/yt_archive.py rights --basis owner --note "my own channel"   # several channels: add --channel UC… per channel
python3 scripts/yt_acquire.py fetch VIDEO_ID --project "/path/My Remaster" --captions "en.*,es.*" --thumbnail
```

`find-sources` ranks candidates by name, date and duration, then compares frames (dHash) and the loudness envelope
with the acquired copy or a proxy: a master matches the whole film; a camera clip is found where it appears in the
film. `fetch` picks the highest resolution, frame rate and bitrate (SDR unless `--hdr`), the best non-compressed-range
audio, remuxes without re-encoding (MP4, or Matroska when the codecs need it), verifies the duration and decoding,
hashes the file, writes `provenance.json` (tool versions, formats, checks, authorisation, YouTube's licence label) and
makes the file read-only. It resumes partial downloads, retries transient failures, never fetches a verified copy
twice and never overwrites. If Premiere cannot open the file (VP9 or AV1 in Matroska), `remaster.py mezzanine` makes a
separate editing copy.

## Analysis and editorial assessment

```sh
python3 scripts/remaster.py assess "00 - Source/youtube/VIDEO_ID/VIDEO_ID.mp4" .film-editor/remaster/VIDEO_ID --archive ~/.splice87/archives/youtube/yourhandle --video-id VIDEO_ID
```

The assessment script computes technical proxies for shots and pacing, exposure, contrast, white balance and shot-to-shot consistency, saturation, sharpness,
noise, compression blocking, interlacing, camera shake, fades, loudness, true peak, clipping, noise floor, voice-band
level, an energy curve, strong moments, look-alike shots, long holds, 9:16 and 1:1 windows per shot, and (macOS, with
`--ocr`) on-screen text. `assessment.md` reports source quality, technical problems, creative opportunities,
restoration feasibility, the recommended approach, risks and limitations, and what was not measured (story and
feeling need you, and frames are viewed by a cloud agent only with your per-project consent).

## The three remastering modes

| Mode | Keeps | Changes | Never |
|---|---|---|---|
| **Faithful restoration** | every shot, its order, timing and frame | exposure, colour balance, noise, blocking, sharpness when soft, selective stabilisation, audio cleanup, loudness, evaluated upscaling on request | new looks, invented detail, extra saturation, any structural change |
| **Creative remaster** | the story and its order | pacing (look-alike shots, long holds), opening and ending, grade, transitions, typography, sound design, authorised music, vertical and square editions | reordering the story |
| **Director's cut** | the material | structure: cold opens, movements, short-form reinterpretations, new music, match cuts, motifs | replacing the original or the restoration |

```sh
python3 scripts/remaster.py plan .film-editor/remaster/VIDEO_ID/assessment.json .film-editor/remaster/VIDEO_ID/plans --mode faithful
python3 scripts/remaster.py preview .film-editor/remaster/VIDEO_ID/plans/VIDEO_ID_faithful_yt_v01.plan.json .film-editor/remaster/VIDEO_ID/previews --compare split
python3 scripts/remaster.py plan …/assessment.json …/plans --mode directors-cut --treatment 0
python3 scripts/remaster.py preview …/VIDEO_ID_directors-cut_yt_v01.plan.json …/previews --start 0 --duration 30
```

Each plan has one mode for life and is versioned; `--from` starts a new lineage instead of changing a plan, and
`remaster.py validate` refuses, for example, a "faithful" plan that drops a shot.

## Premiere integration

`remaster.py build PLAN OUT --proj CODE` writes, through `edit_build.py`, FCP XML for **`CODE YT original-reference
v01 <id>`** (the untouched film, built once per film and kept for comparison) and the versioned restoration / remaster / director's-cut sequence,
plus a `premiere-apply` list: organised bins (`Remaster/<id>/Sources, Sequences, Experiments, Graphics, Audio,
Exports`), imports, editable Lumetri values by property index (indices seen on Premiere 26.3 in another workflow; re-read on your version), audio effects, track names, markers for strong moments
and proposals, frame-level checks and the export. The agent applies it only while holding this project's lease and
the machine's Premiere lease, one verified step at a time, with checkpoints and backups. Effects stay editable;
nothing is baked into your media.

**Status:** the XML and apply lists are generated and tested offline. Applying them in Premiere uses connector tools
that are verified elsewhere in this skill (imports of agent-written XML, Lumetri by index, markers, frame export,
export), but this end-to-end remaster path has **not yet been exercised live in Premiere**.

## FFmpeg fallback

Without Premiere, `remaster.py preview` renders review files: the faithful chain (deinterlace, deblock, denoise,
exposure, colour balance, saturation, sharpening, deshake, upscaling, high-pass, noise reduction, loudness gain with a
sample-peak safety limiter; check true peak with `audio_qa.py`), a split before/after, short experiments, and recomposed vertical and square cuts. Every preview is
labelled `premiere_sequence: false` and called a preview, never an edit. Titles and music are not rendered there.

## Social media repurposing

Full 16:9 remaster, Instagram Reels and YouTube Shorts (`--deliverable reel|short`, 1080×1920), square
(`--deliverable square`), trailers (`--deliverable trailer`), highlight montages and thematic compilations across
films. Vertical editions are recomposed per shot: each shot gets the 9:16 window that keeps most of its detail, and
shots whose detail is too spread become a fitted frame on a blurred ground or are replaced. For people, use
`frame_track.py` (macOS) to follow the subject; keep captions inside the platform safe areas; give each platform its
own opening, length and loop.

## Dependencies and installation

| Dependency | Needed for | Required? | Install | Licence |
|---|---|---|---|---|
| ffmpeg / ffprobe | everything that touches media | yes | `brew install ffmpeg` | LGPL/GPL (your build) |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp) | discovery and acquisition from YouTube | optional | `brew install yt-dlp` or `python3 -m pip install --user yt-dlp`, plus a JavaScript runtime it supports (e.g. `brew install deno`) | Unlicense (public domain) |
| YouTube Data API key | discovery without yt-dlp (no stream formats) | optional | a key from Google Cloud Console | Google API terms |
| Swift (Xcode CLT) | `--ocr`, `frame_track.py` detectors | optional | `xcode-select --install` | Apple |

Nothing is bundled or installed by the skill. Tested with yt-dlp 2026.08.19 and ffmpeg 8.1 on macOS.

## Optional official account integration

The implemented Data API backend uses **your API key for public metadata discovery**, not OAuth account access.
It supplies neither original media nor private-account access or upload capability. Google Takeout and manual
YouTube Studio downloads are the primary paths for your exported/private films.

A future official account connection would need explicit OAuth consent, appropriate API scopes, credential storage,
quota handling and verification against current Google policies. OAuth and automatic upload are not implemented in
this release. Uploading a new edition does not replace an existing video's media, URL, comments or viewing history;
plan a separately approved release and links between editions. Verify current platform requirements when publishing.

## Configuration

| Setting | Effect |
|---|---|
| `FILM_EDITOR_HOME` | where archives live (default `~/.splice87`) |
| `--archive DIR` | use a specific archive folder |
| `FILM_EDITOR_YOUTUBE_API_KEY` or `YOUTUBE_API_KEY`, or `{"api_key": "…"}` in `FILM_EDITOR_HOME/youtube.json` (mode 600) | enables `--backend api`; the key is redacted from every message and log |
| `FILM_EDITOR_YTDLP` | path to a specific yt-dlp executable |
| `--source-dir` | the project's source folder name (default `00 - Source`, protected by `storage.py`) |

## Natural-language examples

- "Import all my Takeout ZIPs, preserve the originals, and build a local visual catalogue."
- "Show the archive by year and recommend five real films; wait for me to select one."
- "Browse my YouTube channel @yourhandle." · "Show me all my travel videos." · "Find my oldest published films."
- "Review my YouTube archive and recommend films worth revisiting." · "Which videos would benefit most from remastering?"
- "Find the original footage for this published video. Look in /Volumes/Archive."
- "Download one of my old films" · "Remaster my 2018 vacation video." · "Restore my old home movies."
- "Make a modern director's cut of this travel film." · "Turn my old vacation videos into Instagram reels."

## Example URL-based workflow

The following is an illustrative production, not evidence that these personal assets were imported. For Takeout,
start with the local import above and select an actual manifest film; URL discovery is optional.

1. "Review my channel @yourhandle and recommend films worth revisiting." → discovery (metadata), 200 details,
   `recommend --for remaster`; the agent presents five candidates with reasons.
2. "The 2018 Lisbon film. Look for the originals in /Volumes/Archive." → `select`, `find-sources`; a master export and
   38 camera clips are found with fingerprint evidence; you confirm; `import --kind master` and `--kind original`.
3. (No master? "They're my videos" → `rights --basis owner`, `fetch`.)
4. `assess` → the agent summarises: dark interiors, a blue cast in two scenes, noisy night shots, a quiet mix;
   pacing slows in the middle third; four strong moments. It proposes a faithful restoration first.
5. `plan --mode faithful`, `preview --compare split` → you compare; "warmer, but less denoise".
6. In Premiere (with the leases): `build` → original reference and `LIS YT restoration v01`, Lumetri editable;
   export, `verify_export.py`, `audio_qa.py`.
7. "Now a 60-second reel from it." → `plan --mode creative --deliverable reel`, experiments, then a Premiere
   sequence `LIS REEL remaster v01` built for the vertical frame.

## Privacy and ownership

Use it on your own videos or material you are licensed to rework. `fetch` refuses until you record the basis
(`rights`), never uses browser cookies, never bypasses DRM, sign-in, age or membership gates, and refuses private
videos: use your YouTube Studio download or Google Takeout instead. Archives, thumbnails, captions, analysis and
media stay on your machine, in `FILM_EDITOR_HOME` and the project; none of it belongs in the skill's repository. Logs
record IDs, counts and states only (no descriptions, keys or cookies). Titles you browse are read by your agent's
model, like any metadata; frames and thumbnails follow the per-project viewing consent in [Privacy](privacy.md).

## Limitations

- yt-dlp follows YouTube's changes; when YouTube asks for sign-in or rate-limits, the tool stops and says so.
- The Data API backend gives dates, durations, captions flag and licence, but no stream formats (no `fetch` from it).
- Quality thresholds were calibrated on synthetic degradations; content such as grain, dithered gradients or flat
  graphics moves them (a clean animated film measured a bit-plane "noise" of 0.58, so the noise threshold is 0.75).
- Cut detection misses dissolves; reframing by edge energy does not know who matters.
- Upscaling interpolates; it cannot recover detail lost to a low-resolution upload.
- The Premiere path is generated and tested offline; live application is pending.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `yt-dlp is optional and not installed` | no yt-dlp | install it, or use `--backend api` / `--from-json` / `import` |
| `needs a JavaScript runtime` | recent YouTube extraction | install a runtime yt-dlp supports (e.g. deno) |
| `sign-in to confirm you are not a bot` / HTTP 429 | rate limiting | wait, then re-run with `--incremental` and a smaller `--page-size` |
| `refused: no authorisation recorded` | first download from this archive | `yt_archive.py rights --basis … --note …` |
| `private video` / `members-only` / `DRM` | not publicly accessible | Studio or Takeout download, then `yt_acquire.py import` |
| `verification FAILED` | truncated or corrupt download | re-run `fetch` (the bad file is set aside, never used) |
| `holds media without provenance` | a file already sits in the destination | it is never overwritten; check it and register it with `import` |
| dates or resolution missing in `list` | details not fetched yet | `discover … --details N` |
| Premiere will not import the file | VP9/AV1 in Matroska | `remaster.py mezzanine` |

## How it was tested

- **Takeout and catalogue:** synthetic ZIP/media fixtures exercise preflight, metadata, checksums, deduplication,
  resume and generated HTML safety. Run `python3 tests/test_takeout.py` and `python3 tests/test_catalogue.py`.
  These fixtures are not a substitute for reporting the actual local Takeout inventory and its unresolved assets.

- **Automated (CI):** `tests/test_youtube.py`, 24 cases. YouTube is **mocked** (a fake `yt-dlp` executable and a mock
  Data API on 127.0.0.1); Premiere is **simulated** (generated XML and apply lists checked against the connector's
  allow and deny lists); every media step is **real** ffmpeg on synthetic clips.
- **End-to-end smoke test, executed for real** on an openly licensed film (Big Buck Bunny, © Blender Foundation,
  CC BY 3.0, the official upload on the Blender channel), in a scratch folder outside the repository: discovery,
  selection, acquisition, assessment, faithful and creative plans, previews, export QA and source preservation. This is recovered historical verification recorded in the changelog; a new session must report its own executed checks. No Premiere step was executed.


### Browser-compatible archive previews

When an original uses ProRes, HEVC or another less portable codec, run `python3 scripts/archive_previews.py --project "/path/My Archive"` from the skill directory, then rebuild the catalogue. This creates cached H.264/AAC browsing copies at up to 960×540 in `.film-editor/archive/previews/`, keyed to the verified source checksum. The catalogue labels them as reduced-resolution browser previews; source media remains unchanged. These navigation copies are neither remasters nor publishing masters. Original H.264 with AAC/MP3 (or no audio) is used directly.
