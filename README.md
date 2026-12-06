<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/branding/banner-dark.svg">
  <img src="docs/branding/banner-light.svg" alt="SPLICE 87 — Cut from a different frame." width="100%">
</picture>

# SPLICE 87

*Cut from a different frame.*

An autonomous creative studio for filmmaking, art direction, motion graphics, sound design and visual storytelling.

[![Release](https://img.shields.io/github/v/release/rikilamadrid/splice87?color=BD3D27&labelColor=15130F)](https://github.com/rikilamadrid/splice87/releases)
[![CI](https://github.com/rikilamadrid/splice87/actions/workflows/validate.yml/badge.svg)](https://github.com/rikilamadrid/splice87/actions/workflows/validate.yml)
[![License: MIT](https://img.shields.io/github/license/rikilamadrid/splice87?color=777777&labelColor=15130F)](LICENSE)

## What it is

SPLICE 87 is an open-source [Agent Skill](https://agentskills.io). Install it into an agent such as Claude Code or Codex and the agent works like a small film studio. It:

- reads your footage and photographs;
- proposes a visual language for this film;
- cuts the film in **Adobe Premiere Pro**;
- designs maps, titles and motion graphics, chooses its transitions and plans its sound;
- checks every claim and every export against the evidence;
- tidies up the production when you are done.

You stay the director. SPLICE 87 proposes, explains each choice in terms of story and feeling, and waits for your approval before anything important. Your original media is never modified.

It was formerly called **Film Editor**. Existing `/film-editor` links keep working. New installs can opt in with `./install.sh install --legacy`.

## Install

You need macOS, Python 3.11+, `ffmpeg`, and an Agent Skills client (Claude Code; Codex discovers the skill from `~/.agents/skills`). For timeline editing, also Adobe Premiere Pro with the [prmcp](https://github.com/zahediamrei/prmcp) connector.

```sh
git clone https://github.com/rikilamadrid/splice87.git
cd splice87
./install.sh            # links splice87 and the splice command alias
./install.sh status
```

Update later with `./install.sh update`. In Claude Code, type `/splice87` or simply describe the film you want. Premiere setup, project-only installs and other agents: [Getting started](docs/getting-started.md).

## Make a film

Open your agent in the folder that holds your material and describe what you want:

> Create a cinematic travel film from these photographs and videos.

SPLICE 87 catalogues the material without touching the originals, proposes an art direction and a structure, and asks before it cuts. It then builds the edit in Premiere, with maps, titles and graphics in a style chosen for this film, music cut on phrases and designed sound, and verifies the export.

Or use the commands. "Start" asks a few plain questions (what, whose, which moments, what to leave out) and keeps the answers as the film's brief; skip any of them and it chooses for you. Pick autopilot, director or expert for how often it stops to ask; the safety and fact checks stay the same.

| Claude Code | Codex | Plain language |
|---|---|---|
| `/splice start` | `$splice start` | "Start a new film" |
| `/splice status` | `$splice status` | "Where are we?" |
| `/splice resume` | `$splice resume` | "Resume" |
| `/splice doctor` | `$splice doctor` | "Check my setup" |
| `/splice help` | `$splice help` | "What can you do?" |

`/splice87 <verb>` and `$splice87 <verb>` work too. Details: [Studio Experience](references/studio-experience.md).

## Revise it

Talk about the film, not the software:

> Make the opening more energetic and improve the soundtrack.

Each revision is a new version (`v02`, `v03`, …) on a copy of the sequence. Earlier versions stay until you approve one. Say "resume" in a later session and it continues from where you left off.

## Approve a version

> I like this version. Keep it and clean up the previous ones.

SPLICE 87 marks the version as approved, then shows what it could remove — superseded exports, old timelines, failed builds, outdated graphics, temporary previews — and how much space that recovers, measured from your actual project. Your approved film, source media and everything the approved version depends on stay protected. Nothing is removed until you say yes, and everything removed goes to the Trash with a recovery manifest.

## Finish, archive and clean up

> This is the final cut. Archive it and clean up the production.

SPLICE 87 checks the delivery package (final videos, thumbnail and cover, publication texts, credits and licences) and proposes a closeout with one of three retention profiles:

| Profile | Keeps | For |
|---|---|---|
| **Final cut** (default) | Final films and covers, the editable project reduced to the approved sequences with everything needed to reopen and re-export them, originals, licences and QA records | Most finished films |
| **Full archive** | Everything meaningful, including production history; removes only caches and temporary files | Films you may revisit deeply |
| **Playback only** | Final films, covers and publication documents | Exceptional; asks separately, because it ends timeline re-editing |

Original footage and photographs are never removed by cleanup. Other useful requests: "Show me what is taking up space", "Clean up the experiments", "Clean up without touching originals". Details and safeguards: [Cleanup and archiving](references/cleanup.md).

## Creative capabilities

SPLICE 87 considers these on its own during every film. You do not need to ask for maps, transitions or sound design.

- **A visual language per film.** A style library of 14 styles (Swiss motion, archive light table, risograph, newsreel, art deco, double exposure, vintage collage, map explainer and more) is composed into the film's art direction. You can borrow typography, palette, motion or texture from other styles, and preview cheap style frames before anything is built. Six identity families and a style history keep two films from looking the same.
- **Motion graphics that arrive and leave on purpose.** 17 components: titles, lower thirds, chapters, counters, route maps, globe arrivals, region highlights, map windows, photo cards and stacks, kinetic words timed to speech, type behind the subject, and 2.5D cut-out depth. Every title has an entrance, a hold and an exit chosen from the film's tone and checked for reading time.
- **Photographs and footage as compositions.** These include editorial, then-and-now, scrapbook, polaroid and contact-sheet layouts with subject-safe crops. Video clips play inside photo frames, and Apple Vision finds the subject for a cut-out.
- **Maps that inform.** Natural Earth data with six treatments (editorial, atlas, documentary, postcard, infographic, topographic). Routes are drawn as actual only when the path is known; otherwise they are marked symbolic.
- **Joins chosen from evidence.** Measured camera motion, brightness, colour, sound and story decide between a cut and 20 other transitions; a cut wins unless something is clearly better. The chosen whip, zoom, wipe, dissolve, dip, photo-to-video or freeze is rendered, with its sound in sync.
- **Sound with a reason.** Every designed cue is anchored to a picture event with its timing, gain, fades and frequency treatment. Location audio stays separate and editable. Picture, graphics, music beats and sound share one timeline, and cue placement is verified.
- **Discovery that costs little.** `creative_recipes.py find` offers at most five techniques that the available media supports (from 43 recipes and 57 technique cards). An optional procedural web backend (your installed Chrome) renders deterministic typography and overlays.

Each capability states its evidence: documented, implemented and tested, rendered and looked at, or verified in the Adobe application. See [Creative Lab](references/creative-lab/README.md), [Capabilities](docs/capabilities.md), [motion kit](references/motion-kit.md), [technique library](references/techniques/INDEX.md), [SPLICE 87 Studio](references/studio.md), [Film Vault](docs/film-vault.md) and [YouTube archive](docs/youtube-archive.md).

## Production integrity

The film is checked as a film, not only as a file:

- **Native builds:** a host-memory gate, verified checkpoints, mandatory saves and targeted repair.
- **Media:** a preflight before any import, and picture presence on the timeline and in the export.
- **Story:** plan QA (cropped details, obstructed titles, reading time) and creative reviews bound to the exact export.
- **Facts:** claims (dates, places, people) checked against the media's own evidence before assembly and delivery.
- **Delivery:** the brief checked against what was found, whole-stream audio measurement, and retention that keeps the latest validated version plus one rollback.

## Supported applications

| | Status |
|---|---|
| Claude Code on macOS | Tested |
| Codex | Skill discovery verified (`~/.agents/skills`); production use not yet tested |
| Other Agent Skills clients | Supported by design, not tested |
| Adobe Premiere Pro 26.3 via [prmcp](https://github.com/zahediamrei/prmcp) | Tested; required for timeline editing |
| ffmpeg / ffprobe, Python 3.11+ | Required for analysis, audio and QA |
| Swift (Xcode command-line tools) | Optional; motion graphics, Vision subject masks and OCR on macOS |
| After Effects, Photoshop | Seven capabilities verified natively (kinetic type, type stagger, lower-third reveal, parallax depth, editorial covers, masked collage); others experimental |
| Illustrator | Not supported yet |
| Google Chrome + `playwright-core` | Optional procedural web backend; never downloads a browser |

Without Premiere, SPLICE 87 still analyses material, plans the film, renders graphics and checks exports, and says plainly that it cannot edit a timeline. More: [Integrations](docs/integrations.md) · [Compatibility](docs/compatibility.md) · [Privacy](docs/privacy.md) · [Architecture](docs/architecture.md) · [Troubleshooting](docs/troubleshooting.md).

## Privacy

Scripts run locally and originals are read-only. Your agent is usually a cloud model, so anything it reads — a frame, a contact sheet — goes to its provider; viewing frames needs your consent per project. Your preferences live in `~/.splice87/`, never in this repository.

## Licence

MIT © 2026 Ricardo Lamadrid · A Lamadrid Labs project · [Brand assets](docs/branding/README.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

Some style records adapt material from [Lemo-Opuscar](https://github.com/lemomo-ai/lemo-opuscar) by Lemomo (LemoLab), taken from its last all-MIT version; see [third-party notices](LICENSES/THIRD-PARTY.md). SPLICE 87 is independent and not affiliated with Adobe, Apple, Anthropic, OpenAI or LemoLab. Premiere Pro is a trademark of Adobe. The Premiere connector is [prmcp](https://github.com/zahediamrei/prmcp) (MIT), a separate project.
