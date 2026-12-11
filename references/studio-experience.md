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
| `run [--backend premiere-native\|fablecut\|kdenlive-mlt] [--style ID] [--archive-to DIR] [--dry-run] [--max-phases N]` | the orchestration hand-off: from `editing/brief.json` it runs the next phase through the existing scripts, or reports it, until an approval point, a person's step or a blocker; `--dry-run` writes nothing | automated independent build or offline acceptance of the Premiere operator’s reports |
| `approve POINT --by NAME --basis "their words"` | records the director's decision at an approval point, bound to the exact artifact it covers | automated |
| `revise --none\|--note TEXT --by NAME --basis "their words"` | the director's decision on the reviewed master: nothing more to change, or notes (added to the requirements ledger by `intent.py`) that open a new round | automated |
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

## Orchestration hand-off (`run`, `approve`, `revise`)

Label: synthetic-tested (`tests/test_handoff.py` and `tests/test_handoff_e2e.py`, tiny generated media, a `melt` stand-in in place of a real Kdenlive/MLT render, no director involved). `SPLICE87_E2E_REAL_MELT=/path/to/melt python3 tests/test_handoff_e2e.py` runs the same story with a real melt (opt-in, by hand, not in CI). The independent lifecycle fixture exercises this archive flow. Tests for the native hand-off separately exercise receipt acceptance with synthetic files.

`editing/brief.json` drives one chain, with no manual specialist or model choice (`orchestrate_plan.py` routing and the harness-discovered options decide those; they are `unknown` when none were discovered):

