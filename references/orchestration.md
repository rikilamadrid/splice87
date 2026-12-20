# Production orchestration

## Assign work by dependency

The root owns the director’s intent, gates, dependencies and integration. For production with several workstreams, use the authorised harness’s native agent mechanism when it is available. Use its actual mechanism name in the record. If Pathfinder or another requested mechanism is unavailable, state which mechanism ran. If the harness supports one agent only, run the ready work serially and report that independent agent review and concurrent execution were unavailable.

Give each worker an entire bounded outcome with named output files, dependencies, ownership, constraints and acceptance checks. Ask for production-ready assets, assemblies or decisions with enough evidence for the next owner to use them. Allocate reasoning by decision. Use high reasoning for creative direction, complex editorial decisions and independent creative criticism. Where the harness supports the choice, use medium or low reasoning for routine classification, asset preparation, technical QA, documentation and presentation. Prepare colour direction and shot notes outside the exclusive Premiere path so the lease holder can apply them in supported, safe batches. Follow the user's model and mechanism choices.

Every brief carries one resource rule: intermediates (simulation renders, test stems, frames, filter scripts) go in a `scratch.py` job folder with a budget (`scratch.job_dir(...)` or `scratch.py run --name JOB --budget-gib N -- ...`; `storage.md`, "Job scratch"), which is deleted before the worker reports; the report states its peak size. Measurements that need no file (loudness and true peak of a mix: `audio_qa.py mix`) write none.

Start work as dependencies clear. While the Premiere owner edits or exports, workers can prepare the next assets, review permitted material or verify an earlier export. Begin review of each completed export as soon as it is available and eligible for review under the media permissions. An independent reviewer checks the actual export against the brief and delivery spec. Feed actionable findings to the Premiere owner promptly. Use the worker’s evidence at integration; repeat a check only when the task requires independent QA, the evidence is missing, or the result has changed. Avoid extra handoffs and duplicate reasoning.

## Productions run concurrently; block only on real dependencies

SPLICE87 is a multidisciplinary studio, not a single-production pipeline. Closeout, archival, engineering, research,
pre-production and creative development of **different** productions run at the same time whenever their actual
dependencies and resources allow. A new production does not wait for another's archival, verification, cleanup,
test run, merge or release.

Block an operation only for a genuine dependency:

- **Technical:** it needs another job's output (a verified archive before local cleanup; an inventory before song
  matching).
- **Safety:** an exclusive resource is held (the Premiere lease and its single operator; a production's own lease;
  the vault operation lock), or a step needs an approval not yet given.
- **Resource:** a storage tier is restricted (`storage.py preflight`), or a long verification or render saturates a
  drive. Then schedule light work (metadata discovery, web research, planning, writing) instead of waiting, and
  defer heavy reads or renders on that drive. A production with an owner-authorised storage override
  (`storage.md`, "Owner-authorised storage override") is not restricted: preflight says OVERRIDE, `dispatch --project`
  puts the authorisation into every worker brief, and `heavy_queue.py` jobs that declare `project` are admitted
  under it (OS floor kept). Do not ask for it again or wait for storage recovery.

Isolate concurrent work: each production has its own root, scratch jobs and leases; engineering happens in its own
worktree and branch; no two workers write the same files. Say which jobs run concurrently and why each blocked step
is blocked.

## Collaboration is not unlimited simultaneous execution

Concurrency is decided by measured resources, not by how many specialists a production has. On a 24 GB workstation
one Live Archive lab render peaked at about 1 GB, a Premiere project parse at about 1.5 GB, and a local VLM or speech
model holds several GB while it is loaded; the low-memory stop that killed every background job came from running
three render queues, a loaded local VLM, speech recognition, Photos exports and a long archive verification at
once, beside the director's own applications, with swap nearly full.

- **Light work runs concurrently:** metadata discovery, web research, planning, writing, analysis of existing
  measurements.
- **Heavy work goes through one bounded queue:** renders, encodes, model inference and long verifications run via
  `scripts/heavy_queue.py run --queue Q --state S` (one machine-wide slot by default, across agents and
  productions). It waits while the memory-pressure free percentage or free swap is below its threshold, records each
  job's wall time and peak memory, and checkpoints finished jobs so an interrupted queue resumes instead of
  restarting. Never start parallel render queues to save time; an exFAT drive is saturated by more than one
  renderer anyway.
