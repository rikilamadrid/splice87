<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/branding/banner-dark.png">
  <img src="docs/branding/banner-light.png" alt="SPLICE87. Cut from a different frame." width="100%">
</picture>

# SPLICE87

*Cut from a different frame.*

SPLICE87 is an open-source Agent Skill that gives Claude Code and Codex a filmmaking studio. It discovers footage, proposes an editorial and visual direction, builds an editable cut, and prepares a verified delivery. You direct the film and approve the creative decisions.

- **Editorial and research.** Catalogue camera media and Apple Photos, search long archives by source range, and build a story from verified footage and facts.
- **Art direction and motion.** Design maps, titles, photo compositions and animated transitions around the story. Check title hold and framing in each delivery format.
- **Music and sound.** Build around phrases and location audio, place effects against picture events, and measure loudness and peaks. Listening review records what the audience actually hears.
- **Review and delivery.** Review the actual export with playable source evidence, preserve version history, and verify a package before archival. [Capabilities and evidence](docs/capabilities.md)

## Install and start

Use macOS, Python 3.11+, FFmpeg and ffprobe, and either Claude Code or Codex. The editor and optional graphics tools depend on your route.

```sh
git clone https://github.com/rikilamadrid/splice87.git
cd splice87
./install.sh
./install.sh status
```

Open your agent in the film folder and say **“Start a new film.”** The brief records the story, available media, deliverables and exclusions. Use `./install.sh update` between productions. [Setup, editor connections and legacy installs](docs/getting-started.md)

| Use | Claude Code | Codex |
| --- | --- | --- |
| Start the brief | `/splice start` | `$splice start` |
| Check tools and storage | `/splice doctor` | `$splice doctor` |
| See progress or resume | `/splice status`, `/splice resume` | `$splice status`, `$splice resume` |
| Explore the studio | `/splice help` | `$splice help` |

Natural language works throughout. **Autopilot** asks fewer questions, **Director** pauses for creative decisions, and **Expert** exposes the most control. All modes keep the factual, safety and delivery checks. [Commands, modes and approvals](references/studio-experience.md)

## Choose an editing route

| Route | What you get |
| --- | --- |
| **Premiere Pro + prmcp** | Native Premiere timelines and exports under a dedicated application lease. |
| **FableCut + Kdenlive/MLT** | An editable FableCut timeline, optional review proxies and original-media masters through MLT. Supported saved edits transfer back into the production model on request. |
| **Kdenlive/MLT** | A canonical plan staged as a `.kdenlive` project, rendered with `melt` and checked against the source. |
| **Optional departments** | Swift on macOS for motion graphics, Vision and OCR. Supported After Effects and Photoshop recipes have their own integration requirements. The [Blender pilot](references/blender-pilot.md) verifies editable Grease Pencil scenes and alpha handoffs on a generated fixture. |

The production keeps its media identities, editorial plan and QA outside the editor. Each backend declares what it can build and verify. Live bidirectional editor sync and Kdenlive GUI reopening are unverified. The guided hand-off runs the independent route and can accept verified build and export receipts from the exclusive Premiere operator. The native guided path still needs a director-led acceptance run. [Backend capabilities and limitations](references/backends.md) · [Compatibility](docs/compatibility.md)

## From brief to archive

```mermaid
flowchart LR
    A["Brief and discovery"] --> B["Art direction and plan"]
    B --> C["Editable cut"]
    C --> D["Export and creative review"]
    D --> E["Director approval"]
    E --> F["Verified delivery and archive"]
    D -->|Revision| C
```

Keep a production and its working media on a named storage root. When a registered external root is unavailable, the workflow reports the blocker and requires recovery of that root. The Film Vault stores verified archival copies. A separate local data home holds preferences, caches and connection settings. [Storage and recovery](references/storage.md) · [Film Vault](docs/film-vault.md) · [Privacy](docs/privacy.md)

## See what has been verified

- A 220-second hybrid workflow re-opened a relocated FableCut project, transferred a saved title revision and rendered the updated master from hash-verified originals. [Hybrid acceptance record](https://github.com/rikilamadrid/splice87/issues/72#issuecomment-7445979612)
- The independent guided workflow reached verified delivery and archive with real MLT. Tests also cover an interrupted render, resume and stale approvals. The disposable Premiere campaign still has outstanding checks for sequence retention, connector readback and memory use. [Release evidence](docs/releases/1.25.0.md) · [Native acceptance plan](references/native-acceptance-plan.md)

[Architecture](docs/architecture.md) · [Production workflows](docs/workflows.md) · [YouTube archive and remastering](docs/youtube-archive.md) · [Contributing](CONTRIBUTING.md) · [Identity guide](docs/branding/README.md) · [MIT licence](LICENSE)
