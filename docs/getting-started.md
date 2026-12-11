# Getting started

This guide takes you from a fresh machine to a first editing session. Each step says how to check that it worked.

## 1. Prerequisites

| Need | For | Check |
|---|---|---|
| macOS (tested on Apple silicon) | Everything; Premiere and the Swift renderer are macOS-tested only | |
| Claude Code or Codex | Running the skill | Ask the agent which film skills it can see |
| Python 3.11+ | All scripts (standard library only) | `python3 --version` |
| ffmpeg and ffprobe | Analysis, audio, export QA | `ffmpeg -version` (`brew install ffmpeg`) |
| Adobe Premiere Pro (tested 26.3), [prmcp](https://github.com/zahediamrei/prmcp) and Node.js | Native Premiere route | `session.py connector --check` after setup |
| FableCut and/or Kdenlive/MLT | Independent editing and rendering | `splice.py doctor` |
| Swift / Xcode command-line tools (optional) | Motion-graphics renderer, frame OCR | `swift --version` |
| skia-python and NumPy (optional extras) | Raster rendering in `performance2d` and `episode_rituals` (PNG stills, video encodes) | `python3 scripts/optional_extras.py` or `splice.py doctor` |

The core needs no Python packages. The two optional extras are installed only for raster rendering, in the production's virtual environment, never globally: `python3 -m venv .venv && .venv/bin/python -m pip install skia-python numpy`, then run those scripts with `.venv/bin/python`. On Linux, skia-python also needs the system libraries `libegl1` and `libgl1`. Without them, those features refuse with this command and everything else, including SVG output, works.

Choose Premiere or the independent route. FableCut supplies editable timelines and proxy drafts, and Kdenlive/MLT renders original-media masters. Kdenlive/MLT can also stage a canonical plan directly. [Independent backend setup](../references/backends.md#independent-adapters-scriptsindependent_buildpy)

## 2. Install the skill

### Globally, from a clone (recommended for development and updates)

```sh
git clone https://github.com/rikilamadrid/splice87.git ~/src/splice87   # any location
cd ~/src/splice87
./install.sh
./install.sh status
```

`install.sh` creates links only:

```
~/.agents/skills/splice87     ->  your clone                      (Codex and other Agent Skills clients)
~/.claude/skills/splice87     ->  ~/.agents/skills/splice87       (Claude Code)
~/.agents/skills/splice and ~/.claude/skills/splice  ->  compat/splice
(optional) ~/.agents/skills/film-editor and ~/.claude/skills/film-editor  ->  compat/film-editor
```

| Option | Effect |
|---|---|
| `--claude-dir DIR` (repeatable) | Link into other Claude Code profiles, e.g. `--claude-dir ~/.claude --claude-dir ~/.claude-studio` |
| `--no-claude` | Only the shared `~/.agents/skills` link |
| `--legacy` | Add the optional `film-editor` links on a new install or profile. Default installs maintain existing links owned by this checkout. |
| `--no-legacy` | Skip legacy links during install or update. Uninstall still removes this checkout’s owned links. |
| `--replace-existing` | Move an older install that blocks a requested link to `~/.splice87/backups/`. |
| `--dry-run` | Show what would happen |

Run it again any time; it only reports what is already correct. Update with `./install.sh update` (a fast-forward `git pull`). Remove with `./install.sh uninstall`, which deletes only links that point to your clone.

### Globally, with the Skills CLI

```sh
npx skills add rikilamadrid/splice87 -g -a claude-code
```

Tested with `skills@1.9.1` (needs Node.js 22.20+). It copies the skill into Claude Code's skills folder; if `CLAUDE_CONFIG_DIR` is set, that folder is `$CLAUDE_CONFIG_DIR/skills`. Use the Skills CLI to update or remove that copy. Don't mix the two methods for the same agent.

### For one project only

From the film's project folder:

```sh
mkdir -p .claude/skills
ln -s ~/src/splice87 .claude/skills/splice87
```

Or let the skill do it, along with the connector and deny-list files (step 4).

### Upgrading from Film Editor

From your existing clone: `git pull && ./install.sh`, then, between sessions, `./install.sh migrate-home` to move
`~/.film-editor` to `~/.splice87` (the old path stays as a link, so recorded paths keep working). Productions need no
changes. Details: [1.12.1 release notes](releases/1.12.1.md).

### Check that it is loaded

From any folder, ask your agent "Which skills do you have for film editing?" or, in Claude Code, run `/splice87`. The agent should name `splice87`. If it doesn't, see [Troubleshooting](troubleshooting.md).

## 3. Connect Premiere Pro (Premiere route)

1. Install prmcp by following [its README](https://github.com/zahediamrei/prmcp). In Premiere, open **Window → Extensions → Premiere Connector**.
2. Record where the server lives, once per machine. This writes `~/.splice87/connector.json`:

   ```sh
   S=~/.agents/skills/splice87/scripts
   python3 $S/session.py connector --node "$(command -v node)" --server /path/to/prmcp/dist/server.js
   python3 $S/session.py connector --check      # "files present"
   ```

   Exit code 3 with "not configured" means no path is recorded yet. You can also use the environment variables `FILM_EDITOR_CONNECTOR_NODE` and `FILM_EDITOR_CONNECTOR_SERVER`.

## 4. Set up a film project

A project root is a folder with your `.prproj` or a `CLAUDE.md` describing the film. Start from the [sample project brief](../examples/project/CLAUDE.md), or open the agent in your intended working folder and ask it to start a new film. Run the following to install the project adapters for Premiere.

```sh
python3 $S/session.py link --project "/path/to/My Film"
python3 $S/session.py link --project "/path/to/My Film" --check
```

| Created in the project | Purpose |
|---|---|
| `.claude/skills/splice87` | link to the skill |
| `.claude/settings.json` | denies ten risky connector tools: arbitrary ExtendScript, save-as, close project, proxies, relink, scratch disks, metadata writes, third-party voice generation |
| `.mcp.json` | the `premiere-connector` server for Claude Code |
| `.codex/config.toml` | the same server and deny list for Codex |
| `AGENTS.md` | link to `CLAUDE.md`, so Codex reads the same instructions |

`link` never overwrites a file that differs. It prints `SKIPPED`, and you merge by hand, keeping the deny list.

Open your agent in the project folder. Claude Code asks once to approve the `premiere-connector` server.

## 5. Your first session

Say "resume", or describe what you want. On a first run the agent:

1. reads `CLAUDE.md` and `editing/state.md` (created as the work goes on);
2. checks the session register. The first time in an environment, it asks whether this account may be used for film work, and records your answer;
3. checks the selected backend and storage. For Premiere, `session.py startup` confirms the project and connector, tests the deny list and takes an exclusive lease. For independent editing, the backend dispatcher checks the declared local tools and takes the project lease for builds;
4. tells you where things stand and suggests the next stage.

A small first task that touches nothing in Premiere:

> Catalogue the footage and show me the five clips you would build an opening around, with your reasons.

The analysis cache goes to `<project>/.film-editor/analysis/`, never into the footage folder.

## 6. Your taste, kept between films

`~/.splice87/` (or `$FILM_EDITOR_HOME`) holds what the agent learns about you:

| File | What |
|---|---|
| `working-preferences.md` | How you like the work run; add `Name: …` to be addressed by name |
| `creative-profile.md` | Visual and editorial taste |
| `sonic-profile.md` | Sound preferences and your approved reference mix |
| `library/` | Reference films you have saved, with analysis |

The agent proposes additions when you say something that sounds lasting, and writes them only with your agreement.
