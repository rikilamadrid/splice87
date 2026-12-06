# Studio Experience

A guided way in for someone with no filmmaking, Adobe or engineering background, without taking control away from a professional. One router, `scripts/splice.py`, sits on top of the existing scripts; it orchestrates nothing itself. Phases, leases, storage and lifecycle stay with `scripts/session.py`, `scripts/lifecycle.py`, `scripts/storage.py` and `scripts/production_roots.py`, which it reads.

## Commands

| Verb | What it does | Status |
|---|---|---|
| `start` | create or continue the production brief; prints the next question | automated |
| `answer KEY [--] VALUE`, `skip KEY [--force]`, `brief show` | record an answer (`--` before one starting with `-`), take a default (refused over the director's own answer without `--force`), show the brief | automated |
| `status` | production, phase, done work, review exports, open decisions, resources, blockers, one next action | automated |
| `resume` | what is skipped because it is done, then the next step | automated |
| `doctor` | install currency, tools, Adobe apps and leases, the web backend, storage and a proposal | automated |
| `inspire` | a reasoned style menu from the brief (`scripts/creative_styles.py` suggest) | automated |
| `update` | install currency and the update command; never runs it | automated |
| `help` | the syntax for this host and every verb | automated |
| `import`, `edit`, `review`, `export`, `archive` | prints the plain-language request and the existing scripts to use | guided by the agent |

| Host | Explicit form |
|---|---|
| Claude Code | `/splice <verb>` (alias skill `compat/splice`, linked by `install.sh`) or `/splice87 <verb>` |
| Codex | `$splice <verb>` or `$splice87 <verb>` |
| Anything else | plain language ("start a new film", "where are we?", "resume") |

The host is detected the way `session.py` detects the harness (process ancestry, then `CLAUDECODE` / `CODEX_*`). A form is offered only when that skill is linked for the host and resolves to this checkout (a foreign `splice` skill is never advertised); otherwise, and on an unknown host, plain language. `install.sh` links the Claude Code alias only when `~/.agents/skills/splice` is ours. `SPLICE87_HOST` overrides detection (tests).

Every verb works on the director's production folder (`--project`, default the current folder); the skill checkout itself is refused, and the alias stub always passes `--project`.

## First run and doctor

First use is the absence of `studio-experience.json` in the data home; only `start` writes it (`doctor` only reads, and probes mounted volumes in a thread with a timeout, so a stale network drive cannot hang it). `doctor [--json] [--deep]` always exits 0 and says what each missing piece means for the director ("without Premiere I can plan, analyse your material and render graphics, but not cut a timeline"). Adobe leases are read, never taken. Storage comes from `production_roots.py` and `storage_plan.py`; when no production root is configured it proposes one from the drives actually mounted (the external one with most free space, else the internal disk), never a hard-coded volume name, and records nothing until the director agrees. `--deep` also starts the browser for the web backend probe.

## Onboarding and the brief

`start [WORDS] [--project ROOT] [--mode M]` discovers what it can first (folders with photos, videos and archives under the project; Apple Photos is never listed or opened: the director names an album) and asks only what cannot be discovered: what to make, involvement, where the material is, story, people, must-have moments, exclusions, look and sound (or "propose it"), platforms; expert mode adds length and music. Each question carries its skip default and why it matters. Questions use no filmmaking jargon; ask them in plain words, one at a time.

`<root>/editing/brief.json` (schema 1, kind `splice87/production-brief`) is the source of truth:

- `answers.KEY` = `{value, source, at}` with source `user` or `default` (a skip; never presented as the director's words); `sources` may carry `confirmed` folders, `direction` may carry style `proposals` with reasons;
- `discovered` (folders and libraries found), `mode`, `gates`, `film_type` (inferred, labelled so), `complete`;
- `exclusions` as `{id, label}` (split only on `;` and new lines; ids in any script), and `protagonists` and `experiences` in `scripts/brief_check.py`'s format, filled only from the director's answers;
- `revision`: every change runs under `session.locked` and is refused when the file changed underneath it.
- `requirements.items[]`: the director's requirements ledger, kept by `scripts/intent.py` (the only writer). Each item is `{id, kind, strength: hard|preference, text, scope, status: active|superseded|withdrawn, provenance {said_by, at, source}, target? {media {path, name, sha256, size}, range, person}, supersedes?, superseded_by?, history[]}`. The onboarding `exclusions` and `protagonists` stay as the director first described them. A later note that must be enforced (a rejected clip, a must-have, a confirmed person) goes into the ledger, which is checked by media identity at build and delivery time. `status` and `resume` list the active hard requirements, so a new session starts from them.

`editing/brief.md` is regenerated on every change in the shape of `assets/templates/brief.md`, marking `(default)` and `(found)` values. A newer schema or an unreadable brief is never rewritten: `status` reports it as a blocker (exit 0) and `start` refuses, keeping a copy beside it.

## Modes

| Mode | Approval points | Questions |
|---|---|---|
| autopilot | the final film | essential only; found material is used without asking |
| director (default) | creative direction, rough cut, final film | essential and standard |
| expert | every decision, from the brief to the final film | all |

For a substantial new creative identity, the [animated study](creative-lab/creative-studies.md) serves as the creative-direction review in Director mode. Expert mode also reviews the concept and frames. In Autopilot, finish the study's internal QA and proceed with the selected direction unless the director requested an intermediate screening. Straightforward edits use the existing treatment workflow.

Modes never remove a gate. In every mode: originals read-only, the storage preflight, the Premiere startup check and lease, factual integrity (stamps, dates, places and song titles match the media), privacy and exclusions (asked in every mode), technical and audio QA, and no deletion without an approved plan. The list is `SAFETY_GATES` in `scripts/splice.py`, written into every brief.

## Status and resume

A phase is done only on a real check, never because a file exists: a complete brief; a non-empty `.film-editor/analysis/catalogue.md` or a filled `editing/footage-catalogue.md`; `creative_direction.py check` READY; a filled `editing/paper-edit.md`; a review export in `exports/`; `delivery.py check` ok. Files still holding only their template (`creative_direction.py init`, `handover.md`, `review-notes.md`, a saved `delivery.py template`) count for nothing. A `done` task with the phase's id in the session task ledger also counts. Earlier phases are never inferred from later ones: the next step is the first phase without evidence, and a gap before later work is listed as work to confirm. The next action is a blocker first (an unreadable brief, a lease held by another session, storage at the restricted or critical tier), then the next brief question, then that phase. Defaulted exclusions and material used without asking stay listed as open decisions in every mode.

### Session continuity and active execution

`splice.py checkpoint save|show|recover` records or reads a private harness checkpoint. Give `--id` for engineering or `--project` for a film. See [session continuity](environments.md#session-continuity) for the boundary and recovery command examples. In a production with a standard orchestration plan, `status` and `resume` surface a ready inline edit while delegated jobs run, and show when a run needs evidence or ownership reconciliation. The session ledger remains the source of truth for completed work.