- **CPU and memory are reserved host-wide:** every heavy job, in every session and production, reserves its cores
  and memory in `scripts/resource_broker.py` before it starts (`scratch.py run`, `heavy_queue.py` and the worker
  pools do it for you; anything else: `resource_broker.py run --class heavy --cores C --mem-gb G --job-key K -- CMD`,
  with `--workers-max N --per-worker-mem-gb G` and `{workers}` in CMD for a pool). Adobe work holds an `interactive`
  reservation and goes first. A busy host waits (bounded), then exits 75 naming the holder: record it and do
  lightweight work instead of retrying in a loop. See `environments.md` ("Host resources").
- **Disk I/O is a resource too:** long verifications, bulk copies and index builds run as `"class": "background"`
  jobs (macOS `taskpolicy -b`), in their own slot beside the foreground render slot; `heavy_queue.py background --pid`
  demotes one already running without losing its checkpoints. Measured: a default-priority archive verification
  halved a render-shaped reader on the same USB drive (41 → 18 MB/s); in background the reader recovered to 38–39
  MB/s while the verification kept about 95 % of its rate.
- **Load a local model only for a batch,** run the batch through the queue, then stop the server.
- **Long verifications are resumable:** `lifecycle.py set … --hash-journal FILE` journals each digest. After an
  interruption only files unchanged since they were hashed (device, inode, size, modification and status-change
  time) within `--journal-max-age` hours are reused; anything else is hashed again, and the evidence records how many
  digests were reused. Hashing streams in a fixed 4 MiB buffer and, on macOS, reads around the buffer cache, so a
  verification of hundreds of gigabytes does not evict other jobs' memory. The archival requirements are unchanged.
- **Keep agent contexts few:** finish and close a specialist before opening another for the same production;
  prefer a single specialist that owns a queue over several that each start renders.
- **Do not poll aggressively:** wait on completion notifications; use long fallback wakeups, and one reminder loop
  per orchestrator at most.
- **After a low-memory stop,** measure first (`memory_pressure`, `sysctl vm.swapusage`, the process list), stop only
  this studio's orphaned jobs, never the director's applications, then resume through the queue.

## Plan the delegation first (default)

Before delegating, run `python3 scripts/orchestrate_plan.py dispatch TASKS.json --project ROOT [--phase ID] [--routing ROUTING.json]` (`plan` shows the same decisions without recording anything; `limits` shows the workstation alone). It detects the host (`--host auto`: Claude Code, Codex, or none), starts a session phase in the project's task ledger (`session.py task start --max-workers N`, under the project lease), and writes a static plan file (default `ROOT/.film-editor/orchestration/PHASE.plan.json`) that names the native delegation call for that host, or, where delegation is unavailable, an efficient sequential fallback: every task inline, in dependency order, one at a time, with the reason recorded. It chooses for each task, from its signals and the host's memory pressure, swap and CPUs: inline or a worker, the dependency waves and the phase's worker cap (at most three, fewer under memory pressure, none beyond the orchestrator when it is critical). Routing is session's: the model and effort come from the harness-discovered options in `--routing` through `session.py`'s `phase_route` (profile mechanical, standard or complex), and are recorded as `unknown` when no options are given; this tool names no model. It drops duplicated work (same `key`, or an output already current for its inputs), gives each worker a bounded context, one owned output (`output`, default `orchestration/PHASE/ID.md`) and a conclusion-only return, and preserves actual dependencies when duplicate tasks are removed. Premiere work is always the lease holder's, inline.

Run loop for the orchestrator:

