# Capabilities

What SPLICE87 can do today, and how well each part is verified. The [README](../README.md) is the short version.

## Capability status

| Area | What the agent does | Status |
|---|---|---|
| Creative direction | Brief, three treatments that differ in kind, openings and endings designed as deliverables, creative review of exports | Verified in production |
| Footage discovery | Technical catalogue with downscaled frames, contact sheets and near-duplicate groups; shot catalogue with your notes | Verified (`analyze_footage.py`) |
| Story and editing | Paper edit, rough and fine cuts, J/L-cuts, pacing passes, alternates on cloned sequences | Verified in Premiere 26.3 |
| Music-driven editing | Tempo, phrase and section maps; cutting on phrases, not every beat; music edits measured at the splice | Verified (scripts); listening stays with you |
| Motion graphics and type | Titles, chapter cards and lower thirds rendered as ProRes 4444 with alpha, eased keyframes, safe areas | Verified on macOS (Swift renderer) |
| Creative intelligence by default | Per-film creative direction and art direction, technique cards chosen by narrative job (and the ones left out), a gate before the paper edit, a style history so films don't repeat a look | New in 1.11 (`creative_direction.py`, `technique_search.py`, `references/techniques/`) |
| Maps, annotation and archive motion | Globe arrivals, route maps from Natural Earth (actual or declared symbolic), region highlights, map windows onto footage, hand-drawn annotations, document read-alongs, photo cards and stacks, in six distinct style families | New in 1.11 (`motion_kit.py`, `geodata.py`); demonstrated in a plan-rendered film; Premiere build pending |
| Designed sound for graphics | Original generated SFX placed from each graphic's cue sheet; quiet, spaced, humanised | New in 1.11 (`sfx_synth.py`, `sfx_cues.py`); measured, not heard |
| Colour | Rec.709 SDR delivery, HLG sources conformed with Premiere's SDR Conform, colour-tag checks | Verified on one production's HLG sources |
| Sound | Tracks organised by function, designed transitions, passage-by-passage loudness, audio gate | Verified (scripts and FCP XML import) |
| Voice Lab narration | A consenting person's own voice, cloned locally (Qwen3-TTS, Chatterbox via MLX): recording kit, validated ingest, blind auditions, narration by scene and paragraph, single-paragraph regeneration, 48 kHz PCM export with subtitles for Premiere | New: generation measured on synthetic reference voices; awaiting a voice owner's listening approval (`voice_lab.py`, [`references/voice-lab.md`](../references/voice-lab.md)) |
| Distribution Studio | One engine for many isolated brands on YouTube and Instagram: guided onboarding, legal pages, approvals bound to exact files, idempotent scheduled publishing, emergency stops, reconciliation, readings and growth reports, reversible migration of an existing studio | New: tested against simulated platforms, and against copies of real ledgers and collections. Not yet run on a live account (`distribution_studio.py`, [`docs/distribution-studio.md`](distribution-studio.md)) |
| Platform versions | YouTube 16:9 and Reels 9:16 (native portrait footage first) | Verified; square 1:1 specified and checked by QA, not yet produced |
| People and action | Who is on screen per used window (attributes, never recognition), the director's protected corrections, subject QA for a cut, whole-shot framing and subject-aware reframes, moments found from cheers and laughter, action montages, eyeline and cutaway search | Verified in two personal productions; optional local VLM and macOS detectors |
| Plan-built cuts | Editorial intent to FCP XML (diptychs and triptychs, J-led sound, delayed picture, peak cap per shot), source ranges validated against the media, render checked shot by shot | Verified in Premiere 26.3 (`edit_build.py`, `render_match.py`) |
| Published films | Takeout ZIP import, standalone visual library, optional URL discovery and authorised acquisition, source recovery, measured assessment, three-mode plans, labelled previews and Premiere packages | Local import/catalogue tested with synthetic fixtures; URL/remaster evidence below; live Premiere remaster application pending |
| Film Vault | External-volume registration, copy-first archive/restore, checksum verification, offline dependency reports, incremental Takeout and unified catalogue | Local tools; synthetic test evidence and production-specific migration reports; Premiere reopening separate |
| Delivery | Export presets, `verify_export.py` QA, publication package (default YouTube thumbnail and Instagram cover on real frames of the finished film, titles, rights note) | Verified (export QA); publication package documented |