| Phase | Done by | Done only when |
|---|---|---|
| preflight | brief, tools, storage, leases, backend, sources checks (the backend is chosen once with `--backend`, never silently) | every check passed; recorded with the brief's digest |
| discovery | `analyze_footage.py` | a non-empty catalogue exists |
| creative direction | `creative_styles.py compose` from the style library, a drafted `editing/creative-direction.md`, then `creative_direction.py check` | the check says READY (and, in Director and Expert modes, the director approved it) |
| plan | a first assembly in the clips' exact frame rate (`production_model.py`; 29.97 stays 30000/1001), a paper edit, and `brief_check.py` against the plan. The independent route also runs `independent_build.py check --sources` for backend capability, director requirements and source conform. `run --conform-spec FILE` carries the director's confirmations | the paper edit is filled, the plan meets the structured brief, and the independent backend accepts the production |
| build | `independent_build.py build --render` (with `--master` on `kdenlive-mlt`) | a render-validated master whose production hash is the current production's |
| review | `lifecycle.py` to review, `story_review.py` record bound to the master's SHA-256 | an independent reviewer (never the author) filled it and `review-check` passes |
| revision | `splice.py revise` (the director's decision on that master) | the director said "nothing more" for the current master |
| export QA | `verify_export.py`, `audio_qa.py`, then the file-retention checkpoint | QA passed and is bound to the master's SHA-256 |
| delivery | the agent assembles `exports/delivery.json` | `delivery.py check` is ok, stage definitive (on a kdenlive-mlt production `editable_project` names the staged `.kdenlive` of the recorded build that rendered this package's master (a result under `.film-editor/independent/artifacts`, matched by the master's sha256, with a timeline over the production's media) instead of `premiere_project`; a Premiere production always needs its `.prproj`) |
| archive | `lifecycle.py` approved, `cleanup.py archive-products` to a local folder the director named | the archive phase re-hashes every archived file against its manifest and the archive holds the current master; later `status`, `resume` and `run` only compare the manifest with the sha256 recorded at archive time |

Rules. One `splice.py run` per production at a time (a run lock in `.film-editor/handoff/run.lock` records the process; a second run is refused while the first is alive, and a killed run's lock is taken over). Completion is evidence only: each time, from the files, never from a ledger `done`, a later phase or a file merely existing; change the production and the build and everything after it are open again. Every phase is also a task in the session ledger (`handoff-<phase>`) whose criteria are the phase's real output (catalogue, creative direction, paper edit, master, review record, revision record, QA record, delivery package, archive record), which `session.py task done` refuses to close without; a phase whose approval is still owed stays open in the ledger until it is recorded, and when an output was already there and unchanged (a paper edit the director wrote, a review someone else filled) the hand-off itself waives the session's freshness check with `--reuse-evidence` and says so in the ledger note, never the missing-or-empty check, so a session that ends mid-phase leaves an open phase another session reclaims and finishes (`splice.py resume` and `status` show it, with one next action). A build killed mid-render keeps its partial folder under `.film-editor/independent/artifacts` (recorded as interrupted) and is rebuilt into a new one; finished discovery and planning are not repeated; the originals are read-only. The archive is a local, disposable folder (`--archive-to DIR`) outside the production; no drive is chosen for the director, and local cleanup of the working files stays an explicit step (`splice.py archive`).

Modes change the approval points only. Autopilot has one approval point, the final film, but it still stops wherever a person or an agent must act: the independent review, the director's decision on the master (`revise`), the delivery package and the archive folder. Director also stops at the creative direction and the rough cut; Expert stops at every point in the table above. A brief answer that lowers the mode mid-production does not drop stops the director already had: the hand-off keeps the strictest mode it has run under until the director records `splice.py approve brief` for the brief as it now stands. `approve` is a recorded word, not proof of who spoke, and it lapses when its artifact changes: the `final` and `platform-versions` approvals cover the master and the sha256 of every file the delivery package names (exports, QA records, thumbnails and their sidecars, publication texts, review record, editable project). Each stop prints a 12-character fingerprint of the artifact; `approve POINT --confirm FINGERPRINT` is refused if the artifact is no longer the one the director was shown. The rough-cut approval is not asked again for later versions of the same production. Safety, factual-integrity and QA gates are the existing scripts' and apply in every mode.

The brief check runs before Build in every mode. It reads the default edit in `editing/production.json` on the independent route or the offline native builder plan at `editing/plan.json` on the native route. Put the editorial tags from [the plan interface](studio-evolution-interfaces.md) on the items that carry them. Use brief chapter and experience IDs and the confirmed protagonist names. Optional `editing/source-inventory.json` supplies the source evidence in `brief_check.py`'s format. Its `src` paths must match the plan (or the production's `media.file`). The report under `.film-editor/handoff/evidence/brief-check.json` records failures, warnings and skips. The checker needs inventory for moving-footage and authentic-audio comparisons. A structured brief, plan or inventory change invalidates the report and reopens planning on resume. An older brief with no checkable requirements can continue from its paper edit. Guided Premiere also binds the bytes of `editing/plan.json` to the paper-edit fingerprint.

### Premiere hand-off

Choose `premiere-native` on `splice.py run`. At Build, the guided run prints the commands for the authorized native operator. These name the project `<production folder name>.prproj` at the production root, the planned sequence `<production folder name> vNN`, the report `.film-editor/handoff/native/vNN.build.json`, and the export `exports/<production folder name> vNN.mp4`. The operator acquires the project and Premiere leases, runs the builder with the printed plan digest and the director’s permission to save, then runs `native_finish.py` with the printed report and the approved loudness target. The guided builder reads `editing/plan.json` directly and uses its frame rate and items. Package-driven builds and alternate project filenames require the operator’s separate native workflow.

After `native_finish.py` succeeds, the same operator runs `splice.py run` while Premiere is still open and both leases are held. The guided run checks the live plan, both reports, the saved Premiere project, the sequence ID and timeline readback, and the exact finished export. Once Build accepts the edition, it opens independent review.

If the operator chooses to quit Premiere, use `native_sequence.project` and `saved_project_sha256` from the exact export's `<export>.qa.json` finish report. The quit verifies that the exact project is the only one open and rechecks its bytes after Premiere exits. Keep both leases through that check, then release them and confirm Build remains complete offline.

```sh
python3 scripts/app_lifecycle.py quit --project "$root" --saved-project "$saved_project" --saved-sha256 "$saved_sha256" &&
python3 scripts/session.py release --project "$root" &&
python3 scripts/splice.py status --project "$root"
```

A disposable Premiere fixture verified native Build, adoption while open and retained adoption after this quit. `tests/test_handoff_native_route.py` drives the guided route after Build (review, revision decision, export QA with the real verifier, definitive delivery naming the verified `.prproj`, final approval and archive) on a generated export with the operator's receipts stood in; that is synthetic-tested software, not native acceptance. Independent review, the director's revision decision, guided technical export QA, definitive delivery and final approval still lead to archive. Delivery names the exact `.prproj` and finished master. Guided retention is report-only. Preserve stale or interrupted editions and follow the reported recovery step.

The independent hand-off stages each export QA run separately. Delivery opens after the verifier completes with a passing record bound to the current master's SHA-256. A verifier that stops before writing a report leaves any earlier report and its original digest intact.

Retention (issues [#63](https://github.com/rikilamadrid/splice87/issues/63) and [#67](https://github.com/rikilamadrid/splice87/issues/67)). At export QA the independent hand-off validates the master and runs a dependency proof (`handoff.independent_retention_proof`) before any hold. The proof fails closed unless the storage engine reports no dependency blocker and no missing media, every guided edition's editable project (the `.kdenlive`, or FableCut's `native/editor` project, re-derived from the build receipt for older editions) is inventoried (`scripts/independent_inventory.py`) with its build receipt on disk, no candidate is an editable project, editable source, build receipt or delivery reference, nothing the latest, rollback, final or delivered edition relies on is a candidate, and the reversible hold store's manifest is readable. Autopilot then holds only the candidates the proof checked, by path and SHA-256; Director and Expert record the proof and hold nothing. `splice.py status` shows the storage engine's candidates and the last checkpoint from `.film-editor/retention/files-last.json`, including whether the dependencies were verified. Every hold is reversible with `retention.py restore`; nothing is deleted.

File retention and dependency-based cleanup read every recognized independent editor project (`.mlt`, `.kdenlive`, FableCut `editor/project.json` or `editor/projects/index.json`) in this production and in scanned siblings. They collect producer and chain resources, proxies, original URLs, lumas, every frame of an image sequence, nested sequences and FableCut media sources, resolving relative paths against the document root or the project folder. Every file a project references is protected, and the retention report lists referenced media that is missing (`missing_media`). The build store (`.film-editor/independent`) is followed through each build pointer to its record and artifacts, including an artifacts folder outside the production. A project that cannot be read, a symlinked project, a symlink inside the store, an unreadable pointer or record, or an artifact that is missing or reached through a symlink still blocks retention, because its dependencies are unknown. Applying a hold or purging a held file reads the projects again. Restoring held files remains available.

The native build and finish scripts already surface sequence retention and its journal through `splice.py status`. Native acceptance requires a director-authorized disposable project and exclusive project and Premiere leases as described in the [native runbook](native-acceptance-plan.md). Saved reopen, active and nested sequence protection, interrupted removal, and recovery from the verified copy remain acceptance cases. A production run with the director's real hand-off approvals also remains open.

## Status and resume

A phase is done only on a real check, never because a file exists: a complete brief; a non-empty `.film-editor/analysis/catalogue.md` or a filled `editing/footage-catalogue.md`; `creative_direction.py check` READY; a filled `editing/paper-edit.md`; a review export in `exports/`; `delivery.py check` ok. Files still holding only their template (`creative_direction.py init`, `handover.md`, `review-notes.md`, a saved `delivery.py template`) count for nothing. A `done` task with the phase's id in the session task ledger also counts. Earlier phases are never inferred from later ones: the next step is the first phase without evidence, and a gap before later work is listed as work to confirm. The next action is a blocker first (an unreadable brief, a lease held by another session, storage at the restricted or critical tier), then the next brief question, then that phase. Defaulted exclusions and material used without asking stay listed as open decisions in every mode.

### Session continuity and active execution

`splice.py checkpoint save|show|recover` records or reads a private harness checkpoint. Give `--id` for engineering or `--project` for a film. See [session continuity](environments.md#session-continuity) for the boundary and recovery command examples. In a production with a standard orchestration plan, `status` and `resume` surface a ready inline edit while delegated jobs run, and show when a run needs evidence or ownership reconciliation. The session ledger remains the source of truth for completed work.
