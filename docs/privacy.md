# Privacy and safety

## Your media

- **Originals are read-only.** The skill never modifies, moves, renames, re-encodes or deletes source media. Analysis output goes to `<project>/.film-editor/`, and `analyze_footage.py` refuses a cache inside the footage folder.
- **Your project is protected.** Before an editing session the `.prproj` is copied to a dated backup and the sequence is duplicated. Work happens on the copy. Sequences marked `APPROVED` are never edited, and exports are never overwritten. The agent asks before saving over your main project file.
- **One editor at a time.** A lease lets only one agent session edit Premiere. A session that finds another one active works read-only and tells you.
- **Risky tools are denied.** Each project's adapter blocks arbitrary ExtendScript, save-as, close project, proxies, relinking, scratch disks, metadata writes and third-party voice generation.

## Local tools, cloud agents

The scripts run on your machine, but **local processing does not mean the output stays local**. Most agents run on a cloud model. Anything the agent *reads*, such as a JSON catalogue, a downscaled frame, a contact sheet, a transcript or a timeline listing, is sent to that model's provider under your account's terms.

So the skill separates:

| Kind | Default |
|---|---|
| Measurements and metadata (durations, loudness, colour tags, timeline structure) | Read by the agent as part of normal work |
| Frames, contact sheets, thumbnails | **Not viewed** until you approve it for this project **and** this environment (account and harness). The approval is recorded in the project's `editing/state.md`; a yes in one environment does not carry to another |
| Original video and audio files | **Never uploaded** by the skill |
| Exports to `export_frame` | Written to disk (`returnImage: false`), never returned inline by default |

Approve per project and say what's in scope, for example: "Downscaled frames and contact sheets are fine for this film; keep anything from the bedroom footage out." In an employer's or client's environment, the default is no.

## Apple Photos

- `photos_import.py` reads your Photos library through osxphotos only when you run it, and only for the date window or album you name. `inspect` downloads nothing; `import` asks Photos to download iCloud-only originals of that selection from your own iCloud library.
- Exported originals, JSON sidecars (which can hold people, places and descriptions) and the manifest stay in the project, never in this repository. Viewing frames from them follows the same consent as any footage.
- `media_catalog.py`, `photos_verify.py` and the triage, deep-sheet and transcription scripts keep their catalogue, index, sheets and transcripts in `<project>/.film-editor/` or the data folder (private files; the catalogue writers refuse a path inside this repository). Privacy holds keep an asset's frames, captions, people and transcripts out of any agent session. Descriptive metadata (people, places, albums, captions) and transcript text reach a session only with an approval for that environment that names them (`references/media-intelligence.md`).

## Published films (YouTube)

- Google Takeout import is local and needs no account connection. Keep ZIPs, extracted media, the manifest, raw metadata and thumbnails outside this public repository. The standalone catalogue embeds personal metadata and links to local media; it is not an anonymised or publishable example.
- Open the catalogue as a local file. If a server is necessary, bind to `127.0.0.1` and stop it after use; do not expose the production root to a network or public host.
- Exact duplicates are detected by media checksum; different edits or near-duplicates require review. Missing metadata stays unknown. Archive integrity does not prove all Takeout parts were supplied.

- Discovery reads public metadata only. Titles and descriptions you browse are read by the agent like any metadata; descriptions are printed only on request.
- Downloads need a recorded authorisation (your own videos, a licence, or permission), never use browser cookies and never bypass DRM, sign-in, age or membership gates. Private videos come from your YouTube Studio download or Google Takeout.
- Archives live in `~/.splice87/archives/youtube/`; acquired media, thumbnails, captions and analysis stay in the project. Logs hold IDs, counts and states, never keys, cookies or descriptions. An API key is redacted from every message.
- Thumbnails and representative frames are images of your films: the same viewing consent applies as for frames.

## Your data and the skill

- Your preferences, taste, sonic profile, reference library, session register and connector paths live in `~/.splice87/` (or `$FILM_EDITOR_HOME`). A film's decisions and notes live in its project folder. Neither is ever part of this repository.
- The skill keeps no film state in a harness's memory or config folder. The harness still keeps its own conversation transcripts there, which the skill can't prevent.
- Profile files change only with your agreement.

## Dependencies

- Installing SPLICE87 installs nothing else and grants no permissions.
- The agent asks before installing anything or changing an application or security setting.
- Scripts use the Python standard library plus ffmpeg and Swift; there are no package dependencies to audit.

## Reporting a problem

See [SECURITY.md](../SECURITY.md).