Each Premiere technique's exact status is in [`references/capability-matrix.md`](../references/capability-matrix.md). Features in development are listed in the [roadmap](roadmap.md), not here.

## Production lifecycle and cleanup

Version approval, final-cut closeout with three retention profiles (final cut, full archive, playback only), fail-closed apply, verification and recovery (`scripts/cleanup.py`). New in 1.12; tested on synthetic productions. Commands and safeguards: [`references/cleanup.md`](../references/cleanup.md).

## How it works

```mermaid
flowchart LR
  you([You, the director]) --> agent[AI agent<br/>Claude Code]
  agent -- loads on demand --> skill[SPLICE87 skill<br/>SKILL.md + references]
  agent -- runs --> scripts[Local scripts<br/>Python · Swift · ffmpeg]
  agent -- MCP --> conn[premiere-connector<br/>prmcp, separate install]
  conn --> pr[Adobe Premiere Pro]
  scripts --> media[(Your media<br/>read-only)]
  scripts --> qa[Verification<br/>catalogues · audio gate · export QA]
```

- **Agent:** the model and harness you already use. SPLICE87 does not include a model.
- **Skill:** `SKILL.md` (always loaded when relevant, under 150 lines) routes to 25 focused [`references/`](../references) loaded only when a task needs them.
- **Scripts:** standard-library Python, Swift on macOS, and `ffmpeg`. They run on your machine.
- **Connector:** an MCP server plus a Premiere panel, installed and licensed separately.
- **Verification:** after every timeline change and every export, the agent re-reads or measures before reporting.

Details: [Architecture](architecture.md).

## Integrations

| Integration | Purpose | Required? | Status |
|---|---|---|---|
| Adobe Premiere Pro | The editing application | For timeline work | Tested on 26.3 (macOS) |
| [prmcp](https://github.com/zahediamrei/prmcp) (`premiere-connector`) | MCP tools for Premiere: edit, keyframe, transition, caption, export, export frames | For timeline work | Tested |
| ffmpeg / ffprobe | Analysis, audio measurement, export QA | Yes | Tested (macOS, Linux CI) |
| Swift (Xcode CLT) | Motion-graphics renderer, frame OCR, person/face and sound-event detectors | Optional | Tested on macOS |
| llama.cpp + a local vision model | Attribute and per-frame questions for subject checks, eyelines and cutaways | Optional | Tested in production |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp) | YouTube archive discovery and authorised acquisition | Optional | Tested (2026.08.19) |
| YouTube Data API v3 (your key) | Archive discovery without yt-dlp | Optional | Tested against a mock server |
| [osxphotos](https://github.com/RhetTbull/osxphotos) | Apple Photos import by date window or album, with iCloud originals downloaded for that selection | Optional (macOS) | Tested with a mocked osxphotos |
| Apple Photos catalogue and on-demand iCloud originals (`media_catalog.py`, PhotoKit) | Catalogue a large library from metadata (people, albums and places with optional osxphotos), triage from previews, fetch only selected originals with estimate, storage gate and resume | Optional (macOS) | Tested with a fake PhotoKit helper; workflow validated in one production with osxphotos |
| whisper.cpp | Local multilingual transcription with timestamps and uncertainty flags (`transcribe.py`), lyric matching (`song_manifest.py`) | Optional | Tested with a fake whisper-cli; validated on real speech in one production |
| Discovery by place and person beyond osxphotos metadata, per-cut retrieval | Find media by place or person; fetch only what a finished cut uses | Optional | In development |

Installing SPLICE87 installs none of these and grants no permissions. Purpose, platforms, permissions and privacy for each: [Integrations](integrations.md).
