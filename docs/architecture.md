# Architecture

SPLICE87 has four layers. Each one is replaceable without touching the others.

```mermaid
flowchart TB
  subgraph agent[AI agent: Claude Code, Codex, …]
    model[Language model]
  end
  subgraph skill[SPLICE87 skill: this repository]
    direction LR
    entry[SKILL.md<br/>principles · routing · rules]
    refs[references/<br/>craft · workflow · Premiere · QA]
    scripts[scripts/<br/>analysis · audio · QA · motion · session]
    assets[assets/<br/>templates · harness adapters]
  end
  subgraph ext[External, installed separately]
    conn[premiere-connector MCP<br/>prmcp + Premiere panel]
    pr[Adobe Premiere Pro]
    ff[ffmpeg / ffprobe]
    sw[Swift · CoreText · AVFoundation]
  end
  data[(~/.splice87/<br/>your taste, register, leases)]
  proj[(Film project<br/>editing/ · .film-editor/ · footage read-only)]

  model --> entry --> refs
  model --> scripts
  model --> conn --> pr
  scripts --> ff & sw
  scripts --> proj
  scripts --> data
  model --> data & proj
```

## 1. Creative direction and editorial judgement

`SKILL.md` is always in context when the skill is active. It is short: who decides what, the session-start checks, the stage table, and the rules that never bend. It routes to `references/`, which the agent reads only when a task needs them (progressive disclosure):

| Reference | Used for |
|---|---|
| `workflow.md` | the 13 stages, their gates and how to enter mid-way |
| `craft.md`, `advanced-craft.md`, `editorial-vocabulary.md` | story, shot grammar, pacing, structure devices, transitions and when not to use them |
| `creative-intelligence.md`, `creative-languages.md`, `creative-radar.md`, `creative-library.md`, `creative-reference.md`, `creative-review.md` | treatments that differ in kind, reference analysis, independent review |
| `sound-and-music.md`, `sound-design.md`, `sound-mixing.md`, `audio-aware-editing.md` | music editing, audio roles, mixing and the audio gate |
| `motion-design.md`, `publication.md` | titles, graphics, thumbnails and metadata |
| `youtube-remastering.md` | published films: archive discovery, sources and provenance, assessment, the three remastering modes, previews, Premiere packages, social editions |
| `subject-and-action.md` | the right person on screen and in frame, moments found from sound, action montages, eyelines, cutaways, compositions |

## 2. Premiere operations

`references/premiere.md` is the operating manual for the connector: verified recipes, track layout, versioning, checkpoints and the failures each rule came from. `references/capability-matrix.md` records which techniques were demonstrated, which are verified and which are unverified. The agent checks it before promising anything.

The connector is an MCP server ([prmcp](https://github.com/zahediamrei/prmcp)) that talks to a CEP panel inside Premiere over a local WebSocket (port 8095). SPLICE87 doesn't include or modify it; it only configures how a project reaches it:

- `assets/harness/mcp.json` and `codex-config.toml` are templates. `session.py link` fills them with this machine's paths from `~/.splice87/connector.json`.
- `assets/harness/claude-settings.json` is the deny list for the ten tools the skill must never call.

## 3. Generic media tooling

Scripts in `scripts/` use the Python standard library, plus ffmpeg/ffprobe or Swift. They have no package dependencies, so there's nothing to `pip install`.

| Script | Does |
|---|---|
| `analyze_footage.py` | cached technical catalogue, downscaled frames, contact sheets, near-duplicates |
| `music_analysis.py`, `music_measure.py`, `click_track.py` | tempo, phrases, sections, splice measurements, click track for a music map |
| `audio_profile.py`, `audio_qa.py`, `audio_xml.py` | cached audio profiles, passage loudness and problems, listening-feedback log, FCP XML audio sequences |
| `reference_fingerprint.py` | pacing and structure fingerprint of a reference film |
| `verify_export.py` | independent delivery QA of an export |
| `storage.py` | disk tiers, estimates, post-export housekeeping plans |
| `motion_render.swift`, `ocr_frames.swift` | titles and graphics as PNG/ProRes 4444 with alpha; on-frame text detection |
| `edit_build.py`, `render_match.py` | editorial intent to plan and FCP XML with source-duration validation; shot-by-shot render match and edge scan |
| `frame_sample.py`, `vision_dense.swift`, `frame_track.py` | single-pass analysis frames; person and face boxes; whole-shot coverage and subject-aware reframes |
| `sound_events.swift`, `action_events.py` | sound-event timeline; cheer and laughter moments, drafted montage runs |
| `yt_archive.py`, `yt_acquire.py`, `remaster.py` (`yt_common.py`) | YouTube archive manifest, search and recommendations; source recovery, authorised acquisition and provenance; assessment, mode plans, FFmpeg previews, Premiere packages (yt-dlp optional) |
| `subject_qa.py`, `vlm_client.py` | per-window subject verdicts, protected corrections, cut QA; polite client for an optional local VLM |

## 4. Environment, safety and verification

`session.py` keeps a shared record that cooperating agent sessions read before acting:

- **Register:** which harness, config folder and account the director has authorised for film work.
- **Leases:** one session holds a project; one session machine-wide may edit Premiere. Each claim gets a generation number, so a paused session notices when it has lost ownership.
- **Handoff:** moving work between accounts or harnesses, including what may still be running.
- **Adapters:** the project files described above.

It is a cooperative record, not a security boundary. The hard boundaries are the harness deny list and the agent's own rules.

Verification is part of each step, not a separate phase. After a mutation the agent re-reads `get_timeline_clips`. Transitions are checked with `get_transitions`, frames with `export_frame`, and exports with `verify_export.py` and the audio gate.

## Where state lives

| What | Where | In this repository? |
|---|---|---|
| Skill code and knowledge | the clone | yes |
| Your taste, register, leases, connector paths | `~/.splice87/` | never |
| A film's decisions, notes, state | `<project>/editing/` | never |
| Analysis caches, frames, QA output | `<project>/.film-editor/` | never |
| Original media | your footage folder, read-only | never |
| YouTube archive manifests and analysis proxies | `~/.splice87/archives/youtube/` | never |
| Acquired and recovered sources for a remaster | `<project>/00 - Source/`, read-only | never |

## Adobe department adapters (Phase 3 candidate)

The existing Premiere connector remains the only timeline bridge. Typed `adobe_ae.py` / `adobe_ps.py` recipes generate fixed JSX from bounded data; their runners regenerate source before execution. `adobe_common.py` invokes the installed app interface, serializes operations with an OS file lock and records the existing session holder format under `<data home>/leases/<app>.json`. `session.application_lease_path()` preserves the legacy Premiere lease path. An uncertain app lease is never stolen by age or dead PID: Adobe may still be working after its caller exits. Inspect and coordinate recovery manually.

`adobe_render.py` uses the saved native render queue and `aerender`, with conservative storage reservation, no overwrite and output decoding. It remains experimental until a native render is observed. `adobe_delivery.py` records externally submitted AME jobs and independent output verification. It does not duplicate Premiere exports or claim host progress. Generated assets use the shared derived-asset dependency sidecar, while Studio reads additive registry entries. No cleanup engine, release or global install changes belong to this adapter.
