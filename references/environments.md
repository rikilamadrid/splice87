# Accounts, harnesses and handoff

The director may use several accounts and two harnesses (Claude Code and Codex): each Claude Code profile (config directory) or Codex environment they authorise. They choose which one runs a session. The skill works the same in all of them, and nothing about the film depends on which one is active.

## Where things live

| What | Location | Notes |
|---|---|---|
| Skill (one copy) | the git clone of this repository | `install.sh` links `~/.agents/skills/splice87` to the clone and `~/.claude/skills/splice87` (plus any `--claude-dir` profile) to `~/.agents/skills/splice87`. The default entrypoints are `splice87` and `splice`. Existing owned `film-editor` links still resolve to the compatibility stub. Use `install.sh install --legacy` only when a new profile needs that old invocation. Update the same checkout with `install.sh update`. Codex discovery through `~/.agents/skills` is verified. |
| Personal data | `~/.splice87/` (override with `FILM_EDITOR_HOME`) | `creative-profile.md`, `working-preferences.md`, `research/`, `library/`, `environments.json`, `premiere-lease.json`, `connector.json` |
| Project state | `<project root>/editing/` and `<project root>/.film-editor/` | Resume point is `editing/state.md`. Leases and the handoff log are in `.film-editor/`. |
| Connector | prmcp ([github.com/zahediamrei/prmcp](https://github.com/zahediamrei/prmcp), MCP server `premiere-connector`): its server (`dist/server.js`), the CEP panel, key in `~/Library/Application Support/Premiere Connector/` | One install per machine, shared by every environment. Never reinstall it for a new account. Its paths are recorded in `~/.splice87/connector.json`. |

Keep film state, preferences and research in those places, never in a harness's own memory. One thing cannot be avoided: every harness stores its own transcripts and tool output in its config folder (`~/.claude*`, `~/.codex*`), and the conversation itself goes to that account's provider. So whatever an agent reads or is shown in a session is in that account's records. This is why viewing personal material is decided per environment (below).

## Project adapters

`python3 scripts/session.py link --project <root>` sets a film project up so that whichever account opens it gets the same skill, connector and deny list, and no account's config folder is touched:

| In the project | Made from | Kind | Used by |
|---|---|---|---|
| `.claude/skills/splice87` | the skill folder | link | Claude Code, any profile |
| `.mcp.json` | `assets/harness/mcp.json` | rendered | Claude Code (it asks once per profile to approve the server) |
| `.claude/settings.json` | `assets/harness/claude-settings.json` | copy | Claude Code: the ten denied connector tools |
| `.codex/config.toml` | `assets/harness/codex-config.toml` | rendered | Codex, once the project is trusted: server plus the same ten tools in `disabled_tools` |
| `AGENTS.md` | `CLAUDE.md` | link | Codex reads the same project instructions |

`mcp.json` and `codex-config.toml` are templates: `link` fills their `{{NODE}}` and `{{SERVER}}` placeholders from `~/.splice87/connector.json` (`{"node": "<path to node>", "server": "<path to prmcp dist/server.js>"}`) or from `FILM_EDITOR_CONNECTOR_NODE` / `FILM_EDITOR_CONNECTOR_SERVER`. The three config files are copies, so a harness that writes project settings cannot change the shared originals. `link --check` reports a copy that has drifted; merge by hand and keep the deny list.

The deny list exists in four places: `assets/harness/claude-settings.json` and `assets/harness/codex-config.toml` (the sources for the adapters), any user-level harness settings that list it (for example a profile's `settings.json` from the connector install), and `DENIED` in the sandbox runner `validate/run.mjs`. Change them together. Four of the ten tools are also removed in the server itself (`hardening.patch`); the other six (`save_project_as`, `close_project`, `create_proxy`, `relink_media`, `set_scratch_disks`, `set_xmp_metadata`) are blocked only by these client-side lists. `session.py` checks that the list is configured for the current environment and refuses the Premiere lease if it is not. It cannot prove that the harness has loaded it: in a new environment, confirm once that a denied tool is refused before doing real work.

Tool names differ by harness: Claude Code shows `mcp__premiere-connector__<tool>`; Codex shows the server and tool name separately. The skill's references use the bare tool name.

## Session start: environment and exclusivity

Run `python3 scripts/session.py status --project <root>`.

- **Authorised:** this is a standing authorisation for that harness, config directory and account. Do not ask again. Running `authorise` again with the same scope changes nothing; a different `--scope` replaces the entry and keeps the old one under `replaces`.
- **Not registered, or account changed:** do not refuse and do not guess from the folder name. Ask the director once: "This is <harness> on <config dir>. Use this account for film work?" On a yes, record it with `session.py authorise --label "<their name for it>" --basis "<their words, and the date>"`. On a no, stop. Never change account, profile or credentials yourself.
- **Authorised, account not verifiable:** the entry was recorded without a readable account id (always the case for Codex). If there is any sign the login has changed, ask again.
- **Blocked** by a live session, a held lease, port 8095, a scheduled job, work left running by the last handoff, a missing deny list, or because processes cannot be inspected (a command sandbox): work read-only, tell the director what holds it, and let them clear it. Never kill a process and never start a second server.
- **Stale lease:** the previous session ended without a handoff, typically at a usage limit. Read `editing/state.md` and the last lines of `.film-editor/handoffs.jsonl`, then claim; the takeover is logged.
- **Lost lease** (`LOST LEASE: you have lost the lease.json to X`): this session held the lease earlier and someone else has it now. Stop writing, re-read the project state, tell the director, and claim again only if they agree.

Then claim:

- `session.py claim --project <root>` before changing project state (the `editing/` files, analysis output).
- `session.py claim --project <root> --premiere` before any Premiere mutation. There is one Premiere lease for the whole machine. Release it (`release --project <root> --premiere`) when the editing pass is done.

Each claim or takeover gets the next **generation** number, printed by `claim` (a renewal by the current holder keeps its number). Note it in the session.

## Install currency (every start)

`session.py status` and `session.py startup` first print the installed skill against the latest approved release
(`scripts/install_currency.py`; read-only, it never pulls or installs):

```
install     : installed 1.15.0 @ ed40646; latest release v1.14.0 (github-release); capabilities 8822add2a88b (77 scripts, 13 registry, 57 technique cards)
              vs v1.14.0: 14 scripts not in the release: adobe_ae.py, ...; registry +9: ...
              main (as last fetched; not fetched now) has 3 commits not installed; 2 newer scripts: ...
```

- **Version and commit:** SKILL.md `metadata.version`, plus the commit (and uncommitted changes) when the skill is a
  git checkout.
- **Latest approved release:** the newest published, non-draft, non-prerelease `vX.Y.Z` GitHub release (`gh release
  list`), else the newest remote `vX.Y.Z` tag (`git ls-remote --tags`). Looked up at most every 6 hours and cached
  with its timestamp in `~/.splice87/release-check.json`; offline it is the cached value with its age, or
  "unknown", never a failure. `install_currency.py --refresh` looks it up now.
- **Capability inventory:** Studio registry ids, the `scripts/*.py` set and the technique-card count, hashed and
  compared with the release (its tag in the checkout, else the GitHub tree) and with `origin/main` as last fetched,
  so a newer release's or main's capability changes are visible.

Policy. **Older than the latest release:** startup prints `WARNING: outdated install` and the update command, and
stops with `NOT READY` before touching Premiere. It reports READY only with `--accept-outdated "REASON"` on the
director's word; the reason, versions and commit are logged in the project's `.film-editor/handoffs.jsonl`.
**Newer than the release** (running from main): a note. **Unknown:** a note. Updating is never automatic: run the
printed command (`git -C <checkout> pull --ff-only` for a checkout install; for a copy install, a fresh clone and
`install.sh`) between productions, never mid-session.
**Unvalidated runtime:** a checkout install whose working tree has uncommitted changes, or whose HEAD is not a
`vX.Y.Z` release tag (a development checkout or a branch), is reported as `UNVALIDATED` with the reasons. This is a
warning, not a refusal: the verdict and exit code are unchanged. A validated runtime is a clean checkout of a release
tag, kept apart from the checkout used for development.

## Resuming after a pause: `check` before writing

A session that resumes after any pause (usage-limit reset, scheduled wake-up, a resumed conversation, a long wait) runs this before its next write:

`session.py check --project <root> [--premiere] --generation <N>`

It exits 0 only if this session still holds the lease (and the Premiere lease, with `--premiere`) at that generation. Otherwise it prints who holds it and exits 2: do not write. A conversation resumed in a new process has a new pid, so only `--generation` lets the script recognise it as the former holder; pass it. `check` is cheap (no process scan) and can be run before every batch of writes.

## Stale leases, zombies and cross-harness recovery

A lease is owned by a process **identity**, not by a pid: `session.py` reads the process table (state, parent, start time) and treats the holder as gone when it is absent, an exited **zombie** (state `Z` without `l`, waiting for its parent to reap it; it holds nothing), or a pid reused by a process with another start time. Claims also match the recorded harness, account and Codex thread. A shared server can stay alive after a production turn ends. The heartbeat (`heartbeat_at`, stamped by every `check` the holder runs) and unconfirmed native operations are evidence for the director and for the recovery gate below, never a reason to take a lease from a running holder.

`python3 scripts/session.py recover --project ROOT [--premiere] [--json]` explains a blocked claim: per lease it says free, mine, blocked (live holder) or recoverable (holder gone), with the process state, heartbeat age and any **unconfirmed native operations** (a journal intent without its done; for the machine-wide Premiere lease, read from the journals of the project recorded in that lease, not the project the command runs from).

Taking over a stale lease has one gate, inside the claim itself: `claim`, `startup` and `recover --claim` all refuse a stale lease whose vanished holder left unconfirmed operations (`HELD BACK`, nothing taken) unless `--acknowledge-inflight` is passed, because the operation may have reached Premiere. The next step is then always `native_build.py --resume`, which reads Premiere's real state before sending anything. With no operations in flight, a stale lease is taken over directly, so a Codex to Claude Code handoff after the Codex process exited needs no manual cleanup. Recovery never signals a process and never needs a zombie's or an unrelated parent's daemon to be stopped; it logs `takeover-stale` (reason, heartbeat age, in-flight operations) in `handoffs.jsonl`, and `recovery` when in-flight operations were acknowledged and the claim then succeeded.

**Idle holders.** A live holder whose last heartbeat is older than a threshold (`--idle-hours` on `status` and `recover`, else `SPLICE87_IDLE_LEASE_HOURS`, default 4 h) is reported as an **idle holder**: its identity (harness, pid, start time), heartbeat age, and the exact `session.py recover ... --claim` command to run once the director has confirmed that session stopped. It is a diagnosis only: the lease stays blocked, nothing is taken over and nothing is signalled. `splice.py status`, `resume` and `doctor --deep` show the same note.

**Application leases.** After Effects and Photoshop operation leases, and the machine Blender lease the Blender pilot holds for each run (`session.application_lease_path("blender")`), record the session's identity (harness pid and start time). `python3 scripts/session.py recover --app after-effects|photoshop|blender [--project ROOT] [--claim]` applies the same rules as above: a holder that is absent, a zombie or a reused pid is recoverable; a live, unreadable or other-workstation holder is never cleared. An Adobe operation lease left `running` or `uncertain` counts as in flight (the application may still be executing it), so `--claim` is held back until `--acknowledge-inflight`, and it refuses while the operation lock is held. Recoveries are logged in `leases/recoveries.jsonl` (and the production's `handoffs.jsonl` when `--project` is given). The Media Encoder lease stays persistent and is never reclaimed here. Space reservations in `resource_ledger.py` use the same identity: a claim whose recorded process is gone, a zombie or a reused pid expires; one written before start times were recorded is kept while its pid exists and listed as `unverified` by `resource_ledger.py list`.

**Display sleep and proof-based release.** Every Adobe operation (readiness probe included) and every live native build holds `caffeinate -d -i -u -w <pid>` (`scripts/power_assertion.py`): the display stays awake, a display that already slept is woken, and the assertion ends with the operation's own process, so a crash cannot leave it behind. The readiness probe waits up to 10 s for a sleeping display to report awake and records the display state; the readiness script may take 90 s (it once took 61 s with the display asleep). If it still times out, the probe looks for the readiness marker for up to 60 s: the scripting engine writes it as the probe script's last statement, so a valid marker in the operation's own folder proves the probe finished. The operation then stops before any composition script, and the call is recorded as `returned` with that evidence. A marker that appears later still counts when `--release-own` is run. The lease records the operation process (pid and start time) and a heartbeat, and each osascript call is written to it the moment it is dispatched. A lease left `running` by an operation process that is provably gone (absent, zombie, reused pid) is releasable by its holder only if every persisted call returned. A timeout during a build, run or render script has no such proof: that lease keeps the existing rule (director inspection, `--acknowledge-inflight`). A heartbeat's age alone never releases anything.

**Host resources (CPU and memory).** Heavy work reserves cores and memory host-wide in `scripts/resource_broker.py` before it starts: `scratch.py run` (class `heavy`), `heavy_queue.py` jobs, `transcribe.py` (whisper workers) and `frame_sample.py` (worker count); Adobe operations and live native builds hold an `interactive` reservation. The broker has no daemon: one JSON ledger under a host-level home, guarded by `flock`, shared by every process of the user whatever its harness, config directory, repository or production. Agents never need to message each other. Inside SPLICE87 the home is `home` in `<data home>/resource-broker.json` (a host-level path, e.g. one shared with non-SPLICE87 tools), else `<data home>/state/resources`; `RESOURCE_BROKER_HOME` overrides both. A request is admitted only when its cores and memory fit the host budget beside every live reservation and every heavy process running without one; while Premiere, After Effects, Photoshop or Media Encoder runs, a protected headroom (at least 40 % of physical memory, up to 60 %, or the apps' measured resident size) and 2 cores stay theirs, and heavy jobs run one at a time behind any waiting Adobe work. New heavy work also waits while memory pressure is above normal, the host swaps out 16 MB/s or more, or free memory is low. Waits are bounded (default 900 s, backoff 5 s to 60 s) and end with exit 75 naming the holders; a duplicate job key exits 76; a request larger than the host exits 77; a job key deferred 3 times in 2 h is refused at once. A worker pool asks for up to N workers and is granted the largest count that fits (logged; the output is the same, only slower). The broker never lowers quality settings and never signals a process it did not start. `python3 scripts/resource_broker.py status` shows the budget, reservations, waiting requests, jobs recoverable from their checkpoints, and unreserved heavy processes with their pid, agent session, config home and cwd.

**Releasing your own uncertain Adobe lease.** When an After Effects, Photoshop or Illustrator operation fails, its lease is left `uncertain` and records a `cause`: the error, and how each osascript call made under it ended (`returned`, `timeout`, or `unknown` when a call was never seen to return), with each call's exit code and the end of its stderr. A call counts as `returned` only when it definitely completed: exit 0, or a nonzero exit whose stderr ends with a definite error number such as the script's own error (8800) or an Automation refusal (-1743). An AppleEvent timeout (-1712, "AppleEvent timed out"; osascript waits about 120 s by default) makes osascript exit 1 while the application may still be running the script. That exit, and any nonzero exit with no error number, counts as `timeout`. `recover --app` reports such a lease as `mine` while your session lives, and prints the release command. Never delete the file by hand. Run:

```sh
python3 scripts/session.py recover --app after-effects|photoshop|illustrator --release-own --generation TOKEN [--note TEXT] [--json]
```

`TOKEN` is the lease's `generation` (shown by `recover --app APP --json` and by the hint). The lease is released only when all of these hold:

1. The holder matches this session exactly: pid, pid_started, account, config_dir and workstation (plus harness and thread), and the generation token matches.
2. A non-blocking grab of `<app>.operation.lock` succeeds, so no operation is live.
3. The lease is `uncertain` and its cause shows osascript `returned`. A `timeout`, an `unknown` return, or a lease with no recorded cause (written before this field existed) is never released here.
4. The application is not running, or `adobe_common.idle_probe` finds it idle. Illustrator must report zero documents when running. The probe is read-only: it checks the running state, then sends a read-only query to the application itself with a 5 s AppleEvent timeout. Photoshop is asked `count documents`, which only Photoshop's own handler answers. After Effects offers no read-only property in its AppleScript dictionary, so it is asked for the standard `frontmost`, which is also sent to the application rather than to System Events. The probe runs no script and never launches the application. Neither query has been observed against a busy application yet (unverified).

Under both locks the lease is read again and compared with what was checked, a receipt is appended to `leases/recoveries.jsonl` (event `release-own-app-lease`: generation, holder, cause, probe result, the output folder's file names and sizes, note), and only then is the lease deleted. Every other case prints `REFUSED:` with its reason, exits 2 and changes nothing. A foreign holder's lease is never released this way; a gone holder's lease goes through `--claim` above. If the release is refused because osascript timed out or never returned, inspect the application. Then follow the in-flight rules above or ask the director.

### Ended Codex turn on a live shared server

Use the current skill in the receiving, authorised account. Begin with `python3 scripts/splice.py recover --project ROOT --premiere` to read the outgoing generations. If the original session can release normally, use the normal handoff. Otherwise confirm the outgoing turn ended, check subprocesses and scheduled work, and verify the saved project against its recorded SHA-256. A waiting approval, an idle server, elapsed time or a stale heartbeat cannot establish quiescence. For Premiere, the guarded recovery requires a verified free connector port before taking ownership. Let a known production connector close through its normal workflow. The shared Codex server itself can keep running. Leave transfers blocked if any evidence is uncertain.

```sh
python3 scripts/splice.py recover --project ROOT --premiere --claim \
  --transfer-thread OLD_THREAD --from-generation PROJECT_GENERATION \
  --from-premiere-generation PREMIERE_GENERATION --confirm-quiescent \
  --saved-project SAVED_PROJECT --saved-sha256 VERIFIED_SHA256 \
  --note "Record the operator's recovery evidence"
```

The supported local Codex rollout must identify the exact thread and match the last started turn to a completed event after the claims. A project-only transfer omits the Premiere flags. For the independent route, verify the saved canonical editing/production.json. The skill writes a single retirement record before new claims, preserving both lease records, generation counters and journals. If the transfer stops after retirement, the recorded receiver can resume with `recover --claim`. Other sessions and cleanup cannot take those reserved generations. An outgoing thread that later resumes cannot claim this production or use the current skill's guarded Premiere mutation client. Direct host connector calls and older clients do not enforce this fence. Stop all their outstanding work before confirming quiescence.

Check the new generations and run Premiere startup after transfer. A recorded unconfirmed operation requires `--acknowledge-inflight` and native resume from readback. The workflow does not infer a stopped execution from a missing transcript, a remote rollout or a still-running Claude Code process. In those cases use a normal handoff or positively verified process exit.

## Test isolation and native opt-in

Automated tests never touch the real home, a real lease or a real application. Under `unittest` (or a child process of one, marked `SPLICE87_TEST_ISOLATION=1`) `splice_home.data_home()` returns a throwaway directory when neither `FILM_EDITOR_HOME` nor `SPLICE87_HOME` is set, so `premiere-lease.json`, `outstanding.json`, the environment register and every key and journal live in a synthetic home; project leases live in each test's own temporary project. `SPLICE87_ALLOW_REAL_HOME=1` together with `SPLICE87_NATIVE=1` is the only way back, for a deliberate native run (the allow variable alone is ignored under unittest). The marker is exported whenever a process is under test, also when `FILM_EDITOR_HOME` is set. The last test of a discovery run (`tests/test_zz_real_state_untouched.py`) fails if a real lease or index changed because of the suite; a change written by a different live session is named but not blamed on it.

Native tests (real Adobe applications) live in `tests/native/`, are never discovered (no `test_` prefix) and must call `native_guard.require(project)` before anything is launched. It refuses unless `SPLICE87_NATIVE=1` is set (and the fake boundary is not), the project carries `.film-editor/DISPOSABLE`, this session holds both the project and the Premiere lease (`session.py check --premiere`), no other Claude Code or Codex session is open in the project, and nobody else owns the connector port. It only reads. Studio Experience `status`, `resume` and `doctor` show a lease left by a gone session as recoverable (startup takes it over by itself) and a live holder as a blocker that points at `session.py recover`.

## Task ledger

`session.py task start|update|done|list|reclaim --project <root> --id <slug> [--files ...] [--note ...]` keeps `<root>/.film-editor/tasks.json`: owner (environment, pid, start time), status (running, done, abandoned), files, note, timestamps and history. Writes need the project lease, are made under a lock file and replaced atomically, so sub-agents of the same session can record their own tasks at the same time. `--files` adds to the list.

- Start a task for any piece of work that writes files and could be cut off (catalogues, analysis passes, paper edits). Mark it `done` when finished.
- `handoff` marks the caller's running tasks `abandoned`.
- `status` lists tasks whose owner process is gone as `abandoned — reclaimable`, with their files. Check those files (they may be half-written), then `task reclaim --id <slug>` to take the task over; it is refused while the old owner is alive or cannot be checked, and the reclaim is logged in `handoffs.jsonl`.

What the register and leases are: a shared record that cooperating sessions read before acting, and that the director can audit (`environments.json` shows the basis for every entry). They are not a security boundary. An agent can record an entry, so the director's own word in the conversation is what authorises, and they can make the entry themselves from a terminal. Sub-agents run inside their parent's process and look identical to it, so the rule that sub-agents never edit Premiere is the orchestrating session's to enforce in every brief it writes. Only the sandbox runner checks the Premiere lease itself.

## Privacy is per project and per environment

Permission to look at personal frames, contact sheets, text read from them, or audio is recorded in `editing/state.md` with the environment it was given for. A yes in one environment is not a yes in another: in an employer or client environment the material would enter that organisation's account records. Default there is no viewing; ask the director, naming the environment, and record their answer.

A session in an employer or client environment touches only the film project, the skill and `~/.splice87/`. It does not open that organisation's repositories, credentials, connectors or data, and does not use them for film work.

## Handing off (changing account or harness)

A change of account or harness continues the same initiative. It is not a new one.

Before leaving, the outgoing session:

1. Brings `editing/state.md` up to date (stage, active sequence, what is half-done, open decisions). For skill development, update `~/.splice87/HANDOFF.md` instead.
2. Stops what would carry on without it, listing it with the harness's own tools (the script cannot see inside a harness). Two kinds:
   - **Agents** (`--agents`): sub-agents running inside this session's process. They end when it exits. Research agents writing notes should finish or be stopped with their partial notes kept.
   - **Continuations** (`--continuations`): anything that can outlive the process: scheduled wake-ups, cron jobs, loops, cloud tasks, background shells or other processes.
3. Saves the Premiere project if it edited, and says so in `state.md`. Marks finished tasks `done`.
   Also runs `scripts/storage.py status --project <root>` and records the storage tier in `state.md`. In Housekeeping or Critical, it leaves a saved plan (`storage.py plan`) for the next session.
4. Runs `session.py handoff --project <root> --to "<where next>" --continuations none --agents none`. The script refuses if either is not `none` unless `--acknowledge` is given, which records them as left running.

What the next session then sees:

- **Agents left running:** once the outgoing process is confirmed gone (its pid no longer exists, or the pid now belongs to a process with another start time), `status` reports them as stopped and `claim` clears them by itself, logging `agents-cleared` with the reason. While that process is still alive, or cannot be checked, they block like continuations. Handoff records written before this change have a single `agents` field; it is read the same way, and `status` says so.
- **Continuations left running:** they block claims until the director confirms they have stopped (`claim --outstanding-cleared`). They accumulate: a later handoff, including one from a session that does not hold the lease, never clears an earlier one. A Premiere claim in any project is also blocked by continuations recorded in another project (index: `~/.splice87/outstanding.json`; an unreadable index blocks, a missing one does not).

If the session dies first (usage limit, crash), step 4 never happens. The next session sees a stale lease and treats it as an unclean stop: check `status` for a live process in the project and for reclaimable tasks, and ask the director whether the old session had continuations set to run on their own. A harness that is only paused at a usage limit is still a live process and still holds its lease; the director closes it before another session can claim.

The incoming session reads `state.md`, runs `status`, claims, and continues from the recorded stage. It does not redo validated work.

### Lessons from an ownership transfer between two productions

Observed when a second production took the Premiere lease from a session that held it for a day; not yet automated in `session.py`:

- **Live is not active.** A holder's process can be alive for hours while it works on something else entirely. Before asking for a handoff, check the lease age and what the holder is doing (the harness's own session list, the age of its newest transcript). If Premiere is closed and the lease is hours old, say so to the director.
- **Ask the holder first.** Where the harness offers peer messaging between sessions (in Claude Code, cross-session messages), send the holder a handoff request; it can finish, update `state.md` and run `handoff` while the director confirms in its terminal. In a harness without it, ask the director to do the same by hand. Never take a lease by force.
- **Releasing the lease does not free the connector.** Port 8095 stays with the holder's prmcp child process until that process stops; a second session's server attaches as a client meanwhile. The outgoing session exits (or stops its own prmcp child) as part of the handoff, and the incoming one checks `get_status` before editing.
- **The deny list loads only in a session started in the project folder.** A session started in another folder (even another project's subfolder) does not load this project's `.claude/settings.json` or `.codex/config.toml`, so the denied tools are exposed. Start Premiere sessions from the project root, and confirm once that a denied tool is refused.
- **Kill only what you started.** Never `pkill -f` or wait with `pgrep -f` by pattern when other productions run the same tools; keep a pid file for each background job and stop or wait on that pid only.
- **Shared local services.** A local model server (for example a llama.cpp VLM) may belong to another session. Use it politely (`scripts/vlm_client.py` waits for idle slots and never caches errors) and never stop or restart it.

## What the script cannot see

- Scheduled work inside another harness session or in the cloud. That is why the handoff record asks for it.
- Sessions whose working directory is elsewhere (a Codex desktop session, or a session started in another folder that works on this project). The lease still covers them if they claim.
- Codex account changes (its account id is only in its credentials file, which the script does not read).
- Anything at all when `ps` and `lsof` are refused, as inside a command sandbox. It then reports blocked rather than clear.
- A former holder resumed in a new process, unless it passes `--generation`. Fencing works only for sessions that run `check`; nothing stops a session that skips it.
- Whether a sub-agent named at handoff was really in-process. The script trusts the outgoing session's split between `--agents` and `--continuations`.

## Tried and not tried

Tried: the lease and register flow (18 cases in a scratch folder); handoff hardening, generations, `check` and the task ledger (47 cases, `tests/test_session.py`, run from Claude Code); the server starting from a second Claude Code profile; Premiere driven from that profile through the sandbox runner. Not tried: a fresh Claude Code session discovering the skill through the project link; any Codex session (skill discovery, the project `.codex/config.toml`, `disabled_tools`, `AGENTS.md`, this script inside Codex's sandbox). If Codex does not pick up the project config, the director adds the server to the Codex home they choose with `codex mcp add premiere-connector -- <node> <server.js>` and copies `disabled_tools` from `assets/harness/codex-config.toml`.

## Session continuity

Save a private checkpoint before substantial implementation, delegation, renders, native operations, integration and context resets. Save again after a push, a hosted job submission, a release boundary, or a change to the next operation. Record hosted run IDs or links with `--test` and local watcher PIDs with `--pid`. Keep recovery evidence outside temporary directories. Use a stable harness ID for engineering and `--project ROOT` for a production. The command can be run from either host, including with another checkout of the skill.

```sh
python3 scripts/splice.py checkpoint save --id my-film --identity 'Film session' \
  --initiative 'My film: rough cut' --boundary render --worktree ROOT \
  --next-operation 'Check the rough-cut export, then the director review'
python3 scripts/splice.py checkpoint recover --id my-film
python3 scripts/splice.py checkpoint show --project ROOT
```

A save records the host identity, Git HEAD and dirty path status, the next operation, and project task and lease observations when applicable. Supply `--verified-commit FULL_SHA` only after verifying that exact HEAD. Repeat `--artifact`, `--test`, `--pr`, `--remaining`, `--specialist` and `--pid` to retain evidence and ongoing ownership. For an engineering specialist include its actual host ID, assigned files and evidence location. Record the subprocesses the harness actually launched or can attribute. Checkpoints are private files under `$FILM_EDITOR_HOME/coordination/checkpoints/` (or the default data home). Keep credentials out of all fields. A checkpoint records working-tree paths without saving their contents or committing anything.

When the host exposes reliable **account** allowance, add `--account-remaining PERCENT --account-source 'observed account display'`. Above 20% keep normal resource-aware execution. Below 20% finish active responsibilities first. Below 10% stop launching specialists and save a complete checkpoint. Below 5% settle ongoing safe work and hand off without beginning substantial implementation. The production runner uses an observation from its project checkpoint for up to one hour while the exact owner is verifiable. Context-window capacity, measured tokens and account allowance are separate. With unknown allowance, checkpoint at the boundaries above.

`recover` prints the recorded and currently observed Git, artifacts, process, task ledger and lease state. Reconcile any difference before restarting. Inspect active host workers by their IDs and named outputs. Review outstanding subprocess state using PID and start time, and check completed ledger artifacts against their hashes. No process is signalled and no lease is claimed by this command. Use the existing `session.py recover` and `task reclaim` procedures for production ownership. When the old host identity cannot be checked, resolve its outstanding operations before replacing the checkpoint with `--handoff-from RECORDED_AT`. An observed live owner blocks replacement. When a Codex server is shared across threads, its PID alone cannot establish whether the recorded thread is live. A replacement should reuse verified specialist output and resume only the missing responsibilities.