1. Save a private [session checkpoint](environments.md#session-continuity) before substantial delegation. `orchestrate_plan.py next --state S` lists the ready tasks. The coordinator has one inline slot and the project ledger serializes it across phases. An open worker slot is independent of the inline slot. A ready Premiere task also requires the coordinator's current exclusive lease for the project.
2. For a delegated task, run `start --state S ID --reserve` before invoking the host. Include the returned run ID in the worker's brief. Then run `attach --state S ID --worker-id AGENT` with the actual host ID after launch. A reservation owns the outputs immediately. An unattached reservation is a reconciliation item after a restart. Check the original host and artifacts before launching again. Use `fail --reconciled --summary REASON` only after confirming the old worker never launched or has exited. A replacement host uses its own delegation mechanism and its own discovered routing snapshot (`start --routing`), while previous runs retain their recorded identities. Start inline work with `start --state S ID`.
3. While a worker is running, start the next independent inline task. Record asset components with separately owned outputs and their real dependencies so they can be integrated as they complete. The coordinator starts dependent edits only after the required outputs pass `done`. This verifies the worker's own file and records its hash. The launcher rechecks required output hashes before starting a dependent task. `splice.py status` and `resume` show ready inline work from the standard project plan and ledger.
4. If nothing is ready, use the completion notification and the `wait_seconds` bound from `status`. On a quiet or blocked run, use `inspect --state S ID [--pid PID]` and the host's actual activity. Attach or inspect can record a subprocess attributed by the coordinator. An optional task `watch` array names progress files within the project, and `progress_seconds` sets the observation threshold (120 seconds by default). File size, update time and sampled process CPU indicate activity. A quiet sample alone cannot prove a stall. When a run is settled and lacks usable evidence, record `fail --summary REASON`. Use `start --retry [--inline]` to reallocate it under a new run ID. A still-live or unverified registered subprocess blocks releasing its output ownership.
5. Close the phase through `session.py task done` after every required output is verified. For a non-default `--state` path, keep it in the checkpoint and use the explicit plan path in the run loop. A plan already on disk is resumed through `next` or `status`.

The session task ledger records what ran. The plan holds static tasks and dependencies. `status` exposes readiness, blocked descendants, active runs, the next productive inline task, and the wait or inspection decision. The host still launches its own workers.

Each task has two retries after its initial attempt. The ledger keeps the count across harness transfers.
When both retries are used, review the recorded failures and correct the task before allocating replacement work.

### Substitute an unavailable worker route

When a preferred model is unavailable or has run out of allowance, obtain a fresh routing snapshot from the current authorized Codex or Claude Code session. Use the existing phase and project lease. After a harness handoff, reclaim the phase through `session.py task reclaim` before reserving work. A snapshot identifies its `harness`, `default_model` and the available `models` and effort choices. If it contains a `workstation`, that value must agree with the session's workstation.

```sh
python3 scripts/orchestrate_plan.py start TASK --state PLAN --reserve \
  --routing CURRENT.json --fallback-model AVAILABLE_MODEL --routing-reason quota
```

Use `--routing-reason unavailable` for an unavailable route. If the substitute cannot preserve an explicit preferred effort, select a discovered value with `--fallback-effort`. The run records the original preference, selected model and effort, operator-reported reason, and discovery snapshot digest. Launch with the reserved run's `requested_model`, `requested_effort`, mechanism and prompt from `status`, then attach the actual host worker ID. Supply `done --actual-model` or `--actual-effort` only when the host exposes the observed value. Missing observations stay `unknown`. A new plan pins the discovery snapshot. If it changes, supply `--routing` explicitly to select from the current options. An older plan reuses its recorded model and effort when they are known and the snapshot still offers them.

Substitution is available for pending delegated work on the same workstation. An earlier attempt must be settled before `start --retry --reserve` can create another run. The originating harness attaches, observes and completes its own runs. On the recorded workstation, a replacement harness can record a reconciled failure or cancellation after confirming with the origin that the worker stopped or never started. Legacy work with unknown workstation provenance must return to the originating harness for reconciliation. The original run keeps its identity. The project's account allowance, worker cap, prerequisites, independent review and application leases still apply. The selected route records a dispatch decision. It carries no director approval or review evidence by itself.

## Standard production workstreams

For a complete film, plan these as separate workstreams (one agent may hold more than one; record which). Give each named outputs and an acceptance check. Sound has the same weight as picture.

| Workstream | Owns | Typical outputs | Depends on |
|---|---|---|---|
| Visual editor | picture rhythm and the editorial vocabulary (`editorial-vocabulary.md`): transitions, eased Motion keyframes, speed, compositions | `picture-vNN.json/.xml`, rendered assets with their source scripts, `timemap-vNN.json` for any retime | music markers |
| Sound designer | DIA / LOC / AMB / SFX events, continuous beds, J/L offsets, foreground map | `foreground-vNN.json` (first), `sound-design-vNN.json`, source-problem list | picture cut points |
| Music editor | phrase splices, entrances, recessions, absences | `music-vNN.json` | foreground map |
| Mixing engineer | corrective processing per source, levels, automation, merged XML, reference mixdown | `processing-vNN.json`, `<film>_vNN.xml`, `tracks-vNN.json`, `mix-reference-vNN.wav`, `audio_qa.py` report | the three above |
| Premiere operator (the orchestrator, lease holder) | import, verification, conform, track names, easing, export, the gain-only loudness step | sequence, export, QA | merged XML |
| Independent reviewer(s) | picture and audio critique of the export; matched-loudness A/B; continuity check against the previous version | timestamped problem list | export |

Write a short contract (one spec file per version) that every workstream reads first: the director's briefs condensed, films in scope, inputs, outputs, ownership, verified technical facts and hard rules.

## Operate Premiere under one lease

One orchestrator is the sole Premiere operator: it runs `session.py startup` (connector live with the active project named, a denied tool refused, the exclusive Premiere lease taken and verified) and then operates the live timeline, through the harness's connector tools or `scripts/premiere_client.py` (`premiere.md` §1). Workers (sub-agents) never call connector tools or the client, never open or write a `.prproj`, and never take, release or edit a lease; a brief that would need Premiere comes back to the orchestrator as a request. The orchestrator edits while coordinating the workers. Workers prepare, inspect permitted exports and report findings outside the live connector. Continue to follow `environments.md`, `premiere.md` and the project’s approval and media rules.

Confirm the intended project ID and, for sequence-targeted work, the active sequence ID immediately before each mutation. Re-read the active sequence ID after activation and the timeline after each mutation. Use the documented checkpoint and dry-run requirements. Batch only supported operations that can preserve these checks and whose partial results can be identified before a retry. On a mismatch or partial failure, stop the batch, inspect current state and resume only the remaining operations on the verified target.

## Record actual work

Keep the dispatch record with the project in its existing state or task record. Record actual agent or thread ID, harness and mechanism, model and reasoning setting when exposed, owned outputs, dependencies, start and end times, and current status. Record further runs separately when a worker resumes. Mark fields the harness does not expose as unknown. Report concurrency from overlapping observed intervals and name any planned work that ran serially. Preserve the project and harness handoff procedure in `environments.md`.

For a phase with explicit completion evidence, the coordinator uses the existing `session.py task` record under the project lease.

```sh
session.py task start --project ROOT --id picture-lock-v02 --criteria editing/review-v02.json
session.py task dispatch --project ROOT --id picture-lock-v02 --worker-id AGENT --run-id RUN \
  --mechanism native --files editing/review-v02.json
session.py task complete-worker --project ROOT --id picture-lock-v02 --worker-id AGENT --run-id RUN \
  --evidence editing/review-v02.json
session.py task done --project ROOT --id picture-lock-v02
```

- The coordinator can make a small correction directly. Phases permit one active worker run by default. `--max-workers` raises the limit for independent work. `--application premiere` binds an owner phase to the current Premiere lease generation. Reclaim the phase after a new lease is established. The other Adobe adapters continue to use their operation-level leases.
- When the harness exposes routing choices, pass a `--routing` JSON snapshot with `harness`, `default_model` and `models` mapping available model IDs to available effort strings. Set `--profile mechanical`, `standard` or `complex` for the preferred effort, or request a discovered `--model` and `--effort` explicitly. Record actual settings with `--actual-model` and `--actual-effort` at completion when exposed by the harness. Requested and observed settings are recorded independently.
- Capture an observable budget with `--budget-tokens` and usage with `--observed-tokens`. The run record preserves an overage and the phase records peak active workers. Unavailable settings or counts are recorded as unknown.
- Settle a run from its harness completion with both IDs and its owned outputs. The task record hashes the evidence at completion and checks it again before closing the phase. Use `--reuse-evidence` when an existing proof still applies. Use `--outcome failed` or `cancelled` with a note when the run stopped without its outputs. Resume through `task list` and `task reclaim` when the old owner is confirmed gone. Reclaim keeps the active run records available for reconciliation. The record launches no polling processes.

## Keep the orchestrator productive and checkpointed

Delegation must shorten the critical path. The run loop above is how: start the next independent inline task while
workers run, integrate each owned output as it passes `done`, and wait only when `status` shows nothing ready, bounded
by its `wait_seconds`. When a run is quiet, use `inspect` and actual activity (CPU, output growth, latest log line)
before deciding it is stalled. A quiet sample alone proves nothing. Native operations on one application stay
serialized under its lease holder.

Checkpoints use one record: `splice.py checkpoint save|recover|show`. See
[session continuity](environments.md#session-continuity) for its fields, the triggers (delegation, renders, native
operations, integration, context resets, handoffs) and the account-allowance thresholds at 20, 10 and 5%. Use those
thresholds only when the host shows the allowance; never estimate it. Context window, measured tokens and account
allowance are separate measures. Do not spend the end of an allowance polishing reports.
